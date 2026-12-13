"""`ScoreVariant` over the live backend, as the service is served, with a model the tests can predict.

The reference is `harness.CHROMOSOME`, a run of C with the letters each test plants. `harness.MotifModel`
scores 0.5 as a donor each G before a T and 0.5 as an acceptor each G after an A, in the direction the
scored strand is read, so each expected effect follows from the planted letters and the variant.
"""

from __future__ import annotations

import asyncio
import contextlib
import pathlib
import threading
from typing import override

import grpc
import grpc.aio
import numpy as np
import pytest

from themis.common import authored_status
from themis.rpc import spliceai2_model_pb2
from themis.services.spliceai2_model import backend as backend_mod
from themis.services.spliceai2_model import live
from themis.services.spliceai2_model.tests import harness


def test_a_base_change_that_writes_a_donor_on_the_plus_strand_is_a_donor_gain_at_the_g(tmp_path: pathlib.Path) -> None:
    # Forward: G at 99,999, then the variant's C>T at 100,000, which makes GT.
    with harness.live_backend(tmp_path, {99_999: 'G'}) as backend:
        answer = harness.score(backend, harness.request(100_000, 'C', 'T', strands=[1]))
    assert answer.strands[0].donor_gain[0] == harness.site(
        delta_score=0.5, distance=-1, reference_score=0, alternate_score=0.5
    )


def test_an_effect_that_no_position_moves_in_is_answered_with_unmoved_sites_at_and_next_to_the_variant(
    tmp_path: pathlib.Path,
) -> None:
    with harness.live_backend(tmp_path, {99_999: 'G'}) as backend:
        scores = harness.score(backend, harness.request(100_000, 'C', 'T', strands=[1])).strands[0]
    assert (list(scores.acceptor_gain), list(scores.acceptor_loss)) == (harness.NO_SITES, harness.NO_SITES)
    # The G at -1 gains its donor, which is a loss below 0, so the unmoved positions nearest the variant are others.
    assert [(site.delta_score, site.distance) for site in scores.donor_loss] == [(0, 0), (0, 1), (0, -2)]


def test_a_base_change_that_writes_a_donor_on_the_minus_strand_is_a_donor_gain_at_the_g(tmp_path: pathlib.Path) -> None:
    # Forward: the variant's G>A at 100,000, then C at 100,001. The minus strand reads the G of 100,001 and then a T.
    with harness.live_backend(tmp_path, {100_000: 'G'}) as backend:
        answer = harness.score(backend, harness.request(100_000, 'G', 'A', strands=[-1]))
    assert answer.strands[0].donor_gain[0] == harness.site(
        delta_score=0.5, distance=1, reference_score=0, alternate_score=0.5
    )


def test_a_donor_of_the_minus_strand_is_none_on_the_plus_strand(tmp_path: pathlib.Path) -> None:
    with harness.live_backend(tmp_path, {100_000: 'G'}) as backend:
        answer = harness.score(backend, harness.request(100_000, 'G', 'A', strands=[1]))
    assert list(answer.strands[0].donor_gain) == harness.NO_SITES


def test_both_strands_are_scored_in_the_order_the_request_names_them(tmp_path: pathlib.Path) -> None:
    # Forward: A at 99,999, then the variant's C>G at 100,000. The plus strand gains the acceptor AG. The minus
    # strand read GT there, the G being the reference's C, and loses that donor.
    with harness.live_backend(tmp_path, {99_999: 'A'}) as backend:
        answer = harness.score(backend, harness.request(100_000, 'C', 'G', strands=[-1, 1]))
    minus, plus = answer.strands
    assert (minus.strand, plus.strand) == (-1, 1)
    assert minus.donor_loss[0] == harness.site(delta_score=0.5, distance=0, reference_score=0.5, alternate_score=0)
    assert plus.acceptor_gain[0] == harness.site(delta_score=0.5, distance=0, reference_score=0, alternate_score=0.5)
    assert (list(minus.acceptor_gain), list(plus.donor_loss)) == (harness.NO_SITES, harness.NO_SITES)


