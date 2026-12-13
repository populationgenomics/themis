"""The SpliceAI2 model service, and the GPU quota it runs under.

SpliceAI2 scores a variant that the precomputed scores do not hold. On Cloud Run's CPUs one variant takes about
43 seconds, more than half of an evidence rpc's deadline, so the model runs on Cloud Run with an NVIDIA L4 GPU.

The model does not run in the environment's own region:

- Cloud Run offers no GPU in Australia, so `themis:spliceai2ModelRegion` names a region that has one.
- A request to the model carries one variant and nothing else: its chromosome, position, two alleles and the
  strands to score. It names no person, family or session, and no other sensitive data leaves the environment's
  region.

A project starts without GPU quota in a region, and Cloud Run refuses a GPU instance there until it has some.
Google grants a request at once or after a review, so an `up` that files one does not show that the quota exists.
The service is created after the request is filed. Where Google has not granted it by then, Cloud Run refuses the
service and the `up` fails until it has.

Only the evidence service calls the model service. It dials the `run.app` URL `cloud_run.service_url` builds, over
the services VPC, and its invoker binding is the program's (`infra/__main__.py`). The model service calls no
service of ours, so it has no VPC attachment and is handed no other service's URL. Its authorizer resolves no
session, so it holds no address of the auth service either (docs/design/security.md). It reads the bases around
a variant from the reference genome in the resources bucket, which is the one grant its account holds.

One instance holds the model on its one GPU and serves one request at a time: a request's passes of the model
peaked at about 15 GB of the GPU's 24 GB when measured, so two requests at once would not fit. The quota request
asks for exactly the GPUs that the instance cap can use.

- `GpuQuota` — the request for the model's GPUs in its region.
- `ModelService` — the service and the account it runs as.
"""

from __future__ import annotations

import pulumi
import pulumi_gcp as gcp

from themis_infra import cloud_run, grants, services_network

_SERVICE = 'run.googleapis.com'
# Cloud Run's L4 GPUs for instances without zonal redundancy, counted per project and region.
_QUOTA_ID = 'NvidiaL4GpuAllocNoZonalRedundancyPerProjectRegion'
_ACCELERATOR = 'nvidia-l4'
_GPUS_PER_INSTANCE = 1
_MAX_INSTANCES = 1
# Cloud Run refuses an instance cap above the region's GPU quota.
GPUS = _GPUS_PER_INSTANCE * _MAX_INSTANCES

_SERVICE_NAME = 'themis-spliceai2-model'
# The shape the model's start and its pass were measured on. Cloud Run's floor for an L4 is 4 vCPU and 16 GiB.
_CPU = '8'
_MEMORY = '32Gi'
# Where the reference mirror puts the Broad Institute's hg38 genome in the resources bucket
# (resources/reference.toml, `broad-hg38`). The image reads the index beside it.
REFERENCE_FASTA_OBJECT = 'reference/broad/hg38_v0/genome.fa'
# Above the slowest start the image allows itself (`SLOWEST_START_SECONDS` of its `__main__`), so a start that
# fails ends with the image's own message and not with the probe's kill.
STARTUP_BUDGET_SECONDS = 180
# The evidence service's deadline for one rpc: Cloud Run holds a call no longer than its one caller waits for it,
# and the image's own bound on a call's read of the reference is well inside it.
REQUEST_TIMEOUT_SECONDS = 75


