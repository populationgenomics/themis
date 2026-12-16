"""Self-hosted sandbox: the session-token key, the dispatcher, and the sandbox Cloud Run Job (sandbox-worker.md).

It provisions:

- the use-only KMS MAC key that signs per-session tokens (§7),
- the dispatcher service, which starts an execution of the job when the session store decides that an Analysis
  needs a worker, and
- the sandbox Cloud Run Job.

The Job is a single trusted container: the worker, which hosts the harness that runs the agent loop in a postern
bubblewrap sandbox of its own and runs each tool call in another (empty netns), whose only exit is a
method-allowlisted hatch. There is no dedicated VPC / egress firewall / NAT / DNS sinkhole and no internal load
balancer: a guest has zero network by construction, and the trusted worker reaches the internal-ingress services
over Direct VPC egress on the shared services network. The SA-scoped bindings are granted where the consuming
identities are wired (the program entrypoint).
"""

from __future__ import annotations

import pulumi
import pulumi_gcp as gcp

from themis_infra import alerts, cloud_run, grants, naming_templates, secrets, services_network

DISPATCHER_SERVICE_NAME = 'themis-dispatcher'
# One instance serves a sweep and the wake-ups that arrive beside it; the rest is headroom.
_DISPATCHER_MAX_INSTANCES = 3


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
    """The dispatcher Cloud Run service (internal ingress) and its narrowly-scoped SA.

    The service has two routes besides its health check: one receives a wake-up from the session store's Cloud
    Tasks queue, the other the sweep from Cloud Scheduler (sandbox-worker.md §"The dispatcher's wake route"). Both
    callers are Google event sources in the service's own project, which internal ingress admits at the `run.app`
    URL, and no load-balancer backend fronts the service. Cloud Run's invoker check is the service's whole check
    of a caller, so the program grants `run.invoker` to the wake-up invoker account and the sweep's scheduler
    account and to no other (`wake.py`, `infra/__main__.py`).

    For each wake-up, and for each session a sweep lists, the service derives the session's token, asks the
    session store at `THEMIS_SESSION_STORE_URL` whether the Analysis needs a worker, and starts an execution of
    the sandbox job where the answer is to start one. It reaches the session store over the services network.

    The service scales to zero and bills CPU only while it handles a request, which is what keeps a sweep that
    finds nothing to the cost of one short request (session-store.md, "The sweep"). `infra/tests/test_wake.py`
    holds both settings.

    Attributes:
        service_account_email: The runtime SA: MAC signer on the session-token key, writer of the sweep's
            measurement, and (bound in the program) the runner of the sandbox job and a caller of the session
            store.
        service_name: The Cloud Run service's name, the subject of the program's invoker bindings.
        url: The service's `run.app` URL, built from its name: what a wake-up task and the sweep's schedule are
            addressed to, and the audience of their identity tokens. It resolves once Cloud Run reports serving
            the service at it.
    """

    def __init__(
        self,
        *,
        project: str,
        project_number: str,
        region: str,
        image: pulumi.Input[str],
        session_store_url: pulumi.Input[str],
        session_token_key_id: pulumi.Input[str],
        session_token_key_version: pulumi.Input[str],
        sandbox_job_name: pulumi.Input[str],
        services_net: services_network.ServicesNetwork,
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        """Provision the runtime SA, its grants and the service.

        Args:
            project: The GCP project.
            project_number: The project's numeric id, part of the service's built URL.
            region: The service's region.
            image: The container image.
            session_store_url: The session store's URL, where the service asks for each decision.
            session_token_key_id: The MAC key a session's token is derived with, which the SA may sign with.
            session_token_key_version: The version of that key the service derives with. It is the web tier's:
                another version derives other tokens, which resolve to no Analysis.
            sandbox_job_name: The Cloud Run Job the service starts executions of.
            services_net: The network the service reaches the session store over.
            opts: Resource options (dependency wiring).
        """
        super().__init__('themis:infra:DispatcherService', 'themis', None, opts)
        child = pulumi.ResourceOptions(parent=self)

        service_account = gcp.serviceaccount.Account(
            'themis-dispatcher-runtime',
            project=project,
            account_id=DISPATCHER_SERVICE_NAME,
            display_name='Themis sandbox dispatcher runtime',
            opts=child,
        )
        self.service_account_email = service_account.email
        member = pulumi.Output.concat('serviceAccount:', service_account.email)

        grants.SessionBearerDeriver(
            'themis-dispatcher',
            member=member,
            key=session_token_key_id,
            prior=grants.Prior('themis-dispatcher-mac-signer', parent=self),
            opts=child,
        )
        # The two gauges each sweep writes; the service records no spans.
        grants.TelemetryWriter('themis-dispatcher', member=member, project=project, opts=child)

        service = gcp.cloudrunv2.Service(
            'themis-dispatcher-service',
            project=project,
            name=DISPATCHER_SERVICE_NAME,
            location=region,
            deletion_protection=False,
            # Cloud Tasks and Cloud Scheduler in the same project, calling the run.app URL, count as internal
            # traffic. IAM require-auth still applies: each call carries the token of an account that holds
            # `run.invoker`.
            ingress='INGRESS_TRAFFIC_INTERNAL_ONLY',
            template=gcp.cloudrunv2.ServiceTemplateArgs(
                service_account=service_account.email,
                execution_environment=cloud_run.EXECUTION_ENVIRONMENT,
                scaling=gcp.cloudrunv2.ServiceTemplateScalingArgs(
                    min_instance_count=0, max_instance_count=_DISPATCHER_MAX_INSTANCES
                ),
                # Direct VPC egress on the services network, private ranges only: the session store is reached
                # over it, and Cloud KMS and the Cloud Run Admin API off it (services_network.py).
                vpc_access=gcp.cloudrunv2.ServiceTemplateVpcAccessArgs(
                    network_interfaces=[
                        gcp.cloudrunv2.ServiceTemplateVpcAccessNetworkInterfaceArgs(
                            network=services_net.network, subnetwork=services_net.subnetwork
                        )
                    ],
                    egress='PRIVATE_RANGES_ONLY',
                ),
                containers=[
                    gcp.cloudrunv2.ServiceTemplateContainerArgs(
                        image=image,
                        # Stated, though it is the default of a container that sets no limits: a limit added
                        # here would otherwise deploy with CPU always allocated, and the sweep's idle cost
                        # depends on request-billed CPU.
                        resources=gcp.cloudrunv2.ServiceTemplateContainerResourcesArgs(cpu_idle=True),
                        envs=[
                            _env('THEMIS_SESSION_STORE_URL', session_store_url),
                            _env('THEMIS_SESSION_TOKEN_KEY_VERSION', session_token_key_version),
                            _env('THEMIS_SANDBOX_JOB_PROJECT', project),
                            _env('THEMIS_SANDBOX_JOB_REGION', region),
                            _env('THEMIS_SANDBOX_JOB_NAME', sandbox_job_name),
                        ],
                        ports=gcp.cloudrunv2.ServiceTemplateContainerPortsArgs(container_port=8080),  # HTTP/1.1
                        startup_probe=cloud_run.http_startup_probe('/healthz'),
                    )
                ],
            ),
            opts=child,
        )
        self.service_name = service.name
        self.url = cloud_run.reported_url(
            service,
            cloud_run.service_url(name=DISPATCHER_SERVICE_NAME, project_number=project_number, region=region),
        )
        self.register_outputs(
            {
                'service_account_email': self.service_account_email,
                'service_name': self.service_name,
                'url': self.url,
            }
        )


# The host uid and gid bwrap drops to, so the guest is a uid that owns nothing in the worker image rather than root
# (sandbox-worker.md §"The guest runs as a uid that owns nothing").
_GUEST_HOST_UID = 61000
_GUEST_HOST_GID = 61000
# The host uid and gid of the harness's sandbox. The kernel counts a user's processes across the whole job, so the
# harness runs as a user of its own and a fork bomb in a guest cannot use up its limit.
_HARNESS_HOST_UID = 61001
_HARNESS_HOST_GID = 61001
_JOB_NAME = 'themis-sandbox'
# The platform retries no execution. The sweep starts another for an Analysis that still has work, and the session
# store counts those starts, so an Analysis whose starts keep failing stops getting them.
_MAX_RETRIES = 0


def _job_env(name: str, value: pulumi.Input[str]) -> gcp.cloudrunv2.JobTemplateTemplateContainerEnvArgs:
    return gcp.cloudrunv2.JobTemplateTemplateContainerEnvArgs(name=name, value=value)


def job_account(*, project: str, opts: pulumi.ResourceOptions | None = None) -> gcp.serviceaccount.Account:
    """The sandbox job's runtime service account, `themis-sandbox-job`.

    Top-level, so a fresh environment's targeted `up` creates it before the site grants it read on the datasets.
    The Anthropic federation rule under which the worker gets its token for model requests pins this account's
    email and its unique id (../../docs/runbooks/claude-api-wif.md). The unique id is never reissued, so `protect`
    and `retain_on_delete` refuse a delete or replace that would strand the rule.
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
                protect=True,
                retain_on_delete=True,
                aliases=[pulumi.Alias(parent=pulumi.create_urn('themis', 'themis:infra:SandboxJob'))],
            ),
        ),
    )


class SandboxJob(pulumi.ComponentResource):
    """The sandbox Cloud Run Job (one trusted worker container), running as the account it is given.

    One execution serves one Analysis for one run of its agent. The dispatcher starts it and hands it the
    session's id and token per execution, never baked. The worker is trusted: it holds the session token and
    exchanges its account's identity for the token that model requests carry. It hosts the harness, the process
    that runs the agent loop, in a postern bubblewrap sandbox that holds no credential and has no network, and it
    runs every tool call of the agent in a sandbox of the same kind, so no untrusted code shares the container
    (sandbox-worker.md, agent-harness.md).

    Direct VPC egress on the shared services network reaches the internal-ingress auth, hello, evidence, sheaf,
    sample metadata and session store services. There is no dedicated sandbox VPC and no
    egress firewall — the guest has zero network regardless, so containment rests on that rather than on
    shaping the trusted worker's egress.

    The Analysis repository the agent works in is a sheaf repository, mirrored inside the worker
    (sandbox-worker.md) and reached only through the sheaf service, which scopes every call by the session
    token the worker presents: the job holds no credential on the sheaf bucket. The transcript and the writer
    lease are the session store's, reached at `THEMIS_SESSION_STORE_URL` under the same token.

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

    The worker forwards the harness's model requests to the Messages API under a federation rule that pins the
    job's account (../../docs/runbooks/claude-api-wif.md): the job carries the rule's four ids, which are
    identifiers and no credential. It also carries the ids of the models the deployment offers, read from Secret
    Manager at the start of each execution, as the web tier reads the same list.

    The image states where it holds the harness's root file system, the harness's manifest and the agent's
    skills (`THEMIS_HARNESS_ROOTFS`, `THEMIS_HARNESS_MANIFEST`, `THEMIS_SKILLS_DIR`, in the worker's
    Dockerfile). The job sets none of the three, because a value here would replace the image's own.

    The job's four vCPUs and its memory limit hold the worker, the file channel's process, the harness and up to
    four guests at once (sandbox-worker.md §"The job's memory and CPUs"). A read through the file channel keeps
    the worker's server and the guest's tool busy at once (family-data.md §"What the channel costs"), and four
    guests and the harness add to that load. The worker passes a file's bytes on from storage as they
    arrive and keeps none. The memory limit covers the memory limit and the spill limit that a guest's SQL
    engine is opened with, because the engine spills into the guest's memory-backed /tmp and one process holds
    the engine at a time (family-data.md §"The SQL engine is told the job's limits"); an allowance for the
    harness, which nothing but the job's limit bounds; and an allowance for everything else. Both figures are
    starting points with no measurement behind them.

    Attributes:
        service_account_email: The job's runtime SA: ``run.invoker`` on the sheaf service its mirror runs
            over, on the hatch's forward targets, and on the auth, sample metadata and session store services,
            each inert without the session token the worker holds; an object reader on the resources bucket; a
            reader of the model ids' secret; and a writer of traces, for the spans of each session and its tool
            calls, and of metrics, for the count of the tokens of each model request.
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
        session_store_url: pulumi.Input[str],
        dataset_storage_template: naming_templates.DatasetStorageTemplate,
        resources_bucket: pulumi.Input[str],
        anthropic_agent_model_ids: secrets.StackSecret,
        anthropic_federation_rule_id: str,
        anthropic_organization_id: str,
        anthropic_service_account_id: str,
        anthropic_workspace_id: str,
        task_timeout_seconds: int,
        trace_sample_ratio: float,
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        super().__init__('themis:infra:SandboxJob', 'themis', None, opts)
        child = pulumi.ResourceOptions(parent=self)

        self.service_account_email = service_account.email
        member = grants.service_account(service_account.email)
        # The spans of each session, and the request-token counter that the model exit feeds
        # (`themis/telemetry`).
        grants.ServiceTelemetry('themis-sandbox', member=member, project=project, opts=child)
        grants.BucketObjectReader(
            'themis-sandbox',
            member=member,
            bucket=resources_bucket,
            target='resources',
            opts=child,
        )
        # Each execution reads the ids of the models the deployment offers as it starts.
        model_ids_reader = grants.SecretReader(
            'themis-sandbox',
            member=member,
            secret=anthropic_agent_model_ids.secret.secret_id,
            project=project,
            target='anthropic-agent-model-ids',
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
                    # The ultimate backstop, sized to the longest legitimate execution; not Cloud Run's
                    # short default, which would stop a run that goes on for hours.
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
                                _job_env('THEMIS_SESSION_STORE_URL', session_store_url),
                                _job_env('THEMIS_DATASET_STORAGE_TEMPLATE', dataset_storage_template.template),
                                _job_env('THEMIS_RESOURCES_BUCKET', resources_bucket),
                                _job_env('THEMIS_SANDBOX_HOST_UID', str(_GUEST_HOST_UID)),
                                _job_env('THEMIS_SANDBOX_HOST_GID', str(_GUEST_HOST_GID)),
                                _job_env('THEMIS_HARNESS_HOST_UID', str(_HARNESS_HOST_UID)),
                                _job_env('THEMIS_HARNESS_HOST_GID', str(_HARNESS_HOST_GID)),
                                # The `location` label the request-token counter's series carry.
                                _job_env('THEMIS_SANDBOX_LOCATION', region),
                                # The model exit's credentials: keyless WIF (Path B), the job account's own
                                # svac + rule (../../docs/runbooks/claude-api-wif.md).
                                _job_env('ANTHROPIC_FEDERATION_RULE_ID', anthropic_federation_rule_id),
                                _job_env('ANTHROPIC_ORGANIZATION_ID', anthropic_organization_id),
                                _job_env('ANTHROPIC_SERVICE_ACCOUNT_ID', anthropic_service_account_id),
                                _job_env('ANTHROPIC_WORKSPACE_ID', anthropic_workspace_id),
                                # A JSON list, read at `latest` as each execution starts.
                                gcp.cloudrunv2.JobTemplateTemplateContainerEnvArgs(
                                    name='THEMIS_ANTHROPIC_AGENT_MODEL_IDS',
                                    value_source=gcp.cloudrunv2.JobTemplateTemplateContainerEnvValueSourceArgs(
                                        secret_key_ref=gcp.cloudrunv2.JobTemplateTemplateContainerEnvValueSourceSecretKeyRefArgs(
                                            secret=anthropic_agent_model_ids.secret.secret_id, version='latest'
                                        ),
                                    ),
                                ),
                                _job_env('THEMIS_TRACE_SAMPLE_RATIO', str(trace_sample_ratio)),
                            ],
                            # Bounds the trusted worker, the harness and the co-located guests together: a guest
                            # memory bomb OOMs only this execution, the harness and the other guests with it.
                            # 8Gi holds the SQL engine's two limits (3 GB), the harness's allowance (2 GB) and
                            # the allowance for the rest (1 GB), with the remainder for what four guests write
                            # to their memory-backed /tmp; 4 vCPUs are shared by four guests, the harness and
                            # the file channel.
                            resources=gcp.cloudrunv2.JobTemplateTemplateContainerResourcesArgs(
                                limits={'cpu': '4', 'memory': '8Gi'}
                            ),
                        ),
                    ],
                ),
            ),
            # Cloud Run checks the runtime account's read of the secret's `latest` when it creates the job.
            opts=pulumi.ResourceOptions.merge(
                child, pulumi.ResourceOptions(depends_on=[anthropic_agent_model_ids.version, model_ids_reader])
            ),
        )
        self.job_name = job.name
        self.alert = alerts.JobAlert(
            job_name=_JOB_NAME,
            title='a sandbox',
            meaning=(
                "An execution of the sandbox job, which runs one Analysis's agent, failed. If the Analysis still "
                'has work, a sweep starts another execution for it within minutes: after the time allowed for a '
                'start when the start failed, and after the writer lease has expired when a run was cut off. An '
                'Analysis whose starts keep failing gets no further execution, and the alert on an Analysis that '
                'waits for a worker opens.'
            ),
            steps=[
                'A line "required environment variable" or "refusing to serve": the execution failed at its start, '
                'on a setting that the job or its image lacks, or because the sandbox could not isolate a guest. '
                'Every execution fails the same way until a deploy repairs it.',
                'A line "FileChannelStartError", "while nothing had asked it to stop", "self-test of the file '
                'channel\'s port forward" or "ChannelProofError", and no line "restored /workspace": the process that '
                "serves the session's files to the guest did not start, ended, or could not be read through from a "
                'guest. The execution failed before it took the writer lease, and a sweep starts another. The '
                'lines that start "ERROR:themis.services.sandbox_worker.file_channel_process" are that process\'s own '
                'and say what it met.',
                'A line "MalformedFileMapError" and no line "restored /workspace": the session\'s file map was too '
                "long for the sandbox to hand to that process. The error is the sandbox's own. It started no "
                'process, so the log has no line of one.',
                'After a line "restored /workspace", the execution had the workspace and went on to the writer lease '
                'and the harness. The lines that follow say why it stopped: a lease that was lost, a harness that '
                'exited unasked, or a model exit that stopped serving.',
                "A model request that Anthropic refuses for its credential points at the federation rule of the job's "
                f'account: [Claude API workload identity]({alerts.repository_url("docs/runbooks/claude-api-wif.md")}).',
                'A line "while nothing had asked it to stop" after "restored /workspace": the process that serves the '
                "session's files ended under a running session, so the sandbox pushed the session's work and ended "
                'the execution. With "did not stop cleanly", the process failed only as the execution ended. Its lines '
                'that start "ERROR:themis.services.sandbox_worker.file_channel_process" say why, and its last line '
                'states its exit status.',
                'Several sandboxes failing together point at the worker image or a service it calls, not at one '
                'Analysis.',
            ],
            max_retries=_MAX_RETRIES,
        )
        self.register_outputs({'service_account_email': self.service_account_email, 'job_name': self.job_name})
