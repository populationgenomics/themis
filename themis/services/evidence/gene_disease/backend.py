"""The gene_disease interface's port and its adapters.

The live adapter answers from the three gene-disease reference dumps and the HGNC complete set in the
image's resources bucket, held in memory, so a request is a join and reaches no upstream. Its build
checks that the four objects are in the bucket, and a missing one fails the build, which fails the
startup probe. The first `DescribeGene` downloads and parses them (`reference_load`); a load that fails
ends the call as a fault, never as "this gene is not curated".
"""

from __future__ import annotations

import abc
import asyncio
import dataclasses
import datetime
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from typing import override

from google.api_core import exceptions as api_exceptions
from google.cloud import storage

from themis.common import load_once
from themis.evidence.models import evidence_pb2
from themis.rpc import gene_disease_pb2
from themis.services.evidence import errors, fixtures, provenance, reference_load
from themis.services.evidence import resources as resources_mod
from themis.services.evidence.gene_disease import entities as gene_disease
from themis.services.evidence.upstreams import clingen_dosage, clingen_validity, gencc, hgnc, reference_table

_LOG = logging.getLogger(__name__)

_SECTION = 'describe_gene'
SECTIONS = frozenset({_SECTION})

# The tables as the caller of a DescribeGene that could not load them, and the log, read them.
_WHAT = 'the gene-disease reference tables'

# The gene-disease reference dumps the weekly refresh job writes to the resources bucket; loaded once
# per instance, keyed by HGNC id. Raw GenCC TSV + ClinGen CSVs, all under the one dataset prefix the
# bucket's other datasets sit beside.
_DATASET_PREFIX = 'gene-disease'
_GENCC_OBJECT = f'{_DATASET_PREFIX}/gencc/submissions.tsv'
_VALIDITY_OBJECT = f'{_DATASET_PREFIX}/clingen/validity.csv'
_DOSAGE_OBJECT = f'{_DATASET_PREFIX}/clingen/dosage.csv'
_REFRESHED_OBJECTS = (_GENCC_OBJECT, _VALIDITY_OBJECT, _DOSAGE_OBJECT)

# Every deployed environment's bucket must already hold a release before this names it: see
# docs/design/infrastructure.md.
_HGNC_VERSION = '2026-07-07'
_HGNC_OBJECT = f'reference/hgnc/{_HGNC_VERSION}/complete-set.tsv'

_REFERENCE_OBJECTS = (*_REFRESHED_OBJECTS, _HGNC_OBJECT)

# The reference tables read for every gene, as an answer's provenance names them.
_TABLE_SOURCES = (clingen_validity.SOURCE, gencc.SOURCE, clingen_dosage.SOURCE)


class GeneDiseaseBackend(abc.ABC):
    """The gene-disease port: the seeded or composed curations, or `errors.UnknownVariantError`."""

    @abc.abstractmethod
    async def describe_gene(
        self, request: gene_disease_pb2.DescribeGeneRequest
    ) -> gene_disease_pb2.DescribeGeneResponse: ...


class FixtureBackend(GeneDiseaseBackend):
    """In-memory backend answering from a seeded `{HGNC id: curations}` table."""

    def __init__(self, describe_gene: Mapping[str, gene_disease_pb2.DescribeGeneResponse]) -> None:
        self._describe_gene = describe_gene

    @override
    async def describe_gene(
        self, request: gene_disease_pb2.DescribeGeneRequest
    ) -> gene_disease_pb2.DescribeGeneResponse:
        return fixtures.lookup(self._describe_gene, request.hgnc_id, kind='gene_disease')


def fixture_backend_from_json(raw: str | None, *, var_name: str) -> FixtureBackend:
    """Build the offline backend from its fixture var, or `SystemExit`.

    Raises:
        SystemExit: The var is unset or malformed, or a seeded response breaks what the contract
            holds of every answer: it names no gene, or its provenance leaves out the release of a
            reference table.
    """
    seeds = fixtures.sections_from_json(raw, var_name=var_name, sections=SECTIONS)
    seeded = fixtures.table(seeds, _SECTION, gene_disease_pb2.DescribeGeneResponse, var_name=var_name)
    for key, response in seeded.items():
        if not response.gene_symbol.strip():
            raise SystemExit(
                f'{var_name} section {_SECTION!r} entry {key!r} has no gene_symbol; DescribeGene names the '
                'gene of every answer'
            )
        stated = {
            record.source
            for record in response.provenance
            if record.dataset_versions and all(version.strip() for version in record.dataset_versions)
        }
        unstated = [source for source in _TABLE_SOURCES if source not in stated]
        if unstated:
            raise SystemExit(
                f'{var_name} section {_SECTION!r} entry {key!r} states no release of {unstated} in its provenance; '
                'DescribeGene states the release of every reference table, whether or not the table carries the gene'
            )
    return FixtureBackend(seeded)


