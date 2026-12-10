"""The ids and the facts of a candidate-diagnoses record, filled in from their sources.

``fill`` takes a ``CandidateDiagnoses`` record (``/usr/local/share/themis/widgets/candidate_diagnoses.proto``) and
returns a copy in which every empty ``id`` is set, and the ``facts`` of every variant and the ``gene_facts`` of every
diagnosis that names a gene are written anew::

    from themis.agent import candidate_diagnoses, widgets

    filled = candidate_diagnoses.fill(record, cache_dir='/workspace/scratch/cache')
    widgets.update('assets/candidates.binpb', lambda committed: filled)

- A variant's ``facts`` are written for the ``hgnc_id`` of its diagnosis and the ``transcript`` that the variant
  names. A diagnosis that names an ``hgnc_id`` has ``gene_facts``, so a gene that several diagnoses name has its
  facts in each of them.
- A sequence variant's blocks come from the row of ``variants`` with its ``chrom``, ``pos``, ``ref`` and ``alt``
  as the record states them; the comment on ``Variant`` in the record's proto states the form of the tables' rows.
  A ``<DEL>``, ``<DUP>`` or ``<INV>`` gets its calls from the one record of ``sv`` with its ``chrom``, ``pos``,
  ``end`` and type, and no other block. A ``<UPD>`` gets no block.
- A call holds what the row states of one sequenced member: the tables' ``gt``, ``carries`` and ``zygosity``, each
  as the tables state it, and of ``variants`` the depth, the reads of the alternate allele and the genotype
  quality. The comment on ``MemberCall`` in the record's proto says what the tables' values state, and that they
  have no word for a hemizygous call.
- The annotation is on one transcript of the diagnosis's gene. For a variant that names a ``transcript``, it is
  that one, as the variant's row of ``transcripts`` on it states it. For any other variant it is the MANE Select
  transcript that ``variants`` names for the gene, and a variant that names the accession of that transcript is
  annotated as one that names none. Where ``variants`` names no MANE Select transcript for the gene of a variant
  that names no transcript, where ``transcripts`` holds no row of the variant on the transcript named, or where
  that row does not state the diagnosis's gene, the annotation is the genomic HGVS alone, and nothing is taken from
  another transcript. The line in ``gaps`` for a gene without a MANE Select transcript lists the canonical Ensembl
  transcripts of the gene on which ``transcripts`` holds the variant. The annotation's ``consequences`` are the
  ``consequences`` of the variant's row of ``transcripts`` on its transcript, every term in the row's order.
  ``variants`` states one term for a gene's MANE Select transcript, the first of that list. The annotation does not
  hold it. Where ``transcripts`` holds no row of the variant on that transcript, a line in ``gaps`` gives the term.
- The population block holds gnomAD's joint counts as ``variants`` states them, and beside them what ``variants``
  states of each callset that holds the allele: the callset's own counts, its allele number and its ancestry
  groups.
- The scores are the tables' ``revel``, ``alphamissense_max`` and ``spliceai_max``, as ``PREDICTOR_REVEL``,
  ``PREDICTOR_ALPHAMISSENSE_MAX`` and ``PREDICTOR_SPLICEAI_MAX``. Where the annotation's ``consequences`` hold
  ``missense_variant``, the score of the predictor that the SVCv4 predictor policy selects for the gene stands
  before them, where the tables hold it, with the initial points that the SVCv4 threshold table of that predictor
  gives the score: the points before the framework's factor for the gene's mechanism and the exon's relevance.
  AlphaMissense's is the score of ``transcripts`` that the comment on ``PREDICTOR_ALPHAMISSENSE`` in the record's
  proto describes. Of the policy's predictors,
  ``transcripts`` holds a score of AlphaMissense alone, and holds it on its rows of Ensembl transcripts alone. A
  score that ``transcripts`` holds on the same row from AlphaMissense's file of isoforms is listed as
  ``PREDICTOR_ALPHAMISSENSE_ISOFORM``, without points.
- A gene's validity curations are all that ``GeneDisease.DescribeGene`` holds for the gene, for whatever disease.
  The request names the gene alone, so a gene has the same curations in every diagnosis that names it, and nothing
  in them states which is about a diagnosis's disease. A curation holds every assertion that the rpc states for
  it, in the rpc's order, which is the order of the source's table and no order in time. Each is a statement with
  its own classification, its submitter where the source names one, and its date as the source writes it. GenCC
  holds an assertion for each submitter. ClinGen holds one for each curation, and more than one where its table
  holds a disease and a mode more than once. A gene's panels are the gene entries of
  ``panelapp_australia.entries``. Where the table holds several gene entries of one panel for the gene, those that
  state the same confidence level and the same mode of inheritance are written once, and those that differ in
  either are each written. Two panels of one name are two entries.
- A line in ``gaps`` names a block and says why it is absent or what it lacks.
- Every text and every list of a source is written as the source states it, at whatever length. A value of a source
  that the record has no form for stops ``fill``: a term outside a vocabulary that the record lists, a number outside
  the range of its field, a count below zero, or an empty text where the record takes none. The error names the
  source, the variant or the gene, and the field.
- ``origin``, ``zygosity`` and ``phase`` are returned as the record states them. ``fill`` prints a line on stderr
  for each of these contradictions in a diagnosis: ``cis`` beside a variant stated as homozygous; ``trans`` or
  ``cis`` for variants on several chromosomes or on ``chrM``; a zygosity of the mitochondrial genome on a nuclear
  chromosome, or of a nuclear chromosome on ``chrM``; and, in a diagnosis without a ``<UPD>``, ``cis`` where the
  stated origins include both parents. A ``<UPD>`` is not counted among the variants. No origin is held against
  the members' calls. These lines are the last that ``fill`` prints.
- An id that ``fill`` sets is made of the variants' ``chrom``, ``pos``, ``ref``, ``alt`` and ``end``, and for a
  diagnosis of its ``ontology_id`` as well, or of its ``disease`` where that is empty. An allele of more than 24
  bases and a joined id of more than 120 characters are written as digests. Of two entries that state the same of
  these, the later in ``ranked`` has a number after its id.
- ``fill`` changes nothing else, and sets no field that is a user's judgement.
- ``GRCH38_CHROMOSOME_LENGTHS`` holds the length of each chromosome on GRCh38 by the name that the record writes it
  with, such as ``chr15``. A ``<UPD>`` of a whole chromosome has ``pos`` 1 and that length as its ``end``.
- It reads the tables through ``themis.agent.sql.connect()``, so it runs in the process that holds the SQL engine.
- The rpcs of one call have 20 seconds between them. What is not answered by then is a gap, and with ``cache_dir``
  a later call does not ask again for what an earlier one was answered.
"""

# Guest-side: shipped into the guest rootfs as `themis.agent.candidate_diagnoses`. `COLUMNS` names every column it
# reads of a family's tables, with the type the annotation pipeline's column contract gives the column.

from __future__ import annotations

import contextlib
import dataclasses
import decimal
import hashlib
import os
import sys
import time
import types
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import Literal, Protocol, cast

import duckdb
import grpc
import protovalidate
from duckdb import sqltypes
from google.protobuf import message

from themis.reference_data import panelapp_australia_snapshot
from themis.rpc import gene_disease_pb2
from themis.svcv4 import predictor_policy, predictors, provenance
from themis.widgets.models import candidate_diagnoses_pb2

from . import retry, services, sql

Record = candidate_diagnoses_pb2.CandidateDiagnoses

# The versions of the annotation tables whose columns `COLUMNS` names, each by its first two numbers: a version
# that differs from one of these in its third number alone is read as well. Under one version the pipeline keeps
# every column's name, type and meaning, so the check of the names finds a column that is gone or retyped, and only
# the version tells that a column means something else.
TABLES_VERSIONS = frozenset({'0.5'})
# What the rpcs of one `fill` get: the lookups of the genes between them, and one rpc with its retries. A shell
# call ends after 110 seconds, and the tables are read before the first rpc. A gene costs one request, which the
# service answers from the reference tables in its memory.
GENE_LOOKUPS_BUDGET_S = 20.0
RPC_TIMEOUT_S = 20.0

VARIANTS = 'variants'
TRANSCRIPTS = 'transcripts'
SV = 'sv'
PANELAPP_ENTRIES = f'{sql.PANELAPP_AUSTRALIA_SCHEMA}.{panelapp_australia_snapshot.ENTRIES}'

# The number of bases of each chromosome on GRCh38. The record's rule `variant.last_base_within_chromosome` holds
# the same 25 lengths, and a test holds the two to each other.
GRCH38_CHROMOSOME_LENGTHS: Mapping[str, int] = types.MappingProxyType(
    {
        'chr1': 248956422,
        'chr2': 242193529,
        'chr3': 198295559,
        'chr4': 190214555,
        'chr5': 181538259,
        'chr6': 170805979,
        'chr7': 159345973,
        'chr8': 145138636,
        'chr9': 138394717,
        'chr10': 133797422,
        'chr11': 135086622,
        'chr12': 133275309,
        'chr13': 114364328,
        'chr14': 107043718,
        'chr15': 101991189,
        'chr16': 90338345,
        'chr17': 83257441,
        'chr18': 80373285,
        'chr19': 58617616,
        'chr20': 64444167,
        'chr21': 46709983,
        'chr22': 50818468,
        'chrX': 156040895,
        'chrY': 57227415,
        'chrM': 16569,
    }
)

# A joined id longer than this is written as a digest. An id has at most 128 characters, and the suffix that tells
# two equal ids apart has to fit as well.
_JOINED_ID_CHARACTERS = 120
_ALLELE_BASES_IN_AN_ID = 24
_UPD = '<UPD>'
_SV_TYPE = {'<DEL>': 'DEL', '<DUP>': 'DUP', '<INV>': 'INV'}
# The line on each block of a sequence variant that no row of `variants` states as the record states it.
_NO_ROW = "The family's tables hold no row equal to this variant as written."
_MISSENSE = 'missense_variant'
_MITOCHONDRIAL = 'chrM'
# The record's member for each zygosity that the tables of `TABLES_VERSIONS` state of a call.
_CALL_ZYGOSITIES: Mapping[str, Record.MemberCall.Zygosity] = {
    'hom_ref': Record.MemberCall.ZYGOSITY_HOM_REF,
    'het': Record.MemberCall.ZYGOSITY_HET,
    'hom_alt': Record.MemberCall.ZYGOSITY_HOM_ALT,
}

# The pseudoautosomal regions of chrX on GRCh38, each by its first and its last base.
_CHRX_PSEUDOAUTOSOMAL = ((10001, 2781479), (155701383, 156030895))

_GENOMES_GROUPS = ('afr', 'ami', 'amr', 'asj', 'eas', 'fin', 'mid', 'nfe', 'sas', 'remaining')
# Each of gnomAD's callsets, with the ancestry groups it counts.
_CALLSET_GROUPS = {'genomes': _GENOMES_GROUPS, 'exomes': tuple(group for group in _GENOMES_GROUPS if group != 'ami')}
# The group of every callset whose allele count is of males.
_MALE = 'male'
_COUNTS = ('ac', 'an', 'hom')


@dataclasses.dataclass(frozen=True)
class _Dataset:
    """One dataset that the tables are annotated from, as the manifest's ``annotation.source_versions`` names it.

    Both names are the annotator's, which the manifest carries from the run's configuration: a new catalog of the
    annotator can rename either, and a dataset is one only under the exact spelling of both.

    Attributes:
        source: The annotation source. A run pins a source with all its types, or not at all.
        annotation_type: The dataset's type. A source has a dataset of each of its types.
    """

    source: str
    annotation_type: str

    @property
    def name(self) -> str:
        """The dataset's name in an entry of a ``Source``."""
        return f'{self.source} {self.annotation_type}'


# The annotation type of the datasets that a source's columns of `variants` and scores of `transcripts` are
# annotated from. A source's dataset of another type annotates none of them.
_SMALL_VARIANT = 'SmallVariant'
# The annotation type of the datasets that hold transcripts, which a variant's consequence and HGVS names on a
# transcript are annotated from.
_GENE_MODELS = 'GeneModels'
# The datasets that a population block reads beside the joint archive: one of each callset, the genomes' first.
_CALLSET_DATASETS = (_Dataset('gnomad', _SMALL_VARIANT), _Dataset('gnomad-exome', _SMALL_VARIANT))
# The datasets that an annotation block reads.
_TRANSCRIPT_DATASETS = (_Dataset('Ensembl', _GENE_MODELS), _Dataset('RefSeq', _GENE_MODELS))


