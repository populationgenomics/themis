"""Themis infrastructure entrypoint — one `pulumi up` per environment.

Reads the active stack's config and composes the per-concern modules. Every
environment runs this same program; all differences live in
`Pulumi.<stack>.yaml`. See README.md.
"""

from __future__ import annotations

import os
from collections.abc import Callable

import pulumi
import pulumi_gcp as gcp

from themis_infra import (
    alerts,
    audit,
    auth,
    baseline,
    ci_telemetry,
    cloud_run,
    clu,
    convert,
    cost,
    cost_alerts,
    cost_dashboard,
    cost_report,
    deploy_iam,
    evidence,
    grants,
    hello,
    ingest,
    ingest_network,
    model_ids,
    naming_templates,
    operator_ingress,
    ping,
    reference,
    sample_metadata,
    sandbox,
    screenshots,
    secrets,
    services_network,
    session_store,
    sheaf,
    spliceai2,
    sql,
    storage,
    web,
)

_CONVERT_WORKER_IMAGE_ENV = 'THEMIS_CONVERT_WORKER_IMAGE'
_WEB_IMAGE_ENV = 'THEMIS_WEB_IMAGE'
_AUTH_IMAGE_ENV = 'THEMIS_AUTH_IMAGE'
_HELLO_IMAGE_ENV = 'THEMIS_HELLO_IMAGE'
_GENE_DISEASE_REFRESH_IMAGE_ENV = 'THEMIS_GENE_DISEASE_REFRESH_IMAGE'
_REFERENCE_BUILD_IMAGE_ENV = 'THEMIS_REFERENCE_BUILD_IMAGE'
_DISPATCHER_IMAGE_ENV = 'THEMIS_DISPATCHER_IMAGE'
_SANDBOX_WORKER_IMAGE_ENV = 'THEMIS_SANDBOX_WORKER_IMAGE'
_EVIDENCE_IMAGE_ENV = 'THEMIS_EVIDENCE_IMAGE'
_SHEAF_IMAGE_ENV = 'THEMIS_SHEAF_IMAGE'
_SESSION_STORE_IMAGE_ENV = 'THEMIS_SESSION_STORE_IMAGE'
_SAMPLE_METADATA_IMAGE_ENV = 'THEMIS_SAMPLE_METADATA_IMAGE'
_SPLICEAI2_MODEL_IMAGE_ENV = 'THEMIS_SPLICEAI2_MODEL_IMAGE'
_COST_EXPORTER_IMAGE_ENV = 'THEMIS_COST_EXPORTER_IMAGE'
# Sized comfortably above worst-case poll→ack (§5): the reclaim clock starts at the dispatcher's poll, so
# it must cover Job cold-start + Direct VPC egress cold-connect (§8, "a minute or more") + restore (up to
# the 180 s startup-probe window) — a booting item is then never reclaimed mid-restore and double-spawned.
# The cost of a wider window is that a genuinely failed spawn takes this long to become re-pollable.
_RECLAIM_OLDER_THAN_MS = 600_000
# Caps the whole session execution: a classification with the literature sweep and the reviewer thread runs for hours.
# Above the run-review deadline and the three interrupt graces after it (tools/run_review): a run interrupted at the
# deadline ends its turn and pushes before the task is stopped.
_TASK_TIMEOUT_SECONDS = 18000

config = pulumi.Config()
gcp_config = pulumi.Config('gcp')

