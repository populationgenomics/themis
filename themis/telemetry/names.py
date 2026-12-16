"""The metric vocabulary of Anthropic spend: one fixed set of names and labels, shared by every producer.

A caller of the Messages API writes the request counter, and the Pulumi program's dashboards and alerts read it by
these names (`infra/themis_infra/cost_metrics.py` carries its own copy, which a test holds to this module).
Underscores, no dots: a dotted name needs UTF-8 quoting in PromQL.
"""

from __future__ import annotations

import enum

# The counter a Messages API call increments with each of its token components.
REQUEST_TOKENS = 'themis_anthropic_request_tokens'

# The instrumentation scope every producer's meter carries; the API stamps it on each series, so it is one
# fixed name rather than a module path that a move would change.
METER_NAME = 'themis'

MODEL_LABEL = 'model'
TYPE_LABEL = 'type'
STOP_REASON_LABEL = 'stop_reason'
PROMPT_LENGTH_LABEL = 'prompt_length'


class TokenType(enum.StrEnum):
    """The `type` label's values: the token components of a turn that have a price each.

    The first four are Claude Code's vocabulary. A cache write is priced by how long the cache keeps it, so the
    writes have two values: `CACHE_CREATION` is the writes that are kept five minutes, and `CACHE_CREATION_1H` the
    writes that are kept an hour.
    """

    INPUT = 'input'
    OUTPUT = 'output'
    CACHE_READ = 'cacheRead'
    CACHE_CREATION = 'cacheCreation'
    CACHE_CREATION_1H = 'cacheCreation1h'


class PromptLength(enum.StrEnum):
    """The `prompt_length` label's values: the side of 100,000 prompt tokens one request fell on.

    The list price of some models turns on it, so a request's tokens are counted under the side that request was
    billed on.
    """

    UP_TO_100K = 'upTo100k'
    OVER_100K = 'over100k'
