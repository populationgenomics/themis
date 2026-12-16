"""The commands against a round on disk: what they refuse before reaching anything, and what they report."""

from __future__ import annotations

import dataclasses
import fcntl
import hashlib
import io
import pathlib
import shutil
import signal
from collections.abc import Callable, Iterator, Sequence

import pytest
import requests
import requests.adapters
import yaml

from buf.validate import validate_pb2
from themis.rpc import sample_metadata_pb2
from themis.widgets import asset
from themis.workbench.models import workbench_pb2
from themis.workbench.rpc import workbench_pb2 as workbench_rpc_pb2
from tools import clu, web_app
from tools.run_review import __main__ as cli
from tools.run_review import rounds
from tools.run_review.case_analysis import attempt, candidates_record
from tools.run_review.run import provenance, runner
from tools.run_review.tests import candidate_records, clones, curation_rows, mask_files, scripted
from tools.run_review.variant_classification import reference, render, scenario

ROUND = '2026-10-05-0930'
SETTINGS = rounds.Settings(
    gcp_project='cpg-themis-dev',
    service_account='themis-clu@cpg-themis-dev.iam.gserviceaccount.com',
    web_origin='https://app.example.org',
    workbench_project='prj_1',
    deadline_seconds=7200,
    prepared_at='2026-10-05T09:30:00+00:00',
    scenario=rounds.VARIANT_CLASSIFICATION,
)


