"""The PromQL builders: the selector follows the name, a producer's figure reads its own series, dollars divide once."""

from __future__ import annotations

import decimal
import re
from collections.abc import Callable

import pytest

from themis_infra import claude_code_metrics, convert, cost_metrics, cost_prices, cost_promql, promql

_NOT_IN_TABLE = 'claude-3-opus-20240229'
_AWKWARD_VALUES = ('claude-3.5', 'back\\slash', 'quo"te', 'a|b')
# The `job` label of a series of each producer, and of a workload that no figure here selects by name.
_SANDBOX_JOB = 'themis-sandbox'
_CONVERT_JOBS = ('themis-convert-worker', 'themis-convert-bulk-worker')
_ANOTHER_JOB = 'themis-another-producer'


# One label matcher of a selector: the label, the operator and the string literal's body.
_MATCHER = re.compile(r'(\w+)(=~|!~|!=|=)"((?:[^"\\]|\\.)*)"')


def _decode_string_literal(literal: str) -> str:
    """What PromQL reads from a double-quoted string: the quotes off, the escaped backslash and quote restored."""
    assert literal.startswith('"')
    assert literal.endswith('"')
    return re.sub(r'\\([\\"])', r'\1', literal[1:-1])


def test_a_legacy_name_selects_bare_and_a_dotted_name_selects_quoted() -> None:
    assert cost_promql.selector(cost_metrics.REQUEST_TOKENS) == cost_metrics.REQUEST_TOKENS
    assert (
        cost_promql.selector(cost_metrics.REQUEST_TOKENS, 'model="m"', 'type="input"')
        == f'{cost_metrics.REQUEST_TOKENS}{{model="m", type="input"}}'
    )
    assert cost_promql.selector(claude_code_metrics.COST_USAGE) == f'{{"{claude_code_metrics.COST_USAGE}"}}'
    assert (
        cost_promql.selector(claude_code_metrics.TOKEN_USAGE, 'type="input"')
        == f'{{"{claude_code_metrics.TOKEN_USAGE}", type="input"}}'
    )


def test_a_name_no_producer_writes_is_refused() -> None:
    with pytest.raises(KeyError, match='not a spend metric'):
        cost_promql.selector('themis_anthropic_session_list_cost')


@pytest.mark.parametrize('name', sorted(cost_promql.METRICS))
def test_a_counters_window_figure_is_its_increase(name: str) -> None:
    assert cost_promql.increase(name, '1h', by=['x']) == f'sum by (x) (increase({cost_promql.selector(name)}[1h]))'


def test_a_dotted_model_id_is_matched_literally() -> None:
    assert promql.not_among('model', ['claude-3.5', 'c']) == 'model!~"^(c|claude-3\\\\.5)$"'
    assert promql.equals('model', 'claude-3.5') == 'model="claude-3.5"'


@pytest.mark.parametrize('value', _AWKWARD_VALUES)
def test_matchers_survive_both_escaping_layers(value: str) -> None:
    # Decoded as PromQL decodes the string, the equality matcher is the value itself and the RE2 accepts it — and
    # nothing that differs by a metacharacter's reading.
    [equal] = re.findall(r'^model=(".*")$', promql.equals('model', value))
    assert _decode_string_literal(equal) == value
    [literal] = re.findall(r'^model!~(".*")$', promql.not_among('model', [value, 'other']))
    regex = re.compile(_decode_string_literal(literal))
    assert regex.fullmatch(value)
    assert regex.fullmatch('other')
    assert not regex.fullmatch(value.replace('.', 'x').replace('|', 'x') + 'x')


def test_a_sum_adds_its_terms_bare_and_a_guard_reads_an_empty_term_as_zero() -> None:
    assert cost_promql.summed(['a', 'b']) == '(a + b)'
    assert cost_promql.summed(['a']) == 'a'
    assert cost_promql.guarded('a') == '(a or vector(0))'
    with pytest.raises(ValueError, match='at least one'):
        cost_promql.summed([])


