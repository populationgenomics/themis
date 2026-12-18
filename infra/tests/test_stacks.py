"""Every stack file satisfies the program, a malformed setting does not, and each opt-in is on in dev alone."""

from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest

from themis_infra import capture

_INFRA = pathlib.Path(__file__).resolve().parents[1]


def test_the_project_has_stack_files() -> None:
    assert capture.stack_files()


def _run(stack: str, *replaced: str) -> subprocess.CompletedProcess[str]:
    """The program's run against a stack file, each `<key>=<value>` of `replaced` standing in for the file's value.

    Pulumi's mock runtime is process-global and the session fixture holds dev's run, so each run gets a process.
    """
    return subprocess.run(  # noqa: S603 — fixed argv: this interpreter, our module, a stack name from our files
        [sys.executable, '-m', 'themis_infra.capture', stack, *replaced],
        cwd=_INFRA,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize('stack_file', capture.stack_files(), ids=lambda path: path.name)
def test_the_program_runs_against_every_stack_file(stack_file: pathlib.Path) -> None:
    result = _run(stack_file.name.removeprefix('Pulumi.').removesuffix('.yaml'))
    assert result.returncode == 0, result.stderr[-4000:]


@pytest.mark.parametrize(
    ('key', 'value'),
    [
        pytest.param('themis:sampleMetadataBackend', 'live', id='backend'),
        pytest.param('themis:sampleMetadataMetamistUrl', 'http://registry.example', id='registry-url'),
        pytest.param('themis:sampleMetadataMetamistAudience', '', id='registry-audience'),
        pytest.param('themis:sampleMetadataRegistryProjectTemplate', 'validation-test', id='registry-template'),
        pytest.param('themis:datasetStorageTemplate', 'gs://site-test/{project}', id='storage-template'),
    ],
)
def test_the_program_refuses_a_site_setting_its_reader_would_refuse(key: str, value: str) -> None:
    # The service would refuse it at startup and the worker at the start of every execution; the program's
    # refusal is what fails a preview first.
    result = _run('dev', f'{key}={value}')
    assert result.returncode != 0
    assert f'ValueError: {key}' in result.stderr, result.stderr[-4000:]


def test_the_program_refuses_a_malformed_list_of_model_ids_without_quoting_it() -> None:
    # The web service and the harness would refuse it too, but only as they start, after the stack has been updated.
    result = _run('dev', 'themis:anthropicAgentModelIds=["model-a", "model-a"]')
    assert result.returncode != 0
    assert 'ValueError: themis:anthropicAgentModelIds' in result.stderr, result.stderr[-4000:]
    assert 'model-a' not in result.stderr


def test_the_program_runs_with_a_well_formed_setting_replaced() -> None:
    result = _run('dev', 'themis:datasetStorageTemplate=gs://site-{project}')
    assert result.returncode == 0, result.stderr[-4000:]


@pytest.mark.parametrize('key', sorted(capture.OPT_INS))
def test_dev_turns_on_every_opt_in(key: str) -> None:
    # The grants rule and the diagrams read dev's run, so a grant behind an opt-in dev leaves off goes unchecked.
    assert capture.stack_config('dev')[key] == 'true'


@pytest.mark.parametrize('stack', [stack for stack in capture.stack_names() if stack != 'dev'])
@pytest.mark.parametrize('key', sorted(capture.OPT_INS))
def test_every_other_stack_keeps_every_opt_in_off(stack: str, key: str) -> None:
    assert capture.stack_config(stack)[key] == 'false'


@pytest.mark.parametrize('value', ['true', 'false', 'True', 'False', True, False])
def test_an_unclassified_switch_is_refused(value: str | bool) -> None:
    with pytest.raises(ValueError, match='themis:enableSomethingNew'):
        capture.check_switches_classified({'themis:enableSomethingNew': value}, 'Pulumi.test.yaml')


def test_a_value_that_is_not_a_switch_needs_no_class() -> None:
    capture.check_switches_classified(
        {'themis:sqlTier': 'db-f1-micro', 'themis:authMaxInstances': '3'}, 'Pulumi.test.yaml'
    )


def test_structured_config_that_is_no_secret_is_refused() -> None:
    # A misspelt `secure` envelope would otherwise reach the program as an object instead of a secret.
    with pytest.raises(ValueError, match='themis:key: unexpected structured config'):
        capture.config_values({'themis:key': {'secur': 'v1:x'}}, 'Pulumi.test.yaml')


def test_a_secret_reaches_the_program_as_a_placeholder_beside_the_plain_values() -> None:
    values = capture.config_values(
        {'themis:tier': 'db-f1-micro', 'themis:token': {'secure': 'v1:x'}}, 'Pulumi.test.yaml'
    )
    assert values == {'themis:tier': 'db-f1-micro', 'themis:token': 'mock-secret'}
