"""A run's record read from its clone: a run that left none, and a clone that cannot say, are told apart."""

from __future__ import annotations

import pathlib

import pytest

from themis.widgets import asset
from themis.widgets.models import candidate_diagnoses_pb2, checklist_pb2
from tools.run_review import widget_record
from tools.run_review.tests import clones

Checklist = checklist_pb2.Checklist
_Candidates = candidate_diagnoses_pb2.CandidateDiagnoses
_PATH = 'assets/checklist.binpb'
_MAIN = pathlib.PurePosixPath(widget_record.FINAL_REVISION)


@pytest.fixture
def clone(tmp_path: pathlib.Path) -> pathlib.Path:
    """A repository standing in for a run's clone, its `main` under `origin/` as the clone tool leaves it."""
    return clones.init(tmp_path / 'clone')


def test_a_clone_with_its_origin_and_no_main_is_a_run_that_pushed_no_commit(clone: pathlib.Path) -> None:
    assert widget_record.final(clone, _PATH, Checklist) == widget_record.NotHeld(commit=None)


def test_a_final_revision_whose_tree_has_no_such_path_is_a_run_that_left_no_record(clone: pathlib.Path) -> None:
    clones.commit(clone, 'working_document.md', b'# draft\n')
    assert widget_record.final(clone, _PATH, Checklist) == widget_record.NotHeld(commit=clones.head(clone))


def test_the_record_of_the_final_revision_is_held_with_nothing_said_against_it(clone: pathlib.Path) -> None:
    clones.commit(clone, _PATH, clones.asset(Checklist()))
    clones.commit(clone, _PATH, clones.checklist_asset())
    held = widget_record.final(clone, _PATH, Checklist)
    assert held == widget_record.Held(
        commit=clones.head(clone), record=asset.decode(clones.checklist_asset()), fault=None
    )


def test_a_directory_that_is_no_repository_is_not_a_run_that_left_nothing(tmp_path: pathlib.Path) -> None:
    with pytest.raises(widget_record.RepositoryError, match='not a git repository'):
        widget_record.final(tmp_path, _PATH, Checklist)


def test_a_directory_inside_a_clone_is_not_read_as_the_clone_around_it(clone: pathlib.Path) -> None:
    """A round's directories lie inside this checkout, so an empty one must not answer with the checkout's main."""
    clones.commit(clone, _PATH, clones.checklist_asset())
    inside = clone / 'run' / 'repository'
    inside.mkdir(parents=True)
    with pytest.raises(widget_record.RepositoryError, match='not a git repository'):
        widget_record.final(inside, _PATH, Checklist)


