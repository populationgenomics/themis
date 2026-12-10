"""Run the Pulumi program under mocks and record what it grants.

One run of `infra/__main__.py` against a stack's config, no cloud access, yielding every resource the
program registers, the stack outputs it exports by name, and two derived views: each IAM binding as
(capability, member, role, target), and each Cloud Run workload with the service account it runs as, its
ingress, and the networks it egresses on. The exhaustiveness test and the grants diagram both read dev's
run, which turns on every opt-in, so the two cannot disagree about what the program does.

The mocks synthesise the outputs the program reads off resources it creates. A service account's email
follows GCP's form, `<account_id>@<project>.iam.gserviceaccount.com`, so two accounts that share a
Pulumi resource name (the web and auth runtime SAs are both `themis-runtime`) stay distinct principals.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import json
import multiprocessing
import pathlib
import re
import runpy
import sys
from collections.abc import Mapping
from typing import NamedTuple, override

import pulumi
import yaml
from pulumi.runtime import mocks
from pulumi.runtime import stack as runtime_stack
from pulumi.runtime.proto import resource_pb2

from themis_infra import grants, model_ids

_INFRA = pathlib.Path(__file__).resolve().parents[1]
_PROGRAM = _INFRA / '__main__.py'
_PROJECT = _INFRA / 'Pulumi.yaml'

# Every IAM-binding resource type the GCP provider offers, by its type token's last segment.
BINDING_TYPE = re.compile(r'^gcp:[^:]+:\w*(IAMMember|IamMember|IAMBinding|IamBinding|IAMPolicy|IamPolicy)$')
GRANT_TYPE_PREFIX = 'themis:grants:'
# The stack switches that add a grant: dev turns each on, so its run is the maximal program the grants rule and the
# diagrams read, and prod keeps each off.
OPT_INS = frozenset({'themis:cluDerivesSessionTokens', 'themis:enablePrScreenshotBucket', 'themis:enableCiTelemetry'})
# The stack switches that add no grant, so neither the dev-on nor the prod-off rule applies.
NON_GRANT_SWITCHES = frozenset({'themis:workSweepScheduled'})
# The keys whose value is an object; any other structured value is a secret's `secure` envelope.
OBJECT_KEYS = frozenset({'themis:anthropicSkillIds'})
# The secrets whose form the program checks, each with a placeholder of that form; any other is `mock-secret`.
_SECRET_PLACEHOLDERS = {model_ids.CONFIG_KEY: '["mock-model"]'}

# The input that names what each binding type is over.
_TARGET_INPUT = {
    'gcp:cloudrunv2/serviceIamMember:ServiceIamMember': 'name',
    'gcp:cloudrunv2/jobIamMember:JobIamMember': 'name',
    'gcp:cloudtasks/queueIamMember:QueueIamMember': 'name',
    'gcp:storage/bucketIAMMember:BucketIAMMember': 'bucket',
    'gcp:kms/cryptoKeyIAMMember:CryptoKeyIAMMember': 'cryptoKeyId',
    'gcp:secretmanager/secretIamMember:SecretIamMember': 'secretId',
    'gcp:serviceaccount/iAMMember:IAMMember': 'serviceAccountId',
    'gcp:compute/subnetworkIAMMember:SubnetworkIAMMember': 'subnetwork',
    'gcp:iap/webCloudRunServiceIamMember:WebCloudRunServiceIamMember': 'cloudRunServiceName',
    'gcp:iap/webBackendServiceIamMember:WebBackendServiceIamMember': 'webBackendService',
    'gcp:projects/iAMMember:IAMMember': 'project',
    'gcp:artifactregistry/repositoryIamMember:RepositoryIamMember': 'repository',
}
_SERVICE_ACCOUNT_TYPE = 'gcp:serviceaccount/account:Account'
_SERVICE_IDENTITY_TYPE = 'gcp:projects/serviceIdentity:ServiceIdentity'
_SERVICE_TYPE = 'gcp:cloudrunv2/service:Service'
_JOB_TYPE = 'gcp:cloudrunv2/job:Job'


class Binding(NamedTuple):
    """One IAM binding the program registers, with the capability it belongs to."""

    urn: str
    type_: str
    capability: str | None
    """The `grants` class it is a child of, or None for a binding outside any capability."""
    member: str
    role: str
    target: str


class Workload(NamedTuple):
    """A Cloud Run service or job, the service account it runs as, and its network edges."""

    kind: str
    """`service` or `job`."""
    name: str
    service_account: str
    """The runtime SA's email."""
    ingress: str | None
    """A service's ingress setting; None for a job, which takes no requests."""
    all_traffic_networks: frozenset[str]
    """The networks it has Direct VPC egress on for all traffic, by id."""
    private_ranges_networks: frozenset[str]
    """The networks it has Direct VPC egress on for private ranges only, by id."""


