"""Every caller granted invoke on a service that takes only internal traffic can reach it.

Internal ingress, and internal-and-load-balancer ingress, admit a request from a caller only if it arrives over a
same-project VPC or from a Google event source such as Cloud Tasks. A `run.app` URL resolves publicly to an address
Cloud Run reaches over the internet. A workload reaches the service over the VPC only with Direct VPC egress on the
services network, and with one of two egress settings. Either it routes all of its traffic into the VPC, whatever
address the URL's host resolves to. Or it routes only private ranges into the VPC, and the URL's host resolves into
one of them: the network's private DNS answers every attached workload with a private-access VIP
(`test_services_network.py`), which that setting counts among the private ranges. An invoker grant to any other
caller is a call Cloud Run refuses before IAM. One invoker arrives another way, through the load balancer, and only
where the ingress admits it: IAP's service agent.
"""

from __future__ import annotations

from themis_infra import capture

_NETWORK_TYPE = 'gcp:compute/network:Network'
_SERVICES_NETWORK_TYPE = 'themis:infra:ServicesNetwork'
_PROJECT_BINDING_TYPE = 'gcp:projects/iAMMember:IAMMember'
_LOAD_BALANCER = 'INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER'
_INTERNAL = frozenset({'INGRESS_TRAFFIC_INTERNAL_ONLY', _LOAD_BALANCER})
_INVOKER = 'roles/run.invoker'
_IAP_AGENT_DOMAIN = '@gcp-sa-iap.iam.gserviceaccount.com'
_SCHEDULE_TYPE = 'gcp:cloudscheduler/job:Job'
_AUTH = 'themis-auth'


def _services_network_id(program: capture.Capture) -> str:
    ids = [
        registration.id
        for urn, registration in program.resources.items()
        if capture.urn_type_chain(urn) == [_SERVICES_NETWORK_TYPE, _NETWORK_TYPE]
    ]
    assert len(ids) == 1, f'expected one services network, found {ids}'
    return ids[0]


def _services_with_ingress(program: capture.Capture, ingress: frozenset[str]) -> set[str]:
    return {w.name for w in program.workloads if w.kind == 'service' and w.ingress in ingress}


def _task_identities(program: capture.Capture) -> set[str]:
    """The accounts a Cloud Tasks task calls as: those a queue's enqueuer may act as."""
    enqueuers = {b.member for b in program.bindings if b.capability == 'TaskEnqueuer'}
    return {
        f'serviceAccount:{b.target.rpartition("/")[2]}'
        for b in program.bindings
        if b.capability == 'AccountUser' and b.member in enqueuers
    }


def _schedule_identities(program: capture.Capture) -> set[str]:
    """The accounts a Cloud Scheduler job calls a Cloud Run service as: those its identity token names."""
    targets = [schedule.state['httpTarget'] for schedule in capture.of_type(program, _SCHEDULE_TYPE)]
    return {
        f'serviceAccount:{target["oidcToken"]["serviceAccountEmail"]}' for target in targets if 'oidcToken' in target
    }


def _through_the_load_balancer(member: str) -> bool:
    return member.endswith(_IAP_AGENT_DOMAIN)


def test_every_invoker_of_an_internal_service_is_on_the_services_network(program: capture.Capture) -> None:
    internal = _services_with_ingress(program, _INTERNAL)
    behind_load_balancer = _services_with_ingress(program, frozenset({_LOAD_BALANCER}))
    network = _services_network_id(program)
    attached = {
        f'serviceAccount:{w.service_account}'
        for w in program.workloads
        if network in w.all_traffic_networks | w.private_ranges_networks
    }
    # Cloud Tasks and Cloud Scheduler count as internal traffic from the service's own project.
    event_sources = _task_identities(program) | _schedule_identities(program)
    # A project-level invoker reaches every service, the internal ones included.
    invokers = [
        (b.target if b.type_ != _PROJECT_BINDING_TYPE else 'every service', b.member)
        for b in program.bindings
        if b.role == _INVOKER and (b.target in internal or b.type_ == _PROJECT_BINDING_TYPE)
    ]
    assert invokers, 'no invoker grant on an internal service; the check is vacuous'
    unreachable = sorted(
        {
            (target, member)
            for target, member in invokers
            if member not in attached | event_sources
            and not (target in behind_load_balancer and _through_the_load_balancer(member))
        }
    )
    assert not unreachable, f'invokers of internal services with no egress into the services network: {unreachable}'


def test_auth_is_internal_only(program: capture.Capture) -> None:
    services = {w.name: w for w in program.workloads if w.kind == 'service'}
    assert _AUTH in services, f'no {_AUTH!r} service in the program'
    assert services[_AUTH].ingress == 'INGRESS_TRAFFIC_INTERNAL_ONLY', f'{_AUTH} is not internal-only'
