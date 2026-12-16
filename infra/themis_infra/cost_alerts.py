"""The spend alerts (`docs/design/cost-monitoring.md`): what Cloud Monitoring watches on the spend metrics for us.

Two PromQL policies, notifying one Slack channel as each incident opens and as it closes: each is a state, open
while the condition holds and closed once it does not. The spend spike is the workspace total across every producer
(`cost_promql.workspace_cents`) against a threshold, which is the dashboard's own query. Unpriced usage is a producer
of the request-token counter reporting tokens the program's price tables (`cost_prices`) have no rate card for, which
is spend the dashboard shows as nothing. It is matched statically against the tables' model ids and, for a model
priced by prompt length, its prompt lengths, over a week, so the incident closes when a deploy adds the row and not
when the producer falls idle. The counters are silent whenever their callers are idle, by design, so no policy
watches for a producer that stopped writing. Both are PromQL conditions, because only a PromQL condition can be
declared before its metric exists: a fresh environment's first `pulumi up` runs before the first point. A PromQL
incident ignores `auto_close`: Monitoring closes it the larger of 270 s and twice the evaluation interval after the
condition was last met.

- `CostAlerts` — the Slack notification channel and the two alert policies.
- `check_tuning` — the spike window the condition can evaluate.
"""

from __future__ import annotations

import datetime

import pulumi
import pulumi_gcp as gcp

from themis_infra import alerts, cost_promql, promql

# How often each condition is evaluated, unless its lookback needs a longer interval.
_EVALUATION_INTERVAL = datetime.timedelta(minutes=5)
# Longer than a producer sits idle between runs, so the incident stays open until a deploy adds the model's row
# (the matcher is the table's) and does not close once the unpriced calls stop.
_UNPRICED_WINDOW = '7d'
_DRILL_DOWN_URL = alerts.repository_url('docs/design/cost-monitoring.md') + '#appendix-drill-down-by-execution'
_PRICE_TABLE_URL = alerts.repository_url('infra/themis_infra/cost_prices.py')


def check_tuning(*, spike_window_minutes: int) -> None:
    """Refuse a spike window that the condition's evaluations do not cover.

    Raises:
        ValueError: The spike window is shorter than the interval between two evaluations, so spend between them
            would be in no evaluation's window.
    """
    if datetime.timedelta(minutes=spike_window_minutes) < _EVALUATION_INTERVAL:
        raise ValueError(
            f'a {spike_window_minutes}-minute spike window is shorter than the '
            f'{_EVALUATION_INTERVAL.total_seconds() / 60:.0f} minutes between two evaluations'
        )


