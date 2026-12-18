# infra

Cloud infrastructure for Themis: a Pulumi program (Python), **one stack per environment** (`dev`, `demo` and `prod`),
each its own GCP project. Cloud-only — no application code (that's `apps/`). The same program runs every environment;
all differences live in `Pulumi.<stack>.yaml`.

## Layout

| Path                                  | What                                                                                                                                                                                                                                                   |
| ------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `Pulumi.yaml`                         | Project + Python runtime (uses the repo venv `../.venv`). No `backend:` — state is per-environment (below).                                                                                                                                            |
| `Pulumi.<stack>.yaml`                 | Per-environment config + `gcpkms` secrets provider.                                                                                                                                                                                                    |
| `__main__.py`                         | Entrypoint: read config, compose the modules, export outputs.                                                                                                                                                                                          |
| `themis_infra/baseline.py`            | Enabled GCP services + the shared Artifact Registry, and IAP's service agent, which every IAP-protected resource calls Cloud Run as.                                                                                                                   |
| `themis_infra/web.py`                 | Cloud Run web app with IAP (signing in through the site's OAuth client) + external HTTPS LB, which also routes the operator gRPC paths.                                                                                                                |
| `themis_infra/operator_ingress.py`    | The IAP-enabled load-balancer backend an operator reaches a data-plane gRPC service through from a laptop.                                                                                                                                             |
| `themis_infra/cloud_run.py`           | The run.app URL a service is dialed at and checks its callers' ID-token audience against.                                                                                                                                                              |
| `themis_infra/auth.py`                | The auth data-plane gRPC service (internal-ingress Cloud Run, reading the ACL secret the site owns) + its runtime SA and Cloud SQL IAM DB login; the alert on a rejected ACL.                                                                          |
| `themis_infra/sheaf.py`               | The sheaf data-plane gRPC service (internal and load-balancer ingress), its bucket of repositories, and its runtime SA, an object-user on that bucket.                                                                                                 |
| `themis_infra/sample_metadata.py`     | The sample metadata gRPC service (internal-ingress Cloud Run) over the registry `themis:sampleMetadataBackend` names, and its runtime SA, which the site grants read on its sample registry.                                                           |
| `themis_infra/session_store.py`       | The session store gRPC service (internal-ingress Cloud Run) + its runtime SA and Cloud SQL IAM DB login, which holds the grants on the `session_store` schema.                                                                                         |
| `themis_infra/wake.py`                | What makes the dispatcher ask whether an Analysis needs a worker: the Cloud Tasks queue of wake-ups with its invoker identity, and the Cloud Scheduler sweep with its scheduler identity.                                                              |
| `themis_infra/spliceai2.py`           | The SpliceAI2 model gRPC service (internal-ingress Cloud Run, one L4 GPU, in `themis:spliceai2ModelRegion`), its runtime SA and its GPU quota request.                                                                                                 |
| `themis_infra/sql.py`                 | Cloud SQL (Postgres) instance, IAM database auth, backups + PITR; the app data store.                                                                                                                                                                  |
| `themis_infra/storage.py`             | The durable GCS buckets shared across the data plane: the literature full-text store, the resources bucket.                                                                                                                                            |
| `themis_infra/convert.py`             | The on-demand full-text conversion lane: the Cloud Tasks queue, the pushed convert worker (Cloud Run), and the task invoker identity.                                                                                                                  |
| `themis_infra/cost.py`                | The workspace-spend monitor: the dashboard, the alert policies and the morning report, which read the spend metrics that the producers export. Also the service account `themis-cost-exporter`, which nothing uses, declared without a deletion guard. |
| `themis_infra/ci_telemetry.py`        | The metrics-writer identity the repository's Claude Code workflows federate into, to report each run's token usage and cost.                                                                                                                           |
| `themis_infra/cost_metrics.py`        | The spend metrics' vocabulary as the queries read it — names and labels — held to the producers' by a contract test.                                                                                                                                   |
| `themis_infra/cost_prices.py`         | The list-price table the queries price tokens with, rendered into PromQL as literal multipliers; a model absent here pages as unpriced rather than pricing at zero.                                                                                    |
| `themis_infra/claude_code_metrics.py` | The metrics Claude Code writes from CI, as the queries read them: Claude Code's two counter names (Anthropic's vocabulary, so no contract test) and the resource label the workflow's name arrives as.                                                 |
| `themis_infra/cost_promql.py`         | PromQL over the spend metrics: selectors (UTF-8 quoted where a name has dots), the increase of each counter, the request tokens priced by the table for one producer (by its `job`) or for all, the guarded workspace total, cents to dollars.         |
| `themis_infra/cost_dashboard.py`      | The spend dashboard: a workspace section over every producer, then one section each for the agent, the convert worker and CI (Claude Code).                                                                                                            |
| `themis_infra/cost_alerts.py`         | The spend alerts: the Slack notification channel, the spike policy (PromQL over the workspace total) and the unpriced-usage policy.                                                                                                                    |
| `themis_infra/cost_report.py`         | The morning spend report: a viewer-only Cloud Run Job on a daily Sydney schedule, the Slack bot-token secret it posts with, and its PromQL rendered as the JSON it reads.                                                                              |
| `themis_infra/screenshots.py`         | The public-read PR review screenshot bucket (get-without-list, so it is not enumerable).                                                                                                                                                               |
| `themis_infra/secrets.py`             | Secret Manager secrets sourced from encrypted config, and the container env that reads one.                                                                                                                                                            |
| `themis_infra/ingest.py`              | The litcache ingestion runtime SA (Dataflow worker) + its data-plane grants. Running a pass: [`reingest-literature-seed-corpus.md`](../docs/runbooks/reingest-literature-seed-corpus.md).                                                              |
| `themis_infra/sandbox.py`             | Self-hosted sandbox: the session-token KMS key, the dispatcher service (internal ingress) and the sandbox Cloud Run Job, whose SA is the GCP side of the agent's Anthropic WIF identity.                                                               |
| `themis_infra/clu.py`                 | The impersonated identity a person calls a backend service as, and the group permitted to impersonate it.                                                                                                                                              |
| `themis_infra/grants.py`              | Every IAM grant, as a named capability: one component per ability, its docstring saying what the holder can do (`docs/design/deployment.md` § Grants are capabilities).                                                                                |
| `themis_infra/deploy_iam.py`          | The CI deploy SA's identity; its project roles are `grants.DeployAccountBuilder`.                                                                                                                                                                      |
| `bootstrap/bootstrap.sh`              | One-time substrate setup (below). Run locally, never CI.                                                                                                                                                                                               |

Audit arrives as a sibling module under `themis_infra/`, composed in `__main__.py` — still one `pulumi up`.

## Storage

The literature **full-text store** (per-paper PDFs/XML, derived markdown, figures, knowledge units —
`docs/design/literature-evidence-layer.md`) lives in a per-environment GCS bucket, `gs://cpg-themis-<env>-fulltext`. It
is the durable source of truth; Cloud SQL is a rebuildable projection of it. Named for its content (full text): it never
expires live objects (so not the design doc's "cache"), and stays distinct from the 37M abstract *corpus* (in Cloud SQL,
not a bucket). Policy:

- **Private** — uniform bucket-level access + enforced public-access prevention (it holds copyrighted source PDFs).
- **Versioned, 30-day window; soft delete off** — recovery is object versioning: a superseded (noncurrent) version is
  kept 30 days for accidental delete/overwrite recovery, then GC'd by a lifecycle rule. Soft delete (GCS's default 7-day
  guard) is explicitly disabled, because its window can't be overridden — already-soft-deleted objects ride out the full
  window regardless of policy, trapping a *deliberate* reclaim — whereas versioning lets an intentional
  `gcloud storage rm --all-versions` reclaim immediately. Live content is never auto-expired; this bounds only the
  version history.
