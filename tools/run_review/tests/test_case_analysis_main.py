"""The converter on a clone or a record file: what it prints, and the exit code of each way it prints none.

The exit codes are written here as the numbers the command's own description gives, since a caller reads those.
"""

from __future__ import annotations

import dataclasses
import json
import pathlib

import pytest

from themis.widgets import asset
from themis.widgets.models import candidate_diagnoses_pb2
from tools.run_review import rounds
from tools.run_review.case_analysis import __main__ as cli
from tools.run_review.case_analysis import candidates_record, submission
from tools.run_review.run import runner
from tools.run_review.tests import candidate_records, clones

Record = candidate_diagnoses_pb2.CandidateDiagnoses
Diagnosis = Record.CandidateDiagnosis
Variant = Record.Variant

_INSTANCE = 'instance-a'
_UNREADABLE, _NOT_SUBMITTED, _RECORD_AT_FAULT, _TOOLING_BEHIND = 2, 3, 4, 5


def _candidates() -> Record:
    """One entry of a pair in trans, with all that a record states beside its ranking."""
    variants = [
        Variant(
            chrom='chr7',
            pos=2000300,
            ref='C',
            alt='T',
            zygosity=Variant.ZYGOSITY_HETEROZYGOUS,
            origin=Variant.ORIGIN_MATERNAL,
        ),
        Variant(
            chrom='chr7',
            pos=2004500,
            ref='T',
            alt='<DEL>',
            end=2009800,
            zygosity=Variant.ZYGOSITY_HETEROZYGOUS,
            origin=Variant.ORIGIN_PATERNAL,
        ),
    ]
    diagnosis = Diagnosis(
        variants=variants,
        phase=Diagnosis.PHASE_TRANS,
        disease='Störung der Atmungskette',
        inheritance=Diagnosis.INHERITANCE_AUTOSOMAL_RECESSIVE,
    )
    return candidate_records.judged(Record(ranked=[Record.Entry(diagnoses=[diagnosis])]))


def _unphased() -> bytes:
    unphased = _candidates()
    unphased.ranked[0].diagnoses[0].ClearField('phase')
    return clones.asset(unphased)


def _newer_field() -> bytes:
    newer = _candidates()
    newer.ranked[0].MergeFromString(clones.UNKNOWN_FIELD)
    return asset.encode(newer)


def _newer_enum_number() -> bytes:
    newer = _candidates()
    newer.ranked[0].diagnoses[0].variants[0].zygosity = 99  # pyright: ignore[reportAttributeAccessIssue]
    return clones.asset(newer)


def _file(tmp_path: pathlib.Path, data: bytes) -> str:
    path = tmp_path / 'candidates.binpb'
    path.write_bytes(data)
    return str(path)


def _clone(tmp_path: pathlib.Path, data: bytes | None) -> str:
    """A clone whose final revision holds `data` as its record, or no record for None."""
    clone = clones.init(tmp_path / 'clone')
    clones.commit(clone, 'working_document.md', b'# draft\n')
    if data is not None:
        clones.commit(clone, candidates_record.PATH, data)
    return str(clone)


@pytest.mark.parametrize('source', ['--record', '--repository'])
@pytest.mark.parametrize('record', [_candidates(), candidate_records.empty()], ids=['entries', 'an empty list'])
def test_the_command_prints_the_submission_alone_and_exits_with_0(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], source: str, record: Record
) -> None:
    """The document as JSON in ASCII, its keys in the order they are stated, and nothing on standard error."""
    data = asset.encode(record)
    named = _file(tmp_path, data) if source == '--record' else _clone(tmp_path, data)
    assert cli.main([source, named, '--instance', _INSTANCE]) == 0
    captured = capsys.readouterr()
    assert captured.out == json.dumps(submission.document(record, _INSTANCE), indent=1) + '\n'
    assert captured.out.isascii()
    assert captured.err == ''