@dataclasses.dataclass(frozen=True)
class _ScoreColumn:
    """One score column of ``variants``.

    Attributes:
        dataset: The dataset that the column is annotated from.
        scored_by: The predictor of the SVCv4 policy whose score the column holds; ``None`` where it holds no
            such predictor's.
        member: What a score of the column is a score of, among a variant's scores.
    """

    dataset: _Dataset
    scored_by: predictors.Predictor | None
    member: Record.PredictorScore.Predictor


@dataclasses.dataclass(frozen=True)
class _TranscriptScore:
    """The scores of one predictor of the SVCv4 policy that ``transcripts`` holds.

    Attributes:
        column: The column of the score.
        of_isoform: The column that says that a score is of the predictor's file of isoforms and not of its main
            file.
        dataset: The dataset that the column is annotated from.
        main_file: What a score of the main file is a score of, among a variant's scores.
        isoforms_file: What a score of the file of isoforms is a score of.
    """

    column: str
    of_isoform: str
    dataset: _Dataset
    main_file: Record.PredictorScore.Predictor
    isoforms_file: Record.PredictorScore.Predictor


_SCORE_COLUMNS: Mapping[str, _ScoreColumn] = {
    'revel': _ScoreColumn(
        _Dataset('REVEL', _SMALL_VARIANT), predictors.Predictor.REVEL, Record.PredictorScore.PREDICTOR_REVEL
    ),
    'alphamissense_max': _ScoreColumn(
        _Dataset('alphaMissense', _SMALL_VARIANT),
        predictors.Predictor.ALPHAMISSENSE,
        Record.PredictorScore.PREDICTOR_ALPHAMISSENSE_MAX,
    ),
    'spliceai_max': _ScoreColumn(
        _Dataset('spliceAI', _SMALL_VARIANT), None, Record.PredictorScore.PREDICTOR_SPLICEAI_MAX
    ),
}
# Each predictor of the SVCv4 policy that `transcripts` scores.
_TRANSCRIPT_SCORES: Mapping[predictors.Predictor, _TranscriptScore] = {
    predictors.Predictor.ALPHAMISSENSE: _TranscriptScore(
        column='alphamissense_pathogenicity',
        of_isoform='alphamissense_is_isoform',
        dataset=_Dataset('alphaMissense', _SMALL_VARIANT),
        main_file=Record.PredictorScore.PREDICTOR_ALPHAMISSENSE,
        isoforms_file=Record.PredictorScore.PREDICTOR_ALPHAMISSENSE_ISOFORM,
    )
}
# What `transcripts.source` holds on a row of an Ensembl transcript. `is_canonical` is true on RefSeq rows too.
_ENSEMBL = 'Ensembl'
# The dataset that a ClinVar block reads.
_CLINVAR_DATASET = _Dataset('clinvar', _SMALL_VARIANT)


def _made_without_clinvar(omitted: frozenset[str]) -> bool:
    """Whether the run that left out the columns ``omitted`` named no ClinVar source, so there is no ClinVar block."""
    return 'clinvar_accession' in omitted


def _datasets_read(omitted: frozenset[str]) -> tuple[_Dataset, ...]:
    """Every dataset that a block reads of tables whose run left out the columns ``omitted``.

    A ``Source`` has entries for these alone, and the manifest is judged on these alone.
    """
    return (
        *_TRANSCRIPT_DATASETS,
        *_CALLSET_DATASETS,
        *(column.dataset for column in _SCORE_COLUMNS.values()),
        *(scores.dataset for scores in _TRANSCRIPT_SCORES.values()),
        *(() if _made_without_clinvar(omitted) else (_CLINVAR_DATASET,)),
    )


# The sources whose curations of validity `GeneDisease.DescribeGene` answers with, as `CuratedEntity.source`
# and the answer's provenance name them.
_VALIDITY_SOURCES = ('ClinGen Gene Validity', 'GenCC')
# The record's member for each of `panelapp_australia_snapshot.CONFIDENCE_LEVELS`, the levels that the job
# which writes a snapshot admits.
_CONFIDENCE_LEVELS: Mapping[str, Record.PanelEntry.Confidence] = {
    '3': Record.PanelEntry.CONFIDENCE_GREEN,
    '2': Record.PanelEntry.CONFIDENCE_AMBER,
    '1': Record.PanelEntry.CONFIDENCE_RED,
    '0': Record.PanelEntry.CONFIDENCE_NO_LIST,
}

# The engine's name for each Arrow type a column read here has.
ENGINE_TYPE = {
    'string': 'varchar',
    'int8': 'tinyint',
    'int32': 'integer',
    'int64': 'bigint',
    'float32': 'float',
    'float64': 'double',
    'bool': 'boolean',
}

# A sequence variant as the record or a row of `variants` states it: its chromosome, position, reference and
# alternative.
type _Allele = tuple[str, int, str, str]
# A variant as the record states it: its chromosome, position, reference, alternative and end.
type _Site = tuple[str, int, str, str, int]


class TablesError(Exception):
    """The session's tables are not ones ``fill`` reads, or hold a value that the record has no form for.

    The tables are the family's annotation tables and those of the PanelApp Australia snapshot.
    """


class ServiceError(Exception):
    """``GeneDisease.DescribeGene`` failed in a way that states nothing about the family or the record.

    The service refused a request that ``fill`` built, its answer breaks the rpc's contract, or its answer states
    a value that the record has no form for. The message names the rpc and what it answered, and for such a value
    the field and its rule in place of the value.
    """


# The source of an unfit value of each block, as its error words it, and the error. A block that is not listed is
# written from the family's tables.
_FAMILY_TABLES = (TablesError, "the family's tables hold")
_OTHER_SOURCES: Mapping[Record.Gap.Block, tuple[type[Exception], str]] = {
    Record.Gap.BLOCK_VALIDITY: (ServiceError, "GeneDisease.DescribeGene's answer states"),
    Record.Gap.BLOCK_PANELS: (TablesError, 'the PanelApp Australia snapshot holds'),
}


@dataclasses.dataclass(frozen=True)
class Column:
    """One value ``fill`` reads from a table.

    Attributes:
        table: The table.
        path: The column, then the fields of its structs down to the value. A list is passed through to its
            elements without a step. With ``of_member``, the path starts inside a member's column.
        type: The name of the value's Arrow type.
        of_member: The value is read from the column of each sequenced member.
        omittable: A run of the pipeline that did not name the column's source leaves the column out.
    """

    table: str
    path: tuple[str, ...]
    type: str
    of_member: bool = False
    omittable: bool = False


def _gnomad_columns() -> list[Column]:
    columns = [
        Column(VARIANTS, ('gnomad_joint_ac',), 'int32'),
        Column(VARIANTS, ('gnomad_joint_hom',), 'int32'),
        Column(VARIANTS, ('gnomad_joint_af',), 'float32'),
    ]
    for callset, groups in _CALLSET_GROUPS.items():
        columns += [Column(VARIANTS, (f'gnomad_{callset}_{count}',), 'int32') for count in _COUNTS]
        columns.append(Column(VARIANTS, (f'gnomad_{callset}_groups', _MALE, 'ac'), 'int32'))
        columns += [
            Column(VARIANTS, (f'gnomad_{callset}_groups', group, count), 'int32')
            for group in groups
            for count in _COUNTS
        ]
    return columns


# Every value read from a family's annotation tables.
COLUMNS: tuple[Column, ...] = (
    Column(VARIANTS, ('chrom',), 'string'),
    Column(VARIANTS, ('pos',), 'int32'),
    Column(VARIANTS, ('ref',), 'string'),
    Column(VARIANTS, ('alt',), 'string'),
    Column(VARIANTS, ('variant_id',), 'string'),
    Column(VARIANTS, ('hgvsg',), 'string'),
    Column(VARIANTS, ('genes', 'hgnc_id'), 'int32'),
    Column(VARIANTS, ('genes', 'gene_symbol'), 'string'),
    Column(VARIANTS, ('genes', 'mane_select_transcript_id'), 'string'),
    Column(VARIANTS, ('genes', 'mane_select_consequence'), 'string'),
    Column(VARIANTS, ('genes', 'mane_select_hgvsc'), 'string'),
    Column(VARIANTS, ('genes', 'mane_select_hgvsp'), 'string'),
    *_gnomad_columns(),
    *(Column(VARIANTS, (score,), 'float64') for score in _SCORE_COLUMNS),
    Column(VARIANTS, ('clinvar_accession',), 'string', omittable=True),
    Column(VARIANTS, ('clinvar_classification',), 'string', omittable=True),
    Column(VARIANTS, ('clinvar_stars',), 'int8', omittable=True),
    Column(VARIANTS, ('clinvar_conditions',), 'string', omittable=True),
    Column(VARIANTS, ('gt',), 'string', of_member=True),
    Column(VARIANTS, ('carries',), 'bool', of_member=True),
    Column(VARIANTS, ('zygosity',), 'string', of_member=True),
    Column(VARIANTS, ('gq',), 'int32', of_member=True),
    Column(VARIANTS, ('dp',), 'int32', of_member=True),
    Column(VARIANTS, ('ad_alt',), 'int32', of_member=True),
    Column(TRANSCRIPTS, ('chrom',), 'string'),
    Column(TRANSCRIPTS, ('pos',), 'int32'),
    Column(TRANSCRIPTS, ('variant_id',), 'string'),
    Column(TRANSCRIPTS, ('transcript_id',), 'string'),
    Column(TRANSCRIPTS, ('consequences',), 'string'),
    Column(TRANSCRIPTS, ('hgvsc',), 'string'),
    Column(TRANSCRIPTS, ('hgvsp',), 'string'),
    Column(TRANSCRIPTS, ('source',), 'string'),
    Column(TRANSCRIPTS, ('hgnc_id',), 'int32'),
    Column(TRANSCRIPTS, ('is_canonical',), 'bool'),
    Column(TRANSCRIPTS, ('protein_pos',), 'string'),
    Column(TRANSCRIPTS, ('amino_acids',), 'string'),
    *(Column(TRANSCRIPTS, (scores.column,), 'float64') for scores in _TRANSCRIPT_SCORES.values()),
    *(Column(TRANSCRIPTS, (scores.of_isoform,), 'bool') for scores in _TRANSCRIPT_SCORES.values()),
    Column(SV, ('chrom',), 'string'),
    Column(SV, ('pos',), 'int32'),
    Column(SV, ('end_pos',), 'int32'),
    Column(SV, ('sv_type',), 'string'),
    Column(SV, ('gt',), 'string', of_member=True),
    Column(SV, ('carries',), 'bool', of_member=True),
    Column(SV, ('zygosity',), 'string', of_member=True),
    Column(SV, ('gq',), 'int32', of_member=True),
)

# Every value read from the PanelApp Australia snapshot's table of entries.
PANELAPP_COLUMNS: tuple[Column, ...] = (
    Column(PANELAPP_ENTRIES, ('entity_type',), 'string'),
    Column(PANELAPP_ENTRIES, ('gene_data', 'hgnc_id'), 'string'),
    Column(PANELAPP_ENTRIES, ('panel_id',), 'int64'),
    Column(PANELAPP_ENTRIES, ('panel_name',), 'string'),
    Column(PANELAPP_ENTRIES, ('confidence_level',), 'string'),
    Column(PANELAPP_ENTRIES, ('mode_of_inheritance',), 'string'),
)


@dataclasses.dataclass(frozen=True)
class _Gene:
    """The gene that a diagnosis names.

    Attributes:
        hgnc_id: Its HGNC id as the record, the services and the snapshot write it, such as ``HGNC:1100``.
        number: The same id as the family's tables write it.
    """

    hgnc_id: str
    number: int


