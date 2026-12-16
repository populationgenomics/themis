"""The run half against a scripted web tier: when it interrupts, what it records, when and what it collects."""

from __future__ import annotations

import dataclasses
import datetime
import json
import pathlib
from typing import override

import pytest

from themis.workbench.models import workbench_pb2
from themis.workbench.rpc import workbench_pb2 as workbench_rpc_pb2
from tools.run_review import rounds
from tools.run_review.run import provenance, runner, state
from tools.run_review.tests import mask_files, scripted

START = scripted.START
TIMING = scripted.TIMING
REQUEST = scripted.REQUEST
KICKOFF = scripted.KICKOFF
WORKING = scripted.WORKING
REVIEWING = scripted.REVIEWING
ANSWERED = scripted.ANSWERED
UnreachableError = scripted.UnreachableError
RefusedError = scripted.RefusedError
App = scripted.App
harness = scripted.harness

_Outcome = workbench_rpc_pb2.StoredSessionState.WorkerOutcome


def _ending(record: runner.RunRecord) -> str:
    assert record.ending is not None
    return record.ending.kind


def _entry_ids(run_dir: pathlib.Path, conversation: str) -> list[int]:
    lines = (run_dir / runner.CONVERSATIONS_DIR / f'{conversation}.jsonl').read_text('utf-8').splitlines()
    return [json.loads(line)['id'] for line in lines]


def test_a_run_is_collected_once_its_turn_has_ended_and_the_worker_has_released_it(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, REVIEWING, (41, ANSWERED))
    record = h.execute(tmp_path)
    assert _ending(record) == 'ended'
    assert record.interrupts == []
    assert h.cloned_at == [START + datetime.timedelta(minutes=41)]
    assert record.collected_at is not None


def test_a_run_whose_turn_has_ended_is_not_cloned_before_the_worker_releases_it(tmp_path: pathlib.Path) -> None:
    """From minute 5 the turn has ended with an answer, and the worker pushes the workspace until minute 7."""
    saving = dataclasses.replace(ANSWERED, lease=scripted.LIVE)
    h = harness(KICKOFF, WORKING, (5, saving), (7, ANSWERED))
    record = h.execute(tmp_path)
    assert (_ending(record), h.cloned_at) == ('ended', [START + datetime.timedelta(minutes=7)])


def test_a_run_whose_worker_died_after_the_turn_ended_is_not_collected_until_the_next_worker_releases_it(
    tmp_path: pathlib.Path,
) -> None:
    """At minute 5 the turn has ended and the lease has expired. A worker takes it at 20 and releases it at 41."""
    died = dataclasses.replace(ANSWERED, lease=scripted.EXPIRED, starts_given_up=False)
    h = harness(KICKOFF, WORKING, (5, died), (20, dataclasses.replace(died, lease=scripted.LIVE)), (41, ANSWERED))
    record = h.execute(tmp_path)
    assert (_ending(record), h.cloned_at) == ('ended', [START + datetime.timedelta(minutes=41)])


def test_a_run_whose_worker_died_after_the_turn_ended_is_collected_at_once_as_failed_where_the_starts_are_given_up(
    tmp_path: pathlib.Path,
) -> None:
    """At minute 5 the turn has ended, the lease has expired, and the session store starts no worker for it."""
    given_up = dataclasses.replace(
        ANSWERED,
        lease=scripted.EXPIRED,
        starts_given_up=True,
        last_outcome=(_Outcome.KIND_START_FAILED, 'the workspace could not be restored'),
    )
    h = harness(KICKOFF, WORKING, (5, given_up))
    record = h.execute(tmp_path)
    assert record.ending is not None
    assert (record.ending.kind, record.ending.reason, record.ending.detail) == (
        'failed',
        state.START_GIVEN_UP,
        'the workspace could not be restored',
    )
    assert record.interrupts == []
    assert h.cloned_at == [START + datetime.timedelta(minutes=5)]


def test_a_run_whose_turn_ended_and_whose_worker_never_releases_it_is_stopped_uncollected_past_its_deadline(
    tmp_path: pathlib.Path,
) -> None:
    """The worker died after the turn's end, and no other takes the lease although the starts are not given up.

    The web tier finds nothing to stop.
    """
    h = harness(KICKOFF, WORKING, (5, dataclasses.replace(ANSWERED, lease=scripted.EXPIRED, starts_given_up=False)))
    h.app.unstored_interrupts = 1_000
    record = h.execute(tmp_path)
    assert (_ending(record), record.interrupts, h.cloned_at) == (runner.INTERRUPT_UNANSWERED, [], [])
    assert record.stopped


