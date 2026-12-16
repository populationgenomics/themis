"""PromQL over the spend metrics, as the dashboard, the alert policies and the report phrase it.

Every producer writes through the Telemetry API, so each metric is a native Prometheus-style series on the
`prometheus_target` resource, selected by its bare name; Claude Code's two names carry dots, which classic PromQL
cannot parse, so those take the UTF-8 form `{"name", …}`. Every metric is a cumulative counter, and its window figure
is `increase`, which is exact on this backend: a cumulative counter carries its start time, so the first point of a
series counts in full.

Two producers write the request-token counter, and the `job` label of a series says which of them wrote it: the
sandbox job, which counts the agent's model requests, or one of the two convert workers. A producer's figure selects
its own `job` values (`AGENT`, `CONVERT`). The workspace's figure selects every `job`, so a producer that no figure
here selects still counts towards the total.

Every figure is in cents until `dollars` divides at display; nothing here is stored. The request-token counter is
priced by the program's tables (`cost_prices`): each rate card's token types at their list price as literal
multipliers, and a model priced by prompt length once per card (`request_cents`). Claude Code's figure is its own
USD figure scaled (`ci_cents`). A figure over no series is an empty vector, and a binary operator with an empty side
yields nothing, so where figures are summed each is guarded to zero (`guarded`).
"""

from __future__ import annotations

from collections.abc import Sequence

from themis_infra import claude_code_metrics, convert, cost_metrics, cost_prices, promql

_CENTS_PER_DOLLAR = 100
_TOKENS_PER_MTOK = 1_000_000
# Operators that bind looser than `/`: an expression with one at the top level needs parentheses before `/ 100`.
_LOOSER_THAN_DIVISION = frozenset({'+', '-', '==', '!=', '<', '<=', '>', '>=', 'and', 'or', 'unless'})

METRICS = frozenset({cost_metrics.REQUEST_TOKENS, claude_code_metrics.TOKEN_USAGE, claude_code_metrics.COST_USAGE})
"""Every metric the queries read, each a cumulative counter."""

AGENT = promql.equals(promql.JOB_LABEL, cost_metrics.SANDBOX_JOB)
"""Selects the request tokens of the agent: the series the sandbox job wrote."""
CONVERT = promql.among(promql.JOB_LABEL, convert.SERVICE_NAMES)
"""Selects the request tokens of conversion: the series the two convert workers wrote."""


def selector(name: str, *matchers: str) -> str:
    """The series of a spend metric, narrowed by label matchers (`promql.equals`, `AGENT`, `CONVERT`).

    Raises:
        KeyError: `name` is not one of the spend metrics.
    """
    if name not in METRICS:
        raise KeyError(f'not a spend metric: {name}')
    return promql.selector(name, *matchers)


def _aggregate(operator: str, expression: str, by: Sequence[str] = ()) -> str:
    if by:
        return f'{operator} by ({", ".join(by)}) ({expression})'
    return f'{operator}({expression})'


def increase(name: str, duration: str, *matchers: str, by: Sequence[str] = ()) -> str:
    """The summed increase of a counter over the trailing `duration`, one series per `by` combination."""
    return _aggregate('sum', f'increase({selector(name, *matchers)}[{duration}])', by)


def guarded(term: str) -> str:
    """`term`, or zero where it is empty: what a sum needs of an operand that can be an empty vector."""
    return f'({term} or vector(0))'


def summed(terms: Sequence[str]) -> str:
    """The sum of figures none of which can be empty, parenthesized; a single term stays bare.

    Raises:
        ValueError: No terms.
    """
    if not terms:
        raise ValueError('a sum needs at least one term')
    if len(terms) == 1:
        return terms[0]
    return '(' + ' + '.join(terms) + ')'


def _rate_cards(model: str) -> list[tuple[list[str], cost_prices.RateCard]]:
    """A priced model's rate cards, each with the matchers that select the tokens it prices.

    A model with one card takes every series of the model, whatever prompt length it names. A model priced by
    prompt length takes, per card, the series counted under that card's length.

    Raises:
        KeyError: Neither table prices `model`.
    """
    of_model = promql.equals(cost_metrics.MODEL_LABEL, model)
    by_prompt_length = cost_prices.LIST_PRICES_CENTS_PER_MTOK_BY_PROMPT_LENGTH.get(model)
    if by_prompt_length is None:
        return [([of_model], cost_prices.LIST_PRICES_CENTS_PER_MTOK[model])]
    return [
        ([of_model, promql.equals(cost_metrics.PROMPT_LENGTH_LABEL, prompt_length)], card)
        for prompt_length, card in by_prompt_length.items()
    ]


