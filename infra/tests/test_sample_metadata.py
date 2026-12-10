"""The sample metadata service runs the backend the stack names, on settings that backend's image accepts.

The program checks the Metamist settings with its own copies of the backend's rules, because the Pulumi runtime
cannot import the service. These tests hold each copy to the backend's code, and hand each stack's settings to the
image's own backend construction.
"""

from __future__ import annotations

import asyncio
import contextlib
import pathlib
from collections.abc import Callable, Iterator

import pytest

from themis.family_data import naming_template, phenotype_terms
from themis.services.sample_metadata import __main__ as service_main
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import fixture, metamist
from themis.telemetry import tracing
from themis_infra import capture, naming_templates, sample_metadata

_SERVICE = 'themis-sample-metadata'
_WEB = 'themis-web'
# The seed of a registry that holds no dataset (themis/services/sample_metadata/fixture.py).
_EMPTY_REGISTRY = '{"datasets": {}}'
_URL = 'https://registry.example'
_AUDIENCE = 'an-audience'
_TEMPLATE = '{project}-test'

Registry = sample_metadata.MetamistRegistry | sample_metadata.FixtureRegistry


@pytest.fixture
def exit_stack() -> Iterator[contextlib.AsyncExitStack]:
    """The exit stack the image builds its backend on, unwound when the test ends."""
    built_on = contextlib.AsyncExitStack()
    yield built_on
    asyncio.run(built_on.aclose())


def _accepts(check: Callable[[str], object], value: str) -> bool:
    try:
        check(value)
    except ValueError:
        return False
    return True


def _image_backend(
    registry: Registry, monkeypatch: pytest.MonkeyPatch, exit_stack: contextlib.AsyncExitStack
) -> backend_mod.SampleMetadataBackend:
    """The backend the image builds from the environment the program gives the container for `registry`."""
    monkeypatch.setenv(sample_metadata.BACKEND_ENV, registry.backend.value)
    for name, value in registry.settings().items():
        monkeypatch.setenv(name, value)
    # Off the platform no metadata server states an identity, which the real helper asks for when it is built.
    monkeypatch.setattr(metamist.id_token, 'http_authorization', lambda _audience: lambda: 'Bearer stand-in')
    return service_main.build_backend(exit_stack)


def _stack_registry(stack: str) -> Registry:
    config = capture.stack_config(stack)
    return sample_metadata.registry_from_config(lambda key: config[f'themis:{key}'])


def test_a_backend_the_stack_misnames_is_refused() -> None:
    with pytest.raises(ValueError, match='themis:sampleMetadataBackend must be one of'):
        sample_metadata.backend_named('live')


@pytest.mark.parametrize(
    ('url', 'accepted'),
    [
        pytest.param('https://registry.example', True, id='host'),
        pytest.param('https://registry.example/', True, id='trailing-slash'),
        pytest.param('https://registry.example:8443/api/', True, id='port-and-path'),
        pytest.param('https://registry.example:65535', True, id='highest-port'),
        pytest.param('', False, id='empty'),
        pytest.param('http://registry.example', False, id='cleartext'),
        pytest.param('registry.example', False, id='no-scheme'),
        pytest.param('https://', False, id='no-host'),
        pytest.param('https://someone:hunter2@registry.example', False, id='userinfo'),
        pytest.param('https://@registry.example', False, id='empty-userinfo'),
        pytest.param('https://registry.example/?x=1', False, id='query'),
        pytest.param('https://registry.example/?', False, id='empty-query'),
        pytest.param('https://registry.example/#x', False, id='fragment'),
        pytest.param('https://registry.example:0', False, id='port-zero'),
        pytest.param('https://registry.example:99999', False, id='port-out-of-range'),
        pytest.param('https://registry.example:abc', False, id='port-that-is-no-number'),
        pytest.param(' https://registry.example', False, id='leading-space'),
        pytest.param('https://registry.example\n', False, id='trailing-newline'),
        pytest.param('https://regis try.example', False, id='space-in-the-host'),
        pytest.param('https://registry.example/\x01', False, id='control-character'),
        pytest.param('https://registry.example/graphql', False, id='the-endpoint-itself'),
        pytest.param('https://registry.example/graphql/', False, id='the-endpoint-with-a-slash'),
        pytest.param('https://registry.example/api/graphql', False, id='the-endpoint-under-a-path'),
    ],
)
def test_the_program_and_the_backend_give_a_registry_address_the_same_verdict(url: str, accepted: bool) -> None:
    assert _accepts(sample_metadata.check_registry_url, url) is accepted
    assert _accepts(metamist.graphql_endpoint, url) is accepted


@pytest.mark.parametrize('audience', ['', ' ', '\t\n'])
def test_an_audience_that_is_empty_or_blank_is_refused(audience: str) -> None:
    with pytest.raises(ValueError, match='themis:sampleMetadataMetamistAudience'):
        sample_metadata.MetamistRegistry(url=_URL, audience=audience, registry_project_template=_TEMPLATE)


