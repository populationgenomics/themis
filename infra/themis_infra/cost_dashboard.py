"""The spend dashboard (`docs/design/cost-monitoring.md`): every producer's Anthropic spend, read from the metrics.

One Cloud Monitoring dashboard in four sections, top to bottom: the workspace total across producers, then one
section per producer. The agent and the convert worker each have the request-token counter's series of their own
`job`, priced by the program's table, and Claude Code in CI has its own counters. Every query is PromQL
(`cost_promql`); the dashboard holds no data and fixes no time range, so whatever range the viewer picks is drawn
from the series (Monitoring keeps 24 months).

- `CostDashboard` — the dashboard resource, and its console URL.
- `dashboard_json` — the dashboard, as the JSON the Monitoring API takes.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import NamedTuple

import pulumi
import pulumi_gcp as gcp

from themis_infra import claude_code_metrics, cost_metrics, cost_promql, promql

_COLUMNS = 12
_HEADER_HEIGHT = 1
_ABOUT_HEIGHT = 2
_SCORECARD_HEIGHT = 4
_CHART_HEIGHT = 6
# The rolling window every chart shares; the workspace scorecards read a day, a week and a month.
_HOUR = '1h'
# How many executions of the sandbox job the by-execution chart draws.
_TOP_EXECUTIONS = 10

_Widget = dict[str, object]


class _Row(NamedTuple):
    widgets: Sequence[_Widget]
    height: int


class _Section(NamedTuple):
    title: str
    subtitle: str
    about: str
    rows: Sequence[_Row]


class _Series(NamedTuple):
    query: str
    legend: str


def _label(name: str) -> str:
    return '${' + name + '}'


def _header(title: str, subtitle: str) -> _Widget:
    return {'title': title, 'sectionHeader': {'subtitle': subtitle, 'dividerBelow': True}}


def _text(content: str) -> _Widget:
    return {'text': {'content': content, 'format': 'MARKDOWN'}}


def _scorecard(title: str, query: str) -> _Widget:
    return {
        'title': title,
        'scorecard': {
            'timeSeriesQuery': {'prometheusQuery': query},
            'sparkChartView': {'sparkChartType': 'SPARK_LINE'},
        },
    }


def _chart(title: str, series: Sequence[_Series], *, unit: str, stacked: bool) -> _Widget:
    return {
        'title': title,
        'xyChart': {
            'dataSets': [
                {
                    'timeSeriesQuery': {'prometheusQuery': s.query},
                    'plotType': 'STACKED_AREA' if stacked else 'LINE',
                    'legendTemplate': s.legend,
                }
                for s in series
            ],
            'yAxis': {'label': unit, 'scale': 'LINEAR'},
            'chartOptions': {'mode': 'COLOR'},
        },
    }


def _workspace() -> _Section:
    def spend(duration: str) -> str:
        return cost_promql.dollars(cost_promql.workspace_cents(duration))

    by_producer = [
        _Series(cost_promql.dollars(cost_promql.agent_cents(_HOUR)), 'agent'),
        _Series(cost_promql.dollars(cost_promql.convert_cents(_HOUR)), 'convert worker'),
        _Series(cost_promql.ci_dollars(_HOUR), 'CI'),
    ]
    return _Section(
        title='Workspace',
        subtitle='Every producer, at list price',
        about=(
            'Anthropic spend in USD at list price. The agent and the convert worker count the tokens of their own '
            "Messages API requests in one counter, which the program's list-price table prices, and Claude Code in "
            'CI reports the USD figure it computes itself. Every window figure is the increase of a counter. The '
            'totals price the request tokens of every `job`, so they include a producer that the chart below does '
            'not draw, and they guard each part to zero, so one with no data does not blank the sum.'
        ),
        rows=[
            _Row(
                [
                    _scorecard('Spend, last 24 h (USD)', spend('24h')),
                    _scorecard('Spend, last 7 d (USD)', spend('7d')),
                    _scorecard('Spend, last 30 d (USD)', spend('30d')),
                ],
                _SCORECARD_HEIGHT,
            ),
            _Row(
                [_chart('Spend per rolling hour, by producer', by_producer, unit='USD per rolling hour', stacked=True)],
                _CHART_HEIGHT,
            ),
        ],
    )


def _tokens_by(producer: str, label: str) -> list[_Series]:
    """One producer's request tokens per rolling hour, one series per value of `label`."""
    return [_Series(cost_promql.increase(cost_metrics.REQUEST_TOKENS, _HOUR, producer, by=[label]), _label(label))]


