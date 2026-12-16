"""A real guest reads a region of a CRAM and of a bgzipped VCF, with the library and with the command-line tools.

On-platform only (Linux + bubblewrap; the `bubblewrap` fixture gates it). What is under test is what the file
channel gives a reader in a guest: each file under its guest path at one address on the guest's loopback, its index
under the name beside it, the reference genome under its fixed name with its own index, no HOME, no network that
leads anywhere and no reference cache. The CRAM's header names its reference by checksum, and the one location it
gives is the path its writer read the FASTA from, which no guest has. So a read succeeds only where the reader was
handed the address of the served FASTA.

Each reader runs in a ``shell`` call, which is made as the harness's calls are (`guest_calls`): through the shell
shim, in a launch of a sandbox that has the file channel's port forward. postern opens the port inside the guest's
network namespace from the host and hands its listener to the file channel's process, which is the real one,
started through its supervisor (`real_channel_process`). Storage is a stand-in for its API on the host's loopback,
which that process reads.

The guest here has the host's userland rather than the guest rootfs. `pysam` is this test's own virtualenv's,
bound read-only at its own path, and `samtools`, `bcftools` and `tabix` are the host's: the `pytest-sandbox` CI job
installs them, and the `command_line_readers` fixture gates on them as `bubblewrap` gates on bubblewrap. That the
image's own copies run is the guest stage's build to show (`test_guest_rootfs.py`).
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import pathlib
import random
import shlex
import shutil
import sys
import time
from collections.abc import Iterator

import postern
import pysam
import pytest

from themis.family_data import guest_paths
from themis.harness.rpc import harness_host_pb2
from themis.rpc import sample_metadata_pb2
from themis.services.sandbox_worker import (
    channel_sandbox,
    file_channel,
    object_storage,
    reference_data,
    reference_genome,
    tool_calls,
    worker,
)
from themis.services.sandbox_worker.guest import shell as guest_shell
from themis.services.sandbox_worker.tests import (
    dataset_fakes,
    fake_storage,
    fakes,
    guest_calls,
    local_launch,
    real_channel_process,
)

pytestmark = [pytest.mark.sandbox, pytest.mark.usefixtures('bubblewrap')]

_PROGRAMS = ('samtools', 'bcftools', 'tabix')
_CONTIG = 'chr1'
_CONTIG_LENGTH = 2000
_READ_LENGTH = 50
# Each read's 0-based start; a read is the reference's own bases from there.
_READ_STARTS = range(100, 1900, 100)
# Each call's 1-based position.
_CALL_POSITIONS = (150, 450, 650, 950, 1500)
# The region both kinds of file are read over, 0-based and half-open, and as the command-line tools write it.
_START, _END = 300, 1000
_REGION = f'{_CONTIG}:{_START + 1}-{_END}'
_GENOME = reference_genome.BROAD_HG38
# The address every file's name follows in a guest.
_BASE = f'http://127.0.0.1:{file_channel.GUEST_PORT}'
_SHIM = pathlib.Path(guest_shell.__file__)
_SHIM_ARGV = (sys.executable, '-I', str(_SHIM))


@pytest.fixture(scope='module')
def command_line_readers() -> None:
    """Gate a test on the host's `samtools`, `bcftools` and `tabix`: skipped where absent, an error under CI.

    Raises:
        RuntimeError: If one is absent under CI, where a skip would read as a pass.
    """
    missing = [program for program in _PROGRAMS if shutil.which(program) is None]
    if not missing:
        return
    if os.environ.get('CI'):
        raise RuntimeError(f'{missing} not on PATH: the guest cannot run the command-line readers')
    pytest.skip(f'needs {missing} on the host, which the guest runs')


@dataclasses.dataclass(frozen=True)
class _Family:
    """One sample's files as a guest reads them, and what a read of the region has to find.

    Attributes:
        shell: Runs a ``shell`` call in a guest that has the file channel's port, as the agent's calls are run.
        cram: The address of the aligned reads.
        vcf: The address of the genome VCF.
        fasta: The address of the reference genome's FASTA.
        reads: The name and bases of each read that overlaps the region, in coordinate order.
        calls: The 1-based position of each call in the region.
    """

    shell: tool_calls.ToolCalls
    cram: str
    vcf: str
    fasta: str
    reads: list[tuple[str, str]]
    calls: list[int]

    def run(self, command: str) -> harness_host_pb2.ToolResult:
        """Run `command` as a ``shell`` call in a fresh guest. A command that exits non-zero gives an error result."""
        return guest_calls.run(self.shell, 'shell', {'command': command, 'intent': 'read a region'}).result

    def run_python(self, code: str) -> harness_host_pb2.ToolResult:
        """Run `code` on the test's interpreter, as a ``shell`` call in a fresh guest."""
        return self.run(f'{shlex.quote(sys.executable)} -c {shlex.quote(code)}')


