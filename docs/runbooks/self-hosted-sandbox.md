# Runbook: self-hosted sandbox

Manual steps around the Pulumi-managed sandbox ([`sandbox-worker.md`](../design/sandbox-worker.md),
[`session-store.md`](../design/session-store.md)). The infra (`infra/themis_infra/sandbox.py`, `session_store.py`,
`wake.py`) and the images (`deploy.yml`) reach the environment on a deploy, which is a push of `deployed/<env>` or a
dispatch on `main`. The steps below are the ones Pulumi cannot do, and the checks that follow them.

## One-time setup (per environment)

1. **Register the sandbox job's Anthropic identity.** The worker forwards the agent's model requests to the Messages API
   as the job's account, `themis-sandbox-job`, so an org admin registers a svac for that account in the environment's
   workspace (`themis-<env>`) and a federation rule with the `workspace:inference` scope
   ([`claude-api-wif.md`](claude-api-wif.md), Path B). The rule pins the account's unique id:

   ```sh
   cd infra && pulumi stack output --stack dev sandbox_job_sa_unique_id
   ```

1. **Set the two ids** and deploy. Both are plain config, and both read `placeholder` in a stack whose identity is not
   registered. With a placeholder a deploy still succeeds, and every model request of an agent is refused at the token
   exchange.

   ```sh
   cd infra
   pulumi config set --stack dev themis:anthropicSandboxJobServiceAccountId svac_...
   pulumi config set --stack dev themis:anthropicSandboxJobFederationRuleId fdrl_...
   ```

1. **Set the offered models**, `themis:anthropicAgentModelIds` (see "Changing the offered models" below).

Nothing else is created at Anthropic. The agent's definition is files in the sandbox job's image: the system text under
`agents/system/`, the tool declarations, and the skills under `agents/skills/`
([`agent-runtime.md`](../design/agent-runtime.md)). An Analysis's transcript is in the session store.

## Projects and members

Which Projects exist, and who works on each, comes from the deployment's ACL, which the site writes
([`access-control.md`](access-control.md)). A person is not admitted and cannot create an Analysis until the ACL lists
them as a manager or curator of a Project, so ask the site for a Project before the smoke test below. The ACL names
people, so its contents never enter this repo.

## Operations

- **End-to-end smoke**: with a Project you are a member of (above), create one Analysis (BFF
  `POST /api/rpc/themis.workbench.rpc.Workbench/CreateAnalysis`) whose kickoff message drives both data-plane legs: a
  `hello` code-mode call plus a `/workspace/working_document.md` write embedding the returned `greeting`, `analysis_id`,
  and `project_id`. A well-formed document (one `#` title, non-empty) carrying the binding ids the session token
  resolved to is the proof signal that the forward leg and working-document persistence both work. The run also proves
  the path to a worker: the session store enqueued a wake-up, the dispatcher started an execution, and the worker took
  the writer lease and reached the model.

