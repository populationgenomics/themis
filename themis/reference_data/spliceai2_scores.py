"""The table of Illumina's precomputed SpliceAI2 scores: its files, tables, columns and documents.

This module is the contract between the programs that meet in the table, and each takes its names from here. A
script in CPG's shared references repository makes the table from Illumina's files and writes it beside them. The
copy tool checks such a table against this contract and copies it into a resources bucket
(`tools/resources/spliceai2_table.py`). The evidence service reads the copy's files. The sandbox worker serves
those files to a session, and the guest's SQL helper gives each table a view of the table's name.

A table is these files in one folder:

    snv/<chrom>.parquet    the table `snvs`: one file for each of chr1 to chr22, chrX and chrY
    indel/<chrom>.parquet  the table `indels`: one file for each of chr1 to chr22 and chrX
    genes.parquet          the table `genes`
    manifest.json          each file's rows, size and MD5, and what the table was made from (`Manifest`)

In a resources bucket a copy of a table lies under a prefix of its own,
`reference-spliceai2-scores/illumina/<release>_<assembly>/<build id>/`, where the build id is a digest of the
manifest's bytes (`build_id`), so one table gets the same prefix in every bucket. The copy has the table's files
unchanged and one more, `provenance.json`, which says where it was copied from (`Provenance`). The copy tool
writes the provenance first and the manifest last, so a prefix without a manifest is not a table.

Themis reads one copy, the one `PINNED_BUILD_ID` names, in every environment: the evidence service answers from
it, and the sandbox worker serves its files to every session. In the guest the table's files lie in one directory,
`GUEST_DIRECTORY`, under their names in a table's folder, whichever build is pinned (`guest_file_names`,
`guest_path`). A session is served no `provenance.json`.

What a row means, which every reader relies on:

- `genes` holds the intervals that Illumina scored: every position `pos` from `gene_start` to `gene_end`, both
  included, on `strand`. `symbol` and `hgnc_id` are HGNC's for the Ensembl gene `gene_id`, and both are null for
  a gene that HGNC's set does not have.
- `snvs` holds a substitution on a strand only where the highest of its delta scores is `SCORE_CUTOFF` or more.
  Inside an interval of `genes` on that strand, a substitution without a row has every site below the cutoff.
- `indels` holds every insertion and deletion of Illumina's set, on each strand it was scored on. An insertion or
  deletion without a row is not in the set.
- A row of either table has, for each of the four effects, the three sites that Illumina's file keeps: rank 0 is
  the strongest, and an effect's delta scores do not increase with the rank. A site's four columns hold values
  where its delta score is `SCORE_CUTOFF` or more, and all four are null where it is below the cutoff, so a null
  rank is followed only by null ranks. A delta score and a usage score are probabilities, from 0 to 1. An effect
  can have further sites that no row holds, none stronger than its rank 2.
- A score table holds a variant on a strand once: no two rows of a file have the same `pos`, `ref`, `alt` and
  `strand`.

A score table's file holds the rows of one chromosome in the order of `pos`, in row groups of at most
`MAX_ROW_GROUP_ROWS` rows, so a reader finds a position's row group from the groups' statistics. Its columns are
`SCORE_COLUMNS`, which have Illumina's names and order: `<effect>_<field>_<rank>`, where `ref_score` and
`alt_score` are the site's predicted usage with the reference and with the alternate allele, and `dist` is the
site's distance from the variant in bases.

No column of a file carries a bloom filter. A reader that filters on a column with one fetches a block of every
row group of the file, although `pos` selects one row group. DuckDB writes them unless it is told
`WRITE_BLOOM_FILTER false`.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from collections.abc import Collection, Mapping

# The directory of every copy in a resources bucket.
DATASET = 'reference-spliceai2-scores'
PUBLISHER = 'illumina'
RELEASE = '2.0'
ASSEMBLY = 'GRCh38'
# The annotation whose protein-coding genes Illumina scored.
GENE_SET = 'GENCODE v48'
# Illumina's own cut for its filtered set: a delta score below it is not stored.
SCORE_CUTOFF = 0.05
# The most rows a row group of a score table's file may hold.
MAX_ROW_GROUP_ROWS = 25_000
# What the prefix of every copy of this release starts with, without a slash at its end.
BUILDS_PREFIX = f'{DATASET}/{PUBLISHER}/{RELEASE}_{ASSEMBLY}'
PROVENANCE_FILE_NAME = 'provenance.json'
MANIFEST_FILE_NAME = 'manifest.json'
# The build of the table that Themis reads: the 16 hexadecimal digits that end the copy's prefix in the resources
# bucket, which `tools/resources/spliceai2_table.py` prints. One table has one build id, so one value pins dev's
# copy and prod's. `None` pins no build, and `pinned_build_id` raises for it.
PINNED_BUILD_ID: str | None = '7d514f5fd0b45aa4'
# The name of the table's directory in the guest, and the directory itself, which is the sandbox worker's
# directory for the reference data of this name (`reference_data.GUEST_ROOT` in the worker).
GUEST_DIRECTORY_NAME = 'spliceai2-scores'
GUEST_DIRECTORY = f'/reference/{GUEST_DIRECTORY_NAME}'

CHROM = 'chrom'
POS = 'pos'
REF = 'ref'
ALT = 'alt'
STRAND = 'strand'
# The columns that say which variant a row of a score table is for, on which strand.
VARIANT_COLUMNS = (CHROM, POS, REF, ALT, STRAND)
# The values of `strand`, in a score table and in `genes`.
STRANDS = ('+', '-')
# The four effects a row states.
EFFECTS = ('donor_gain', 'donor_loss', 'acceptor_gain', 'acceptor_loss')
# The ranks of the sites a row keeps of each effect, the strongest first.
RANKS = (0, 1, 2)
DELTA_SCORE = 'delta_score'
REF_SCORE = 'ref_score'
ALT_SCORE = 'alt_score'
DIST = 'dist'
# A site's four fields, in the order Illumina's file has them.
SITE_FIELDS = (DELTA_SCORE, REF_SCORE, ALT_SCORE, DIST)

_FIELD_TYPES = {DELTA_SCORE: 'DOUBLE', DIST: 'INTEGER', REF_SCORE: 'DOUBLE', ALT_SCORE: 'DOUBLE'}
_BUILD_ID_HEX = 16
_BUILD_ID = re.compile(f'[0-9a-f]{{{_BUILD_ID_HEX}}}')
_MD5 = re.compile('[0-9a-f]{32}')
# The checksums that an object's identity may state, each with the form of its hexadecimal digest.
_DIGESTS = {'md5': _MD5, 'crc32c': re.compile('[0-9a-f]{8}')}
_AUTOSOMES = tuple(f'chr{number}' for number in range(1, 23))


def site_column(effect: str, field: str, rank: int) -> str:
    """The column of one field of one site: `donor_gain_delta_score_0`.

    Args:
        effect: One of `EFFECTS`.
        field: One of `SITE_FIELDS`.
        rank: One of `RANKS`.

    Raises:
        ValueError: `effect`, `field` or `rank` is not one of those.
    """
    if effect not in EFFECTS or field not in SITE_FIELDS or rank not in RANKS:
        raise ValueError(f'no column for the field {field!r} of the site of rank {rank!r} of the effect {effect!r}')
    return f'{effect}_{field}_{rank}'


# The type of each column of a score table, as DuckDB names the types: VARCHAR is a Parquet string, INTEGER a
# signed 32-bit integer and DOUBLE a 64-bit float. The columns are in the order a file has them.
SCORE_COLUMN_TYPES: Mapping[str, str] = {
    CHROM: 'VARCHAR',
    POS: 'INTEGER',
    REF: 'VARCHAR',
    ALT: 'VARCHAR',
    STRAND: 'VARCHAR',
    **{
        site_column(effect, field, rank): _FIELD_TYPES[field]
        for effect in EFFECTS
        for field in SITE_FIELDS
        for rank in RANKS
    },
}
SCORE_COLUMNS = tuple(SCORE_COLUMN_TYPES)

GENE_ID = 'gene_id'
GENE_START = 'gene_start'
GENE_END = 'gene_end'
SYMBOL = 'symbol'
HGNC_ID = 'hgnc_id'
# The table of the scored intervals, its file, and the type of each of its columns, in the file's order.
GENES = 'genes'
GENES_FILE_NAME = f'{GENES}.parquet'
GENE_COLUMN_TYPES: Mapping[str, str] = {
    GENE_ID: 'VARCHAR',
    CHROM: 'VARCHAR',
    GENE_START: 'INTEGER',
    GENE_END: 'INTEGER',
    STRAND: 'VARCHAR',
    SYMBOL: 'VARCHAR',
    HGNC_ID: 'VARCHAR',
}
GENE_COLUMNS = tuple(GENE_COLUMN_TYPES)
# Illumina's table of the scored intervals, by its name in the release's folder.
GENES_SOURCE_NAME = 'protein_coding_genes.tsv'


@dataclasses.dataclass(frozen=True)
class ScoreTable:
    """One of the two score tables: its name, and the files it has, one for each chromosome.

    Attributes:
        name: The table's name, which a view of it takes and the manifest lists its files under.
        directory: The directory of its files in a table's folder, Illumina's name for the kind of variant.
        chromosomes: The chromosomes that the release has a file of this kind for, in the genome's order.
    """

    name: str
    directory: str
    chromosomes: tuple[str, ...]

    def file_name(self, chromosome: str) -> str:
        """The name of the table's file for `chromosome` in a table's folder: `snv/chr1.parquet`.

        Raises:
            ValueError: The release has no file of this kind for `chromosome`.
        """
        self._require(chromosome)
        return f'{self.directory}/{chromosome}.parquet'

    def source_name(self, chromosome: str) -> str:
        """The name of Illumina's file for `chromosome` in the release's folder: `snv/chr1.tsv.gz`.

        Raises:
            ValueError: The release has no file of this kind for `chromosome`.
        """
        self._require(chromosome)
        return f'{self.directory}/{chromosome}.tsv.gz'

    def file_names(self) -> tuple[str, ...]:
        """The names of the table's files, in the order of `chromosomes`."""
        return tuple(self.file_name(chromosome) for chromosome in self.chromosomes)

    def _require(self, chromosome: str) -> None:
        if chromosome not in self.chromosomes:
            raise ValueError(f'the table {self.name} of release {RELEASE} has no file for {chromosome!r}')