@pytest.mark.parametrize('source', ['--record', '--repository'])
def test_a_record_at_fault_beside_its_ranking_is_printed_as_without_the_fault_under_a_note_and_exits_with_0(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], source: str
) -> None:
    """The rule of `submission.deciding`, as the command shows it."""
    faulty = _candidates()
    faulty.ranked[0].citations.add(doc_id='no-document')
    data = clones.asset(faulty)
    named = _file(tmp_path, data) if source == '--record' else _clone(tmp_path, data)
    assert cli.main([source, named, '--instance', _INSTANCE]) == 0
    captured = capsys.readouterr()
    assert captured.out == json.dumps(submission.document(_candidates(), _INSTANCE), indent=1) + '\n'
    assert captured.err.startswith('note: ')
    assert 'ranked[0].citations[1].doc_id' in captured.err


def test_a_run_that_left_no_record_prints_no_document_and_has_an_exit_code_of_its_own(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(['--repository', _clone(tmp_path, None), '--instance', _INSTANCE]) == _NOT_SUBMITTED
    captured = capsys.readouterr()
    assert captured.out == ''
    assert captured.err.startswith('nothing submitted: the final revision of main')


def _run_directory(tmp_path: pathlib.Path, inputs: rounds.Json, data: bytes | None) -> str:
    """A run's directory as a round keeps one: the record of a run created from `inputs`, and its clone beside it.

    Returns:
        The clone, whose final revision holds `data` as its record, or no record for None.
    """
    run_dir = tmp_path / rounds.RUN_DIR
    run = runner.RunRecord(inputs=inputs, collected_at='2026-10-05T10:30:00+00:00')
    rounds.write_json(run_dir / runner.RUN_RECORD, dataclasses.asdict(run))
    clone = clones.init(run_dir / runner.REPOSITORY)
    clones.commit(clone, 'working_document.md', b'# draft\n')
    if data is not None:
        clones.commit(clone, candidates_record.PATH, data)
    return str(clone)


@pytest.mark.parametrize(
    'scenario',
    ['scenario_of_another_harness', 'variant_classification'],
    ids=['a scenario the harness does not have', 'another scenario of the harness'],
)
def test_the_clone_of_a_run_of_another_scenario_is_unreadable_and_is_not_a_run_that_left_no_record(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], scenario: str
) -> None:
    """Such a run keeps its record at another path, so its clone holds none at this scenario's."""
    clone = _run_directory(tmp_path, {scenario: {}}, None)
    assert cli.main(['--repository', clone, '--instance', _INSTANCE]) == _UNREADABLE
    captured = capsys.readouterr()
    assert captured.out == ''
    assert captured.err.startswith('error: ')
    assert scenario in captured.err
    assert 'nothing submitted' not in captured.err


