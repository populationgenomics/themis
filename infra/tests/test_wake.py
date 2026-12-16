"""Only the session store's wake-ups and the scheduler's sweep reach the dispatcher, and an idle sweep is cheap.

A worker starts because the dispatcher asked the session store whether an Analysis needs one
(docs/design/session-store.md, "Waking a worker"). The session store alone may enqueue a wake-up, a wake-up task and
the sweep each call the dispatcher as an account that holds nothing else, and the dispatcher is reached from nowhere
else: it takes internal traffic only and has no backend on the load balancer. The schedule, the dispatcher's own
bounds and the session store's constants are held to each other, since each side states them on its own. The
dispatcher and the session store are also held to the two settings that the cost of an idle sweep depends on.
"""

from __future__ import annotations

import datetime
import re

import pytest

from themis.services.dispatcher import __main__ as dispatcher_main
from themis.services.dispatcher import handler, sweep
from themis.services.dispatcher import wake as dispatcher_wake
from themis.services.session_store import __main__ as session_store_main
from themis.services.session_store import cloud_tasks, settings
from themis_infra import alerts, capture, promql

_SERVICE_TYPE = 'gcp:cloudrunv2/service:Service'
_JOB_TYPE = 'gcp:cloudrunv2/job:Job'
_QUEUE_TYPE = 'gcp:cloudtasks/queue:Queue'
_SCHEDULE_TYPE = 'gcp:cloudscheduler/job:Job'
_POLICY_TYPE = 'gcp:monitoring/alertPolicy:AlertPolicy'
_KEY_TYPE = 'gcp:kms/cryptoKey:CryptoKey'
_INVOKER = 'roles/run.invoker'
_DISPATCHER = 'themis-dispatcher'
_SESSION_STORE = 'themis-session-store'
_SANDBOX_JOB = 'themis-sandbox'
_WAKE_QUEUE = 'themis-wake-ups'
_SWEEP_SCHEDULE = 'themis-session-sweep'
_WAKE_INVOKER = 'themis-wake-invoker'
_SWEEP_SCHEDULER = 'themis-session-sweep-scheduler'
_CLOUD_TASKS_AGENT_DOMAIN = '@gcp-sa-cloudtasks.iam.gserviceaccount.com'
# A cron schedule that fires every so many minutes of every hour.
_EVERY_MINUTES = re.compile(r'\*/(\d+) \* \* \* \*')
_WAITING_POLICY = 'themis-sessions-waiting'
_SILENT_SWEEP_POLICY = 'themis-session-sweep-silent'


def _named(program: capture.Capture, type_: str, name: str) -> capture.Registration:
    (registration,) = [r for r in capture.of_type(program, type_) if r.state['name'] == name]
    return registration


def _account(program: capture.Capture, account_id: str) -> str:
    return f'serviceAccount:{account_id}@{program.project}.iam.gserviceaccount.com'


def _account_resource(program: capture.Capture, account_id: str) -> str:
    """A service account as a binding over it names it."""
    return f'projects/{program.project}/serviceAccounts/{account_id}@{program.project}.iam.gserviceaccount.com'


def _container(service: capture.Registration) -> dict[str, object]:
    (container,) = service.state['template']['containers']
    return container


def _seconds(stated: object) -> datetime.timedelta:
    text = str(stated)
    assert text.endswith('s'), text
    return datetime.timedelta(seconds=int(text.removesuffix('s')))


def test_the_dispatcher_takes_internal_traffic_only_and_no_load_balancer_fronts_it(
    program: capture.Capture,
) -> None:
    # Cloud Tasks and Cloud Scheduler count as internal traffic from the service's own project at its run.app URL.
    # A backend on the load balancer would be a route from the internet to the component that starts sandboxes.
    dispatcher = _named(program, _SERVICE_TYPE, _DISPATCHER)
    assert dispatcher.state['ingress'] == 'INGRESS_TRAFFIC_INTERNAL_ONLY'
    assert not dispatcher.state.get('defaultUriDisabled')
    assert capture.backends_fronting(program, _DISPATCHER) == []
    assert _named(program, _QUEUE_TYPE, _WAKE_QUEUE).state['project'] == dispatcher.state['project']
    assert _named(program, _SCHEDULE_TYPE, _SWEEP_SCHEDULE).state['project'] == dispatcher.state['project']


def test_only_the_wake_up_invoker_and_the_sweeps_scheduler_may_invoke_the_dispatcher(
    program: capture.Capture,
) -> None:
    # Cloud Run's invoker check is the dispatcher's whole check of a caller.
    invokers = {b.member for b in program.bindings if b.role == _INVOKER and b.target == _DISPATCHER}
    assert invokers == {_account(program, _WAKE_INVOKER), _account(program, _SWEEP_SCHEDULER)}


