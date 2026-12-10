"""The reference genome a family's aligned reads are decoded against, one resource of the worker's reference data.

A CRAM holds its reads as differences from the reference it was written against, and its header names that
reference by checksum, with at most the path it had on the machine that wrote the file. A reader in the guest
therefore has to be handed the FASTA, and the guest has no route to a place to fetch one from.

`BROAD_HG38` is the one statement of which reference the worker serves, where the resources bucket holds it, and
what its two files are called in the guest. Nothing else in the worker spells the guest paths. A skill's text has
to name the same paths to the agent, and holding the two equal is a test's to do where that skill is written.

The genome's two objects have fixed names, so `files` returns both and asks the bucket nothing. The registry
records neither file and the deployment's own job mirrors both (`reference_data`, which checks them with every
other resource's).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence

from themis.services.sandbox_worker import object_storage, reference_data

# htslib looks for a FASTA's index under the FASTA's name plus this suffix.
_INDEX_SUFFIX = '.fai'


@dataclasses.dataclass(frozen=True)
class ReferenceGenome:
    """One reference genome: a FASTA and its index, in the resources bucket and in the guest.

    On both sides the index lies beside the FASTA, under the FASTA's name plus `.fai`, and the FASTA has the name
    the mirror gives it.

    Attributes:
        id: The id of the assembly's entry in `resources/reference.toml`, which pins the upstream files.
        directory: The directory of the resources bucket the reference build job mirrors the two files to, as
            the prefix of their object names without a slash at either end.
        fasta_name: The FASTA's name in that directory.
    """

    id: str
    directory: str
    fasta_name: str

    @property
    def index_name(self) -> str:
        """The name of the FASTA's index in the mirror's directory."""
        return f'{self.fasta_name}{_INDEX_SUFFIX}'

    @property
    def fasta_object(self) -> str:
        """The FASTA's object name in the resources bucket."""
        return f'{self.directory}/{self.fasta_name}'

    @property
    def index_object(self) -> str:
        """The object name of the FASTA's index in the resources bucket."""
        return f'{self.directory}/{self.index_name}'

    @property
    def guest_fasta(self) -> str:
        """The guest path of the FASTA, which a reader of a CRAM is given."""
        return f'{reference_data.GUEST_ROOT}/{self.id}/{self.fasta_name}'

    @property
    def guest_index(self) -> str:
        """The guest path of the FASTA's index."""
        return f'{self.guest_fasta}{_INDEX_SUFFIX}'

    def files(
        self, *, bucket: str, reads: object_storage.CloudStorage, deadline: float
    ) -> Sequence[reference_data.ReferenceFile]:
        """The FASTA and its index (`reference_data.Resource`)."""
        del bucket, reads, deadline
        return (
            reference_data.ReferenceFile(self.fasta_object, self.guest_fasta),
            reference_data.ReferenceFile(self.index_object, self.guest_index),
        )


# The Broad Institute's `Homo_sapiens_assembly38.fasta`, which names its sequences `chr1`, `chr2` and so on.
BROAD_HG38 = ReferenceGenome(id='broad-hg38', directory='reference/broad/hg38_v0', fasta_name='genome.fa')
