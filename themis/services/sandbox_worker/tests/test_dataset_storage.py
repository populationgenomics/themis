"""The rule that names the storage of a Project's dataset."""

from __future__ import annotations

import pytest

from themis.services.sandbox_worker import dataset_storage
from themis.services.sandbox_worker.tests import dataset_fakes


@pytest.mark.parametrize(
    ('template', 'message'),
    [
        pytest.param('gs://site-ds-a-test', 'exactly once', id='no placeholder'),
        pytest.param('gs://site-<project>-test', 'exactly once', id='the placeholder in another notation'),
        pytest.param('gs://{project}-{project}', 'exactly once', id='the placeholder twice'),
        pytest.param('s3://site-{project}-test', 'gs://<bucket name>', id='another scheme'),
        pytest.param('site-{project}-test', 'gs://<bucket name>', id='no scheme'),
        pytest.param('gs://site-{project}-test/', 'gs://<bucket name>', id='a trailing slash'),
        pytest.param('gs://site-test/{project}', 'gs://<bucket name>', id='the placeholder below the bucket'),
        pytest.param('gs://-{project}', 'gs://<bucket name>', id='a name that starts with a dash'),
        pytest.param('gs://Site-{project}', 'gs://<bucket name>', id='an upper-case name'),
    ],
)
def test_a_template_that_cannot_name_a_projects_bucket_is_refused(template: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        dataset_storage.StorageTemplate(template)


def test_a_template_gives_each_project_its_own_storage() -> None:
    template = dataset_storage.StorageTemplate('gs://site-{project}-test')
    assert template.storage_of('ds-a') == dataset_storage.Storage(name='site-ds-a-test', uri='gs://site-ds-a-test')
    assert template.storage_of('ds-c').name == 'site-ds-c-test'


@pytest.mark.parametrize('project_id', ['', 'DS-A', '-ds-a', 'ds/a', 'ds a', '../ds-a', 'ds-a\n'])
def test_a_project_id_that_is_no_slug_names_no_storage(project_id: str) -> None:
    with pytest.raises(ValueError, match='slug'):
        dataset_fakes.TEMPLATE.storage_of(project_id)


@pytest.mark.parametrize('name', ['gs://example-resources', 'example-resources/reference', '-resources', 'Resources'])
def test_a_name_that_is_no_buckets_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match='bucket name'):
        dataset_storage.require_storage_name(name)
    dataset_storage.require_storage_name('example-resources')