@pytest.mark.parametrize('account_id', [_WAKE_INVOKER, _SWEEP_SCHEDULER])
def test_an_account_that_calls_the_dispatcher_holds_nothing_else(program: capture.Capture, account_id: str) -> None:
    # Whoever can enqueue a task or change the schedule calls as one of these, so each reaches the dispatcher alone.
    held = [(b.role, b.target) for b in program.bindings if b.member == _account(program, account_id)]
    assert held == [(_INVOKER, _DISPATCHER)]


def test_only_the_session_store_may_enqueue_a_wake_up(program: capture.Capture) -> None:
    enqueuers = {b.member for b in program.bindings if b.capability == 'TaskEnqueuer' and b.target == _WAKE_QUEUE}
    assert enqueuers == {_account(program, _SESSION_STORE)}


def test_only_the_session_store_and_cloud_tasks_may_call_as_the_wake_up_invoker(program: capture.Capture) -> None:
    # An account that can attach the invoker to a task, on any queue it may enqueue on, calls the dispatcher.
    over_the_invoker = [b for b in program.bindings if b.target == _account_resource(program, _WAKE_INVOKER)]
    assert over_the_invoker, 'no binding over the wake-up invoker; no task could carry its token'
    users = {b.member for b in over_the_invoker if b.capability == 'AccountUser'}
    others = {b.member for b in over_the_invoker if b.capability != 'AccountUser'}
    (tasks_agent,) = [member for member in users if member.endswith(_CLOUD_TASKS_AGENT_DOMAIN)]
    assert users == {_account(program, _SESSION_STORE), tasks_agent}
    assert others == {tasks_agent}


def test_nothing_may_call_as_the_sweeps_scheduler_account(program: capture.Capture) -> None:
    # Cloud Scheduler mints the schedule's token under its service agent's own role. A grant over the account
    # would let its holder call the dispatcher as the sweep does.
    over_the_scheduler = [b for b in program.bindings if b.target == _account_resource(program, _SWEEP_SCHEDULER)]
    assert over_the_scheduler == []


def test_every_queue_gives_a_task_up_after_a_bounded_number_of_attempts(program: capture.Capture) -> None:
    # Cloud Tasks reads -1 as no bound and an unset count as 100. A wake-up for an erased Analysis fails at every
    # delivery, so a queue without a bound would deliver it for as long as its other limits allow.
    queues = capture.of_type(program, _QUEUE_TYPE)
    assert _WAKE_QUEUE in {queue.state['name'] for queue in queues}
    unbounded = sorted(
        str(queue.state['name']) for queue in queues if queue.state.get('retryConfig', {}).get('maxAttempts', 0) < 1
    )
    assert not unbounded, f'queues that state no bound on a task attempts: {unbounded}'


def test_the_session_store_is_handed_the_queue_the_invoker_and_a_url_the_dispatcher_is_served_at(
    program: capture.Capture,
) -> None:
    # The service exits at its start without any one of the three, and a task addressed to a URL that Cloud Run
    # does not serve the dispatcher at, or carrying an account that may not invoke it, is refused at every delivery.
    env = capture.env_values(_named(program, _SERVICE_TYPE, _SESSION_STORE))
    queue = _named(program, _QUEUE_TYPE, _WAKE_QUEUE).state
    assert env[session_store_main.BACKEND_VAR] == 'live'
    assert env[session_store_main.WAKE_QUEUE_VAR] == (
        f'projects/{queue["project"]}/locations/{queue["location"]}/queues/{_WAKE_QUEUE}'
    )
    assert env[session_store_main.DISPATCHER_URL_VAR] in _named(program, _SERVICE_TYPE, _DISPATCHER).state['urls']
    invoker = env[session_store_main.WAKE_INVOKER_SA_VAR]
    assert (_DISPATCHER, f'serviceAccount:{invoker}') in {
        (b.target, b.member) for b in program.bindings if b.role == _INVOKER
    }


@pytest.mark.parametrize('name', ['THEMIS_SQL_CONNECTION_NAME', 'THEMIS_SQL_DATABASE', 'THEMIS_DB_USER'])
def test_the_session_store_is_handed_what_it_reaches_the_database_by(program: capture.Capture, name: str) -> None:
    assert capture.env_values(_named(program, _SERVICE_TYPE, _SESSION_STORE)).get(name)


