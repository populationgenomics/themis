"""One lookup in a reference table that is loaded whole, at one release, and queried in memory.

A table that carries nothing under a key was still read at its release, and a caller needs that
release to say which data the empty answer rests on. So a lookup always carries the release, and
only what the table holds under the key can be absent.
"""

from __future__ import annotations

import dataclasses


@dataclasses.dataclass(frozen=True)
class Lookup[Held]:
    """One table read for one key.

    Attributes:
        held: What the table carries under the key; ``None`` where it carries nothing.
        source: Provenance source label.
        dataset_versions: The table's release: the one release the lookup rests on, whatever it holds.
        query: The lookup key.
    """

    held: Held | None
    source: str
    dataset_versions: tuple[str, ...]
    query: str