def fill(
    record: Record,
    *,
    tables: str | None = None,
    cache_dir: str | os.PathLike[str] | None = None,
) -> Record:
    """A copy of ``record`` with its empty ids set and the facts of its variants and of their genes written anew.

    Each line written to a ``gaps`` is printed on stderr as well, as
    ``[themis.agent.candidate_diagnoses] <variant or gene>: <block>: <line>``: a variant with the ``hgnc_id`` of its
    diagnosis and the transcript that it names, a gene by its ``hgnc_id``. Each contradiction that the module's
    description lists is printed as ``[themis.agent.candidate_diagnoses] <variant>: zygosity: <line>`` or as
    ``[themis.agent.candidate_diagnoses] <the diagnosis's variants>: phase: <line>``, and the copy states those
    fields as ``record`` does. A line that several diagnoses give alike is printed once.

    Args:
        record: The record, with or without ids and facts. It is left as it is.
        tables: The schema of the set of annotation tables to read, as ``themis.agent.sql.schema_name`` gives it.
            A session with exactly one set needs none.
        cache_dir: Passed to ``themis.agent.retry.call`` for every rpc.

    Returns:
        The copy. A record without an entry is returned with nothing read.

    Raises:
        protovalidate.ValidationError: ``record`` breaks a rule of its schema, apart from its empty ids and the
            facts that it holds. Nothing has been read. Raised after the facts are filled, it is a fault of this
            module.
        TablesError: The session has no set of annotation tables, has several and ``tables`` names none of them,
            the first two numbers of the set's ``manifest.schema_version`` are not among ``TABLES_VERSIONS``, the
            manifest lacks a key that is read, a manifest states an empty version, file name or time of crawl,
            the manifest pins versions of an annotation source and none of the type that is read, a table lacks
            a column that is read, ``variants`` holds several rows for one of the record's variants, a row of one
            of the record's variants holds no call for a sequenced member, a call of one of them states a zygosity
            other than ``het``, ``hom_alt`` and ``hom_ref``, a score that is read of one of them is outside its
            predictor's range, the snapshot states a confidence level other than ``0``, ``1``, ``2`` and ``3`` for
            one of the record's genes, or a table of the family or of the snapshot holds a value for one of the
            record's variants or genes that the record has no form for. No rpc has been issued.
        themis.agent.sql.AnnotationTablesError: As ``themis.agent.sql.manifests`` and ``themis.agent.sql.connect``
            raise it. No rpc has been issued.
        themis.agent.sql.PanelAppAustraliaTablesError: As ``themis.agent.sql.panelapp_australia_manifest`` and
            ``themis.agent.sql.connect`` raise it. No rpc has been issued.
        OSError: The file channel does not give the names of the session's files or a manifest, or as
            ``themis.agent.sql.connect`` raises it. No rpc has been issued.
        RuntimeError: As ``themis.agent.sql.connect`` raises it. No rpc has been issued.
        duckdb.Error: The engine could not read a table. No rpc has been issued.
        themis.svcv4.predictor_policy.PredictorPolicyError: The packaged predictor policy cannot be read.
        ServiceError: ``GeneDisease.DescribeGene`` refused a request that ``fill`` built, its answer breaks the
            rpc's contract, or its answer states a value that the record has no form for. No record is returned.
    """
    return _fill(record, tables=tables, cache_dir=cache_dir, policy=None)


def _fill(
    record: Record,
    *,
    tables: str | None,
    cache_dir: str | os.PathLike[str] | None,
    policy: predictor_policy.Policy | None,
) -> Record:
    """``fill`` under ``policy``, the SVCv4 predictor policy; under the packaged one where it is ``None``."""
    filled = Record()
    filled.CopyFrom(record)
    _set_ids(filled)
    diagnoses = [diagnosis for entry in filled.ranked for diagnosis in entry.diagnoses]
    for diagnosis in diagnoses:
        diagnosis.ClearField('gene_facts')
        for variant in diagnosis.variants:
            variant.ClearField('facts')
    protovalidate.validate(filled)
    if not diagnoses:
        return filled
    # The record's rules hold an `hgnc_id` to its form, so a gene is read from it only now.
    named = [
        (diagnosis, _Gene(diagnosis.hgnc_id, int(diagnosis.hgnc_id.removeprefix('HGNC:'))))
        if diagnosis.hgnc_id
        else (diagnosis, None)
        for diagnosis in diagnoses
    ]
    if policy is None:
        policy = predictor_policy.load_policy()
    claims = [(variant, gene) for diagnosis, gene in named for variant in diagnosis.variants]
    genes = list(dict.fromkeys(gene for _, gene in named if gene is not None))
    read = _read_tables(claims, genes, tables)
    # Every value of the tables is written before the first rpc, so that one the record has no form for stops the
    # call before a service is asked.
    for variant, gene in claims:
        variant.facts.CopyFrom(_variant_facts(variant, gene, read, policy))
    panels = {gene: _panels(gene, read) for gene in genes}
    for gene, of_gene in panels.items():
        _require_fit(of_gene, gene.hgnc_id)
    lookups = _Lookups(GENE_LOOKUPS_BUDGET_S, cache_dir)
    of_genes = {gene: _gene_facts(gene, panels[gene], lookups) for gene in genes}
    for diagnosis, gene in named:
        if gene is not None:
            diagnosis.gene_facts.CopyFrom(of_genes[gene])
    protovalidate.validate(filled)
    _report(filled)
    return filled


def _place(variant: Record.Variant) -> str:
    """A variant as a line on stderr and an error name it."""
    place = f'{variant.chrom}:{variant.pos} {variant.ref}>{variant.alt}'
    return f'{place} to {variant.end}' if variant.end else place


def _word(member: str) -> str:
    """The word of an enum's member in a line: ``heterozygous`` for ``ZYGOSITY_HETEROZYGOUS``."""
    return member.split('_', 1)[1].lower()


def _report(filled: Record) -> None:
    """Print on stderr, which a snippet's tool result shows, the lines of the gaps of ``filled`` and its contradictions.

    The contradictions come after the lines of every gap, so they end what a call prints. A line that several
    diagnoses give alike is printed once.
    """
    of_gaps: list[str] = []
    contradictions: list[str] = []
    for entry in filled.ranked:
        for diagnosis in entry.diagnoses:
            for variant in diagnosis.variants:
                about = ', '.join(
                    part for part in (_place(variant), diagnosis.hgnc_id, variant.transcript.accession) if part
                )
                of_gaps += [_gap_line(about, gap) for gap in variant.facts.gaps]
                contradictions += _zygosity_contradictions(variant)
            of_gaps += [_gap_line(diagnosis.hgnc_id, gap) for gap in diagnosis.gene_facts.gaps]
            contradictions += _phase_contradictions(diagnosis)
    for line in dict.fromkeys([*of_gaps, *contradictions]):
        print(f'[themis.agent.candidate_diagnoses] {line}', file=sys.stderr)


def _gap_line(about: str, gap: Record.Gap) -> str:
    return f'{about}: {_word(Record.Gap.Block.Name(gap.block))}: {gap.reason}'


def _zygosity_contradictions(variant: Record.Variant) -> list[str]:
    """The line on a zygosity that cannot apply to the variant's chromosome, by the comment on each ``Zygosity``.

    The zygosities of the mitochondrial genome apply on ``chrM`` alone, and those of a nuclear place nowhere on
    it. Where on the nuclear chromosomes ``hemizygous`` applies is not checked: it depends on the member's sex and
    the pseudoautosomal regions, and on an autosome a variant opposite a deletion of its place is on the member's
    only copy too.
    """
    zygosities = Record.Variant.Zygosity
    of_mitochondrial = variant.zygosity in (zygosities.ZYGOSITY_HOMOPLASMIC, zygosities.ZYGOSITY_HETEROPLASMIC)
    of_nuclear = variant.zygosity in (
        zygosities.ZYGOSITY_HETEROZYGOUS,
        zygosities.ZYGOSITY_HOMOZYGOUS,
        zygosities.ZYGOSITY_HEMIZYGOUS,
    )
    on_mitochondrial = variant.chrom == _MITOCHONDRIAL
    if not ((of_mitochondrial and not on_mitochondrial) or (of_nuclear and on_mitochondrial)):
        return []
    stated = _word(zygosities.Name(variant.zygosity))
    return [
        f'{_place(variant)}: zygosity: The zygosity is stated as {stated}, and the variant lies on {variant.chrom}.'
    ]


def _phase_contradictions(diagnosis: Record.CandidateDiagnosis) -> list[str]:
    """The lines on a phase of ``trans`` or ``cis`` that the diagnosis's other statements rule out.

    Each holds what the record states against what it states elsewhere or against a chromosome, and rests on no
    call of a member. A ``<UPD>`` is not counted among the variants. A phase is of the two copies of one
    chromosome, so for variants on several chromosomes or on ``chrM`` that alone is reported. The origins are held
    against the phase only in a diagnosis without a ``<UPD>``.

    Each line is of a state that the record's own definitions rule out. Two states that look alike are not
    reported, because each can be true: ``trans`` where every variant is hemizygous, as of two variants on an
    autosome that each lie opposite a different deletion, and ``trans`` where every variant is heterozygous and
    of one parent's origin, as in a member who has two copies of the chromosome from that parent and a third from
    the other.
    """
    phases, zygosities, origins = Record.CandidateDiagnosis.Phase, Record.Variant.Zygosity, Record.Variant.Origin
    if diagnosis.phase not in (phases.PHASE_TRANS, phases.PHASE_CIS):
        return []
    counted = [variant for variant in diagnosis.variants if variant.alt != _UPD]
    start = f'{" + ".join(_place(variant) for variant in counted)}: phase: The phase is stated as '
    start += f'{_word(phases.Name(diagnosis.phase))}.'
    chromosomes = list(dict.fromkeys(variant.chrom for variant in counted))
    if len(chromosomes) > 1:
        return [f'{start} The variants lie on {len(chromosomes)} chromosomes: {", ".join(chromosomes)}.']
    if chromosomes == [_MITOCHONDRIAL]:
        return [f'{start} The variants lie on {_MITOCHONDRIAL}.']
    lines: list[str] = []
    in_trans = diagnosis.phase == phases.PHASE_TRANS
    homozygous = [variant for variant in counted if variant.zygosity == zygosities.ZYGOSITY_HOMOZYGOUS]
    if not in_trans and homozygous:
        lines.append(f'{start} Stated as homozygous: {", ".join(_place(variant) for variant in homozygous)}.')
    if len(counted) < len(diagnosis.variants):
        return lines
    stated = {variant.origin for variant in counted}
    of_parents = (origins.ORIGIN_MATERNAL, origins.ORIGIN_PATERNAL, origins.ORIGIN_BIPARENTAL)
    if not in_trans and (origins.ORIGIN_BIPARENTAL in stated or {*of_parents[:2]} <= stated):
        held = ', '.join(
            f'{_place(variant)} {_word(origins.Name(variant.origin))}'
            for variant in counted
            if variant.origin in of_parents
        )
        lines.append(f'{start} The diagnosis holds no {_UPD}, and the origins stated include both parents: {held}.')
    return lines


class _Keyed(Protocol):
    id: str


def _set_ids(record: Record) -> None:
    """Give every element without an id one that follows from what it claims, unique within its list.

    Two entries can claim the same variants for the same disease, as under two modes of inheritance, and no rule of
    the record refuses that: the later of two such ids gets a number after it.
    """
    for entry in record.ranked:
        for diagnosis in entry.diagnoses:
            _name(diagnosis.variants, _variant_id)
        _name(entry.diagnoses, _diagnosis_id)
    _name(record.ranked, lambda entry: _joined_id([diagnosis.id for diagnosis in entry.diagnoses], '|'))


def _name[Element: _Keyed](elements: Sequence[Element], derived: Callable[[Element], str]) -> None:
    taken = {element.id for element in elements if element.id}
    for element in elements:
        if element.id:
            continue
        stem = derived(element)
        name, count = stem, 1
        while name in taken:
            count += 1
            name = f'{stem}.{count}'
        element.id = name
        taken.add(name)


def _digest(text: str, characters: int) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:characters]


def _allele_in_an_id(allele: str) -> str:
    if len(allele) <= _ALLELE_BASES_IN_AN_ID:
        return allele
    return f'{len(allele)}nt.{_digest(allele, 16)}'


