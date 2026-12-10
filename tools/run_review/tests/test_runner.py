"""The run half against a scripted session: when it interrupts, what it records, when it collects."""

from __future__ import annotations

import dataclasses
import datetime
import json
import pathlib
from typing import override

import pytest

from themis.workbench.models import workbench_pb2
from tools.run_review import rounds
from tools.run_review.run import runner
from tools.run_review.tests import mask_files, scripted

START = scripted.START
TIMING = scripted.TIMING
REQUEST = scripted.REQUEST
RUNNING = scripted.RUNNING
KICKOFF = scripted.KICKOFF
WORKING = scripted.WORKING
SHELL_CALL = scripted.SHELL_CALL
UnreachableError = scripted.UnreachableError
RefusedError = scripted.RefusedError
App = scripted.App
harness = scripted.harness
idle = scripted.idle


def _ending(record: runner.RunRecord) -> str:
    assert record.ending is not None
    return record.ending.kind


def test_a_run_that_ends_is_collected_after_the_settle_period(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, SHELL_CALL, (41, idle('end_turn')))
    record = h.execute(tmp_path)
    assert _ending(record) == 'ended'
    assert record.interrupts == []
    assert h.cloned_at[0] >= START + datetime.timedelta(minutes=41) + TIMING.settle
    assert record.collected_at is not None
    assert record.provenance is not None
    assert record.provenance['agent_version'] == 7
    assert (tmp_path / runner.EVENTS).read_text('utf-8').count('\n') == 4
    assert {path.name for path in (tmp_path / runner.THREADS_DIR).iterdir()} == {
        'thread_main.jsonl',
        'thread_reviewer.jsonl',
    }