@dataclasses.dataclass(frozen=True)
class ReferenceTables:
    """What the live adapter answers from, parsed once and keyed by HGNC id.

    The three gene-disease dumps it joins on, and the HGNC complete set that says which gene an id
    names.
    """

    validity: clingen_validity.ClinGenValidity
    dosage: clingen_dosage.ClinGenDosage
    gencc: gencc.GenCC
    hgnc: hgnc.HgncCompleteSet


class LiveBackend(GeneDiseaseBackend):
    """The deployed backend: an in-memory join over the reference tables, loaded by the first call."""

    def __init__(
        self, resources: resources_mod.Resources, load: Callable[[resources_mod.Resources], ReferenceTables]
    ) -> None:
        """Hold the resources, and what loads the tables from them.

        Args:
            resources: The image's resources bucket, which holds the gene-disease dataset and the HGNC set, and
                the client it is read through.
            load: Downloads and parses the tables. Blocking, for seconds: it runs on a worker thread, for the
                first `describe_gene`.
        """
        self._resources = resources
        self._tables = load_once.LoadOnce(reference_load.reported(_WHAT, load, named=_named))

    @classmethod
    async def create(cls, resources: resources_mod.Resources) -> LiveBackend:
        """Check that the reference objects are in the bucket, for a backend that loads them on its first call.

        Args:
            resources: The image's resources bucket and the client it is read through.

        Raises:
            RuntimeError: If a reference object is missing from the bucket.
            ValueError: If the resources are a local directory.
        """
        started = time.monotonic()
        await asyncio.to_thread(_require_reference_objects, resources)
        _LOG.info('found %s in the bucket in %.3f s', _WHAT, time.monotonic() - started)
        return cls(resources, _load_reference_tables)

    @override
    async def describe_gene(
        self, request: gene_disease_pb2.DescribeGeneRequest
    ) -> gene_disease_pb2.DescribeGeneResponse:
        tables = await self._tables.get(self._resources)
        at = provenance.utcnow()
        approved = tables.hgnc.lookup(request.hgnc_id)
        sources = _GeneDiseaseSources(
            validity=tables.validity.lookup(request.hgnc_id),
            harmonised=tables.gencc.lookup(request.hgnc_id),
            dosage=tables.dosage.lookup(request.hgnc_id),
        )
        gene_symbol = _gene_symbol(request.hgnc_id, approved, sources, tables.hgnc.version)
        curated = gene_disease.entities(sources.validity, sources.harmonised)
        raw, stamped = sources.raw_and_provenance(at)
        if approved is not None:
            stamped.insert(0, provenance.provenance(approved, at))

        return gene_disease_pb2.DescribeGeneResponse(
            entities=curated,
            gene_scoped=sources.gene_scoped_signals(),
            coverage=sources.coverage(curated),
            gene_symbol=gene_symbol,
            previous_symbols=approved.previous_symbols if approved is not None else (),
            hgnc=_hgnc_gene(approved) if approved is not None else None,
            raw=provenance.struct(raw),
            provenance=stamped,
        )


def _gene_symbol(
    hgnc_id: str, approved: hgnc.HgncResult | None, sources: _GeneDiseaseSources, hgnc_version: str
) -> str:
    """The symbol of the gene the id names: the one HGNC approves, else the one the tables record.

    The three tables are refreshed weekly and the HGNC set is pinned, so a table can carry a gene
    the set does not hold yet.

    Raises:
        errors.UnknownVariantError: If the id names no gene: the set, at release `hgnc_version`, approves no
            symbol under it and no table carries it.
    """
    if approved is not None:
        return approved.gene_symbol
    recorded = sources.gene_symbol()
    if recorded is None:
        raise errors.UnknownVariantError(
            f'no gene under {hgnc_id}: release {hgnc_version} of the HGNC complete set approves '
            'no symbol for it and no gene-disease reference table carries it. An id HGNC approved after that '
            'release answers this way until a table carries the gene'
        )
    return recorded


def _hgnc_gene(approved: hgnc.HgncResult) -> gene_disease_pb2.HgncGene:
    """What the HGNC complete set records for an approved gene beside its symbols."""
    return gene_disease_pb2.HgncGene(
        name=approved.gene_name,
        alias_symbols=approved.alias_symbols,
        ensembl_gene_id=approved.ensembl_gene_id or '',
        uniprot_ids=approved.uniprot_ids,
        previous_symbols=approved.listed_previous_symbols,
    )


type _Lookup = (
    reference_table.Lookup[clingen_validity.ClinGenValidityResult]
    | reference_table.Lookup[gencc.GenCCResult]
    | reference_table.Lookup[clingen_dosage.ClinGenDosageResult]
)


