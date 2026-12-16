"""Every Cloud Run service sets the shared execution environment, and no workload's variable is too long to deploy."""

from __future__ import annotations

from themis_infra import capture, cloud_run

_SERVICE_TYPE = 'gcp:cloudrunv2/service:Service'
_JOB_TYPE = 'gcp:cloudrunv2/job:Job'
# The most bytes Cloud Run takes in the value of one environment variable; it refuses a revision with a longer one.
_VALUE_BYTES = 32_768


def test_every_service_sets_the_shared_execution_environment(program: capture.Capture) -> None:
    environments = {
        str(service.state['name']): service.state['template'].get('executionEnvironment')
        for service in capture.of_type(program, _SERVICE_TYPE)
    }
    assert environments, 'no Cloud Run service captured'
    unset = sorted(name for name, environment in environments.items() if environment is None)
    assert not unset, f'services that leave their execution environment to Cloud Run: {unset}'
    other = {name: env for name, env in environments.items() if env != cloud_run.EXECUTION_ENVIRONMENT}
    assert not other, f'services not on {cloud_run.EXECUTION_ENVIRONMENT}: {other}'


def test_no_environment_variable_is_longer_than_cloud_run_takes(program: capture.Capture) -> None:
    # A query rendered into a variable grows with the tables it is rendered from, and the deploy is where an
    # overlong one would otherwise first fail.
    lengths = {
        (str(workload.state['name']), name): len(value.encode())
        for workload in capture.of_type(program, _SERVICE_TYPE) + capture.of_type(program, _JOB_TYPE)
        for name, value in capture.env_values(workload).items()
        if isinstance(value, str)
    }
    assert lengths, 'no environment variable captured'
    too_long = {variable: length for variable, length in lengths.items() if length > _VALUE_BYTES}
    assert not too_long, f'variables over {_VALUE_BYTES} bytes: {too_long}'
