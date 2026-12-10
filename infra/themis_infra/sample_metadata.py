"""The sample metadata service: the Cloud Run gRPC deployment that reads the site's sample registry.

An internal-ingress HTTP/2 gRPC service (docs/design/family-data.md) running as `runtime_account`'s account, which
the site grants read on its registry. The account is created outside the service, so that a fresh environment's
first, targeted `up` creates it before the site's grant names it. The service resolves each call's session through
the auth service at `THEMIS_AUTH_URL`, and checks the audience of every caller's ID token against the URL
`cloud_run.service_url` builds. Its callers reach the `run.app` URL over the services VPC; their invoker bindings
are the program's (`infra/__main__.py`), and default-deny refuses any other.

Which registry it reads is one stack setting, `themis:sampleMetadataBackend`. `metamist` is the site's Metamist,
asked over HTTPS at its public host with an identity token of the runtime account; `fixture` is the
image's in-memory registry. With `metamist` the image reads the phenotype term table from the resources bucket
before it serves, so the runtime account reads that bucket's objects and the container is told the bucket's name;
with `fixture` it reads the table from a path in the container, and holds no grant on the bucket. The image
abandons a read that does not complete before the startup probe's budget is spent, so a failed start ends with the
image's own message and not with the probe's kill. Each backend's
own settings are plain stack config and reach the container as environment values. The `metamist` backend
refuses a malformed setting at startup, and the program refuses it first, so a bad value fails a preview;
`infra/tests/test_sample_metadata.py` holds the program's rules to the backend's. The program does not read a
fixture's seed: the same tests hand each stack's settings to the image's own backend construction, which does.

The service writes its spans to Cloud Trace at the stack's sample ratio, so its account holds `TraceWriter`. It
records no metric. The image traces with the `metamist` backend only, and never reads the ratio with `fixture`.
"""

from __future__ import annotations

import dataclasses
import enum
import re
from collections.abc import Callable
from typing import ClassVar, assert_never

import pulumi
import pulumi_gcp as gcp

from themis_infra import cloud_run, grants, naming_templates, services_network

_SERVICE_NAME = 'themis-sample-metadata'
# An instance caps its own open requests to the registry, so the registry sees at most this many times that cap.
_MAX_INSTANCES = 3
# The variable the image selects its backend by.
BACKEND_ENV = 'THEMIS_SAMPLE_METADATA_BACKEND'
# The variable the image reads the resources bucket's name from.
RESOURCES_BUCKET_ENV = 'THEMIS_RESOURCES_BUCKET'
# The variable the image reads the fraction of traces it records from.
TRACE_SAMPLE_RATIO_ENV = 'THEMIS_TRACE_SAMPLE_RATIO'
# The one form of the registry's address the program admits: a DNS name, an optional port, a path of unreserved
# characters.
_LABEL = r'[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?'
_REGISTRY_URL = re.compile(
    rf'https://(?P<host>{_LABEL}(?:\.{_LABEL})*)(?::(?P<port>[0-9]{{1,5}}))?(?:/[A-Za-z0-9._~-]*)*'
)
_MAX_PORT = 65535
_GRAPHQL_PATH = '/graphql'


class Backend(enum.Enum):
    """The registry the service reads; each value is the name the stack setting and the image's selector share."""

    METAMIST = 'metamist'
    FIXTURE = 'fixture'


def backend_named(name: str) -> Backend:
    """The backend `themis:sampleMetadataBackend` names.

    Raises:
        ValueError: If `name` is not a backend's name.
    """
    try:
        return Backend(name)
    except ValueError as e:
        names = ', '.join(repr(backend.value) for backend in Backend)
        raise ValueError(f'themis:sampleMetadataBackend must be one of {names}, got {name!r}') from e


def check_registry_url(url: str) -> None:
    """Refuse a registry address the `metamist` backend would refuse at startup.

    The backend's own rule (`themis/services/sample_metadata/metamist.py`, `graphql_endpoint`) ends in its HTTP
    client's parser, which the program cannot import. So the program admits one plain form that the parser
    accepts, and refuses forms the backend would take: an address literal for a host, a path with an escape.

    Raises:
        ValueError: If `url` is not `https://`, a DNS name, an optional port from 1 to 65535 and an optional path
            of unreserved characters, or if it ends in the GraphQL path, which the backend adds itself. The
            service's identity token goes to this address, so it is never sent in the clear.
    """
    key = 'themis:sampleMetadataMetamistUrl'
    match = _REGISTRY_URL.fullmatch(url)
    if match is None or match['host'].replace('.', '').isdigit():
        raise ValueError(
            f'{key} must be https://, a DNS name, an optional port and an optional plain path, with no credentials, '
            f'query, fragment or whitespace, got {url!r}'
        )
    if match['port'] is not None and not 0 < int(match['port']) <= _MAX_PORT:
        raise ValueError(f'{key} names a port outside 1 to {_MAX_PORT}, got {url!r}')
    if url.rstrip('/').endswith(_GRAPHQL_PATH):
        raise ValueError(
            f"{key} is the registry's base address, to which the service adds {_GRAPHQL_PATH}, got {url!r}"
        )


