"""The splice interface's env contract and gRPC registration seam."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
import json
import pathlib
from collections.abc import AsyncIterator, Awaitable, Callable

import grpc
import grpc.aio
import httpx2
import pytest

from themis.common import authored_status
from themis.reference_data import spliceai2_scores
from themis.rpc import splice_pb2, splice_pb2_grpc, spliceai2_model_pb2, spliceai2_model_pb2_grpc
from themis.services.evidence import deps as deps_mod
from themis.services.evidence import release as release_mod
from themis.services.evidence import resources as resources_mod
from themis.services.evidence.splice import interface, spliceai2, spliceai2_model
from themis.services.evidence.splice.tests import fake_spliceai2_model, spliceai2_sources
from themis.services.evidence.tests import authz
from themis.testing import in_process_grpc, reference_release, spliceai2_table_files

_FIXTURES = pathlib.Path(__file__).resolve().parents[2] / 'upstreams' / 'tests' / 'fixtures'
_SPLICE_FIXTURE = json.loads((_FIXTURES / 'spliceai.json').read_bytes())
_SEED = json.dumps(
    {
        'predict_deltas': {'13-32332343-A-G': {'spliceai_loss': 0.5}},
        'predict_spliceai2': {'13-32332343-A-G': {'precomputed': {'score_cutoff': 0.05}, 'spliceai2_release': '2.0'}},
        'predict_skip_outcome': {'NM_000059.4:GRCh38:exon:11': {'gene': 'BRCA2'}},
    }
)


def _no_network(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError(f'unexpected network call: {request.url}')


@contextlib.asynccontextmanager
async def _deps_context(
    http_client: httpx2.AsyncClient | None = None,
    *,
    open_resources: Callable[[], resources_mod.Resources] = reference_release.unused_resources,
    open_release: Callable[[], release_mod.Release] = reference_release.unused,
) -> AsyncIterator[deps_mod.Deps]:
    async with contextlib.AsyncExitStack() as stack:
        client = (
            http_client
            if http_client is not None
            else await stack.enter_async_context(httpx2.AsyncClient(transport=httpx2.MockTransport(_no_network)))
        )
        yield deps_mod.Deps(
            authorizer=authz.authorizer(),
            http_client=client,
            stack=stack,
            open_resources=open_resources,
            open_release=open_release,
        )


@contextlib.asynccontextmanager
async def _serving(
    http_client: httpx2.AsyncClient | None = None,
    *,
    open_resources: Callable[[], resources_mod.Resources] = reference_release.unused_resources,
    open_release: Callable[[], release_mod.Release] = reference_release.unused,
) -> AsyncIterator[splice_pb2_grpc.SpliceAsyncStub]:
    async with _deps_context(http_client, open_resources=open_resources, open_release=open_release) as deps:
        register = functools.partial(interface.register, deps=deps)
        async with authz.gated(register) as channel:
            yield splice_pb2_grpc.SpliceStub(channel)


def _start_server() -> None:
    async def run() -> None:
        async with _serving():
            pass

    asyncio.run(run())


def test_backend_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('THEMIS_SPLICE_BACKEND', raising=False)
    with pytest.raises(SystemExit, match='THEMIS_SPLICE_BACKEND'):
        _start_server()


def test_unknown_backend_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'bogus')
    with pytest.raises(SystemExit, match='bogus'):
        _start_server()


def test_fixture_seed_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'fixture')
    monkeypatch.delenv('THEMIS_SPLICE_FIXTURE', raising=False)
    with pytest.raises(SystemExit, match='THEMIS_SPLICE_FIXTURE'):
        _start_server()


def test_fixture_selector_serves_seeded_predict_deltas(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'fixture')
    monkeypatch.setenv('THEMIS_SPLICE_FIXTURE', _SEED)

    async def run() -> splice_pb2.PredictDeltasResponse:
        async with _serving() as stub:
            return await stub.PredictDeltas(splice_pb2.PredictDeltasRequest(variant='13-32332343-A-G'))

    assert asyncio.run(run()).spliceai_loss == 0.5


def test_fixture_selector_serves_seeded_predict_spliceai2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'fixture')
    monkeypatch.setenv('THEMIS_SPLICE_FIXTURE', _SEED)

    async def run() -> splice_pb2.PredictSpliceAi2Response:
        async with _serving() as stub:
            return await stub.PredictSpliceAi2(splice_pb2.PredictSpliceAi2Request(variant='13-32332343-A-G'))

    assert asyncio.run(run()).precomputed.score_cutoff == 0.05


def test_a_seeded_spliceai2_answer_that_names_no_source_fails_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'fixture')
    monkeypatch.setenv('THEMIS_SPLICE_FIXTURE', json.dumps({'predict_spliceai2': {'13-32332343-A-G': {}}}))
    with pytest.raises(SystemExit, match=r"THEMIS_SPLICE_FIXTURE section 'predict_spliceai2'.*13-32332343-A-G"):
        _start_server()


def test_a_seeded_spliceai2_answer_that_states_no_release_fails_the_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'fixture')
    seed = {'predict_spliceai2': {'13-32332343-A-G': {'precomputed': {'score_cutoff': 0.05}}}}
    monkeypatch.setenv('THEMIS_SPLICE_FIXTURE', json.dumps(seed))
    with pytest.raises(SystemExit, match=r"THEMIS_SPLICE_FIXTURE section 'predict_spliceai2'.*spliceai2_release"):
        _start_server()


def test_fixture_selector_serves_seeded_predict_skip_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'fixture')
    monkeypatch.setenv('THEMIS_SPLICE_FIXTURE', _SEED)

    async def run() -> splice_pb2.PredictSkipOutcomeResponse:
        async with _serving() as stub:
            return await stub.PredictSkipOutcome(
                splice_pb2.PredictSkipOutcomeRequest(transcript='NM_000059.4', genome_build='GRCh38', exon=11)
            )

    assert asyncio.run(run()).gene == 'BRCA2'


@pytest.mark.parametrize(
    'call',
    [
        pytest.param(
            lambda s: s.PredictDeltas(splice_pb2.PredictDeltasRequest(variant='13-32332343-A-T')),
            id='predict_deltas',
        ),
        pytest.param(
            lambda s: s.PredictSpliceAi2(splice_pb2.PredictSpliceAi2Request(variant='13-32332343-A-T')),
            id='predict_spliceai2',
        ),
        pytest.param(
            lambda s: s.PredictSkipOutcome(
                splice_pb2.PredictSkipOutcomeRequest(transcript='NM_000059.4', genome_build='GRCh38', exon=12)
            ),
            id='predict_skip_outcome',
        ),
    ],
)
def test_fixture_selector_reports_unseeded_keys_as_not_found(
    monkeypatch: pytest.MonkeyPatch,
    call: Callable[[splice_pb2_grpc.SpliceAsyncStub], Awaitable[object]],
) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'fixture')
    monkeypatch.setenv('THEMIS_SPLICE_FIXTURE', _SEED)

    async def run() -> None:
        async with _serving() as stub:
            await call(stub)

    with pytest.raises(grpc.aio.AioRpcError) as unseeded:
        asyncio.run(run())
    assert unseeded.value.code() is grpc.StatusCode.NOT_FOUND
    assert authored_status.authored(unseeded.value)
    assert 'seeded' in (unseeded.value.details() or '')


@pytest.mark.parametrize(
    'call',
    [
        pytest.param(
            lambda s: s.PredictDeltas(splice_pb2.PredictDeltasRequest(variant='13-32332343-A-G')),
            id='predict_deltas',
        ),
        pytest.param(
            lambda s: s.PredictSkipOutcome(
                splice_pb2.PredictSkipOutcomeRequest(transcript='NM_000059.4', genome_build='GRCh38', exon=11)
            ),
            id='predict_skip_outcome',
        ),
    ],
)
def test_register_denies_an_unadmitted_caller(
    monkeypatch: pytest.MonkeyPatch,
    call: Callable[[splice_pb2_grpc.SpliceAsyncStub], Awaitable[object]],
) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'fixture')
    monkeypatch.setenv('THEMIS_SPLICE_FIXTURE', _SEED)

    async def run() -> None:
        async with (
            _deps_context() as deps,
            in_process_grpc.serving(
                functools.partial(interface.register, deps=deps),
                interceptors=(authz.InjectMetadata(authz.WEB),),
                server_interceptors=authz.server_interceptors(),
            ) as channel,
        ):
            await call(splice_pb2_grpc.SpliceStub(channel))

    with pytest.raises(grpc.aio.AioRpcError) as caught:
        asyncio.run(run())
    assert caught.value.code() is grpc.StatusCode.PERMISSION_DENIED


def test_live_selector_serves_over_the_shared_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'live')

    def handler(request: httpx2.Request) -> httpx2.Response:
        if '/spliceai/' in request.url.path:
            return httpx2.Response(200, json=_SPLICE_FIXTURE['spliceai'])
        return httpx2.Response(200, json=_SPLICE_FIXTURE['pangolin'])

    async def run(sources: spliceai2_sources.LiveSources) -> splice_pb2.PredictDeltasResponse:
        async with (
            httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http_client,
            _serving(http_client, open_resources=sources.open_resources, open_release=sources.open_release) as stub,
        ):
            return await stub.PredictDeltas(splice_pb2.PredictDeltasRequest(variant='8-140300616-T-G'))

    with spliceai2_sources.live_sources(monkeypatch) as sources:
        reply = asyncio.run(run(sources))
    assert reply.spliceai_loss == 0.83
    assert reply.pangolin_loss == 0.85


def _start_live_server(sources: spliceai2_sources.LiveSources) -> None:
    async def run() -> None:
        async with _serving(open_resources=sources.open_resources, open_release=sources.open_release):
            pass

    asyncio.run(run())


def test_the_live_selector_serves_spliceai2_scores_from_the_pinned_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'live')
    gene = spliceai2_table_files.gene(
        'ENSG90000000001', 'chr1', 1200, 1400, '+', symbol='TSTONE', hgnc_id='HGNC:9000001'
    )
    row = spliceai2_table_files.score(
        chrom='chr1', pos=1250, ref='T', alt='C', strand='+', donor_loss=[(0.62, -3, 0.71, 0.09)]
    )

    async def run(sources: spliceai2_sources.LiveSources) -> splice_pb2.PredictSpliceAi2Response:
        async with _serving(open_resources=sources.open_resources, open_release=sources.open_release) as stub:
            return await stub.PredictSpliceAi2(splice_pb2.PredictSpliceAi2Request(variant='1-1250-T-C'))

    with spliceai2_sources.live_sources(monkeypatch, snvs={'chr1': [row]}, genes=[gene]) as sources:
        answer = asyncio.run(run(sources))

    [strand] = answer.precomputed.strands
    assert [site.delta_score for site in strand.donor_loss] == [0.62]


def test_the_live_selector_requires_the_model_services_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'live')
    with spliceai2_sources.live_sources(monkeypatch) as sources:
        monkeypatch.delenv('THEMIS_SPLICEAI2_MODEL_URL')
        with pytest.raises(SystemExit, match='THEMIS_SPLICEAI2_MODEL_URL'):
            _start_live_server(sources)


def test_a_module_that_pins_no_build_fails_the_start_and_says_what_to_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'live')
    with spliceai2_sources.live_sources(monkeypatch) as sources:
        monkeypatch.setattr(spliceai2_scores, 'PINNED_BUILD_ID', None)
        with pytest.raises(SystemExit, match=r'set PINNED_BUILD_ID in themis/reference_data/spliceai2_scores\.py'):
            _start_live_server(sources)


def test_a_pin_that_is_no_build_id_fails_the_start_and_names_the_constant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'live')
    with spliceai2_sources.live_sources(monkeypatch) as sources:
        monkeypatch.setattr(spliceai2_scores, 'PINNED_BUILD_ID', 'not-a-build-id')
        with pytest.raises(SystemExit, match=r'PINNED_BUILD_ID in themis/reference_data/spliceai2_scores\.py'):
            _start_live_server(sources)


def test_a_bucket_without_the_manifest_of_the_pinned_table_fails_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'live')
    with spliceai2_sources.live_sources(monkeypatch) as sources:
        (sources.root / spliceai2_scores.prefix(spliceai2_scores.pinned_build_id()) / 'manifest.json').unlink()
        with pytest.raises(SystemExit, match=r'lacks the pinned table of precomputed SpliceAI2 scores.*manifest\.json'):
            _start_live_server(sources)


def test_a_malformed_manifest_of_the_pinned_table_fails_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'live')
    with spliceai2_sources.live_sources(monkeypatch) as sources:
        (sources.root / spliceai2_scores.prefix(spliceai2_scores.pinned_build_id()) / 'manifest.json').write_text(
            '{"release": "2.0"}', 'utf-8'
        )
        with pytest.raises(
            SystemExit, match=r'lacks the pinned table of precomputed SpliceAI2 scores.*lacks the fields'
        ):
            _start_live_server(sources)


def test_a_manifest_of_another_build_under_the_pinned_prefix_fails_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'live')
    with spliceai2_sources.live_sources(monkeypatch) as sources:
        manifest = sources.root / spliceai2_scores.prefix(spliceai2_scores.pinned_build_id()) / 'manifest.json'
        manifest.write_bytes(manifest.read_bytes().replace(b'2026-01-02', b'2026-02-03'))
        with pytest.raises(SystemExit, match='the manifest there is of the build'):
            _start_live_server(sources)


def test_a_release_whose_genome_does_not_name_its_chromosomes_fails_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'live')
    with (
        spliceai2_sources.live_sources(monkeypatch) as sources,
        reference_release.temporary() as undescribed,
        pytest.raises(SystemExit, match='names no sequence as chr1, chr2'),
    ):
        _start_live_server(dataclasses.replace(sources, open_release=lambda: undescribed))


def test_the_live_selector_computes_through_the_model_service_at_its_url_one_call_at_a_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The model service is a server on loopback here, reached over the channel the live backend makes itself."""
    monkeypatch.setenv('THEMIS_SPLICE_BACKEND', 'live')
    monkeypatch.setattr(spliceai2, 'TURN_WAIT_S', 0.05)
    loopback = grpc.LocalConnectionType.LOCAL_TCP

    async def run(
        sources: spliceai2_sources.LiveSources,
    ) -> tuple[splice_pb2.PredictSpliceAi2Response, grpc.aio.AioRpcError, int]:
        let_out = asyncio.Event()
        inside = asyncio.Event()
        asked: list[spliceai2_model_pb2.ScoreVariantRequest] = []

        async def handler(
            request: spliceai2_model_pb2.ScoreVariantRequest, context: grpc.aio.ServicerContext
        ) -> spliceai2_model_pb2.ScoreVariantResponse:
            asked.append(request)
            inside.set()
            await let_out.wait()
            return fake_spliceai2_model.answer(*request.strands)

        model_server = grpc.aio.server()
        spliceai2_model_pb2_grpc.add_SpliceAi2ModelServicer_to_server(
            fake_spliceai2_model.ScriptedServicer(handler), model_server
        )
        port = model_server.add_secure_port('127.0.0.1:0', grpc.local_server_credentials(loopback))
        await model_server.start()
        monkeypatch.setenv('THEMIS_SPLICEAI2_MODEL_URL', f'http://127.0.0.1:{port}')
        try:
            async with _serving(open_resources=sources.open_resources, open_release=sources.open_release) as stub:
                first = asyncio.ensure_future(
                    stub.PredictSpliceAi2(splice_pb2.PredictSpliceAi2Request(variant='1-600-G-A'))
                )
                await inside.wait()
                with pytest.raises(grpc.aio.AioRpcError) as caught:
                    await stub.PredictSpliceAi2(splice_pb2.PredictSpliceAi2Request(variant='1-2000-A-C'))
                reached_the_model = len(asked)
                let_out.set()
                return await first, caught.value, reached_the_model
        finally:
            await model_server.stop(None)

    with spliceai2_sources.live_sources(monkeypatch) as sources:
        monkeypatch.setattr(
            spliceai2_model.id_token, 'channel_credentials', lambda _: grpc.local_channel_credentials(loopback)
        )
        answer, failure, reached_the_model = asyncio.run(run(sources))

    assert [strand.strand for strand in answer.computed.strands] == [1]
    assert failure.code() is grpc.StatusCode.UNAVAILABLE
    assert 'did not come within 0.05 s' in (failure.details() or '')
    assert reached_the_model == 1