def _variant_id(variant: Record.Variant) -> str:
    parts = [variant.chrom, str(variant.pos), _allele_in_an_id(variant.ref), _allele_in_an_id(variant.alt)]
    if variant.end:
        parts.append(str(variant.end))
    return '-'.join(parts)


def _joined_id(ids: Sequence[str], separator: str, ending: str = '') -> str:
    """One id for a set of ids, whatever their order, with ``ending`` after them."""
    joined = separator.join(sorted(ids)) + ending
    return joined if len(joined) <= _JOINED_ID_CHARACTERS else f'sha256.{_digest(joined, 32)}'


def _diagnosis_id(diagnosis: Record.CandidateDiagnosis) -> str:
    """The ids of the diagnosis's variants, then its disease: by its ontology id, or by a digest of its label."""
    disease = diagnosis.ontology_id or f'disease.{_digest(diagnosis.disease, 12)}'
    return _joined_id([variant.id for variant in diagnosis.variants], '+', f':{disease}')


def _source_entry(dataset: str, stated: str | None, *, label: Literal['file', 'crawled'] | None = None) -> str:
    """One entry of a ``Source``'s ``versions``: a dataset's name, a colon, and what its source states of it.

    Args:
        dataset: The dataset's name, as its source gives it where it gives one.
        stated: The dataset's version as its source states it; ``None`` where the source states none.
        label: What ``stated`` is where it is no version: the name of the dataset's file, or the time of its crawl.
    """
    if stated is None:
        return f'{dataset}: no version stated'
    return f'{dataset}: {stated}' if label is None else f'{dataset}: {label} {stated}'


@dataclasses.dataclass(frozen=True)
class _TableSet:
    """One of the session's sets of annotation tables, as its manifest describes it.

    Attributes:
        schema: The schema of the set's views.
        version: The tables' version, as a ``Source`` states it.
        members: The sample name of each sequenced member, in the order of their columns.
        tables: The tables the set has.
        omitted: The columns of ``variants`` that the run left out.
        entries: The entries of a ``Source`` for each of ``_datasets_read``, as ``_dataset_entries`` gives them.
        joint_archive: The archive of gnomAD's joint values, as a ``Source`` states it. The manifest gives its
            file name, and neither a name nor a version of the dataset in it.
    """

    schema: str
    version: str
    members: tuple[str, ...]
    tables: frozenset[str]
    omitted: frozenset[str]
    entries: Mapping[_Dataset, tuple[str, ...]]
    joint_archive: str

    def relation(self, table: str) -> str:
        return f'{self.schema}.{table}'

    def versions(self, *datasets: _Dataset) -> list[str]:
        """The entries of a ``Source`` for the ``datasets`` that a block reads, dataset by dataset in their order.

        Raises:
            KeyError: A dataset is not among ``_datasets_read``, so the manifest was not checked for it.
        """
        return [entry for dataset in datasets for entry in self.entries[dataset]]


@dataclasses.dataclass(frozen=True)
class _Read:
    """What one ``fill`` read from the tables.

    Attributes:
        table_set: The set of annotation tables.
        variants: The row of ``variants`` of each sequence variant of the record that has one: the row that
            states the variant's chromosome, position, reference and alternative as the record states them.
        transcripts: The rows of ``transcripts`` of each variant on the transcript it names, in every version the
            table holds it in, on the MANE Select transcript of its gene and on every canonical Ensembl
            transcript, by their variant id and transcript id.
        structural: The rows of ``sv`` at the place of a structural variant of the record; ``None`` in a set
            without the table.
        panels: What the gene entries of the PanelApp Australia snapshot state of each gene, by HGNC id, as
            ``_read_panels`` returns it; ``None`` in a session without the snapshot.
        crawled_at: When the snapshot was taken, as its manifest states it.
        calls: The calls block of each variant of the record that has one, by the variant's ``_site``: a sequence
            variant that has a row, and a structural variant.
    """

    table_set: _TableSet
    variants: Mapping[_Allele, Mapping[str, object]]
    transcripts: Mapping[tuple[str, str], Mapping[str, object]]
    structural: Sequence[Mapping[str, object]] | None
    panels: Mapping[str, Sequence[Mapping[str, object]]] | None
    crawled_at: str
    calls: Mapping[_Site, _Part[Record.VariantFacts]]


def _under[Kind](document: object, path: tuple[str, ...], kind: type[Kind], where: str) -> Kind:
    """The value at ``path`` in a JSON ``document``.

    Raises:
        TablesError: The document has no value of ``kind`` there.
    """
    value = document
    for key in path:
        value = cast('dict[str, object]', value).get(key) if isinstance(value, dict) else None
    if not isinstance(value, kind):
        raise TablesError(f'{where} has no {kind.__name__} under {".".join(path)}')
    return value


def _stated_under(document: object, path: tuple[str, ...], where: str, *, of: str) -> str:
    """The text at ``path`` in a JSON ``document`` that an entry of a ``Source`` states of a dataset.

    Args:
        document: The JSON document.
        path: The keys that lead to the text.
        where: The document, as an error names it.
        of: What the text states and the dataset it states it of, as an error names them.

    Raises:
        TablesError: The document has no string there, or a string that holds nothing but spaces.
    """
    stated = _under(document, path, str, where)
    if not stated.strip():
        raise TablesError(f'{where} has an empty string under {".".join(path)}, where it states {of}')
    return stated


def _dataset_entries(
    datasets: Sequence[_Dataset], pinned: Sequence[tuple[_Dataset, str]], where: str
) -> dict[_Dataset, tuple[str, ...]]:
    """The entries of a ``Source`` for each of ``datasets``.

    A dataset has an entry for each version that the manifest pins of it, in the manifest's order. A dataset
    whose source the manifest does not name has one entry, which says that no version is stated.

    Args:
        datasets: The datasets that a block reads.
        pinned: Each version that the manifest pins, with its dataset, in the manifest's order.
        where: The manifest, as an error names it.

    Raises:
        TablesError: The manifest pins versions of a dataset's source and none of the dataset's type. A run
            pins a source with all its types, so the type has another name than the one read here.
    """
    entries: dict[_Dataset, tuple[str, ...]] = {}
    for dataset in datasets:
        versions = [version for of, version in pinned if of == dataset]
        if versions:
            entries[dataset] = tuple(_source_entry(dataset.name, version) for version in versions)
            continue
        types = sorted({of.annotation_type for of, _ in pinned if of.source == dataset.source})
        if types:
            raise TablesError(
                f'{where} pins versions of {dataset.source} and none of the type {dataset.annotation_type} that '
                f'is read here. It pins the types: {", ".join(types)}'
            )
        entries[dataset] = (_source_entry(dataset.name, None),)
    return entries


def _table_set(tables: str | None) -> _TableSet:
    """The session's set of annotation tables to read.

    Raises:
        TablesError: The session has no set, has several and ``tables`` names none of them, or the set's
            manifest states a version of the tables that is not among ``TABLES_VERSIONS``, lacks a key that is
            read, states an empty version of a dataset or an empty file name of the joint archive, or pins
            versions of a source that is read and none of the type that is read.
    """
    manifests = sql.manifests()
    if not manifests:
        raise TablesError('the session has no set of annotation tables, so there is no table to read a fact from')
    held = ', '.join(sorted(manifests))
    if tables is None:
        if len(manifests) > 1:
            raise TablesError(
                f'the session has {len(manifests)} sets of annotation tables, so `tables` has to name the schema '
                f'of one: {held}'
            )
        tables = next(iter(manifests))
    if tables not in manifests:
        raise TablesError(f'the session has no set of annotation tables with the schema {tables!r}. It has: {held}')
    where = f'the manifest of {tables}'
    manifest = manifests[tables]
    version = _under(manifest, ('schema_version',), str, where)
    if '.'.join(version.split('.')[:2]) not in TABLES_VERSIONS:
        raise TablesError(
            f'the tables of {tables} have the version {version} ({where}, schema_version), and the columns read '
            f'here are those of the versions {", ".join(f"{read}.x" for read in sorted(TABLES_VERSIONS))}'
        )
    members: list[str] = []
    for member in _under(manifest, ('members',), list, where):
        if _under(member, ('sequenced',), bool, f'a member in {where}'):
            members.append(_under(member, ('sample_id',), str, f'a member in {where}'))
    pinned: list[tuple[_Dataset, str]] = []
    for entry in _under(manifest, ('annotation', 'source_versions'), list, where):
        of_entry = f'an entry of annotation.source_versions in {where}'
        dataset = _Dataset(
            source=_under(entry, ('source',), str, of_entry),
            annotation_type=_under(entry, ('annotation_type',), str, of_entry),
        )
        pinned.append((dataset, _stated_under(entry, ('version',), of_entry, of=f'the version of {dataset.name}')))
    omitted = frozenset(
        _under(column, (), str, f'omitted_columns in {where}')
        for column in _under(manifest, ('omitted_columns',), list, where)
    )
    return _TableSet(
        schema=tables,
        version=_source_entry('annotation tables', version),
        members=tuple(members),
        tables=frozenset(
            _under(table, ('table',), str, f'an entry of tables in {where}')
            for table in _under(manifest, ('tables',), list, where)
        ),
        omitted=omitted,
        entries=_dataset_entries(_datasets_read(omitted), pinned, where),
        joint_archive=_source_entry(
            'gnomAD joint archive',
            _stated_under(manifest, ('gnomad_joint', 'archive'), where, of='the file of the gnomAD joint archive'),
            label='file',
        ),
    )


def _type_at(kind: sqltypes.DuckDBPyType | None, path: Sequence[str]) -> str | None:
    """The engine's name for the type at ``path`` below a column of type ``kind``, or ``None`` where nothing is.

    A list stands for its elements, at the end of the path as on the way.
    """
    for step in (*path, None):
        while kind is not None and kind.id == 'list':
            kind = cast('sqltypes.DuckDBPyType', kind.children[0][1])
        if step is None or kind is None:
            break
        if kind.id != 'struct':
            return None
        kind = cast('sqltypes.DuckDBPyType | None', dict(kind.children).get(step))
    return None if kind is None else kind.id


def _lacking(
    connection: duckdb.DuckDBPyConnection, relation: str, columns: Iterable[Column], members: Sequence[str]
) -> list[str]:
    """Each of ``columns`` that the view ``relation`` lacks or holds with another type, as an error names it."""
    described = connection.sql(f'SELECT * FROM {relation} LIMIT 0')  # noqa: S608 - names of the helper's own
    held = dict(zip(described.columns, described.types, strict=True))
    lacking: list[str] = []
    for column in columns:
        places = (
            [(member, column.path) for member in members] if column.of_member else [(column.path[0], column.path[1:])]
        )
        lacking += [
            f'{relation}.{".".join((root, *path))} ({column.type})'
            for root, path in places
            if _type_at(held.get(root), path) != ENGINE_TYPE[column.type]
        ]
    return lacking


def _require_columns(connection: duckdb.DuckDBPyConnection, table_set: _TableSet, *, snapshot: bool) -> None:
    """Check that every value ``fill`` reads is in the views, with the type it is read as.

    Raises:
        TablesError: The set lacks a table that every set has, or a view lacks a column or holds it with
            another type. The message names each.
    """
    absent = sorted({VARIANTS, TRANSCRIPTS} - table_set.tables)
    if absent:
        raise TablesError(f'the set {table_set.schema} has no table {" and no table ".join(absent)}')
    lacking: list[str] = []
    for table in sorted(table_set.tables & {VARIANTS, TRANSCRIPTS, SV}):
        columns = [
            column
            for column in COLUMNS
            if column.table == table and not (column.omittable and column.path[0] in table_set.omitted)
        ]
        lacking += _lacking(connection, table_set.relation(table), columns, table_set.members)
    if snapshot:
        lacking += _lacking(connection, PANELAPP_ENTRIES, PANELAPP_COLUMNS, ())
    if lacking:
        raise TablesError(f'the tables lack a column that is read, or hold it with another type: {", ".join(lacking)}')


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _marks(values: Sequence[object]) -> str:
    return ', '.join('?' * len(values))