class CostAlerts(pulumi.ComponentResource):
    """The spend monitor's alerting: a Slack channel, and the spike and unpriced-usage policies.

    Attributes:
        notification_channel_name: The Slack notification channel's resource name, for a policy declared elsewhere.
    """

    def __init__(
        self,
        *,
        project: str,
        slack_channel: str,
        slack_bot_token: pulumi.Input[str],
        spike_cents: int,
        spike_window_minutes: int,
        dashboard_url: pulumi.Input[str],
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        """Declare the channel and the policies.

        Args:
            project: The GCP project the metrics live in.
            slack_channel: The Slack channel notifications post to (`#name`).
            slack_bot_token: The bot token of the Slack app that posts there; a secret.
            spike_cents: Workspace spend of this many cents within the window is a spike.
            spike_window_minutes: The spike's rolling window.
            dashboard_url: The spend dashboard's console URL, linked from every notification.
            opts: Resource options (dependency wiring).

        Raises:
            ValueError: See `check_tuning`.
        """
        check_tuning(spike_window_minutes=spike_window_minutes)
        super().__init__('themis:infra:CostAlerts', 'themis', None, opts)
        child = pulumi.ResourceOptions(parent=self)

        channel = gcp.monitoring.NotificationChannel(
            'themis-cost-slack',
            project=project,
            type='slack',
            display_name=f'Themis cost: Slack {slack_channel}',
            labels={'channel_name': slack_channel},
            sensitive_labels=gcp.monitoring.NotificationChannelSensitiveLabelsArgs(auth_token=slack_bot_token),
            opts=child,
        )
        self.notification_channel_name = channel.name
        dashboard_link = gcp.monitoring.AlertPolicyDocumentationLinkArgs(
            display_name='Spend dashboard', url=dashboard_url
        )

        def condition(
            query: str, *, lookback: datetime.timedelta, duration: str
        ) -> gcp.monitoring.AlertPolicyConditionConditionPrometheusQueryLanguageArgs:
            interval = max(_EVALUATION_INTERVAL, promql.evaluation_floor(lookback))
            if lookback > promql.RETEST_LOOKBACK_LIMIT and promql.duration(duration):
                raise ValueError(f'a query reading {lookback} back takes no retest window, got {duration}')
            return gcp.monitoring.AlertPolicyConditionConditionPrometheusQueryLanguageArgs(
                query=query,
                evaluation_interval=f'{interval.total_seconds():.0f}s',
                duration=duration,
                # The policies are declared with the producers, before the first point on a fresh environment.
                disable_metric_validation=True,
            )

        spike_dollars = f'${spike_cents / 100:.2f}'
        workspace_cents = cost_promql.workspace_cents(f'{spike_window_minutes}m')
        gcp.monitoring.AlertPolicy(
            'themis-cost-spike',
            project=project,
            display_name='Themis cost: spend spike',
            combiner='OR',
            severity='WARNING',
            conditions=[
                gcp.monitoring.AlertPolicyConditionArgs(
                    display_name=f'Workspace spend up more than {spike_cents} cents in {spike_window_minutes} min',
                    condition_prometheus_query_language=condition(
                        f'{workspace_cents} > {spike_cents}',
                        lookback=datetime.timedelta(minutes=spike_window_minutes),
                        duration='0s',
                    ),
                )
            ],
            notification_channels=[channel.name],
            # The close says the spend rate fell back under the threshold, which ends the spike.
            alert_strategy=gcp.monitoring.AlertPolicyAlertStrategyArgs(notification_prompts=['OPENED', 'CLOSED']),
            documentation=gcp.monitoring.AlertPolicyDocumentationArgs(
                mime_type='text/markdown',
                subject=f'Themis: workspace spend up more than {spike_dollars} in {spike_window_minutes} min',
                content=pulumi.Output.from_input(dashboard_url).apply(
                    lambda dashboard: alerts.page(
                        meaning=(
                            'Anthropic spend across the workspace (the agent, the convert worker and Claude Code '
                            f'in CI, at list price) was more than {spike_dollars} in the last '
                            f'{spike_window_minutes} minutes. The threshold and the window are the stack settings '
                            'themis:costSpikeAlertCents and themis:costSpikeWindowMinutes.'
                        ),
                        steps=[
                            f'See how much, and which producer and model, on [the spend dashboard]({dashboard}).',
                            "If the spend is the agent's, the dashboard's by-execution chart shows whether one "
                            'run is behind it, and the executions are found with a query on the counter: '
                            f'[drill-down by execution]({_DRILL_DOWN_URL}). An interrupt from the workbench stops '
                            'a run.',
                        ],
                        closes=f'Once the spend over the window is back under {spike_dollars}.',
                    )
                ),
                links=[dashboard_link],
            ),
            opts=child,
        )

        gcp.monitoring.AlertPolicy(
            'themis-cost-unpriced-usage',
            project=project,
            display_name='Themis cost: unpriced usage',
            combiner='OR',
            severity='WARNING',
            conditions=[
                gcp.monitoring.AlertPolicyConditionArgs(
                    display_name=f'Request tokens in the last {_UNPRICED_WINDOW} with no rate card in the price table',
                    condition_prometheus_query_language=condition(
                        f'{cost_promql.unpriced_request_tokens(_UNPRICED_WINDOW)} > 0',
                        lookback=promql.duration(_UNPRICED_WINDOW),
                        duration='0s',
                    ),
                )
            ],
            notification_channels=[channel.name],
            # The close says the tables now price every token the producers counted in the window.
            alert_strategy=gcp.monitoring.AlertPolicyAlertStrategyArgs(notification_prompts=['OPENED', 'CLOSED']),
            documentation=gcp.monitoring.AlertPolicyDocumentationArgs(
                mime_type='text/markdown',
                subject='Themis: token usage the price table has no rate card for',
                content=pulumi.Output.from_input(dashboard_url).apply(
                    lambda dashboard: alerts.page(
                        meaning=(
                            'The sandbox job or a convert worker reported request tokens the list-price table has '
                            'no rate card for, so the dashboard prices that usage at nothing and the workspace '
                            'total, which the spend spike alert reads, under-counts it. Either the model has no '
                            'row, or its price depends on prompt length and these tokens name no prompt length it '
                            'has a rate card for. The incident carries the producer as job and the model.'
                        ),
                        steps=[
                            "See the model's tokens in the chart of tokens by model, in the producer's section of "
                            f'[the spend dashboard]({dashboard}).',
                            f'If [the price table]({_PRICE_TABLE_URL}) lacks the model, add its row and deploy.',
                            (
                                'If the table has the model and the incident names a prompt_length, add the rate '
                                'card for that length and deploy.'
                            ),
                            (
                                'If the table has the model and the incident names no prompt_length, the tokens '
                                'were counted without one. Check that the deployed producer records it; tokens '
                                'already counted without one cannot be priced afterwards.'
                            ),
                        ],
                        closes=(
                            'Once the deploy that adds the row or the rate card lands. An incident for tokens '
                            f'counted without a prompt length closes {alerts.in_days(_UNPRICED_WINDOW)} days after '
                            'the last such call, as does any that no deploy answers.'
                        ),
                    )
                ),
                links=[dashboard_link],
            ),
            opts=child,
        )
        self.register_outputs({'notification_channel_name': self.notification_channel_name})
