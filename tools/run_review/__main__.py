"""`python -m tools.run_review`: prepare, run, render and list a round of the run-review loop.

    uv run --group run_review python -m tools.run_review prepare --round 2026-10-05-0930 --workbench-project <id> \
        --project cpg-themis-dev
    uv run --group run_review python -m tools.run_review run --round 2026-10-05-0930 --anthropic-profile cpg-themis-dev
    uv run --group run_review python -m tools.run_review render --round 2026-10-05-0930
    uv run --group run_review python -m tools.run_review status --round 2026-10-05-0930

`prepare` reads the reference from the curation schema and records the round's settings; every later
command reads them from the round. Everything in GCP is reached as `themis-clu`, impersonated from the
operator's application-default login; the Anthropic event log is read with the operator's profile for
the dev deployment's workspace.

    uv run --group run_review python -m tools.run_review case-analysis --round 2026-11-13-1000 \
        --project <gcp project> --workbench-project <id> --family <family id> --instance <instance id> \
        --anthropic-profile <profile> [--kickoff-body-file <path>] [--clinvar-mask-file <path>] \
        [--model <id>] [--effort <level>]

`case-analysis` makes one attempt at one instance of an evaluation: it creates a case analysis run of
the family, waits for it, collects it, and reads it into the attempt's directory, where `result.json`
says what the attempt came to. It starts the round with the settings given if the round does not exist,
and resumes the attempt if its directory holds one.

A round takes attempts at many instances, and they can be made at the same time, each by a `case-analysis`
of its own. A `case-analysis` holds a lock on its attempt while it works, so a second one for the same
instance of the same round is refused until the first has ended.

The Analysis is created with the family's external id, the name its card and title show for the family.
`case-analysis` reads it from the Project's family listing before it creates anything, as the web app's
composer does for a family a person picks. A listing that cannot be read, or that does not hold the
family, stops the command before it records the attempt or creates an Analysis. `attempt.json` records
the external id, and a resumed attempt uses the recorded one and reads no listing. An attempt whose
`attempt.json` has no such field is resumed with a request that states no external id.

`--kickoff-body-file` names a UTF-8 text file whose text the run's kickoff has after its first line, in
place of the scenario's default body. The text is sent as the file holds it, without the line ending, LF
or CRLF, that closes the file. A file that starts with a byte-order mark is refused. The attempt's
`attempt.json` records the text, and the attempt is resumed with the same text only: with another, or
with none, the command refuses to go on.

`--clinvar-mask-file` names a JSON file that states the Analysis's ClinVar mask: its `assembly`, which
has to be `GRCh38`, its `coordinates`, which have to be `1-based, both ends inclusive`, and two lists,
`small` and `structural`, of entries with a `chrom`, a `start` and an `end`. The entries are sent as the
file holds them, and a file with any other key is refused. `attempt.json` records the file's SHA-256
digest and the number of entries in each list, and no entry is recorded, printed or logged. A resumed
attempt needs the same file again: the command refuses to go on with a file of another digest, with no
file where the attempt recorded one, and with a file where it recorded none. The create reply has to
state the size of the mask the request stated, or the attempt fails.

`--model` names the model the Analysis runs on, by a model id that the deployment offers, and `--effort`
the effort level it runs at. Without them the Analysis runs on the deployment's default model, at the
level the deployment's agent declares. `attempt.json` records both, and a resumed attempt needs the same
model and level again. Where either is given, the create reply has to state a model, and the model and
the level it states have to be the ones given, or the attempt fails and its run is interrupted. A run
whose create answer was lost is held to the model and the level the Project lists for its Analysis. Where
those are not the ones given, the command fails each time and interrupts nothing, since an Analysis found
in the list may be another round's run. `result.json` holds the model and the level of the create reply.
A collected run is not read, and the command fails, where its session ran on another model than the one
given, or than its create reply states where none was given.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import dataclasses
import datetime
import fcntl
import pathlib
import shutil
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence

# isort: off
# First: it sets the fork setting gRPC reads once, at gRPC's own first import.
from tools import clone_analysis

# isort: on
import anthropic
from google.auth import exceptions as google_auth_exceptions

from tools import clu, clu_database, operator_path, session_token, stack, web_app
from tools.run_review import rendering, rounds, widget_record
from tools.run_review.case_analysis import attempt, clinvar_mask_file, submission
from tools.run_review.run import provenance, runner, sessions
from tools.run_review.variant_classification import reference, scenario

_POLL_EVERY = datetime.timedelta(seconds=60)
_DEADLINE_MINUTES = 240
_SETTLE_SECONDS = 180
_WORKSPACE_HEADER = 'anthropic-workspace-id'
_LOCK = '.run.lock'
# The directory in a round of attempts that holds one lock file per attempt, named as the attempt's directory is.
_ATTEMPT_LOCKS = '.locks'
_REVIEW = 'review.md'
_RENDER_ERROR = 'render-error.txt'
# What a variant's directory holds that was made from its run, and moves aside with it on a rerun.
_DERIVED = (scenario.RENDERED_DIR, _REVIEW, _RENDER_ERROR)
# The stack option only dev sets: it lets `themis-clu` derive session tokens, which collection needs.
_DEV_OPT_IN = 'themis:cluDerivesSessionTokens'


class CommandError(Exception):
    """A command cannot proceed; the message says why."""


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    # A hangup or a kill unwinds like Ctrl-C. The signal reaches the main thread only, which stops starting
    # runs and waits for those in flight; a clone on a worker thread runs on to its own end, which deletes
    # its derived token, and the interpreter joins the workers at exit even if a second signal cuts the wait.
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, signal.default_int_handler)
    try:
        return args.handler(args)
    except (
        CommandError,
        rounds.RoundError,
        runner.RunError,
        provenance.ProvenanceError,
        attempt.AttemptError,
        clinvar_mask_file.MaskFileError,
        submission.InstanceIdError,
        submission.UnmappedError,
        rendering.RenderError,
        widget_record.RepositoryError,
        web_app.AccessRefusedError,
        web_app.RpcError,
        clu.GoogleCallError,
        google_auth_exceptions.DefaultCredentialsError,
    ) as e:
        print(f'error: {e}', file=sys.stderr)
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog='python -m tools.run_review', description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)

    prepare = commands.add_parser('prepare', help="start a round: read the reference, write each variant's kickoff")
    prepare.add_argument('--round', required=True, help='the round name, starting YYYY-MM-DD-HHMM')
    prepare.add_argument(
        '--workbench-project', required=True, help="the Themis Project the round's Analyses are created in"
    )
    prepare.add_argument('--project', required=True, help='GCP project, e.g. cpg-themis-dev')
    prepare.add_argument(
        '--deadline-minutes',
        type=int,
        default=_DEADLINE_MINUTES,
        help='when a run still going is interrupted (default: %(default)s)',
    )
    prepare.add_argument(
        '--settle-seconds',
        type=int,
        default=_SETTLE_SECONDS,
        help=(
            "how long after a run's end to wait for the worker's teardown push, which lands about a minute after "
            f'the end; at least {int(runner.SETTLE_FLOOR.total_seconds())} (default: %(default)s)'
        ),
    )
    prepare.set_defaults(handler=_prepare)

    run = commands.add_parser('run', help='create, watch and collect every runnable variant of a round')
    run.add_argument('--round', required=True)
    run.add_argument(
        '--anthropic-profile', required=True, help="the operator's Anthropic profile for the dev workspace"
    )
    run.add_argument('--variant', action='append', default=[], help='run only this variant; repeatable')
    run.add_argument(
        '--rerun',
        action='append',
        default=[],
        metavar='VARIANT',
        help="move this variant's run aside and create a new one, as for a straggler on another agent version; "
        'repeatable, and run with the --variant ones (without --variant, only these run)',
    )
    run.add_argument('--concurrency', type=int, default=4, help='runs in flight at once (default: %(default)s)')
    run.set_defaults(handler=_run)

    render_command = commands.add_parser(
        'render', help="render every collected run's record and its curators' submissions"
    )
    render_command.add_argument('--round', required=True)
    render_command.set_defaults(handler=_render)

    status = commands.add_parser('status', help='list where every variant of a round stands')
    status.add_argument('--round', required=True)
    status.set_defaults(handler=_status)

    case_analysis = commands.add_parser(
        'case-analysis',
        help='make one attempt at one instance of an evaluation: a case analysis run of one family, read to what it '
        'submitted',
    )
    case_analysis.add_argument(
        '--round', required=True, help='the round the attempt goes into; started with these settings if it is new'
    )
    case_analysis.add_argument('--project', required=True, help='GCP project of the dev deployment')
    case_analysis.add_argument(
        '--workbench-project', required=True, help='the Themis Project the Analysis is created in'
    )
    case_analysis.add_argument(
        '--family',
        required=True,
        help="the family's id in the site's sample registry; a new attempt needs the Project's family listing to "
        'hold it',
    )
    case_analysis.add_argument('--instance', required=True, help="the evaluation's id for the instance that family is")
    case_analysis.add_argument(
        '--anthropic-profile', required=True, help="the operator's Anthropic profile for the dev workspace"
    )
    case_analysis.add_argument(
        '--kickoff-body-file',
        type=pathlib.Path,
        help="a UTF-8 text file whose text the kickoff has after its first line, in place of the scenario's default "
        'body; sent as the file holds it, without the line ending (LF or CRLF) that closes the file, and recorded '
        'with the attempt, which is resumed with the same text only; a file that starts with a byte-order mark is '
        'refused',
    )
    case_analysis.add_argument(
        '--clinvar-mask-file',
        type=pathlib.Path,
        help="a JSON file that states the Analysis's ClinVar mask: `assembly` GRCh38, `coordinates` 1-based with "
        'both ends inclusive, and the lists `small` and `structural` of entries with `chrom`, `start` and `end`, '
        'sent as the file holds them; the attempt records the SHA-256 digest of the file and the size of each list, '
        'never an entry, and is resumed with the same file only',
    )
    case_analysis.add_argument(
        '--model',
        help="a model id that the deployment offers, for the Analysis to run on in place of the deployment's "
        'default model; recorded with the attempt, which is resumed with the same id only',
    )
    case_analysis.add_argument(
        '--effort',
        choices=list(attempt.EFFORT_LEVELS),
        help="the effort level the Analysis runs at, in place of the level the deployment's agent declares; "
        'recorded with the attempt, which is resumed with the same level only',
    )
    case_analysis.add_argument(
        '--deadline-minutes',
        type=int,
        help=f'when a run still going is interrupted; for a new round (default: {_DEADLINE_MINUTES})',
    )
    case_analysis.add_argument(
        '--settle-seconds',
        type=int,
        help=f"how long after a run's end to wait for the worker's push; for a new round (default: {_SETTLE_SECONDS})",
    )
    case_analysis.set_defaults(handler=_case_analysis)
    return parser


def _require_dev(project: str) -> None:
    """Refuse a GCP project whose stack is not dev's, before anything is read from or created in it.

    Raises:
        CommandError: If the stack deployed in `project` does not opt in to `themis-clu` deriving tokens.
    """
    try:
        opted_in = stack.value(project, _DEV_OPT_IN)
    except ValueError as e:
        raise CommandError(f'the loop runs against dev only, and {e}') from e
    if opted_in != 'true':
        raise CommandError(f'the loop runs against dev only, and the stack in {project} sets {_DEV_OPT_IN}={opted_in}')


def _require_timing(deadline_minutes: int, settle_seconds: int) -> None:
    """Refuse a deadline or a settle period a round cannot run under.

    Raises:
        CommandError: If the deadline is under a minute, or the settle period below the run half's floor.
    """
    if deadline_minutes < 1:
        raise CommandError('--deadline-minutes is at least 1')
    if datetime.timedelta(seconds=settle_seconds) < runner.SETTLE_FLOOR:
        raise CommandError(f'--settle-seconds is at least {int(runner.SETTLE_FLOOR.total_seconds())}')


def _settings(
    scenario_name: str, project: str, workbench_project: str, deadline_minutes: int, settle_seconds: int
) -> rounds.Settings:
    """The settings of a new round against the deployment in `project`, once its ACL is seen to hold the Project.

    Raises:
        CommandError: If the deployment's ACL holds no such Project.
    """
    service_account = clu.service_account(project)
    web_origin = web_app.origin(project)
    web = web_app.Workbench(web_origin, service_account)
    listed = {listed_project.id for listed_project in web.list_projects().projects}
    if workbench_project not in listed:
        raise CommandError(
            f"the deployment's ACL holds no Project {workbench_project!r}; {service_account}, the "
            f'operator account, reaches every Project it holds: {sorted(listed)}'
        )
    return rounds.Settings(
        gcp_project=project,
        service_account=service_account,
        web_origin=web_origin,
        workbench_project=workbench_project,
        deadline_seconds=deadline_minutes * 60,
        settle_seconds=settle_seconds,
        prepared_at=datetime.datetime.now(datetime.UTC).isoformat(),
        scenario=scenario_name,
    )


def _round_settings(directory: pathlib.Path, scenario_name: str, command: str) -> rounds.Settings:
    """The settings of the round at `directory`, which `command` works on only if it holds `scenario_name` runs.

    Raises:
        CommandError: If the round holds runs of another scenario, whose directories this command cannot read.
        rounds.RoundError: If the directory holds no round, or its record is not one.
    """
    settings = rounds.settings(directory)
    if settings.scenario != scenario_name:
        raise CommandError(
            f'{directory} is a round of {settings.scenario} runs, and `{command}` works on a round of '
            f'{scenario_name} runs; a round holds one kind'
        )
    return settings


def _prepare(args: argparse.Namespace) -> int:
    _require_timing(args.deadline_minutes, args.settle_seconds)
    _require_dev(args.project)
    directory = rounds.round_dir(args.round)
    if directory.exists():
        raise CommandError(f'{directory} exists; name a new round')
    settings = _settings(
        rounds.VARIANT_CLASSIFICATION,
        args.project,
        args.workbench_project,
        args.deadline_minutes,
        args.settle_seconds,
    )
    with clu_database.connect(args.project, settings.service_account) as conn:
        reading = reference.read(conn)
    # Staged and renamed into place, so a prepare that fails partway leaves no round, half-written or not.
    with rounds.staged(directory) as stage:
        prepared = scenario.prepare(stage, reading, args.workbench_project)
        rounds.create(stage, settings)
    print(
        f'{directory}: {len(prepared.runnable)} variant(s) to run; {reading.unsubmitted} registered, none submitted; '
        f'{len(prepared.incomplete)} submitted, none complete'
    )
    for variant_id, reason in prepared.incomplete:
        print(f'INCOMPLETE {variant_id}: {reason}')
    for variant_id, reason in prepared.unusable:
        print(f'UNUSABLE {variant_id}: {reason}', file=sys.stderr)
    return 1 if prepared.unusable else 0


class _CancelledError(Exception):
    """The operator stopped the round; a run raises it at its next wait."""


@dataclasses.dataclass(frozen=True)
class _Reached:
    """A round's deployment once the read-only checks have passed: what a run of the round is created through."""

    settings: rounds.Settings
    client: anthropic.Anthropic
    web: web_app.Workbench
    our_skills: frozenset[str]
    timing: runner.Timing

    def deps(self, log: Callable[[str], None], sleep: Callable[[float], None]) -> runner.Deps:
        return runner.Deps(
            workbench=self.web,
            sessions=sessions.AnthropicSessions(self.client),
            clone=_clone(self.settings.gcp_project, self.settings.service_account),
            now=lambda: datetime.datetime.now(datetime.UTC),
            sleep=sleep,
            log=log,
            our_skills=self.our_skills,
            transient=(*sessions.TRANSIENT_ANTHROPIC_ERRORS, *web_app.TRANSIENT_ERRORS),
            rejected=web_app.NOT_ACTED_ON,
        )


