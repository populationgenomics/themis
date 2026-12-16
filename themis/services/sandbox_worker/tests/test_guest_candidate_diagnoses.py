"""The guest's candidate-diagnoses helper: a record in, the record with its ids and facts out.

Every behaviour test drives ``fill`` as a session does. The family's tables are Parquet files served through the
worker's file channel and read through the guest's SQL engine (``served_files``), and the rpcs go through the
real hatch to the evidence service's own servicers (``evidence_hatch``), over the answers a test seeds: those of
``GeneDisease.DescribeGene``, and the exon tables that ``Transcript.GetStructureFromRelease`` answers with.

The tables hold the columns the helper reads and no other, each with the type the annotation pipeline's column
contract gives it (``annotation_tables_fixture``), so a read of any other column fails every test here. The PanelApp
Australia snapshot is written by the refresh job's own crawl and writer.

Every family, sample, gene, variant and answer is invented, and so is the predictor policy of every test that is
about a predictor's score.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import pathlib
import re
import subprocess
import tempfile
import threading
from collections.abc import Collection, Iterator, Mapping, Sequence
from typing import cast, override

import httpx2
import protovalidate
import pytest

from buf.validate import validate_pb2
from themis.evidence.models import evidence_pb2
from themis.reference_data import panelapp_australia_snapshot
from themis.rpc import gene_disease_pb2, transcript_pb2
from themis.services.evidence import errors
from themis.services.evidence.gene_disease import backend as gene_disease_backend
from themis.services.evidence.gene_disease.refresh.panelapp_australia import crawl, declared, publish
from themis.services.evidence.gene_disease.refresh.panelapp_australia import tables as panelapp_tables
from themis.services.evidence.gene_disease.tests import fake_panelapp
from themis.services.evidence.transcript import backend as transcript_backend
from themis.services.evidence.upstreams import clingen_validity, gencc, hgnc
from themis.services.evidence.upstreams import vep as vep_upstream
from themis.services.sandbox_worker.guest import candidate_diagnoses, sql, widgets
from themis.services.sandbox_worker.tests import (
    annotation_tables_fixture,
    candidate_gene_view_examples,
    evidence_hatch,
    served_files,
)
from themis.svcv4 import predictor_policy
from themis.widgets import asset
from themis.widgets.models import candidate_diagnoses_pb2, transcript_map_pb2

Record = candidate_diagnoses_pb2.CandidateDiagnoses
Gap = Record.Gap
Zygosity = Record.Variant.Zygosity
Origin = Record.Variant.Origin
Phase = Record.CandidateDiagnosis.Phase

_REVEL = Record.PredictorScore.PREDICTOR_REVEL
_ALPHAMISSENSE = Record.PredictorScore.PREDICTOR_ALPHAMISSENSE
_ALPHAMISSENSE_ISOFORM = Record.PredictorScore.PREDICTOR_ALPHAMISSENSE_ISOFORM
_ALPHAMISSENSE_MAX = Record.PredictorScore.PREDICTOR_ALPHAMISSENSE_MAX
_SPLICEAI_MAX = Record.PredictorScore.PREDICTOR_SPLICEAI_MAX

_FAMILY = 'FAM-0417'
_FILE_SET = 'fs-1'
_FATHER, _MOTHER, _CHILD = 'S-0101', 'S-0102', 'S-0103'
_TRIO = (_FATHER, _MOTHER, _CHILD)
_REFERENCE_CALL = {'gt': '0/0', 'carries': False, 'zygosity': 'hom_ref'}
_VARIANT_BLOCKS = (
    Gap.BLOCK_CALLS,
    Gap.BLOCK_ANNOTATION,
    Gap.BLOCK_POPULATION,
    Gap.BLOCK_SCORES,
    Gap.BLOCK_CLINVAR,
)


def _named(column: candidate_diagnoses.Column) -> str:
    return f'{column.table}.{".".join(column.path)}'


def _declared_type(table: panelapp_tables.Table, path: Sequence[str]) -> str:
    """The engine's type of the value at ``path`` in a table of the snapshot, as the refresh job declares it."""
    fields = table.columns
    for step in path[:-1]:
        inner = next(field for field in fields if field.name == step).type
        assert isinstance(inner, declared.Struct)
        fields = inner.fields
    return declared.sql_type(next(field for field in fields if field.name == path[-1]).type)


@pytest.mark.parametrize('column', candidate_diagnoses.PANELAPP_COLUMNS, ids=_named)
def test_a_column_the_helper_reads_of_the_panelapp_snapshot_is_one_the_refresh_job_declares(
    column: candidate_diagnoses.Column,
) -> None:
    assert column.table == f'{sql.PANELAPP_AUSTRALIA_SCHEMA}.{panelapp_tables.ENTRIES.name}'
    assert _declared_type(panelapp_tables.ENTRIES, column.path).lower() == candidate_diagnoses.ENGINE_TYPE[column.type]


def test_the_module_docstring_states_the_time_the_helper_gives_the_services() -> None:
    assert candidate_diagnoses.__doc__ is not None
    genes, maps = candidate_diagnoses.GENE_LOOKUPS_BUDGET_S, candidate_diagnoses.TRANSCRIPT_MAP_LOOKUPS_BUDGET_S
    stated = (
        f'calls of one ``fill`` have {genes:g} seconds between them, and the\n'
        f'  ``Transcript.GetStructureFromRelease`` calls have the {maps:g} seconds after those. Each rpc is given what '
        f'is left of\n  its {candidate_diagnoses.RPC_TIMEOUT_S:g} seconds as its time limit.'
    )
    assert stated in candidate_diagnoses.__doc__


def test_the_validity_sources_the_helper_names_are_those_the_evidence_service_answers_under() -> None:
    """The helper cannot import the service. Under another name a source's release would be looked for in vain."""
    assert set(candidate_diagnoses._VALIDITY_SOURCES) == {clingen_validity.SOURCE, gencc.SOURCE}


def test_the_hgnc_source_the_helper_names_is_the_one_the_evidence_service_answers_under() -> None:
    """Under another name the set's release would be looked for in vain."""
    assert candidate_diagnoses._HGNC_SOURCE == hgnc.SOURCE


def test_the_chromosome_lengths_that_the_helper_gives_are_those_of_the_records_rule() -> None:
    """The rule is hand-written CEL, which no generator reads the helper's table into."""
    options = Record.Variant.DESCRIPTOR.GetOptions()
    rules = options.Extensions[validate_pb2.message].cel  # type: ignore[index] — the descriptor IS the handle
    [rule] = [rule for rule in rules if rule.id == 'variant.last_base_within_chromosome']
    in_the_rule = {name: int(length) for name, length in re.findall(r"'(chr[0-9XYM]+)': ([0-9]+)", rule.expression)}

    assert len(in_the_rule) == 25
    assert dict(candidate_diagnoses.GRCH38_CHROMOSOME_LENGTHS) == in_the_rule


def test_the_record_has_a_confidence_for_each_level_that_a_snapshot_can_hold_and_no_other() -> None:
    levels = candidate_diagnoses._CONFIDENCE_LEVELS
    assert set(levels) == set(panelapp_australia_snapshot.CONFIDENCE_LEVELS)
    assert sorted(levels.values()) == sorted(
        set(Record.PanelEntry.Confidence.values()) - {Record.PanelEntry.CONFIDENCE_UNSPECIFIED}
    )


class _GeneDiseaseThatFails(gene_disease_backend.GeneDiseaseBackend):
    """A backend whose every answer the servicer reports as FAILED_PRECONDITION, a status no caller retries."""

    @override
    async def describe_gene(
        self, request: gene_disease_pb2.DescribeGeneRequest
    ) -> gene_disease_pb2.DescribeGeneResponse:
        raise errors.InconsistentSourcesError(f'a scripted failure for {request.hgnc_id}')


class _GeneDiseaseWithoutTheGene(gene_disease_backend.GeneDiseaseBackend):
    """A backend that holds no gene: the servicer reports every answer as NOT_FOUND, with the test's text."""

    def __init__(self, text: str) -> None:
        self._text = text

    @override
    async def describe_gene(
        self, request: gene_disease_pb2.DescribeGeneRequest
    ) -> gene_disease_pb2.DescribeGeneResponse:
        raise errors.UnknownVariantError(self._text)


class _GeneDiseaseOutOfTime(gene_disease_backend.GeneDiseaseBackend):
    """A backend whose every answer the servicer reports as DEADLINE_EXCEEDED, which the retry does not reissue."""

    @override
    async def describe_gene(
        self, request: gene_disease_pb2.DescribeGeneRequest
    ) -> gene_disease_pb2.DescribeGeneResponse:
        raise TimeoutError(f'a scripted timeout for {request.hgnc_id}')


class _GeneDisease(gene_disease_backend.GeneDiseaseBackend):
    """The service's fixture backend over a test's answers, which records every request.

    Attributes:
        requests: Each request as the servicer passed it on.
        asked: The ``hgnc_id`` of each request.
    """

    def __init__(self, answers: Mapping[str, gene_disease_pb2.DescribeGeneResponse]) -> None:
        self._seeded = gene_disease_backend.FixtureBackend(answers)
        self.requests: list[gene_disease_pb2.DescribeGeneRequest] = []
        self.asked: list[str] = []

    @override
    async def describe_gene(
        self, request: gene_disease_pb2.DescribeGeneRequest
    ) -> gene_disease_pb2.DescribeGeneResponse:
        self.requests.append(request)
        self.asked.append(request.hgnc_id)
        return await self._seeded.describe_gene(request)


class _Transcripts(transcript_backend.TranscriptBackend):
    """The service's fixture backend over the exon tables a test seeds, which records every request.

    Attributes:
        asked: The transcript of each request for an exon table of the release.
    """

    def __init__(self, tables: Sequence[transcript_pb2.GetStructureResponse] = ()) -> None:
        self._seeded = transcript_backend.FixtureBackend(
            {}, {f'{table.transcript}:{table.genome_build}': table for table in tables}, {}
        )
        self.asked: list[str] = []

    @override
    async def get_structure(self, request: transcript_pb2.GetStructureRequest) -> transcript_pb2.GetStructureResponse:
        return await self._seeded.get_structure(request)

    @override
    async def get_structure_from_release(
        self, request: transcript_pb2.GetStructureRequest
    ) -> transcript_pb2.GetStructureResponse:
        self.asked.append(request.transcript)
        return await self._seeded.get_structure_from_release(request)

    @override
    async def assess_exon_relevance(
        self, request: transcript_pb2.AssessExonRelevanceRequest
    ) -> transcript_pb2.AssessExonRelevanceResponse:
        return await self._seeded.assess_exon_relevance(request)


class _Session:
    """The files of one session and the services, as a test sets them up before it calls ``fill``."""

    def __init__(self, scratch: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.files: dict[str, bytes] = {}
        self._scratch = scratch
        self._monkeypatch = monkeypatch

    def put_set(
        self,
        variants: Sequence[Mapping[str, object]] = (),
        *,
        transcripts: Sequence[Mapping[str, object]] = (),
        sv: Sequence[Mapping[str, object]] | None = None,
        members: Sequence[str] = _TRIO,
        not_sequenced: Sequence[str] = (),
        file_set: str = _FILE_SET,
        without: Collection[str] = (),
        added: Mapping[str, str] | None = None,
        retyped: Mapping[str, str] | None = None,
        omitted_columns: Sequence[str] = (),
        source_versions: Sequence[tuple[str, str, str]] = (),
        gnomad_joint_archive: str = 'joint-archive.zip',
        joined_files: Sequence[tuple[str, str]] = annotation_tables_fixture.JOINED_FILES,
        schema_version: str = annotation_tables_fixture.TABLES_VERSION,
    ) -> None:
        """Put a set of the family's annotation tables among the session's files.

        Args:
            variants: The rows of ``variants``.
            transcripts: The rows of ``transcripts``.
            sv: The rows of ``sv``; ``None`` for a set without the table.
            members: The sample name of each sequenced member.
            not_sequenced: The sample name of each member of the pedigree without a column.
            file_set: The set's id.
            without: The columns that the files lack.
            added: Columns of ``variants`` that the helper does not read, each with the engine's name for its type.
            retyped: Columns of ``variants`` that the file holds with another type than the column contract gives
                them, each with the engine's name for that type.
            omitted_columns: The columns of ``variants`` that the manifest lists as left out.
            source_versions: The versions that the manifest says the annotation pinned.
            gnomad_joint_archive: The file name the manifest gives the archive of gnomAD's joint values.
            joined_files: The files that the manifest lists as joined, each a source and a file name.
            schema_version: The tables' version in the manifest.
        """
        rows = {'variants': variants, 'transcripts': transcripts, **({} if sv is None else {'sv': sv})}
        files = {
            f'{table}.parquet': annotation_tables_fixture.parquet(
                table,
                of_table,
                pathlib.Path(tempfile.mkdtemp(dir=self._scratch)),
                members=members,
                without=without,
                added=added if table == 'variants' else None,
                retyped=retyped if table == 'variants' else None,
            )
            for table, of_table in rows.items()
        }
        files['manifest.json'] = annotation_tables_fixture.manifest(
            members=members,
            tables=list(rows),
            source_versions=source_versions,
            gnomad_joint_archive=gnomad_joint_archive,
            joined_files=joined_files,
            omitted_columns=omitted_columns,
            schema_version=schema_version,
            not_sequenced=not_sequenced,
        )
        self.files.update(annotation_tables_fixture.guest_files(family_id=_FAMILY, file_set_id=file_set, files=files))

    def put_snapshot(
        self, panels: Sequence[dict[str, object]], *, crawled_at: str, level_in_the_files: str | None = None
    ) -> None:
        """Put a snapshot of PanelApp Australia among the session's files, as the refresh job writes these panels.

        Args:
            panels: The panels as PanelApp serves them.
            crawled_at: The time of the crawl in the snapshot's manifest.
            level_in_the_files: A confidence level that every entry holds in the files in place of the one crawled:
                what a job that did not hold the levels to PanelApp's four could write. ``None`` writes the levels
                as crawled.
        """
        # PanelApp answers the reviews of every gene entry: here each has none.
        without_reviews: dict[tuple[int, str], list[list[dict[str, object]]]] = {}
        for panel in panels:
            for gene in cast('list[dict[str, object]]', panel['genes']):
                gene_data = cast('dict[str, object]', gene['gene_data'])
                without_reviews[cast('int', panel['id']), cast('str', gene_data['hgnc_id'])] = [[]]
        api = fake_panelapp.FakePanelApp(panels, without_reviews)

        async def crawled() -> crawl.Snapshot:
            async with httpx2.AsyncClient(transport=httpx2.MockTransport(api.handle)) as client:
                return await crawl.crawl(client)

        snapshot = asyncio.run(crawled())
        entries = snapshot.entries
        if level_in_the_files is not None:
            entries = [{**entry, 'confidence_level': level_in_the_files} for entry in entries]
        directory = pathlib.Path(tempfile.mkdtemp(dir=self._scratch))
        for table, rows in ((panelapp_tables.PANELS, snapshot.panels), (panelapp_tables.ENTRIES, entries)):
            file = publish.write_parquet(table, rows, directory)
            self.files[panelapp_australia_snapshot.guest_path(file.name)] = file.read_bytes()
        manifest = panelapp_australia_snapshot.guest_path(panelapp_australia_snapshot.MANIFEST_FILE_NAME)
        self.files[manifest] = json.dumps({'crawled_at': crawled_at}).encode()

    @contextlib.contextmanager
    def serving(
        self,
        *,
        gene_disease: gene_disease_backend.GeneDiseaseBackend | None = None,
        transcripts: transcript_backend.TranscriptBackend | None = None,
    ) -> Iterator[None]:
        """Serve the files and the two services for the block; a service that is not given answers nothing."""
        with (
            served_files.serving(self.files) as served,
            evidence_hatch.serving(
                _GeneDisease({}) if gene_disease is None else gene_disease,
                _Transcripts() if transcripts is None else transcripts,
            ) as socket,
        ):
            self._monkeypatch.setattr(sql, 'FILES_PORT', served.port)
            self._monkeypatch.setenv('POSTERN_HATCH', socket)
            yield

    def fill(
        self,
        record: Record,
        *,
        gene_disease: gene_disease_backend.GeneDiseaseBackend | None = None,
        transcripts: transcript_backend.TranscriptBackend | None = None,
        tables: str | None = None,
    ) -> Record:
        with self.serving(gene_disease=gene_disease, transcripts=transcripts):
            return candidate_diagnoses.fill(record, tables=tables)

    def fill_under(self, policy: predictor_policy.Policy, record: Record) -> Record:
        """``fill`` under a test's predictor policy, for a test whose expectation depends on the predictor selected.

        ``fill`` itself takes no policy: it reads the packaged one, which is data that changes apart from the helper.
        """
        with self.serving():
            return candidate_diagnoses._fill(record, tables=None, cache_dir=None, policy=policy)

    def without_manifest_key(self, key: str) -> None:
        """Take one key out of the manifest of the set that ``put_set`` put under its default id."""
        path = f'/data/{_FAMILY}/annotation-tables-{_FILE_SET}/manifest.json'
        manifest = json.loads(self.files[path])
        del manifest[key]
        self.files[path] = json.dumps(manifest).encode()


@pytest.fixture
def session(
    tmp_path: pathlib.Path, httpfs_extension: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[_Session]:
    """A session whose process opens an SQL engine of its own, with its directories under ``tmp_path``."""
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    monkeypatch.setattr(sql, 'SPILL_DIRECTORY', tmp_path / 'spill')
    monkeypatch.setattr(sql, 'ENGINE_LOCK_DIRECTORY', workspace)
    monkeypatch.setattr(sql, 'HTTPFS_EXTENSION', httpfs_extension)
    engine = sql._ProcessEngine()
    monkeypatch.setattr(sql, '_ENGINE', engine)
    yield _Session(scratch, monkeypatch)
    if engine._opened is not None:
        engine._opened.engine.close()
        os.close(engine._opened.lock)


def _row(
    variant_id: str,
    *,
    members: Sequence[str] = _TRIO,
    calls: Mapping[str, Mapping[str, object]] | None = None,
    **values: object,
) -> dict[str, object]:
    """A row of ``variants`` for the allele ``variant_id``.

    Args:
        variant_id: The allele, as the tables name it.
        members: The members with a column. Each is called as reference where ``calls`` holds nothing else.
        calls: A member's call, by the member's sample name.
        **values: The row's other columns.
    """
    chrom, pos, ref, alt = variant_id.split('-')
    return {
        'chrom': chrom,
        'pos': int(pos),
        'ref': ref,
        'alt': alt,
        'variant_id': variant_id,
        **dict.fromkeys(members, _REFERENCE_CALL),
        **({} if calls is None else calls),
        **values,
    }


def _gene(hgnc_id: int, symbol: str, **values: object) -> dict[str, object]:
    """An entry of a row's ``genes`` with a MANE Select transcript on which the allele is a missense change."""
    return {
        'hgnc_id': hgnc_id,
        'gene_symbol': symbol,
        'mane_select_transcript_id': 'NM_999901.1',
        'mane_select_consequence': 'missense_variant',
        'mane_select_hgvsc': 'NM_999901.1:c.401C>T',
        'mane_select_hgvsp': 'NP_999901.1:p.(Ser134Leu)',
        **values,
    }


def _snv(
    pos: int = 1234567,
    *,
    chrom: str = 'chr2',
    ref: str = 'C',
    alt: str = 'T',
    id: str = '',  # noqa: A002 - the field's name
    reads_checked: bool = False,
    zygosity: Record.Variant.Zygosity = Zygosity.ZYGOSITY_HETEROZYGOUS,
    origin: Record.Variant.Origin = Origin.ORIGIN_UNKNOWN,
) -> Record.Variant:
    """A sequence variant; ``chr2-1234567-C-T``, heterozygous and of unknown origin, where nothing else is given."""
    return Record.Variant(
        chrom=chrom,
        pos=pos,
        ref=ref,
        alt=alt,
        zygosity=zygosity,
        origin=origin,
        id=id,
        reads_checked=reads_checked,
    )


def _deletion() -> Record.Variant:
    return Record.Variant(
        chrom='chr10',
        pos=5000001,
        ref='N',
        alt='<DEL>',
        end=5012000,
        zygosity=Zygosity.ZYGOSITY_HETEROZYGOUS,
        origin=Origin.ORIGIN_UNKNOWN,
    )


def _disomy() -> Record.Variant:
    """A maternal disomy of the whole of chr2, the chromosome of the variants that ``_snv`` gives."""
    return Record.Variant(
        chrom='chr2',
        pos=1,
        ref='N',
        alt='<UPD>',
        end=242193529,
        parent_of_origin=Record.Variant.PARENT_OF_ORIGIN_MATERNAL,
    )


def _diagnosis(
    *variants: Record.Variant,
    hgnc_id: str = '',
    id: str = '',  # noqa: A002 - the field's name
    disease: str = 'Invented syndrome',
    ontology_id: str = '',
    inheritance: Record.CandidateDiagnosis.Inheritance = Record.CandidateDiagnosis.INHERITANCE_AUTOSOMAL_DOMINANT,
    phase: Record.CandidateDiagnosis.Phase = Record.CandidateDiagnosis.PHASE_UNSPECIFIED,
) -> Record.CandidateDiagnosis:
    """A diagnosis of these variants, dominant and of no gene where nothing else is given."""
    return Record.CandidateDiagnosis(
        variants=variants,
        hgnc_id=hgnc_id,
        id=id,
        disease=disease,
        ontology_id=ontology_id,
        inheritance=inheritance,
        phase=phase,
    )


def _policy(
    directory: pathlib.Path, *, default: str, genes: Mapping[str, str] | None = None
) -> predictor_policy.Policy:
    """A predictor policy that selects ``default`` for every gene but ``genes``, each named by its HGNC id."""
    described = {'rationale': 'Chosen for a test.', 'source': 'A test.'}
    entries = [
        {'hgnc_id': hgnc_id, 'symbol': f'GENE{position}', 'predictor': predictor, **described}
        for position, (hgnc_id, predictor) in enumerate(({} if genes is None else genes).items())
    ]
    file = pathlib.Path(tempfile.mkdtemp(dir=directory)) / 'predictor_policy.json'
    file.write_text(
        json.dumps({'version': '2026-01-01', 'default': {'predictor': default, **described}, 'genes': entries}),
        'utf-8',
    )
    return predictor_policy.load_policy(file)


def _record(*entries: Record.Entry | Record.CandidateDiagnosis) -> Record:
    """A record with these entries; a diagnosis stands for an entry that holds it alone."""
    return Record(
        outcome=Record.OUTCOME_POSSIBLE_CANDIDATE,
        ranked=[entry if isinstance(entry, Record.Entry) else Record.Entry(diagnoses=[entry]) for entry in entries],
    )


def _variant(filled: Record) -> Record.Variant:
    return filled.ranked[0].diagnoses[0].variants[0]


def _facts(filled: Record) -> Record.VariantFacts:
    """The facts of the record's first variant: the only one of a record of one variant."""
    return _variant(filled).facts


def _all_facts(filled: Record) -> list[Record.VariantFacts]:
    """The facts of every variant of the record, in the record's order."""
    return [variant.facts for entry in filled.ranked for diagnosis in entry.diagnoses for variant in diagnosis.variants]


def _releases(*, clingen: str = '2026-11-30', gencc: str = '2026-11-28') -> list[evidence_pb2.Provenance]:
    """The provenance of an answer of ``DescribeGene``: the release of each source of validity curations."""
    return [
        evidence_pb2.Provenance(source='ClinGen Gene Validity', dataset_versions=[clingen]),
        evidence_pb2.Provenance(source='GenCC', dataset_versions=[gencc]),
    ]


def _curated(
    mondo_id: str = 'MONDO:9999901',
    *,
    source: str = 'GenCC',
    classification: str = 'Supportive',
    disease_label: str = 'Invented syndrome',
    inheritance_term: str = 'Autosomal dominant',
    assertions: Sequence[gene_disease_pb2.ValidityAssertion] | None = None,
) -> gene_disease_pb2.CuratedEntity:
    """A curation of ``Invented syndrome``; GenCC's and dominant where nothing else is given.

    It holds ``assertions``. Without them it is GenCC's and holds one assertion of ``classification`` with the
    submitter and the date that a row of GenCC states.

    Raises:
        ValueError: For a curation of another source without ``assertions``: only GenCC's assertions name a
            submitter.
    """
    if assertions is None:
        if source != 'GenCC':
            raise ValueError(f'a curation of {source} states its assertions: the default assertion is one of GenCC')
        assertions = [
            gene_disease_pb2.ValidityAssertion(
                submitter='Invented Submitter A', validity_classification=classification, assertion_date='2021-09-14'
            )
        ]
    return gene_disease_pb2.CuratedEntity(
        source=source,
        disease_label=disease_label,
        mondo_id=mondo_id,
        inheritance_term=inheritance_term,
        assertions=assertions,
    )


def _gene_answer(
    symbol: str, entities: Sequence[gene_disease_pb2.CuratedEntity], *, version: str = '2026-11-30'
) -> gene_disease_pb2.DescribeGeneResponse:
    """An answer of ``DescribeGene`` with these curations, whose release of ClinGen's curations is ``version``."""
    return gene_disease_pb2.DescribeGeneResponse(
        gene_symbol=symbol, entities=entities, provenance=_releases(clingen=version)
    )


def test_a_heterozygous_variant_of_a_trio_has_every_block_filled_from_its_source(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [
            {
                'chrom': 'chr2',
                'pos': 1234567,
                'ref': 'C',
                'alt': 'T',
                'variant_id': 'chr2-1234567-C-T',
                'hgvsg': 'NC_000002.12:g.1234567C>T',
                'genes': [
                    {
                        'hgnc_id': 99901,
                        'gene_symbol': 'TSTA',
                        'mane_select_transcript_id': 'NM_999901.1',
                        'mane_select_consequence': 'missense_variant',
                        'mane_select_hgvsc': 'NM_999901.1:c.401C>T',
                        'mane_select_hgvsp': 'NP_999901.1:p.(Ser134Leu)',
                    }
                ],
                'gnomad_joint_ac': 5,
                'gnomad_joint_hom': 1,
                # A power of two, which the tables' 32-bit column holds exactly.
                'gnomad_joint_af': 0.000003814697265625,
                'gnomad_genomes_ac': 2,
                'gnomad_genomes_an': 152000,
                'gnomad_genomes_hom': 0,
                'gnomad_exomes_ac': 3,
                'gnomad_exomes_an': 1460000,
                'gnomad_exomes_hom': 1,
                'gnomad_genomes_groups': {'afr': {'ac': 2, 'an': 41000, 'hom': 0}},
                'gnomad_exomes_groups': {
                    'afr': {'ac': 1, 'an': 33000, 'hom': 0},
                    'nfe': {'ac': 2, 'an': 1100000, 'hom': 1},
                },
                'revel': 0.71,
                'alphamissense_max': 0.62,
                'spliceai_max': 0.04,
                # Each constraint value is a sum of powers of two, which the tables' 32-bit columns hold exactly.
                'genomic_constraint_z': 2.75,
                'clinvar_accession': 'VCV000999901',
                'clinvar_classification': 'Uncertain significance',
                'clinvar_stars': 1,
                'clinvar_conditions': ['Invented syndrome', 'not provided'],
                _FATHER: {'gt': '0/0', 'carries': False, 'zygosity': 'hom_ref', 'gq': 60, 'dp': 31, 'ad_alt': 0},
                _MOTHER: {'gt': '0/1', 'carries': True, 'zygosity': 'het', 'gq': 99, 'dp': 28, 'ad_alt': 13},
                _CHILD: {'gt': '0/1', 'carries': True, 'zygosity': 'het', 'gq': 98, 'dp': 35, 'ad_alt': 17},
            }
        ],
        transcripts=[
            _on_refseq(consequences=['missense_variant', 'splice_region_variant']),
            _on_ensembl(
                alphamissense_pathogenicity=0.95,
                alphamissense_is_isoform=False,
                mcr_oe=0.375,
                mcr_high_coverage=True,
                mpc=1.5,
            ),
        ],
        source_versions=[
            ('Ensembl', 'GeneModels', '115'),
            ('RefSeq', 'GeneModels', '228'),
            ('gnomad', 'SmallVariant', '4.1'),
            ('gnomad-exome', 'SmallVariant', '4.1'),
            ('REVEL', 'SmallVariant', '20200205'),
            ('alphaMissense', 'SmallVariant', '20230919'),
            ('spliceAI', 'SmallVariant', '2.0_filtered'),
            ('clinvar', 'SmallVariant', '20260928'),
        ],
        gnomad_joint_archive='gnomad-joint-test.zip',
        joined_files=[
            ('mcr', 'regional-missense-test.tsv'),
            ('mpc', 'mpc-test.tsv.bgz'),
            ('genomic_constraint', 'genomic-constraint-test.txt.gz'),
        ],
        schema_version='0.5.1',
    )

    record = _record(_diagnosis(_snv(1234567, chrom='chr2', ref='C', alt='T'), hgnc_id='HGNC:99901'))
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, record)

    assert _facts(filled) == Record.VariantFacts(
        calls=[
            Record.MemberCall(
                sample_id='S-0101',
                genotype='0/0',
                carries=False,
                zygosity=Record.MemberCall.ZYGOSITY_HOM_REF,
                depth=31,
                alt_reads=0,
                genotype_quality=60,
            ),
            Record.MemberCall(
                sample_id='S-0102',
                genotype='0/1',
                carries=True,
                zygosity=Record.MemberCall.ZYGOSITY_HET,
                depth=28,
                alt_reads=13,
                genotype_quality=99,
            ),
            Record.MemberCall(
                sample_id='S-0103',
                genotype='0/1',
                carries=True,
                zygosity=Record.MemberCall.ZYGOSITY_HET,
                depth=35,
                alt_reads=17,
                genotype_quality=98,
            ),
        ],
        calls_source=Record.Source(name='variants', versions=['annotation tables: 0.5.1']),
        annotation=Record.Annotation(
            transcript='NM_999901.1',
            mane_select=True,
            hgvs_c='NM_999901.1:c.401C>T',
            hgvs_p='NP_999901.1:p.(Ser134Leu)',
            hgvs_g='NC_000002.12:g.1234567C>T',
            consequences=['missense_variant', 'splice_region_variant'],
            gene_symbol='TSTA',
            source=Record.Source(
                name='variants, transcripts', versions=['Ensembl GeneModels: 115', 'RefSeq GeneModels: 228']
            ),
        ),
        population=Record.Population(
            joint=Record.JointCounts(allele_count=5, homozygotes=1, frequency=0.000003814697265625),
            exomes=Record.CallsetCounts(
                allele_count=3,
                allele_number=1460000,
                homozygotes=1,
                by_ancestry=[
                    Record.AncestryCount(group='afr', allele_count=1, allele_number=33000, homozygotes=0),
                    Record.AncestryCount(group='nfe', allele_count=2, allele_number=1100000, homozygotes=1),
                ],
            ),
            genomes=Record.CallsetCounts(
                allele_count=2,
                allele_number=152000,
                homozygotes=0,
                by_ancestry=[Record.AncestryCount(group='afr', allele_count=2, allele_number=41000, homozygotes=0)],
            ),
            source=Record.Source(
                name='variants',
                versions=[
                    'gnomAD joint archive: file gnomad-joint-test.zip',
                    'gnomad SmallVariant: 4.1',
                    'gnomad-exome SmallVariant: 4.1',
                ],
            ),
        ),
        scores=[
            Record.PredictorScore(
                predictor=_ALPHAMISSENSE,
                score=0.95,
                policy_pick=True,
                points='2.0',
                source=Record.Source(name='transcripts', versions=['alphaMissense SmallVariant: 20230919']),
            ),
            Record.PredictorScore(
                predictor=_REVEL,
                score=0.71,
                source=Record.Source(name='variants', versions=['REVEL SmallVariant: 20200205']),
            ),
            Record.PredictorScore(
                predictor=_ALPHAMISSENSE_MAX,
                score=0.62,
                source=Record.Source(name='variants', versions=['alphaMissense SmallVariant: 20230919']),
            ),
            Record.PredictorScore(
                predictor=_SPLICEAI_MAX,
                score=0.04,
                source=Record.Source(name='variants', versions=['spliceAI SmallVariant: 2.0_filtered']),
            ),
        ],
        clinvar=Record.ClinVar(
            variation_id='VCV000999901',
            classification='Uncertain significance',
            review_stars=1,
            conditions=['Invented syndrome', 'not provided'],
            source=Record.Source(name='variants', versions=['clinvar SmallVariant: 20260928']),
        ),
        constraint=Record.Constraint(
            regional_missense=Record.Constraint.RegionalMissense(observed_expected=0.375, high_coverage=True),
            mpc=1.5,
            genomic_z=2.75,
            source=Record.Source(
                name='variants, transcripts',
                versions=[
                    'genomic_constraint: file genomic-constraint-test.txt.gz',
                    'mcr: file regional-missense-test.tsv',
                    'mpc: file mpc-test.tsv.bgz',
                ],
            ),
        ),
    )


_GENOMIC = 'NC_000002.12:g.1234567C>T'


def _missense_row(hgnc_id: int = 99901, **values: object) -> dict[str, object]:
    """The row of ``chr2-1234567-C-T`` as a missense change on the MANE Select transcript of one gene."""
    return {**_row('chr2-1234567-C-T'), 'hgvsg': _GENOMIC, 'genes': [_gene(hgnc_id, 'TSTA')], **values}


def test_every_entry_of_a_source_is_the_name_of_a_dataset_and_then_what_its_source_states_of_it(
    session: _Session,
) -> None:
    """A version, the name of a file, the time of a crawl, and a dataset whose source states no version."""
    session.put_set(
        [_row('chr2-1234567-C-T', gnomad_joint_ac=5)],
        source_versions=[('gnomad', 'SmallVariant', '4.1')],
        gnomad_joint_archive='gnomad-joint-test.zip',
        schema_version='0.5.1',
    )
    session.put_snapshot(
        [
            fake_panelapp.panel(
                7,
                'Alpha disorders',
                genes=[_panel_entry('TSTA', 'HGNC:99901', confidence_level='3', mode_of_inheritance='Other')],
            )
        ],
        crawled_at='2026-11-16T01:42:00Z',
    )
    answer = gene_disease_pb2.DescribeGeneResponse(
        gene_symbol='TSTA', provenance=_releases(clingen='2026-11-30', gencc='2026-11-28')
    )
    gene_disease = _GeneDisease({'HGNC:99901': answer})

    filled = session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)

    assert {
        'calls': list(_facts(filled).calls_source.versions),
        'population': list(_facts(filled).population.source.versions),
        'validity': list(_gene_facts(filled).validity_source.versions),
        'panels': list(_gene_facts(filled).panels_source.versions),
    } == {
        'calls': ['annotation tables: 0.5.1'],
        'population': [
            'gnomAD joint archive: file gnomad-joint-test.zip',
            'gnomad SmallVariant: 4.1',
            'gnomad-exome SmallVariant: no version stated',
        ],
        'validity': ['ClinGen Gene Validity: 2026-11-30', 'GenCC: 2026-11-28'],
        'panels': ['PanelApp Australia: crawled 2026-11-16T01:42:00Z'],
    }