def _write_reference(fasta: pathlib.Path) -> str:
    """Write a one-contig FASTA with its index beside it, and return the contig's bases."""
    bases = ''.join(random.Random(0).choices('ACGT', k=_CONTIG_LENGTH))  # noqa: S311 — test data, not a secret
    lines = [bases[offset : offset + 60] for offset in range(0, _CONTIG_LENGTH, 60)]
    fasta.parent.mkdir(parents=True)
    fasta.write_text(f'>{_CONTIG}\n' + '\n'.join(lines) + '\n', 'ascii')
    pysam.faidx(str(fasta))
    return bases


def _write_cram(cram: pathlib.Path, fasta: pathlib.Path, bases: str) -> list[tuple[str, int, str]]:
    """Write a CRAM of reads cut from `bases`, with its index beside it, and return each read's name, start and bases.

    The writer adds two things to the contig's header line: the checksum of its bases, and the path of `fasta`.
    """
    header = pysam.AlignmentHeader.from_dict(
        {'HD': {'VN': '1.6', 'SO': 'coordinate'}, 'SQ': [{'SN': _CONTIG, 'LN': _CONTIG_LENGTH}]}
    )
    reads = [(f'read-{start}', start, bases[start : start + _READ_LENGTH]) for start in _READ_STARTS]
    cram.parent.mkdir(parents=True)
    with pysam.AlignmentFile(str(cram), 'wc', header=header, reference_filename=str(fasta)) as out:
        for name, start, sequence in reads:
            segment = pysam.AlignedSegment(header)
            segment.query_name = name
            segment.query_sequence = sequence
            segment.flag = 0
            segment.reference_id = 0
            segment.reference_start = start
            segment.mapping_quality = 60
            segment.cigartuples = [(pysam.CMATCH, _READ_LENGTH)]
            segment.query_qualities = pysam.qualitystring_to_array('I' * _READ_LENGTH)
            out.write(segment)
    pysam.index(str(cram))
    return reads


def _write_vcf(vcf: pathlib.Path, bases: str) -> None:
    """Write a bgzipped VCF of one call at each of `_CALL_POSITIONS`, with its tabix index beside it."""
    header = pysam.VariantHeader()
    header.add_line(f'##contig=<ID={_CONTIG},length={_CONTIG_LENGTH}>')
    vcf.parent.mkdir(parents=True)
    with pysam.VariantFile(str(vcf), 'wz', header=header) as out:
        for position in _CALL_POSITIONS:
            ref = bases[position - 1]
            alt = 'A' if ref != 'A' else 'C'
            out.write(header.new_record(contig=_CONTIG, start=position - 1, alleles=(ref, alt)))
    pysam.tabix_index(str(vcf), preset='vcf', force=True)


