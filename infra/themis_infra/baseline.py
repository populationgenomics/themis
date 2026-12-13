"""Per-environment baseline: enabled GCP services, the image registry, log retention, IAP's service agent.

What every Themis service in an environment needs before it can be created —
the GCP APIs the program calls, and the Artifact Registry repository its images
are pushed to and deployed from. Standing this up first lets later concern
modules (`web`, and database/storage/audit as they land) depend on a single
`Baseline` rather than each re-enabling services.

Log retention is here for the same reason: it is a property of the environment,
not of any one service. `_Default` keeps what it held before `audit` routed new
entries to the regional bucket, for the same window as that bucket.

IAP's service agent is here because every IAP-protected resource in the project calls
Cloud Run as that one identity: the web service, and each operator backend in front of
a data-plane service (`operator_ingress.py`).
"""

from __future__ import annotations

import pulumi
import pulumi_gcp as gcp

# APIs the program's resources need; a new concern module adds its API here, so a
# fresh environment converges in one `pulumi up`. Bootstrap enables the substrate
# (state bucket, KMS, WIF) plus the meta-APIs the program can't turn on for itself:
# serviceusage (to enable these) and cloudresourcemanager (project IAM — e.g. the
# deploy and ingest role grants).
_REQUIRED_SERVICES = (
    'artifactregistry.googleapis.com',
    'run.googleapis.com',
    'compute.googleapis.com',
    'dns.googleapis.com',
    'iap.googleapis.com',
    'storage.googleapis.com',
    'secretmanager.googleapis.com',
    'sqladmin.googleapis.com',
    'dataflow.googleapis.com',
    'cloudtasks.googleapis.com',
    'cloudscheduler.googleapis.com',
    'logging.googleapis.com',
    'monitoring.googleapis.com',
    'telemetry.googleapis.com',
    # Where the Telemetry API writes spans, and what the Trace Explorer reads them through.
    'cloudtrace.googleapis.com',
    # Takes a quota request (spliceai2.py).
    'cloudquotas.googleapis.com',
)

# What `_Required` holds admin-activity audit logs for; no reason to keep the rest for less.
LOG_RETENTION_DAYS = 400
# Coupled with `tools/image_bake.py` (`CACHE_PACKAGE_PREFIX`).
BUILD_CACHE_PACKAGE_PREFIX = 'cache-'
# `<n>s` matches the Artifact Registry API's read normalization, avoiding a preview diff on units like `7d`.
BUILD_CACHE_RETENTION = '604800s'


class Baseline(pulumi.ComponentResource):
    """Enabled services and the shared Docker image registry for one environment.

    Attributes:
        image_registry: The Artifact Registry repository application images are
            pushed to and deployed from.
        image_prefix: Host/path prefix for images in `image_registry`, e.g.
            `australia-southeast1-docker.pkg.dev/<project>/themis`.
        iap_service_agent: The IAM member IAP calls Cloud Run as. A service IAP fronts grants it
            `run.invoker`; without that IAP answers "The IAP service account is not provisioned".
    """

    def __init__(
        self,
        *,
        project: str,
        region: str,
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        super().__init__('themis:infra:Baseline', 'themis', None, opts)
        child = pulumi.ResourceOptions(parent=self)

        services = [
            gcp.projects.Service(
                f'themis-{service.split(".", 1)[0]}',
                project=project,
                service=service,
                # Keep APIs enabled if the program is torn down — other tooling
                # and humans rely on them; disabling is disruptive and slow.
                disable_on_destroy=False,
                opts=child,
            )
            for service in _REQUIRED_SERVICES
        ]
        services_ready = pulumi.ResourceOptions(parent=self, depends_on=services)

        self.image_registry = gcp.artifactregistry.Repository(
            'themis-images',
            project=project,
            location=region,
            repository_id='themis',
            format='DOCKER',
            description='Themis application images.',
            cleanup_policy_dry_run=False,
            cleanup_policies=[
                gcp.artifactregistry.RepositoryCleanupPolicyArgs(
                    id='expire-untagged-build-cache',
                    action='DELETE',
                    condition=gcp.artifactregistry.RepositoryCleanupPolicyConditionArgs(
                        tag_state='UNTAGGED',
                        package_name_prefixes=[BUILD_CACHE_PACKAGE_PREFIX],
                        older_than=BUILD_CACHE_RETENTION,
                    ),
                ),
            ],
            opts=services_ready,
        )
        self.image_prefix = pulumi.Output.format(
            '{0}-docker.pkg.dev/{1}/{2}',
            region,
            project,
            self.image_registry.repository_id,
        )

        gcp.logging.ProjectBucketConfig(
            'themis-default-logs',
            project=project,
            location='global',  # `_Default` is a global bucket; a regional location would not address it
            bucket_id='_Default',
            retention_days=LOG_RETENTION_DAYS,
            opts=services_ready,
        )

        # Provisions the agent, as `gcloud beta services identity create --service=iap.googleapis.com` does.
        iap_identity = gcp.projects.ServiceIdentity(
            'themis-iap-identity',
            project=project,
            service='iap.googleapis.com',
            opts=pulumi.ResourceOptions(
                parent=self,
                depends_on=services,
                aliases=[pulumi.Alias(parent=pulumi.create_urn('themis', 'themis:infra:WebService'))],
            ),
        )
        self.iap_service_agent = iap_identity.member

        self.register_outputs({'image_prefix': self.image_prefix, 'iap_service_agent': self.iap_service_agent})
