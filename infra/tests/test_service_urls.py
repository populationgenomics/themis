"""A workload handed a service's URL dials the audience the service checks, as an account that may invoke it.

A service that checks the audience of its callers' ID tokens states its own URL as `THEMIS_ID_TOKEN_AUDIENCE`, and
a caller of the service `themis-<name>` is handed the URL to dial as `THEMIS_<NAME>_URL`. The caller mints its
token for that URL, so a caller handed any other URL of the service is refused on every call, and Cloud Run
refuses a caller whose account holds no invoker binding before the service sees it.
"""

from __future__ import annotations

from typing import NamedTuple

import pytest

from themis_infra import capture

_AUDIENCE = 'THEMIS_ID_TOKEN_AUDIENCE'
_INVOKER = 'roles/run.invoker'
_SERVICE_TYPE = 'gcp:cloudrunv2/service:Service'
# The services whose images verify the audience of a caller's ID token (docs/design/rpc-authorization.md).
_AUDIENCE_CHECKING = (
    'themis-auth',
    'themis-evidence',
    'themis-sample-metadata',
    'themis-session-store',
    'themis-sheaf',
    'themis-spliceai2-model',
)


class _Dial(NamedTuple):
    caller: str
    """The calling workload's name."""
    account: str
    """The IAM member the caller runs as."""
    service: str
    """The service it is handed the URL of."""
    url: object


def _url_variable(service: str) -> str:
    return f'THEMIS_{service.removeprefix("themis-").upper().replace("-", "_")}_URL'


def _dials(program: capture.Capture) -> tuple[dict[str, object], list[_Dial]]:
    """Each audience a service states, and every URL of an audience-checking service a workload is handed."""
    registrations = capture.of_type(program, _SERVICE_TYPE) + capture.of_type(program, 'gcp:cloudrunv2/job:Job')
    envs = {str(r.state['name']): capture.env_values(r) for r in registrations}
    accounts = {w.name: f'serviceAccount:{w.service_account}' for w in program.workloads}
    audiences = {name: env[_AUDIENCE] for name, env in envs.items() if _AUDIENCE in env}
    dials = [
        _Dial(caller, accounts[caller], service, env[_url_variable(service)])
        for caller, env in envs.items()
        for service in _AUDIENCE_CHECKING
        if _url_variable(service) in env
    ]
    return audiences, dials


@pytest.mark.parametrize('service', _AUDIENCE_CHECKING)
def test_a_service_that_checks_its_callers_audience_states_one_of_its_own_urls(
    program: capture.Capture, service: str
) -> None:
    # The image refuses every caller's token without it, and a token minted for a URL Cloud Run does not serve the
    # service at never arrives.
    (registration,) = [r for r in capture.of_type(program, _SERVICE_TYPE) if r.state['name'] == service]
    audience = capture.env_values(registration).get(_AUDIENCE)
    assert audience, f'{service} states no {_AUDIENCE}'
    assert audience in registration.state['urls'], f'{service} checks {audience}, which is none of its URLs'


def test_no_other_service_states_an_audience(program: capture.Capture) -> None:
    audiences, _ = _dials(program)
    assert sorted(audiences) == sorted(_AUDIENCE_CHECKING)


def test_every_caller_dials_a_service_at_the_audience_it_checks(program: capture.Capture) -> None:
    audiences, dials = _dials(program)
    assert dials, 'no workload is handed the URL of a service that checks its audience; the check is vacuous'
    elsewhere = sorted((d.caller, d.service) for d in dials if d.url != audiences.get(d.service))
    assert not elsewhere, f'callers handed a URL other than the audience the service checks: {elsewhere}'


def test_every_caller_may_invoke_the_service_it_dials(program: capture.Capture) -> None:
    _, dials = _dials(program)
    invokers = {(b.target, b.member) for b in program.bindings if b.role == _INVOKER}
    refused = sorted((d.caller, d.service) for d in dials if (d.service, d.account) not in invokers)
    assert not refused, f'callers handed the URL of a service their account may not invoke: {refused}'