class GpuQuota(pulumi.ComponentResource):
    """The request for the SpliceAI2 model's L4 GPUs in the model's region."""

    def __init__(
        self,
        *,
        project: str,
        region: str,
        contact_email: str,
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        """Ask for `GPUS` L4 GPUs in `region`.

        Args:
            project: The GCP project the quota is for.
            region: The region the model runs in.
            contact_email: The address Google writes to about the request.
            opts: Resource options (dependency wiring).
        """
        super().__init__('themis:infra:Spliceai2GpuQuota', 'themis-spliceai2', None, opts)
        gcp.cloudquota.SQuotaPreference(
            'themis-spliceai2-gpus',
            parent=f'projects/{project}',
            service=_SERVICE,
            quota_id=_QUOTA_ID,
            dimensions={'region': region},
            quota_config=gcp.cloudquota.SQuotaPreferenceQuotaConfigArgs(preferred_value=str(GPUS)),
            contact_email=contact_email,
            justification='Themis runs the SpliceAI2 splice prediction model on Cloud Run, one L4 GPU per instance.',
            opts=pulumi.ResourceOptions(parent=self),
        )
        self.register_outputs({})


def _env(name: str, value: pulumi.Input[str]) -> gcp.cloudrunv2.ServiceTemplateContainerEnvArgs:
    return gcp.cloudrunv2.ServiceTemplateContainerEnvArgs(name=name, value=value)


class ModelService(pulumi.ComponentResource):
    """Cloud Run SpliceAI2 model service (internal ingress, one L4 GPU), in the model's region.

    Attributes:
        service_account_email: The runtime SA's email, the reader of the resources bucket.
        service_name: The Cloud Run service name, the target of the evidence service's invoker binding.
        url: The service's `run.app` URL, built from its name: the URL the evidence service dials and mints its
            ID token for, and the audience the service checks. It resolves once Cloud Run reports serving the
            service at it and the services network's record answers its host.
    """

    def __init__(
        self,
        *,
        project: str,
        project_number: str,
        region: str,
        image: pulumi.Input[str],
        services_net: services_network.ServicesNetwork,
        resources_bucket: pulumi.Input[str],
        quota: GpuQuota,
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        """Provision the service.

        Args:
            project: The GCP project.
            project_number: The project's numeric id, part of the service's built URL.
            region: The region the model runs in, which has the GPU and is not the environment's.
            image: The container image, which holds the model's checkpoints.
            services_net: The services network its caller dials it over. The service does not attach to it.
            resources_bucket: The bucket that holds the reference genome.
            quota: The request for the GPUs the service's instances hold.
            opts: Resource options (dependency wiring).
        """
        super().__init__('themis:infra:Spliceai2ModelService', 'themis', None, opts)
        child = pulumi.ResourceOptions(parent=self)

        service_account = gcp.serviceaccount.Account(
            'themis-spliceai2-model-runtime',
            project=project,
            account_id='themis-spliceai2-model',
            display_name='Themis SpliceAI2 model service runtime',
            opts=child,
        )
        self.service_account_email = service_account.email
        reference_reader = grants.BucketObjectReader(
            'themis-spliceai2-model',
            member=service_account.member,
            bucket=resources_bucket,
            target='resources',
            opts=child,
        )
        url = cloud_run.service_url(name=_SERVICE_NAME, project_number=project_number, region=region)

        service = gcp.cloudrunv2.Service(
            'themis-spliceai2-model-service',
            project=project,
            name=_SERVICE_NAME,
            location=region,
            deletion_protection=False,
            # Google states what counts as internal by project and VPC network and names no region: a request
            # from the environment's subnet is internal for a service in this region too.
            ingress='INGRESS_TRAFFIC_INTERNAL_ONLY',
            template=gcp.cloudrunv2.ServiceTemplateArgs(
                service_account=service_account.email,
                execution_environment=cloud_run.EXECUTION_ENVIRONMENT,
                scaling=gcp.cloudrunv2.ServiceTemplateScalingArgs(
                    min_instance_count=0, max_instance_count=_MAX_INSTANCES
                ),
                node_selector=gcp.cloudrunv2.ServiceTemplateNodeSelectorArgs(accelerator=_ACCELERATOR),
                # Off: the quota the program requests counts instances without it (`_QUOTA_ID`), and Google bills
                # them at a lower rate.
                gpu_zonal_redundancy_disabled=True,
                max_instance_request_concurrency=1,
                timeout=f'{REQUEST_TIMEOUT_SECONDS}s',
                containers=[
                    gcp.cloudrunv2.ServiceTemplateContainerArgs(
                        image=image,
                        resources=gcp.cloudrunv2.ServiceTemplateContainerResourcesArgs(
                            limits={'cpu': _CPU, 'memory': _MEMORY, 'nvidia.com/gpu': str(_GPUS_PER_INSTANCE)},
                            # Instance-based billing, which Cloud Run requires of an instance with a GPU.
                            cpu_idle=False,
                            # Adds nothing at 8 vCPU, the most Cloud Run boosts to. It takes effect at a smaller limit.
                            startup_cpu_boost=True,
                        ),
                        envs=[
                            # No THEMIS_AUTH_URL: the image's authorizer verifies its caller and resolves no session.
                            _env('THEMIS_AUTHORIZER_BACKEND', 'http'),
                            # completes a Caller's account id into the email the verifier yields
                            _env('THEMIS_GCP_PROJECT', project),
                            _env('THEMIS_ID_TOKEN_AUDIENCE', url),
                            _env('THEMIS_SPLICEAI2_MODEL_BACKEND', 'live'),
                            _env(
                                'THEMIS_SPLICEAI2_MODEL_REFERENCE_FASTA',
                                pulumi.Output.format('gs://{0}/{1}', resources_bucket, REFERENCE_FASTA_OBJECT),
                            ),
                            _env('THEMIS_SPLICEAI2_MODEL_DEVICE', 'cuda'),
                        ],
                        ports=gcp.cloudrunv2.ServiceTemplateContainerPortsArgs(name='h2c', container_port=8080),
                        startup_probe=cloud_run.grpc_startup_probe(8080, budget_seconds=STARTUP_BUDGET_SECONDS),
                    )
                ],
            ),
            # A revision reads the reference before it serves, so the grant exists before the revision starts.
            opts=pulumi.ResourceOptions.merge(child, pulumi.ResourceOptions(depends_on=[quota, reference_reader])),
        )
        self.service_name = service.name
        self.url = services_net.internal_url(service, name=_SERVICE_NAME, url=url)
        self.register_outputs(
            {
                'service_account_email': self.service_account_email,
                'service_name': self.service_name,
                'url': self.url,
            }
        )
