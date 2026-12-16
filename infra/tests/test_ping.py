"""The scheduled ping, and the settings of the two services it keeps in memory.

A request every five minutes keeps an instance of the web app and of the auth service in memory for the price of the
requests alone, and that holds only while both are billed by request and neither keeps a minimum instance
(docs/design/infrastructure.md, "What the ping costs"). The ping enters through the load balancer and IAP as an
account that is granted nothing, and the web app is told that account, which is the only caller it admits to the
ping's path.
"""

from __future__ import annotations

import pathlib

import pytest

from themis_infra import capture, ping

_REPO = pathlib.Path(__file__).resolve().parents[2]
_SERVICE_TYPE = 'gcp:cloudrunv2/service:Service'
_SCHEDULE_TYPE = 'gcp:cloudscheduler/job:Job'
_PINGED = ('themis-web', 'themis-auth')
_PING_ACCOUNT_ID = 'themis-ping-scheduler'


def _template(program: capture.Capture, service: str) -> dict[str, object]:
    (registration,) = [s for s in capture.of_type(program, _SERVICE_TYPE) if s.state['name'] == service]
    return registration.state['template']


def _ping(program: capture.Capture) -> dict[str, object]:
    (schedule,) = [s for s in capture.of_type(program, _SCHEDULE_TYPE) if s.state['name'] == 'themis-ping']
    return dict(schedule.state)


def _ping_account(program: capture.Capture) -> str:
    return f'{_PING_ACCOUNT_ID}@{program.project}.iam.gserviceaccount.com'


@pytest.mark.parametrize('stack', capture.stack_names())
@pytest.mark.parametrize('service', _PINGED)
def test_a_pinged_service_is_billed_by_request(
    stack_programs: dict[str, capture.Capture], stack: str, service: str
) -> None:
    # Under instance-based billing an instance is charged for as long as it lives, and the ping keeps it alive.
    (container,) = _template(stack_programs[stack], service)['containers']  # pyright: ignore[reportGeneralTypeIssues]
    assert container['resources']['cpuIdle'] is True


@pytest.mark.parametrize('stack', capture.stack_names())
@pytest.mark.parametrize('service', _PINGED)
def test_a_pinged_service_keeps_no_minimum_instance(
    stack_programs: dict[str, capture.Capture], stack: str, service: str
) -> None:
    # A minimum instance is charged while idle, ping or no ping. A stack that sets one has decided to pay for the
    # guarantee, and changes this test with that cost in view.
    assert _template(stack_programs[stack], service)['scaling']['minInstanceCount'] == 0  # pyright: ignore[reportIndexIssue]


@pytest.mark.parametrize('stack', capture.stack_names())
def test_the_ping_goes_to_the_web_apps_public_origin_every_five_minutes(
    stack_programs: dict[str, capture.Capture], stack: str
) -> None:
    job = _ping(stack_programs[stack])
    domain = capture.stack_config(stack)['themis:domain']
    # Well inside the 15 minutes for which Cloud Run may keep an idle instance.
    assert job['schedule'] == '*/5 * * * *'
    assert job['httpTarget']['uri'] == f'https://{domain}/api/ping'  # pyright: ignore[reportIndexIssue]
    assert job['httpTarget']['httpMethod'] == 'POST'  # pyright: ignore[reportIndexIssue]


@pytest.mark.parametrize('stack', capture.stack_names())
def test_the_ping_carries_the_ping_accounts_token_for_the_client_iap_signs_people_in_through(
    stack_programs: dict[str, capture.Capture], stack: str
) -> None:
    # IAP on the web service refuses a service account's ID token for any other audience.
    program = stack_programs[stack]
    token = _ping(program)['httpTarget']['oidcToken']  # pyright: ignore[reportIndexIssue]
    assert token == {
        'serviceAccountEmail': _ping_account(program),
        'audience': capture.stack_config(stack)['themis:iapOauthClientId'],
    }


def test_the_web_app_is_told_the_account_the_ping_is_sent_as(program: capture.Capture) -> None:
    (web,) = [s for s in capture.of_type(program, _SERVICE_TYPE) if s.state['name'] == 'themis-web']
    assert capture.env_values(web)['THEMIS_PING_ACCOUNT'] == _ping_account(program)


def test_the_ping_account_is_granted_nothing(program: capture.Capture) -> None:
    member = f'serviceAccount:{_ping_account(program)}'
    assert member in {
        str(account.state['member']) for account in capture.of_type(program, 'gcp:serviceaccount/account:Account')
    }, 'the program declares no ping account; the check is vacuous'
    assert [b for b in program.bindings if b.member == member] == []


def test_the_web_app_has_a_route_at_the_path_the_schedule_calls() -> None:
    route = _REPO / 'apps' / 'web' / 'src' / 'app' / ping.PATH.removeprefix('/') / 'route.ts'
    assert route.is_file(), route