def _rows(
    connection: duckdb.DuckDBPyConnection, statement: str, parameters: Sequence[object]
) -> list[dict[str, object]]:
    cursor = connection.execute(statement, parameters)
    names = [described[0] for described in cursor.description or ()]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def _selected(table_set: _TableSet, table: str) -> str:
    """The columns of ``table`` that are read, and each member's, as a statement selects them."""
    names = dict.fromkeys(
        column.path[0]
        for column in COLUMNS
        if column.table == table and not column.of_member and column.path[0] not in table_set.omitted
    )
    if any(column.of_member for column in COLUMNS if column.table == table):
        names.update(dict.fromkeys(table_set.members))
    return ', '.join(_quoted(name) for name in names)


def _text(holder: Mapping[str, object], key: str) -> str | None:
    value = holder[key]
    if value is not None and not isinstance(value, str):
        raise TypeError(f'{key} holds {value!r}, which is no text')
    return value


def _integer(holder: Mapping[str, object], key: str) -> int | None:
    value = holder[key]
    if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
        raise TypeError(f'{key} holds {value!r}, which is no whole number')
    return value


def _count(holder: Mapping[str, object], key: str, where: str) -> int | None:
    """The whole number under ``key`` that the record holds as a count; ``None`` where ``holder`` states none.

    Raises:
        TablesError: The number is below zero. ``where`` names the row and what of it ``holder`` is.
    """
    value = _integer(holder, key)
    if value is not None and value < 0:
        raise TablesError(f'{where} states {value} as {key}, and the record takes no count below zero')
    return value


def _number(holder: Mapping[str, object], key: str) -> float | None:
    value = holder[key]
    if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
        raise TypeError(f'{key} holds {value!r}, which is no number')
    return value


def _flag(holder: Mapping[str, object], key: str) -> bool | None:
    value = holder[key]
    if value is not None and not isinstance(value, bool):
        raise TypeError(f'{key} holds {value!r}, which is neither true nor false')
    return value


def _struct(holder: Mapping[str, object], key: str) -> Mapping[str, object] | None:
    value = holder[key]
    if value is not None and not isinstance(value, dict):
        raise TypeError(f'{key} holds {value!r}, which is no struct')
    return cast('Mapping[str, object] | None', value)


def _stated(value: str | None) -> str:
    """A text as a field of the record holds it, where the empty text says that the source states none."""
    return '' if value is None else value


def _is_sequence(variant: Record.Variant) -> bool:
    return not variant.alt.startswith('<')


def _site(variant: Record.Variant) -> _Site:
    return variant.chrom, variant.pos, variant.ref, variant.alt, variant.end


def _allele(variant: Record.Variant) -> _Allele:
    return variant.chrom, variant.pos, variant.ref, variant.alt


@dataclasses.dataclass(frozen=True)
class _Shown:
    """The transcript that a variant's annotation and the policy's predictor are on.

    Attributes:
        transcript: Its accession.
        mane_select: It is the gene's MANE Select transcript, under the accession that ``variants`` names. The
            consequence and the names are then those that ``variants`` states, and otherwise those of ``row``.
        gene_symbol: The gene's symbol, as the entry of the gene in the variant's ``genes`` states it.
        consequences: Every consequence term that ``row`` states, in its order; none without a row.
        most_severe_alone: The one term that ``variants`` states for the gene's MANE Select transcript, where
            there is no ``row`` whose list it is the first term of; ``None`` everywhere else.
        hgvs_c: The variant on it, in c. or n. notation.
        hgvs_p: The variant on its protein.
        row: The variant's row of ``transcripts`` on it. ``None`` where the table holds none, which is possible
            only for the gene's MANE Select transcript.
    """

    transcript: str
    mane_select: bool
    gene_symbol: str | None
    consequences: tuple[str, ...]
    most_severe_alone: str | None
    hgvs_c: str | None
    hgvs_p: str | None
    row: Mapping[str, object] | None


def _unversioned(accession: str) -> str:
    """A transcript's accession without its version: ``NM_000000`` for ``NM_000000.0``."""
    return accession.split('.', 1)[0]


def _gene_entry(row: Mapping[str, object], gene: _Gene) -> Mapping[str, object] | None:
    """The entry of ``gene`` in the ``genes`` of ``row``, or ``None`` where it has none."""
    entries = cast('list[Mapping[str, object]] | None', row['genes'])
    for entry in entries or ():
        if _integer(entry, 'hgnc_id') == gene.number:
            return entry
    return None


def _canonical_ensembl(variant_id: str, gene: _Gene, read: _Read) -> list[Mapping[str, object]]:
    """The rows of a variant on the canonical Ensembl transcripts of ``gene``. A gene can have several, or none."""
    return [
        on_transcript
        for (of_variant, _), on_transcript in read.transcripts.items()
        if of_variant == variant_id
        and on_transcript['source'] == _ENSEMBL
        and on_transcript['is_canonical'] is True
        and on_transcript['hgnc_id'] == gene.number
    ]


def _consequences(on_transcript: Mapping[str, object]) -> tuple[str, ...]:
    """Every term of the ``consequences`` of a row of ``transcripts``, in the row's order; none where it has no list."""
    return tuple(cast('list[str] | None', on_transcript['consequences']) or ())


def _on_row(on_transcript: Mapping[str, object], entry: Mapping[str, object] | None) -> _Shown:
    """A transcript as the variant's row of ``transcripts`` on it states it."""
    return _Shown(
        transcript=cast('str', on_transcript['transcript_id']),
        mane_select=False,
        gene_symbol=None if entry is None else _text(entry, 'gene_symbol'),
        consequences=_consequences(on_transcript),
        most_severe_alone=None,
        hgvs_c=_text(on_transcript, 'hgvsc'),
        hgvs_p=_text(on_transcript, 'hgvsp'),
        row=on_transcript,
    )


def _on_named(
    variant_id: str, gene: _Gene, entry: Mapping[str, object] | None, named: str, read: _Read
) -> _Shown | str:
    """The transcript ``named`` as the variant's row of ``transcripts`` on it states it, or a sentence on why not.

    The row is taken only where it states ``gene``. A row that states no gene is not taken either, because the facts
    carry the symbol and the predictor of ``gene`` and no column then ties the transcript to that gene.
    """
    on_transcript = read.transcripts.get((variant_id, named))
    if on_transcript is None:
        no_row = (
            f"The family's `transcripts` table holds no row of this variant on {named}, the transcript that "
            'the record names.'
        )
        in_other_versions = sorted(
            transcript
            for of_variant, transcript in read.transcripts
            if of_variant == variant_id and _unversioned(transcript) == _unversioned(named)
        )
        if not in_other_versions:
            return no_row
        held = ', '.join(in_other_versions)
        return f'{no_row} It holds the variant under another version of that accession: {held}.'
    of_gene = _integer(on_transcript, 'hgnc_id')
    if of_gene is None:
        return (
            f"The family's `transcripts` table states no gene for {named}, so nothing in it says that {named} is a "
            f'transcript of {gene.hgnc_id}.'
        )
    if of_gene != gene.number:
        return (
            f"The family's `transcripts` table holds {named} as a transcript of HGNC:{of_gene}, and the "
            f'diagnosis names {gene.hgnc_id}.'
        )
    return _on_row(on_transcript, entry)


def _transcript(row: Mapping[str, object], gene: _Gene | None, named: str, read: _Read) -> _Shown | str:
    """The transcript that the facts of the variant of ``row`` are on, or a sentence on why they are on none.

    ``named`` is the accession that the variant names, and empty for a variant that names none. Such a variant is
    on the MANE Select transcript that the gene's entry in ``genes`` names, and a variant that names that accession
    is read as one that names none, so the two never differ. For a gene without one no transcript is chosen: the
    sentence lists the canonical Ensembl transcripts of the gene on which ``transcripts`` holds the variant. Nothing
    stands in for a transcript that has no row.
    """
    if gene is None:
        return 'The diagnosis names no gene, so there is no transcript to annotate on.'
    variant_id = cast('str', row['variant_id'])
    entry = _gene_entry(row, gene)
    mane_select = None if entry is None else _text(entry, 'mane_select_transcript_id')
    if named and named != mane_select:
        return _on_named(variant_id, gene, entry, named, read)
    if entry is None:
        return f"The family's tables annotate this variant on no transcript of {gene.hgnc_id}."
    if mane_select is not None:
        on_transcript = read.transcripts.get((variant_id, mane_select))
        return _Shown(
            transcript=mane_select,
            mane_select=True,
            gene_symbol=_text(entry, 'gene_symbol'),
            consequences=() if on_transcript is None else _consequences(on_transcript),
            most_severe_alone=_text(entry, 'mane_select_consequence') if on_transcript is None else None,
            hgvs_c=_text(entry, 'mane_select_hgvsc'),
            hgvs_p=_text(entry, 'mane_select_hgvsp'),
            row=on_transcript,
        )
    canonical = _canonical_ensembl(variant_id, gene, read)
    if not canonical:
        return (
            f"The family's tables state no MANE Select transcript of {gene.hgnc_id}, and their `transcripts` table "
            'holds this variant on no canonical Ensembl transcript of the gene.'
        )
    held = ', '.join(sorted(cast('str', on_transcript['transcript_id']) for on_transcript in canonical))
    return (
        f"The family's tables state no MANE Select transcript of {gene.hgnc_id}. The canonical Ensembl transcripts "
        f'of the gene on which their `transcripts` table holds this variant: {held}.'
    )


def _read_tables(
    claims: Sequence[tuple[Record.Variant, _Gene | None]], genes: Sequence[_Gene], tables: str | None
) -> _Read:
    """Read every row that the facts of ``claims`` and ``genes`` come from, with one statement to a table.

    The calls blocks are built here, so that a call the helper does not read is a fault found before any rpc.

    Raises:
        TablesError: As ``_table_set``, ``_require_columns``, ``_read_variants``, ``_require_scores`` and
            ``_calls`` raise it, or the snapshot's manifest states no time of its crawl, or an empty one.
    """
    table_set = _table_set(tables)
    snapshot = sql.panelapp_australia_manifest()
    crawled_at = ''
    if snapshot is not None:
        crawled_at = _stated_under(
            snapshot,
            ('crawled_at',),
            'the manifest of the PanelApp Australia snapshot',
            of='when PanelApp Australia was crawled',
        )
    sequence = [variant for variant, _ in claims if _is_sequence(variant)]
    structural = [variant for variant, _ in claims if variant.alt in _SV_TYPE]
    with contextlib.closing(sql.connect()) as connection:
        _require_columns(connection, table_set, snapshot=snapshot is not None)
        variants = _read_variants(connection, table_set, sequence)
        on_genes = [
            (row, gene, variant.transcript.accession)
            for variant, gene in claims
            if gene is not None and _is_sequence(variant)
            for row in [variants.get(_allele(variant))]
            if row is not None
        ]
        transcripts = _read_transcripts(connection, table_set, on_genes)
        located = _read_structural(connection, table_set, structural) if SV in table_set.tables else None
        panels = _read_panels(connection, genes) if snapshot is not None else None
    _require_scores(table_set, variants, transcripts)
    calls: dict[_Site, _Part[Record.VariantFacts]] = {}
    for variant, _ in claims:
        if variant.alt in _SV_TYPE:
            calls[_site(variant)] = _structural_calls(variant, table_set, located)
        elif _is_sequence(variant):
            row = variants.get(_allele(variant))
            if row is not None:
                calls[_site(variant)] = _calls(row, table_set, variant, source=VARIANTS, reads=True)
    return _Read(table_set, variants, transcripts, located, panels, crawled_at, calls)