def _reach(settings: rounds.Settings, anthropic_profile: str) -> _Reached:
    """Check, reading only, that the round's deployment can be reached as it has to be before any run exists.

    A created run cannot be taken back, so the Anthropic workspace, the web app and the Project are each read
    once first.

    Raises:
        CommandError: If the profile reaches another workspace, or the round's timing is one the run half refuses.
    """
    client = anthropic.Anthropic(profile=anthropic_profile)
    _check_workspace(client, settings.gcp_project, anthropic_profile)
    web = web_app.Workbench(settings.web_origin, settings.service_account)
    web.list_analyses(settings.workbench_project)
    our_skills = provenance.declared_directories()
    try:
        timing = runner.Timing(deadline=settings.deadline, settle=settings.settle, poll_every=_POLL_EVERY)
    except ValueError as e:
        raise CommandError(f'the round was prepared with timing this harness refuses: {e}') from e
    return _Reached(settings=settings, client=client, web=web, our_skills=our_skills, timing=timing)


def _run(args: argparse.Namespace) -> int:
    if args.concurrency < 1:
        raise CommandError('--concurrency is at least 1')
    directory = rounds.round_dir(args.round)
    settings = _round_settings(directory, rounds.VARIANT_CLASSIFICATION, 'run')
    _require_dev(settings.gcp_project)
    selected = _requests(directory, settings, only=[*args.variant, *args.rerun])
    reached = _reach(settings, args.anthropic_profile)
    print_lock = threading.Lock()
    stop = threading.Event()

    def log_for(variant_id: str) -> Callable[[str], None]:
        def log(line: str) -> None:
            with print_lock:
                print(f'{datetime.datetime.now(datetime.UTC):%H:%M:%S} {variant_id}: {line}', file=sys.stderr)

        return log

    def sleep(seconds: float) -> None:
        if stop.wait(seconds):
            raise _CancelledError('the operator stopped the round')

    def one(variant_id: str, request: runner.RunRequest) -> runner.RunRecord:
        deps = reached.deps(log_for(variant_id), sleep)
        return runner.execute(request, directory / variant_id / rounds.RUN_DIR, timing=reached.timing, deps=deps)

    uncollected: list[str] = []
    with _round_lock(directory):
        for variant_id in sorted(set(args.rerun)):
            variant_dir = directory / variant_id
            moved = runner.supersede(
                variant_dir / rounds.RUN_DIR,
                datetime.datetime.now(datetime.UTC),
                derived=[variant_dir / name for name in _DERIVED],
            )
            log_for(variant_id)(f'moved the old run aside to {moved.name}; its session is left as it is')
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency)
        try:
            futures = {pool.submit(one, variant_id, request): variant_id for variant_id, request in selected}
            for future in concurrent.futures.as_completed(futures):
                variant_id = futures[future]
                try:
                    record = future.result()
                except Exception as e:  # noqa: BLE001 — one run's failure is reported, and the others go on
                    uncollected.append(variant_id)
                    log_for(variant_id)(f'FAILED {type(e).__name__}: {e}; recorded in its run.json, see `status`')
                    continue
                if record.collected_at is None:
                    uncollected.append(variant_id)
        except KeyboardInterrupt:
            stop.set()
            print(
                'stopping: no new run starts, and each run in flight stops being watched at its next wait. Their '
                'sessions are left running: nothing is interrupted.',
                file=sys.stderr,
            )
            pool.shutdown(wait=True, cancel_futures=True)
            print('stopped; `run` again picks up every run it created where its record leaves it', file=sys.stderr)
            return 130
        finally:
            pool.shutdown(wait=True)
    if uncollected:
        print(f'not collected: {", ".join(sorted(uncollected))}; `status` says why', file=sys.stderr)
        return 1
    return 0


