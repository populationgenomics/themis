"""`Variant.Normalize` under a session's ClinVar mask, over an in-process grpc.aio server.

The servicer decides from the answer's own GRCh38 id, so the fixture backend's seeded answer is enough
to drive it: coordinates and accessions here are invented. One test runs the upstreams' recorded
payloads through the live backend instead, to hold a masked answer to everything ClinVar's that a real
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

from themis.rpc import auth_pb2, variant_pb2, variant_pb2_grpc
from themis.services.evidence.tests import authz
from themis.services.evidence.variant import backend as variant_backend
from themis.services.evidence.variant import servicer as servicer_mod
from themis.testing import auth as auth_fixture
from themis.testing import reference_release

_VARIANT = 'NM_000001.1:c.10A>G'

# The answer for an allele ClinVar has not recorded: what a masked answer has to read as.
_UNRECORDED: dict[str, object] = {
    'caid': 'CA0000001',
    'gnomad_v4_id': '2-5200-A-G',
    'gnomad_v2_id': '2-4200-A-G',
    'gene_symbol': 'GENE1',
    'raw': {
        'allele_registry': {
            '@id': 'http://reg.genome.network/allele/CA0000001',
            'externalRecords': {'dbSNP': [{'rs': 1234567}], 'gnomAD_4': [{'id': '2-5200-A-G'}]},
        },
        'variant_validator': {'flag': 'gene_variant'},
        'vep': {'most_severe_consequence': 'missense_variant', 'start': 5200, 'end': 5200},
    },
}

# The same answer for an allele ClinVar has recorded.
_RECORDED: dict[str, object] = {
    'caid': 'CA0000001',
    'gnomad_v4_id': '2-5200-A-G',
    'gnomad_v2_id': '2-4200-A-G',
    'gene_symbol': 'GENE1',
    'clinvar_variations': [{'variation_id': 11, 'vcv': 'VCV000000011', 'rcv': ['RCV000000021']}],
    'clinvar_alleles': [{'allele_id': 31, 'preferred_name': 'NM_000001.1(GENE1):c.10A>G'}],
    'raw': {
        'allele_registry': {
            '@id': 'http://reg.genome.network/allele/CA0000001',
            'communityStandardTitle': ['NM_000001.1(GENE1):c.10A>G'],
            'externalRecords': {
                'dbSNP': [{'rs': 1234567}],
                'gnomAD_4': [{'id': '2-5200-A-G'}],
                'ClinVarVariations': [{'variationId': 11, 'RCV': ['RCV000000021']}],
                'ClinVarAlleles': [{'alleleId': 31, 'preferredName': 'NM_000001.1(GENE1):c.10A>G'}],
            },
        },
        'variant_validator': {'flag': 'gene_variant'},
        'vep': {
            'most_severe_consequence': 'missense_variant',
            'start': 5200,
            'end': 5200,
            'colocated_variants': [{'id': 'rs1234567', 'clin_sig': ['pathogenic']}],
        },
    },
}


def _answer(seed: dict[str, object], *, gnomad_v4_id: str = '2-5200-A-G') -> variant_pb2.NormalizeResponse:
    answer = json_format.ParseDict(seed, variant_pb2.NormalizeResponse())
    answer.gnomad_v4_id = gnomad_v4_id
    return answer


def _normalize(
    seeded: variant_pb2.NormalizeResponse,
    *,
    session: auth_pb2.SessionContext,
    caller: auth_fixture.Metadata = authz.AGENT,
) -> variant_pb2.NormalizeResponse:
    """`Normalize` as `caller`, over a fixture backend seeded with `seeded`, the agent's session being `session`."""
    backend = variant_backend.FixtureBackend({_VARIANT: seeded}, {})

    def register(server: grpc.aio.Server) -> None:
        variant_pb2_grpc.add_VariantServicer_to_server(servicer_mod.Servicer(backend), server)

    async def run() -> variant_pb2.NormalizeResponse:
        async with authz.gated(register, session=session, caller=caller) as channel:
            return await variant_pb2_grpc.VariantStub(channel).Normalize(
                variant_pb2.NormalizeRequest(variant=_VARIANT, genome_build='GRCh38')
            )

    return asyncio.run(run())


