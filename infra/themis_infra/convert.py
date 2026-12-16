"""The full-text work lane: two Cloud Tasks queues, each delivering to its own deployment of one worker.

Architecture B (`docs/design/evidence-fulltext.md`): all fetch/convert work lives in a separate worker,
so the evidence read image stays lean. A Cloud Task pushes `POST /convert` with a `WorkRequest` to the worker,
which runs the litcache producer (OA XML → markdown, else PDF LLM-OCR) off any request path.

The evidence service puts its requests on the interactive queue: `MaybeIngestPapers` creates one task
per paper that comes back PENDING, named for the paper and the main-text target, whether the paper was
already in the corpus or brought in by that same call. Every other writer, and the sweep, uses the bulk
queue, so an agent's request never waits behind a bulk run's backlog. The grants to enqueue are the
program's, since neither a queue nor the invoker knows its caller.

- `WorkQueues` — the interactive and bulk Cloud Tasks queues. Their concurrency caps are capacity
  limits: they protect the worker's memory and pace its calls out, and do not bound spend; bounded
  retries stop a request that keeps failing.
- `ConvertWorker` — the worker's two Cloud Run services (internal ingress, require-auth) and the one
  runtime SA they share (object read/write on the litcache bucket; the Claude API by workload identity
  federation; each transcription's token counts to Cloud Monitoring through the Telemetry API). The
  interactive service serves one request per instance; the bulk service serves many on each of a few
  high-memory instances (`docs/design/evidence-fulltext.md`).
- `ConversionInvoker` — the identity whose OIDC token the task carries: `run.invoker` on both
  services, and the Cloud Tasks service agent may mint its token. Whatever enqueues needs `actAs` on it.
- `WorkSweep` — the scheduled sweep: a Cloud Run job on the worker's image that reads every paper and
  asks, on the bulk queue, for each one on which a step has work (`themis.litcache.sweep`).
"""

from __future__ import annotations

import dataclasses

import pulumi
import pulumi_gcp as gcp

from themis_infra import alerts, cloud_run, grants

# How many requests each queue dispatches at once. Each service has exactly the instances its queue
# fills, so a full queue never waits for one, and neither queue's work lands on the other's instances.
_INTERACTIVE_CONCURRENT_DISPATCHES = 5
# The bulk service: requests one instance serves at once, and the most instances it runs. One pdfium
# child process per instance keeps up with about this many requests, so more concurrency is more
# instances. The bulk queue dispatches their product.
_BULK_REQUESTS_PER_INSTANCE = 16
_BULK_MAX_INSTANCES = 8
_BULK_CONCURRENT_DISPATCHES = _BULK_REQUESTS_PER_INSTANCE * _BULK_MAX_INSTANCES
# Bounded retries. Cloud Tasks has no dead-letter destination — an exhausted task is simply deleted,
# leaving the paper as it was for the sweep to find. 1 attempt + 4 retries at a doubling 30s spreads a
# transient failure (model-API overload, a fetch blip) over ~7.5 minutes; the ceiling binds only if the
# attempt count is raised. The job log, not this count, bounds what one PDF's transcription costs.
_MAX_ATTEMPTS = 5
_MIN_BACKOFF = '30s'
_MAX_BACKOFF = '600s'
# The request timeout: Cloud Tasks' 30-minute dispatch-deadline maximum, which the enqueuer sets on
# each task (`themis.litcache.work.DISPATCH_DEADLINE`). Equal, so neither side abandons a request the
# other is still running, and the job log reads a begun attempt older than this as dead.
_REQUEST_TIMEOUT = '1800s'
# Every six hours: a lost or refused request waits at most this long to be asked again. A pass asks again for every
# paper still waiting in the queue, so a shorter period multiplies a backlog's tasks.
_SWEEP_SCHEDULE = '0 */6 * * *'
_SWEEP_JOB_NAME = 'themis-work-sweep'
# One pass reads every manifest and job log; generous against a corpus in the tens of thousands.
_SWEEP_TIMEOUT = '3000s'
# A failed pass is not retried: the next one, scheduled or by hand, asks for the same papers.
_SWEEP_MAX_RETRIES = 0


