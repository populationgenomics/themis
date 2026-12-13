"""Behaviour tests for the splice servicer over an in-process grpc.aio server."""

from __future__ import annotations

import asyncio
import contextlib
import datetime
from collections.abc import AsyncIterator, Mapping

import grpc
import grpc.aio
import pytest
from google.protobuf import timestamp_pb2

from themis.evidence.models import evidence_pb2
from themis.rpc import splice_pb2, splice_pb2_grpc
from themis.services.evidence.splice import backend as splice_backend
from themis.services.evidence.splice import fixture
from themis.services.evidence.splice import servicer as servicer_mod
from themis.services.evidence.tests import authz
from themis.testing import auth as auth_fixture

# A position, a gene and scores made up for these tests.
_VARIANT = '1-1000000-A-G'
_GENE = splice_pb2.SpliceAi2Gene(symbol='GENE1', hgnc_id='HGNC:1', ensembl_gene_id='ENSG00000000001')
# The three sites of a computed effect that a test asserts nothing about.
_FLAT = (
    splice_pb2.SpliceAi2Site(delta_score=0.0, distance=-30000, reference_score=0.0, alternate_score=0.0),
    splice_pb2.SpliceAi2Site(delta_score=0.0, distance=-29999, reference_score=0.0, alternate_score=0.0),
    splice_pb2.SpliceAi2Site(delta_score=0.0, distance=-29998, reference_score=0.0, alternate_score=0.0),
)


def _backend(
    predict_deltas: Mapping[str, splice_pb2.PredictDeltasResponse] | None = None,
    predict_spliceai2: Mapping[str, splice_pb2.PredictSpliceAi2Response] | None = None,
    predict_skip_outcome: Mapping[str, splice_pb2.PredictSkipOutcomeResponse] | None = None,
) -> fixture.FixtureBackend:
    return fixture.FixtureBackend(
        {} if predict_deltas is None else predict_deltas,
        {} if predict_spliceai2 is None else predict_spliceai2,
        {} if predict_skip_outcome is None else predict_skip_outcome,
    )


@contextlib.asynccontextmanager
async def _serving(
    backend: splice_backend.SpliceBackend, *, caller: auth_fixture.Metadata = authz.AGENT
) -> AsyncIterator[splice_pb2_grpc.SpliceAsyncStub]:
    def register(server: grpc.aio.Server) -> None:
        splice_pb2_grpc.add_SpliceServicer_to_server(servicer_mod.Servicer(backend), server)

    async with authz.gated(register, caller=caller) as channel:
        yield splice_pb2_grpc.SpliceStub(channel)


def _predict_spliceai2(
    seeded: splice_pb2.PredictSpliceAi2Response, *, caller: auth_fixture.Metadata = authz.AGENT
) -> splice_pb2.PredictSpliceAi2Response:
    async def run() -> splice_pb2.PredictSpliceAi2Response:
        async with _serving(_backend(predict_spliceai2={_VARIANT: seeded}), caller=caller) as stub:
            return await stub.PredictSpliceAi2(splice_pb2.PredictSpliceAi2Request(variant=_VARIANT))

    return asyncio.run(run())


def _computed(
    strands: list[splice_pb2.ComputedStrand], *, spliceai2_release: str = '2.0'
) -> splice_pb2.PredictSpliceAi2Response:
    return splice_pb2.PredictSpliceAi2Response(
        computed=splice_pb2.ComputedScores(strands=strands), spliceai2_release=spliceai2_release
    )


def test_splice_outcome_is_keyed_by_transcript_build_and_affected_exon() -> None:
    tables = _backend(
        predict_skip_outcome={
            'NM_001042492.3:GRCh38:exon:26': splice_pb2.PredictSkipOutcomeResponse(
                affected_exon=26,
                skips=[
                    splice_pb2.PredictedSkip(
                        skipped_exons=[26],
                        frame_shift=2,
                        product=splice_pb2.SPLICE_PRODUCT_PREMATURE_STOP,
                        nmd_predicted=True,
                    )
                ],
            )
        }
    )

    async def run() -> splice_pb2.PredictSkipOutcomeResponse:
        async with _serving(tables) as stub:
            return await stub.PredictSkipOutcome(
                splice_pb2.PredictSkipOutcomeRequest(transcript='NM_001042492.3', genome_build='GRCh38', exon=26),
            )

    resp = asyncio.run(run())
    assert resp.affected_exon == 26
    assert resp.skips[0].nmd_predicted


