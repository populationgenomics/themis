"""The web service can hand a browser a ranged read of a paper, of the reference genome and of a family's aligned reads.

It reads each of them itself, as its own account, and serves the bytes from its own origin, so no browser reads the
fulltext bucket, the resources bucket or a dataset's storage, and the account signs nothing. A read reaches what the
account reads and nothing more, and the service is told where the objects lie. The storage of a Project's dataset is
the site's: the program hands the service the site's rule for naming it and grants nothing on it.

A workspace repository's packs reach a browser through the web service too, which relays the sheaf service for them:
the repository bucket admits no origin either, the sheaf account signs nothing, and the web service is not told
where the bucket is.
"""

from __future__ import annotations

import pytest

from themis_infra import capture

_WEB = 'themis-web'
_SHEAF = 'themis-sheaf'
_REPOSITORIES = 'sheaf-repositories'
_SERVICE = 'gcp:cloudrunv2/service:Service'
_BUCKET = 'gcp:storage/bucket:Bucket'
_STORAGE_BINDING = 'gcp:storage/'
_SIGNING_ROLE = 'roles/iam.serviceAccountTokenCreator'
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


@pytest.mark.parametrize('suffix', ['fulltext', 'resources', _REPOSITORIES])
def test_a_bucket_whose_bytes_the_web_service_serves_admits_no_origin(program: capture.Capture, suffix: str) -> None:
    # The web service serves a paper's, the reference genome's and a repository pack's bytes from its own origin,
    # so no page reads these buckets.
    assert not _bucket(program, suffix).state.get('cors')


@pytest.mark.parametrize('service', [_WEB, _SHEAF])
def test_an_account_that_reads_storage_for_a_browser_creates_tokens_as_no_account(
    program: capture.Capture, service: str
) -> None:
    # A signed URL is what would let a browser read storage without the service's check of each request. Signing
    # one takes token creation on the signing account, which is the service's own where it signs as itself. The
    # binding is found by its role, whatever capability makes it.
    (workload,) = [w for w in program.workloads if w.kind == 'service' and w.name == service]
    signing = [
        (binding.capability, binding.target)
        for binding in program.bindings
        if binding.member == f'serviceAccount:{workload.service_account}' and binding.role == _SIGNING_ROLE
    ]
    assert signing == []


def test_the_web_service_is_not_handed_the_repository_bucket(program: capture.Capture) -> None:
    # A pack reaches the web service through the sheaf service, which alone reads the bucket.
    assert _bucket(program, _REPOSITORIES).state['name'] not in _web_env(program).values()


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