def test_every_block_names_a_dataset_that_the_manifest_pins_no_version_of_without_a_version(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [
            _missense_row(
                gnomad_joint_ac=5,
                revel=0.71,
                alphamissense_max=0.62,
                spliceai_max=0.04,
                clinvar_accession='VCV000999901',
                clinvar_stars=1,
            )
        ],
        transcripts=[_on_refseq(), _on_ensembl(alphamissense_pathogenicity=0.95, alphamissense_is_isoform=False)],
        source_versions=[],
        gnomad_joint_archive='gnomad-joint-test.zip',
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    facts = _facts(session.fill_under(policy, _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))))

    assert {
        'annotation': list(facts.annotation.source.versions),
        'population': list(facts.population.source.versions),
        'scores': [(score.predictor, score.source.name, list(score.source.versions)) for score in facts.scores],
        'clinvar': list(facts.clinvar.source.versions),
    } == {
        'annotation': ['Ensembl GeneModels: no version stated', 'RefSeq GeneModels: no version stated'],
        'population': [
            'gnomAD joint archive: file gnomad-joint-test.zip',
            'gnomad SmallVariant: no version stated',
            'gnomad-exome SmallVariant: no version stated',
        ],
        'scores': [
            (_ALPHAMISSENSE, 'transcripts', ['alphaMissense SmallVariant: no version stated']),
            (_REVEL, 'variants', ['REVEL SmallVariant: no version stated']),
            (_ALPHAMISSENSE_MAX, 'variants', ['alphaMissense SmallVariant: no version stated']),
            (_SPLICEAI_MAX, 'variants', ['spliceAI SmallVariant: no version stated']),
        ],
        'clinvar': ['clinvar SmallVariant: no version stated'],
    }


def test_a_block_names_each_dataset_it_reads_in_its_own_order_and_no_other_dataset_of_the_same_source(
    session: _Session,
) -> None:
    session.put_set(
        [_missense_row(alphamissense_max=0.62, clinvar_accession='VCV000999901', clinvar_stars=1)],
        source_versions=[
            ('RefSeq', 'GeneModels', '228'),
            ('Ensembl', 'Regulatory', '115'),
            ('Ensembl', 'GeneModels', '115'),
            ('clinvar', 'StructuralVariant', '20260928'),
            ('clinvar', 'SmallVariant', '20260921'),
            ('alphaMissense', 'GeneScore', '2'),
            ('alphaMissense', 'SmallVariant', '20230919'),
        ],
    )

    facts = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))))

    assert {
        'annotation': list(facts.annotation.source.versions),
        'scores': [(score.predictor, list(score.source.versions)) for score in facts.scores],
        'clinvar': list(facts.clinvar.source.versions),
    } == {
        'annotation': ['Ensembl GeneModels: 115', 'RefSeq GeneModels: 228'],
        'scores': [(_ALPHAMISSENSE_MAX, ['alphaMissense SmallVariant: 20230919'])],
        'clinvar': ['clinvar SmallVariant: 20260921'],
    }


@pytest.mark.parametrize(
    ('pinned', 'named'),
    [
        pytest.param(
            ('clinvar', 'StructuralVariant', '20260928'),
            r'clinvar and none of the type SmallVariant .* It pins the types: StructuralVariant$',
            id='another-type',
        ),
        pytest.param(
            ('gnomad', 'smallvariant', '4.1'),
            r'gnomad and none of the type SmallVariant .* It pins the types: smallvariant$',
            id='another-spelling',
        ),
    ],
)
def test_a_manifest_that_pins_a_source_and_not_its_type_that_a_block_reads_is_refused_with_both_named(
    session: _Session, pinned: tuple[str, str, str], named: str
) -> None:
    session.put_set(
        [_row('chr2-1234567-C-T', gnomad_joint_ac=5, clinvar_accession='VCV000999901', clinvar_stars=1)],
        source_versions=[pinned],
    )

    with pytest.raises(
        candidate_diagnoses.TablesError,
        match=rf'the manifest of family_FAM_d0417_tables_fs_d1 pins versions of {named}',
    ):
        session.fill(_record(_diagnosis(_snv())))


def test_tables_whose_spliceai_scores_are_of_the_first_model_are_refused_with_the_stated_version(
    session: _Session,
) -> None:
    session.put_set(
        [_row('chr2-1234567-C-T', spliceai_max=0.04)], source_versions=[('spliceAI', 'SmallVariant', '1.3')]
    )

    with pytest.raises(
        candidate_diagnoses.TablesError,
        match=(
            r'^the manifest of family_FAM_d0417_tables_fs_d1 states the version 1\.3 of spliceAI SmallVariant, '
            r'which is no SpliceAI2 release$'
        ),
    ):
        session.fill(_record(_diagnosis(_snv())))


def test_a_source_pinned_without_the_type_that_a_block_reads_is_refused_before_any_service_is_asked(
    session: _Session,
) -> None:
    session.put_set(
        [_missense_row(clinvar_accession='VCV000999901', clinvar_stars=1)],
        source_versions=[('clinvar', 'StructuralVariant', '20260928')],
    )
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [])})

    with pytest.raises(candidate_diagnoses.TablesError, match='pins versions of clinvar'):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)
    assert gene_disease.asked == []


class _GeneDiseaseThatStampsEachAnswer(gene_disease_backend.GeneDiseaseBackend):
    """Answers every request with one curation, and a retrieval time that no two answers share."""

    def __init__(self) -> None:
        self._answered = 0

    @override
    async def describe_gene(
        self, request: gene_disease_pb2.DescribeGeneRequest
    ) -> gene_disease_pb2.DescribeGeneResponse:
        self._answered += 1
        answer = _gene_answer('TSTA', [_curated()])
        answer.provenance[0].retrieved_at.FromSeconds(self._answered)
        return answer


def test_filling_a_filled_record_again_from_unchanged_sources_gives_the_same_bytes(session: _Session) -> None:
    session.put_set([_missense_row(revel=0.71, gnomad_joint_ac=5)])
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    with session.serving(gene_disease=_GeneDiseaseThatStampsEachAnswer()):
        first = candidate_diagnoses.fill(record)
        second = candidate_diagnoses.fill(first)

    assert second.SerializeToString(deterministic=True) == first.SerializeToString(deterministic=True)


def test_a_variant_without_an_id_gets_one_from_its_vcf_fields(session: _Session) -> None:
    session.put_set()

    filled = session.fill(_record(_diagnosis(_snv(1234567, chrom='chr2', ref='C', alt='T'))))

    assert _variant(filled).id == 'chr2-1234567-C-T'


def test_the_id_of_a_structural_variant_ends_with_its_end(session: _Session) -> None:
    session.put_set()
    deletion = Record.Variant(
        chrom='chr10',
        pos=5000001,
        ref='N',
        alt='<DEL>',
        end=5012000,
        zygosity=Zygosity.ZYGOSITY_HETEROZYGOUS,
        origin=Origin.ORIGIN_UNKNOWN,
    )

    filled = session.fill(_record(_diagnosis(deletion)))

    assert _variant(filled).id == 'chr10-5000001-N-<DEL>-5012000'


def test_an_allele_of_more_than_24_bases_is_in_an_id_as_its_length_and_a_digest(session: _Session) -> None:
    session.put_set()

    filled = session.fill(_record(_diagnosis(_snv(1000, ref='ACGT' * 10, alt='A'))))

    # The digest is the first 16 hex digits of the allele's SHA-256.
    assert _variant(filled).id == 'chr2-1000-40nt.bfdc42b95daceead-A'


def test_a_diagnosis_gets_the_sorted_ids_of_its_variants_and_then_its_ontology_id(session: _Session) -> None:
    session.put_set()
    pair = _diagnosis(
        _snv(2000, ref='G', alt='T'),
        _snv(1000, ref='A', alt='C'),
        ontology_id='MONDO:9999901',
        phase=Record.CandidateDiagnosis.PHASE_TRANS,
        inheritance=Record.CandidateDiagnosis.INHERITANCE_AUTOSOMAL_RECESSIVE,
    )

    filled = session.fill(_record(pair))

    assert filled.ranked[0].diagnoses[0].id == 'chr2-1000-A-C+chr2-2000-G-T:MONDO:9999901'


def test_a_diagnosis_without_an_ontology_id_gets_a_digest_of_its_disease_label_in_its_place(session: _Session) -> None:
    session.put_set()

    filled = session.fill(_record(_diagnosis(_snv(), disease='Invented syndrome', ontology_id='')))

    # The first 12 hex digits of the SHA-256 of the label.
    assert filled.ranked[0].diagnoses[0].id == 'chr2-1234567-C-T:disease.dbbe8ef6dd9b'


def test_an_entry_gets_the_ids_of_its_diagnoses_joined_in_their_sorted_order(session: _Session) -> None:
    session.put_set()
    blended = Record.Entry(
        diagnoses=[
            _diagnosis(_snv(2000, ref='G', alt='T'), ontology_id='MONDO:9999902'),
            _diagnosis(_snv(1000, ref='A', alt='C'), ontology_id='MONDO:9999901'),
        ]
    )

    filled = session.fill(_record(blended))

    assert filled.ranked[0].id == 'chr2-1000-A-C:MONDO:9999901|chr2-2000-G-T:MONDO:9999902'


def test_ids_that_are_too_long_when_joined_are_joined_as_a_digest(session: _Session) -> None:
    session.put_set()
    pair = _diagnosis(
        _snv(100000001, ref='A' * 24, alt='C' * 24),
        _snv(100000002, ref='G' * 24, alt='T' * 24),
        ontology_id='MONDO:9999901',
        phase=Record.CandidateDiagnosis.PHASE_TRANS,
        inheritance=Record.CandidateDiagnosis.INHERITANCE_AUTOSOMAL_RECESSIVE,
    )

    filled = session.fill(_record(pair))

    # The first 32 hex digits of the SHA-256 of the two ids joined by `+` and `:MONDO:9999901`, 143 characters.
    assert filled.ranked[0].diagnoses[0].id == 'sha256.ea55707b06a2ad3af0e6e79de7b86893'


def test_two_entries_that_claim_one_variant_for_two_diseases_get_ids_that_differ_by_the_disease(
    session: _Session,
) -> None:
    session.put_set()
    record = _record(_diagnosis(_snv(), ontology_id='MONDO:9999902'), _diagnosis(_snv(), ontology_id='MONDO:9999901'))

    filled = session.fill(record)

    assert [entry.id for entry in filled.ranked] == [
        'chr2-1234567-C-T:MONDO:9999902',
        'chr2-1234567-C-T:MONDO:9999901',
    ]


def test_the_later_of_two_entries_that_claim_one_variant_for_one_disease_gets_a_number_after_its_id(
    session: _Session,
) -> None:
    session.put_set()
    record = _record(
        _diagnosis(
            _snv(),
            ontology_id='MONDO:9999901',
            inheritance=Record.CandidateDiagnosis.INHERITANCE_AUTOSOMAL_DOMINANT,
        ),
        _diagnosis(
            _snv(),
            ontology_id='MONDO:9999901',
            inheritance=Record.CandidateDiagnosis.INHERITANCE_AUTOSOMAL_RECESSIVE,
        ),
    )

    filled = session.fill(record)

    assert [entry.id for entry in filled.ranked] == [
        'chr2-1234567-C-T:MONDO:9999901',
        'chr2-1234567-C-T:MONDO:9999901.2',
    ]


def test_an_id_that_the_record_states_is_kept(session: _Session) -> None:
    session.put_set()
    record = _record(Record.Entry(id='entry-a', diagnoses=[_diagnosis(_snv(id='variant-a'), id='diagnosis-a')]))

    filled = session.fill(record)

    entry = filled.ranked[0]
    assert (entry.id, entry.diagnoses[0].id, entry.diagnoses[0].variants[0].id) == (
        'entry-a',
        'diagnosis-a',
        'variant-a',
    )


def test_a_variant_that_the_tables_hold_no_row_for_has_a_gap_for_each_block(session: _Session) -> None:
    session.put_set([_row('chr2-7654321-G-A')])

    facts = _facts(session.fill(_record(_diagnosis(_snv(1234567, chrom='chr2', ref='C', alt='T')))))

    assert ([gap.block for gap in facts.gaps], len(facts.calls), list(facts.scores)) == (list(_VARIANT_BLOCKS), 0, [])
    assert all('no row equal to this variant as written' in gap.reason for gap in facts.gaps)


def _reported(capsys: pytest.CaptureFixture[str]) -> list[str]:
    """Each line that the helper printed on stderr, without the name it prints before it."""
    printed = '[themis.agent.candidate_diagnoses] '
    return [line.removeprefix(printed) for line in capsys.readouterr().err.splitlines() if line.startswith(printed)]


def test_each_line_of_a_variants_gaps_is_printed_on_stderr_with_the_variant_and_the_block(
    session: _Session, capsys: pytest.CaptureFixture[str]
) -> None:
    session.put_set([_row('chr2-7654321-G-A')])

    filled = session.fill(_record(_diagnosis(_snv(1234567, chrom='chr2', ref='C', alt='T'))))

    line = _facts(filled).gaps[0].reason
    assert _reported(capsys) == [
        f'chr2:1234567 C>T: calls: {line}',
        f'chr2:1234567 C>T: annotation: {line}',
        f'chr2:1234567 C>T: population: {line}',
        f'chr2:1234567 C>T: scores: {line}',
        f'chr2:1234567 C>T: clinvar: {line}',
    ]


def test_a_line_of_a_genes_gaps_is_printed_on_stderr_with_the_gene_and_the_block(
    session: _Session, capsys: pytest.CaptureFixture[str]
) -> None:
    session.put_set([_row('chr2-1234567-C-T', revel=0.71, gnomad_joint_ac=5)])
    session.put_snapshot([fake_panelapp.panel(7, 'Alpha disorders', genes=[])], crawled_at='2026-11-16T01:42:00Z')

    session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99909')), gene_disease=_GeneDiseaseOutOfTime())

    assert any(
        re.fullmatch(
            r'HGNC:99909: validity: GeneDisease\.DescribeGene failed with DEADLINE_EXCEEDED \d+\.\d seconds after '
            r'`fill` began the call, to which it had given \d+\.\d seconds\. The time limit that ended it is the '
            r"service's own\.",
            line,
        )
        for line in _reported(capsys)
    )


def test_a_line_of_a_variant_in_a_diagnosis_of_a_gene_names_the_gene_and_the_transcript_that_the_variant_names(
    session: _Session, capsys: pytest.CaptureFixture[str]
) -> None:
    session.put_set([_row('chr2-7654321-G-A')])

    filled = session.fill(_record(_diagnosis(_naming('NM_999903.2'), hgnc_id='HGNC:99901')))

    line = _facts(filled).gaps[0].reason
    assert f'chr2:1234567 C>T, HGNC:99901, NM_999903.2: calls: {line}' in _reported(capsys)


def _put_facts_without_a_gap(session: _Session) -> None:
    """Put tables and a snapshot under which ``chr2-1234567-C-T`` in HGNC:99901 lacks nothing that they give."""
    synonymous = _gene(99901, 'TSTA', mane_select_consequence='synonymous_variant')
    stated = _row(
        'chr2-1234567-C-T', revel=0.71, gnomad_joint_ac=5, hgvsg='NC_000002.12:g.1234567C>T', genes=[synonymous]
    )
    session.put_set([stated], transcripts=[_on_refseq(consequences=['synonymous_variant'])])
    session.put_snapshot([fake_panelapp.panel(7, 'Alpha disorders', genes=[])], crawled_at='2026-11-16T01:42:00Z')


def test_a_line_of_a_gene_that_diagnoses_of_two_diseases_name_is_printed_once_with_the_gene_alone(
    session: _Session, capsys: pytest.CaptureFixture[str]
) -> None:
    _put_facts_without_a_gap(session)
    record = _record(
        _diagnosis(_snv(), hgnc_id='HGNC:99901', ontology_id='MONDO:9999901'),
        _diagnosis(_snv(), hgnc_id='HGNC:99901', ontology_id='MONDO:9999902'),
    )

    transcripts = _Transcripts([_exon_table('NM_999901.1')])
    session.fill(record, gene_disease=_GeneDiseaseOutOfTime(), transcripts=transcripts)

    _failure, *of_gaps = _reported(capsys)
    assert [line.partition(' DEADLINE_EXCEEDED ')[0] for line in of_gaps] == [
        'HGNC:99901: validity: GeneDisease.DescribeGene failed with'
    ]


def test_an_answer_that_the_service_holds_no_gene_under_an_id_is_printed_on_stderr_as_the_line_of_the_gap_alone(
    session: _Session, capsys: pytest.CaptureFixture[str]
) -> None:
    _put_facts_without_a_gap(session)
    gene_disease = _GeneDiseaseWithoutTheGene('no gene under HGNC:99901: release 2026-07-07 approves no symbol for it')
    transcripts = _Transcripts([_exon_table('NM_999901.1')])

    session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease, transcripts=transcripts)

    assert _reported(capsys) == [
        'HGNC:99901: validity: GeneDisease.DescribeGene answers NOT_FOUND: no gene under HGNC:99901: release '
        '2026-07-07 approves no symbol for it'
    ]


def test_an_rpc_that_fails_for_now_is_printed_on_stderr_with_its_status_before_the_line_of_the_gap(
    session: _Session, capsys: pytest.CaptureFixture[str]
) -> None:
    _put_facts_without_a_gap(session)
    transcripts = _Transcripts([_exon_table('NM_999901.1')])
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    session.fill(record, gene_disease=_GeneDiseaseOutOfTime(), transcripts=transcripts)

    failure, gap = _reported(capsys)
    assert failure.startswith('GeneDisease.DescribeGene failed: DEADLINE_EXCEEDED: ')
    assert gap.startswith('HGNC:99901: validity: GeneDisease.DescribeGene failed with DEADLINE_EXCEEDED ')


def test_a_line_that_two_diagnoses_give_alike_is_printed_once(
    session: _Session, capsys: pytest.CaptureFixture[str]
) -> None:
    session.put_set([_row('chr2-7654321-G-A')])
    record = _record(
        _diagnosis(_snv(), disease='Invented syndrome'), _diagnosis(_snv(), disease='Another invented syndrome')
    )

    filled = session.fill(record)

    line = _facts(filled).gaps[0].reason
    assert _reported(capsys) == [
        f'chr2:1234567 C>T: calls: {line}',
        f'chr2:1234567 C>T: annotation: {line}',
        f'chr2:1234567 C>T: population: {line}',
        f'chr2:1234567 C>T: scores: {line}',
        f'chr2:1234567 C>T: clinvar: {line}',
    ]


_RECESSIVE = Record.CandidateDiagnosis.INHERITANCE_AUTOSOMAL_RECESSIVE


def _contradictions(capsys: pytest.CaptureFixture[str]) -> list[str]:
    """Each line that the helper printed on stderr about a phase or a zygosity that the record states."""
    return [line for line in _reported(capsys) if ': phase: ' in line or ': zygosity: ' in line]


def test_cis_beside_a_variant_stated_as_homozygous_is_reported_with_the_variant(
    session: _Session, capsys: pytest.CaptureFixture[str]
) -> None:
    session.put_set()
    pair = _diagnosis(
        _snv(1000, ref='A', alt='C', zygosity=Zygosity.ZYGOSITY_HOMOZYGOUS),
        _snv(2000, ref='G', alt='T', zygosity=Zygosity.ZYGOSITY_HETEROZYGOUS),
        phase=Phase.PHASE_CIS,
        inheritance=_RECESSIVE,
    )

    session.fill(_record(pair))

    assert _contradictions(capsys) == [
        'chr2:1000 A>C + chr2:2000 G>T: phase: The phase is stated as cis. Stated as homozygous: chr2:1000 A>C.'
    ]


def test_a_contradiction_is_printed_after_the_lines_of_every_gap_of_the_record(
    session: _Session, capsys: pytest.CaptureFixture[str]
) -> None:
    session.put_set()
    pair = _diagnosis(
        _snv(1000, ref='A', alt='C', zygosity=Zygosity.ZYGOSITY_HOMOZYGOUS),
        _snv(2000, ref='G', alt='T', zygosity=Zygosity.ZYGOSITY_HETEROZYGOUS),
        phase=Phase.PHASE_CIS,
        inheritance=_RECESSIVE,
    )
    later = _diagnosis(_snv(3000, ref='G', alt='T'), disease='Another invented syndrome')

    filled = session.fill(_record(pair, later))

    reported = _reported(capsys)
    line_of_the_later_variant = filled.ranked[1].diagnoses[0].variants[0].facts.gaps[0].reason
    assert f'chr2:3000 G>T: calls: {line_of_the_later_variant}' in reported[:-1]
    assert reported[-1] == (
        'chr2:1000 A>C + chr2:2000 G>T: phase: The phase is stated as cis. Stated as homozygous: chr2:1000 A>C.'
    )


def test_a_record_with_a_contradiction_is_returned_with_its_phase_and_zygosities_as_it_states_them(
    session: _Session,
) -> None:
    session.put_set()
    pair = _diagnosis(
        _snv(1000, ref='A', alt='C', zygosity=Zygosity.ZYGOSITY_HOMOZYGOUS),
        _snv(2000, ref='G', alt='T', zygosity=Zygosity.ZYGOSITY_HETEROZYGOUS),
        phase=Phase.PHASE_CIS,
        inheritance=_RECESSIVE,
    )

    diagnosis = session.fill(_record(pair)).ranked[0].diagnoses[0]

    assert (diagnosis.phase, [variant.zygosity for variant in diagnosis.variants]) == (
        Phase.PHASE_CIS,
        [Zygosity.ZYGOSITY_HOMOZYGOUS, Zygosity.ZYGOSITY_HETEROZYGOUS],
    )


@pytest.mark.parametrize('chrom', ['chr2', 'chrX'])
def test_trans_where_every_variant_is_stated_as_hemizygous_is_not_reported(
    session: _Session, capsys: pytest.CaptureFixture[str], chrom: str
) -> None:
    """Two variants that each lie opposite a different deletion are in trans, and each on the member's only copy."""
    session.put_set()
    pair = _diagnosis(
        _snv(1000, chrom=chrom, ref='A', alt='C', zygosity=Zygosity.ZYGOSITY_HEMIZYGOUS),
        _snv(2000, chrom=chrom, ref='G', alt='T', zygosity=Zygosity.ZYGOSITY_HEMIZYGOUS),
        phase=Phase.PHASE_TRANS,
        inheritance=_RECESSIVE,
    )

    session.fill(_record(pair))

    assert _contradictions(capsys) == []


@pytest.mark.parametrize(
    ('phase', 'line'),
    [
        (
            Phase.PHASE_TRANS,
            (
                'chr2:1000 A>C + chr7:2000 G>T: phase: The phase is stated as trans. The variants lie on 2 '
                'chromosomes: chr2, chr7.'
            ),
        ),
        (
            Phase.PHASE_CIS,
            (
                'chr2:1000 A>C + chr7:2000 G>T: phase: The phase is stated as cis. The variants lie on 2 '
                'chromosomes: chr2, chr7.'
            ),
        ),
    ],
    ids=['trans', 'cis'],
)
def test_a_phase_of_variants_on_two_chromosomes_is_reported_with_the_chromosomes(
    session: _Session, capsys: pytest.CaptureFixture[str], phase: Record.CandidateDiagnosis.Phase, line: str
) -> None:
    session.put_set()
    pair = _diagnosis(
        _snv(1000, chrom='chr2', ref='A', alt='C'),
        _snv(2000, chrom='chr7', ref='G', alt='T'),
        phase=phase,
        inheritance=_RECESSIVE,
    )

    session.fill(_record(pair))

    assert _contradictions(capsys) == [line]


