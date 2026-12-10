"""A site's rule for naming something a Project has, as a template with one placeholder.

`docs/design/family-data.md` §"Two templates name a Project's storage and its registry project": a
deployment setting holds the site's rule as it reads for the tier the deployment reads, with one
placeholder that stands for the Project's id. Filling the placeholder gives the name, and a name is read
back to the one Project it can belong to.
"""

from __future__ import annotations

import dataclasses

PLACEHOLDER = '{project}'


@dataclasses.dataclass(frozen=True)
class NamingTemplate:
    """The text around the placeholder; every Project gets a name of its own.

    Attributes:
        prefix: What a name starts with, before the Project's id.
        suffix: What a name ends with, after the Project's id.
    """

    prefix: str
    suffix: str

    @classmethod
    def parse(cls, template: str) -> NamingTemplate:
        """Read a template that holds `PLACEHOLDER` exactly once.

        Raises:
            ValueError: The template holds the placeholder never or more than once. The message does not
                repeat the template, which is a confidential setting.
        """
        count = template.count(PLACEHOLDER)
        if count != 1:
            raise ValueError(
                f'a naming template holds the placeholder {PLACEHOLDER} exactly once, and this one holds it '
                f'{count} times; without it every Project would get the same name'
            )
        prefix, suffix = template.split(PLACEHOLDER)
        return cls(prefix=prefix, suffix=suffix)

    def name_of(self, project_id: str) -> str:
        """The name the template yields for a Project.

        Raises:
            ValueError: `project_id` is empty.
        """
        if not project_id:
            raise ValueError('a naming template names a Project by its id, and this id is empty')
        return f'{self.prefix}{project_id}{self.suffix}'

    def project_of(self, name: str) -> str | None:
        """The id of the Project the template yields `name` for, or `None` when it yields it for none."""
        middle = len(name) - len(self.prefix) - len(self.suffix)
        if middle < 1 or not name.startswith(self.prefix) or not name.endswith(self.suffix):
            return None
        return name[len(self.prefix) : len(self.prefix) + middle]
