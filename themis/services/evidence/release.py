"""The pinned RefSeq release the evidence service holds, and the exon table it states for a transcript.

`Variant.Locate`, `Transcript.GetStructureFromRelease` and `Splice.PredictSpliceAi2` read one assembly's RefSeq store
and its genome (docs/design/reference-data.md, "Who reads it"), from the resources bucket at the builds
`stores.BUILDS` pins. The service checks at its start that both are whole there and opens the genome
(`check_release`), and it opens the store on the first rpc that reads it (`CheckedRelease.opened`). Every answer
from it rests on that pinned build, so it never changes for a given release.

Reads run on worker threads and share the store's one mapper, as the litcache variant steps share theirs: the store
and genome lock their own caches.
"""

from __future__ import annotations

import dataclasses
import functools
import importlib.metadata
import logging
import posixpath
import re
import time
from collections.abc import Callable, Mapping

from google.cloud import storage
from google.protobuf import json_format
from weaver_data_provider import genome as genome_mod
from weaver_data_provider.v1 import bundle_pb2, genome_pb2

from themis.common import load_once
from themis.evidence.models import evidence_pb2
from themis.reference import store_check, stores
from themis.rpc import transcript_pb2
from themis.services.evidence import errors, reference_load
from themis.services.evidence import resources as resources_mod
from themis.services.evidence.upstreams import transcript_structure

_LOG = logging.getLogger(__name__)

_SOURCE = 'hgvs-weaver-data RefSeq store'
_GENOME_BUILD = 'GRCh38'
# The release as the caller of an rpc that could not load it or read it, and the log, read it.
_WHAT = f'the pinned RefSeq {_GENOME_BUILD} release'
_GENOME = f'the genome of {_WHAT}'
_STRANDS = {bundle_pb2.STRAND_PLUS: 1, bundle_pb2.STRAND_MINUS: -1}
_CHROMOSOME_PREFIX = 'NC_'  # RefSeq's chromosome accessions; a scaffold or patch is NT_ or NW_
_CIGAR_OP = re.compile(r'(\d+)([=XID])')
# VEP's splice_region_variant reaches this many exonic bases in from an exon's edge.
_SPLICE_REGION_EXONIC = 3
# What NCBI's assembly FASTA says of a chromosome after its accession. A scaffold or a patch of a chromosome has
# words between the chromosome's name and the comma.
_CHROMOSOME_DESCRIPTION = re.compile(r'Homo sapiens chromosome (\d{1,2}|X|Y), \S+ Primary Assembly')
_MITOCHONDRION_DESCRIPTION = 'Homo sapiens mitochondrion, complete genome'


@dataclasses.dataclass(frozen=True)
class CodingPlacement:
    """What fixes a version's consequences from its first coding base to its last.

    Two versions equal in it have the same CDS on the same exons and introns, and the same exonic splice-region
    bases at each end of it, so a consequence VEP states there on one holds for the other.

    Attributes:
        chromosome: The chromosome the version is placed on.
        exons: Each coding exon's CDS bases as its ungapped runs, (lowest genomic coordinate, length), exons and runs
            ascending. Grouped by exon, so a gap inside one exon's alignment does not read as an intron.
        utr_beside_cds: The UTR bases the exon holding c.1 carries before it, and the exon holding the termination
            codon after it, each counted up to `_SPLICE_REGION_EXONIC`: where an exon edge facing an intron lies that
            close to the CDS, the CDS bases beside it are splice region. The transcript's own ends count as far.
        sequence: The CDS as the record states it.
    """

    chromosome: str
    exons: tuple[tuple[tuple[int, int], ...], ...]
    utr_beside_cds: tuple[int, int]
    sequence: bytes