class Capture(NamedTuple):
    """What one mocked run of the program registered."""

    project: str
    """The stack's `gcp:project`, which the program's bucket names carry as a prefix."""
    resources: dict[str, mocks.MockMonitor.ResourceRegistration]
    dependencies: dict[str, frozenset[str]]
    """What each resource is registered as depending on, by URN: where its inputs come from and what its
    `depends_on` names, with a component counted as its children."""
    bindings: list[Binding]
    workloads: list[Workload]
    outputs: dict[str, bool]
    """Each stack output the program exports, by name, with whether its value is a secret."""


class _Mocks(mocks.Mocks):
    """Enough of the provider for the program to run: synthesised outputs, and the data sources it reads."""

    def __init__(self, project: str) -> None:
        self._project = project

    @override
    def new_resource(self, args: mocks.MockResourceArgs) -> tuple[str, dict[str, object]]:
        name = args.inputs.get('name', args.name)
        email = f'{args.name}@{self._project}.iam.gserviceaccount.com'
        if args.typ == _SERVICE_ACCOUNT_TYPE:
            email = f'{args.inputs["accountId"]}@{self._project}.iam.gserviceaccount.com'
            name = f'projects/{self._project}/serviceAccounts/{email}'
        elif args.typ == _SERVICE_IDENTITY_TYPE:
            product = str(args.inputs['service']).removesuffix('.googleapis.com')
            email = f'service-123456789@gcp-sa-{product}.iam.gserviceaccount.com'
        # Outputs the program reads off resources that are not inputs; a key a type lacks is ignored.
        synthesised = {
            'name': name,
            'email': email,
            'member': f'serviceAccount:{email}',
            'unique_id': f'{args.name}-unique-id',
            'uri': f'https://{args.name}.run.app',
            # Cloud Run's two URLs for a service: the hashed one `uri` names, and the one built from the
            # service's name, the project number and the region.
            'urls': [f'https://{name}-123456789.{args.inputs.get("location")}.run.app', f'https://{args.name}.run.app'],
            'self_link': f'https://mock/{args.name}',
            'generated_id': 1,
            'connection_name': f'project:region:{args.name}',
            'address': '203.0.113.1',
            # Secret Manager's number for a secret's version, which a template that carries the number reads.
            'version': f'{args.name}-version',
        }
        return f'{args.name}-id', {**synthesised, **args.inputs}

    @override
    def call(self, args: mocks.MockCallArgs) -> tuple[dict[str, object], list[tuple[str, str]]]:
        image = {'image': 'mock-image'}
        match args.token:
            case 'gcp:organizations/getProject:getProject':
                return {'number': '123456789'}, []
            case 'gcp:kms/getKMSKeyRing:getKMSKeyRing':
                return {'id': f'projects/{self._project}/locations/mock/keyRings/themis'}, []
            case 'gcp:cloudrunv2/getService:getService':
                return {'templates': [{'containers': [image]}]}, []
            case 'gcp:cloudrunv2/getJob:getJob':
                containers = [{'name': container, **image} for container in ('build', 'exporter', 'refresh', 'worker')]
                return {'templates': [{'templates': [{'containers': containers}]}]}, []
        raise NotImplementedError(f'the program invoked {args.token}, which this mock does not answer')