@pytest.fixture
def family(tmp_path: pathlib.Path) -> Iterator[_Family]:
    """One sample's CRAM and genome VCF in a stand-in for the Project's storage, served as the worker serves them.

    The reference genome lies in a stand-in for the resources bucket under the names the mirror gives it, and its
    part of the file map is the one the worker's own check returns. The profile is the worker's, with the host's
    userland and this test's interpreter in place of the guest rootfs, so it is without the binds the worker takes
    from that rootfs, whose sources no host has, and with the shim bound at its own path.
    """
    made = tmp_path / 'made'
    fasta = made / 'reference' / 'genome.fa'
    bases = _write_reference(fasta)
    cram, vcf = made / 'cram' / 'inst-0042.cram', made / 'gvcf' / 'inst-0042.g.vcf.gz'
    reads = _write_cram(cram, fasta, bases)
    _write_vcf(vcf, bases)
    reads_at = guest_paths.per_sample_paths(
        sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS, family_id='f-7', sample_id='s-712'
    )
    calls_at = guest_paths.per_sample_paths(
        sample_metadata_pb2.FILE_SET_KIND_GENOME_VCF, family_id='f-7', sample_id='s-712'
    )
    bucket = dataset_fakes.STORAGE.name
    in_storage = {
        reads_at.file: ('cram/inst-0042.cram', cram),
        reads_at.index: ('cram/inst-0042.cram.crai', pathlib.Path(f'{cram}.crai')),
        calls_at.file: ('gvcf/inst-0042.g.vcf.gz', vcf),
        calls_at.index: ('gvcf/inst-0042.g.vcf.gz.tbi', pathlib.Path(f'{vcf}.tbi')),
    }
    storage = fake_storage.FakeStorage()
    for name, written in in_storage.values():
        storage.put(bucket, name, written.read_bytes())
    storage.put(dataset_fakes.RESOURCES_BUCKET, _GENOME.fasta_object, fasta.read_bytes())
    storage.put(dataset_fakes.RESOURCES_BUCKET, _GENOME.index_object, pathlib.Path(f'{fasta}.fai').read_bytes())
    requests = tmp_path / 'requests'
    requests.mkdir()
    served = worker._build_profile(None, requests)
    outside_the_rootfs = [bind for bind in served.required_ro_binds if not bind[0].startswith(f'{served.rootfs}/')]
    profile = dataclasses.replace(
        served,
        rootfs=None,
        python=sys.executable,
        workspace=tmp_path / 'workspace',
        ro_binds=[],
        required_ro_binds=[*fakes.interpreter_binds(), *outside_the_rootfs, (str(_SHIM.parent), str(_SHIM.parent))],
    )
    with fake_storage.serving(storage) as endpoint, local_launch.control_path() as control:
        pool = object_storage.connection_pool(connections=8)
        with contextlib.closing(object_storage.CloudStorage(pool, endpoint=endpoint)) as client:
            files = {guest_path: client.pin(bucket, name) for guest_path, (name, _) in in_storage.items()}
            files |= reference_data.checked_files(
                [_GENOME], bucket=dataset_fakes.RESOURCES_BUCKET, reads=client, deadline=time.monotonic() + 60
            )
        # The real process, started as the worker starts it, takes each launch's listener at the control socket.
        with real_channel_process.serving(files, endpoint, control):
            forwarded = postern.Sandbox(profile, forwards=[channel_sandbox.port_forward(control)])
            sandbox = channel_sandbox.ChannelSandbox(forwarded)
            try:
                yield _Family(
                    shell=guest_calls.shell_calls(sandbox, _SHIM_ARGV),
                    cram=_BASE + reads_at.file,
                    vcf=_BASE + calls_at.file,
                    fasta=_BASE + _GENOME.guest_fasta,
                    reads=[
                        (name, sequence)
                        for name, start, sequence in reads
                        if start < _END and start + _READ_LENGTH > _START
                    ],
                    calls=[position for position in _CALL_POSITIONS if _START < position <= _END],
                )
            finally:
                sandbox.close()


