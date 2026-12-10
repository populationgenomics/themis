"""The site's two rules for naming what a Project has, checked as the stack states them.

Each rule is a template with one placeholder for the Project's id (docs/design/family-data.md §"Two templates name
a Project's storage and its registry project"). The sample metadata service refuses a malformed registry template
when it starts, and the sandbox worker a malformed storage template at the start of each execution. The program
refuses either first, so a bad value fails a preview.
"""

from __future__ import annotations

import dataclasses
import re

PLACEHOLDER = '{project}'
_STORAGE_SCHEME = 'gs://'
# A Cloud Storage bucket name's characters; a `/` after the name would name something below the bucket.
_BUCKET_NAME = re.compile(r'[a-z0-9][a-z0-9._-]*')


def _check_one_placeholder(key: str, template: str) -> None:
    count = template.count(PLACEHOLDER)
    if count != 1:
        raise ValueError(
            f'{key} must hold the placeholder {PLACEHOLDER} exactly once, and {template!r} holds it {count} times'
        )


def check_registry_project_template(template: str) -> None:
    """Refuse a template for a Project's name in the registry that the sample metadata service would refuse.

    Raises:
        ValueError: If `template` does not hold the placeholder exactly once.
    """
    _check_one_placeholder('themis:sampleMetadataRegistryProjectTemplate', template)


def check_dataset_storage_template(template: str) -> None:
    """Refuse a template for the storage of a Project's dataset that the sandbox worker would refuse.

    Raises:
        ValueError: If `template` does not hold the placeholder exactly once, or is not `gs://` and a bucket name
            with nothing below it.
    """
    key = 'themis:datasetStorageTemplate'
    _check_one_placeholder(key, template)
    name = template.removeprefix(_STORAGE_SCHEME).replace(PLACEHOLDER, 'p')
    if not template.startswith(_STORAGE_SCHEME) or _BUCKET_NAME.fullmatch(name) is None:
        raise ValueError(
            f'{key} must be {_STORAGE_SCHEME}<bucket name> with {PLACEHOLDER} in the name and nothing below the '
            f'bucket, got {template!r}'
        )


@dataclasses.dataclass(frozen=True)
class DatasetStorageTemplate:
    """The site's rule for naming the storage of a Project's dataset, checked by `check_dataset_storage_template`.

    A workload takes the rule as a value of this type, so none is handed a rule the program has not checked.

    Attributes:
        template: `gs://<bucket name>`, with `{project}` in the name for the Project's id.

    Raises:
        ValueError: See `check_dataset_storage_template`.
    """

    template: str

    def __post_init__(self) -> None:
        check_dataset_storage_template(self.template)