def coding_placement_of(
    alignment: bundle_pb2.Alignment, cds: bundle_pb2.Cds, sequence: bytes, where: str
) -> CodingPlacement:
    """The `CodingPlacement` of a record's alignment and closed CDS, whose bases are `sequence`.

    Raises:
        ValueError: If an exon's cigar does not consume the exon it aligns.
    """
    first, last = cds.start_index + 1, cds.end_index_inclusive + 1  # n.
    exons: list[tuple[tuple[int, int], ...]] = []
    utr = [0, 0]
    transcript_end = max(e.transcript_end for e in alignment.exons)
    for exon in alignment.exons:
        runs: list[tuple[int, int]] = []
        for block in blocks(exon, alignment.strand, where):
            block_last = block.transcript_start + block.length - 1
            low, high = max(block.transcript_start, first), min(block_last, last)
            if low > high:
                continue
            skipped = low - block.transcript_start if alignment.strand == bundle_pb2.STRAND_PLUS else block_last - high
            runs.append((block.genomic_start + skipped, high - low + 1))
        if not runs:
            continue
        exons.append(tuple(sorted(runs)))
        exon_first, exon_last = exon.transcript_start + 1, exon.transcript_end  # n.
        # The transcript's own two ends face no intron, so no splice region lies beside them.
        if exon_first <= first <= exon_last:
            utr[0] = _SPLICE_REGION_EXONIC if exon_first == 1 else min(first - exon_first, _SPLICE_REGION_EXONIC)
        if exon_first <= last <= exon_last:
            utr[1] = (
                _SPLICE_REGION_EXONIC if exon_last == transcript_end else min(exon_last - last, _SPLICE_REGION_EXONIC)
            )
    return CodingPlacement(
        chromosome=alignment.chromosome,
        exons=tuple(sorted(exons)),
        utr_beside_cds=(utr[0], utr[1]),
        sequence=sequence,
    )


def chromosome_accessions(catalogue: genome_pb2.SequenceCatalogue) -> dict[str, str]:
    """The accession of each chromosome a genome holds, by the chromosome's name: `chr7`, `chrX`, `chrM`.

    Read off the description each sequence has in the genome's catalogue, which is its header in NCBI's FASTA file.
    A sequence that is not a whole chromosome (a scaffold, a patch, an alternate locus) gets no name.

    Raises:
        ValueError: If two sequences are described as the same chromosome.
    """
    accessions: dict[str, str] = {}
    for entry in catalogue.sequences:
        if not entry.name.startswith(_CHROMOSOME_PREFIX):
            continue
        described = _CHROMOSOME_DESCRIPTION.fullmatch(entry.description)
        if described is not None:
            name = f'chr{described.group(1)}'
        elif entry.description == _MITOCHONDRION_DESCRIPTION:
            name = 'chrM'
        else:
            continue
        if name in accessions:
            raise ValueError(f'the genome describes both {accessions[name]} and {entry.name} as {name}')
        accessions[name] = entry.name
    return accessions


