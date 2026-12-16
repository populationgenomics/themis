"""The spend alerts read the spend metrics, notify the stack's Slack channel, and obey the API's shape constraints.

The one constraint the Monitoring API enforces at creation, checked here so a `pulumi up` in the deploy never learns
it first: a PromQL condition's evaluation interval is a multiple of 30 seconds.
"""

from __future__ import annotations

import datetime
import re

import pytest

from themis_infra import capture, cost_alerts, cost_promql, promql

_CHANNEL_TYPE = 'gcp:monitoring/notificationChannel:NotificationChannel'
_POLICY_TYPE = 'gcp:monitoring/alertPolicy:AlertPolicy'
_SPEND_COMPONENTS = ('themis:infra:CostAlerts', 'themis:infra:CostReport')
# Pulumi's wire-protocol marker for a secret value.
_SECRET_SIGNATURE = '1b47061264138c4ac30d75fd1eb44270'  # noqa: S105 — a protocol marker, not a credential
# A documentation variable: Monitoring renders labels, never the observed value, so the texts carry none.
_DOCUMENTATION_VARIABLE = re.compile(r'\$\{')


def _mapping(value: object) -> dict[str, object]:
    assert isinstance(value, dict), value
    return value


def _sequence(value: object) -> list[object]:
    assert isinstance(value, list), value
    return value


def _of_type(program: capture.Capture, type_: str) -> dict[str, dict[str, object]]:
    """The registered resources of a type, by resource name."""
    return {
        urn.rsplit('::', 1)[-1]: _mapping(registration.state)
        for urn, registration in program.resources.items()
        if capture.urn_type_chain(urn)[-1] == type_
    }


def _seconds(duration: str) -> int:
    assert duration.endswith('s'), duration
    return int(duration[:-1])


def _only_condition(policy: dict[str, object]) -> dict[str, object]:
    [condition] = [_mapping(c) for c in _sequence(policy['conditions'])]
    return condition


def _promql_condition(policy: dict[str, object]) -> dict[str, object]:
    return _mapping(_only_condition(policy)['conditionPrometheusQueryLanguage'])


@pytest.fixture(scope='module')
def config() -> dict[str, str]:
    return capture.stack_config('dev')


@pytest.fixture(scope='module')
def channel(program: capture.Capture) -> dict[str, object]:
    """The spend monitor's channel: the one its own component declares."""
    [only] = [
        _mapping(registration.state)
        for urn, registration in program.resources.items()
        if capture.urn_type_chain(urn) == ['themis:infra:CostAlerts', _CHANNEL_TYPE]
    ]
    return only


@pytest.fixture(scope='module')
def policies(program: capture.Capture) -> dict[str, dict[str, object]]:
    """The spend policies: every alert policy the spend monitor's components declare."""
    return {
        urn.rsplit('::', 1)[-1]: _mapping(registration.state)
        for urn, registration in program.resources.items()
        if capture.urn_type_chain(urn) in ([parent, _POLICY_TYPE] for parent in _SPEND_COMPONENTS)
    }


def test_the_channel_is_slack_to_the_stacks_channel(channel: dict[str, object], config: dict[str, str]) -> None:
    assert channel['type'] == 'slack'
    # `labels` keys are ours as written; the SDK camel-cases argument names, not the mapping's keys.
    assert _mapping(channel['labels'])['channel_name'] == config['themis:slackChannel']
    # The token reaches the program as a secret and must stay one: the state form is Pulumi's secret wrapper,
    # its special-signature marker beside the value.
    sensitive = _mapping(channel['sensitiveLabels'])
    assert _SECRET_SIGNATURE in sensitive.values(), 'the bot token is not marked secret'
    assert 'authToken' in _mapping(sensitive['value'])


def test_every_policy_notifies_the_channel_and_links_the_dashboard(
    channel: dict[str, object], policies: dict[str, dict[str, object]]
) -> None:
    assert policies
    for name, policy in policies.items():
        assert policy['notificationChannels'] == [channel['name']], name
        assert policy['combiner'] == 'OR', name
        documentation = _mapping(policy['documentation'])
        assert documentation['content'], name
        [link] = [_mapping(link) for link in _sequence(documentation['links'])]
        assert 'monitoring/dashboards' in str(link['url']), name