def request_cents(duration: str, *matchers: str, by: Sequence[str] = ()) -> str:
    """The list price of the request tokens counted over `duration`, in cents, one series per `by` combination.

    One term per rate card and token type: the increase of each series the card prices, times the card's price for
    that type. The terms are joined with `or`, which keeps every series of a label set the terms before it lack. Two
    terms never select one series, since they differ in model, token type or prompt length, so the union holds each
    priced series once and the sum over it is the spend. The figure is empty where no priced series has a point in
    the window. Tokens no rate card prices are in no term and contribute nothing, which `unpriced_request_tokens`
    watches for.

    Args:
        duration: The trailing window.
        *matchers: Narrow the series: `AGENT` or `CONVERT` for one producer, none for every producer.
        by: The labels the figure is split by.
    """
    priced = [
        f'increase({selector(cost_metrics.REQUEST_TOKENS, *matchers, *of_card, of_type)}[{duration}]) * {cents}'
        for model in cost_prices.priced_models()
        for of_card, card in _rate_cards(model)
        for token_type, cents in card.items()
        for of_type in [promql.equals(cost_metrics.TYPE_LABEL, token_type)]
    ]
    return f'{_aggregate("sum", " or ".join(priced), by)} / {_TOKENS_PER_MTOK}'


def agent_cents(duration: str, *, by: Sequence[str] = ()) -> str:
    """The agent's spend over `duration`, in cents: the sandbox job's request tokens at list price."""
    return request_cents(duration, AGENT, by=by)


def convert_cents(duration: str, *, by: Sequence[str] = ()) -> str:
    """Conversion spend over `duration`, in cents: the convert workers' request tokens at list price."""
    return request_cents(duration, CONVERT, by=by)


def spent(figure: str) -> str:
    """The series of a split figure that are above zero, so a chart draws no series for a label with no usage."""
    return f'{figure} > 0'


def unpriced_request_tokens(duration: str) -> str:
    """Request tokens over `duration`, by producer, model and type, that no rate card prices.

    Those are the tokens of a model neither table has, and the tokens of a model priced by prompt length whose
    series names a length it has no card for or names none, as a producer that does not record prompt length writes
    them. The second kind is also split by prompt length, so a series says which length lacks a card and carries no
    such label where the tokens named none. Every producer's series are read. The parts are joined with `or` and
    parenthesized, so a comparison applies to all of them.
    """
    key = (promql.JOB_LABEL, cost_metrics.MODEL_LABEL, cost_metrics.TYPE_LABEL)
    outside_tables = promql.not_among(cost_metrics.MODEL_LABEL, cost_prices.priced_models())
    unpriced = [increase(cost_metrics.REQUEST_TOKENS, duration, outside_tables, by=key)]
    for model, cards in sorted(cost_prices.LIST_PRICES_CENTS_PER_MTOK_BY_PROMPT_LENGTH.items()):
        of_model = promql.equals(cost_metrics.MODEL_LABEL, model)
        outside_cards = promql.not_among(cost_metrics.PROMPT_LENGTH_LABEL, cards)
        by_length = (*key, cost_metrics.PROMPT_LENGTH_LABEL)
        unpriced.append(increase(cost_metrics.REQUEST_TOKENS, duration, of_model, outside_cards, by=by_length))
    if len(unpriced) == 1:
        return unpriced[0]
    return '(' + ' or '.join(unpriced) + ')'


def ci_dollars(duration: str, *, by: Sequence[str] = ()) -> str:
    """Claude Code's CI spend over `duration`, in USD: its own figure, from its own price table."""
    return increase(claude_code_metrics.COST_USAGE, duration, by=by)


def ci_cents(duration: str) -> str:
    """Claude Code's CI spend over `duration`, in cents, for summing with the other producers'."""
    return f'{ci_dollars(duration)} * {_CENTS_PER_DOLLAR}'


def workspace_cents(duration: str) -> str:
    """Every producer's spend over `duration` as one figure, in cents.

    The request tokens of every `job` at list price, and Claude Code's own figure. Each can be empty, so each is
    guarded.
    """
    return summed([guarded(request_cents(duration)), guarded(ci_cents(duration))])


def _has_loose_top_level_operator(expression: str) -> bool:
    depth = 0
    for token in expression.split(' '):
        if depth == 0 and token in _LOOSER_THAN_DIVISION:
            return True
        depth += token.count('(') - token.count(')')
    return False


def dollars(cents: str) -> str:
    """A cents figure in dollars, for display; the metrics hold cents."""
    if _has_loose_top_level_operator(cents):
        cents = f'({cents})'
    return f'{cents} / {_CENTS_PER_DOLLAR}'
