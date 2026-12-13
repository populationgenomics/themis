"""The backend for offline runs, which answers from a table, and the parser of its seed.

`THEMIS_SPLICEAI2_MODEL_FIXTURE` is required: one JSON object whose `score_variant` section maps a
variant, written `<chromosome>-<position>-<reference allele>-<alternate allele>`, to what a call for it
ends in. That is an answer, as a `ScoreVariantResponse` in its JSON form, or one of the two faults the
contract gives a variant. A section of `{}` is a backend that holds no answer::

    {"score_variant": {
      "chr7-1000000-A-G": {"response": {
        "strands": [
          {"strand": 1,
           "donorGain": {"deltaScore": 0.25, "distance": -2, "referenceScore": 0.5, "alternateScore": 0.75},
           "donorLoss": {"deltaScore": 0, "distance": 0, "referenceScore": 0, "alternateScore": 0},
           "acceptorGain": {"deltaScore": 0, "distance": 0, "referenceScore": 0, "alternateScore": 0},
           "acceptorLoss": {"deltaScore": 0, "distance": 0, "referenceScore": 0, "alternateScore": 0}}],
        "modelVersion": "2.0",
        "checkpointSha256": ["a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1"],
        "referenceFastaUri": "gs://example-resources/genome.fa"}},
      "chr7-1000001-C-T": {"fault": "reference_allele_mismatch"},
      "chr1-5-A-G": {"fault": "window_off_chromosome"}}}

A seeded answer holds the strands it was seeded with, and a call is answered with those it names, in its
order. A call for a variant the seed lacks, or for a strand its answer lacks, is `backend.NoAnswerHeldError`:
the fixture runs no model, so it has nothing to say about them.

The parser refuses a seed of another shape, a key given twice in one object, a key no request can name, an
answer that breaks a rule of its message, and an answer that holds a strand twice.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from typing import override

import protovalidate
from google.protobuf import json_format

from themis.rpc import spliceai2_model_pb2
from themis.services.spliceai2_model import backend

FIXTURE_VAR = 'THEMIS_SPLICEAI2_MODEL_FIXTURE'

_SECTION = 'score_variant'
_RESPONSE, _FAULT = 'response', 'fault'
_FAULTS: Mapping[str, type[Exception]] = {
    'reference_allele_mismatch': backend.ReferenceAlleleMismatchError,
    'window_off_chromosome': backend.WindowOffChromosomeError,
}
_KEY_PARTS = 4

type _Outcome = spliceai2_model_pb2.ScoreVariantResponse | type[Exception]


class _SeedError(ValueError):
    """The seed is not of the fixture's shape; the message says where and how."""


def variant_key(request: spliceai2_model_pb2.ScoreVariantRequest) -> str:
    """The seed's key for a request's variant."""
    return f'{request.chromosome}-{request.position}-{request.reference_allele}-{request.alternate_allele}'