class Release:
    """One assembly's RefSeq store and genome, as the evidence rpcs read them."""

    def __init__(self, opened: stores.OpenedStore, *, genome_build: str, store_path: str, genome_path: str) -> None:
        """Hold an opened store.

        Args:
            opened: The store, its genome, and weaver's provider and mapper over them.
            genome_build: The build the store is on, as a request names it ("GRCh38").
            store_path: Where the store was opened from, for provenance.
            genome_path: Where the genome was opened from, for provenance.
        """
        self.opened = opened
        self.genome_build = genome_build
        self._store_path = store_path
        self._dataset_versions = (
            f'RefSeq {opened.release}',
            store_path,
            genome_path,
            f'hgvs-weaver {importlib.metadata.version("hgvs-weaver")}',
            f'hgvs-weaver-data {importlib.metadata.version("hgvs-weaver-data")}',
        )

    def provenance(self, query: str) -> evidence_pb2.Provenance:
        """The release an answer rests on: its annotation releases, the store and genome builds, and the readers.

        Carries no `retrieved_at`: a pinned release answers the same whenever it is asked.
        """
        return evidence_pb2.Provenance(source=_SOURCE, dataset_versions=self._dataset_versions, query=query)

    def transcript(self, accession: str) -> tuple[bundle_pb2.GeneBundle, bundle_pb2.Transcript]:
        """The gene bundle and transcript record of one versioned accession, from the newest shard holding it.

        Blocking: reads the store.

        Raises:
            errors.UnknownVariantError: If the release holds no record of that version.
            errors.ReferenceDataUnavailableError: If the read of the store failed.
        """
        base, _, version = accession.partition('.')
        # Shards run oldest release first, so the newest holding this version is last.
        for bundle in reversed(self._by_accession(accession)):
            for record in bundle.transcripts:
                if record.accession == base and str(record.version) == version:
                    return bundle, record
        held = self.held_versions(base)
        detail = f'; it holds {", ".join(held)}' if held else ''
        raise errors.UnknownVariantError(f'the RefSeq release {self.opened.release} holds no {accession}{detail}')

    def coding_placement(self, accession: str) -> CodingPlacement:
        """What fixes a version's consequences from its first coding base to its last. Blocking: reads the store.

        Raises:
            errors.UnknownVariantError: If the release holds no such version.
            errors.NotServedError: If it places it on no one chromosome, or states no closed CDS for it.
        """
        bundle, record = self.transcript(accession)
        cds = closed_cds(accession, record)
        return coding_placement_of(
            self.placement(accession, record),
            cds,
            _sequence(bundle, record)[cds.start_index : cds.end_index_inclusive + 1],
            accession,
        )

    def placement(self, accession: str, record: bundle_pb2.Transcript) -> bundle_pb2.Alignment:
        """The record's one placement on a chromosome of the build, which its coordinates are on.

        Raises:
            errors.NotServedError: If the release places it nowhere, only on scaffolds or patches, or on more than one
                chromosome (as in the pseudoautosomal regions), so no one chromosome is its own.
        """
        if not record.alignments:
            raise errors.NotServedError(f'the release places {accession} nowhere on {self.genome_build}')
        chromosomal = [a for a in record.alignments if a.chromosome.startswith(_CHROMOSOME_PREFIX)]
        if not chromosomal:
            elsewhere = ', '.join(a.chromosome for a in record.alignments)
            raise errors.NotServedError(f'the release places {accession} on {elsewhere} only, no chromosome')
        if len(chromosomal) > 1:
            both = ' and '.join(a.chromosome for a in chromosomal)
            raise errors.NotServedError(
                f'the release places {accession} on {both}, so no one chromosome holds its coordinates'
            )
        return chromosomal[0]

    def _by_accession(self, accession: str) -> list[bundle_pb2.GeneBundle]:
        """The bundles holding a transcript of this accession, versioned or not. Blocking: reads the store.

        An accession the store does not hold has no bundle, whatever its form, so nothing here judges the request.

        Raises:
            errors.ReferenceDataUnavailableError: If the read failed.
        """
        with reference_load.reading(_WHAT, f'the bundles of {accession} in {self._store_path}'):
            return self.opened.store.by_accession(accession)

    def overlapping(self, chromosome: str, position: int) -> list[bundle_pb2.GeneBundle]:
        """The bundles with a transcript placed over a 0-based position of a chromosome. Blocking: reads the store.

        A chromosome with no placements has none.

        Raises:
            errors.ReferenceDataUnavailableError: If the read failed.
        """
        with reference_load.reading(_WHAT, f'the bundles at {chromosome}:{position} in {self._store_path}'):
            return self.opened.store.overlapping(chromosome, position)

    def _statuses(self, base: str) -> dict[int, bundle_pb2.TranscriptStatus.ValueType]:
        """Each version of an unversioned accession the release holds, to its status in the newest shard holding it."""
        statuses: dict[int, bundle_pb2.TranscriptStatus.ValueType] = {}
        # Shards run oldest release first, so a later one's status overwrites an earlier one's.
        for bundle in self._by_accession(base):
            for record in bundle.transcripts:
                if record.accession == base:
                    statuses[record.version] = record.status
        return statuses

    def held_versions(self, base: str) -> list[str]:
        """Every version of an unversioned accession the release holds, oldest first. Blocking: reads the store."""
        return [f'{base}.{version}' for version in sorted(self._statuses(base))]

    def latest_unsuppressed(self, base: str) -> str | None:
        """The newest version of an unversioned accession the release holds and has not suppressed, if it holds one.

        Blocking: reads the store.
        """
        held = [v for v, status in self._statuses(base).items() if status != bundle_pb2.TRANSCRIPT_STATUS_SUPPRESSED]
        return f'{base}.{max(held)}' if held else None

    def structure(self, accession: str) -> transcript_structure.TranscriptStructureResult:
        """The exon table of one versioned coding transcript, replaced versions included.

        Blocking: reads the store.

        Raises:
            errors.UnknownVariantError: If the release holds no such version.
            errors.NotServedError: If the release places it on no one chromosome (`placement`), or the record states no
                CDS, or one that runs off the record, or no protein.
            ValueError: If its exons do not tile its record.
        """
        bundle, record = self.transcript(accession)
        alignment = self.placement(accession, record)
        cds = closed_cds(accession, record)
        cds_start, cds_end = cds.start_index + 1, cds.end_index_inclusive + 1
        ordered = sorted(alignment.exons, key=lambda e: e.transcript_start)
        exons = [
            transcript_structure.exon(
                number=number,
                genomic_start=e.genome_start + 1,
                genomic_end=e.genome_end_inclusive + 1,
                transcript_start=e.transcript_start + 1,
                transcript_end=e.transcript_end,
                cds_start=cds_start,
                cds_end=cds_end,
            )
            for number, e in enumerate(ordered, start=1)
        ]
        for number, (built, aligned) in enumerate(zip(exons, ordered, strict=True), start=1):
            built.blocks.extend(blocks(aligned, alignment.strand, f'{accession} exon {number}'))
        if not record.protein_accession:
            raise errors.NotServedError(f'the release states no protein for {accession}')
        length = len(_sequence(bundle, record))
        return transcript_structure.TranscriptStructureResult(
            transcript=accession,
            protein=f'{record.protein_accession}.{record.protein_version}',
            gene=bundle.gene.symbol,
            chromosome_accession=alignment.chromosome,
            strand=_STRANDS[alignment.strand],
            mane_select=bundle_pb2.TAG_MANE_SELECT in record.tags,
            mane_plus_clinical=bundle_pb2.TAG_MANE_PLUS_CLINICAL in record.tags,
            transcript_length=length,
            cds_transcript_start=cds_start,
            cds_transcript_end=cds_end,
            exons=transcript_structure.tiling(exons, length, accession),
            exon_blocks={e.number: e.blocks for e in exons},
            raw=json_format.MessageToDict(record),
            source=_SOURCE,
            dataset_versions=self._dataset_versions,
            query=accession,
        )


