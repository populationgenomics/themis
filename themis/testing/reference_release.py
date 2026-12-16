"""A synthetic RefSeq release, cut by hgvs-weaver-data's own builder from committed, invented inputs.

The inputs are what a RefSeq build reads, in miniature: a 3,200-base chromosome `NC_000099.1` of seeded random
bases, an annotation, transcript and protein sets, alignments (SAM, which the builder reads as it reads NCBI's BAMs),
GenBank records, an HGNC table and a MANE summary. `synthetic_release/` commits those that name only coordinates;
`synthetic_sequences` writes those that carry sequence into the build's scratch directory. No base, name or number
in them comes from a real genome or gene. Four genes are annotated:

- TSTFWD, plus strand: `NM_900001.2` (MANE Select, encoding `NP_900001.2`), exons g.301-360, g.501-590 and
  g.801-920, CDS g.331-881; codon 5 is AAA (Lys) and codon 6 GAG (Glu). Under it, as a historical shard,
  `NM_900001.1`, replaced, whose first exon starts ten bases later (g.311).
- TSTREV, minus strand: `NM_900002.1` (encoding `NP_900002.1`), exons g.2901-2950 (wholly 5' UTR), g.2601-2700 and
  g.2301-2420, CDS g.2328-2690.
- TSTGAPF and TSTGAPR, plus and minus strand: `NM_900011.1` and `NM_900012.1`, one transcript aligned to the genome
  with transcript-only and genome-only gaps; `synthetic_sequences` states where each base lies.

The store stacks the historical shard under the current release, as a real RefSeq build does, and the genome is cut
from the same chromosome, so readers open it exactly as they open a pinned build.
"""

from __future__ import annotations

import contextlib
import dataclasses
import gzip
import pathlib
import tempfile
import threading
import typing
from collections.abc import Callable, Iterator, Sequence
from typing import override

from weaver_data_provider import genome as genome_mod
from weaver_data_provider import store as store_mod
from weaver_data_provider.build import genome as genome_build
from weaver_data_provider.build import refseq
from weaver_data_provider.build import store as store_build
from weaver_data_provider.v1 import bundle_pb2

from themis.reference import stores
from themis.services.evidence import release as release_mod
from themis.testing import synthetic_sequences

_INPUTS = pathlib.Path(__file__).parent / 'synthetic_release'
_ASSEMBLY = bundle_pb2.ASSEMBLY_GRCH38
# Where `build` writes, as `stores.Builds` names a store and genome under a root. Only GRCh38 RefSeq is built.
BUILDS = stores.Builds(
    refseq38='store', ensembl38='not-built', genome38='genome', refseq37='not-built', genome37='not-built'
)
CURRENT_RELEASE = 'SYN_2'
HISTORICAL_RELEASE = 'SYN_1-historical'


def _gzipped(source: pathlib.Path, into: pathlib.Path) -> pathlib.Path:
    out = into / f'{source.name}.gz'
    with gzip.open(out, 'wb') as fh:
        fh.write(source.read_bytes())
    return out


def build(root: pathlib.Path) -> pathlib.Path:
    """Cut the inputs into a store and a genome under `root`, laid out as `BUILDS` names them, and return `root`."""
    scratch = root / 'inputs'
    scratch.mkdir(parents=True)
    generated = root / 'sequences'
    generated.mkdir()
    synthetic_sequences.write(generated)
    hgnc = _INPUTS / 'hgnc.tsv'
    mane = _gzipped(_INPUTS / 'mane.tsv', scratch)
    historical = refseq.Release(
        assembly=_ASSEMBLY,
        release=HISTORICAL_RELEASE,
        annotation=_gzipped(_INPUTS / 'historical.gff3', scratch),
        alignments=(generated / 'historical-alignments.sam',),
        hgnc=hgnc,
        mane=mane,
        records=_gzipped(generated / 'historical.gbff', scratch),
        status=_INPUTS / 'historical-status.tsv',
    )
    current = refseq.Release(
        assembly=_ASSEMBLY,
        release=CURRENT_RELEASE,
        annotation=_gzipped(_INPUTS / 'annotation.gff3', scratch),
        alignments=(generated / 'alignments.sam',),
        hgnc=hgnc,
        mane=mane,
        records=_gzipped(_INPUTS / 'records.gbff', scratch),
        transcripts=_gzipped(generated / 'rna.fna', scratch),
        proteins=_gzipped(generated / 'protein.faa', scratch),
    )
    shards = [
        store_build.write_shard(refseq.bundles(r), root / 'shards', release=r.release, inputs=r.inputs())
        for r in (historical, current)
    ]
    store_build.write_index(root / BUILDS.refseq38, shards, assembly=_ASSEMBLY)
    genome_build.build_genome(_gzipped(generated / 'genome.fna', scratch), root / BUILDS.genome38, assembly=_ASSEMBLY)
    return root


def open_built(root: pathlib.Path) -> release_mod.Release:
    """The release `build` wrote under `root`, checked and opened as the evidence service does the pinned one."""
    found = release_mod.check_release(str(root), BUILDS, storage_client=None)
    return release_mod.open_store(BUILDS, root=str(root), genome=found.genome, storage_client=None)


