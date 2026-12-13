"""The splice interface's in-memory backend, and the seed document it is built from.

The seed is a JSON object of three sections, one for each rpc: `predict_deltas` and
`predict_spliceai2`, keyed by the request's variant, and `predict_skip_outcome`, keyed by
`outcome_key`. Each entry is the rpc's response in its JSON form. A SpliceAI2 answer has to state its
`spliceai2_release`, as the contract has every answer state one, and each effect's sites as the contract lists
them. A provenance entry of a SpliceAI2 answer that the seed gives no `retrieved_at` is answered with the time of
the call, as the contract states one for every entry.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import override

from themis.rpc import splice_pb2
from themis.services.evidence import fixtures, provenance
from themis.services.evidence.splice import backend as splice_backend

_DELTAS_SECTION = 'predict_deltas'
_SPLICEAI2_SECTION = 'predict_spliceai2'
_OUTCOME_SECTION = 'predict_skip_outcome'
SECTIONS = frozenset({_DELTAS_SECTION, _SPLICEAI2_SECTION, _OUTCOME_SECTION})
# How many sites of an effect an answer lists at most, and a computed answer always.
_SITES = 3


def _misplaced_sites(answer: splice_pb2.PredictSpliceAi2Response) -> str | None:
    """What breaks the contract's rules for an effect's list of sites in `answer`, or None where nothing does."""
    precomputed = answer.WhichOneof('answer') == 'precomputed'
    strands: Sequence[splice_pb2.PrecomputedStrand | splice_pb2.ComputedStrand] = (
        answer.precomputed.strands if precomputed else answer.computed.strands
    )
    for strand in strands:
        effects = {
            'donor_gain': strand.donor_gain,
            'donor_loss': strand.donor_loss,
            'acceptor_gain': strand.acceptor_gain,
            'acceptor_loss': strand.acceptor_loss,
        }
        for effect, sites in effects.items():
            deltas = [site.delta_score for site in sites]
            where = f'{effect} on the strand {strand.strand:+d}'
            if precomputed and len(deltas) > _SITES:
                return f'{where} lists {len(deltas)} sites, more than {_SITES}'
            if precomputed and any(delta < answer.precomputed.score_cutoff for delta in deltas):
                return f'{where} lists a site below the cutoff {answer.precomputed.score_cutoff}'
            if not precomputed and len(deltas) != _SITES:
                return f'{where} lists {len(deltas)} sites, and a computed answer lists {_SITES}'
            if deltas != sorted(deltas, reverse=True):
                return f'{where} does not list its sites strongest first'
    return None


def outcome_key(request: splice_pb2.PredictSkipOutcomeRequest) -> str:
    """The fixture key for one outcome query: the affected exon is named either way."""
    base = f'{request.transcript}:{request.genome_build}'
    match request.WhichOneof('affected'):
        case 'exon':
            return f'{base}:exon:{request.exon}'
        case _:
            return f'{base}:c:{request.cds_position}'


class FixtureBackend(splice_backend.SpliceBackend):
    """In-memory backend answering from the seeded per-rpc tables."""

    def __init__(
        self,
        predict_deltas: Mapping[str, splice_pb2.PredictDeltasResponse],
        predict_spliceai2: Mapping[str, splice_pb2.PredictSpliceAi2Response],
        predict_skip_outcome: Mapping[str, splice_pb2.PredictSkipOutcomeResponse],
    ) -> None:
        """Hold the three tables.

        Raises:
            ValueError: A SpliceAI2 answer names neither of its two sources, states no release, or lists an
                effect's sites as the contract rules out.
        """
        sourceless = sorted(key for key, answer in predict_spliceai2.items() if answer.WhichOneof('answer') is None)
        if sourceless:
            raise ValueError(
                f'the SpliceAI2 answers seeded for {sourceless} are neither `precomputed` nor `computed`; '
                'an answer is one of the two'
            )
        without_release = sorted(key for key, answer in predict_spliceai2.items() if not answer.spliceai2_release)
        if without_release:
            raise ValueError(
                f'the SpliceAI2 answers seeded for {without_release} state no `spliceai2_release`; '
                'every answer states the release of its scores or of its model'
            )
        for key, answer in sorted(predict_spliceai2.items()):
            misplaced = _misplaced_sites(answer)
            if misplaced is not None:
                raise ValueError(f'the SpliceAI2 answer seeded for {key}: {misplaced}')
        self._predict_deltas = predict_deltas
        self._predict_spliceai2 = predict_spliceai2
        self._predict_skip_outcome = predict_skip_outcome

    @override
    async def predict_deltas(self, request: splice_pb2.PredictDeltasRequest) -> splice_pb2.PredictDeltasResponse:
        return fixtures.lookup(self._predict_deltas, request.variant, kind='splice')

    @override
    async def predict_spliceai2(
        self, request: splice_pb2.PredictSpliceAi2Request
    ) -> splice_pb2.PredictSpliceAi2Response:
        """The seeded answer, each of its provenance entries with a time: the seeded one, else that of this call."""
        answer = splice_pb2.PredictSpliceAi2Response()
        answer.CopyFrom(fixtures.lookup(self._predict_spliceai2, request.variant, kind='SpliceAI2'))
        read_at = provenance.timestamp(provenance.utcnow())
        for source in answer.provenance:
            if not source.HasField('retrieved_at'):
                source.retrieved_at.CopyFrom(read_at)
        return answer

    @override
    async def predict_skip_outcome(
        self, request: splice_pb2.PredictSkipOutcomeRequest
    ) -> splice_pb2.PredictSkipOutcomeResponse:
        return fixtures.lookup(self._predict_skip_outcome, outcome_key(request), kind='splice_outcome')


def backend_from_json(raw: str | None, *, var_name: str) -> FixtureBackend:
    """Build the offline backend from its fixture var, or `SystemExit`."""
    seeds = fixtures.sections_from_json(raw, var_name=var_name, sections=SECTIONS)
    predict_deltas = fixtures.table(seeds, _DELTAS_SECTION, splice_pb2.PredictDeltasResponse, var_name=var_name)
    predict_spliceai2 = fixtures.table(
        seeds, _SPLICEAI2_SECTION, splice_pb2.PredictSpliceAi2Response, var_name=var_name
    )
    predict_skip_outcome = fixtures.table(
        seeds, _OUTCOME_SECTION, splice_pb2.PredictSkipOutcomeResponse, var_name=var_name
    )
    try:
        return FixtureBackend(predict_deltas, predict_spliceai2, predict_skip_outcome)
    except ValueError as e:
        raise SystemExit(f'{var_name} section {_SPLICEAI2_SECTION!r}: {e}') from e