def test_a_phase_of_variants_on_chrm_is_reported(session: _Session, capsys: pytest.CaptureFixture[str]) -> None:
    session.put_set()
    pair = _diagnosis(
        _snv(3243, chrom='chrM', ref='A', alt='G', zygosity=Zygosity.ZYGOSITY_HOMOPLASMIC),
        _snv(8344, chrom='chrM', ref='A', alt='G', zygosity=Zygosity.ZYGOSITY_HOMOPLASMIC),
        phase=Phase.PHASE_CIS,
        inheritance=Record.CandidateDiagnosis.INHERITANCE_MITOCHONDRIAL,
    )

    session.fill(_record(pair))

    assert _contradictions(capsys) == [
        'chrM:3243 A>G + chrM:8344 A>G: phase: The phase is stated as cis. The variants lie on chrM.'
    ]


@pytest.mark.parametrize(
    ('chrom', 'zygosity', 'line'),
    [
        (
            'chr2',
            Zygosity.ZYGOSITY_HOMOPLASMIC,
            'chr2:5000 G>A: zygosity: The zygosity is stated as homoplasmic, and the variant lies on chr2.',
        ),
        (
            'chrX',
            Zygosity.ZYGOSITY_HETEROPLASMIC,
            'chrX:5000 G>A: zygosity: The zygosity is stated as heteroplasmic, and the variant lies on chrX.',
        ),
        (
            'chrM',
            Zygosity.ZYGOSITY_HETEROZYGOUS,
            'chrM:5000 G>A: zygosity: The zygosity is stated as heterozygous, and the variant lies on chrM.',
        ),
        (
            'chrM',
            Zygosity.ZYGOSITY_HOMOZYGOUS,
            'chrM:5000 G>A: zygosity: The zygosity is stated as homozygous, and the variant lies on chrM.',
        ),
        (
            'chrM',
            Zygosity.ZYGOSITY_HEMIZYGOUS,
            'chrM:5000 G>A: zygosity: The zygosity is stated as hemizygous, and the variant lies on chrM.',
        ),
    ],
)
def test_a_zygosity_that_cannot_apply_to_the_variants_chromosome_is_reported_with_both(
    session: _Session,
    capsys: pytest.CaptureFixture[str],
    chrom: str,
    zygosity: Record.Variant.Zygosity,
    line: str,
) -> None:
    session.put_set()

    session.fill(_record(_diagnosis(_snv(5000, chrom=chrom, ref='G', alt='A', zygosity=zygosity))))

    assert _contradictions(capsys) == [line]


@pytest.mark.parametrize(
    ('chrom', 'zygosity'),
    [
        ('chr2', Zygosity.ZYGOSITY_HETEROZYGOUS),
        ('chr2', Zygosity.ZYGOSITY_HOMOZYGOUS),
        ('chr2', Zygosity.ZYGOSITY_UNKNOWN),
        ('chr2', Zygosity.ZYGOSITY_HEMIZYGOUS),
        ('chrX', Zygosity.ZYGOSITY_HETEROZYGOUS),
        ('chrX', Zygosity.ZYGOSITY_HEMIZYGOUS),
        ('chrY', Zygosity.ZYGOSITY_HEMIZYGOUS),
        ('chrM', Zygosity.ZYGOSITY_HOMOPLASMIC),
        ('chrM', Zygosity.ZYGOSITY_HETEROPLASMIC),
        ('chrM', Zygosity.ZYGOSITY_UNKNOWN),
    ],
)
def test_a_zygosity_that_can_apply_to_the_variants_chromosome_is_not_reported(
    session: _Session, capsys: pytest.CaptureFixture[str], chrom: str, zygosity: Record.Variant.Zygosity
) -> None:
    session.put_set()

    session.fill(_record(_diagnosis(_snv(5000, chrom=chrom, ref='G', alt='A', zygosity=zygosity))))

    assert _contradictions(capsys) == []


@pytest.mark.parametrize('origin', [Origin.ORIGIN_MATERNAL, Origin.ORIGIN_PATERNAL], ids=['maternal', 'paternal'])
def test_trans_where_every_variant_is_heterozygous_and_of_one_parents_origin_is_not_reported(
    session: _Session, capsys: pytest.CaptureFixture[str], origin: Record.Variant.Origin
) -> None:
    """A member with two copies of the chromosome from one parent and a third from the other can carry them so."""
    session.put_set()
    pair = _diagnosis(
        _snv(1000, ref='A', alt='C', zygosity=Zygosity.ZYGOSITY_HETEROZYGOUS, origin=origin),
        _snv(2000, ref='G', alt='T', zygosity=Zygosity.ZYGOSITY_HETEROZYGOUS, origin=origin),
        phase=Phase.PHASE_TRANS,
        inheritance=_RECESSIVE,
    )

    session.fill(_record(pair))

    assert _contradictions(capsys) == []


@pytest.mark.parametrize(
    ('first', 'second', 'held'),
    [
        (
            Origin.ORIGIN_MATERNAL,
            Origin.ORIGIN_PATERNAL,
            'and the origins stated include both parents: chr2:1000 A>C maternal, chr2:2000 G>T paternal.',
        ),
        (
            Origin.ORIGIN_BIPARENTAL,
            Origin.ORIGIN_DE_NOVO,
            'and the origins stated include both parents: chr2:1000 A>C biparental.',
        ),
    ],
    ids=['one-of-each-parent', 'one-of-both-parents'],
)
def test_cis_where_the_stated_origins_include_both_parents_is_reported_with_the_origins(
    session: _Session,
    capsys: pytest.CaptureFixture[str],
    first: Record.Variant.Origin,
    second: Record.Variant.Origin,
    held: str,
) -> None:
    session.put_set()
    pair = _diagnosis(
        _snv(1000, ref='A', alt='C', zygosity=Zygosity.ZYGOSITY_UNKNOWN, origin=first),
        _snv(2000, ref='G', alt='T', zygosity=Zygosity.ZYGOSITY_UNKNOWN, origin=second),
        phase=Phase.PHASE_CIS,
        inheritance=_RECESSIVE,
    )

    session.fill(_record(pair))

    [line] = _contradictions(capsys)
    assert line.startswith('chr2:1000 A>C + chr2:2000 G>T: phase: The phase is stated as cis. The diagnosis holds no ')
    assert line.endswith(held)


@pytest.mark.parametrize(
    ('phase', 'origins'),
    [
        (Phase.PHASE_TRANS, (Origin.ORIGIN_MATERNAL, Origin.ORIGIN_MATERNAL)),
        (Phase.PHASE_CIS, (Origin.ORIGIN_MATERNAL, Origin.ORIGIN_PATERNAL)),
    ],
    ids=['trans-of-one-parent', 'cis-of-both-parents'],
)
def test_beside_a_disomy_a_phase_is_not_held_against_the_origins(
    session: _Session,
    capsys: pytest.CaptureFixture[str],
    phase: Record.CandidateDiagnosis.Phase,
    origins: tuple[Record.Variant.Origin, Record.Variant.Origin],
) -> None:
    session.put_set()
    beside_a_disomy = _diagnosis(
        _snv(1000, ref='A', alt='C', zygosity=Zygosity.ZYGOSITY_HETEROZYGOUS, origin=origins[0]),
        _snv(2000, ref='G', alt='T', zygosity=Zygosity.ZYGOSITY_HETEROZYGOUS, origin=origins[1]),
        _disomy(),
        phase=phase,
        inheritance=_RECESSIVE,
    )

    session.fill(_record(beside_a_disomy))

    assert _contradictions(capsys) == []


@pytest.mark.parametrize(
    ('phase', 'zygosities', 'origins'),
    [
        pytest.param(
            Phase.PHASE_TRANS,
            (Zygosity.ZYGOSITY_HETEROZYGOUS, Zygosity.ZYGOSITY_HETEROZYGOUS),
            (Origin.ORIGIN_MATERNAL, Origin.ORIGIN_PATERNAL),
            id='trans-of-both-parents',
        ),
        pytest.param(
            Phase.PHASE_TRANS,
            (Zygosity.ZYGOSITY_HETEROZYGOUS, Zygosity.ZYGOSITY_HETEROZYGOUS),
            (Origin.ORIGIN_MATERNAL, Origin.ORIGIN_DE_NOVO),
            id='trans-of-one-parent-and-de-novo',
        ),
        pytest.param(
            Phase.PHASE_TRANS,
            (Zygosity.ZYGOSITY_HOMOZYGOUS, Zygosity.ZYGOSITY_HETEROZYGOUS),
            (Origin.ORIGIN_BIPARENTAL, Origin.ORIGIN_MATERNAL),
            id='trans-beside-a-homozygous-variant',
        ),
        pytest.param(
            Phase.PHASE_TRANS,
            (Zygosity.ZYGOSITY_HOMOZYGOUS, Zygosity.ZYGOSITY_HOMOZYGOUS),
            (Origin.ORIGIN_MATERNAL, Origin.ORIGIN_MATERNAL),
            id='trans-of-two-homozygous-variants-of-one-parent',
        ),
        pytest.param(
            Phase.PHASE_CIS,
            (Zygosity.ZYGOSITY_HETEROZYGOUS, Zygosity.ZYGOSITY_HETEROZYGOUS),
            (Origin.ORIGIN_MATERNAL, Origin.ORIGIN_MATERNAL),
            id='cis-of-one-parent',
        ),
        pytest.param(
            Phase.PHASE_CIS,
            (Zygosity.ZYGOSITY_HETEROZYGOUS, Zygosity.ZYGOSITY_HETEROZYGOUS),
            (Origin.ORIGIN_MATERNAL, Origin.ORIGIN_DE_NOVO),
            id='cis-of-one-parent-and-de-novo',
        ),
        pytest.param(
            Phase.PHASE_UNKNOWN,
            (Zygosity.ZYGOSITY_HOMOZYGOUS, Zygosity.ZYGOSITY_HETEROZYGOUS),
            (Origin.ORIGIN_MATERNAL, Origin.ORIGIN_PATERNAL),
            id='unknown',
        ),
    ],
)
def test_a_phase_that_the_zygosities_and_origins_do_not_rule_out_is_not_reported(
    session: _Session,
    capsys: pytest.CaptureFixture[str],
    phase: Record.CandidateDiagnosis.Phase,
    zygosities: tuple[Record.Variant.Zygosity, Record.Variant.Zygosity],
    origins: tuple[Record.Variant.Origin, Record.Variant.Origin],
) -> None:
    session.put_set()
    pair = _diagnosis(
        _snv(1000, ref='A', alt='C', zygosity=zygosities[0], origin=origins[0]),
        _snv(2000, ref='G', alt='T', zygosity=zygosities[1], origin=origins[1]),
        phase=phase,
        inheritance=_RECESSIVE,
    )

    session.fill(_record(pair))

    assert _contradictions(capsys) == []


def test_a_disomy_is_not_counted_among_the_variants_whose_chromosomes_a_phase_is_held_against(
    session: _Session, capsys: pytest.CaptureFixture[str]
) -> None:
    session.put_set()
    disomy_elsewhere = Record.Variant(
        chrom='chr15',
        pos=1,
        ref='N',
        alt='<UPD>',
        end=101991189,
        parent_of_origin=Record.Variant.PARENT_OF_ORIGIN_MATERNAL,
    )
    beside_a_disomy = _diagnosis(
        _snv(1000, chrom='chr2', ref='A', alt='C'),
        _snv(2000, chrom='chr2', ref='G', alt='T'),
        disomy_elsewhere,
        phase=Phase.PHASE_TRANS,
        inheritance=_RECESSIVE,
    )

    session.fill(_record(beside_a_disomy))

    assert _contradictions(capsys) == []


@pytest.mark.parametrize(
    ('row_id', 'pos', 'ref', 'alt'),
    [
        pytest.param('chr2-1234567-C-T', 1234567, 'C', 'T', id='a-substitution'),
        pytest.param('chr2-1234567-CA-C', 1234567, 'CA', 'C', id='a-deletion-with-one-base-before-it'),
        pytest.param('chr2-1234567-C-CA', 1234567, 'C', 'CA', id='an-insertion-with-one-base-before-it'),
        pytest.param('chr2-1234567-CA-TG', 1234567, 'CA', 'TG', id='a-substitution-of-two-bases'),
    ],
)
def test_a_variant_that_is_written_as_its_row_states_it_has_the_rows_facts(
    session: _Session, row_id: str, pos: int, ref: str, alt: str
) -> None:
    session.put_set([_row(row_id, revel=0.71)])

    filled = session.fill(_record(_diagnosis(_snv(pos, chrom='chr2', ref=ref, alt=alt))))

    assert [(score.predictor, score.score) for score in _facts(filled).scores] == [(_REVEL, 0.71)]


@pytest.mark.parametrize(
    ('row_id', 'pos', 'ref', 'alt'),
    [
        pytest.param('chr2-1234567-C-T', 1234566, 'AC', 'AT', id='a-substitution-with-a-base-before-it'),
        pytest.param('chr2-1234567-C-T', 1234567, 'CG', 'TG', id='a-substitution-with-a-base-after-it'),
        pytest.param('chr2-1234566-AC-AT', 1234567, 'C', 'T', id='a-substitution-whose-row-has-a-base-before-it'),
        pytest.param('chr2-1234567-C-CAT', 1234566, 'GC', 'GCAT', id='an-insertion-with-a-second-base-before-it'),
        pytest.param('chr2-1234567-GCA-G', 1234567, 'GCAT', 'GT', id='a-deletion-with-a-base-after-it'),
        pytest.param('chr2-1234567-CA-C', 1234567, 'CAA', 'CA', id='a-deletion-in-a-repeat-with-a-base-after-it'),
        pytest.param('chr2-1234567-CA-C', 1234568, 'AA', 'A', id='a-deletion-in-a-repeat-one-base-to-the-right'),
        pytest.param('chr2-1234567-C-CA', 1234567, 'CA', 'CAA', id='an-insertion-in-a-repeat-with-a-base-after-it'),
        pytest.param(
            'chr2-1234568-CG-TA', 1234567, 'ACGT', 'ATAT', id='a-substitution-of-two-bases-with-a-base-on-each-side'
        ),
    ],
)
def test_a_variant_that_is_written_otherwise_than_its_row_states_it_has_a_gap_for_each_block_and_no_facts(
    session: _Session, row_id: str, pos: int, ref: str, alt: str
) -> None:
    session.put_set([_row(row_id, revel=0.71)])

    facts = _facts(session.fill(_record(_diagnosis(_snv(pos, chrom='chr2', ref=ref, alt=alt)))))

    assert ([gap.block for gap in facts.gaps], len(facts.calls), list(facts.scores)) == (list(_VARIANT_BLOCKS), 0, [])
    assert all('no row equal to this variant as written' in gap.reason for gap in facts.gaps)


def test_a_variant_has_the_facts_of_the_row_that_states_it_beside_a_row_of_another_spelling(
    session: _Session,
) -> None:
    session.put_set([_row('chr2-1234567-C-T', revel=0.71), _row('chr2-1234566-AC-AT', revel=0.12)])

    facts = _facts(session.fill(_record(_diagnosis(_snv(1234567, chrom='chr2', ref='C', alt='T')))))

    assert [(score.predictor, score.score) for score in facts.scores] == [(_REVEL, 0.71)]


def test_a_substitution_of_bases_that_the_tables_hold_as_single_base_rows_has_the_gap_of_a_variant_without_a_row(
    session: _Session,
) -> None:
    session.put_set([_row('chr2-2000-C-T', revel=0.71), _row('chr2-2002-A-G', revel=0.12)])

    facts = _facts(session.fill(_record(_diagnosis(_snv(2000, chrom='chr2', ref='CGA', alt='TGG')))))

    assert ([gap.block for gap in facts.gaps], len(facts.calls), list(facts.scores)) == (list(_VARIANT_BLOCKS), 0, [])
    assert all('no row equal to this variant as written' in gap.reason for gap in facts.gaps)


def test_two_rows_that_state_one_variant_of_the_record_are_refused_before_any_service_is_asked(
    session: _Session,
) -> None:
    session.put_set(
        [
            _row('chr2-1234567-C-T', hgvsg=_GENOMIC, genes=[_gene(99901, 'TSTA')], revel=0.71),
            _row('chr2-1234567-C-T', hgvsg=_GENOMIC, genes=[_gene(99901, 'TSTA')], revel=0.12),
        ]
    )
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [])})

    with pytest.raises(candidate_diagnoses.TablesError, match=r'variants holds 2 rows for chr2:1234567 C>T$'):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)
    assert gene_disease.asked == []


def test_a_deletion_gets_its_calls_from_the_one_record_of_sv_at_its_place(session: _Session) -> None:
    session.put_set(
        sv=[
            {
                'chrom': 'chr10',
                'pos': 5000001,
                'end_pos': 5012000,
                'sv_type': 'DEL',
                _FATHER: {'gt': '0/0', 'carries': False, 'zygosity': 'hom_ref', 'gq': 50},
                _MOTHER: {'gt': './.', 'carries': None, 'zygosity': None, 'gq': None},
                _CHILD: {'gt': '0/1', 'carries': True, 'zygosity': 'het', 'gq': 40},
            }
        ],
        schema_version='0.5.7',
    )

    evidence = _facts(session.fill(_record(_diagnosis(_deletion()))))

    assert (list(evidence.calls), evidence.calls_source) == (
        [
            Record.MemberCall(
                sample_id='S-0101',
                genotype='0/0',
                carries=False,
                zygosity=Record.MemberCall.ZYGOSITY_HOM_REF,
                genotype_quality=50,
            ),
            Record.MemberCall(sample_id='S-0102', genotype='./.'),
            Record.MemberCall(
                sample_id='S-0103',
                genotype='0/1',
                carries=True,
                zygosity=Record.MemberCall.ZYGOSITY_HET,
                genotype_quality=40,
            ),
        ],
        Record.Source(name='sv', versions=['annotation tables: 0.5.7']),
    )


def test_a_deletion_has_a_gap_for_each_block_but_its_calls(session: _Session) -> None:
    session.put_set(
        sv=[
            {
                'chrom': 'chr10',
                'pos': 5000001,
                'end_pos': 5012000,
                'sv_type': 'DEL',
                **dict.fromkeys(_TRIO, _REFERENCE_CALL),
            }
        ]
    )

    evidence = _facts(session.fill(_record(_diagnosis(_deletion()))))

    assert [gap.block for gap in evidence.gaps] == [
        Gap.BLOCK_ANNOTATION,
        Gap.BLOCK_POPULATION,
        Gap.BLOCK_SCORES,
        Gap.BLOCK_CLINVAR,
    ]
    assert all('a structural variant' in gap.reason for gap in evidence.gaps)


def _called(call: Record.MemberCall) -> tuple[str, str, bool | None, Record.MemberCall.Zygosity]:
    """A call's sample, and what it states: the genotype's text, whether the member carries, and the zygosity."""
    return (call.sample_id, call.genotype, call.carries if call.HasField('carries') else None, call.zygosity)


_HOM_REF = Record.MemberCall.ZYGOSITY_HOM_REF
_HET = Record.MemberCall.ZYGOSITY_HET
_HOM_ALT = Record.MemberCall.ZYGOSITY_HOM_ALT
_NO_ZYGOSITY = Record.MemberCall.ZYGOSITY_UNSPECIFIED


def _calls_gap(evidence: Record.VariantFacts) -> tuple[list[Record.MemberCall], list[str]]:
    """The calls of ``evidence``, and the reason of each gap for them."""
    return list(evidence.calls), [gap.reason for gap in evidence.gaps if gap.block == Gap.BLOCK_CALLS]


def test_a_deletion_that_sv_holds_only_another_kind_of_record_at_has_a_gap_for_its_calls(session: _Session) -> None:
    session.put_set(
        sv=[
            {
                'chrom': 'chr10',
                'pos': 5000001,
                'end_pos': 5012000,
                'sv_type': 'DUP',
                **dict.fromkeys(_TRIO, _REFERENCE_CALL),
            }
        ]
    )

    evidence = _facts(session.fill(_record(_diagnosis(_deletion()))))

    calls, [reason] = _calls_gap(evidence)
    assert calls == []
    assert 'no DEL record from chr10:5000001 to 5012000' in reason


def test_a_deletion_that_two_records_of_sv_match_has_a_gap_for_its_calls(session: _Session) -> None:
    record = {
        'chrom': 'chr10',
        'pos': 5000001,
        'end_pos': 5012000,
        'sv_type': 'DEL',
        **dict.fromkeys(_TRIO, _REFERENCE_CALL),
    }
    session.put_set(sv=[record, record])

    evidence = _facts(session.fill(_record(_diagnosis(_deletion()))))

    calls, [reason] = _calls_gap(evidence)
    assert calls == []
    assert '2 DEL records from chr10:5000001 to 5012000' in reason


def test_a_structural_variant_of_a_family_without_an_sv_table_has_a_gap_for_its_calls(session: _Session) -> None:
    session.put_set(sv=None)

    evidence = _facts(session.fill(_record(_diagnosis(_deletion()))))

    calls, [reason] = _calls_gap(evidence)
    assert calls == []
    assert 'no `sv` table' in reason


def test_a_member_with_a_gain_of_copies_carries_it_with_no_zygosity_stated(session: _Session) -> None:
    session.put_set(
        sv=[
            {
                'chrom': 'chr10',
                'pos': 5000001,
                'end_pos': 5012000,
                'sv_type': 'DUP',
                _FATHER: _REFERENCE_CALL,
                _MOTHER: _REFERENCE_CALL,
                _CHILD: {'gt': './1', 'carries': True, 'zygosity': None},
            }
        ]
    )
    duplication = Record.Variant(
        chrom='chr10',
        pos=5000001,
        ref='N',
        alt='<DUP>',
        end=5012000,
        zygosity=Zygosity.ZYGOSITY_UNKNOWN,
        origin=Origin.ORIGIN_UNKNOWN,
    )

    evidence = _facts(session.fill(_record(_diagnosis(duplication))))

    assert [_called(call) for call in evidence.calls] == [
        ('S-0101', '0/0', False, _HOM_REF),
        ('S-0102', '0/0', False, _HOM_REF),
        ('S-0103', './1', True, _NO_ZYGOSITY),
    ]


def test_a_uniparental_disomy_has_a_gap_for_each_block(session: _Session) -> None:
    session.put_set()
    disomy = Record.Variant(
        chrom='chr15',
        pos=1,
        ref='N',
        alt='<UPD>',
        end=101991189,
        parent_of_origin=Record.Variant.PARENT_OF_ORIGIN_MATERNAL,
    )

    filled = session.fill(_record(_diagnosis(disomy, inheritance=Record.CandidateDiagnosis.INHERITANCE_IMPRINTED)))

    facts = _facts(filled)
    assert ([gap.block for gap in facts.gaps], len(facts.calls)) == (list(_VARIANT_BLOCKS), 0)
    assert all('a uniparental disomy' in gap.reason for gap in facts.gaps)


@pytest.mark.parametrize(
    ('chrom', 'call', 'stated'),
    [
        ('chr2', {'gt': '0/1', 'carries': True, 'zygosity': 'het'}, ('0/1', True, _HET)),
        ('chr2', {'gt': '1|0', 'carries': True, 'zygosity': 'het'}, ('1|0', True, _HET)),
        ('chr2', {'gt': '1/1', 'carries': True, 'zygosity': 'hom_alt'}, ('1/1', True, _HOM_ALT)),
        ('chr2', {'gt': '1', 'carries': True, 'zygosity': 'hom_alt'}, ('1', True, _HOM_ALT)),
        ('chr2', {'gt': '0/0', 'carries': False, 'zygosity': 'hom_ref'}, ('0/0', False, _HOM_REF)),
        ('chr2', {'gt': './.', 'carries': None, 'zygosity': None}, ('./.', None, _NO_ZYGOSITY)),
        ('chr2', {'gt': './1', 'carries': True, 'zygosity': None}, ('./1', True, _NO_ZYGOSITY)),
        ('chrX', {'gt': '1', 'carries': True, 'zygosity': 'hom_alt'}, ('1', True, _HOM_ALT)),
        ('chrX', {'gt': '1/1', 'carries': True, 'zygosity': 'hom_alt'}, ('1/1', True, _HOM_ALT)),
        ('chrX', {'gt': '0', 'carries': False, 'zygosity': 'hom_ref'}, ('0', False, _HOM_REF)),
        ('chrX', {'gt': '0/1', 'carries': True, 'zygosity': 'het'}, ('0/1', True, _HET)),
        ('chrY', {'gt': '1', 'carries': True, 'zygosity': 'hom_alt'}, ('1', True, _HOM_ALT)),
        ('chrM', {'gt': '1/1', 'carries': True, 'zygosity': 'hom_alt'}, ('1/1', True, _HOM_ALT)),
    ],
)
def test_a_members_call_states_what_the_tables_state_of_it_whatever_the_chromosome_and_the_number_of_alleles(
    session: _Session, chrom: str, call: dict[str, object], stated: tuple[str, bool | None, Record.MemberCall.Zygosity]
) -> None:
    """A genotype of one allele on chrX and one of two state the same zygosity, as the tables do."""
    session.put_set([_row(f'{chrom}-5000-G-A', members=[_CHILD], calls={_CHILD: call})], members=[_CHILD])

    evidence = _facts(session.fill(_record(_diagnosis(_snv(5000, chrom=chrom, ref='G', alt='A')))))

    assert [_called(call) for call in evidence.calls] == [('S-0103', *stated)]


def test_a_call_whose_tables_state_no_genotype_text_holds_an_empty_one(session: _Session) -> None:
    session.put_set(
        sv=[
            {
                'chrom': 'chr10',
                'pos': 5000001,
                'end_pos': 5012000,
                'sv_type': 'DEL',
                _FATHER: _REFERENCE_CALL,
                _MOTHER: _REFERENCE_CALL,
                _CHILD: {'gt': None, 'carries': True, 'zygosity': 'het'},
            }
        ]
    )

    evidence = _facts(session.fill(_record(_diagnosis(_deletion()))))

    assert _called(evidence.calls[2]) == ('S-0103', '', True, _HET)


def test_a_zygosity_that_the_tables_of_these_versions_do_not_have_is_refused_with_its_word_member_and_variant(
    session: _Session,
) -> None:
    session.put_set([_row('chr2-1234567-C-T', calls={_MOTHER: {'gt': '0/1', 'carries': True, 'zygosity': 'mosaic'}})])

    with pytest.raises(
        candidate_diagnoses.TablesError,
        match=r"variants states the zygosity 'mosaic' for S-0102 at chr2:1234567 C>T,",
    ):
        session.fill(_record(_diagnosis(_snv())))


def test_a_zygosity_that_the_tables_of_these_versions_do_not_have_is_refused_before_any_service_is_asked(
    session: _Session,
) -> None:
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                hgvsg=_GENOMIC,
                genes=[_gene(99901, 'TSTA')],
                calls={_MOTHER: {'gt': '0/1', 'carries': True, 'zygosity': 'mosaic'}},
            )
        ]
    )
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [])})

    with pytest.raises(candidate_diagnoses.TablesError, match="states the zygosity 'mosaic'"):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)
    assert gene_disease.asked == []


def test_a_zygosity_that_is_not_read_on_a_row_that_no_variant_of_the_record_has_is_not_refused(
    session: _Session,
) -> None:
    session.put_set(
        [
            _row('chr2-1234567-C-T', calls={_MOTHER: {'gt': '0/1', 'carries': True, 'zygosity': 'het'}}),
            _row('chr2-1234567-C-G', calls={_MOTHER: {'gt': '0/1', 'carries': True, 'zygosity': 'mosaic'}}),
        ]
    )

    evidence = _facts(session.fill(_record(_diagnosis(_snv()))))

    assert [_called(call) for call in evidence.calls] == [
        ('S-0101', '0/0', False, _HOM_REF),
        ('S-0102', '0/1', True, _HET),
        ('S-0103', '0/0', False, _HOM_REF),
    ]


def test_a_member_who_was_not_sequenced_has_no_call(session: _Session) -> None:
    session.put_set(
        [_row('chr2-1234567-C-T', members=[_MOTHER, _CHILD])], members=[_MOTHER, _CHILD], not_sequenced=[_FATHER]
    )

    evidence = _facts(session.fill(_record(_diagnosis(_snv()))))

    assert [call.sample_id for call in evidence.calls] == ['S-0102', 'S-0103']


def test_the_calls_of_a_sequence_variant_state_the_version_of_the_tables(session: _Session) -> None:
    session.put_set([_row('chr2-1234567-C-T')], schema_version='0.5.7')

    evidence = _facts(session.fill(_record(_diagnosis(_snv()))))

    assert evidence.calls_source == Record.Source(name='variants', versions=['annotation tables: 0.5.7'])


def test_a_variant_of_a_family_without_a_sequenced_member_has_the_source_of_its_calls_and_no_call(
    session: _Session,
) -> None:
    session.put_set([_row('chr2-1234567-C-T', members=[])], members=[], not_sequenced=[_MOTHER, _CHILD])

    evidence = _facts(session.fill(_record(_diagnosis(_snv()))))

    assert (list(evidence.calls), evidence.calls_source.name, _calls_gap(evidence)[1]) == ([], 'variants', [])


def test_a_sample_that_the_manifest_lists_twice_as_sequenced_has_a_call_for_each_listing(session: _Session) -> None:
    carried = {'gt': '0/1', 'carries': True, 'zygosity': 'het'}
    session.put_set([_row('chr2-1234567-C-T', members=[_CHILD], calls={_CHILD: carried})], members=[_CHILD, _CHILD])

    evidence = _facts(session.fill(_record(_diagnosis(_snv()))))

    assert [_called(call) for call in evidence.calls] == [
        ('S-0103', '0/1', True, _HET),
        ('S-0103', '0/1', True, _HET),
    ]


