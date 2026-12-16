"""What makes the dispatcher ask whether an Analysis needs a worker: wake-ups and the sweep.

The session store puts a wake-up on a Cloud Tasks queue whenever it stores an inbound message or records a timer,
and Cloud Tasks delivers the task to the dispatcher's wake route. A wake-up can be lost, so a Cloud Scheduler job
also calls the dispatcher's sweep route every five minutes (docs/design/session-store.md, "Waking a worker"). The
dispatcher takes internal traffic only, and Cloud Run's invoker check is its whole check of a caller, so each of
the two paths calls with the identity token of an account that exists for it alone.

- `WakeUps`: the queue and the invoker account whose token a wake-up task carries. The grants to enqueue and to
  act as the invoker are the program's, since neither the queue nor the account knows its caller, as on the
  conversion lane (`convert.py`).
- `SessionSweep`: the scheduler account, its invoker binding on the dispatcher, and the schedule.
"""

from __future__ import annotations

import pulumi
import pulumi_gcp as gcp

from themis_infra import grants

# How often the sweep runs. The session store checks its start allowance against the same interval
# (themis/services/session_store/settings.py), and `infra/tests/test_wake.py` holds the two together.
SWEEP_INTERVAL_MINUTES = 5
# The dispatcher's sweep route, as `themis.services.dispatcher.handler` serves it.
SWEEP_PATH = '/sweep'
# How long Cloud Scheduler waits for a sweep's answer. A sweep ends within two minutes of its start
# (themis/services/dispatcher/sweep.py), so the dispatcher has answered before the scheduler gives up.
_SWEEP_DEADLINE = '180s'

# Bounded retries. A delivery fails when a step of the dispatcher's failed, which a later delivery may not meet
# again, or when the wake-up is for an Analysis that was erased, which no delivery can serve. 1 attempt and 4
# retries at a doubling 10 s spread a fault that passes over two and a half minutes. Cloud Tasks then deletes the
# task, and the next sweep lists the Analysis if it still has work.
_MAX_ATTEMPTS = 5
_MIN_BACKOFF = '10s'
_MAX_BACKOFF = '300s'