class _Monitor(mocks.MockMonitor):
    """The mock monitor, refusing a URN registered twice — which the base overwrites.

    At least as strict as the engine: a mock URN carries only the immediate parent's type, so two
    same-named bindings under different grandparents collide here and not in a real update. It also
    keeps the dependencies each resource is registered with, which the base drops.
    """

    def __init__(self, program_mocks: mocks.Mocks) -> None:
        super().__init__(program_mocks)
        self.dependencies: dict[str, frozenset[str]] = {}

    @override
    def RegisterResource(self, request: resource_pb2.RegisterResourceRequest) -> resource_pb2.RegisterResourceResponse:
        response = super().RegisterResource(request)
        if response.urn in self.dependencies:
            raise AssertionError(f'registered twice: {response.urn}')
        self.dependencies[response.urn] = frozenset(request.dependencies)
        return response


def stack_files() -> list[pathlib.Path]:
    """Every stack's config file in the project."""
    return sorted(_INFRA.glob('Pulumi.*.yaml'))


def stack_names() -> list[str]:
    """Every stack that has a config file in the project, by the name `capture_program` takes."""
    return [file.name.removeprefix('Pulumi.').removesuffix('.yaml') for file in stack_files()]


def check_switches_classified(config: Mapping[str, object], source: str) -> None:
    """Refuse a stack switch that is neither an opt-in nor a known non-grant switch.

    A switch is a value YAML reads as a boolean, or a string Pulumi reads as one (`true`, `false`, `True`,
    `False`), which is how the stack files quote theirs. Classifying it decides whether dev must turn it on
    and prod keep it off.

    Raises:
        ValueError: Naming the first unclassified switch and both sets it could join.
    """
    for key, value in config.items():
        # Pulumi's boolean config reads both spellings.
        is_switch = isinstance(value, bool) or value in ('true', 'false', 'True', 'False')
        if is_switch and key not in OPT_INS | NON_GRANT_SWITCHES:
            raise ValueError(
                f'{source}: {key} is a switch in neither capture.OPT_INS {sorted(OPT_INS)} nor '
                f'capture.NON_GRANT_SWITCHES {sorted(NON_GRANT_SWITCHES)}; add it to the set it belongs to'
            )


def stack_config(stack: str) -> dict[str, str]:
    """A stack's config as the program reads it, every secret a placeholder.

    Raises:
        ValueError: See `config_values`.
    """
    file = _INFRA / f'Pulumi.{stack}.yaml'
    return config_values(yaml.safe_load(file.read_text('utf-8'))['config'], file.name)


def config_values(raw: Mapping[str, object], source: str) -> dict[str, str]:
    """A stack file's config values as the program reads them: an object as JSON, every secret a placeholder.

    Raises:
        ValueError: If a value outside `OBJECT_KEYS` is structured and not a secret, or see
            `check_switches_classified`.
    """
    check_switches_classified(raw, source)
    config = {}
    for key, value in raw.items():
        if key in OBJECT_KEYS:
            config[key] = json.dumps(value)  # how Pulumi hands an object value to the program
        elif isinstance(value, dict | list):
            if not isinstance(value, dict) or set(value) != {'secure'}:
                raise ValueError(f'{key}: unexpected structured config in {source}')
            config[key] = _SECRET_PLACEHOLDERS.get(key, 'mock-secret')
        elif isinstance(value, bool):
            config[key] = str(value).lower()
        else:
            config[key] = str(value)
    return config