def _annotation_gap(evidence: Record.VariantFacts) -> tuple[Record.Annotation, list[str]]:
    """The annotation of ``evidence``, and the reason of each line of its gaps for it."""
    return evidence.annotation, [gap.reason for gap in evidence.gaps if gap.block == Gap.BLOCK_ANNOTATION]


# The entries of an annotation's source under a manifest that pins no version, as `put_set` writes one where a
# test gives it no `source_versions`.
_TRANSCRIPTS_UNPINNED = ('Ensembl GeneModels: no version stated', 'RefSeq GeneModels: no version stated')


def _gene_without_mane_select(hgnc_id: int, symbol: str) -> dict[str, object]:
    """An entry of a row's ``genes`` for a gene that the tables state no MANE Select transcript of."""
    return _gene(
        hgnc_id,
        symbol,
        mane_select_transcript_id=None,
        mane_select_consequence=None,
        mane_select_hgvsc=None,
        mane_select_hgvsp=None,
    )


def _on_transcript(
    transcript_id: str, *, source: str, hgnc_id: int | None = 99901, **values: object
) -> dict[str, object]:
    """A row of ``transcripts`` for ``chr2-1234567-C-T`` on a transcript that is not canonical, but for ``values``."""
    return {
        'chrom': 'chr2',
        'pos': 1234567,
        'variant_id': 'chr2-1234567-C-T',
        'transcript_id': transcript_id,
        'source': source,
        'hgnc_id': hgnc_id,
        'is_canonical': False,
        **values,
    }


def _naming(accession: str) -> Record.Variant:
    """``chr2-1234567-C-T`` as a variant that names the transcript ``accession``."""
    variant = _snv()
    variant.transcript.CopyFrom(
        Record.TranscriptChoice(accession=accession, reason='The exon that holds the variant is in this one alone.')
    )
    return variant


def test_a_gene_without_a_mane_select_transcript_has_a_line_with_its_one_canonical_ensembl_transcript_and_no_choice(
    session: _Session,
) -> None:
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                hgvsg='NC_000002.12:g.1234567C>T',
                genes=[_gene_without_mane_select(99902, 'TSTN')],
            )
        ],
        transcripts=[
            _on_transcript(
                'NR_999902.1',
                source='RefSeq',
                hgnc_id=99902,
                is_canonical=True,
                consequences=['intron_variant'],
                hgvsc='NR_999902.1:n.64-8C>T',
            ),
            _on_transcript(
                'ENST00000999902.1',
                source='Ensembl',
                hgnc_id=99902,
                is_canonical=True,
                consequences=['splice_region_variant', 'non_coding_transcript_exon_variant'],
                hgvsc='ENST00000999902.1:n.12C>T',
                hgvsp=None,
            ),
            _on_transcript(
                'ENST00000999912.1',
                source='Ensembl',
                hgnc_id=99902,
                is_canonical=False,
                consequences=['intron_variant'],
                hgvsc='ENST00000999912.1:n.40+3C>T',
            ),
        ],
    )

    evidence = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99902'))))

    annotation, [reason] = _annotation_gap(evidence)
    assert annotation == Record.Annotation(
        hgvs_g='NC_000002.12:g.1234567C>T', source=Record.Source(name='variants', versions=_TRANSCRIPTS_UNPINNED)
    )
    assert reason.endswith('holds this variant: ENST00000999902.1.')


def test_a_gene_with_neither_a_mane_select_nor_a_canonical_ensembl_transcript_has_its_genomic_hgvs_and_a_line(
    session: _Session,
) -> None:
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                hgvsg='NC_000002.12:g.1234567C>T',
                genes=[_gene_without_mane_select(99902, 'TSTN')],
            )
        ],
        transcripts=[
            _on_transcript(
                'ENST00000999912.1',
                source='Ensembl',
                hgnc_id=99902,
                is_canonical=False,
                consequences=['intron_variant'],
                hgvsc='ENST00000999912.1:n.40+3C>T',
            ),
        ],
    )

    evidence = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99902'))))

    annotation, [reason] = _annotation_gap(evidence)
    assert annotation == Record.Annotation(
        hgvs_g='NC_000002.12:g.1234567C>T', source=Record.Source(name='variants', versions=_TRANSCRIPTS_UNPINNED)
    )
    assert 'no canonical Ensembl transcript' in reason


def test_a_gene_without_a_mane_select_transcript_and_with_two_canonical_ensembl_rows_has_a_line_that_names_both(
    session: _Session,
) -> None:
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                hgvsg='NC_000002.12:g.1234567C>T',
                genes=[_gene_without_mane_select(99902, 'TSTN')],
            )
        ],
        transcripts=[
            _on_transcript(
                transcript_id,
                source='Ensembl',
                hgnc_id=99902,
                is_canonical=True,
                consequences=['missense_variant'],
                hgvsc=f'{transcript_id}:c.401C>T',
            )
            for transcript_id in ('ENST00000999902.1', 'ENST00000999922.1')
        ],
    )

    evidence = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99902'))))

    annotation, [reason] = _annotation_gap(evidence)
    assert (annotation.transcript, list(annotation.consequences), annotation.hgvs_c) == ('', [], '')
    assert 'ENST00000999902.1, ENST00000999922.1' in reason


def test_a_variant_that_names_a_transcript_is_annotated_as_its_row_on_that_transcript_states_it(
    session: _Session,
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[
            _on_refseq(),
            _on_transcript(
                'NM_999903.2',
                source='RefSeq',
                consequences=['splice_donor_variant', 'intron_variant'],
                hgvsc='NM_999903.2:c.88+1C>T',
                hgvsp=None,
            ),
        ],
    )

    evidence = _facts(session.fill(_record(_diagnosis(_naming('NM_999903.2'), hgnc_id='HGNC:99901'))))

    assert (evidence.annotation, _annotation_gap(evidence)[1]) == (
        Record.Annotation(
            transcript='NM_999903.2',
            mane_select=False,
            hgvs_c='NM_999903.2:c.88+1C>T',
            hgvs_g='NC_000002.12:g.1234567C>T',
            consequences=['splice_donor_variant', 'intron_variant'],
            gene_symbol='TSTA',
            source=Record.Source(name='variants, transcripts', versions=_TRANSCRIPTS_UNPINNED),
        ),
        [],
    )


def test_the_consequences_shown_on_a_transcript_are_every_term_of_its_row_in_the_rows_order(
    session: _Session,
) -> None:
    """The row's order is not the pipeline's order of severity here, so a helper that sorted the terms would fail."""
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[
            _on_refseq(),
            _on_transcript(
                'NM_999903.2',
                source='RefSeq',
                consequences=['intron_variant', 'splice_donor_variant'],
            ),
        ],
    )

    evidence = _facts(session.fill(_record(_diagnosis(_naming('NM_999903.2'), hgnc_id='HGNC:99901'))))

    assert list(evidence.annotation.consequences) == ['intron_variant', 'splice_donor_variant']


def test_a_named_transcript_that_is_the_mane_select_transcript_of_the_gene_is_marked_as_it(
    session: _Session,
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[_on_refseq(hgvsc='NM_999901.1:c.401C>T', hgvsp='NP_999901.1:p.(Ser134Leu)')],
    )

    evidence = _facts(session.fill(_record(_diagnosis(_naming('NM_999901.1'), hgnc_id='HGNC:99901'))))

    assert (evidence.annotation.transcript, evidence.annotation.mane_select) == ('NM_999901.1', True)


def test_a_variant_that_names_the_mane_select_transcript_of_the_gene_is_annotated_as_one_that_names_none(
    session: _Session,
) -> None:
    """The HGVS names are those that `variants` states for the gene's MANE Select transcript."""
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                hgvsg='NC_000002.12:g.1234567C>T',
                genes=[
                    _gene(
                        99901,
                        'TSTA',
                        mane_select_transcript_id='NM_999901.1',
                        mane_select_consequence='missense_variant',
                        mane_select_hgvsc='NM_999901.1:c.401C>T',
                        mane_select_hgvsp='NP_999901.1:p.(Ser134Leu)',
                    )
                ],
            )
        ],
        transcripts=[_on_refseq(consequences=['missense_variant', 'splice_region_variant'], hgvsc=None, hgvsp=None)],
    )

    evidence = _facts(session.fill(_record(_diagnosis(_naming('NM_999901.1'), hgnc_id='HGNC:99901'))))

    assert (evidence.annotation, _annotation_gap(evidence)[1]) == (
        Record.Annotation(
            transcript='NM_999901.1',
            mane_select=True,
            hgvs_c='NM_999901.1:c.401C>T',
            hgvs_p='NP_999901.1:p.(Ser134Leu)',
            hgvs_g='NC_000002.12:g.1234567C>T',
            consequences=['missense_variant', 'splice_region_variant'],
            gene_symbol='TSTA',
            source=Record.Source(name='variants, transcripts', versions=_TRANSCRIPTS_UNPINNED),
        ),
        [],
    )


def test_a_named_canonical_ensembl_transcript_of_a_gene_with_a_mane_select_transcript_is_not_marked_as_it(
    session: _Session,
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[_on_refseq(), _on_ensembl('ENST00000999901.1', is_canonical=True)],
    )

    evidence = _facts(session.fill(_record(_diagnosis(_naming('ENST00000999901.1'), hgnc_id='HGNC:99901'))))

    assert (evidence.annotation.transcript, evidence.annotation.mane_select) == ('ENST00000999901.1', False)


def test_a_named_transcript_that_transcripts_holds_no_row_of_has_the_genomic_hgvs_alone_and_a_line_that_names_it(
    session: _Session,
) -> None:
    """Nothing of the gene's default stands in: not its accession, its consequence or its names."""
    session.put_set([_missense_row(hgnc_id=99901)], transcripts=[_on_refseq(), _on_ensembl()])

    evidence = _facts(session.fill(_record(_diagnosis(_naming('NM_999903.2'), hgnc_id='HGNC:99901'))))

    annotation, [reason] = _annotation_gap(evidence)
    assert annotation == Record.Annotation(
        hgvs_g='NC_000002.12:g.1234567C>T', source=Record.Source(name='variants', versions=_TRANSCRIPTS_UNPINNED)
    )
    assert 'no row of this variant on NM_999903.2' in reason
    assert 'another version' not in reason


def test_a_named_transcript_that_transcripts_holds_in_another_version_has_a_line_that_names_the_version_held(
    session: _Session,
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[
            _on_refseq(),
            _on_transcript(
                'NM_999903.3',
                source='RefSeq',
                consequences=['missense_variant'],
                hgvsc='NM_999903.3:c.7C>T',
            ),
        ],
    )

    evidence = _facts(session.fill(_record(_diagnosis(_naming('NM_999903.2'), hgnc_id='HGNC:99901'))))

    annotation, [reason] = _annotation_gap(evidence)
    assert (annotation.transcript, list(annotation.consequences), annotation.hgvs_c) == ('', [], '')
    assert 'no row of this variant on NM_999903.2' in reason
    assert 'another version of that accession: NM_999903.3' in reason


def test_a_named_transcript_whose_row_states_another_gene_has_a_line_that_names_both_genes(
    session: _Session,
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[
            _on_refseq(),
            _on_transcript(
                'NM_999909.1',
                source='RefSeq',
                hgnc_id=99909,
                consequences=['missense_variant'],
                hgvsc='NM_999909.1:c.7C>T',
            ),
        ],
    )

    evidence = _facts(session.fill(_record(_diagnosis(_naming('NM_999909.1'), hgnc_id='HGNC:99901'))))

    annotation, [reason] = _annotation_gap(evidence)
    assert (annotation.transcript, list(annotation.consequences), annotation.hgvs_c) == ('', [], '')
    assert 'HGNC:99909' in reason
    assert 'HGNC:99901' in reason


def test_a_named_transcript_whose_row_states_no_gene_has_the_genomic_hgvs_alone_and_a_line_that_says_so(
    session: _Session,
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[
            _on_refseq(),
            _on_transcript(
                'NR_999908.1',
                source='RefSeq',
                hgnc_id=None,
                consequences=['non_coding_transcript_exon_variant'],
                hgvsc='NR_999908.1:n.7C>T',
            ),
        ],
    )

    evidence = _facts(session.fill(_record(_diagnosis(_naming('NR_999908.1'), hgnc_id='HGNC:99901'))))

    annotation, [reason] = _annotation_gap(evidence)
    assert annotation == Record.Annotation(
        hgvs_g='NC_000002.12:g.1234567C>T', source=Record.Source(name='variants', versions=_TRANSCRIPTS_UNPINNED)
    )
    assert 'states no gene for NR_999908.1' in reason
    assert 'HGNC:99901' in reason


def test_a_missense_change_on_a_named_transcript_whose_row_states_no_gene_gets_no_policy_pick(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901, alphamissense_max=0.95)],
        transcripts=[
            _on_refseq(),
            _on_transcript(
                'ENST00000999908.1',
                source='Ensembl',
                hgnc_id=None,
                consequences=['missense_variant'],
                alphamissense_pathogenicity=0.95,
                alphamissense_is_isoform=False,
            ),
        ],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_naming('ENST00000999908.1'), hgnc_id='HGNC:99901')))

    evidence = _facts(filled)
    assert (_picked(evidence), _scores_line(evidence)) == ([(_ALPHAMISSENSE_MAX, 0.95, False, '')], [])


def test_one_variant_in_two_diagnoses_has_in_each_the_facts_on_the_transcript_that_it_names_there(
    session: _Session,
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[
            _on_refseq(),
            _on_transcript(
                'ENST00000999903.1',
                source='Ensembl',
                consequences=['intron_variant'],
            ),
        ],
    )
    record = _record(
        _diagnosis(_snv(), hgnc_id='HGNC:99901', ontology_id='MONDO:9999901'),
        _diagnosis(_naming('ENST00000999903.1'), hgnc_id='HGNC:99901', ontology_id='MONDO:9999902'),
    )

    filled = session.fill(record)

    assert [(facts.annotation.transcript, list(facts.annotation.consequences)) for facts in _all_facts(filled)] == [
        ('NM_999901.1', ['missense_variant']),
        ('ENST00000999903.1', ['intron_variant']),
    ]


def test_a_variant_of_a_diagnosis_without_a_gene_has_its_genomic_hgvs_and_a_line_on_the_missing_transcript(
    session: _Session,
) -> None:
    session.put_set([_row('chr2-1234567-C-T', hgvsg='NC_000002.12:g.1234567C>T', genes=[_gene(99901, 'TSTA')])])

    evidence = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id=''))))

    annotation, [reason] = _annotation_gap(evidence)
    assert annotation == Record.Annotation(
        hgvs_g='NC_000002.12:g.1234567C>T', source=Record.Source(name='variants', versions=_TRANSCRIPTS_UNPINNED)
    )
    assert 'names no gene' in reason


def test_a_variant_the_tables_annotate_on_no_transcript_of_the_gene_has_a_line_that_names_the_gene(
    session: _Session,
) -> None:
    session.put_set([_row('chr2-1234567-C-T', hgvsg='NC_000002.12:g.1234567C>T', genes=[_gene(99901, 'TSTA')])])

    evidence = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99909'))))

    annotation, [reason] = _annotation_gap(evidence)
    assert (annotation.hgvs_g, annotation.transcript) == ('NC_000002.12:g.1234567C>T', '')
    assert 'no transcript of HGNC:99909' in reason


def _population_gap(facts: Record.VariantFacts) -> tuple[bool, list[str]]:
    """Whether ``facts`` have a population block, and the reason of each line of their gaps for it."""
    return facts.HasField('population'), [gap.reason for gap in facts.gaps if gap.block == Gap.BLOCK_POPULATION]


def test_an_allele_that_no_gnomad_column_counts_has_a_population_block_of_its_source_alone_and_no_gap(
    session: _Session,
) -> None:
    session.put_set(
        [_row('chr2-1234567-C-T', gnomad_joint_ac=None, gnomad_genomes_ac=None, gnomad_exomes_ac=None)],
        source_versions=[('gnomad', 'SmallVariant', '4.1'), ('gnomad-exome', 'SmallVariant', '4.1')],
        gnomad_joint_archive='gnomad-joint-test.zip',
    )

    facts = _facts(session.fill(_record(_diagnosis(_snv()))))

    population_lines = [gap.reason for gap in facts.gaps if gap.block == Gap.BLOCK_POPULATION]
    assert (facts.population, population_lines) == (
        Record.Population(
            source=Record.Source(
                name='variants',
                versions=[
                    'gnomAD joint archive: file gnomad-joint-test.zip',
                    'gnomad SmallVariant: 4.1',
                    'gnomad-exome SmallVariant: 4.1',
                ],
            ),
        ),
        [],
    )


def test_an_allele_without_a_gnomad_entry_states_a_callsets_missing_version_in_its_source_and_in_no_gap(
    session: _Session,
) -> None:
    session.put_set(
        [_row('chr2-1234567-C-T', gnomad_joint_ac=None, gnomad_genomes_ac=None, gnomad_exomes_ac=None)],
        source_versions=[('gnomad', 'SmallVariant', '4.1')],
        gnomad_joint_archive='gnomad-joint-test.zip',
    )

    facts = _facts(session.fill(_record(_diagnosis(_snv()))))

    assert (list(facts.population.source.versions), _population_gap(facts)) == (
        [
            'gnomAD joint archive: file gnomad-joint-test.zip',
            'gnomad SmallVariant: 4.1',
            'gnomad-exome SmallVariant: no version stated',
        ],
        (True, []),
    )


def test_a_variant_on_chrm_has_no_population_block_and_a_gap_that_names_the_nuclear_callsets(
    session: _Session,
) -> None:
    session.put_set([_row('chrM-3243-A-G', gnomad_joint_ac=None, gnomad_genomes_ac=None, gnomad_exomes_ac=None)])
    homoplasmic = _snv(3243, chrom='chrM', ref='A', alt='G', zygosity=Zygosity.ZYGOSITY_HOMOPLASMIC)
    diagnosis = _diagnosis(homoplasmic, inheritance=Record.CandidateDiagnosis.INHERITANCE_MITOCHONDRIAL)

    facts = _facts(session.fill(_record(diagnosis)))

    held, [reason] = _population_gap(facts)
    assert not held
    assert 'the nuclear genome' in reason


def test_an_allele_with_a_joint_count_states_the_joint_count_homozygotes_and_frequency(session: _Session) -> None:
    # A power of two, which the tables' 32-bit column holds exactly.
    session.put_set(
        [_row('chr2-1234567-C-T', gnomad_joint_ac=5, gnomad_joint_hom=1, gnomad_joint_af=0.0000152587890625)]
    )

    population = _facts(session.fill(_record(_diagnosis(_snv())))).population

    assert population.joint == Record.JointCounts(allele_count=5, homozygotes=1, frequency=0.0000152587890625)


def test_an_allele_that_the_joint_archive_alone_holds_has_the_joint_counts_and_no_callset(session: _Session) -> None:
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                gnomad_joint_ac=9,
                gnomad_joint_hom=2,
                gnomad_joint_af=None,
                gnomad_genomes_ac=None,
                gnomad_exomes_ac=None,
            )
        ],
        source_versions=[('gnomad', 'SmallVariant', '4.1'), ('gnomad-exome', 'SmallVariant', '4.1')],
        gnomad_joint_archive='gnomad-joint-test.zip',
    )

    population = _facts(session.fill(_record(_diagnosis(_snv())))).population

    assert population == Record.Population(
        joint=Record.JointCounts(allele_count=9, homozygotes=2),
        source=Record.Source(
            name='variants',
            versions=[
                'gnomAD joint archive: file gnomad-joint-test.zip',
                'gnomad SmallVariant: 4.1',
                'gnomad-exome SmallVariant: 4.1',
            ],
        ),
    )


def test_a_callset_that_holds_the_allele_states_its_own_counts_and_each_of_its_groups_with_its_own(
    session: _Session,
) -> None:
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                gnomad_genomes_ac=3,
                gnomad_genomes_an=152000,
                gnomad_genomes_hom=1,
                gnomad_genomes_groups={
                    'ami': {'ac': 1, 'an': 900, 'hom': 0},
                    'nfe': {'ac': 2, 'an': 68000, 'hom': 1},
                },
                gnomad_exomes_ac=None,
            )
        ]
    )

    population = _facts(session.fill(_record(_diagnosis(_snv())))).population

    assert (population.genomes, population.HasField('exomes')) == (
        Record.CallsetCounts(
            allele_count=3,
            allele_number=152000,
            homozygotes=1,
            by_ancestry=[
                Record.AncestryCount(group='ami', allele_count=1, allele_number=900, homozygotes=0),
                Record.AncestryCount(group='nfe', allele_count=2, allele_number=68000, homozygotes=1),
            ],
        ),
        False,
    )


def test_an_allele_in_both_callsets_has_the_counts_of_each_and_no_sum_of_them(session: _Session) -> None:
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                gnomad_joint_ac=None,
                gnomad_genomes_ac=2,
                gnomad_genomes_an=100,
                gnomad_genomes_hom=1,
                gnomad_genomes_groups={'nfe': {'ac': 2, 'an': 60, 'hom': 1}},
                gnomad_exomes_ac=3,
                gnomad_exomes_an=200,
                gnomad_exomes_hom=0,
                gnomad_exomes_groups={'nfe': {'ac': 3, 'an': 140, 'hom': 0}},
            )
        ]
    )

    population = _facts(session.fill(_record(_diagnosis(_snv())))).population

    assert (population.HasField('joint'), population.genomes, population.exomes) == (
        False,
        Record.CallsetCounts(
            allele_count=2,
            allele_number=100,
            homozygotes=1,
            by_ancestry=[Record.AncestryCount(group='nfe', allele_count=2, allele_number=60, homozygotes=1)],
        ),
        Record.CallsetCounts(
            allele_count=3,
            allele_number=200,
            homozygotes=0,
            by_ancestry=[Record.AncestryCount(group='nfe', allele_count=3, allele_number=140, homozygotes=0)],
        ),
    )


def test_an_allele_without_a_joint_count_has_no_line_and_a_source_that_names_the_joint_archive_too(
    session: _Session,
) -> None:
    session.put_set(
        [_row('chr2-1234567-C-T', gnomad_joint_ac=None, gnomad_genomes_ac=2, gnomad_exomes_ac=3)],
        source_versions=[('gnomad', 'SmallVariant', '4.1'), ('gnomad-exome', 'SmallVariant', '4.1')],
        gnomad_joint_archive='gnomad-joint-test.zip',
    )

    facts = _facts(session.fill(_record(_diagnosis(_snv()))))

    assert (_population_gap(facts), list(facts.population.source.versions)) == (
        (True, []),
        [
            'gnomAD joint archive: file gnomad-joint-test.zip',
            'gnomad SmallVariant: 4.1',
            'gnomad-exome SmallVariant: 4.1',
        ],
    )


def test_a_count_of_zero_is_a_count_that_the_tables_state(session: _Session) -> None:
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                gnomad_joint_ac=0,
                gnomad_genomes_ac=0,
                gnomad_genomes_an=152000,
                gnomad_exomes_ac=None,
            )
        ]
    )

    population = _facts(session.fill(_record(_diagnosis(_snv())))).population

    assert (population.HasField('joint'), population.HasField('exomes'), population.genomes) == (
        True,
        False,
        Record.CallsetCounts(allele_count=0, allele_number=152000),
    )


def test_a_count_that_a_callset_does_not_state_is_left_unset_and_a_group_without_an_allele_count_left_out(
    session: _Session,
) -> None:
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                gnomad_genomes_ac=2,
                gnomad_genomes_an=None,
                gnomad_genomes_hom=None,
                gnomad_genomes_groups={
                    'afr': {'ac': 2, 'an': None, 'hom': None},
                    'nfe': {'ac': None, 'an': None, 'hom': None},
                },
            )
        ]
    )

    population = _facts(session.fill(_record(_diagnosis(_snv())))).population

    assert population.genomes == Record.CallsetCounts(
        allele_count=2, by_ancestry=[Record.AncestryCount(group='afr', allele_count=2)]
    )


def test_the_population_block_names_the_small_variant_entries_of_gnomad_and_none_of_its_other_datasets(
    session: _Session,
) -> None:
    session.put_set(
        [_row('chr2-1234567-C-T', gnomad_joint_ac=5)],
        source_versions=[
            ('gnomad', 'SmallVariant', '4.1'),
            ('gnomad', 'StructuralVariant', '4.1'),
            ('gnomad-exome', 'SmallVariant', '4.1'),
            ('gnomad', 'GeneScore', '2.1'),
        ],
        gnomad_joint_archive='gnomad-joint-test.zip',
    )

    population = _facts(session.fill(_record(_diagnosis(_snv())))).population

    assert list(population.source.versions) == [
        'gnomAD joint archive: file gnomad-joint-test.zip',
        'gnomad SmallVariant: 4.1',
        'gnomad-exome SmallVariant: 4.1',
    ]


def test_on_chrx_outside_the_pseudoautosomal_regions_a_callsets_hemizygotes_are_its_male_groups_allele_count(
    session: _Session,
) -> None:
    session.put_set(
        [
            _row(
                'chrX-5000000-G-A',
                gnomad_genomes_ac=6,
                gnomad_genomes_groups={'male': {'ac': 4}},
                gnomad_exomes_ac=2,
                gnomad_exomes_groups={'male': {'ac': 1}},
            )
        ]
    )

    population = _facts(session.fill(_record(_diagnosis(_snv(5000000, chrom='chrX', ref='G', alt='A'))))).population

    assert (population.genomes, population.exomes) == (
        Record.CallsetCounts(allele_count=6, hemizygotes=4),
        Record.CallsetCounts(allele_count=2, hemizygotes=1),
    )


@pytest.mark.parametrize(
    ('variant_id', 'chrom', 'pos'),
    [
        pytest.param('chrX-2000000-G-A', 'chrX', 2000000, id='the-first-pseudoautosomal-region'),
        pytest.param('chrX-155800000-G-A', 'chrX', 155800000, id='the-second-pseudoautosomal-region'),
        pytest.param('chr2-5000000-G-A', 'chr2', 5000000, id='an-autosome'),
    ],
)
def test_where_a_male_has_two_copies_no_count_of_hemizygotes_is_stated(
    session: _Session, variant_id: str, chrom: str, pos: int
) -> None:
    session.put_set([_row(variant_id, gnomad_genomes_ac=9, gnomad_genomes_groups={'male': {'ac': 4}})])

    population = _facts(session.fill(_record(_diagnosis(_snv(pos, chrom=chrom, ref='G', alt='A'))))).population

    assert population.genomes == Record.CallsetCounts(allele_count=9)


def test_on_chrx_a_callset_whose_entry_has_no_male_group_states_no_count_of_hemizygotes(
    session: _Session,
) -> None:
    session.put_set([_row('chrX-5000000-G-A', gnomad_genomes_ac=9, gnomad_genomes_groups={'afr': {'ac': 4}})])

    population = _facts(session.fill(_record(_diagnosis(_snv(5000000, chrom='chrX', ref='G', alt='A'))))).population

    assert not population.genomes.HasField('hemizygotes')


def _clinvar_gap(facts: Record.VariantFacts) -> tuple[bool, list[str]]:
    """Whether ``facts`` have a ClinVar block, and the reason of each line of their gaps for it."""
    return facts.HasField('clinvar'), [gap.reason for gap in facts.gaps if gap.block == Gap.BLOCK_CLINVAR]


def test_a_row_without_a_clinvar_record_reads_as_no_record_in_the_tables(session: _Session) -> None:
    session.put_set(
        [_row('chr2-1234567-C-T', clinvar_accession=None, clinvar_classification=None, clinvar_stars=None)],
        source_versions=[('clinvar', 'SmallVariant', '20260928')],
    )

    evidence = _facts(session.fill(_record(_diagnosis(_snv()))))

    assert evidence.clinvar == Record.ClinVar(
        no_record=True, source=Record.Source(name='variants', versions=['clinvar SmallVariant: 20260928'])
    )


def test_tables_made_without_clinvar_have_a_gap_and_no_clinvar_block(session: _Session) -> None:
    clinvar_columns = ['clinvar_accession', 'clinvar_classification', 'clinvar_stars', 'clinvar_conditions']
    session.put_set([_row('chr2-1234567-C-T')], without=clinvar_columns, omitted_columns=clinvar_columns)

    evidence = _facts(session.fill(_record(_diagnosis(_snv()))))

    held, [reason] = _clinvar_gap(evidence)
    assert not held
    assert 'made without ClinVar' in reason


def test_tables_made_without_clinvar_are_not_judged_on_the_clinvar_types_that_their_manifest_pins(
    session: _Session,
) -> None:
    clinvar_columns = ['clinvar_accession', 'clinvar_classification', 'clinvar_stars', 'clinvar_conditions']
    session.put_set(
        [_row('chr2-1234567-C-T')],
        without=clinvar_columns,
        omitted_columns=clinvar_columns,
        source_versions=[('clinvar', 'StructuralVariant', '20260928')],
    )

    evidence = _facts(session.fill(_record(_diagnosis(_snv()))))

    held, [reason] = _clinvar_gap(evidence)
    assert not held
    assert 'made without ClinVar' in reason