def _case_analysis(args: argparse.Namespace) -> int:
    """Make one attempt at one instance, or resume it, and read it once its run is collected."""
    # Before anything is reached or written: a kickoff body or a mask file that cannot be read, a request the app
    # would refuse, or an id no submission can state.
    mask = None if args.clinvar_mask_file is None else clinvar_mask_file.read(args.clinvar_mask_file)
    stated = attempt.Attempt(
        project_id=args.workbench_project,
        family_id=args.family,
        instance=args.instance,
        kickoff_body=None if args.kickoff_body_file is None else _kickoff_body(args.kickoff_body_file),
        clinvar_mask=None if mask is None else mask.recorded,
        model_id=args.model,
        effort=args.effort,
    )
    stated.run_request(mask)
    directory = rounds.round_dir(args.round)
    attempt_dir = rounds.run_parent(directory, args.instance, 'instance id')
    run_record = attempt_dir / rounds.RUN_DIR / runner.RUN_RECORD

    def log(line: str) -> None:
        print(f'{datetime.datetime.now(datetime.UTC):%H:%M:%S} {args.instance}: {line}', file=sys.stderr)

    try:
        settings = _attempt_settings(directory, args)
        reached = _reach(settings, args.anthropic_profile)
        with _attempt_lock(attempt_dir):
            made = attempt.prepare(
                attempt_dir,
                stated,
                lambda: _family_external_id(reached.web, stated.project_id, stated.family_id),
                clinvar_mask=mask,
            )
            result = attempt.execute(
                made, attempt_dir, clinvar_mask=mask, timing=reached.timing, deps=reached.deps(log, time.sleep)
            )
    except KeyboardInterrupt:
        print(
            'stopped; the session is left running, and `case-analysis` again picks the attempt up where its record '
            'leaves it',
            file=sys.stderr,
        )
        return 130
    except (OSError, anthropic.APIError) as e:
        # What a call or a file fails with while an attempt is in flight: no answer from the app or the platform,
        # the create's lost answer among them, or a file the attempt's directory cannot take.
        raise CommandError(
            f'{type(e).__name__}: {e}; once a run is created, `case-analysis` again picks the attempt up where '
            f'{run_record} leaves it'
        ) from e
    if result is None:
        print(f'{args.instance}: not collected; {run_record} says why', file=sys.stderr)
        return 1
    if result.submitted:
        print(f'{args.instance}: submitted {result.entries} entries, in {attempt_dir / attempt.SUBMISSION}')
    else:
        print(f'{args.instance}: nothing submitted ({result.why_not}): {result.reason}')
    if result.note is not None:
        print(
            f'{args.instance}: the record is at fault beside what decided its submission, which is written all the '
            f'same: {result.note}',
            file=sys.stderr,
        )
    if result.rendering_error is not None:
        print(f'{args.instance}: the record is not rendered: {result.rendering_error}', file=sys.stderr)
    if not result.applied['reply_seen']:
        print(
            f'{args.instance}: the create reply was not seen, so the data scope and the ClinVar mask applied to the '
            'run are not confirmed',
            file=sys.stderr,
        )
    print(attempt_dir / attempt.RESULT)
    return 0