def test_the_session_stores_login_is_its_own_accounts(program: capture.Capture) -> None:
    # The migrations grant the schema's tables to this login by name, and the connector logs in as the account.
    env = capture.env_values(_named(program, _SERVICE_TYPE, _SESSION_STORE))
    (session_store,) = [w for w in program.workloads if w.kind == 'service' and w.name == _SESSION_STORE]
    assert env['THEMIS_DB_USER'] == session_store.service_account.removesuffix('.gserviceaccount.com')
    connects = {
        b.role
        for b in program.bindings
        if b.capability == 'DatabaseConnector' and b.member == _account(program, _SESSION_STORE)
    }
    assert connects == {'roles/cloudsql.client', 'roles/cloudsql.instanceUser'}


def test_only_its_three_callers_may_invoke_the_session_store(program: capture.Capture) -> None:
    invokers = {b.member for b in program.bindings if b.role == _INVOKER and b.target == _SESSION_STORE}
    assert invokers == {
        _account(program, 'themis-web'),
        _account(program, 'themis-sandbox-job'),
        _account(program, _DISPATCHER),
    }


def test_the_session_store_takes_internal_traffic_only_and_no_load_balancer_fronts_it(
    program: capture.Capture,
) -> None:
    assert _named(program, _SERVICE_TYPE, _SESSION_STORE).state['ingress'] == 'INGRESS_TRAFFIC_INTERNAL_ONLY'
    assert capture.backends_fronting(program, _SESSION_STORE) == []


def test_the_dispatcher_is_handed_every_setting_its_entrypoint_reads(program: capture.Capture) -> None:
    # `settings_from` exits on a missing name, as the service would at its start.
    env = capture.env_values(_named(program, _SERVICE_TYPE, _DISPATCHER))
    read = dispatcher_main.settings_from({name: str(value) for name, value in env.items()})
    job = _named(program, _JOB_TYPE, _SANDBOX_JOB).state
    (key,) = capture.of_type(program, _KEY_TYPE)
    assert (read.job_project, read.job_region, read.job_name) == (job['project'], job['location'], _SANDBOX_JOB)
    assert read.session_token_key_version.startswith(f'{key.id}/cryptoKeyVersions/')


def test_the_dispatcher_derives_a_sessions_token_with_the_key_version_the_web_tier_derives_it_with(
    program: capture.Capture,
) -> None:
    # Another version derives another token for the same session, which resolves to no Analysis: every decision
    # would be refused, and every execution would start with a token that no service takes.
    name = 'THEMIS_SESSION_TOKEN_KEY_VERSION'
    dispatcher = capture.env_values(_named(program, _SERVICE_TYPE, _DISPATCHER))[name]
    assert dispatcher
    assert dispatcher == capture.env_values(_named(program, _SERVICE_TYPE, 'themis-web'))[name]


def test_the_sweep_calls_the_dispatchers_sweep_route_as_the_scheduler_account(program: capture.Capture) -> None:
    target = _named(program, _SCHEDULE_TYPE, _SWEEP_SCHEDULE).state['httpTarget']
    urls = _named(program, _SERVICE_TYPE, _DISPATCHER).state['urls']
    token = target['oidcToken']
    assert target['httpMethod'] == 'POST'
    # Cloud Run admits an identity token only for a URL it serves the service at.
    assert token['audience'] in urls
    assert target['uri'] == f'{token["audience"]}{handler.SWEEP_PATH}'
    assert f'serviceAccount:{token["serviceAccountEmail"]}' == _account(program, _SWEEP_SCHEDULER)


def test_a_wake_up_and_the_sweep_are_addressed_to_one_url_of_the_dispatcher(program: capture.Capture) -> None:
    # The session store builds a task's URL from its setting and the wake route, and the two routes share a host.
    told = capture.env_values(_named(program, _SERVICE_TYPE, _SESSION_STORE))[session_store_main.DISPATCHER_URL_VAR]
    swept = _named(program, _SCHEDULE_TYPE, _SWEEP_SCHEDULE).state['httpTarget']['uri']
    assert swept.removesuffix(handler.SWEEP_PATH) == told
    assert handler.WAKE_PATH == cloud_tasks.WAKE_PATH


def test_the_sweep_runs_at_the_interval_the_session_store_checks_its_start_allowance_against(
    program: capture.Capture,
) -> None:
    # The session store refuses a start allowance that is a multiple of the interval it believes the sweep has.
    match = _EVERY_MINUTES.fullmatch(str(_named(program, _SCHEDULE_TYPE, _SWEEP_SCHEDULE).state['schedule']))
    assert match, 'the sweep does not run every so many minutes'
    assert datetime.timedelta(minutes=int(match.group(1))) == settings.SWEEP_INTERVAL