def _queue(
    name: str, *, project: str, region: str, concurrent_dispatches: int, opts: pulumi.ResourceOptions | None
) -> gcp.cloudtasks.Queue:
    return gcp.cloudtasks.Queue(
        name,
        project=project,
        location=region,
        name=name,
        rate_limits=gcp.cloudtasks.QueueRateLimitsArgs(max_concurrent_dispatches=concurrent_dispatches),
        retry_config=gcp.cloudtasks.QueueRetryConfigArgs(
            max_attempts=_MAX_ATTEMPTS,
            min_backoff=_MIN_BACKOFF,
            max_backoff=_MAX_BACKOFF,
        ),
        opts=opts,
    )


class WorkQueues(pulumi.ComponentResource):
    """The interactive and bulk queues into the worker, returned so each enqueuer's grant can name its queue.

    Attributes:
        interactive: The queue `MaybeIngestPapers` puts an agent's requests on. It keeps the lane's first
            queue name, `themis-convert`, because a deleted queue's name cannot be reused for a week.
        bulk: The queue every other writer and the sweep put their requests on.
    """

    def __init__(self, *, project: str, region: str, opts: pulumi.ResourceOptions | None = None) -> None:
        super().__init__('themis:infra:WorkQueues', 'themis', None, opts)
        # Aliased to its root-level URN, so it is updated in place rather than replaced.
        self.interactive = _queue(
            'themis-convert',
            project=project,
            region=region,
            concurrent_dispatches=_INTERACTIVE_CONCURRENT_DISPATCHES,
            opts=pulumi.ResourceOptions(parent=self, aliases=[pulumi.Alias(parent=pulumi.ROOT_STACK_RESOURCE)]),
        )
        self.bulk = _queue(
            'themis-convert-bulk',
            project=project,
            region=region,
            concurrent_dispatches=_BULK_CONCURRENT_DISPATCHES,
            opts=pulumi.ResourceOptions(parent=self),
        )
        self.register_outputs({})


def _env(name: str, value: pulumi.Input[str]) -> gcp.cloudrunv2.ServiceTemplateContainerEnvArgs:
    return gcp.cloudrunv2.ServiceTemplateContainerEnvArgs(name=name, value=value)


@dataclasses.dataclass(frozen=True)
class _Deployment:
    """One of the worker's Cloud Run services, sized for the queue that delivers to it.

    Attributes:
        name: The service name.
        requests_per_instance: How many requests one instance serves at once. The worker sizes the
            thread pool each request's producer runs on from it (`THEMIS_CONVERT_CONCURRENCY`).
        max_instances: The most instances the service runs.
        cpu: The CPU limit per instance.
        memory: The memory limit per instance: its requests' PDFs and page images at once, beside the
            server and its pdfium process.
    """

    name: str
    requests_per_instance: int
    max_instances: int
    cpu: str
    memory: str


_INTERACTIVE = _Deployment(
    name='themis-convert-worker',
    requests_per_instance=1,
    max_instances=_INTERACTIVE_CONCURRENT_DISPATCHES,
    cpu='2',
    memory='4Gi',
)
# Memory: a request at worst holds a PDF at the open-access fetch cap (100 MB), its page images within the
# request byte budget (~24 MB) and their encoded request body (~64 MB), so about 250 MB; sixteen of those
# is ~4 GB, beside the server and the pdfium process holding one PDF.
_BULK = _Deployment(
    name='themis-convert-bulk-worker',
    requests_per_instance=_BULK_REQUESTS_PER_INSTANCE,
    max_instances=_BULK_MAX_INSTANCES,
    cpu='2',
    memory='8Gi',
)
# A worker exports its metrics under the name of its Cloud Run service, which is the `job` label of its series.
SERVICE_NAMES = (_INTERACTIVE.name, _BULK.name)