SNVS = ScoreTable('snvs', 'snv', (*_AUTOSOMES, 'chrX', 'chrY'))
# Illumina publishes no insertions or deletions for chrY.
INDELS = ScoreTable('indels', 'indel', (*_AUTOSOMES, 'chrX'))
SCORE_TABLES = (SNVS, INDELS)


def table_file_names() -> tuple[str, ...]:
    """The names of a table's Parquet files: each score table's, then the genes'."""
    return (*(name for table in SCORE_TABLES for name in table.file_names()), GENES_FILE_NAME)


def source_names() -> tuple[str, ...]:
    """The names of Illumina's files that a table is made from, in the release's folder."""
    return (
        *(table.source_name(chromosome) for table in SCORE_TABLES for chromosome in table.chromosomes),
        GENES_SOURCE_NAME,
    )


def file_names() -> tuple[str, ...]:
    """The names of every file of a copy in a resources bucket, in the order the copy tool writes them."""
    return (PROVENANCE_FILE_NAME, *table_file_names(), MANIFEST_FILE_NAME)


def build_id(manifest: bytes) -> str:
    """The build id of the table whose `manifest.json` has the bytes `manifest`."""
    return hashlib.sha256(manifest).hexdigest()[:_BUILD_ID_HEX]


def prefix(table_build_id: str) -> str:
    """The prefix of the objects of the copy with the build id `table_build_id`, without a slash at its end.

    Raises:
        ValueError: `table_build_id` is not a build id as `build_id` forms one.
    """
    if _BUILD_ID.fullmatch(table_build_id) is None:
        raise ValueError(f'{table_build_id!r} is not a build id, {_BUILD_ID_HEX} hexadecimal digits')
    return f'{BUILDS_PREFIX}/{table_build_id}'