def _kickoff_body(path: pathlib.Path) -> str:
    """The kickoff body the file at `path` states: its text as it is, without the line ending that closes the file.

    A text file closes its last line with a line ending, LF or CRLF, which is the file's and not the body's: the
    app joins the body to the kickoff's first line as it is given, and nothing follows it. Line endings inside
    the text, and whatever else stands at its end, are sent as written.

    A byte-order mark at the start of the file is part of the text as decoded, and the app would store the body
    without it (`runner.BYTE_ORDER_MARK`). The file is refused rather than read without the mark, so the text an
    attempt records is the text its file holds.

    Raises:
        CommandError: If the file cannot be read, does not hold UTF-8, or starts with a byte-order mark.
    """
    try:
        # Bytes, since reading as text would turn every CRLF into LF.
        text = path.read_bytes().decode('utf-8')
    except OSError as e:
        raise CommandError(f'--kickoff-body-file {path} cannot be read: {e}') from e
    except UnicodeDecodeError as e:
        raise CommandError(f'--kickoff-body-file {path} does not hold UTF-8 text: {e}') from e
    if text.startswith(runner.BYTE_ORDER_MARK):
        raise CommandError(
            f'--kickoff-body-file {path} starts with a byte-order mark (U+FEFF), which the app would drop from the '
            'kickoff body it stores; save the file without one'
        )
    for line_ending in ('\r\n', '\n'):
        if text.endswith(line_ending):
            return text.removesuffix(line_ending)
    return text


