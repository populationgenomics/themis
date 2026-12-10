"""A storage template the stack states names one bucket for each Project, so a bad one fails a preview.

The registry template's rule is held to the sample metadata backend's own in `test_sample_metadata.py`.
"""

from __future__ import annotations

import pytest

from themis_infra import naming_templates


@pytest.mark.parametrize('template', ['gs://{project}', 'gs://site-{project}-test', 'gs://site.{project}_main'])
def test_a_storage_template_that_names_a_bucket_is_accepted(template: str) -> None:
    naming_templates.check_dataset_storage_template(template)


@pytest.mark.parametrize(
    'template',
    [
        pytest.param('', id='empty'),
        pytest.param('gs://site-data', id='no-placeholder'),
        pytest.param('gs://{project}-{project}', id='placeholder-twice'),
    ],
)
def test_a_storage_template_without_exactly_one_placeholder_is_refused(template: str) -> None:
    with pytest.raises(ValueError, match='exactly once'):
        naming_templates.check_dataset_storage_template(template)


@pytest.mark.parametrize(
    'template',
    [
        pytest.param('site-{project}-test', id='no-scheme'),
        pytest.param('s3://site-{project}-test', id='another-scheme'),
        pytest.param('gs://site-{project}-test/', id='trailing-slash'),
        pytest.param('gs://site-test/{project}', id='below-the-bucket'),
        pytest.param('gs://Site-{project}', id='uppercase'),
        pytest.param('gs://-{project}', id='leading-hyphen'),
        pytest.param(' gs://site-{project}', id='whitespace'),
    ],
)
def test_a_storage_template_that_is_not_a_bucket_alone_is_refused(template: str) -> None:
    with pytest.raises(ValueError, match='nothing below the bucket'):
        naming_templates.check_dataset_storage_template(template)
