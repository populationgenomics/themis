"""A reader built on htslib reads a region of a CRAM through the file channel, given two addresses.

The reader is the library the guest has, in a process of its own as a command of the agent's is, and it reaches the
files as a guest does: by name at one address on loopback, the worker's channel behind it, and a stand-in for
storage at the end (`served_files`). No guest is launched, so this runs wherever the library's
wheel does. What a real guest adds, its own network namespace and the distribution's command-line readers, is
`test_guest_reads.py`'s to show.

The CRAM spans several containers, so a region lies behind an offset its index gives, and its reads are stored as
differences from the reference, so their bases come back only with the served FASTA.
"""

from __future__ import annotations

import array
import dataclasses
import json
import pathlib
import random
import subprocess
import sys
from collections.abc import Iterator

import pysam
import pytest

from themis.family_data import guest_paths
from themis.rpc import sample_metadata_pb2
from themis.services.sandbox_worker import reference_genome
from themis.services.sandbox_worker.tests import served_files

_CONTIG = 'chr1'
_CONTIG_LENGTH = 200_000
_READ_LENGTH = 100
# Each read's 0-based start; a read is the reference's own bases from there.
_READ_STARTS = range(0, _CONTIG_LENGTH - _READ_LENGTH, 10)
# The region a reader counts the reads of, 0-based and half-open, past the CRAM's first container.
_START, _END = 150_000, 152_000
_GENOME = reference_genome.BROAD_HG38
_WAIT_S = 60
# Counts the reads of the region, and reads the first of them back whole. Its arguments are the CRAM's address, the
# FASTA's, the contig and the region.
_READER = """\
import json, sys, pysam
cram, fasta, contig, start, end = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
with pysam.AlignmentFile(cram, reference_filename=fasta) as reads:
    counted = reads.count(contig, start, end)
    first = next(reads.fetch(contig, start, end))
print(json.dumps({'counted': counted, 'first': [first.query_name, first.reference_start, first.query_sequence]}))
"""


@dataclasses.dataclass(frozen=True)
class _Sample:
    """One sample's aligned reads and the reference genome, being served, and what a read of the region has to find.

    Attributes:
        served: The files, each under its name in the guest.
        cram: The name of the aligned reads.
        index: The name of their index.
        fasta: The name of the reference genome's FASTA.
        fasta_index: The name of its index.
        bases: The contig's bases.
    """

    served: served_files.Served
    cram: str
    index: str
    fasta: str
    fasta_index: str
    bases: str


def _write_reference(fasta: pathlib.Path) -> str:
    """Write a one-contig FASTA with its index beside it, and return the contig's bases."""
    bases = ''.join(random.Random(0).choices('ACGT', k=_CONTIG_LENGTH))  # noqa: S311 — test data, not a secret
    lines = [bases[offset : offset + 60] for offset in range(0, _CONTIG_LENGTH, 60)]
    fasta.write_text(f'>{_CONTIG}\n' + '\n'.join(lines) + '\n', 'ascii')
    pysam.faidx(str(fasta))
    return bases


def _write_cram(cram: pathlib.Path, fasta: pathlib.Path, bases: str) -> None:
    """Write a CRAM of reads cut from `bases`, with its index beside it.

    Each read has qualities of its own, which do not compress, so the file takes more than one container.
    """
    header = pysam.AlignmentHeader.from_dict(
        {'HD': {'VN': '1.6', 'SO': 'coordinate'}, 'SQ': [{'SN': _CONTIG, 'LN': _CONTIG_LENGTH}]}
    )
    qualities = random.Random(1)  # noqa: S311 — test data, not a secret
    with pysam.AlignmentFile(str(cram), 'wc', header=header, reference_filename=str(fasta)) as out:
        for start in _READ_STARTS:
            segment = pysam.AlignedSegment(header)
            segment.query_name = f'read-{start}'
            segment.query_sequence = bases[start : start + _READ_LENGTH]
            segment.flag = 0
            segment.reference_id = 0
            segment.reference_start = start
            segment.mapping_quality = 60
            segment.cigartuples = [(pysam.CMATCH, _READ_LENGTH)]
            segment.query_qualities = array.array('B', qualities.choices(range(2, 41), k=_READ_LENGTH))
            out.write(segment)
    pysam.index(str(cram))


@pytest.fixture(scope='module')
def sample(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Sample]:
    """One sample's CRAM and the reference genome, served under the names the guest layout and the genome give them."""
    made = tmp_path_factory.mktemp('made')
    fasta, cram = made / 'genome.fa', made / 'reads.cram'
    bases = _write_reference(fasta)
    _write_cram(cram, fasta, bases)
    reads_at = guest_paths.per_sample_paths(
        sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS, family_id='f-7', sample_id='s-712'
    )
    files = {
        reads_at.file: cram.read_bytes(),
        reads_at.index: pathlib.Path(f'{cram}.crai').read_bytes(),
        _GENOME.guest_fasta: fasta.read_bytes(),
        _GENOME.guest_index: pathlib.Path(f'{fasta}.fai').read_bytes(),
    }
    with served_files.serving(files) as served:
        yield _Sample(served, reads_at.file, reads_at.index, _GENOME.guest_fasta, _GENOME.guest_index, bases)


def _read_the_region(sample: _Sample, working_directory: pathlib.Path) -> dict[str, object]:
    """What the reader tells of the region, run in a process of its own in `working_directory`."""
    base = sample.served.base
    argv = [
        sys.executable,
        '-I',
        '-c',
        _READER,
        base + sample.cram,
        base + sample.fasta,
        _CONTIG,
        str(_START),
        str(_END),
    ]
    ran = subprocess.run(  # noqa: S603
        argv, cwd=working_directory, capture_output=True, text=True, timeout=_WAIT_S, check=False
    )
    assert ran.returncode == 0, ran.stderr
    return json.loads(ran.stdout)


def test_the_library_counts_the_reads_of_a_region_and_reads_one_back_given_the_two_addresses(
    sample: _Sample, tmp_path: pathlib.Path
) -> None:
    told = _read_the_region(sample, tmp_path)

    in_the_region = [start for start in _READ_STARTS if start < _END and start + _READ_LENGTH > _START]
    assert told['counted'] == len(in_the_region)
    assert len(in_the_region) > 1
    # The bases of a CRAM's reads are stored as differences from the reference, so reading them back whole took
    # the served FASTA, found through its served index.
    first = in_the_region[0]
    assert told['first'] == [f'read-{first}', first, sample.bases[first : first + _READ_LENGTH]]


def test_a_read_of_a_region_asks_for_the_indexes_by_name_and_for_the_files_from_an_offset(
    sample: _Sample, tmp_path: pathlib.Path
) -> None:
    """The reader was given two addresses and found both indexes beside them, under the names the layout gives them.

    It reads neither file whole: after the head of each, it asks from the offset the file's index gave it for the
    region.
    """
    before = {
        name: sample.served.requests_for(name) for name in (sample.cram, sample.index, sample.fasta, sample.fasta_index)
    }

    _read_the_region(sample, tmp_path)

    asked = {name: sample.served.offsets_asked_of(name)[count:] for name, count in before.items()}
    assert asked[sample.index] == [0]
    assert asked[sample.fasta_index] == [0]
    assert any(offset > 0 for offset in asked[sample.cram])
    assert any(offset > 0 for offset in asked[sample.fasta])