def closed_cds(accession: str, record: bundle_pb2.Transcript) -> bundle_pb2.Cds:
    """The record's CDS, which c. numbering is counted from.

    Raises:
        errors.NotServedError: If it states none, or an end of it runs off the record, so no c. position can be
            counted.
    """
    if not record.HasField('cds'):
        raise errors.NotServedError(f'the release states no CDS for {accession}, so it has no c. coordinates')
    if record.cds.start_open or record.cds.end_open:
        raise errors.NotServedError(f'the CDS of {accession} runs off its record, so its c. numbering has no anchor')
    return record.cds


def blocks(exon: bundle_pb2.Exon, strand: bundle_pb2.Strand, where: str) -> list[transcript_pb2.AlignedBlock]:
    """The exon's alignment as ungapped runs, in transcript order, read from its cigar.

    The cigar reads in transcript orientation: `=` and `X` advance both sequences, `I` the transcript alone and `D`
    the genome alone. On the minus strand its first operation lands at the exon's highest genomic base and consumes
    downward.

    Raises:
        ValueError: If the cigar does not consume exactly the exon's transcript and genomic spans.
    """
    runs: list[transcript_pb2.AlignedBlock] = []
    transcript = exon.transcript_start + 1  # n., 1-based
    low, high = exon.genome_start + 1, exon.genome_end_inclusive + 1  # the genomic bases not yet consumed
    run_open = False  # whether the last block can absorb the next aligned operation
    for count, op in _CIGAR_OP.findall(exon.cigar):
        n = int(count)
        if op in '=X':
            genomic = low if strand == bundle_pb2.STRAND_PLUS else high - n + 1
            if run_open:
                last = runs[-1]
                last.length += n
                if strand != bundle_pb2.STRAND_PLUS:
                    last.genomic_start = genomic
            else:
                runs.append(transcript_pb2.AlignedBlock(transcript_start=transcript, genomic_start=genomic, length=n))
            run_open = True
        else:
            run_open = False
        if op in '=XI':
            transcript += n
        if op in '=XD':
            if strand == bundle_pb2.STRAND_PLUS:
                low += n
            else:
                high -= n
    if transcript != exon.transcript_end + 1 or low != high + 1:
        raise ValueError(f'{where}: cigar {exon.cigar} does not consume the exon it aligns')
    return runs