def object_name(table_build_id: str, file_name: str) -> str:
    """The object name of the file `file_name`, one of `file_names()`, of the copy with that build id.

    Raises:
        ValueError: `table_build_id` is not a build id, or a copy has no file `file_name`.
    """
    if file_name not in file_names():
        raise ValueError(f'a table has no file {file_name!r}')
    return f'{prefix(table_build_id)}/{file_name}'


def pinned_build_id() -> str:
    """The build id of the copy that Themis reads, in every environment's resources bucket.

    Raises:
        RuntimeError: No build is pinned.
        ValueError: What is pinned is not a build id as `build_id` forms one.
    """
    if PINNED_BUILD_ID is None:
        raise RuntimeError(
            'no build of the SpliceAI2 score table is pinned: set PINNED_BUILD_ID in '
            'themis/reference_data/spliceai2_scores.py to the build id of the copy in the resources bucket, the '
            f'{_BUILD_ID_HEX} hexadecimal digits that end its prefix {BUILDS_PREFIX}/<build id>, which '
            'tools/resources/spliceai2_table.py prints'
        )
    prefix(PINNED_BUILD_ID)
    return PINNED_BUILD_ID


def guest_file_names() -> tuple[str, ...]:
    """The names of the files of a table that a session reads: its Parquet files, then the manifest."""
    return (*table_file_names(), MANIFEST_FILE_NAME)


