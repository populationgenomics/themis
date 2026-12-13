"""The fixture backend as the service serves it, and the seeds its parser refuses."""

from __future__ import annotations

import json

import grpc
import grpc.aio
import pytest

from themis.common import authored_status
from themis.rpc import spliceai2_model_pb2
from themis.services.spliceai2_model import fixture
from themis.services.spliceai2_model.tests import harness

_SHA256 = 'a1' * 32
_UNMOVED = {'deltaScore': 0, 'distance': 0, 'referenceScore': 0, 'alternateScore': 0}
_NONE = [_UNMOVED, _UNMOVED, _UNMOVED]


def _strand(strand: int, *, donor_gain_distance: int) -> dict[str, object]:
    """One strand's scores in their JSON form: a donor gain of 0.25 at the distance, and no other moved site."""
    gain = {'deltaScore': 0.25, 'distance': donor_gain_distance, 'referenceScore': 0.5, 'alternateScore': 0.75}
    return {
        'strand': strand,
        'donorGain': [gain, _UNMOVED, _UNMOVED],
        'donorLoss': _NONE,
        'acceptorGain': _NONE,
        'acceptorLoss': _NONE,
    }


def _response(strands: list[dict[str, object]]) -> dict[str, object]:
    return {
        'response': {
            'strands': strands,
            'modelVersion': '2.0',
            'checkpointSha256': [_SHA256],
            'referenceFastaUri': 'gs://example-resources/genome.fa',
        }
    }


def _seeded(monkeypatch: pytest.MonkeyPatch, variants: dict[str, object]) -> fixture.FixtureBackend:
    monkeypatch.setenv(fixture.FIXTURE_VAR, json.dumps({'score_variant': variants}))
    return fixture.backend_from_env()