class WakeUps(pulumi.ComponentResource):
    """The queue of wake-ups and the account a wake-up task calls the dispatcher as.

    Attributes:
        queue_name: The queue's name, the target of an enqueuer's grant.
        queue_path: The queue's resource name, which the session store creates its tasks under.
        invoker_service_account_email: The invoker account's email, which the session store names on each task.
        invoker_service_account_id: The invoker account's fully-qualified resource name, the target of an
            enqueuer's `actAs` grant.
        invoker_member: The invoker account's IAM member string, the holder of its invoker binding on the
            dispatcher.
    """

    def __init__(
        self,
        *,
        project: str,
        region: str,
        tasks_service_agent: pulumi.Input[str],
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        """Create the queue, the invoker account, and the Cloud Tasks service agent's grants on that account.

        Args:
            project: The GCP project.
            region: The queue's location. Cloud Tasks counts as internal traffic to the dispatcher only from
                the dispatcher's own project.
            tasks_service_agent: The IAM member of the project's Cloud Tasks service agent
                (`convert.ConversionInvoker.tasks_service_agent`).
            opts: Resource options (dependency wiring).
        """
        super().__init__('themis:infra:WakeUps', 'themis', None, opts)
        child = pulumi.ResourceOptions(parent=self)

        queue = gcp.cloudtasks.Queue(
            'themis-wake-ups',
            project=project,
            location=region,
            name='themis-wake-ups',
            retry_config=gcp.cloudtasks.QueueRetryConfigArgs(
                max_attempts=_MAX_ATTEMPTS,
                min_backoff=_MIN_BACKOFF,
                max_backoff=_MAX_BACKOFF,
            ),
            opts=child,
        )
        self.queue_name = queue.name
        self.queue_path = pulumi.Output.concat('projects/', project, '/locations/', region, '/queues/', queue.name)

        invoker = gcp.serviceaccount.Account(
            'themis-wake-invoker',
            project=project,
            account_id='themis-wake-invoker',
            display_name='Themis wake-up task invoker',
            opts=child,
        )
        self.invoker_service_account_email = invoker.email
        self.invoker_service_account_id = invoker.name
        self.invoker_member = invoker.member

        # Cloud Tasks mints a task's token at dispatch as its service agent, acting as the invoker account. The
        # two roles are the conversion lane's, for the reason `convert.ConversionInvoker` gives.
        grants.AccountUser(
            'cloudtasks-service-agent',
            member=tasks_service_agent,
            account=invoker.name,
            target='wake-invoker',
            opts=child,
        )
        grants.AccountImpersonator(
            'cloudtasks-service-agent',
            member=tasks_service_agent,
            account=invoker.name,
            target='wake-invoker',
            opts=child,
        )
        self.register_outputs(
            {
                'queue_name': self.queue_name,
                'queue_path': self.queue_path,
                'invoker_service_account_email': self.invoker_service_account_email,
                'invoker_service_account_id': self.invoker_service_account_id,
                'invoker_member': self.invoker_member,
            }
        )


class SessionSweep(pulumi.ComponentResource):
    """The schedule that calls the dispatcher's sweep route, and the account it calls as.

    A sweep that fails is not delivered again: Cloud Scheduler retries nothing unless a job asks for it, and the
    next sweep follows one interval later.

    Attributes:
        schedule_name: The Cloud Scheduler job's name.
    """

    def __init__(
        self,
        *,
        project: str,
        region: str,
        dispatcher_service_name: pulumi.Input[str],
        dispatcher_url: pulumi.Input[str],
        opts: pulumi.ResourceOptions | None = None,
    ) -> None:
        """Create the scheduler account, its invoker binding and the schedule.

        Args:
            project: The GCP project.
            region: The dispatcher's region, and the schedule's. Cloud Scheduler counts as internal traffic to
                the dispatcher only from the dispatcher's own project.
            dispatcher_service_name: The dispatcher's Cloud Run service name.
            dispatcher_url: The dispatcher's `run.app` URL, the prefix of the sweep route and the audience of
                the schedule's identity token.
            opts: Resource options (dependency wiring).
        """
        super().__init__('themis:infra:SessionSweep', 'themis', None, opts)
        child = pulumi.ResourceOptions(parent=self)

        scheduler = gcp.serviceaccount.Account(
            'themis-session-sweep-scheduler',
            project=project,
            account_id='themis-session-sweep-scheduler',
            display_name='Themis session sweep scheduler',
            opts=child,
        )
        invoker = grants.ServiceInvoker(
            'themis-session-sweep-scheduler',
            member=scheduler.member,
            service=dispatcher_service_name,
            project=project,
            location=region,
            target='dispatcher',
            opts=child,
        )
        schedule = gcp.cloudscheduler.Job(
            'themis-session-sweep',
            project=project,
            region=region,
            name='themis-session-sweep',
            schedule=f'*/{SWEEP_INTERVAL_MINUTES} * * * *',
            time_zone='Etc/UTC',
            attempt_deadline=_SWEEP_DEADLINE,
            http_target=gcp.cloudscheduler.JobHttpTargetArgs(
                uri=pulumi.Output.concat(dispatcher_url, SWEEP_PATH),
                http_method='POST',
                # An identity token, since the target is a Cloud Run service: its invoker check reads the token's
                # audience, which is the service's URL.
                oidc_token=gcp.cloudscheduler.JobHttpTargetOidcTokenArgs(
                    service_account_email=scheduler.email,
                    audience=dispatcher_url,
                ),
            ),
            opts=pulumi.ResourceOptions.merge(child, pulumi.ResourceOptions(depends_on=[invoker])),
        )
        self.schedule_name = schedule.name
        self.register_outputs({'schedule_name': self.schedule_name})