def test_no_alert_text_carries_a_documentation_variable(policies: dict[str, dict[str, object]]) -> None:
    for name, policy in policies.items():
        documentation = _mapping(policy['documentation'])
        for field in ('subject', 'content'):
            assert not _DOCUMENTATION_VARIABLE.search(str(documentation[field])), (name, field)


def test_no_policy_renotifies_more_than_daily(policies: dict[str, dict[str, object]]) -> None:
    # Monitoring's floor is 30 minutes; a reminder that often would be the spam the channel is meant to avoid.
    for name, policy in policies.items():
        strategy = _mapping(policy['alertStrategy'])
        for channel_strategy in _sequence(strategy.get('notificationChannelStrategies') or []):
            assert _seconds(str(_mapping(channel_strategy)['renotifyInterval'])) >= 24 * 3600, name
        assert 'OPENED' in _sequence(strategy['notificationPrompts']), name


def test_every_promql_condition_evaluates_as_often_as_its_lookback_allows_with_no_metric_validation(
    policies: dict[str, dict[str, object]],
) -> None:
    promql_names = [
        name for name, policy in policies.items() if 'conditionPrometheusQueryLanguage' in _only_condition(policy)
    ]
    assert promql_names
    for name in promql_names:
        condition = _promql_condition(policies[name])
        interval = _seconds(str(condition['evaluationInterval']))
        [window] = set(re.findall(r'\[(\w+)\]', str(condition['query'])))
        assert interval >= promql.evaluation_floor(promql.duration(window)).total_seconds(), name
        assert interval % 30 == 0, name
        assert _seconds(str(condition['duration'])) % interval == 0, name
        assert condition['disableMetricValidation'] is True, name
        assert 'rate(' not in str(condition['query']), name


def test_the_spike_is_the_workspace_total_over_the_configured_window(
    policies: dict[str, dict[str, object]], config: dict[str, str]
) -> None:
    spike = policies['themis-cost-spike']
    condition = _promql_condition(spike)
    query = str(condition['query'])
    window = f'{config["themis:costSpikeWindowMinutes"]}m'
    # The dashboard's own workspace figure over the configured window, against the configured threshold.
    assert query == f'{cost_promql.workspace_cents(window)} > {config["themis:costSpikeAlertCents"]}'
    assert set(re.findall(r'\[(\w+)\]', query)) == {window}
    assert condition['duration'] == '0s'
    # No stretch of the window's length falls between two evaluations.
    assert _seconds(str(condition['evaluationInterval'])) <= promql.duration(window).total_seconds()


def test_the_spike_page_sends_its_reader_to_the_drill_down_by_execution(
    policies: dict[str, dict[str, object]],
) -> None:
    content = str(_mapping(policies['themis-cost-spike']['documentation'])['content'])
    assert 'docs/design/cost-monitoring.md#appendix-drill-down-by-execution' in content


def test_the_spend_policies_are_the_spike_unpriced_usage_and_the_failed_report(
    policies: dict[str, dict[str, object]],
) -> None:
    assert set(policies) == {'themis-cost-spike', 'themis-cost-unpriced-usage', 'themis-cost-report-failed'}


def test_the_unpriced_condition_is_usage_no_rate_card_prices(policies: dict[str, dict[str, object]]) -> None:
    unpriced = policies['themis-cost-unpriced-usage']
    condition = _promql_condition(unpriced)
    query = str(condition['query'])
    [window] = set(re.findall(r'\[(\w+)\]', query))
    lookback = promql.duration(window)
    # Multi-day so the incident stays open across idle stretches until a deploy adds the rate card.
    assert lookback >= datetime.timedelta(days=2)
    assert _seconds(str(condition['evaluationInterval'])) >= promql.evaluation_floor(lookback).total_seconds()
    assert query == f'{cost_promql.unpriced_request_tokens(window)} > 0'
    assert condition['duration'] == '0s'
    content = str(_mapping(unpriced['documentation'])['content'])
    assert 'infra/themis_infra/cost_prices.py' in content
    assert f'{lookback / datetime.timedelta(days=1):g} days' in content


def test_a_spike_window_shorter_than_the_evaluation_interval_is_refused() -> None:
    with pytest.raises(ValueError, match='between two evaluations'):
        cost_alerts.check_tuning(spike_window_minutes=4)


def test_a_spike_window_of_the_evaluation_interval_is_accepted() -> None:
    cost_alerts.check_tuning(spike_window_minutes=5)
