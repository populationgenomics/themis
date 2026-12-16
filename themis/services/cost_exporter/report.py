"""The morning spend report (`python -m themis.services.cost_exporter.report`): one run, then exit.

A Cloud Run Job execution on the report's schedule (`infra/themis_infra/cost_report.py`). The environment carries the
queries as the program renders them, one variable each, the GCP project whose metrics they read, the Slack channel
and bot token the report posts with, the schedule's time zone and the run's deadline; all are read before any network
call, and a missing or malformed one fails the run naming it. The run reads the day's figures at the window's end,
which are the total across producers, then each producer, with the agent's figure split by the model that ran each
attempt. It posts them once with a chart of the window hour by hour, or posts nothing when no figure moved. A producer
no series answered for reads as no data, not as nothing spent. The heading names the window's end in the schedule's
zone. A query Monitoring could not serve is asked again, a bounded number of times and within the deadline; the post
is made once.
"""

from __future__ import annotations

import dataclasses
import datetime
import functools
import logging
import os
import time
import zoneinfo
from collections.abc import Callable, Mapping

import google.auth
from google.auth.transport import requests as google_auth_requests

from themis.services.cost_exporter import chart, env, money, promql, report_queries, slack
from themis.telemetry import names

_DEADLINE_VAR = 'THEMIS_COST_REPORT_DEADLINE_SECONDS'
_TIME_ZONE_VAR = 'THEMIS_COST_REPORT_TIME_ZONE'

_WINDOW = datetime.timedelta(hours=24)
_STEP = datetime.timedelta(hours=1)
_REQUESTS_PER_QUERY = 3
_PAUSE_BETWEEN_REQUESTS_SECONDS = 2.0
_SCOPES = ('https://www.googleapis.com/auth/cloud-platform',)

_AGENT_TITLE = 'Agent'
_CONVERT_TITLE = 'Convert worker'
_CI_TITLE = 'CI (Claude Code)'

_logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Settings:
    """The run's configuration, read whole from the environment before any network call.

    Attributes:
        queries: The report's PromQL, as the program renders it.
        project: The GCP project whose metrics are queried.
        slack_channel_id: The channel the report is posted to, by id.
        slack_bot_token: The bot token of the Slack app that posts.
        dashboard_url: The spend dashboard's console URL, which the message ends with a link to.
        deadline_seconds: The run's time budget, well under the Job's timeout.
        time_zone: The schedule's zone, which the report dates its window in.
    """

    queries: report_queries.Queries
    project: str
    slack_channel_id: str
    slack_bot_token: str = dataclasses.field(repr=False)
    dashboard_url: str
    deadline_seconds: int
    time_zone: zoneinfo.ZoneInfo


def settings_from(environ: Mapping[str, str]) -> Settings:
    """Read the run's settings from `environ`; a missing or malformed value exits naming its variable."""
    try:
        queries = report_queries.read(environ)
    except ValueError as e:
        raise SystemExit(str(e)) from None
    zone_name = env.require(environ, _TIME_ZONE_VAR)
    try:
        time_zone = zoneinfo.ZoneInfo(zone_name)
    except zoneinfo.ZoneInfoNotFoundError:
        raise SystemExit(f'{_TIME_ZONE_VAR} names no known time zone: {zone_name!r}') from None
    return Settings(
        queries=queries,
        project=env.require(environ, 'THEMIS_COST_REPORT_PROJECT'),
        slack_channel_id=env.require(environ, 'THEMIS_COST_REPORT_SLACK_CHANNEL_ID'),
        slack_bot_token=env.require(environ, 'THEMIS_COST_REPORT_SLACK_BOT_TOKEN'),
        dashboard_url=env.require(environ, 'THEMIS_COST_REPORT_DASHBOARD_URL'),
        deadline_seconds=env.positive_seconds(environ, _DEADLINE_VAR),
        time_zone=time_zone,
    )