def _agent() -> _Section:
    model = cost_metrics.MODEL_LABEL
    execution = promql.INSTANCE_LABEL
    dollars_by_model = [
        _Series(cost_promql.dollars(cost_promql.spent(cost_promql.agent_cents(_HOUR, by=[model]))), _label(model))
    ]
    by_execution = cost_promql.dollars(cost_promql.agent_cents(_HOUR, by=[execution]))
    dollars_by_execution = [_Series(f'topk({_TOP_EXECUTIONS}, {by_execution})', _label(execution))]
    return _Section(
        title='Agent',
        subtitle="The sandbox job's model requests; dollars derived from the price table",
        about=(
            "The request-token counter as the sandbox job writes it: the tokens of every attempt of the agent's "
            'model requests, by the model that ran the attempt, token type, stop reason and prompt length. Dollars '
            'are derived at query time from the tables in `infra/themis_infra/cost_prices.py`, so usage those '
            'tables have no rate card for prices at nothing here, shows in the tokens by model, and raises the '
            'unpriced-usage alert. A fallback '
            'model that answered shows as a model of its own, and the attempt it replaced has the stop reason '
            '`refusal`. Each execution of the job writes series of its own, with its id as `instance`. An '
            'execution that is killed before its last export is missing what it counted in its last minute.'
        ),
        rows=[
            _Row(
                [
                    _chart(
                        'Derived spend per rolling hour, by model',
                        dollars_by_model,
                        unit='USD per rolling hour, derived',
                        stacked=True,
                    ),
                    _chart(
                        f'Derived spend per rolling hour, by execution (top {_TOP_EXECUTIONS})',
                        dollars_by_execution,
                        unit='USD per rolling hour, derived',
                        stacked=False,
                    ),
                ],
                _CHART_HEIGHT,
            ),
            _Row(
                [
                    _chart(
                        'Tokens per rolling hour, by type',
                        _tokens_by(cost_promql.AGENT, cost_metrics.TYPE_LABEL),
                        unit='tokens per rolling hour',
                        stacked=True,
                    ),
                    _chart(
                        'Tokens per rolling hour, by model',
                        _tokens_by(cost_promql.AGENT, model),
                        unit='tokens per rolling hour',
                        stacked=True,
                    ),
                ],
                _CHART_HEIGHT,
            ),
            _Row(
                [
                    _chart(
                        'Tokens per rolling hour, by stop reason',
                        _tokens_by(cost_promql.AGENT, cost_metrics.STOP_REASON_LABEL),
                        unit='tokens per rolling hour',
                        stacked=True,
                    ),
                ],
                _CHART_HEIGHT,
            ),
        ],
    )


def _convert_worker() -> _Section:
    model = cost_metrics.MODEL_LABEL
    dollars_by_model = [
        _Series(cost_promql.dollars(cost_promql.spent(cost_promql.convert_cents(_HOUR, by=[model]))), _label(model))
    ]
    return _Section(
        title='Convert worker',
        subtitle="The convert workers' model requests; dollars derived from the price table",
        about=(
            'The request-token counter as the two convert workers write it: the tokens of every Messages API call '
            'of a conversion, by model, token type, stop reason and prompt length. Dollars are derived at query '
            'time: the counter priced by the tables in `infra/themis_infra/cost_prices.py` (cents per million '
            'tokens by model and type, and by prompt length for a model whose list price depends on it, literal in '
            'the query), so usage those tables have no rate card for prices at nothing here and raises the '
            'unpriced-usage alert. A model appears in the by-model chart once it has usage in the window.'
        ),
        rows=[
            _Row(
                [
                    _chart(
                        'Tokens per rolling hour, by type',
                        _tokens_by(cost_promql.CONVERT, cost_metrics.TYPE_LABEL),
                        unit='tokens per rolling hour',
                        stacked=True,
                    ),
                    _chart(
                        'Tokens per rolling hour, by model',
                        _tokens_by(cost_promql.CONVERT, cost_metrics.MODEL_LABEL),
                        unit='tokens per rolling hour',
                        stacked=True,
                    ),
                ],
                _CHART_HEIGHT,
            ),
            _Row(
                [
                    _chart(
                        'Derived spend per rolling hour, by model',
                        dollars_by_model,
                        unit='USD per rolling hour, derived',
                        stacked=True,
                    ),
                    _chart(
                        'Tokens per rolling hour, by stop reason',
                        _tokens_by(cost_promql.CONVERT, cost_metrics.STOP_REASON_LABEL),
                        unit='tokens per rolling hour',
                        stacked=True,
                    ),
                ],
                _CHART_HEIGHT,
            ),
        ],
    )