project = gcp_config.require('project')
region = gcp_config.require('region')
domain = config.require('domain')
# The OAuth client IAP signs people in through (docs/runbooks/access-control.md): created by hand with an External
# consent screen, so its id is plain config and its secret encrypted config.
iap_oauth_client_id = config.require('iapOauthClientId')
iap_oauth_client_secret = config.require_secret('iapOauthClientSecret')
# The secret the site writes the ACL into (docs/design/access-control.md), and how long the auth service trusts its
# last good copy while no new one loads.
acl_secret = config.require('aclSecret')
acl_staleness_limit_seconds = config.require_int('aclStalenessLimitSeconds')
# Whether this environment hosts the public-read PR review screenshot bucket. Required, not
# defaulted: a stack must decide, so no environment inherits a public bucket by omission.
enable_pr_screenshot_bucket = config.require_bool('enablePrScreenshotBucket')
# Third-party ingestion key (no keyless/WIF path); the value is encrypted stack
# config. Provisioned into Secret Manager below; its runtime reader lands later.
semantic_scholar_api_key = config.require_secret('semanticScholarApiKey')
# The OpenAlex API key every litcache lookup of a work sends; encrypted stack config, provisioned into Secret
# Manager below and read by the evidence service and the Dataflow ingest workers.
openalex_api_key = config.require_secret('openalexApiKey')
# Anthropic worker credential for the self-hosted sandbox; encrypted stack config.
anthropic_environment_key = config.require_secret('anthropicEnvironmentKey')
# The webhook signing key (whsec_, encrypted config) the dispatcher verifies deliveries against, and the
# self-hosted environment id.
anthropic_webhook_signing_key = config.require_secret('anthropicWebhookSigningKey')
anthropic_environment_id = config.require('anthropicEnvironmentId')
anthropic_agent_id = config.require('anthropicAgentId')
# Each custom skill directory under agents/skills/ to its skill in this stack's workspace; `tools.agents` checks the
# ids against the declaration when it applies them from the exported output.
anthropic_skill_ids = config.require_object('anthropicSkillIds')
# The ids of the models the deployment offers for an Analysis, as one JSON list with the agent's own model first.
# Confidential config, so encrypted here and never in plain text: `tools.agents` applies the declaration with the
# first from the exported output, and the web service reads the list from Secret Manager. A malformed list fails here.
anthropic_agent_model_ids = config.require_secret('anthropicAgentModelIds').apply(model_ids.checked)
# Anthropic Managed-Agents WIF (Path B) identifiers — plaintext, not credentials
# (docs/runbooks/claude-api-wif.md); the web app (the client) presents these.
anthropic_federation_rule_id = config.require('anthropicFederationRuleId')
anthropic_organization_id = config.require('anthropicOrganizationId')
anthropic_service_account_id = config.require('anthropicServiceAccountId')
anthropic_workspace_id = config.require('anthropicWorkspaceId')
# The convert worker's own Path B identifiers — its own svac + rule, pinned to the worker's runtime
# SA; the org and workspace above are shared.
anthropic_worker_federation_rule_id = config.require('anthropicWorkerFederationRuleId')
anthropic_worker_service_account_id = config.require('anthropicWorkerServiceAccountId')
# The cost exporter's own Path B identifiers, likewise pinned to its runtime SA. On a fresh environment,
# placeholders until the org-admin registration, which can only follow the deploy that mints that SA
# (docs/runbooks/fresh-environment.md §3).
anthropic_cost_exporter_federation_rule_id = config.require('anthropicCostExporterFederationRuleId')
anthropic_cost_exporter_service_account_id = config.require('anthropicCostExporterServiceAccountId')
# The deploy's own Path B identifiers, pinned to the bootstrap-created deploy SA: the deploy workflow applies the
# agent's declaration under them after the stack.
anthropic_deploy_federation_rule_id = config.require('anthropicDeployFederationRuleId')
anthropic_deploy_service_account_id = config.require('anthropicDeployServiceAccountId')
# The spend monitor's Slack channel — by name for the alerts' notification channel, by id for the report's file
# uploads — the bot token of the Slack app that posts to it (encrypted config), and the alert tuning the design
# leaves to the stack (docs/design/cost-monitoring.md).
slack_channel = config.require('slackChannel')
slack_channel_id = config.require('slackChannelId')
slack_bot_token = config.require_secret('slackBotToken')
# The operational alerts' Slack channel, by name; the same app posts there (docs/design/infrastructure.md, Alerting).
alerts_slack_channel = config.require('alertsSlackChannel')
cost_spike_alert_cents = config.require_int('costSpikeAlertCents')
cost_spike_window_minutes = config.require_int('costSpikeWindowMinutes')
cost_freshness_minutes = config.require_int('costFreshnessMinutes')
# The project's numeric id: part of the IAP-JWT audience the web app verifies, and of the IAP settings' name.
project_number = gcp.organizations.get_project(project_id=project).number
# May impersonate the themis-clu account to call a backend service by hand. The group + roster live
# in cpg-infrastructure-private; this is the principal only (no PII).
clu_group = config.require('cluGroup')
# Whether themis-clu may derive the bearer of any live session (grants.SessionBearerDeriver). Required,
# not defaulted: a stack must decide, so no environment hands a human that reach by omission.
clu_derives_session_tokens = config.require_bool('cluDerivesSessionTokens')
# The fraction of requests the web tier and the services behind it trace to Cloud Trace, one decision per
# trace (themis/telemetry/tracing.py). Required, not defaulted: tracing is billed per span, so a stack decides.
trace_sample_ratio = config.require_float('traceSampleRatio')
# Whether the full-text sweep runs on its schedule. Required, not defaulted: a pass can ask for paid transcriptions
# across the whole corpus, so a stack decides.
work_sweep_scheduled = config.require_bool('workSweepScheduled')
# Whether the CI telemetry account exists (ci_telemetry.py). Required, not defaulted: any run of the repository may take
# it, so a stack decides whether to offer one.
ci_telemetry_enabled = config.require_bool('enableCiTelemetry')
# The Cloud SQL instance's machine tier, its availability and when it may restart for maintenance. Required, not
# defaulted: they set the environment's cost and how it fails, so a stack decides.
sql_tier = config.require('sqlTier')
sql_availability_type = config.require('sqlAvailabilityType')
sql_maintenance_window = sql.parse_maintenance_window(config.require('sqlMaintenanceWindow'))
# Which sample registry the sample metadata service reads, and that backend's settings (docs/design/family-data.md):
# for the site's Metamist its address, the audience its identity tokens are minted for and the site's rule for naming
# a Project in it; for the fixture its seed. Plaintext, not credentials. `registry_from_config` reads the keys:
# `sampleMetadataBackend`, then `sampleMetadataMetamistUrl`, `sampleMetadataMetamistAudience` and
# `sampleMetadataRegistryProjectTemplate`, or `sampleMetadataFixture`.
sample_metadata_registry = sample_metadata.registry_from_config(config.require)
# The site's rule for naming the storage of a Project's dataset, `gs://…{project}…`: the sandbox worker reads a
# session's files by it, and the web service serves a family's aligned reads by it.
dataset_storage_template = naming_templates.DatasetStorageTemplate(config.require('datasetStorageTemplate'))
# Instances kept warm and instance caps. Each instance of the auth service and the web app pools its own Cloud SQL
# connections and each evidence instance opens one per worker thread, so their caps together must fit the tier's
# connection limit. Required, not defaulted: both trade cost against latency or capacity, so a stack decides.
auth_min_instances = config.require_int('authMinInstances')
auth_max_instances = config.require_int('authMaxInstances')
web_min_instances = config.require_int('webMinInstances')
web_max_instances = config.require_int('webMaxInstances')
evidence_max_instances = config.require_int('evidenceMaxInstances')
# The region the SpliceAI2 model runs in, which is not the environment's (spliceai2.py).
spliceai2_model_region = config.require('spliceai2ModelRegion')
quota_contact_email = config.require('quotaContactEmail')
cloud_run.check_instance_counts(
    min_key='themis:authMinInstances',
    min_instances=auth_min_instances,
    max_key='themis:authMaxInstances',
    max_instances=auth_max_instances,
)
cloud_run.check_instance_counts(
    min_key='themis:webMinInstances',
    min_instances=web_min_instances,
    max_key='themis:webMaxInstances',
    max_instances=web_max_instances,
)
cloud_run.check_instance_counts(max_key='themis:evidenceMaxInstances', max_instances=evidence_max_instances)
if not 0 <= trace_sample_ratio <= 1:
    raise ValueError(f'themis:traceSampleRatio must be from 0 to 1, got {trace_sample_ratio}')


def _image(env_var: str, live: Callable[[], str]) -> str:
    """The image to deploy for a Cloud Run container (a service, or a job container).

    An explicit override wins: `deploy.yml` sets the freshly-pushed ref, and a
    first bring-up passes `gcr.io/cloudrun/hello`. With no override — a PR
    `pulumi preview`, or a steady-state `up` — read the resource's live image so
    the plan shows no spurious image change. Reading the live image requires the
    resource to already exist, so a first bring-up must pass the override; a
    preview of a PR that adds the resource plans it with the bring-up image.
    """
    return os.environ.get(env_var) or live()


# What `deploy.yml` overrides on the first bring-up of a Cloud Run resource.
_BRING_UP_IMAGE = 'gcr.io/cloudrun/hello'


def _absent_in_preview(path: str, error: Exception) -> bool:
    """Whether `error` says the Cloud Run resource at `path` does not exist yet, in a preview."""
    return pulumi.runtime.is_dry_run() and f'{path} not found' in str(error)


def _live_service_image(service_name: str, *, location: str) -> str:
    """The image the service runs, read at the region the service is in; its registry is the environment's."""
    try:
        service = gcp.cloudrunv2.get_service(name=service_name, location=location, project=project)
    except Exception as error:  # the invoke raises a bare Exception
        if _absent_in_preview(f'projects/{project}/locations/{location}/services/{service_name}', error):
            return _BRING_UP_IMAGE
        raise
    return service.templates[0].containers[0].image


def _live_job_image(job_name: str, container_name: str) -> str:
    try:
        job = gcp.cloudrunv2.get_job(name=job_name, location=region, project=project)
    except Exception as error:  # the invoke raises a bare Exception
        if _absent_in_preview(f'projects/{project}/locations/{region}/jobs/{job_name}', error):
            return _BRING_UP_IMAGE
        raise
    by_name = {container.name: container.image for container in job.templates[0].templates[0].containers}
    return by_name[container_name]


