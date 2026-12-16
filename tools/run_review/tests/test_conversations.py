"""Reading one conversation through the web app, reply by reply."""

from __future__ import annotations

import dataclasses

import pytest

from themis.workbench.rpc import workbench_pb2 as workbench_rpc_pb2
from tools.run_review.run import conversations


@dataclasses.dataclass
class _Replies:
    """A web app that answers each read with the reply scripted for its cursor, and fails on any other read."""

    by_cursor: dict[int | None, workbench_rpc_pb2.StoredConversation]
    asked: list[tuple[str, str | None, int | None]] = dataclasses.field(default_factory=list)

    def read_stored_conversation(
        self, analysis_id: str, thread_id: str | None, cursor: int | None
    ) -> workbench_rpc_pb2.StoredConversation:
        self.asked.append((analysis_id, thread_id, cursor))
        if cursor not in self.by_cursor:
            pytest.fail(f'a read from the cursor {cursor}, which no reply gave')
        return self.by_cursor[cursor]


def _reply(
    *entry_ids: int, cursor: int | None, more_entries: bool = False, settings: str | None = None
) -> workbench_rpc_pb2.StoredConversation:
    return workbench_rpc_pb2.StoredConversation(
        entries=[f'{{"id": {entry_id}, "kind": "pi.user"}}' for entry_id in entry_ids],
        cursor=cursor,
        more_entries=more_entries,
        settings=settings,
        live_state='{}',
        session=workbench_rpc_pb2.StoredSessionState(),
    )


def test_a_read_goes_on_from_each_reply_s_cursor_until_a_reply_says_that_no_entry_is_left() -> None:
    web = _Replies(
        {
            None: _reply(101, 102, cursor=102, more_entries=True),
            102: _reply(105, cursor=105, more_entries=True),
            105: _reply(109, cursor=109),
        }
    )
    read = conversations.read(web, 'an_1', '7', None)
    assert [entry['id'] for entry in read.entries] == [101, 102, 105, 109]
    assert read.cursor == 109
    assert web.asked == [('an_1', '7', None), ('an_1', '7', 102), ('an_1', '7', 105)]


def test_a_read_from_a_cursor_with_no_newer_entry_keeps_the_cursor() -> None:
    read = conversations.read(_Replies({109: _reply(cursor=109)}), 'an_1', None, 109)
    assert (read.entries, read.cursor) == ((), 109)


def test_a_conversation_without_an_entry_has_no_cursor_and_no_documents_that_were_not_sent() -> None:
    not_granted = workbench_rpc_pb2.StoredSessionState.LEASE_STATE_NOT_GRANTED
    empty = workbench_rpc_pb2.StoredConversation(session=workbench_rpc_pb2.StoredSessionState(lease_state=not_granted))
    read = conversations.read(_Replies({None: empty}), 'an_1', None, None)
    assert (read.cursor, read.settings, read.live_state) == (None, None, None)
    assert read.session.lease_state == not_granted


def test_the_agent_s_turn_is_that_of_the_last_reply() -> None:
    turns = workbench_rpc_pb2.AgentTurn
    first = _reply(101, cursor=101, more_entries=True)
    first.agent_turn.going.SetInParent()
    last = _reply(102, cursor=102)
    last.agent_turn.answered.SetInParent()
    read = conversations.read(_Replies({None: first, 101: last}), 'an_1', None, None)
    assert read.agent_turn == turns(answered=turns.Answered())


def test_a_reply_that_states_no_turn_of_the_agent_is_read_as_stating_none() -> None:
    """The reply for a sub-agent's conversation states none."""
    read = conversations.read(_Replies({None: _reply(101, cursor=101)}), 'an_1', '7', None)
    assert read.agent_turn is None


def test_the_documents_and_the_threads_are_those_of_the_last_reply() -> None:
    first = _reply(101, cursor=101, more_entries=True, settings='{"thinkingLevel": "low"}')
    last = _reply(102, cursor=102, settings='{"thinkingLevel": "high"}')
    last.thread_ids.append('7')
    read = conversations.read(_Replies({None: first, 101: last}), 'an_1', None, None)
    assert (read.settings, read.thread_ids) == ({'thinkingLevel': 'high'}, ('7',))


@pytest.mark.parametrize(
    ('asked_from', 'reply'),
    [
        (None, _reply(cursor=None, more_entries=True)),
        (None, workbench_rpc_pb2.StoredConversation(entries=['{"id": 101}'], more_entries=True)),
        (101, _reply(102, cursor=101, more_entries=True)),
    ],
    ids=['no entry and no cursor', 'entries and no cursor', 'the cursor it was asked from'],
)
def test_a_reply_that_says_more_entries_are_stored_and_gives_no_cursor_past_its_request_s_is_refused(
    asked_from: int | None, reply: workbench_rpc_pb2.StoredConversation
) -> None:
    web = _Replies({asked_from: reply})
    with pytest.raises(conversations.StoredFormError, match='reading on would not advance'):
        conversations.read(web, 'an_1', None, asked_from)
    assert len(web.asked) == 1