@pytest.mark.parametrize(
    ('template', 'accepted'),
    [
        ('{project}', True),
        ('{project}-test', True),
        ('site-{project}', True),
        ('', False),
        ('validation-test', False),
        ('{project}-{project}', False),
        ('{Project}-test', False),
    ],
)
def test_the_program_and_the_backend_give_a_registry_template_the_same_verdict(template: str, accepted: bool) -> None:
    assert _accepts(naming_templates.check_registry_project_template, template) is accepted
    assert _accepts(naming_template.NamingTemplate.parse, template) is accepted


def test_the_program_and_the_backend_share_the_placeholder() -> None:
    assert naming_templates.PLACEHOLDER == naming_template.PLACEHOLDER


def test_each_metamist_setting_goes_to_the_variable_the_backend_reads_it_from() -> None:
    registry = sample_metadata.MetamistRegistry(url=_URL, audience=_AUDIENCE, registry_project_template=_TEMPLATE)
    assert registry.settings() == {
        metamist.URL_VAR: _URL,
        metamist.AUDIENCE_VAR: _AUDIENCE,
        metamist.REGISTRY_PROJECT_TEMPLATE_VAR: _TEMPLATE,
    }


def test_the_fixture_settings_start_the_images_fixture_backend(
    monkeypatch: pytest.MonkeyPatch, exit_stack: contextlib.AsyncExitStack, tmp_path: pathlib.Path
) -> None:
    # The image exits at startup on a selector or a seed variable it does not know, so the names the program
    # gives the container are held to the image's own.
    table = tmp_path / phenotype_terms.FILE_NAME
    table.write_bytes(
        phenotype_terms.encode(
            phenotype_terms.Table(
                release='2026-09-01', terms={'HP:0001263': phenotype_terms.Term(label='a label')}, merged_into={}
            )
        )
    )
    registry = sample_metadata.FixtureRegistry(seed=_EMPTY_REGISTRY, phenotype_terms=str(table))
    assert isinstance(_image_backend(registry, monkeypatch, exit_stack), fixture.FixtureBackend)
    assert service_main.build_labels().release == '2026-09-01'


def test_the_resources_bucket_goes_to_the_variable_the_image_reads_it_from() -> None:
    assert sample_metadata.RESOURCES_BUCKET_ENV == service_main.RESOURCES_BUCKET_VAR


def test_the_trace_ratio_goes_to_the_variable_the_image_reads_it_from() -> None:
    assert sample_metadata.TRACE_SAMPLE_RATIO_ENV == tracing.SAMPLE_RATIO_VAR


@pytest.mark.parametrize('stack', capture.stack_names())
def test_the_service_is_handed_the_stack_s_trace_ratio_in_a_form_the_image_reads(
    stack: str, stack_programs: dict[str, capture.Capture], monkeypatch: pytest.MonkeyPatch
) -> None:
    # With the `metamist` backend the image exits at startup on a ratio that is unset or that it cannot read.
    handed = capture.env_values(_service(stack_programs[stack]))[sample_metadata.TRACE_SAMPLE_RATIO_ENV]
    assert isinstance(handed, str)
    monkeypatch.setenv(tracing.SAMPLE_RATIO_VAR, handed)
    assert tracing.sample_ratio_from_env() == float(capture.stack_config(stack)['themis:traceSampleRatio'])


@pytest.mark.parametrize('stack', capture.stack_names())
def test_project_wide_the_service_s_account_may_write_spans_and_nothing_else(
    stack: str, stack_programs: dict[str, capture.Capture]
) -> None:
    program = stack_programs[stack]
    workloads = {w.name: w for w in program.workloads if w.kind == 'service'}
    account = f'serviceAccount:{workloads[_SERVICE].service_account}'
    held = {b.capability for b in program.bindings if b.member == account and b.target == program.project}
    assert held == {'TraceWriter'}


def _service(program: capture.Capture) -> capture.Registration:
    (service,) = [s for s in capture.of_type(program, 'gcp:cloudrunv2/service:Service') if s.state['name'] == _SERVICE]
    return service


def _held_on_the_resources_bucket(program: capture.Capture) -> list[capture.Binding]:
    """The bindings the service's runtime account holds on the resources bucket."""
    workloads = {w.name: w for w in program.workloads if w.kind == 'service'}
    account = f'serviceAccount:{workloads[_SERVICE].service_account}'
    return [b for b in program.bindings if b.member == account and b.target == f'{program.project}-resources']


@pytest.mark.parametrize('stack', capture.stack_names())
def test_a_stack_whose_backend_reads_the_term_table_hands_the_service_the_bucket_and_the_grant(
    stack: str, stack_programs: dict[str, capture.Capture]
) -> None:
    # With the `metamist` backend the image reads the phenotype term table from the bucket before it serves.
    program, reads = stack_programs[stack], _stack_registry(stack).reads_resources_bucket
    handed = capture.env_values(_service(program)).get(sample_metadata.RESOURCES_BUCKET_ENV)
    assert handed == (f'{program.project}-resources' if reads else None)
    held = [(b.capability, b.role) for b in _held_on_the_resources_bucket(program)]
    assert held == ([('BucketObjectReader', 'roles/storage.objectViewer')] if reads else [])