def test_the_clone_of_a_case_analysis_run_is_converted_where_it_lies_beside_the_run_s_record(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clone = _run_directory(tmp_path, {'case_analysis': {'family_id': 'f-7'}}, asset.encode(_candidates()))
    assert cli.main(['--repository', clone, '--instance', _INSTANCE]) == 0
    assert json.loads(capsys.readouterr().out)['instance'] == _INSTANCE


def test_a_run_that_pushed_no_commit_has_the_same_exit_code(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clone = clones.init(tmp_path / 'clone')
    assert cli.main(['--repository', str(clone), '--instance', _INSTANCE]) == _NOT_SUBMITTED
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'pushed no commit' in captured.err


@pytest.mark.parametrize('source', ['--record', '--repository'])
@pytest.mark.parametrize(
    ('data', 'code', 'error'),
    [
        (b'\xff\xff\xff', _RECORD_AT_FAULT, 'holds no widget asset'),
        (_candidates().SerializeToString(), _RECORD_AT_FAULT, 'holds no widget asset'),
        (clones.checklist_asset(), _RECORD_AT_FAULT, 'holds themis.widgets.models.Checklist'),
        (_unphased(), _RECORD_AT_FAULT, 'two or more variants state a phase'),
        (asset.encode(_candidates()) + clones.UNKNOWN_FIELD, _RECORD_AT_FAULT, 'an encoding other than'),
        (_newer_field(), _TOOLING_BEHIND, 'Entry field number(s) [1000]'),
        (_newer_enum_number(), _TOOLING_BEHIND, 'zygosity enum number(s) [99]'),
    ],
    ids=[
        'not an asset',
        'a bare record',
        'another widget',
        'a record that breaks its rules',
        'a record in another encoding',
        "a newer schema's field",
        "a newer schema's enum number",
    ],
)
def test_the_exit_code_says_whether_the_record_or_the_tooling_is_at_fault_and_no_document_is_printed(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], source: str, data: bytes, code: int, error: str
) -> None:
    named = _file(tmp_path, data) if source == '--record' else _clone(tmp_path, data)
    assert cli.main([source, named, '--instance', _INSTANCE]) == code
    captured = capsys.readouterr()
    assert captured.out == ''
    assert captured.err.startswith('error: ')
    assert error in captured.err


def test_a_record_file_that_is_not_there_is_unreadable(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    absent = str(tmp_path / 'absent.binpb')
    assert cli.main(['--record', absent, '--instance', _INSTANCE]) == _UNREADABLE
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'cannot be read' in captured.err


def test_a_directory_inside_a_clone_is_unreadable_and_is_not_read_as_the_clone_around_it(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Neither the record of the clone around it is printed, nor is it a run that submits nothing."""
    inside = pathlib.Path(_clone(tmp_path, asset.encode(_candidates()))) / 'run' / 'repository'
    inside.mkdir(parents=True)
    assert cli.main(['--repository', str(inside), '--instance', _INSTANCE]) == _UNREADABLE
    captured = capsys.readouterr()
    assert captured.out == ''
    assert captured.err.startswith('error: ')
    assert 'nothing submitted' not in captured.err


def test_a_clone_that_cannot_be_read_because_git_cannot_be_run_is_unreadable(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = _clone(tmp_path, asset.encode(_candidates()))
    monkeypatch.setenv('PATH', str(tmp_path / 'nowhere'))
    assert cli.main(['--repository', clone, '--instance', _INSTANCE]) == _UNREADABLE
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'git cannot be run' in captured.err


@pytest.mark.parametrize('source', ['--record', '--repository'])
@pytest.mark.parametrize(
    'instance',
    ['', ' instance-a', 'instance\na', b'instance-\xff'.decode('utf-8', 'surrogateescape'), 'instance-a' + chr(0x200B)],
    ids=['empty', 'a leading space', 'a line feed', 'an undecodable argument byte', 'a trailing zero-width space'],
)
def test_an_instance_id_that_names_no_instance_is_refused_as_unreadable(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], source: str, instance: str
) -> None:
    data = asset.encode(_candidates())
    named = _file(tmp_path, data) if source == '--record' else _clone(tmp_path, data)
    assert cli.main([source, named, '--instance', instance]) == _UNREADABLE
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'the instance id' in captured.err


@pytest.mark.parametrize(
    'argv',
    [
        ['--instance', _INSTANCE],
        ['--record', 'a.binpb'],
        ['--record', 'a.binpb', '--repository', 'a', '--instance', _INSTANCE],
        ['--repository', '', '--instance', _INSTANCE],
        ['--record', '', '--instance', _INSTANCE],
        ['--repo', 'a', '--instance', _INSTANCE],
        ['--repository', 'a', '--inst', _INSTANCE],
    ],
    ids=[
        'neither a record nor a clone',
        'no instance',
        'both a record and a clone',
        'an empty path for the clone',
        'an empty path for the record',
        'an option cut short',
        'the instance option cut short',
    ],
)
def test_arguments_that_do_not_name_one_source_and_an_instance_are_refused(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as refused:
        cli.main(argv)
    assert refused.value.code == _UNREADABLE
    assert capsys.readouterr().out == ''
