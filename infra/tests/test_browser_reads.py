"""The web service can hand a browser a ranged read of a paper, of the reference genome and of a family's aligned reads.

A read of a paper it redirects to a V4 URL it signs as its own account, and the browser fetches the bytes from the
fulltext bucket, cross-origin from the workbench, so that bucket admits the workbench's origin and the range headers.
The reference genome and a family's reads it reads itself, as its own account, and serves from its own origin, so no
browser reads the resources bucket or a dataset's storage. Either way a read reaches what the account reads and
nothing more, and the service is told where the objects lie. The storage of a Project's dataset is the site's: the
program hands the service the site's rule for naming it and grants nothing on it.
"""

from __future__ import annotations

import pytest

from themis_infra import capture, storage

_WEB = 'themis-web'
_SERVICE = 'gcp:cloudrunv2/service:Service'
_BUCKET = 'gcp:storage/bucket:Bucket'
_STORAGE_BINDING = 'gcp:storage/'
# The names the web app reads the two settings by.
_RESOURCES_BUCKET_ENV = 'THEMIS_RESOURCES_BUCKET'
_DATASET_STORAGE_TEMPLATE_ENV = 'THEMIS_DATASET_STORAGE_TEMPLATE'


def _bucket(program: capture.Capture, suffix: str) -> capture.Registration:
    """The bucket the program names `<project>-<suffix>`."""
    (bucket,) = [b for b in capture.of_type(program, _BUCKET) if b.state['name'] == f'{program.project}-{suffix}']
    return bucket


def _web_env(program: capture.Capture) -> dict[str, object]:
    (service,) = [s for s in capture.of_type(program, _SERVICE) if s.state['name'] == _WEB]
    return capture.env_values(service)


def test_the_fulltext_bucket_admits_a_ranged_read_from_the_workbench(program: capture.Capture) -> None:
    # The browser drops a response to another origin's page unless the bucket names that origin. A reader of part
    # of an object sends `Range`, and reads `Content-Range` to learn which bytes it was given.
    (rule,) = _bucket(program, 'fulltext').state['cors']
    assert rule['origins'] == [f'https://{capture.stack_config("dev")["themis:domain"]}']
    assert {'GET', 'HEAD'} <= set(rule['methods'])
    assert {'Range', 'Content-Range'} <= set(rule['responseHeaders'])


def test_the_fulltext_bucket_is_refused_without_an_origin() -> None:
    with pytest.raises(ValueError, match='CORS origin'):
        storage.fulltext_bucket(project='tst-project', region='tst-region', cors_origins=[])


def test_the_resources_bucket_admits_no_origin(program: capture.Capture) -> None:
    # The web service serves the reference genome's bytes itself, so no page reads the bucket.
    assert not _bucket(program, 'resources').state.get('cors')


def test_the_web_account_reads_the_fulltext_and_resources_buckets_and_nothing_else_the_program_holds_in_storage(
    program: capture.Capture,
) -> None:
    # The service reads storage as its account, so the account's grants bound what it can hand a browser: papers
    # and reference data, and none of the buckets that hold repositories or audit records. On the datasets'
    # storage the grant is the site's to make.
    (web,) = [w for w in program.workloads if w.kind == 'service' and w.name == _WEB]
    on_storage = sorted(
        (binding.capability, binding.target)
        for binding in program.bindings
        if binding.type_.startswith(_STORAGE_BINDING) and binding.member == f'serviceAccount:{web.service_account}'
    )
    assert on_storage == [
        ('BucketObjectReader', f'{program.project}-fulltext'),
        ('BucketObjectReader', f'{program.project}-resources'),
    ]


def test_the_web_service_is_handed_the_resources_bucket(program: capture.Capture) -> None:
    # The service reads the reference genome by the bucket's name.
    assert _web_env(program).get(_RESOURCES_BUCKET_ENV) == _bucket(program, 'resources').state['name']


def test_the_web_service_is_handed_the_stacks_storage_template(program: capture.Capture) -> None:
    # The service holds a read of a family's aligned reads to the storage this rule names for the Project.
    stated = capture.stack_config('dev')['themis:datasetStorageTemplate']
    assert _web_env(program).get(_DATASET_STORAGE_TEMPLATE_ENV) == stated