def test_a_repository_named_in_the_environment_is_not_read_for_the_one_named(
    clone: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clones.commit(clone, 'working_document.md', b'# draft\n')
    final_revision = clones.head(clone)
    other = clones.init(tmp_path / 'other')
    clones.commit(other, _PATH, clones.checklist_asset())
    plain = tmp_path / 'plain'
    plain.mkdir()
    monkeypatch.setenv('GIT_DIR', str(other / '.git'))
    monkeypatch.setenv('GIT_OBJECT_DIRECTORY', str(other / '.git' / 'objects'))
    assert widget_record.final(clone, _PATH, Checklist) == widget_record.NotHeld(commit=final_revision)
    with pytest.raises(widget_record.RepositoryError, match='not a git repository'):
        widget_record.final(plain, _PATH, Checklist)


def test_a_repository_without_an_origin_or_a_main_under_it_is_not_a_run_that_pushed_nothing(
    clone: pathlib.Path,
) -> None:
    clones.commit(clone, _PATH, clones.checklist_asset())
    # Removing the origin deletes the branches under it, the final revision among them.
    clones.git(clone, 'remote', 'remove', 'origin')
    with pytest.raises(widget_record.RepositoryError, match='no origin'):
        widget_record.final(clone, _PATH, Checklist)


def test_an_origin_in_the_user_s_own_configuration_is_not_the_clone_s(
    clone: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clones.git(clone, 'remote', 'remove', 'origin')
    home = tmp_path / 'home'
    home.mkdir()
    (home / '.gitconfig').write_text('[remote "origin"]\n\turl = http://127.0.0.1:1/global\n', 'utf-8')
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.delenv('XDG_CONFIG_HOME', raising=False)
    with pytest.raises(widget_record.RepositoryError, match='no origin'):
        widget_record.final(clone, _PATH, Checklist)


def test_a_main_that_cannot_be_read_is_not_a_run_that_pushed_no_commit(clone: pathlib.Path) -> None:
    clones.commit(clone, _PATH, clones.checklist_asset())
    (clone / '.git' / _MAIN).write_text('no object id\n', 'utf-8')
    with pytest.raises(widget_record.RepositoryError, match='show-ref --exists'):
        widget_record.final(clone, _PATH, Checklist)


@pytest.mark.parametrize('name', ['main/side', 'mainline', 'mäin'], ids=['beneath', 'longer', 'not ASCII'])
def test_only_main_itself_is_the_final_revision(clone: pathlib.Path, name: str) -> None:
    """A branch whose name begins like main's, or lies beneath it, is another branch."""
    clones.commit(clone, _PATH, clones.checklist_asset())
    clones.git(clone, 'update-ref', '-d', widget_record.FINAL_REVISION)
    clones.git(clone, 'update-ref', str(_MAIN.parent / name), 'HEAD')
    assert widget_record.final(clone, _PATH, Checklist) == widget_record.NotHeld(commit=None)


def test_a_main_that_names_a_tag_of_a_commit_is_read_at_that_commit(clone: pathlib.Path) -> None:
    clones.commit(clone, _PATH, clones.checklist_asset())
    clones.git(clone, 'tag', '-a', '-m', 'a tag', 'tagged', 'HEAD')
    clones.git(clone, 'update-ref', widget_record.FINAL_REVISION, clones.git(clone, 'rev-parse', 'tagged').strip())
    held = widget_record.final(clone, _PATH, Checklist)
    assert isinstance(held, widget_record.Held)
    assert held.commit == clones.head(clone)


def test_a_main_that_names_no_commit_is_not_a_final_revision(clone: pathlib.Path) -> None:
    clones.commit(clone, _PATH, clones.checklist_asset())
    clones.git(
        clone, 'update-ref', widget_record.FINAL_REVISION, clones.git(clone, 'rev-parse', f'HEAD:{_PATH}').strip()
    )
    with pytest.raises(widget_record.RepositoryError, match='rev-parse --verify'):
        widget_record.final(clone, _PATH, Checklist)


@pytest.mark.parametrize(
    'lost',
    ['HEAD', 'HEAD^{tree}', 'HEAD:assets', f'HEAD:{_PATH}'],
    ids=['the commit', 'its tree', 'the directory of the record', 'the record'],
)
def test_a_clone_that_lost_an_object_is_not_a_run_that_left_no_record(clone: pathlib.Path, lost: str) -> None:
    clones.commit(clone, _PATH, clones.checklist_asset())
    clones.lose_object(clone, lost)
    with pytest.raises(widget_record.RepositoryError, match='exited with code'):
        widget_record.final(clone, _PATH, Checklist)


def test_git_that_cannot_be_run_is_not_a_run_that_left_no_record(
    clone: pathlib.Path, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('PATH', str(tmp_path / 'nowhere'))
    with pytest.raises(widget_record.RepositoryError, match='git cannot be run'):
        widget_record.final(clone, _PATH, Checklist)


def test_a_directory_at_the_record_s_path_is_not_the_record(clone: pathlib.Path) -> None:
    clones.commit(clone, f'{_PATH}/inside.binpb', clones.checklist_asset())
    with pytest.raises(widget_record.RecordError, match='is a tree of mode 040000, not a regular file'):
        widget_record.final(clone, _PATH, Checklist)


@pytest.mark.parametrize(('mode', 'target'), [('120000', 'HEAD:target.binpb'), ('160000', 'HEAD')])
def test_a_link_at_the_record_s_path_is_not_read_as_what_it_points_to(
    clone: pathlib.Path, mode: str, target: str
) -> None:
    """A symbolic link's file holds the path it points to, and a submodule's entry names a commit elsewhere."""
    clones.commit(clone, 'target.binpb', clones.checklist_asset())
    object_id = clones.git(clone, 'rev-parse', target).strip()
    clones.git(clone, 'update-index', '--add', '--cacheinfo', f'{mode},{object_id},{_PATH}')
    clones.git(clone, 'commit', '-q', '-m', 'a link')
    clones.git(clone, 'update-ref', widget_record.FINAL_REVISION, 'HEAD')
    with pytest.raises(widget_record.RecordError, match=f'of mode {mode}, not a regular file'):
        widget_record.final(clone, _PATH, Checklist)


def test_a_record_that_breaks_its_rules_is_read_with_the_rule_said_against_it() -> None:
    record, fault = widget_record.decode(clones.asset(Checklist()), Checklist, 'the file')
    assert record == Checklist()
    assert fault is not None
    assert 'items: must contain at least 1 item' in fault


def test_a_record_in_another_encoding_than_assets_are_written_in_is_read_with_that_said_against_it() -> None:
    record, fault = widget_record.decode(clones.checklist_asset() + clones.UNKNOWN_FIELD, Checklist, 'the file')
    assert record == asset.decode(clones.checklist_asset())
    assert fault is not None
    assert 'an encoding other than' in fault


def test_what_is_said_against_a_file_whose_payload_breaks_a_rule_is_what_is_said_against_the_payload_s_rules() -> None:
    record, fault = widget_record.decode(clones.asset(Checklist()), Checklist, 'the file')
    assert fault is not None
    assert widget_record.rules_fault(record) == fault


def test_what_is_said_against_a_file_in_another_encoding_is_not_what_is_said_against_its_payload_s_rules() -> None:
    """Whether its payload keeps its rules or breaks one, so a reader can tell a fault of the file from one of them."""
    kept, of_a_file = widget_record.decode(clones.checklist_asset() + clones.UNKNOWN_FIELD, Checklist, 'the file')
    broken, of_another = widget_record.decode(clones.asset(Checklist()) + clones.UNKNOWN_FIELD, Checklist, 'the file')
    assert widget_record.rules_fault(kept) is None
    assert of_a_file is not None
    assert of_another not in (None, widget_record.rules_fault(broken))


def test_a_rule_left_out_is_not_said_against_a_record_and_every_other_rule_that_it_breaks_is() -> None:
    """An empty list that calls a strong candidate in too long a summary: the rule of the empty list is left out."""
    record = _Candidates(outcome=_Candidates.OUTCOME_STRONG_CANDIDATE, summary='s' * 401)
    every_rule = widget_record.rules_fault(record)
    apart = widget_record.rules_fault(record, apart_from={'candidate_diagnoses.empty_list_outcome'})
    assert every_rule is not None
    assert apart is not None
    assert ('<message>: ' in every_rule, 'summary: ' in every_rule) == (True, True)
    assert ('<message>: ' in apart, 'summary: ' in apart) == (False, True)


def test_a_record_that_breaks_no_rule_but_one_left_out_keeps_its_rules() -> None:
    record = _Candidates(outcome=_Candidates.OUTCOME_STRONG_CANDIDATE)
    assert widget_record.rules_fault(record) is not None
    assert widget_record.rules_fault(record, apart_from={'candidate_diagnoses.empty_list_outcome'}) is None


@pytest.mark.parametrize(
    ('data', 'error'),
    [
        (b'', 'holds no widget asset'),
        (b'\xff\xff\xff', 'holds no widget asset'),
        (clones.checklist_asset(), r'holds themis\.widgets\.models\.Checklist'),
    ],
    ids=['an empty file', 'bytes that are no asset', 'another widget'],
)
def test_a_file_that_is_not_the_record_is_refused_whatever_reads_it(data: bytes, error: str) -> None:
    with pytest.raises(widget_record.RecordError, match=error):
        widget_record.decode(data, candidate_diagnoses_pb2.CandidateDiagnoses, 'the file')