@pytest.mark.parametrize(
    ('request_kwargs', 'detail'),
    [
        # Neither selector set: proto3 would read the unset `exon` as 0 — a silently wrong answer.
        ({}, 'affected exon'),
        ({'exon': 0}, '1-based exon number'),
        ({'exon': -3}, '1-based exon number'),
    ],
)
def test_splice_outcome_requires_a_real_affected_exon(request_kwargs: dict[str, int], detail: str) -> None:
    async def run() -> splice_pb2.PredictSkipOutcomeResponse:
        async with _serving(_backend()) as stub:
            return await stub.PredictSkipOutcome(
                splice_pb2.PredictSkipOutcomeRequest(
                    transcript='NM_001042492.3', genome_build='GRCh38', **request_kwargs
                ),
            )

    with pytest.raises(grpc.aio.AioRpcError) as caught:
        asyncio.run(run())
    assert caught.value.code() == grpc.StatusCode.INVALID_ARGUMENT
    assert detail in (caught.value.details() or '')


def test_splice_is_keyed_by_genomic_locus() -> None:
    tables = _backend(predict_deltas={'17-43093464-A-G': splice_pb2.PredictDeltasResponse(spliceai_loss=0.83)})

    async def run() -> splice_pb2.PredictDeltasResponse:
        async with _serving(tables) as stub:
            return await stub.PredictDeltas(splice_pb2.PredictDeltasRequest(variant='17-43093464-A-G'))

    resp = asyncio.run(run())
    assert resp.HasField('spliceai_loss')
    assert resp.spliceai_loss == 0.83


def _precomputed(strand: splice_pb2.PrecomputedStrand) -> splice_pb2.PredictSpliceAi2Response:
    return splice_pb2.PredictSpliceAi2Response(
        precomputed=splice_pb2.PrecomputedScores(score_cutoff=0.05, strands=[strand]), spliceai2_release='2.0'
    )


def test_a_precomputed_answer_lists_an_effect_s_sites_and_none_for_an_effect_below_the_cutoff() -> None:
    donor_loss = [
        splice_pb2.SpliceAi2Site(delta_score=0.42, distance=-2, reference_score=0.91, alternate_score=0.49),
        splice_pb2.SpliceAi2Site(delta_score=0.06, distance=75, reference_score=0.3, alternate_score=0.24),
    ]
    seeded = _precomputed(splice_pb2.PrecomputedStrand(strand=-1, genes=[_GENE], donor_loss=donor_loss))

    answer = _predict_spliceai2(seeded)

    assert answer.WhichOneof('answer') == 'precomputed'
    assert answer.precomputed.score_cutoff == 0.05
    [strand] = answer.precomputed.strands
    assert list(strand.donor_loss) == donor_loss
    assert (list(strand.donor_gain), list(strand.acceptor_gain), list(strand.acceptor_loss)) == ([], [], [])


def test_a_computed_answer_states_a_score_under_the_precomputed_cutoff_as_a_number() -> None:
    faint = [
        splice_pb2.SpliceAi2Site(delta_score=0.01, distance=118, reference_score=0.0, alternate_score=0.01),
        *_FLAT[:2],
    ]
    seeded = _computed(
        [
            splice_pb2.ComputedStrand(
                strand=1, donor_gain=faint, donor_loss=_FLAT, acceptor_gain=_FLAT, acceptor_loss=_FLAT
            ),
            splice_pb2.ComputedStrand(
                strand=-1, donor_gain=_FLAT, donor_loss=_FLAT, acceptor_gain=_FLAT, acceptor_loss=_FLAT
            ),
        ]
    )

    answer = _predict_spliceai2(seeded)

    assert answer.WhichOneof('answer') == 'computed'
    assert [strand.strand for strand in answer.computed.strands] == [1, -1]
    assert list(answer.computed.strands[0].donor_gain) == faint


_SITE = splice_pb2.SpliceAi2Site(delta_score=0.42, distance=-2, reference_score=0.91, alternate_score=0.49)
_WEAKER = splice_pb2.SpliceAi2Site(delta_score=0.06, distance=75, reference_score=0.3, alternate_score=0.24)
_BELOW = splice_pb2.SpliceAi2Site(delta_score=0.04, distance=9, reference_score=0.21, alternate_score=0.25)


