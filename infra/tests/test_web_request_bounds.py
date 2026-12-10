"""The web service states how long one request may take and how many requests one instance holds open at once.

The service streams a stored file's bytes to a browser for as long as the browser takes them, so these two values bound
what its streamed answers can hold of it (docs/design/access-control.md). Left out of the template, each takes
whatever Cloud Run gives a service that states none, and the bound is then a value no file of the tree holds.
"""

from __future__ import annotations

from themis_infra import capture

_WEB = 'themis-web'
_SERVICE = 'gcp:cloudrunv2/service:Service'


def _web_template(program: capture.Capture) -> dict[str, object]:
    (service,) = [s for s in capture.of_type(program, _SERVICE) if s.state['name'] == _WEB]
    return service.state['template']


def test_the_web_service_states_its_request_timeout(program: capture.Capture) -> None:
    assert 'timeout' in _web_template(program)


def test_the_web_service_states_how_many_requests_an_instance_holds(program: capture.Capture) -> None:
    # Cloud Run reads a stated 0 as no statement and applies its default, so 0 fails as an absent value does.
    assert _web_template(program).get('maxInstanceRequestConcurrency')
