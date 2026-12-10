"""The deploy workflow records how every run ended, after the steps that deploy, and only its deploy job mints a token.

The deploy-failure alert holds while a run's failure is newer than every success, so a run that records only its
failures would open an incident nothing closes, and one that records its success before a later step fails would close
it early. The check jobs run on every prod deploy and hold no `id-token` permission: the deploy SA's binding admits
this workflow, so any job in it that can mint a token could impersonate the SA.

The agent step hands `tools.agents` the ids of the models the stack offers, which are confidential. The Pulumi step
masks that output in the log as one string, so the agent step masks each id before the tool runs: an error the tool
prints can quote a single id. The masking prints nothing of a malformed list, which the tool then refuses.
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys

import pytest
import yaml

from tools.agents import config as agents_config

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_WORKFLOW = _ROOT / '.github' / 'workflows' / 'deploy.yml'
_RECORDER = 'python -m themis.telemetry.deploy_outcome'
_AGENT_TOOL = 'python -m tools.agents apply'
# Two stand-ins for the step's `uv`. The first only reports that the tool was reached.
_A_TOOL_THAT_RAN = '#!/bin/sh\necho "the tool ran"\n'
# The second runs what follows `python` in `uv run … python <arguments>` under this test's interpreter, so the
# tool itself answers. It refuses a malformed list before its first request to the provider.
_THE_TOOL_ITSELF = (
    '#!/bin/sh\nwhile [ "$#" -gt 0 ] && [ "$1" != python ]; do shift; done\nshift\nexec "$THEMIS_TEST_PYTHON" "$@"\n'
)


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


def _agent_step() -> dict[str, object]:
    [step] = [step for step in _steps(_jobs()['deploy']) if _AGENT_TOOL in str(step.get('run', ''))]
    return step


def _run_agent_step(tmp_path: pathlib.Path, uv: str, model_ids: str) -> subprocess.CompletedProcess[str]:
    """The agent step's script as the runner runs one (`bash -e`), from the repository root.

    Args:
        tmp_path: Where the stand-in for `uv` goes; the directory leads the script's `PATH`.
        uv: The stand-in, a shell script.
        model_ids: What the step's model ids variable holds.
    """
    stand_in = tmp_path / 'uv'
    stand_in.write_text(uv, 'utf-8')
    stand_in.chmod(0o755)
    return subprocess.run(  # noqa: S603 — the workflow's own script, in a shell of this machine
        ['bash', '-e', '-c', str(_agent_step()['run'])],  # noqa: S607 — bash as installed
        cwd=_ROOT,
        env={
            'PATH': f'{tmp_path}{os.pathsep}{os.environ["PATH"]}',
            agents_config.MODEL_IDS_ENV: model_ids,
            'THEMIS_ANTHROPIC_AGENT_ID': 'agent_1',
            'THEMIS_AGENT_SKILL_IDS': '{}',
            # For `_THE_TOOL_ITSELF`: this interpreter, a credential the SDK resolves, and no provider to reach.
            'THEMIS_TEST_PYTHON': sys.executable,
            'ANTHROPIC_API_KEY': 'not-a-key',
            'ANTHROPIC_BASE_URL': 'http://127.0.0.1:1',
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_agent_step_feeds_the_tools_variable_from_the_stacks_model_ids_output() -> None:
    fed = _mapping(_agent_step()['env'])[agents_config.MODEL_IDS_ENV]
    assert fed == '${{ steps.pulumi.outputs.anthropic_agent_model_ids }}'


def test_the_agent_step_masks_each_model_id_before_the_tool_runs(tmp_path: pathlib.Path) -> None:
    run = _run_agent_step(tmp_path, _A_TOOL_THAT_RAN, '["model-a", "model-b"]')
    assert run.returncode == 0, run.stderr
    assert run.stdout.splitlines() == ['::add-mask::model-a', '::add-mask::model-b', 'the tool ran'], run.stderr


@pytest.mark.parametrize(
    ('model_ids', 'masked', 'refusal'),
    [
        pytest.param('"model-a"', [], 'a non-empty JSON list', id='a-bare-string'),
        pytest.param(
            '["model-a", {"id": "model-b"}]', ['::add-mask::model-a'], 'entry 2 of the model ids', id='an-object-entry'
        ),
        pytest.param('["model-a", "model-b"', [], 'the model ids are not JSON', id='an-unfinished-list'),
    ],
)
def test_the_agent_step_leaves_a_malformed_list_to_the_tool_and_prints_none_of_it(
    tmp_path: pathlib.Path, model_ids: str, masked: list[str], refusal: str
) -> None:
    run = _run_agent_step(tmp_path, _THE_TOOL_ITSELF, model_ids)
    assert run.returncode != 0
    # A mask is a whole entry that is a string: a brace or a part of an entry would be masked in every later line.
    assert run.stdout.splitlines() == masked
    assert refusal in run.stderr
    assert 'model-a' not in run.stderr
    assert 'model-b' not in run.stderr
