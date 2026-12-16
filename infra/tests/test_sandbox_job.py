"""The sandbox job and its worker agree on what the job hands the worker for a family's files.

The job carries four settings under the names the worker reads them by, the program refuses a storage template
exactly where the worker would, and the worker waits for a service that has to start for as long as the program
lets that service take. The fourth setting is the resources bucket, which holds the reference genome: the job's
account reads that bucket, and the program grants it nothing else on storage.

The job's memory is one budget for the guest's SQL engine, the harness and everything else in the job, so the
limits the guest opens the engine with and the two allowances are held to the memory the program gives the job.

The job also hands the worker what it hosts the harness with: the session store's URL, a host user for the
harness's sandbox that is not the guests', the region its metrics are written under, and the four ids of the
federation rule under which it forwards model requests. Where the image keeps the harness is the image's to say.

The page for a failed execution tells its reader which lines of the execution's log to look for, so what it quotes
of the file channel's process is held to what the worker and that process write. A quote that marks a failure is in
no line that an execution writes whether or not it fails.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import pathlib
import re
from collections.abc import Callable, Mapping
from unittest import mock

import pytest

from themis.services.sandbox_worker import (
    channel_proof,
    channel_supervisor,
    dataset_storage,
    file_channel_process,
    session_files,
    worker,
)
from themis.services.sandbox_worker.guest import sql
from themis_infra import capture, naming_templates

_JOB = 'themis-sandbox'
_JOB_TYPE = 'gcp:cloudrunv2/job:Job'
_POLICY_TYPE = 'gcp:monitoring/alertPolicy:AlertPolicy'
_SERVICE = 'gcp:cloudrunv2/service:Service'
_BUCKET = 'gcp:storage/bucket:Bucket'
_STORAGE_BINDING = 'gcp:storage/'
_AUDIENCE = 'THEMIS_ID_TOKEN_AUDIENCE'
# Cloud Run reads the suffix of a memory limit as binary, and the engine reads the suffix of one of its limits as
# decimal.
_JOB_MEMORY_UNITS = {'Mi': 2**20, 'Gi': 2**30}
_ENGINE_UNITS = {'MB': 10**6, 'GB': 10**9}


def _env(program: capture.Capture, type_: str, name: str) -> dict[str, object]:
    (workload,) = [w for w in capture.of_type(program, type_) if w.state['name'] == name]
    return capture.env_values(workload)


def _accepts(check: Callable[[str], object], value: str) -> bool:
    try:
        check(value)
    except ValueError:
        return False
    return True


def _bytes(stated: str, units: Mapping[str, int]) -> int:
    """A whole number with one of `units` as its suffix, in bytes. Anything else raises `ValueError`."""
    (unit,) = [suffix for suffix in units if stated.endswith(suffix)]
    return int(stated.removesuffix(unit)) * units[unit]


def test_the_jobs_memory_holds_the_engines_two_limits_and_the_allowances_for_the_harness_and_the_rest(
    program: capture.Capture,
) -> None:
    # The engine spills into the guest's /tmp, which the job's memory holds, and past that memory the platform ends
    # the execution, harness included. A larger limit, a larger allowance or a smaller job fails here.
    (job,) = [r for r in capture.of_type(program, _JOB_TYPE) if r.state['name'] == _JOB]
    (container,) = job.state['template']['template']['containers']
    job_memory = _bytes(container['resources']['limits']['memory'], _JOB_MEMORY_UNITS)
    budgeted = [sql.MEMORY_LIMIT, sql.SPILL_LIMIT, sql.HARNESS_ALLOWANCE, sql.REST_OF_JOB_ALLOWANCE]
    assert sum(_bytes(part, _ENGINE_UNITS) for part in budgeted) <= job_memory


def test_the_harness_runs_as_a_host_user_that_is_not_the_guests(program: capture.Capture) -> None:
    # The worker exits at its start when the two are one user: the kernel counts a user's processes across the
    # whole job, so a fork bomb in a guest would use up the harness's limit.
    job = _env(program, _JOB_TYPE, _JOB)
    guests = (job['THEMIS_SANDBOX_HOST_UID'], job['THEMIS_SANDBOX_HOST_GID'])
    harness = (job[worker.HARNESS_HOST_UID_ENV], job[worker.HARNESS_HOST_GID_ENV])
    assert all(str(value).isdecimal() for value in (*guests, *harness))
    assert harness[0] != guests[0]


def test_the_job_is_handed_every_setting_that_the_worker_reads_at_its_start(
    program: capture.Capture, tmp_path: pathlib.Path
) -> None:
    # `settings_from_env` exits on a missing name, as the worker does at its start. Three kinds of setting are not the
    # job's to state: the dispatcher hands each execution its session, the platform hands it its own name, and
    # the image states where its harness is.
    image = tmp_path / 'image'
    (image / 'harness-root').mkdir(parents=True)
    (image / 'skills').mkdir()
    manifest = {'storage_format': 1, 'command': ['/opt/harness/harness'], 'pi_version': '0.0.0-test'}
    (image / 'harness.json').write_text(json.dumps(manifest), 'utf-8')
    not_the_jobs = {
        worker.SESSION_ID_ENV: 'sesn-41',
        worker.SESSION_TOKEN_ENV: 'token-of-sesn-41',
        worker.EXECUTION_ENV: 'themis-sandbox-x7k2p',
        worker.HARNESS_ROOTFS_ENV: str(image / 'harness-root'),
        worker.HARNESS_MANIFEST_ENV: str(image / 'harness.json'),
        worker.SKILLS_DIR_ENV: str(image / 'skills'),
    }
    # A variable that the job mounts from a secret has no value in the program, and the platform fills it in.
    job = {
        name: 'the content of a mounted secret' if value is None else str(value)
        for name, value in _env(program, _JOB_TYPE, _JOB).items()
    }
    assert not set(not_the_jobs) & set(job)

    with mock.patch.dict(os.environ, {**job, **not_the_jobs}, clear=True):
        read = worker.settings_from_env()

    assert read.session_store_url == job[worker.SESSION_STORE_URL_ENV]


def test_the_job_is_handed_the_session_stores_url_and_its_own_region(program: capture.Capture) -> None:
    job = _env(program, _JOB_TYPE, _JOB)
    assert job.get(worker.SESSION_STORE_URL_ENV) == _env(program, _SERVICE, 'themis-session-store')[_AUDIENCE]
    (registration,) = [r for r in capture.of_type(program, _JOB_TYPE) if r.state['name'] == _JOB]
    assert job.get(worker.LOCATION_ENV) == registration.state['location']


def test_the_job_is_handed_the_federation_rule_of_its_own_account_from_the_stack(program: capture.Capture) -> None:
    # The worker exits at its start without any one of the four, and a rule of another workload pins another
    # account, so every token exchange under it would be refused.
    job = _env(program, _JOB_TYPE, _JOB)
    stated = capture.stack_config('dev')
    assert {
        worker.FEDERATION_RULE_ID_ENV: job.get(worker.FEDERATION_RULE_ID_ENV),
        worker.SERVICE_ACCOUNT_ID_ENV: job.get(worker.SERVICE_ACCOUNT_ID_ENV),
        worker.ORGANIZATION_ID_ENV: job.get(worker.ORGANIZATION_ID_ENV),
        worker.WORKSPACE_ID_ENV: job.get(worker.WORKSPACE_ID_ENV),
    } == {
        worker.FEDERATION_RULE_ID_ENV: stated['themis:anthropicSandboxJobFederationRuleId'],
        worker.SERVICE_ACCOUNT_ID_ENV: stated['themis:anthropicSandboxJobServiceAccountId'],
        worker.ORGANIZATION_ID_ENV: stated['themis:anthropicOrganizationId'],
        worker.WORKSPACE_ID_ENV: stated['themis:anthropicWorkspaceId'],
    }


def test_the_job_leaves_the_place_of_the_harness_in_the_image_to_the_image(program: capture.Capture) -> None:
    # The image states the three paths in its own environment, and a value on the job would replace the image's:
    # a path that moved in the image would then be read at its old place by every execution.
    job = _env(program, _JOB_TYPE, _JOB)
    stated = {worker.HARNESS_ROOTFS_ENV, worker.HARNESS_MANIFEST_ENV, worker.SKILLS_DIR_ENV} & set(job)
    assert not stated


def test_the_jobs_account_may_write_the_metrics_and_the_spans_an_execution_exports(
    program: capture.Capture,
) -> None:
    # The model exit counts the tokens of each model request, and the worker records each session's spans.
    (job,) = [w for w in program.workloads if w.kind == 'job' and w.name == _JOB]
    roles = {b.role for b in program.bindings if b.member == f'serviceAccount:{job.service_account}'}
    assert {'roles/telemetry.metricsWriter', 'roles/telemetry.tracesWriter'} <= roles


def test_the_job_is_handed_the_auth_and_sample_metadata_urls_and_the_stacks_storage_template(
    program: capture.Capture,
) -> None:
    # The worker exits at its start without any one of them, which fails every sandbox execution. The names are
    # the worker's own constants, so a rename on either side fails here.
    job = _env(program, _JOB_TYPE, _JOB)
    handed = {name: job.get(name) for name in (worker.AUTH_URL_ENV, worker.SAMPLE_METADATA_URL_ENV)}
    assert handed == {
        worker.AUTH_URL_ENV: _env(program, _SERVICE, 'themis-auth')[_AUDIENCE],
        worker.SAMPLE_METADATA_URL_ENV: _env(program, _SERVICE, 'themis-sample-metadata')[_AUDIENCE],
    }
    stated = capture.stack_config('dev')['themis:datasetStorageTemplate']
    assert job.get(worker.DATASET_STORAGE_TEMPLATE_ENV) == stated


def _resources_bucket(program: capture.Capture) -> str:
    """The name of the resources bucket the program declares."""
    (bucket,) = [b for b in capture.of_type(program, _BUCKET) if str(b.state['name']).endswith('-resources')]
    return str(bucket.state['name'])


def test_the_job_is_handed_the_resources_bucket_as_a_name_the_worker_reads(program: capture.Capture) -> None:
    # The worker reads the reference data from it at the start of every execution, and exits at its start
    # without the setting or with one that is no bucket name.
    handed = _env(program, _JOB_TYPE, _JOB).get(worker.RESOURCES_BUCKET_ENV)
    assert handed == _resources_bucket(program)
    dataset_storage.require_storage_name(str(handed))


def test_the_jobs_account_reads_the_resources_bucket_and_nothing_else_the_program_holds_in_storage(
    program: capture.Capture,
) -> None:
    # A file reaches the guest only through the worker, and the worker can serve what its account can
    # read. On the datasets' storage that is the site's grant to make. In the program's own storage it is this
    # one bucket of reference data, and none of the buckets that hold papers, repositories or audit records.
    (job,) = [w for w in program.workloads if w.kind == 'job' and w.name == _JOB]
    on_storage = [
        (binding.capability, binding.target)
        for binding in program.bindings
        if binding.type_.startswith(_STORAGE_BINDING) and binding.member == f'serviceAccount:{job.service_account}'
    ]
    assert on_storage == [('BucketObjectReader', _resources_bucket(program))]


@pytest.mark.parametrize(
    ('template', 'accepted'),
    [
        ('gs://{project}', True),
        ('gs://site-{project}-test', True),
        ('gs://site.{project}_main', True),
        ('', False),
        ('gs://site-data', False),
        ('gs://{project}-{project}', False),
        ('gs://site-{Project}-test', False),
        ('site-{project}-test', False),
        ('s3://site-{project}-test', False),
        ('gs://site-{project}-test/', False),
        ('gs://site-test/{project}', False),
        ('gs://Site-{project}', False),
        ('gs://-{project}', False),
        (' gs://site-{project}', False),
        ('gs://site-{project} ', False),
    ],
)
def test_the_program_and_the_worker_give_a_storage_template_the_same_verdict(template: str, accepted: bool) -> None:
    # A template the program let through and the worker refused would fail every execution after a clean deploy.
    assert _accepts(naming_templates.check_dataset_storage_template, template) is accepted
    assert _accepts(dataset_storage.StorageTemplate, template) is accepted


def test_the_stacks_storage_template_is_one_the_worker_reads() -> None:
    dataset_storage.StorageTemplate(capture.stack_config('dev')['themis:datasetStorageTemplate'])


@pytest.mark.parametrize('service', ['themis-auth', 'themis-sample-metadata'])
def test_the_worker_waits_as_long_for_a_cold_service_as_the_program_lets_it_take_to_start(
    program: capture.Capture, service: str
) -> None:
    # Both services scale to zero. A call that meets one waits for its startup probe, and the worker's deadline
    # for that call allows for a start of `COLD_START_S`.
    (registration,) = [r for r in capture.of_type(program, _SERVICE) if r.state['name'] == service]
    budgets = [
        container['startupProbe']['failureThreshold'] * container['startupProbe']['periodSeconds']
        for container in registration.state['template']['containers']
    ]
    assert budgets
    assert max(budgets) <= session_files.COLD_START_S


def _logged(level: int, logger: str, message: str) -> str:
    """A line of an execution's log: the worker and the file channel's process both log in the default format."""
    record = logging.makeLogRecord({'name': logger, 'levelname': logging.getLevelName(level), 'msg': message})
    return logging.Formatter(logging.BASIC_FORMAT).format(record)


def _page(program: capture.Capture) -> str:
    """The page of the alert for a failed execution of the sandbox job."""
    (policy,) = [
        registration
        for urn, registration in program.resources.items()
        if capture.urn_type_chain(urn)[-1] == _POLICY_TYPE and urn.endswith(f'::{_JOB}-failed')
    ]
    page = str(policy.state['documentation']['content'])
    assert f'/{_JOB}/executions' in page
    return page


def _info_lines() -> list[str]:
    """Each line that a module of the worker's package logs at INFO, with its arguments unfilled.

    An execution writes lines among these whether or not it fails.
    """
    package = pathlib.Path(worker.__file__).parent
    lines = []
    for source in sorted(package.glob('*.py')):
        for node in ast.walk(ast.parse(source.read_text('utf-8'))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'info'):
                continue
            text = node.args[0].value if isinstance(node.args[0], ast.Constant) else None
            assert isinstance(text, str), f'{source.name}: an INFO line whose text is no literal'
            lines.append(_logged(logging.INFO, f'{worker.__package__}.{source.stem}', text))
    return lines


@pytest.mark.parametrize(
    ('quoted', 'written'),
    [
        ('FileChannelStartError', channel_supervisor.FileChannelStartError.__name__),
        ('MalformedFileMapError', file_channel_process.MalformedFileMapError.__name__),
        ('while nothing had asked it to stop', str(channel_supervisor.FileChannelDiedError(-9))),
        ('did not stop cleanly', str(worker.FileChannelStopError(-9))),
        ("self-test of the file channel's port forward", worker.PORT_FORWARD_SELF_TEST),
        ('ChannelProofError', channel_proof.ChannelProofError.__name__),
        (
            'ERROR:themis.services.sandbox_worker.file_channel_process',
            _logged(logging.ERROR, file_channel_process.__name__, "the file channel's process could not start"),
        ),
    ],
    ids=[
        'a process that did not start',
        'a file map too long to hand over',
        'an end that nothing asked for',
        'a stop that was not clean',
        'the self-test of the sandbox with the port',
        'a failed proof',
        "the process's own lines at ERROR",
    ],
)
def test_the_jobs_page_quotes_what_a_failure_of_the_file_channel_leaves_in_the_log(
    program: capture.Capture, quoted: str, written: str
) -> None:
    # A reader of the page searches the execution's log for what the page quotes, so each quoted text has to be
    # part of a line that the worker or the file channel's process writes.
    assert f'"{quoted}"' in _page(program)
    assert quoted in written


def test_the_jobs_page_quotes_no_line_of_a_healthy_execution_but_the_one_it_places_the_others_by(
    program: capture.Capture,
) -> None:
    # Every execution writes its INFO lines, the two of the file channel's process among them. A quote that one of
    # them holds would send the reader of a failed execution's log to a line that says nothing of the failure.
    page = _page(program)
    assert page.count('"') % 2 == 0
    quotes = set(re.findall(r'"([^"]+)"', page))
    healthy = _info_lines()
    assert [line for line in healthy if line.startswith(f'INFO:{file_channel_process.__name__}:')]

    in_a_healthy_line = {quote for quote in quotes if any(quote in line for line in healthy)}

    # The worker's line once the workspace is restored, which the page tells its reader to look before and after.
    assert in_a_healthy_line == {'restored /workspace'}
