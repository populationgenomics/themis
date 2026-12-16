"""The morning spend report (`docs/design/cost-monitoring.md`): the trailing day's spend per producer, posted to Slack.

A Cloud Run Job, run daily, that reads the spend metrics: it evaluates the report's PromQL against Monitoring's
Prometheus endpoint, draws a chart of the last 24 hours, and posts both to the spend channel through the Slack app's
bot token, only when spend occurred. The Job holds one Monitoring grant (read) and one secret (the token), and no
Anthropic identity.

The queries reach the report in the Job's environment, one variable for each, so the program stays the one source of
PromQL over the spend metrics (`cost_promql`). The set is fixed: for the day, the workspace's total, one query per
producer and the agent's figure by model; for the hourly chart, one per producer. Every query yields cents, which the
report divides for display. The report refuses an environment with a query missing or one it does not read, and its
own tests round-trip the rendering.

A morning the report posts nothing on is a quiet one or a failed one, and the channel cannot tell them apart, so a
failed run pages: a policy on Cloud Run's own attempt count notifies the spend monitor's Slack channel while the
latest run has failed, and again once a later run succeeds.

- `CostReport` — the report Job, its schedule, its identity and grants, the token secret, and the failure policy.
- `report_environment` — the queries as the report reads them.
"""

from __future__ import annotations

import pulumi
import pulumi_gcp as gcp

from themis_infra import alerts, cost_metrics, cost_promql, grants, secrets

JOB_NAME = 'themis-cost-report'
# Every morning, Sydney time; the window is the trailing 24 hours from the run.
_SCHEDULE = '0 8 * * *'
_TIME_ZONE = 'Australia/Sydney'
# Eight PromQL queries and one Slack upload. The deadline is checked between calls, so the Job's timeout margin
# covers the last call in full: an upload is up to three requests of 30 seconds each.
_RUN_DEADLINE_SECONDS = 120
_JOB_TIMEOUT_MARGIN_SECONDS = 120
# Not retried: a retry after a post whose completion response was lost could post twice, and a lost morning pages
# (`themis-cost-report-failed`); the next morning stands alone.
_MAX_RETRIES = 0
_ALERT = alerts.JobAlert(
    job_name=JOB_NAME,
    title='the morning spend report',
    meaning=(
        "This morning's report most likely did not reach the spend channel, which then looks the same as a morning "
        "with nothing to report. The spend dashboard is unaffected and has the day's figures."
    ),
    steps=[
        'Check the spend channel first: a run that failed after its post left the report there, and a second run '
        'would post it twice.',
        "If it is not there, fix the cause the log names, then run it again with Execute on the Job's page.",
    ],
    max_retries=_MAX_RETRIES,
)
# The day's figures are read at one instant over this window; the chart's series over this one, hour by hour.
_DAY = '24h'
_HOUR = '1h'
_QUERY_VARIABLE_PREFIX = 'THEMIS_COST_REPORT_QUERY_'


def report_queries() -> dict[str, dict[str, str]]:
    """The report's PromQL, every figure in cents.

    `day` is the trailing day's figures, evaluated at one instant: the workspace's total over every producer, the
    agent's spend and its split by the model that ran each attempt, conversion spend, and Claude Code's own CI
    figure. The two figures over the request-token counter are derived from the price table. `hourly` is the
    trailing hour's figure per producer, evaluated as a range at hourly steps, for the chart.
    """
    by_model = [cost_metrics.MODEL_LABEL]
    return {
        'day': {
            'workspace': cost_promql.workspace_cents(_DAY),
            'agent': cost_promql.agent_cents(_DAY),
            'agent_by_model': cost_promql.spent(cost_promql.agent_cents(_DAY, by=by_model)),
            'convert': cost_promql.convert_cents(_DAY),
            'ci': cost_promql.ci_cents(_DAY),
        },
        'hourly': {
            'agent': cost_promql.agent_cents(_HOUR),
            'convert': cost_promql.convert_cents(_HOUR),
            'ci': cost_promql.ci_cents(_HOUR),
        },
    }


def report_environment() -> dict[str, str]:
    """`report_queries`, as the Job's environment carries it: each query by the name of its variable.

    A variable is named for the query's group and key. The queries do not share one variable, because Cloud Run takes
    at most 32,768 bytes in a variable's value and a priced query grows with every row of the price table.
    """
    return {
        f'{_QUERY_VARIABLE_PREFIX}{group}_{key}'.upper(): query
        for group, queries in report_queries().items()
        for key, query in queries.items()
    }


def _env(name: str, value: pulumi.Input[str]) -> gcp.cloudrunv2.JobTemplateTemplateContainerEnvArgs:
    return gcp.cloudrunv2.JobTemplateTemplateContainerEnvArgs(name=name, value=value)


def _secret_env(name: str, secret_id: pulumi.Input[str]) -> gcp.cloudrunv2.JobTemplateTemplateContainerEnvArgs:
    return gcp.cloudrunv2.JobTemplateTemplateContainerEnvArgs(
        name=name,
        value_source=gcp.cloudrunv2.JobTemplateTemplateContainerEnvValueSourceArgs(
            secret_key_ref=gcp.cloudrunv2.JobTemplateTemplateContainerEnvValueSourceSecretKeyRefArgs(
                secret=secret_id, version='latest'
            ),
        ),
    )