@pytest.mark.parametrize(
    ('gnomad_v4_id', 'session'),
    [
        pytest.param(
            '2-5200-A-G', authz.masked_session(small_variants=[('chr2', 5200, 5200)]), id='a-substitution-at-the-base'
        ),
        pytest.param(
            '2-5200-A-T', authz.masked_session(small_variants=[('chr2', 5200, 5200)]), id='another-change-of-the-base'
        ),
        pytest.param(
            '2-5307-ATCG-A',
            authz.masked_session(small_variants=[('chr2', 5310, 5312)]),
            id='a-deletion-whose-last-reference-base-is-masked',
        ),
        pytest.param(
            '2-5312-A-ATT',
            authz.masked_session(small_variants=[('chr2', 5312, 5312)]),
            id='an-insertion-at-its-anchor-base',
        ),
        pytest.param(
            'MT-5200-A-G', authz.masked_session(small_variants=[('chrM', 5200, 5200)]), id='the-mitochondrion-as-MT'
        ),
    ],
)
def test_normalize_answers_a_masked_allele_as_one_clinvar_has_not_recorded(
    gnomad_v4_id: str, session: auth_pb2.SessionContext
) -> None:
    """Exactly the ClinVar parts go: the registry's dbSNP entry and every other field stay."""
    answered = _normalize(_answer(_RECORDED, gnomad_v4_id=gnomad_v4_id), session=session)

    assert answered == _answer(_UNRECORDED, gnomad_v4_id=gnomad_v4_id)


@pytest.mark.parametrize(
    ('gnomad_v4_id', 'session'),
    [
        pytest.param('2-5200-A-G', auth_fixture.SESSION, id='the-empty-mask'),
        pytest.param('2-5201-A-G', authz.masked_session(small_variants=[('chr2', 5200, 5200)]), id='the-next-base'),
        pytest.param(
            '2-5306-ATCG-A',
            authz.masked_session(small_variants=[('chr2', 5310, 5312)]),
            id='a-deletion-that-ends-one-base-before-the-entry',
        ),
        pytest.param(
            '3-5200-A-G', authz.masked_session(small_variants=[('chr2', 5200, 5200)]), id='another-chromosome'
        ),
        pytest.param(
            '2-5200-A-G',
            authz.masked_session(structural_variants=[('chr2', 5000, 5999)]),
            id='inside-a-structural-variant-entry',
        ),
        pytest.param('', auth_fixture.SESSION, id='no-grch38-id-under-the-empty-mask'),
        pytest.param(
            '',
            authz.masked_session(structural_variants=[('chr2', 5000, 5999)]),
            id='no-grch38-id-under-a-mask-without-a-small-variant-entry',
        ),
    ],
)
def test_normalize_answers_an_allele_the_mask_misses_as_the_backend_did(
    gnomad_v4_id: str, session: auth_pb2.SessionContext
) -> None:
    seeded = _answer(_RECORDED, gnomad_v4_id=gnomad_v4_id)

    assert _normalize(seeded, session=session) == seeded


def test_a_masked_answer_leaves_the_backend_s_own_answer_whole() -> None:
    """The fixture backend hands out its seeded message, which a later call under no mask reads again."""
    seeded = _answer(_RECORDED, gnomad_v4_id='2-5200-A-G')

    _normalize(seeded, session=authz.masked_session(small_variants=[('chr2', 5200, 5200)]))

    assert seeded == _answer(_RECORDED, gnomad_v4_id='2-5200-A-G')


def test_normalize_answers_a_call_without_a_session_unmasked() -> None:
    """The developer identity acts for no Analysis, so no session's mask applies to its call."""
    seeded = _answer(_RECORDED)
    masked = authz.masked_session(small_variants=[('chr2', 5200, 5200)])

    assert _normalize(seeded, session=masked, caller=authz.CLU) == seeded


def test_normalize_refuses_a_session_that_states_no_mask() -> None:
    """A context without the attribute comes from an auth service that predates it, and is not the empty mask."""
    with pytest.raises(grpc.aio.AioRpcError) as caught:
        _normalize(_answer(_RECORDED), session=authz.session_stating_no_mask())

    assert caught.value.code() is grpc.StatusCode.INTERNAL
    assert 'states no ClinVar mask' in (caught.value.details() or '')


@pytest.mark.parametrize('gnomad_v4_id', ['', '2:5200:A:G', '2-5200'], ids=['absent', 'colon-separated', 'cut-short'])
def test_normalize_clears_clinvar_from_an_answer_it_cannot_place_under_a_small_variant_entry(
    gnomad_v4_id: str,
) -> None:
    """An allele that cannot be held against the entries may lie at one, so it is answered as if it did.

    The entry is on another chromosome than anything in the answer: what clears it is not an overlap.
    """
    masked = authz.masked_session(small_variants=[('chr9', 1, 1)])

    answered = _normalize(_answer(_RECORDED, gnomad_v4_id=gnomad_v4_id), session=masked)

    assert answered == _answer(_UNRECORDED, gnomad_v4_id=gnomad_v4_id)