def test_a_run_whose_kickoff_no_worker_has_taken_yet_is_watched_and_not_collected(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, (30, scripted.AT_WORK), (40, ANSWERED))
    record = h.execute(tmp_path)
    assert (_ending(record), h.cloned_at) == ('ended', [START + datetime.timedelta(minutes=40)])


def test_a_collected_run_holds_the_entries_of_the_coordinator_s_conversation_and_of_each_sub_agent_s(
    tmp_path: pathlib.Path,
) -> None:
    h = harness(KICKOFF, WORKING, REVIEWING, (41, ANSWERED))
    h.execute(tmp_path)
    assert {path.name for path in (tmp_path / runner.CONVERSATIONS_DIR).iterdir()} == {'coordinator.jsonl', '7.jsonl'}
    assert _entry_ids(tmp_path, 'coordinator') == [1, 2, 5, 6]
    assert _entry_ids(tmp_path, '7') == [3, 4]
    assert {name: len(entries) for name, entries in runner.collected_entries(tmp_path).items()} == {
        'coordinator': 4,
        '7': 2,
    }


def test_a_conversation_longer_than_one_reply_is_collected_whole(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (41, ANSWERED))
    h.session.page_size = 1
    h.execute(tmp_path)
    assert _entry_ids(tmp_path, 'coordinator') == [1, 2, 5, 6]


def test_the_watch_reads_the_coordinator_s_conversation_from_its_start_once_and_then_from_where_its_last_read_stopped(
    tmp_path: pathlib.Path,
) -> None:
    """The run is read every minute for 41 minutes. The collection reads the conversation from its start once more."""
    h = harness((0, scripted.AT_WORK), REVIEWING, (41, ANSWERED))
    h.execute(tmp_path)
    assert h.session.reads.count((None, None)) == 2


def test_the_watch_reads_a_sub_agent_s_conversation_once_the_run_has_ended_and_not_before(
    tmp_path: pathlib.Path,
) -> None:
    """The reviewer works from minute 5 to 41. The watch reads where it stopped, and the collection reads it whole."""
    h = harness((0, scripted.AT_WORK), REVIEWING, (41, ANSWERED))
    h.execute(tmp_path)
    assert [read for read in h.session.reads if read[0] == scripted.REVIEWER] == [
        (scripted.REVIEWER, None),
        (scripted.REVIEWER, None),
    ]


def test_an_entry_is_written_as_it_is_stored(tmp_path: pathlib.Path) -> None:
    answer = scripted.response(2, 'A caf\N{LATIN SMALL LETTER E WITH ACUTE}, a null \x00 and a lone \ud83d.')
    stored = scripted.answered(scripted.user(1, 'Classify the variant.'), answer)
    h = harness(KICKOFF, (10, stored))
    h.session.model_id = 'model-a'
    h.execute(tmp_path)
    [_, written] = runner.collected_entries(tmp_path)['coordinator']
    assert written == {**answer, 'model': [{'model': 'model-a', **answer['model'][0]}]}  # pyright: ignore[reportIndexIssue]


def test_the_index_of_a_collected_run_holds_each_conversation_s_settings_live_state_and_submissions(
    tmp_path: pathlib.Path,
) -> None:
    kickoff = {
        'id': 51,
        'conversationId': 1,
        'type': 'input',
        'status': 'done',
        'requestId': 'web:kickoff',
        'entry': 1,
        'answer': 6,
    }
    brief = {'id': 52, 'conversationId': 7, 'type': 'input', 'status': 'unanswered', 'entry': 3, 'reason': 'no_model'}
    reviewer = dataclasses.replace(
        ANSWERED.sub_agents[0],
        live_state=scripted.run_failure('no_model', 'Model anthropic/model-c is not available', inputs=[52]),
        submissions=(brief,),
    )
    h = harness(KICKOFF, WORKING, (41, dataclasses.replace(ANSWERED, submissions=(kickoff,), sub_agents=(reviewer,))))
    h.session.model_id, h.session.effort = 'model-a', 'xhigh'
    h.execute(tmp_path)
    index = rounds.read_json(tmp_path / runner.CONVERSATIONS)
    assert index is not None
    settings = {'model': {'provider': 'anthropic', 'modelId': 'model-a'}, 'thinkingLevel': 'xhigh'}
    assert index['conversations'] == [
        {
            'conversation': 'coordinator',
            'entries': 'conversations/coordinator.jsonl',
            'settings': settings,
            'live_state': {},
            'submissions': [kickoff],
        },
        {
            'conversation': '7',
            'entries': 'conversations/7.jsonl',
            'settings': settings,
            'live_state': {
                'runFailure': {
                    'taskId': 5,
                    'inputs': [52],
                    'reason': 'no_model',
                    'detail': 'Model anthropic/model-c is not available',
                }
            },
            'submissions': [brief],
        },
    ]


