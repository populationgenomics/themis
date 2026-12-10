"""A family's annotation tables for a test: the columns the guest's candidate-diagnoses helper reads, and no other.

Each table is written with the names and the types that the annotation pipeline's column contract gives those
columns, so a helper that reads a column it does not name, or names one with another type, fails against these
files. The manifest holds the keys the helper reads. Every row and every manifest value is a test's own.
"""

from __future__ import annotations

import json
import pathlib
from collections.abc import Collection, Mapping, Sequence

import duckdb

from themis.family_data import guest_paths

# The tables' version that these columns were read from.
TABLES_VERSION = '0.5.1'

_GENOMES_GROUPS = ('afr', 'ami', 'amr', 'asj', 'eas', 'fin', 'mid', 'nfe', 'sas', 'remaining')
_EXOMES_GROUPS = ('afr', 'amr', 'asj', 'eas', 'fin', 'mid', 'nfe', 'sas', 'remaining')


def _groups(names: Sequence[str]) -> str:
    ancestry = ', '.join(f'{name} STRUCT(ac INTEGER, an INTEGER, hom INTEGER)' for name in names)
    return f'STRUCT({ancestry}, male STRUCT(ac INTEGER))'


# Each table's columns with the engine's name for their types, and the type of the column each member has.
_COLUMNS: Mapping[str, Mapping[str, str]] = {
    'variants': {
        'chrom': 'VARCHAR',
        'pos': 'INTEGER',
        'ref': 'VARCHAR',
        'alt': 'VARCHAR',
        'variant_id': 'VARCHAR',
        'hgvsg': 'VARCHAR',
        'genes': (
            'STRUCT(hgnc_id INTEGER, gene_symbol VARCHAR, mane_select_transcript_id VARCHAR, '
            'mane_select_consequence VARCHAR, mane_select_hgvsc VARCHAR, mane_select_hgvsp VARCHAR)[]'
        ),
        'gnomad_joint_ac': 'INTEGER',
        'gnomad_joint_hom': 'INTEGER',
        'gnomad_joint_af': 'FLOAT',
        'gnomad_genomes_ac': 'INTEGER',
        'gnomad_genomes_an': 'INTEGER',
        'gnomad_genomes_hom': 'INTEGER',
        'gnomad_genomes_groups': _groups(_GENOMES_GROUPS),
        'gnomad_exomes_ac': 'INTEGER',
        'gnomad_exomes_an': 'INTEGER',
        'gnomad_exomes_hom': 'INTEGER',
        'gnomad_exomes_groups': _groups(_EXOMES_GROUPS),
        'revel': 'DOUBLE',
        'alphamissense_max': 'DOUBLE',
        'spliceai_max': 'DOUBLE',
        'genomic_constraint_z': 'FLOAT',
        'clinvar_accession': 'VARCHAR',
        'clinvar_classification': 'VARCHAR',
        'clinvar_stars': 'TINYINT',
        'clinvar_conditions': 'VARCHAR[]',
    },
    'transcripts': {
        'chrom': 'VARCHAR',
        'pos': 'INTEGER',
        'variant_id': 'VARCHAR',
        'transcript_id': 'VARCHAR',
        'consequences': 'VARCHAR[]',
        'hgvsc': 'VARCHAR',
        'hgvsp': 'VARCHAR',
        'source': 'VARCHAR',
        'hgnc_id': 'INTEGER',
        'is_canonical': 'BOOLEAN',
        'protein_pos': 'VARCHAR',
        'amino_acids': 'VARCHAR',
        'alphamissense_pathogenicity': 'DOUBLE',
        'alphamissense_is_isoform': 'BOOLEAN',
        'mcr_oe': 'FLOAT',
        'mcr_high_coverage': 'BOOLEAN',
        'mpc': 'FLOAT',
    },
    'sv': {
        'chrom': 'VARCHAR',
        'pos': 'INTEGER',
        'end_pos': 'INTEGER',
        'sv_type': 'VARCHAR',
    },
}
# A file of each source that the helper's constraint values are joined from, under names of the fixture's own.
JOINED_FILES = (
    ('mcr', 'regional-missense.tsv'),
    ('mpc', 'mpc.tsv.bgz'),
    ('genomic_constraint', 'genomic-constraint.txt.gz'),
)
_MEMBER_COLUMN: Mapping[str, str] = {
    'variants': 'STRUCT(gt VARCHAR, carries BOOLEAN, zygosity VARCHAR, gq INTEGER, dp INTEGER, ad_alt INTEGER)',
    'sv': 'STRUCT(gt VARCHAR, carries BOOLEAN, zygosity VARCHAR, gq INTEGER)',
}