def test_the_workspace_total_is_the_request_tokens_of_every_job_and_ci_each_guarded(
    top_level_terms: Callable[[str], list[str]],
) -> None:
    total = cost_promql.workspace_cents('1h')
    tokens, ci = top_level_terms(total)
    # Either can be empty, and a sum with an empty side is empty.
    assert tokens == f'({cost_promql.request_cents("1h")} or vector(0))'
    assert ci == f'(sum(increase({{"{claude_code_metrics.COST_USAGE}"}}[1h])) * 100 or vector(0))'
    assert f'{promql.JOB_LABEL}=' not in tokens
    assert set(re.findall(r'\[(\w+)\]', total)) == {'1h'}


def test_a_producers_figure_selects_the_job_values_that_its_series_carry() -> None:
    # The sandbox worker exports under its service name, and a convert worker under its Cloud Run service's name.
    [sandbox_job] = re.findall(r'^job="(.*)"$', cost_promql.AGENT)
    assert sandbox_job == _SANDBOX_JOB
    assert set(convert.SERVICE_NAMES) == set(_CONVERT_JOBS)
    [literal] = re.findall(r'^job=~(".*")$', cost_promql.CONVERT)
    regex = re.compile(_decode_string_literal(literal))
    for job in _CONVERT_JOBS:
        assert regex.fullmatch(job), job
    assert not regex.fullmatch(_SANDBOX_JOB)
    assert not regex.fullmatch(f'{_CONVERT_JOBS[0]}-2')


def test_request_cents_is_one_sum_over_a_union_of_priced_increases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cost_prices, 'LIST_PRICES_CENTS_PER_MTOK', {'m': {'input': 200, 'output': 1000}})
    monkeypatch.setattr(cost_prices, 'LIST_PRICES_CENTS_PER_MTOK_BY_PROMPT_LENGTH', {})
    tokens = cost_metrics.REQUEST_TOKENS
    assert cost_promql.request_cents('1h', 'job="j"', by=['instance']) == (
        f'sum by (instance) (increase({tokens}{{job="j", model="m", type="input"}}[1h]) * 200'
        f' or increase({tokens}{{job="j", model="m", type="output"}}[1h]) * 1000)'
        ' / 1000000'
    )
    assert cost_promql.agent_cents('1h') == cost_promql.request_cents('1h', cost_promql.AGENT)
    assert cost_promql.convert_cents('1h', by=['model']) == cost_promql.request_cents(
        '1h', cost_promql.CONVERT, by=['model']
    )


def test_a_model_priced_by_prompt_length_prices_each_side_of_the_boundary_at_its_own_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A request over the boundary pays the higher card on every token of it, so neither card may price the other
    # side's tokens, and none may be priced whatever their length.
    monkeypatch.setattr(cost_prices, 'LIST_PRICES_CENTS_PER_MTOK', {})
    monkeypatch.setattr(
        cost_prices,
        'LIST_PRICES_CENTS_PER_MTOK_BY_PROMPT_LENGTH',
        {'m': {'upTo100k': {'input': 10}, 'over100k': {'input': 50}}},
    )
    tokens = cost_metrics.REQUEST_TOKENS
    assert cost_promql.request_cents('1h') == (
        f'sum(increase({tokens}{{model="m", prompt_length="upTo100k", type="input"}}[1h]) * 10'
        f' or increase({tokens}{{model="m", prompt_length="over100k", type="input"}}[1h]) * 50)'
        ' / 1000000'
    )


def test_a_price_that_is_not_whole_cents_renders_as_written(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cost_prices, 'LIST_PRICES_CENTS_PER_MTOK', {'m': {'cacheCreation': decimal.Decimal('12.5')}})
    monkeypatch.setattr(cost_prices, 'LIST_PRICES_CENTS_PER_MTOK_BY_PROMPT_LENGTH', {})
    assert cost_promql.request_cents('1h').endswith('[1h]) * 12.5) / 1000000')


def test_a_split_figure_keeps_only_the_series_above_zero_and_divides_whole() -> None:
    by_model = cost_promql.spent(cost_promql.agent_cents('1h', by=[cost_metrics.MODEL_LABEL]))
    assert by_model.startswith(f'sum by ({cost_metrics.MODEL_LABEL}) (')
    assert by_model.endswith(' / 1000000 > 0')
    # A comparison binds looser than `/`, so the whole figure is divided and not the zero it is compared with.
    assert cost_promql.dollars(by_model) == f'({by_model}) / 100'