def test_the_provenance_of_a_run_is_the_builds_of_its_session_and_what_each_conversation_asks_for(
    tmp_path: pathlib.Path,
) -> None:
    h = harness(KICKOFF, WORKING, REVIEWING, (41, ANSWERED))
    h.session.model_id, h.session.effort = 'model-a', 'xhigh'
    h.session.builds = [
        scripted.build('commit-a', since=START, library_version='1.8.0', skills={'svcv4': 'digest-a'}),
        scripted.build(
            'commit-b',
            since=START + datetime.timedelta(minutes=20),
            library_version='1.8.0',
            skills={'svcv4': 'digest-b'},
        ),
    ]
    record = h.execute(tmp_path)
    assert record.provenance == provenance.Provenance(
        conversations=(
            provenance.Settings(conversation='coordinator', provider='anthropic', model_id='model-a', effort='xhigh'),
            provenance.Settings(conversation='7', provider='anthropic', model_id='model-a', effort='xhigh'),
        ),
        builds=(
            provenance.Build(
                since='2026-10-05T09:00:00+00:00',
                image_commit='commit-a',
                library_version='1.8.0',
                skills=(provenance.Skill('svcv4', 'digest-a'),),
            ),
            provenance.Build(
                since='2026-10-05T09:20:00+00:00',
                image_commit='commit-b',
                library_version='1.8.0',
                skills=(provenance.Skill('svcv4', 'digest-b'),),
            ),
        ),
    )


def test_the_provenance_of_a_collected_run_is_read_back_from_its_record(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, REVIEWING, (41, ANSWERED))
    h.session.builds = [scripted.build('commit-a', skills={'svcv4': 'digest-a'})]
    collected = h.execute(tmp_path)
    record = runner.load(tmp_path)
    assert record is not None
    assert record.provenance is not None
    assert record.provenance == collected.provenance
    assert [build.image_commit for build in record.provenance.builds] == ['commit-a']


@pytest.mark.parametrize(
    ('recorded', 'reason'),
    [
        ({'conversations': []}, 'has no `builds`'),
        (
            {
                'conversations': [],
                'builds': [{'since': '2026-10-05T09:00:00+00:00', 'image_commit': 'commit-a', 'skills': []}],
            },
            'has no `library_version`',
        ),
        (
            {
                'conversations': [
                    {'conversation': 'coordinator', 'provider': 'anthropic', 'model_id': 'model-a', 'effort': 'high'}
                ],
                'builds': [],
            },
            'has a conversation, and no build is recorded',
        ),
    ],
    ids=['collected before builds were recorded', 'a build without its library version', 'a conversation and no build'],
)
def test_a_run_record_whose_provenance_lacks_a_build_s_fields_is_refused(
    tmp_path: pathlib.Path, recorded: dict[str, object], reason: str
) -> None:
    h = harness(KICKOFF, WORKING, (41, ANSWERED))
    h.execute(tmp_path)
    record = rounds.read_json(tmp_path / runner.RUN_RECORD)
    assert record is not None
    rounds.write_json(tmp_path / runner.RUN_RECORD, {**record, 'provenance': recorded})
    with pytest.raises(rounds.RoundError, match=reason):
        runner.load(tmp_path)


def test_a_run_record_whose_ending_predates_the_state_of_the_agent_s_turn_is_refused(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (41, ANSWERED))
    h.execute(tmp_path)
    record = rounds.read_json(tmp_path / runner.RUN_RECORD)
    assert record is not None
    ending = record['ending']
    assert isinstance(ending, dict)
    without_the_turn = {key: value for key, value in ending.items() if key != 'agent_turn'}
    rounds.write_json(tmp_path / runner.RUN_RECORD, {**record, 'ending': without_the_turn})
    with pytest.raises(
        rounds.RoundError, match=r"written before a run's ending held the state of the agent's turn.*cannot read it"
    ):
        runner.load(tmp_path)


def test_a_run_whose_conversations_ask_for_another_model_than_its_create_reply_stated_is_reported(
    tmp_path: pathlib.Path,
) -> None:
    h = harness(KICKOFF, WORKING, (41, ANSWERED))
    h.app.applied = workbench_pb2.CreateAnalysisResponse(model_id='model-a')
    h.session.model_id = 'model-b'
    record = h.execute(tmp_path)
    assert record.collected_at is not None
    assert record.model_disagreement is not None
    assert "states the model 'model-a', and coordinator asks for 'model-b'" in record.model_disagreement


