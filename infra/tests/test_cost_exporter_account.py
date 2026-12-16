"""The service account `themis-cost-exporter` stays declared, with no deletion guard, grant or workload.

A stack's state may hold the account protected, and an update that deletes a protected resource fails. So the
program has to declare it, under the URN it has in state and unguarded, until every stack's state holds it that way
(`themis_infra.cost.CostExporter`).
"""

from __future__ import annotations

import pytest

from themis_infra import capture

_URN_IN_STATE = '::themis::themis:infra:CostExporter$gcp:serviceaccount/account:Account::themis-cost-exporter-runtime'
_EMAIL_PREFIX = 'themis-cost-exporter@'


@pytest.mark.parametrize('stack', capture.stack_names())
def test_the_account_is_declared_under_its_urn_in_state_without_a_deletion_guard(
    stack_programs: dict[str, capture.Capture], stack: str
) -> None:
    program = stack_programs[stack]

    [(urn, registration)] = [(urn, r) for urn, r in program.resources.items() if urn.endswith(_URN_IN_STATE)]

    assert registration.state['accountId'] == 'themis-cost-exporter'
    assert urn not in program.guarded


def test_a_deletion_guard_is_read_off_a_resource_that_has_one(program: capture.Capture) -> None:
    # The reserved address is protected, so a capture that recorded no guard at all would leave the test above
    # with nothing to refuse.
    assert [urn for urn in program.guarded if urn.endswith('::themis-ip')]


@pytest.mark.parametrize('stack', capture.stack_names())
def test_the_account_holds_no_grant_and_no_workload_runs_as_it(
    stack_programs: dict[str, capture.Capture], stack: str
) -> None:
    program = stack_programs[stack]

    grants = [binding for binding in program.bindings if binding.member.startswith(f'serviceAccount:{_EMAIL_PREFIX}')]
    workloads = [workload.name for workload in program.workloads if workload.service_account.startswith(_EMAIL_PREFIX)]

    assert (grants, workloads) == ([], [])
