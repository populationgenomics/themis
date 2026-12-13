"""The rules on the SpliceAI2 model service's messages, as protovalidate reads them in Python.

The evidence service states the variant and the strands, and the model service fails a request that
breaks a rule with INVALID_ARGUMENT. The model service answers with no message that breaks a rule of
the response.
"""

from __future__ import annotations

import protovalidate
import pytest

from themis.rpc import spliceai2_model_pb2

_SHA256 = 'a1' * 32


def _request(
    *,
    chromosome: str = 'chr7',
    position: int = 1_000_000,
    reference_allele: str = 'A',
    alternate_allele: str = 'G',
    strands: tuple[int, ...] = (1,),
) -> spliceai2_model_pb2.ScoreVariantRequest:
    return spliceai2_model_pb2.ScoreVariantRequest(
        chromosome=chromosome,
        position=position,
        reference_allele=reference_allele,
        alternate_allele=alternate_allele,
        strands=strands,
    )


def _site(
    *, delta_score: float = 0.25, distance: int = -2, reference_score: float = 0.5, alternate_score: float = 0.75
) -> spliceai2_model_pb2.Site:
    return spliceai2_model_pb2.Site(
        delta_score=delta_score, distance=distance, reference_score=reference_score, alternate_score=alternate_score
    )


_SITE = _site()
_THREE_SITES = (_site(delta_score=0.25), _site(delta_score=0.125), _site(delta_score=0.0))


def _response(
    *,
    donor_gain: tuple[spliceai2_model_pb2.Site, ...] = _THREE_SITES,
    strand: int = -1,
    model_version: str = '2.0',
    checkpoint_sha256: tuple[str, ...] = (_SHA256,),
    reference_fasta_uri: str = 'gs://bucket/genome.fa',
) -> spliceai2_model_pb2.ScoreVariantResponse:
    scores = spliceai2_model_pb2.StrandScores(
        strand=strand,
        donor_gain=donor_gain,
        donor_loss=_THREE_SITES,
        acceptor_gain=_THREE_SITES,
        acceptor_loss=_THREE_SITES,
    )
    return spliceai2_model_pb2.ScoreVariantResponse(
        strands=[scores],
        model_version=model_version,
        checkpoint_sha256=checkpoint_sha256,
        reference_fasta_uri=reference_fasta_uri,
    )


def _violated_rules(
    message: spliceai2_model_pb2.ScoreVariantRequest | spliceai2_model_pb2.ScoreVariantResponse,
) -> list[str]:
    return [violation.proto.rule_id for violation in protovalidate.collect_violations(message)]


@pytest.mark.parametrize('chromosome', ['chr1', 'chr9', 'chr10', 'chr22', 'chrX', 'chrY', 'chrM'])
def test_a_primary_chromosome_under_its_chr_name_breaks_no_rule(chromosome: str) -> None:
    assert _violated_rules(_request(chromosome=chromosome)) == []


@pytest.mark.parametrize(
    'chromosome', ['', '7', 'X', 'chr0', 'chr23', 'chr07', 'chrMT', 'CHR7', 'chrx', 'chr7 ', 'chr1_KI270706v1_random']
)
def test_any_other_chromosome_name_is_rejected(chromosome: str) -> None:
    assert _violated_rules(_request(chromosome=chromosome)) == ['string.pattern']


@pytest.mark.parametrize('position', [0, -5])
def test_a_position_before_the_first_base_is_rejected(position: int) -> None:
    assert _violated_rules(_request(position=position)) == ['int64.gte']


def test_the_first_base_of_a_chromosome_breaks_no_rule() -> None:
    assert _violated_rules(_request(position=1)) == []


@pytest.mark.parametrize(
    ('reference_allele', 'alternate_allele'),
    [('A', 'G'), ('A', 'ACCT'), ('ACCT', 'A'), ('ACCT', 'GG'), ('A' * 10_000, 'A')],
    ids=['substitution', 'insertion', 'deletion', 'shortening-substitution', 'deletion-at-the-length-bound'],
)
def test_alleles_of_the_four_bases_break_no_rule(reference_allele: str, alternate_allele: str) -> None:
    request = _request(reference_allele=reference_allele, alternate_allele=alternate_allele)
    assert _violated_rules(request) == []