def test_a_clinvar_record_without_review_stars_is_a_gap_and_not_a_record_of_no_stars(session: _Session) -> None:
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                clinvar_accession='VCV000999901',
                clinvar_classification='Pathogenic',
                clinvar_stars=None,
            )
        ]
    )

    evidence = _facts(session.fill(_record(_diagnosis(_snv()))))

    held, [reason] = _clinvar_gap(evidence)
    assert not held
    assert 'VCV000999901 states no review stars' in reason


def test_a_clinvar_record_has_every_condition_and_the_whole_classification_that_the_tables_state(
    session: _Session,
) -> None:
    classification = 'Conflicting classifications of pathogenicity; association; drug response; other; risk factor'
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                clinvar_accession='RCV000999901',
                clinvar_classification=classification,
                clinvar_stars=1,
                clinvar_conditions=[f'Invented syndrome {number}' for number in range(1, 152)],
            )
        ]
    )

    evidence = _facts(session.fill(_record(_diagnosis(_snv()))))

    assert (evidence.clinvar.variation_id, evidence.clinvar.classification) == ('RCV000999901', classification)
    assert list(evidence.clinvar.conditions) == [f'Invented syndrome {number}' for number in range(1, 152)]
    assert _clinvar_gap(evidence)[1] == []


def test_an_insertion_of_2500_bases_has_its_names_as_the_tables_write_them_out(session: _Session) -> None:
    inserted = 'ACGTG' * 500
    genomic = f'NC_000002.12:g.1234567_1234568ins{inserted}'
    coding = f'NM_999901.1:c.401_402ins{inserted}'
    protein = f'NP_999901.1:p.(Ser134_Leu135ins{"AlaGly" * 400})'
    session.put_set(
        [
            _row(
                f'chr2-1234567-C-C{inserted}',
                hgvsg=genomic,
                genes=[
                    _gene(
                        99901,
                        'TSTA',
                        mane_select_consequence='inframe_insertion',
                        mane_select_hgvsc=coding,
                        mane_select_hgvsp=protein,
                    )
                ],
            )
        ]
    )

    filled = session.fill(_record(_diagnosis(_snv(alt=f'C{inserted}'), hgnc_id='HGNC:99901')))

    annotation = _facts(filled).annotation
    assert (annotation.hgvs_g, annotation.hgvs_c, annotation.hgvs_p) == (genomic, coding, protein)


def test_a_line_of_a_gap_names_every_version_of_a_transcript_that_the_tables_hold_whatever_its_length(
    session: _Session,
) -> None:
    versions = [f'NM_999903.{version}' for version in range(3, 43)]
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[
            _on_refseq(),
            *(
                _on_transcript(
                    accession,
                    source='RefSeq',
                    consequences=['missense_variant'],
                    hgvsc=f'{accession}:c.7C>T',
                )
                for accession in versions
            ),
        ],
    )

    evidence = _facts(session.fill(_record(_diagnosis(_naming('NM_999903.2'), hgnc_id='HGNC:99901'))))

    _, [reason] = _annotation_gap(evidence)
    assert reason.endswith(f'another version of that accession: {", ".join(sorted(versions))}.')


def test_a_value_of_the_tables_that_the_record_has_no_form_for_is_refused_before_any_service_is_asked(
    session: _Session,
) -> None:
    """Five review stars, where a ClinVar record has at most four."""
    session.put_set(
        [_missense_row(clinvar_accession='VCV000999901', clinvar_classification='Pathogenic', clinvar_stars=5)]
    )
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [])})

    with pytest.raises(
        candidate_diagnoses.TablesError,
        match=r"^the family's tables hold a value in the clinvar of chr2:1234567 C>T that .*clinvar\.review_stars",
    ):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)
    assert gene_disease.asked == []


def test_a_count_below_zero_in_the_tables_is_refused_with_the_call_named_before_any_service_is_asked(
    session: _Session,
) -> None:
    called = {'gt': '0/1', 'carries': True, 'zygosity': 'het', 'dp': -1}
    session.put_set([{**_missense_row(), _MOTHER: called}])
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [])})

    with pytest.raises(
        candidate_diagnoses.TablesError,
        match=r'^the call of S-0102 at chr2:1234567 C>T in .*variants states -1 as dp',
    ):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)
    assert gene_disease.asked == []


def test_a_row_without_a_call_for_a_sequenced_member_is_refused_with_the_member_named(session: _Session) -> None:
    session.put_set([{**_row('chr2-1234567-C-T'), _MOTHER: None}])

    with pytest.raises(candidate_diagnoses.TablesError, match=r'variants holds no call of S-0102 at chr2:1234567 C>T'):
        session.fill(_record(_diagnosis(_snv())))


def _picked(evidence: Record.VariantFacts) -> list[tuple[Record.PredictorScore.Predictor, float, bool, str]]:
    return [(score.predictor, score.score, score.policy_pick, score.points) for score in evidence.scores]


def _scores_line(evidence: Record.VariantFacts) -> list[str]:
    """The reason of each line of the gaps of ``evidence`` that is about its scores."""
    return [gap.reason for gap in evidence.gaps if gap.block == Gap.BLOCK_SCORES]


def _on_refseq(**values: object) -> dict[str, object]:
    """The row of ``transcripts`` for ``chr2-1234567-C-T`` on the RefSeq transcript that ``_missense_row`` shows.

    As in a family's tables, the row is a canonical one and holds no AlphaMissense score.
    """
    return {
        'chrom': 'chr2',
        'pos': 1234567,
        'variant_id': 'chr2-1234567-C-T',
        'transcript_id': 'NM_999901.1',
        'consequences': ['missense_variant'],
        'source': 'RefSeq',
        'hgnc_id': 99901,
        'is_canonical': True,
        'protein_pos': '134/666',
        'amino_acids': 'S/L',
        **values,
    }


def _on_ensembl(transcript_id: str = 'ENST00000999901.1', **values: object) -> dict[str, object]:
    """The row of ``transcripts`` for ``chr2-1234567-C-T`` on the canonical Ensembl transcript of the same gene.

    It states the protein change of ``_on_refseq`` and a score of AlphaMissense's main file, but for ``values``.
    """
    return {
        'chrom': 'chr2',
        'pos': 1234567,
        'variant_id': 'chr2-1234567-C-T',
        'transcript_id': transcript_id,
        'consequences': ['missense_variant'],
        'source': 'Ensembl',
        'hgnc_id': 99901,
        'is_canonical': True,
        'protein_pos': '134/666',
        'amino_acids': 'S/L',
        'alphamissense_pathogenicity': 0.95,
        'alphamissense_is_isoform': False,
        **values,
    }


def test_a_missense_change_whose_gene_the_policy_gives_a_predictor_the_tables_do_not_score_has_a_line_and_no_pick(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set([_missense_row(hgnc_id=99902, revel=0.71)], transcripts=[_on_refseq(hgnc_id=99902)])
    policy = _policy(tmp_path, default='AlphaMissense', genes={'HGNC:99902': 'BayesDel'})

    filled = session.fill_under(policy, _record(_diagnosis(_snv(), hgnc_id='HGNC:99902')))

    evidence = _facts(filled)
    assert (_picked(evidence), _scores_line(evidence)) == (
        [(_REVEL, 0.71, False, '')],
        ["The family's tables hold no BayesDel score on NM_999901.1."],
    )


def test_under_the_packaged_policy_a_missense_change_has_each_score_of_variants_with_its_source(
    session: _Session,
) -> None:
    """Which predictor the packaged policy selects is not this test's: it reads the scores that are not the pick."""
    session.put_set(
        [_missense_row(hgnc_id=99901, revel=0.71, spliceai_max=0.04)],
        source_versions=[('REVEL', 'SmallVariant', '1.3'), ('spliceAI', 'SmallVariant', '2.0_filtered')],
    )

    filled = session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))

    assert [
        (score.predictor, score.score, score.source.name, list(score.source.versions))
        for score in _facts(filled).scores
        if not score.policy_pick
    ] == [
        (_REVEL, 0.71, 'variants', ['REVEL SmallVariant: 1.3']),
        (_SPLICEAI_MAX, 0.04, 'variants', ['spliceAI SmallVariant: 2.0_filtered']),
    ]


def test_alphamissense_as_the_policys_predictor_is_the_score_of_the_genes_canonical_ensembl_row(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[
            _on_refseq(protein_pos='134/666', amino_acids='S/L'),
            _on_ensembl(
                protein_pos='134/666',
                amino_acids='S/L',
                alphamissense_pathogenicity=0.95,
                alphamissense_is_isoform=False,
            ),
        ],
        source_versions=[('alphaMissense', 'SmallVariant', '20230919')],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))

    assert list(_facts(filled).scores) == [
        Record.PredictorScore(
            predictor=_ALPHAMISSENSE,
            score=0.95,
            policy_pick=True,
            points='2.0',
            source=Record.Source(name='transcripts', versions=['alphaMissense SmallVariant: 20230919']),
        )
    ]


@pytest.mark.parametrize(
    'transcripts',
    [
        pytest.param([_on_refseq()], id='no-canonical-ensembl-row'),
        pytest.param(
            [_on_refseq(), _on_ensembl('ENST00000999901.1'), _on_ensembl('ENST00000999902.1')],
            id='two-canonical-ensembl-rows',
        ),
        pytest.param([_on_refseq(), _on_ensembl(protein_pos='101/633')], id='another-protein-position'),
        pytest.param([_on_refseq(), _on_ensembl(amino_acids='S/F')], id='other-amino-acids'),
        pytest.param([_on_refseq(), _on_ensembl(is_canonical=False)], id='an-ensembl-row-that-is-not-canonical'),
        pytest.param([_on_refseq(), _on_ensembl(hgnc_id=99909)], id='the-canonical-row-of-another-gene'),
    ],
)
def test_a_mane_select_refseq_transcript_whose_protein_change_no_one_canonical_ensembl_row_states_has_a_line_on_that(
    session: _Session, tmp_path: pathlib.Path, transcripts: list[dict[str, object]]
) -> None:
    session.put_set([_missense_row(hgnc_id=99901)], transcripts=transcripts)
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))

    evidence = _facts(filled)
    [line] = _scores_line(evidence)
    assert _picked(evidence) == []
    assert line == (
        "The family's tables hold no AlphaMissense score on NM_999901.1: no one canonical Ensembl row of the gene "
        'states its protein change.'
    )


def test_a_mane_select_refseq_transcript_whose_scoring_row_holds_no_score_has_a_line_on_the_main_file(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[_on_refseq(), _on_ensembl(alphamissense_pathogenicity=None)],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))

    evidence = _facts(filled)
    assert (_picked(evidence), _scores_line(evidence)) == (
        [],
        ["The family's tables hold no AlphaMissense score of the predictor's main file on NM_999901.1."],
    )


def test_a_term_that_variants_states_for_a_mane_select_transcript_without_a_row_is_a_line_and_no_consequence(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    """The one term is the first of a list that the tables do not hold, so it is not written as the list."""
    missense = _gene(99901, 'TSTA', mane_select_transcript_id='NM_999901.1', mane_select_consequence='missense_variant')
    session.put_set(
        [_row('chr2-1234567-C-T', hgvsg=_GENOMIC, genes=[missense], revel=0.71)], transcripts=[_on_ensembl()]
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))

    evidence = _facts(filled)
    annotation, [line] = _annotation_gap(evidence)
    assert (annotation.transcript, list(annotation.consequences)) == ('NM_999901.1', [])
    assert line == (
        "The family's `variants` table states missense_variant as the most severe consequence on NM_999901.1, and "
        'their `transcripts` table holds no row of this variant on it, so the annotation holds no consequence.'
    )
    assert (_picked(evidence), _scores_line(evidence)) == ([(_REVEL, 0.71, False, '')], [])


def test_a_mane_select_transcript_without_a_row_for_which_variants_states_no_term_has_no_consequence_and_no_line(
    session: _Session,
) -> None:
    unstated = _gene(99901, 'TSTA', mane_select_transcript_id='NM_999901.1', mane_select_consequence=None)
    session.put_set([_row('chr2-1234567-C-T', hgvsg=_GENOMIC, genes=[unstated])], transcripts=[])

    evidence = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))))

    annotation, lines = _annotation_gap(evidence)
    assert (annotation.transcript, list(annotation.consequences), lines) == ('NM_999901.1', [], [])


def test_a_mane_select_refseq_transcript_whose_row_states_no_protein_change_has_a_line_on_that(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[_on_refseq(protein_pos=None, amino_acids=None), _on_ensembl(protein_pos=None, amino_acids=None)],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))

    evidence = _facts(filled)
    [line] = _scores_line(evidence)
    assert _picked(evidence) == []
    assert line == (
        "The family's tables hold no AlphaMissense score on NM_999901.1: its row of `transcripts` states no "
        'protein change.'
    )


@pytest.mark.parametrize(
    ('alphamissense_max', 'alphamissense_pathogenicity', 'named'),
    [
        pytest.param(1.5, 0.95, r'\.variants\.alphamissense_max holds .* for chr2-1234567-C-T: ', id='of-variants'),
        pytest.param(
            0.62,
            1.5,
            r'\.transcripts\.alphamissense_pathogenicity holds .* for chr2-1234567-C-T on ENST00000999901\.1: ',
            id='of-transcripts',
        ),
    ],
)
def test_a_score_outside_its_predictors_range_is_refused_before_any_service_is_asked(
    session: _Session, alphamissense_max: float, alphamissense_pathogenicity: float, named: str
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901, alphamissense_max=alphamissense_max)],
        transcripts=[_on_refseq(), _on_ensembl(alphamissense_pathogenicity=alphamissense_pathogenicity)],
    )
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [])})

    with pytest.raises(candidate_diagnoses.TablesError, match=named):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)
    assert gene_disease.asked == []


def test_a_score_outside_its_predictors_range_on_a_row_of_no_variant_of_the_record_is_not_refused(
    session: _Session,
) -> None:
    session.put_set([_row('chr2-1234567-C-T', revel=0.71), _row('chr2-1234567-C-G', alphamissense_max=1.5)])

    filled = session.fill(_record(_diagnosis(_snv())))

    assert [(score.predictor, score.score) for score in _facts(filled).scores] == [(_REVEL, 0.71)]


def test_a_canonical_refseq_row_with_a_score_is_not_taken_for_the_policys_predictor(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[_on_refseq(is_canonical=True, alphamissense_pathogenicity=0.95, alphamissense_is_isoform=False)],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))

    assert _picked(_facts(filled)) == []


def test_the_policys_pick_on_a_named_ensembl_transcript_is_the_score_of_its_own_row(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[
            _on_refseq(),
            _on_ensembl('ENST00000999901.1', alphamissense_pathogenicity=0.95),
            _on_ensembl('ENST00000999903.1', is_canonical=False, alphamissense_pathogenicity=0.12),
        ],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_naming('ENST00000999903.1'), hgnc_id='HGNC:99901')))

    assert _picked(_facts(filled)) == [(_ALPHAMISSENSE, 0.12, True, '-1.0')]


def test_the_policys_pick_on_a_named_mane_select_transcript_is_the_score_of_the_genes_canonical_ensembl_row(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[
            _on_refseq(protein_pos='134/666', amino_acids='S/L'),
            _on_ensembl(protein_pos='134/666', amino_acids='S/L', alphamissense_pathogenicity=0.95),
        ],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_naming('NM_999901.1'), hgnc_id='HGNC:99901')))

    assert _picked(_facts(filled)) == [(_ALPHAMISSENSE, 0.95, True, '2.0')]


def test_a_variant_that_names_a_transcript_of_a_gene_without_a_mane_select_transcript_has_the_facts_on_it(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [_row('chr2-1234567-C-T', hgvsg=_GENOMIC, genes=[_gene_without_mane_select(99901, 'TSTA')])],
        transcripts=[_on_ensembl('ENST00000999901.1', alphamissense_pathogenicity=0.95)],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_naming('ENST00000999901.1'), hgnc_id='HGNC:99901')))

    evidence = _facts(filled)
    assert (evidence.annotation.transcript, _annotation_gap(evidence)[1], _picked(evidence)) == (
        'ENST00000999901.1',
        [],
        [(_ALPHAMISSENSE, 0.95, True, '2.0')],
    )


def test_a_named_refseq_transcript_that_is_not_mane_select_takes_no_score_of_another_transcript(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    """The gene's canonical Ensembl row states the same protein change, and its score is not taken."""
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[
            _on_refseq(),
            _on_ensembl(protein_pos='134/666', amino_acids='S/L', alphamissense_pathogenicity=0.95),
            _on_transcript(
                'NM_999903.2',
                source='RefSeq',
                consequences=['missense_variant'],
                protein_pos='134/666',
                amino_acids='S/L',
            ),
        ],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_naming('NM_999903.2'), hgnc_id='HGNC:99901')))

    evidence = _facts(filled)
    assert _picked(evidence) == []
    assert _scores_line(evidence) == [
        "The family's tables hold no AlphaMissense score on NM_999903.2, a RefSeq transcript that is not MANE Select."
    ]


def test_a_named_ensembl_transcript_with_an_isoform_prediction_alone_has_no_pick_and_a_line(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[
            _on_refseq(),
            _on_ensembl(
                'ENST00000999903.1',
                is_canonical=False,
                alphamissense_pathogenicity=0.33,
                alphamissense_is_isoform=True,
            ),
        ],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_naming('ENST00000999903.1'), hgnc_id='HGNC:99901')))

    evidence = _facts(filled)
    assert ([score.predictor for score in evidence.scores if score.policy_pick], _scores_line(evidence)) == (
        [],
        ["The family's tables hold no AlphaMissense score of the predictor's main file on ENST00000999903.1."],
    )


def test_an_isoform_prediction_on_a_named_ensembl_transcript_is_a_score_of_its_own_without_points(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[
            _on_refseq(),
            _on_ensembl(
                'ENST00000999903.1',
                is_canonical=False,
                alphamissense_pathogenicity=0.33,
                alphamissense_is_isoform=True,
            ),
        ],
        source_versions=[('alphaMissense', 'SmallVariant', '20230919')],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_naming('ENST00000999903.1'), hgnc_id='HGNC:99901')))

    assert list(_facts(filled).scores) == [
        Record.PredictorScore(
            predictor=_ALPHAMISSENSE_ISOFORM,
            score=0.33,
            source=Record.Source(name='transcripts', versions=['alphaMissense SmallVariant: 20230919']),
        )
    ]


def test_a_variant_that_is_a_missense_change_on_the_named_transcript_alone_gets_the_policys_pick_on_it(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                hgvsg=_GENOMIC,
                genes=[_gene(99901, 'TSTA', mane_select_consequence='intron_variant')],
            )
        ],
        transcripts=[
            _on_refseq(consequences=['intron_variant']),
            _on_transcript(
                'ENST00000999903.1',
                source='Ensembl',
                consequences=['missense_variant'],
                alphamissense_pathogenicity=0.95,
                alphamissense_is_isoform=False,
            ),
        ],
    )
    record = _record(
        _diagnosis(_snv(), hgnc_id='HGNC:99901', ontology_id='MONDO:9999901'),
        _diagnosis(_naming('ENST00000999903.1'), hgnc_id='HGNC:99901', ontology_id='MONDO:9999902'),
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    on_default, on_named = _all_facts(session.fill_under(policy, record))

    assert (_picked(on_default), _picked(on_named)) == ([], [(_ALPHAMISSENSE, 0.95, True, '2.0')])


def test_a_missense_change_without_the_policys_pick_keeps_the_scores_the_tables_hold_beside_its_line(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [_missense_row(revel=0.71, alphamissense_max=0.62)],
        transcripts=[_on_refseq(), _on_ensembl(alphamissense_pathogenicity=None)],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))

    evidence = _facts(filled)
    assert (_picked(evidence), _scores_line(evidence)) == (
        [(_REVEL, 0.71, False, ''), (_ALPHAMISSENSE_MAX, 0.62, False, '')],
        ["The family's tables hold no AlphaMissense score of the predictor's main file on NM_999901.1."],
    )


def test_with_a_cache_directory_a_later_call_does_not_ask_again_for_what_an_earlier_one_was_answered(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set([_missense_row()])
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [])})
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    with session.serving(gene_disease=gene_disease):
        candidate_diagnoses.fill(record, cache_dir=tmp_path / 'answers')
        candidate_diagnoses.fill(record, cache_dir=tmp_path / 'answers')

    assert gene_disease.asked == ['HGNC:99901']


def test_a_variant_whose_row_lists_a_missense_change_after_a_more_severe_term_gets_the_policys_pick(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                hgvsg=_GENOMIC,
                genes=[_gene(99901, 'TSTA', mane_select_consequence='splice_donor_variant')],
                revel=0.71,
            )
        ],
        transcripts=[
            _on_refseq(consequences=['splice_donor_variant', 'missense_variant']),
            _on_ensembl(consequences=['splice_donor_variant', 'missense_variant'], alphamissense_pathogenicity=0.95),
        ],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))

    evidence = _facts(filled)
    assert (list(evidence.annotation.consequences), _picked(evidence), _scores_line(evidence)) == (
        ['splice_donor_variant', 'missense_variant'],
        [(_ALPHAMISSENSE, 0.95, True, '2.0'), (_REVEL, 0.71, False, '')],
        [],
    )


def test_a_variant_whose_row_lists_no_missense_change_gets_no_policy_pick_and_no_line(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    """The canonical Ensembl row holds a score of the policy's predictor, which is not asked for."""
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                hgvsg=_GENOMIC,
                genes=[_gene(99901, 'TSTA', mane_select_consequence='splice_region_variant')],
                revel=0.71,
            )
        ],
        transcripts=[
            _on_refseq(consequences=['splice_region_variant', 'synonymous_variant']),
            _on_ensembl(consequences=['splice_region_variant', 'synonymous_variant'], alphamissense_pathogenicity=0.95),
        ],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))

    evidence = _facts(filled)
    assert (_picked(evidence), _scores_line(evidence)) == ([(_REVEL, 0.71, False, '')], [])


def test_of_two_canonical_ensembl_rows_of_the_gene_the_one_with_the_same_protein_change_gives_the_policys_score(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[
            _on_refseq(protein_pos='134/666', amino_acids='S/L'),
            _on_ensembl(
                'ENST00000999901.1', protein_pos='134/666', amino_acids='S/L', alphamissense_pathogenicity=0.95
            ),
            _on_ensembl(
                'ENST00000999902.1', protein_pos='101/633', amino_acids='S/L', alphamissense_pathogenicity=0.33
            ),
        ],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))

    assert _picked(_facts(filled)) == [(_ALPHAMISSENSE, 0.95, True, '2.0')]


def test_a_score_of_the_tables_equal_to_the_policys_pick_of_the_same_predictor_is_written_beside_the_pick(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901, alphamissense_max=0.95, revel=0.71)],
        transcripts=[_on_refseq(), _on_ensembl(alphamissense_pathogenicity=0.95)],
    )
    policy = _policy(tmp_path, default='AlphaMissense')

    filled = session.fill_under(policy, _record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))

    assert _picked(_facts(filled)) == [
        (_ALPHAMISSENSE, 0.95, True, '2.0'),
        (_REVEL, 0.71, False, ''),
        (_ALPHAMISSENSE_MAX, 0.95, False, ''),
    ]


def test_a_variant_that_is_no_missense_change_has_the_tables_scores_and_no_line_on_the_policys_pick(
    session: _Session,
) -> None:
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                hgvsg=_GENOMIC,
                genes=[_gene(99901, 'TSTA', mane_select_consequence='frameshift_variant')],
                spliceai_max=0.31,
            )
        ]
    )

    evidence = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))))

    assert (_picked(evidence), _scores_line(evidence)) == ([(_SPLICEAI_MAX, 0.31, False, '')], [])


def test_a_variant_that_no_source_scores_has_a_gap_for_its_scores(session: _Session) -> None:
    session.put_set(
        [
            _row(
                'chr2-1234567-C-T',
                genes=[_gene(99901, 'TSTA', mane_select_consequence='frameshift_variant')],
                revel=None,
                alphamissense_max=None,
                spliceai_max=None,
            )
        ]
    )

    evidence = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))))

    [line] = _scores_line(evidence)
    assert _picked(evidence) == []
    assert 'tables hold no' in line


def test_a_named_ensembl_transcript_has_the_regional_constraint_and_the_mpc_score_of_its_own_row(
    session: _Session,
) -> None:
    """The gene's canonical Ensembl row states other values, which are not taken."""
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[
            _on_refseq(),
            _on_ensembl(mcr_oe=0.375, mcr_high_coverage=True, mpc=1.5),
            _on_transcript('ENST00000999907.1', source='Ensembl', mcr_oe=0.75, mcr_high_coverage=True, mpc=0.5),
        ],
    )

    filled = session.fill(_record(_diagnosis(_naming('ENST00000999907.1'), hgnc_id='HGNC:99901')))

    constraint = _facts(filled).constraint
    assert (constraint.regional_missense.observed_expected, constraint.mpc) == (0.75, 0.5)


@pytest.mark.parametrize(
    ('variant', 'hgnc_id'),
    [
        pytest.param(_naming('NM_999903.2'), 'HGNC:99901', id='a-refseq-transcript-that-is-not-mane-select'),
        pytest.param(_snv(), '', id='a-diagnosis-without-a-gene'),
    ],
)
def test_a_variant_without_a_row_that_scores_its_transcript_has_the_genomic_constraint_alone_under_variants(
    session: _Session, variant: Record.Variant, hgnc_id: str
) -> None:
    """The gene's canonical Ensembl row states a regional constraint and an MPC score, which are not taken."""
    session.put_set(
        [_missense_row(hgnc_id=99901, genomic_constraint_z=2.75)],
        transcripts=[
            _on_refseq(),
            _on_ensembl(mcr_oe=0.375, mcr_high_coverage=True, mpc=1.5),
            _on_transcript('NM_999903.2', source='RefSeq', protein_pos='134/666', amino_acids='S/L'),
        ],
        joined_files=[('mcr', 'regional.tsv'), ('mpc', 'mpc.tsv'), ('genomic_constraint', 'genomic.txt')],
    )

    filled = session.fill(_record(_diagnosis(variant, hgnc_id=hgnc_id)))

    assert _facts(filled).constraint == Record.Constraint(
        genomic_z=2.75, source=Record.Source(name='variants', versions=['genomic_constraint: file genomic.txt'])
    )


@pytest.mark.parametrize(
    'transcripts',
    [
        pytest.param(
            [_on_refseq(), _on_ensembl(is_canonical=False, mcr_oe=0.375, mpc=1.5)],
            id='an-ensembl-row-that-is-not-canonical',
        ),
        pytest.param(
            [_on_refseq(), _on_ensembl(hgnc_id=99909, mcr_oe=0.375, mpc=1.5)], id='the-canonical-row-of-another-gene'
        ),
        pytest.param(
            [
                _on_refseq(),
                _on_ensembl('ENST00000999901.1', mcr_oe=0.375, mpc=1.5),
                _on_ensembl('ENST00000999902.1', mcr_oe=0.375, mpc=1.5),
            ],
            id='two-canonical-ensembl-rows',
        ),
    ],
)
def test_a_mane_select_refseq_transcript_that_no_one_canonical_ensembl_row_scores_has_the_genomic_constraint_alone(
    session: _Session, transcripts: list[dict[str, object]]
) -> None:
    session.put_set([_missense_row(hgnc_id=99901, genomic_constraint_z=2.75)], transcripts=transcripts)

    constraint = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))).constraint

    assert (constraint.genomic_z, constraint.HasField('regional_missense'), constraint.HasField('mpc')) == (
        2.75,
        False,
        False,
    )


@pytest.mark.parametrize(
    ('genomic_z', 'mcr_oe', 'mpc', 'tables', 'files'),
    [
        pytest.param(
            2.75,
            0.375,
            1.5,
            'variants, transcripts',
            ['genomic_constraint: file genomic.txt', 'mcr: file regional.tsv', 'mpc: file mpc.tsv'],
            id='all-three-values',
        ),
        pytest.param(None, 0.375, 1.5, 'transcripts', ['mcr: file regional.tsv', 'mpc: file mpc.tsv'], id='no-z-score'),
        pytest.param(
            2.75, None, None, 'variants', ['genomic_constraint: file genomic.txt'], id='neither-ratio-nor-mpc'
        ),
        pytest.param(None, 0.375, None, 'transcripts', ['mcr: file regional.tsv'], id='the-ratio-alone'),
        pytest.param(None, None, 1.5, 'transcripts', ['mpc: file mpc.tsv'], id='the-mpc-alone'),
    ],
)
def test_the_source_of_a_constraint_block_names_the_tables_and_the_files_of_the_values_written_and_no_other(
    session: _Session, genomic_z: float | None, mcr_oe: float | None, mpc: float | None, tables: str, files: list[str]
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901, genomic_constraint_z=genomic_z)],
        transcripts=[_on_refseq(), _on_ensembl(mcr_oe=mcr_oe, mpc=mpc)],
        joined_files=[('mcr', 'regional.tsv'), ('mpc', 'mpc.tsv'), ('genomic_constraint', 'genomic.txt')],
    )

    constraint = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))).constraint

    assert constraint.source == Record.Source(name=tables, versions=files)


