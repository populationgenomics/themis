"""Self-hosted sandbox: credentials, dispatcher, and the postern Cloud Run Job (sandbox-worker.md).

The self-hosted execution sandbox after the postern swap. It provisions:

- the use-only KMS MAC key that signs per-session tokens (§7),
- the dispatcher service (HMAC-verified webhook → jobs.run), the load-balancer backend that admits only
  Anthropic's outbound range to it, and the sandbox Cloud Run Job.

The Job is a single trusted container: the EnvironmentWorker worker that runs each `run_python`
inside a postern bubblewrap sandbox (empty netns) whose only exit is a method-allowlisted hatch.
There is no dedicated VPC / egress firewall / NAT / DNS sinkhole and no internal load balancer —
the guest has zero network by construction, and the trusted worker reaches the internal-ingress
hello service over Direct VPC egress on the shared services network. The SA-scoped key/secret bindings are
granted where the consuming identities are wired (the program entrypoint).
"""

from __future__ import annotations

from collections.abc import Sequence

import pulumi
import pulumi_gcp as gcp

from themis_infra import alerts, cloud_run, grants, naming_templates, secrets

# One instance drains every webhook; the rest is headroom, since Anthropic disables an endpoint after
# ~20 consecutive failed deliveries.
_DISPATCHER_MAX_INSTANCES = 3

# Anthropic's published outbound IPv4 range (https://platform.claude.com/docs/en/api/ip-addresses).
ANTHROPIC_OUTBOUND_RANGE = '160.79.104.0/21'

# The dispatcher's webhook route, as `themis.services.dispatcher` serves it.
DISPATCHER_WEBHOOK_PATH = '/webhooks/anthropic'

# Cloud Armor's default rule: the lowest priority, matching every source. It cannot run in preview.
DEFAULT_RULE_PRIORITY = 2147483647

# The explicit deny-all above the default rule, so the deny can run in preview while the switch is off.
CATCH_ALL_PRIORITY = 2000


def session_token_signing_key(
    *,
    project: str,
    region: str,
    opts: pulumi.ResourceOptions | None = None,
) -> gcp.kms.CryptoKey:
    """Provision the use-only KMS MAC key that signs per-session tokens (§7).

    An HMAC-SHA256 MAC key in the environment's existing `themis` key ring. The key
    material never leaves KMS — the BFF and dispatcher derive `HMAC(session_id)` via the
    MAC-sign API — so no service can exfiltrate the signing key, and there is no
    per-session secret at rest. Who may sign with it is a `grants.SessionBearerDeriver`
    per holder.

    Args:
        project: The GCP project the key ring lives in.
        region: The key ring's location.
        opts: Resource options (parent/dependency wiring).

    Returns:
        The MAC `CryptoKey`; callers sign against its primary version.
    """
    key_ring = gcp.kms.get_kms_key_ring(name='themis', location=region, project=project)
    return gcp.kms.CryptoKey(
        'themis-session-token-signing-key',
        key_ring=key_ring.id,
        purpose='MAC',
        version_template=gcp.kms.CryptoKeyVersionTemplateArgs(algorithm='HMAC_SHA256'),
        # A replacement key derives every session's bearer anew, locking each live session out of the data plane.
        opts=pulumi.ResourceOptions.merge(opts, pulumi.ResourceOptions(protect=True)),
    )


def _env(name: str, value: pulumi.Input[str]) -> gcp.cloudrunv2.ServiceTemplateContainerEnvArgs:
    return gcp.cloudrunv2.ServiceTemplateContainerEnvArgs(name=name, value=value)