def _family_external_id(web: web_app.Workbench, project_id: str, family_id: str) -> str:
    """The family's external id as the Project's family listing holds it now, which the composer sends for a pick.

    Read for a new attempt, before its directory is written, and returned as listed.

    Raises:
        CommandError: If the listing cannot be read, or does not hold the family exactly once.
    """
    try:
        listed = web.list_project_families(project_id).families
    except web_app.CALL_ERRORS as e:
        raise CommandError(
            f'the families of Project {project_id} could not be listed, so family {family_id} has no external id '
            f'to create its Analysis with; no attempt was recorded and no Analysis created: {type(e).__name__}: {e}'
        ) from e
    external_ids = [family.external_id for family in listed if family.family_id == family_id]
    if len(external_ids) != 1:
        raise CommandError(
            f'the family listing of Project {project_id} holds {len(external_ids)} families with the registry id '
            f'{family_id}, where the attempt needs exactly one; no attempt was recorded and no Analysis created'
        )
    return external_ids[0]


def _attempt_settings(directory: pathlib.Path, args: argparse.Namespace) -> rounds.Settings:
    """The settings of the round an attempt goes into: the round's own if it exists, else those a new one starts with.

    Several `case-analysis` commands may start one round at the same time. `rounds.staged` lets one of them start
    it, and each of the others goes into that round and is held to its settings, as a command that came later is.

    Raises:
        CommandError: If the round exists and was prepared for another deployment, Project or timing than the
            arguments name, or the arguments name a deployment that is not dev's or timing no round runs under.
    """
    if not directory.exists():
        with contextlib.suppress(rounds.RoundExistsError):
            return _started_round(directory, args)
    return _joined_round(directory, args)