def _ci() -> _Section:
    workflow = claude_code_metrics.NAMESPACE_LABEL
    tokens = [
        _Series(
            cost_promql.increase(claude_code_metrics.TOKEN_USAGE, _HOUR, by=[workflow, cost_metrics.TYPE_LABEL]),
            f'{_label(workflow)}: {_label(cost_metrics.TYPE_LABEL)}',
        )
    ]
    spend = [
        _Series(
            cost_promql.ci_dollars(_HOUR, by=[workflow, cost_metrics.MODEL_LABEL]),
            f'{_label(workflow)}: {_label(cost_metrics.MODEL_LABEL)}',
        )
    ]
    return _Section(
        title='CI (Claude Code)',
        subtitle="Claude Code's own counters, from the GitHub workflows that run it",
        about=(
            "Claude Code's own OpenTelemetry counters, exported by the GitHub workflows that run it, each workflow's "
            "name as the series' `namespace` label: tokens by type and model, and cost in USD as Claude Code "
            'computes it from its own price table — not derived here, so the workspace total takes it as given, and a '
            "price the two tables disagree on shows as Claude Code's figure."
        ),
        rows=[
            _Row(
                [
                    _chart(
                        'Tokens per rolling hour, by workflow and type',
                        tokens,
                        unit='tokens per rolling hour',
                        stacked=True,
                    ),
                    _chart(
                        'Spend per rolling hour, by workflow and model',
                        spend,
                        unit="USD per rolling hour, Claude Code's figure",
                        stacked=True,
                    ),
                ],
                _CHART_HEIGHT,
            ),
        ],
    )


def _tiles(sections: Sequence[_Section]) -> list[dict[str, object]]:
    """Lay the sections out top to bottom on the grid, each row's widgets sharing its width evenly."""
    tiles: list[dict[str, object]] = []
    y = 0

    def row(widgets: Sequence[_Widget], height: int) -> None:
        nonlocal y
        if _COLUMNS % len(widgets):
            raise ValueError(f'{len(widgets)} widgets do not share {_COLUMNS} columns evenly')
        width = _COLUMNS // len(widgets)
        for i, widget in enumerate(widgets):
            tile: dict[str, object] = {'width': width, 'height': height, 'widget': widget}
            # The API stores no position of zero and returns none, so a declared one differs from the stored
            # dashboard at every deploy.
            if i:
                tile['xPos'] = i * width
            if y:
                tile['yPos'] = y
            tiles.append(tile)
        y += height

    for section in sections:
        row([_header(section.title, section.subtitle)], _HEADER_HEIGHT)
        row([_text(section.about)], _ABOUT_HEIGHT)
        for widgets, height in section.rows:
            row(widgets, height)
    return tiles


def dashboard_json() -> str:
    """The dashboard, as the JSON the Monitoring API takes."""
    sections = [_workspace(), _agent(), _convert_worker(), _ci()]
    dashboard = {
        'displayName': 'Themis: Anthropic spend',
        'mosaicLayout': {'columns': _COLUMNS, 'tiles': _tiles(sections)},
    }
    return json.dumps(dashboard, indent=2, sort_keys=True)


class CostDashboard(pulumi.ComponentResource):
    """The spend dashboard over the producers' metrics; a view, holding nothing the metrics do not.

    Attributes:
        console_url: Where the dashboard renders in the Cloud console.
    """

    def __init__(self, *, project: str, opts: pulumi.ResourceOptions | None = None) -> None:
        super().__init__('themis:infra:CostDashboard', 'themis', None, opts)
        dashboard = gcp.monitoring.Dashboard(
            'themis-cost-dashboard',
            project=project,
            dashboard_json=dashboard_json(),
            opts=pulumi.ResourceOptions(parent=self),
        )
        # The resource id is `projects/<project>/dashboards/<id>`; the console addresses the dashboard by the id alone.
        self.console_url = dashboard.id.apply(
            lambda resource_id: (
                f'https://console.cloud.google.com/monitoring/dashboards/builder/'
                f'{resource_id.rsplit("/", 1)[-1]}?project={project}'
            )
        )
        self.register_outputs({'console_url': self.console_url})
