"""The spend dashboard reads only the spend metrics, in the units its widgets say, laid out inside its grid."""

from __future__ import annotations

import itertools
import json
import re
from typing import NamedTuple

import pytest

from themis_infra import capture, claude_code_metrics, cost_metrics, cost_prices, cost_promql, promql

_DASHBOARD_CHAIN = ['themis:infra:CostDashboard', 'gcp:monitoring/dashboard:Dashboard']
# A metric name as it can appear in a query: a bare identifier that is not a call, or quoted inside the braces.
_IDENTIFIER = re.compile(r'(?<![A-Za-z0-9_:])[A-Za-z_:][A-Za-z0-9_:]*')
_QUOTED_NAME = re.compile(r'\{"([^"]+)"')
# What a bare identifier can be besides a metric name, once calls are set aside.
_KEYWORDS = frozenset({'and', 'or', 'unless', 'bool', 'offset', 'group_left', 'group_right'})
# Label matchers (a `${variable}` inside them has braces of its own), string literals, grouping lists and ranges:
# identifiers inside them are labels, variables or arguments, not metrics.
_NOT_A_METRIC = re.compile(r'\{(?:[^{}]|\$\{[^}]*\})*\}|"[^"]*"|\b(?:by|on|ignoring|without)\s*\([^)]*\)|\[[^\]]*\]')
# A literal multiplier on a token figure: the price a rate card supplies, whole cents or not.
_MULTIPLIER = re.compile(r'\) \* (\d+(?:\.\d+)?)(?![\d.])')
# The cents-to-dollars division, as distinct from the per-million-tokens one.
_CENTS_TO_DOLLARS = re.compile(r'/ 100(?!\d)')


class _Tile(NamedTuple):
    title: str
    kind: str
    x: int
    y: int
    width: int
    height: int


class _Query(NamedTuple):
    section: int
    """Which section header the widget sits under, counting from the top."""
    title: str
    unit: str
    """The y-axis label of a chart; a scorecard's title, which carries its unit."""
    promql: str


def _mapping(value: object) -> dict[str, object]:
    assert isinstance(value, dict), value
    return value


def _sequence(value: object) -> list[object]:
    assert isinstance(value, list), value
    return value


def _int(value: object) -> int:
    assert isinstance(value, int), value
    return value


def _layout(dashboard: dict[str, object]) -> tuple[int, list[dict[str, object]]]:
    layout = _mapping(dashboard['mosaicLayout'])
    return _int(layout['columns']), [_mapping(tile) for tile in _sequence(layout['tiles'])]


def _tiles(dashboard: dict[str, object]) -> list[_Tile]:
    _, tiles = _layout(dashboard)
    found = []
    for tile in tiles:
        widget = _mapping(tile['widget'])
        [kind] = [key for key in widget if key != 'title']
        found.append(
            _Tile(
                title=str(widget.get('title', '')),
                kind=kind,
                x=_int(tile.get('xPos', 0)),
                y=_int(tile.get('yPos', 0)),
                width=_int(tile['width']),
                height=_int(tile['height']),
            )
        )
    return found


def _queries(dashboard: dict[str, object]) -> list[_Query]:
    """Every `timeSeriesQuery` a widget carries, with the unit the widget states for it and the section it is in."""
    queries = []
    section = -1
    _, tiles = _layout(dashboard)
    for tile in sorted(tiles, key=lambda tile: (_int(tile.get('yPos', 0)), _int(tile.get('xPos', 0)))):
        widget = _mapping(tile['widget'])
        title = str(widget.get('title', ''))
        if 'sectionHeader' in widget:
            section += 1
        if 'scorecard' in widget:
            query = _mapping(_mapping(widget['scorecard'])['timeSeriesQuery'])
            assert set(query) == {'prometheusQuery'}, query
            queries.append(_Query(section, title, title, str(query['prometheusQuery'])))
        if 'xyChart' in widget:
            chart = _mapping(widget['xyChart'])
            unit = str(_mapping(chart['yAxis'])['label'])
            for data_set in _sequence(chart['dataSets']):
                query = _mapping(_mapping(data_set)['timeSeriesQuery'])
                assert set(query) == {'prometheusQuery'}, query
                queries.append(_Query(section, title, unit, str(query['prometheusQuery'])))
    return queries