@pytest.mark.parametrize(
    ('genomic_z', 'mcr_oe', 'mpc', 'field'),
    [
        pytest.param(float('nan'), 0.375, 1.5, r'constraint\.genomic_z', id='genomic-z-score'),
        pytest.param(2.75, float('nan'), 1.5, r'constraint\.regional_missense\.observed_expected', id='regional-ratio'),
        pytest.param(2.75, 0.375, float('nan'), r'constraint\.mpc', id='mpc-score'),
    ],
)
def test_a_constraint_value_of_the_tables_that_is_not_a_number_is_refused_before_any_service_is_asked(
    session: _Session, genomic_z: float, mcr_oe: float, mpc: float, field: str
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901, genomic_constraint_z=genomic_z)],
        transcripts=[_on_refseq(), _on_ensembl(mcr_oe=mcr_oe, mpc=mpc)],
    )
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [])})

    with pytest.raises(
        candidate_diagnoses.TablesError,
        match=rf"^the family's tables hold a value in the scores of chr2:1234567 C>T that .*{field}",
    ):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)
    assert gene_disease.asked == []


def test_a_constraint_value_that_the_tables_leave_null_is_unset(session: _Session) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901, genomic_constraint_z=None)],
        transcripts=[_on_refseq(), _on_ensembl(mcr_oe=None, mpc=1.5)],
    )

    constraint = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))).constraint

    assert [field.name for field, _ in constraint.ListFields()] == ['mpc', 'source']


def test_a_regional_missense_ratio_of_zero_is_a_ratio_that_the_tables_state(session: _Session) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)], transcripts=[_on_refseq(), _on_ensembl(mcr_oe=0.0, mcr_high_coverage=None)]
    )

    region = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))).constraint.regional_missense

    assert (region.HasField('observed_expected'), region.observed_expected) == (True, 0.0)


def test_a_variant_for_which_the_tables_state_no_constraint_value_has_no_constraint(session: _Session) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901, genomic_constraint_z=None)],
        transcripts=[_on_refseq(), _on_ensembl(mcr_oe=None, mcr_high_coverage=None, mpc=None)],
    )

    facts = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))))

    assert not facts.HasField('constraint')


@pytest.mark.parametrize(
    ('in_the_tables', 'stated'),
    [(True, (True, True)), (False, (True, False)), (None, (False, False))],
    ids=['high', 'not-high', 'not-stated'],
)
def test_the_coverage_of_a_region_of_missense_constraint_is_what_the_tables_state_beside_its_ratio(
    session: _Session, in_the_tables: bool | None, stated: tuple[bool, bool]
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[_on_refseq(), _on_ensembl(mcr_oe=0.375, mcr_high_coverage=in_the_tables)],
    )

    region = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))).constraint.regional_missense

    assert (region.HasField('high_coverage'), region.high_coverage) == stated


def test_the_coverage_of_a_region_whose_ratio_the_tables_do_not_state_is_not_written(session: _Session) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[_on_refseq(), _on_ensembl(mcr_oe=None, mcr_high_coverage=True, mpc=1.5)],
    )

    constraint = _facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')))).constraint

    assert (constraint.mpc, constraint.HasField('regional_missense')) == (1.5, False)


def test_a_dataset_that_the_manifest_lists_two_joined_files_of_is_named_with_each_in_the_manifests_order(
    session: _Session,
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901, genomic_constraint_z=2.75)],
        joined_files=[
            ('genomic_constraint', 'windows-b.txt'),
            ('mpc', 'mpc.tsv'),
            ('genomic_constraint', 'windows-a.txt'),
            ('mcr', 'regional.tsv'),
        ],
    )

    constraint = _facts(session.fill(_record(_diagnosis(_snv())))).constraint

    assert list(constraint.source.versions) == [
        'genomic_constraint: file windows-b.txt',
        'genomic_constraint: file windows-a.txt',
    ]


def test_a_manifest_that_lists_no_joined_file_of_a_dataset_that_is_read_is_refused_with_the_dataset_named(
    session: _Session,
) -> None:
    session.put_set(
        [_row('chr2-1234567-C-T')], joined_files=[('mcr', 'regional.tsv'), ('genomic_constraint', 'genomic.txt')]
    )

    with pytest.raises(
        candidate_diagnoses.TablesError,
        match=(
            r'the manifest of family_FAM_d0417_tables_fs_d1 lists no file of mpc under joined_files.* '
            r'It lists files of: genomic_constraint, mcr$'
        ),
    ):
        session.fill(_record(_diagnosis(_snv())))


def test_a_manifest_that_gives_a_joined_file_an_empty_name_is_refused_with_its_dataset_named(
    session: _Session,
) -> None:
    session.put_set(
        [_row('chr2-1234567-C-T')],
        joined_files=[('mcr', ''), ('mpc', 'mpc.tsv'), ('genomic_constraint', 'genomic.txt')],
    )

    with pytest.raises(
        candidate_diagnoses.TablesError,
        match=r'family_FAM_d0417_tables_fs_d1 has an empty string under file.* the file of mcr$',
    ):
        session.fill(_record(_diagnosis(_snv())))


def test_a_gene_is_not_asked_about_once_the_time_for_the_genes_has_passed(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(candidate_diagnoses, 'GENE_LOOKUPS_BUDGET_S', 0.0)
    session.put_set([_missense_row()])
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [])})

    filled = session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)

    _, [reason] = _validity_gap(_gene_facts(filled))
    assert gene_disease.asked == []
    assert 'GeneDisease.DescribeGene was not asked' in reason


def test_a_gene_service_that_refuses_a_request_of_the_helper_stops_the_fill_with_the_rpc_and_the_status_named(
    session: _Session,
) -> None:
    session.put_set([_missense_row()])

    with pytest.raises(
        candidate_diagnoses.ServiceError, match=r'^GeneDisease\.DescribeGene failed with FAILED_PRECONDITION: '
    ):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=_GeneDiseaseThatFails())


def _gene_facts(filled: Record) -> Record.GeneFacts:
    """The facts about the gene of the record's first diagnosis."""
    return filled.ranked[0].diagnoses[0].gene_facts


def test_a_gene_has_the_validity_curations_of_describe_gene_with_every_statement_of_each(session: _Session) -> None:
    session.put_set()
    gene_disease = _GeneDisease(
        {
            'HGNC:99901': gene_disease_pb2.DescribeGeneResponse(
                gene_symbol='TSTA',
                entities=[
                    gene_disease_pb2.CuratedEntity(
                        source='GenCC',
                        disease_label='Invented syndrome',
                        mondo_id='MONDO:9999901',
                        inheritance_term='Autosomal dominant',
                        assertions=[
                            gene_disease_pb2.ValidityAssertion(
                                submitter='Invented Submitter A',
                                validity_classification='Supportive',
                                assertion_date='2021-09-14',
                                mechanism_note='An invented note on the mechanism.',
                            )
                        ],
                    ),
                    gene_disease_pb2.CuratedEntity(
                        source='ClinGen Gene Validity',
                        disease_label='Invented syndrome',
                        mondo_id='MONDO:9999901',
                        inheritance_term='AD',
                        assertions=[
                            gene_disease_pb2.ValidityAssertion(
                                validity_classification='Definitive', assertion_date='2024-04-26T18:00:00.000Z'
                            )
                        ],
                    ),
                ],
                provenance=[
                    evidence_pb2.Provenance(source='ClinGen Gene Validity', dataset_versions=['2026-11-30']),
                    evidence_pb2.Provenance(source='GenCC', dataset_versions=['2026-11-28']),
                ],
            )
        }
    )

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease))

    assert evidence == Record.GeneFacts(
        gene_symbol='TSTA',
        validity=[
            Record.Validity(
                source='ClinGen Gene Validity',
                disease='Invented syndrome',
                ontology_id='MONDO:9999901',
                statements=[Record.Validity.Statement(classification='Definitive', date='2024-04-26T18:00:00.000Z')],
                inheritance='AD',
            ),
            Record.Validity(
                source='GenCC',
                disease='Invented syndrome',
                ontology_id='MONDO:9999901',
                statements=[
                    Record.Validity.Statement(
                        submitter='Invented Submitter A', classification='Supportive', date='2021-09-14'
                    )
                ],
                inheritance='Autosomal dominant',
            ),
        ],
        validity_source=Record.Source(
            name='GeneDisease.DescribeGene', versions=['ClinGen Gene Validity: 2026-11-30', 'GenCC: 2026-11-28']
        ),
        gaps=[
            Gap(block=Gap.BLOCK_PANELS, reason='The Analysis has no snapshot of PanelApp Australia.'),
            Gap(
                block=Gap.BLOCK_TRANSCRIPT_MAP,
                reason=(
                    'No map is drawn: the facts of chr2:1234567 C>T hold no annotation on a transcript of '
                    'HGNC:99901, and the line on its annotation says why.'
                ),
            ),
        ],
    )


def _stated(curation: Record.Validity) -> list[tuple[str, str, str]]:
    """Each statement of a curation: who states it, the classification, and the date."""
    return [(statement.submitter, statement.classification, statement.date) for statement in curation.statements]


def test_a_curation_whose_submitters_disagree_holds_each_submitters_own_statement_in_the_answers_order(
    session: _Session,
) -> None:
    """The answer's order is neither the rank of the classifications nor the order of the dates."""
    session.put_set()
    disputed = _curated(
        source='GenCC',
        assertions=[
            gene_disease_pb2.ValidityAssertion(
                submitter='Invented Submitter B',
                validity_classification='Disputed Evidence',
                assertion_date='2024-08-29T00:00:00.000000Z',
            ),
            gene_disease_pb2.ValidityAssertion(
                submitter='Invented Submitter A',
                validity_classification='Definitive',
                assertion_date='2018-03-30 13:31:56',
            ),
            gene_disease_pb2.ValidityAssertion(
                submitter='Invented Submitter C', validity_classification='Supportive', assertion_date='2021-09-14'
            ),
        ],
    )
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [disputed])})

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease))

    [curation] = evidence.validity
    assert _stated(curation) == [
        ('Invented Submitter B', 'Disputed Evidence', '2024-08-29T00:00:00.000000Z'),
        ('Invented Submitter A', 'Definitive', '2018-03-30 13:31:56'),
        ('Invented Submitter C', 'Supportive', '2021-09-14'),
    ]


def test_a_curation_that_clingen_filed_twice_holds_both_statements_each_with_its_date(session: _Session) -> None:
    """The later curation is the weaker one and stands first, as in the answer."""
    session.put_set()
    curated_twice = _curated(
        source='ClinGen Gene Validity',
        inheritance_term='AR',
        assertions=[
            gene_disease_pb2.ValidityAssertion(
                validity_classification='Limited', assertion_date='2023-05-02T16:00:00.000Z'
            ),
            gene_disease_pb2.ValidityAssertion(
                validity_classification='Definitive', assertion_date='2019-11-20T17:00:00.000Z'
            ),
        ],
    )
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [curated_twice])})

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease))

    [curation] = evidence.validity
    assert _stated(curation) == [
        ('', 'Limited', '2023-05-02T16:00:00.000Z'),
        ('', 'Definitive', '2019-11-20T17:00:00.000Z'),
    ]


def test_the_curations_of_a_gene_stand_by_source_then_disease_label_whatever_they_classify(session: _Session) -> None:
    """The weakest classification comes first here, so the order follows no rank of the classifications."""
    session.put_set()
    answered = [
        _curated('MONDO:9999901', source='GenCC', disease_label='Invented B', classification='Definitive'),
        _curated('MONDO:9999902', source='GenCC', disease_label='Invented A', classification='Refuted Evidence'),
        _curated(
            'MONDO:9999901',
            source='ClinGen Gene Validity',
            disease_label='Invented B',
            inheritance_term='AD',
            assertions=[
                gene_disease_pb2.ValidityAssertion(
                    validity_classification='Limited', assertion_date='2024-04-26T18:00:00.000Z'
                )
            ],
        ),
    ]
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', answered)})

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease))

    assert [(curation.source, curation.disease) for curation in evidence.validity] == [
        ('ClinGen Gene Validity', 'Invented B'),
        ('GenCC', 'Invented A'),
        ('GenCC', 'Invented B'),
    ]


def test_a_gene_has_the_hgnc_record_that_describe_gene_states_under_the_sets_release(session: _Session) -> None:
    session.put_set()
    answer = gene_disease_pb2.DescribeGeneResponse(
        gene_symbol='TSTA',
        previous_symbols=['TSTOLD1'],
        hgnc=gene_disease_pb2.HgncGene(
            name='invented gene A',
            alias_symbols=['TSTALIAS1'],
            ensembl_gene_id='ENSG09999999901',
            uniprot_ids=['O0TST1', 'O0TST2'],
            previous_symbols=['TSTOLD1', 'TSTMOVED1'],
        ),
        provenance=[evidence_pb2.Provenance(source='HGNC', dataset_versions=['2026-10-01']), *_releases()],
    )
    gene_disease = _GeneDisease({'HGNC:99901': answer})

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease))

    # Every previous symbol HGNC lists, those that confirm no id among them.
    assert evidence.hgnc == Record.HgncGene(
        name='invented gene A',
        previous_symbols=['TSTOLD1', 'TSTMOVED1'],
        alias_symbols=['TSTALIAS1'],
        ensembl_gene_id='ENSG09999999901',
        uniprot_ids=['O0TST1', 'O0TST2'],
        source=Record.Source(name='GeneDisease.DescribeGene', versions=['HGNC: 2026-10-01']),
    )


def test_a_gene_that_describe_gene_states_no_hgnc_record_for_has_none(session: _Session) -> None:
    session.put_set()
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [_curated()])})

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease))

    assert (evidence.HasField('hgnc'), len(evidence.validity)) == (False, 1)


def test_an_hgnc_record_without_the_release_of_the_set_stops_the_fill(session: _Session) -> None:
    session.put_set()
    answer = gene_disease_pb2.DescribeGeneResponse(
        gene_symbol='TSTA', hgnc=gene_disease_pb2.HgncGene(name='invented gene A'), provenance=_releases()
    )
    gene_disease = _GeneDisease({'HGNC:99901': answer})

    with pytest.raises(candidate_diagnoses.ServiceError, match='states no release of HGNC'):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)


def test_a_release_of_the_hgnc_set_without_a_record_of_the_gene_stops_the_fill(session: _Session) -> None:
    """As an answer of a service that predates the record reads: the gene is in the set, and its record is not."""
    session.put_set()
    answer = gene_disease_pb2.DescribeGeneResponse(
        gene_symbol='TSTA',
        provenance=[evidence_pb2.Provenance(source='HGNC', dataset_versions=['2026-10-01']), *_releases()],
    )
    gene_disease = _GeneDisease({'HGNC:99901': answer})

    with pytest.raises(candidate_diagnoses.ServiceError, match='states a release of HGNC and no record of the gene'):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)


def test_an_hgnc_record_with_an_id_the_record_has_no_form_for_stops_the_fill(session: _Session) -> None:
    session.put_set()
    answer = gene_disease_pb2.DescribeGeneResponse(
        gene_symbol='TSTA',
        hgnc=gene_disease_pb2.HgncGene(name='invented gene A', ensembl_gene_id='ENSG09999999901.2'),
        provenance=[evidence_pb2.Provenance(source='HGNC', dataset_versions=['2026-10-01']), *_releases()],
    )
    gene_disease = _GeneDisease({'HGNC:99901': answer})

    with pytest.raises(candidate_diagnoses.ServiceError, match='ensembl_gene_id'):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)


def _validity_gap(evidence: Record.GeneFacts) -> tuple[list[Record.Validity], list[str]]:
    return list(evidence.validity), [gap.reason for gap in evidence.gaps if gap.block == Gap.BLOCK_VALIDITY]


def test_a_gene_that_describe_gene_answers_for_without_a_curation_has_the_source_and_no_gap(
    session: _Session,
) -> None:
    session.put_set()
    answer = gene_disease_pb2.DescribeGeneResponse(
        gene_symbol='TSTA', entities=[], provenance=_releases(clingen='2026-11-30', gencc='2026-11-28')
    )
    gene_disease = _GeneDisease({'HGNC:99901': answer})

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease))

    assert (_validity_gap(evidence), evidence.validity_source) == (
        ([], []),
        Record.Source(
            name='GeneDisease.DescribeGene', versions=['ClinGen Gene Validity: 2026-11-30', 'GenCC: 2026-11-28']
        ),
    )


def test_the_validity_source_names_no_source_that_curates_no_validity(session: _Session) -> None:
    session.put_set()
    answer = gene_disease_pb2.DescribeGeneResponse(
        gene_symbol='TSTA',
        entities=[],
        hgnc=gene_disease_pb2.HgncGene(name='invented gene A'),
        provenance=[
            evidence_pb2.Provenance(source='HGNC', dataset_versions=['2026-10-01']),
            evidence_pb2.Provenance(source='ClinGen Gene Validity', dataset_versions=['2026-11-30']),
            evidence_pb2.Provenance(source='GenCC', dataset_versions=['2026-11-28']),
            evidence_pb2.Provenance(source='ClinGen Dosage Sensitivity', dataset_versions=['2026-11-29']),
        ],
    )
    gene_disease = _GeneDisease({'HGNC:99901': answer})

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease))

    assert list(evidence.validity_source.versions) == ['ClinGen Gene Validity: 2026-11-30', 'GenCC: 2026-11-28']


def test_the_validity_source_names_a_curating_source_that_does_not_hold_the_gene_with_its_release(
    session: _Session,
) -> None:
    session.put_set()
    answer = gene_disease_pb2.DescribeGeneResponse(
        gene_symbol='TSTA',
        entities=[_curated(source='GenCC')],
        provenance=[
            evidence_pb2.Provenance(source='ClinGen Gene Validity', dataset_versions=['2026-11-30']),
            evidence_pb2.Provenance(source='GenCC', dataset_versions=['2026-11-28']),
            evidence_pb2.Provenance(source='ClinGen Dosage Sensitivity', dataset_versions=['2026-11-29']),
        ],
    )
    gene_disease = _GeneDisease({'HGNC:99901': answer})

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease))

    assert list(evidence.validity_source.versions) == ['ClinGen Gene Validity: 2026-11-30', 'GenCC: 2026-11-28']


def test_an_answer_of_describe_gene_without_the_release_of_a_validity_source_stops_the_fill_with_the_source_named(
    session: _Session,
) -> None:
    session.put_set()
    answer = gene_disease_pb2.DescribeGeneResponse(
        gene_symbol='TSTA',
        entities=[_curated(source='GenCC')],
        provenance=[evidence_pb2.Provenance(source='GenCC', dataset_versions=['2026-11-28'])],
    )
    gene_disease = _GeneDisease({'HGNC:99901': answer})

    with pytest.raises(
        candidate_diagnoses.ServiceError,
        match=r"^GeneDisease\.DescribeGene's answer for HGNC:99901 states no release of ClinGen Gene Validity",
    ):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)


def test_a_gene_that_describe_gene_is_out_of_time_for_has_a_line_that_names_the_time_limit_as_the_services(
    session: _Session,
) -> None:
    session.put_set()

    filled = session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=_GeneDiseaseOutOfTime())

    evidence = _gene_facts(filled)
    validity, [reason] = _validity_gap(evidence)
    assert (validity, evidence.HasField('validity_source')) == ([], False)
    assert re.fullmatch(
        r'GeneDisease\.DescribeGene failed with DEADLINE_EXCEEDED \d+\.\d seconds after `fill` began the call, to '
        r"which it had given \d+\.\d seconds\. The time limit that ended it is the service's own\.",
        reason,
    )


class _GeneDiseaseWithAFault(gene_disease_backend.GeneDiseaseBackend):
    """A backend whose every answer the servicer reports as UNKNOWN, which the retry reissues while it has time."""

    @override
    async def describe_gene(
        self, request: gene_disease_pb2.DescribeGeneRequest
    ) -> gene_disease_pb2.DescribeGeneResponse:
        raise RuntimeError(f'a scripted fault for {request.hgnc_id}')


def test_a_gene_whose_lookup_fails_for_now_has_a_line_with_the_status_of_its_last_attempt_and_the_time_it_took(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retry waits a second before its second attempt, which the one second of the genes does not leave."""
    monkeypatch.setattr(candidate_diagnoses, 'GENE_LOOKUPS_BUDGET_S', 1.0)
    session.put_set()

    filled = session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=_GeneDiseaseWithAFault())

    _, [reason] = _validity_gap(_gene_facts(filled))
    assert re.match(
        r'GeneDisease\.DescribeGene gave no answer in \d\.\d seconds: its last attempt failed with UNKNOWN: ', reason
    )


def test_a_gene_that_describe_gene_answers_not_found_for_has_a_line_with_the_status_and_the_services_text(
    session: _Session,
) -> None:
    """The service's text states the release of the HGNC set that holds no such id, which the helper cannot know."""
    session.put_set()
    gene_disease = _GeneDiseaseWithoutTheGene('no gene under HGNC:99909: release 2026-07-07 approves no symbol for it')

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99909')), gene_disease=gene_disease))

    validity, [reason] = _validity_gap(evidence)
    assert (validity, evidence.HasField('validity_source')) == ([], False)
    assert reason == (
        'GeneDisease.DescribeGene answers NOT_FOUND: no gene under HGNC:99909: release 2026-07-07 approves no symbol '
        'for it'
    )


def test_an_answer_of_describe_gene_that_states_no_provenance_stops_the_fill_with_the_rpc_named(
    session: _Session,
) -> None:
    session.put_set()
    without_provenance = gene_disease_pb2.DescribeGeneResponse(gene_symbol='TSTA', entities=[_curated()])
    gene_disease = _GeneDisease({'HGNC:99901': without_provenance})

    with pytest.raises(candidate_diagnoses.ServiceError, match=r"^GeneDisease\.DescribeGene's answer cannot be read: "):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)


def test_a_value_of_describe_gene_that_the_record_has_no_form_for_stops_the_fill_with_the_gene_and_the_field_named(
    session: _Session,
) -> None:
    """A classification of 101 characters, where the record takes 100."""
    session.put_set()
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [_curated(classification='x' * 101)])})

    with pytest.raises(
        candidate_diagnoses.ServiceError,
        match=r"^GeneDisease\.DescribeGene's answer states a value in the validity of HGNC:99901 .*classification",
    ):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)


@pytest.mark.parametrize(
    'ontology_id', ['', 'MONDO:9999901', 'OMIM:999901', 'ORPHA:999901'], ids=['no-id', 'mondo', 'omim', 'orphanet']
)
def test_the_request_about_a_gene_names_the_gene_and_nothing_else_whatever_disease_the_diagnosis_states(
    session: _Session, ontology_id: str
) -> None:
    session.put_set()
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [_curated('MONDO:9999902')])})
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901', ontology_id=ontology_id))

    session.fill(record, gene_disease=gene_disease)

    assert gene_disease.requests == [gene_disease_pb2.DescribeGeneRequest(hgnc_id='HGNC:99901')]


def test_a_gene_is_described_once_for_all_the_diagnoses_that_name_it_whatever_diseases_they_state(
    session: _Session,
) -> None:
    session.put_set()
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [])})
    record = _record(
        _diagnosis(_snv(1000, ref='A', alt='C'), hgnc_id='HGNC:99901', ontology_id='MONDO:9999901'),
        _diagnosis(_snv(2000, ref='G', alt='T'), hgnc_id='HGNC:99901', ontology_id='MONDO:9999902'),
        _diagnosis(_snv(3000, ref='G', alt='T'), hgnc_id='HGNC:99901'),
    )

    session.fill(record, gene_disease=gene_disease)

    assert gene_disease.asked == ['HGNC:99901']


def test_a_diagnosis_without_a_gene_gets_no_gene_facts(session: _Session) -> None:
    session.put_set()

    filled = session.fill(_record(_diagnosis(_snv(), hgnc_id='')))

    assert not filled.ranked[0].diagnoses[0].HasField('gene_facts')


def test_a_gene_that_diagnoses_of_two_diseases_name_has_the_same_curations_in_each(session: _Session) -> None:
    """The map and its line are the diagnosis's own, so the facts of the two differ in that block alone."""
    session.put_set()
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [_curated('MONDO:9999901')])})
    record = _record(
        _diagnosis(_snv(1000, ref='A', alt='C'), hgnc_id='HGNC:99901', ontology_id='MONDO:9999901'),
        _diagnosis(_snv(2000, ref='G', alt='T'), hgnc_id='HGNC:99901', ontology_id='MONDO:9999902'),
    )

    filled = session.fill(record, gene_disease=gene_disease)

    first, second = (entry.diagnoses[0].gene_facts for entry in filled.ranked)
    assert (first.gene_symbol, [curation.ontology_id for curation in first.validity]) == ('TSTA', ['MONDO:9999901'])
    assert (second.gene_symbol, list(second.validity), second.validity_source, list(second.panels)) == (
        first.gene_symbol,
        list(first.validity),
        first.validity_source,
        list(first.panels),
    )


def test_a_variant_that_two_diagnoses_name_with_one_gene_has_its_facts_in_each(session: _Session) -> None:
    session.put_set([_missense_row(hgnc_id=99901)])
    record = _record(
        _diagnosis(_snv(), hgnc_id='HGNC:99901', ontology_id='MONDO:9999901'),
        _diagnosis(_snv(), hgnc_id='HGNC:99901', ontology_id='MONDO:9999902'),
    )

    filled = session.fill(record)

    assert [(facts.annotation.transcript, len(facts.calls)) for facts in _all_facts(filled)] == [
        ('NM_999901.1', 3),
        ('NM_999901.1', 3),
    ]


def test_a_variant_that_two_diagnoses_name_with_two_genes_has_in_each_the_facts_on_its_gene(
    session: _Session,
) -> None:
    session.put_set([_row('chr2-1234567-C-T', genes=[_gene(99901, 'TSTA'), _gene(99902, 'TSTB')])])
    record = _record(
        _diagnosis(_snv(), hgnc_id='HGNC:99901', ontology_id='MONDO:9999901'),
        _diagnosis(_snv(), hgnc_id='HGNC:99902', ontology_id='MONDO:9999902'),
    )

    filled = session.fill(record)

    assert [facts.annotation.gene_symbol for facts in _all_facts(filled)] == ['TSTA', 'TSTB']


def test_each_variant_of_a_diagnosis_of_three_has_its_own_facts(session: _Session) -> None:
    session.put_set(
        [_row('chr2-1000-A-C', revel=0.11), _row('chr2-1001-G-T', revel=0.22), _row('chr2-5000-G-A', revel=0.33)]
    )
    three = _diagnosis(
        _snv(1000, ref='A', alt='C'),
        _snv(1001, ref='G', alt='T'),
        _snv(5000, ref='G', alt='A'),
        phase=Phase.PHASE_UNKNOWN,
        inheritance=Record.CandidateDiagnosis.INHERITANCE_AUTOSOMAL_RECESSIVE,
    )

    filled = session.fill(_record(three))

    assert [[score.score for score in facts.scores] for facts in _all_facts(filled)] == [[0.11], [0.22], [0.33]]


def test_facts_that_the_record_already_holds_are_written_anew(session: _Session) -> None:
    session.put_set([_row('chr2-1234567-C-T', revel=0.71)])
    variant = _snv()
    variant.facts.gaps.add(block=Gap.BLOCK_CALLS, reason='A line of an earlier call.')
    diagnosis = _diagnosis(variant, hgnc_id='HGNC:99909')
    diagnosis.gene_facts.gene_symbol = 'TSTZ'

    filled = session.fill(_record(diagnosis), gene_disease=_GeneDisease({}))

    facts = _facts(filled)
    assert (len(facts.calls), _calls_gap(facts)[1], _gene_facts(filled).gene_symbol) == (3, [], '')


def test_facts_of_an_earlier_fill_on_another_transcript_than_the_variant_now_names_do_not_refuse_the_record(
    session: _Session,
) -> None:
    session.put_set(
        [_missense_row(hgnc_id=99901)],
        transcripts=[_on_refseq(), _on_ensembl('ENST00000999903.1', is_canonical=False)],
    )
    renamed = _naming('ENST00000999903.1')
    renamed.facts.annotation.CopyFrom(
        Record.Annotation(transcript='NM_999901.1', source=Record.Source(name='variants'))
    )

    filled = session.fill(_record(_diagnosis(renamed, hgnc_id='HGNC:99901')))

    assert _facts(filled).annotation.transcript == 'ENST00000999903.1'


def _panel_entry(symbol: str, hgnc_id: str, *, confidence_level: str, mode_of_inheritance: str) -> dict[str, object]:
    return {
        **fake_panelapp.gene(symbol, hgnc_id),
        'confidence_level': confidence_level,
        'mode_of_inheritance': mode_of_inheritance,
    }


def test_a_gene_has_the_panels_that_list_it_as_a_gene_ordered_by_their_names_with_their_ids(session: _Session) -> None:
    session.put_set()
    session.put_snapshot(
        [
            fake_panelapp.panel(
                9,
                'Zeta disorders',
                genes=[
                    _panel_entry('TSTA', 'HGNC:99901', confidence_level='2', mode_of_inheritance='Unknown'),
                    _panel_entry('TSTB', 'HGNC:99902', confidence_level='3', mode_of_inheritance='Other'),
                ],
            ),
            fake_panelapp.panel(
                7,
                'Alpha disorders',
                genes=[
                    _panel_entry(
                        'TSTA',
                        'HGNC:99901',
                        confidence_level='3',
                        mode_of_inheritance='BIALLELIC, autosomal or pseudoautosomal',
                    )
                ],
                strs=[fake_panelapp.str_entry('TSTA_CAG', 'TSTA', 'HGNC:99901')],
            ),
        ],
        crawled_at='2026-11-16T01:42:00Z',
    )

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))))

    assert (list(evidence.panels), evidence.panels_source) == (
        [
            Record.PanelEntry(
                panel='Alpha disorders',
                confidence=Record.PanelEntry.CONFIDENCE_GREEN,
                inheritance='BIALLELIC, autosomal or pseudoautosomal',
                panel_id=7,
            ),
            Record.PanelEntry(
                panel='Zeta disorders',
                confidence=Record.PanelEntry.CONFIDENCE_AMBER,
                inheritance='Unknown',
                panel_id=9,
            ),
        ],
        Record.Source(name='panelapp_australia.entries', versions=['PanelApp Australia: crawled 2026-11-16T01:42:00Z']),
    )