def _require_scores(
    table_set: _TableSet,
    variants: Mapping[_Allele, Mapping[str, object]],
    transcripts: Mapping[tuple[str, str], Mapping[str, object]],
) -> None:
    """Check that each score read for the record's variants lies in the range of its predictor, where it has one.

    The rows are those that were read for the record's variants: each variant's row of ``variants`` and its rows
    of ``transcripts``. A predictor has a range where ``themis.svcv4.predictors`` holds its table.

    Raises:
        TablesError: A column holds a value that its predictor cannot have. The message names the table, the
            column and the variant.
    """
    scored = [
        (VARIANTS, column, of_column.scored_by, row, cast('str', row['variant_id']))
        for row in variants.values()
        for column, of_column in _SCORE_COLUMNS.items()
        if of_column.scored_by is not None
    ] + [
        (TRANSCRIPTS, scores.column, predictor, row, f'{row["variant_id"]} on {row["transcript_id"]}')
        for row in transcripts.values()
        for predictor, scores in _TRANSCRIPT_SCORES.items()
    ]
    for table, column, predictor, row, of in scored:
        score = _number(row, column)
        if score is None or not predictors.implements(predictor):
            continue
        try:
            predictors.predictor_points(predictor, score)
        except ValueError as error:
            raise TablesError(
                f'{table_set.relation(table)}.{column} holds a value that {predictor.value} cannot have, for {of}: '
                f'{error}'
            ) from error


def _read_variants(
    connection: duckdb.DuckDBPyConnection, table_set: _TableSet, variants: Sequence[Record.Variant]
) -> dict[_Allele, Mapping[str, object]]:
    """The row of each of ``variants`` that has one, by the variant as it is stated.

    A variant's row is the one that states its chromosome, position, reference and alternative as the record
    states them. No allele is spelled another way to find one, on either side.

    Raises:
        TablesError: Several rows state one variant.
    """
    if not variants:
        return {}
    stated = {_allele(variant) for variant in variants}
    chromosomes = sorted({chrom for chrom, _, _, _ in stated})
    positions = sorted({pos for _, pos, _, _ in stated})
    rows = _rows(
        connection,
        f'SELECT {_selected(table_set, VARIANTS)} FROM {table_set.relation(VARIANTS)} '  # noqa: S608 - names of the helper's own, and quoted
        f'WHERE chrom IN ({_marks(chromosomes)}) AND pos IN ({_marks(positions)})',
        [*chromosomes, *positions],
    )
    of_allele: dict[_Allele, list[Mapping[str, object]]] = {}
    for row in rows:
        allele = (cast('str', row['chrom']), cast('int', row['pos']), cast('str', row['ref']), cast('str', row['alt']))
        if allele in stated:
            of_allele.setdefault(allele, []).append(row)
    for (chrom, pos, ref, alt), held in of_allele.items():
        # The pipeline writes one row for an allele of a family, and fails a run that would write two.
        if len(held) > 1:
            raise TablesError(f'{table_set.relation(VARIANTS)} holds {len(held)} rows for {chrom}:{pos} {ref}>{alt}')
    return {allele: held[0] for allele, held in of_allele.items()}


def _read_transcripts(
    connection: duckdb.DuckDBPyConnection,
    table_set: _TableSet,
    on_genes: Sequence[tuple[Mapping[str, object], _Gene, str]],
) -> dict[tuple[str, str], Mapping[str, object]]:
    """The rows of ``transcripts`` that the transcript of each variant in ``on_genes`` is found by.

    Each variant is the row of ``variants`` it has, with the gene and the transcript that a diagnosis names it
    with, the transcript empty for none. Its rows are those on the transcript named, in every version the table
    holds it in, on the MANE Select transcript that its row names for the gene, and on each canonical Ensembl
    transcript.
    """
    if not on_genes:
        return {}
    chromosomes = sorted({cast('str', row['chrom']) for row, _, _ in on_genes})
    positions = sorted({cast('int', row['pos']) for row, _, _ in on_genes})
    ids = sorted({cast('str', row['variant_id']) for row, _, _ in on_genes})
    named = sorted({_unversioned(named) for _, _, named in on_genes if named})
    mane_select = sorted(
        {
            accession
            for row, gene, _ in on_genes
            for entry in [_gene_entry(row, gene)]
            if entry is not None
            for accession in [_text(entry, 'mane_select_transcript_id')]
            if accession is not None
        }
    )
    on_transcripts = [f"(source = '{_ENSEMBL}' AND is_canonical)"]
    if mane_select:
        on_transcripts.append(f'transcript_id IN ({_marks(mane_select)})')
    if named:
        on_transcripts.append(f"split_part(transcript_id, '.', 1) IN ({_marks(named)})")
    rows = _rows(
        connection,
        f'SELECT {_selected(table_set, TRANSCRIPTS)} FROM {table_set.relation(TRANSCRIPTS)} '  # noqa: S608 - names of the helper's own, and quoted
        f'WHERE chrom IN ({_marks(chromosomes)}) AND pos IN ({_marks(positions)}) '
        f'AND variant_id IN ({_marks(ids)}) AND ({" OR ".join(on_transcripts)})',
        [*chromosomes, *positions, *ids, *mane_select, *named],
    )
    return {(cast('str', row['variant_id']), cast('str', row['transcript_id'])): row for row in rows}


def _read_structural(
    connection: duckdb.DuckDBPyConnection, table_set: _TableSet, variants: Sequence[Record.Variant]
) -> list[dict[str, object]]:
    if not variants:
        return []
    chromosomes = sorted({variant.chrom for variant in variants})
    positions = sorted({variant.pos for variant in variants})
    ends = sorted({variant.end for variant in variants})
    return _rows(
        connection,
        f'SELECT {_selected(table_set, SV)} FROM {table_set.relation(SV)} '  # noqa: S608 - names of the helper's own, and quoted
        f'WHERE chrom IN ({_marks(chromosomes)}) AND pos IN ({_marks(positions)}) AND end_pos IN ({_marks(ends)})',
        [*chromosomes, *positions, *ends],
    )


def _read_panels(connection: duckdb.DuckDBPyConnection, genes: Sequence[_Gene]) -> dict[str, list[dict[str, object]]]:
    """What the snapshot's gene entries state of each gene, by HGNC id, each statement once.

    PanelApp holds some genes in two gene entries of one panel. Gene entries that are equal in every column read
    here are one row, and entries of one panel that differ in a column are a row each.
    """
    panels: dict[str, list[dict[str, object]]] = {gene.hgnc_id: [] for gene in genes}
    if not genes:
        return panels
    rows = _rows(
        connection,
        'SELECT DISTINCT gene_data.hgnc_id AS hgnc_id, panel_id, panel_name, confidence_level, mode_of_inheritance '  # noqa: S608 - names of the helper's own
        f"FROM {PANELAPP_ENTRIES} WHERE entity_type = 'gene' AND gene_data.hgnc_id IN ({_marks(genes)})",
        [gene.hgnc_id for gene in genes],
    )
    for row in rows:
        panels[cast('str', row['hgnc_id'])].append(row)
    return panels


@dataclasses.dataclass(frozen=True)
class _NoResponse:
    """An rpc that said nothing about the record: it failed for now, or was not asked.

    Attributes:
        why: What happened, as the rest of a sentence that starts with the rpc's name.
    """

    why: str


@dataclasses.dataclass(frozen=True)
class _Settled:
    """A status with which a service answers about what the record states.

    Attributes:
        status: The status.
        details: The service's text beside it; empty where it sent none.
    """

    status: grpc.StatusCode
    details: str


class _Lookups:
    """The rpcs of one ``fill``: each distinct request issued once, and all inside the call's seconds."""

    def __init__(self, seconds: float, cache_dir: str | os.PathLike[str] | None) -> None:
        self._seconds = seconds
        self._cache_dir = cache_dir
        self._deadline = time.monotonic() + seconds
        self._answers: dict[bytes, message.Message | _Settled | _NoResponse] = {}

    def ask[Request: message.Message, Response: message.Message](
        self,
        rpc: str,
        method: retry.UnaryMethod[Request, Response],
        request: Request,
        *,
        about_the_record: Collection[grpc.StatusCode],
    ) -> Response | _Settled | _NoResponse:
        """The response to ``request``, the status that answers it about the record, or why there is neither.

        A failure for now is printed on stderr with its status and its details. Nothing is printed for an answer
        about the record, which the caller states in the record.

        Args:
            rpc: The rpc's name.
            method: The stub's method.
            request: The request.
            about_the_record: Each status with which the service answers about what the record states.

        Raises:
            ServiceError: The rpc failed with a status that is neither transient, nor a deadline, nor among
                ``about_the_record``.
        """
        key = f'{rpc}\n'.encode() + request.SerializeToString(deterministic=True)
        if key not in self._answers:
            self._answers[key] = self._issue(rpc, method, request, about_the_record)
        return cast('Response | _Settled | _NoResponse', self._answers[key])

    def _issue[Request: message.Message, Response: message.Message](
        self,
        rpc: str,
        method: retry.UnaryMethod[Request, Response],
        request: Request,
        about_the_record: Collection[grpc.StatusCode],
    ) -> Response | _Settled | _NoResponse:
        left = self._deadline - time.monotonic()
        if left <= 0:
            return _NoResponse(
                f'was not asked, because the {self._seconds:g} seconds that the rpcs of one call have between them '
                'had passed'
            )
        try:
            return retry.call(method, request, timeout=min(RPC_TIMEOUT_S, left), cache_dir=self._cache_dir)
        except grpc.RpcError as error:
            status = error.code() if isinstance(error, grpc.Call) else None
            details = error.details() if isinstance(error, grpc.Call) else str(error)
            named = type(error).__name__ if status is None else status.name
            if status in retry.TRANSIENT_CODES or status is grpc.StatusCode.DEADLINE_EXCEEDED:
                print(f'[themis.agent.candidate_diagnoses] {rpc} failed: {named}: {details}', file=sys.stderr)
                return _NoResponse(f'gave no answer ({named})')
            if status is None or status not in about_the_record:
                raise ServiceError(f'{rpc} failed with {named}: {details}') from error
            return _Settled(status, details or '')


@dataclasses.dataclass(frozen=True)
class _Part[Facts: message.Message]:
    """One block of an entry of facts: what its sources gave, and what they did not.

    Attributes:
        block: The block.
        held: What the block's sources gave, in a message that holds nothing else; ``None`` where they gave
            nothing.
        gap: Why the block is absent, or what it lacks; ``None`` where it lacks nothing.
    """

    block: Record.Gap.Block
    held: Facts | None = None
    gap: str | None = None


def _require_fit[Facts: message.Message](part: _Part[Facts], of: str) -> None:
    """Check that what the sources of ``part`` gave for ``of``, a variant or a gene, breaks no rule of the record.

    The record gives a text and a list of a source no upper limit. What a value of a source can break is the rule
    of one field: the range of a number, the text that a field has to hold, or the length that a word of the
    gene-disease service's closed vocabulary keeps. A field that this module sets from its own constants keeps its
    rule whatever a source states. One rule holds two fields of a block to each other, that of a ClinVar block
    without a record, and ``_clinvar`` writes such a block with its source alone.

    Raises:
        TablesError: A table of the family or of the PanelApp Australia snapshot holds a value that the record has
            no form for.
        ServiceError: The answer of a service states one.
    """
    if part.held is None:
        return
    try:
        protovalidate.validate(part.held)
    except protovalidate.ValidationError as error:
        block = _word(Record.Gap.Block.Name(part.block))
        failure, source = _OTHER_SOURCES.get(part.block, _FAMILY_TABLES)
        raise failure(f'{source} a value in the {block} of {of} that the record has no form for: {error}') from error


def _assembled[Facts: (Record.VariantFacts, Record.GeneFacts)](
    kind: type[Facts], parts: Iterable[_Part[Facts]], of: str
) -> Facts:
    """The facts of ``kind`` about ``of``, a variant or a gene: each part's block, and a line for each gap.

    Raises:
        TablesError: As ``_require_fit`` raises it.
        ServiceError: As ``_require_fit`` raises it.
    """
    facts = kind()
    for part in parts:
        _require_fit(part, of)
        if part.held is not None:
            facts.MergeFrom(part.held)
        if part.gap is not None:
            facts.gaps.add(block=part.block, reason=part.gap)
    return facts


