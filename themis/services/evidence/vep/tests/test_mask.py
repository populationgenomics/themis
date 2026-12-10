"""`Vep.Annotate` under a session's ClinVar mask, over an in-process grpc.aio server.

The servicer decides from where the answer's own payload places the input, so the fixture backend's
seeded answer is enough to drive it: coordinates here are invented. One test runs VEP's recorded
payload through the live backend instead, to hold a masked answer to everything ClinVar's that a real
payload carries.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import re

import grpc
import grpc.aio
import httpx2
import pytest
from google.protobuf import json_format

from themis.rpc import auth_pb2, vep_pb2, vep_pb2_grpc
from themis.services.evidence.tests import authz
from themis.services.evidence.vep import backend as vep_backend
from themis.services.evidence.vep import servicer as servicer_mod
from themis.testing import auth as auth_fixture

_VARIANT = 'NM_000001.1:c.10A>G'

_COLOCATED = [
    {'id': 'rs1234567', 'start': 5200, 'end': 5200, 'clin_sig': ['pathogenic'], 'var_synonyms': {'ClinVar': ['VCV1']}},
    {'id': 'COSV0000001', 'start': 5200, 'end': 5200, 'somatic': 1},
]


def _answer(
    *, start: int, end: int, colocated: bool, chromosome: str = '2', assembly: str = 'GRCh38'
) -> vep_pb2.AnnotateResponse:
    """A VEP answer that places its input at `start` and `end`, with the block of colocated variants or without it."""
    payload: dict[str, object] = {
        'input': _VARIANT,
        'assembly_name': assembly,
        'seq_region_name': chromosome,
        'start': start,
        'end': end,
        'most_severe_consequence': 'missense_variant',
        'transcript_consequences': [{'transcript_id': 'ENST00000000001.1', 'revel': 0.9}],
    }
    if colocated:
        payload['colocated_variants'] = _COLOCATED
    return json_format.ParseDict(
        {
            'most_severe_consequence': 'CONSEQUENCE_MISSENSE',
            'transcripts': [
                {'transcript_id': 'ENST00000000001.1', 'scores': [{'predictor': 'REVEL', 'score': 0.9}]},
            ],
            'raw': payload,
            'provenance': [{'source': 'Ensembl VEP REST', 'dataset_versions': ['VEP 116', 'GRCh38']}],
        },
        vep_pb2.AnnotateResponse(),
    )


def _annotate(
    seeded: vep_pb2.AnnotateResponse,
    *,
    session: auth_pb2.SessionContext,
    caller: auth_fixture.Metadata = authz.AGENT,
) -> vep_pb2.AnnotateResponse:
    """`Annotate` as `caller`, over a fixture backend seeded with `seeded`, the agent's session being `session`."""
    backend = vep_backend.FixtureBackend({_VARIANT: seeded})

    def register(server: grpc.aio.Server) -> None:
        vep_pb2_grpc.add_VepServicer_to_server(servicer_mod.Servicer(backend), server)

    async def run() -> vep_pb2.AnnotateResponse:
        async with authz.gated(register, session=session, caller=caller) as channel:
            return await vep_pb2_grpc.VepStub(channel).Annotate(vep_pb2.AnnotateRequest(variant=_VARIANT))

    return asyncio.run(run())


@pytest.mark.parametrize(
    ('start', 'end', 'entry'),
    [
        pytest.param(5200, 5200, ('chr2', 5200, 5200), id='a-substitution-at-the-base'),
        pytest.param(5308, 5310, ('chr2', 5310, 5312), id='a-deletion-that-shares-one-base'),
        # VEP writes an insertion with its start one base after its end.
        pytest.param(5313, 5312, ('chr2', 5312, 5312), id='an-insertion-after-the-masked-base'),
        pytest.param(5313, 5312, ('chr2', 5313, 5313), id='an-insertion-before-the-masked-base'),
    ],
)
def test_annotate_removes_the_colocated_variants_at_a_masked_position(
    start: int, end: int, entry: authz.MaskEntry
) -> None:
    """The block goes whole, and the routing consequence, the scores and the rest of the payload stay."""
    answered = _annotate(
        _answer(start=start, end=end, colocated=True), session=authz.masked_session(small_variants=[entry])
    )

    assert answered == _answer(start=start, end=end, colocated=False)


