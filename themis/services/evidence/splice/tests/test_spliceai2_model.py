"""The gRPC adapter of the SpliceAI2 model service, against a scripted servicer on an in-process server.

The adapter turns the model service's statuses into the faults its port states, so each test ends a call the
way the service, or what lies between the two services, can end one. Every score is made up.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator

import grpc
import grpc.aio
import pytest

from themis.common import authored_status
from themis.rpc import spliceai2_model_pb2, spliceai2_model_pb2_grpc
from themis.services.evidence.splice import spliceai2_model
from themis.services.evidence.splice.tests import fake_spliceai2_model
from themis.testing import in_process_grpc

_SITE = spliceai2_model_pb2.Site(delta_score=0.25, distance=7, reference_score=0.5, alternate_score=0.75)
_SITES = (_SITE, _SITE, _SITE)
_REQUEST = spliceai2_model_pb2.ScoreVariantRequest(
    chromosome='chr1', position=600, reference_allele='G', alternate_allele='A', strands=[1, -1]
)

type Handler = fake_spliceai2_model.Handler


def _scores(strand: int) -> spliceai2_model_pb2.StrandScores:
    return spliceai2_model_pb2.StrandScores(
        strand=strand, donor_gain=_SITES, donor_loss=_SITES, acceptor_gain=_SITES, acceptor_loss=_SITES
    )


def _answer(*strands: spliceai2_model_pb2.StrandScores) -> spliceai2_model_pb2.ScoreVariantResponse:
    return spliceai2_model_pb2.ScoreVariantResponse(
        strands=strands,
        model_version='2.0',
        checkpoint_sha256=['1' * 64, '2' * 64],
        reference_fasta_uri='gs://invented-bucket/reference/genome.fa',
    )


@contextlib.asynccontextmanager
async def _model(handler: Handler) -> AsyncIterator[spliceai2_model.SpliceAi2Model]:
    def register(server: grpc.aio.Server) -> None:
        spliceai2_model_pb2_grpc.add_SpliceAi2ModelServicer_to_server(
            fake_spliceai2_model.ScriptedServicer(handler), server
        )

    async with in_process_grpc.serving(register) as channel:
        yield spliceai2_model.GrpcSpliceAi2Model(spliceai2_model_pb2_grpc.SpliceAi2ModelStub(channel))


def _scored(handler: Handler, *, timeout_s: float = 30.0) -> spliceai2_model_pb2.ScoreVariantResponse:
    async def run() -> spliceai2_model_pb2.ScoreVariantResponse:
        async with _model(handler) as model:
            return await model.score_variant(_REQUEST, timeout_s=timeout_s)

    return asyncio.run(run())


def _ending(code: grpc.StatusCode, details: str, *, authored: bool) -> Handler:
    async def handler(
        request: spliceai2_model_pb2.ScoreVariantRequest, context: grpc.aio.ServicerContext
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        if authored:
            await authored_status.abort(context, code, details)
        await context.abort(code, details)
        raise AssertionError('abort returned')

    return handler


def test_the_services_answer_is_passed_on_with_the_request_it_was_given() -> None:
    received: list[spliceai2_model_pb2.ScoreVariantRequest] = []

    async def handler(
        request: spliceai2_model_pb2.ScoreVariantRequest, context: grpc.aio.ServicerContext
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        received.append(request)
        return _answer(_scores(1), _scores(-1))

    answer = _scored(handler)

    assert received == [_REQUEST]
    assert answer == _answer(_scores(1), _scores(-1))


def test_the_services_own_failed_precondition_is_a_reference_allele_its_reference_does_not_hold() -> None:
    handler = _ending(grpc.StatusCode.FAILED_PRECONDITION, 'the reference holds N at chr1:600', authored=True)

    with pytest.raises(spliceai2_model.ReferenceMismatchError, match='the reference holds N at chr1:600'):
        _scored(handler)


def test_the_services_own_not_found_is_a_variant_the_model_has_no_score_for() -> None:
    handler = _ending(grpc.StatusCode.NOT_FOUND, 'the window starts before the chromosome', authored=True)

    with pytest.raises(spliceai2_model.NoScoreError, match='the window starts before the chromosome'):
        _scored(handler)


@pytest.mark.parametrize('code', [grpc.StatusCode.FAILED_PRECONDITION, grpc.StatusCode.NOT_FOUND])
def test_a_code_without_the_services_mark_says_nothing_about_the_variant(code: grpc.StatusCode) -> None:
    """What lies between the two services can end a call under the same code, and that is a fault, not a finding."""
    with pytest.raises(RuntimeError, match=f'failed ScoreVariant with {code.name}') as caught:
        _scored(_ending(code, 'no route to 10.0.0.7', authored=False))

    # Unmarked text is not this service's to pass on: an unhandled error's text reaches the caller.
    assert '10.0.0.7' not in str(caught.value)


def test_an_unavailable_service_is_unavailable() -> None:
    with pytest.raises(spliceai2_model.ModelUnavailableError, match='could not be reached'):
        _scored(_ending(grpc.StatusCode.UNAVAILABLE, 'no instance', authored=False))


def test_a_call_the_service_does_not_finish_in_its_time_is_unavailable() -> None:
    async def never_answers(
        request: spliceai2_model_pb2.ScoreVariantRequest, context: grpc.aio.ServicerContext
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        await asyncio.Event().wait()
        raise AssertionError('an event nothing sets was set')

    with pytest.raises(spliceai2_model.ModelUnavailableError, match=r'did not answer within 0\.05 s'):
        _scored(never_answers, timeout_s=0.05)


def test_a_request_the_service_rejects_is_a_fault_of_ours() -> None:
    handler = _ending(grpc.StatusCode.INVALID_ARGUMENT, 'strands: must hold 1 or -1', authored=True)

    with pytest.raises(RuntimeError, match='failed ScoreVariant with INVALID_ARGUMENT'):
        _scored(handler)


@pytest.mark.parametrize('donor_gain', [(), (_SITE, _SITE), (_SITE, _SITE, _SITE, _SITE)], ids=['none', 'two', 'four'])
def test_an_answer_with_other_than_three_sites_of_an_effect_is_refused(
    donor_gain: tuple[spliceai2_model_pb2.Site, ...],
) -> None:
    async def handler(
        request: spliceai2_model_pb2.ScoreVariantRequest, context: grpc.aio.ServicerContext
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        misshapen = spliceai2_model_pb2.StrandScores(
            strand=1, donor_gain=donor_gain, donor_loss=_SITES, acceptor_gain=_SITES, acceptor_loss=_SITES
        )
        return _answer(misshapen, _scores(-1))

    with pytest.raises(RuntimeError, match='answered what its contract rules out'):
        _scored(handler)


def test_an_answer_that_states_no_release_of_the_model_is_refused() -> None:
    async def handler(
        request: spliceai2_model_pb2.ScoreVariantRequest, context: grpc.aio.ServicerContext
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        answer = _answer(_scores(1), _scores(-1))
        answer.ClearField('model_version')
        return answer

    with pytest.raises(RuntimeError, match='answered what its contract rules out'):
        _scored(handler)


def test_an_answer_for_other_strands_than_were_asked_is_refused() -> None:
    async def handler(
        request: spliceai2_model_pb2.ScoreVariantRequest, context: grpc.aio.ServicerContext
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        return _answer(_scores(-1), _scores(1))

    with pytest.raises(RuntimeError, match=r'answered for the strands \[-1, 1\] where \[1, -1\] were asked'):
        _scored(handler)


def test_a_call_waits_for_its_turn_no_longer_than_the_time_the_call_has() -> None:
    async def run() -> int:
        let_out = asyncio.Event()
        model = fake_spliceai2_model.FakeModel(release=let_out)
        one_at_a_time = spliceai2_model.OneAtATime(model, turn_wait_s=20.0)
        first = asyncio.ensure_future(one_at_a_time.score_variant(_REQUEST, timeout_s=30.0))
        await model.entered.wait()
        with pytest.raises(spliceai2_model.ModelUnavailableError, match=r'did not come within 0\.05 s'):
            await one_at_a_time.score_variant(_REQUEST, timeout_s=0.05)
        let_out.set()
        await first
        return len(model.requests)

    assert asyncio.run(run()) == 1


def test_the_live_model_requires_its_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('THEMIS_SPLICEAI2_MODEL_URL', raising=False)

    async def run() -> None:
        async with contextlib.AsyncExitStack() as stack:
            spliceai2_model.model_from_env(stack)

    with pytest.raises(SystemExit, match='THEMIS_SPLICEAI2_MODEL_URL is required'):
        asyncio.run(run())