def test_a_run_whose_conversations_ask_for_the_model_of_its_create_reply_reports_no_disagreement(
    tmp_path: pathlib.Path,
) -> None:
    h = harness(KICKOFF, WORKING, (41, ANSWERED))
    h.app.applied = workbench_pb2.CreateAnalysisResponse(model_id='model-a')
    h.session.model_id = 'model-a'
    assert h.execute(tmp_path).model_disagreement is None


def test_a_model_request_that_failed_in_a_sub_agent_s_conversation_is_reported_and_does_not_decide_the_run(
    tmp_path: pathlib.Path,
) -> None:
    refused = scripted.response(4, '', stop_reason='error', conversation=7, error='529 overloaded')
    reviewer = scripted.SubAgent('7', (scripted.user(3, 'Read the draft.', conversation=7), refused), scripted.NO_RUN)
    h = harness(KICKOFF, WORKING, (41, dataclasses.replace(ANSWERED, sub_agents=(reviewer,))))
    record = h.execute(tmp_path)
    assert _ending(record) == 'ended'
    assert record.errors == [{'conversation': '7', 'entry': 4, 'error': '529 overloaded'}]


def test_a_last_push_that_failed_is_recorded_with_the_collected_run(tmp_path: pathlib.Path) -> None:
    unsaved = dataclasses.replace(ANSWERED, last_outcome=(_Outcome.KIND_WORKSPACE_NOT_SAVED, 'the push was refused'))
    h = harness(KICKOFF, WORKING, (41, unsaved))
    record = h.execute(tmp_path)
    assert record.ending is not None
    assert (record.ending.workspace_not_saved, record.collected_at is not None) == ('the push was refused', True)


def test_a_last_push_that_failed_is_recorded_with_a_run_whose_clone_then_fails(tmp_path: pathlib.Path) -> None:
    unsaved = dataclasses.replace(ANSWERED, last_outcome=(_Outcome.KIND_WORKSPACE_NOT_SAVED, 'the push was refused'))
    h = harness(KICKOFF, WORKING, (41, unsaved))
    h.clone_fails = True
    record = h.execute(tmp_path)
    assert record.ending is not None
    assert (record.ending.workspace_not_saved, record.collection_error) == ('the push was refused', 'git clone failed')


def test_a_run_whose_last_push_was_made_records_no_unsaved_workspace(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (41, ANSWERED))
    record = h.execute(tmp_path)
    assert record.ending is not None
    assert record.ending.workspace_not_saved is None


def test_a_thread_whose_id_cannot_name_a_file_fails_the_collection_loudly(tmp_path: pathlib.Path) -> None:
    reviewer = scripted.SubAgent('../7', (scripted.user(3, 'Read the draft.', conversation=7),), scripted.NO_RUN)
    h = harness(KICKOFF, WORKING, (10, dataclasses.replace(ANSWERED, sub_agents=(reviewer,))))
    with pytest.raises(runner.RunError, match='lists a thread whose id cannot name a file'):
        h.execute(tmp_path)


def test_a_run_set_going_again_while_it_is_collected_is_watched_to_its_next_end_and_collected_whole(
    tmp_path: pathlib.Path,
) -> None:
    """The worker releases the Analysis at 10, and a message that arrives during the clone starts another run."""
    first_answer = scripted.answered(scripted.user(1, 'Classify the variant.'), scripted.response(2, 'Done.'))
    going_again = dataclasses.replace(
        first_answer,
        turn=scripted.GOING,
        lease=scripted.LIVE,
        entries=(*first_answer.entries, scripted.user(8, 'One more thing.')),
        live_state=scripted.RUN_GOING,
    )
    second_answer = dataclasses.replace(
        first_answer, entries=(*going_again.entries, scripted.response(9, 'Done again.'))
    )
    h = harness(KICKOFF, WORKING, (10, first_answer), (11, going_again), (20, second_answer))
    h.clone_takes = datetime.timedelta(minutes=2)
    record = h.execute(tmp_path)
    assert h.cloned_at == [START + datetime.timedelta(minutes=10), START + datetime.timedelta(minutes=20)]
    assert record.ending is not None
    assert record.ending.observed_at == (START + datetime.timedelta(minutes=20)).isoformat()
    assert _entry_ids(tmp_path, 'coordinator') == [1, 2, 8, 9]


