"""What the model exit forwards to Anthropic: the allowed shape of a Messages API request, and the check against it.

See agent-harness.md §"The model exit". A request to the Messages API can ask Anthropic to act elsewhere: a server
tool, an MCP server, or an image given as a URL has Anthropic reach another host, and a file reference has it read
what it stored. The model exit therefore forwards a request only if every part of it is on a list in this module,
and refuses the rest. The lists hold what pi-ai builds for the harness's configuration (its
`api/anthropic-messages.ts`), and each entry says why it is there.

The check reads the request as a tree: each object may have only the fields listed for it, each tagged object
(a content block, an image source) only a listed kind, and a field or a kind that is not listed is refused. The
content of a tool's input schema and of a tool call's input is the one part that is not read, because Anthropic
passes both to the model as data.

The exit does not forward the bytes that arrived. It parses the body, checks the tree, and forwards that tree
written out again (`check_body`). What Anthropic receives is therefore what the check read, whatever the bytes
were: of a key that the body repeats, the one value the parser kept, and every name as its value, however it was
spelled. Two things that the parser reads have no place in JSON and are refused: the constants `NaN` and
`Infinity`, with a number too large for a float, and a lone surrogate.

The check defends against one thing, a request that has Anthropic contact a host or store data on the harness's
behalf. It is no defence against a body that is costly to read: the worker serves one run, so a harness that
exhausts it ends its own run and no other.
"""

from __future__ import annotations

import dataclasses
import enum
import http
import json
from collections.abc import Iterable

type JsonValue = bool | int | float | str | list[JsonValue] | dict[str, JsonValue] | None

# The most of a name from the request that a refusal quotes back to the client.
_QUOTED_CHARS = 60


class Rule(enum.Enum):
    """The rules a request is held to. A refusal's answer and its log line carry the rule's value."""

    METHOD = 'the method is POST'
    PATH = 'the path is /v1/messages'
    VERSION = 'API versions'
    BETA = 'beta features'
    BODY_SIZE = 'body size'
    JSON = 'the body is JSON'
    TOP_LEVEL_FIELD = 'top-level fields'
    TOOL = 'client tools only'
    CONTENT_BLOCK = 'content block kinds'
    IMAGE_SOURCE = 'image bytes in the request'
    FIELD = 'fields'


# The status and the Anthropic error type a refusal is answered with. Every status is one pi-ai does not retry.
_ANSWERS: dict[Rule, tuple[http.HTTPStatus, str]] = {
    Rule.METHOD: (http.HTTPStatus.METHOD_NOT_ALLOWED, 'invalid_request_error'),
    Rule.PATH: (http.HTTPStatus.NOT_FOUND, 'not_found_error'),
    Rule.BODY_SIZE: (http.HTTPStatus.REQUEST_ENTITY_TOO_LARGE, 'request_too_large'),
}


class RefusedError(Exception):
    """A request the model exit does not forward.

    Attributes:
        rule: The rule that refused it.
        where: The place in the request, in field names of the allowed lists and positions only, so that it can be
            logged.
        detail: What is wrong there. It can quote a name from the request, so it goes to the client and to no log.
    """

    def __init__(self, rule: Rule, where: str, detail: str) -> None:
        # Without the detail, so that a traceback of this error quotes nothing of the request.
        super().__init__(f'{rule.value}: {where}')
        self.rule = rule
        self.where = where
        self.detail = detail

    @property
    def status(self) -> http.HTTPStatus:
        """The HTTP status the refusal is answered with."""
        return _ANSWERS.get(self.rule, (http.HTTPStatus.BAD_REQUEST, 'invalid_request_error'))[0]

    @property
    def error_type(self) -> str:
        """The `error.type` of the Anthropic-shaped body the refusal is answered with."""
        return _ANSWERS.get(self.rule, (http.HTTPStatus.BAD_REQUEST, 'invalid_request_error'))[1]

    @property
    def message(self) -> str:
        """What the client is told: the rule, the place and the detail."""
        return f'the model exit refused this request under its rule "{self.rule.value}": {self.where}: {self.detail}'