def _variant_facts(
    variant: Record.Variant, gene: _Gene | None, read: _Read, policy: predictor_policy.Policy
) -> Record.VariantFacts:
    """The facts about ``variant`` as a variant of a diagnosis that names ``gene``, from the tables alone.

    Raises:
        TablesError: As ``_require_fit`` raises it.
    """
    of = _place(variant)
    blocks = (
        Record.Gap.BLOCK_CALLS,
        Record.Gap.BLOCK_ANNOTATION,
        Record.Gap.BLOCK_POPULATION,
        Record.Gap.BLOCK_SCORES,
        Record.Gap.BLOCK_CLINVAR,
    )
    if not _is_sequence(variant):
        kind = 'a uniparental disomy' if variant.alt == _UPD else 'a structural variant'
        no_source = f'No source of this block covers {kind}.'
        calls = _Part[Record.VariantFacts](blocks[0], gap=no_source)
        if variant.alt != _UPD:
            calls = read.calls[_site(variant)]
        return _assembled(Record.VariantFacts, [calls, *(_Part(block, gap=no_source) for block in blocks[1:])], of)
    row = read.variants.get(_allele(variant))
    if row is None:
        return _assembled(Record.VariantFacts, [_Part(block, gap=_NO_ROW) for block in blocks], of)
    shown = _transcript(row, gene, variant.transcript.accession, read)
    return _assembled(
        Record.VariantFacts,
        [
            read.calls[_site(variant)],
            _annotation(row, shown, read),
            _population(row, read.table_set),
            _scores(row, gene, shown, read, policy),
            _clinvar(row, read.table_set),
        ],
        of,
    )


def _calls(
    row: Mapping[str, object], table_set: _TableSet, variant: Record.Variant, *, source: str, reads: bool
) -> _Part[Record.VariantFacts]:
    """The members' calls of ``row``, the row of ``variant`` in ``variants`` or in ``sv``.

    A call is the tables' ``gt``, ``carries`` and ``zygosity`` as they state them. Nothing is worked out from the
    genotype's text, the chromosome or a member's sex: the tables derive the three from the alleles alone, so a
    male's call on chrX is ``hom_alt`` whether its genotype has one allele or two. ``reads`` says that a call
    counts reads.

    Raises:
        TablesError: The row holds no call for a sequenced member, a call states a zygosity that the tables of
            the versions read here do not have, or a call states a count below zero.
    """
    calls: list[Record.MemberCall] = []
    for member in table_set.members:
        where = f'the call of {member} at {_place(variant)} in {table_set.relation(source)}'
        called = _struct(row, member)
        if called is None:
            raise TablesError(
                f'{table_set.relation(source)} holds no call of {member} at {_place(variant)}, where every row has '
                'one for every sequenced member'
            )
        call = Record.MemberCall(sample_id=member, genotype=_stated(_text(called, 'gt')))
        zygosity = _text(called, 'zygosity')
        if zygosity is not None:
            if zygosity not in _CALL_ZYGOSITIES:
                raise TablesError(
                    f'{table_set.relation(source)} states the zygosity {zygosity!r} for {member} at '
                    f'{_place(variant)}, and the zygosities read here are het, hom_alt and hom_ref'
                )
            call.zygosity = _CALL_ZYGOSITIES[zygosity]
        carries = _flag(called, 'carries')
        if carries is not None:
            call.carries = carries
        quality = _count(called, 'gq', where)
        if quality is not None:
            call.genotype_quality = quality
        if reads:
            depth, alt_reads = _count(called, 'dp', where), _count(called, 'ad_alt', where)
            if depth is not None:
                call.depth = depth
            if alt_reads is not None:
                call.alt_reads = alt_reads
        calls.append(call)
    calls_source = Record.Source(name=source, versions=[table_set.version])
    return _Part(Record.Gap.BLOCK_CALLS, Record.VariantFacts(calls=calls, calls_source=calls_source))


def _structural_calls(
    variant: Record.Variant, table_set: _TableSet, structural: Sequence[Mapping[str, object]] | None
) -> _Part[Record.VariantFacts]:
    """The calls of a structural ``variant`` from its one record among ``structural``, the rows read of ``sv``."""
    kind = _SV_TYPE[variant.alt]
    place = f'from {variant.chrom}:{variant.pos} to {variant.end}'
    if structural is None:
        return _Part(Record.Gap.BLOCK_CALLS, gap="The family's tables have no `sv` table.")
    matches = [
        row
        for row in structural
        if (row['chrom'], row['pos'], row['end_pos'], row['sv_type']) == (variant.chrom, variant.pos, variant.end, kind)
    ]
    if not matches:
        return _Part(Record.Gap.BLOCK_CALLS, gap=f"The family's `sv` table holds no {kind} record {place}.")
    if len(matches) > 1:
        return _Part(
            Record.Gap.BLOCK_CALLS,
            gap=(
                f"The family's `sv` table holds {len(matches)} {kind} records {place}, and nothing says which one "
                'is meant.'
            ),
        )
    return _calls(matches[0], table_set, variant, source=SV, reads=False)


def _annotation(row: Mapping[str, object], shown: _Shown | str, read: _Read) -> _Part[Record.VariantFacts]:
    """The variant on the transcript shown, or its genomic HGVS alone under the sentence on why it is on none.

    The consequences are the whole list of the variant's row of ``transcripts`` on the transcript. A term that
    ``variants`` states for the transcript without such a row is the first of a list that the tables do not hold,
    so it is said in a line and not written as the list.
    """
    source = Record.Source(name=VARIANTS, versions=read.table_set.versions(*_TRANSCRIPT_DATASETS))
    genomic = _text(row, 'hgvsg')
    if isinstance(shown, str):
        return _Part(
            Record.Gap.BLOCK_ANNOTATION,
            None
            if genomic is None
            else Record.VariantFacts(annotation=Record.Annotation(hgvs_g=genomic, source=source)),
            shown,
        )
    if shown.row is not None:
        source.name = f'{VARIANTS}, {TRANSCRIPTS}'
    annotation = Record.Annotation(
        transcript=shown.transcript,
        mane_select=shown.mane_select,
        hgvs_c=_stated(shown.hgvs_c),
        hgvs_p=_stated(shown.hgvs_p),
        hgvs_g=_stated(genomic),
        consequences=shown.consequences,
        gene_symbol=_stated(shown.gene_symbol),
        source=source,
    )
    gap = None
    if shown.most_severe_alone is not None:
        gap = (
            f"The family's `variants` table states {shown.most_severe_alone} as the most severe consequence on "
            f'{shown.transcript}, and their `transcripts` table holds no row of this variant on it, so the annotation '
            'holds no consequence.'
        )
    return _Part(Record.Gap.BLOCK_ANNOTATION, Record.VariantFacts(annotation=annotation), gap)


def _counted(
    counts: Record.AncestryCount | Record.CallsetCounts, of: Mapping[str, object], prefix: str, where: str
) -> None:
    """Set the allele number and the homozygotes of ``counts`` that ``of`` states under ``prefix``.

    Raises:
        TablesError: As ``_count`` raises it, with ``where`` for what ``of`` is.
    """
    allele_number = _count(of, f'{prefix}an', where)
    homozygotes = _count(of, f'{prefix}hom', where)
    if allele_number is not None:
        counts.allele_number = allele_number
    if homozygotes is not None:
        counts.homozygotes = homozygotes


def _males_have_one_copy(row: Mapping[str, object]) -> bool:
    """Whether the allele of ``row`` lies on chrX outside the pseudoautosomal regions.

    There, and nowhere else, the allele count of a callset's male group is a count of hemizygotes.
    """
    position = _integer(row, 'pos')
    if row['chrom'] != 'chrX' or position is None:
        return False
    return not any(first <= position <= last for first, last in _CHRX_PSEUDOAUTOSOMAL)


def _callset_counts(row: Mapping[str, object], callset: str) -> Record.CallsetCounts | None:
    """What ``variants`` states of the allele in one of gnomAD's callsets, or ``None`` where it does not hold it.

    A callset holds the allele where the tables state the callset's allele count, and an ancestry group is listed
    where they state the group's. Every count is the callset's own.

    Raises:
        TablesError: As ``_count`` raises it.
    """
    where = f'the row of {row["variant_id"]} in {VARIANTS}'
    allele_count = _count(row, f'gnomad_{callset}_ac', where)
    if allele_count is None:
        return None
    counts = Record.CallsetCounts(allele_count=allele_count)
    _counted(counts, row, f'gnomad_{callset}_', where)
    of_groups = _struct(row, f'gnomad_{callset}_groups')
    if of_groups is None:
        return counts
    male = _struct(of_groups, _MALE)
    hemizygotes = None if male is None else _count(male, 'ac', f'the group {_MALE} of {callset} in {where}')
    if hemizygotes is not None and _males_have_one_copy(row):
        counts.hemizygotes = hemizygotes
    for group in _CALLSET_GROUPS[callset]:
        of_group = _struct(of_groups, group)
        in_group = f'the group {group} of {callset} in {where}'
        allele_count = None if of_group is None else _count(of_group, 'ac', in_group)
        if of_group is None or allele_count is None:
            continue
        _counted(counts.by_ancestry.add(group=group, allele_count=allele_count), of_group, '', in_group)
    return counts


def _population(row: Mapping[str, object], table_set: _TableSet) -> _Part[Record.VariantFacts]:
    """The allele's counts in gnomAD's nuclear callsets as ``variants`` states them: the joint ones, and each callset's.

    The joint counts are there where the tables state a joint allele count, and a callset's where they state the
    callset's. An allele with none of the three is one that the tables hold no entry of gnomAD for. The tables give
    a callset's coverage only for an allele the callset holds, so that says nothing of whether gnomAD covered the
    position. Nothing is added up: the tables state no joint allele number, and no joint count of an ancestry group
    or of males.

    The source names the joint archive and ``_CALLSET_DATASETS`` whatever the block holds: counts that are not
    there are a statement about the releases that the tables were annotated from.

    Raises:
        TablesError: As ``_count`` raises it.
    """
    if row['chrom'] == _MITOCHONDRIAL:
        return _Part(
            Record.Gap.BLOCK_POPULATION,
            gap="This block holds gnomAD's counts of the nuclear genome, and this variant is on chrM.",
        )
    source = Record.Source(name=VARIANTS, versions=[table_set.joint_archive, *table_set.versions(*_CALLSET_DATASETS)])
    population = Record.Population(source=source)
    where = f'the row of {row["variant_id"]} in {VARIANTS}'
    joint = _count(row, 'gnomad_joint_ac', where)
    if joint is not None:
        population.joint.SetInParent()
        population.joint.allele_count = joint
        homozygotes = _count(row, 'gnomad_joint_hom', where)
        frequency = _number(row, 'gnomad_joint_af')
        if homozygotes is not None:
            population.joint.homozygotes = homozygotes
        if frequency is not None:
            population.joint.frequency = frequency
    exomes, genomes = _callset_counts(row, 'exomes'), _callset_counts(row, 'genomes')
    if exomes is not None:
        population.exomes.CopyFrom(exomes)
    if genomes is not None:
        population.genomes.CopyFrom(genomes)
    return _Part(Record.Gap.BLOCK_POPULATION, Record.VariantFacts(population=population))


def _points_text(points: decimal.Decimal) -> str:
    """Points as the record writes them: decimal text with a minus sign before a negative number and no plus sign."""
    return '0.0' if points == 0 else f'{points:f}'


def _scoring_row(
    row: Mapping[str, object], gene: _Gene, shown: _Shown, on_shown: Mapping[str, object], read: _Read
) -> Mapping[str, object] | str:
    """The row of ``transcripts`` whose scores are those of the transcript shown, or why none is.

    ``on_shown`` is the variant's row on the transcript shown.

    ``transcripts`` scores Ensembl rows alone. An Ensembl transcript is scored on its own row. The gene's MANE
    Select transcript under its RefSeq accession is scored on the gene's one canonical Ensembl row that states the
    protein change that the RefSeq row states: a gene can have several canonical Ensembl rows, or none, and no row
    is taken where none of them states that change, or more than one does. No row scores any other RefSeq
    transcript.

    Returns:
        The row, or the end of a sentence that starts with the statement that the tables hold no score on the
        transcript shown.
    """
    if on_shown['source'] == _ENSEMBL:
        return on_shown
    if not shown.mane_select:
        return ', a RefSeq transcript that is not MANE Select.'
    change = (_text(on_shown, 'protein_pos'), _text(on_shown, 'amino_acids'))
    if None in change:
        return ': its row of `transcripts` states no protein change.'
    same_change = [
        on_transcript
        for on_transcript in _canonical_ensembl(cast('str', row['variant_id']), gene, read)
        if (_text(on_transcript, 'protein_pos'), _text(on_transcript, 'amino_acids')) == change
    ]
    if len(same_change) != 1:
        return ': no one canonical Ensembl row of the gene states its protein change.'
    return same_change[0]


