"""`python -m tools.run_review.case_analysis`: a case analysis's record as a submission to an evaluation.

    uv run --group run_review python -m tools.run_review.case_analysis --repository <clone> \
        --instance <instance id>
    uv run --group run_review python -m tools.run_review.case_analysis --record candidates.binpb \
        --instance <instance id>

`--repository` names a run's collected clone by its top directory, and the record is read at its final revision.
`--record` names one record file, a widget asset as a run commits it. Either way the submission is printed as
JSON on standard output, and nothing is printed there where there is none. The command reaches no network and
looks up no run.

A round keeps a run's clone beside the run's record, `run.json`, which holds the inputs the run was created from.
Where the clone lies beside such a record, the run has to be one of a case analysis. A run of another scenario
keeps its record at another path, so its clone would read as that of a run that left none.

`submission.deciding` says which part of a record decides whether it is a submission. A record at fault beside
that part is a submission all the same, and a line on standard error that begins `note:` says what is at fault.

The exit code says what happened:

    0  a submission was printed
    2  nothing could be read: arguments that do not name one source and an instance, an empty path, an instance
       id that is empty, begins or ends with a space or is not printable text, a record file that cannot be
       opened, a directory that is not a repository's top, a clone that is damaged or has lost its origin, git
       that cannot be run, or a clone beside the record of a run of another scenario or beside a `run.json` that
       is no run's record
    3  the run left no record, so it submits nothing
    4  the record is at fault: no asset of the record's type, a file in another encoding than assets are written
       in, or a record whose deciding part breaks its rules
    5  this tooling is behind the record, whose deciding part holds what a newer schema declares
"""

from __future__ import annotations

import argparse
import pathlib
import sys
from collections.abc import Sequence

from tools.run_review import rounds, widget_record
from tools.run_review.case_analysis import candidates_record, submission
from tools.run_review.run import runner

EXIT_UNREADABLE = 2
EXIT_NOT_SUBMITTED = 3
EXIT_RECORD_AT_FAULT = 4
EXIT_TOOLING_BEHIND = 5


class CommandError(Exception):
    """The command cannot proceed; the message says why."""


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        result = _result(args)
    except (CommandError, submission.InstanceIdError, widget_record.RepositoryError, rounds.RoundError) as e:
        return _refused(EXIT_UNREADABLE, e)
    except (widget_record.RecordError, submission.InvalidRecordError) as e:
        return _refused(EXIT_RECORD_AT_FAULT, e)
    except submission.UnmappedError as e:
        return _refused(EXIT_TOOLING_BEHIND, e)
    if isinstance(result, submission.NotSubmitted):
        print(f'nothing submitted: {result.reason}', file=sys.stderr)
        return EXIT_NOT_SUBMITTED
    sys.stdout.write(submission.serialised(result.document))
    if result.note is not None:
        print(f'note: the record is at fault beside what decided its submission: {result.note}', file=sys.stderr)
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='python -m tools.run_review.case_analysis',
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        '--repository', type=_path, help="the top directory of a run's collected clone; its final revision is read"
    )
    source.add_argument('--record', type=_path, help=f"one record file, a run's {candidates_record.PATH}")
    parser.add_argument('--instance', required=True, help="the evaluation's id for the case instance the run worked on")
    return parser


def _path(text: str) -> pathlib.Path:
    """The path an argument names.

    Raises:
        argparse.ArgumentTypeError: If the argument is empty, which would name the working directory.
    """
    if not text:
        raise argparse.ArgumentTypeError('the path is empty, as an unset shell variable leaves it')
    return pathlib.Path(text)


def _result(args: argparse.Namespace) -> submission.Submitted | submission.NotSubmitted:
    """What the clone or the file named in `args` submits.

    Raises:
        CommandError: If the record file cannot be read, or the clone lies beside the record of a run of another
            scenario that this harness has.
        rounds.OtherScenarioError: If the clone lies beside the record of a run of a scenario this harness does
            not have.
        rounds.RoundError: If the clone lies beside a `run.json` that is no run's record.
        submission.InstanceIdError: If the instance id is not one a submission can state.
        widget_record.RepositoryError: If the clone cannot be read as a run's.
        widget_record.RecordError: If the file, or what the clone holds at the record's path, is no asset of the
            record's type.
        submission.InvalidRecordError: If the record is not one that the working document draws.
        submission.UnmappedError: If the record holds what the submission has no form for.
    """
    submission.require_instance(args.instance)
    if args.repository is not None:
        _require_case_analysis(args.repository)
        return submission.of_run(args.repository, args.instance)
    try:
        data = args.record.read_bytes()
    except OSError as e:
        raise CommandError(f'{args.record} cannot be read: {e}') from e
    return submission.of_file(data, str(args.record), args.instance)


def _require_case_analysis(repository: pathlib.Path) -> None:
    """Pass a clone that lies beside no run's record, or beside the record of a case analysis run.

    Raises:
        CommandError: If the record is of a run of another scenario that this harness has.
        rounds.OtherScenarioError: If the record is of a run of a scenario this harness does not have.
        rounds.RoundError: If the `run.json` beside the clone is no run's record.
    """
    run_dir = repository.resolve().parent
    record = runner.load(run_dir)
    if record is not None and set(record.inputs) != {rounds.CASE_ANALYSIS}:
        raise CommandError(
            f'{run_dir / runner.RUN_RECORD} is the record of a run of {", ".join(sorted(record.inputs))}, so '
            f'the clone beside it holds no record of a {rounds.CASE_ANALYSIS} run to convert'
        )


def _refused(code: int, error: Exception) -> int:
    print(f'error: {error}', file=sys.stderr)
    return code


if __name__ == '__main__':
    sys.exit(main())