@pytest.mark.parametrize(
    ('seeded', 'refusal'),
    [
        (
            _precomputed(splice_pb2.PrecomputedStrand(strand=-1, donor_loss=[_SITE, _SITE, _WEAKER, _WEAKER])),
            'donor_loss on the strand -1 lists 4 sites, more than 3',
        ),
        (
            _precomputed(splice_pb2.PrecomputedStrand(strand=1, acceptor_gain=[_SITE, _BELOW])),
            r'acceptor_gain on the strand \+1 lists a site below the cutoff 0\.05',
        ),
        (
            _precomputed(splice_pb2.PrecomputedStrand(strand=1, acceptor_loss=[_WEAKER, _SITE])),
            r'acceptor_loss on the strand \+1 does not list its sites strongest first',
        ),
        (
            splice_pb2.PredictSpliceAi2Response(
                computed=splice_pb2.ComputedScores(
                    strands=[
                        splice_pb2.ComputedStrand(
                            strand=1,
                            donor_gain=[_SITE, _WEAKER],
                            donor_loss=_FLAT,
                            acceptor_gain=_FLAT,
                            acceptor_loss=_FLAT,
                        )
                    ]
                ),
                spliceai2_release='2.0',
            ),
            r'donor_gain on the strand \+1 lists 2 sites, and a computed answer lists 3',
        ),
        (
            splice_pb2.PredictSpliceAi2Response(
                computed=splice_pb2.ComputedScores(
                    strands=[
                        splice_pb2.ComputedStrand(
                            strand=1,
                            donor_gain=[_WEAKER, _SITE, _BELOW],
                            donor_loss=_FLAT,
                            acceptor_gain=_FLAT,
                            acceptor_loss=_FLAT,
                        )
                    ]
                ),
                spliceai2_release='2.0',
            ),
            r'donor_gain on the strand \+1 does not list its sites strongest first',
        ),
    ],
    ids=[
        'four-precomputed-sites',
        'a-precomputed-site-below-the-cutoff',
        'precomputed-sites-out-of-order',
        'two-computed-sites',
        'computed-sites-out-of-order',
    ],
)
def test_a_seeded_spliceai2_answer_that_breaks_a_rule_of_an_effect_s_sites_is_refused_when_the_backend_is_built(
    seeded: splice_pb2.PredictSpliceAi2Response, refusal: str
) -> None:
    with pytest.raises(ValueError, match=f'seeded for 1-1000000-A-G: {refusal}'):
        _backend(predict_spliceai2={'1-1000000-A-G': seeded})


def _strand(strand: int) -> splice_pb2.ComputedStrand:
    return splice_pb2.ComputedStrand(
        strand=strand, genes=[_GENE], donor_gain=_FLAT, donor_loss=_FLAT, acceptor_gain=_FLAT, acceptor_loss=_FLAT
    )


def test_predict_spliceai2_answers_the_web_tier() -> None:
    answer = _predict_spliceai2(_computed([_strand(-1)]), caller=authz.WEB)

    assert [strand.strand for strand in answer.computed.strands] == [-1]


def test_predict_spliceai2_denies_the_sandbox_worker_calling_for_itself() -> None:
    with pytest.raises(grpc.aio.AioRpcError) as caught:
        _predict_spliceai2(_computed([_strand(-1)]), caller=authz.WORKER)

    assert caught.value.code() is grpc.StatusCode.PERMISSION_DENIED


def test_a_seeded_spliceai2_answer_states_the_release_it_was_seeded_with() -> None:
    answer = _predict_spliceai2(_computed([_strand(1)], spliceai2_release='2.1'))

    assert answer.spliceai2_release == '2.1'


def test_a_seeded_spliceai2_answer_without_a_release_is_refused_when_the_backend_is_built() -> None:
    without_release = splice_pb2.PredictSpliceAi2Response(computed=splice_pb2.ComputedScores(strands=[_strand(1)]))

    with pytest.raises(ValueError, match=r"seeded for \['1-1000000-A-G'\] state no `spliceai2_release`"):
        _backend(predict_spliceai2={'1-1000000-A-G': without_release})


def _precomputed_from(source: evidence_pb2.Provenance) -> splice_pb2.PredictSpliceAi2Response:
    return splice_pb2.PredictSpliceAi2Response(
        precomputed=splice_pb2.PrecomputedScores(score_cutoff=0.05), spliceai2_release='2.0', provenance=[source]
    )


def test_a_seeded_spliceai2_source_without_a_time_states_the_time_of_the_call() -> None:
    seeded = _precomputed_from(evidence_pb2.Provenance(source='seeded scores', dataset_versions=['SpliceAI2 2.0']))
    before = datetime.datetime.now(datetime.UTC)

    [source] = _predict_spliceai2(seeded).provenance

    assert source.HasField('retrieved_at')
    assert before <= source.retrieved_at.ToDatetime(datetime.UTC) <= datetime.datetime.now(datetime.UTC)


def test_a_seeded_spliceai2_source_keeps_the_time_it_was_seeded_with() -> None:
    seeded_at = timestamp_pb2.Timestamp(seconds=1_800_000_000)
    seeded = _precomputed_from(
        evidence_pb2.Provenance(source='seeded scores', dataset_versions=['SpliceAI2 2.0'], retrieved_at=seeded_at)
    )

    [source] = _predict_spliceai2(seeded).provenance

    assert source.retrieved_at == seeded_at