def check_registry_audience(audience: str) -> None:
    """Refuse a token audience the `metamist` backend would refuse at startup.

    Raises:
        ValueError: If `audience` is empty or blank.
    """
    if not audience.strip():
        raise ValueError('themis:sampleMetadataMetamistAudience must not be empty')


@dataclasses.dataclass(frozen=True)
class MetamistRegistry:
    """The site's Metamist, with the settings the `metamist` backend reads.

    Attributes:
        url: Metamist's base address, an `https://` URL.
        audience: The audience the site expects of the identity token the service presents.
        registry_project_template: A Project's name in the registry, with `{project}` for the Project's id.

    Raises:
        ValueError: See `check_registry_url`, `check_registry_audience` and
            `naming_templates.check_registry_project_template`.
    """

    url: str
    audience: str
    registry_project_template: str
    backend: ClassVar[Backend] = Backend.METAMIST
    # With this backend the image reads the phenotype term table from the resources bucket at startup.
    reads_resources_bucket: ClassVar[bool] = True

    def __post_init__(self) -> None:
        check_registry_url(self.url)
        check_registry_audience(self.audience)
        naming_templates.check_registry_project_template(self.registry_project_template)

    def settings(self) -> dict[str, str]:
        """What the `metamist` backend requires at startup, by the variable it reads each from."""
        return {
            'THEMIS_SAMPLE_METADATA_METAMIST_URL': self.url,
            'THEMIS_SAMPLE_METADATA_METAMIST_AUDIENCE': self.audience,
            'THEMIS_SAMPLE_METADATA_REGISTRY_PROJECT_TEMPLATE': self.registry_project_template,
        }


@dataclasses.dataclass(frozen=True)
class FixtureRegistry:
    """The image's in-memory registry, with the settings the `fixture` backend reads.

    Attributes:
        seed: The seed document, JSON (themis/services/sample_metadata/fixture.py).
        phenotype_terms: The path in the container of the phenotype term table the service labels from.
    """

    seed: str
    phenotype_terms: str
    backend: ClassVar[Backend] = Backend.FIXTURE
    reads_resources_bucket: ClassVar[bool] = False

    def settings(self) -> dict[str, str]:
        """What the `fixture` backend requires at startup, by the variable it reads each from."""
        return {
            'THEMIS_SAMPLE_METADATA_FIXTURE': self.seed,
            'THEMIS_SAMPLE_METADATA_FIXTURE_PHENOTYPE_TERMS': self.phenotype_terms,
        }


def registry_from_config(require: Callable[[str], str]) -> MetamistRegistry | FixtureRegistry:
    """The registry a stack's config states: the backend `sampleMetadataBackend` names, with that backend's settings.

    Args:
        require: Reads one required key of the stack's `themis` config by its name; `pulumi.Config.require`.

    Raises:
        ValueError: If the stack misnames the backend, or states a Metamist setting the backend would refuse.
    """
    backend = backend_named(require('sampleMetadataBackend'))
    match backend:
        case Backend.METAMIST:
            return MetamistRegistry(
                url=require('sampleMetadataMetamistUrl'),
                audience=require('sampleMetadataMetamistAudience'),
                registry_project_template=require('sampleMetadataRegistryProjectTemplate'),
            )
        case Backend.FIXTURE:
            return FixtureRegistry(
                seed=require('sampleMetadataFixture'),
                phenotype_terms=require('sampleMetadataFixturePhenotypeTerms'),
            )
        case _:
            assert_never(backend)


def runtime_account(*, project: str, opts: pulumi.ResourceOptions | None = None) -> gcp.serviceaccount.Account:
    """The sample metadata service's runtime service account, `themis-sample-metadata`.

    Top-level, so a fresh environment's targeted `up` creates it before the site grants it read on its sample registry.
    """
    return gcp.serviceaccount.Account(
        'themis-sample-metadata-runtime',
        project=project,
        account_id='themis-sample-metadata',
        display_name='Themis sample metadata service runtime',
        opts=opts,
    )


