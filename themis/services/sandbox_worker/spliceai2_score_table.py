"""The table of precomputed SpliceAI2 scores that an execution reads, one resource of the worker's reference data.

The table holds Illumina's scores. It is made outside Themis and copied into the resources bucket under a prefix
that its build names (`themis.reference_data.spliceai2_scores`, which states the files, the prefix and the pin).
The worker has nothing to choose: the code pins one build, the one the evidence service answers
`Splice.PredictSpliceAi2` from, and `files` names that build's Parquet files and its manifest without asking the
bucket. Every session of a deployment therefore reads the same table, under guest paths that hold no build id, and
the guest's SQL helper takes those paths from the same module.

No job writes the table, so a bucket that lacks a file of the pinned build stays at fault until a person copies
the table in (`tools/resources/spliceai2_table.py`), and no execution starts until then (`reference_data`, which
checks these files with every other resource's).
"""

from __future__ import annotations

from collections.abc import Sequence

from themis.reference_data import spliceai2_scores
from themis.services.sandbox_worker import object_storage, reference_data


class SpliceAi2ScoreTable:
    """The pinned build of the score table in the resources bucket, which every execution reads."""

    @property
    def id(self) -> str:
        """The name of the table's guest directory."""
        return spliceai2_scores.GUEST_DIRECTORY_NAME

    @property
    def directory(self) -> str:
        """The directory of the resources bucket that the objects of every build of the release lie under."""
        return spliceai2_scores.BUILDS_PREFIX

    def files(
        self, *, bucket: str, reads: object_storage.CloudStorage, deadline: float
    ) -> Sequence[reference_data.ReferenceFile]:
        """The Parquet files and the manifest of the pinned build (`reference_data.Resource`).

        Raises:
            RuntimeError: The code pins no build.
            ValueError: What the code pins is not a build id.
        """
        del bucket, reads, deadline
        pinned = spliceai2_scores.pinned_build_id()
        return tuple(
            reference_data.ReferenceFile(
                spliceai2_scores.object_name(pinned, file_name), spliceai2_scores.guest_path(file_name)
            )
            for file_name in spliceai2_scores.guest_file_names()
        )


PINNED = SpliceAi2ScoreTable()
