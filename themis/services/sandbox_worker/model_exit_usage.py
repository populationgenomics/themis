"""The token usage of a Messages API response, read from the bytes as the model exit relays them.

See cost-monitoring.md §"What a model response reports". A response stands for one billed attempt, or for several
where a fallback model answered a request that the first model declined. Its top-level `usage` covers the attempt
that answered, and `usage.iterations` has an entry for each attempt. A reader here is fed the response's bytes in
the pieces that arrive and gives the attempts that those bytes report, also for a response that broke off.

A streamed response reports its model and the prompt's tokens in `message_start`, and cumulative counts, the stop
reason and the per-attempt record in `message_delta`. A response that is not streamed is one JSON message.

A usage has its cache writes as one count and, in `cache_creation`, how many of them the cache keeps an hour. A
stream reports that split in `message_start` alone, and each entry of the per-attempt record has a split of its own.
"""

from __future__ import annotations

import dataclasses
import json
from typing import Protocol

# The stop reason an attempt is counted under when its response ended before it reported one.
UNFINISHED = 'unfinished'
# The stop reason of an attempt that the model's safety classifier declined and a fallback model answered in its
# place. Anthropic reports the same decline as this stop reason where no fallback answers.
DECLINED = 'refusal'

_COUNTS = ('input_tokens', 'output_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens')
# The member of a usage that splits its cache writes by lifetime, and the split's count of the writes kept an hour.
_SPLIT = 'cache_creation'
_KEPT_AN_HOUR = 'ephemeral_1h_input_tokens'

type _Json = bool | int | float | str | list[_Json] | dict[str, _Json] | None


@dataclasses.dataclass(frozen=True)
class CacheCreation:
    """How many of an attempt's cache writes the cache keeps an hour."""

    ephemeral_1h_input_tokens: int


@dataclasses.dataclass(frozen=True)
class Usage:
    """The token counts of one attempt, in the shape `request_tokens.RequestTokens.add` takes.

    `cache_creation` is `None` for an attempt whose usage did not split its cache writes by lifetime.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_creation: CacheCreation | None = None


@dataclasses.dataclass(frozen=True)
class Attempt:
    """One billed attempt of a request: the model that ran it, its tokens, and how it ended."""

    model: str
    usage: Usage
    stop_reason: str


class Reader(Protocol):
    """Reads the attempts out of one response's bytes."""

    def feed(self, data: bytes) -> None:
        """Take the next bytes of the response."""
        ...

    def attempts(self) -> list[Attempt]:
        """The attempts that the bytes so far report: none before the response has named its model."""
        ...


class StreamReader:
    """Reads a streamed response: server-sent events, of which `message_start` and `message_delta` carry usage."""

    def __init__(self) -> None:
        self._partial = b''
        self._event = b''
        self._data: list[bytes] = []
        self._model: str | None = None
        self._counts: dict[str, int] = {}
        self._stop_reason: str | None = None
        self._iterations: _Json = None

    def feed(self, data: bytes) -> None:
        *lines, self._partial = (self._partial + data).split(b'\n')
        for line in lines:
            self._line(line.removesuffix(b'\r'))

    def attempts(self) -> list[Attempt]:
        if self._model is None:
            return []
        return _attempts(self._model, self._counts, self._stop_reason, self._iterations)

    def _line(self, line: bytes) -> None:
        if not line:
            self._dispatch()
        elif line.startswith(b'event:'):
            self._event = line[6:].strip()
        elif line.startswith(b'data:') and self._event in (b'message_start', b'message_delta'):
            self._data.append(line[5:].removeprefix(b' '))

    def _dispatch(self) -> None:
        event, data = self._event, b'\n'.join(self._data)
        self._event = b''
        self._data = []
        if not data:
            return
        parsed = _parsed(data)
        if not isinstance(parsed, dict):
            return
        if event == b'message_start':
            message = parsed.get('message')
            if isinstance(message, dict):
                model = message.get('model')
                if isinstance(model, str):
                    self._model = model
                self._usage(message.get('usage'))
        else:
            delta = parsed.get('delta')
            if isinstance(delta, dict) and isinstance(stop_reason := delta.get('stop_reason'), str):
                self._stop_reason = stop_reason
            self._usage(parsed.get('usage'))

    def _usage(self, usage: _Json) -> None:
        """Take the counts of one event: each is cumulative, so one that is stated replaces the one before."""
        if not isinstance(usage, dict):
            return
        self._counts.update(_counts(usage))
        if usage.get('iterations') is not None:
            self._iterations = usage['iterations']


