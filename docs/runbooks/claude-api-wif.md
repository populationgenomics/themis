# Runbook: Claude API auth via Workload Identity Federation

Five workloads call the Claude API, and none of them holds a stored `ANTHROPIC_API_KEY` (see
[`infrastructure.md`](../design/infrastructure.md#one-project-one-stack-and-one-workspace-per-environment)). Each one
exchanges an OIDC token from its own identity provider for a short-lived Anthropic token bound to a **service account**
(svac) in the Anthropic org, under a **federation rule** that pins exactly that identity. The workloads fall into three
paths by where their identity token comes from:

- **Path A, GitHub Actions on `pull_request`:** the PR review (`internal-review.yml`) and the merge follow-ups
  (`internal-merge-followups.yml`).
- **Path B, a GCP service account:** the sandbox job (`themis-sandbox-job`, whose worker forwards the agent's model
  requests) and the convert worker (`themis-convert-worker`, the full-text PDF transcription client).
- **Path C, GitHub Actions on the `main` ref:** the scheduled doc-gardening agent (`internal-doc-garden.yml`).

Registering issuers, svacs and rules needs an admin of the Anthropic org, either in the Console (**Settings → Workload
identity**) or through the Admin API (below). This is unrelated to the GitHub→GCP federation that lets Pulumi
authenticate to GCP, which is the pool and provider in
[`infra/bootstrap/bootstrap.sh`](../../infra/bootstrap/bootstrap.sh) plus `google-github-actions/auth` in the deploy and
preview workflows; that one has no Anthropic step.

## Naming, workspaces and scopes

Svacs, issuers and rules are **organization-level** objects; a workspace only activates a svac through membership. The
Anthropic org is CPG's own, so names carry the product prefix `themis-` and nothing more. A GCP project id needs its
`cpg-` prefix to be globally unique, but nothing in the org competes for these names.

**Workspaces carry the environment.** Each deploy environment has its own workspace (`themis-dev`, `themis-prod`), so
that dev and prod have separate spend limits and rate limits. CI runs in a workspace of its own, `themis-ci`, which
holds nothing else. That gives CI its own limits, and it means that a token minted for a PR-driven Claude Code run
cannot spend an environment's.

**Svac names follow the workspace.** An environment's svac is `themis-<env>-<workload>`, derived from the GCP service
account it stands for: `themis-sandbox-job@cpg-themis-dev` becomes `themis-dev-sandbox-job`. The three CI workflows
share one svac, `themis-ci`, since they are the same trust class and their spend is already split by workflow in the
cost monitor. A rule is named after its svac (`themis-dev-sandbox-job-rule`), except for CI's two, which are named after
the OIDC subject they match: `themis-ci-pull-request-rule` and `themis-ci-main-rule`.

**Each rule grants the narrowest scope its workload uses.** `workspace:inference` reaches the Messages API, token
counting and the models list; `workspace:developer` adds Managed Agents (agents, environments, sessions), skills and
files. Every workload only calls models, so every rule carries `workspace:inference`. Every svac is a **Workspace
Developer** member of its workspace. Anthropic checks that membership at token exchange, not when the rule is created,
so a missing membership shows up as a failed exchange.

The ids below are identifiers, not credentials: an exchange still needs an OIDC token that matches the rule, which
nobody outside this repo's workflows and project's service accounts can mint. They are tracked in plaintext, inline in
the workflows for Paths A and C and in `Pulumi.dev.yaml` for Path B.

| What                                        | ID                                     |
| ------------------------------------------- | -------------------------------------- |
| Organization                                | `e10fa9c3-34d4-42e7-a1ac-1d13dc023d88` |
| Workspace `themis-dev`                      | `wrkspc_01LQBHT9sifFeFz3DQiuJKB7`      |
| Workspace `themis-ci`                       | `wrkspc_01AeNbnez7whNdJhimodKZN9`      |
| Issuer `github-actions`                     | `fdis_01Gntx6scBrAeJtcxCq5nLBx`        |
| Issuer `gcp`                                | `fdis_0112F9BkK9icqCBXdtzDudYx`        |
| svac `themis-ci` (Paths A and C)            | `svac_01GPuQDLeVFJARY6KY6EgVzM`        |
| rule `themis-ci-pull-request-rule` (Path A) | `fdrl_01TEh7DGQAz9r4wEPWD99S89`        |
| rule `themis-ci-main-rule` (Path C)         | `fdrl_01MbNvREUyFT4FLf76M8qZM4`        |
| svac `themis-dev-sandbox-job` (Path B)      | `svac_01PVfSnzLPaCYDtfb1LQZmD4`        |
| rule `themis-dev-sandbox-job-rule`          | `fdrl_01HH2QnuZ8GE56CkGcvYSE3E`        |
| svac `themis-dev-convert-worker` (Path B)   | `svac_016CYiKBMujVhnR8WYnRuWDU`        |
| rule `themis-dev-convert-worker-rule`       | `fdrl_01Xjz2ApMWww5fKrB3H83AGY`        |

The table has no row for a svac or a rule that an org admin has not registered. The stack keys of such a workload read
`placeholder` in the environment's stack file, and the workload gets no token until they hold the real ids. A token
exchange under a placeholder is refused, and the sandbox worker ends each start before it asks for one, with the reason
that model access is not configured. The sandbox job's keys are `themis:anthropicSandboxJobServiceAccountId` and
`themis:anthropicSandboxJobFederationRuleId`.

CI only ever runs against the repo, never a deploy target, so prod adds no CI counterpart. It adds a `themis-prod`
workspace and the two Path B svacs and rules (`themis-prod-sandbox-job`, `themis-prod-convert-worker`), each pinned to
the prod project's own service account.

## Registering through the Admin API

The Console works for one-off changes. For a batch (a new environment's two svacs and rules, say), the Admin API is less
error-prone, since the rule bodies below can be sent as written. Issuer, svac and rule endpoints accept only an OAuth
token carrying `org:admin`; an Admin API key is rejected. An org admin gets one through a dedicated `ant` profile, so
that the token never replaces the everyday profile:

```sh
ant auth login --profile <name> --scope org:admin --workspace-id <any workspace id in the org>
```

The CLI binds every token to a workspace, even this one, whose endpoints are org-level, so any workspace will do.
`ant auth login` also makes the new profile the active one; switch back with `ant profile activate <everyday profile>`.
The relevant endpoints, all under `/v1/organizations/`, are `federation_issuers`, `service_accounts`,
`service_accounts/{id}/workspaces` (membership, body `{"workspace_id", "workspace_role": "workspace_developer"}`) and
`federation_rules`. API-created rules may only carry `workspace:developer` or `workspace:inference`.

In a rule, `match.subject_prefix` without a trailing `*` matches the token's `sub` exactly, and `match.claims` matches
further string claims exactly. Every rule below matches exactly; a trailing `*` would turn the subject into a prefix,
and `…:ref:refs/heads/main` is a prefix of `…/maintenance` and `…/main-experiment`.

## Path A: GitHub Actions on `pull_request`

For `internal-review.yml` and `internal-merge-followups.yml`. Both trigger on `pull_request` events (the follow-ups on
`closed`), and a `pull_request` event carries the OIDC subject `repo:populationgenomics/themis-internal:pull_request`
whatever its type, so both present the same identity and share one rule.

1. **Issuer** `github-actions`: issuer URL `https://token.actions.githubusercontent.com`, JWKS from discovery.
1. **Service account** `themis-ci`, a Workspace Developer member of `themis-ci`.
1. **Federation rule** `themis-ci-pull-request-rule`:
   ```json
   {
     "name": "themis-ci-pull-request-rule",
     "issuer_id": "fdis_01Gntx6scBrAeJtcxCq5nLBx",
     "match": {
       "subject_prefix": "repo:populationgenomics/themis-internal:pull_request",
       "audience": "https://api.anthropic.com",
       "claims": { "repository_owner": "populationgenomics" }
     },
     "target": { "type": "service_account", "service_account_id": "svac_01GPuQDLeVFJARY6KY6EgVzM" },
     "workspace_id": "wrkspc_01AeNbnez7whNdJhimodKZN9",
     "oauth_scope": "workspace:inference",
     "token_lifetime_seconds": 600
   }
   ```
   The full subject plus `repository_owner` rejects any other repo or event type. The repo is private and takes no
   external forks, which bounds what a PR-triggered token can be minted for.
1. **Wire the workflows.** Grant `id-token: write` and pass the four ids to `anthropics/claude-code-action` inline.
   Never pass `anthropic_api_key` as well: a static key outranks federation in the SDK's credential precedence and
   silently wins.
   ```yaml
   permissions:
     id-token: write
   # …
       - uses: anthropics/claude-code-action@v1
         with:
           anthropic_federation_rule_id: fdrl_01TEh7DGQAz9r4wEPWD99S89
           anthropic_organization_id:    e10fa9c3-34d4-42e7-a1ac-1d13dc023d88
           anthropic_service_account_id: svac_01GPuQDLeVFJARY6KY6EgVzM
           anthropic_workspace_id:       wrkspc_01AeNbnez7whNdJhimodKZN9
   ```

## Path B: a GCP service account

Two workloads travel this path, each under its own svac and rule, pinned to its own GCP service account, which is the
runtime SA of its Cloud Run job or service: the sandbox job and the convert worker. Keeping the identities separate on
both sides means that disabling one GCP account revokes only that workload, and that Anthropic-side usage stays
attributable per workload.

Both rules pin the same things. Each matches a Google service account by its numeric unique ID (the `sub` of a Google ID
token) and its `email`, uses the `gcp` issuer (issuer URL `https://accounts.google.com`, JWKS from discovery, which
covers every GCP surface), and binds the token to the environment's workspace. The sandbox job's, in full, where
`service_account_id` is the id of the svac `themis-dev-sandbox-job`, created in the step before:

```json
{
  "name": "themis-dev-sandbox-job-rule",
  "issuer_id": "fdis_0112F9BkK9icqCBXdtzDudYx",
  "match": {
    "audience": "https://api.anthropic.com",
    "claims": {
      "sub": "107750548402507605206",
      "email": "themis-sandbox-job@cpg-themis-dev.iam.gserviceaccount.com"
    }
  },
  "target": { "type": "service_account", "service_account_id": "svac_01PVfSnzLPaCYDtfb1LQZmD4" },
  "workspace_id": "wrkspc_01LQBHT9sifFeFz3DQiuJKB7",
  "oauth_scope": "workspace:inference",
  "token_lifetime_seconds": 600
}
```

The unique ID is matched as the claim `sub`, which is the form Anthropic's documentation asks for with Google tokens: a
Google `sub` has no stable prefix, so a rule that matched it as a subject prefix with a trailing `*` would admit service
accounts of any project. Google never reissues a unique ID, so the `sub` match fails closed when an account is deleted
and recreated under the same email: the new account gets a new ID and stops matching. The `email` is the readable half
of the pin, and it is only present in the token when the token is fetched with `format=full`. The account must be
user-managed, never a default compute account.

The convert worker's rule, `themis-dev-convert-worker-rule`, differs in its name, in the account it pins
(`themis-convert-worker@cpg-themis-dev.iam.gserviceaccount.com`, with that account's unique ID) and in its svac
(`themis-dev-convert-worker`). Its scope is the same.

**A rule can only be registered against an account that already exists**, because it pins the account's unique ID. Read
it from the stack output, which is the source of truth, or from GCP:

```sh
pulumi stack output sandbox_job_sa_unique_id     # also convert_worker_sa_unique_id
gcloud iam service-accounts describe themis-sandbox-job@<project>.iam.gserviceaccount.com --format='value(uniqueId)'
```

The sandbox job's account is created by the environment's bring-up, so its rule follows it; until then its
`themis:anthropicSandboxJobServiceAccountId` and `themis:anthropicSandboxJobFederationRuleId` keys hold placeholders
([`fresh-environment.md`](fresh-environment.md) §3). The convert worker's account is created by hand and adopted, so its
rule can be registered while the Pulumi change is still in review ([`fresh-environment.md`](fresh-environment.md), §
Adopting a service account created ahead of the program).

### Runtime wiring

Every Path B workload mints its Google ID token from the metadata server with
`audience=https://api.anthropic.com&format=full`
([`themis/clients/anthropic_wif.py`](../../themis/clients/anthropic_wif.py)). The stack carries each workload's svac and
rule as plaintext config, and the workload's component sets them, with the shared `themis:anthropicOrganizationId` and
`themis:anthropicWorkspaceId`, as the four `ANTHROPIC_*` env vars.

**The sandbox job** takes the four from `themis:anthropicSandboxJob*`, and the worker exits at the start of an execution
without any one of them. The worker alone holds the exchanged token. The harness, which runs the agent loop, sends each
model request to a local port that the worker serves, and the worker adds the token as it forwards the request to the
Messages API ([`../design/agent-harness.md`](../design/agent-harness.md#model-access)). A wrong or missing rule is
silent at a deploy, because the first exchange happens at an agent's first model request: the job deploys healthy, and
the failure appears only when an Analysis is created. Before the first Analysis in a new environment, compare
`pulumi stack output sandbox_job_sa_unique_id` with the `sub` that the rule matches. They differ only if the account was
replaced, which `protect` and `retain_on_delete` on its declaration exist to prevent.

**The convert worker** reads the same four env vars at startup (from `themis:anthropicWorker*`), so a revision missing
one fails its startup probe rather than a conversion. It builds an `anthropic.WorkloadIdentityCredentials` per
transcription, with the ID token minted by `google.oauth2.id_token.fetch_id_token`; nothing is written to disk. The
Python SDK reads no credential environment variable when a client is given credentials explicitly, so the worker needs
no `ANTHROPIC_API_KEY` guard. Before the first conversion in a new environment, check that the deployed account is still
the one the rule pins, because a mismatch is silent until the first exchange: the revision deploys healthy and IAM is
correct. Compare `pulumi stack output convert_worker_sa_unique_id` with the rule's `subject_prefix`. They differ only if
the account was replaced, which `protect` and `retain_on_delete` on its declaration exist to prevent.

### Identities of workloads that no longer call the API

The web app and the deploy workflow hold no Anthropic identity: the web app stores a curator's messages in the session
store, and the agent's definition ships in the sandbox job's image, so no deploy step calls Anthropic. The spend monitor
holds none either, because each producer counts its own usage and nothing lists sessions at Anthropic
([`../design/cost-monitoring.md`](../design/cost-monitoring.md)). An environment that registered identities for them
still has the three svacs and their rules. Remove each rule first and then its svac, so that none of the accounts can
exchange a token any more:

| Environment | Svac                        | Svac id                         | Rule                             | Rule id                         |
| ----------- | --------------------------- | ------------------------------- | -------------------------------- | ------------------------------- |
| dev         | `themis-dev-web`            | `svac_01XmjrcCbPooxthkbWn5JcKg` | `themis-dev-web-rule`            | `fdrl_019dmRVVbye6txjip13uQTaj` |
| dev         | `themis-dev-deploy`         | `svac_01AhdNfFYgH3QoMjZWqe1YsR` | `themis-dev-deploy-rule`         | `fdrl_01JczBHeE62jFpt24KzD3oiQ` |
| dev         | `themis-dev-cost-exporter`  | `svac_011Bznb6VLqXPL3gZWjebp5e` | `themis-dev-cost-exporter-rule`  | `fdrl_01DbotnmqhPPYMMyYSWJRnKG` |
| prod        | `themis-prod-web`           | `svac_01PZt4ebM139BEgC6siJ3SdR` | `themis-prod-web-rule`           | `fdrl_016aq62XA92FhCzC83ZQKn74` |
| prod        | `themis-prod-deploy`        | `svac_01StP31ShVgUcHX69cQTwXpa` | `themis-prod-deploy-rule`        | `fdrl_014LT6sFCLSrGYgaZvggdGHq` |
| prod        | `themis-prod-cost-exporter` | `svac_019L24VAP6TDCE3ZUtXM2pTc` | `themis-prod-cost-exporter-rule` | `fdrl_01HbjqUxqUMijVmjADEY4rNr` |

Remove the first two of an environment once it runs a deploy without the web app's Anthropic client and without the
agent step, and the cost exporter's once a deploy has removed the job `themis-cost-exporter`. The cost exporter's rule
is the one rule with the `workspace:developer` scope. Its GCP service account, `themis-cost-exporter@<project>`, is
still declared in the stack, with no grant and with nothing running as it, so removing the rule and the svac is what
ends its reach at Anthropic. What else an environment may still hold at Anthropic from Managed Agents is in
[`self-hosted-sandbox.md`](self-hosted-sandbox.md#what-an-environment-no-longer-needs-at-anthropic).

## Path C: GitHub Actions on the `main` ref

For the doc-gardening agent in `internal-doc-garden.yml`, which runs on `schedule` and `workflow_dispatch`, not
`pull_request`. Its OIDC subject is `repo:populationgenomics/themis-internal:ref:refs/heads/main`, so the Path A rule
rejects it (`400 invalid_grant`). It uses the same svac, `themis-ci`, under a second rule; a svac can carry several
rules, and widening the Path A rule to both subjects would loosen the PR pin.

The rule `themis-ci-main-rule` is the Path A body with two changes: `"name": "themis-ci-main-rule"` and
`"subject_prefix": "repo:populationgenomics/themis-internal:ref:refs/heads/main"`. A `schedule` run always carries this
subject, as does a `workflow_dispatch` on `main`, while a dispatch on any other branch carries a different ref and is
rejected. The workflow passes this rule's id with the Path A values for the org, svac and workspace.

## Verify

A successful exchange returns an `access_token` starting `sk-ant-oat01-`. The failures and their usual causes:

- `400 invalid_grant`: a claim mismatch. For GitHub, the subject's trailing segment (the event or ref); for GCP, the
  `email` claim missing because the token was not fetched with `format=full`, or an account whose unique ID changed. A
  svac that is not a member of the rule's workspace also fails here, at the exchange.
- The exchange succeeds but a later call is `403`: the call needs a wider scope than the rule grants.