def test_a_run_that_went_on_and_ended_again_while_it_was_cloned_is_cloned_again_for_its_later_end(
    tmp_path: pathlib.Path,
) -> None:
    """The clone of minute 10 takes two minutes. By then a second run has come and gone, and pushed after that clone."""
    first_answer = scripted.answered(scripted.user(1, 'Classify the variant.'), scripted.response(2, 'Done.'))
    going_again = dataclasses.replace(
        first_answer,
        turn=scripted.GOING,
        lease=scripted.LIVE,
        entries=(*first_answer.entries, scripted.user(8, 'One more thing.')),
        live_state=scripted.RUN_GOING,
    )
    second_answer = dataclasses.replace(
        first_answer, entries=(*going_again.entries, scripted.response(9, 'Done again.'))
    )
    h = harness(KICKOFF, WORKING, (10, first_answer), (11, going_again), (12, second_answer))
    h.clone_takes = datetime.timedelta(minutes=2)
    record = h.execute(tmp_path)
    assert h.cloned_at == [START + datetime.timedelta(minutes=10), START + datetime.timedelta(minutes=13)]
    assert record.ending is not None
    assert record.ending.observed_at == (START + datetime.timedelta(minutes=13)).isoformat()
    assert _entry_ids(tmp_path, 'coordinator') == [1, 2, 8, 9]


def test_a_run_with_a_message_that_arrived_while_it_was_cloned_is_not_collected_before_that_message_s_run_ends(
    tmp_path: pathlib.Path,
) -> None:
    """At minute 11 the message is stored and no worker has taken it: the turn is going, and no entry is new yet."""
    first_answer = scripted.answered(scripted.user(1, 'Classify the variant.'), scripted.response(2, 'Done.'))
    second_answer = dataclasses.replace(
        first_answer,
        entries=(*first_answer.entries, scripted.user(8, 'One more thing.'), scripted.response(9, 'Done again.')),
    )
    waiting = dataclasses.replace(first_answer, turn=scripted.GOING)
    h = harness(KICKOFF, WORKING, (10, first_answer), (11, waiting), (20, second_answer))
    h.clone_takes = datetime.timedelta(minutes=1)
    h.execute(tmp_path)
    assert h.cloned_at == [START + datetime.timedelta(minutes=10), START + datetime.timedelta(minutes=20)]
    assert _entry_ids(tmp_path, 'coordinator') == [1, 2, 8, 9]


def test_a_run_found_going_again_at_every_collection_fails_the_pass_and_stays_uncollected(
    tmp_path: pathlib.Path,
) -> None:
    """Every three minutes the run ends, and a minute later, while it is cloned, it is going again."""
    ended = scripted.answered(scripted.user(1, 'Classify the variant.'), scripted.response(2, 'Done.'))
    going = dataclasses.replace(ended, turn=scripted.GOING, lease=scripted.LIVE, live_state=scripted.RUN_GOING)
    script = [moment for start in range(10, 40, 3) for moment in ((start, ended), (start + 1, going))]
    h = harness(KICKOFF, WORKING, *script)
    h.clone_takes = datetime.timedelta(minutes=1)
    with pytest.raises(runner.RunError, match='found to have gone on by the time it was collected, 5 times'):
        h.execute(tmp_path)
    record = runner.load(tmp_path)
    assert record is not None
    assert (record.ending, record.collected_at, len(h.cloned_at)) == (None, None, 5)
    assert not (tmp_path / runner.CONVERSATIONS).exists()
    assert not (tmp_path / runner.REPOSITORY).exists()


def test_a_run_past_its_deadline_is_interrupted_once_and_still_collected(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING)
    record = h.execute(tmp_path)
    assert len(h.app.interrupted) == 1
    assert h.app.interrupted[0] >= START + TIMING.deadline
    assert len(record.interrupts) == 1
    assert _ending(record) == 'interrupted'
    assert record.collected_at is not None


def test_a_run_that_ends_before_its_deadline_is_not_interrupted(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (59, ANSWERED))
    h.execute(tmp_path)
    assert h.app.interrupted == []


@pytest.mark.parametrize(
    ('stored', 'reason', 'detail'),
    [
        (scripted.failed('model_error', '529 overloaded'), 'model_error', '529 overloaded'),
        (
            scripted.Stored(
                turn=scripted.NEVER_STARTED_TURN,
                lease=scripted.NOT_GRANTED,
                last_outcome=(_Outcome.KIND_START_FAILED, 'the workspace could not be restored'),
            ),
            state.START_GIVEN_UP,
            'the workspace could not be restored',
        ),
        (
            dataclasses.replace(
                scripted.AT_WORK,
                turn=scripted.STARTS_GIVEN_UP_TURN,
                lease=scripted.EXPIRED,
            ),
            state.START_GIVEN_UP,
            None,
        ),
        (
            scripted.Stored(
                turn=scripted.kickoff_failed_turn('the model model-c is not offered'),
                lease=scripted.LIVE,
            ),
            state.KICKOFF_FAILED,
            'the model model-c is not offered',
        ),
    ],
    ids=[
        'the model request kept failing',
        'the start was given up before a worker took the kickoff, and no lease was ever released',
        'the start was given up after a worker died in a run, and its lease is never released',
        'the kickoff failed, and the worker that refused it still holds the lease',
    ],
)
def test_a_run_that_failed_is_recorded_with_its_reason_and_collected(
    tmp_path: pathlib.Path, stored: scripted.Stored, reason: str, detail: str | None
) -> None:
    h = harness(KICKOFF, (10, stored))
    record = h.execute(tmp_path)
    assert record.ending is not None
    assert (record.ending.kind, record.ending.reason, record.ending.detail) == ('failed', reason, detail)
    assert record.interrupts == []
    assert h.cloned_at == [START + datetime.timedelta(minutes=10)]
    assert record.collected_at is not None