@dataclasses.dataclass(frozen=True)
class Allowed:
    """One value the model exit accepts, with the reason for it."""

    value: str
    reason: str


@dataclasses.dataclass(frozen=True)
class Text:
    """A string of any content: content for the model, an id or a name, or a setting of how the model answers.

    A setting that only changes how the model answers this request, such as `output_config.effort`, passes as text.
    A fixed set of its values would protect nothing and would refuse a value that Anthropic adds.
    """


@dataclasses.dataclass(frozen=True)
class Number:
    """A number."""


@dataclasses.dataclass(frozen=True)
class Flag:
    """A boolean."""


@dataclasses.dataclass(frozen=True)
class Choice:
    """A string from a fixed set.

    It is for a field whose value could switch on something that reaches outside the request or changes what
    Anthropic retains, such as the lifetime of a cached prefix.
    """

    values: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Unread:
    """An object whose content the check does not read, because Anthropic passes it to the model as data."""


@dataclasses.dataclass(frozen=True)
class Field:
    """One field an object may have, with the reason the model exit forwards it."""

    name: str
    shape: Shape
    reason: str


@dataclasses.dataclass(frozen=True)
class Record:
    """An object that may have the listed fields and no other."""

    what: str
    fields: tuple[Field, ...]
    rule: Rule = Rule.FIELD


@dataclasses.dataclass(frozen=True)
class Kind:
    """One kind of a tagged object: the value of its tag, why it is allowed, and the fields it may have besides."""

    value: str
    reason: str
    fields: tuple[Field, ...] = ()


@dataclasses.dataclass(frozen=True)
class Tagged:
    """An object whose `tag` field says which of the listed kinds it is. An object of no listed kind is refused."""

    what: str
    tag: str
    kinds: tuple[Kind, ...]
    rule: Rule = Rule.FIELD


@dataclasses.dataclass(frozen=True)
class ListOf:
    """An array whose every entry has the one shape."""

    item: Shape


@dataclasses.dataclass(frozen=True)
class TextOr:
    """A string, or the other shape: the two forms the API takes for a message's content."""

    other: Shape


type Shape = Text | Number | Flag | Choice | Unread | Record | Tagged | ListOf | TextOr


# The request targets served. The second is what the Anthropic SDK's beta client posts to, which pi-ai calls.
TARGETS: tuple[Allowed, ...] = (
    Allowed('/v1/messages', 'the Messages API'),
    Allowed('/v1/messages?beta=true', 'the Messages API as the Anthropic SDK names it for a request with beta fields'),
)

# The values of `anthropic-version`. The allowed shape below is the shape of this version of the API.
VERSIONS: tuple[Allowed, ...] = (Allowed('2023-06-01', 'the version the Anthropic SDK that pi-ai 1.8.0 pins sends'),)

# The values of `anthropic-beta`: what pi-ai 1.8.0 sends for the deployment's models with a placeholder key, message
# threads off and server-side fallback on. `message-threads-2026-08-12` is absent because a thread is stored at
# Anthropic, and the two betas of a Claude subscription login are absent because the harness has no such login. One
# of the two, `oauth-2025-04-20`, the model exit adds to every request itself, since it goes with the exit's token.
BETAS: tuple[Allowed, ...] = (
    Allowed(
        'fine-grained-tool-streaming-2025-05-14',
        'tool input streamed without buffering, for a model that lacks the per-tool `eager_input_streaming`',
    ),
    Allowed('interleaved-thinking-2025-05-14', 'thinking between tool calls, for a model with a thinking budget'),
    Allowed(
        'server-side-fallback-2026-07-01',
        'the `fallbacks` field: a second model answers a request the first one declined (agent-harness.md §"Model '
        'access"); Anthropic has not said whether it is eligible for zero data retention',
    ),
    Allowed(
        'mid-conversation-output-config-2026-07-01',
        "the effort of each reply, set by a system-role message's `output_config`",
    ),
    Allowed(
        'thinking-binding-controls-2026-08-01',
        "`thinking.block_binding`, which drops a thinking block that an earlier request's settings no longer match",
    ),
    Allowed(
        'inline-tools-2026-09-15',
        'tool definitions added and withdrawn inside the conversation, as `tool_addition` and `tool_removal` blocks',
    ),
)

