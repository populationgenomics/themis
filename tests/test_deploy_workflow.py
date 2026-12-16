"""The deploy workflow records how every run ended, after the steps that deploy, and only its deploy job mints a token.

The deploy-failure alert holds while a run's failure is newer than every success, so a run that records only its
failures would open an incident nothing closes, and one that records its success before a later step fails would close
it early. The check jobs run on every prod deploy and hold no `id-token` permission: the deploy SA's binding admits
this workflow, so any job in it that can mint a token could impersonate the SA.

The SpliceAI2 model service's image holds the model's checkpoints, which are no part of the commit. A step before the
build copies them out of the resources bucket and checks them against the reference manifest's pins, and hands the
build the directory. A build that ran after a failed fetch would have no checkpoints to copy.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess

import yaml

from themis.services.spliceai2_model import model
from tools import image_bake
from tools.resources import manifest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_WORKFLOW = _ROOT / '.github' / 'workflows' / 'deploy.yml'
_IMAGES = _ROOT / '.github' / 'images.json'
_RECORDER = 'python -m themis.telemetry.deploy_outcome'


def _mapping(value: object) -> dict[str, object]:
    assert isinstance(value, dict), value
    return value


def _jobs() -> dict[str, object]:
    return _mapping(yaml.safe_load(_WORKFLOW.read_text('utf-8'))['jobs'])


def _steps(job: object) -> list[dict[str, object]]:
    steps = _mapping(job).get('steps', [])
    assert isinstance(steps, list), steps
    return [_mapping(step) for step in steps]


def test_the_outcome_is_recorded_once_as_the_deploy_jobs_last_step() -> None:
    recorders = [
        (name, index)
        for name, job in _jobs().items()
        for index, step in enumerate(_steps(job))
        if _RECORDER in str(step.get('run', ''))
    ]
    assert recorders == [('deploy', len(_steps(_jobs()['deploy'])) - 1)]


def test_the_outcome_step_runs_whatever_the_job_did_and_records_its_status() -> None:
    last = _steps(_jobs()['deploy'])[-1]
    # `always()` runs it after a failed or cancelled step too; the result is the job's own status at that point.
    assert str(last['if']).startswith('always()'), last['if']
    assert 'job.status' in str(_mapping(last['env'])['RESULT']), last['env']


def test_only_the_deploy_job_can_mint_an_id_token() -> None:
    holders = [name for name, job in _jobs().items() if 'id-token' in _mapping(_mapping(job).get('permissions', {}))]
    assert holders == ['deploy']


_WEIGHTS_TOOL = 'python -m tools.resources.fetch_placed'
_BAKE_TOOL = 'python -m tools.image_bake'
# Prints the directory the step asks the tool to copy into, the word after `--into`.
_A_FETCH_THAT_SUCCEEDED = (
    '#!/bin/sh\nwhile [ "$#" -gt 1 ] && [ "$1" != --into ]; do shift; done\necho "copied into $2"\n'
)
_A_FETCH_THAT_FAILED = '#!/bin/sh\necho "::error::an object is missing" >&2\nexit 1\n'


def _step_running(tool: str) -> tuple[int, dict[str, object]]:
    """The deploy job's one step whose script runs `tool`, with its position among the job's steps."""
    [found] = [
        (index, step) for index, step in enumerate(_steps(_jobs()['deploy'])) if tool in str(step.get('run', ''))
    ]
    return found


def _run_weights_step(tmp_path: pathlib.Path, uv: str) -> tuple[subprocess.CompletedProcess[str], str]:
    """The weights step's script as the runner runs one, with a stand-in for `uv`; the run, and what it exported."""
    stand_in = tmp_path / 'bin' / 'uv'
    stand_in.parent.mkdir()
    stand_in.write_text(uv, 'utf-8')
    stand_in.chmod(0o755)
    runner_temp = tmp_path / 'runner-temp'
    runner_temp.mkdir()
    github_env = tmp_path / 'github.env'
    github_env.touch()
    _, step = _step_running(_WEIGHTS_TOOL)
    run = subprocess.run(  # noqa: S603 — the workflow's own script, in a shell of this machine
        ['bash', '-e', '-c', str(step['run'])],  # noqa: S607 — bash as installed
        cwd=_ROOT,
        env={
            'PATH': f'{stand_in.parent}{os.pathsep}{os.environ["PATH"]}',
            'RUNNER_TEMP': str(runner_temp),
            'GITHUB_ENV': str(github_env),
            'PROJECT': 'a-project',
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    return run, github_env.read_text('utf-8')


def test_the_weights_are_fetched_before_the_images_are_built() -> None:
    fetch, _ = _step_running(_WEIGHTS_TOOL)
    bake, _ = _step_running(_BAKE_TOOL)
    assert fetch < bake


def test_the_weights_step_copies_the_placed_set_whose_files_the_model_image_takes() -> None:
    _, step = _step_running(_WEIGHTS_TOOL)
    [set_id] = re.findall(r'--set (\S+)', str(step['run']))
    names = [placed.name for placed in manifest.load().placed_set(set_id).objects]
    assert sorted(names) == sorted(model.CHECKPOINT_NAMES)


def test_the_weights_step_hands_the_build_the_directory_the_weights_were_copied_into(tmp_path: pathlib.Path) -> None:
    run, exported = _run_weights_step(tmp_path, _A_FETCH_THAT_SUCCEEDED)
    assert run.returncode == 0, run.stderr
    [directory] = re.findall(r'^copied into (.+)$', run.stdout, re.MULTILINE)
    assert exported == f'WEIGHTS_DIR={directory}\n'
    assert pathlib.Path(directory).is_dir()
    # A directory the bake tool admits as a build context's.
    assert image_bake.parse_context_directories([f'weights={directory}']) == {'weights': directory}


def test_a_failed_fetch_of_the_weights_fails_the_step(tmp_path: pathlib.Path) -> None:
    # A later step runs only after this one succeeds, so no image is built from a directory that lacks a file.
    run, _ = _run_weights_step(tmp_path, _A_FETCH_THAT_FAILED)
    assert run.returncode != 0


def test_the_bake_is_given_a_directory_for_each_build_context_an_image_declares() -> None:
    _, step = _step_running(_BAKE_TOOL)
    given = re.findall(r'--context "(\S+)=\$\{WEIGHTS_DIR\}"', str(step['run']))
    declared = {
        name for spec in image_bake.parse_manifest(json.loads(_IMAGES.read_text('utf-8'))) for name in spec.contexts
    }
    assert sorted(given) == sorted(declared)
