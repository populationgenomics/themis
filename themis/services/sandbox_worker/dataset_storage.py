"""The storage of a Project's dataset, as the deployment names it.

See family-data.md §"Two templates name a Project's storage and its registry project". `StorageTemplate` is the
deployment's rule for naming a Project's storage, and `Storage` is what it gives for one Project: the bucket whose
objects the worker reads for a session of that Project, and the prefix every file location of the Project begins
with.
"""

from __future__ import annotations

import dataclasses
import re

from themis.family_data import naming_template

# The only storage the worker reads is Cloud Storage, so the template names a bucket and nothing below it.
_SCHEME = 'gs'
_TEMPLATE = re.compile(r'gs://(?P<name>[^/]+)')
_STORAGE_NAME = re.compile(r'[a-z0-9][a-z0-9._-]*')
# `ProjectGrant.id` (schema/proto/themis/rpc/auth.proto).
_PROJECT_ID = re.compile(r'[a-z0-9][a-z0-9-]*')


@dataclasses.dataclass(frozen=True)
class Storage:
    """The storage of one Project's dataset.

    Attributes:
        name: The storage's name, which is the bucket its objects are read from.
        uri: `<scheme>://<name>`, which every file location of the Project begins with, a `/` after it.
    """

    name: str
    uri: str


@dataclasses.dataclass(frozen=True)
class StorageTemplate:
    """The deployment's rule for naming the storage of a Project's dataset, in the tier the deployment reads.

    The rule is the one the deployment's program checks the setting by before it hands it to the worker
    (`infra/themis_infra/naming_templates.py`); `infra/tests/test_sandbox_job.py` holds the two to one verdict.

    Attributes:
        template: `gs://<name>`, the name holding the placeholder of `naming_template` where the Project's id goes.

    Raises:
        ValueError: `template` does not hold the placeholder exactly once, or does not name a Cloud Storage bucket
            and nothing below it.
    """

    template: str

    def __post_init__(self) -> None:
        naming_template.NamingTemplate.parse(self.template)
        match = _TEMPLATE.fullmatch(self.template)
        if match is None or _STORAGE_NAME.fullmatch(match['name'].replace(naming_template.PLACEHOLDER, 'p')) is None:
            raise ValueError(
                f'the storage template is not {_SCHEME}://<bucket name>, with {naming_template.PLACEHOLDER} in the '
                'name and nothing below the bucket'
            )

    def storage_of(self, project_id: str) -> Storage:
        """The storage of the dataset of Project `project_id`.

        Raises:
            ValueError: `project_id` is not a Project id of the auth contract's form.
        """
        if _PROJECT_ID.fullmatch(project_id) is None:
            raise ValueError('the session states a Project id that is no lowercase slug')
        uri = naming_template.NamingTemplate.parse(self.template).name_of(project_id)
        return Storage(name=uri.removeprefix(f'{_SCHEME}://'), uri=uri)


def require_storage_name(name: str) -> None:
    """Check that `name` is a Cloud Storage bucket's name.

    Raises:
        ValueError: `name` is not one.
    """
    if _STORAGE_NAME.fullmatch(name) is None:
        raise ValueError(f'a storage name is a bucket name, with no {_SCHEME}:// before it and nothing below it')