def _panels_gap(evidence: Record.GeneFacts) -> tuple[list[Record.PanelEntry], list[str]]:
    return list(evidence.panels), [gap.reason for gap in evidence.gaps if gap.block == Gap.BLOCK_PANELS]


@pytest.mark.parametrize(
    ('confidence_level', 'confidence'),
    [
        ('3', Record.PanelEntry.CONFIDENCE_GREEN),
        ('2', Record.PanelEntry.CONFIDENCE_AMBER),
        ('1', Record.PanelEntry.CONFIDENCE_RED),
        ('0', Record.PanelEntry.CONFIDENCE_NO_LIST),
    ],
)
def test_a_panel_states_the_confidence_of_the_level_that_the_snapshot_holds(
    session: _Session, confidence_level: str, confidence: Record.PanelEntry.Confidence
) -> None:
    session.put_set()
    entry = _panel_entry('TSTA', 'HGNC:99901', confidence_level=confidence_level, mode_of_inheritance='Other')
    session.put_snapshot([fake_panelapp.panel(7, 'Alpha disorders', genes=[entry])], crawled_at='2026-11-16T01:42:00Z')

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))))

    assert [(panel.panel, panel.confidence) for panel in evidence.panels] == [('Alpha disorders', confidence)]


def test_a_value_of_the_snapshot_that_the_record_has_no_form_for_is_refused_before_any_service_is_asked(
    session: _Session,
) -> None:
    """A panel without a name, where the record takes no entry of a panel that it cannot name."""
    session.put_set()
    entry = _panel_entry('TSTA', 'HGNC:99901', confidence_level='3', mode_of_inheritance='Other')
    session.put_snapshot([fake_panelapp.panel(7, '', genes=[entry])], crawled_at='2026-11-16T01:42:00Z')
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [])})

    with pytest.raises(
        candidate_diagnoses.TablesError,
        match=r'^the PanelApp Australia snapshot holds a value in the panels of HGNC:99901 that .*panels\[0\]\.panel',
    ):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)
    assert gene_disease.asked == []


def test_a_confidence_level_outside_the_four_in_a_snapshot_is_refused_before_any_service_is_asked(
    session: _Session,
) -> None:
    """The job refuses such a level when it writes a snapshot, so only a snapshot of an earlier job can hold one."""
    session.put_set()
    entry = _panel_entry('TSTA', 'HGNC:99901', confidence_level='3', mode_of_inheritance='Other')
    session.put_snapshot(
        [fake_panelapp.panel(7, 'Alpha disorders', genes=[entry])],
        crawled_at='2026-11-16T01:42:00Z',
        level_in_the_files='4',
    )
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [])})

    with pytest.raises(
        candidate_diagnoses.TablesError,
        match=r"entries states the confidence level '4' for HGNC:99901 on the panel 'Alpha disorders'",
    ):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)
    assert gene_disease.asked == []


def test_two_equal_gene_entries_of_one_panel_for_a_gene_are_one_entry(session: _Session) -> None:
    """PanelApp holds some genes in two gene entries of one panel that state the same."""
    session.put_set()
    session.put_snapshot(
        [
            fake_panelapp.panel(
                7,
                'Alpha disorders',
                genes=[
                    _panel_entry('TSTA', 'HGNC:99901', confidence_level='1', mode_of_inheritance='Other'),
                    _panel_entry('TSTA', 'HGNC:99901', confidence_level='1', mode_of_inheritance='Other'),
                ],
            )
        ],
        crawled_at='2026-11-16T01:42:00Z',
    )

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))))

    assert [(panel.panel, panel.confidence, panel.inheritance) for panel in evidence.panels] == [
        ('Alpha disorders', Record.PanelEntry.CONFIDENCE_RED, 'Other'),
    ]


@pytest.mark.parametrize(
    ('first', 'second', 'entries'),
    [
        pytest.param(
            ('2', 'Other'),
            ('3', 'Other'),
            [
                ('Alpha disorders', Record.PanelEntry.CONFIDENCE_GREEN, 'Other'),
                ('Alpha disorders', Record.PanelEntry.CONFIDENCE_AMBER, 'Other'),
            ],
            id='in their level',
        ),
        pytest.param(
            ('3', 'Unknown'),
            ('3', 'Other'),
            [
                ('Alpha disorders', Record.PanelEntry.CONFIDENCE_GREEN, 'Other'),
                ('Alpha disorders', Record.PanelEntry.CONFIDENCE_GREEN, 'Unknown'),
            ],
            id='in their mode of inheritance',
        ),
    ],
)
def test_two_gene_entries_of_one_panel_for_a_gene_that_differ_are_two_entries(
    session: _Session,
    first: tuple[str, str],
    second: tuple[str, str],
    entries: list[tuple[str, Record.PanelEntry.Confidence, str]],
) -> None:
    """Both stand as the snapshot states them, the higher level first and then by the mode's text."""
    session.put_set()
    session.put_snapshot(
        [
            fake_panelapp.panel(
                7,
                'Alpha disorders',
                genes=[
                    _panel_entry('TSTA', 'HGNC:99901', confidence_level=first[0], mode_of_inheritance=first[1]),
                    _panel_entry('TSTA', 'HGNC:99901', confidence_level=second[0], mode_of_inheritance=second[1]),
                ],
            )
        ],
        crawled_at='2026-11-16T01:42:00Z',
    )

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))))

    assert [(panel.panel, panel.confidence, panel.inheritance) for panel in evidence.panels] == entries


def test_two_panels_of_one_name_that_state_the_same_of_a_gene_are_two_entries(session: _Session) -> None:
    """A panel is its id in the snapshot, so entries of two panels are never one statement."""
    session.put_set()
    session.put_snapshot(
        [
            fake_panelapp.panel(
                9,
                'Alpha disorders',
                genes=[_panel_entry('TSTA', 'HGNC:99901', confidence_level='3', mode_of_inheritance='Other')],
            ),
            fake_panelapp.panel(
                7,
                'Alpha disorders',
                genes=[_panel_entry('TSTA', 'HGNC:99901', confidence_level='3', mode_of_inheritance='Other')],
            ),
        ],
        crawled_at='2026-11-16T01:42:00Z',
    )

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))))

    assert [(panel.panel, panel.confidence, panel.inheritance) for panel in evidence.panels] == [
        ('Alpha disorders', Record.PanelEntry.CONFIDENCE_GREEN, 'Other'),
        ('Alpha disorders', Record.PanelEntry.CONFIDENCE_GREEN, 'Other'),
    ]


def test_a_gene_that_the_snapshot_lists_on_no_panel_has_the_source_and_no_gap(session: _Session) -> None:
    session.put_set()
    session.put_snapshot(
        [
            fake_panelapp.panel(
                7,
                'Alpha disorders',
                genes=[_panel_entry('TSTB', 'HGNC:99902', confidence_level='3', mode_of_inheritance='Other')],
            )
        ],
        crawled_at='2026-11-16T01:42:00Z',
    )

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))))

    assert (_panels_gap(evidence), evidence.panels_source) == (
        ([], []),
        Record.Source(name='panelapp_australia.entries', versions=['PanelApp Australia: crawled 2026-11-16T01:42:00Z']),
    )


def test_a_session_without_the_snapshot_has_a_gap_for_a_genes_panels(session: _Session) -> None:
    session.put_set()

    evidence = _gene_facts(session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))))

    panels, [reason] = _panels_gap(evidence)
    assert (panels, evidence.HasField('panels_source')) == ([], False)
    assert 'no snapshot of PanelApp Australia' in reason


def test_tables_of_a_version_whose_first_two_numbers_are_not_read_are_refused_with_both_named(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(candidate_diagnoses, 'TABLES_VERSIONS', frozenset({'7.3'}))
    session.put_set(schema_version='7.4.0')

    with pytest.raises(candidate_diagnoses.TablesError, match=r'version 7\.4\.0 .*schema_version.* versions 7\.3\.x'):
        session.fill(_record(_diagnosis(_snv())))


def test_tables_whose_version_differs_in_its_third_number_alone_are_read(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(candidate_diagnoses, 'TABLES_VERSIONS', frozenset({'7.3'}))
    session.put_set([_row('chr2-1234567-C-T', revel=0.71)], schema_version='7.3.9')

    filled = session.fill(_record(_diagnosis(_snv())))

    assert [score.score for score in _facts(filled).scores] == [0.71]


def test_a_column_that_the_helper_does_not_read_changes_nothing_it_fills(session: _Session) -> None:
    session.put_set([_row('chr2-1234567-C-T', revel=0.71, added_later=0.5)], added={'added_later': 'DOUBLE'})

    filled = session.fill(_record(_diagnosis(_snv())))

    assert [(score.predictor, score.score) for score in _facts(filled).scores] == [(_REVEL, 0.71)]


def test_a_column_that_a_table_lacks_is_named_before_any_service_is_asked(session: _Session) -> None:
    session.put_set([_missense_row()], without=['revel'])
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [])})

    with pytest.raises(
        candidate_diagnoses.TablesError, match=r'family_FAM_d0417_tables_fs_d1\.variants\.revel \(float64\)'
    ):
        session.fill(_record(_diagnosis(_snv(), hgnc_id='HGNC:99901')), gene_disease=gene_disease)
    assert gene_disease.asked == []


@pytest.mark.parametrize(
    ('column', 'named'),
    [
        ('genomic_constraint_z', r'variants\.genomic_constraint_z \(float32\)'),
        ('mcr_oe', r'transcripts\.mcr_oe \(float32\)'),
        ('mcr_high_coverage', r'transcripts\.mcr_high_coverage \(bool\)'),
        ('mpc', r'transcripts\.mpc \(float32\)'),
    ],
)
def test_tables_without_a_constraint_column_are_refused_with_the_column_named(
    session: _Session, column: str, named: str
) -> None:
    session.put_set([_missense_row()], without=[column])

    with pytest.raises(
        candidate_diagnoses.TablesError,
        match=rf'lack a column that is read.*: family_FAM_d0417_tables_fs_d1\.{named}$',
    ):
        session.fill(_record(_diagnosis(_snv())))


def test_a_score_column_held_as_a_32_bit_float_is_refused_with_the_type_that_is_read(session: _Session) -> None:
    # Read as a 32-bit float, 0.9894 would reach the record as 0.9894000291824341.
    session.put_set([_row('chr2-1234567-C-T', revel=0.9894)], retyped={'revel': 'FLOAT'})

    with pytest.raises(
        candidate_diagnoses.TablesError,
        match=r'hold it with another type: family_FAM_d0417_tables_fs_d1\.variants\.revel \(float64\)$',
    ):
        session.fill(_record(_diagnosis(_snv())))


def test_several_sets_with_none_named_are_refused_with_the_schema_of_each(session: _Session) -> None:
    session.put_set(file_set='fs-1')
    session.put_set(file_set='fs-2')

    with pytest.raises(
        candidate_diagnoses.TablesError, match='family_FAM_d0417_tables_fs_d1, family_FAM_d0417_tables_fs_d2'
    ):
        session.fill(_record(_diagnosis(_snv())))


def test_among_several_sets_the_rows_of_the_named_one_are_read(session: _Session) -> None:
    session.put_set([_row('chr2-1234567-C-T', revel=0.11)], file_set='fs-1')
    session.put_set([_row('chr2-1234567-C-T', revel=0.99)], file_set='fs-2')

    filled = session.fill(_record(_diagnosis(_snv())), tables='family_FAM_d0417_tables_fs_d2')

    assert [score.score for score in _facts(filled).scores] == [0.99]


def test_a_schema_that_names_none_of_the_sessions_sets_is_refused(session: _Session) -> None:
    session.put_set(file_set='fs-1')

    with pytest.raises(candidate_diagnoses.TablesError, match="schema 'family_FAM_d0417_tables_fs_d9'"):
        session.fill(_record(_diagnosis(_snv())), tables='family_FAM_d0417_tables_fs_d9')


def test_a_session_without_annotation_tables_is_refused(session: _Session) -> None:
    with pytest.raises(candidate_diagnoses.TablesError, match='no set of annotation tables'):
        session.fill(_record(_diagnosis(_snv())))


@pytest.mark.parametrize(
    ('key', 'named'),
    [
        ('schema_version', 'no str under schema_version'),
        ('members', 'no list under members'),
        ('annotation', 'no list under annotation.source_versions'),
        ('gnomad_joint', 'no str under gnomad_joint.archive'),
        ('joined_files', 'no list under joined_files'),
        ('omitted_columns', 'no list under omitted_columns'),
    ],
)
def test_a_manifest_without_a_key_that_is_read_is_refused_with_the_key_named(
    session: _Session, key: str, named: str
) -> None:
    session.put_set()
    session.without_manifest_key(key)

    with pytest.raises(
        candidate_diagnoses.TablesError, match=rf'the manifest of family_FAM_d0417_tables_fs_d1 has {named}'
    ):
        session.fill(_record(_diagnosis(_snv())))


@pytest.mark.parametrize('version', ['', '  '], ids=['empty', 'spaces-alone'])
def test_a_manifest_that_pins_an_empty_version_is_refused_with_the_dataset_named(
    session: _Session, version: str
) -> None:
    session.put_set(
        [_row('chr2-1234567-C-T')],
        source_versions=[('gnomad', 'SmallVariant', '4.1'), ('clinvar', 'SmallVariant', version)],
    )

    with pytest.raises(
        candidate_diagnoses.TablesError,
        match=r'family_FAM_d0417_tables_fs_d1 has an empty string under version.* clinvar SmallVariant$',
    ):
        session.fill(_record(_diagnosis(_snv())))


def test_a_manifest_that_gives_the_joint_archive_an_empty_file_name_is_refused_with_the_archive_named(
    session: _Session,
) -> None:
    session.put_set([_row('chr2-1234567-C-T')], gnomad_joint_archive='')

    with pytest.raises(
        candidate_diagnoses.TablesError,
        match=r'family_FAM_d0417_tables_fs_d1 has an empty string under gnomad_joint\.archive.* gnomAD joint archive$',
    ):
        session.fill(_record(_diagnosis(_snv())))


def test_a_snapshot_whose_manifest_states_an_empty_time_of_its_crawl_is_refused_with_the_snapshot_named(
    session: _Session,
) -> None:
    session.put_set([_row('chr2-1234567-C-T')])
    session.put_snapshot([fake_panelapp.panel(7, 'Alpha disorders', genes=[])], crawled_at='')

    with pytest.raises(
        candidate_diagnoses.TablesError,
        match='the PanelApp Australia snapshot has an empty string under crawled_at',
    ):
        session.fill(_record(_diagnosis(_snv())))


def test_a_users_judgements_in_the_record_are_returned_as_they_were(session: _Session) -> None:
    session.put_set()
    record = _record(
        Record.Entry(
            diagnoses=[_diagnosis(_snv(reads_checked=True))], verdict=Record.VERDICT_FOLLOW_UP, note='Sanger first.'
        )
    )

    filled = session.fill(record)

    assert (filled.ranked[0].verdict, filled.ranked[0].note, _variant(filled).reads_checked) == (
        Record.VERDICT_FOLLOW_UP,
        'Sanger first.',
        True,
    )


def _stated_record() -> Record:
    """A record that states a value in every field that is the agent's to write, its ids among them."""
    diagnosis = _diagnosis(_snv(id='variant-a'), id='diagnosis-a', hgnc_id='HGNC:99901')
    diagnosis.ontology_id = 'MONDO:9999901'
    diagnosis.variant_evidence.CopyFrom(Record.Rating(level=Record.STRENGTH_MODERATE, reason='One missense change.'))
    diagnosis.segregation.CopyFrom(Record.Rating(level=Record.STRENGTH_WEAK, reason='An affected sibling lacks it.'))
    diagnosis.explained_term_ids.append('HP:0000001')
    diagnosis.explained_features.append('Absent reflexes')
    return Record(
        outcome=Record.OUTCOME_POSSIBLE_CANDIDATE,
        summary='One possible candidate.',
        ranked=[
            Record.Entry(
                id='entry-a',
                diagnoses=[diagnosis],
                phenotype_fit=Record.Rating(level=Record.STRENGTH_WEAK, reason='Explains one term of four.'),
                unexplained_term_ids=['HP:0000002'],
                unexplained_features=['Slow growth'],
                rationale='The only rare coding variant in a gene of the panel.',
                against='The phenotype is broader than the gene explains.',
            )
        ],
        set_aside=[Record.SetAside(candidate='TSTB', reason='Common in the population.')],
    )


def test_nothing_that_the_record_stated_is_changed(session: _Session) -> None:
    session.put_set([_missense_row()])

    filled = session.fill(_stated_record())

    for entry in filled.ranked:
        for diagnosis in entry.diagnoses:
            diagnosis.ClearField('gene_facts')
            for variant in diagnosis.variants:
                variant.ClearField('facts')
    assert filled == _stated_record()


def test_the_record_that_is_passed_in_is_left_as_it_was(session: _Session) -> None:
    session.put_set([_missense_row()])
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    session.fill(record)

    assert record == _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))


def test_a_record_without_an_entry_is_returned_with_nothing_read() -> None:
    record = Record(outcome=Record.OUTCOME_NO_STRONG_CANDIDATE, summary='The search found no candidate.')

    assert candidate_diagnoses.fill(record) == record


def test_a_record_that_breaks_a_rule_of_its_schema_is_refused_before_anything_is_read() -> None:
    without_a_zygosity = Record.Variant(chrom='chr2', pos=1234567, ref='C', alt='T', origin=Origin.ORIGIN_UNKNOWN)

    with pytest.raises(protovalidate.ValidationError, match='zygosity'):
        candidate_diagnoses.fill(_record(_diagnosis(without_a_zygosity)))


def test_a_gene_id_of_another_form_than_hgncs_is_refused_by_the_records_rule_before_anything_is_read() -> None:
    with pytest.raises(protovalidate.ValidationError, match='hgnc_id'):
        candidate_diagnoses.fill(_record(_diagnosis(_snv(), hgnc_id='TSTA')))


Map = transcript_map_pb2.TranscriptMap
# The reference sequence that `_GENOMIC` states `chr2-1234567-C-T` on.
_CHROMOSOME = 'NC_000002.12'
_MAP_METHOD = (
    "The diagnosis's sequence variants, each at the reference bases of its row in the family's annotation tables, "
    'with the name that the tables state for it on this transcript and the first of the consequence terms that '
    'they list for it there.'
)


def _exon_table(
    transcript: str = 'NM_999901.1',
    *,
    exons: Sequence[tuple[int, int]] = ((1234001, 1235000),),
    strand: int = 1,
    chromosome: str = _CHROMOSOME,
) -> transcript_pb2.GetStructureResponse:
    """The release's exon table of ``transcript``, which codes from its first base to its last.

    Args:
        transcript: The accession.
        exons: The first and the last genomic base of each exon, in transcript order; one exon around
            ``chr2:1234567`` where nothing else is given.
        strand: 1 or -1.
        chromosome: The accession of the sequence that the genomic bases are on.
    """
    table = transcript_pb2.GetStructureResponse(
        transcript=transcript,
        gene='TSTA',
        protein='NP_999901.1',
        genome_build='GRCh38',
        chromosome_accession=chromosome,
        strand=strand,
        cds_transcript_start=1,
        provenance=[evidence_pb2.Provenance(source='An invented release', dataset_versions=['TST_1'])],
    )
    transcribed = 0
    for number, (first, last) in enumerate(exons, start=1):
        length = last - first + 1
        table.exons.add(
            number=number,
            genomic_start=first,
            genomic_end=last,
            transcript_start=transcribed + 1,
            transcript_end=transcribed + length,
            blocks=[transcript_pb2.AlignedBlock(transcript_start=transcribed + 1, genomic_start=first, length=length)],
        )
        transcribed += length
    table.transcript_length = table.coding_length = table.cds_transcript_end = transcribed
    return table


def _map_gap(facts: Record.GeneFacts) -> tuple[bool, list[str]]:
    """Whether the facts hold a map, and the reason of each line of their gaps for it."""
    return facts.HasField('transcript_map'), [gap.reason for gap in facts.gaps if gap.block == Gap.BLOCK_TRANSCRIPT_MAP]


def _on_the_map(facts: Record.GeneFacts) -> list[tuple[str, int, int]]:
    """The label and the genomic span of each variant on the one track of the facts' map."""
    [track] = facts.transcript_map.tracks
    return [(variant.label, variant.genomic.start, variant.genomic.end) for variant in track.variants.items]


def _on_the_mane_select(variant_id: str, genomic: str | None, **on_transcript: object) -> dict[str, object]:
    """The row of ``variant_id``, stated as ``genomic``, on the MANE Select transcript NM_999901.1 of HGNC:99901."""
    return {**_row(variant_id), 'hgvsg': genomic, 'genes': [_gene(99901, 'TSTA', **on_transcript)]}


def _listing(variant_id: str, *consequences: str) -> dict[str, object]:
    """The row of ``transcripts`` for ``variant_id`` on NM_999901.1, which lists ``consequences`` in this order."""
    return _on_refseq(pos=int(variant_id.split('-')[1]), variant_id=variant_id, consequences=list(consequences))


def test_the_helpers_consequence_terms_are_those_the_evidence_service_reads_of_vep() -> None:
    """The helper cannot import the service. A term that only one of the two knew would be drawn by one alone."""
    assert candidate_diagnoses._MAP_CONSEQUENCES == vep_upstream.MOLECULAR_CONSEQUENCES


def test_a_diagnosis_has_the_map_of_its_variants_transcript_with_the_variant_as_the_tables_state_it(
    session: _Session,
) -> None:
    session.put_set(
        [
            _on_the_mane_select(
                'chr2-1234567-C-T',
                'NC_000002.12:g.1234567C>T',
                mane_select_transcript_id='NM_999901.1',
                mane_select_hgvsc='NM_999901.1:c.401C>T',
            )
        ],
        transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')],
    )
    transcripts = _Transcripts([_exon_table('NM_999901.1', exons=[(1234001, 1235000)], chromosome='NC_000002.12')])
    record = _record(_diagnosis(_snv(1234567, ref='C', alt='T'), hgnc_id='HGNC:99901'))

    facts = _gene_facts(session.fill(record, transcripts=transcripts))

    drawn = facts.transcript_map
    assert (_map_gap(facts)[1], drawn.transcript.accession, list(drawn.tracks), transcripts.asked) == (
        [],
        'NM_999901.1',
        [
            Map.Track(
                label='Candidate variants',
                variants=Map.Variants(
                    items=[
                        Map.Variant(
                            label='c.401C>T',
                            genomic=evidence_pb2.GenomicSpan(start=1234567, end=1234567),
                            consequence=evidence_pb2.MOLECULAR_CONSEQUENCE_MISSENSE_VARIANT,
                        )
                    ],
                    spec=Map.CustomSpec(method=_MAP_METHOD),
                ),
            )
        ],
        ['NM_999901.1'],
    )


@pytest.mark.parametrize(
    ('ref', 'alt', 'span'),
    [
        pytest.param('C', 'T', (1234567, 1234567), id='one base for another'),
        pytest.param('CAGT', 'C', (1234567, 1234570), id='a deletion, with the base before it'),
        pytest.param('C', 'CAGT', (1234567, 1234567), id='an insertion, at the base before it'),
    ],
)
def test_a_variant_is_on_the_map_at_the_bases_from_its_position_to_the_end_of_its_reference_allele(
    session: _Session, ref: str, alt: str, span: tuple[int, int]
) -> None:
    session.put_set(
        [_on_the_mane_select(f'chr2-1234567-{ref}-{alt}', 'NC_000002.12:g.1234567')],
        transcripts=[_listing(f'chr2-1234567-{ref}-{alt}', 'missense_variant')],
    )
    transcripts = _Transcripts([_exon_table(exons=[(1234001, 1235000)], chromosome='NC_000002.12')])
    record = _record(_diagnosis(_snv(1234567, ref=ref, alt=alt), hgnc_id='HGNC:99901'))

    facts = _gene_facts(session.fill(record, transcripts=transcripts))

    assert [(start, end) for _, start, end in _on_the_map(facts)] == [span]


@pytest.mark.parametrize(
    ('terms', 'drawn_as'),
    [
        pytest.param(
            ['splice_donor_variant', 'intron_variant'],
            evidence_pb2.MOLECULAR_CONSEQUENCE_SPLICE_DONOR_VARIANT,
            id='two terms',
        ),
        pytest.param(['5_prime_UTR_variant'], evidence_pb2.MOLECULAR_CONSEQUENCE_FIVE_PRIME_UTR_VARIANT, id='one term'),
        pytest.param(
            ['intron_variant', 'splice_region_variant', 'a_term_that_no_map_draws'],
            evidence_pb2.MOLECULAR_CONSEQUENCE_INTRON_VARIANT,
            id='three terms, the last of them none that a map draws',
        ),
    ],
)
def test_a_variant_on_the_map_has_the_first_of_the_consequence_terms_that_its_annotation_states(
    session: _Session, terms: list[str], drawn_as: evidence_pb2.MolecularConsequence
) -> None:
    session.put_set(
        [_on_the_mane_select('chr2-1234567-C-T', _GENOMIC)], transcripts=[_listing('chr2-1234567-C-T', *terms)]
    )
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    filled = session.fill(record, transcripts=_Transcripts([_exon_table()]))

    [track] = _gene_facts(filled).transcript_map.tracks
    assert (
        list(_facts(filled).annotation.consequences),
        [variant.consequence for variant in track.variants.items],
    ) == (terms, [drawn_as])


def test_a_variant_whose_annotation_states_no_coding_name_is_labelled_with_its_protein_name(
    session: _Session,
) -> None:
    session.put_set(
        [
            _on_the_mane_select(
                'chr2-1234567-C-T', _GENOMIC, mane_select_hgvsc=None, mane_select_hgvsp='NP_999901.1:p.(Ser134Leu)'
            )
        ],
        transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')],
    )
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    facts = _gene_facts(session.fill(record, transcripts=_Transcripts([_exon_table()])))

    assert [label for label, _, _ in _on_the_map(facts)] == ['p.(Ser134Leu)']


def test_the_map_of_a_diagnosis_holds_each_of_its_sequence_variants_and_no_variant_of_another_diagnosis(
    session: _Session,
) -> None:
    session.put_set(
        [
            _on_the_mane_select(
                'chr2-1234100-A-G', 'NC_000002.12:g.1234100A>G', mane_select_hgvsc='NM_999901.1:c.100A>G'
            ),
            _on_the_mane_select(
                'chr2-1234200-T-C', 'NC_000002.12:g.1234200T>C', mane_select_hgvsc='NM_999901.1:c.200T>C'
            ),
            _on_the_mane_select(
                'chr2-1234300-G-A', 'NC_000002.12:g.1234300G>A', mane_select_hgvsc='NM_999901.1:c.300G>A'
            ),
        ],
        transcripts=[
            _listing('chr2-1234100-A-G', 'missense_variant'),
            _listing('chr2-1234200-T-C', 'missense_variant'),
            _listing('chr2-1234300-G-A', 'missense_variant'),
        ],
    )
    transcripts = _Transcripts([_exon_table(exons=[(1234001, 1235000)], chromosome='NC_000002.12')])
    recessive = _diagnosis(
        _snv(1234100, ref='A', alt='G'),
        _snv(1234200, ref='T', alt='C'),
        hgnc_id='HGNC:99901',
        disease='Invented syndrome 1',
        inheritance=Record.CandidateDiagnosis.INHERITANCE_AUTOSOMAL_RECESSIVE,
        phase=Phase.PHASE_TRANS,
    )
    dominant = _diagnosis(_snv(1234300, ref='G', alt='A'), hgnc_id='HGNC:99901', disease='Invented syndrome 2')

    filled = session.fill(_record(recessive, dominant), transcripts=transcripts)

    assert (
        [_on_the_map(entry.diagnoses[0].gene_facts) for entry in filled.ranked],
        transcripts.asked,
    ) == (
        [[('c.100A>G', 1234100, 1234100), ('c.200T>C', 1234200, 1234200)], [('c.300G>A', 1234300, 1234300)]],
        ['NM_999901.1'],
    )


def test_a_first_consequence_that_is_no_term_a_map_draws_is_a_line_and_no_map_and_the_exon_table_is_not_asked_for(
    session: _Session,
) -> None:
    session.put_set(
        [_on_the_mane_select('chr2-1234567-C-T', _GENOMIC)],
        transcripts=[_listing('chr2-1234567-C-T', 'missense_variant&intron_variant', 'intron_variant')],
    )
    transcripts = _Transcripts([_exon_table()])
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    facts = _gene_facts(session.fill(record, transcripts=transcripts))

    assert (_map_gap(facts), transcripts.asked) == (
        (
            False,
            [
                "No map is drawn: the first consequence term that the family's tables state of chr2:1234567 C>T on "
                "NM_999901.1 is 'missense_variant&intron_variant', which is none of the consequence terms that a "
                'map has a colour for.'
            ],
        ),
        [],
    )


