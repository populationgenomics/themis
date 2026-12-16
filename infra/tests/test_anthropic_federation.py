"""Only the workloads that call the Claude API are handed a federation rule, each its own.

A workload exchanges its account's identity for an Anthropic token under the rule its environment names
(docs/runbooks/claude-api-wif.md, Path B). A rule pins one account, so two workloads of different accounts under
one rule would leave one of them refused at every exchange, and a workload that calls no model has no use for one.
"""

from __future__ import annotations

from themis_infra import capture

_RULE = 'ANTHROPIC_FEDERATION_RULE_ID'
# The workloads that call the Claude API: the sandbox job for the agent's model requests, and the convert worker's
# two services for transcriptions.
_FEDERATED = frozenset({'themis-sandbox', 'themis-convert-worker', 'themis-convert-bulk-worker'})


def _rules(program: capture.Capture) -> dict[str, tuple[str, object]]:
    """Each workload that is handed a federation rule, with the account it runs as and the rule."""
    registrations = capture.of_type(program, 'gcp:cloudrunv2/service:Service') + capture.of_type(
        program, 'gcp:cloudrunv2/job:Job'
    )
    accounts = {workload.name: workload.service_account for workload in program.workloads}
    return {
        str(registration.state['name']): (accounts[str(registration.state['name'])], env[_RULE])
        for registration in registrations
        if _RULE in (env := capture.env_values(registration))
    }


def test_only_the_workloads_that_call_the_claude_api_are_handed_a_federation_rule(program: capture.Capture) -> None:
    assert set(_rules(program)) == _FEDERATED


def test_two_workloads_share_a_federation_rule_only_where_they_run_as_one_account(program: capture.Capture) -> None:
    # A rule pins one account, so a workload handed the rule of another account is refused at every exchange.
    accounts_of: dict[object, set[str]] = {}
    for account, rule in _rules(program).values():
        accounts_of.setdefault(rule, set()).add(account)
    assert accounts_of, 'no workload is handed a federation rule; the check is vacuous'
    shared = {rule: sorted(accounts) for rule, accounts in accounts_of.items() if len(accounts) > 1}
    assert not shared, f'federation rules handed to workloads of several accounts: {shared}'


def test_a_workload_that_is_handed_a_rule_is_handed_the_three_ids_an_exchange_needs_beside_it(
    program: capture.Capture,
) -> None:
    registrations = capture.of_type(program, 'gcp:cloudrunv2/service:Service') + capture.of_type(
        program, 'gcp:cloudrunv2/job:Job'
    )
    for registration in registrations:
        env = capture.env_values(registration)
        if _RULE not in env:
            continue
        for name in ('ANTHROPIC_ORGANIZATION_ID', 'ANTHROPIC_SERVICE_ACCOUNT_ID', 'ANTHROPIC_WORKSPACE_ID'):
            assert env.get(name), (registration.state['name'], name)