@pytest.mark.parametrize(('strands', 'passes'), [([1], 2), ([-1], 2), ([1, -1], 4)])
def test_a_strand_costs_one_pass_of_the_model_with_each_allele(
    tmp_path: pathlib.Path, strands: list[int], passes: int
) -> None:
    site_model = harness.MotifModel()
    with harness.live_backend(tmp_path, {}, site_model) as backend:
        harness.score(backend, harness.request(100_000, 'C', 'T', strands=strands))
    assert site_model.passes == passes


def test_an_inserted_base_counts_as_the_last_base_of_the_reference_allele(tmp_path: pathlib.Path) -> None:
    # C>CGT at 100,000: the inserted G is a donor, and the reference has no such base.
    with harness.live_backend(tmp_path, {}) as backend:
        answer = harness.score(backend, harness.request(100_000, 'C', 'CGT', strands=[1]))
    assert answer.strands[0].donor_gain[0] == harness.site(
        delta_score=0.5, distance=0, reference_score=0, alternate_score=0.5
    )


def test_an_inserted_base_of_the_minus_strand_counts_as_the_last_base_of_the_reference_allele(
    tmp_path: pathlib.Path,
) -> None:
    # C>CAC at 100,000: the minus strand reads the inserted C as a G and the inserted A as a T.
    with harness.live_backend(tmp_path, {}) as backend:
        answer = harness.score(backend, harness.request(100_000, 'C', 'CAC', strands=[-1]))
    assert answer.strands[0].donor_gain[0] == harness.site(
        delta_score=0.5, distance=0, reference_score=0, alternate_score=0.5
    )


def test_a_base_after_an_insertion_is_counted_on_the_reference(tmp_path: pathlib.Path) -> None:
    # C>CA at 100,000 puts an A before the G of 100,001, which is two bases after the variant in the alternate.
    with harness.live_backend(tmp_path, {100_001: 'G'}) as backend:
        answer = harness.score(backend, harness.request(100_000, 'C', 'CA', strands=[1]))
    assert answer.strands[0].acceptor_gain[0] == harness.site(
        delta_score=0.5, distance=1, reference_score=0, alternate_score=0.5
    )


@pytest.mark.parametrize(
    ('reference_allele', 'alternate_allele', 'unmoved'),
    # The anchor and the two inserted bases count as one base, and come before every other unmoved position.
    [('C', 'CAC', [(0, 0), (0, 0), (0, 0)]), ('CC', 'C', [(0, 0), (0, -1), (0, 1)])],
    ids=['insertion', 'deletion'],
)
def test_a_site_after_an_insertion_or_a_deletion_that_the_variant_leaves_alone_has_no_effect(
    tmp_path: pathlib.Path, reference_allele: str, alternate_allele: str, unmoved: list[tuple[float, int]]
) -> None:
    # A donor ten bases after the variant, which the two sequences hold at different indexes.
    with harness.live_backend(tmp_path, {100_010: 'GT'}) as backend:
        scores = harness.score(
            backend, harness.request(100_000, reference_allele, alternate_allele, strands=[1])
        ).strands[0]
    assert [(site.delta_score, site.distance) for site in scores.donor_gain] == unmoved
    assert [(site.delta_score, site.distance) for site in scores.donor_loss] == unmoved


def test_a_deletion_that_unwrites_an_acceptor_is_an_acceptor_loss_at_the_g_s_reference_position(
    tmp_path: pathlib.Path,
) -> None:
    # Forward: C at 100,000, then AG. CA>C deletes the A, and the G of 100,002 follows a C.
    with harness.live_backend(tmp_path, {100_001: 'AG'}) as backend:
        answer = harness.score(backend, harness.request(100_000, 'CA', 'C', strands=[1]))
    assert answer.strands[0].acceptor_loss[0] == harness.site(
        delta_score=0.5, distance=2, reference_score=0.5, alternate_score=0
    )


def test_a_deleted_base_has_an_alternate_score_of_zero(tmp_path: pathlib.Path) -> None:
    # Forward: C at 100,000, then GT. CG>C deletes the donor's G.
    with harness.live_backend(tmp_path, {100_001: 'GT'}) as backend:
        answer = harness.score(backend, harness.request(100_000, 'CG', 'C', strands=[1]))
    assert answer.strands[0].donor_loss[0] == harness.site(
        delta_score=0.5, distance=1, reference_score=0.5, alternate_score=0
    )