def test_thread_events_are_written_oldest_first(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.execute(tmp_path)
    lines = (tmp_path / runner.THREADS_DIR / 'thread_main.jsonl').read_text('utf-8').splitlines()
    assert [json.loads(line)['id'] for line in lines] == ['early', 'late']


def test_a_thread_without_an_id_fails_the_collection_loudly(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.session.thread_ids = ('thread_main', None)
    with pytest.raises(runner.RunError, match='lists a thread whose id cannot name a file'):
        h.execute(tmp_path)


def test_a_run_past_its_deadline_is_interrupted_once_and_still_collected(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, SHELL_CALL)
    record = h.execute(tmp_path)
    assert len(h.app.interrupted) == 1
    assert h.app.interrupted[0] >= START + TIMING.deadline
    assert len(record.interrupts) == 1
    assert _ending(record) == 'ended'
    assert record.collected_at is not None


def test_an_unanswered_interrupt_is_sent_again(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, SHELL_CALL)
    h.app.ignored_interrupts = 1
    record = h.execute(tmp_path)
    assert len(record.interrupts) == 2
    assert record.collected_at is not None


def test_an_interrupt_the_session_never_answers_stops_the_run_uncollected(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, SHELL_CALL)
    h.app.ignored_interrupts = 1_000
    record = h.execute(tmp_path)
    assert _ending(record) == runner.INTERRUPT_UNANSWERED
    assert 1 < len(record.interrupts) == len(h.app.interrupted) < 10
    assert record.stopped
    assert h.cloned_at == []


def test_an_event_the_harness_does_not_model_stops_the_deciding_and_the_deadline_still_interrupts(
    tmp_path: pathlib.Path,
) -> None:
    h = harness(KICKOFF, WORKING, (3, idle('budget_reached')), (20, RUNNING), (30, idle('end_turn')))
    record = h.execute(tmp_path)
    assert record.stopped
    assert record.ending is not None
    assert record.ending.event is not None
    assert record.ending.event['id'] == 'idle-budget_reached'
    assert len(h.app.interrupted) == 1
    assert h.app.interrupted[0] >= START + TIMING.deadline
    assert record.collected_at is None


def test_a_stopped_run_is_read_again_on_the_next_pass(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, SHELL_CALL)
    h.app.ignored_interrupts = 1_000
    first = h.execute(tmp_path)
    h.session.end_after_interrupt()
    h.clock.sleep(datetime.timedelta(minutes=2).total_seconds())
    record = h.execute(tmp_path)
    assert len(record.interrupts) == len(first.interrupts)
    assert (record.stopped, record.collected_at is not None) == (False, True)


def test_transient_failures_in_the_watch_are_retried_and_logged(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, SHELL_CALL)
    h.session.unreachable_reads = 3
    h.app.unreachable_interrupts = 2
    record = h.execute(tmp_path)
    assert record.collected_at is not None
    assert len(record.interrupts) == 1
    assert sum('failed' in line for line in h.logged) == 5


def test_an_interrupt_that_always_fails_ends_the_watch_while_reads_succeed(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, SHELL_CALL)
    h.app.unreachable_interrupts = 1_000
    with pytest.raises(runner.RunError, match='the interrupt failed 11 times in a row'):
        h.execute(tmp_path)
    record = runner.load(tmp_path)
    assert record is not None
    assert record.failure is not None
    assert record.interrupts == []


def test_a_run_going_long_past_its_deadline_ends_unanswered_however_the_interrupts_fared(
    tmp_path: pathlib.Path,
) -> None:
    """A pass resumed long after the deadline gives the run up rather than start interrupting afresh."""
    h = harness(KICKOFF, WORKING, SHELL_CALL)
    h.app.list_fails_once_created = True
    with pytest.raises(UnreachableError):
        h.execute(tmp_path)
    h.app.list_fails_once_created = False
    h.clock.sleep(datetime.timedelta(hours=3).total_seconds())
    record = h.execute(tmp_path)
    assert _ending(record) == runner.INTERRUPT_UNANSWERED
    assert h.cloned_at == []


def test_transient_failures_past_the_bound_fail_the_run_and_are_recorded(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, SHELL_CALL)
    h.session.unreachable_reads = 1_000
    with pytest.raises(runner.RunError, match='failed 11 times in a row'):
        h.execute(tmp_path)
    record = runner.load(tmp_path)
    assert record is not None
    assert record.failure is not None
    assert 'reading the event log failed 11 times in a row' in record.failure


def test_a_kickoff_listed_while_queued_still_anchors_the_run_once_processed(tmp_path: pathlib.Path) -> None:
    """An event read again with its processing time replaces the queued listing of it."""
    h = harness(WORKING, SHELL_CALL, (6, {'type': 'user.message', 'id': 'k'}), (7, RUNNING), (20, idle('end_turn')))
    h.session.queued = frozenset({'k'})
    record = h.execute(tmp_path)
    assert _ending(record) == 'ended'
    assert record.ending is not None
    assert record.ending.observed_at >= (START + datetime.timedelta(minutes=20)).isoformat()


def test_a_create_whose_answer_was_lost_is_found_rather_than_sent_again(tmp_path: pathlib.Path) -> None:
    """The match is by the Analyses listed before the create, so the app's clock does not enter it."""
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app.clock_behind = datetime.timedelta(hours=2)
    h.app.create_fails_after_creating = True
    with pytest.raises(UnreachableError):
        h.execute(tmp_path)
    failed = runner.load(tmp_path)
    assert failed is not None
    assert (failed.created, failed.failure) == (None, 'UnreachableError: the answer to CreateAnalysis was lost')
    h.app.create_fails_after_creating = False
    record = h.execute(tmp_path)
    assert h.app.created == 1
    assert record.created is not None
    assert (record.created.analysis_id, record.session_id, record.failure) == ('an_1', 'sesn_1', None)
    assert record.collected_at is not None


@pytest.mark.parametrize('listed', [0, 2], ids=['none', 'two'])
def test_a_lost_create_that_does_not_match_exactly_one_analysis_is_refused(tmp_path: pathlib.Path, listed: int) -> None:
    h = harness(KICKOFF)
    h.app.create_fails_after_creating = True
    with pytest.raises(UnreachableError):
        h.execute(tmp_path)
    del h.app.analyses[1:]
    h.app.create_fails_after_creating = False
    for _ in range(listed):
        h.app.create_analysis(REQUEST.create_request())
    with pytest.raises(runner.RunError, match=f'lists {listed} new Analyses with these inputs'):
        h.execute(tmp_path)


def test_a_create_the_app_refused_leaves_no_intent_and_the_next_pass_creates(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app.create_refused = True
    with pytest.raises(RefusedError):
        h.execute(tmp_path)
    refused = runner.load(tmp_path)
    assert refused is not None
    assert (refused.intent, refused.created) == (None, None)
    h.app.create_refused = False
    record = h.execute(tmp_path)
    assert h.app.created == 1
    assert record.collected_at is not None


def test_a_run_created_before_the_harness_failed_is_not_created_again(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app.list_fails_once_created = True
    with pytest.raises(UnreachableError):
        h.execute(tmp_path)
    h.app.list_fails_once_created = False
    record = h.execute(tmp_path)
    assert h.app.created == 1
    assert (record.session_id, record.collected_at is not None) == ('sesn_1', True)


def _scope_of(*family_ids: str) -> workbench_pb2.CreateAnalysisResponse:
    """A create reply that states the data scope listing `family_ids`, and nothing of a ClinVar mask."""
    return workbench_pb2.CreateAnalysisResponse(data_scope=workbench_pb2.DataScope(family_ids=family_ids))


def _empty_scope_and_empty_mask() -> workbench_pb2.CreateAnalysisResponse:
    applied = _scope_of()
    applied.clinvar_mask_size.SetInParent()
    return applied


def test_what_the_create_reply_says_was_applied_is_recorded_with_the_run(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app.applied = _empty_scope_and_empty_mask()
    h.execute(tmp_path)
    record = runner.load(tmp_path)
    assert record is not None
    assert record.created is not None
    # The empty scope and the empty mask's size are recorded as stated, apart from a reply that states neither.
    assert record.created.applied == {'data_scope': {}, 'clinvar_mask_size': {}}
    expected = _empty_scope_and_empty_mask()
    expected.id = 'an_1'
    assert record.created.reply() == expected


def test_a_request_s_clinvar_mask_is_sent_with_the_create_and_the_run_s_record_holds_its_size_alone(
    tmp_path: pathlib.Path,
) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app.applied = workbench_pb2.CreateAnalysisResponse(clinvar_mask_size=mask_files.size_reply())
    request = dataclasses.replace(REQUEST, clinvar_mask=mask_files.request_mask())
    record = runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    assert [sent.clinvar_mask for sent in h.app.requests] == [mask_files.request_mask()]
    assert record.created is not None
    assert record.created.applied == {
        'clinvar_mask_size': {'small_variant_entries': 2, 'structural_variant_entries': 1}
    }
    # Nothing the run half wrote or logged, and no text of the request, holds a position of the mask.
    assert mask_files.positions_in([*mask_files.texts_under(tmp_path), *h.logged, repr(request), str(request)]) == []


def test_a_request_without_a_clinvar_mask_states_none() -> None:
    assert not REQUEST.create_request().HasField('clinvar_mask')


def test_a_reply_that_states_nothing_applied_is_recorded_as_one_that_was_seen(tmp_path: pathlib.Path) -> None:
    """A deployment that applies neither attribute states neither, which is not a reply that was lost."""
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    record = h.execute(tmp_path)
    assert record.created is not None
    assert record.created.applied == {}
    assert record.created.reply() is not None


def test_a_run_found_after_its_answer_was_lost_records_no_reply(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app.applied = _empty_scope_and_empty_mask()
    h.app.create_fails_after_creating = True
    with pytest.raises(UnreachableError):
        h.execute(tmp_path)
    h.app.create_fails_after_creating = False
    record = h.execute(tmp_path)
    assert record.created is not None
    assert record.created.applied is None
    assert record.created.reply() is None


def test_a_run_recorded_without_its_reply_reads_as_one_whose_reply_was_not_seen(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.execute(tmp_path)
    written = json.loads((tmp_path / runner.RUN_RECORD).read_text('utf-8'))
    del written['created']['applied']
    (tmp_path / runner.RUN_RECORD).write_text(json.dumps(written), 'utf-8')
    record = runner.load(tmp_path)
    assert record is not None
    assert record.created is not None
    assert record.created.applied is None


def _refuses_a_listed_family(reply: workbench_pb2.CreateAnalysisResponse) -> str | None:
    return 'a scope that lists a family' if reply.data_scope.family_ids else None


def test_a_reply_the_request_refuses_fails_the_run_once_it_is_recorded_and_on_every_later_pass(
    tmp_path: pathlib.Path,
) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app.applied = _scope_of('f-1')
    request = dataclasses.replace(REQUEST, refuses=_refuses_a_listed_family)
    for _ in range(2):
        with pytest.raises(runner.RefusedReplyError, match='an_1 was created, and its create reply is refused'):
            runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    record = runner.load(tmp_path)
    assert record is not None
    assert record.created is not None
    assert (h.app.created, record.created.analysis_id, record.ending) == (1, 'an_1', None)
    assert record.failure is not None
    assert h.cloned_at == []


def test_a_refused_run_has_its_session_recorded_and_is_interrupted_once(tmp_path: pathlib.Path) -> None:
    """Nothing watches a refused run, so the round's deadline would never stop its session."""
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app.applied = _scope_of('f-1')
    request = dataclasses.replace(REQUEST, refuses=_refuses_a_listed_family)
    with pytest.raises(runner.RefusedReplyError, match='Its session sesn_1 was interrupted'):
        runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    with pytest.raises(runner.RefusedReplyError, match='Its session sesn_1 was interrupted at '):
        runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    record = runner.load(tmp_path)
    assert record is not None
    assert (record.session_id, len(record.interrupts), h.app.interrupted) == ('sesn_1', 1, [START])


def test_an_interrupt_of_a_refused_run_that_fails_is_sent_on_the_next_pass(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app.applied = _scope_of('f-1')
    h.app.unreachable_interrupts = 1
    request = dataclasses.replace(REQUEST, refuses=_refuses_a_listed_family)
    with pytest.raises(runner.RefusedReplyError, match='failed and is sent again on the next pass'):
        runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    assert h.app.interrupted == []
    with pytest.raises(runner.RefusedReplyError, match='was interrupted'):
        runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    record = runner.load(tmp_path)
    assert record is not None
    assert (len(record.interrupts), len(h.app.interrupted)) == (1, 1)


def test_a_reply_the_request_accepts_lets_the_run_go_on(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app.applied = _empty_scope_and_empty_mask()
    request = dataclasses.replace(REQUEST, refuses=_refuses_a_listed_family)
    record = runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    assert record.collected_at is not None


def test_a_run_whose_reply_was_lost_goes_on_and_says_that_nothing_was_held_to_it(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app.applied = _scope_of('f-1')
    h.app.create_fails_after_creating = True
    request = dataclasses.replace(REQUEST, refuses=_refuses_a_listed_family)
    with pytest.raises(UnreachableError):
        runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    h.app.create_fails_after_creating = False
    record = runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    assert record.collected_at is not None
    assert any('was never seen' in line for line in h.logged)


def test_a_clone_left_by_an_unrecorded_pass_is_replaced(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.execute(tmp_path)
    record = runner.load(tmp_path)
    assert record is not None
    record.collected_at = None
    (tmp_path / runner.RUN_RECORD).write_text(json.dumps(dataclasses.asdict(record)), 'utf-8')
    (tmp_path / runner.REPOSITORY / 'half-written').write_text('', 'utf-8')
    collected = h.execute(tmp_path)
    assert collected.collected_at is not None
    assert len(h.cloned_at) == 2
    assert not (tmp_path / runner.REPOSITORY / 'half-written').exists()


def test_a_failed_clone_is_recorded_and_retried_on_the_next_pass(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.clone_fails = True
    record = h.execute(tmp_path)
    assert record.collection_error == 'git clone failed'
    assert record.collected_at is None
    h.clone_fails = False
    retried = h.execute(tmp_path)
    assert h.app.created == 1
    assert (retried.collection_error, retried.collected_at is not None) == (None, True)
    assert runner.load(tmp_path) == retried


def test_a_superseded_run_is_kept_aside_with_what_was_derived_from_it(tmp_path: pathlib.Path) -> None:
    run_dir = tmp_path / 'run'
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    first = h.execute(run_dir)
    (tmp_path / 'review.md').write_text('Sound: as the curators\n', 'utf-8')
    moved = runner.supersede(run_dir, h.clock.now(), derived=[tmp_path / 'review.md', tmp_path / 'rendered'])
    assert runner.load(moved / 'run') == first
    assert (moved / 'review.md').is_file()
    assert not (tmp_path / 'review.md').exists()
    second = h.execute(run_dir)
    assert h.app.created == 2
    assert second.created is not None
    assert second.created.analysis_id == 'an_2'


def test_superseding_a_run_that_does_not_exist_is_refused(tmp_path: pathlib.Path) -> None:
    with pytest.raises(runner.RunError, match='holds no run to move aside'):
        runner.supersede(tmp_path / 'run', START, derived=[])


def test_a_run_record_from_other_inputs_is_refused(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app.list_fails_once_created = True
    with pytest.raises(UnreachableError):
        h.execute(tmp_path)
    other = runner.RunRequest(project_id='p', inputs=workbench_pb2.AnalysisInputs())
    with pytest.raises(runner.RunError, match='created from other inputs'):
        runner.execute(other, tmp_path, timing=TIMING, deps=h.deps())


@pytest.mark.parametrize('collected_at', [None, '2026-10-05T10:30:00+00:00'], ids=['not collected', 'collected'])
def test_a_run_record_of_a_scenario_the_harness_does_not_have_is_refused_by_the_scenario_s_name(
    tmp_path: pathlib.Path, collected_at: str | None
) -> None:
    """A collected run too, which no pass would otherwise hold to the inputs of its request."""
    record = runner.RunRecord(inputs={'scenario_of_another_harness': {'family_id': 'f-7'}}, collected_at=collected_at)
    rounds.write_json(tmp_path / runner.RUN_RECORD, dataclasses.asdict(record))
    before = (tmp_path / runner.RUN_RECORD).read_bytes()
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    with pytest.raises(
        rounds.OtherScenarioError,
        match=r"run\.json .*the scenario 'scenario_of_another_harness'",
    ):
        h.execute(tmp_path)
    assert h.app.created == 0
    assert (tmp_path / runner.RUN_RECORD).read_bytes() == before


def test_a_run_record_whose_inputs_hold_a_field_the_contract_does_not_name_is_refused_and_says_which(
    tmp_path: pathlib.Path,
) -> None:
    inputs: rounds.Json = {'variant_classification': {'transcript': 'NM_000138.5', 'a_field_of_a_newer_contract': 'x'}}
    rounds.write_json(tmp_path / runner.RUN_RECORD, dataclasses.asdict(runner.RunRecord(inputs=inputs)))
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    with pytest.raises(runner.RunError, match=r'holds inputs that the contract.*a_field_of_a_newer_contract'):
        h.execute(tmp_path)
    assert h.app.created == 0


def test_an_analysis_the_project_does_not_list_is_refused(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF)

    class Unlisted(App):
        @override
        def list_analyses(self, project_id: str) -> workbench_pb2.ListAnalysesResponse:
            return workbench_pb2.ListAnalysesResponse()

    h.app = Unlisted(h.session)
    with pytest.raises(runner.RunError, match='does not list the created Analysis'):
        h.execute(tmp_path)


class _OtherInputs(App):
    """An app that creates an Analysis with another clinical context than its request states."""

    @override
    def create_analysis(self, request: workbench_pb2.CreateAnalysisRequest) -> workbench_pb2.CreateAnalysisResponse:
        reply = super().create_analysis(request)
        self.analyses[-1].inputs.variant_classification.clinical_context = 'proband_narrative: short'
        return reply


def test_an_analysis_listed_with_other_inputs_than_the_request_stated_fails_the_run_on_every_pass(
    tmp_path: pathlib.Path,
) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app = _OtherInputs(h.session)
    for _ in range(2):
        with pytest.raises(runner.RunError, match='an_1 was created, and p lists it with other inputs'):
            h.execute(tmp_path)
    record = runner.load(tmp_path)
    assert record is not None
    assert (h.app.created, record.session_id, record.ending) == (1, None, None)
    assert record.failure is not None
    assert h.cloned_at == []


def test_a_run_listed_with_other_inputs_is_interrupted_once(tmp_path: pathlib.Path) -> None:
    """Nothing watches the run, so the round's deadline would never stop its session."""
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app = _OtherInputs(h.session)
    with pytest.raises(runner.RunError, match='Its session sesn_1 was interrupted'):
        h.execute(tmp_path)
    with pytest.raises(runner.RunError, match='Its session sesn_1 was interrupted at '):
        h.execute(tmp_path)
    record = runner.load(tmp_path)
    assert record is not None
    assert (len(record.interrupts), h.app.interrupted) == (1, [START])


@pytest.mark.parametrize(
    ('inputs', 'field'),
    [
        (
            workbench_pb2.AnalysisInputs(
                case_analysis=workbench_pb2.CaseAnalysisInputs(
                    family_id='f-7', kickoff_body='\N{BYTE ORDER MARK}Rank three entries.'
                )
            ),
            'case_analysis.kickoff_body',
        ),
        (
            workbench_pb2.AnalysisInputs(
                variant_classification=workbench_pb2.VariantClassificationInputs(
                    transcript='NM_000138.5',
                    hgvs_c='c.7003C>T',
                    clinical_context='\N{BYTE ORDER MARK}proband_narrative: tall',
                )
            ),
            'variant_classification.clinical_context',
        ),
    ],
    ids=["a case analysis's kickoff body", 'a clinical context'],
)
def test_a_request_with_a_string_input_that_starts_with_a_byte_order_mark_is_refused_before_its_intent_is_recorded(
    tmp_path: pathlib.Path, inputs: workbench_pb2.AnalysisInputs, field: str
) -> None:
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    request = runner.RunRequest(project_id='p', inputs=inputs)
    with pytest.raises(runner.RunError, match=f'a byte-order mark .* at the start of {field}, which the app drops'):
        runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    record = runner.load(tmp_path)
    assert record is not None
    assert (record.intent, h.app.created) == (None, 0)


class _DropsALeadingMark(App):
    """An app that stores a clinical context without a leading U+FEFF, as the web tier decodes every string."""

    @override
    def create_analysis(self, request: workbench_pb2.CreateAnalysisRequest) -> workbench_pb2.CreateAnalysisResponse:
        reply = super().create_analysis(request)
        stored = self.analyses[-1].inputs.variant_classification
        stored.clinical_context = stored.clinical_context.removeprefix('\N{BYTE ORDER MARK}')
        return reply


def _stating(clinical_context: str) -> runner.RunRequest:
    return runner.RunRequest(
        project_id='p',
        inputs=workbench_pb2.AnalysisInputs(
            variant_classification=workbench_pb2.VariantClassificationInputs(
                transcript='NM_000138.5', hgvs_c='c.7003C>T', clinical_context=clinical_context
            )
        ),
    )


def test_a_request_the_app_would_store_without_its_byte_order_mark_creates_no_run_to_interrupt(
    tmp_path: pathlib.Path,
) -> None:
    """Sent, the request would be listed with other inputs than it stated, and its run interrupted."""
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app = _DropsALeadingMark(h.session)
    request = _stating('\N{BYTE ORDER MARK}proband_narrative: tall')
    with pytest.raises(runner.RunError, match='no create request was sent'):
        runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    assert (h.app.created, h.app.interrupted) == (0, [])


def test_a_byte_order_mark_past_the_start_of_a_string_input_is_sent_as_stated(tmp_path: pathlib.Path) -> None:
    """Only one at the start is dropped, so the Analysis is listed with the inputs the request stated."""
    h = harness(KICKOFF, WORKING, (10, idle('end_turn')))
    h.app = _DropsALeadingMark(h.session)
    request = _stating('proband_narrative: \N{BYTE ORDER MARK}tall')
    record = runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    assert record.collected_at is not None
    stored = h.app.analyses[-1].inputs.variant_classification.clinical_context
    assert stored == 'proband_narrative: \N{BYTE ORDER MARK}tall'


def test_a_settle_period_below_the_floor_is_refused() -> None:
    with pytest.raises(ValueError, match='below the floor'):
        runner.Timing(
            deadline=TIMING.deadline,
            settle=runner.SETTLE_FLOOR - datetime.timedelta(seconds=1),
            poll_every=TIMING.poll_every,
        )
