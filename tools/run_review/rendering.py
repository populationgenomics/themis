"""YAML for what a model cannot read: a protobuf message, and a document built around one.

A message is written through protobuf's canonical JSON mapping: every field the message sets, under its proto
name, an enum under its member's name and a timestamp in RFC 3339. A field or an enum number the schema does not
name, written by a newer schema, fails the rendering rather than vanish from it, so nothing is compared and nothing
is left out. What each file is, and what an absent field means, is stated in `#` comments at its top
(docs/design/run-review-loop.md §"Code renders, and the reader compares").
"""

from __future__ import annotations

import math
import typing
from collections.abc import Callable, Mapping, Sequence

import yaml
from google.protobuf import json_format, message

from tools.run_review import protos, widget_record

DEFAULTS = (
    'A field not listed holds its default: empty, zero, false, or the enum member numbered 0, which reads as '
    'unspecified.'
)
NOT_DRAWN = 'The working document does not draw this file as the run left it:'


class RenderError(Exception):
    """A message cannot be rendered whole: it holds a field or enum number its schema lacks, or has no JSON form."""


class _Dumper(yaml.SafeDumper):
    """The safe dumper, writing a multi-line string as a literal block, and a list's items indented under its key."""

    @typing.override
    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        del indentless
        super().increase_indent(flow, indentless=False)


# Line breaks YAML reads besides \n; written raw, they read back as \n or a space, so only escaped ones survive.
_OTHER_BREAKS = frozenset('\x85\u2028\u2029')


def _represent_str(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    if _OTHER_BREAKS & set(value):
        style = '"'
    elif '\n' in value:
        style = '|'
    else:
        style = None
    return dumper.represent_scalar('tag:yaml.org,2002:str', value, style=style)


_Dumper.add_representer(str, _represent_str)


def document(comments: Sequence[str], content: Mapping[str, object]) -> str:
    """`content` as YAML, keys in the order given, under one `#` line per item of `comments`.

    Raises:
        ValueError: If a comment spans lines, so its later lines would read as YAML.
        RenderError: If the YAML does not read back as `content`.
    """
    if multi_line := [line for line in comments if '\n' in line]:
        raise ValueError(f'a comment line spans lines: {multi_line!r}')
    header = ''.join(f'# {line}\n' for line in comments)
    # An infinite width keeps every scalar on one line, as the dumper would otherwise fold long text.
    body = yaml.dump(dict(content), Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=math.inf)
    if yaml.safe_load(body) != content:
        raise RenderError('the YAML written does not read back as the document it was written from')
    return header + body


def message_fields(msg: message.Message) -> dict[str, object]:
    """Every field `msg` sets, as protobuf's canonical JSON mapping lays it out under the proto field names.

    Raises:
        RenderError: If `msg` or a message inside it holds a field or an enum number its schema does not name,
            or a value the JSON mapping has no form for, such as a timestamp out of range.
    """
    if undeclared := protos.undeclared(msg):
        raise RenderError(
            f'{msg.DESCRIPTOR.full_name} holds what its schema does not name ({"; ".join(undeclared)}): a newer '
            'writer set it, so regenerate the stubs before rendering, or it was retired after it was written'
        )
    try:
        return json_format.MessageToDict(msg, preserving_proto_field_name=True)
    except json_format.Error as e:
        raise RenderError(f'{msg.DESCRIPTOR.full_name} has no canonical JSON form: {e}') from e


def final_record[RecordT: message.Message](
    final: widget_record.Held[RecordT] | widget_record.NotHeld,
    *,
    heading: str,
    path: str,
    notes: Sequence[str] = (),
    fields: Callable[[RecordT], dict[str, object]] = message_fields,
) -> str:
    """A run's final record as YAML under `commit` and `record`, or a `record: null` with the reason it left none.

    A record that the working document does not draw is rendered all the same, under a comment line that says
    why it is not drawn.

    Args:
        final: What `widget_record.final` read at `path`.
        heading: The first comment line, which says what the record is.
        path: The record's path in the repository.
        notes: Further comment lines for a record that is held, on how to read its fields.
        fields: What lays a held record out under `record`. A scenario that states a part of its record in
            another form than `message_fields` gives its own, and says so in `notes`.

    Raises:
        RenderError: If the record holds a field or an enum number its schema does not name, or has no JSON form.
    """
    if isinstance(final, widget_record.Held):
        # On one line, whatever the fault quotes: a comment that spans lines would read as YAML.
        not_drawn = [] if final.fault is None else [f'{NOT_DRAWN} {" ".join(final.fault.split())}']
        return document(
            [
                heading,
                f'Decoded from `{path}` at `commit`, the final revision of main; earlier revisions are in the '
                "repository's history.",
                *not_drawn,
                *notes,
                DEFAULTS,
            ],
            {'commit': final.commit, 'record': fields(final.record)},
        )
    if final.commit is None:
        reason = 'The run pushed no commit to main, so it left no record to compare.'
    else:
        reason = f'The final revision of main, `commit`, holds no `{path}`, so the run produced nothing to compare.'
    return document([heading, reason], {'commit': final.commit, 'record': None})