def test_unpriced_usage_is_every_model_outside_the_tables() -> None:
    unpriced = cost_promql.unpriced_request_tokens('1h')
    assert f'sum by ({promql.JOB_LABEL}, {cost_metrics.MODEL_LABEL}, {cost_metrics.TYPE_LABEL}) (increase(' in unpriced
    [literal] = re.findall(rf'{cost_metrics.MODEL_LABEL}!~(".*?")\}}', unpriced)
    regex = re.compile(_decode_string_literal(literal))
    for model in cost_prices.priced_models():
        assert regex.fullmatch(model), model
    assert not regex.fullmatch(_NOT_IN_TABLE)
    assert literal.count('|') == len(cost_prices.priced_models()) - 1


@pytest.mark.parametrize('model', sorted(cost_prices.LIST_PRICES_CENTS_PER_MTOK_BY_PROMPT_LENGTH))
def test_unpriced_usage_is_also_a_model_priced_by_prompt_length_counted_under_no_card(model: str) -> None:
    # Its rate cards select by prompt length, so tokens naming none (an empty label, to a matcher) or one without a
    # card would otherwise be priced at nothing with the model's row in place.
    unpriced = cost_promql.unpriced_request_tokens('1h')
    [literal] = re.findall(
        rf'{cost_metrics.MODEL_LABEL}="{re.escape(model)}", {cost_metrics.PROMPT_LENGTH_LABEL}!~(".*?")\}}', unpriced
    )
    regex = re.compile(_decode_string_literal(literal))
    for prompt_length in cost_metrics.PROMPT_LENGTHS:
        assert regex.fullmatch(prompt_length), prompt_length
    assert not regex.fullmatch('')
    assert not regex.fullmatch('over200k')
    # Split by prompt length too, so a series says which length has no card.
    key = (
        f'{promql.JOB_LABEL}, {cost_metrics.MODEL_LABEL}, {cost_metrics.TYPE_LABEL}, {cost_metrics.PROMPT_LENGTH_LABEL}'
    )
    of_model = f'{cost_metrics.REQUEST_TOKENS}{{{cost_metrics.MODEL_LABEL}="{model}", '
    assert f'sum by ({key}) (increase({of_model}' in unpriced


def _selects(matchers: str, series: dict[str, str]) -> bool:
    """Whether a selector's matchers select `series`; a label the series lacks reads as empty, as PromQL has it."""
    for label, operator, literal in _MATCHER.findall(matchers):
        value = series.get(label, '')
        text = _decode_string_literal(f'"{literal}"')
        selected = {
            '=': value == text,
            '!=': value != text,
            '=~': re.fullmatch(text, value) is not None,
            '!~': re.fullmatch(text, value) is None,
        }[operator]
        if not selected:
            return False
    return True


def _selecting(query: str, series: dict[str, str]) -> int:
    """How many of the query's selectors over the request-token counter select `series`."""
    selectors = re.findall(rf'{cost_metrics.REQUEST_TOKENS}\{{(.*?)\}}\[', query)
    assert selectors, query
    return sum(_selects(matchers, series) for matchers in selectors)


