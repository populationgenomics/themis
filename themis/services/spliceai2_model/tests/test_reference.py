"""Bases read by range from a small FASTA file, through an index htslib wrote for it.

The file's lines are seven bases wide and its chromosomes are not a whole number of lines, so a run of
bases crosses line ends and the last line is short::

    one    ACGTACG TACGTAC GTACGTA CG      23 bases
    two    ttgaNNc ag                       9 bases
"""

from __future__ import annotations

import pathlib
from collections.abc import Callable
from typing import override

import pysam
import pytest
from google.auth import credentials
from google.cloud import storage

from themis.services.spliceai2_model import backend, reference
from themis.services.spliceai2_model.tests import harness

_ONE = 'ACGTACGTACGTACGTACGTACG'
_TWO = 'ttgaNNcag'
_CONTIGS = {'one': _ONE, 'two': _TWO}


class _Recording(reference.RangedFile):
    """A file that keeps the ranges read from it."""

    def __init__(self, file: reference.RangedFile) -> None:
        self._file = file
        self.ranges: list[tuple[int, int]] = []

    @property
    @override
    def uri(self) -> str:
        return self._file.uri

    @override
    def read_all(self) -> bytes:
        raise AssertionError('the FASTA file is never read whole')

    @override
    def read_range(self, first: int, last: int) -> bytes:
        self.ranges.append((first, last))
        return self._file.read_range(first, last)


def _genome(fasta: pathlib.Path) -> reference.ReferenceGenome:
    index = reference.LocalFile(pathlib.Path(f'{fasta}.fai'))
    return reference.ReferenceGenome.opened(reference.LocalFile(fasta), index, _CONTIGS)


@pytest.mark.parametrize(
    ('chromosome', 'start', 'length', 'bases'),
    [
        pytest.param('one', 0, 1, 'A', id='first-base'),
        pytest.param('one', 22, 1, 'G', id='last-base'),
        pytest.param('one', 2, 3, 'GTA', id='inside-a-line'),
        pytest.param('one', 0, 7, 'ACGTACG', id='one-whole-line'),
        pytest.param('one', 6, 2, 'GT', id='across-a-line-end'),
        pytest.param('one', 5, 11, 'CGTACGTACGT', id='across-two-line-ends'),
        pytest.param('one', 0, 23, _ONE, id='whole-chromosome'),
        pytest.param('one', 20, 3, 'ACG', id='into-the-short-last-line'),
        pytest.param('two', 0, 9, 'ttgaNNcag', id='second-chromosome-in-the-file-s-own-case'),
        pytest.param('two', 5, 3, 'Nca', id='second-chromosome-across-a-line-end'),
    ],
)
def test_a_run_of_bases_is_read_as_the_file_holds_it(
    tmp_path: pathlib.Path, chromosome: str, start: int, length: int, bases: str
) -> None:
    fasta = harness.write_fasta(tmp_path, _CONTIGS, line_bases=7)
    assert _genome(fasta).bases(chromosome, start, length) == bases


def test_a_file_with_carriage_returns_at_its_line_ends_is_read_without_them(tmp_path: pathlib.Path) -> None:
    fasta = tmp_path / 'genome.fa'
    fasta.write_bytes(b'>one\r\nACGTACG\r\nTACGTAC\r\nGT\r\n')
    pysam.faidx(str(fasta))
    genome = reference.ReferenceGenome.opened(
        reference.LocalFile(fasta), reference.LocalFile(pathlib.Path(f'{fasta}.fai')), ['one']
    )
    assert genome.bases('one', 5, 10) == 'CGTACGTACG'


def test_a_run_of_bases_is_one_read_of_the_bytes_that_hold_it(tmp_path: pathlib.Path) -> None:
    fasta = harness.write_fasta(tmp_path, _CONTIGS, line_bases=7)
    recorded = _Recording(reference.LocalFile(fasta))
    index = reference.LocalFile(pathlib.Path(f'{fasta}.fai'))
    genome = reference.ReferenceGenome.opened(recorded, index, _CONTIGS)
    assert recorded.ranges == []
    genome.bases('one', 5, 11)
    # `>one` and its line end are five bytes; base 5 is byte 10, and base 15 lies two line ends later, at byte 22.
    assert recorded.ranges == [(10, 22)]


@pytest.mark.parametrize(
    ('chromosome', 'start', 'length'),
    [
        pytest.param('one', -1, 3, id='before-the-first-base'),
        pytest.param('one', 21, 3, id='past-the-last-base'),
        pytest.param('one', 23, 1, id='after-the-last-base'),
        pytest.param('two', 0, 10, id='longer-than-the-chromosome'),
    ],
)
def test_a_run_that_leaves_the_chromosome_is_refused_without_a_read(
    tmp_path: pathlib.Path, chromosome: str, start: int, length: int
) -> None:
    fasta = harness.write_fasta(tmp_path, _CONTIGS, line_bases=7)
    recorded = _Recording(reference.LocalFile(fasta))
    genome = reference.ReferenceGenome.opened(recorded, reference.LocalFile(pathlib.Path(f'{fasta}.fai')), _CONTIGS)
    with pytest.raises(backend.WindowOffChromosomeError, match=f'an end of {chromosome}'):
        genome.bases(chromosome, start, length)
    assert recorded.ranges == []


def test_a_file_shorter_than_its_index_places_it_is_unreadable(tmp_path: pathlib.Path) -> None:
    fasta = harness.write_fasta(tmp_path, _CONTIGS, line_bases=7)
    genome = _genome(fasta)
    fasta.write_bytes(fasta.read_bytes()[:20])
    with pytest.raises(backend.ReferenceUnreadableError, match='holds 14 bases where its index places 23 of one'):
        genome.bases('one', 0, 23)