@pytest.mark.parametrize(
    ('seeded', 'session'),
    [
        pytest.param(_answer(start=5200, end=5200, colocated=True), auth_fixture.SESSION, id='the-empty-mask'),
        pytest.param(
            _answer(start=5201, end=5201, colocated=True),
            authz.masked_session(small_variants=[('chr2', 5200, 5200)]),
            id='the-next-base',
        ),
        pytest.param(
            _answer(start=5314, end=5313, colocated=True),
            authz.masked_session(small_variants=[('chr2', 5312, 5312)]),
            id='an-insertion-one-base-past-the-entry',
        ),
        pytest.param(
            _answer(start=5200, end=5200, colocated=True, chromosome='3'),
            authz.masked_session(small_variants=[('chr2', 5200, 5200)]),
            id='another-chromosome',
        ),
        pytest.param(
            _answer(start=5200, end=5200, colocated=True),
            authz.masked_session(structural_variants=[('chr2', 5000, 5999)]),
            id='inside-a-structural-variant-entry',
        ),
        pytest.param(
            _answer(start=5200, end=5200, colocated=True, assembly='GRCh37'),
            auth_fixture.SESSION,
            id='a-payload-placed-on-another-assembly-under-the-empty-mask',
        ),
        pytest.param(
            _answer(start=5200, end=5200, colocated=True, assembly='GRCh37'),
            authz.masked_session(structural_variants=[('chr2', 5000, 5999)]),
            id='a-payload-placed-on-another-assembly-under-a-mask-without-a-small-variant-entry',
        ),
    ],
)
def test_annotate_answers_an_input_the_mask_misses_as_the_backend_did(
    seeded: vep_pb2.AnnotateResponse, session: auth_pb2.SessionContext
) -> None:
    expected = vep_pb2.AnnotateResponse()
    expected.CopyFrom(seeded)

    assert _annotate(seeded, session=session) == expected


_UNPLACED = {'most_severe_consequence': 'missense_variant', 'colocated_variants': _COLOCATED}
_UNPLACED_WITHOUT_THE_BLOCK = {'most_severe_consequence': 'missense_variant'}


@pytest.mark.parametrize(
    ('seeded', 'expected'),
    [
        pytest.param(
            _answer(start=5200, end=5200, colocated=True, assembly='GRCh37'),
            _answer(start=5200, end=5200, colocated=False, assembly='GRCh37'),
            id='a-payload-placed-on-another-assembly',
        ),
        pytest.param(
            vep_pb2.AnnotateResponse(raw=_UNPLACED),
            vep_pb2.AnnotateResponse(raw=_UNPLACED_WITHOUT_THE_BLOCK),
            id='a-payload-that-states-no-position',
        ),
        pytest.param(
            vep_pb2.AnnotateResponse(raw={**_UNPLACED, 'assembly_name': 'GRCh38', 'seq_region_name': '2'}),
            vep_pb2.AnnotateResponse(
                raw={**_UNPLACED_WITHOUT_THE_BLOCK, 'assembly_name': 'GRCh38', 'seq_region_name': '2'}
            ),
            id='a-payload-that-states-a-chromosome-and-no-start-or-end',
        ),
    ],
)
def test_annotate_removes_the_colocated_variants_from_a_payload_it_cannot_place_under_a_small_variant_entry(
    seeded: vep_pb2.AnnotateResponse, expected: vep_pb2.AnnotateResponse
) -> None:
    """An input that cannot be held against the entries may lie at one, so it is answered as if it did.

    The entry is on another chromosome than anything in the payload: what removes the block is not an overlap.
    """
    answered = _annotate(seeded, session=authz.masked_session(small_variants=[('chr9', 1, 1)]))

    assert answered == expected


def test_a_masked_answer_leaves_the_backend_s_own_answer_whole() -> None:
    """The fixture backend hands out its seeded message, which a later call under no mask reads again."""
    seeded = _answer(start=5200, end=5200, colocated=True)

    _annotate(seeded, session=authz.masked_session(small_variants=[('chr2', 5200, 5200)]))

    assert seeded == _answer(start=5200, end=5200, colocated=True)


def test_annotate_answers_a_call_without_a_session_unmasked() -> None:
    """The developer identity acts for no Analysis, so no session's mask applies to its call."""
    seeded = _answer(start=5200, end=5200, colocated=True)
    masked = authz.masked_session(small_variants=[('chr2', 5200, 5200)])

    assert _annotate(seeded, session=masked, caller=authz.CLU) == seeded