def test_a_substitution_of_several_bases_is_scored(tmp_path: pathlib.Path) -> None:
    # CC>AG at 100,000 writes an acceptor whose G is the second base.
    with harness.live_backend(tmp_path, {}) as backend:
        answer = harness.score(backend, harness.request(100_000, 'CC', 'AG', strands=[1]))
    assert answer.strands[0].acceptor_gain[0] == harness.site(
        delta_score=0.5, distance=1, reference_score=0, alternate_score=0.5
    )


def test_a_letter_of_the_reference_that_is_no_base_is_read_as_an_a(tmp_path: pathlib.Path) -> None:
    # Forward: N at 99,999, then G. Read as AG, the G is an acceptor, which the variant's G>C unwrites.
    with harness.live_backend(tmp_path, {99_999: 'NG'}) as backend:
        answer = harness.score(backend, harness.request(100_000, 'G', 'C', strands=[1]))
    assert answer.strands[0].acceptor_loss[0] == harness.site(
        delta_score=0.5, distance=0, reference_score=0.5, alternate_score=0
    )


def test_a_letter_of_the_reference_that_is_no_base_is_read_as_a_t_on_the_minus_strand(tmp_path: pathlib.Path) -> None:
    # Forward: N at 100,000, then C. The minus strand reads the C as a G and the N as a T: a donor, which the
    # variant's C>G at 100,001 unwrites.
    with harness.live_backend(tmp_path, {100_000: 'N'}) as backend:
        answer = harness.score(backend, harness.request(100_001, 'C', 'G', strands=[-1]))
    assert answer.strands[0].donor_loss[0] == harness.site(
        delta_score=0.5, distance=0, reference_score=0.5, alternate_score=0
    )


def test_lower_case_letters_of_the_reference_are_read_as_their_bases(tmp_path: pathlib.Path) -> None:
    with harness.live_backend(tmp_path, {99_999: 'gc'}) as backend:
        answer = harness.score(backend, harness.request(100_000, 'C', 'T', strands=[1]))
    assert answer.strands[0].donor_gain[0] == harness.site(
        delta_score=0.5, distance=-1, reference_score=0, alternate_score=0.5
    )


def test_the_answer_says_what_produced_it(tmp_path: pathlib.Path) -> None:
    with harness.live_backend(tmp_path, {}) as backend:
        answer = harness.score(backend, harness.request(100_000, 'C', 'T'))
    assert answer.model_version == '2.0'
    assert tuple(answer.checkpoint_sha256) == harness.CHECKPOINT_SHA256
    assert answer.reference_fasta_uri == str(tmp_path / 'genome.fa')


@pytest.mark.parametrize(('reference_allele', 'held'), [('A', 'C'), ('CA', 'CC')], ids=['first-base', 'second-base'])
def test_a_reference_allele_the_reference_does_not_hold_is_failed_precondition_under_the_service_s_mark(
    tmp_path: pathlib.Path, reference_allele: str, held: str
) -> None:
    with harness.live_backend(tmp_path, {}) as backend, pytest.raises(grpc.aio.AioRpcError) as raised:
        harness.score(backend, harness.request(100_000, reference_allele, 'T'))
    assert raised.value.code() is grpc.StatusCode.FAILED_PRECONDITION
    assert authored_status.authored(raised.value)
    assert f'holds {held} at the position' in (raised.value.details() or '')


def test_a_reference_allele_on_an_n_of_the_reference_is_a_mismatch(tmp_path: pathlib.Path) -> None:
    with harness.live_backend(tmp_path, {100_000: 'N'}) as backend, pytest.raises(grpc.aio.AioRpcError) as raised:
        harness.score(backend, harness.request(100_000, 'A', 'T'))
    assert raised.value.code() is grpc.StatusCode.FAILED_PRECONDITION


@pytest.mark.parametrize('position', [harness.FIRST_SCORED_POSITION, harness.LAST_SCORED_POSITION])
def test_a_variant_whose_window_ends_at_an_end_of_the_chromosome_is_scored(
    tmp_path: pathlib.Path, position: int
) -> None:
    with harness.live_backend(tmp_path, {}) as backend:
        answer = harness.score(backend, harness.request(position, 'C', 'T'))
    assert [scores.strand for scores in answer.strands] == [1]