def _metric_names(promql: str) -> set[str]:
    """Every metric name a query reads: the quoted ones, and each bare identifier that is not a call or a keyword."""
    quoted = set(_QUOTED_NAME.findall(promql))
    stripped = _NOT_A_METRIC.sub('', promql)
    bare = set()
    for match in _IDENTIFIER.finditer(stripped):
        is_call = stripped[match.end() :].lstrip().startswith('(')
        if not is_call and match.group() not in _KEYWORDS:
            bare.add(match.group())
    return quoted | bare


@pytest.fixture(scope='module')
def dashboard(program: capture.Capture) -> dict[str, object]:
    [registration] = [r for urn, r in program.resources.items() if capture.urn_type_chain(urn) == _DASHBOARD_CHAIN]
    return _mapping(json.loads(str(registration.state['dashboardJson'])))


def test_every_query_reads_only_the_spend_metrics(dashboard: dict[str, object]) -> None:
    queries = _queries(dashboard)
    assert queries
    for query in queries:
        # The builders select by name, never by an `__name__` matcher the name tokenizer would not see.
        assert '__name__' not in query.promql, query
        names = _metric_names(query.promql)
        assert names, query
        assert names <= cost_promql.METRICS, (query.title, names - cost_promql.METRICS)


def test_a_dotted_name_appears_only_in_its_quoted_form(dashboard: dict[str, object]) -> None:
    for query in _queries(dashboard):
        for name in (claude_code_metrics.TOKEN_USAGE, claude_code_metrics.COST_USAGE):
            bare = query.promql.replace(f'{{"{name}"', '')
            assert name not in bare, query


def _section_titles(dashboard: dict[str, object]) -> list[str]:
    """The title of each section header, from the top: a query's `section` indexes this list."""
    _, tiles = _layout(dashboard)
    headers = [tile for tile in tiles if 'sectionHeader' in _mapping(tile['widget'])]
    return [
        str(_mapping(tile['widget'])['title']) for tile in sorted(headers, key=lambda tile: _int(tile.get('yPos', 0)))
    ]


def _request_token_selectors(promql_query: str) -> list[str]:
    """The label matchers of each selector over the request-token counter in a query."""
    return re.findall(rf'{cost_metrics.REQUEST_TOKENS}\{{(.*?)\}}\[', promql_query)


@pytest.mark.parametrize(
    ('section', 'producer'), [('Agent', cost_promql.AGENT), ('Convert worker', cost_promql.CONVERT)]
)
def test_a_producers_section_reads_the_request_tokens_of_its_own_job_alone(
    dashboard: dict[str, object], section: str, producer: str
) -> None:
    # Both producers write one metric name, so a selector without the section's `job` matcher would draw the other
    # producer's tokens in this section too.
    titles = _section_titles(dashboard)
    queries = [query for query in _queries(dashboard) if titles[query.section] == section]
    assert queries
    for query in queries:
        selectors = _request_token_selectors(query.promql)
        assert selectors, query
        for matchers in selectors:
            assert matchers == producer or matchers.startswith(f'{producer}, '), (query.title, matchers)


def test_the_chart_by_producer_draws_each_producers_figure_as_a_series_of_its_own(dashboard: dict[str, object]) -> None:
    [chart] = [
        _mapping(_mapping(tile['widget'])['xyChart'])
        for tile in _layout(dashboard)[1]
        if _mapping(tile['widget']).get('title') == 'Spend per rolling hour, by producer'
    ]
    series = {
        str(_mapping(data_set)['legendTemplate']): str(
            _mapping(_mapping(data_set)['timeSeriesQuery'])['prometheusQuery']
        )
        for data_set in _sequence(chart['dataSets'])
    }
    assert series == {
        'agent': cost_promql.dollars(cost_promql.agent_cents('1h')),
        'convert worker': cost_promql.dollars(cost_promql.convert_cents('1h')),
        'CI': cost_promql.ci_dollars('1h'),
    }


def test_the_agents_spend_is_split_by_model_and_by_execution(dashboard: dict[str, object]) -> None:
    # A fallback model that answered shows as a model of its own, and one runaway run as one execution.
    titles = _section_titles(dashboard)
    priced = [q for q in _queries(dashboard) if titles[q.section] == 'Agent' and 'USD' in q.unit]
    split_by = {re.findall(r'sum by \((\w+)\) \(', query.promql)[0] for query in priced}
    assert split_by == {cost_metrics.MODEL_LABEL, promql.INSTANCE_LABEL}


def test_every_dollar_figure_divides_cents_by_100_exactly_once(dashboard: dict[str, object]) -> None:
    # The metrics hold cents; Claude Code's cost counter alone is already USD, and a widget reading only it converts
    # nothing. Every other USD widget converts once, and no other widget converts at all.
    for query in _queries(dashboard):
        native_usd = _metric_names(query.promql) == {claude_code_metrics.COST_USAGE}
        expected = 1 if 'USD' in query.unit and not native_usd else 0
        assert len(_CENTS_TO_DOLLARS.findall(query.promql)) == expected, query