def _env(name: str, value: pulumi.Input[str]) -> gcp.cloudrunv2.ServiceTemplateContainerEnvArgs:
    return gcp.cloudrunv2.ServiceTemplateContainerEnvArgs(name=name, value=value)


class SampleMetadataService(pulumi.ComponentResource):
    """Cloud Run sample metadata service (internal ingress), reading one registry and resolving sessions through auth.

    Attributes:
        service_account_email: The runtime SA's email, the `run.invoker` member on the auth service.
        service_name: The Cloud Run service name, the target of the program's invoker bindings.
        url: The service's `run.app` URL, built from its name: the URL a caller dials and mints its ID token for,
            and the audience the service checks. It resolves once Cloud Run reports serving the service at it and
            the services network's record answers its host.
    """

    def __init__(
        self,
        *,
        project: str,
        project_number: str,
        region: str,
        image: pulumi.Input[str],
        service_account: gcp.serviceaccount.Account,
        auth_url: pulumi.Input[str],
        services_net: services_network.ServicesNetwork,
        registry: MetamistRegistry | FixtureRegistry,
        resources_bucket: pulumi.Input[str],
        trace_sample_ratio: float,
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        """Provision the service.

        Args:
            project: The GCP project.
            project_number: The project's numeric id, part of the service's built URL.
            region: The service's region.
            image: The container image.
            service_account: The runtime account (`runtime_account`).
            auth_url: The auth service's URL, where each call's session is resolved.
            services_net: The services network: the service attaches to it (Direct VPC egress), and its callers
                dial it over it.
            registry: The registry the service reads, with that backend's settings.
            resources_bucket: The bucket of the Project's reference data, which holds the phenotype term table
                the `metamist` backend's image reads at startup.
            trace_sample_ratio: The fraction of requests traced.
            opts: Resource options (dependency wiring).
        """
        super().__init__('themis:infra:SampleMetadataService', 'themis', None, opts)
        child = pulumi.ResourceOptions(parent=self)

        self.service_account_email = service_account.email
        grants.TraceWriter('themis-sample-metadata', member=service_account.member, project=project, opts=child)
        url = cloud_run.service_url(name=_SERVICE_NAME, project_number=project_number, region=region)
        resources_settings: dict[str, pulumi.Input[str]] = {}
        read_before_start: list[pulumi.Resource] = []
        if registry.reads_resources_bucket:
            read_before_start.append(
                grants.BucketObjectReader(
                    'themis-sample-metadata',
                    member=service_account.member,
                    bucket=resources_bucket,
                    target='resources',
                    opts=child,
                )
            )
            resources_settings[RESOURCES_BUCKET_ENV] = resources_bucket

        service = gcp.cloudrunv2.Service(
            'themis-sample-metadata-service',
            project=project,
            name=_SERVICE_NAME,
            location=region,
            deletion_protection=False,
            ingress='INGRESS_TRAFFIC_INTERNAL_ONLY',
            template=gcp.cloudrunv2.ServiceTemplateArgs(
                service_account=service_account.email,
                execution_environment=cloud_run.EXECUTION_ENVIRONMENT,
                scaling=gcp.cloudrunv2.ServiceTemplateScalingArgs(
                    min_instance_count=0, max_instance_count=_MAX_INSTANCES
                ),
                # Direct VPC egress on the services network, private ranges only: auth admits only a request that
                # arrives over the VPC, and the registry's public host is reached off it (services_network.py).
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
                        envs=[
                            _env('THEMIS_AUTHORIZER_BACKEND', 'http'),
                            _env('THEMIS_AUTH_URL', auth_url),
                            # completes a Caller's account id into the email the verifier yields
                            _env('THEMIS_GCP_PROJECT', project),
                            _env('THEMIS_ID_TOKEN_AUDIENCE', url),
                            _env(BACKEND_ENV, registry.backend.value),
                            *(_env(name, value) for name, value in registry.settings().items()),
                            *(_env(name, value) for name, value in resources_settings.items()),
                            _env(TRACE_SAMPLE_RATIO_ENV, str(trace_sample_ratio)),
                        ],
                        # A named `h2c` port makes Cloud Run speak HTTP/2 cleartext to the container, and the
                        # startup probe checks the grpc.health.v1 service the server registers.
                        ports=gcp.cloudrunv2.ServiceTemplateContainerPortsArgs(name='h2c', container_port=8080),
                        startup_probe=cloud_run.grpc_startup_probe(8080),
                    )
                ],
            ),
            # A revision reads the term table before it serves, so the grant exists before the revision starts.
            opts=pulumi.ResourceOptions.merge(child, pulumi.ResourceOptions(depends_on=read_before_start)),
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
