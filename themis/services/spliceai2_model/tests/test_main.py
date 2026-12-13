"""The SpliceAI2 model entrypoint: who its gate admits, its env-selected backend, and a start."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import pathlib
import re
import shlex
import signal
import threading
import tomllib
from collections.abc import Iterator
from typing import override

import grpc
import grpc.aio
import numpy as np
import pytest
from grpc_health.v1 import health_pb2, health_pb2_grpc

from buf.validate import validate_pb2
from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth import session as session_mod
from themis.rpc import auth_pb2, sandbox_options_pb2, spliceai2_model_pb2
from themis.services import spliceai2_model as spliceai2_model_service
from themis.services.spliceai2_model import __main__ as main_mod
from themis.services.spliceai2_model import fixture, live
from themis.services.spliceai2_model import model as model_mod
from themis.services.spliceai2_model import servicer as servicer_mod
from themis.services.spliceai2_model.tests import harness
from themis.telemetry import startup
from themis.testing import auth as auth_fixture
from themis.testing import gate

_BACKEND_VAR = 'THEMIS_SPLICEAI2_MODEL_BACKEND'
_REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
_SETTLE_SECONDS = 10.0
# A step's line of the start-up clock, of which the step's name is kept.
_STEP = re.compile(r'startup: (.+) took [0-9.]+ s \([0-9.]+ s since the entry point\)')
_LAST_STEP = 'health set to SERVING'
_NO_VARIANT = json.dumps({'score_variant': {}})


@pytest.fixture
def stack() -> Iterator[contextlib.AsyncExitStack]:
    """The exit stack a test builds its backend on, unwound when the test ends."""
    built_on = contextlib.AsyncExitStack()
    yield built_on
    asyncio.run(built_on.aclose())


@pytest.fixture
def live_selected(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> pytest.MonkeyPatch:
    """The environment of a deployment that selects the live backend, over `harness.genome` with no planted letter."""
    harness.genome(tmp_path, {})
    monkeypatch.setenv(_BACKEND_VAR, 'live')
    monkeypatch.setenv(live.REFERENCE_FASTA_VAR, str(tmp_path / 'genome.fa'))
    monkeypatch.setenv(live.DEVICE_VAR, 'cpu')
    return monkeypatch


def _motif_model(directory: pathlib.Path, device: str) -> model_mod.SpliceSiteModel:
    del directory, device
    return harness.MotifModel()


def _build(stack: contextlib.AsyncExitStack, load_model: main_mod.ModelLoader = _motif_model) -> object:
    return asyncio.run(main_mod.build_backend(stack, startup.StartupClock(), load_model=load_model))


def test_a_call_as_the_evidence_account_is_admitted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        fixture.FIXTURE_VAR, json.dumps({'score_variant': {'chr7-5-A-G': {'fault': 'window_off_chromosome'}}})
    )
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        harness.score(fixture.backend_from_env(), harness.request(5, 'A', 'G'), metadata=harness.EVIDENCE)
    # The servicer's own answer, so the gate let the call through.
    assert raised.value.code() is grpc.StatusCode.NOT_FOUND


def test_a_call_as_the_web_account_is_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(fixture.FIXTURE_VAR, _NO_VARIANT)
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        harness.score(fixture.backend_from_env(), harness.request(5, 'A', 'G'), metadata=harness.WEB)
    assert raised.value.code() is grpc.StatusCode.PERMISSION_DENIED
    assert raised.value.details() == 'the caller is not admitted to this rpc'


def test_a_call_that_presents_a_session_token_is_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(fixture.FIXTURE_VAR, _NO_VARIANT)
    with_a_token = (*harness.EVIDENCE, *auth_fixture.claim(sandbox_options_pb2.CALLING_AS_SELF, 'a-session-token'))
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        harness.score(fixture.backend_from_env(), harness.request(5, 'A', 'G'), metadata=with_a_token)
    assert raised.value.code() is grpc.StatusCode.PERMISSION_DENIED
    assert raised.value.details() == 'the session the claim names does not resolve'


def test_the_authorizer_resolves_no_session_token() -> None:
    authorizer = main_mod.build_authorizer()

    async def resolve() -> auth_pb2.SessionContext:
        return await authorizer.session_resolver('a-session-token')

    with pytest.raises(session_mod.UnresolvedSessionError):
        asyncio.run(resolve())


def test_the_authorizer_of_a_deployment_needs_no_address_of_the_auth_service(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(interceptor_mod.AUTHORIZER_VAR, 'http')
    monkeypatch.setenv(interceptor_mod.AUDIENCE_VAR, 'https://themis-spliceai2-model.example.org')
    monkeypatch.delenv('THEMIS_AUTH_URL', raising=False)
    monkeypatch.delenv('THEMIS_SPLICEAI2_MODEL_FIXTURE_CALLERS')
    assert main_mod.build_authorizer().project == harness.PROJECT


def test_no_module_of_the_service_constructs_a_server() -> None:
    gate.assert_no_module_constructs_a_server(spliceai2_model_service)


def test_the_servicer_reads_no_call_metadata() -> None:
    gate.assert_servicer_reads_no_call_metadata(servicer_mod)


def test_build_backend_requires_a_selector(monkeypatch: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack) -> None:
    monkeypatch.delenv(_BACKEND_VAR, raising=False)
    with pytest.raises(SystemExit, match=_BACKEND_VAR):
        _build(stack)


@pytest.mark.parametrize('selector', ['', 'torch', 'Fixture', 'Live'])
def test_build_backend_rejects_an_unknown_selector(
    live_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack, selector: str
) -> None:
    live_selected.setenv(_BACKEND_VAR, selector)
    live_selected.setenv(fixture.FIXTURE_VAR, _NO_VARIANT)
    with pytest.raises(SystemExit, match=_BACKEND_VAR):
        _build(stack)


def test_the_fixture_backend_is_built_from_its_seed_without_a_model(
    monkeypatch: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack
) -> None:
    def no_model(directory: pathlib.Path, device: str) -> model_mod.SpliceSiteModel:
        raise AssertionError(f'the fixture backend loaded checkpoints from {directory} onto {device}')

    monkeypatch.setenv(_BACKEND_VAR, 'fixture')
    monkeypatch.setenv(fixture.FIXTURE_VAR, _NO_VARIANT)
    assert isinstance(_build(stack, no_model), fixture.FixtureBackend)


def test_the_live_backend_scores_over_the_reference_and_the_checkpoints_its_settings_name(
    live_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack, tmp_path: pathlib.Path
) -> None:
    loaded: list[tuple[pathlib.Path, str]] = []

    def load_model(directory: pathlib.Path, device: str) -> model_mod.SpliceSiteModel:
        loaded.append((directory, device))
        return harness.MotifModel()

    live_selected.setenv(live.DEVICE_VAR, 'cuda')
    backend = _build(stack, load_model)
    assert isinstance(backend, live.LiveBackend)
    answer = asyncio.run(backend.score_variant(harness.request(100_000, 'C', 'CGT')))
    assert answer.strands[0].donor_gain[0].delta_score == 0.5
    assert answer.reference_fasta_uri == str(tmp_path / 'genome.fa')
    assert loaded == [(pathlib.Path('/opt/spliceai2'), 'cuda')]


@pytest.mark.parametrize('value', [None, ''], ids=['unset', 'empty'])
@pytest.mark.parametrize('name', [live.REFERENCE_FASTA_VAR, live.DEVICE_VAR])
def test_the_live_backend_requires_each_of_its_settings(
    live_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack, name: str, value: str | None
) -> None:
    if value is None:
        live_selected.delenv(name)
    else:
        live_selected.setenv(name, value)
    with pytest.raises(SystemExit, match=name):
        _build(stack)


@pytest.mark.parametrize('device', ['gpu', 'CUDA', 'cuda:0', 'mps'])
def test_a_device_that_is_neither_cuda_nor_cpu_is_refused(
    live_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack, device: str
) -> None:
    live_selected.setenv(live.DEVICE_VAR, device)
    with pytest.raises(SystemExit, match=live.DEVICE_VAR):
        _build(stack)


@pytest.mark.parametrize('address', ['genome.fa', './genome.fa', 'https://example.org/genome.fa', 'gs://bucket'])
def test_a_reference_address_that_is_neither_an_object_s_nor_an_absolute_path_is_refused(
    live_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack, address: str
) -> None:
    live_selected.setenv(live.REFERENCE_FASTA_VAR, address)
    with pytest.raises(SystemExit, match=live.REFERENCE_FASTA_VAR):
        _build(stack)


def test_a_reference_without_its_index_is_refused_at_startup(
    live_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack, tmp_path: pathlib.Path
) -> None:
    del live_selected
    (tmp_path / 'genome.fa.fai').unlink()
    with pytest.raises(SystemExit, match='the reference cannot be opened'):
        _build(stack)


def test_a_reference_object_without_a_credential_to_read_it_with_is_refused_at_startup(
    live_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack, tmp_path: pathlib.Path
) -> None:
    live_selected.setenv(live.REFERENCE_FASTA_VAR, 'gs://example-resources/genome.fa')
    live_selected.setenv('GOOGLE_APPLICATION_CREDENTIALS', str(tmp_path / 'absent.json'))
    with pytest.raises(SystemExit, match='states no credential or no project to read the reference with'):
        _build(stack)


def test_a_reference_whose_index_lacks_a_chromosome_a_request_may_name_is_refused_at_startup(
    live_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack, tmp_path: pathlib.Path
) -> None:
    del live_selected
    index = tmp_path / 'genome.fa.fai'
    index.write_text(''.join(line for line in index.read_text('ascii').splitlines(keepends=True) if 'chrY' not in line))
    with pytest.raises(SystemExit, match='places no chrY'):
        _build(stack)


@pytest.mark.parametrize(
    'failure', [FileNotFoundError('model-01.ckpt'), RuntimeError('the model is to run on cuda, and torch finds no GPU')]
)
def test_checkpoints_that_cannot_be_loaded_end_the_start(
    live_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack, failure: Exception
) -> None:
    del live_selected

    def load_model(directory: pathlib.Path, device: str) -> model_mod.SpliceSiteModel:
        del directory, device
        raise failure

    with pytest.raises(SystemExit, match='cannot be loaded onto cpu'):
        _build(stack, load_model)


class _ScoresTooFew(harness.MotifModel):
    """A model that scores one position fewer than the checkpoints do."""

    @override
    def site_scores(self, encoded: np.ndarray) -> np.ndarray:
        return super().site_scores(encoded)[:, 1:]


def test_a_model_whose_first_pass_scores_another_number_of_positions_ends_the_start(
    live_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack
) -> None:
    del live_selected
    with pytest.raises(SystemExit, match='the model cannot score a window of the reference on cpu'):
        _build(stack, lambda _directory, _device: _ScoresTooFew())


def test_a_reference_whose_fasta_file_cannot_be_read_ends_the_start(
    live_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack, tmp_path: pathlib.Path
) -> None:
    del live_selected
    (tmp_path / 'genome.fa').unlink()
    with pytest.raises(SystemExit, match='no window of the reference can be read'):
        _build(stack)


def test_a_reference_with_no_chromosome_as_long_as_the_model_s_window_ends_the_start(
    live_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack, tmp_path: pathlib.Path
) -> None:
    del live_selected
    harness.write_fasta(tmp_path, dict.fromkeys(live.CHROMOSOMES, 'ACGT'))
    with pytest.raises(SystemExit, match='no chromosome has the 196,608 bases the model reads'):
        _build(stack)


def test_the_chromosomes_the_reference_has_to_hold_are_those_a_request_may_name() -> None:
    field = spliceai2_model_pb2.ScoreVariantRequest.DESCRIPTOR.fields_by_name['chromosome']
    rules = field.GetOptions().Extensions[validate_pb2.field]  # pyright: ignore[reportArgumentType]
    candidates = [f'chr{name}' for name in (*range(40), 'X', 'Y', 'M', 'MT', 'Un')]
    assert [name for name in candidates if re.fullmatch(rules.string.pattern, name)] == list(live.CHROMOSOMES)


def test_the_model_runs_once_before_the_backend_is_handed_over(
    live_selected: pytest.MonkeyPatch, stack: contextlib.AsyncExitStack
) -> None:
    del live_selected
    site_model = harness.MotifModel()
    _build(stack, lambda _directory, _device: site_model)
    assert site_model.passes == 1


def _steps(log: pytest.LogCaptureFixture) -> list[str]:
    """The steps the start-up clock has logged, in order."""
    logged = [record.getMessage() for record in log.records if record.name == startup.__name__]
    return [step.group(1) for step in map(_STEP.fullmatch, logged) if step]


async def _serve_until_sigterm(log: pytest.LogCaptureFixture) -> None:
    """Run the entry point's serving until it has started, send this process SIGTERM, and wait for it to end."""
    served = asyncio.ensure_future(main_mod._serve(startup.StartupClock(), load_model=_motif_model))
    async with asyncio.timeout(_SETTLE_SECONDS):
        while _LAST_STEP not in _steps(log) and not served.done():
            await asyncio.sleep(0.01)
        if served.done():
            await served
        # Only under the serving loop's own handler: with the default disposition this would kill pytest.
        assert signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL
        os.kill(os.getpid(), signal.SIGTERM)
        await served


