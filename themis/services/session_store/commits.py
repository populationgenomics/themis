"""The commit: one atomic write of row changes, admitted by the writer's epoch and the session's sequence number.

A commit is known by the token its writer chose for it. The session's row keeps the token of the last
commit that was applied, and a request with that token is the retry of that commit.

`commit` runs inside one write of the session's storage, so the checks and the changes are one
transaction. Design: docs/design/session-store.md, "Typed operations".
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator

import grpc

from themis.rpc import session_store_pb2
from themis.services.session_store import errors, lease, storage

_CONVERSATION = session_store_pb2.RECORD_KIND_CONVERSATION
_ENTRY = session_store_pb2.RECORD_KIND_ENTRY
_TASK = session_store_pb2.RECORD_KIND_TASK
_SUBMISSION = session_store_pb2.RECORD_KIND_SUBMISSION
_DOCUMENT = session_store_pb2.RECORD_KIND_DOCUMENT


def require_sequence_numbers_in_range(request: session_store_pb2.CommitRequest) -> None:
    """Hold every sequence number in the changes to the range the commit states.

    Raises:
        errors.RefusedError: INVALID_ARGUMENT when a change carries a sequence number below
            `expected_next_seq` or at or above `next_seq`.
    """
    for index, seq in _sequence_numbers(request):
        if not request.expected_next_seq <= seq < request.next_seq:
            raise errors.RefusedError(
                grpc.StatusCode.INVALID_ARGUMENT,
                f'changes[{index}] carries the sequence number {seq}, outside the commit, which runs from '
                f'{request.expected_next_seq} to {request.next_seq - 1}',
            )


def _sequence_numbers(request: session_store_pb2.CommitRequest) -> Iterator[tuple[int, int]]:
    for index, change in enumerate(request.changes):
        match change.WhichOneof('change'):
            case 'insert_entry':
                yield index, change.insert_entry.commit_seq
            case 'insert_document':
                yield index, change.insert_document.created_seq
                if change.insert_document.HasField('retired_seq'):
                    yield index, change.insert_document.retired_seq
            case 'retire_document':
                yield index, change.retire_document.retired_seq
            case 'insert_document_revision':
                yield index, change.insert_document_revision.revision.seq
            case _:
                pass


def commit(
    tx: storage.Transaction, request: session_store_pb2.CommitRequest, *, epoch: int
) -> session_store_pb2.CommitResponse:
    """Store the request's changes and counters, or recognise the request as the retry of the last commit applied.

    Raises:
        errors.RefusedError: FAILED_PRECONDITION when `epoch` is not the session's epoch, and for a
            request that is no retry when the lease was released or the session's `next_seq` is not the
            expected one. ALREADY_EXISTS and NOT_FOUND when a change and the stored rows disagree, as
            `Commit`'s contract lists them. Nothing is stored then.
    """
    session = tx.session()
    if session is None or session.lease is None or session.lease.epoch != epoch:
        raise errors.RefusedError(
            grpc.StatusCode.FAILED_PRECONDITION,
            f'epoch {epoch} is not the epoch of the session: another writer has it',
        )
    if session.last_commit_token == request.commit_token:
        return session_store_pb2.CommitResponse()
    if lease.held_by(session, epoch) is None:
        raise errors.RefusedError(
            grpc.StatusCode.FAILED_PRECONDITION, f'the lease of epoch {epoch} was released: it admits no write'
        )
    if session.next_seq != request.expected_next_seq:
        raise errors.RefusedError(
            grpc.StatusCode.FAILED_PRECONDITION,
            f'the session is at sequence number {session.next_seq}, and the commit expects {request.expected_next_seq}',
        )
    for index, change in enumerate(request.changes):
        _apply(tx, index, change)
    tx.update_session(
        dataclasses.replace(
            session,
            next_seq=request.next_seq,
            next_id=max(session.next_id, request.next_id),
            last_commit_token=request.commit_token,
            starts_without_progress=0,
        )
    )
    return session_store_pb2.CommitResponse()


def _apply(tx: storage.Transaction, index: int, change: session_store_pb2.RowChange) -> None:
    match change.WhichOneof('change'):
        case 'insert_conversation':
            _take_id(tx, index, change.insert_conversation.id, _CONVERSATION)
            tx.insert_conversation(change.insert_conversation)
        case 'insert_entry':
            _take_id(tx, index, change.insert_entry.id, _ENTRY)
            tx.insert_entry(change.insert_entry)
        case 'upsert_task':
            if _take_or_find(tx, index, change.upsert_task.id, _TASK):
                tx.insert_task(change.upsert_task)
            else:
                tx.replace_task(change.upsert_task)
        case 'upsert_submission':
            if _take_or_find(tx, index, change.upsert_submission.id, _SUBMISSION):
                tx.insert_submission(change.upsert_submission)
            else:
                tx.replace_submission(change.upsert_submission)
        case 'insert_document':
            _take_id(tx, index, change.insert_document.id, _DOCUMENT)
            if not tx.insert_document(change.insert_document):
                raise errors.RefusedError(
                    grpc.StatusCode.ALREADY_EXISTS,
                    f'changes[{index}] inserts document {change.insert_document.id} at an address whose document '
                    'is not retired',
                )
        case 'retire_document':
            if not tx.retire_document(change.retire_document):
                raise errors.RefusedError(
                    grpc.StatusCode.NOT_FOUND,
                    f'changes[{index}] retires document {change.retire_document.id}, and no document with that id '
                    'is stored and not retired',
                )
        case 'delete_document_revisions':
            tx.delete_document_revisions(change.delete_document_revisions)
        case 'insert_document_revision':
            _insert_revision(tx, index, change.insert_document_revision)
        case _:
            raise AssertionError('a validated change states one row change')


def _take_id(tx: storage.Transaction, index: int, record_id: int, kind: session_store_pb2.RecordKind) -> None:
    if not tx.take_id(record_id, kind):
        raise errors.RefusedError(
            grpc.StatusCode.ALREADY_EXISTS, f'changes[{index}] inserts a record with the id {record_id}, which is taken'
        )


def _take_or_find(tx: storage.Transaction, index: int, record_id: int, kind: session_store_pb2.RecordKind) -> bool:
    """Whether `record_id` was free and is now taken for `kind`; False when a record of `kind` holds it."""
    if tx.take_id(record_id, kind):
        return True
    if tx.taken_ids([record_id]).get(record_id) != kind:
        raise errors.RefusedError(
            grpc.StatusCode.ALREADY_EXISTS,
            f'changes[{index}] writes a record with the id {record_id}, which a record of another kind holds',
        )
    return False


def _insert_revision(tx: storage.Transaction, index: int, row: session_store_pb2.DocumentRevisionRow) -> None:
    if tx.taken_ids([row.document_id]).get(row.document_id) != _DOCUMENT:
        raise errors.RefusedError(
            grpc.StatusCode.NOT_FOUND,
            f'changes[{index}] inserts a revision of document {row.document_id}, which is not stored',
        )
    if not tx.insert_document_revision(row):
        raise errors.RefusedError(
            grpc.StatusCode.ALREADY_EXISTS,
            f'changes[{index}] inserts a revision of document {row.document_id} at the sequence number '
            f'{row.revision.seq}, which is taken',
        )