def test_annotate_applies_the_mask_to_a_session_whoever_presents_it() -> None:
    """A session's evidence is the same on every path: the developer identity naming a session reads it masked."""
    masked = authz.masked_session(small_variants=[('chr2', 5200, 5200)])

    answered = _annotate(
        _answer(start=5200, end=5200, colocated=True), session=masked, caller=auth_fixture.CLU_WITH_SESSION
    )

    assert answered == _answer(start=5200, end=5200, colocated=False)


def test_annotate_refuses_a_session_that_states_no_mask() -> None:
    """A context without the attribute comes from an auth service that predates it, and is not the empty mask."""
    with pytest.raises(grpc.aio.AioRpcError) as caught:
        _annotate(_answer(start=5200, end=5200, colocated=True), session=authz.session_stating_no_mask())

    assert caught.value.code() is grpc.StatusCode.INTERNAL
    assert 'states no ClinVar mask' in (caught.value.details() or '')


def test_annotate_refuses_a_session_whose_mask_breaks_the_auth_contract() -> None:
    """A chromosome without the prefix is a name the auth service never states, so the entry is not compared."""
    broken = authz.masked_session(small_variants=[('2', 5200, 5200)])

    with pytest.raises(grpc.aio.AioRpcError) as caught:
        _annotate(_answer(start=5200, end=5200, colocated=True), session=broken)

    assert caught.value.code() is grpc.StatusCode.INTERNAL
    assert 'the auth service may not state' in (caught.value.details() or '')


# What VEP answered for an input at chromosome 17, base 31232881, as recorded.
_RECORDED_VEP = json.loads(
    (pathlib.Path(__file__).resolve().parents[2] / 'upstreams' / 'tests' / 'fixtures' / 'vep.json').read_bytes()
)
_RECORDED_VARIANT = 'NM_001042492.3:c.3496G>C'


def _recorded_vep(request: httpx2.Request) -> httpx2.Response:
    if request.url.path == '/info/software':
        return httpx2.Response(200, json={'release': 116})
    return httpx2.Response(200, json=_RECORDED_VEP)


def _annotate_recorded(session: auth_pb2.SessionContext) -> vep_pb2.AnnotateResponse:
    """`Annotate` over the live backend, VEP answering as recorded, the agent's session being `session`."""

    async def run() -> vep_pb2.AnnotateResponse:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(_recorded_vep)) as http_client:
            backend = vep_backend.LiveBackend(http_client)

            def register(server: grpc.aio.Server) -> None:
                vep_pb2_grpc.add_VepServicer_to_server(servicer_mod.Servicer(backend), server)

            async with authz.gated(register, session=session) as channel:
                return await vep_pb2_grpc.VepStub(channel).Annotate(vep_pb2.AnnotateRequest(variant=_RECORDED_VARIANT))

    return asyncio.run(run())


def _clinvar_strings(answer: vep_pb2.AnnotateResponse) -> set[str]:
    """Every string of an unmasked answer that is ClinVar's: its accessions and its significance per allele.

    The bare significance terms are left out: a predictor's class in the same payload uses the same words.
    """
    strings: set[str] = set()
    for colocated in json_format.MessageToDict(answer.raw)['colocated_variants']:
        strings |= set(colocated.get('var_synonyms', {}).get('ClinVar', []))
        if 'clin_sig_allele' in colocated:
            strings.add(colocated['clin_sig_allele'])
    return strings


def _occurring(strings: set[str], answer: vep_pb2.AnnotateResponse) -> set[str]:
    """Those of `strings` that the answer's JSON form holds, typed or raw, as a whole run of letters and digits."""
    serialized = json_format.MessageToJson(answer)
    return {
        string for string in strings if re.search(rf'(?<![0-9A-Za-z]){re.escape(string)}(?![0-9A-Za-z])', serialized)
    }


def test_a_masked_answer_from_the_recorded_payload_repeats_nothing_of_clinvar() -> None:
    """Whatever key of the payload holds it: no ClinVar string of the unmasked answer is left, typed or raw."""
    unmasked = _annotate_recorded(auth_fixture.SESSION)
    masked = _annotate_recorded(authz.masked_session(small_variants=[('chr17', 31232881, 31232881)]))

    strings = _clinvar_strings(unmasked)
    # Accessions of both kinds: an unmasked answer that held none would pass vacuously.
    assert {'VCV001731988', 'RCV000806418'} <= strings
    assert _occurring(strings, unmasked) == strings
    assert _occurring(strings, masked) == set()