def _joined_round(directory: pathlib.Path, args: argparse.Namespace) -> rounds.Settings:
    """The settings of the round at `directory`, which exists, once the arguments are seen to name no others.

    Raises:
        CommandError: If the directory holds no round, a round of another scenario, or a round prepared for
            another deployment, Project or timing than the arguments name, or one whose deployment is not dev's.
    """
    if not (directory / rounds.ROUND_RECORD).is_file():
        raise CommandError(f'{directory} exists and holds no round; name a new round')
    settings = _round_settings(directory, rounds.CASE_ANALYSIS, 'case-analysis')
    _require_dev(settings.gcp_project)
    stated = {
        '--project': (args.project, settings.gcp_project),
        '--workbench-project': (args.workbench_project, settings.workbench_project),
        '--deadline-minutes': (args.deadline_minutes, settings.deadline_seconds // 60),
        '--settle-seconds': (args.settle_seconds, settings.settle_seconds),
    }
    differing = [
        f'{flag} {given!r}, not {held!r}' for flag, (given, held) in stated.items() if given not in (None, held)
    ]
    if differing:
        raise CommandError(f'{directory} was prepared with other settings: {"; ".join(differing)}')
    return settings


def _started_round(directory: pathlib.Path, args: argparse.Namespace) -> rounds.Settings:
    """Start a round of attempts at `directory` with the settings the arguments name, and return them.

    Raises:
        CommandError: If the arguments name a deployment that is not dev's or timing no round runs under.
        rounds.RoundExistsError: If the directory exists by the time the round is put in place.
    """
    deadline_minutes = _DEADLINE_MINUTES if args.deadline_minutes is None else args.deadline_minutes
    settle_seconds = _SETTLE_SECONDS if args.settle_seconds is None else args.settle_seconds
    _require_timing(deadline_minutes, settle_seconds)
    _require_dev(args.project)
    settings = _settings(rounds.CASE_ANALYSIS, args.project, args.workbench_project, deadline_minutes, settle_seconds)
    with rounds.staged(directory) as stage:
        rounds.create(stage, settings)
    return settings


def _check_workspace(client: anthropic.Anthropic, project: str, profile: str) -> None:
    """Refuse a profile whose workspace is not the one the stack in `project` runs its sessions in.

    Raises:
        CommandError: If the workspace the API answers from is another.
    """
    expected = stack.value(project, 'themis:anthropicWorkspaceId')
    answered = client.beta.sessions.with_raw_response.list(limit=1).headers.get(_WORKSPACE_HEADER)
    if answered != expected:
        raise CommandError(
            f'the Anthropic profile {profile!r} reaches workspace {answered!r}; the stack in {project} runs '
            f'its sessions in {expected!r}'
        )


def _round_lock(directory: pathlib.Path) -> contextlib.AbstractContextManager[None]:
    """Hold the whole round for this process, so two passes of `run` cannot create the same run twice.

    `run` alone takes it, since one `run` works on every variant of its round. A `case-analysis` holds one attempt
    (`_attempt_lock`), and the two commands never work on one round: a round holds one kind of run, and each
    command refuses a round of the other kind before it writes anything.

    Raises:
        CommandError: On entering, if another process holds it.
    """
    return _held(directory / _LOCK, f'another `run` is working on {directory}')


def _attempt_lock(attempt_dir: pathlib.Path) -> contextlib.AbstractContextManager[None]:
    """Hold one attempt for this process, so two passes at the attempt cannot create its run twice.

    The rest of the round stays free, so attempts at its other instances are made at the same time. The lock
    file is beside the attempts and not in the attempt's directory, which exists only once `attempt.prepare`
    has recorded the attempt. It has the directory's name, so two instance ids that the file system holds as
    one directory, as ids that differ only in case can be, are held as one attempt.

    Raises:
        CommandError: On entering, if another process holds it.
    """
    locks = attempt_dir.parent / _ATTEMPT_LOCKS
    locks.mkdir(exist_ok=True)
    return _held(locks / attempt_dir.name, f'another `case-analysis` is working on {attempt_dir}')


@contextlib.contextmanager
def _held(lock_file: pathlib.Path, refusal: str) -> Iterator[None]:
    """Hold the lock on `lock_file`, which is made if it is not there, without waiting for a holder to let go.

    Raises:
        CommandError: With `refusal`, if another process holds the lock.
    """
    # Never removed: a lock held on a removed file excludes nobody, since a later process makes and locks a new one.
    with lock_file.open('w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise CommandError(refusal) from e
        yield


def _requests(
    directory: pathlib.Path, settings: rounds.Settings, *, only: Sequence[str]
) -> list[tuple[str, runner.RunRequest]]:
    """The requests of the variants named in `only`, or of every runnable variant where it names none.

    Raises:
        CommandError: If a named variant is not in the round or cannot run.
    """
    runnable: dict[str, runner.RunRequest] = {}
    for variant_dir in rounds.variant_dirs(directory):
        request = scenario.run_request(variant_dir, settings.workbench_project)
        if request is not None:
            runnable[variant_dir.name] = request
    unknown = sorted(set(only) - set(runnable))
    if unknown:
        raise CommandError(f'not a runnable variant of this round: {", ".join(unknown)}')
    selected = sorted(set(only)) if only else sorted(runnable)
    return [(variant_id, runnable[variant_id]) for variant_id in selected]


def _clone(project: str, service_account: str) -> Callable[[str, pathlib.Path], None]:
    def clone(analysis_id: str, destination: pathlib.Path) -> None:
        try:
            clone_analysis.clone_analysis(
                analysis_id,
                destination,
                project=project,
                service_url=None,
                origin=None,
                service_account=service_account,
                key_version=None,
            )
        except (
            clone_analysis.CloneError,
            session_token.TokenError,
            clu.GoogleCallError,
            operator_path.TargetError,
        ) as e:
            raise runner.CloneError(str(e)) from e

    return clone


def _render(args: argparse.Namespace) -> int:
    """Render every collected run; a variant that fails is recorded beside it, and the others go on."""
    directory = rounds.round_dir(args.round)
    _round_settings(directory, rounds.VARIANT_CLASSIFICATION, 'render')
    failed = 0
    for variant_dir in rounds.variant_dirs(directory):
        error_file = variant_dir / _RENDER_ERROR
        error_file.unlink(missing_ok=True)
        if (variant_dir / scenario.UNUSABLE).is_file():
            print(f'{variant_dir.name}: not rendered, its reference is unusable', file=sys.stderr)
            continue
        record = runner.load(variant_dir / rounds.RUN_DIR)
        if record is None or record.collected_at is None:
            # A rendering left from a run that was collected once must not pass for this one's.
            shutil.rmtree(variant_dir / scenario.RENDERED_DIR, ignore_errors=True)
            print(f'{variant_dir.name}: NOT RENDERED, its run was not collected; `status` says why', file=sys.stderr)
            failed += 1
            continue
        try:
            written = scenario.render_variant(variant_dir)
        except (
            widget_record.RecordError,
            widget_record.RepositoryError,
            rendering.RenderError,
            reference.UnusableReferenceError,
            rounds.RoundError,
            ValueError,
        ) as e:
            rounds.publish(error_file, f'{type(e).__name__}: {e}\n'.encode())
            print(f'{variant_dir.name}: RENDER FAILED, recorded in {_RENDER_ERROR}: {e}', file=sys.stderr)
            failed += 1
            continue
        for path in written:
            print(path)
    return 1 if failed else 0


def _status(args: argparse.Namespace) -> int:
    directory = rounds.round_dir(args.round)
    settings = _round_settings(directory, rounds.VARIANT_CLASSIFICATION, 'status')
    print(
        f'round {directory.name}: Project {settings.workbench_project}, deadline {settings.deadline}, '
        f'settle {settings.settle}'
    )
    on_version: dict[tuple[str, int], list[str]] = {}
    for variant_dir in rounds.variant_dirs(directory):
        line, version = _variant_status(variant_dir)
        print(f'{variant_dir.name}: {line}')
        if version is not None:
            on_version.setdefault(version, []).append(variant_dir.name)
    if len(on_version) > 1:
        newest = max(on_version, key=lambda version: version[1])
        stragglers = sorted(name for version, names in on_version.items() if version != newest for name in names)
        reruns = ' '.join(f'--rerun {name}' for name in stragglers)
        print(
            f'MIXED AGENT VERSIONS {sorted(on_version)}: not one round. Rerun the stragglers on another version '
            f'than {newest[0]} v{newest[1]}: `run {reruns}`'
        )
        return 1
    return 0


def _variant_status(variant_dir: pathlib.Path) -> tuple[str, tuple[str, int] | None]:
    if (variant_dir / scenario.UNUSABLE).is_file():
        return f'unusable reference: {(variant_dir / scenario.UNUSABLE).read_text("utf-8").strip()}', None
    record = runner.load(variant_dir / rounds.RUN_DIR)
    if record is None:
        return 'not run', None
    parts = ['creating' if record.created is None else f'analysis {record.created.analysis_id}']
    parts.append('ending pending' if record.ending is None else f'ended {record.ending.kind}')
    if record.interrupts:
        parts.append(f'interrupted by the round ({len(record.interrupts)} sent)')
    if record.failure is not None:
        parts.append(f'FAILED: {record.failure}')
    if record.collection_error is not None:
        parts.append(f'NOT COLLECTED: {record.collection_error}')
    elif record.collected_at is not None:
        parts.append('collected')
    version = None
    if record.provenance is not None:
        fields = rounds.Fields(record.provenance, f'{variant_dir.name}: provenance')
        version = (fields.text('agent_id'), fields.integer('agent_version'))
        parts.append(f'agent {version[0]} v{version[1]}')
    if (variant_dir / _RENDER_ERROR).is_file():
        parts.append(f'RENDER FAILED: {(variant_dir / _RENDER_ERROR).read_text("utf-8").strip()}')
    review = variant_dir / _REVIEW
    if review.is_file():
        first = next(iter(review.read_text('utf-8').splitlines()), '')
        parts.append(f'review: {first}')
    return '; '.join(parts), version


if __name__ == '__main__':
    sys.exit(main())
