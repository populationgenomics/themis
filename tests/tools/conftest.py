"""Fixtures for the reference tools' tests: a small manifest, and objects mirrored into an emulated bucket."""

from __future__ import annotations

import gzip
import hashlib
import json
import pathlib
from collections.abc import Callable

import pytest
from google.cloud import storage

from tools.resources import manifest, mirror

_BAM = 'https://example.org/h.bam'
REFERENCE_MANIFEST = f"""
dataset = "reference"

[[assembly]]
id = "ncbi-grch38"
source = "ncbi"
version = "GCF_1.40_GRCh38"
release = "GCF_1.40-RS_2025_08"
seqid = "refseq-accession"
licence = "public-domain"
consumer = "tests"
genome = {{ url = "https://example.org/genome.fa.gz", suffix = "fa.gz" }}
annotation = {{ url = "https://example.org/genomic.gff.gz", suffix = "gff3.gz" }}
transcripts = {{ url = "https://example.org/rna.fa.gz", suffix = "fa.gz" }}
proteins = {{ url = "https://example.org/protein.fa.gz", suffix = "fa.gz" }}
records = {{ url = "https://example.org/rna.gbff.gz", suffix = "gbff.gz" }}
alignments = {{ url = "{_BAM}.a", suffix = "bam", index = {{ url = "{_BAM}.a.bai", extension = "bai" }} }}

[assembly.historical]
version = "GCF_1.40-RS_2024_08_historical"
annotation = {{ url = "https://example.org/h.gff.gz", suffix = "gff3.gz" }}
records = {{ url = "https://example.org/h.gbff.gz", suffix = "gbff.gz" }}
alignments = {{ url = "{_BAM}", suffix = "bam", index = {{ url = "{_BAM}.bai", extension = "bai" }} }}

[[assembly]]
id = "ncbi-grch37"
source = "ncbi"
version = "GCF_1.25_GRCh37"
release = "GCF_1.25-RS_2024_09"
seqid = "refseq-accession"
licence = "public-domain"
consumer = "tests"
genome = {{ url = "https://example.org/37/genome.fa.gz", suffix = "fa.gz" }}
annotation = {{ url = "https://example.org/37/genomic.gff.gz", suffix = "gff3.gz" }}
transcripts = {{ url = "https://example.org/37/rna.fa.gz", suffix = "fa.gz" }}
proteins = {{ url = "https://example.org/37/protein.fa.gz", suffix = "fa.gz" }}
records = {{ url = "https://example.org/37/rna.gbff.gz", suffix = "gbff.gz" }}
alignments = {{ url = "{_BAM}.37", suffix = "bam", index = {{ url = "{_BAM}.37.bai", extension = "bai" }} }}

[[assembly]]
id = "ensembl-grch38"
source = "ensembl"
version = "116_GRCh38"
release = "116"
seqid = "ensembl-name"
licence = "apache-2.0"
consumer = "tests"
genome = {{ url = "https://example.org/e.fa.gz", suffix = "fa.gz" }}
whole-annotation = {{ url = "https://example.org/e.gff3.gz", suffix = "gff3.gz" }}
whole-annotation-gtf = {{ url = "https://example.org/e.gtf.gz", suffix = "gtf.gz" }}
transcripts = {{ url = "https://example.org/e.cdna.fa.gz", suffix = "fa.gz" }}
ncrna = {{ url = "https://example.org/e.ncrna.fa.gz", suffix = "fa.gz" }}
proteins = {{ url = "https://example.org/e.pep.fa.gz", suffix = "fa.gz" }}

[[table]]
id = "mane-summary"
source = "mane"
version = "1.5_GRCh38"
role = "summary"
suffix = "tsv.gz"
url = "https://example.org/mane.tsv.gz"
licence = "public-domain"
consumer = "tests"

[[table]]
id = "hgnc-complete-set"
source = "hgnc"
version = "2026-07-07"
role = "complete-set"
suffix = "tsv"
url = "https://example.org/hgnc.tsv"
licence = "cc0-1.0"
consumer = "tests"

[[table]]
id = "hpo-ontology"
source = "hpo"
version = "2026-01-02"
role = "ontology"
suffix = "obo"
url = "https://example.org/xp.obo"
licence = "hpo"
consumer = "tests"
"""