class DispatcherService(pulumi.ComponentResource):
    """The dispatcher Cloud Run service, its narrowly-scoped SA, and its load-balancer backend.

    The service accepts traffic only from Cloud Load Balancing, and its backend service carries a Cloud
    Armor policy that admits `ANTHROPIC_OUTBOUND_RANGE` and denies every other source, so a request from
    outside Anthropic's range never reaches the container. The range is shared by every Anthropic
    customer, so the HMAC signature the dispatcher verifies stays the authentication. The program
    routes `DISPATCHER_WEBHOOK_PATH` on the web load balancer to `backend_service`.

    With `enforce_source_range` off, the deny rule runs in Cloud Armor preview mode: the load balancer
    log records each request it would deny, and every request reaches the service.

    Attributes:
        service_account_email: The runtime SA — env-key/webhook-key secret accessor, MAC signer, and
            (bound in the sandbox job) the job runner.
        backend_service: The load-balancer backend service fronting the dispatcher, with the Cloud
            Armor policy attached.
    """

    def __init__(
        self,
        *,
        project: str,
        region: str,
        image: pulumi.Input[str],
        environment_id: str,
        environment_key_secret_id: pulumi.Input[str],
        webhook_signing_key_secret_id: pulumi.Input[str],
        session_token_key_id: pulumi.Input[str],
        sandbox_job_name: pulumi.Input[str],
        reclaim_older_than_ms: int,
        enforce_source_range: bool,
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        super().__init__('themis:infra:DispatcherService', 'themis', None, opts)
        child = pulumi.ResourceOptions(parent=self)

        service_account = gcp.serviceaccount.Account(
            'themis-dispatcher-runtime',
            project=project,
            account_id='themis-dispatcher',
            display_name='Themis sandbox dispatcher runtime',
            opts=child,
        )
        self.service_account_email = service_account.email
        member = pulumi.Output.concat('serviceAccount:', service_account.email)

        secret_readers = [
            grants.SecretReader(
                'themis-dispatcher',
                member=member,
                secret=secret_id,
                project=project,
                target=label,
                prior=grants.Prior(f'themis-dispatcher-{label}-access', parent=self),
                opts=child,
            )
            for label, secret_id in (
                ('environment-key', environment_key_secret_id),
                ('webhook-signing-key', webhook_signing_key_secret_id),
            )
        ]
        grants.SessionBearerDeriver(
            'themis-dispatcher',
            member=member,
            key=session_token_key_id,
            prior=grants.Prior('themis-dispatcher-mac-signer', parent=self),
            opts=child,
        )
        # Version 1 is pinned: a different version derives different bearers and strands live sessions (§7).
        key_version = pulumi.Output.concat(session_token_key_id, '/cryptoKeyVersions/1')

        service = gcp.cloudrunv2.Service(
            'themis-dispatcher-service',
            project=project,
            name='themis-dispatcher',
            location=region,
            deletion_protection=False,
            # The run.app URL bypasses Cloud Armor, so only the load balancer (and same-project VPC traffic) may
            # reach the service.
            ingress='INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER',
            template=gcp.cloudrunv2.ServiceTemplateArgs(
                service_account=service_account.email,
                execution_environment=cloud_run.EXECUTION_ENVIRONMENT,
                scaling=gcp.cloudrunv2.ServiceTemplateScalingArgs(
                    min_instance_count=0, max_instance_count=_DISPATCHER_MAX_INSTANCES
                ),
                containers=[
                    gcp.cloudrunv2.ServiceTemplateContainerArgs(
                        image=image,
                        envs=[
                            _env('ANTHROPIC_ENVIRONMENT_ID', environment_id),
                            _env('THEMIS_SESSION_TOKEN_KEY_VERSION', key_version),
                            _env('THEMIS_SANDBOX_JOB_PROJECT', project),
                            _env('THEMIS_SANDBOX_JOB_REGION', region),
                            _env('THEMIS_SANDBOX_JOB_NAME', sandbox_job_name),
                            _env('THEMIS_RECLAIM_OLDER_THAN_MS', str(reclaim_older_than_ms)),
                            secrets.secret_env('ANTHROPIC_ENVIRONMENT_KEY', environment_key_secret_id),
                            secrets.secret_env('ANTHROPIC_WEBHOOK_SIGNING_KEY', webhook_signing_key_secret_id),
                        ],
                        ports=gcp.cloudrunv2.ServiceTemplateContainerPortsArgs(container_port=8080),  # HTTP/1.1
                        startup_probe=cloud_run.http_startup_probe('/healthz'),
                    )
                ],
            ),
            # Cloud Run checks the runtime account's read of each secret when it creates a revision.
            opts=pulumi.ResourceOptions.merge(child, pulumi.ResourceOptions(depends_on=secret_readers)),
        )
        # Anthropic posts the webhook without a GCP token, so the IAM gate stays open; ingress and Cloud Armor
        # are the network gate, the HMAC signature the authentication.
        grants.PublicService(
            service=service.name,
            project=project,
            location=region,
            target='dispatcher',
            prior=grants.Prior('themis-dispatcher-public', parent=self),
            opts=child,
        )
        self.backend_service = _dispatcher_backend(
            project=project, region=region, service=service, enforce=enforce_source_range, child=child
        )
        self.service_name = service.name
        self.register_outputs(
            {
                'service_account_email': self.service_account_email,
                'backend_service': self.backend_service,
                'service_name': self.service_name,
            }
        )


def _dispatcher_backend(
    *,
    project: str,
    region: str,
    service: gcp.cloudrunv2.Service,
    enforce: bool,
    child: pulumi.ResourceOptions,
) -> pulumi.Output[str]:
    """Build the dispatcher's serverless NEG and its Cloud Armor-guarded backend service.

    Returns:
        The backend service's id, for the web load balancer's URL map.
    """
    policy = gcp.compute.SecurityPolicy(
        'themis-dispatcher-policy',
        project=project,
        description="Admits only Anthropic's published outbound range to the dispatcher webhook",
        type='CLOUD_ARMOR',
        rules=dispatcher_policy_rules(enforce=enforce),
        opts=child,
    )
    neg = gcp.compute.RegionNetworkEndpointGroup(
        'themis-dispatcher-neg',
        project=project,
        region=region,
        network_endpoint_type='SERVERLESS',
        cloud_run=gcp.compute.RegionNetworkEndpointGroupCloudRunArgs(service=service.name),
        opts=child,
    )
    backend = gcp.compute.BackendService(
        'themis-dispatcher-backend',
        project=project,
        protocol='HTTPS',
        load_balancing_scheme='EXTERNAL_MANAGED',
        backends=[gcp.compute.BackendServiceBackendArgs(group=neg.id)],
        security_policy=policy.self_link,
        # Each entry names the Cloud Armor rule that admitted or denied the request.
        log_config=gcp.compute.BackendServiceLogConfigArgs(enable=True, sample_rate=1.0),
        opts=child,
    )
    return backend.id


def dispatcher_policy_rules(*, enforce: bool) -> list[gcp.compute.SecurityPolicyRuleArgs]:
    """The dispatcher's Cloud Armor rules: admit Anthropic's outbound range, deny every other source.

    Cloud Armor refuses preview on the default rule, so the deny is an explicit catch-all above it.

    Args:
        enforce: Whether the deny takes effect. Off, the catch-all runs in preview, so the load-balancer
            log records each request it would deny, and the default rule lets the request through.
    """
    return [
        _source_rule(
            'allow',
            priority=1000,
            ranges=[ANTHROPIC_OUTBOUND_RANGE],
            description='Anthropic outbound range',
            preview=False,
        ),
        _source_rule(
            'deny(403)',
            priority=CATCH_ALL_PRIORITY,
            ranges=['*'],
            description='Deny every other source',
            preview=not enforce,
        ),
        _source_rule(
            'deny(403)' if enforce else 'allow',
            priority=DEFAULT_RULE_PRIORITY,
            ranges=['*'],
            description='Default rule',
            preview=False,
        ),
    ]


def _source_rule(
    action: str, *, priority: int, ranges: Sequence[str], description: str, preview: bool
) -> gcp.compute.SecurityPolicyRuleArgs:
    return gcp.compute.SecurityPolicyRuleArgs(
        action=action,
        priority=priority,
        description=description,
        preview=preview,
        match=gcp.compute.SecurityPolicyRuleMatchArgs(
            versioned_expr='SRC_IPS_V1',
            config=gcp.compute.SecurityPolicyRuleMatchConfigArgs(src_ip_ranges=list(ranges)),
        ),
    )


# The host uid and gid bwrap drops to, so the guest is a uid that owns nothing in the worker image rather than root
# (sandbox-worker.md §"The guest runs as a uid that owns nothing").
_GUEST_HOST_UID = 61000
_GUEST_HOST_GID = 61000
_JOB_NAME = 'themis-sandbox'
# A spawn that fails before restore leaves its work item unacked, and the dispatcher reclaims it onto a fresh spawn.
_MAX_RETRIES = 0


def _job_env(name: str, value: pulumi.Input[str]) -> gcp.cloudrunv2.JobTemplateTemplateContainerEnvArgs:
    return gcp.cloudrunv2.JobTemplateTemplateContainerEnvArgs(name=name, value=value)


def job_account(*, project: str, opts: pulumi.ResourceOptions | None = None) -> gcp.serviceaccount.Account:
    """The sandbox job's runtime service account, `themis-sandbox-job`.

    Top-level, so a fresh environment's targeted `up` creates it before the site grants it read on the datasets.
    """
    return gcp.serviceaccount.Account(
        'themis-sandbox-job',
        project=project,
        account_id='themis-sandbox-job',
        display_name='Themis sandbox job runtime',
        opts=pulumi.ResourceOptions.merge(
            opts,
            # Aliased to its URN as `SandboxJob`'s child, so the account is kept, not replaced.
            pulumi.ResourceOptions(
                aliases=[pulumi.Alias(parent=pulumi.create_urn('themis', 'themis:infra:SandboxJob'))]
            ),
        ),
    )


class SandboxJob(pulumi.ComponentResource):
    """The sandbox Cloud Run Job (one trusted worker container), running as the account it is given.

    One execution per spawn: the worker runs ``EnvironmentWorker.handle_item()`` for the claimed session
    and its exit-0 completes the execution. The worker is trusted — it holds the environment key and the
    session token (injected per-execution by the dispatcher's ``jobs.run``, never baked) — and runs every
    ``shell`` command inside a postern bubblewrap sandbox, so no untrusted code shares the container.

    Direct VPC egress on the shared services network reaches the internal-ingress auth, hello, evidence, sheaf
    and sample metadata services. There is no dedicated sandbox VPC and no
    egress firewall — the guest has zero network regardless, so containment rests on that rather than on
    shaping the trusted worker's egress.

    The Analysis repository the agent works in is a sheaf repository, mirrored inside the worker
    (sandbox-worker.md) and reached only through the sheaf service, which scopes every call by the session
    token the worker presents: the job holds no credential on the sheaf bucket.

    The job carries the three settings the worker serves a family's files by (sandbox-worker.md §"A session's
    files are read through the file channel"): the auth service's URL, where it resolves its session; the
    sample metadata service's URL, where it asks which files the session may read; and
    `dataset_storage_template`, the site's rule for naming the storage of a Project's dataset. The worker
    refuses a malformed template at the start of each execution, so the program refuses it first. The site
    grants the job's account read on that storage; the stack grants nothing on it.

    The worker serves every session the reference data, such as the reference genome that a CRAM is decoded
    against, from the resources bucket: the job carries the bucket's name, and its account reads the bucket.
    The grant is the whole bucket's, so the account can read everything in it. That is more than the worker
    serves, and no Project owns any of it.

    The job's two vCPUs and its memory limit hold the worker and the guest. A read through the file channel
    keeps the worker's server and the guest's tool busy at once, so the two share the vCPUs (family-data.md
    §"What the channel costs"). The worker passes a file's bytes on from storage as they
    arrive and keeps none. The memory limit covers the memory limit and the spill limit that the guest's SQL
    engine is opened with, because the engine spills into the guest's memory-backed /tmp, and about 1 GB for
    everything else (family-data.md §"The SQL engine is told the job's limits").

    Attributes:
        service_account_email: The job's runtime SA — ``run.invoker`` on the sheaf service its mirror runs
            over, on the hatch's forward targets, and on the auth and sample metadata services, each inert
            without the session token the worker holds; an object reader on the resources bucket; and a trace
            writer, for the spans of each session and its tool calls.
        job_name: The Job's name, for the dispatcher's ``run.jobs.run`` binding.
        alert: The page a failed execution posts.
    """

    def __init__(
        self,
        *,
        project: str,
        region: str,
        worker_image: pulumi.Input[str],
        service_account: gcp.serviceaccount.Account,
        network: pulumi.Input[str],
        subnetwork: pulumi.Input[str],
        hello_url: pulumi.Input[str],
        evidence_url: pulumi.Input[str],
        sheaf_url: pulumi.Input[str],
        auth_url: pulumi.Input[str],
        sample_metadata_url: pulumi.Input[str],
        dataset_storage_template: str,
        resources_bucket: pulumi.Input[str],
        task_timeout_seconds: int,
        trace_sample_ratio: float,
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        """Provision the job.

        Raises:
            ValueError: See `naming_templates.check_dataset_storage_template`.
        """
        naming_templates.check_dataset_storage_template(dataset_storage_template)
        super().__init__('themis:infra:SandboxJob', 'themis', None, opts)
        child = pulumi.ResourceOptions(parent=self)

        self.service_account_email = service_account.email
        grants.TraceWriter(
            'themis-sandbox', member=grants.service_account(service_account.email), project=project, opts=child
        )
        grants.BucketObjectReader(
            'themis-sandbox',
            member=grants.service_account(service_account.email),
            bucket=resources_bucket,
            target='resources',
            opts=child,
        )

        job = gcp.cloudrunv2.Job(
            'themis-sandbox-job',
            project=project,
            location=region,
            name=_JOB_NAME,
            deletion_protection=False,
            template=gcp.cloudrunv2.JobTemplateArgs(
                template=gcp.cloudrunv2.JobTemplateTemplateArgs(
                    service_account=service_account.email,
                    # The ultimate backstop, sized to the longest legitimate session (§6); not Cloud Run's
                    # short default, which would kill a long agent-backgrounded computation.
                    timeout=f'{task_timeout_seconds}s',
                    max_retries=_MAX_RETRIES,
                    # Private ranges only: the services network's DNS keeps the worker's calls to the
                    # internal-ingress services on the VPC (services_network.py), and its calls to public hosts
                    # never enter it. The trusted worker's public egress is unrestricted; the guest has no network.
                    vpc_access=gcp.cloudrunv2.JobTemplateTemplateVpcAccessArgs(
                        egress='PRIVATE_RANGES_ONLY',
                        network_interfaces=[
                            gcp.cloudrunv2.JobTemplateTemplateVpcAccessNetworkInterfaceArgs(
                                network=network, subnetwork=subnetwork
                            )
                        ],
                    ),
                    containers=[
                        gcp.cloudrunv2.JobTemplateTemplateContainerArgs(
                            name='worker',
                            image=worker_image,
                            envs=[
                                _job_env('THEMIS_HELLO_URL', hello_url),
                                _job_env('THEMIS_EVIDENCE_URL', evidence_url),
                                _job_env('THEMIS_SHEAF_URL', sheaf_url),
                                _job_env('THEMIS_AUTH_URL', auth_url),
                                _job_env('THEMIS_SAMPLE_METADATA_URL', sample_metadata_url),
                                _job_env('THEMIS_DATASET_STORAGE_TEMPLATE', dataset_storage_template),
                                _job_env('THEMIS_RESOURCES_BUCKET', resources_bucket),
                                _job_env('THEMIS_SANDBOX_HOST_UID', str(_GUEST_HOST_UID)),
                                _job_env('THEMIS_SANDBOX_HOST_GID', str(_GUEST_HOST_GID)),
                                _job_env('THEMIS_TRACE_SAMPLE_RATIO', str(trace_sample_ratio)),
                            ],
                            # Bounds the trusted worker + the co-located guest together (the one-session
                            # blast radius review L3 accepts): a guest memory bomb OOMs only this execution.
                            resources=gcp.cloudrunv2.JobTemplateTemplateContainerResourcesArgs(
                                limits={'cpu': '2', 'memory': '4Gi'}
                            ),
                        ),
                    ],
                ),
            ),
            opts=child,
        )
        self.job_name = job.name
        self.alert = alerts.JobAlert(
            job_name=_JOB_NAME,
            title='a sandbox',
            meaning=(
                "An agent session's sandbox failed. If it failed before restoring the session's workspace, a fresh "
                'sandbox takes the session over within about ten minutes; if it failed later, the work of that '
                'session stopped.'
            ),
            steps=[
                'No line "serving session <id>": the sandbox failed at startup, before taking the session, and a '
                'fresh one takes it over. A line "isolation self-test failed, refusing to serve" means the sandbox '
                'could not isolate its guest.',
                'A line "FileChannelStartError", "while nothing had asked it to stop", "self-test of the file '
                'channel\'s port forward" or "ChannelProofError", and no line "restored /workspace": the process that '
                "serves the session's files to the guest did not start, ended, or could not be read through from a "
                'guest. The sandbox failed before it took the session on for good, and a fresh one takes it over. The '
                'lines that start "ERROR:themis.services.sandbox_worker.file_channel_process" are that process\'s own '
                'and say what it met.',
                'A line "MalformedFileMapError" and no line "restored /workspace": the session\'s file map was too '
                "long for the sandbox to hand to that process. The error is the sandbox's own. It started no "
                'process, so the log has no line of one.',
                'A line "restore failed; acking and stopping the work item": the session\'s repository refused the '
                'restore, and that session has ended.',
                'After a line "restored /workspace", the session was under way, and the lines that follow say why it '
                'stopped.',
                'A line "while nothing had asked it to stop" after "restored /workspace": the process that serves the '
                "session's files ended under a running session, so the sandbox pushed the session's work and ended "
                'the session. With "did not stop cleanly", the process failed only as the session ended. Its lines '
                'that start "ERROR:themis.services.sandbox_worker.file_channel_process" say why, and its last line '
                'states its exit status.',
                'Several sandboxes failing together point at the worker image or a service it calls, not at one '
                'session.',
            ],
            max_retries=_MAX_RETRIES,
        )
        self.register_outputs({'service_account_email': self.service_account_email, 'job_name': self.job_name})