def _pick_from_tables(
    shown: _Shown, selection: predictor_policy.Selection, scoring: Mapping[str, object] | str, read: _Read
) -> Record.PredictorScore | str:
    """The policy's predictor as the tables score the variant on the transcript shown, or a sentence on why not.

    ``transcripts`` scores the predictors of ``_TRANSCRIPT_SCORES`` alone. The score is that of ``scoring``, what
    ``_scoring_row`` gives for the transcript, where it is of the predictor's main file. ``_require_scores`` has
    held it to the predictor's range.
    """
    predictor = selection.predictor.value
    none_on_transcript = f"The family's tables hold no {predictor} score on {shown.transcript}"
    if selection.predictor not in _TRANSCRIPT_SCORES:
        return f'{none_on_transcript}.'
    scores = _TRANSCRIPT_SCORES[selection.predictor]
    if isinstance(scoring, str):
        return f'{none_on_transcript}{scoring}'
    score = _number(scoring, scores.column)
    if score is None or scoring[scores.of_isoform] is True:
        return f"The family's tables hold no {predictor} score of the predictor's main file on {shown.transcript}."
    return Record.PredictorScore(
        predictor=scores.main_file,
        score=score,
        policy_pick=True,
        points=_points_text(predictors.predictor_points(selection.predictor, score)),
        source=Record.Source(name=TRANSCRIPTS, versions=read.table_set.versions(scores.dataset)),
    )


def _isoform_predictions(scoring: Mapping[str, object] | str, read: _Read) -> list[Record.PredictorScore]:
    """The scores of a predictor's file of isoforms that ``transcripts`` holds for the transcript shown.

    Each is a score of ``scoring``, what ``_scoring_row`` gives for the transcript. None is the policy's pick, and
    none has points.
    """
    if isinstance(scoring, str):
        return []
    return [
        Record.PredictorScore(
            predictor=scores.isoforms_file,
            score=score,
            source=Record.Source(name=TRANSCRIPTS, versions=read.table_set.versions(scores.dataset)),
        )
        for scores in _TRANSCRIPT_SCORES.values()
        for score in [_number(scoring, scores.column)]
        if score is not None and scoring[scores.of_isoform] is True
    ]


def _scores(
    row: Mapping[str, object],
    gene: _Gene | None,
    shown: _Shown | str,
    read: _Read,
    policy: predictor_policy.Policy,
) -> _Part[Record.VariantFacts]:
    """The tables' scores of the variant, and before them the policy's pick where the variant is a missense change.

    It is one where the consequences that the annotation shows hold ``missense_variant``, at whatever place in the
    list, so the pick and the consequences beside it are of one row of ``transcripts``. The pick is the tables'
    score on the transcript shown. A missense change without the pick has a line that says what the tables do not
    hold, beside the scores they hold. A score of a predictor's file of isoforms on the transcript shown stands
    after the pick's place, whatever the policy selects. A transcript without a row of ``transcripts`` has neither.
    Every score that ``variants`` holds is written, one of the pick's predictor and equal to the pick too.
    """
    picked: Record.PredictorScore | str | None = None
    scores: list[Record.PredictorScore] = []
    if gene is not None and isinstance(shown, _Shown) and shown.row is not None:
        scoring = _scoring_row(row, gene, shown, shown.row, read)
        if _MISSENSE in shown.consequences:
            picked = _pick_from_tables(shown, policy.for_hgnc_id(gene.hgnc_id), scoring, read)
        if isinstance(picked, Record.PredictorScore):
            scores.append(picked)
        scores += _isoform_predictions(scoring, read)
    for column, of_column in _SCORE_COLUMNS.items():
        score = _number(row, column)
        if score is None:
            continue
        scores.append(
            Record.PredictorScore(
                predictor=of_column.member,
                score=score,
                source=Record.Source(name=VARIANTS, versions=read.table_set.versions(of_column.dataset)),
            )
        )
    gap = picked if isinstance(picked, str) else None
    if gap is None and not scores:
        gap = "The family's tables hold no REVEL, AlphaMissense or SpliceAI score for this variant."
    return _Part(Record.Gap.BLOCK_SCORES, Record.VariantFacts(scores=scores) if scores else None, gap)


def _clinvar(row: Mapping[str, object], table_set: _TableSet) -> _Part[Record.VariantFacts]:
    """The tables' ClinVar record of the variant: its accession, classification, stars and conditions.

    Raises:
        TablesError: As ``_count`` raises it.
    """
    if _made_without_clinvar(table_set.omitted):
        return _Part(Record.Gap.BLOCK_CLINVAR, gap="The family's tables were made without ClinVar.")
    source = Record.Source(name=VARIANTS, versions=table_set.versions(_CLINVAR_DATASET))
    accession = _text(row, 'clinvar_accession')
    if accession is None:
        return _Part(
            Record.Gap.BLOCK_CLINVAR, Record.VariantFacts(clinvar=Record.ClinVar(no_record=True, source=source))
        )
    stars = _count(row, 'clinvar_stars', f'the row of {row["variant_id"]} in {VARIANTS}')
    if stars is None:
        return _Part(Record.Gap.BLOCK_CLINVAR, gap=f"The tables' ClinVar record {accession} states no review stars.")
    # A record without a condition has no list.
    conditions = cast('list[str] | None', row['clinvar_conditions'])
    return _Part(
        Record.Gap.BLOCK_CLINVAR,
        Record.VariantFacts(
            clinvar=Record.ClinVar(
                variation_id=accession,
                classification=_stated(_text(row, 'clinvar_classification')),
                review_stars=stars,
                conditions=conditions,
                source=source,
            )
        ),
    )


@dataclasses.dataclass(frozen=True)
class _NoSuchGene:
    """The ``NOT_FOUND`` of ``GeneDisease.DescribeGene``: the service holds no gene under the HGNC id.

    Its release of the HGNC complete set approves no symbol under the id, and no reference table that it reads
    carries the id. An id that HGNC approved after that release is answered so too.

    Attributes:
        details: The service's text beside the status, which states the release; empty where it sent none.
    """

    details: str


def _curations(gene: _Gene, lookups: _Lookups) -> gene_disease_pb2.DescribeGeneResponse | _NoSuchGene | _NoResponse:
    """The answer of ``GeneDisease.DescribeGene`` to a request that names ``gene`` and nothing else."""
    answer = lookups.ask(
        'GeneDisease.DescribeGene',
        services.gene_disease().DescribeGene,
        gene_disease_pb2.DescribeGeneRequest(hgnc_id=gene.hgnc_id),
        about_the_record=[grpc.StatusCode.NOT_FOUND],
    )
    return _NoSuchGene(answer.details) if isinstance(answer, _Settled) else answer


def _gene_facts(gene: _Gene, panels: _Part[Record.GeneFacts], lookups: _Lookups) -> Record.GeneFacts:
    """The facts about ``gene``, which are the same in whatever diagnosis names it.

    Raises:
        ServiceError: As ``_Lookups.ask``, ``_validity`` and ``_require_fit`` raise it.
    """
    answer = _curations(gene, lookups)
    if isinstance(answer, _NoSuchGene):
        gap = 'GeneDisease.DescribeGene answers NOT_FOUND'
        validity = _Part[Record.GeneFacts](
            Record.Gap.BLOCK_VALIDITY, gap=f'{gap}: {answer.details}' if answer.details else f'{gap}.'
        )
    elif isinstance(answer, _NoResponse):
        validity = _Part[Record.GeneFacts](Record.Gap.BLOCK_VALIDITY, gap=f'GeneDisease.DescribeGene {answer.why}.')
    else:
        validity = _Part(Record.Gap.BLOCK_VALIDITY, _validity(answer, gene))
    return _assembled(Record.GeneFacts, [validity, panels], gene.hgnc_id)


def _statements(entity: gene_disease_pb2.CuratedEntity) -> list[Record.Validity.Statement]:
    """Each assertion that the rpc's answer holds for one curation, as a statement, in the answer's order."""
    return [
        Record.Validity.Statement(
            submitter=assertion.submitter,
            classification=assertion.validity_classification,
            date=assertion.assertion_date,
        )
        for assertion in entity.assertions
    ]


def _validity(answer: gene_disease_pb2.DescribeGeneResponse, gene: _Gene) -> Record.GeneFacts:
    """The gene's symbol and the curations that ``GeneDisease.DescribeGene`` answered with, under their source.

    An answer without a curation is an answer too. The rpc reads each of ``_VALIDITY_SOURCES`` for every gene and
    states its release whether or not the source holds the gene, so the source names each with its release. A
    release of a source that curates no validity is left out. The curations stand in the order of their source,
    their disease's label, its term and their mode, which ranks none above another.

    Raises:
        ServiceError: The answer states its provenance in a way that breaks the rpc's contract.
    """
    of_answer = f"GeneDisease.DescribeGene's answer for {gene.hgnc_id}"
    try:
        releases = provenance.releases_of(answer.provenance)
    except ValueError as error:
        raise ServiceError(f"GeneDisease.DescribeGene's answer cannot be read: {error}") from error
    versions: list[str] = []
    for source in _VALIDITY_SOURCES:
        stated = [_source_entry(source, release.dataset_version) for release in releases if release.source == source]
        if not stated:
            raise ServiceError(f'{of_answer} states no release of {source}, which the rpc reads for every gene')
        versions += stated
    curations = [
        Record.Validity(
            source=entity.source,
            disease=entity.disease_label,
            ontology_id=entity.mondo_id,
            statements=_statements(entity),
            inheritance=entity.inheritance_term,
        )
        for entity in answer.entities
    ]
    curations.sort(key=lambda curation: (curation.source, curation.disease, curation.ontology_id, curation.inheritance))
    return Record.GeneFacts(
        gene_symbol=answer.gene_symbol,
        validity=curations,
        validity_source=Record.Source(name='GeneDisease.DescribeGene', versions=versions),
    )


def _panels(gene: _Gene, read: _Read) -> _Part[Record.GeneFacts]:
    """What the snapshot's gene entries state of the gene, under their source; none is what the snapshot holds too.

    The entries stand in the order of their panel's name, its id, their level from PanelApp's highest to its
    lowest, and their mode of inheritance, so several entries of one panel stand together.

    Raises:
        TablesError: An entry states a confidence level that is none of PanelApp's four, as a snapshot of a job
            that did not hold the levels to them can.
    """
    if read.panels is None:
        return _Part(Record.Gap.BLOCK_PANELS, gap='The Analysis has no snapshot of PanelApp Australia.')
    by_panel: list[tuple[int, Record.PanelEntry]] = []
    for entry in read.panels[gene.hgnc_id]:
        level = _text(entry, 'confidence_level')
        confidence = None if level is None else _CONFIDENCE_LEVELS.get(level)
        if confidence is None:
            raise TablesError(
                f'{PANELAPP_ENTRIES} states the confidence level {level!r} for {gene.hgnc_id} on the panel '
                f'{entry["panel_name"]!r}, and the levels read here are 0, 1, 2 and 3'
            )
        by_panel.append(
            (
                cast('int', entry['panel_id']),
                Record.PanelEntry(
                    panel=_stated(_text(entry, 'panel_name')),
                    confidence=confidence,
                    inheritance=_stated(_text(entry, 'mode_of_inheritance')),
                ),
            )
        )
    by_panel.sort(key=lambda held: (held[1].panel, held[0], held[1].confidence, held[1].inheritance))
    return _Part(
        Record.Gap.BLOCK_PANELS,
        Record.GeneFacts(
            panels=[listed for _, listed in by_panel],
            panels_source=Record.Source(
                name=PANELAPP_ENTRIES,
                versions=[_source_entry('PanelApp Australia', read.crawled_at, label='crawled')],
            ),
        ),
    )