def check_bindings_are_capabilities(program: Capture) -> None:
    """Refuse an IAM binding that is not a child of a `grants` capability (docs/design/deployment.md).

    Raises:
        ValueError: If the run registered no binding at all, or names every binding outside a capability.
    """
    if not program.bindings:
        raise ValueError('the program registered no IAM binding; the mocks are not running it')
    capabilities = {
        name
        for name, member in inspect.getmembers(grants, inspect.isclass)
        if issubclass(member, pulumi.ComponentResource) and not name.startswith('_')
    }
    loose = [binding.urn for binding in program.bindings if binding.capability not in capabilities]
    if loose:
        raise ValueError('IAM bindings outside a grants.* capability:\n' + '\n'.join(loose))


def urn_type_chain(urn: str) -> list[str]:
    """The URN's type segment split on `$`: the immediate parent's type, then the resource's own."""
    return urn.split('::')[2].split('$')


Registration = mocks.MockMonitor.ResourceRegistration
NEG_TYPE = 'gcp:compute/regionNetworkEndpointGroup:RegionNetworkEndpointGroup'
BACKEND_TYPE = 'gcp:compute/backendService:BackendService'
SECURITY_POLICY_TYPE = 'gcp:compute/securityPolicy:SecurityPolicy'


def of_type(program: Capture, type_: str) -> list[Registration]:
    """Every resource of the provider type `type_` the program registered."""
    return [registration for urn, registration in program.resources.items() if urn_type_chain(urn)[-1] == type_]


def env_values(workload: Registration) -> dict[str, object]:
    """Each environment variable of a Cloud Run service's or job's containers with its value, None for a mounted one."""
    template = workload.state['template']
    template = template.get('template', template)  # a job nests its task template one level down
    return {env['name']: env.get('value') for container in template['containers'] for env in container.get('envs', [])}


def fronted_services(program: Capture, backend: Registration) -> set[str]:
    """The Cloud Run services behind a backend service's serverless NEGs, by name."""
    groups = {entry['group'] for entry in backend.state.get('backends', [])}
    return {
        str(neg.state['cloudRun']['service'])
        for neg in of_type(program, NEG_TYPE)
        if neg.id in groups and 'cloudRun' in neg.state
    }


def backends_fronting(program: Capture, service: str) -> list[Registration]:
    """The backend services whose serverless NEG points at the Cloud Run service `service`."""
    return [backend for backend in of_type(program, BACKEND_TYPE) if service in fronted_services(program, backend)]


def security_policy(program: Capture, backend: Registration) -> Registration | None:
    """The Cloud Armor policy attached to a backend service, or None when it has none."""
    if 'securityPolicy' not in backend.state:
        return None
    (policy,) = [
        policy
        for policy in of_type(program, SECURITY_POLICY_TYPE)
        if policy.state['self_link'] == backend.state['securityPolicy']
    ]
    return policy


def _bindings(resources: dict[str, mocks.MockMonitor.ResourceRegistration]) -> list[Binding]:
    bindings = []
    for urn, registration in resources.items():
        chain = urn_type_chain(urn)
        type_ = chain[-1]
        if not BINDING_TYPE.match(type_):
            continue
        parent = chain[-2] if len(chain) > 1 else ''
        capability = parent.removeprefix(GRANT_TYPE_PREFIX) if parent.startswith(GRANT_TYPE_PREFIX) else None
        state = registration.state
        if type_ not in _TARGET_INPUT:
            raise KeyError(f'{type_}: no target input known for this binding type ({urn})')
        bindings.append(
            Binding(
                urn=urn,
                type_=type_,
                capability=capability,
                member=str(state['member']),
                role=str(state['role']),
                target=str(state[_TARGET_INPUT[type_]]),
            )
        )
    return bindings


def _egress_networks(template: dict[str, object], egress: str) -> frozenset[str]:
    """The networks a workload template has Direct VPC egress on with the setting `egress`, by id."""
    vpc_access = template.get('vpcAccess')
    # A template that leaves the setting unset is counted under neither value.
    if not isinstance(vpc_access, dict) or vpc_access.get('egress') != egress:
        return frozenset()
    return frozenset(
        str(interface['network']) for interface in vpc_access.get('networkInterfaces', []) if 'network' in interface
    )