class CostReport(pulumi.ComponentResource):
    """The morning report: a viewer-only Job on a daily schedule, the Slack token it posts with, its failure page."""

    def __init__(
        self,
        *,
        project: str,
        region: str,
        image: pulumi.Input[str],
        slack_channel_id: str,
        slack_bot_token: pulumi.Input[str],
        slack_notification_channel: pulumi.Input[str],
        dashboard_url: pulumi.Input[str],
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        """Declare the Job, its schedule, its identity, the secret and the failure policy.

        Args:
            project: The GCP project the metrics live in.
            region: The Job's region.
            image: The image of `themis/services/cost_exporter`, whose entrypoint is the report.
            slack_channel_id: The Slack channel the report posts to, by id (a file upload addresses a channel by id).
            slack_bot_token: The bot token of the Slack app that posts; a secret, kept in Secret Manager for the Job.
            slack_notification_channel: The spend monitor's Monitoring notification channel
                (`cost_alerts.CostAlerts.notification_channel_name`), which a failed run pages.
            dashboard_url: The spend dashboard's console URL, linked from the report's message and from the page.
            opts: Resource options (dependency wiring).
        """
        super().__init__('themis:infra:CostReport', 'themis', None, opts)
        child = pulumi.ResourceOptions(parent=self)

        service_account = gcp.serviceaccount.Account(
            'themis-cost-report-runtime',
            project=project,
            account_id='themis-cost-report',
            display_name='Themis cost report runtime (the morning spend report)',
            opts=child,
        )
        grants.MetricReader('themis-cost-report', member=service_account.member, project=project, opts=child)

        secret, version = secrets.stack_secret(
            'slack-bot-token', project=project, region=region, value=slack_bot_token, opts=child
        )
        reader = grants.SecretReader(
            'themis-cost-report',
            member=service_account.member,
            secret=secret.secret_id,
            project=project,
            target='slack-bot-token',
            opts=child,
        )

        job = gcp.cloudrunv2.Job(
            JOB_NAME,
            project=project,
            location=region,
            name=JOB_NAME,
            deletion_protection=False,
            template=gcp.cloudrunv2.JobTemplateArgs(
                template=gcp.cloudrunv2.JobTemplateTemplateArgs(
                    service_account=service_account.email,
                    timeout=f'{_RUN_DEADLINE_SECONDS + _JOB_TIMEOUT_MARGIN_SECONDS}s',
                    max_retries=_MAX_RETRIES,
                    containers=[
                        gcp.cloudrunv2.JobTemplateTemplateContainerArgs(
                            name='report',
                            image=image,
                            commands=['python', '-m', 'themis.services.cost_exporter.report'],
                            envs=[
                                *(_env(name, query) for name, query in report_environment().items()),
                                _env('THEMIS_COST_REPORT_PROJECT', project),
                                _env('THEMIS_COST_REPORT_SLACK_CHANNEL_ID', slack_channel_id),
                                _env('THEMIS_COST_REPORT_DASHBOARD_URL', dashboard_url),
                                _env('THEMIS_COST_REPORT_DEADLINE_SECONDS', str(_RUN_DEADLINE_SECONDS)),
                                # The schedule's zone, so the report dates its window as the reader's morning.
                                _env('THEMIS_COST_REPORT_TIME_ZONE', _TIME_ZONE),
                                _secret_env('THEMIS_COST_REPORT_SLACK_BOT_TOKEN', secret.secret_id),
                            ],
                            resources=gcp.cloudrunv2.JobTemplateTemplateContainerResourcesArgs(
                                limits={'cpu': '1', 'memory': '512Mi'}
                            ),
                        ),
                    ],
                ),
            ),
            # The secret's version and the Job's read of it precede the Job, which references `latest`.
            opts=pulumi.ResourceOptions.merge(child, pulumi.ResourceOptions(depends_on=[version, reader])),
        )

        scheduler_account = gcp.serviceaccount.Account(
            'themis-cost-report-scheduler',
            project=project,
            account_id='themis-cost-report-sched',
            display_name='Themis cost report scheduler',
            opts=child,
        )
        grants.JobRunner(
            'themis-cost-report-scheduler',
            member=scheduler_account.member,
            job=job.name,
            project=project,
            location=region,
            target='cost-report',
            opts=child,
        )
        gcp.cloudscheduler.Job(
            'themis-cost-report-schedule',
            project=project,
            region=region,
            name=JOB_NAME,
            schedule=_SCHEDULE,
            time_zone=_TIME_ZONE,
            http_target=gcp.cloudscheduler.JobHttpTargetArgs(
                uri=pulumi.Output.format(
                    'https://run.googleapis.com/v2/projects/{0}/locations/{1}/jobs/{2}:run', project, region, job.name
                ),
                http_method='POST',
                oauth_token=gcp.cloudscheduler.JobHttpTargetOauthTokenArgs(
                    service_account_email=scheduler_account.email,
                    scope='https://www.googleapis.com/auth/cloud-platform',
                ),
            ),
            opts=child,
        )

        gcp.monitoring.AlertPolicy(
            'themis-cost-report-failed',
            project=project,
            display_name=_ALERT.subject,
            combiner='OR',
            severity='ERROR',
            conditions=[alerts.latest_run_failed_condition([_ALERT.job_name])],
            notification_channels=[slack_notification_channel],
            alert_strategy=gcp.monitoring.AlertPolicyAlertStrategyArgs(notification_prompts=list(alerts.STATE_PROMPTS)),
            documentation=gcp.monitoring.AlertPolicyDocumentationArgs(
                mime_type='text/markdown',
                subject=_ALERT.subject,
                content=alerts.job_page(_ALERT, project=project, region=region, scheduled=True),
                links=[
                    gcp.monitoring.AlertPolicyDocumentationLinkArgs(display_name='Spend dashboard', url=dashboard_url)
                ],
            ),
            opts=child,
        )
        self.register_outputs({})