class FixtureBackend(backend.SpliceAi2ModelBackend):
    """Answers from the seeded table, and runs no model."""

    def __init__(self, outcomes: Mapping[str, _Outcome]) -> None:
        self._outcomes = dict(outcomes)

    @override
    async def score_variant(
        self, request: spliceai2_model_pb2.ScoreVariantRequest
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        key = variant_key(request)
        outcome = self._outcomes.get(key)
        if outcome is None:
            raise backend.NoAnswerHeldError(f'the fixture is seeded with no answer for {key}')
        if not isinstance(outcome, spliceai2_model_pb2.ScoreVariantResponse):
            raise outcome(f'the fixture is seeded with this fault for {key}')
        seeded = {scores.strand: scores for scores in outcome.strands}
        unseeded = [strand for strand in request.strands if strand not in seeded]
        if unseeded:
            raise backend.NoAnswerHeldError(f'the fixture is seeded with no answer for {key} on strand {unseeded[0]}')
        answer = spliceai2_model_pb2.ScoreVariantResponse()
        answer.CopyFrom(outcome)
        del answer.strands[:]
        answer.strands.extend(seeded[strand] for strand in request.strands)
        return answer


def backend_from_env() -> FixtureBackend:
    """The fixture backend seeded from `THEMIS_SPLICEAI2_MODEL_FIXTURE`, or `SystemExit`."""
    raw = os.environ.get(FIXTURE_VAR)
    if raw is None:
        raise SystemExit(
            f'{FIXTURE_VAR} is required for the fixture backend: a JSON object with the section {_SECTION!r}, '
            'a map of variant to what a call for it ends in, or {} there for a backend that holds no answer'
        )
    try:
        seed = json.loads(raw, object_pairs_hook=_unique_keys)
        return FixtureBackend(_outcomes(seed))
    except _SeedError as e:
        raise SystemExit(f'{FIXTURE_VAR}: {e}') from e
    # ValueError covers JSONDecodeError and an integer past the int-string conversion limit.
    except (ValueError, RecursionError) as e:
        raise SystemExit(f'{FIXTURE_VAR} is not JSON this parser can decode: {e}') from e


def _unique_keys(pairs: Sequence[tuple[str, object]]) -> dict[str, object]:
    seen: set[str] = set()
    for key, _ in pairs:
        if key in seen:
            raise _SeedError(f'the key {key!r} is given twice in one object')
        seen.add(key)
    return dict(pairs)


def _object(value: object, what: str, keys: frozenset[str] | None = None) -> dict[str, object]:
    if not isinstance(value, dict):
        raise _SeedError(f'{what} must be a JSON object')
    if keys is not None and value.keys() != keys:
        raise _SeedError(f'{what} must have exactly the key(s) {sorted(keys)}, and has {sorted(value)}')
    return value


def _outcomes(seed: object) -> dict[str, _Outcome]:
    section = _object(_object(seed, 'the seed', frozenset({_SECTION}))[_SECTION], _SECTION)
    return {_variant(key): _outcome(entry, f'{_SECTION}.{key}') for key, entry in section.items()}


def _variant(key: str) -> str:
    """A seed's key, held to the form `variant_key` gives the variant of a request that breaks no rule."""
    parts = key.split('-')
    if len(parts) != _KEY_PARTS or not parts[1].isascii() or not parts[1].isdecimal():
        raise _SeedError(f'the key {key!r} is not <chromosome>-<position>-<reference allele>-<alternate allele>')
    request = spliceai2_model_pb2.ScoreVariantRequest(
        chromosome=parts[0], position=int(parts[1]), reference_allele=parts[2], alternate_allele=parts[3], strands=[1]
    )
    if variant_key(request) != key or protovalidate.collect_violations(request):
        raise _SeedError(f'the key {key!r} names a variant that no request may name')
    return key


def _outcome(entry: object, where: str) -> _Outcome:
    held = _object(entry, where)
    if held.keys() == {_FAULT}:
        fault = held[_FAULT]
        if not isinstance(fault, str) or fault not in _FAULTS:
            raise _SeedError(f'{where}.{_FAULT} must be one of {sorted(_FAULTS)}')
        return _FAULTS[fault]
    if held.keys() != {_RESPONSE}:
        raise _SeedError(f'{where} must have the key {_RESPONSE!r} or the key {_FAULT!r}, and has {sorted(held)}')
    try:
        response = json_format.ParseDict(
            _object(held[_RESPONSE], f'{where}.{_RESPONSE}'), spliceai2_model_pb2.ScoreVariantResponse()
        )
    except json_format.ParseError as e:
        raise _SeedError(f'{where}.{_RESPONSE} is no ScoreVariantResponse: {e}') from e
    try:
        protovalidate.validate(response)
    except protovalidate.ValidationError as e:
        raise _SeedError(f'{where}.{_RESPONSE} breaks a rule of its message: {e}') from e
    strands = [scores.strand for scores in response.strands]
    if len(set(strands)) != len(strands):
        raise _SeedError(f'{where}.{_RESPONSE} holds a strand twice')
    return response