def test_an_index_with_a_line_width_that_is_not_the_file_s_is_unreadable(tmp_path: pathlib.Path) -> None:
    fasta = harness.write_fasta(tmp_path, _CONTIGS, line_bases=7)
    index = pathlib.Path(f'{fasta}.fai')
    # The file's lines are seven bases in eight bytes; this index says five in six.
    index.write_text('one\t23\t5\t5\t6\n', 'ascii')
    genome = reference.ReferenceGenome.opened(reference.LocalFile(fasta), reference.LocalFile(index), ['one'])
    with pytest.raises(backend.ReferenceUnreadableError, match='holds 13 bases where its index places 12 of one'):
        genome.bases('one', 0, 12)


def test_a_genome_whose_index_lacks_a_chromosome_a_call_may_name_does_not_open(tmp_path: pathlib.Path) -> None:
    fasta = harness.write_fasta(tmp_path, _CONTIGS, line_bases=7)
    index = reference.LocalFile(pathlib.Path(f'{fasta}.fai'))
    with pytest.raises(ValueError, match='places no three'):
        reference.ReferenceGenome.opened(reference.LocalFile(fasta), index, ['one', 'two', 'three'])


def test_a_genome_whose_index_is_absent_does_not_open(tmp_path: pathlib.Path) -> None:
    fasta = harness.write_fasta(tmp_path, _CONTIGS, line_bases=7)
    index = pathlib.Path(f'{fasta}.fai')
    index.unlink()
    with pytest.raises(backend.ReferenceUnreadableError, match='FileNotFoundError'):
        reference.ReferenceGenome.opened(reference.LocalFile(fasta), reference.LocalFile(index), _CONTIGS)


@pytest.mark.parametrize(
    ('index', 'fault'),
    [
        pytest.param('one\t23\t5\t7\n', 'has 4 columns, not 5', id='a-column-short'),
        pytest.param('one\t23\tfive\t7\t8\n', 'no whole number', id='a-word-for-a-number'),
        pytest.param('one\t23\t5\t0\t1\n', 'places no lines of bases', id='no-base-in-a-line'),
        pytest.param('one\t23\t5\t7\t7\n', 'places no lines of bases', id='no-line-end-in-a-line'),
        pytest.param('one\t23\t5\t7\t8\none\t9\t38\t7\t8\n', "names 'one' a second time", id='a-name-twice'),
    ],
)
def test_an_index_that_is_no_fai_index_is_refused(index: str, fault: str) -> None:
    with pytest.raises(ValueError, match=fault):
        reference.parse_index(index)


def _local(tmp_path: pathlib.Path, data: bytes) -> reference.RangedFile:
    path = tmp_path / 'file'
    path.write_bytes(data)
    return reference.LocalFile(path)


@pytest.fixture
def gcs_object(gcs_bucket: storage.Bucket) -> Callable[[bytes], reference.RangedFile]:
    """Puts bytes into a bucket of the storage emulator and names the object."""

    def put(data: bytes) -> reference.RangedFile:
        gcs_bucket.blob('reference/file').upload_from_string(data)
        return reference.GcsObject(gcs_bucket.client, f'gs://{gcs_bucket.name}/reference/file')

    return put


@pytest.fixture(params=['local', 'gcs'])
def ranged_file(request: pytest.FixtureRequest, tmp_path: pathlib.Path) -> Callable[[bytes], reference.RangedFile]:
    """Each kind of file the reference is read from, as what holds given bytes. The object needs a Docker daemon."""
    if request.param == 'local':
        return lambda data: _local(tmp_path, data)
    return request.getfixturevalue('gcs_object')


def test_a_range_is_read_with_both_its_ends(ranged_file: Callable[[bytes], reference.RangedFile]) -> None:
    assert ranged_file(b'0123456789').read_range(3, 6) == b'3456'


def test_a_range_of_one_byte_is_that_byte(ranged_file: Callable[[bytes], reference.RangedFile]) -> None:
    assert ranged_file(b'0123456789').read_range(0, 0) == b'0'


def test_a_range_past_the_file_s_end_is_the_bytes_the_file_has(
    ranged_file: Callable[[bytes], reference.RangedFile],
) -> None:
    assert ranged_file(b'0123456789').read_range(7, 20) == b'789'


def test_the_whole_file_is_every_byte(ranged_file: Callable[[bytes], reference.RangedFile]) -> None:
    assert ranged_file(b'0123456789').read_all() == b'0123456789'


def test_an_object_the_bucket_lacks_is_unreadable_with_the_status_and_without_the_client_s_text(
    gcs_bucket: storage.Bucket,
) -> None:
    absent = reference.GcsObject(gcs_bucket.client, f'gs://{gcs_bucket.name}/reference/absent')
    with pytest.raises(backend.ReferenceUnreadableError) as raised:
        absent.read_range(0, 9)
    assert str(raised.value) == f'gs://{gcs_bucket.name}/reference/absent: the read ended in NotFound (HTTP 404)'


@pytest.mark.parametrize('uri', ['gs://bucket', 'gs://bucket/', 'gs:///object', 'https://bucket/object', '/a/path'])
def test_an_address_that_is_no_object_s_is_refused(uri: str) -> None:
    client = storage.Client(project='themis-test', credentials=credentials.AnonymousCredentials())
    with pytest.raises(ValueError, match='is not a gs://<bucket>/<object> URI'):
        reference.GcsObject(client, uri)