@pytest.mark.parametrize(
    ('position', 'reference_allele', 'alternate_allele'),
    [
        pytest.param(harness.FIRST_SCORED_POSITION - 1, 'C', 'T', id='before-the-start'),
        pytest.param(1, 'C', 'T', id='first-base'),
        pytest.param(harness.LAST_SCORED_POSITION + 1, 'C', 'T', id='after-the-end'),
        pytest.param(harness.LENGTH, 'C', 'T', id='last-base'),
        pytest.param(harness.LENGTH + 1, 'C', 'T', id='past-the-last-base'),
        # A deletion's window is longer by the bases it deletes.
        pytest.param(harness.LAST_SCORED_POSITION, 'CC', 'C', id='deletion-at-the-last-scored-position'),
    ],
)
def test_a_variant_whose_window_leaves_the_chromosome_is_not_found_under_the_service_s_mark(
    tmp_path: pathlib.Path, position: int, reference_allele: str, alternate_allele: str
) -> None:
    with harness.live_backend(tmp_path, {}) as backend, pytest.raises(grpc.aio.AioRpcError) as raised:
        harness.score(backend, harness.request(position, reference_allele, alternate_allele))
    assert raised.value.code() is grpc.StatusCode.NOT_FOUND
    assert authored_status.authored(raised.value)
    assert f'{harness.CHROMOSOME}, which has 200,000 bases' in (raised.value.details() or '')


def test_a_chromosome_shorter_than_the_window_is_not_found_at_every_position(tmp_path: pathlib.Path) -> None:
    # `harness.genome` gives every chromosome but one four bases.
    with harness.live_backend(tmp_path, {}) as backend, pytest.raises(grpc.aio.AioRpcError) as raised:
        harness.score(backend, harness.request(2, 'C', 'T', chromosome='chrM'))
    assert raised.value.code() is grpc.StatusCode.NOT_FOUND


@pytest.mark.parametrize(
    ('broken', 'named'),
    [
        pytest.param(harness.request(100_000, 'C', 'T', chromosome='7'), 'chromosome: ', id='chromosome'),
        pytest.param(harness.request(0, 'C', 'T'), 'position: ', id='position'),
        pytest.param(harness.request(100_000, 'c', 'T'), 'reference_allele: ', id='reference-allele'),
        pytest.param(harness.request(100_000, 'C', ''), 'alternate_allele: ', id='alternate-allele'),
        pytest.param(harness.request(100_000, 'C', 'T', strands=[]), 'strands: ', id='no-strand'),
        pytest.param(harness.request(100_000, 'C', 'T', strands=[1, 0]), 'strands[1]: ', id='strand-zero'),
    ],
)
def test_a_request_that_breaks_a_rule_is_invalid_argument_naming_the_field_under_the_service_s_mark(
    tmp_path: pathlib.Path, broken: spliceai2_model_pb2.ScoreVariantRequest, named: str
) -> None:
    site_model = harness.MotifModel()
    with harness.live_backend(tmp_path, {}, site_model) as backend, pytest.raises(grpc.aio.AioRpcError) as raised:
        harness.score(backend, broken)
    assert raised.value.code() is grpc.StatusCode.INVALID_ARGUMENT
    assert authored_status.authored(raised.value)
    assert named in (raised.value.details() or '')
    assert site_model.passes == 0


def test_a_reference_that_cannot_be_read_is_unavailable_without_the_service_s_mark(tmp_path: pathlib.Path) -> None:
    with harness.live_backend(tmp_path, {}) as backend:
        (tmp_path / 'genome.fa').unlink()
        with pytest.raises(grpc.aio.AioRpcError) as raised:
            harness.score(backend, harness.request(100_000, 'C', 'T'))
    assert raised.value.code() is grpc.StatusCode.UNAVAILABLE
    assert not authored_status.authored(raised.value)
    assert raised.value.details() == 'the reference sequence could not be read'