def test_normalize_fails_where_a_payload_it_has_to_clear_is_not_an_object() -> None:
    """A registry payload of another shape could hold ClinVar's parts anywhere, so it is not answered."""
    seeded = _answer(_RECORDED)
    seeded.raw['allele_registry'] = 'a payload that is no object'

    with pytest.raises(grpc.aio.AioRpcError) as caught:
        _normalize(seeded, session=authz.masked_session(small_variants=[('chr2', 5200, 5200)]))

    # An uncharacterised fault of the service, and no finding about the variant.
    assert caught.value.code() is grpc.StatusCode.UNKNOWN


_FIXTURES = pathlib.Path(__file__).resolve().parents[2] / 'upstreams' / 'tests' / 'fixtures'
# What the three upstreams answered, as recorded: the registry's and VariantValidator's for one allele
# (chromosome 17, base 7675088), VEP's for another.
_RECORDED_REGISTRY = json.loads((_FIXTURES / 'allele_registry.json').read_bytes())
_RECORDED_VALIDATOR = json.loads((_FIXTURES / 'variant_validator.json').read_bytes())
_RECORDED_VEP = json.loads((_FIXTURES / 'vep.json').read_bytes())
_RECORDED_VARIANT = 'NM_000546.6:c.524G>A'


def _recorded_upstreams(request: httpx2.Request) -> httpx2.Response:
    if request.url.host == 'reg.clinicalgenome.org':
        return httpx2.Response(200, json=_RECORDED_REGISTRY)
    if request.url.host == 'rest.variantvalidator.org':
        return httpx2.Response(200, json=_RECORDED_VALIDATOR)
    if request.url.path == '/info/software':
        return httpx2.Response(200, json={'release': 116})
    return httpx2.Response(200, json=_RECORDED_VEP)


def _normalize_recorded(session: auth_pb2.SessionContext) -> variant_pb2.NormalizeResponse:
    """`Normalize` over the live backend, its upstreams answering as recorded, the agent's session being `session`."""

    async def run() -> variant_pb2.NormalizeResponse:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(_recorded_upstreams)) as http_client:
            with reference_release.temporary() as release:
                backend = variant_backend.LiveBackend(http_client, reference_release.checked(release))

                def register(server: grpc.aio.Server) -> None:
                    variant_pb2_grpc.add_VariantServicer_to_server(servicer_mod.Servicer(backend), server)

                async with authz.gated(register, session=session) as channel:
                    return await variant_pb2_grpc.VariantStub(channel).Normalize(
                        variant_pb2.NormalizeRequest(variant=_RECORDED_VARIANT, genome_build='GRCh38')
                    )

    return asyncio.run(run())


def _clinvar_strings(answer: variant_pb2.NormalizeResponse) -> set[str]:
    """Every string of an unmasked answer that is ClinVar's: ids, accessions, names and titles."""
    raw = json_format.MessageToDict(answer.raw)
    strings: set[str] = set(raw['allele_registry']['communityStandardTitle'])
    for variation in answer.clinvar_variations:
        strings |= {str(variation.variation_id), variation.vcv, *variation.rcv}
    for allele in answer.clinvar_alleles:
        strings |= {str(allele.allele_id), allele.preferred_name}
    for colocated in raw['vep']['colocated_variants']:
        strings |= set(colocated.get('var_synonyms', {}).get('ClinVar', []))
    return strings


def _occurring(strings: set[str], answer: variant_pb2.NormalizeResponse) -> set[str]:
    """Those of `strings` that the answer's JSON form holds, typed or raw, as a whole run of letters and digits."""
    serialized = json_format.MessageToJson(answer)
    return {
        string for string in strings if re.search(rf'(?<![0-9A-Za-z]){re.escape(string)}(?![0-9A-Za-z])', serialized)
    }


def test_a_masked_answer_from_the_recorded_payloads_repeats_nothing_of_clinvar() -> None:
    """Whatever key of a payload holds it: no ClinVar string of the unmasked answer is left, typed or raw."""
    unmasked = _normalize_recorded(auth_fixture.SESSION)
    masked = _normalize_recorded(authz.masked_session(small_variants=[('chr17', 7675088, 7675088)]))

    strings = _clinvar_strings(unmasked)
    # Ids, accessions of both kinds, a name: an unmasked answer that held none would pass vacuously.
    assert {'12374', '27413', 'VCV000012374', 'RCV000013173', 'NM_000546.6(TP53):c.524G>A (p.Arg175His)'} <= strings
    assert _occurring(strings, unmasked) == strings
    assert _occurring(strings, masked) == set()