def test_the_library_reads_a_region_of_the_cram_and_of_the_vcf(family: _Family) -> None:
    code = (
        'import json, os, pysam\n'
        f'with pysam.AlignmentFile({family.cram!r}, reference_filename={family.fasta!r}) as reads:\n'
        f'    found = [[r.query_name, r.query_sequence] for r in reads.fetch({_CONTIG!r}, {_START}, {_END})]\n'
        "    sequences = reads.header.to_dict()['SQ']\n"
        f'with pysam.VariantFile({family.vcf!r}) as calls:\n'
        f'    positions = [call.pos for call in calls.fetch({_CONTIG!r}, {_START}, {_END})]\n'
        f'with pysam.FastaFile({family.fasta!r}) as genome:\n'
        f'    length = genome.get_reference_length({_CONTIG!r})\n'
        "kept = sorted(name for name in ('HOME', 'REF_CACHE', 'REF_PATH') if name in os.environ)\n"
        "located = [os.path.exists(s.get('UR', '').removeprefix('file://')) for s in sequences]\n"
        "told = {'reads': found, 'calls': positions, 'length': length, 'environment': kept}\n"
        "print(json.dumps(told | {'checksums': ['M5' in s for s in sequences], 'located': located}))\n"
    )

    result = family.run_python(code)

    assert not result.is_error, guest_calls.text(result)
    told = json.loads(guest_calls.text(result))
    # The header states its reference's checksum, and no location that leads anywhere in the guest.
    assert told['checksums'] == [True]
    assert told['located'] == [False]
    # The bases of a CRAM's reads are stored as differences from the reference, so reading them back whole took
    # the served FASTA, found through its served index.
    assert [tuple(read) for read in told['reads']] == family.reads
    assert len(family.reads) > 1
    assert told['calls'] == family.calls
    assert len(family.calls) > 1
    assert told['length'] == _CONTIG_LENGTH
    # Nowhere a reader would cache a reference, and nothing that points it at one.
    assert told['environment'] == []


def test_a_reader_without_the_reference_reads_no_cram(family: _Family) -> None:
    # The header's checksum resolves nowhere without a network or a cache, and its location is a path of the
    # host that wrote it: the reference reaches a reader by the served FASTA's address or not at all.
    code = (
        'import pysam\n'
        f'with pysam.AlignmentFile({family.cram!r}) as reads:\n'
        f'    print([r.query_sequence for r in reads.fetch({_CONTIG!r}, {_START}, {_END})])\n'
    )

    result = family.run_python(code)

    assert result.is_error
    assert family.reads[0][1] not in guest_calls.text(result)


@pytest.mark.usefixtures('command_line_readers')
def test_samtools_reads_a_region_of_the_cram_given_the_reference(family: _Family) -> None:
    result = family.run(shlex.join(['samtools', 'view', '-T', family.fasta, family.cram, _REGION]))

    assert not result.is_error, guest_calls.text(result)
    fields = [line.split('\t') for line in guest_calls.text(result).splitlines()]
    assert [(line[0], line[9]) for line in fields] == family.reads


@pytest.mark.usefixtures('command_line_readers')
@pytest.mark.parametrize(
    'reader', [['bcftools', 'view', '-H', '-r', _REGION], ['tabix']], ids=['bcftools view -r', 'tabix']
)
def test_a_command_line_tool_reads_a_region_of_the_vcf_through_its_index(family: _Family, reader: list[str]) -> None:
    argv = [*reader, family.vcf] if reader[0] == 'bcftools' else [*reader, family.vcf, _REGION]

    result = family.run(shlex.join(argv))

    assert not result.is_error, guest_calls.text(result)
    positions = [int(line.split('\t')[1]) for line in guest_calls.text(result).splitlines()]
    assert positions == family.calls


def test_the_files_are_in_no_guests_file_system_and_the_channel_takes_no_write(family: _Family) -> None:
    code = (
        'import http.client, os, urllib.parse\n'
        f'address = urllib.parse.urlsplit({family.cram!r})\n'
        "print([os.path.exists(root) for root in ('/data', '/reference')])\n"
        'connection = http.client.HTTPConnection(address.hostname, address.port, timeout=20)\n'
        "connection.request('PUT', address.path, body=b'x')\n"
        'print(connection.getresponse().status)\n'
    )

    result = family.run_python(code)

    assert not result.is_error, guest_calls.text(result)
    assert guest_calls.text(result).splitlines() == ['[False, False]', '405']