def test_the_scheduler_waits_for_a_sweep_as_long_as_the_dispatcher_lets_one_take(program: capture.Capture) -> None:
    # A sweep begins no session once its budget is spent and cancels none, so it ends within the budget and the
    # steps of one session. A shorter deadline would have the scheduler give a running sweep up as failed.
    deadline = _seconds(_named(program, _SCHEDULE_TYPE, _SWEEP_SCHEDULE).state['attemptDeadline'])
    longest_sweep = sweep.SERVICE_LIMITS.budget + dispatcher_wake.SERVICE_TIMEOUTS.total
    assert longest_sweep <= deadline < settings.SWEEP_INTERVAL


@pytest.mark.parametrize('service', [_DISPATCHER, _SESSION_STORE])
def test_a_service_the_sweep_calls_scales_to_zero_and_bills_cpu_only_while_it_handles_a_request(
    program: capture.Capture, service: str
) -> None:
    # The sweep calls both every five minutes. With a warm instance, or with CPU always allocated, that call would
    # keep the service billed around the clock (session-store.md, "The sweep"). A container that sets resource
    # limits deploys with CPU always allocated unless it states the billing, so both state it.
    registration = _named(program, _SERVICE_TYPE, service)
    assert registration.state['template']['scaling']['minInstanceCount'] == 0
    resources = _container(registration)['resources']
    assert isinstance(resources, dict)
    assert resources['cpuIdle'] is True


def _policy(program: capture.Capture, name: str) -> capture.Registration:
    (policy,) = [
        registration
        for urn, registration in program.resources.items()
        if capture.urn_type_chain(urn)[-1] == _POLICY_TYPE and urn.endswith(f'::{name}')
    ]
    return policy


def _promql_condition(program: capture.Capture, name: str) -> dict[str, object]:
    """The PromQL condition of the policy `name`, which is its only condition."""
    (condition,) = _policy(program, name).state['conditions']
    return condition['conditionPrometheusQueryLanguage']


def _service_errors(service: str) -> str:
    """What a Logs Explorer link to the entries of the Cloud Run service `service` holds."""
    return f'resource.labels.service_name%3D%22{service}%22'


def test_the_waiting_alert_opens_past_a_wait_that_a_healthy_restart_does_not_reach(
    program: capture.Capture,
) -> None:
    # A worker that died is replaced within a lease, a sweep interval and a start, so a limit under their sum
    # would page on a restart that needs nobody.
    query = str(_promql_condition(program, _WAITING_POLICY)['query'])
    assert re.search(r'\bthemis_sessions_oldest_wait_seconds\b', query), query
    (limit,) = re.findall(r'> (\d+)$', query)
    assert datetime.timedelta(seconds=int(limit)) == alerts.SESSION_WAIT_LIMIT
    assert alerts.SESSION_WAIT_LIMIT > settings.LEASE_DURATION + settings.SWEEP_INTERVAL + settings.START_ALLOWANCE


def test_the_silent_sweep_alert_opens_when_several_sweeps_have_reported_nothing(program: capture.Capture) -> None:
    # A sweep that has stopped writes nothing, which the waiting alert reads as nothing waiting.
    condition = _promql_condition(program, _SILENT_SWEEP_POLICY)
    query = str(condition['query'])
    assert query.startswith('absent_over_time(')
    assert re.search(r'\bthemis_sessions_waiting\b', query), query
    (window,) = re.findall(r'\[(\w+)\]', query)
    assert promql.duration(window) >= 2 * settings.SWEEP_INTERVAL
    # The absence of a metric that never existed holds at once, so the condition has to outlast a first sweep.
    assert _seconds(condition['duration']) >= settings.SWEEP_INTERVAL


def test_the_waiting_alerts_page_sends_its_reader_to_resources_the_program_declares(
    program: capture.Capture,
) -> None:
    page = str(_policy(program, _WAITING_POLICY).state['documentation']['content'])
    config = capture.stack_config('dev')
    executions = alerts.job_executions_url(
        project=config['gcp:project'], region=config['gcp:region'], job_name=_SANDBOX_JOB
    )
    assert executions in page
    assert _service_errors(_DISPATCHER) in page


def test_the_silent_sweep_alerts_page_sends_its_reader_to_resources_the_program_declares(
    program: capture.Capture,
) -> None:
    page = str(_policy(program, _SILENT_SWEEP_POLICY).state['documentation']['content'])
    assert _SWEEP_SCHEDULE in page
    for service in (_DISPATCHER, _SESSION_STORE):
        assert _service_errors(service) in page, service