_CACHE_CONTROL = Field(
    'cache_control',
    Record(
        'a cache marker',
        (
            Field('type', Choice(('ephemeral',)), 'prompt caching, which Anthropic holds in memory only'),
            Field('ttl', Choice(('5m', '1h')), 'how long the cached prefix lives: five minutes or an hour'),
        ),
    ),
    'marks the end of a prefix to cache',
)

_EFFORT = Field(
    'output_config',
    Record('an output configuration', (Field('effort', Text(), 'how much the model thinks'),)),
    'the effort of the replies that follow',
)

_TEXT = Kind('text', 'text for the model', (Field('text', Text(), 'the text'), _CACHE_CONTROL))

_IMAGE = Kind(
    'image',
    'an image for the model, which the request carries whole',
    (
        Field(
            'source',
            Tagged(
                "an image's source",
                'type',
                (
                    Kind(
                        'base64',
                        "the image's bytes are in the request; a `url` or `file` source would have Anthropic fetch "
                        'an address or read a stored file',
                        (
                            Field('media_type', Text(), "the image's format"),
                            Field('data', Text(), "the image's bytes in base64"),
                        ),
                    ),
                ),
                rule=Rule.IMAGE_SOURCE,
            ),
            'where the image is',
        ),
        _CACHE_CONTROL,
    ),
)

_TOOL_RESULT = Kind(
    'tool_result',
    'what a tool call of ours returned',
    (
        Field('tool_use_id', Text(), 'the call it answers'),
        Field(
            'content',
            TextOr(
                ListOf(Tagged('a content block of a tool result', 'type', (_TEXT, _IMAGE), rule=Rule.CONTENT_BLOCK))
            ),
            'the output: text, or text and images',
        ),
        Field('is_error', Flag(), 'whether the tool failed'),
        _CACHE_CONTROL,
    ),
)

# One tool definition. Every tool that Anthropic defines has a `type`, and only a client tool of ours can do
# without one, so `type` is not a field here: a server tool (web search, web fetch, code execution, an MCP toolset)
# is refused for having it. Two fields that a client tool can have are absent as well. `allowed_callers` lets code
# that Anthropic runs call the tool. `strict`, which pi-ai sends for a tool that asks for constrained sampling, has
# Anthropic keep the tool's schema for up to 24 hours.
TOOL = Record(
    'a client tool',
    (
        Field('name', Text(), 'the name the model calls the tool by'),
        Field('description', Text(), 'what the model is told the tool does'),
        Field('input_schema', Unread(), "the JSON Schema of the tool's input, which the model reads"),
        Field('eager_input_streaming', Flag(), "the tool's input is streamed as the model writes it"),
        Field('defer_loading', Flag(), 'the placeholder tool that pi-ai declares beside inline tool changes'),
        _CACHE_CONTROL,
    ),
    rule=Rule.TOOL,
)

_USER_BLOCKS = Tagged(
    'a content block of a user message', 'type', (_TEXT, _IMAGE, _TOOL_RESULT), rule=Rule.CONTENT_BLOCK
)