def test_the_record_of_a_collected_run_holds_the_state_of_the_agent_s_turn_that_its_end_was_read_from(
    tmp_path: pathlib.Path,
) -> None:
    h = harness(KICKOFF, (10, scripted.failed('model_error', '529 overloaded')))
    h.execute(tmp_path)
    record = runner.load(tmp_path)
    assert record is not None
    assert record.ending is not None
    assert record.ending.agent_turn == {'failed': {'run_failed': {'reason': 'model_error', 'detail': '529 overloaded'}}}


def test_an_interrupt_at_the_deadline_that_the_web_tier_stored_nothing_for_is_not_recorded(
    tmp_path: pathlib.Path,
) -> None:
    # The run ends a minute after the deadline by itself. The web tier already finds nothing to stop at the deadline.
    h = harness(KICKOFF, WORKING, (61, ANSWERED))
    h.app.unstored_interrupts = 1
    record = h.execute(tmp_path)
    assert h.app.interrupted == [START + TIMING.deadline]
    assert record.interrupts == []
    assert _ending(record) == 'ended'
    assert record.collected_at is not None


def test_an_unanswered_interrupt_is_sent_again(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, REVIEWING)
    h.app.ignored_interrupts = 1
    record = h.execute(tmp_path)
    assert len(record.interrupts) == 2
    assert record.collected_at is not None


def test_an_interrupt_that_never_ends_the_run_stops_the_run_uncollected(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, REVIEWING)
    h.app.ignored_interrupts = 1_000
    record = h.execute(tmp_path)
    assert _ending(record) == runner.INTERRUPT_UNANSWERED
    assert 1 < len(record.interrupts) == len(h.app.interrupted) < 10
    assert record.stopped
    assert h.cloned_at == []


# The turn ended and the worker released the Analysis, and a start that failed afterwards replaced what the
# release had recorded of its push.
_START_FAILED_AFTER_THE_RELEASE = dataclasses.replace(
    scripted.AT_WORK,
    turn=scripted.ANSWERED_TURN,
    lease=scripted.RELEASED,
    last_outcome=(workbench_rpc_pb2.StoredSessionState.WorkerOutcome.KIND_START_FAILED, 'a short outage'),
)


def test_a_state_the_harness_does_not_model_stops_the_deciding_and_the_deadline_still_interrupts(
    tmp_path: pathlib.Path,
) -> None:
    h = harness(KICKOFF, WORKING, (3, _START_FAILED_AFTER_THE_RELEASE))
    record = h.execute(tmp_path)
    assert record.stopped
    assert record.ending is not None
    assert record.ending.kind == 'unmodelled'
    assert record.ending.detail is not None
    assert 'KIND_START_FAILED' in record.ending.detail
    assert len(h.app.interrupted) == 1
    assert h.app.interrupted[0] >= START + TIMING.deadline
    assert record.collected_at is None


def test_a_state_this_build_cannot_read_fails_the_run_at_once_and_leaves_it_uninterrupted(
    tmp_path: pathlib.Path,
) -> None:
    """A lease state of a newer contract, which no later read of this build reads."""
    of_a_newer_contract = dataclasses.replace(scripted.AT_WORK, turn=scripted.ANSWERED_TURN, lease=9)
    h = harness(KICKOFF, WORKING, (3, of_a_newer_contract))
    with pytest.raises(runner.RunError, match=r'an_1 cannot be watched by this build: .*does not read: 9'):
        h.execute(tmp_path)
    record = runner.load(tmp_path)
    assert record is not None
    assert (record.ending, h.app.interrupted) == (None, [])
    assert h.clock.now() < START + TIMING.deadline
    assert record.failure is not None
    assert 'does not read: 9' in record.failure