def guest_path(file_name: str) -> str:
    """The guest path of the file `file_name`, one of `guest_file_names()`, of the table a session reads.

    Raises:
        ValueError: A session reads no file `file_name` of a table.
    """
    if file_name not in guest_file_names():
        raise ValueError(f'a session reads no file {file_name!r} of a table')
    return f'{GUEST_DIRECTORY}/{file_name}'


@dataclasses.dataclass(frozen=True)
class SourceObject:
    """One object that was read, as it was then.

    Attributes:
        url: Where the object was read from.
        generation: The object's generation in Cloud Storage, or None for a file that is not an object.
        digest: The object's checksum, in hexadecimal.
        digest_algorithm: Which checksum `digest` is, `md5` or `crc32c`.
        size: The object's size in bytes.
    """

    url: str
    generation: int | None
    digest: str
    digest_algorithm: str
    size: int


@dataclasses.dataclass(frozen=True)
class TableFile:
    """One Parquet file of a table, as the manifest states it.

    Attributes:
        rows: The rows the file holds.
        size: The file's size in bytes.
        md5: The file's MD5, in hexadecimal. Cloud Storage reports the same for an object that was uploaded
            whole, and none for one uploaded in parts.
    """

    rows: int
    size: int
    md5: str


@dataclasses.dataclass(frozen=True)
class Manifest:
    """What a table holds and what it was made from, as its `manifest.json` states it.

    Attributes:
        release: Illumina's release of the scores.
        assembly: The assembly the scores are on.
        score_cutoff: The delta score below which the tables hold nothing.
        gene_set: The annotation whose protein-coding genes Illumina scored.
        recipe: The number of the recipe of the script that made the table, which changes when the script
            writes other content from the same inputs.
        sources: Each of Illumina's files that the table was made from, by its name in the release's folder.
        hgnc_release: The release of the HGNC set that `symbol` and `hgnc_id` are from.
        hgnc: That HGNC set's file.
        snvs: The file of the table `snvs` for each chromosome that has one.
        indels: The file of the table `indels` for each chromosome that has one.
        genes: The file of the table `genes`.
        genes_without_hgnc: The rows of `genes` whose `symbol` and `hgnc_id` are null.
    """

    release: str
    assembly: str
    score_cutoff: float
    gene_set: str
    recipe: int
    sources: Mapping[str, SourceObject]
    hgnc_release: str
    hgnc: SourceObject
    snvs: Mapping[str, TableFile]
    indels: Mapping[str, TableFile]
    genes: TableFile
    genes_without_hgnc: int


@dataclasses.dataclass(frozen=True)
class Provenance:
    """Where a copy in a resources bucket was copied from, as its `provenance.json` states it.

    Attributes:
        source: The folder of the table that was copied.
        manifest: That table's manifest, as it was when the copy began.
    """

    source: str
    manifest: SourceObject


def encode_manifest(manifest: Manifest) -> bytes:
    """The bytes of a `manifest.json` that states `manifest`.

    Raises:
        ValueError: `manifest` holds what `parse_manifest` refuses.
    """
    encoded = _encode(dataclasses.asdict(manifest))
    parse_manifest(encoded)
    return encoded


def parse_manifest(data: bytes) -> Manifest:
    """What a `manifest.json` with the bytes `data` states.

    Raises:
        ValueError: `data` is not such a document: it is not JSON in UTF-8, states a field twice, lacks a field
            or has another, a field holds a value of another type or form, a score table's files are not one
            for each of its chromosomes, the sources are not exactly Illumina's files, or more genes lack an
            HGNC gene than the genes' file has rows.
    """
    what = MANIFEST_FILE_NAME
    document = _fields(_json(data, what), what, _names(Manifest))
    sources = _fields(document['sources'], f'{what}: sources', source_names())
    manifest = Manifest(
        release=_text(document['release'], f'{what}: release'),
        assembly=_text(document['assembly'], f'{what}: assembly'),
        score_cutoff=_number(document['score_cutoff'], f'{what}: score_cutoff'),
        gene_set=_text(document['gene_set'], f'{what}: gene_set'),
        recipe=_count(document['recipe'], f'{what}: recipe'),
        sources={name: _source_object(sources[name], f'{what}: sources: {name}') for name in source_names()},
        hgnc_release=_text(document['hgnc_release'], f'{what}: hgnc_release'),
        hgnc=_source_object(document['hgnc'], f'{what}: hgnc'),
        snvs=_score_table_files(document[SNVS.name], SNVS, what),
        indels=_score_table_files(document[INDELS.name], INDELS, what),
        genes=_table_file(document[GENES], f'{what}: {GENES}'),
        genes_without_hgnc=_count(document['genes_without_hgnc'], f'{what}: genes_without_hgnc'),
    )
    if manifest.genes_without_hgnc > manifest.genes.rows:
        raise ValueError(
            f'{what}: genes_without_hgnc is {manifest.genes_without_hgnc}, more than the {manifest.genes.rows} rows '
            f'of {GENES}'
        )
    return manifest


