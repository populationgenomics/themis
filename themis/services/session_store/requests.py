"""What every request of the session store is held to before a rule reads it.

The contract's rules on a request (`buf.validate` options in `session_store.proto`), and one that the
rule language does not state: no string holds a NUL character, which a Postgres `text` column cannot
store.
"""

from __future__ import annotations

from collections.abc import Iterator

import grpc
import protovalidate
from google.protobuf import descriptor
from google.protobuf import message as message_mod

from themis.services.session_store import errors


def require_valid(request: message_mod.Message) -> None:
    """Hold a request to the contract's rules.

    Raises:
        errors.RefusedError: INVALID_ARGUMENT when the request breaks a rule or holds a NUL character in
            a string. The details name the fields and the rules, and repeat no value.
    """
    violations = protovalidate.collect_violations(request)
    if violations:
        broken = '; '.join(f'{_field_path(v.proto.field)}: {v.proto.message}' for v in violations)
        raise errors.RefusedError(grpc.StatusCode.INVALID_ARGUMENT, broken)
    with_nul = sorted(_fields_with_a_nul(request, ''))
    if with_nul:
        raise errors.RefusedError(
            grpc.StatusCode.INVALID_ARGUMENT, f'a NUL character in a string cannot be stored: {", ".join(with_nul)}'
        )


def _field_path(path: protovalidate.FieldPathPb | None) -> str:
    """A violation's field path as `changes[1].insert_entry.id`; `<request>` for a rule on the message."""
    if path is None:
        return '<request>'
    parts = []
    for element in path.elements:
        subscript = element.subscript
        index = f'[{subscript.value}]' if subscript is not None and subscript.field == 'index' else ''
        parts.append(f'{element.field_name}{index}')
    return '.'.join(parts) or '<request>'


def _fields_with_a_nul(message: message_mod.Message, prefix: str) -> Iterator[str]:
    """The path of each string field, at any depth, that holds a NUL character."""
    for field, value in message.ListFields():
        values = value if field.is_repeated else (value,)
        if field.type == descriptor.FieldDescriptor.TYPE_STRING:
            if any('\x00' in text for text in values):
                yield f'{prefix}{field.name}'
        elif field.type == descriptor.FieldDescriptor.TYPE_MESSAGE:
            for index, nested in enumerate(values):
                subscript = f'[{index}]' if field.is_repeated else ''
                yield from _fields_with_a_nul(nested, f'{prefix}{field.name}{subscript}.')