- **An Analysis that gets no worker**: the alert "Themis: an Analysis is waiting for a worker" opens when an Analysis
  has had work and no worker for longer than a healthy restart takes, and the alert "Themis: the sweep for waiting
  Analyses reports nothing" opens when the sweep has stopped reporting
  ([`infrastructure.md`](../design/infrastructure.md#alerting)). The first alert's page links the failed executions and
  the dispatcher's logs, and the second alert's page links the logs of the dispatcher and of the session store. Three
  checks tell which step of the path stopped:

  ```sh
  # The sweep: when Cloud Scheduler last called the dispatcher, and with what status.
  gcloud scheduler jobs describe themis-session-sweep --location australia-southeast1 --project <project>
  # Wake-ups that were not delivered yet: a task that stays here is being retried.
  gcloud tasks list --queue themis-wake-ups --location australia-southeast1 --project <project>
  # A sweep by hand, which asks about every Analysis that has work and no worker.
  gcloud scheduler jobs run themis-session-sweep --location australia-southeast1 --project <project>
  ```

  Metrics Explorer shows what each sweep found under `themis_sessions_waiting` and
  `themis_sessions_oldest_wait_seconds`. The session store starts no further execution for an Analysis after a few
  starts without progress, and a new message from its curator starts that count over
  ([`session-store.md`](../design/session-store.md#starts-that-keep-failing)).

- **Updating the agent**: edit its system text under `agents/system/`, its tool declarations or a skill under
  `agents/skills/<directory>`, and deploy. The definition is built into the sandbox job's image from the deployed
  commit, so pushing `deployed/dev` is how a change reaches the agent. An execution keeps the image it started with, so
  a run that is under way finishes on the earlier definition, and the next execution of the same Analysis continues the
  stored conversation under the new one ([`deployment.md`](../design/deployment.md#the-order-inside-a-deploy)). Each run
  records the commit of its image and the digests of its skills.

- **Adding a skill**: write its files under a new `agents/skills/<directory>` and deploy. A skill has no id and nothing
  is registered for it in a workspace.

- **Changing the offered models**: the stack's `themis:anthropicAgentModelIds` is one encrypted value, a JSON list of
  model ids such as `["model-a","model-b"]`. Every entry is an id with no whitespace around it, and no id appears twice.
  The list holds the models that the deployment offers, and its first entry is the default. Set the whole new list, then
  commit the stack file and deploy:

  ```sh
  cd infra
  pulumi config get --stack dev themis:anthropicAgentModelIds            # prints the current list
  pulumi config set --stack dev --secret themis:anthropicAgentModelIds   # prompts for the new one
  ```

  `pulumi up` writes the list as a new version of the `anthropic-agent-model-ids` secret and rolls a revision of the web
  service. Every instance of the web service reads the secret's latest version as it starts, so an earlier revision that
  traffic is shifted back to reads the current list too, and to bring an earlier list back you set it again. Every
  execution of the sandbox job reads the latest version as it starts, so the first execution after the deploy runs on
  the new list. The ids are confidential, so keep them out of tracked files, pull requests and shared logs
  ([`deployment.md`](../design/deployment.md#state-secrets-and-confidential-configuration)).

## What an environment no longer needs at Anthropic

An environment that ran its agent on Managed Agents holds resources in its workspace that no workload uses:

- The webhook endpoint at `https://<domain>/webhooks/anthropic`. The path now reaches the web app, whose IAP refuses the
  delivery, and Anthropic disables an endpoint after about 20 failed deliveries. Delete the endpoint in the Console.
- The environment key (`sk-ant-oat01-…`) of the self-hosted environment. Delete it in the Console.
- The agent, its custom skills and the self-hosted environment. Nothing opens a session against them.
- The svacs and federation rules of the web app, of the deploy workflow and of the cost exporter, which
  [`claude-api-wif.md`](claude-api-wif.md#identities-of-workloads-that-no-longer-call-the-api) lists with their ids.

The sessions that Anthropic hosts for earlier Analyses stay in the workspace, and nothing reads them. The spend monitor
counts the agent's tokens in the sandbox job ([`cost-monitoring.md`](../design/cost-monitoring.md)).

The stack no longer reads these values, and a stack file that still holds one can drop it: `themis:anthropicAgentId`,
`themis:anthropicSkillIds`, `themis:anthropicEnvironmentId`, `themis:anthropicEnvironmentKey`,
`themis:anthropicWebhookSigningKey`, the web app's `themis:anthropicServiceAccountId` and
`themis:anthropicFederationRuleId`, `themis:anthropicDeployServiceAccountId` and
`themis:anthropicDeployFederationRuleId`, the cost exporter's `themis:anthropicCostExporterServiceAccountId` and
`themis:anthropicCostExporterFederationRuleId`, and `themis:costFreshnessMinutes`. The secrets
`anthropic-environment-key` and `anthropic-webhook-signing-key` leave Secret Manager with the deploy that drops them
from the program.