def test_a_live_start_logs_its_steps_in_their_order_and_then_serves_until_sigterm(
    live_selected: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    live_selected.setenv('PORT', '0')
    caplog.set_level(logging.INFO, logger=startup.__name__)
    asyncio.run(_serve_until_sigterm(caplog))
    assert _steps(caplog) == [
        'authorizer built',
        'server started',
        'reference index read',
        'checkpoints loaded',
        'first pass of the model run',
        'backend built',
        'health set to SERVING',
    ]


def test_health_says_not_serving_while_the_model_loads_and_serving_once_it_is_loaded(
    live_selected: pytest.MonkeyPatch,
) -> None:
    live_selected.setenv('PORT', '0')
    began, let_finish = threading.Event(), threading.Event()

    def load_model(directory: pathlib.Path, device: str) -> model_mod.SpliceSiteModel:
        del directory, device
        began.set()
        if not let_finish.wait(timeout=_SETTLE_SECONDS):
            raise RuntimeError('the test did not let the load finish')
        return harness.MotifModel()

    async def run() -> tuple[int, int]:
        async with (
            main_mod._listening(startup.StartupClock(), load_model=load_model) as (_server, port, become_ready),
            grpc.aio.insecure_channel(f'127.0.0.1:{port}') as channel,
        ):
            stub = health_pb2_grpc.HealthStub(channel)
            becoming_ready = asyncio.ensure_future(become_ready())
            try:
                assert await asyncio.to_thread(began.wait, _SETTLE_SECONDS), 'the start never reached its load'
                during = await stub.Check(health_pb2.HealthCheckRequest())  # pyright: ignore[reportAttributeAccessIssue]
            finally:
                let_finish.set()
            await becoming_ready
            after = await stub.Check(health_pb2.HealthCheckRequest())  # pyright: ignore[reportAttributeAccessIssue]
            return during.status, after.status

    assert asyncio.run(run()) == (
        health_pb2.HealthCheckResponse.NOT_SERVING,
        health_pb2.HealthCheckResponse.SERVING,
    )


def test_a_load_that_fails_after_the_server_has_started_ends_serving_with_the_cause(
    live_selected: pytest.MonkeyPatch,
) -> None:
    live_selected.setenv('PORT', '0')

    def load_model(directory: pathlib.Path, device: str) -> model_mod.SpliceSiteModel:
        del directory, device
        raise RuntimeError('the model is to run on cuda, and torch finds no GPU')

    async def serve() -> None:
        # A serve that kept running over the failed load ends here, with another error than the load's.
        async with asyncio.timeout(_SETTLE_SECONDS):
            await main_mod._serve(startup.StartupClock(), load_model=load_model)

    with pytest.raises(SystemExit, match='cannot be loaded onto cpu: the model is to run on cuda'):
        asyncio.run(serve())


def test_the_model_version_is_the_release_of_illumina_s_package_that_the_image_installs() -> None:
    groups = tomllib.loads((_REPO_ROOT / 'pyproject.toml').read_text('utf-8'))['dependency-groups']
    assert f'spliceai2=={model_mod.MODEL_VERSION}' in groups['spliceai2_model']


def test_the_image_puts_the_checkpoints_where_the_entry_point_reads_them() -> None:
    dockerfile = (_REPO_ROOT / 'themis/services/spliceai2_model/Dockerfile').read_text('utf-8')
    from_weights = [shlex.split(line) for line in dockerfile.splitlines() if line.startswith('COPY --from=weights')]
    assert len(from_weights) == 1
    operands = [word for word in from_weights[0][1:] if not word.startswith('--')]
    assert tuple(operands[:-1]) == model_mod.CHECKPOINT_NAMES
    assert pathlib.Path(operands[-1]) == main_mod.WEIGHTS_DIRECTORY
    assert operands[-1].endswith('/')