def test_a_variant_whose_annotation_holds_no_consequence_term_leaves_its_diagnosis_without_a_map(
    session: _Session,
) -> None:
    """``variants`` states one term for the MANE Select transcript, which the annotation does not hold."""
    session.put_set(
        [_on_the_mane_select('chr2-1234567-C-T', _GENOMIC, mane_select_consequence='missense_variant')], transcripts=[]
    )
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    facts = _gene_facts(session.fill(record, transcripts=_Transcripts([_exon_table()])))

    assert _map_gap(facts) == (
        False,
        [
            'No map is drawn: the annotation of chr2:1234567 C>T holds no consequence term on NM_999901.1, and a '
            'map draws a variant in the colour of one.'
        ],
    )


def test_a_variant_whose_annotation_states_no_name_on_its_transcript_leaves_its_diagnosis_without_a_map(
    session: _Session,
) -> None:
    session.put_set(
        [_on_the_mane_select('chr2-1234567-C-T', _GENOMIC, mane_select_hgvsc=None, mane_select_hgvsp=None)],
        transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')],
    )
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    facts = _gene_facts(session.fill(record, transcripts=_Transcripts([_exon_table()])))

    assert _map_gap(facts) == (
        False,
        ["No map is drawn: the family's tables state no name of chr2:1234567 C>T on NM_999901.1 to label it with."],
    )


def test_a_name_longer_than_a_label_of_a_map_leaves_the_diagnosis_without_a_map(session: _Session) -> None:
    inserted = 'ACGT' * 50
    session.put_set(
        [_on_the_mane_select('chr2-1234567-C-T', _GENOMIC, mane_select_hgvsc=f'NM_999901.1:c.401_402ins{inserted}')],
        transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')],
    )
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    facts = _gene_facts(session.fill(record, transcripts=_Transcripts([_exon_table()])))

    assert _map_gap(facts) == (
        False,
        [
            "No map is drawn: the name that the family's tables state of chr2:1234567 C>T on NM_999901.1 has 212 "
            'characters without its accession, and a label of a map holds 200.'
        ],
    )


def test_variants_of_a_diagnosis_that_are_annotated_on_two_transcripts_have_no_map_and_no_exon_table_is_asked_for(
    session: _Session,
) -> None:
    session.put_set(
        [
            _missense_row(),
            {**_row('chr2-1234600-T-C'), 'hgvsg': 'NC_000002.12:g.1234600T>C', 'genes': [_gene(99901, 'TSTA')]},
        ],
        transcripts=[
            _listing('chr2-1234567-C-T', 'missense_variant'),
            {
                **_on_transcript('NM_999902.3', source='RefSeq', consequences=['intron_variant']),
                'pos': 1234600,
                'variant_id': 'chr2-1234600-T-C',
            },
        ],
    )
    transcripts = _Transcripts([_exon_table('NM_999901.1'), _exon_table('NM_999902.3')])
    on_another = _snv(1234600, ref='T', alt='C')
    on_another.transcript.CopyFrom(Record.TranscriptChoice(accession='NM_999902.3', reason='An invented reason.'))
    recessive = _diagnosis(
        _snv(),
        on_another,
        hgnc_id='HGNC:99901',
        inheritance=Record.CandidateDiagnosis.INHERITANCE_AUTOSOMAL_RECESSIVE,
        phase=Phase.PHASE_TRANS,
    )

    facts = _gene_facts(session.fill(_record(recessive), transcripts=transcripts))

    assert (_map_gap(facts), transcripts.asked) == (
        (
            False,
            [
                "No map is drawn: the diagnosis's variants are annotated on 2 transcripts (NM_999901.1, NM_999902.3), "
                'and a map is of one transcript.'
            ],
        ),
        [],
    )


def test_a_variant_that_is_annotated_on_an_ensembl_transcript_leaves_its_diagnosis_without_a_map(
    session: _Session,
) -> None:
    session.put_set(
        [_missense_row()],
        transcripts=[_on_transcript('ENST00000999911.3', source='Ensembl', consequences=['missense_variant'])],
    )
    transcripts = _Transcripts([_exon_table()])
    record = _record(_diagnosis(_naming('ENST00000999911.3'), hgnc_id='HGNC:99901'))

    facts = _gene_facts(session.fill(record, transcripts=transcripts))

    assert (_map_gap(facts), transcripts.asked) == (
        (
            False,
            [
                "No map is drawn: the diagnosis's variants are annotated on ENST00000999911.3, and a map is drawn on "
                'a RefSeq transcript whose accession starts with NM_.'
            ],
        ),
        [],
    )


def test_a_variant_without_a_row_leaves_its_diagnosis_without_a_map_of_its_other_variant(session: _Session) -> None:
    session.put_set([_missense_row()], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')])
    recessive = _diagnosis(
        _snv(),
        _snv(1234600, ref='T', alt='C'),
        hgnc_id='HGNC:99901',
        inheritance=Record.CandidateDiagnosis.INHERITANCE_AUTOSOMAL_RECESSIVE,
        phase=Phase.PHASE_TRANS,
    )

    facts = _gene_facts(session.fill(_record(recessive), transcripts=_Transcripts([_exon_table()])))

    assert _map_gap(facts) == (
        False,
        [
            'No map is drawn: the facts of chr2:1234600 T>C hold no annotation on a transcript of HGNC:99901, and '
            'the line on its annotation says why.'
        ],
    )


def test_a_transcript_that_the_release_does_not_hold_is_a_line_with_the_rpc_and_its_answer(session: _Session) -> None:
    session.put_set([_missense_row()], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')])
    holding_another = _Transcripts([_exon_table('NM_999902.3')])
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    facts = _gene_facts(session.fill(record, transcripts=holding_another))

    has_map, [reason] = _map_gap(facts)
    assert not has_map
    assert reason.startswith(
        'No map is drawn: Transcript.GetStructureFromRelease answered NOT_FOUND about NM_999901.1: '
    )


class _TranscriptsOfARelease(_Transcripts):
    """A backend that answers, as a release does, that it places a transcript on no chromosome."""

    @override
    async def get_structure_from_release(
        self, request: transcript_pb2.GetStructureRequest
    ) -> transcript_pb2.GetStructureResponse:
        raise errors.NotServedError(f'a scripted answer that the release places {request.transcript} nowhere')


def test_a_transcript_that_the_release_cannot_serve_is_a_line_with_the_services_words(session: _Session) -> None:
    session.put_set([_missense_row()], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')])
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    facts = _gene_facts(session.fill(record, transcripts=_TranscriptsOfARelease()))

    has_map, [reason] = _map_gap(facts)
    assert not has_map
    assert reason.startswith(
        'No map is drawn: Transcript.GetStructureFromRelease answered FAILED_PRECONDITION about NM_999901.1: '
    )
    assert 'a scripted answer that the release places NM_999901.1 nowhere' in reason


def test_an_exon_table_with_a_value_that_a_map_has_no_form_for_stops_the_fill_with_the_rpc_named(
    session: _Session,
) -> None:
    """A gene symbol of 65 characters, where a map takes 64."""
    session.put_set([_missense_row()], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')])
    table = _exon_table()
    table.gene = 'T' * 65
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    with pytest.raises(
        candidate_diagnoses.ServiceError,
        match=(
            r"^Transcript\.GetStructureFromRelease's answer states a value of NM_999901\.1 that the transcript map "
            r'of HGNC:99901 has no form for: '
        ),
    ):
        session.fill(record, transcripts=_Transcripts([table]))


def test_a_variant_that_the_tables_state_on_another_sequence_than_the_transcripts_has_no_map(
    session: _Session,
) -> None:
    session.put_set(
        [_missense_row(hgvsg='NC_000002.12:g.1234567C>T')],
        transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')],
    )
    on_another_sequence = _Transcripts([_exon_table(chromosome='NC_000099.1')])
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    facts = _gene_facts(session.fill(record, transcripts=on_another_sequence))

    assert _map_gap(facts) == (
        False,
        [
            "No map is drawn: the family's tables state chr2:1234567 C>T as NC_000002.12:g.1234567C>T, and the "
            'reference release aligns NM_999901.1 to NC_000099.1.'
        ],
    )


def test_a_variant_whose_row_states_no_genomic_name_leaves_its_diagnosis_without_a_map(session: _Session) -> None:
    session.put_set([_missense_row(hgvsg=None)], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')])
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    facts = _gene_facts(session.fill(record, transcripts=_Transcripts([_exon_table()])))

    assert _map_gap(facts) == (
        False,
        [
            "No map is drawn: the family's tables state no genomic HGVS name of chr2:1234567 C>T, so nothing states "
            'the reference sequence that its position is on.'
        ],
    )


def test_a_variant_that_lies_outside_its_transcript_on_the_chromosome_leaves_its_diagnosis_without_a_map(
    session: _Session,
) -> None:
    session.put_set([_missense_row()], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')])
    downstream = _Transcripts([_exon_table(exons=[(1240001, 1240500), (1241001, 1241600)])])
    record = _record(_diagnosis(_snv(1234567), hgnc_id='HGNC:99901'))

    facts = _gene_facts(session.fill(record, transcripts=downstream))

    assert _map_gap(facts) == (
        False,
        [
            'No map is drawn: chr2:1234567 C>T lies outside NM_999901.1, which the reference release aligns to the '
            'bases 1240001 to 1241600 of NC_000002.12.'
        ],
    )


def test_a_diagnosis_whose_only_variant_is_structural_has_no_map(session: _Session) -> None:
    session.put_set(sv=[])

    facts = _gene_facts(session.fill(_record(_diagnosis(_deletion(), hgnc_id='HGNC:99901'))))

    assert _map_gap(facts) == (
        False,
        [
            'No map is drawn: the diagnosis holds no sequence variant, and no source of this block covers a '
            'structural variant.'
        ],
    )


def test_a_diagnosis_whose_only_variant_is_a_uniparental_disomy_has_no_map(session: _Session) -> None:
    session.put_set()
    imprinted = _diagnosis(_disomy(), hgnc_id='HGNC:99901', inheritance=Record.CandidateDiagnosis.INHERITANCE_IMPRINTED)

    facts = _gene_facts(session.fill(_record(imprinted)))

    assert _map_gap(facts) == (
        False,
        [
            'No map is drawn: the diagnosis holds no sequence variant, and no source of this block covers a '
            'uniparental disomy.'
        ],
    )


def test_a_structural_variant_beside_a_sequence_variant_is_left_off_the_map_with_a_line(session: _Session) -> None:
    session.put_set([_missense_row()], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')], sv=[])
    recessive = _diagnosis(
        _snv(),
        _deletion(),
        hgnc_id='HGNC:99901',
        inheritance=Record.CandidateDiagnosis.INHERITANCE_AUTOSOMAL_RECESSIVE,
        phase=Phase.PHASE_UNKNOWN,
    )

    facts = _gene_facts(session.fill(_record(recessive), transcripts=_Transcripts([_exon_table()])))

    assert (_on_the_map(facts), _map_gap(facts)[1]) == (
        [('c.401C>T', 1234567, 1234567)],
        ['The map lacks chr10:5000001 N><DEL> to 5012000: no source of this block covers a structural variant.'],
    )


def test_an_exon_table_without_an_alignment_stops_the_fill_with_the_rpc_named(session: _Session) -> None:
    session.put_set([_missense_row()], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')])
    table = _exon_table()
    table.exons[0].ClearField('blocks')
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    with pytest.raises(
        candidate_diagnoses.ServiceError,
        match=r"^Transcript\.GetStructureFromRelease's answer for NM_999901\.1 breaks the rpc's contract: ",
    ):
        session.fill(record, transcripts=_Transcripts([table]))


def test_a_map_with_a_rule_that_cannot_be_evaluated_stops_the_fill_and_is_no_line_of_the_record(
    session: _Session,
) -> None:
    """An exon aligned in 10,001 runs: the rule that walks an exon's runs ends at its 10,000th step."""
    session.put_set([_missense_row()], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')])
    table = _exon_table(exons=[(1220001, 1260004)])
    del table.exons[0].blocks[:]
    for run in range(10_001):
        table.exons[0].blocks.add(transcript_start=1 + 4 * run, genomic_start=1220001 + 4 * run, length=2)
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    with pytest.raises(protovalidate.EvaluationError):
        session.fill(record, transcripts=_Transcripts([table]))


def test_a_deletion_in_an_intron_of_a_minus_strand_transcript_of_363_exons_is_on_the_map_under_the_tables_name(
    session: _Session,
) -> None:
    """Four bases of a repeat in the intron before exon 130, which starts at n.15481 and ends at g.771000.

    The tables name the deletion by the copy of the repeat that lies last along the transcript, and its row starts
    at the base before that copy on the chromosome. The repeat's last copy on the chromosome lies four bases
    further from the exon, which is where the tables' genomic name places it.
    """
    session.put_set(
        [
            _on_the_mane_select(
                'chr2-771016-CAAAA-C',
                'NC_000002.12:g.771021_771024del',
                mane_select_transcript_id='NM_999901.1',
                mane_select_hgvsc='NM_999901.1:c.15481-20_15481-17del',
                mane_select_hgvsp=None,
            )
        ],
        transcripts=[_listing('chr2-771016-CAAAA-C', 'intron_variant')],
    )
    every_thousand_bases = [(900_000 - 1000 * before - 119, 900_000 - 1000 * before) for before in range(363)]
    transcripts = _Transcripts(
        [_exon_table('NM_999901.1', exons=every_thousand_bases, strand=-1, chromosome='NC_000002.12')]
    )
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [])})
    record = _record(_diagnosis(_snv(771016, ref='CAAAA', alt='C'), hgnc_id='HGNC:99901'))

    facts = _gene_facts(session.fill(record, gene_disease=gene_disease, transcripts=transcripts))

    drawn = facts.transcript_map.transcript
    assert (_map_gap(facts)[1], len(drawn.exons), drawn.strand, _on_the_map(facts)) == (
        [],
        363,
        -1,
        [('c.15481-20_15481-17del', 771016, 771020)],
    )
    # The hatch of these tests serves no other rpc than these two, so a call of another would have failed the fill.
    assert (transcripts.asked, gene_disease.asked) == (['NM_999901.1'], ['HGNC:99901'])


def test_no_exon_table_is_asked_for_once_the_time_for_the_maps_has_passed_and_the_gene_is_still_asked_about(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(candidate_diagnoses, 'TRANSCRIPT_MAP_LOOKUPS_BUDGET_S', 0.0)
    session.put_set([_missense_row()], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')])
    gene_disease = _GeneDisease({'HGNC:99901': _gene_answer('TSTA', [])})
    transcripts = _Transcripts([_exon_table()])
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    filled = session.fill(record, gene_disease=gene_disease, transcripts=transcripts)

    assert (_map_gap(_gene_facts(filled)), transcripts.asked, gene_disease.asked) == (
        (
            False,
            [
                'No map is drawn: Transcript.GetStructureFromRelease was not asked, because the 0 seconds that the '
                '`Transcript.GetStructureFromRelease` calls of one `fill` have between them had passed.'
            ],
        ),
        [],
        ['HGNC:99901'],
    )


class _TranscriptsThatDoNotAnswer(_Transcripts):
    """Holds every exon table back until the test releases it, after as many failures as the test scripts.

    Attributes:
        released: Set by the test once ``fill`` has returned.
    """

    def __init__(self, *, failures_first: int = 0) -> None:
        super().__init__()
        self.released = threading.Event()
        self._failures_left = failures_first

    @override
    async def get_structure_from_release(
        self, request: transcript_pb2.GetStructureRequest
    ) -> transcript_pb2.GetStructureResponse:
        if self._failures_left:
            self._failures_left -= 1
            raise RuntimeError('a scripted fault')
        await asyncio.to_thread(self.released.wait, 30)
        return await super().get_structure_from_release(request)


def test_an_exon_table_that_does_not_arrive_is_a_line_that_names_the_rpc_and_the_time_limit_as_the_helpers_own(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(candidate_diagnoses, 'TRANSCRIPT_MAP_LOOKUPS_BUDGET_S', 1.0)
    session.put_set([_missense_row()], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')])
    transcripts = _TranscriptsThatDoNotAnswer()
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    with session.serving(transcripts=transcripts):
        try:
            filled = candidate_diagnoses.fill(record)
        finally:
            transcripts.released.set()

    has_map, [reason] = _map_gap(_gene_facts(filled))
    assert not has_map
    assert re.fullmatch(
        r'No map is drawn: Transcript\.GetStructureFromRelease gave no answer within \d\.\d seconds, the time limit '
        r'that `fill` itself set for the call\.',
        reason,
    )


def test_a_time_limit_that_ends_a_second_attempt_is_a_line_that_also_states_the_status_of_the_first(
    session: _Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retry waits a second after the first failure, so the maps get more than that."""
    monkeypatch.setattr(candidate_diagnoses, 'TRANSCRIPT_MAP_LOOKUPS_BUDGET_S', 2.5)
    session.put_set([_missense_row()], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')])
    transcripts = _TranscriptsThatDoNotAnswer(failures_first=1)
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    with session.serving(transcripts=transcripts):
        try:
            filled = candidate_diagnoses.fill(record)
        finally:
            transcripts.released.set()

    _, [reason] = _map_gap(_gene_facts(filled))
    assert re.fullmatch(
        r'No map is drawn: Transcript\.GetStructureFromRelease gave no answer within \d\.\d seconds, the time limit '
        r'that `fill` itself set for the call\. An earlier attempt of the call had failed with UNKNOWN\.',
        reason,
    )


class _TranscriptsUnavailableAndThenOutOfTime(_Transcripts):
    """Reports the first request for an exon table as UNAVAILABLE and every later one as DEADLINE_EXCEEDED."""

    def __init__(self) -> None:
        super().__init__()
        self._failed_once = False

    @override
    async def get_structure_from_release(
        self, request: transcript_pb2.GetStructureRequest
    ) -> transcript_pb2.GetStructureResponse:
        if self._failed_once:
            raise TimeoutError(f'a scripted timeout for {request.transcript}')
        self._failed_once = True
        raise httpx2.ConnectError('refused', request=httpx2.Request('GET', 'https://an-invented-upstream.invalid/'))


def test_a_deadline_of_the_services_after_a_failed_attempt_is_a_line_with_that_attempts_status_and_no_text_of_a_service(
    session: _Session,
) -> None:
    session.put_set([_missense_row()], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')])
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    filled = session.fill(record, transcripts=_TranscriptsUnavailableAndThenOutOfTime())

    _, [reason] = _map_gap(_gene_facts(filled))
    assert re.fullmatch(
        r'No map is drawn: Transcript\.GetStructureFromRelease failed with DEADLINE_EXCEEDED \d\.\d seconds after '
        r'`fill` began the call, to which it had given \d\d\.\d seconds\. The time limit that ended it is the '
        r"service's own\. An earlier attempt of the call had failed with UNAVAILABLE\.",
        reason,
    ), reason


def test_the_words_of_an_earlier_attempt_are_printed_on_stderr_before_the_failure_that_ended_the_call(
    session: _Session, capsys: pytest.CaptureFixture[str]
) -> None:
    session.put_set([_missense_row()], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')])
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    session.fill(record, transcripts=_TranscriptsUnavailableAndThenOutOfTime())

    earlier, last = [line for line in _reported(capsys) if line.startswith('Transcript.GetStructureFromRelease failed')]
    assert earlier == (
        'Transcript.GetStructureFromRelease failed: UNAVAILABLE: GetStructureFromRelease: the connection to '
        'an-invented-upstream.invalid failed (ConnectError); a failed connection is usually transient.'
    )
    assert last.startswith('Transcript.GetStructureFromRelease failed: DEADLINE_EXCEEDED: ')


# 60 words of nine characters each: twice the 300 characters that a line of `gaps` once held.
_MANY_WORDS = ' '.join(['scripted.'] * 60)


class _TranscriptsOfAReleaseInManyWords(_Transcripts):
    """A backend whose answer that it cannot serve a transcript is ``_MANY_WORDS``."""

    @override
    async def get_structure_from_release(
        self, request: transcript_pb2.GetStructureRequest
    ) -> transcript_pb2.GetStructureResponse:
        raise errors.NotServedError(_MANY_WORDS)


def test_the_words_of_a_service_are_written_whole_in_a_line_at_whatever_length(session: _Session) -> None:
    session.put_set([_missense_row()], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')])
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    facts = _gene_facts(session.fill(record, transcripts=_TranscriptsOfAReleaseInManyWords()))

    _, [reason] = _map_gap(facts)
    assert reason == (
        'No map is drawn: Transcript.GetStructureFromRelease answered FAILED_PRECONDITION about NM_999901.1: '
        f'{_MANY_WORDS}'
    )


def test_with_a_cache_directory_a_refill_writes_the_same_map_and_asks_for_no_exon_table_again(
    session: _Session, tmp_path: pathlib.Path
) -> None:
    session.put_set([_missense_row()], transcripts=[_listing('chr2-1234567-C-T', 'missense_variant')])
    transcripts = _Transcripts([_exon_table()])
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))
    cache = tmp_path / 'cache'

    with session.serving(transcripts=transcripts):
        first = candidate_diagnoses.fill(record, cache_dir=cache)
        second = candidate_diagnoses.fill(first, cache_dir=cache)

    assert _gene_facts(first).HasField('transcript_map')
    assert (second.SerializeToString(deterministic=True), transcripts.asked) == (
        first.SerializeToString(deterministic=True),
        ['NM_999901.1'],
    )


def test_the_gene_views_of_the_widget_browsers_examples_are_what_their_generator_writes() -> None:
    """An example's gene view is the helper's map of the example's variants: after a change, the generator is rerun."""
    written = candidate_gene_view_examples.written()

    committed = {name: (candidate_gene_view_examples.DIRECTORY / name).read_text('utf-8') for name in written}
    assert committed == written


_ASSET = 'assets/candidates.binpb'


@pytest.fixture
def workspace(tmp_path: pathlib.Path) -> pathlib.Path:
    """An Analysis repository as the agent's workspace has one, empty."""
    repository = tmp_path / 'repository'
    repository.mkdir()
    subprocess.run(['git', '-C', str(repository), 'init', '--quiet'], check=True)  # noqa: S603, S607
    return repository


def _commit(workspace: pathlib.Path) -> None:
    for argv in (['add', _ASSET], ['-c', 'user.name=u', '-c', 'user.email=u@x', 'commit', '-qm', 'commit']):
        subprocess.run(['git', '-C', str(workspace), *argv], check=True, capture_output=True)  # noqa: S603, S607


def _committed(workspace: pathlib.Path) -> Record:
    payload = asset.decode((workspace / _ASSET).read_bytes())
    assert isinstance(payload, Record)
    return payload


def _judged_by_a_curator(workspace: pathlib.Path) -> None:
    """Commit, as a user's edit lands, a verdict and a note on the first entry and a tick on its first variant."""
    payload = _committed(workspace)
    payload.ranked[0].verdict = Record.VERDICT_FOLLOW_UP
    payload.ranked[0].note = 'Sanger first.'
    payload.ranked[0].diagnoses[0].variants[0].reads_checked = True
    (workspace / _ASSET).write_bytes(asset.encode(payload))
    _commit(workspace)


def _judgements(workspace: pathlib.Path) -> tuple[Record.Verdict, str, bool]:
    first = _committed(workspace).ranked[0]
    return first.verdict, first.note, first.diagnoses[0].variants[0].reads_checked


@pytest.mark.parametrize(
    ('record', 'named'),
    [
        pytest.param(
            _record(
                Record.Entry(id='same', diagnoses=[_diagnosis(_snv(1234567))]),
                Record.Entry(id='same', diagnoses=[_diagnosis(_snv(7654321))]),
            ),
            'ranked[same#2]',
            id='two-entries',
        ),
        pytest.param(
            _record(
                Record.Entry(
                    id='e', diagnoses=[_diagnosis(_snv(1234567), id='same'), _diagnosis(_snv(7654321), id='same')]
                )
            ),
            'ranked[e].diagnoses[same#2]',
            id='two-diagnoses-of-an-entry',
        ),
        pytest.param(
            _record(
                Record.Entry(
                    id='e',
                    diagnoses=[
                        _diagnosis(
                            _snv(1234567, id='same'), _snv(7654321, id='same'), id='d', phase=Phase.PHASE_UNKNOWN
                        )
                    ],
                )
            ),
            'ranked[e].diagnoses[d].variants[same#2]',
            id='two-variants-of-a-diagnosis',
        ),
    ],
)
def test_a_record_that_states_one_id_for_two_elements_of_a_list_is_refused_when_it_is_written(
    session: _Session, workspace: pathlib.Path, record: Record, named: str
) -> None:
    session.put_set()

    with session.serving(), pytest.raises(asset.AssetError) as refused:
        widgets.update(_ASSET, lambda _committed: candidate_diagnoses.fill(record), workspace=workspace)

    assert str(refused.value).startswith(
        f'{_ASSET}: {named} shares its key with another element; give each element a key of its own'
    )
    assert not (workspace / _ASSET).exists()


def test_a_curators_judgements_stand_after_a_refill_from_unchanged_sources(
    session: _Session, workspace: pathlib.Path
) -> None:
    session.put_set([_missense_row()])
    answers = {'HGNC:99901': _gene_answer('TSTA', [_curated()])}
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    with session.serving(gene_disease=_GeneDisease(answers)):
        widgets.update(_ASSET, lambda _committed: candidate_diagnoses.fill(record), workspace=workspace)
        _commit(workspace)
        _judged_by_a_curator(workspace)
        widgets.update(_ASSET, lambda _committed: candidate_diagnoses.fill(record), workspace=workspace)

    assert _judgements(workspace) == (Record.VERDICT_FOLLOW_UP, 'Sanger first.', True)


def test_after_a_refill_in_which_a_sources_version_changed_a_curators_tick_stands_and_the_verdict_is_cleared(
    session: _Session, workspace: pathlib.Path
) -> None:
    session.put_set([_missense_row()])
    answers = {'HGNC:99901': _gene_answer('TSTA', [], version='2026-11-30')}
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    with session.serving(gene_disease=_GeneDisease(answers)):
        widgets.update(_ASSET, lambda _committed: candidate_diagnoses.fill(record), workspace=workspace)
        _commit(workspace)
        _judged_by_a_curator(workspace)
        answers['HGNC:99901'] = _gene_answer('TSTA', [], version='2026-12-07')
        widgets.update(_ASSET, lambda _committed: candidate_diagnoses.fill(record), workspace=workspace)

    assert (list(_gene_facts(_committed(workspace)).validity_source.versions), _judgements(workspace)) == (
        ['ClinGen Gene Validity: 2026-12-07', 'GenCC: 2026-11-28'],
        (Record.VERDICT_UNSPECIFIED, '', True),
    )


def test_after_a_refill_in_which_a_lookup_that_had_answered_fails_a_curators_tick_stands_and_the_verdict_is_cleared(
    session: _Session, workspace: pathlib.Path
) -> None:
    session.put_set([_missense_row()])
    answers = {'HGNC:99901': _gene_answer('TSTA', [])}
    record = _record(_diagnosis(_snv(), hgnc_id='HGNC:99901'))

    with session.serving(gene_disease=_GeneDisease(answers)):
        widgets.update(_ASSET, lambda _committed: candidate_diagnoses.fill(record), workspace=workspace)
        _commit(workspace)
        _judged_by_a_curator(workspace)
        del answers['HGNC:99901']
        widgets.update(_ASSET, lambda _committed: candidate_diagnoses.fill(record), workspace=workspace)

    _, [reason] = _validity_gap(_gene_facts(_committed(workspace)))
    assert 'GeneDisease.DescribeGene answers NOT_FOUND' in reason
    assert _judgements(workspace) == (Record.VERDICT_UNSPECIFIED, '', True)


def test_a_curators_judgements_on_an_entry_stand_after_a_refill_that_adds_another_entry(
    session: _Session, workspace: pathlib.Path
) -> None:
    session.put_set([_row('chr2-1234567-C-T'), _row('chr2-2000-G-A')])
    first = _diagnosis(_snv(1234567, ref='C', alt='T'))
    added = _diagnosis(_snv(2000, ref='G', alt='A'))

    with session.serving():
        widgets.update(_ASSET, lambda _committed: candidate_diagnoses.fill(_record(first)), workspace=workspace)
        _commit(workspace)
        _judged_by_a_curator(workspace)
        widgets.update(_ASSET, lambda _committed: candidate_diagnoses.fill(_record(first, added)), workspace=workspace)

    assert ([len(facts.calls) for facts in _all_facts(_committed(workspace))], _judgements(workspace)) == (
        [3, 3],
        (Record.VERDICT_FOLLOW_UP, 'Sanger first.', True),
    )


def test_a_curators_judgements_are_cleared_when_the_agent_changes_the_position_of_the_variant(
    session: _Session, workspace: pathlib.Path
) -> None:
    session.put_set([_row('chr2-1234567-C-T'), _row('chr2-1234568-C-T')])

    def claimed_at(pos: int) -> Record:
        variant = _snv(pos, ref='C', alt='T', id='variant-a')
        return _record(Record.Entry(id='entry-a', diagnoses=[_diagnosis(variant, id='diagnosis-a')]))

    with session.serving():
        widgets.update(_ASSET, lambda _committed: candidate_diagnoses.fill(claimed_at(1234567)), workspace=workspace)
        _commit(workspace)
        _judged_by_a_curator(workspace)
        widgets.update(_ASSET, lambda _committed: candidate_diagnoses.fill(claimed_at(1234568)), workspace=workspace)

    assert _judgements(workspace) == (Record.VERDICT_UNSPECIFIED, '', False)
