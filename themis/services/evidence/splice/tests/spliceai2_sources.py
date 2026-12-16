"""What a test of `Splice.PredictSpliceAi2` reads its answers from: a release, and a copy of the score table.

The release is the synthetic one (`themis.testing.reference_release`), with its genome cut again so that the
catalogue describes each sequence as NCBI's FASTA file describes a chromosome. That is how the service learns
which sequence a request's `1` or `chrM` names. The synthetic chromosome `NC_000099.1` is described as chromosome
1, so a request for `1-600-G-A` lies in the synthetic gene TSTFWD. Every other chromosome is 60 invented bases,
`ACGT` repeated, under an invented accession.

Every position, base, gene and score a test writes over these is made up.
"""

from __future__ import annotations

import contextlib
import dataclasses
import pathlib
import shutil
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence

import grpc
import pytest
from weaver_data_provider.build import genome as genome_build
from weaver_data_provider.v1 import bundle_pb2

from themis.reference_data import spliceai2_scores
from themis.services.evidence import release as release_mod
from themis.services.evidence import resources as resources_mod
from themis.services.evidence.splice import spliceai2_model
from themis.testing import reference_release, spliceai2_table_files, synthetic_sequences

_OTHER_CHROMOSOMES = (*(str(number) for number in range(2, 23)), 'X', 'Y')
_OTHER_BASES = 'ACGT' * 15


def _described_genome(sequences: pathlib.Path) -> str:
    """The synthetic chromosome and 24 short ones, under headers of the form NCBI's assembly file has."""
    _, _, bases = (sequences / 'genome.fna').read_text('utf-8').partition('\n')
    records = [f'>{synthetic_sequences.CHROMOSOME} Homo sapiens chromosome 1, TST.p1 Primary Assembly\n{bases}']
    records += [
        f'>NC_0001{index:02d}.1 Homo sapiens chromosome {name}, TST.p1 Primary Assembly\n{_OTHER_BASES}\n'
        for index, name in enumerate(_OTHER_CHROMOSOMES, start=2)
    ]
    records.append(f'>NC_000199.1 Homo sapiens mitochondrion, complete genome\n{_OTHER_BASES}\n')
    return ''.join(records)


def build_release(root: pathlib.Path) -> pathlib.Path:
    """Build the synthetic release under `root`, its genome describing 25 chromosomes; return `root`.

    `reference_release.open_built` and `open_edited` open it.
    """
    reference_release.build(root)
    fasta = root / 'described-genome.fna'
    fasta.write_text(_described_genome(root / 'sequences'), 'utf-8')
    genome = root / reference_release.BUILDS.genome38
    shutil.rmtree(genome)
    genome_build.build_genome(fasta, genome, assembly=bundle_pb2.ASSEMBLY_GRCH38)
    return root


def open_release(root: pathlib.Path) -> release_mod.Release:
    """The release `build_release` wrote under `root`."""
    return reference_release.open_built(root)


def write_table(
    root: pathlib.Path,
    *,
    snvs: Mapping[str, Sequence[Mapping[str, object]]] | None = None,
    indels: Mapping[str, Sequence[Mapping[str, object]]] | None = None,
    genes: Sequence[Mapping[str, object]],
    row_group_rows: int = 20_000,
) -> str:
    """Write a copy of a table with these rows under `root`, laid out as a resources bucket; return its prefix."""
    scratch = root / 'table-being-written'
    spliceai2_table_files.write_table(scratch, snvs=snvs, indels=indels, genes=genes, row_group_rows=row_group_rows)
    manifest = (scratch / spliceai2_scores.MANIFEST_FILE_NAME).read_bytes()
    prefix = spliceai2_scores.prefix(spliceai2_scores.build_id(manifest))
    copy = root / prefix
    copy.parent.mkdir(parents=True)
    scratch.rename(copy)
    return prefix


@dataclasses.dataclass(frozen=True)
class LiveSources:
    """What the splice interface's live backend starts over, as `Deps` hands it out.

    Attributes:
        root: The directory that stands in for the resources bucket.
        open_resources: Answers `root`, read through no storage client.
        check_release: Answers the release built under `root`, checked as the service's start checks it.
    """

    root: pathlib.Path
    open_resources: Callable[[], resources_mod.Resources]
    check_release: Callable[[], release_mod.CheckedRelease]


@contextlib.contextmanager
def live_sources(
    monkeypatch: pytest.MonkeyPatch,
    *,
    snvs: Mapping[str, Sequence[Mapping[str, object]]] | None = None,
    genes: Sequence[Mapping[str, object]] = (),
) -> Iterator[LiveSources]:
    """Everything `THEMIS_SPLICE_BACKEND=live` reads at its start, in a directory removed on exit.

    The directory holds the release and a copy of a table with these rows. The copy's build is the pinned one,
    the model service's URL is set to an address nothing answers at, and the channel to it is made with TLS
    alone: an ID token is minted from a metadata server, which a test has none of.
    """
    with tempfile.TemporaryDirectory() as directory:
        root = build_release(pathlib.Path(directory))
        prefix = write_table(root, snvs=snvs, genes=genes)
        release = release_mod.check_release(str(root), reference_release.BUILDS, storage_client=None)
        monkeypatch.setattr(spliceai2_scores, 'PINNED_BUILD_ID', prefix.rpartition('/')[2])
        monkeypatch.setenv(spliceai2_model.MODEL_URL_VAR, 'https://spliceai2-model.invalid')
        monkeypatch.setattr(spliceai2_model.id_token, 'channel_credentials', lambda _: grpc.ssl_channel_credentials())
        yield LiveSources(
            root=root,
            open_resources=lambda: resources_mod.Resources(root=str(root), storage_client=None),
            check_release=lambda: release,
        )
