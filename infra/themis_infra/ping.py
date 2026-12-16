"""The scheduled ping (docs/design/infrastructure.md, "A ping keeps the web app and the auth service in memory").

Cloud Scheduler sends one request every five minutes to the web app, on the path a browser takes: the load balancer,
then IAP on the web service. The web app relays it to the auth service as a gRPC health check, so the one request
keeps an instance of each in memory. The request carries an ID token of an account that exists only for it and holds
no role: IAP admits any Google account, and the web app admits to the ping's path only this one.

- `scheduler_account` — the account, created before the web service that is told its email.
- `Ping` — the Cloud Scheduler job.
"""

from __future__ import annotations

import pulumi
import pulumi_gcp as gcp

# The path the web app serves the ping at (apps/web/src/app/api/ping/route.ts).
PATH = '/api/ping'
# Every five minutes: three pings inside the 15 minutes for which Cloud Run may keep an idle instance.
_SCHEDULE = '*/5 * * * *'
# Covers a start of the web app and then of the auth service.
_ATTEMPT_DEADLINE_SECONDS = 60
# A ping that failed is not sent again: the next one follows within five minutes.
_RETRIES = 0


def scheduler_account(*, project: str, opts: pulumi.ResourceOptions | None = None) -> gcp.serviceaccount.Account:
    """The account Cloud Scheduler sends the ping as, `themis-ping-scheduler`. It is granted nothing."""
    return gcp.serviceaccount.Account(
        'themis-ping-scheduler',
        project=project,
        account_id='themis-ping-scheduler',
        display_name='Themis ping scheduler',
        opts=opts,
    )


class Ping(pulumi.ComponentResource):
    """The Cloud Scheduler job that sends the ping every five minutes."""

    def __init__(
        self,
        *,
        project: str,
        region: str,
        web_url: pulumi.Input[str],
        iap_oauth_client_id: pulumi.Input[str],
        account: gcp.serviceaccount.Account,
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        """Schedule the ping.

        Args:
            project: The GCP project.
            region: The job's region.
            web_url: The web app's public origin, `https://<domain>`.
            iap_oauth_client_id: The OAuth client IAP signs people in through on the web service; IAP accepts a
                service account's ID token only when this is its audience.
            account: The account the ping is sent as (`scheduler_account`).
            opts: Resource options (dependency wiring).
        """
        super().__init__('themis:infra:Ping', 'themis', None, opts)
        gcp.cloudscheduler.Job(
            'themis-ping-schedule',
            project=project,
            region=region,
            name='themis-ping',
            schedule=_SCHEDULE,
            time_zone='Etc/UTC',
            attempt_deadline=f'{_ATTEMPT_DEADLINE_SECONDS}s',
            retry_config=gcp.cloudscheduler.JobRetryConfigArgs(retry_count=_RETRIES),
            http_target=gcp.cloudscheduler.JobHttpTargetArgs(
                uri=pulumi.Output.format('{0}{1}', web_url, PATH),
                http_method='POST',
                oidc_token=gcp.cloudscheduler.JobHttpTargetOidcTokenArgs(
                    service_account_email=account.email,
                    audience=iap_oauth_client_id,
                ),
            ),
            opts=pulumi.ResourceOptions(parent=self),
        )
        self.register_outputs({})