def checked(
    release: release_mod.Release, *, open_store: Callable[[stores.Builds], release_mod.Release] | None = None
) -> release_mod.CheckedRelease:
    """An opened release as a live adapter is handed one: checked, with its store left to the first rpc that reads it.

    Args:
        release: The release whose genome the checked one holds, and which that first rpc is answered.
        open_store: What that rpc opens the store with instead, where a test watches the open or fails it.
    """
    genome = release.opened.genome
    return release_mod.CheckedRelease(
        genome,
        genome_build=release.genome_build,
        chromosomes=release_mod.chromosome_accessions(genome_mod.read_catalogue(genome.root)),
        builds=BUILDS,
        open_store=open_store if open_store is not None else lambda _builds: release,
    )


class StoreOpens:
    """What a test has `checked` open the store with: every open counted, and held where the test holds it.

    Attributes:
        count: How many opens have begun.
        let_through: A held open returns once the test sets this.
    """

    # How long a held open waits for the test; reached only by a test that never lets it through.
    _STALLED_S = 30.0

    def __init__(self, opened: release_mod.Release | Exception, *, held: bool = False) -> None:
        """Script the opens.

        Args:
            opened: What every open answers, or raises.
            held: Whether an open waits for `let_through`.
        """
        self._opened = opened
        self._lock = threading.Lock()
        self.count = 0
        self.let_through = threading.Event()
        if not held:
            self.let_through.set()

    def __call__(self, _builds: stores.Builds) -> release_mod.Release:
        with self._lock:
            self.count += 1
        if not self.let_through.wait(self._STALLED_S):
            raise AssertionError('the test never let the open of the store through')
        if isinstance(self._opened, Exception):
            raise self._opened
        return self._opened


class _EditedStore(store_mod.BundleStore):
    """A built store whose bundles reach their reader with each transcript record passed through `edit`."""

    def __init__(self, root: str, edit: Callable[[bundle_pb2.Transcript], None]) -> None:
        super().__init__(root)
        self._edit = edit

    @override
    def bundles(self, records: Sequence[int]) -> list[bundle_pb2.GeneBundle]:
        bundles = super().bundles(records)
        for bundle in bundles:
            for transcript in bundle.transcripts:
                self._edit(transcript)
        return bundles


class _UnreadableStore(store_mod.BundleStore):
    """A built store that opens, and whose every read of a bundle then fails."""

    def __init__(self, root: str, fault: Exception) -> None:
        super().__init__(root)
        self._fault = fault

    @override
    def bundles(self, records: Sequence[int]) -> list[bundle_pb2.GeneBundle]:
        raise self._fault


class _UnreadableGenome(genome_mod.Genome):
    """A built genome that opens, and whose every read of bases then fails."""

    def __init__(self, root: str, fault: Exception) -> None:
        super().__init__(root)
        self._fault = fault

    @override
    def fetch_many(self, name: str, ranges: Sequence[tuple[int, int | None]]) -> list[str]:
        raise self._fault


def open_with_faults(
    root: pathlib.Path, *, store: Exception | None = None, genome: Exception | None = None
) -> release_mod.Release:
    """The release `build` wrote under `root`, opened, whose reads after the open then fail.

    For a storage fault that a call meets: the open has read the store's tables and the genome's catalogue, and
    each later read of a bundle or of bases raises. Only the release's own reads fail: weaver's mapper reads the
    store and the genome as built.

    Args:
        root: Where `build` wrote.
        store: What every read of a bundle raises. Unstated, the store reads as built.
        genome: What every read of the genome's bases raises. Unstated, the genome reads as built.
    """
    opened = open_built(root)
    parts = opened.opened
    if store is not None:
        parts = dataclasses.replace(parts, store=_UnreadableStore(str(root / BUILDS.refseq38), store))
    if genome is not None:
        parts = dataclasses.replace(parts, genome=_UnreadableGenome(str(root / BUILDS.genome38), genome))
    return release_mod.Release(
        parts, genome_build=opened.genome_build, store_path=BUILDS.refseq38, genome_path=BUILDS.genome38
    )


def open_edited(root: pathlib.Path, edit: Callable[[bundle_pb2.Transcript], None]) -> release_mod.Release:
    """The release `build` wrote under `root`, with each transcript record it reads passed through `edit` first.

    For a record shape the synthetic inputs do not hold, such as a gapped alignment or a suppressed version. Only the
    release's own reads see the edit: weaver's mapper reads the store as built, so where it places a variant is
    unchanged.
    """
    opened = open_built(root)
    return release_mod.Release(
        dataclasses.replace(opened.opened, store=_EditedStore(str(root / BUILDS.refseq38), edit)),
        genome_build=opened.genome_build,
        store_path=BUILDS.refseq38,
        genome_path=BUILDS.genome38,
    )


@contextlib.contextmanager
def temporary() -> Iterator[release_mod.Release]:
    """A release built and opened in a directory of its own, removed on exit."""
    with tempfile.TemporaryDirectory() as root:
        yield open_built(build(pathlib.Path(root)))


def unused() -> typing.NoReturn:
    """Stands in for `Deps.check_release` where nothing should read the release."""
    raise AssertionError('the pinned release was asked for by an interface that should not read it')


def unused_resources() -> typing.NoReturn:
    """Stands in for `Deps.open_resources` where nothing should read the resources bucket."""
    raise AssertionError('the resources bucket was named by an interface that should not read it')