@dataclasses.dataclass(frozen=True)
class _GeneDiseaseSources:
    """One gene's three reference-table lookups, each holding nothing where its table does not carry the gene.

    Two of the three assert gene-disease validity per entity (ClinGen validity, GenCC) and the third
    carries a gene-level signal (ClinGen dosage), which is the split ``DescribeGeneResponse`` keeps.
    """

    validity: reference_table.Lookup[clingen_validity.ClinGenValidityResult]
    harmonised: reference_table.Lookup[gencc.GenCCResult]
    dosage: reference_table.Lookup[clingen_dosage.ClinGenDosageResult]

    def _lookups(self) -> tuple[_Lookup, _Lookup, _Lookup]:
        """The three lookups, in the order the response names its sources."""
        return (self.validity, self.harmonised, self.dosage)

    def _holding_the_gene(self) -> list[str]:
        """The sources carrying the gene at all, whether or not they assert its validity."""
        return [lookup.source for lookup in self._lookups() if lookup.held is not None]

    def gene_symbol(self) -> str | None:
        """The symbol the first table carrying the gene records for it; None where none carries it."""
        for lookup in self._lookups():
            if lookup.held is not None:
                return lookup.held.gene_symbol
        return None

    def raw_and_provenance(self, at: datetime.datetime) -> tuple[dict[str, object], list[evidence_pb2.Provenance]]:
        """The per-source rows for ``raw``, and one ``Provenance`` per table.

        Every source gets a ``raw`` key and a ``Provenance`` whether or not it carries the gene: a
        null under the key is the source stating it holds nothing, which an absent key would leave
        the caller guessing at, and the ``Provenance`` states the release that holds nothing.
        """
        raw: dict[str, object] = {}
        stamped: list[evidence_pb2.Provenance] = []
        for key, lookup in (
            ('clingen_validity', self.validity),
            ('gencc', self.harmonised),
            ('clingen_dosage', self.dosage),
        ):
            raw[key] = lookup.held.raw if lookup.held is not None else None
            stamped.append(provenance.provenance(lookup, at))
        return raw, stamped

    def gene_scoped_signals(self) -> gene_disease_pb2.GeneScopedSignals:
        """The signals whose sources curate the gene rather than one of its disease entities."""
        signals = gene_disease_pb2.GeneScopedSignals(sources_holding_the_gene=self._holding_the_gene())
        if self.dosage.held is not None:
            signals.haploinsufficiency_score = self.dosage.held.haploinsufficiency_score
        return signals

    def coverage(self, curated: Sequence[gene_disease_pb2.CuratedEntity]) -> gene_disease_pb2.GeneCoverage:
        """Which of the two absences an entity-less gene is in; they are different findings."""
        if curated:
            return gene_disease_pb2.GENE_COVERAGE_CURATED
        if self._holding_the_gene():
            return gene_disease_pb2.GENE_COVERAGE_NO_VALIDITY_ASSERTION
        return gene_disease_pb2.GENE_COVERAGE_ABSENT


def _named(resources: resources_mod.Resources) -> str:
    """The reference objects as the log names them: each object, and where they lie."""
    return f'{", ".join(_REFERENCE_OBJECTS)} in {resources.root}'


def _bucket(resources: resources_mod.Resources) -> storage.Bucket:
    """The bucket the reference objects lie in, read through the image's storage client.

    Raises:
        ValueError: If the resources are a local directory, which this adapter does not read.
    """
    if resources.storage_client is None:
        raise ValueError(f'{resources.root} is no bucket, and the gene-disease reference objects are read from one')
    return resources.storage_client.bucket(resources.root.removeprefix('gs://').rstrip('/'))


def _require_reference_objects(resources: resources_mod.Resources) -> None:
    """Check that every reference object is in the bucket, reading none of them.

    Blocking (google-cloud-storage); the caller offloads it to a thread.

    Raises:
        RuntimeError: If one is missing.
        ValueError: If the resources are a local directory.
    """
    bucket = _bucket(resources)
    for name in _REFERENCE_OBJECTS:
        if bucket.get_blob(name) is None:
            raise RuntimeError(f'gene-disease reference object {name!r} missing from bucket {bucket.name!r}')


def _load_reference_tables(resources: resources_mod.Resources) -> ReferenceTables:
    """Download the reference objects and parse them into the tables.

    Blocking, for seconds, and CPU-bound while it parses: it runs on a worker thread.

    Raises:
        RuntimeError: If a reference object is missing from the bucket.
        ValueError: If a reference object has an unexpected shape, or carries a gene under a blank symbol.
    """
    blobs = _download_reference_blobs(_bucket(resources))
    return ReferenceTables(
        validity=clingen_validity.ClinGenValidity.from_bytes(blobs[_VALIDITY_OBJECT]),
        dosage=clingen_dosage.ClinGenDosage.from_bytes(blobs[_DOSAGE_OBJECT]),
        gencc=gencc.GenCC.from_bytes(blobs[_GENCC_OBJECT]),
        hgnc=hgnc.HgncCompleteSet.from_bytes(blobs[_HGNC_OBJECT], version=_HGNC_VERSION),
    )


def _download_reference_blobs(bucket: storage.Bucket) -> dict[str, bytes]:
    """Fetch the reference objects from the bucket, failing loud on a missing one. Blocking (google-cloud-storage)."""
    blobs: dict[str, bytes] = {}
    for name in _REFERENCE_OBJECTS:
        try:
            blobs[name] = bucket.blob(name).download_as_bytes()
        except api_exceptions.NotFound as e:
            raise RuntimeError(f'gene-disease reference object {name!r} missing from bucket {bucket.name!r}') from e
    return blobs
