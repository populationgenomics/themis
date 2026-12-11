"""The sample metadata entrypoint: its env-selected backend, and the gate it serves behind."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import pathlib
import re
import signal
from collections.abc import Callable, Iterator

import google.auth.exceptions
import pytest

from themis.family_data import phenotype_terms
from themis.rpc import auth_pb2
from themis.services import sample_metadata as sample_metadata_service
from themis.services.sample_metadata import __main__ as main_mod
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import fixture, metamist
from themis.services.sample_metadata import servicer as servicer_mod
from themis.services.sample_metadata.tests import harness
from themis.services.sample_metadata.tests import metamist_fake as fake
from themis.telemetry import serving, startup, tracing
from themis.testing import gate

_BACKEND_VAR = 'THEMIS_SAMPLE_METADATA_BACKEND'
_SETTLE_SECONDS = 10.0
# A step's line of the start-up clock, of which the step's name is kept.
_STEP = re.compile(r'startup: (.+) took [0-9.]+ s \([0-9.]+ s since the entry point\)')
# The steps every start logs, in the order it takes them. The last is logged once the server accepts calls.
_STEPS_OF_A_START = ['authorizer and backend built', 'tracing installed', 'term table read', 'server started']
_LAST_STEP = _STEPS_OF_A_START[-1]
_METAMIST_VARS = {
    metamist.URL_VAR: 'https://site.example.org',
    metamist.AUDIENCE_VAR: 'an-audience.example.org',
    metamist.REGISTRY_PROJECT_TEMPLATE_VAR: '{project}-test',
}


@pytest.fixture
def metamist_selected(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """The environment of a deployment that selects the Metamist backend with every setting it needs.

    The platform's identity is stood in for: the real helper asks the metadata server when it is built.
    """
    monkeypatch.setenv(_BACKEND_VAR, 'metamist')
    for name, value in _METAMIST_VARS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(metamist.id_token, 'http_authorization', lambda _audience: lambda: fake.AUTHORIZATION)
    return monkeypatch


@pytest.fixture
def stack() -> Iterator[contextlib.AsyncExitStack]:
    """The exit stack a test builds its backend on, unwound when the test ends."""
    built_on = contextlib.AsyncExitStack()
    yield built_on
    asyncio.run(built_on.aclose())


def test_the_authorizer_is_seeded_from_the_image_s_own_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_AUTHORIZER_BACKEND', 'fixture')
    monkeypatch.setenv('THEMIS_GCP_PROJECT', 'x')
    monkeypatch.setenv(
        'THEMIS_SAMPLE_METADATA_FIXTURE_CONTEXTS',
        '{"tok": {"analysis_id": "a", "project": {"id": "p"},'
        ' "data_scope": {"family_ids": ["f-7"]}, "clinvar_mask": {}}}',
    )
    monkeypatch.setenv('THEMIS_SAMPLE_METADATA_FIXTURE_CALLERS', '{}')
    authorizer = main_mod.build_authorizer()

    async def resolve() -> auth_pb2.SessionContext:
        return await authorizer.session_resolver('tok')

    context = asyncio.run(resolve())
    assert (context.project.id, list(context.data_scope.family_ids)) == ('p', ['f-7'])


def test_no_module_of_the_service_constructs_a_server() -> None:
    gate.assert_no_module_constructs_a_server(sample_metadata_service)


def test_the_servicer_reads_no_call_metadata() -> None:
    gate.assert_servicer_reads_no_call_metadata(servicer_mod)


def test_build_backend_requires_a_selector(monkeypatch: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack) -> None:
    monkeypatch.delenv(_BACKEND_VAR, raising=False)
    with pytest.raises(SystemExit, match=_BACKEND_VAR):
        main_mod.build_backend(stack)


@pytest.mark.parametrize('selector', ['', 'live', 'Fixture', 'Metamist'])
def test_build_backend_rejects_an_unknown_selector(
    monkeypatch: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack, selector: str
) -> None:
    monkeypatch.setenv(_BACKEND_VAR, selector)
    monkeypatch.setenv(fixture.FIXTURE_VAR, json.dumps(harness.toy_seed()))
    with pytest.raises(SystemExit, match=_BACKEND_VAR):
        main_mod.build_backend(stack)


def test_the_fixture_backend_requires_its_seed(
    monkeypatch: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack
) -> None:
    monkeypatch.setenv(_BACKEND_VAR, 'fixture')
    monkeypatch.delenv(fixture.FIXTURE_VAR, raising=False)
    with pytest.raises(SystemExit, match=fixture.FIXTURE_VAR):
        main_mod.build_backend(stack)


def test_the_fixture_backend_serves_its_seed(monkeypatch: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack) -> None:
    monkeypatch.setenv(_BACKEND_VAR, 'fixture')
    monkeypatch.setenv(fixture.FIXTURE_VAR, json.dumps(harness.toy_seed()))
    held = asyncio.run(main_mod.build_backend(stack).list_family_file_locations(harness.PROJECT, ['f-7']))
    assert set(held) == {'f-7'}


@pytest.mark.usefixtures('metamist_selected')
def test_the_metamist_backend_is_built_from_its_settings(stack: contextlib.AsyncExitStack) -> None:
    assert isinstance(main_mod.build_backend(stack), metamist.MetamistBackend)


@pytest.mark.parametrize('value', [None, ''], ids=['unset', 'empty'])
@pytest.mark.parametrize('name', sorted(_METAMIST_VARS))
def test_the_metamist_backend_requires_each_of_its_settings(
    metamist_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack, name: str, value: str | None
) -> None:
    if value is None:
        metamist_selected.delenv(name)
    else:
        metamist_selected.setenv(name, value)
    with pytest.raises(SystemExit, match=name):
        main_mod.build_backend(stack)


@pytest.mark.parametrize('template', ['ds-a-test', '{project}-{project}', '{dataset}-test'])
def test_a_registry_template_without_exactly_one_placeholder_is_refused(
    metamist_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack, template: str
) -> None:
    metamist_selected.setenv(metamist.REGISTRY_PROJECT_TEMPLATE_VAR, template)
    with pytest.raises(SystemExit, match=metamist.REGISTRY_PROJECT_TEMPLATE_VAR) as refusal:
        main_mod.build_backend(stack)
    assert template not in str(refusal.value)


@pytest.mark.parametrize(
    ('url', 'held_back'),
    [
        pytest.param('http://site.example.org', 'example', id='in-the-clear'),
        pytest.param('site.example.org', 'example', id='no-scheme'),
        pytest.param('https:///graphql', 'graphql', id='no-host'),
        pytest.param('https://someone:hunter2@site.example.org', 'hunter2', id='credentials'),
        pytest.param('https://@site.example.org', 'example', id='empty-credentials'),
        pytest.param('https://site.example.org/?x=1', 'x=1', id='query'),
        pytest.param('https://site.example.org/?', 'example', id='empty-query'),
        pytest.param('https://site.example.org/#x', 'example', id='fragment'),
        pytest.param('https://[notanip]/', 'notanip', id='host-that-is-no-address'),
        pytest.param('https://site.example.org:notaport', 'notaport', id='port-that-is-no-number'),
        pytest.param('https://site.example.org:99999', '99999', id='port-out-of-range'),
        pytest.param('https://site.example.org:0', 'example', id='port-zero'),
        pytest.param('https://site.example.org /api', 'example', id='space'),
        pytest.param(' https://site.example.org', 'example', id='leading-space'),
        pytest.param('https://site.example.org\n', 'example', id='trailing-newline'),
        pytest.param('https://si\tte.example.org', 'example', id='tab'),
        pytest.param('https://site.example.org/\x01', 'example', id='control-character'),
        pytest.param('https://site.example.org/graphql', 'example', id='the-endpoint-itself'),
        pytest.param('https://site.example.org/graphql/', 'example', id='the-endpoint-with-a-slash'),
        pytest.param('https://site.example.org/api/graphql', 'example', id='the-endpoint-under-a-path'),
    ],
)
def test_a_registry_url_that_is_not_plain_https_is_refused_at_startup_without_a_word_of_it(
    metamist_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack, url: str, held_back: str
) -> None:
    metamist_selected.setenv(metamist.URL_VAR, url)
    with pytest.raises(SystemExit, match=metamist.URL_VAR) as refusal:
        main_mod.build_backend(stack)
    # The refusal and every cause that would be printed beneath it.
    said = []
    link: BaseException | None = refusal.value
    while link is not None:
        said.append(str(link))
        link = link.__cause__ or (None if link.__suppress_context__ else link.__context__)
    assert not [text for text in said if url in text or held_back in text]


@pytest.mark.parametrize(
    ('base_url', 'endpoint'),
    [
        ('https://site.example.org', 'https://site.example.org/graphql'),
        ('https://site.example.org/', 'https://site.example.org/graphql'),
        ('https://site.example.org:8443/api/', 'https://site.example.org:8443/api/graphql'),
        ('https://[2001:db8::1]:8443', 'https://[2001:db8::1]:8443/graphql'),
    ],
)
def test_the_graphql_endpoint_lies_under_the_registry_s_base_url(base_url: str, endpoint: str) -> None:
    assert metamist.graphql_endpoint(base_url) == endpoint


@pytest.mark.usefixtures('metamist_selected')
def test_the_http_client_is_closed_when_the_stack_the_backend_was_built_on_unwinds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def call_before_and_after() -> tuple[str, str]:
        async def outcome(backend: backend_mod.SampleMetadataBackend) -> str:
            with pytest.raises(backend_mod.RegistryUnavailableError) as raised:
                await backend.list_family_file_locations(harness.PROJECT, ['7'])
            return str(raised.value)

        async with contextlib.AsyncExitStack() as serving:
            backend = main_mod.build_backend(serving)
            while_serving = await outcome(backend)
        return while_serving, await outcome(backend)

    # Nothing listens at the address: an open client is refused the connection, a closed one sends nothing.
    with fake.unused_url() as url:
        monkeypatch.setenv(metamist.URL_VAR, url.replace('http://', 'https://'))
        assert asyncio.run(call_before_and_after()) == (
            'the registry could not be reached',
            'the request to the registry failed (RuntimeError)',
        )


def test_the_metamist_backend_takes_its_token_from_the_shared_helper_for_the_configured_audience(
    metamist_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack
) -> None:
    audiences: list[str] = []
    asked: list[str] = []

    def http_authorization(audience: str) -> Callable[[], str]:
        audiences.append(audience)

        def authorization() -> str:
            asked.append(audience)
            return fake.AUTHORIZATION

        return authorization

    metamist_selected.setattr(metamist.id_token, 'http_authorization', http_authorization)
    # Nothing listens at the address, so the call ends once it has its token and the connection is refused.
    with fake.unused_url() as url:
        metamist_selected.setenv(metamist.URL_VAR, url.replace('http://', 'https://'))
        backend = main_mod.build_backend(stack)
        with pytest.raises(backend_mod.RegistryUnavailableError, match='could not be reached'):
            asyncio.run(backend.list_family_file_locations(harness.PROJECT, ['7']))
    assert audiences == asked == [_METAMIST_VARS[metamist.AUDIENCE_VAR]]


def test_the_metamist_backend_refuses_to_start_where_the_platform_states_no_identity(
    metamist_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack
) -> None:
    def http_authorization(_audience: str) -> Callable[[], str]:
        raise google.auth.exceptions.TransportError('no metadata server')

    metamist_selected.setattr(metamist.id_token, 'http_authorization', http_authorization)
    with pytest.raises(SystemExit, match='the platform states none'):
        main_mod.build_backend(stack)


def test_the_fixture_backend_is_never_traced(monkeypatch: pytest.MonkeyPatch) -> None:
    # Offline, the ratio is never read: its absence is no error, and nothing reaches Google Cloud.
    monkeypatch.setenv(_BACKEND_VAR, 'fixture')
    monkeypatch.delenv(tracing.SAMPLE_RATIO_VAR, raising=False)
    main_mod.install_tracing()


def test_the_metamist_backend_requires_a_sample_ratio(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(_BACKEND_VAR, 'metamist')
    monkeypatch.delenv(tracing.SAMPLE_RATIO_VAR, raising=False)
    with pytest.raises(SystemExit, match=tracing.SAMPLE_RATIO_VAR):
        main_mod.install_tracing()


@pytest.fixture
def fixture_service(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> pytest.LogCaptureFixture:
    """The environment of a service on the fixture backend, on a port of the system's choosing.

    Returns:
        The log, which holds the start-up clock's lines.
    """
    table = tmp_path / phenotype_terms.FILE_NAME
    table.write_bytes(
        phenotype_terms.encode(
            phenotype_terms.Table(
                release=harness.RELEASE, terms={'HP:0001263': phenotype_terms.Term(label='a label')}, merged_into={}
            )
        )
    )
    for name, value in {
        'THEMIS_AUTHORIZER_BACKEND': 'fixture',
        'THEMIS_GCP_PROJECT': 'x',
        'THEMIS_SAMPLE_METADATA_FIXTURE_CONTEXTS': '{}',
        'THEMIS_SAMPLE_METADATA_FIXTURE_CALLERS': '{}',
        _BACKEND_VAR: 'fixture',
        fixture.FIXTURE_VAR: json.dumps(harness.toy_seed()),
        main_mod.FIXTURE_PHENOTYPE_TERMS_VAR: str(table),
        'PORT': '0',
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv(tracing.SAMPLE_RATIO_VAR, raising=False)
    caplog.set_level(logging.INFO, logger=startup.__name__)
    return caplog


def _steps(log: pytest.LogCaptureFixture) -> list[str]:
    """The steps the start-up clock has logged, in order."""
    logged = [record.getMessage() for record in log.records if record.name == startup.__name__]
    return [step.group(1) for step in map(_STEP.fullmatch, logged) if step]


async def _serve_until_sigterm(log: pytest.LogCaptureFixture) -> None:
    """Run the entry point's serving until it has started, send this process SIGTERM, and wait for it to end."""
    served = asyncio.ensure_future(main_mod._serve(startup.StartupClock()))
    async with asyncio.timeout(_SETTLE_SECONDS):
        while _LAST_STEP not in _steps(log) and not served.done():
            await asyncio.sleep(0.01)
        if served.done():
            await served
        # Only under the serving loop's own handler: with the default disposition this would kill pytest.
        assert signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL
        os.kill(os.getpid(), signal.SIGTERM)
        await served


def test_a_start_logs_the_steps_it_must_in_their_order_and_then_serves_until_sigterm(
    fixture_service: pytest.LogCaptureFixture,
) -> None:
    asyncio.run(_serve_until_sigterm(fixture_service))
    assert [step for step in _steps(fixture_service) if step in _STEPS_OF_A_START] == _STEPS_OF_A_START


def test_a_service_that_sigterm_stops_flushes_the_spans_it_still_holds(
    fixture_service: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    flushed: list[object] = []
    monkeypatch.setattr(tracing, 'flush', flushed.append)
    asyncio.run(_serve_until_sigterm(fixture_service))
    assert flushed == [serving.FLUSH_TIMEOUT]