class Deadline:
    """The run's time budget, checked between network calls.

    The clients are synchronous and each request carries its own timeout, so the budget is enforced at the seams: a
    check that finds it spent raises before the next call starts. The Job's timeout backstops a call that hangs.
    """

    def __init__(self, seconds: int, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._seconds = seconds
        self._clock = clock
        self._started = clock()

    def check(self) -> None:
        """Raise `TimeoutError` once the budget is spent."""
        if self._clock() - self._started > self._seconds:
            raise TimeoutError(f'the run exceeded its {self._seconds}s deadline')


@dataclasses.dataclass(frozen=True)
class Day:
    """The trailing day's figures, in cents; `None` where no series answered — nothing to read, not zero spend.

    Attributes:
        workspace: Every producer's spend as one figure.
        agent: The agent's spend.
        agent_by_model: The agent's spend by the model that ran each attempt, for the models with spend.
        convert: The convert workers' spend.
        ci: Claude Code's spend in CI.
    """

    workspace: float | None
    agent: float | None
    agent_by_model: Mapping[str, float]
    convert: float | None
    ci: float | None

    @property
    def moved(self) -> bool:
        """Whether any figure is non-zero: what makes the day worth a post."""
        return any((self.workspace, self.agent, self.convert, self.ci))


@dataclasses.dataclass(frozen=True)
class Outcome:
    """What a run read and whether it posted, for the entrypoint to log."""

    day: Day
    posted: bool


def figure(cents: float | None) -> str:
    """A day figure for a reader: dollars, or `no data` where no series answered."""
    return 'no data' if cents is None else money.dollars(cents)


def window_end(at: datetime.datetime, tz: zoneinfo.ZoneInfo) -> str:
    """The window's end as the reader's morning: `Tue 8 Sep 2026 08:00 (Australia/Sydney)`."""
    local = at.astimezone(tz)
    return f'{local:%a} {local.day} {local:%b %Y %H:%M} ({tz.key})'


def _answer[T](label: str, ask: Callable[[], T], *, deadline: Deadline, sleep: Callable[[float], None]) -> T:
    """What `ask` returns, asking again after a pause while the source is unavailable.

    The deadline is checked before every request, so none starts once the budget is spent.

    Raises:
        promql.UnavailableError: The source was unavailable for every request the query is allowed.
        TimeoutError: The deadline passed before a request.
    """
    request = 1
    while True:
        deadline.check()
        try:
            return ask()
        except promql.UnavailableError as e:
            if request == _REQUESTS_PER_QUERY:
                raise
            _logger.warning('%s: request %d of %d failed: %s', label, request, _REQUESTS_PER_QUERY, e)
        sleep(_PAUSE_BETWEEN_REQUESTS_SECONDS)
        request += 1


def read_day(
    queries: report_queries.DayQueries,
    source: promql.PromQL,
    *,
    at: datetime.datetime,
    deadline: Deadline,
    sleep: Callable[[float], None],
) -> Day:
    """The day's figures, each query evaluated at `at`."""

    def read(name: str, query: str) -> float | None:
        return _answer(f'day {name}', lambda: source.instant(query, at=at), deadline=deadline, sleep=sleep)

    return Day(
        workspace=read('workspace', queries.workspace),
        agent=read('agent', queries.agent),
        agent_by_model=_answer(
            'day agent_by_model',
            lambda: source.instant_by(queries.agent_by_model, label=names.MODEL_LABEL, at=at),
            deadline=deadline,
            sleep=sleep,
        ),
        convert=read('convert', queries.convert),
        ci=read('ci', queries.ci),
    )


def read_hourly(
    queries: report_queries.HourlyQueries,
    source: promql.PromQL,
    *,
    start: datetime.datetime,
    end: datetime.datetime,
    deadline: Deadline,
    sleep: Callable[[float], None],
) -> list[chart.Series]:
    """Each producer's hourly series over (`start`, `end`], in dollars, as the chart draws them."""

    def read(name: str, label: str, query: str) -> chart.Series:
        points = _answer(
            f'hourly {name}',
            # An evaluation covers the hour ending at it, so the first is one step in: 24 bars tile the window.
            lambda: source.range(query, start=start + _STEP, end=end, step=_STEP),
            deadline=deadline,
            sleep=sleep,
        )
        return chart.Series(label, [(at, money.to_dollars(value)) for at, value in points])

    return [
        read('agent', _AGENT_TITLE, queries.agent),
        read('convert', _CONVERT_TITLE, queries.convert),
        read('ci', _CI_TITLE, queries.ci),
    ]


def message(day: Day, at: datetime.datetime, tz: zoneinfo.ZoneInfo, *, dashboard_url: str) -> str:
    """The post's text: the total, one line per producer (the agent's line with its models), the dashboard link.

    The link is in Slack's own syntax, `<url|text>`, which a file upload's comment renders as a link.
    """
    models = ''
    if day.agent_by_model:
        by_spend = sorted(day.agent_by_model.items(), key=lambda item: (-item[1], item[0]))
        models = ' (' + ', '.join(f'{model} {money.dollars(cents)}' for model, cents in by_spend) + ')'
    return '\n'.join(
        [
            f'Themis spend in the 24 h to {window_end(at, tz)}: {figure(day.workspace)}',
            f'• {_AGENT_TITLE}: {figure(day.agent)}{models}',
            f'• {_CONVERT_TITLE}: {figure(day.convert)}',
            f'• {_CI_TITLE}: {figure(day.ci)}',
            f'<{dashboard_url}|Spend dashboard>',
        ]
    )


def chart_title(at: datetime.datetime, tz: zoneinfo.ZoneInfo) -> str:
    """The chart's heading, dated by the window's end in `tz`."""
    return f'Themis spend per hour, by producer — 24 h to {window_end(at, tz)}'


def chart_filename(at: datetime.datetime, tz: zoneinfo.ZoneInfo) -> str:
    """The chart's filename, dated by the window's end in `tz`."""
    return f'themis-spend-{at.astimezone(tz):%Y-%m-%d}.png'


def run(
    queries: report_queries.Queries,
    source: promql.PromQL,
    channel: slack.ReportChannel,
    *,
    channel_id: str,
    now: Callable[[], datetime.datetime],
    deadline: Deadline,
    sleep: Callable[[float], None],
    tz: zoneinfo.ZoneInfo,
    dashboard_url: str,
) -> Outcome:
    """Read the trailing 24 hours, then post the report once — unless no figure moved.

    Args:
        queries: The report's PromQL.
        source: Where the queries are evaluated.
        channel: Where the report is posted.
        channel_id: The channel posted to.
        now: The clock the window ends at, read once before any query.
        deadline: The run's time budget.
        sleep: How the run waits before asking an unavailable source again.
        tz: The zone the report dates its window in.
        dashboard_url: The spend dashboard's console URL, which the message ends with a link to.

    Raises:
        ValueError: `now` returned a naive datetime.
        TimeoutError: The deadline passed between two calls.
        Exception: Whatever the source or the channel raises (`promql.UnavailableError` only after a query's
            last allowed request); nothing is posted after a failed read.
    """
    end = now()
    if end.tzinfo is None:
        raise ValueError('precondition failed: the clock must return a timezone-aware datetime')
    start = end - _WINDOW
    day = read_day(queries.day, source, at=end, deadline=deadline, sleep=sleep)
    _log(day)
    if not day.moved:
        _logger.info('no figure moved in the 24 h to %s; nothing posted', end.isoformat())
        return Outcome(day=day, posted=False)
    series = read_hourly(queries.hourly, source, start=start, end=end, deadline=deadline, sleep=sleep)
    png = chart.render(chart_title(end, tz), series, window=(start, end), tz=tz)
    deadline.check()
    channel.post(channel_id, message(day, end, tz, dashboard_url=dashboard_url), png, chart_filename(end, tz))
    return Outcome(day=day, posted=True)


def _log(day: Day) -> None:
    for name, cents in (
        ('workspace', day.workspace),
        ('agent', day.agent),
        *((f'agent on {model}', cents) for model, cents in sorted(day.agent_by_model.items())),
        ('convert', day.convert),
        ('ci', day.ci),
    ):
        _logger.info('%s: %s in the last 24 h', name, figure(cents))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s %(message)s')
    settings = settings_from(os.environ)
    deadline = Deadline(settings.deadline_seconds)
    credentials, _ = google.auth.default(scopes=_SCOPES)
    with google_auth_requests.AuthorizedSession(credentials) as session:
        try:
            outcome = run(
                settings.queries,
                promql.CloudMonitoringPromQL(session, settings.project),
                slack.SlackChannel(slack.web_client(settings.slack_bot_token)),
                channel_id=settings.slack_channel_id,
                now=functools.partial(datetime.datetime.now, datetime.UTC),
                deadline=deadline,
                sleep=time.sleep,
                tz=settings.time_zone,
                dashboard_url=settings.dashboard_url,
            )
        except TimeoutError:
            raise SystemExit(f'the run exceeded its {settings.deadline_seconds}s deadline') from None
    if outcome.posted:
        _logger.info('posted to %s', settings.slack_channel_id)


if __name__ == '__main__':
    main()