_ASSISTANT_BLOCKS = Tagged(
    'a content block of an assistant message',
    'type',
    (
        _TEXT,
        Kind(
            'thinking',
            'thinking of an earlier reply, returned as Anthropic sent it',
            (Field('thinking', Text(), 'the summary'), Field('signature', Text(), "Anthropic's signature over it")),
        ),
        Kind(
            'redacted_thinking',
            'thinking of an earlier reply that Anthropic sent encrypted',
            (Field('data', Text(), 'the encrypted thinking'),),
        ),
        Kind(
            'tool_use',
            'a call of a client tool from an earlier reply',
            (
                Field('id', Text(), "the call's id"),
                Field('name', Text(), "the tool's name"),
                Field('input', Unread(), "the call's arguments, which the model wrote"),
            ),
        ),
    ),
    rule=Rule.CONTENT_BLOCK,
)

_SYSTEM_BLOCKS = Tagged(
    'a content block of a system-role message',
    'type',
    (
        _TEXT,
        Kind(
            'tool_addition',
            'a client tool defined from this point of the conversation on',
            (
                Field(
                    'tool',
                    Tagged(
                        'an added tool',
                        'type',
                        (Kind('tool_definition', 'the tool by value', (Field('definition', TOOL, 'the tool'),)),),
                        rule=Rule.TOOL,
                    ),
                    'the tool that is added',
                ),
                _CACHE_CONTROL,
            ),
        ),
        Kind(
            'tool_removal',
            'a client tool withdrawn from this point of the conversation on',
            (
                Field(
                    'tool',
                    Tagged(
                        'a removed tool',
                        'type',
                        (Kind('tool_reference', 'the tool by name', (Field('name', Text(), "the tool's name"),)),),
                        rule=Rule.TOOL,
                    ),
                    'the tool that is withdrawn',
                ),
                _CACHE_CONTROL,
            ),
        ),
    ),
    rule=Rule.CONTENT_BLOCK,
)

_MESSAGE = Tagged(
    'a message',
    'role',
    (
        Kind('user', 'our side of the conversation', (Field('content', TextOr(ListOf(_USER_BLOCKS)), 'the message'),)),
        Kind(
            'assistant', "an earlier reply of the model's", (Field('content', ListOf(_ASSISTANT_BLOCKS), 'the reply'),)
        ),
        Kind(
            'system',
            'a system message in mid-conversation: an update to the instructions or the tools, or the effort marker '
            'that pi-ai puts before each reply',
            (Field('content', ListOf(_SYSTEM_BLOCKS), 'the update; empty in an effort marker'), _EFFORT),
        ),
    ),
)

# The request body. A field that is absent here is refused: `mcp_servers`, `container`, `context_management`,
# `thread` and `betas` among them.
REQUEST = Record(
    'top-level fields',
    (
        Field('model', Text(), 'the model that is asked'),
        Field('messages', ListOf(_MESSAGE), 'the conversation'),
        Field('max_tokens', Number(), 'the most the model may write'),
        Field('stream', Flag(), 'whether the reply is streamed; pi-ai always asks for a stream'),
        Field(
            'system',
            ListOf(Tagged('a block of the system prompt', 'type', (_TEXT,), rule=Rule.CONTENT_BLOCK)),
            'the system prompt',
        ),
        Field('temperature', Number(), 'the sampling temperature, for a model that takes one'),
        Field('tools', ListOf(TOOL), 'the client tools the model may call'),
        Field(
            'tool_choice',
            Tagged(
                'a tool choice',
                'type',
                (
                    Kind('auto', 'the model decides whether to call a tool'),
                    Kind('any', 'the model must call some tool'),
                    Kind('none', 'the model must call no tool'),
                    Kind('tool', 'the model must call one tool', (Field('name', Text(), "that tool's name"),)),
                ),
            ),
            'how the model must use the tools',
        ),
        Field(
            'thinking',
            Tagged(
                'a thinking configuration',
                'type',
                (
                    Kind('disabled', 'no thinking'),
                    Kind(
                        'adaptive',
                        'the model decides how much to think',
                        (
                            Field('display', Text(), 'whether the reply carries a summary of the thinking'),
                            Field(
                                'block_binding',
                                Record(
                                    'a thinking block binding',
                                    (
                                        Field(
                                            'prefix_mismatch_behavior',
                                            Text(),
                                            "what becomes of a thinking block that the request's settings no longer "
                                            'match',
                                        ),
                                    ),
                                ),
                                'how earlier thinking blocks are held to the request',
                            ),
                        ),
                    ),
                    Kind(
                        'enabled',
                        'thinking within a budget of tokens',
                        (
                            Field('budget_tokens', Number(), 'the budget'),
                            Field('display', Text(), 'whether the reply carries a summary of the thinking'),
                        ),
                    ),
                ),
            ),
            'whether and how the model thinks',
        ),
        _EFFORT,
        Field(
            'metadata',
            Record('request metadata', (Field('user_id', Text(), "an opaque id of the request's user"),)),
            'a label Anthropic keeps with the request for abuse detection',
        ),
        Field(
            'fallbacks',
            ListOf(Record('a fallback', (Field('model', Text(), 'a model that may answer instead'),))),
            'the models that may answer a request the first one declined (agent-harness.md §"Model access")',
        ),
    ),
    rule=Rule.TOP_LEVEL_FIELD,
)