def _sequence(bundle: bundle_pb2.GeneBundle, record: bundle_pb2.Transcript) -> bytes:
    for sequence in bundle.sequences:
        if sequence.digest == record.sequence_digest:
            return sequence.residues
    raise ValueError(f'{bundle.gene.symbol}: the bundle cites sequence {record.sequence_digest} it does not carry')


class CheckedRelease:
    """The pinned release, found whole where it lies: its genome open, and its store opened by the first rpc to read it.

    The interfaces that read the release share one of these, so they share the one open of the store.

    Attributes:
        genome: The opened genome. A read of its bases is a ranged read of one file and loads nothing.
        genome_build: The build the release is on, as a request names it ("GRCh38").
        chromosomes: The accession of each chromosome the genome holds, by its name (`chromosome_accessions`).
    """

    def __init__(
        self,
        genome: genome_mod.Genome,
        *,
        genome_build: str,
        chromosomes: Mapping[str, str],
        builds: stores.Builds,
        open_store: Callable[[stores.Builds], Release],
    ) -> None:
        """Hold the genome, and what opens the store.

        Args:
            genome: The opened genome.
            genome_build: The build the release is on.
            chromosomes: The accession of each chromosome the genome holds, by its name.
            builds: Which build of the store and genome the release is.
            open_store: Opens the store of those builds over the genome (`open_store`). Blocking, for seconds: it
                runs on a worker thread, for the first rpc that reads the store.
        """
        self.genome = genome
        self.genome_build = genome_build
        self.chromosomes = chromosomes
        self._builds = builds
        self._opened = load_once.LoadOnce(reference_load.reported(_WHAT, open_store, named=_named))

    def require_build(self, rpc: str, genome_build: str) -> None:
        """Hold a request to the one build this release is on. Reads no store, so it runs before one is open.

        Raises:
            errors.NotServedError: If it names another.
        """
        if genome_build != self.genome_build:
            raise errors.NotServedError(
                f'{rpc} answers from the pinned RefSeq release on {self.genome_build} only; '
                f'this deployment serves no release on {genome_build}'
            )

    def bases(self, accession: str, start: int, end: int) -> str:
        """The genome's bases of one sequence over a 0-based half-open range. Blocking: one ranged read.

        Raises:
            KeyError: If the genome holds no sequence of that accession.
            errors.ReferenceDataUnavailableError: If the read failed.
        """
        if accession not in self.genome:
            raise KeyError(accession)
        with reference_load.reading(_GENOME, f'{accession}:{start}-{end} in {self.genome.root}'):
            return self.genome.fetch(accession, start, end)

    async def opened(self) -> Release:
        """The release with its store open, opened now if no earlier call opened it.

        Callers that arrive while the store opens wait for that one open.

        Raises:
            errors.ReferenceDataUnavailableError: If the store did not open. The next call opens it again.
        """
        return await self._opened.get(self._builds)