def _table_prices() -> set[str]:
    cards = [
        *cost_prices.LIST_PRICES_CENTS_PER_MTOK.values(),
        *(
            card
            for cards in cost_prices.LIST_PRICES_CENTS_PER_MTOK_BY_PROMPT_LENGTH.values()
            for card in cards.values()
        ),
    ]
    return {str(cents) for card in cards for cents in card.values()}


def test_every_multiplier_on_request_tokens_is_a_table_price(dashboard: dict[str, object]) -> None:
    # The price table is rendered into the queries over the token counter as literals; a figure multiplied by
    # anything else is mispriced. Scoped to the queries reading the token counter alone: a workspace total also
    # carries the cents-per-dollar factor on its CI term.
    of_tokens = [q for q in _queries(dashboard) if _metric_names(q.promql) == {cost_metrics.REQUEST_TOKENS}]
    priced = [q for q in of_tokens if 'USD' in q.unit]
    assert priced
    for query in of_tokens:
        multipliers = set(_MULTIPLIER.findall(query.promql))
        assert multipliers <= _table_prices(), (query.title, multipliers - _table_prices())
        if query in priced:
            assert multipliers, query
            assert f'{cost_metrics.MODEL_LABEL}=' in query.promql, query


def test_the_workspace_totals_only_other_multiplier_is_cents_per_dollar(dashboard: dict[str, object]) -> None:
    totals = [q for q in _queries(dashboard) if _metric_names(q.promql) > {cost_metrics.REQUEST_TOKENS}]
    assert totals
    for query in totals:
        [window] = set(re.findall(r'\[(\w+)\]', query.promql))
        # The CI term is USD scaled to cents; every other multiplier prices tokens.
        ci_in_cents = f'{cost_promql.ci_cents(window)} or vector(0))'
        assert ci_in_cents in query.promql, query
        rest = query.promql.replace(ci_in_cents, '')
        assert set(_MULTIPLIER.findall(rest)) <= _table_prices(), query


def test_every_chart_labels_its_axis_with_a_unit(dashboard: dict[str, object]) -> None:
    charts = [query for query in _queries(dashboard) if query.unit != query.title]
    assert charts
    for query in charts:
        assert query.unit.strip(), query


def test_the_scorecards_are_the_workspace_figure_over_distinct_windows(dashboard: dict[str, object]) -> None:
    # The one figure every producer is summed into (its guards are `cost_promql.workspace_cents`'s), in dollars,
    # over a different window each.
    scorecards = [query for query in _queries(dashboard) if query.unit == query.title]
    assert scorecards
    windows = []
    for query in scorecards:
        [window] = set(re.findall(r'\[(\w+)\]', query.promql))
        windows.append(window)
        assert query.promql == cost_promql.dollars(cost_promql.workspace_cents(window)), query
    assert len(set(windows)) == len(windows)


def test_tiles_fit_the_grid_without_overlap(dashboard: dict[str, object]) -> None:
    columns, _ = _layout(dashboard)
    tiles = _tiles(dashboard)
    for tile in tiles:
        assert tile.x >= 0, tile
        assert tile.x + tile.width <= columns, tile
        assert tile.width >= 1, tile
        assert tile.height >= 1, tile
    for a, b in itertools.combinations(tiles, 2):
        disjoint_x = a.x + a.width <= b.x or b.x + b.width <= a.x
        disjoint_y = a.y + a.height <= b.y or b.y + b.height <= a.y
        assert disjoint_x or disjoint_y, (a.title, b.title)


def _defaults(value: object, path: str = '') -> list[str]:
    """The paths under `value` that hold a field's default: zero, false, an empty string or an empty collection."""
    if isinstance(value, dict):
        nested = [found for key, item in value.items() for found in _defaults(item, f'{path}.{key}')]
        return nested if value else [path]
    if isinstance(value, list):
        nested = [found for index, item in enumerate(value) for found in _defaults(item, f'{path}[{index}]')]
        return nested if value else [path]
    return [] if value else [path]


def test_the_dashboard_declares_no_field_at_its_default(dashboard: dict[str, object]) -> None:
    # The Monitoring API returns no field that is at its default, so a declared one differs from the stored
    # dashboard at every deploy and each deploy writes the dashboard again.
    assert _defaults(dashboard) == []