class MessageReader:
    """Reads a response that is not streamed: one JSON message, read when it is asked for."""

    def __init__(self) -> None:
        self._body = bytearray()

    def feed(self, data: bytes) -> None:
        self._body += data

    def attempts(self) -> list[Attempt]:
        message = _parsed(bytes(self._body))
        if not isinstance(message, dict) or not isinstance(model := message.get('model'), str):
            return []
        usage = message.get('usage')
        if not isinstance(usage, dict):
            return []
        stop_reason = message.get('stop_reason')
        return _attempts(
            model, _counts(usage), stop_reason if isinstance(stop_reason, str) else None, usage.get('iterations')
        )


def _parsed(data: bytes) -> _Json:
    """`data` as JSON, or `None` where it is none: a response that broke off inside a message, say."""
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        return None


def _counts(usage: dict[str, _Json]) -> dict[str, int]:
    """The token counts that `usage` has, by name. A count that is absent or null is left out.

    The cache writes that are kept an hour are in the usage's split, and here under `_KEPT_AN_HOUR`.
    """
    split = usage.get(_SPLIT)
    stated = {name: usage.get(name) for name in _COUNTS}
    if isinstance(split, dict):
        stated[_KEPT_AN_HOUR] = split.get(_KEPT_AN_HOUR)
    return {name: count for name, count in stated.items() if isinstance(count, int) and not isinstance(count, bool)}


def _usage(counts: dict[str, int]) -> Usage:
    """The usage of an attempt with `counts`, as `_counts` gives them."""
    return Usage(
        **{name: counts[name] for name in _COUNTS if name in counts},
        cache_creation=CacheCreation(counts[_KEPT_AN_HOUR]) if _KEPT_AN_HOUR in counts else None,
    )


def _attempts(model: str, counts: dict[str, int], stop_reason: str | None, iterations: _Json) -> list[Attempt]:
    """The attempts of one response.

    Args:
        model: The model the response reports, which ran the attempt that answered.
        counts: The response's top-level token counts, which cover that attempt alone.
        stop_reason: The response's stop reason, or `None` where it ended before it reported one.
        iterations: The response's `usage.iterations`, or `None` where it has none.
    """
    ended = stop_reason if stop_reason is not None else UNFINISHED
    recorded = _recorded(iterations)
    if not recorded:
        return [Attempt(model, _usage(counts), ended)]
    *declined, answered = recorded
    return [
        *(Attempt(ran, _usage(counted), DECLINED) for ran, counted in declined),
        Attempt(answered[0], _usage(answered[1]), ended),
    ]


def _recorded(iterations: _Json) -> list[tuple[str, dict[str, int]]]:
    """The model and the counts of each entry of a per-attempt record, in its order, the answering attempt last.

    Empty where the record is absent, or where an entry of it does not say which model ran it: such an entry
    belongs to a feature the model exit does not forward, and the top-level counts are then used in its place.
    """
    if not isinstance(iterations, list):
        return []
    recorded: list[tuple[str, dict[str, int]]] = []
    for entry in iterations:
        if not isinstance(entry, dict) or not isinstance(model := entry.get('model'), str):
            return []
        recorded.append((model, _counts(entry)))
    return recorded