def test_a_seeded_variant_is_answered_with_its_seeded_scores(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = _seeded(monkeypatch, {'chr7-1000000-A-G': _response([_strand(1, donor_gain_distance=-2)])})
    answer = harness.score(backend, harness.request(1_000_000, 'A', 'G', strands=[1]))
    assert answer.strands[0].donor_gain[0] == harness.site(
        delta_score=0.25, distance=-2, reference_score=0.5, alternate_score=0.75
    )
    assert (answer.model_version, list(answer.checkpoint_sha256), answer.reference_fasta_uri) == (
        '2.0',
        [_SHA256],
        'gs://example-resources/genome.fa',
    )


@pytest.mark.parametrize(('asked', 'distances'), [([1], [-2]), ([-1], [7]), ([1, -1], [-2, 7]), ([-1, 1], [7, -2])])
def test_a_call_is_answered_with_the_strands_it_names_in_its_order(
    monkeypatch: pytest.MonkeyPatch, asked: list[int], distances: list[int]
) -> None:
    seeded = _response([_strand(1, donor_gain_distance=-2), _strand(-1, donor_gain_distance=7)])
    backend = _seeded(monkeypatch, {'chr7-1000000-A-G': seeded})
    answer = harness.score(backend, harness.request(1_000_000, 'A', 'G', strands=asked))
    assert [(scores.strand, scores.donor_gain[0].distance) for scores in answer.strands] == list(
        zip(asked, distances, strict=True)
    )


@pytest.mark.parametrize(
    ('fault', 'code'),
    [
        ('reference_allele_mismatch', grpc.StatusCode.FAILED_PRECONDITION),
        ('window_off_chromosome', grpc.StatusCode.NOT_FOUND),
    ],
)
def test_a_seeded_fault_ends_the_call_as_the_contract_states_it(
    monkeypatch: pytest.MonkeyPatch, fault: str, code: grpc.StatusCode
) -> None:
    backend = _seeded(monkeypatch, {'chr7-1000000-A-G': {'fault': fault}})
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        harness.score(backend, harness.request(1_000_000, 'A', 'G'))
    assert raised.value.code() is code
    assert authored_status.authored(raised.value)


@pytest.mark.parametrize(
    ('asked', 'lacking'),
    [
        pytest.param(harness.request(1_000_001, 'A', 'G'), 'no answer for chr7-1000001-A-G', id='another-position'),
        pytest.param(harness.request(1_000_000, 'A', 'T'), 'no answer for chr7-1000000-A-T', id='another-allele'),
        pytest.param(
            harness.request(1_000_000, 'A', 'G', strands=[1, -1]),
            'no answer for chr7-1000000-A-G on strand -1',
            id='another-strand',
        ),
    ],
)
def test_a_call_the_seed_holds_no_answer_for_is_internal_and_says_what_is_lacking(
    monkeypatch: pytest.MonkeyPatch, asked: spliceai2_model_pb2.ScoreVariantRequest, lacking: str
) -> None:
    backend = _seeded(monkeypatch, {'chr7-1000000-A-G': _response([_strand(1, donor_gain_distance=-2)])})
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        harness.score(backend, asked)
    assert raised.value.code() is grpc.StatusCode.INTERNAL
    assert not authored_status.authored(raised.value)
    assert lacking in (raised.value.details() or '')


def test_a_section_of_no_variant_is_a_backend_that_holds_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = _seeded(monkeypatch, {})
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        harness.score(backend, harness.request(1_000_000, 'A', 'G'))
    assert raised.value.code() is grpc.StatusCode.INTERNAL


def test_the_fixture_backend_requires_its_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(fixture.FIXTURE_VAR, raising=False)
    with pytest.raises(SystemExit, match=fixture.FIXTURE_VAR):
        fixture.backend_from_env()


def _out_of_range() -> dict[str, object]:
    strand = _strand(1, donor_gain_distance=-2)
    over_one = {'deltaScore': 0.25, 'distance': -2, 'referenceScore': 0.5, 'alternateScore': 1.5}
    strand['donorGain'] = [over_one, _UNMOVED, _UNMOVED]
    return _response([strand])


def _without_an_effect() -> dict[str, object]:
    strand = _strand(1, donor_gain_distance=-2)
    del strand['acceptorLoss']
    return _response([strand])


def _with_two_sites_of_an_effect() -> dict[str, object]:
    strand = _strand(1, donor_gain_distance=-2)
    strand['acceptorLoss'] = [_UNMOVED, _UNMOVED]
    return _response([strand])


@pytest.mark.parametrize(
    ('seed', 'fault'),
    [
        pytest.param('not json', 'is not JSON', id='no-json'),
        pytest.param('[]', 'the seed must be a JSON object', id='no-object'),
        pytest.param('{}', "the seed must have exactly the key\\(s\\) \\['score_variant'\\]", id='no-section'),
        pytest.param('{"score_variant": {}, "other": {}}', 'the seed must have exactly the key', id='another-section'),
        pytest.param('{"score_variant": []}', 'score_variant must be a JSON object', id='section-no-object'),
        pytest.param(
            '{"score_variant": {"chr7-5-A-G": {"fault": "window_off_chromosome"},'
            ' "chr7-5-A-G": {"fault": "window_off_chromosome"}}}',
            "the key 'chr7-5-A-G' is given twice",
            id='a-variant-twice',
        ),
        pytest.param(
            json.dumps({'score_variant': {'chr7-5-A': {'fault': 'x'}}}), 'is not <chromosome>-', id='key-short'
        ),
        pytest.param(
            json.dumps({'score_variant': {'7-5-A-G': {'fault': 'x'}}}), 'no request may name', id='key-chromosome'
        ),
        pytest.param(
            json.dumps({'score_variant': {'chr7-05-A-G': {'fault': 'x'}}}), 'no request may name', id='key-padded'
        ),
        pytest.param(
            json.dumps({'score_variant': {'chr7-5-A-N': {'fault': 'x'}}}), 'no request may name', id='key-allele'
        ),
        pytest.param(
            json.dumps({'score_variant': {'chr7-5-A-G': {'fault': 'unscorable'}}}),
            'fault must be one of',
            id='unknown-fault',
        ),
        pytest.param(
            json.dumps({'score_variant': {'chr7-5-A-G': {}}}), "must have the key 'response' or", id='neither'
        ),
        pytest.param(
            json.dumps({'score_variant': {'chr7-5-A-G': {'response': {'strand': 1}}}}),
            'is no ScoreVariantResponse',
            id='another-message',
        ),
        pytest.param(
            json.dumps({'score_variant': {'chr7-5-A-G': _response([])}}),
            'breaks a rule of its message',
            id='no-strand',
        ),
        pytest.param(
            json.dumps({'score_variant': {'chr7-5-A-G': _out_of_range()}}),
            'breaks a rule of its message',
            id='score-over-one',
        ),
        pytest.param(
            json.dumps({'score_variant': {'chr7-5-A-G': _without_an_effect()}}),
            'breaks a rule of its message',
            id='an-effect-missing',
        ),
        pytest.param(
            json.dumps({'score_variant': {'chr7-5-A-G': _with_two_sites_of_an_effect()}}),
            'breaks a rule of its message',
            id='two-sites-of-an-effect',
        ),
        pytest.param(
            json.dumps(
                {
                    'score_variant': {
                        'chr7-5-A-G': _response([_strand(1, donor_gain_distance=-2), _strand(1, donor_gain_distance=7)])
                    }
                }
            ),
            'holds a strand twice',
            id='a-strand-twice',
        ),
    ],
)
def test_a_seed_of_another_shape_is_refused_at_startup(monkeypatch: pytest.MonkeyPatch, seed: str, fault: str) -> None:
    monkeypatch.setenv(fixture.FIXTURE_VAR, seed)
    with pytest.raises(SystemExit, match=fault) as refusal:
        fixture.backend_from_env()
    assert fixture.FIXTURE_VAR in str(refusal.value)