@pytest.mark.parametrize('allele', ['', 'N', 'a', 'A-', '.', '*', '<DEL>'])
def test_a_reference_allele_that_is_not_a_run_of_the_four_bases_is_rejected(allele: str) -> None:
    assert _violated_rules(_request(reference_allele=allele)) == ['string.pattern']


@pytest.mark.parametrize('allele', ['', 'N', 'a', 'A-', '.', '*', '<DEL>'])
def test_an_alternate_allele_that_is_not_a_run_of_the_four_bases_is_rejected(allele: str) -> None:
    assert _violated_rules(_request(alternate_allele=allele)) == ['string.pattern']


def test_a_reference_allele_over_the_length_bound_is_rejected() -> None:
    assert _violated_rules(_request(reference_allele='A' * 10_001)) == ['string.max_len']


def test_an_alternate_allele_over_the_length_bound_is_rejected() -> None:
    assert _violated_rules(_request(alternate_allele='A' * 10_001)) == ['string.max_len']


@pytest.mark.parametrize(
    ('strands', 'rule'),
    [
        ((), 'repeated.min_items'),
        ((1, 1), 'repeated.unique'),
        ((0,), 'int32.in'),
        ((2,), 'int32.in'),
    ],
    ids=['none', 'one-strand-twice', 'zero', 'two'],
)
def test_strands_other_than_plus_and_minus_once_each_are_rejected(strands: tuple[int, ...], rule: str) -> None:
    assert _violated_rules(_request(strands=strands)) == [rule]


@pytest.mark.parametrize('strands', [(1,), (-1,), (1, -1), (-1, 1)])
def test_one_or_both_strands_break_no_rule(strands: tuple[int, ...]) -> None:
    assert _violated_rules(_request(strands=strands)) == []


def test_a_response_of_one_strand_with_three_sites_of_each_effect_breaks_no_rule() -> None:
    assert _violated_rules(_response()) == []


@pytest.mark.parametrize(
    ('response', 'rule'),
    [
        (_response(donor_gain=()), 'repeated.min_items'),
        (_response(donor_gain=(_SITE, _SITE)), 'repeated.min_items'),
        (_response(donor_gain=(_SITE, _SITE, _SITE, _SITE)), 'repeated.max_items'),
        (_response(strand=0), 'int32.in'),
        (_response(donor_gain=(_SITE, _SITE, _site(distance=32_768))), 'int32.gte_lte'),
        (_response(donor_gain=(_SITE, _SITE, _site(distance=-32_769))), 'int32.gte_lte'),
        (_response(donor_gain=(_SITE, _SITE, _site(reference_score=1.5))), 'float.gte_lte'),
        (_response(donor_gain=(_SITE, _SITE, _site(alternate_score=-0.5))), 'float.gte_lte'),
        (_response(donor_gain=(_SITE, _SITE, _site(delta_score=float('nan')))), 'float.gte_lte'),
        (_response(model_version=''), 'string.min_len'),
        (_response(checkpoint_sha256=()), 'repeated.min_items'),
        (_response(checkpoint_sha256=('A1' * 32,)), 'string.pattern'),
        (_response(reference_fasta_uri=''), 'string.min_len'),
    ],
    ids=[
        'no-site-of-an-effect',
        'two-sites-of-an-effect',
        'four-sites-of-an-effect',
        'no-strand',
        'a-distance-above-the-scored-positions',
        'a-distance-below-the-scored-positions',
        'a-reference-score-above-one',
        'an-alternate-score-below-zero',
        'a-delta-score-that-is-no-number',
        'no-model-version',
        'no-checkpoint',
        'an-upper-case-digest',
        'no-reference-file',
    ],
)
def test_a_response_that_breaks_a_rule_is_rejected(
    response: spliceai2_model_pb2.ScoreVariantResponse, rule: str
) -> None:
    assert _violated_rules(response) == [rule]


def test_the_outermost_scored_positions_break_no_rule() -> None:
    assert _violated_rules(_response(donor_gain=(_site(distance=-32_768), _SITE, _SITE))) == []
    assert _violated_rules(_response(donor_gain=(_site(distance=32_767), _SITE, _SITE))) == []
