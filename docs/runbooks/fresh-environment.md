# Runbook: bring up a fresh environment

Stand up a Themis environment (`dev`, `demo` or `prod`) from nothing. Two tiers: a one-time `bootstrap.sh` (the
substrate Pulumi depends on), then `pulumi up` (everything else). Design:
[`infrastructure.md`](../design/infrastructure.md), [`deployment.md`](../design/deployment.md). Program layout:
[`infra/README.md`](../../infra/README.md).

Examples below use `dev` / `cpg-themis-dev`; for another environment substitute its name and project, such as `prod` /
`cpg-themis-prod`. On an empty project the first bring-up below fails: it overrides only the web image, and the program
looks up the running image of every other service and job.
[`deployment.md`](../design/deployment.md#bringing-up-a-fresh-environment) describes the registry-first bring-up that
replaces it.

## Prerequisites

- The GCP project exists with billing linked (provisioned by central infra, with a budget).
- You have **Owner** on the project (to run `bootstrap.sh`) and local `gcloud` ADC:
  `gcloud auth application-default login`.
- The OAuth client IAP signs people in through exists and its id and secret are in the stack config. It is created by
  hand in the console, with an External consent screen so that accounts from outside the organisation can sign in; see
  [`access-control.md`](access-control.md#setting-up-iaps-sign-in-for-a-deployment).
- The project allows an IAM grant to `allAuthenticatedUsers`, which the IAP grant on the web service is: if the
  organisation enforces Domain Restricted Sharing (`iam.allowedPolicyMemberDomains`), the `up` fails on that grant until
  the project has an exception (same section).
- `themis:aclSecret` names the secret the site will create for the environment's ACL, `projects/<project>/secrets/acl`
  ([`access-control.md`](access-control.md#where-the-acl-lives)). The site's account needs the rights to create it and
  set its IAM policy in the project; Themis's stack does not grant them.
- The `themis-clu` group exists — see [`hand-driving-a-service.md`](hand-driving-a-service.md). It must exist before
  `pulumi up` too: the impersonation binding names it, and GCP rejects a binding whose `group:` member does not resolve.

### Local-operator KMS access (named individuals)

Local `pulumi` runs under the operator's own ADC and must decrypt/encrypt the gcpkms secrets key — including at
`stack init`. Owner does **not** grant KMS crypto operations, so each operator who runs Pulumi locally is granted
`roles/cloudkms.cryptoKeyEncrypterDecrypter` on the key by name (the deploy SA gets it from bootstrap; the preview SA
gets decrypt only):

```sh
gcloud kms keys add-iam-policy-binding pulumi \
  --project=cpg-themis-dev --location=australia-southeast1 --keyring=themis \
  --member="user:<operator>@populationgenomics.org.au" \
  --role=roles/cloudkms.cryptoKeyEncrypterDecrypter
```

This is the only standing human grant on the key; revoke it to off-board an operator. Decrypts are audit-logged.

## 1. Bootstrap (once per environment)

```sh
PROJECT=cpg-themis-dev infra/bootstrap/bootstrap.sh
```

`PROJECT` is required; the script has no default project. It creates the per-environment state bucket, the KMS key, the
GitHub WIF pool, the `themis-deploy` service account (write; only the deploy workflow read from `main`, or from an
enabled ad-hoc branch, may take it; the script removes any branch-scoped binding an earlier bootstrap left) and the
`themis-preview` service account (read-only; only the preview workflow, whatever triggers it, may take it, and the
script removes the binding that admitted every pull-request workflow; a custom role holds only the program's lookups),
and network hardening (drops the default VPC + its permissive rules). Idempotent: it passes over anything that already
exists or is already gone, waits out the refusals of an API it has only just enabled, and stops on any other error. The
workflows build the deploy and preview accounts' emails and the WIF provider's path from an environment's project id and
project number. For a new environment, add the pair to `deploy.yml`, `reference.yml` and the matrix of `preview.yml`, in
the change that commits its stack file.

## 2. First bring-up (once per environment)

A fresh environment comes up through `tools.bring_up`, run once by an Owner from a laptop. The order it follows, and
why, is in [`deployment.md`](../design/deployment.md#bringing-up-a-fresh-environment). In short: the registry, the
resources bucket and the accounts the site grants read first, a stop until the SpliceAI2 model's weights and the
SpliceAI2 score table are in that bucket, the images built by the deploy workflow dispatched in its images-only mode,
the gene-disease dumps written once, the site's ACL waited for, then the full `up` as the Owner, and a full deploy
through the workflow, which applies the migrations. Every step checks its own result first, so a run that stops resumes
where it stopped. The tool refuses a stack the deploy workflow has already updated, which is every environment past its
first bring-up.

The SpliceAI2 model's weights have to be in the resources bucket before the first deploy run builds the images, and the
images-only run is that run. The model service's image holds the model's two checkpoint files, and the deploy workflow
copies them out of the bucket each time it builds the images ([`deploy.yml`](../../.github/workflows/deploy.yml), "Fetch
the SpliceAI2 model's weights"). Illumina's repository hands the files only to a signed-in account, so nothing in Themis
can fetch them and a person places them. [`resources/reference.toml`](../../resources/reference.toml) lists them as the
placed set `spliceai2-weights`, with the repository, its revision, each file's path there and the SHA-256 the repository
states for it. The tool creates the bucket in its first step and then stops while a file is missing, with a message that
says which file goes where. Download both files at that revision, copy them in, and run the tool again:

```sh
gcloud storage cp spliceai2_multispecies_13M_01/model.ckpt gs://<project>-resources/reference/spliceai2/2.0/model-01.ckpt
gcloud storage cp spliceai2_multispecies_13M_02/model.ckpt gs://<project>-resources/reference/spliceai2/2.0/model-02.ckpt
```

The tool only checks that the two objects exist. The deploy workflow compares each with its pinned SHA-256 and fails at
that step if one is missing or has other bytes, before it pushes any image. Later the reference build Job checks them
once more and writes a provenance record beside each.

The table of precomputed SpliceAI2 scores has to be in the bucket as well. The evidence service reads the manifest of
the pinned build when it starts, and the sandbox worker gives the table's files to every session. Without the table the
full `up` fails at the evidence service, and no session starts. No job writes the table: a person copies it in from the
folder it was built in, with their own credentials
([`reference-data.md`](../design/reference-data.md#the-spliceai2-score-table-is-built-outside-themis)). The tool stops
at the same point as for the weights while the bucket lacks the manifest of the build that `PINNED_BUILD_ID` in
[`themis/reference_data/spliceai2_scores.py`](../../themis/reference_data/spliceai2_scores.py) states. Its message gives
the prefix the table lands under and the command that copies it:

```sh
uv run --group resources python -m tools.resources.spliceai2_table \
    --source <the table's folder> --destination gs://<project>-resources
```

The copy tool checks the whole table before it writes anything, and it writes the manifest last. So the bring-up looks
for the manifest alone. Run it again once the copy has finished.

The model service runs on a GPU in the model's region (`themis:spliceai2ModelRegion`). The full `up` files a request for
that region's GPU quota and then creates the service, and Google writes to `themis:quotaContactEmail` about the request.
If Cloud Run refuses the service for lack of GPU quota, the `up` fails. Check the request under IAM & Admin, Quotas in
the console (`NvidiaL4GpuAllocNoZonalRedundancyPerProjectRegion`), and run the tool again once it is granted.

The evidence service and the sandbox worker both depend on the first execution of `themis-gene-disease-refresh`, which
otherwise runs weekly. The evidence service checks for the gene-disease dumps when it starts, and fails its startup
probe without them. The sandbox worker picks a PanelApp Australia snapshot from the resources bucket each time it starts
work on a session, and no session can start while the bucket holds no snapshot: the worker's log then says that the
bucket holds no snapshot of reference data `panelapp-australia`. An execution of the job succeeds only after it has
written the dumps and a snapshot, so the tool's check for a succeeded execution covers both. In an environment whose
bucket holds no snapshot, run the job once and wait for it:

```sh
gcloud run jobs execute themis-gene-disease-refresh --wait --region=australia-southeast1 --project=<project>
```

Before the run, every key the program reads must hold its real value except those
[§3](#3-values-that-only-exist-after-the-first-up) lists: `preview` stops at the first `config.require*` the stack does
not satisfy. These come from outside the repo:

- The OAuth client IAP signs people in through, `themis:iapOauthClientId` and `themis:iapOauthClientSecret`
  ([`access-control.md`](access-control.md)). The tool stops before the full `up` while the client id is a placeholder.
- The environment's Anthropic workspace, `themis-<env>`, which an org admin creates (round 1 of
  [`claude-api-wif.md`](claude-api-wif.md)). Its id goes into `themis:anthropicWorkspaceId`, beside the organization's
  in `themis:anthropicOrganizationId`. Nothing else is created at Anthropic before the run: the agent's definition ships
  in the sandbox job's image, and no step of a deploy calls Anthropic.
- `themis:anthropicAgentModelIds`, the ids of the models the deployment offers, set with `pulumi config set --secret`
  ([`self-hosted-sandbox.md`](self-hosted-sandbox.md), "Changing the offered models").
- `themis:openalexApiKey` and `themis:semanticScholarApiKey`, the literature APIs' keys; set each with
  `pulumi config set --secret`.
- The environment's Slack app and its two channels: `themis:slackChannel` and `themis:slackChannelId` for spend,
  `themis:alertsSlackChannel` for operational alerts, the bot token as `themis:slackBotToken`. The app needs the bot
  scopes `chat:write` and `files:write` (the morning report uploads its chart), and the bot has to be invited to both
  channels, since Slack refuses a post from a bot that is not in the channel and Cloud Monitoring does not report it.
- The site's config for the environment: it creates `projects/<project>/secrets/acl`, writes the ACL into it, and grants
  read on it to the auth service's account and read on the datasets to the sandbox job's and the web app's. It also
  grants read on its sample registry to the sample metadata service's account. Google Cloud refuses a grant to an
  account that does not exist, so the site deploys once the tool's first step has created all four accounts; the tool
  waits for the first version.
- The settings that describe the site's sample registry and its naming rules
  ([`family-data.md`](../design/family-data.md)). `themis:sampleMetadataBackend` names the registry the sample metadata
  service reads. For `metamist` the service needs the registry's address (`themis:sampleMetadataMetamistUrl`), the
  audience its identity tokens are minted for (`themis:sampleMetadataMetamistAudience`), and the template that names a
  Project in the registry (`themis:sampleMetadataRegistryProjectTemplate`). The sandbox worker and the web app need
  `themis:datasetStorageTemplate`, the template that names the storage of a Project's dataset. All four are plain
  config, and each template names a dataset in the tier the environment reads.

```sh
cd infra
pulumi login gs://cpg-themis-prod-pulumi-state
# Pass the secrets provider explicitly at init: `stack init` does not read it from the committed stack file, and
# without it Pulumi falls back to a passphrase.
pulumi stack init prod \
  --secrets-provider="gcpkms://projects/cpg-themis-prod/locations/australia-southeast1/keyRings/themis/cryptoKeys/pulumi"
cd ..
uv run python -m tools.bring_up --project cpg-themis-prod
```

The images-only and the full deploy are dispatched on `main`, so the tool needs `gh` signed in as someone who may
dispatch workflows, and it refuses to run from anything but a clean checkout of `main`'s head: the program it applies
and the images the workflow builds come from the same commit. Every merge to `main` deploys prod, so hold merges while
the tool runs: a merge would start a full deploy ahead of the step the tool is on. Every prod run, the images-only one
included, first runs lint, the tests, the web, harness and storage-package checks and both schema checks on that commit,
and deploys only if they pass, so a dispatch takes as long as the slowest of them on top of the deploy.

`stack init` writes a generated `encryptedkey` line into `Pulumi.dev.yaml`; commit it (inert without KMS access, safe on
the mirror). Requires the operator KMS grant from the prerequisites above.

## 3. Values that only exist after the first `up`

Some of what the program requires, the program itself produces — circular by construction, so a fresh environment cannot
declare it up front. The first `up` runs against placeholders; each real value is then read from a stack output (or
registered against one) and set, and a second `up` applies it. What each one feeds is inert or fails loudly until then —
the table says which. On a first bring-up nobody uses the environment yet, so none of it costs anything.

| Key                                                                                        | Real value                                                                                                                                                     | Inert until set                                                                                           |
| ------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| `themis:anthropicSandboxJobServiceAccountId`, `themis:anthropicSandboxJobFederationRuleId` | The svac and rule registered together against `pulumi stack output sandbox_job_sa_unique_id` — [`claude-api-wif.md`](claude-api-wif.md), the sandbox job       | The sandbox worker ends each start with the reason that model access is not configured, so no agent runs. |
| `themis:anthropicWorkerServiceAccountId`, `themis:anthropicWorkerFederationRuleId`         | The svac and rule registered together against `pulumi stack output convert_worker_sa_unique_id` — [`claude-api-wif.md`](claude-api-wif.md), the convert worker | The convert worker fails each paper's transcription at the token exchange, and Cloud Tasks retries it.    |

The placeholder is the word `placeholder`. The program requires a non-empty string and parses nothing, and the sandbox
worker compares the ids of its federation with that word at each start. The remaining `themis:anthropic*` ids are set
for real from the start: the org and the workspace are Anthropic-side entities that exist before any GCP service account
does. The bring-up's first step creates the sandbox job's account, so the org-admin request for its svac and rule can go
out as soon as that step has run, while the bring-up waits for the site's ACL. No deploy waits for any of these
registrations, because a deploy does not call Anthropic.

```sh
pulumi config set themis:anthropicSandboxJobServiceAccountId svac_...   # from the Anthropic console
pulumi config set themis:anthropicSandboxJobFederationRuleId fdrl_...
pulumi config set themis:anthropicWorkerServiceAccountId svac_...
pulumi config set themis:anthropicWorkerFederationRuleId fdrl_...
# Commit the stack file, then dispatch deploy.yml on main for the environment.
```

Never copy these values from another environment's `Pulumi.<stack>.yaml`. A copied federation rule is pinned to another
environment's service account, so the token exchange refuses it. The failure reads as a broken deploy rather than a
wrong constant.

### The image of a service that a change adds

`preview` reads each Cloud Run service's or job's live image so a plan shows no spurious image change, which needs the
resource to exist. One added in the same change has none, so the program plans it with a public placeholder image in a
preview, and with no line in `preview.yml` (`_image` in [`infra/__main__.py`](../../infra/__main__.py)). The first
deploy creates it on the image it built, and later previews read that image, so nothing has to be retired.

### Adopting a service account created ahead of the program

The reverse of the placeholders above: a service account whose identity a third party has to pin *before* the program
runs. Registering an Anthropic federation rule needs the GCP SA's `email` and never-reissued `unique_id`, and that
registration is an admin roundtrip outside this repo — so the SA is created by hand first and the roundtrip starts while
the Pulumi change is still in review.

Pulumi does not adopt an existing resource. Left alone, the first `up` tries to create the account, gets
`409 AlreadyExists`, and aborts the whole stack update. Import it in the same step, matching the declaration's component
parent so the URN agrees — a top-level import creates a *different* URN, which Pulumi later reads as delete-plus-create,
issuing a fresh `unique_id` and stranding the rule that pinned the old one:

```sh
gcloud iam service-accounts create themis-convert-worker --project=<project> \
  --display-name='Themis full-text convert worker runtime'
gcloud iam service-accounts describe themis-convert-worker@<project>.iam.gserviceaccount.com \
  --format='value[separator="\n"](email,uniqueId)'   # the two claims the rule pins

# …register the Anthropic svac + rule against those two values, then, once the program declares the SA:
pulumi import gcp:serviceaccount/account:Account themis-convert-worker-runtime \
  projects/<project>/serviceAccounts/themis-convert-worker@<project>.iam.gserviceaccount.com \
  --parent 'convert_worker=urn:pulumi:<stack>::themis::themis:infra:ConvertWorker::themis'
```

Import only once the declaration exists. Importing earlier leaves state holding a resource the program does not declare,
and the next `up` — including a PR preview — tries to delete it; `pulumi import` protects by default, so that update
fails instead, blocking every deploy on the stack until the declaration lands.

The SA carries `protect` and `retain_on_delete` for the same reason the import has to be parent-matched: a replacement
reissues the `unique_id` and silently breaks token exchange.

### DNS handoff (external — IT team)

```sh
pulumi stack output lb_ip
```

Give that IP to the IT team and ask for an **A record** `themis-dev.populationgenomics.org.au → <lb_ip>` (an A record
points a name at an IP; a CNAME can't). The Google-managed TLS certificate stays `PROVISIONING` until the record
resolves, then goes `ACTIVE` (minutes to ~an hour). The IP is `protect`ed and stable, so it's safe to hand out before
the cert is live.

The address depends on nothing else in the program, so it can be reserved right after bootstrap and the stack's
`stack init`, long before the first bring-up, which lets the DNS request run in parallel. The program is still evaluated
in full, so every image override has to be set even though no service is created:

```sh
for v in CONVERT_WORKER WEB AUTH HELLO GENE_DISEASE_REFRESH REFERENCE_BUILD DISPATCHER SANDBOX_WORKER EVIDENCE SHEAF \
  SESSION_STORE SAMPLE_METADATA SPLICEAI2_MODEL COST_EXPORTER; do
  export "THEMIS_${v}_IMAGE=gcr.io/cloudrun/hello"
done
pulumi up --stack <env> --target 'urn:pulumi:<env>::themis::gcp:compute/globalAddress:GlobalAddress::themis-ip'
gcloud compute addresses describe themis-ip --global --project=<project> --format='value(address)'
```

## 4. Hand off to CI

Once bootstrap + the first bring-up are done, CI owns deploys: PRs get a read-only preview comment, and `deploy` builds
the images and `pulumi up`s. Every push to `main`, which each merge is, deploys `prod`, once lint, the tests, the web,
harness and storage-package checks and both schema checks pass on that commit. A push to `deployed/dev` deploys `dev`, a
push to `deployed/demo` deploys `demo`, and a dispatch on `main` deploys the environment it names. Merging deploys
neither `dev` nor `demo` ([`../design/deployment.md`](../design/deployment.md#deploy-triggers)).

### Enabling the ad-hoc deploy branch

Optional, and for `dev` and `demo` only, each with a branch of its own (`deployed/dev`, `deployed/demo`) — `prod` should
deploy from `main` alone. The steps are ordered: the WIF member is the credential and the ruleset is the only thing in
front of it, so granting the member first opens a window in which any repo write can take the deploy SA
([`../design/deployment.md`](../design/deployment.md)). The examples enable `deployed/dev`.

1. **Confirm the branch does not exist yet.** `git ls-remote origin refs/heads/deployed/dev` must print nothing, and
   before the ruleset exists so must `git ls-remote origin 'refs/heads/deployed/*'`. A ref created before the ruleset is
   not retroactively covered by it — `Restrict creations` only blocks future creations, so an existing branch is simply
   frozen with whatever it already points at. If anything comes back, find out who pushed it before going further.
1. **Create the ruleset**, unless an earlier environment's branch already has it: one ruleset covers every branch. It
   targets `deployed/*` — rules `Restrict creations`, `Restrict updates`, `Restrict deletions`; bypass list: the
   **repository-admin role**, a role rather than named people. Bypass covers the whole ruleset, so admins keep the
   force-push that repointing the branch needs while everyone else cannot even create it. Do **not** add
   `Require a pull request before merging`: it would let a non-admin land content through a PR that `Restrict updates`
   would otherwise refuse.
1. **Check the ruleset actually matches.** The ruleset UI lists matching branches; a pattern that silently matches
   nothing looks configured and enforces nothing. Confirm a non-admin can neither push nor merge into `deployed/dev`.
1. **Only then grant the WIF member:**
   ```sh
   ADHOC_DEPLOY_BRANCH=deployed/dev PROJECT=cpg-themis-dev infra/bootstrap/bootstrap.sh
   ```

### Disabling it again

Re-running `bootstrap.sh` without `ADHOC_DEPLOY_BRANCH` does **not** revoke the member — the script only adds bindings,
so that an unrelated rerun cannot silently cut off a deploy path someone is using. Withdrawing it is deliberate and
manual, in this order (member first: while the member exists, the ruleset is the only thing holding the branch):

```sh
gcloud iam service-accounts remove-iam-policy-binding \
  themis-deploy@cpg-themis-dev.iam.gserviceaccount.com \
  --project=cpg-themis-dev --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/<project-number>/locations/global/workloadIdentityPools/github/attribute.workflow_ref/populationgenomics/themis-internal/.github/workflows/deploy.yml@refs/heads/deployed/dev"
git push origin --delete deployed/dev
```

Leave the ruleset in place: it costs nothing and keeps the branch un-creatable, which is the safer residue.

## Tearing down

The reserved IP is `protect`ed; `pulumi destroy` refuses until you clear the protection (deliberate — it guards the
externally-bound address).