def _named(builds: stores.Builds) -> str:
    """The release as the log names it: the build of its store and of its genome."""
    return f'{builds.refseq38} over {builds.genome38}'


def open_store(
    builds: stores.Builds, *, root: str, genome: genome_mod.Genome, storage_client: storage.Client | None
) -> Release:
    """Open the store of a checked release over its genome, which loads the store's key and interval tables.

    Blocking, for seconds.

    Args:
        builds: Which build of the store and genome the release is.
        root: A resources bucket as `gs://<bucket>`, or a local directory laid out as one.
        genome: The release's opened genome.
        storage_client: The client a `gs://` root reads its files' checksums through; a local root reads none.

    Raises:
        FileNotFoundError: If a file of the store has gone missing since the check.
        ValueError: If the store fails a check the package makes while it loads the tables, or a file has changed
            since the check.
    """
    opened = stores.open_store('refseq-grch38', posixpath.join(root, builds.refseq38), genome, storage_client)
    return Release(opened, genome_build=_GENOME_BUILD, store_path=builds.refseq38, genome_path=builds.genome38)


def check_release(root: str, builds: stores.Builds, *, storage_client: storage.Client | None) -> CheckedRelease:
    """Check that the RefSeq GRCh38 store and genome are whole under `root`, logging how long the check took.

    Opens the genome, which reads its catalogue and holds its blocks file to the catalogue's checksum, and holds the
    store's files to its manifest (`store_check.check_store`). Reads no sequence and loads no table.

    Args:
        root: A resources bucket as `gs://<bucket>`, or a local directory laid out as one.
        builds: Which build of the store and genome to check; `stores.BUILDS` is the one Themis pins.
        storage_client: The client a `gs://` root reads its files' checksums through; a local root reads none.

    Raises:
        ValueError: If the store's manifest or the genome's catalogue is missing from a `gs://` root, either fails a
            check, or the genome describes two of its sequences as one chromosome.
        FileNotFoundError: If either is missing from a local root, or a file that one of them names is missing.
    """
    started = time.monotonic()
    genome_path = posixpath.join(root, builds.genome38)
    store_path = posixpath.join(root, builds.refseq38)
    genome = stores.open_genome(genome_path, storage_client)
    store_check.check_store(store_path, genome, storage_client)
    chromosomes = chromosome_accessions(genome_mod.read_catalogue(genome_path))
    _LOG.info('checked the RefSeq %s release at %s in %.3f s', _GENOME_BUILD, store_path, time.monotonic() - started)
    return CheckedRelease(
        genome,
        genome_build=_GENOME_BUILD,
        chromosomes=chromosomes,
        builds=builds,
        open_store=functools.partial(open_store, root=root, genome=genome, storage_client=storage_client),
    )


def checker(open_resources: Callable[[], resources_mod.Resources]) -> Callable[[], CheckedRelease]:
    """What checks the pinned release in the image's resources on its first call, and answers the same one after.

    Only an interface whose live adapter reads the release calls it, at registration, so a fixture deployment needs
    no bucket. What it answers opens the release's store on the first rpc that reads it.

    Args:
        open_resources: Names the resources bucket and the client it is read through (`resources.opener_from_env`).

    Returns:
        A callable raising `SystemExit` when the bucket is unset or does not hold the pinned builds whole.
    """

    @functools.cache
    def checked() -> CheckedRelease:
        resources = open_resources()
        try:
            return check_release(resources.root, stores.BUILDS, storage_client=resources.storage_client)
        except (FileNotFoundError, ValueError) as e:
            raise SystemExit(f'{resources.root} lacks the pinned RefSeq release: {e}') from e

    return checked
