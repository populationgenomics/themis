"""A run's conversations as session storage holds them, read through the web app's `ReadStoredConversation`.

An Analysis has one conversation for the coordinator and one for each sub-agent the coordinator started. The
web app returns a conversation's entry records after a cursor, in pages, and beside them the conversation's
settings document, its live state document, its submission records, the sub-agents' thread ids, the state of
the Analysis's session and, for the coordinator's conversation, the state of the agent's turn
(docs/design/run-review-loop.md §"What is collected"). A record and a document value travel as JSON text in
the form of the agent loop's library, which the contract does not define. This module parses each as a JSON
object and reads these fields of it, as version 1.8.0 of the library writes them:

    an entry record       `kind`, and for a `pi.assistant` entry the model response in `model[0]`: its
                          `stopReason`, its `errorMessage`, the `model` the request named and, where another
                          model answered, `responseModel`
    the settings          `model.modelId` and `thinkingLevel` (`provenance`)

The live state and the submission records are kept whole for the collected run, and no field of them is read.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterable, Iterator, Mapping
from typing import Protocol

from themis.workbench.rpc import workbench_pb2 as workbench_rpc_pb2
from tools.run_review import rounds

# What a record of the coordinator's conversation is called where a record names its conversation.
COORDINATOR = 'coordinator'
_MODEL_RESPONSE = 'pi.assistant'
_FAILED_REQUEST = 'error'


class StoredFormError(Exception):
    """A reply holds a record or a document in another form than this module reads, or pages that do not advance."""


class Reader(Protocol):
    def read_stored_conversation(
        self, analysis_id: str, thread_id: str | None, cursor: int | None
    ) -> workbench_rpc_pb2.StoredConversation: ...


@dataclasses.dataclass(frozen=True)
class Conversation:
    """One conversation as one read found it: the entries after the read's cursor, and its state at the last reply.

    `thread_id` is None for the coordinator's conversation. `records` holds the text of each entry record as the
    reply carried it, and `entries` the same records parsed; both are empty for a read that kept no entries.
    `cursor` is where the next read goes on from, None while the conversation has no entry. `settings` and
    `live_state` are None where the conversation has no such document. `submissions` holds every submission
    record of the conversation, oldest first. `thread_ids` are the sub-agents' conversations in the order they
    were started, and a sub-agent's conversation has none. `session` is the state of the Analysis's session.
    `agent_turn` is the state of the agent's turn in the Analysis, which the reply for the coordinator's
    conversation states once the Analysis's first message is stored; None where the reply states none.
    """

    thread_id: str | None
    records: tuple[str, ...]
    entries: tuple[rounds.Json, ...]
    cursor: int | None
    settings: rounds.Json | None
    live_state: rounds.Json | None
    submissions: tuple[rounds.Json, ...]
    thread_ids: tuple[str, ...]
    session: workbench_rpc_pb2.StoredSessionState
    agent_turn: workbench_rpc_pb2.AgentTurn | None

    @property
    def name(self) -> str:
        return COORDINATOR if self.thread_id is None else self.thread_id


def read(
    reader: Reader, analysis_id: str, thread_id: str | None, cursor: int | None, *, keep_entries: bool = True
) -> Conversation:
    """Read one conversation from `cursor` to its end, page by page.

    Args:
        reader: The web app.
        analysis_id: The Analysis.
        thread_id: A sub-agent's conversation; None for the coordinator's.
        cursor: The `cursor` of an earlier read of this conversation; None to read from its first entry.
        keep_entries: Whether the entries are parsed and returned. A caller that reads the conversation's state
            alone passes False, and an entry record is then neither kept nor looked at.

    Returns:
        The entries after `cursor`, with the documents, the submissions, the session's state and the state of
        the agent's turn of the last reply.

    Raises:
        StoredFormError: If a record or a document is not a JSON object, or a reply says that more entries are
            stored and its cursor is not past the cursor it was asked from.
    """
    where = f'{analysis_id}, {COORDINATOR if thread_id is None else f"thread {thread_id}"}'
    records: list[str] = []
    while True:
        reply = reader.read_stored_conversation(analysis_id, thread_id, cursor)
        if keep_entries:
            records.extend(reply.entries)
        asked_from, cursor = cursor, reply.cursor if reply.HasField('cursor') else cursor
        if not reply.more_entries:
            break
        if cursor is None or (asked_from is not None and cursor <= asked_from):
            raise StoredFormError(
                f'{where}: a reply to a read from the cursor {asked_from} says that more entries are stored and '
                f'gives the cursor {cursor}, so reading on would not advance'
            )
    return Conversation(
        thread_id=thread_id,
        records=tuple(records),
        entries=tuple(_json_object(text, f'{where}: an entry record') for text in records),
        cursor=cursor,
        settings=_json_object(reply.settings, f'{where}: the settings') if reply.HasField('settings') else None,
        live_state=_json_object(reply.live_state, f'{where}: the live state') if reply.HasField('live_state') else None,
        submissions=tuple(_json_object(text, f'{where}: a submission record') for text in reply.submissions),
        thread_ids=tuple(reply.thread_ids),
        session=reply.session,
        agent_turn=reply.agent_turn if reply.HasField('agent_turn') else None,
    )


def _json_object(text: str, what: str) -> rounds.Json:
    try:
        value = json.loads(text)
    except json.JSONDecodeError as e:
        raise StoredFormError(f'{what} is not JSON: {e}') from e
    if not isinstance(value, dict):
        raise StoredFormError(f'{what} is not a JSON object: {type(value).__name__}')
    return value


def model_responses(name: str, entries: Iterable[Mapping[str, object]]) -> Iterator[tuple[object, rounds.Json]]:
    """Every model response among the entries of the conversation `name`: the entry's id, and the response in it.

    Raises:
        StoredFormError: If a `pi.assistant` entry holds no model response.
    """
    for entry in entries:
        if entry.get('kind') != _MODEL_RESPONSE:
            continue
        messages = entry.get('model')
        if not isinstance(messages, list) or not messages or not isinstance(messages[0], dict):
            raise StoredFormError(f'entry {entry.get("id")} of {name} is a model response and holds no message')
        yield entry.get('id'), messages[0]


def failed_requests(conversations: Iterable[Conversation]) -> list[rounds.Json]:
    """The model requests that failed, each with its conversation, its entry and the error text stored for it.

    The agent loop retries a failed request, so one of these says nothing of how the run ended (`state`).
    """
    return [
        {'conversation': conversation.name, 'entry': entry_id, 'error': response.get('errorMessage')}
        for conversation in conversations
        for entry_id, response in model_responses(conversation.name, conversation.entries)
        if response.get('stopReason') == _FAILED_REQUEST
    ]


def as_lines(records: Iterable[str]) -> bytes:
    """The entry records one per line, oldest first, each in the text it was stored as.

    A line break inside a record becomes a space. A JSON text holds a line break only between its tokens, since
    one inside a string is written as an escape, so the record still reads as the same value.
    """
    return ''.join(record.replace('\r', ' ').replace('\n', ' ') + '\n' for record in records).encode('utf-8')


def from_lines(lines: bytes, what: str) -> list[rounds.Json]:
    """The entries that `as_lines` wrote.

    Raises:
        StoredFormError: If a line is not a JSON object.
    """
    return [
        _json_object(line, f'{what}, line {number}')
        for number, line in enumerate(lines.decode('utf-8').split('\n')[:-1], 1)
    ]
