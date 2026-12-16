"""The report reads exactly the queries the infrastructure renders, and fails on anything else naming the variable.

The round trip is the contract test between the two sides: `themis_infra.cost_report.report_environment` is what the
Pulumi program puts into the Job's environment, and `report_queries.read` is what the Job reads out of it. Production
code never imports `themis_infra`; this test reaches it through pytest's `pythonpath`, which puts `infra` on the
path. Unlike `test_metric_contract.py`, the module cannot be loaded by file path alone: it imports the program's
other modules by package name.
"""

from __future__ import annotations

import dataclasses

import pytest

from themis.services.cost_exporter import report_queries
from themis_infra import cost_report


def test_the_rendered_queries_round_trip() -> None:
    rendered = cost_report.report_environment()

    parsed = report_queries.read(rendered)

    assert dataclasses.asdict(parsed) == cost_report.report_queries()


def _environment() -> dict[str, str]:
    return {
        **{report_queries.variable('day', key): f'day {key}' for key in report_queries.DAY_KEYS},
        **{report_queries.variable('hourly', key): f'hourly {key}' for key in report_queries.HOURLY_KEYS},
    }


def test_a_query_is_read_from_the_variable_of_its_group_and_key() -> None:
    environment = {**_environment(), 'THEMIS_COST_REPORT_QUERY_DAY_AGENT_BY_MODEL': 'the split'}

    assert report_queries.read(environment).day.agent_by_model == 'the split'


def test_a_variable_that_carries_no_query_is_left_alone() -> None:
    parsed = report_queries.read({**_environment(), 'THEMIS_COST_REPORT_PROJECT': 'themis-test'})

    assert parsed.hourly.ci == 'hourly ci'


@pytest.mark.parametrize('missing', ['THEMIS_COST_REPORT_QUERY_DAY_WORKSPACE', 'THEMIS_COST_REPORT_QUERY_HOURLY_CI'])
def test_a_missing_query_fails_naming_its_variable(missing: str) -> None:
    environment = _environment()
    del environment[missing]
    with pytest.raises(ValueError, match=rf'unset or empty: {missing}$'):
        report_queries.read(environment)


def test_an_empty_query_fails_naming_its_variable() -> None:
    environment = {**_environment(), 'THEMIS_COST_REPORT_QUERY_DAY_CONVERT': ''}
    with pytest.raises(ValueError, match=r'unset or empty: THEMIS_COST_REPORT_QUERY_DAY_CONVERT$'):
        report_queries.read(environment)


def test_a_query_the_report_does_not_read_fails_naming_its_variable() -> None:
    # The program rendering a query that this side ignores is the two sides out of step.
    environment = {**_environment(), 'THEMIS_COST_REPORT_QUERY_DAY_CONVERT_BY_MODEL': 'q'}
    with pytest.raises(ValueError, match=r'does not read: THEMIS_COST_REPORT_QUERY_DAY_CONVERT_BY_MODEL$'):
        report_queries.read(environment)