@dataclasses.dataclass(frozen=True)
class Head:
    """What of a request's head the forward uses, each value from an allowed list."""

    target: str
    version: str
    betas: tuple[str, ...]


def check_head(method: bytes, target: bytes, headers: Iterable[tuple[bytes, bytes]]) -> Head:
    """Hold a request's method, target and headers to the allowed lists.

    Args:
        method: The request's method.
        target: The request's target, as it stood on the request line.
        headers: The request's header fields, each name in lower case.

    Raises:
        RefusedError: The request is not one the model exit serves.
    """
    if method != b'POST':
        raise RefusedError(Rule.METHOD, 'the request line', 'only POST is served')
    served = target.decode('latin-1')
    if served not in _values(TARGETS):
        raise RefusedError(Rule.PATH, 'the request line', f'the target {_quoted(served)} is not served')
    versions: list[str] = []
    betas: list[str] = []
    for name, value in headers:
        if name == b'anthropic-version':
            versions.append(value.decode('latin-1').strip())
        elif name == b'anthropic-beta':
            betas.extend(beta.strip() for beta in value.decode('latin-1').split(','))
    if len(versions) != 1 or versions[0] not in _values(VERSIONS):
        stated = ', '.join(_quoted(version) for version in versions) or 'none'
        raise RefusedError(
            Rule.VERSION,
            'the header anthropic-version',
            f'{stated} was sent, and {" or ".join(_values(VERSIONS))} is served',
        )
    for beta in betas:
        if beta not in _values(BETAS):
            raise RefusedError(
                Rule.BETA, 'the header anthropic-beta', f'the beta feature {_quoted(beta)} is not on the allowed list'
            )
    return Head(target=served, version=versions[0], betas=tuple(dict.fromkeys(betas)))