def test_a_read_that_keeps_no_entries_goes_through_the_pages_and_looks_at_no_record() -> None:
    first = workbench_rpc_pb2.StoredConversation(entries=['{"id": 101'], cursor=101, more_entries=True)
    last = workbench_rpc_pb2.StoredConversation(entries=['[102]'], cursor=102, live_state='{"run": {}}')
    read = conversations.read(_Replies({None: first, 101: last}), 'an_1', None, None, keep_entries=False)
    assert (read.entries, read.records, read.cursor, read.live_state) == ((), (), 102, {'run': {}})


def test_a_live_state_that_is_no_json_object_is_refused() -> None:
    reply = workbench_rpc_pb2.StoredConversation(live_state='{"run": ')
    with pytest.raises(conversations.StoredFormError, match='the live state is not JSON'):
        conversations.read(_Replies({None: reply}), 'an_1', None, None, keep_entries=False)


def test_the_submissions_are_those_of_the_last_reply_each_with_its_record_whole() -> None:
    """The second is the input of an orphaned run, as the library settles it: with why the task could not run."""
    first = _reply(101, cursor=101, more_entries=True)
    first.submissions.append('{"id": 51, "type": "input", "status": "placed", "entry": 101}')
    last = _reply(102, cursor=102)
    last.submissions.append(
        '{"id": 51, "type": "input", "status": "done", "entry": 101, "answer": 102, "requestId": "web:kickoff"}'
    )
    last.submissions.append(
        '{"id": 53, "type": "input", "status": "unanswered", "entry": 104, "reason": "missing_task"}'
    )
    last.submissions.append('{"id": 60, "type": "continue", "status": "done", "answer": 107}')
    read = conversations.read(_Replies({None: first, 101: last}), 'an_1', None, None)
    assert read.submissions == (
        {'id': 51, 'type': 'input', 'status': 'done', 'entry': 101, 'answer': 102, 'requestId': 'web:kickoff'},
        {'id': 53, 'type': 'input', 'status': 'unanswered', 'entry': 104, 'reason': 'missing_task'},
        {'id': 60, 'type': 'continue', 'status': 'done', 'answer': 107},
    )


@pytest.mark.parametrize(
    ('record', 'reason'),
    [('{"id": 51, "type": "input", "status": ', 'is not JSON'), ('[51]', 'is not a JSON object')],
    ids=['cut short', 'a list'],
)
def test_a_submission_record_that_is_no_json_object_is_refused(record: str, reason: str) -> None:
    reply = workbench_rpc_pb2.StoredConversation(live_state='{}', submissions=[record])
    with pytest.raises(conversations.StoredFormError, match=f'a submission record {reason}'):
        conversations.read(_Replies({None: reply}), 'an_1', None, None, keep_entries=False)


def test_a_record_is_written_in_the_text_it_was_stored_as() -> None:
    record = '{"id": 4, "cost": 1.50, "text": "caf\\u00e9, a null \\u0000 and a lone \\ud83d", "n": 1e999}'
    assert conversations.as_lines([record, '{"id": 5}']) == f'{record}\n{{"id": 5}}\n'.encode()


def test_a_record_stored_over_several_lines_is_written_on_one_and_reads_as_the_same_value() -> None:
    written = conversations.as_lines(['{"id": 4,\r\n "text": "one\\ntwo"}'])
    assert written.count(b'\n') == 1
    assert conversations.from_lines(written, 'a file') == [{'id': 4, 'text': 'one\ntwo'}]


@pytest.mark.parametrize(
    ('record', 'reason'),
    [('{"id": 101', 'is not JSON'), ('[101]', 'is not a JSON object')],
    ids=['cut short', 'a list'],
)
def test_an_entry_record_that_is_no_json_object_is_refused(record: str, reason: str) -> None:
    reply = workbench_rpc_pb2.StoredConversation(entries=[record], cursor=101)
    with pytest.raises(conversations.StoredFormError, match=f'an entry record {reason}'):
        conversations.read(_Replies({None: reply}), 'an_1', None, None)


def test_a_model_response_entry_without_a_message_is_refused() -> None:
    with pytest.raises(conversations.StoredFormError, match='entry 4 of 7 is a model response and holds no message'):
        list(conversations.model_responses('7', [{'id': 4, 'kind': 'pi.assistant', 'model': []}]))