def parquet(
    table: str,
    rows: Sequence[Mapping[str, object]],
    scratch: pathlib.Path,
    *,
    members: Sequence[str] = (),
    without: Collection[str] = (),
    added: Mapping[str, str] | None = None,
    retyped: Mapping[str, str] | None = None,
) -> bytes:
    """The bytes of a Parquet file of ``table`` that holds ``rows``.

    Args:
        table: ``variants``, ``transcripts`` or ``sv``.
        rows: Each row's values by column. A column, or a field of a struct, that a row leaves out is null.
        scratch: An existing directory to write in.
        members: The sample name of each member that has a column, in a table that has one per member.
        without: The columns that the file lacks.
        added: Columns that the helper does not read, each with the engine's name for its type.
        retyped: Columns of the table that the file holds with another type than the column contract gives them,
            each with the engine's name for that type.

    Raises:
        KeyError: A row names a column that the file does not hold, or ``retyped`` names a column that the table
            does not have.
    """
    types = {name: kind for name, kind in _COLUMNS[table].items() if name not in without}
    types.update({} if added is None else added)
    for name, kind in ({} if retyped is None else retyped).items():
        if name not in types:
            raise KeyError(f'{table} has no column {name} to hold with another type')
        types[name] = kind
    if table in _MEMBER_COLUMN:
        types.update(dict.fromkeys(members, _MEMBER_COLUMN[table]))
    for row in rows:
        if row.keys() - types.keys():
            raise KeyError(f'a row of {table} names {sorted(row.keys() - types.keys())}, which the file does not hold')
    source = scratch / f'{table}.json'
    source.write_text(json.dumps(list(rows)), 'utf-8')
    file = scratch / f'{table}.parquet'
    typed = ', '.join(f"'{name}': '{kind}'" for name, kind in types.items())
    with duckdb.connect() as writer:
        writer.execute(
            f"COPY (SELECT * FROM read_json(?, format='array', columns={{{typed}}})) TO ? (FORMAT parquet)",  # noqa: S608 - the types above, and names of a test's own
            [str(source), str(file)],
        )
    return file.read_bytes()


def manifest(
    *,
    members: Sequence[str],
    tables: Sequence[str],
    source_versions: Sequence[tuple[str, str, str]] = (),
    gnomad_joint_archive: str = 'joint-archive.zip',
    joined_files: Sequence[tuple[str, str]] = JOINED_FILES,
    omitted_columns: Sequence[str] = (),
    schema_version: str = TABLES_VERSION,
    not_sequenced: Sequence[str] = (),
) -> bytes:
    """A manifest with the keys that a reader of these tables uses.

    Args:
        members: The sample name of each sequenced member, in the order of their columns.
        tables: The tables of the set; each one's file is named ``<table>.parquet``.
        source_versions: The versions the annotation's run config pinned, each a source, an annotation type and
            a version.
        gnomad_joint_archive: The file name of the archive of gnomAD's joint values.
        joined_files: The files that the run joined columns from, each a source and a file name.
        omitted_columns: The columns of ``variants`` that the run left out.
        schema_version: The tables' version.
        not_sequenced: The sample name of each member of the pedigree that has no column.
    """
    return json.dumps(
        {
            'schema_version': schema_version,
            'members': [{'sample_id': sample, 'sequenced': sample in members} for sample in (*members, *not_sequenced)],
            'tables': [{'table': table, 'path': f'{table}.parquet'} for table in tables],
            'annotation': {
                'source_versions': [
                    {'source': source, 'annotation_type': annotation_type, 'version': version}
                    for source, annotation_type, version in source_versions
                ]
            },
            'gnomad_joint': {'archive': gnomad_joint_archive},
            'joined_files': [{'source': source, 'file': file} for source, file in joined_files],
            'omitted_columns': list(omitted_columns),
        }
    ).encode()


def guest_files(*, family_id: str, file_set_id: str, files: Mapping[str, bytes]) -> dict[str, bytes]:
    """The files of one set, by the guest paths the layout gives them.

    Args:
        family_id: The family whose set it is.
        file_set_id: The set's id.
        files: The bytes of each file, by its name in the set's directory, the manifest among them.
    """
    paths = guest_paths.annotation_tables_paths(family_id=family_id, file_set_id=file_set_id, file_names=files)
    return {paths[name]: data for name, data in files.items()}