- **Autoclass (terminal Archive)** — GCS moves cold objects toward Archive and back to Standard on read, with no
  retrieval/early-deletion fees; the store is large and read-rarely after ingestion, so this minimises idle storage
  cost.

The bucket carries no CORS rule, because no browser reads it: the web app reads a paper's objects from it and serves the
bytes itself.

Deletion is a safeguard, not a lock: `force_destroy` is False so `pulumi destroy` won't drop a non-empty bucket, but
intentional removal — a copyright takedown, a retraction — is always available manually (`gcloud storage rm`, or
empty-then-destroy).

The sheaf service's **repository** bucket, `gs://cpg-themis-<env>-sheaf-repositories`, carries the same policy —
versioned with the same 30-day noncurrent window, soft delete off, Autoclass to Archive — and no age-based delete rule.
The constraint is the sheaf repository it holds ([`docs/design/sheaf.md`](../docs/design/sheaf.md)): packfiles are
written once and never rewritten, so a rule that deletes by age would remove a long-lived repository's base pack while
the ref document still names it, whereas a noncurrent-age rule cannot touch a pack, since a pack never has a noncurrent
generation. Nothing in that design deletes, so what accumulates sinks to Archive rather than being reclaimed. It carries
no CORS rule: the workbench's browser downloads packs from the web service, which relays the sheaf service for them
([`docs/design/workbench-workspace.md`](../docs/design/workbench-workspace.md)).