def check_body(body: bytes) -> bytes:
    """Hold a request's body to the allowed shape, and give the body to forward in its place.

    The body to forward is the tree that was checked, written out as JSON in UTF-8: the keys in the order in
    which they were parsed, text as it is, and numbers as Python writes them.

    Raises:
        RefusedError: The body is not JSON, has a part that is not on the allowed lists, or has a value that
            cannot be written out as JSON: a lone surrogate, or a number too large for a float.
    """
    try:
        request: JsonValue = json.loads(body, parse_constant=_no_constant)
    except _NoJsonConstantError:
        raise RefusedError(Rule.JSON, 'the body', 'NaN and Infinity are not JSON') from None
    except (ValueError, RecursionError):
        # The parser's message quotes the body, so it is left out.
        raise RefusedError(Rule.JSON, 'the body', 'it is not JSON, or it nests deeper than the parser reads') from None
    _check(request, REQUEST, '')
    try:
        return json.dumps(request, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
    except UnicodeEncodeError:
        raise RefusedError(Rule.JSON, 'the body', 'a string has half of a surrogate pair') from None
    except ValueError:
        raise RefusedError(Rule.JSON, 'the body', 'a number is too large for JSON') from None


class _NoJsonConstantError(ValueError):
    """`NaN`, `Infinity` or `-Infinity`, which the parser reads and JSON does not have."""


def _no_constant(_name: str) -> JsonValue:
    raise _NoJsonConstantError


def _check(value: JsonValue, shape: Shape, where: str) -> None:
    """Hold `value`, which stands at `where` in the body, to `shape`.

    Raises:
        RefusedError: `value` or a part of it is not what `shape` allows.
    """
    match shape:
        case ListOf(item):
            if not isinstance(value, list):
                raise _mismatch(where, 'an array')
            for index, entry in enumerate(value):
                _check(entry, item, f'{where}[{index}]')
        case TextOr(other):
            if not isinstance(value, str):
                _check(value, other, where)
        case Record(what, fields, rule):
            if not isinstance(value, dict):
                raise _mismatch(where, 'an object')
            _check_fields(value, fields, what=what, rule=rule, where=where)
        case Tagged():
            if not isinstance(value, dict):
                raise _mismatch(where, 'an object')
            _check_tagged(value, shape, where)
        case _:
            _check_leaf(value, shape, where)


def _check_leaf(value: JsonValue, shape: Text | Number | Flag | Choice | Unread, where: str) -> None:
    match shape:
        case Text():
            matches, expected = isinstance(value, str), 'a string'
        case Number():
            matches, expected = isinstance(value, int | float) and not isinstance(value, bool), 'a number'
        case Flag():
            matches, expected = isinstance(value, bool), 'true or false'
        case Choice(values):
            matches, expected = value in values, ' or '.join(f'"{allowed}"' for allowed in values)
        case Unread():
            matches, expected = isinstance(value, dict), 'an object'
    if not matches:
        raise _mismatch(where, expected)


def _check_tagged(value: dict[str, JsonValue], shape: Tagged, where: str) -> None:
    stated = value.get(shape.tag)
    kind = next((kind for kind in shape.kinds if kind.value == stated), None)
    if kind is None:
        named = _quoted(stated) if isinstance(stated, str) else 'that is absent or no string'
        raise RefusedError(
            shape.rule,
            where or 'the body',
            f'`{shape.tag}` {named} is not on the allowed list for {shape.what}: '
            f'{", ".join(allowed.value for allowed in shape.kinds)}',
        )
    _check_fields(
        value,
        (Field(shape.tag, Text(), 'the tag'), *kind.fields),
        what=f'{shape.what} of {shape.tag} "{kind.value}"',
        rule=shape.rule,
        where=where,
    )


def _check_fields(value: dict[str, JsonValue], fields: tuple[Field, ...], *, what: str, rule: Rule, where: str) -> None:
    by_name = {field.name: field for field in fields}
    for name, part in value.items():
        field = by_name.get(name)
        if field is None:
            raise RefusedError(
                rule, where or 'the body', f'the field {_quoted(name)} is not on the allowed list for {what}'
            )
        _check(part, field.shape, f'{where}.{name}' if where else name)


def _mismatch(where: str, expected: str) -> RefusedError:
    return RefusedError(Rule.FIELD, where or 'the body', f'expected {expected}')


def _values(allowed: tuple[Allowed, ...]) -> tuple[str, ...]:
    return tuple(entry.value for entry in allowed)


def _quoted(name: str) -> str:
    """`name` as a refusal shows it: in quotes, escaped, and cut to a bound."""
    shown = name if len(name) <= _QUOTED_CHARS else f'{name[:_QUOTED_CHARS]}…'
    return json.dumps(shown)