deploy = grants.DeployAccountBuilder(project=project, prior=grants.Prior('themis-deploy'))

base = baseline.Baseline(project=project, region=region)
audit.Audit(project=project, region=region, opts=pulumi.ResourceOptions(depends_on=[base]))
spliceai2_gpu_quota = spliceai2.GpuQuota(
    project=project,
    region=spliceai2_model_region,
    contact_email=quota_contact_email,
    opts=pulumi.ResourceOptions(depends_on=[base, deploy.bindings['roles/serviceusage.serviceUsageAdmin']]),
)
database = sql.CloudSqlDatabase(
    project=project,
    region=region,
    tier=sql_tier,
    availability_type=sql_availability_type,
    maintenance_window=sql_maintenance_window,
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
# The CI deploy SA as the migrations' owner — a Cloud SQL IAM DB user distinct
# from both runtime SAs. deploy.yml runs the migrations as it, so every table is
# owned by an identity neither runtime SA can impersonate; a table owner bypasses
# GRANTs, so the runtime SAs get only the table-level GRANTs the migrations apply.
migrator_email = deploy_iam.deploy_sa_email(project)
migrator_db_user = sql.iam_db_user(
    'themis-migrator',
    project=project,
    instance=database.instance,
    service_account_email=migrator_email,
    # cloudsqlsuperuser gives the migrator CREATE on the public schema (a fresh IAM
    # user has none); the only password-free bootstrap, applied via the Admin API.
    database_roles=['cloudsqlsuperuser'],
    opts=pulumi.ResourceOptions(depends_on=[database]),
)
grants.DatabaseConnector(
    'themis-migrator',
    member=grants.service_account(migrator_email),
    project=project,
    prior=grants.Prior('themis-migrator'),
    opts=pulumi.ResourceOptions(depends_on=[database]),
)
automation_user = clu.AutomationUser(
    project=project,
    group_member=f'group:{clu_group}',
    sql_instance=database.instance,
    migrator_db_role=migrator_db_user.name,
    opts=pulumi.ResourceOptions(depends_on=[base, database, migrator_db_user]),
)
# Deployed alone ahead of the rest on a fresh environment, so the site can grant them read, on the ACL secret, on the
# datasets and on its sample registry, before their workloads first start (docs/runbooks/fresh-environment.md).
auth_account = auth.runtime_account(project=project, opts=pulumi.ResourceOptions(depends_on=[base]))
sandbox_job_account = sandbox.job_account(project=project, opts=pulumi.ResourceOptions(depends_on=[base]))
sample_metadata_account = sample_metadata.runtime_account(
    project=project, opts=pulumi.ResourceOptions(depends_on=[base])
)
# Every caller of an internal-ingress service attaches here (Direct VPC egress): the web tier and the data-plane
# services reach auth over it, the web tier evidence, sheaf and sample metadata too, the sandbox worker auth,
# hello, evidence, sheaf and sample metadata, and the evidence service the SpliceAI2 model service.
# Each of those services takes the URL its callers dial from the network, which answers its host privately.
services_net = services_network.ServicesNetwork(
    project=project,
    region=region,
    opts=pulumi.ResourceOptions(depends_on=[base, deploy.bindings['roles/dns.admin']]),
)
auth_service = auth.AuthService(
    project=project,
    project_number=project_number,
    region=region,
    image=_image(_AUTH_IMAGE_ENV, lambda: _live_service_image('themis-auth', location=region)),
    services_net=services_net,
    sql_instance=database.instance,
    sql_connection_name=database.instance_connection_name,
    sql_database=database.database_name,
    service_account=auth_account,
    acl_secret=acl_secret,
    acl_staleness_limit_seconds=acl_staleness_limit_seconds,
    trace_sample_ratio=trace_sample_ratio,
    min_instances=auth_min_instances,
    max_instances=auth_max_instances,
    opts=pulumi.ResourceOptions(depends_on=[database]),
)
hello_service = hello.HelloService(
    project=project,
    project_number=project_number,
    region=region,
    image=_image(_HELLO_IMAGE_ENV, lambda: _live_service_image('themis-hello', location=region)),
    auth_url=auth_service.url,
    services_net=services_net,
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
# The login that holds the grants on the `session_store` schema, which the migrations apply to it by name.
session_store_service = session_store.SessionStoreService(
    project=project,
    sql_instance=database.instance,
    opts=pulumi.ResourceOptions(depends_on=[base, database]),
)
# The workspace repository's storage protocol, over a bucket of repositories of its own (sheaf-service.md).
sheaf_service = sheaf.SheafService(
    project=project,
    project_number=project_number,
    region=region,
    image=_image(_SHEAF_IMAGE_ENV, lambda: _live_service_image('themis-sheaf', location=region)),
    auth_url=auth_service.url,
    services_net=services_net,
    trace_sample_ratio=trace_sample_ratio,
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
# The litcache corpus the literature interface resolves papers in and the BFF serves objects from.
fulltext = storage.fulltext_bucket(
    project=project,
    region=region,
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
# The re-derivable reference data the Project shares, one dataset per top-level prefix: the
# `gene-disease/` dumps the gene_disease live backend loads at startup and the weekly refresh job
# rewrites.
resources = storage.resources_bucket(
    project=project,
    region=region,
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
# Themis's only reader of the site's sample registry (family-data.md): it describes a family to the agent, tells
# the sandbox worker which files of a session's families to serve, and lists a Project's families to the web tier
# (project-families.md). It reads the phenotype term table from the resources bucket when it starts.
sample_metadata_service = sample_metadata.SampleMetadataService(
    project=project,
    project_number=project_number,
    region=region,
    image=_image(_SAMPLE_METADATA_IMAGE_ENV, lambda: _live_service_image('themis-sample-metadata', location=region)),
    service_account=sample_metadata_account,
    auth_url=auth_service.url,
    services_net=services_net,
    registry=sample_metadata_registry,
    resources_bucket=resources.name,
    trace_sample_ratio=trace_sample_ratio,
    opts=pulumi.ResourceOptions(depends_on=[base, resources]),
)
# Scores a variant that the precomputed SpliceAI2 scores lack, for the evidence service alone. It runs in the
# model's region, on an image from the environment's registry: Cloud Run copies an image when it deploys a
# revision, so no instance start reads the registry.
spliceai2_model_service = spliceai2.ModelService(
    project=project,
    project_number=project_number,
    region=spliceai2_model_region,
    image=_image(
        _SPLICEAI2_MODEL_IMAGE_ENV,
        lambda: _live_service_image('themis-spliceai2-model', location=spliceai2_model_region),
    ),
    services_net=services_net,
    resources_bucket=resources.name,
    quota=spliceai2_gpu_quota,
    opts=pulumi.ResourceOptions(depends_on=[base, resources]),
)
# The full-text work lane (architecture B): all fetch/convert work off the read service's request
# path. The interactive queue's path, the worker URL and the invoker's email are inputs to the evidence
# service's env, so the lane is declared above it.
work_queues = convert.WorkQueues(
    project=project,
    region=region,
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
convert_queue = work_queues.interactive
convert_queue_path = pulumi.Output.concat('projects/', project, '/locations/', region, '/queues/', convert_queue.name)
convert_worker = convert.ConvertWorker(
    project=project,
    region=region,
    image=_image(_CONVERT_WORKER_IMAGE_ENV, lambda: _live_service_image('themis-convert-worker', location=region)),
    fulltext_bucket=fulltext.name,
    resources_bucket=resources.name,
    anthropic_federation_rule_id=anthropic_worker_federation_rule_id,
    anthropic_organization_id=anthropic_organization_id,
    anthropic_service_account_id=anthropic_worker_service_account_id,
    anthropic_workspace_id=anthropic_workspace_id,
    trace_sample_ratio=trace_sample_ratio,
    opts=pulumi.ResourceOptions(depends_on=[base, fulltext, resources]),
)
convert_invoker = convert.ConversionInvoker(
    project=project,
    region=region,
    interactive_service_name=convert_worker.interactive_service_name,
    bulk_service_name=convert_worker.bulk_service_name,
    opts=pulumi.ResourceOptions(depends_on=[convert_worker]),
)
# The key every litcache lookup of a work sends, since OpenAlex meters keyless callers; the runtime reads it by
# `themis.litcache.openalex_key.SECRET_ID`.
openalex = secrets.stack_secret(
    'openalex-api-key',
    project=project,
    region=region,
    value=openalex_api_key,
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
evidence_service = evidence.EvidenceService(
    project=project,
    project_number=project_number,
    region=region,
    image=_image(_EVIDENCE_IMAGE_ENV, lambda: _live_service_image('themis-evidence', location=region)),
    auth_url=auth_service.url,
    spliceai2_model_url=spliceai2_model_service.url,
    services_net=services_net,
    fulltext_bucket=fulltext.name,
    resources_bucket=resources.name,
    sql_instance=database.instance,
    sql_connection_name=database.instance_connection_name,
    sql_database=database.database_name,
    convert_queue_path=convert_queue_path,
    convert_worker_url=convert_worker.interactive_url,
    convert_invoker_sa_email=convert_invoker.service_account_email,
    openalex_api_key=openalex,
    max_instances=evidence_max_instances,
    opts=pulumi.ResourceOptions(
        depends_on=[
            base,
            database,
            fulltext,
            resources,
            convert_queue,
            convert_worker,
            convert_invoker,
            spliceai2_model_service,
        ]
    ),
)
# What the evidence service needs to put a task on the lane: the queue, and the identity whose OIDC
# token the task carries into the worker.
evidence_member = grants.service_account(evidence_service.service_account_email)
grants.TaskEnqueuer(
    'themis-evidence',
    member=evidence_member,
    queue=convert_queue.name,
    project=project,
    location=region,
    target='conversions',
    prior=grants.Prior('themis-evidence-enqueues-conversions'),
)
grants.AccountUser(
    'themis-evidence',
    member=evidence_member,
    account=convert_invoker.service_account_id,
    target='convert-invoker',
    prior=grants.Prior('themis-evidence-acts-as-convert-invoker'),
)
# The evidence service asks the model service for each score the precomputed table lacks, as itself. The binding
# is at the model's region, where the service is.
grants.ServiceInvoker(
    'themis-evidence',
    member=evidence_member,
    service=spliceai2_model_service.service_name,
    project=project,
    location=spliceai2_model_region,
    target='spliceai2-model',
)
# The data-plane services resolve session tokens through auth (§7).
for label, invoker_sa_email in (
    ('hello', hello_service.service_account_email),
    ('evidence', evidence_service.service_account_email),
    ('sheaf', sheaf_service.service_account_email),
):
    grants.ServiceInvoker(
        f'themis-{label}',
        member=grants.service_account(invoker_sa_email),
        service=auth_service.service_name,
        project=project,
        location=region,
        target='auth',
        prior=grants.Prior(f'themis-{label}-invokes-auth'),
    )
grants.ServiceInvoker(
    'themis-sample-metadata',
    member=grants.service_account(sample_metadata_service.service_account_email),
    service=auth_service.service_name,
    project=project,
    location=region,
    target='auth',
)
# The weekly reference-refresh job fetches the GenCC / ClinGen / PanelApp upstreams (public) and writes the
# GenCC and ClinGen dumps the gene_disease live backend reads, and a snapshot of PanelApp Australia. It has no
# VPC access (only public upstreams and GCS), and its own SA is the only one that may replace or delete
# objects in the resources bucket.
gene_disease_refresh_sa = gcp.serviceaccount.Account(
    'themis-gene-disease-refresh-runtime',
    project=project,
    account_id='themis-gene-disease-refresh',
    display_name='Themis gene-disease reference-refresh runtime',
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
gene_disease_refresh_alert = alerts.JobAlert(
    job_name='themis-gene-disease-refresh',
    title='the gene-disease refresh',
    meaning=(
        'No PanelApp Australia snapshot of this run is complete. Agent sessions go on reading the newest earlier '
        'snapshot. While the bucket holds no snapshot at all, no session can start. If the run failed before it '
        'wrote the GenCC and ClinGen dumps, which it writes first, the evidence service also stays on the previous '
        'dumps until a run succeeds; the next scheduled run can be up to a week away.'
    ),
    steps=["Fix the cause the log names, then run it again with Execute on the Job's page."],
    max_retries=1,
)
gene_disease_refresh_job = gcp.cloudrunv2.Job(
    'themis-gene-disease-refresh-job',
    project=project,
    location=region,
    name=gene_disease_refresh_alert.job_name,
    deletion_protection=False,
    template=gcp.cloudrunv2.JobTemplateArgs(
        template=gcp.cloudrunv2.JobTemplateTemplateArgs(
            service_account=gene_disease_refresh_sa.email,
            # A run crawls all of PanelApp Australia, one request per gene entry, so the timeout is far above
            # Cloud Run's short default.
            timeout='7200s',
            max_retries=gene_disease_refresh_alert.max_retries,
            containers=[
                gcp.cloudrunv2.JobTemplateTemplateContainerArgs(
                    name='refresh',
                    image=_image(
                        _GENE_DISEASE_REFRESH_IMAGE_ENV,
                        lambda: _live_job_image('themis-gene-disease-refresh', 'refresh'),
                    ),
                    envs=[
                        gcp.cloudrunv2.JobTemplateTemplateContainerEnvArgs(
                            name='THEMIS_RESOURCES_BUCKET', value=resources.name
                        ),
                    ],
                    resources=gcp.cloudrunv2.JobTemplateTemplateContainerResourcesArgs(
                        limits={'cpu': '1', 'memory': '2Gi'}
                    ),
                ),
            ],
        ),
    ),
    opts=pulumi.ResourceOptions(depends_on=[base, resources]),
)
grants.BucketObjectReadWriter(
    'themis-gene-disease-refresh',
    member=grants.service_account(gene_disease_refresh_sa.email),
    bucket=resources.name,
    role='roles/storage.objectAdmin',
    target='resources',
    prior=grants.Prior('themis-gene-disease-refresh-object-admin'),
)
# Cloud Scheduler runs the refresh weekly against the Cloud Run Admin API. Its own SA, invoker-only on the
# Job.
gene_disease_refresh_scheduler_sa = gcp.serviceaccount.Account(
    'themis-gene-disease-refresh-scheduler',
    project=project,
    account_id='themis-gene-disease-scheduler',
    display_name='Themis gene-disease reference-refresh scheduler',
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
grants.JobRunner(
    'themis-gene-disease-refresh-scheduler',
    member=grants.service_account(gene_disease_refresh_scheduler_sa.email),
    job=gene_disease_refresh_job.name,
    project=project,
    location=region,
    target='gene-disease-refresh',
    prior=grants.Prior('themis-gene-disease-refresh-scheduler-runs-job'),
)
gcp.cloudscheduler.Job(
    'themis-gene-disease-refresh-weekly',
    project=project,
    region=region,
    name='themis-gene-disease-refresh-weekly',
    schedule='0 3 * * 1',
    time_zone='Etc/UTC',
    http_target=gcp.cloudscheduler.JobHttpTargetArgs(
        # The v2 :run endpoint POST with a cloud-platform-scoped OAuth token (not OIDC — the target is a
        # Google API) is the form Google documents (run/docs/execute/jobs-on-schedule).
        # VERIFY-AT-BUILD: confirm the :run URI + OAuth pairing and that Cloud Scheduler is offered in the
        # deploy region, via `pulumi preview`.
        uri=pulumi.Output.format(
            'https://run.googleapis.com/v2/projects/{0}/locations/{1}/jobs/{2}:run',
            project,
            region,
            gene_disease_refresh_job.name,
        ),
        http_method='POST',
        oauth_token=gcp.cloudscheduler.JobHttpTargetOauthTokenArgs(
            service_account_email=gene_disease_refresh_scheduler_sa.email,
            scope='https://www.googleapis.com/auth/cloud-platform',
        ),
    ),
    opts=pulumi.ResourceOptions(depends_on=[base, gene_disease_refresh_job]),
)
# Mirrors resources/reference.toml and builds the hgvs-weaver-data stores and genomes and the phenotype term
# tables from it; the reference workflow starts it after a deploy that changed the manifest. Only public
# upstreams, Entrez and GCS: no VPC.
reference_build = reference.ReferenceBuild(
    project=project,
    project_number=project_number,
    region=region,
    image=_image(_REFERENCE_BUILD_IMAGE_ENV, lambda: _live_job_image(reference.JOB_NAME, reference.CONTAINER_NAME)),
    resources_bucket=resources.name,
    opts=pulumi.ResourceOptions(depends_on=[base, resources]),
)
# The KMS MAC key that signs per-session tokens (§7) — a shared substrate: the web BFF derives
# the bearer at session create, the dispatcher re-derives it at spawn.
session_token_key = sandbox.session_token_signing_key(
    project=project,
    region=region,
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
session_token_key_version = pulumi.Output.concat(session_token_key.id, '/cryptoKeyVersions/1')
# Self-hosted sandbox: the Anthropic secrets, then the sandbox job and the dispatcher that runs it
# (sandbox-worker.md §"One trusted process, not two containers"). No dedicated VPC / egress firewall /
# internal load balancer — the guest has zero network, and the trusted worker reaches the internal services
# over Direct VPC egress. (The session-token KMS key is the shared substrate created above.)
# The worker credential (`sk-ant-oat01-…`) that claims work and posts results for the whole environment, and the
# key the dispatcher verifies webhook deliveries against; the dispatcher alone reads either.
anthropic_environment_key_secret = secrets.stack_secret(
    'anthropic-environment-key',
    project=project,
    region=region,
    value=anthropic_environment_key,
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
anthropic_webhook_signing_key_secret = secrets.stack_secret(
    'anthropic-webhook-signing-key',
    project=project,
    region=region,
    value=anthropic_webhook_signing_key,
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
sandbox_job = sandbox.SandboxJob(
    project=project,
    region=region,
    worker_image=_image(_SANDBOX_WORKER_IMAGE_ENV, lambda: _live_job_image('themis-sandbox', 'worker')),
    service_account=sandbox_job_account,
    network=services_net.network,
    subnetwork=services_net.subnetwork,
    hello_url=hello_service.url,
    evidence_url=evidence_service.url,
    sheaf_url=sheaf_service.url,
    auth_url=auth_service.url,
    sample_metadata_url=sample_metadata_service.url,
    dataset_storage_template=dataset_storage_template,
    resources_bucket=resources.name,
    task_timeout_seconds=_TASK_TIMEOUT_SECONDS,
    trace_sample_ratio=trace_sample_ratio,
    opts=pulumi.ResourceOptions(
        depends_on=[
            base,
            resources,
            auth_service,
            hello_service,
            evidence_service,
            sheaf_service,
            sample_metadata_service,
        ]
    ),
)
# The job SA invokes the services the worker reaches: the sheaf service its mirror of the Analysis repository
# hydrates from and publishes to, and the hatch's forward targets. Every one is session-scoped, so the binding is
# inert without the worker-held session token (§7); the job holds nothing on the sheaf bucket.
for label, invoke_target in (
    ('sheaf', sheaf_service.service_name),
    ('hello', hello_service.service_name),
    ('evidence', evidence_service.service_name),
):
    grants.ServiceInvoker(
        'themis-sandbox',
        member=grants.service_account(sandbox_job.service_account_email),
        service=invoke_target,
        project=project,
        location=region,
        target=label,
        prior=grants.Prior(f'themis-sandbox-invokes-{label}'),
    )
# The worker resolves its own session through auth and asks the sample metadata service which files to serve
# (family-data.md). On auth the binding reaches `ResolveSession` alone: `GetAccess` admits only the web tier.
for label, invoke_target in (
    ('auth', auth_service.service_name),
    ('sample-metadata', sample_metadata_service.service_name),
):
    grants.ServiceInvoker(
        'themis-sandbox',
        member=grants.service_account(sandbox_job.service_account_email),
        service=invoke_target,
        project=project,
        location=region,
        target=label,
    )
dispatcher_service = sandbox.DispatcherService(
    project=project,
    region=region,
    image=_image(_DISPATCHER_IMAGE_ENV, lambda: _live_service_image('themis-dispatcher', location=region)),
    environment_id=anthropic_environment_id,
    environment_key_secret_id=anthropic_environment_key_secret.secret.secret_id,
    webhook_signing_key_secret_id=anthropic_webhook_signing_key_secret.secret.secret_id,
    session_token_key_id=session_token_key.id,
    sandbox_job_name=sandbox_job.job_name,
    reclaim_older_than_ms=_RECLAIM_OLDER_THAN_MS,
    # Confirmed against dev's load-balancer log (docs/runbooks/self-hosted-sandbox.md, "Webhook source allowlist").
    enforce_source_range=True,
    # Its revision reads both secrets at `latest`, which has to exist when Cloud Run creates it.
    opts=pulumi.ResourceOptions(
        depends_on=[
            base,
            sandbox_job,
            anthropic_environment_key_secret.version,
            anthropic_webhook_signing_key_secret.version,
        ]
    ),
)
grants.SandboxSpawner(
    'themis-dispatcher',
    member=grants.service_account(dispatcher_service.service_account_email),
    job=sandbox_job.job_name,
    project=project,
    location=region,
    prior=grants.Prior('themis-dispatcher-runs-job'),
    role_prior=grants.Prior('themis-sandbox-job-runner'),
)
# How an operator reaches the data-plane services from a laptop: their gRPC methods on the web load balancer, each
# service behind an IAP-enabled backend that admits only the accessors granted below.
operator_backends = {
    label: operator_ingress.OperatorBackend(
        f'themis-{label}',
        project=project,
        region=region,
        service=service.service_name,
        target=label,
        iap_service_agent=base.iap_service_agent,
        opts=pulumi.ResourceOptions(depends_on=[base, service]),
    )
    for label, service in (('evidence', evidence_service), ('sheaf', sheaf_service))
}
operator_routes = [
    web.GrpcRoute(service=grpc_service, backend_service=operator_backends[label].backend_service)
    for label, grpc_services in (('evidence', evidence.GRPC_SERVICES), ('sheaf', sheaf.GRPC_SERVICES))
    for grpc_service in grpc_services
]
anthropic_agent_model_ids_secret = secrets.stack_secret(
    'anthropic-agent-model-ids',
    project=project,
    region=region,
    value=anthropic_agent_model_ids,
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
# The scheduled ping's account exists before the web service, which is told its email.
ping_account = ping.scheduler_account(project=project, opts=pulumi.ResourceOptions(depends_on=[base]))
site = web.WebService(
    project=project,
    region=region,
    domain=domain,
    address=web.reserve_address(project=project),
    image=_image(_WEB_IMAGE_ENV, lambda: _live_service_image('themis-web', location=region)),
    sql_instance=database.instance,
    sql_connection_name=database.instance_connection_name,
    sql_database=database.database_name,
    session_token_key_version=session_token_key_version,
    auth_url=auth_service.url,
    iap_oauth_client_id=iap_oauth_client_id,
    iap_oauth_client_secret=iap_oauth_client_secret,
    evidence_url=evidence_service.url,
    fulltext_bucket=fulltext.name,
    resources_bucket=resources.name,
    dataset_storage_template=dataset_storage_template,
    sheaf_url=sheaf_service.url,
    sample_metadata_url=sample_metadata_service.url,
    anthropic_environment_id=anthropic_environment_id,
    anthropic_agent_id=anthropic_agent_id,
    anthropic_agent_model_ids=anthropic_agent_model_ids_secret,
    anthropic_federation_rule_id=anthropic_federation_rule_id,
    anthropic_organization_id=anthropic_organization_id,
    anthropic_service_account_id=anthropic_service_account_id,
    anthropic_workspace_id=anthropic_workspace_id,
    project_number=project_number,
    trace_sample_ratio=trace_sample_ratio,
    min_instances=web_min_instances,
    max_instances=web_max_instances,
    iap_service_agent=base.iap_service_agent,
    ping_account_email=ping_account.email,
    vpc_network=services_net.network,
    vpc_subnetwork=services_net.subnetwork,
    # Anthropic's webhook reaches the dispatcher through this load balancer, past the dispatcher's Cloud Armor policy.
    routes=[
        web.Route(path=sandbox.DISPATCHER_WEBHOOK_PATH, backend_service=dispatcher_service.backend_service),
        *operator_routes,
    ],
    opts=pulumi.ResourceOptions(depends_on=[base, database, sheaf_service]),
)
# Any Google account, service accounts included, may pass IAP: IAP only establishes who the caller is, and the ACL
# decides who is admitted (the auth service's GetAccess, at the app's perimeter and its data seam).
grants.IapAccessor(
    'any-google-account',
    member='allAuthenticatedUsers',
    service=site.service_name,
    project=project,
    location=region,
    opts=pulumi.ResourceOptions(depends_on=[site]),
)
ping.Ping(
    project=project,
    region=region,
    web_url=site.url,
    iap_oauth_client_id=iap_oauth_client_id,
    account=ping_account,
    opts=pulumi.ResourceOptions(depends_on=[site]),
)
# The web BFF: asks the auth service what each caller may reach, derives each session's bearer at session
# create, resolves papers through the evidence service and serves the resolved object from the fulltext bucket
# itself.
web_member = grants.service_account(site.service_account_email)
grants.ServiceInvoker(
    'themis-web',
    member=web_member,
    service=auth_service.service_name,
    project=project,
    location=region,
    target='auth',
)
grants.SessionBearerDeriver(
    'themis-web',
    member=web_member,
    key=session_token_key.id,
    prior=grants.Prior('themis-web-mac-signer'),
)
grants.ServiceInvoker(
    'themis-web',
    member=web_member,
    service=evidence_service.service_name,
    project=project,
    location=region,
    target='evidence',
    prior=grants.Prior('themis-web-invokes-evidence'),
)
grants.BucketObjectReader(
    'themis-web',
    member=web_member,
    bucket=fulltext.name,
    target='fulltext',
    prior=grants.Prior('themis-web-fulltext-object-viewer'),
)
# The BFF serves the reference genome that a family's aligned reads are drawn against from the resources bucket,
# as it serves a paper. The grant is the whole bucket's, and no Project owns any of what it holds.
grants.BucketObjectReader(
    'themis-web',
    member=web_member,
    bucket=resources.name,
    target='resources',
)
# The BFF relays the workbench's copy of the workspace: ReadRefDoc, ListPacks, FetchPack and Publish, each
# through a session it derives for the Analysis (workbench-workspace.md).
grants.ServiceInvoker(
    'themis-web',
    member=web_member,
    service=sheaf_service.service_name,
    project=project,
    location=region,
    target='sheaf',
)
# The BFF lists a Project's families and reads a family's clinical record, as itself and with no session, after its
# own check that the person is a member of the Project (project-families.md). The service admits the web tier to
# those two rpcs alone.
grants.ServiceInvoker(
    'themis-web',
    member=web_member,
    service=sample_metadata_service.service_name,
    project=project,
    location=region,
    target='sample-metadata',
)
# themis-clu, by hand: the corpus, the sheaf protocol, and — where the stack allows it — any live
# session. It passes IAP on each operator backend, and IAP calls the service as its own agent, so the
# account holds no invoker binding. The convert worker has no operator backend because nothing has
# needed to drive a conversion by hand, not because it is withheld.
for label, backend in operator_backends.items():
    grants.IapBackendAccessor(
        'themis-clu',
        member=automation_user.member,
        backend_service=backend.backend_service_name,
        project=project,
        target=label,
    )
if clu_derives_session_tokens:
    grants.SessionBearerDeriver(
        'themis-clu',
        member=automation_user.member,
        key=session_token_key.id,
        prior=grants.Prior('themis-clu-mac-signer'),
        opts=pulumi.ResourceOptions(depends_on=[deploy.bindings['roles/cloudkms.admin']]),
    )
# The litcache OA id resolver falls back to Semantic Scholar, whose keyless endpoint is too rate-limited for a bulk
# (Dataflow) run.
semantic_scholar = secrets.stack_secret(
    'semantic-scholar-api-key',
    project=project,
    region=region,
    value=semantic_scholar_api_key,
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
ingest_net = ingest_network.IngestionNetwork(
    project=project,
    region=region,
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
ingestion = ingest.IngestionRuntime(
    project=project,
    project_number=project_number,
    region=region,
    subnetwork=ingest_net.subnetwork,
    image_registry=base.image_registry,
    sql_instance=database.instance,
    fulltext_bucket=fulltext.name,
    secret_accessors={
        'semantic-scholar': semantic_scholar.secret.secret_id,
        'openalex-api-key': openalex.secret.secret_id,
    },
    opts=pulumi.ResourceOptions(
        depends_on=[base, database, fulltext, semantic_scholar.version, openalex.version, ingest_net]
    ),
)
# The scheduled sweep asks for every paper on which a step has work, so a lost request is asked again. It runs the
# worker's image, so it applies the worker's own step tests.
work_sweep = convert.WorkSweep(
    project=project,
    region=region,
    image=_image(_CONVERT_WORKER_IMAGE_ENV, lambda: _live_service_image('themis-convert-worker', location=region)),
    fulltext_bucket=fulltext.name,
    bulk_queue=work_queues.bulk,
    worker_url=convert_worker.bulk_url,
    invoker_service_account_id=convert_invoker.service_account_id,
    invoker_service_account_email=convert_invoker.service_account_email,
    scheduled=work_sweep_scheduled,
    opts=pulumi.ResourceOptions(depends_on=[base, fulltext, work_queues, convert_worker, convert_invoker]),
)
# An operator's deposit of a PDF asks the worker for the paper's main text, as themis-clu.
clu_member = grants.service_account(automation_user.service_account_email)
grants.TaskEnqueuer(
    'themis-clu',
    member=clu_member,
    queue=work_queues.bulk.name,
    project=project,
    location=region,
    target='bulk-work',
)
grants.AccountUser(
    'themis-clu',
    member=clu_member,
    account=convert_invoker.service_account_id,
    target='convert-invoker',
)
# Bulk ingestion asks the worker for each paper it commits, on the bulk queue.
ingest_member = grants.service_account(ingestion.service_account_email)
grants.TaskEnqueuer(
    'themis-ingest',
    member=ingest_member,
    queue=work_queues.bulk.name,
    project=project,
    location=region,
    target='bulk-work',
)
grants.AccountUser(
    'themis-ingest',
    member=ingest_member,
    account=convert_invoker.service_account_id,
    target='convert-invoker',
)

# The workspace-spend monitor (docs/design/cost-monitoring.md), beside the data plane rather than in it. The
# exporter and the morning report are two Jobs from one image; the report reads the live image off the exporter's.
cost_exporter_image = _image(_COST_EXPORTER_IMAGE_ENV, lambda: _live_job_image('themis-cost-exporter', 'exporter'))
cost_exporter = cost.CostExporter(
    project=project,
    region=region,
    image=cost_exporter_image,
    anthropic_federation_rule_id=anthropic_cost_exporter_federation_rule_id,
    anthropic_organization_id=anthropic_organization_id,
    anthropic_service_account_id=anthropic_cost_exporter_service_account_id,
    anthropic_workspace_id=anthropic_workspace_id,
    opts=pulumi.ResourceOptions(depends_on=[base]),
)
# The identity the repository's Claude Code workflows report each run's token usage and cost as.
if ci_telemetry_enabled:
    ci_telemetry_account = ci_telemetry.CiTelemetryAccount(
        project=project,
        project_number=project_number,
        opts=pulumi.ResourceOptions(depends_on=[base]),
    )
    pulumi.export('ci_telemetry_sa_email', ci_telemetry_account.service_account_email)
# What reads the spend metrics: the dashboard over every producer, and the policies that page on them. Both are
# Monitoring resources the deploy SA edits under `roles/monitoring.editor`.
spend_dashboard = cost_dashboard.CostDashboard(
    project=project,
    tick_minutes=cost.TICK_MINUTES,
    freshness_minutes=cost_freshness_minutes,
    opts=pulumi.ResourceOptions(depends_on=[base, deploy.bindings['roles/monitoring.editor']]),
)
spend_alerts = cost_alerts.CostAlerts(
    project=project,
    region=region,
    slack_channel=slack_channel,
    slack_bot_token=slack_bot_token,
    spike_cents=cost_spike_alert_cents,
    spike_window_minutes=cost_spike_window_minutes,
    freshness_minutes=cost_freshness_minutes,
    tick_minutes=cost.TICK_MINUTES,
    exporter_job_name=cost_exporter.job_name,
    dashboard_url=spend_dashboard.console_url,
    opts=pulumi.ResourceOptions(depends_on=[base, deploy.bindings['roles/monitoring.editor']]),
)
# A paused sweep runs only by hand, so no later run is due to repair a failed one: it pages as an event.
scheduled_jobs = [gene_disease_refresh_alert]
unscheduled_jobs = [sandbox_job.alert, reference_build.alert]
(scheduled_jobs if work_sweep_scheduled else unscheduled_jobs).append(work_sweep.alert)
alerts.OperationalAlerts(
    project=project,
    region=region,
    slack_channel=alerts_slack_channel,
    slack_bot_token=slack_bot_token,
    # The cost report's own latest-run alert posts to the spend channel; the exporter pages on its heartbeat's
    # silence.
    scheduled_jobs=scheduled_jobs,
    unscheduled_jobs=unscheduled_jobs,
    # The services a curator's request or an agent's session goes through; the convert worker answers 5xx on purpose,
    # so Cloud Tasks retries the conversion.
    services=[
        site.service_name,
        auth_service.service_name,
        evidence_service.service_name,
        sheaf_service.service_name,
        dispatcher_service.service_name,
    ],
    sql_instance=database.instance_name,
    sql_tier_connections=sql.max_connections(sql_tier),
    domain=domain,
    opts=pulumi.ResourceOptions(depends_on=[base, deploy.bindings['roles/monitoring.editor']]),
)
cost_report.CostReport(
    project=project,
    region=region,
    image=cost_exporter_image,
    slack_channel_id=slack_channel_id,
    slack_bot_token=slack_bot_token,
    slack_notification_channel=spend_alerts.notification_channel_name,
    dashboard_url=spend_dashboard.console_url,
    freshness_minutes=cost_freshness_minutes,
    opts=pulumi.ResourceOptions(depends_on=[base, deploy.bindings['roles/monitoring.editor']]),
)

# Developer-workflow storage, unattached to the data plane: the review screenshots a
# rendered-surface PR ships with (docs/design/pr-screenshots.md).
if enable_pr_screenshot_bucket:
    pulumi.export(
        'pr_screenshot_bucket',
        screenshots.pr_screenshot_bucket(
            project=project,
            region=region,
            team_group=config.require('prScreenshotWriterGroup'),
            opts=pulumi.ResourceOptions(depends_on=[base]),
        ).name,
    )

pulumi.export('image_registry', base.image_prefix)
pulumi.export('lb_ip', site.ip_address)
pulumi.export('url', site.url)
pulumi.export('web_sa_email', site.service_account_email)
pulumi.export('web_sa_unique_id', site.service_account_unique_id)
# The web SA's DB login — the ${WEB_DB_USER} the migrate step substitutes into the
# analyses/session_context write grants.
pulumi.export('web_db_user', site.db_user)
pulumi.export('sql_connection_name', database.instance_connection_name)
pulumi.export('sql_database', database.database_name)
# The deploy SA's DB login — the identity the deploy.yml migrate step authenticates
# as (the migrations' owner).
pulumi.export('migrator_db_user', migrator_db_user.name)
pulumi.export('auth_url', auth_service.url)
pulumi.export('auth_sa_email', auth_service.service_account_email)
pulumi.export('hello_url', hello_service.url)
pulumi.export('hello_sa_email', hello_service.service_account_email)
pulumi.export('sheaf_url', sheaf_service.url)
pulumi.export('sheaf_sa_email', sheaf_service.service_account_email)
pulumi.export('sheaf_repository_bucket', sheaf_service.repository_bucket)
pulumi.export('resources_bucket', resources.name)
pulumi.export('gene_disease_refresh_job_name', gene_disease_refresh_job.name)
# The auth SA's DB login — the ${AUTH_DB_USER} the migrate step substitutes into the
# session_context SELECT grant.
pulumi.export('auth_db_user', auth_service.db_user)
pulumi.export('fulltext_bucket', fulltext.name)
pulumi.export('fulltext_bucket_url', pulumi.Output.format('gs://{0}', fulltext.name))
pulumi.export('evidence_url', evidence_service.url)
pulumi.export('evidence_sa_email', evidence_service.service_account_email)
# The evidence SA's DB login — the ${EVIDENCE_DB_USER} the migrate step substitutes into the
# litcache.crosswalk SELECT grant.
pulumi.export('evidence_db_user', evidence_service.db_user)
# The session store's DB login: the ${SESSION_STORE_DB_USER} the migrate step substitutes into the grants on the
# `session_store` schema.
pulumi.export('session_store_db_user', session_store_service.db_user)
pulumi.export('clu_sa_email', automation_user.service_account_email)
pulumi.export('semantic_scholar_secret_id', semantic_scholar.secret.secret_id)
pulumi.export('openalex_secret_id', openalex.secret.secret_id)
pulumi.export('ingest_sa_email', ingestion.service_account_email)
pulumi.export('ingest_sa_unique_id', ingestion.service_account_unique_id)
# The ingestion SA's DB login — the identity the Dataflow worker mints as.
pulumi.export('ingest_db_user', ingestion.db_user.name)
# The subnet the Dataflow launch targets (`--subnetwork`), consumed from outside this program.
pulumi.export('ingest_subnetwork', ingest_net.subnetwork.self_link)
pulumi.export('session_token_signing_key', session_token_key.id)
pulumi.export('anthropic_environment_key_secret_id', anthropic_environment_key_secret.secret.secret_id)
pulumi.export('anthropic_webhook_signing_key_secret_id', anthropic_webhook_signing_key_secret.secret.secret_id)
# The ids of the models the deployment offers, for the deploy workflow's agent step, which applies the declaration
# with the first; a secret output, as the config it comes from.
pulumi.export('anthropic_agent_model_ids', anthropic_agent_model_ids)
# What the deploy workflow's agent step reads: the agent it applies the declaration to, the skills the declaration
# names, and the identity it federates into the workspace as.
pulumi.export('anthropic_agent_id', anthropic_agent_id)
pulumi.export('anthropic_skill_ids', anthropic_skill_ids)
pulumi.export('anthropic_organization_id', anthropic_organization_id)
pulumi.export('anthropic_workspace_id', anthropic_workspace_id)
pulumi.export('anthropic_deploy_federation_rule_id', anthropic_deploy_federation_rule_id)
pulumi.export('anthropic_deploy_service_account_id', anthropic_deploy_service_account_id)
pulumi.export('sandbox_job_name', sandbox_job.job_name)
pulumi.export('sandbox_job_sa_email', sandbox_job.service_account_email)
# The site grants this account read on its sample registry.
pulumi.export('sample_metadata_sa_email', sample_metadata_account.email)
pulumi.export('dispatcher_webhook_url', pulumi.Output.concat(site.url, sandbox.DISPATCHER_WEBHOOK_PATH))
pulumi.export('dispatcher_sa_email', dispatcher_service.service_account_email)
pulumi.export('convert_queue', convert_queue.name)
pulumi.export('convert_bulk_queue', work_queues.bulk.name)
pulumi.export('work_sweep_job_name', work_sweep.job_name)
pulumi.export('convert_worker_url', convert_worker.interactive_url)
# The /convert target a bulk run names on the bulk queue (`tools.litcache.launch_dataflow --worker-url`).
pulumi.export('convert_bulk_worker_url', convert_worker.bulk_url)
pulumi.export('convert_worker_sa_email', convert_worker.service_account_email)
pulumi.export('convert_worker_sa_unique_id', convert_worker.service_account_unique_id)
# The identity a conversion task's OIDC token names — the subject of the producer's actAs grant.
pulumi.export('convert_invoker_sa_email', convert_invoker.service_account_email)
# The exporter SA's email and never-reissued unique id — the two claims its Anthropic federation rule
# matches (docs/runbooks/claude-api-wif.md, Path B).
pulumi.export('cost_exporter_sa_email', cost_exporter.service_account_email)
pulumi.export('cost_exporter_sa_unique_id', cost_exporter.service_account_unique_id)
pulumi.export('cost_exporter_job_name', cost_exporter.job_name)
# The account the Claude Code workflows' auth step names (.github/workflows/internal-*.yml).
pulumi.export('cost_dashboard_url', spend_dashboard.console_url)