def encode_provenance(provenance: Provenance) -> bytes:
    """The bytes of a `provenance.json` that states `provenance`.

    Raises:
        ValueError: `provenance` holds what `parse_provenance` refuses.
    """
    encoded = _encode(dataclasses.asdict(provenance))
    parse_provenance(encoded)
    return encoded


def parse_provenance(data: bytes) -> Provenance:
    """What a `provenance.json` with the bytes `data` states.

    Raises:
        ValueError: `data` is not such a document: it is not JSON in UTF-8, states a field twice, lacks a field
            or has another, or a field holds a value of another type or form.
    """
    what = PROVENANCE_FILE_NAME
    document = _fields(_json(data, what), what, _names(Provenance))
    return Provenance(
        source=_text(document['source'], f'{what}: source'),
        manifest=_source_object(document['manifest'], f'{what}: manifest'),
    )


def _encode(document: dict[str, object]) -> bytes:
    try:
        return json.dumps(document, indent=1, sort_keys=True, allow_nan=False).encode()
    except ValueError as error:
        raise ValueError(f'a document cannot state a number that is not finite: {error}') from error


def _names(structure: type) -> frozenset[str]:
    return frozenset(field.name for field in dataclasses.fields(structure))


def _once(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """The object with the fields `pairs`, each of which it may state once."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError(f'a field is stated twice among {sorted(name for name, _ in pairs)}')
    return fields


def _not_finite(constant: str) -> object:
    raise ValueError(f'{constant} is not a number a document may state')


def _json(data: bytes, what: str) -> object:
    try:
        return json.loads(data.decode('utf-8'), object_pairs_hook=_once, parse_constant=_not_finite)
    except ValueError as error:
        raise ValueError(f'{what} is not JSON in UTF-8 that states each field once: {error}') from error


def _fields(value: object, what: str, names: Collection[str]) -> dict[str, object]:
    """`value` as an object with exactly the fields `names`."""
    if not isinstance(value, dict):
        raise ValueError(f'{what} is {value!r}, not an object')
    fields = {str(name): item for name, item in value.items()}
    if fields.keys() != set(names):
        missing = sorted(set(names) - fields.keys())
        unknown = sorted(fields.keys() - set(names))
        raise ValueError(f'{what} lacks the fields {missing} and has the unknown fields {unknown}')
    return fields


def _text(value: object, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{what} is {value!r}, not a text')
    return value


def _count(value: object, what: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f'{what} is {value!r}, not a count')
    return value


def _number(value: object, what: str) -> float:
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise ValueError(f'{what} is {value!r}, not a number')
    return float(value)


def _source_object(value: object, what: str) -> SourceObject:
    fields = _fields(value, what, _names(SourceObject))
    generation = fields['generation']
    algorithm = _text(fields['digest_algorithm'], f'{what}: digest_algorithm')
    digest = _text(fields['digest'], f'{what}: digest')
    if algorithm not in _DIGESTS or _DIGESTS[algorithm].fullmatch(digest) is None:
        raise ValueError(f'{what}: {digest!r} is not a digest of {algorithm!r}, which is one of {sorted(_DIGESTS)}')
    return SourceObject(
        url=_text(fields['url'], f'{what}: url'),
        generation=None if generation is None else _count(generation, f'{what}: generation'),
        digest=digest,
        digest_algorithm=algorithm,
        size=_count(fields['size'], f'{what}: size'),
    )


def _table_file(value: object, what: str) -> TableFile:
    fields = _fields(value, what, _names(TableFile))
    md5 = _text(fields['md5'], f'{what}: md5')
    if _MD5.fullmatch(md5) is None:
        raise ValueError(f'{what}: md5 is {md5!r}, not 32 hexadecimal digits')
    return TableFile(
        rows=_count(fields['rows'], f'{what}: rows'), size=_count(fields['size'], f'{what}: size'), md5=md5
    )


def _score_table_files(value: object, table: ScoreTable, what: str) -> dict[str, TableFile]:
    """The files of `table` by chromosome, which have to be one for each chromosome the release has."""
    files = _fields(value, f'{what}: {table.name}', table.chromosomes)
    return {
        chromosome: _table_file(files[chromosome], f'{what}: {table.name}: {chromosome}')
        for chromosome in table.chromosomes
    }