@pytest.mark.parametrize('job', [_SANDBOX_JOB, *_CONVERT_JOBS, _ANOTHER_JOB])
@pytest.mark.parametrize('prompt_length', [*cost_metrics.PROMPT_LENGTHS, None, 'over200k'])
@pytest.mark.parametrize('token_type', cost_metrics.TOKEN_TYPES)
@pytest.mark.parametrize('model', [*cost_prices.priced_models(), _NOT_IN_TABLE])
def test_every_series_is_priced_by_one_rate_card_or_reported_unpriced(
    model: str, token_type: str, prompt_length: str | None, job: str
) -> None:
    # Never both and never neither, whichever producer wrote the series and whichever token type it counts: a
    # series two terms select is counted twice, and one no term selects is spend that reaches neither the dashboard
    # nor the alert.
    series = {
        promql.JOB_LABEL: job,
        cost_metrics.MODEL_LABEL: model,
        cost_metrics.TYPE_LABEL: token_type,
        cost_metrics.STOP_REASON_LABEL: 'end_turn',
    }
    if prompt_length is not None:
        series[cost_metrics.PROMPT_LENGTH_LABEL] = prompt_length
    priced = _selecting(cost_promql.request_cents('1h'), series)
    unpriced = _selecting(cost_promql.unpriced_request_tokens('1h'), series)
    assert priced + unpriced == 1, (priced, unpriced)
    # One rate card prices a model's tokens whatever their prompt length; a card of several prices only its own.
    has_a_card = model in cost_prices.LIST_PRICES_CENTS_PER_MTOK or (
        model in cost_prices.LIST_PRICES_CENTS_PER_MTOK_BY_PROMPT_LENGTH
        and prompt_length in cost_prices.LIST_PRICES_CENTS_PER_MTOK_BY_PROMPT_LENGTH[model]
    )
    assert priced == int(has_a_card)


@pytest.mark.parametrize(
    ('job', 'in_the_agents_figure', 'in_the_convert_figure'),
    [
        (_SANDBOX_JOB, 1, 0),
        (_CONVERT_JOBS[0], 0, 1),
        (_CONVERT_JOBS[1], 0, 1),
        (_ANOTHER_JOB, 0, 0),
    ],
)
def test_a_priced_series_is_in_its_producers_figure_alone_and_in_the_workspace_total(
    job: str, in_the_agents_figure: int, in_the_convert_figure: int
) -> None:
    # A series in both producers' figures would be spend shown twice, and one in neither figure and not in the
    # total would be spend that no surface shows.
    series = {
        promql.JOB_LABEL: job,
        cost_metrics.MODEL_LABEL: 'claude-sonnet-5',
        cost_metrics.TYPE_LABEL: 'output',
        cost_metrics.STOP_REASON_LABEL: 'end_turn',
        cost_metrics.PROMPT_LENGTH_LABEL: 'upTo100k',
    }
    assert _selecting(cost_promql.agent_cents('1h'), series) == in_the_agents_figure
    assert _selecting(cost_promql.convert_cents('1h'), series) == in_the_convert_figure
    assert _selecting(cost_promql.workspace_cents('1h'), series) == 1


def test_the_unpriced_parts_compare_as_one(monkeypatch: pytest.MonkeyPatch) -> None:
    # `or` binds looser than a comparison: unparenthesized, `> 0` would apply to the last part alone.
    several = cost_promql.unpriced_request_tokens('1h')
    assert ') or sum by (' in several
    assert several.startswith('(sum by (')
    assert several.endswith(')')
    # The opening parenthesis closes at the very end, so it encloses every part.
    depth = 0
    for position, char in enumerate(several):
        depth += (char == '(') - (char == ')')
        assert depth > 0 or position == len(several) - 1, several[: position + 1]

    monkeypatch.setattr(cost_prices, 'LIST_PRICES_CENTS_PER_MTOK_BY_PROMPT_LENGTH', {})
    one = cost_promql.unpriced_request_tokens('1h')
    assert ' or ' not in one
    assert one.startswith('sum by (')


@pytest.mark.parametrize(
    ('cents', 'expected'),
    [
        ('sum(x)', 'sum(x) / 100'),
        ('sum by (a) (x) / 3600 * 8', 'sum by (a) (x) / 3600 * 8 / 100'),
        ('sum(x) - sum(y)', '(sum(x) - sum(y)) / 100'),
        ('sum(x) or vector(0)', '(sum(x) or vector(0)) / 100'),
        ('(sum(x) - sum(y))', '(sum(x) - sum(y)) / 100'),
        # A comparison binds looser than `/` too: bare, `sum(x) > 0 / 100` would compare against a hundredth.
        ('sum(x) > 0', '(sum(x) > 0) / 100'),
        ('sum(x) != 0', '(sum(x) != 0) / 100'),
        ('sum(x) <= sum(y)', '(sum(x) <= sum(y)) / 100'),
    ],
)
def test_dollars_parenthesize_what_binds_looser_than_division(cents: str, expected: str) -> None:
    assert cost_promql.dollars(cents) == expected