The **PR review screenshot** bucket, `gs://cpg-themis-dev-pr-screenshots`, is the one exception to that private policy
and the only bucket in the project that permits public access: GitHub renders a PR-body image through its Camo proxy,
which fetches the origin anonymously, so the read is necessarily unauthenticated
([`docs/design/pr-screenshots.md`](../docs/design/pr-screenshots.md)). `allUsers` holds
`roles/storage.legacyObjectReader` — `storage.objects.get` and nothing else — so an object is fetchable by exact name
but the bucket is not enumerable; the `themis-pr-screenshot-writers` group (`themis:prScreenshotWriterGroup`) holds
`objectAdmin` so an uploader can also retract, and a developer's own `gcloud` ADC is the writer. Objects are
`<sha256>.png`, kept forever, Autoclass-tiered, with soft delete off so a takedown is immediate. A stack only gets a
bucket if it sets `themis:enablePrScreenshotBucket` — screenshots are of the fixture UI, so no other environment has a
reason to expose a public one.

**Supplied papers** — records the open-access archive does not serve, obtained through a human's institutional access —
have no store of their own. A deposit is an ordinary litcache paper in the full-text bucket: the PDF as its source
(upload kind, institution-captured access), the standard OCR rendering as its markdown, so nothing downstream treats it
as a special case. Its recovery path is not the version history but the mirror the PDFs live in, outside any repo — the
deposit tool re-runs over it and rebuilds whatever the bucket lost
([`supplied-papers.md`](../docs/design/supplied-papers.md)).

The **resources** bucket, `gs://cpg-themis-<env>-resources`, holds the reference data the Project's services and
pipelines share: public upstream mirrors and the artifacts derived from them. One dataset per top-level prefix
(`gs://<bucket>/<dataset>/...`) — `gene-disease/` for the dumps the weekly refresh job writes and the evidence service
loads at startup, `panelapp-australia/` for the PanelApp Australia snapshots the same job writes — each with its own
provenance and its own writer, who alone holds `objectAdmin` on the bucket. It is unversioned with soft delete at the
GCS default: nearly every object is re-derivable from a pinned upstream, so the cost of losing one is a re-run. The
weekly PanelApp Australia snapshots are the exception: PanelApp serves its current state only, so a snapshot of an
earlier week cannot be crawled again. Autoclass tiers to Nearline rather than Archive, because a cold read is on a
service cold start or a fresh pipeline machine, where Archive retrieval fees would land on the critical path. It carries
no CORS rule, because no browser reads it: the web app reads the reference genome from it and serves the bytes itself.

The litcache **scratch** bucket, `gs://cpg-themis-<env>-litcache-scratch`, is the seed ingestion's working space:
Dataflow's staging and temp files for every run, and a staged rehearsal's copied seed and output
([`reingest-literature-seed-corpus.md`](../docs/runbooks/reingest-literature-seed-corpus.md)). Nothing in it is kept
past a run's review, so a lifecycle rule deletes every object seven days after it is written. It is private,
unversioned, and keeps the GCS-default soft delete. `themis-ingest` holds `objectUser` on it, granted in
`themis_infra/ingest.py`, because the Dataflow workers read the staged job files and write, list and delete temp files
themselves.