def _workload(kind: str, name: object, ingress: object, template: dict[str, object]) -> Workload:
    return Workload(
        kind,
        str(name),
        str(template['serviceAccount']),
        None if ingress is None else str(ingress),
        _egress_networks(template, 'ALL_TRAFFIC'),
        # Of a workload's calls, this setting routes into the VPC those to a private address or to one of
        # Google's private-access VIPs.
        _egress_networks(template, 'PRIVATE_RANGES_ONLY'),
    )


def _workloads(resources: dict[str, mocks.MockMonitor.ResourceRegistration]) -> list[Workload]:
    workloads = []
    for urn, registration in resources.items():
        type_ = urn_type_chain(urn)[-1]
        state = registration.state
        if type_ == _SERVICE_TYPE:
            workloads.append(_workload('service', state['name'], state['ingress'], state['template']))
        elif type_ == _JOB_TYPE:
            workloads.append(_workload('job', state['name'], None, state['template']['template']))
    return workloads


def capture_program(stack: str, overrides: Mapping[str, str] | None = None) -> Capture:
    """Run the program once under mocks against `stack`'s config and return everything it registered.

    `set_mocks` configures Pulumi's process-global runtime, so one process runs one program.

    Args:
        stack: The stack whose file gives the config.
        overrides: Config values that replace the stack file's, by full key (`themis:domain`): what a test of
            the program's refusal of a bad value runs it with.
    """
    config = {**stack_config(stack), **(overrides or {})}
    program_mocks = _Mocks(config['gcp:project'])
    monitor = _Monitor(program_mocks)
    # The project name is the namespace `pulumi.Config()` reads `themis:*` keys under.
    project = yaml.safe_load(_PROJECT.read_text('utf-8'))['name']

    @pulumi.runtime.test
    def run() -> None:
        runpy.run_path(str(_PROGRAM), run_name='themis_infra_program')

    # `set_mocks` registers the mock stack, and `pulumi.runtime.test` drives the program, on
    # `asyncio.get_event_loop()`, which raises once an earlier `asyncio.run` in the process has
    # cleared the thread's loop; give them one of their own.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        pulumi.runtime.set_mocks(program_mocks, project=project, stack=stack, monitor=monitor)
        pulumi.runtime.set_all_config(config)
        run()
        outputs = loop.run_until_complete(_exported())
    finally:
        asyncio.set_event_loop(None)
        loop.close()
    resources = monitor.resources
    return Capture(
        config['gcp:project'], resources, monitor.dependencies, _bindings(resources), _workloads(resources), outputs
    )


async def _exported() -> dict[str, bool]:
    """Each name the program passed to `pulumi.export`, with whether the value it exported is a secret.

    The mock runtime keeps the exports on its root stack.
    """
    root = pulumi.runtime.get_root_resource()
    if not isinstance(root, runtime_stack.Stack):
        raise TypeError(f'the mock runtime has no root stack to read the exports off: {root!r}')
    return {name: await pulumi.Output.from_input(value).is_secret() for name, value in root.outputs.items()}


def capture_program_in_a_child(stack: str, overrides: Mapping[str, str] | None = None) -> Capture:
    """`capture_program`, run in a process of its own: for a caller whose process has run the program already."""
    # Spawned, not forked: a fork would start with the caller's Pulumi runtime, which has run a program.
    spawn = multiprocessing.get_context('spawn')
    with concurrent.futures.ProcessPoolExecutor(max_workers=1, mp_context=spawn) as pool:
        return pool.submit(capture_program, stack, overrides).result()


if __name__ == '__main__':
    # One stack per process: the per-stack check runs each stack file this way. Each further argument is
    # `<key>=<value>`, a config value that replaces the stack file's.
    check_bindings_are_capabilities(
        capture_program(sys.argv[1], dict(argument.split('=', 1) for argument in sys.argv[2:]))
    )