def test_a_stored_document_the_harness_cannot_read_stops_the_deciding_and_the_deadline_still_interrupts(
    tmp_path: pathlib.Path,
) -> None:
    h = harness(KICKOFF, WORKING)
    h.session.live_state_text = '{"run": '
    record = h.execute(tmp_path)
    assert record.stopped
    assert record.ending is not None
    assert (record.ending.kind, record.ending.reason) == ('unmodelled', 'stored_state_unreadable')
    assert len(h.app.interrupted) == 1
    assert h.app.interrupted[0] >= START + TIMING.deadline
    assert record.collected_at is None


def test_a_state_the_harness_does_not_model_that_passes_leaves_the_run_to_its_end(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, (3, _START_FAILED_AFTER_THE_RELEASE), (20, scripted.AT_WORK), (30, ANSWERED))
    record = h.execute(tmp_path)
    assert (_ending(record), h.app.interrupted) == ('ended', [])
    assert record.collected_at is not None


def test_a_stopped_run_is_read_again_on_the_next_pass(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, REVIEWING)
    h.app.ignored_interrupts = 1_000
    first = h.execute(tmp_path)
    h.session.end_after_interrupt()
    h.clock.sleep(datetime.timedelta(minutes=2).total_seconds())
    record = h.execute(tmp_path)
    assert len(record.interrupts) == len(first.interrupts)
    assert (record.stopped, record.collected_at is not None) == (False, True)


def test_a_web_tier_that_is_briefly_unreachable_is_read_again_and_each_failure_logged(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, REVIEWING)
    h.session.unreachable_reads = 3
    h.app.unreachable_interrupts = 2
    record = h.execute(tmp_path)
    assert record.collected_at is not None
    assert len(record.interrupts) == 1
    assert sum('in a row' in line for line in h.logged) == 5


def test_an_interrupt_whose_answer_is_lost_is_sent_again_under_the_same_request_id_and_recorded_once(
    tmp_path: pathlib.Path,
) -> None:
    """The scripted worker takes the interrupt within one poll interval, so the repeat meets a run that has stopped."""
    h = harness(KICKOFF, WORKING)
    h.app.lost_interrupt_answers = 1

    record = h.execute(tmp_path)

    assert h.app.interrupt_request_ids == ['interrupt-1', 'interrupt-1']
    assert h.app.interrupted == [START + TIMING.deadline]
    assert record.interrupts == [(START + TIMING.deadline).isoformat()]
    assert _ending(record) == 'interrupted'
    assert record.unanswered_interrupt is None


def test_an_interrupt_is_in_the_record_before_it_is_sent_and_a_later_pass_sends_it_under_the_same_request_id(
    tmp_path: pathlib.Path,
) -> None:
    h = harness(KICKOFF, WORKING)
    h.app.unreachable_interrupts = 11
    with pytest.raises(runner.RunError, match='the interrupt failed 11 times in a row'):
        h.execute(tmp_path)
    failed = runner.load(tmp_path)
    assert failed is not None
    assert failed.unanswered_interrupt == runner.SentInterrupt(
        request_id='interrupt-1', sent_at=(START + TIMING.deadline).isoformat()
    )

    record = h.execute(tmp_path)

    assert set(h.app.interrupt_request_ids) == {'interrupt-1'}
    assert record.interrupts == [(START + TIMING.deadline).isoformat()]
    assert record.unanswered_interrupt is None


def test_an_interrupt_that_the_web_tier_stored_nothing_for_leaves_none_unanswered_in_the_record(
    tmp_path: pathlib.Path,
) -> None:
    h = harness(KICKOFF, WORKING, (61, ANSWERED))
    h.app.unstored_interrupts = 1

    record = h.execute(tmp_path)

    assert (record.interrupts, record.unanswered_interrupt) == ([], None)


def test_an_interrupt_that_always_fails_ends_the_watch_while_reads_succeed(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, REVIEWING)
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
    h = harness(KICKOFF, WORKING, REVIEWING)
    h.app.list_fails_once_created = True
    with pytest.raises(UnreachableError):
        h.execute(tmp_path)
    h.app.list_fails_once_created = False
    h.clock.sleep(datetime.timedelta(hours=3).total_seconds())
    record = h.execute(tmp_path)
    assert _ending(record) == runner.INTERRUPT_UNANSWERED
    assert h.cloned_at == []


def test_a_web_tier_that_stays_unreachable_fails_the_run_and_the_failure_is_recorded(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, REVIEWING)
    h.session.unreachable_reads = 1_000
    with pytest.raises(runner.RunError, match='failed 11 times in a row'):
        h.execute(tmp_path)
    record = runner.load(tmp_path)
    assert record is not None
    assert record.failure is not None
    assert 'reading the stored state failed 11 times in a row' in record.failure