@pytest.mark.parametrize('stack', capture.stack_names())
def test_the_service_is_made_after_the_grant_its_first_revision_reads_the_term_table_under(
    stack: str, stack_programs: dict[str, capture.Capture]
) -> None:
    # Cloud Run starts a revision as it makes the service, and the revision exits unless it can read the table.
    program = stack_programs[stack]
    grants = _held_on_the_resources_bucket(program)
    assert len(grants) == int(_stack_registry(stack).reads_resources_bucket)
    assert {grant.urn for grant in grants} <= program.dependencies[_service(program).urn]


def test_a_stack_of_the_fixture_backend_neither_hands_the_service_the_bucket_nor_grants_it() -> None:
    # No committed stack names the `fixture` backend, so dev's settings stand in, with the backend replaced.
    fixture_settings = {
        'themis:sampleMetadataBackend': sample_metadata.Backend.FIXTURE.value,
        'themis:sampleMetadataFixture': _EMPTY_REGISTRY,
        'themis:sampleMetadataFixturePhenotypeTerms': '/app/terms.json',
    }
    program = capture.capture_program_in_a_child('dev', fixture_settings)
    assert sample_metadata.RESOURCES_BUCKET_ENV not in capture.env_values(_service(program))
    assert not _held_on_the_resources_bucket(program)


@pytest.mark.parametrize('stack', capture.stack_names())
def test_the_startup_probe_waits_for_the_images_slowest_start(
    stack: str, stack_programs: dict[str, capture.Capture]
) -> None:
    # The image ends a start whose read of the term table fails with a message that says why. A probe that gives
    # up first kills the instance before the message is written.
    (container,) = _service(stack_programs[stack]).state['template']['containers']
    probe = container['startupProbe']
    assert probe['failureThreshold'] * probe['periodSeconds'] >= service_main.SLOWEST_START_SECONDS


def test_an_empty_audience_is_one_the_image_refuses_too(
    monkeypatch: pytest.MonkeyPatch, exit_stack: contextlib.AsyncExitStack
) -> None:
    registry = sample_metadata.MetamistRegistry(url=_URL, audience=_AUDIENCE, registry_project_template=_TEMPLATE)
    _image_backend(registry, monkeypatch, exit_stack)
    monkeypatch.setenv(metamist.AUDIENCE_VAR, '')
    with pytest.raises(SystemExit, match=metamist.AUDIENCE_VAR):
        service_main.build_backend(exit_stack)


@pytest.mark.parametrize('stack_file', capture.stack_files(), ids=lambda path: path.name)
def test_every_stacks_settings_start_the_backend_the_stack_names(
    stack_file: pathlib.Path, monkeypatch: pytest.MonkeyPatch, exit_stack: contextlib.AsyncExitStack
) -> None:
    registry = _stack_registry(stack_file.name.removeprefix('Pulumi.').removesuffix('.yaml'))
    expected = {
        sample_metadata.Backend.METAMIST: metamist.MetamistBackend,
        sample_metadata.Backend.FIXTURE: fixture.FixtureBackend,
    }
    assert isinstance(_image_backend(registry, monkeypatch, exit_stack), expected[registry.backend])


def test_the_service_is_handed_the_stacks_backend_and_settings(program: capture.Capture) -> None:
    registry = _stack_registry('dev')
    handed = capture.env_values(_service(program))
    stated = {sample_metadata.BACKEND_ENV: registry.backend.value, **registry.settings()}
    assert {name: handed.get(name) for name in stated} == stated


@pytest.mark.parametrize('stack', capture.stack_names())
def test_the_web_tier_is_handed_the_service_s_url_and_may_invoke_it(
    stack: str, stack_programs: dict[str, capture.Capture]
) -> None:
    # The web tier mints its ID token for the URL it is handed, and the service refuses a token of another audience.
    program = stack_programs[stack]
    (web,) = [s for s in capture.of_type(program, 'gcp:cloudrunv2/service:Service') if s.state['name'] == _WEB]
    audience = capture.env_values(_service(program))['THEMIS_ID_TOKEN_AUDIENCE']
    assert capture.env_values(web)['THEMIS_SAMPLE_METADATA_URL'] == audience
    workloads = {w.name: w for w in program.workloads if w.kind == 'service'}
    account = f'serviceAccount:{workloads[_WEB].service_account}'
    held = [(b.capability, b.role) for b in program.bindings if b.member == account and b.target == _SERVICE]
    assert held == [('ServiceInvoker', 'roles/run.invoker')]


def test_the_service_is_internal_only(program: capture.Capture) -> None:
    # Its answers carry storage locations and participant metadata, and nothing calls it from outside the VPC.
    services = {w.name: w for w in program.workloads if w.kind == 'service'}
    assert services[_SERVICE].ingress == 'INGRESS_TRAFFIC_INTERNAL_ONLY'