class _OverOne(backend_mod.SpliceAi2ModelBackend):
    """Answers every call with a donor gain whose alternate score no rule of the answer allows."""

    @override
    async def score_variant(
        self, request: spliceai2_model_pb2.ScoreVariantRequest
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        over_one = harness.site(delta_score=0.5, distance=0, reference_score=1.0, alternate_score=1.5)
        scores = spliceai2_model_pb2.StrandScores(
            strand=1,
            donor_gain=[over_one, *harness.NO_SITES[1:]],
            donor_loss=harness.NO_SITES,
            acceptor_gain=harness.NO_SITES,
            acceptor_loss=harness.NO_SITES,
        )
        return spliceai2_model_pb2.ScoreVariantResponse(
            strands=[scores],
            model_version='2.0',
            checkpoint_sha256=harness.CHECKPOINT_SHA256,
            reference_fasta_uri='gs://example-resources/genome.fa',
        )


def test_an_answer_that_breaks_a_rule_of_its_message_is_internal_and_never_sent() -> None:
    with pytest.raises(grpc.aio.AioRpcError) as raised:
        harness.score(_OverOne(), harness.request(100_000, 'C', 'T'))
    assert raised.value.code() is grpc.StatusCode.INTERNAL
    assert not authored_status.authored(raised.value)


class _Faulty(harness.MotifModel):
    """A model whose pass goes wrong in a given way."""

    def __init__(self, fault: float | Exception) -> None:
        super().__init__()
        self._fault = fault

    @override
    def site_scores(self, encoded: np.ndarray) -> np.ndarray:
        scores = super().site_scores(encoded)
        if isinstance(self._fault, Exception):
            raise self._fault
        scores[0, 0] = self._fault
        return scores


@pytest.mark.parametrize(
    'fault',
    [np.nan, 1.5, RuntimeError('the device is out of memory')],
    ids=['no-number', 'over-one', 'the-pass-raises'],
)
def test_a_model_that_does_not_score_a_sequence_is_internal_without_a_word_of_the_fault(
    tmp_path: pathlib.Path, fault: float | Exception
) -> None:
    with harness.live_backend(tmp_path, {}, _Faulty(fault)) as backend, pytest.raises(grpc.aio.AioRpcError) as raised:
        harness.score(backend, harness.request(100_000, 'C', 'T'))
    assert raised.value.code() is grpc.StatusCode.INTERNAL
    assert not authored_status.authored(raised.value)
    assert raised.value.details() == 'the model did not score the variant'


class _HeldPass(harness.MotifModel):
    """A model whose first pass waits for a second pass to begin beside it, and gives up after a moment."""

    # How long the first pass holds the model. A backend that lets a second pass in does so within this.
    HELD_SECONDS = 0.5

    def __init__(self) -> None:
        super().__init__()
        self.first_pass_began = threading.Event()
        self.second_pass_beside_it = threading.Event()
        self._running = 0
        self._state = threading.Lock()

    @override
    def site_scores(self, encoded: np.ndarray) -> np.ndarray:
        with self._state:
            self._running += 1
            first, beside = not self.first_pass_began.is_set(), self._running > 1
        if beside:
            self.second_pass_beside_it.set()
        if first:
            self.first_pass_began.set()
            self.second_pass_beside_it.wait(self.HELD_SECONDS)
        scores = super().site_scores(encoded)
        with self._state:
            self._running -= 1
        return scores


def test_a_cancelled_call_s_pass_keeps_the_model_to_itself_until_it_ends(tmp_path: pathlib.Path) -> None:
    site_model = _HeldPass()
    asked = harness.request(100_000, 'C', 'T')

    async def cancel_one_call_and_make_another(backend: live.LiveBackend) -> spliceai2_model_pb2.ScoreVariantResponse:
        cancelled = asyncio.ensure_future(backend.score_variant(asked))
        assert await asyncio.to_thread(site_model.first_pass_began.wait, 10), 'the first pass never began'
        cancelled.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await cancelled
        return await backend.score_variant(asked)

    with harness.live_backend(tmp_path, {99_999: 'G'}, site_model) as backend:
        answer = asyncio.run(cancel_one_call_and_make_another(backend))
    assert not site_model.second_pass_beside_it.is_set()
    assert answer.strands[0].donor_gain[0].delta_score == 0.5