def test_a_create_whose_answer_was_lost_is_found_rather_than_sent_again(tmp_path: pathlib.Path) -> None:
    """The match is by the Analyses listed before the create, so the app's clock does not enter it."""
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    assert (record.created.analysis_id, record.session_id, record.failure) == (
        'an_1',
        'ths_00000000000000000000000000000001',
        None,
    )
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
    h.app.list_fails_once_created = True
    with pytest.raises(UnreachableError):
        h.execute(tmp_path)
    h.app.list_fails_once_created = False
    record = h.execute(tmp_path)
    assert h.app.created == 1
    assert (record.session_id, record.collected_at is not None) == ('ths_00000000000000000000000000000001', True)


def _scope_of(*family_ids: str) -> workbench_pb2.CreateAnalysisResponse:
    """A create reply that states the data scope listing `family_ids`, and nothing of a ClinVar mask."""
    return workbench_pb2.CreateAnalysisResponse(data_scope=workbench_pb2.DataScope(family_ids=family_ids))


def _empty_scope_and_empty_mask() -> workbench_pb2.CreateAnalysisResponse:
    applied = _scope_of()
    applied.clinvar_mask_size.SetInParent()
    return applied


def test_what_the_create_reply_says_was_applied_is_recorded_with_the_run(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
    record = h.execute(tmp_path)
    assert record.created is not None
    assert record.created.applied == {}
    assert record.created.reply() is not None


def test_a_run_found_after_its_answer_was_lost_records_no_reply(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
    h.app.applied = _scope_of('f-1')
    request = dataclasses.replace(REQUEST, refuses=_refuses_a_listed_family)
    with pytest.raises(
        runner.RefusedReplyError, match='Its session ths_00000000000000000000000000000001 was interrupted'
    ):
        runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    with pytest.raises(
        runner.RefusedReplyError, match='Its session ths_00000000000000000000000000000001 was interrupted at '
    ):
        runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    record = runner.load(tmp_path)
    assert record is not None
    assert (record.session_id, len(record.interrupts), h.app.interrupted) == (
        'ths_00000000000000000000000000000001',
        1,
        [START],
    )


def test_an_interrupt_of_a_refused_run_that_the_web_tier_stored_nothing_for_is_not_recorded(
    tmp_path: pathlib.Path,
) -> None:
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
    h.app.applied = _scope_of('f-1')
    h.app.unstored_interrupts = 1
    request = dataclasses.replace(REQUEST, refuses=_refuses_a_listed_family)
    with pytest.raises(runner.RefusedReplyError, match='had nothing running to interrupt'):
        runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    record = runner.load(tmp_path)
    assert record is not None
    assert (record.interrupts, len(h.app.interrupted)) == ([], 1)


def test_an_interrupt_of_a_refused_run_that_fails_is_sent_on_the_next_pass(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
    h.app.applied = _empty_scope_and_empty_mask()
    request = dataclasses.replace(REQUEST, refuses=_refuses_a_listed_family)
    record = runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    assert record.collected_at is not None


def test_a_run_whose_reply_was_lost_goes_on_and_says_that_nothing_was_held_to_it(tmp_path: pathlib.Path) -> None:
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
    h.app = _OtherInputs(h.session)
    with pytest.raises(runner.RunError, match='Its session ths_00000000000000000000000000000001 was interrupted'):
        h.execute(tmp_path)
    with pytest.raises(runner.RunError, match='Its session ths_00000000000000000000000000000001 was interrupted at '):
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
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
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
    h.app = _DropsALeadingMark(h.session)
    request = _stating('\N{BYTE ORDER MARK}proband_narrative: tall')
    with pytest.raises(runner.RunError, match='no create request was sent'):
        runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    assert (h.app.created, h.app.interrupted) == (0, [])


def test_a_byte_order_mark_past_the_start_of_a_string_input_is_sent_as_stated(tmp_path: pathlib.Path) -> None:
    """Only one at the start is dropped, so the Analysis is listed with the inputs the request stated."""
    h = harness(KICKOFF, WORKING, (10, ANSWERED))
    h.app = _DropsALeadingMark(h.session)
    request = _stating('proband_narrative: \N{BYTE ORDER MARK}tall')
    record = runner.execute(request, tmp_path, timing=TIMING, deps=h.deps())
    assert record.collected_at is not None
    stored = h.app.analyses[-1].inputs.variant_classification.clinical_context
    assert stored == 'proband_narrative: \N{BYTE ORDER MARK}tall'


@pytest.mark.parametrize('deadline', [datetime.timedelta(0), datetime.timedelta(minutes=-1)], ids=['none', 'negative'])
def test_a_deadline_that_is_not_positive_is_refused(deadline: datetime.timedelta) -> None:
    with pytest.raises(ValueError, match='the deadline and the poll interval are positive'):
        runner.Timing(deadline=deadline, poll_every=TIMING.poll_every)