@pytest.fixture(autouse=True)
def rounds_root(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    monkeypatch.setattr(rounds, 'ROUNDS_DIR', tmp_path / 'rounds')
    return tmp_path / 'rounds'


@pytest.fixture(autouse=True)
def restored_signal_handlers() -> Iterator[None]:
    """`main` maps SIGTERM and SIGHUP to Ctrl-C's handler; the test process keeps its own."""
    saved = {signum: signal.getsignal(signum) for signum in (signal.SIGTERM, signal.SIGHUP)}
    yield
    for signum, handler in saved.items():
        signal.signal(signum, handler)


def _round(rounds_root: pathlib.Path, settings: rounds.Settings = SETTINGS) -> pathlib.Path:
    directory = rounds_root / ROUND
    directory.mkdir(parents=True)
    rounds.create(directory, settings)
    return directory


def _variant(directory: pathlib.Path, variant_id: str, record: runner.RunRecord | None) -> pathlib.Path:
    variant_dir = directory / variant_id
    stored = dataclasses.replace(
        curation_rows.stored(curation_rows.submission('A', 20, curation_rows.full_rows())),
        registration=dataclasses.replace(curation_rows.REGISTRATION, variant_id=variant_id),
    )
    rounds.write_json(variant_dir / scenario.REFERENCE, reference.to_json(stored))
    rounds.write_json(variant_dir / scenario.KICKOFF, {'inputs': {}})
    if record is not None:
        rounds.write_json(variant_dir / rounds.RUN_DIR / runner.RUN_RECORD, dataclasses.asdict(record))
    return variant_dir


def _record(**changes: object) -> runner.RunRecord:
    created = runner.Created(analysis_id='an_1', created_at='2026-10-05T09:31:00+00:00', deadline_at='x')
    record = runner.RunRecord(inputs={}, created=created)
    return dataclasses.replace(record, **changes)


def _build(
    image_commit: str,
    *,
    since: str = '2026-10-05T09:31:00+00:00',
    library_version: str = '1.8.0',
    skills: Sequence[tuple[str, str]] = (('svcv4', 'digest-a'),),
) -> provenance.Build:
    return provenance.Build(
        since=since,
        image_commit=image_commit,
        library_version=library_version,
        skills=tuple(provenance.Skill(name, digest) for name, digest in skills),
    )


def _collected(
    model_id: str, effort: str = 'high', *, builds: Sequence[provenance.Build] = (_build('commit-a'),)
) -> runner.RunRecord:
    asking = provenance.Settings(conversation='coordinator', provider='anthropic', model_id=model_id, effort=effort)
    return _record(
        collected_at='2026-10-05T10:30:00+00:00',
        provenance=provenance.Provenance(conversations=(asking,), builds=tuple(builds)),
    )


def test_status_names_a_runs_failure_and_why_it_was_not_collected(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = _round(rounds_root)
    _variant(directory, 'v1', _record(failure='RunError: the BFF answered nothing'))
    _variant(directory, 'v2', _record(collection_error='git clone failed'))

    assert cli.main(['status', '--round', ROUND]) == 0

    out = capsys.readouterr().out
    assert 'v1: analysis an_1; ending pending; FAILED: RunError: the BFF answered nothing' in out
    assert 'v2: analysis an_1; ending pending; NOT COLLECTED: git clone failed' in out


def test_status_reports_a_round_whose_runs_asked_for_different_models(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = _round(rounds_root)
    _variant(directory, 'v1', _collected('model-a'))
    _variant(directory, 'v2', _collected('model-b'))
    _variant(directory, 'v3', _collected('model-b'))

    assert cli.main(['status', '--round', ROUND]) == 1

    assert 'MIXED MODELS OR EFFORT LEVELS: not one round. model-a at high: v1; model-b at high: v2, v3' in (
        capsys.readouterr().out
    )


def test_status_reports_a_round_whose_runs_asked_for_different_effort_levels(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = _round(rounds_root)
    _variant(directory, 'v1', _collected('model-a', 'high'))
    _variant(directory, 'v2', _collected('model-a', 'max'))

    assert cli.main(['status', '--round', ROUND]) == 1

    assert 'model-a at high: v1; model-a at max: v2' in capsys.readouterr().out


@pytest.mark.parametrize(
    ('other', 'groups'),
    [
        (
            _build('commit-b'),
            'image commit-a: v1; image commit-b: v2',
        ),
        (
            _build('commit-a', skills=[('literature', 'digest-l'), ('svcv4', 'digest-b')]),
            'image commit-a, skill literature absent, skill svcv4 digest-a: v1; '
            'image commit-a, skill literature digest-l, skill svcv4 digest-b: v2',
        ),
        (
            _build('commit-a', library_version='1.9.0'),
            'image commit-a, library 1.8.0: v1; image commit-a, library 1.9.0: v2',
        ),
    ],
    ids=['another image commit', 'another digest of a skill, and a skill the other image lacks', 'another library'],
)
def test_status_reports_a_round_whose_runs_were_made_by_different_builds(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], other: provenance.Build, groups: str
) -> None:
    directory = _round(rounds_root)
    _variant(directory, 'v1', _collected('model-a', builds=[_build('commit-a', skills=[('svcv4', 'digest-a')])]))
    _variant(directory, 'v2', _collected('model-a', builds=[other]))

    assert cli.main(['status', '--round', ROUND]) == 1

    out = capsys.readouterr().out
    assert f'MIXED BUILDS: not one round. {groups}.' in out
    assert 'MIXED MODELS' not in out


def test_status_reports_a_run_that_a_deploy_landed_in(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = _round(rounds_root)
    builds = [_build('commit-a'), _build('commit-b', since='2026-10-05T09:50:00+00:00')]
    _variant(directory, 'v1', _collected('model-a', builds=builds))

    assert cli.main(['status', '--round', ROUND]) == 1

    out = capsys.readouterr().out
    assert 'v1: analysis an_1; ending pending; collected; model-a at high; image commit-a then image commit-b' in out
    assert 'BUILD CHANGED DURING A RUN: v1.' in out


def test_status_passes_a_round_whose_runs_all_asked_for_one_model_at_one_level_on_one_build(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One build opened the two sessions at different times, and no agent loop opened the session of the third run."""
    directory = _round(rounds_root)
    _variant(directory, 'v1', _collected('model-a', builds=[_build('commit-a', since='2026-10-05T09:31:00+00:00')]))
    _variant(directory, 'v2', _collected('model-a', builds=[_build('commit-a', since='2026-10-05T09:42:00+00:00')]))
    _variant(
        directory,
        'v3',
        _record(collected_at='2026-10-05T10:30:00+00:00', provenance=provenance.Provenance((), ())),
    )

    assert cli.main(['status', '--round', ROUND]) == 0

    out = capsys.readouterr().out
    assert 'MIXED' not in out
    assert 'BUILD CHANGED' not in out


def test_status_compares_the_build_of_a_run_that_failed_before_it_had_a_conversation(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The agent loop of another build opened the session of the second run and did not accept its kickoff."""
    directory = _round(rounds_root)
    _variant(directory, 'v1', _collected('model-a', builds=[_build('commit-a')]))
    _variant(
        directory,
        'v2',
        _record(collected_at='2026-10-05T10:30:00+00:00', provenance=provenance.Provenance((), (_build('commit-b'),))),
    )

    assert cli.main(['status', '--round', ROUND]) == 1

    out = capsys.readouterr().out
    assert 'MIXED BUILDS: not one round. image commit-a: v1; image commit-b: v2.' in out
    assert 'v2: analysis an_1; ending pending; collected; image commit-b' in out


def test_status_refuses_a_run_that_was_collected_before_a_run_s_builds_were_recorded(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = _round(rounds_root)
    variant_dir = _variant(directory, 'v1', None)
    asking = {'conversation': 'coordinator', 'provider': 'anthropic', 'model_id': 'model-a', 'effort': 'high'}
    record = {
        **dataclasses.asdict(_record(collected_at='2026-10-05T10:30:00+00:00')),
        'provenance': {'conversations': [asking]},
    }
    rounds.write_json(variant_dir / rounds.RUN_DIR / runner.RUN_RECORD, record)

    assert cli.main(['status', '--round', ROUND]) == 1

    assert 'run.json: `provenance` has no `builds`' in capsys.readouterr().err


def test_status_says_how_a_run_ended_and_what_the_harness_found_at_its_collection(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = _round(rounds_root)
    ending = runner.Ending(
        kind='failed',
        reason='model_error',
        detail='529 overloaded',
        observed_at='2026-10-05T10:00:00+00:00',
        workspace_not_saved='the push was refused',
    )
    _variant(directory, 'v1', _record(ending=ending))

    assert cli.main(['status', '--round', ROUND]) == 0

    assert 'v1: analysis an_1; ended failed (model_error); LAST PUSH FAILED: the push was refused' in (
        capsys.readouterr().out
    )


def test_status_lists_no_directory_that_the_loop_keeps_beside_the_variants(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = _round(rounds_root)
    _variant(directory, 'v1', _record())
    (directory / '.locks').mkdir()

    assert cli.main(['status', '--round', ROUND]) == 0

    out = capsys.readouterr().out
    assert 'v1: analysis an_1' in out
    assert '.locks' not in out


def test_prepare_refuses_a_deadline_under_a_minute(capsys: pytest.CaptureFixture[str]) -> None:
    arguments = ['prepare', '--round', ROUND, '--workbench-project', 'p', '--project', 'cpg-themis-dev']
    assert cli.main([*arguments, '--deadline-minutes', '0']) == 1
    assert '--deadline-minutes is at least 1' in capsys.readouterr().err


def test_prepare_refuses_a_project_whose_stack_is_not_dev(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ['prepare', '--round', ROUND, '--workbench-project', 'p', '--project', 'cpg-themis-prod']
    assert cli.main(argv) == 1
    assert 'the loop runs against dev only' in capsys.readouterr().err
    assert not rounds_root.exists()


def test_prepare_refuses_a_round_that_exists(rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    (rounds_root / ROUND).mkdir(parents=True)
    assert cli.main(['prepare', '--round', ROUND, '--workbench-project', 'p', '--project', 'cpg-themis-dev']) == 1
    assert 'exists; name a new round' in capsys.readouterr().err


def _stage_and_fail(directory: pathlib.Path) -> None:
    with rounds.staged(directory) as stage:
        (stage / 'v1').mkdir()
        raise RuntimeError('the read failed partway')


def test_a_round_staged_by_a_prepare_that_fails_leaves_nothing(rounds_root: pathlib.Path) -> None:
    with pytest.raises(RuntimeError):
        _stage_and_fail(rounds_root / ROUND)
    assert list(rounds_root.iterdir()) == []


def test_a_round_staged_whole_is_renamed_into_place(rounds_root: pathlib.Path) -> None:
    directory = rounds_root / ROUND
    with rounds.staged(directory) as stage:
        rounds.create(stage, SETTINGS)
    assert rounds.settings(directory) == SETTINGS
    assert [path.name for path in rounds_root.iterdir()] == [ROUND]


def _stage_while_a_round_is_started(
    rounds_root: pathlib.Path, staged: rounds.Settings, started: rounds.Settings
) -> None:
    with rounds.staged(rounds_root / ROUND) as stage:
        rounds.create(stage, staged)
        _round(rounds_root, started)


def test_a_round_that_appears_while_another_is_staged_is_left_as_it_is_and_the_staged_one_is_refused(
    rounds_root: pathlib.Path,
) -> None:
    staged = dataclasses.replace(SETTINGS, prepared_at='2026-10-05T09:30:00+00:00')
    started = dataclasses.replace(SETTINGS, prepared_at='2026-10-05T09:29:00+00:00')
    with pytest.raises(rounds.RoundExistsError, match='appeared while'):
        _stage_while_a_round_is_started(rounds_root, staged, started)
    assert rounds.settings(rounds_root / ROUND).prepared_at == '2026-10-05T09:29:00+00:00'
    assert [path.name for path in rounds_root.iterdir()] == [ROUND]


def _stage_and_remove_the_staged_directory(directory: pathlib.Path) -> None:
    with rounds.staged(directory) as stage:
        rounds.create(stage, SETTINGS)
        shutil.rmtree(stage)


def test_a_staged_round_whose_rename_fails_where_no_round_appeared_is_not_reported_as_one_that_exists(
    rounds_root: pathlib.Path,
) -> None:
    """The rename fails for a staged directory that is gone, and the error states the error number of that failure."""
    with pytest.raises(rounds.RoundError, match=r'could not be renamed onto it: \[Errno 2\]') as refused:
        _stage_and_remove_the_staged_directory(rounds_root / ROUND)
    assert not isinstance(refused.value, rounds.RoundExistsError)
    assert not (rounds_root / ROUND).exists()


def test_render_records_a_variant_that_fails_and_renders_the_rest(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = _round(rounds_root)
    rendered = _variant(directory, 'v1', _collected('model-a'))
    broken = _variant(directory, 'v2', _collected('model-a'))
    for variant_dir in (rendered, broken):
        clones.init(variant_dir / rounds.RUN_DIR / runner.REPOSITORY)
    rounds.write_json(broken / scenario.REFERENCE, {'registration': {}, 'submissions': []})
    uncollected = _variant(directory, 'v3', _record())
    (uncollected / scenario.RENDERED_DIR).mkdir()
    (uncollected / scenario.RENDERED_DIR / scenario.RENDERED_RECORD).write_text('from a superseded run\n', 'utf-8')
    stale = rendered / scenario.RENDERED_DIR / 'curator-Z.yaml'
    stale.parent.mkdir()
    stale.write_text('from an earlier rendering\n', 'utf-8')

    assert cli.main(['render', '--round', ROUND]) == 1

    assert not (uncollected / scenario.RENDERED_DIR).exists()
    assert not stale.exists()

    for name in (scenario.RENDERED_RECORD, scenario.RENDERED_REGISTRATION, scenario.rendered_submission('A')):
        assert isinstance(yaml.safe_load((rendered / scenario.RENDERED_DIR / name).read_text('utf-8')), dict)
    assert 'has no `variant_id`' in (broken / 'render-error.txt').read_text('utf-8')
    err = capsys.readouterr().err
    assert 'v2: RENDER FAILED' in err
    assert 'v3: NOT RENDERED, its run was not collected' in err


def test_render_records_a_record_that_is_none_and_a_clone_that_cannot_be_read_and_renders_the_rest(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = _round(rounds_root)
    no_record = _variant(directory, 'v1', _collected('model-a'))
    garbage = _variant(directory, 'v2', _collected('model-a'))
    no_clone = _variant(directory, 'v3', _collected('model-a'))
    for variant_dir in (no_record, garbage):
        clones.init(variant_dir / rounds.RUN_DIR / runner.REPOSITORY)
    clones.commit(garbage / rounds.RUN_DIR / runner.REPOSITORY, render.RECORD_PATH, b'\xff\xff\xff')
    (no_clone / rounds.RUN_DIR / runner.REPOSITORY).mkdir(parents=True)

    assert cli.main(['render', '--round', ROUND]) == 1

    assert (no_record / scenario.RENDERED_DIR / scenario.RENDERED_RECORD).is_file()
    assert (garbage / 'render-error.txt').read_text('utf-8').startswith('RecordError: ')
    assert (no_clone / 'render-error.txt').read_text('utf-8').startswith('RepositoryError: ')
    err = capsys.readouterr().err
    assert 'v2: RENDER FAILED' in err
    assert 'v3: RENDER FAILED' in err


def _case_analysis(**changes: str) -> list[str]:
    """The arguments of one attempt in the round's own settings, with `changes` laid over them."""
    arguments = {
        'round': ROUND,
        'project': SETTINGS.gcp_project,
        'workbench-project': SETTINGS.workbench_project,
        'family': 'f-7',
        'instance': 'instance-a',
    } | changes
    return ['case-analysis', *(part for name, value in arguments.items() for part in (f'--{name}', value))]


@pytest.fixture
def nothing_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    """A deployment the command has to stop short of: reading a new round's settings from it, or reaching it, fails."""

    def reached(*_: object, **__: object) -> None:
        pytest.fail('the command went on to the deployment')

    monkeypatch.setattr(cli, '_settings', reached)
    monkeypatch.setattr(cli, '_reach', reached)


@pytest.mark.usefixtures('nothing_reached')
@pytest.mark.parametrize(
    ('changes', 'error'),
    [
        ({'family': 'a family'}, 'CreateAnalysis would refuse the attempt'),
        ({'model': ' '}, 'CreateAnalysis would refuse the attempt'),
        ({'model': 'm' * 256}, 'CreateAnalysis would refuse the attempt'),
        ({'instance': 'instance-a '}, 'the instance id'),
        ({'instance': 'a/b'}, 'cannot name a directory'),
        ({'instance': rounds.ROUND_RECORD}, 'cannot name a directory'),
        ({'instance': '.run.lock'}, 'cannot name a directory'),
        ({'instance': 'x' * 256}, 'cannot name a directory'),
        ({'round': 'a-round'}, 'must start YYYY-MM-DD-HHMM'),
        ({'project': 'no-such-project'}, 'the loop runs against dev only'),
    ],
    ids=[
        'a family id that is not path-safe',
        'a blank model id',
        'a model id longer than the contract takes',
        'an instance id with a space',
        'a path',
        "the name of the round's record",
        "the name of the round's lock",
        'a name too long for a file',
        'a round name',
        'not dev',
    ],
)
def test_case_analysis_refuses_inputs_it_cannot_make_an_attempt_from_before_reaching_anything(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], changes: dict[str, str], error: str
) -> None:
    assert cli.main(_case_analysis(**changes)) == 1
    assert error in capsys.readouterr().err
    assert not rounds_root.exists()


CASE_ANALYSIS_SETTINGS = dataclasses.replace(SETTINGS, scenario=rounds.CASE_ANALYSIS)
# The most characters the contract lets a kickoff body have.
_BODY_BOUND = (
    workbench_pb2.CaseAnalysisInputs.DESCRIPTOR.fields_by_name['kickoff_body']
    .GetOptions()
    # grpcio-tools types the extension as a bare FieldDescriptor, not the handle Extensions[] expects.
    .Extensions[validate_pb2.field]  # pyright: ignore[reportArgumentType]
    .string.max_len
)


@dataclasses.dataclass
class _ReachedByScript:
    """What `_reach` hands a command, with a scripted session and app behind it and no deployment."""

    harness: scripted.Harness
    timing: runner.Timing = scripted.TIMING
    # The operator client the command reads through, for a test of the client itself; None for the scripted app.
    client: web_app.Workbench | None = None

    @property
    def web(self) -> scripted.App | web_app.Workbench:
        return self.harness.app if self.client is None else self.client

    def deps(self, log: Callable[[str], None], sleep: Callable[[float], None]) -> runner.Deps:
        return self.harness.deps()


def _listing(*families: tuple[str, str]) -> sample_metadata_pb2.ListProjectFamiliesResponse:
    """A Project's family listing: each family as its registry id and its external id, in the order given."""
    return sample_metadata_pb2.ListProjectFamiliesResponse(
        families=[
            sample_metadata_pb2.ListedFamily(family_id=family_id, external_id=external_id)
            for family_id, external_id in families
        ]
    )


@pytest.fixture
def reached(monkeypatch: pytest.MonkeyPatch) -> scripted.Harness:
    """A run that ends after ten minutes and leaves an empty list, reached in place of the deployment.

    The Project lists family `f-7` as `fam-19`, after another family.
    """
    h = scripted.harness(scripted.KICKOFF, scripted.WORKING, (10, scripted.ANSWERED))
    h.app.applied = workbench_pb2.CreateAnalysisResponse(data_scope=workbench_pb2.DataScope(family_ids=['f-7']))
    h.app.applied.clinvar_mask_size.SetInParent()
    h.app.families = _listing(('f-8', 'fam-20'), ('f-7', 'fam-19'))
    empty = asset.encode(candidate_records.empty())
    h.repository = clones.left_by_a_run(candidates_record.PATH, empty)
    monkeypatch.setattr(cli, '_reach', lambda *_: _ReachedByScript(h))
    return h


@pytest.mark.parametrize(
    ('flag', 'value'),
    [
        ('project', 'another-project'),
        ('workbench-project', 'prj_2'),
        ('deadline-minutes', '5'),
    ],
)
def test_case_analysis_refuses_a_round_prepared_with_other_settings_than_it_is_given(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], reached: scripted.Harness, flag: str, value: str
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    assert cli.main(_case_analysis(**{flag: value})) == 1
    assert f'was prepared with other settings: --{flag}' in capsys.readouterr().err
    assert [path.name for path in directory.iterdir()] == [rounds.ROUND_RECORD]
    assert reached.app.created == 0


def test_case_analysis_refuses_a_round_whose_deployment_is_not_dev_s(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], reached: scripted.Harness
) -> None:
    _round(rounds_root, dataclasses.replace(CASE_ANALYSIS_SETTINGS, gcp_project='no-such-project'))
    assert cli.main(_case_analysis(project='no-such-project')) == 1
    assert 'the loop runs against dev only' in capsys.readouterr().err
    assert reached.app.created == 0


def test_case_analysis_makes_the_attempt_and_names_its_result(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], reached: scripted.Harness
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    assert cli.main(_case_analysis()) == 0
    result = directory / 'instance-a' / attempt.RESULT
    assert rounds.Fields(rounds.read_json(result), 'result').flag('submitted')
    assert str(result) in capsys.readouterr().out
    assert reached.app.created == 1


def test_case_analysis_says_on_standard_error_what_is_at_fault_in_a_submitted_record_beside_what_decided_it(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], reached: scripted.Harness
) -> None:
    faulty = candidate_records.empty()
    faulty.set_aside.add(candidate='GENE6')
    reached.repository = clones.left_by_a_run(candidates_record.PATH, clones.asset(faulty))
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    assert cli.main(_case_analysis()) == 0
    captured = capsys.readouterr()
    assert f'instance-a: submitted 0 entries, in {directory / "instance-a" / attempt.SUBMISSION}' in captured.out
    assert 'instance-a: the record is at fault beside what decided its submission' in captured.err
    assert 'set_aside[0].reason' in captured.err


def test_case_analysis_says_on_standard_error_why_a_submitted_record_is_not_rendered(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], reached: scripted.Harness
) -> None:
    newer = candidate_records.empty()
    newer.set_aside.add(candidate='GENE6', reason='Common in the population.').MergeFromString(clones.UNKNOWN_FIELD)
    reached.repository = clones.left_by_a_run(candidates_record.PATH, asset.encode(newer))
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    assert cli.main(_case_analysis()) == 0
    captured = capsys.readouterr()
    assert f'instance-a: submitted 0 entries, in {directory / "instance-a" / attempt.SUBMISSION}' in captured.out
    assert 'instance-a: the record is not rendered' in captured.err
    assert 'SetAside field number(s) [1000]' in captured.err


def _body_file(tmp_path: pathlib.Path, data: bytes) -> str:
    path = tmp_path / 'kickoff-body.txt'
    path.write_bytes(data)
    return str(path)


def _recorded(directory: pathlib.Path) -> rounds.Json:
    """What the attempt at `instance-a` in the round at `directory` records of itself."""
    recorded = rounds.read_json(directory / 'instance-a' / attempt.ATTEMPT)
    assert recorded is not None
    return recorded


def _recorded_body(directory: pathlib.Path) -> object:
    return _recorded(directory)['kickoff_body']


def _sent(reached: scripted.Harness) -> workbench_pb2.CaseAnalysisInputs:
    """The case analysis inputs of the Analysis the app created last."""
    assert reached.app.created
    return reached.app.analyses[-1].inputs.case_analysis


def test_case_analysis_without_a_kickoff_body_file_sends_no_body_and_records_that_it_stated_none(
    rounds_root: pathlib.Path, reached: scripted.Harness
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    assert cli.main(_case_analysis(family='f-7')) == 0
    assert not _sent(reached).HasField('kickoff_body')
    assert _recorded_body(directory) is None


@pytest.mark.parametrize(
    'external_id',
    ['fam-19', 'Fam 19/β', ' fam 19\t'],
    ids=['a plain name', 'a name that is no path', 'a name with whitespace around it'],
)
def test_case_analysis_creates_the_analysis_with_the_external_id_the_listing_holds_for_the_family_and_records_it(
    rounds_root: pathlib.Path, reached: scripted.Harness, external_id: str
) -> None:
    """The family is found by its registry id among the others, one of which is called by that id.

    The name is sent and recorded as listed: the contract asks that it is not blank, and of nothing around it.
    """
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    reached.app.families = _listing(('f-8', 'f-7'), ('f-7', external_id), ('f-9', 'fam-21'))
    assert cli.main(_case_analysis(family='f-7')) == 0
    assert reached.app.analyses[-1].inputs == workbench_pb2.AnalysisInputs(
        case_analysis=workbench_pb2.CaseAnalysisInputs(family_id='f-7', family_external_id=external_id)
    )
    assert _recorded(directory)['family_external_id'] == external_id


@pytest.mark.parametrize(
    'listing',
    [
        _listing(),
        _listing(('f-8', 'fam-20')),
        _listing(('f-8', 'f-7')),
        _listing(('f-7', 'fam-19'), ('f-7', 'fam-20')),
    ],
    ids=['no family', 'other families', 'another family called by the id', 'the family twice'],
)
def test_case_analysis_creates_nothing_for_a_family_the_listing_does_not_hold_once(
    rounds_root: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    reached: scripted.Harness,
    listing: sample_metadata_pb2.ListProjectFamiliesResponse,
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    reached.app.families = listing
    assert cli.main(_case_analysis(family='f-7')) == 1
    err = capsys.readouterr().err
    assert f'the family listing of Project {SETTINGS.workbench_project} holds' in err
    assert 'the registry id f-7' in err
    assert not (directory / 'instance-a').exists()
    assert reached.app.created == 0


@pytest.mark.parametrize(
    'failure',
    [
        web_app.UnavailableError('ListProjectFamilies', 'unavailable', 'the registry gave no usable answer'),
        web_app.RejectedError('ListProjectFamilies', 'not_found', 'no such Project'),
        web_app.RpcError('ListProjectFamilies', 'failed_precondition', 'a family has no external id'),
        web_app.AccessRefusedError('IAP answered ListProjectFamilies with a sign-in redirect'),
        requests.ConnectionError('the connection was reset'),
        requests.Timeout('no answer within 60 s'),
    ],
    ids=['unavailable', 'not found', 'a fault in the registry', 'access refused', 'no connection', 'no answer'],
)
def test_case_analysis_creates_nothing_when_the_family_listing_cannot_be_read(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], reached: scripted.Harness, failure: Exception
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    reached.app.families_unlisted = failure
    assert cli.main(_case_analysis(family='f-7')) == 1
    err = capsys.readouterr().err
    assert f'the families of Project {SETTINGS.workbench_project} could not be listed, so family f-7' in err
    assert str(failure) in err
    assert not (directory / 'instance-a').exists()
    assert reached.app.created == 0


class _Signed:
    """Credentials that hold a token already, so the operator client signs nothing through IAM."""

    valid = True
    token = 'a-bearer'  # noqa: S105 — fixture token


def _cut_short() -> requests.Response:
    raise requests.exceptions.ChunkedEncodingError('the connection broke off inside the body')


def _undecodable() -> requests.Response:
    raise requests.exceptions.ContentDecodingError('the body is not the gzip its headers state')


def _no_message() -> requests.Response:
    """A 200 of the reply's content type whose body stops inside a family."""
    response = requests.Response()
    response.status_code = 200
    response.headers['Content-Type'] = 'application/proto'
    response.raw = io.BytesIO(_listing(('f-7', 'fam-19')).SerializeToString()[:-3])
    return response


@pytest.mark.parametrize(
    'answer',
    [_cut_short, _undecodable, _no_message],
    ids=['a body cut short', 'a body that cannot be decoded', 'a body that is no message'],
)
def test_case_analysis_creates_nothing_when_the_answer_to_the_family_listing_is_not_whole(
    rounds_root: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    reached: scripted.Harness,
    answer: Callable[[], requests.Response],
) -> None:
    """The listing is read through the operator client itself, whose transport gives `answer`."""
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    monkeypatch.setattr(clu, 'iap_jwt_credentials', lambda *_: _Signed())
    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', lambda *_, **__: answer())
    client = web_app.Workbench(SETTINGS.web_origin, SETTINGS.service_account)
    monkeypatch.setattr(cli, '_reach', lambda *_: _ReachedByScript(reached, client=client))
    assert cli.main(_case_analysis(family='f-7')) == 1
    err = capsys.readouterr().err
    assert f'the families of Project {SETTINGS.workbench_project} could not be listed, so family f-7' in err
    assert not (directory / 'instance-a').exists()
    assert reached.app.created == 0


def _renamed(app: scripted.App) -> None:
    app.families = _listing(('f-7', 'fam-21'))


def _gone(app: scripted.App) -> None:
    app.families = _listing(('f-8', 'fam-20'))


def _unreadable(app: scripted.App) -> None:
    app.families_unlisted = web_app.UnavailableError('ListProjectFamilies', 'unavailable', 'no usable answer')


LISTING_BY_THEN = pytest.mark.parametrize(
    'by_then', [_renamed, _gone, _unreadable], ids=['the family renamed', 'the family gone', 'no listing to read']
)


@LISTING_BY_THEN
def test_case_analysis_resumes_a_created_run_with_the_external_id_it_recorded_whatever_the_listing_holds_by_then(
    rounds_root: pathlib.Path, reached: scripted.Harness, by_then: Callable[[scripted.App], None]
) -> None:
    """The run half refuses a request whose inputs are not its record's, so a second read would stop the resume."""
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    reached.clone_fails = True
    assert cli.main(_case_analysis()) == 1
    reached.clone_fails = False
    by_then(reached.app)
    assert cli.main(_case_analysis()) == 0
    assert (directory / 'instance-a' / attempt.RESULT).is_file()
    assert reached.app.created == 1
    assert _recorded(directory)['family_external_id'] == 'fam-19'


@LISTING_BY_THEN
def test_case_analysis_creates_the_run_of_a_resumed_attempt_with_the_external_id_it_recorded(
    rounds_root: pathlib.Path, reached: scripted.Harness, by_then: Callable[[scripted.App], None]
) -> None:
    """The first pass records the attempt and its create is refused, so the second pass is the one that creates."""
    _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    reached.app.create_refused = True
    with pytest.raises(scripted.RefusedError):
        cli.main(_case_analysis())
    reached.app.create_refused = False
    by_then(reached.app)
    assert cli.main(_case_analysis()) == 0
    assert _sent(reached).family_external_id == 'fam-19'


def test_case_analysis_resumes_an_attempt_recorded_without_an_external_id_without_one(
    rounds_root: pathlib.Path, reached: scripted.Harness
) -> None:
    """The request states no external id on the pass that creates the run and on the pass that resumes it."""
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    without = {'project_id': SETTINGS.workbench_project, 'family_id': 'f-7', 'instance': 'instance-a'}
    rounds.write_json(directory / 'instance-a' / attempt.ATTEMPT, {**without, 'kickoff_body': None})
    reached.clone_fails = True
    assert cli.main(_case_analysis()) == 1
    reached.clone_fails = False
    assert cli.main(_case_analysis()) == 0
    family_alone = workbench_pb2.AnalysisInputs(case_analysis=workbench_pb2.CaseAnalysisInputs(family_id='f-7'))
    assert reached.app.analyses[-1].inputs.SerializeToString() == family_alone.SerializeToString()
    assert reached.app.created == 1
    assert 'family_external_id' not in _recorded(directory)


@pytest.mark.parametrize(
    ('held', 'sent'),
    [
        (b'Rank three entries.', 'Rank three entries.'),
        (b'Rank three entries.\n', 'Rank three entries.'),
        (b'Rank three entries.\r\n', 'Rank three entries.'),
        (b'Rank three entries.\n\n', 'Rank three entries.\n'),
        (b' One.\r\n\r\nTwo. \t\n', ' One.\r\n\r\nTwo. \t'),
        ('Zuerst die größte Datei lesen.\n'.encode(), 'Zuerst die größte Datei lesen.'),
        (b'x' * _BODY_BOUND + b'\n', 'x' * _BODY_BOUND),
    ],
    ids=[
        'no closing line ending',
        'a closing line feed',
        'a closing CRLF',
        'a closing blank line',
        'line endings inside and spaces at either end',
        'text beyond ASCII',
        'the longest body the contract takes',
    ],
)
def test_case_analysis_sends_the_text_of_the_kickoff_body_file_without_its_closing_line_ending_and_records_it(
    tmp_path: pathlib.Path, rounds_root: pathlib.Path, reached: scripted.Harness, held: bytes, sent: str
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    assert cli.main(_case_analysis(**{'kickoff-body-file': _body_file(tmp_path, held)})) == 0
    assert reached.app.analyses[-1].inputs == workbench_pb2.AnalysisInputs(
        case_analysis=workbench_pb2.CaseAnalysisInputs(family_id='f-7', kickoff_body=sent, family_external_id='fam-19')
    )
    assert _recorded_body(directory) == sent


@pytest.mark.parametrize(
    ('held', 'error'),
    [
        (None, 'kickoff-body.txt cannot be read'),
        (b'Rank three \xff entries.\n', 'kickoff-body.txt does not hold UTF-8 text'),
        (b'', 'kickoff_body must contain a non-whitespace character'),
        (b' \t\r\n\n', 'kickoff_body must contain a non-whitespace character'),
        (b'x' * (_BODY_BOUND + 1), f'kickoff_body: must be at most {_BODY_BOUND} characters'),
    ],
    ids=['no such file', 'not UTF-8', 'empty', 'blank', 'longer than the contract takes'],
)
def test_case_analysis_refuses_a_kickoff_body_file_it_cannot_send_before_a_round_is_started_or_a_run_created(
    tmp_path: pathlib.Path,
    rounds_root: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    reached: scripted.Harness,
    held: bytes | None,
    error: str,
) -> None:
    named = str(tmp_path / 'kickoff-body.txt') if held is None else _body_file(tmp_path, held)
    assert cli.main(_case_analysis(**{'kickoff-body-file': named})) == 1
    assert error in capsys.readouterr().err
    assert not rounds_root.exists()
    assert reached.app.created == 0


@pytest.mark.parametrize(
    'held', [b'\xef\xbb\xbfRank three entries.\n', b'\xef\xbb\xbf'], ids=['before the text', 'and nothing else']
)
def test_case_analysis_refuses_a_kickoff_body_file_that_starts_with_a_byte_order_mark_before_an_attempt_is_recorded(
    tmp_path: pathlib.Path,
    rounds_root: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    reached: scripted.Harness,
    held: bytes,
) -> None:
    """The round exists, so a command that went on would reach the scripted app and not the deployment."""
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    assert cli.main(_case_analysis(**{'kickoff-body-file': _body_file(tmp_path, held)})) == 1
    assert 'kickoff-body.txt starts with a byte-order mark' in capsys.readouterr().err
    assert [path.name for path in directory.iterdir()] == [rounds.ROUND_RECORD]
    assert reached.app.created == 0


def _case_analysis_stating(tmp_path: pathlib.Path, body: str | None) -> list[str]:
    """The arguments of one attempt whose kickoff body file holds `body`, or which name no such file for None."""
    if body is None:
        return _case_analysis()
    return _case_analysis(**{'kickoff-body-file': _body_file(tmp_path, body.encode())})


@pytest.mark.parametrize(
    ('recorded', 'given'),
    [('Rank three entries.', 'Rank four entries.'), ('Rank three entries.', None), (None, 'Rank three entries.')],
    ids=['another text', 'no body where one is recorded', 'a body where none is recorded'],
)
def test_case_analysis_refuses_to_resume_an_attempt_with_another_kickoff_body_than_it_recorded(
    tmp_path: pathlib.Path,
    rounds_root: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    reached: scripted.Harness,
    recorded: str | None,
    given: str | None,
) -> None:
    """The first pass leaves the attempt uncollected, so the second has a run to go on with."""
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    reached.clone_fails = True
    assert cli.main(_case_analysis_stating(tmp_path, recorded)) == 1
    reached.clone_fails = False
    capsys.readouterr()
    assert cli.main(_case_analysis_stating(tmp_path, given)) == 1
    assert 'holds an attempt made from other inputs than these, which differ in kickoff_body' in capsys.readouterr().err
    assert _recorded_body(directory) == recorded
    assert not (directory / 'instance-a' / attempt.RESULT).exists()
    assert reached.app.created == 1


def test_case_analysis_resumes_an_attempt_given_the_kickoff_body_it_recorded(
    tmp_path: pathlib.Path, rounds_root: pathlib.Path, reached: scripted.Harness
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    reached.clone_fails = True
    assert cli.main(_case_analysis_stating(tmp_path, 'Rank three entries.')) == 1
    reached.clone_fails = False
    assert cli.main(_case_analysis_stating(tmp_path, 'Rank three entries.')) == 0
    assert (directory / 'instance-a' / attempt.RESULT).is_file()
    assert reached.app.created == 1


def _mask_recorded(directory: pathlib.Path) -> object:
    """What the attempt at `instance-a` in the round at `directory` records of its ClinVar mask file."""
    return _recorded(directory)['clinvar_mask']


def _said_or_written(
    capsys: pytest.CaptureFixture[str], rounds_root: pathlib.Path, reached: scripted.Harness
) -> list[str]:
    """Everything a command printed, logged, or wrote under the rounds' directory."""
    printed = capsys.readouterr()
    return [printed.out, printed.err, *reached.logged, *mask_files.texts_under(rounds_root)]


def test_case_analysis_without_a_clinvar_mask_file_states_no_mask_and_records_that_it_was_given_none(
    rounds_root: pathlib.Path, reached: scripted.Harness
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    assert cli.main(_case_analysis()) == 0
    assert [sent.HasField('clinvar_mask') for sent in reached.app.requests] == [False]
    assert _mask_recorded(directory) is None


def test_case_analysis_sends_the_entries_of_the_clinvar_mask_file_and_keeps_its_digest_and_sizes_and_no_entry(
    tmp_path: pathlib.Path,
    rounds_root: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    reached: scripted.Harness,
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    reached.app.applied.clinvar_mask_size.CopyFrom(mask_files.size_reply())
    path = mask_files.write(tmp_path)
    assert cli.main(_case_analysis(**{'clinvar-mask-file': str(path)})) == 0
    assert [sent.clinvar_mask for sent in reached.app.requests] == [mask_files.request_mask()]
    assert _mask_recorded(directory) == {
        'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
        'small_variant_entries': 2,
        'structural_variant_entries': 1,
    }
    result = rounds.Fields(rounds.read_json(directory / 'instance-a' / attempt.RESULT), 'result')
    assert result.mapping('applied')['clinvar_mask_size'] == {
        'small_variant_entries': 2,
        'structural_variant_entries': 1,
    }
    assert mask_files.positions_in(_said_or_written(capsys, rounds_root, reached)) == []


@pytest.mark.parametrize(
    ('held', 'error'),
    [
        (None, 'mask.json cannot be read'),
        (mask_files.document() | {'assembly': 'GRCh37'}, "does not state its `assembly` as 'GRCh38'"),
        (mask_files.document() | {'coordinates': '0-based'}, 'does not state its `coordinates` as'),
        (mask_files.document() | {'note': 'chr7:1110001'}, 'holds a key other than'),
        (
            mask_files.document([{'chrom': '7', 'start': 1110001, 'end': 1110003}], []),
            'CreateAnalysis would refuse the attempt',
        ),
    ],
    ids=['no such file', 'another assembly', 'another way of counting', 'an unknown key', 'a rule of the contract'],
)
def test_case_analysis_refuses_a_clinvar_mask_file_it_cannot_send_before_a_round_is_started_or_a_run_created(
    tmp_path: pathlib.Path,
    rounds_root: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    reached: scripted.Harness,
    held: object | None,
    error: str,
) -> None:
    named = str(tmp_path / 'mask.json') if held is None else str(mask_files.write(tmp_path, held))
    assert cli.main(_case_analysis(**{'clinvar-mask-file': named})) == 1
    printed = capsys.readouterr()
    assert error in printed.err
    assert mask_files.positions_in([printed.out, printed.err]) == []
    assert not rounds_root.exists()
    assert reached.app.requests == []


def _case_analysis_masked(tmp_path: pathlib.Path, mask: str | None) -> list[str]:
    """The arguments of one attempt with the mask file `mask` names, or with no mask file for None."""
    if mask is None:
        return _case_analysis()
    if mask == 'the file':
        return _case_analysis(**{'clinvar-mask-file': str(mask_files.write(tmp_path))})
    other = mask_files.document([*mask_files.SMALL, {'chrom': 'chr3', 'start': 4440004, 'end': 4440004}])
    return _case_analysis(**{'clinvar-mask-file': str(mask_files.write(tmp_path, other, name='other.json'))})


@pytest.mark.parametrize(
    ('recorded', 'given', 'error'),
    [
        ('the file', None, 'recorded with a ClinVar mask file, and none is given now'),
        (None, 'the file', 'recorded without a ClinVar mask file, and one is given now'),
        ('the file', 'another file', 'recorded with a ClinVar mask file of another SHA-256 digest'),
    ],
    ids=['no file where one is recorded', 'a file where none is recorded', 'a file with another digest'],
)
def test_case_analysis_refuses_to_resume_an_attempt_with_another_clinvar_mask_file_than_it_recorded(
    tmp_path: pathlib.Path,
    rounds_root: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    reached: scripted.Harness,
    recorded: str | None,
    given: str | None,
    error: str,
) -> None:
    """The first pass leaves the attempt uncollected, so the second has a run to collect, and must not."""
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    if recorded is not None:
        reached.app.applied.clinvar_mask_size.CopyFrom(mask_files.size_reply())
    reached.clone_fails = True
    assert cli.main(_case_analysis_masked(tmp_path, recorded)) == 1
    reached.clone_fails = False
    before = _mask_recorded(directory)
    capsys.readouterr()
    assert cli.main(_case_analysis_masked(tmp_path, given)) == 1
    assert error in capsys.readouterr().err
    assert _mask_recorded(directory) == before
    assert not (directory / 'instance-a' / attempt.RESULT).exists()
    assert (len(reached.app.requests), reached.cloned_at) == (1, [])


def test_case_analysis_refuses_to_resume_an_attempt_whose_clinvar_mask_file_is_gone(
    tmp_path: pathlib.Path,
    rounds_root: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    reached: scripted.Harness,
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    reached.app.applied.clinvar_mask_size.CopyFrom(mask_files.size_reply())
    reached.clone_fails = True
    path = mask_files.write(tmp_path)
    assert cli.main(_case_analysis(**{'clinvar-mask-file': str(path)})) == 1
    reached.clone_fails = False
    path.unlink()
    capsys.readouterr()
    assert cli.main(_case_analysis(**{'clinvar-mask-file': str(path)})) == 1
    assert 'mask.json cannot be read' in capsys.readouterr().err
    assert not (directory / 'instance-a' / attempt.RESULT).exists()
    assert (len(reached.app.requests), reached.cloned_at) == (1, [])


def test_case_analysis_resumes_an_attempt_given_the_clinvar_mask_file_it_recorded(
    tmp_path: pathlib.Path,
    rounds_root: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    reached: scripted.Harness,
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    reached.app.applied.clinvar_mask_size.CopyFrom(mask_files.size_reply())
    reached.clone_fails = True
    assert cli.main(_case_analysis_masked(tmp_path, 'the file')) == 1
    reached.clone_fails = False
    assert cli.main(_case_analysis_masked(tmp_path, 'the file')) == 0
    assert (directory / 'instance-a' / attempt.RESULT).is_file()
    assert len(reached.app.requests) == 1
    assert mask_files.positions_in(_said_or_written(capsys, rounds_root, reached)) == []


@pytest.mark.parametrize(
    'applied',
    [None, (0, 0), (2, 0)],
    ids=['a reply that states no mask size', 'the empty mask', 'a mask without its structural-variant entry'],
)
def test_case_analysis_fails_an_attempt_whose_create_reply_does_not_state_the_size_of_its_clinvar_mask(
    tmp_path: pathlib.Path,
    rounds_root: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    reached: scripted.Harness,
    applied: tuple[int, int] | None,
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    if applied is None:
        reached.app.applied.ClearField('clinvar_mask_size')
    else:
        reached.app.applied.clinvar_mask_size.CopyFrom(mask_files.size_reply(applied))
    assert cli.main(_case_analysis_masked(tmp_path, 'the file')) == 1
    assert 'its create reply is refused' in capsys.readouterr().err
    assert not (directory / 'instance-a' / attempt.RESULT).exists()
    assert len(reached.app.interrupted) == 1
    assert mask_files.positions_in(_said_or_written(capsys, rounds_root, reached)) == []


def test_case_analysis_without_a_model_or_an_effort_level_states_neither_and_records_that_it_stated_neither(
    rounds_root: pathlib.Path, reached: scripted.Harness
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    assert cli.main(_case_analysis()) == 0
    assert [(sent.HasField('model_id'), sent.effort) for sent in reached.app.requests] == [
        (False, workbench_pb2.EFFORT_UNSPECIFIED)
    ]
    assert (_recorded(directory)['model_id'], _recorded(directory)['effort']) == (None, None)


def test_case_analysis_sends_the_model_it_is_given_and_records_it(
    rounds_root: pathlib.Path, reached: scripted.Harness
) -> None:
    """The reply states the model at the level of the deployment's agent, which the attempt did not state."""
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    reached.app.applied.model_id = 'model-b'
    reached.app.applied.effort = workbench_pb2.EFFORT_MEDIUM
    reached.session.model_id = 'model-b'
    assert cli.main(_case_analysis(model='model-b')) == 0
    assert [(sent.model_id, sent.effort) for sent in reached.app.requests] == [
        ('model-b', workbench_pb2.EFFORT_UNSPECIFIED)
    ]
    assert _recorded(directory)['model_id'] == 'model-b'


@pytest.mark.parametrize(
    ('level', 'effort'),
    [
        ('low', workbench_pb2.EFFORT_LOW),
        ('medium', workbench_pb2.EFFORT_MEDIUM),
        ('high', workbench_pb2.EFFORT_HIGH),
        ('xhigh', workbench_pb2.EFFORT_XHIGH),
        ('max', workbench_pb2.EFFORT_MAX),
    ],
    ids=['low', 'medium', 'high', 'xhigh', 'max'],
)
def test_case_analysis_sends_the_effort_level_it_is_given_and_records_it(
    rounds_root: pathlib.Path, reached: scripted.Harness, level: str, effort: workbench_pb2.Effort
) -> None:
    """The reply states the level with the deployment's default model, which the attempt did not state."""
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    reached.app.applied.model_id = 'model-a'
    reached.app.applied.effort = effort
    reached.session.model_id = 'model-a'
    assert cli.main(_case_analysis(effort=level)) == 0
    assert [(sent.HasField('model_id'), sent.effort) for sent in reached.app.requests] == [(False, effort)]
    assert _recorded(directory)['effort'] == level


@pytest.mark.usefixtures('nothing_reached')
@pytest.mark.parametrize('level', ['unspecified', 'higher'], ids=['the member that is no level', 'no member'])
def test_case_analysis_refuses_an_effort_level_the_contract_does_not_have_before_reaching_anything(
    rounds_root: pathlib.Path, level: str
) -> None:
    with pytest.raises(SystemExit) as refused:
        cli.main(_case_analysis(effort=level))
    assert refused.value.code == 2
    assert not rounds_root.exists()


@pytest.mark.parametrize(
    ('recorded', 'given', 'error'),
    [
        ({'model': 'model-a'}, {'model': 'model-b'}, 'which differ in model_id;'),
        ({'model': 'model-a'}, {}, 'which differ in model_id;'),
        ({}, {'model': 'model-a'}, 'which differ in model_id;'),
        ({'effort': 'high'}, {'effort': 'low'}, 'which differ in effort;'),
        ({'effort': 'high'}, {}, 'which differ in effort;'),
        ({}, {'effort': 'high'}, 'which differ in effort;'),
    ],
    ids=[
        'another model',
        'no model where one is recorded',
        'a model where none is recorded',
        'another level',
        'no level where one is recorded',
        'a level where none is recorded',
    ],
)
def test_case_analysis_refuses_to_resume_an_attempt_with_another_model_or_effort_level_than_it_recorded(
    rounds_root: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    reached: scripted.Harness,
    recorded: dict[str, str],
    given: dict[str, str],
    error: str,
) -> None:
    """The first pass leaves the attempt uncollected, so the second has a run to collect, and must not.

    The reply states `model-a` at `high`, which is what a first pass states where it states either.
    """
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    reached.app.applied.model_id = 'model-a'
    reached.app.applied.effort = workbench_pb2.EFFORT_HIGH
    reached.clone_fails = True
    assert cli.main(_case_analysis(**recorded)) == 1
    reached.clone_fails = False
    before = _recorded(directory)
    capsys.readouterr()
    assert cli.main(_case_analysis(**given)) == 1
    assert error in capsys.readouterr().err
    assert _recorded(directory) == before
    assert not (directory / 'instance-a' / attempt.RESULT).exists()
    assert (len(reached.app.requests), reached.cloned_at) == (1, [])


def test_case_analysis_resumes_an_attempt_given_the_model_and_the_effort_level_it_recorded(
    rounds_root: pathlib.Path, reached: scripted.Harness
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    reached.app.applied.model_id = 'model-a'
    reached.app.applied.effort = workbench_pb2.EFFORT_HIGH
    reached.session.model_id = 'model-a'
    reached.clone_fails = True
    assert cli.main(_case_analysis(model='model-a', effort='high')) == 1
    reached.clone_fails = False
    assert cli.main(_case_analysis(model='model-a', effort='high')) == 0
    assert (directory / 'instance-a' / attempt.RESULT).is_file()
    assert reached.app.created == 1


def test_case_analysis_fails_for_a_run_that_was_not_collected_and_says_so_on_standard_error(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], reached: scripted.Harness
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    reached.clone_fails = True
    assert cli.main(_case_analysis()) == 1
    captured = capsys.readouterr()
    assert captured.out == ''
    assert 'instance-a: not collected' in captured.err
    assert not (directory / 'instance-a' / attempt.RESULT).exists()


def _while_a_create_is_unanswered(reached: scripted.Harness, command: Callable[[], None]) -> None:
    """Have the app run `command` once, after it has made the Analysis of the next create and before it answers.

    The `case-analysis` that sent the create is in flight at that point: its attempt is recorded, and its run exists.
    """
    create = reached.app.create_analysis

    def create_then_run(request: workbench_pb2.CreateAnalysisRequest) -> workbench_pb2.CreateAnalysisResponse:
        reached.app.create_analysis = create  # pyright: ignore[reportAttributeAccessIssue]
        reply = create(request)
        command()
        return reply

    reached.app.create_analysis = create_then_run  # pyright: ignore[reportAttributeAccessIssue]


def test_case_analysis_refuses_an_attempt_that_another_case_analysis_is_working_on(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], reached: scripted.Harness
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    second: list[int] = []
    _while_a_create_is_unanswered(reached, lambda: second.append(cli.main(_case_analysis(instance='instance-a'))))
    assert cli.main(_case_analysis(instance='instance-a')) == 0
    assert second == [1]
    assert f'another `case-analysis` is working on {directory / "instance-a"}' in capsys.readouterr().err
    assert len(reached.cloned_at) == 1


def test_case_analysis_refused_for_an_attempt_that_is_held_before_it_is_recorded_leaves_no_attempt_directory(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], reached: scripted.Harness
) -> None:
    """The other `case-analysis` holds the attempt and has not recorded it yet, so the attempt has no directory."""
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    (directory / '.locks').mkdir()
    with (directory / '.locks' / 'instance-a').open('w') as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert cli.main(_case_analysis(instance='instance-a')) == 1
    assert f'another `case-analysis` is working on {directory / "instance-a"}' in capsys.readouterr().err
    assert not (directory / 'instance-a').exists()
    assert reached.app.created == 0


def test_case_analysis_makes_an_attempt_at_an_instance_whose_id_is_as_long_as_a_file_name_may_be(
    rounds_root: pathlib.Path, reached: scripted.Harness
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    assert cli.main(_case_analysis(instance='x' * 255)) == 0
    assert (directory / ('x' * 255) / attempt.RESULT).is_file()
    assert reached.app.created == 1


def test_case_analysis_makes_an_attempt_at_another_instance_of_a_round_while_one_is_in_flight(
    rounds_root: pathlib.Path, reached: scripted.Harness
) -> None:
    """The other instance is another family, so the two runs have other inputs and each result names its own."""
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    other: list[int] = []

    def attempt_at_another_family() -> None:
        reached.app.applied.data_scope.CopyFrom(workbench_pb2.DataScope(family_ids=['f-8']))
        other.append(cli.main(_case_analysis(instance='instance-b', family='f-8')))

    _while_a_create_is_unanswered(reached, attempt_at_another_family)
    assert cli.main(_case_analysis(instance='instance-a', family='f-7')) == 0
    assert other == [0]
    first = rounds.Fields(rounds.read_json(directory / 'instance-a' / attempt.RESULT), 'result')
    second = rounds.Fields(rounds.read_json(directory / 'instance-b' / attempt.RESULT), 'result')
    assert (first.text('family_id'), first.text('analysis_id')) == ('f-7', 'an_1')
    assert (second.text('family_id'), second.text('analysis_id')) == ('f-8', 'an_2')


def test_case_analysis_goes_into_a_round_that_another_case_analysis_started_while_it_read_the_deployment(
    rounds_root: pathlib.Path, monkeypatch: pytest.MonkeyPatch, reached: scripted.Harness
) -> None:
    started_by_the_other = dataclasses.replace(CASE_ANALYSIS_SETTINGS, prepared_at='2026-10-05T09:29:00+00:00')

    def settings_read_while_the_round_is_started(*_: object) -> rounds.Settings:
        _round(rounds_root, started_by_the_other)
        return dataclasses.replace(CASE_ANALYSIS_SETTINGS, prepared_at='2026-10-05T09:30:00+00:00')

    monkeypatch.setattr(cli, '_settings', settings_read_while_the_round_is_started)
    assert cli.main(_case_analysis()) == 0
    assert rounds.settings(rounds_root / ROUND).prepared_at == '2026-10-05T09:29:00+00:00'
    assert (rounds_root / ROUND / 'instance-a' / attempt.RESULT).is_file()
    assert reached.app.created == 1


def test_case_analysis_is_held_to_the_settings_of_a_round_another_case_analysis_started_while_it_read_the_deployment(
    rounds_root: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    reached: scripted.Harness,
) -> None:
    def settings_read_while_the_round_is_started(*_: object) -> rounds.Settings:
        _round(rounds_root, dataclasses.replace(CASE_ANALYSIS_SETTINGS, workbench_project='prj_2'))
        return dataclasses.replace(CASE_ANALYSIS_SETTINGS, workbench_project='prj_1')

    monkeypatch.setattr(cli, '_settings', settings_read_while_the_round_is_started)
    assert cli.main(_case_analysis(**{'workbench-project': 'prj_1'})) == 1
    assert "was prepared with other settings: --workbench-project 'prj_1', not 'prj_2'" in capsys.readouterr().err
    assert rounds.settings(rounds_root / ROUND).workbench_project == 'prj_2'
    assert reached.app.created == 0


def test_run_refuses_a_round_that_another_run_is_working_on_and_creates_nothing(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], reached: scripted.Harness
) -> None:
    directory = _round(rounds_root)
    _variant(directory, 'v1', None)
    with (directory / '.run.lock').open('w') as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert cli.main(['run', '--round', ROUND]) == 1
    assert f'another `run` is working on {directory}' in capsys.readouterr().err
    assert reached.app.created == 0


def test_case_analysis_reports_an_answer_that_never_came_and_the_next_pass_finds_the_run(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], reached: scripted.Harness
) -> None:
    """The create's answer is lost to a timeout, which is the case the recovery exists for."""
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    create = reached.app.create_analysis

    def created_and_lost(request: workbench_pb2.CreateAnalysisRequest) -> workbench_pb2.CreateAnalysisResponse:
        create(request)
        raise requests.Timeout('no answer within 60 s')

    reached.app.create_analysis = created_and_lost  # pyright: ignore[reportAttributeAccessIssue]
    assert cli.main(_case_analysis()) == 1
    assert 'error: Timeout: no answer within 60 s' in capsys.readouterr().err
    reached.app.create_analysis = create  # pyright: ignore[reportAttributeAccessIssue]
    assert cli.main(_case_analysis()) == 0
    assert reached.app.created == 1
    assert 'the create reply was not seen' in capsys.readouterr().err
    stated = rounds.Fields(rounds.read_json(directory / 'instance-a' / attempt.RESULT), 'result')
    assert stated.mapping('applied')['reply_seen'] is False


def test_case_analysis_reports_a_read_of_the_stored_state_that_the_app_answers_with_an_error(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], reached: scripted.Harness
) -> None:
    """The web tier masks a session storage that a newer agent loop wrote as an internal error, at every read."""
    _round(rounds_root, CASE_ANALYSIS_SETTINGS)

    def masked(*_: object, **__: object) -> workbench_rpc_pb2.StoredConversation:
        raise web_app.RpcError('ReadStoredConversation', 'internal', 'internal error')

    reached.app.read_stored_conversation = masked  # pyright: ignore[reportAttributeAccessIssue]
    assert cli.main(_case_analysis()) == 1
    assert 'error: ReadStoredConversation: internal: internal error' in capsys.readouterr().err


def test_case_analysis_does_not_adopt_a_directory_that_holds_no_attempt(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], reached: scripted.Harness
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    (directory / 'instance-a' / rounds.RUN_DIR).mkdir(parents=True)
    assert cli.main(_case_analysis()) == 1
    assert 'holds no attempt.json' in capsys.readouterr().err
    assert reached.app.created == 0


@pytest.mark.usefixtures('reached')
def test_case_analysis_refuses_a_directory_that_holds_no_round_without_naming_another_command(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (rounds_root / ROUND).mkdir(parents=True)
    assert cli.main(_case_analysis()) == 1
    err = capsys.readouterr().err
    assert 'exists and holds no round' in err
    assert 'prepare' not in err


def test_case_analysis_refuses_a_round_of_variant_classification_and_leaves_its_variant_alone(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], reached: scripted.Harness
) -> None:
    directory = _round(rounds_root)
    variant = _variant(directory, 'v1', _collected('model-a'))
    before = sorted(path.name for path in variant.iterdir())
    assert cli.main(_case_analysis(instance='v1')) == 1
    assert 'is a round of variant_classification runs, and `case-analysis` works on' in capsys.readouterr().err
    assert sorted(path.name for path in variant.iterdir()) == before
    assert reached.app.created == 0


@pytest.mark.parametrize(
    'argv',
    [
        ['run', '--round', ROUND],
        ['render', '--round', ROUND],
        ['status', '--round', ROUND],
    ],
    ids=['run', 'render', 'status'],
)
@pytest.mark.usefixtures('reached')
def test_a_command_of_the_classification_loop_refuses_a_round_of_attempts_and_writes_nothing_into_it(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    directory = _round(rounds_root, CASE_ANALYSIS_SETTINGS)
    assert cli.main(_case_analysis()) == 0
    before = sorted(str(path.relative_to(directory)) for path in directory.rglob('*') if '.git' not in path.parts)
    capsys.readouterr()
    assert cli.main(argv) == 1
    assert f'is a round of case_analysis runs, and `{argv[0]}` works on' in capsys.readouterr().err
    after = sorted(str(path.relative_to(directory)) for path in directory.rglob('*') if '.git' not in path.parts)
    assert after == before


@pytest.mark.parametrize(
    'argv',
    [
        _case_analysis(),
        ['run', '--round', ROUND],
        ['render', '--round', ROUND],
        ['status', '--round', ROUND],
    ],
    ids=['case-analysis', 'run', 'render', 'status'],
)
def test_a_command_refuses_a_round_written_for_a_scenario_the_harness_does_not_have_and_names_the_scenario(
    rounds_root: pathlib.Path, capsys: pytest.CaptureFixture[str], reached: scripted.Harness, argv: list[str]
) -> None:
    """The round holds an attempt at the instance the command names, which is neither resumed nor read."""
    directory = rounds_root / ROUND
    recorded = {**dataclasses.asdict(SETTINGS), 'scenario': 'scenario_of_another_harness'}
    rounds.write_json(directory / rounds.ROUND_RECORD, recorded)
    rounds.write_json(
        directory / 'instance-a' / attempt.ATTEMPT,
        {'project_id': 'prj_1', 'family_id': 'f-7', 'instance': 'instance-a'},
    )
    before = sorted(str(path.relative_to(directory)) for path in directory.rglob('*'))
    assert cli.main(argv) == 1
    err = capsys.readouterr().err
    assert err.startswith(f'error: {directory / rounds.ROUND_RECORD} ')
    assert "the scenario 'scenario_of_another_harness'" in err
    assert sorted(str(path.relative_to(directory)) for path in directory.rglob('*')) == before
    assert reached.app.created == 0