def _worker_service(
    deployment: _Deployment,
    *,
    project: str,
    region: str,
    image: pulumi.Input[str],
    service_account_email: pulumi.Input[str],
    envs: list[gcp.cloudrunv2.ServiceTemplateContainerEnvArgs],
    opts: pulumi.ResourceOptions,
) -> gcp.cloudrunv2.Service:
    return gcp.cloudrunv2.Service(
        deployment.name,
        project=project,
        name=deployment.name,
        location=region,
        deletion_protection=False,
        # Cloud Tasks in the same project pushing to the run.app URL counts as internal traffic. IAM
        # require-auth still applies: only ConversionInvoker's SA holds run.invoker, so the task must
        # carry its OIDC token.
        ingress='INGRESS_TRAFFIC_INTERNAL_ONLY',
        template=gcp.cloudrunv2.ServiceTemplateArgs(
            service_account=service_account_email,
            execution_environment=cloud_run.EXECUTION_ENVIRONMENT,
            scaling=gcp.cloudrunv2.ServiceTemplateScalingArgs(
                min_instance_count=0,
                max_instance_count=deployment.max_instances,
            ),
            # The conversion is the request (I/O-bound on the model API); Cloud Run keeps CPU
            # allocated for its duration, up to this timeout.
            timeout=_REQUEST_TIMEOUT,
            max_instance_request_concurrency=deployment.requests_per_instance,
            containers=[
                gcp.cloudrunv2.ServiceTemplateContainerArgs(
                    image=image,
                    envs=[*envs, _env('THEMIS_CONVERT_CONCURRENCY', str(deployment.requests_per_instance))],
                    ports=gcp.cloudrunv2.ServiceTemplateContainerPortsArgs(container_port=8080),  # HTTP/1.1
                    resources=gcp.cloudrunv2.ServiceTemplateContainerResourcesArgs(
                        limits={'cpu': deployment.cpu, 'memory': deployment.memory}
                    ),
                    startup_probe=cloud_run.http_startup_probe('/healthz'),
                )
            ],
        ),
        opts=opts,
    )


