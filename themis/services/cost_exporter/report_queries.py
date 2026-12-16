"""The report's queries as the program renders them into the Job's environment: one variable for each query.

The Pulumi program (`infra/themis_infra/cost_report.py`, `report_environment`) is the one source of the PromQL; this
side knows only the names, which say what figure each query is and whether it is read at an instant over the day or
as an hourly range for the chart. A variable is named for its group and its key, `THEMIS_COST_REPORT_QUERY_DAY_AGENT`
for the day's agent figure. The run fails at startup, naming the variable, where one is missing or where the
environment holds a query this side does not read, so the two sides cannot drift silently. Every query yields cents.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping

VARIABLE_PREFIX = 'THEMIS_COST_REPORT_QUERY_'
"""What the name of every variable that carries a query starts with."""


@dataclasses.dataclass(frozen=True)
class DayQueries:
    """PromQL for the trailing day's figures, each evaluated at one instant.

    Attributes:
        workspace: Every producer's spend as one figure.
        agent: The agent's spend, derived from the price table.
        agent_by_model: The agent's spend as one series per model that ran an attempt, by the `model` label.
        convert: The convert workers' spend, derived from the price table.
        ci: Claude Code's spend in CI, its own figure.
    """

    workspace: str
    agent: str
    agent_by_model: str
    convert: str
    ci: str


@dataclasses.dataclass(frozen=True)
class HourlyQueries:
    """PromQL for the trailing hour's figure per producer, evaluated as a range at hourly steps.

    Attributes:
        agent: The agent's derived spend.
        convert: The convert workers' derived spend.
        ci: Claude Code's spend in CI.
    """

    agent: str
    convert: str
    ci: str


@dataclasses.dataclass(frozen=True)
class Queries:
    """The report's queries: the day's figures and the chart's series."""

    day: DayQueries
    hourly: HourlyQueries


DAY_KEYS = tuple(field.name for field in dataclasses.fields(DayQueries))
"""The keys of the day's queries, in the report's order."""
HOURLY_KEYS = tuple(field.name for field in dataclasses.fields(HourlyQueries))
"""The keys of the hourly queries, in the report's order."""
_DAY = 'day'
_HOURLY = 'hourly'


def variable(group: str, key: str) -> str:
    """The environment variable that carries the query `key` of the group `group`, which is `day` or `hourly`."""
    return f'{VARIABLE_PREFIX}{group}_{key}'.upper()


def read(environ: Mapping[str, str]) -> Queries:
    """The queries from the Job's environment.

    Raises:
        ValueError: A query's variable is unset or empty, or a variable with the queries' prefix carries a query the
            report does not read. The message names the variables.
    """
    expected = {
        *(variable(_DAY, key) for key in DAY_KEYS),
        *(variable(_HOURLY, key) for key in HOURLY_KEYS),
    }
    unexpected = sorted(name for name in environ if name.startswith(VARIABLE_PREFIX) and name not in expected)
    if unexpected:
        raise ValueError(f'the environment carries queries the report does not read: {", ".join(unexpected)}')
    missing = sorted(name for name in expected if not environ.get(name))
    if missing:
        raise ValueError(f'required environment variables are unset or empty: {", ".join(missing)}')
    return Queries(
        day=DayQueries(**{key: environ[variable(_DAY, key)] for key in DAY_KEYS}),
        hourly=HourlyQueries(**{key: environ[variable(_HOURLY, key)] for key in HOURLY_KEYS}),
    )