A bucket per storage *policy*, not per dataset: the properties above — public access, versioning, retention, storage
class — are bucket-level and can't be prefix-scoped, so datasets share a bucket exactly when they want the same answers
to all of them, and the parquet/audit consumers the design anticipates want different ones. The full-text store's
ingestion runtime holds its read/write grant in `themis_infra/ingest.py`; the readers' are in `themis_infra/evidence.py`
(the service) and `__main__.py` (the BFF, which reads a paper's objects and serves them). In dev, operators use their
own IAM-gated `gcloud` ADC.

## Deletion guards

Guarded only where loss is unrecoverable or externally bound (`protect`, plus `retain_on_delete` where dropping the
declaration must leave the resource standing):

- The reserved load-balancer IP: DNS points at it.
- The Cloud SQL instance and its database.
- The sandbox-job and convert-worker SAs, whose never-reissued `unique_id`s their Anthropic WIF rules pin.

Buckets rely on the non-empty refusal above.

Cloud Run services and jobs set `deletion_protection=False` explicitly: the provider defaults it to true, and it is a
state-side flag rather than a GCP setting, so only a program that still declares the resource can clear it. A service
dropped from the program is therefore undeletable, and one failed delete aborts the whole update — blocking every later
deploy, not just its own.

## Two tiers: bootstrap vs program

- **`bootstrap.sh`** creates only what Pulumi itself needs to already exist: the per-environment state bucket, the KMS
  key for the secrets provider, the GitHub WIF pool + the deploy/preview service accounts, and baseline network
  hardening (drops the default VPC and its permissive firewall rules). Run once per environment by an operator with
  Owner. Idempotent.
- **The Pulumi program** is everything else, in one `pulumi up`.

## State and secrets

- **State is isolated per environment** — `gs://cpg-themis-<env>-pulumi-state`, each in its own project. `Pulumi.yaml`
  has no `backend:` (it's shared across stacks); the backend is selected per environment instead: CI passes
  `--cloud-url`, locally `pulumi login gs://cpg-themis-dev-pulumi-state`.
- **Secrets** use the `gcpkms` provider (per-stack KMS key): the value goes in encrypted stack config
  (`pulumi config set --secret themis:<key>`), the program reads it with `config.require_secret(...)`, and — for a
  runtime credential — provisions it into Secret Manager (`themis_infra/secrets.py`) so the workload reads it there, not
  from Pulumi config: `themis:semanticScholarApiKey` → the `semantic-scholar-api-key` secret, say, or
  `themis:openalexApiKey` → `openalex-api-key`, which Cloud Run mounts into the evidence service and the Dataflow ingest
  workers read directly (`themis/litcache/openalex_key.py`). A confidential value that is no credential takes the same
  path: `themis:anthropicAgentModelIds`, a JSON list of the ids of the models the deployment offers with the default
  model first, becomes the `anthropic-agent-model-ids` secret. The program checks the list's form
  (`themis_infra/model_ids.py`), so a malformed one fails a preview. Cloud Run mounts its latest version into the web
  service, and the service's template also carries the version's number as a plain value, so a changed list rolls a web
  revision. The sandbox job reads the same secret, and each execution reads the latest version as it starts. The
  commands that change the list are in [`self-hosted-sandbox.md`](../docs/runbooks/self-hosted-sandbox.md) ("Changing
  the offered models"). The IAP OAuth client's `themis:iapOauthClientSecret` is no runtime credential: the program hands
  it to IAP's settings, and no workload reads it. A credential a Google-managed service also holds for us — the Slack
  bot token, `themis:slackBotToken`, behind the spend alerts' notification channel — goes to that resource's sensitive
  field directly as well as into Secret Manager (`slack-bot-token`), which the morning report Job reads
  (`themis_infra/cost_report.py`). A setting that describes the site's systems is no credential and stays plain config:
  the sample registry's address, the audience of the identity tokens the sample metadata service presents to it, and the
  two naming templates (`themis:sampleMetadataMetamistUrl`, `themis:sampleMetadataMetamistAudience`,
  `themis:sampleMetadataRegistryProjectTemplate`, `themis:datasetStorageTemplate`). Each reaches the workloads that read
  it as a plain environment value, and the program checks its form, so a malformed one fails a preview.

## Config

Per-environment, in `Pulumi.<stack>.yaml`. The `config.require*` calls at the top of `__main__.py` are the list of what
the program reads — a missing key fails `pulumi up`; `Pulumi.dev.yaml` is the worked example of every one. Two things
that list cannot express:

- The sandbox job's `themis:anthropicSandboxJobServiceAccountId` / `…FederationRuleId` name a registration that can only
  follow an account the stack itself creates, so a fresh environment holds placeholders for them until its first `up`
  ([`fresh-environment.md`](../docs/runbooks/fresh-environment.md) §3).

The deployed image is a per-run input, not committed config: set `THEMIS_WEB_IMAGE` (env var) to deploy a specific image
(`deploy.yml` sets the freshly-pushed ref). With no override the program pins to the service's live image, so a preview
shows no spurious diff — except on a first bring-up, when no live service exists yet and the override is required.

## Lifecycle (a fresh environment)

[`docs/runbooks/fresh-environment.md`](../docs/runbooks/fresh-environment.md) owns the commands. The shape:

1. `bootstrap.sh`, once, by an operator with Owner.
1. First bring-up, against a placeholder image and placeholder values for the config the stack itself produces — that
   one `up` creates the registry and brings the edge up.
1. Set the values that now exist (§3) and `up` again; hand the LB IP to IT for the A record.
1. Thereafter CI owns deploys: PRs get a read-only `pulumi preview` comment (`preview.yml`); `deploy.yml` builds the
   images and runs `pulumi up` when the `deployed/<env>` branch is pushed, or when dispatched on `main`. A merge to
   `main` deploys `prod` and no other environment — see [`docs/design/deployment.md`](../docs/design/deployment.md).

## Adding an environment

Run `PROJECT=cpg-themis-prod infra/bootstrap/bootstrap.sh` first — it creates the state bucket and the KMS key the
stack's secrets are encrypted to. Then copy `Pulumi.dev.yaml` to `Pulumi.prod.yaml` and replace every value, including
`secretsprovider`. The `secure:` entries and `encryptedkey` don't carry over: they are wrapped to dev's key, so re-set
each secret against the new stack (`pulumi config set --secret themis:<key>`). The sandbox job's
`themis:anthropicSandboxJobServiceAccountId` / `…FederationRuleId` must not be copied at all: the real values only exist
after the first `up`, and a copied rule is pinned to another environment's service account, so the sandbox job deploys
healthy and every model request of an agent is refused at the token exchange. Every other Anthropic-side id except
`themis:anthropicOrganizationId` belongs to dev's workspace and must not be copied either, because each environment has
its own workspace ([`infrastructure.md`](../docs/design/infrastructure.md)): `themis:anthropicWorkspaceId` and
`themis:anthropicWorkerServiceAccountId`. Three are quiet instead, deploying clean onto a wrong outcome:
`themis:enablePrScreenshotBucket`, because a copied `true` creates a world-readable bucket in an environment that has no
review workflow to justify one; `themis:cluDerivesSessionTokens`, because a copied `true` lets whoever can impersonate
`themis-clu` act as any live session in an environment whose sessions may be real; and
`themis:anthropicWorkerFederationRuleId`, whose rule is pinned to another environment's service account, so the convert
worker deploys healthy and fails only when it first tries to transcribe. `themis:iapOauthClientId` (with its secret)
names the OAuth client IAP signs people in through for one deployment, and each environment has its own.
`themis:aclSecret` names the secret the site creates in the deployment's project and writes the ACL into
([`access-control.md`](../docs/runbooks/access-control.md)); the site grants the auth service's account read on it, the
sandbox job's and the web app's accounts read on the datasets, and the sample metadata service's account read on its
sample registry, so a new environment's first `up` deploys those accounts alone. The registry's address and token
audience are the site's and plain config, as are the two naming templates, which differ with the tier of each dataset
the environment reads. The full sequence is [`fresh-environment.md`](../docs/runbooks/fresh-environment.md).

## Local development

`uv sync --group infra` populates `../.venv` (the venv Pulumi runs the program in). Then
`pulumi login gs://cpg-themis-<env>-pulumi-state` and `pulumi preview`. With no `THEMIS_WEB_IMAGE` override the program
pins to the service's live image (the resolution `preview.yml` relies on), so a plain preview shows no spurious image
diff. Set `THEMIS_WEB_IMAGE` only to preview a specific image.

Local operations use your own `gcloud` ADC (`gcloud auth application-default login`), IAM-gated.