class ConvertWorker(pulumi.ComponentResource):
    """The convert worker's two Cloud Run services (internal ingress, IAM-gated) and their shared runtime SA.

    Attributes:
        service_account_email: The runtime SA's email — object read/write on the litcache bucket, and
            the `email` claim the Anthropic federation rule matches (Path B, claude-api-wif.md).
        service_account_unique_id: The runtime SA's numeric unique id — the stable `sub` claim that
            rule pins. Never reissued, so a replacement account cannot inherit the pin.
        interactive_service_name: The interactive service's name, for the invoker's `run.invoker` binding.
        interactive_url: Its `run.app` URL — the `/convert` target a task on the interactive queue names.
        bulk_service_name: The bulk service's name, for the invoker's `run.invoker` binding.
        bulk_url: Its `run.app` URL — the `/convert` target a task on the bulk queue names.
    """

    def __init__(
        self,
        *,
        project: str,
        region: str,
        image: pulumi.Input[str],
        fulltext_bucket: pulumi.Input[str],
        resources_bucket: pulumi.Input[str],
        anthropic_federation_rule_id: str,
        anthropic_organization_id: str,
        anthropic_service_account_id: str,
        anthropic_workspace_id: str,
        trace_sample_ratio: float,
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        super().__init__('themis:infra:ConvertWorker', 'themis', None, opts)
        child = pulumi.ResourceOptions(parent=self)

        # Dedicated runtime identity: the worker reads seed PDFs and writes back renderings/markers,
        # and is the Claude API's federation client. protect + retain_on_delete because the registered
        # federation rule pins this SA's unique_id, which is never reissued — a delete/replace would
        # strand it. Both services run as it, so one rule covers both.
        service_account = gcp.serviceaccount.Account(
            'themis-convert-worker-runtime',
            project=project,
            account_id='themis-convert-worker',
            display_name='Themis full-text convert worker runtime',
            opts=pulumi.ResourceOptions.merge(child, pulumi.ResourceOptions(protect=True, retain_on_delete=True)),
        )
        self.service_account_email = service_account.email
        self.service_account_unique_id = service_account.unique_id

        # Read the manifest and seed PDF, write back the rendering and `.fetch_outcome` marker. Read-write
        # rather than read + create: the manifest commit replaces `manifest.pb`, and a GCS replace needs
        # `objects.delete`, which objectCreator withholds.
        grants.BucketObjectReadWriter(
            'themis-convert-worker',
            member=service_account.member,
            bucket=fulltext_bucket,
            role='roles/storage.objectUser',
            target='fulltext',
            prior=grants.Prior('themis-convert-worker-fulltext', parent=self),
            opts=child,
        )
        # The reference stores and genomes the variant steps validate against, read in place.
        grants.BucketObjectReader(
            'themis-convert-worker',
            member=service_account.member,
            bucket=resources_bucket,
            target='resources',
            opts=child,
        )
        # The request-token counter each transcription feeds, and the worker's spans (`themis/telemetry`).
        grants.ServiceTelemetry('themis-convert-worker', member=service_account.member, project=project, opts=child)

        envs = [
            _env('THEMIS_FULLTEXT_BUCKET', fulltext_bucket),
            _env('THEMIS_RESOURCES_BUCKET', resources_bucket),
            _env('THEMIS_TRACE_SAMPLE_RATIO', str(trace_sample_ratio)),
            # PDF-OCR client credentials: keyless WIF (Path B), its own svac + rule
            # (../../docs/runbooks/claude-api-wif.md).
            _env('ANTHROPIC_FEDERATION_RULE_ID', anthropic_federation_rule_id),
            _env('ANTHROPIC_ORGANIZATION_ID', anthropic_organization_id),
            _env('ANTHROPIC_SERVICE_ACCOUNT_ID', anthropic_service_account_id),
            _env('ANTHROPIC_WORKSPACE_ID', anthropic_workspace_id),
        ]
        interactive, bulk = (
            _worker_service(
                deployment,
                project=project,
                region=region,
                image=image,
                service_account_email=service_account.email,
                envs=envs,
                opts=child,
            )
            for deployment in (_INTERACTIVE, _BULK)
        )
        self.interactive_service_name = interactive.name
        self.interactive_url = interactive.uri
        self.bulk_service_name = bulk.name
        self.bulk_url = bulk.uri
        self.register_outputs(
            {
                'service_account_email': self.service_account_email,
                'service_account_unique_id': self.service_account_unique_id,
                'interactive_service_name': self.interactive_service_name,
                'interactive_url': self.interactive_url,
                'bulk_service_name': self.bulk_service_name,
                'bulk_url': self.bulk_url,
            }
        )


class ConversionInvoker(pulumi.ComponentResource):
    """The identity a conversion task carries: its OIDC token authenticates the push to the worker.

    Attributes:
        service_account_email: The invoker SA's email — the `oidc_token` identity an enqueuer names
            on each task it creates.
        service_account_id: The invoker SA's fully-qualified resource name — the target of the
            enqueuer's `actAs` grant.
        tasks_service_agent: The IAM member of the project's Cloud Tasks service agent, which mints the token of
            every task in the project, whichever queue and invoker account it names.
    """

    def __init__(
        self,
        *,
        project: str,
        region: str,
        interactive_service_name: pulumi.Input[str],
        bulk_service_name: pulumi.Input[str],
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        super().__init__('themis:infra:ConversionInvoker', 'themis', None, opts)
        child = pulumi.ResourceOptions(parent=self)

        service_account = gcp.serviceaccount.Account(
            'themis-convert-invoker',
            project=project,
            account_id='themis-convert-invoker',
            display_name='Themis conversion task invoker',
            opts=child,
        )
        self.service_account_email = service_account.email
        self.service_account_id = service_account.name

        # The task's OIDC identity must be authorized to invoke each require-auth worker service.
        grants.ServiceInvoker(
            'themis-convert-invoker',
            member=service_account.member,
            service=interactive_service_name,
            project=project,
            location=region,
            target='convert-worker',
            prior=grants.Prior('themis-convert-invoker-runs-worker', parent=self),
            opts=child,
        )
        grants.ServiceInvoker(
            'themis-convert-invoker',
            member=service_account.member,
            service=bulk_service_name,
            project=project,
            location=region,
            target='convert-bulk-worker',
            opts=child,
        )

        # Cloud Tasks mints the task's OIDC token at dispatch as its service agent, acting as the invoker
        # SA. Google's guidance on the exact role the agent needs on that SA conflicts: the Cloud Tasks
        # HTTP-auth setup says serviceAccountUser (actAs), while token minting is getOpenIdToken, which
        # lives in serviceAccountTokenCreator. Grant both on this single-purpose invoker SA (negligible
        # blast radius) so dispatch works under either — a wrong single choice fails every conversion at
        # dispatch. `ServiceIdentity` provisions the agent (it may not exist until first use); cloudtasks
        # is enabled by the baseline.
        tasks_agent = gcp.projects.ServiceIdentity(
            'themis-cloudtasks-identity',
            project=project,
            service='cloudtasks.googleapis.com',
            opts=child,
        )
        self.tasks_service_agent = tasks_agent.member
        grants.AccountUser(
            'cloudtasks-service-agent',
            member=tasks_agent.member,
            account=self.service_account_id,
            target='convert-invoker',
            prior=grants.Prior('themis-cloudtasks-acts-as-invoker', parent=self),
            opts=child,
        )
        grants.AccountImpersonator(
            'cloudtasks-service-agent',
            member=tasks_agent.member,
            account=self.service_account_id,
            target='convert-invoker',
            prior=grants.Prior('themis-cloudtasks-mints-token-invoker', parent=self),
            opts=child,
        )
        self.register_outputs(
            {
                'service_account_email': self.service_account_email,
                'service_account_id': self.service_account_id,
                'tasks_service_agent': self.tasks_service_agent,
            }
        )


class WorkSweep(pulumi.ComponentResource):
    """The sweep's Cloud Run job, its runtime identity and grants, and the schedule that runs it.

    The job runs the worker's image, so it applies the worker's own step tests. Its identity reads the
    store, puts tasks on the bulk queue, and acts as the conversion invoker the tasks name; a scheduler
    identity of its own may only start the job. An unscheduled sweep is the same job with its schedule paused, run by
    hand (`gcloud run jobs execute`).

    Attributes:
        job_name: The Cloud Run Job's name.
        alert: The page a failed run posts.
    """

    def __init__(
        self,
        *,
        project: str,
        region: str,
        image: pulumi.Input[str],
        fulltext_bucket: pulumi.Input[str],
        bulk_queue: gcp.cloudtasks.Queue,
        worker_url: pulumi.Input[str],
        invoker_service_account_id: pulumi.Input[str],
        invoker_service_account_email: pulumi.Input[str],
        scheduled: bool,
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        super().__init__('themis:infra:WorkSweep', 'themis', None, opts)
        child = pulumi.ResourceOptions(parent=self)

        service_account = gcp.serviceaccount.Account(
            'themis-work-sweep-runtime',
            project=project,
            account_id='themis-work-sweep',
            display_name='Themis full-text sweep runtime',
            opts=child,
        )
        member = grants.service_account(service_account.email)
        grants.BucketObjectReader(
            'themis-work-sweep', member=member, bucket=fulltext_bucket, target='fulltext', opts=child
        )
        grants.TaskEnqueuer(
            'themis-work-sweep',
            member=member,
            queue=bulk_queue.name,
            project=project,
            location=region,
            target='bulk-work',
            opts=child,
        )
        grants.AccountUser(
            'themis-work-sweep',
            member=member,
            account=invoker_service_account_id,
            target='convert-invoker',
            opts=child,
        )

        bulk_queue_path = pulumi.Output.concat('projects/', project, '/locations/', region, '/queues/', bulk_queue.name)
        job = gcp.cloudrunv2.Job(
            'themis-work-sweep',
            project=project,
            location=region,
            name=_SWEEP_JOB_NAME,
            deletion_protection=False,
            template=gcp.cloudrunv2.JobTemplateArgs(
                template=gcp.cloudrunv2.JobTemplateTemplateArgs(
                    service_account=service_account.email,
                    timeout=_SWEEP_TIMEOUT,
                    max_retries=_SWEEP_MAX_RETRIES,
                    containers=[
                        gcp.cloudrunv2.JobTemplateTemplateContainerArgs(
                            name='sweep',
                            image=image,
                            commands=['python', '-m', 'themis.litcache.sweep'],
                            envs=[
                                gcp.cloudrunv2.JobTemplateTemplateContainerEnvArgs(
                                    name='THEMIS_FULLTEXT_BUCKET', value=fulltext_bucket
                                ),
                                gcp.cloudrunv2.JobTemplateTemplateContainerEnvArgs(
                                    name='THEMIS_WORK_BULK_QUEUE', value=bulk_queue_path
                                ),
                                gcp.cloudrunv2.JobTemplateTemplateContainerEnvArgs(
                                    name='THEMIS_WORK_WORKER_URL', value=worker_url
                                ),
                                gcp.cloudrunv2.JobTemplateTemplateContainerEnvArgs(
                                    name='THEMIS_WORK_INVOKER_SA_EMAIL', value=invoker_service_account_email
                                ),
                            ],
                            resources=gcp.cloudrunv2.JobTemplateTemplateContainerResourcesArgs(
                                limits={'cpu': '1', 'memory': '1Gi'}
                            ),
                        ),
                    ],
                ),
            ),
            opts=child,
        )

        scheduler_account = gcp.serviceaccount.Account(
            'themis-work-sweep-scheduler',
            project=project,
            account_id='themis-work-sweep-scheduler',
            display_name='Themis full-text sweep scheduler',
            opts=child,
        )
        grants.JobRunner(
            'themis-work-sweep-scheduler',
            member=grants.service_account(scheduler_account.email),
            job=job.name,
            project=project,
            location=region,
            target='work-sweep',
            opts=child,
        )
        gcp.cloudscheduler.Job(
            'themis-work-sweep-schedule',
            project=project,
            region=region,
            name='themis-work-sweep-schedule',
            schedule=_SWEEP_SCHEDULE,
            time_zone='Etc/UTC',
            paused=not scheduled,
            http_target=gcp.cloudscheduler.JobHttpTargetArgs(
                uri=pulumi.Output.format(
                    'https://run.googleapis.com/v2/projects/{0}/locations/{1}/jobs/{2}:run', project, region, job.name
                ),
                http_method='POST',
                oauth_token=gcp.cloudscheduler.JobHttpTargetOauthTokenArgs(
                    service_account_email=scheduler_account.email,
                    scope='https://www.googleapis.com/auth/cloud-platform',
                ),
            ),
            opts=child,
        )
        self.job_name = job.name
        self.alert = alerts.JobAlert(
            job_name=_SWEEP_JOB_NAME,
            title='the work sweep',
            meaning=(
                'Papers in the literature store that still need converting were not all queued for the convert '
                'worker. They wait until the sweep runs again.'
            ),
            steps=["Fix the cause the log names, then run it again with Execute on the Job's page."],
            max_retries=_SWEEP_MAX_RETRIES,
        )
        self.register_outputs({'job_name': job.name})
