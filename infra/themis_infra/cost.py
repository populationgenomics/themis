"""The workspace-spend monitor (`docs/design/cost-monitoring.md`): what reads the producers' spend metrics.

The producers count their own usage and export it: the sandbox job and the convert workers the request-token
counter, and Claude Code in CI its own counters. The program adds what reads those series, which is the dashboard
over every producer (`cost_dashboard`), the alert policies with their Slack channel (`cost_alerts`) and the morning
report (`cost_report`). All three are Monitoring resources or read Monitoring, and none holds an Anthropic identity.

- `monitor` — the three surfaces, wired to each other.
- `CostExporter` — a service account that a stack's state may hold protected, declared without that guard.
"""

from __future__ import annotations

import pulumi
import pulumi_gcp as gcp

from themis_infra import cost_alerts, cost_dashboard, cost_report


class CostExporter(pulumi.ComponentResource):
    """The service account `themis-cost-exporter`, which nothing runs as and which holds no grant.

    A stack's state may hold the account under `protect` and `retain_on_delete`, and Pulumi refuses an update that
    deletes a protected resource. The account therefore stays declared, under the URN it has in state and without
    either option, so that an update clears both in state. It can leave the program once every stack's state holds
    it unprotected.
    """

    def __init__(self, *, project: str, opts: pulumi.ResourceOptions | None = None) -> None:
        super().__init__('themis:infra:CostExporter', 'themis', None, opts)
        gcp.serviceaccount.Account(
            'themis-cost-exporter-runtime',
            project=project,
            account_id='themis-cost-exporter',
            display_name='Themis cost exporter runtime (workspace-spend monitor)',
            opts=pulumi.ResourceOptions(parent=self),
        )
        self.register_outputs({})


def monitor(
    *,
    project: str,
    region: str,
    report_image: pulumi.Input[str],
    slack_channel: str,
    slack_channel_id: str,
    slack_bot_token: pulumi.Input[str],
    spike_cents: int,
    spike_window_minutes: int,
    opts: pulumi.ResourceOptions,
) -> pulumi.Output[str]:
    """Declare the dashboard, the alert policies and the morning report.

    Args:
        project: The GCP project the metrics live in.
        region: The report Job's region.
        report_image: The image the report Job runs.
        slack_channel: The spend channel by name (`#name`), which the alert policies notify.
        slack_channel_id: The spend channel by id, which the report uploads its chart to.
        slack_bot_token: The bot token of the Slack app that posts to the channel; a secret.
        spike_cents: Workspace spend of this many cents within the window is a spike.
        spike_window_minutes: The spike's rolling window.
        opts: Resource options that each of the three takes (dependency wiring).

    Returns:
        The dashboard's console URL.

    Raises:
        ValueError: See `cost_alerts.check_tuning`.
    """
    dashboard = cost_dashboard.CostDashboard(project=project, opts=opts)
    alerts = cost_alerts.CostAlerts(
        project=project,
        slack_channel=slack_channel,
        slack_bot_token=slack_bot_token,
        spike_cents=spike_cents,
        spike_window_minutes=spike_window_minutes,
        dashboard_url=dashboard.console_url,
        opts=opts,
    )
    cost_report.CostReport(
        project=project,
        region=region,
        image=report_image,
        slack_channel_id=slack_channel_id,
        slack_bot_token=slack_bot_token,
        slack_notification_channel=alerts.notification_channel_name,
        dashboard_url=dashboard.console_url,
        opts=opts,
    )
    return dashboard.console_url