# What the header of the invented ontology states for the release the fixture manifest pins, as the build
# expects it of the `hpo-ontology` table.
ONTOLOGY_DATA_VERSION = 'hp/releases/2026-01-02'

# An invented ontology in OBO. One term of each kind a term table tells apart:
#   10  current, with the alternative ids 11 to 14
#   11  an alternative id with no stanza of its own
#   12  obsolete, replaced by 10, and an alternative id of 10
#   13  obsolete with no `replaced_by`, and an alternative id of 10
#   14  obsolete with two `replaced_by`, and an alternative id of 10
#   20  obsolete with no `replaced_by` and no term it is an alternative id of; 21 is its alternative id
#   30  obsolete with two `replaced_by`, and no alternative id of any term
#   31  obsolete with one replacement stated twice
#   40  a name holding every escape that stands for a printable character
#   50  obsolete, replaced by 12, which is obsolete itself
ONTOLOGY_OBO = r"""format-version: 1.2
! An invented ontology; no term of it is real.
data-version: hp/releases/2026-01-02
ontology: xp.obo
property_value: owl:versionInfo "2026-01-02" xsd:string

[Term]
id: XP:0000001
name: All

[Term]
id: XP:0000010
name: Wobbly gait
! name: A name in a comment line
alt_id: XP:0000011
alt_id: XP:0000012
alt_id: XP:0000013
alt_id: XP:0000014
def: "An invented term: unsteady walking." [XP:curator]
synonym: "Unsteady walk" EXACT []
is_a: XP:0000001 ! All

[Term]
id: XP:0000012
name: obsolete Wobbly walk
is_obsolete: true
replaced_by: XP:0000010

[Term]
id: XP:0000013
name: obsolete Unsteady stride
is_obsolete: true
consider: XP:0000010

[Term]
id: XP:0000014
name: obsolete Twofold gait
is_obsolete: true
replaced_by: XP:0000010
replaced_by: XP:0000001

[Term]
id: XP:0000020
name: obsolete Vague finding
alt_id: XP:0000021
is_obsolete: true
consider: XP:0000010

[Term]
id: XP:0000030
name: obsolete Twofold finding
is_obsolete: true
replaced_by: XP:0000010
replaced_by: XP:0000001

[Term]
id: XP:0000031
name: obsolete Repeated finding
is_obsolete: true
replaced_by: XP:0000010
replaced_by: XP:0000010 ! Wobbly gait

[Term]
id: XP:0000040
name: Blue\: left\Wsided \"spot\" \(type\, B\!\) \[x\] \{y\} a\\b
is_obsolete: false
is_a: XP:0000001 ! All

[Term]
id: XP:0000050
name: obsolete Old finding
is_obsolete: true
replaced_by: XP:0000012

[Typedef]
id: part_of
name: part of

[Instance]
id: XP:instance
name: An instance
"""

# Mirrors one entry's bytes into the bucket, with the sidecar the mirror would write.
PutMirrored = Callable[[manifest.Entry, bytes], None]


def gbff(*versions: str) -> bytes:
    """A gzipped GenBank file holding one empty record per version, as far as a VERSION scan reads it."""
    return gzip.compress(''.join(f'LOCUS       X\nVERSION     {v}\n//\n' for v in versions).encode())


@pytest.fixture
def pinned(tmp_path: pathlib.Path) -> manifest.Manifest:
    path = tmp_path / 'reference.toml'
    path.write_text(REFERENCE_MANIFEST, 'utf-8')
    return manifest.load(path)


@pytest.fixture
def put_mirrored(gcs_bucket: storage.Bucket, pinned: manifest.Manifest) -> PutMirrored:
    def put(entry: manifest.Entry, data: bytes) -> None:
        name = f'{pinned.dataset}/{entry.object}'
        gcs_bucket.blob(name).upload_from_string(data)
        sidecar = {'url': entry.url, 'digest': hashlib.md5(data).hexdigest(), 'digest_algorithm': 'md5'}  # noqa: S324
        gcs_bucket.blob(name + mirror.PROVENANCE_SUFFIX).upload_from_string(json.dumps(sidecar))

    return put
