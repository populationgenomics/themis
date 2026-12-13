"""What the SpliceAI2 model service's tests share: a synthetic reference, a model a test can predict, and a served stub.

The reference is one chromosome, `CHROMOSOME`, of `LENGTH` bases, every one a C but those a test plants.
The file's index is written by htslib (`pysam.faidx`), and no code of the service writes one.

`MotifModel` stands in for the checkpoints. It scores a G as a donor where a T follows it and as an
acceptor where an A precedes it, in the direction the scored strand is read, so a test reads the expected
scores off the bases it planted. A run of C has neither motif on either strand.

The service is served as its entry point builds it: behind the auth interceptor, over the authorizer
`__main__.build_authorizer` reads from the environment `authorizer_environment` sets.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import pathlib
import threading
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from typing import override

import grpc.aio
import numpy as np
import pysam
import pytest

from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth import rules
from themis.rpc import sandbox_options_pb2, spliceai2_model_pb2, spliceai2_model_pb2_grpc
from themis.services.spliceai2_model import __main__ as main_mod
from themis.services.spliceai2_model import backend as backend_mod
from themis.services.spliceai2_model import live, reference
from themis.services.spliceai2_model import model as model_mod
from themis.services.spliceai2_model import servicer as servicer_mod
from themis.testing import auth as auth_fixture
from themis.testing import in_process_grpc

CHROMOSOME = 'chr7'
LENGTH = 200_000
# The first and the last position of `CHROMOSOME` whose single-base variant the model has a whole window for.
FIRST_SCORED_POSITION = 98_305
LAST_SCORED_POSITION = 101_697
MOTIF_SCORE = 0.5
CHECKPOINT_SHA256 = ('a1' * 32, 'b2' * 32)

PROJECT = 'x'
EVIDENCE_EMAIL = rules.account_email(rules.principals()[sandbox_options_pb2.CALLER_EVIDENCE].account_id, PROJECT)
EVIDENCE: auth_fixture.Metadata = (('authorization', 'Bearer evidence'),)
WEB: auth_fixture.Metadata = (('authorization', 'Bearer web'),)

_LINE_BASES = 60
_A, _G, _T = 0, 2, 3


class MotifModel(model_mod.SpliceSiteModel):
    """Scores `MOTIF_SCORE` as a donor each G before a T, and as an acceptor each G after an A; 0 elsewhere."""

    def __init__(self) -> None:
        self.passes = 0
        self._count = threading.Lock()

    @property
    @override
    def checkpoint_sha256(self) -> Sequence[str]:
        return CHECKPOINT_SHA256

    @override
    def site_scores(self, encoded: np.ndarray) -> np.ndarray:
        with self._count:
            self.passes += 1
        assert encoded.shape == (model_mod.CHANNELS, model_mod.INPUT_LENGTH)
        assert encoded.dtype == np.uint8
        assert (encoded[:4].sum(axis=0) == 1).all(), 'a position is not exactly one base'
        assert (encoded[4] == 1).all(), 'the assembly row does not say GRCh38'
        assert not encoded[5:].any(), 'the sequence claims a second assembly'
        letters = encoded[:4].argmax(axis=0)
        is_g = letters == _G
        donor, acceptor = np.zeros(len(letters), dtype=bool), np.zeros(len(letters), dtype=bool)
        donor[:-1] = is_g[:-1] & (letters[1:] == _T)
        acceptor[1:] = is_g[1:] & (letters[:-1] == _A)
        cropped = (model_mod.INPUT_LENGTH - model_mod.SCORED_LENGTH) // 2
        scored = slice(cropped, cropped + model_mod.SCORED_LENGTH)
        return np.stack([donor[scored], acceptor[scored]]).astype(np.float32) * np.float32(MOTIF_SCORE)


def write_fasta(directory: pathlib.Path, contigs: Mapping[str, str], *, line_bases: int = _LINE_BASES) -> pathlib.Path:
    """Write the contigs as a FASTA file of the line width, and its index beside it; return the FASTA file's path."""
    path = directory / 'genome.fa'
    with path.open('w', encoding='ascii', newline='\n') as file:
        for name, bases in contigs.items():
            file.write(f'>{name}\n')
            file.writelines(f'{bases[start : start + line_bases]}\n' for start in range(0, len(bases), line_bases))
    pysam.faidx(str(path))
    return path


def chromosome(planted: Mapping[int, str]) -> str:
    """`LENGTH` bases of C, with each planted run of letters beginning at its position, counted from 1."""
    bases = ['C'] * LENGTH
    for position, letters in planted.items():
        bases[position - 1 : position - 1 + len(letters)] = letters
    assert len(bases) == LENGTH
    return ''.join(bases)


def genome(directory: pathlib.Path, planted: Mapping[int, str]) -> reference.ReferenceGenome:
    """The genome of a FASTA file under `directory`: `CHROMOSOME` as `chromosome` builds it, the others of 4 bases."""
    contigs = dict.fromkeys(live.CHROMOSOMES, 'ACGT') | {CHROMOSOME: chromosome(planted)}
    fasta = write_fasta(directory, contigs)
    return reference.ReferenceGenome.opened(
        reference.LocalFile(fasta), reference.LocalFile(pathlib.Path(f'{fasta}.fai')), live.CHROMOSOMES
    )


@contextlib.contextmanager
def live_backend(
    directory: pathlib.Path, planted: Mapping[int, str], site_model: model_mod.SpliceSiteModel | None = None
) -> Iterator[live.LiveBackend]:
    """The live backend over `genome` of the planted letters and a model, a `MotifModel` unless one is given."""
    with contextlib.closing(live.LiveBackend(genome(directory, planted), site_model or MotifModel())) as backend:
        yield backend


def request(
    position: int,
    reference_allele: str,
    alternate_allele: str,
    *,
    strands: Sequence[int] = (1,),
    chromosome: str = CHROMOSOME,
) -> spliceai2_model_pb2.ScoreVariantRequest:
    return spliceai2_model_pb2.ScoreVariantRequest(
        chromosome=chromosome,
        position=position,
        reference_allele=reference_allele,
        alternate_allele=alternate_allele,
        strands=strands,
    )


def site(
    *, delta_score: float, distance: int, reference_score: float, alternate_score: float
) -> spliceai2_model_pb2.Site:
    return spliceai2_model_pb2.Site(
        delta_score=delta_score, distance=distance, reference_score=reference_score, alternate_score=alternate_score
    )


# An effect's three sites where no position's score moves: the variant's own position, the one below it and the
# one above it, each unmoved.
NO_SITES = [
    site(delta_score=0, distance=0, reference_score=0, alternate_score=0),
    site(delta_score=0, distance=-1, reference_score=0, alternate_score=0),
    site(delta_score=0, distance=1, reference_score=0, alternate_score=0),
]


def authorizer_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """The environment of a service that verifies two callers offline: the evidence account and the web account."""
    monkeypatch.setenv('THEMIS_AUTHORIZER_BACKEND', 'fixture')
    monkeypatch.setenv('THEMIS_GCP_PROJECT', PROJECT)
    monkeypatch.setenv(
        'THEMIS_SPLICEAI2_MODEL_FIXTURE_CALLERS',
        json.dumps({'evidence': EVIDENCE_EMAIL, 'web': auth_fixture.WEB_EMAIL}),
    )


def servicer_over(backend: backend_mod.SpliceAi2ModelBackend) -> servicer_mod.Servicer:
    """The servicer of a start that has built `backend`. Needs a running event loop."""
    built: asyncio.Future[backend_mod.SpliceAi2ModelBackend] = asyncio.get_running_loop().create_future()
    built.set_result(backend)
    return servicer_mod.Servicer(built)


@contextlib.asynccontextmanager
async def serving(
    backend: backend_mod.SpliceAi2ModelBackend, *, metadata: auth_fixture.Metadata = EVIDENCE
) -> AsyncIterator[spliceai2_model_pb2_grpc.SpliceAi2ModelAsyncStub]:
    """Serve `backend` behind the gate the entry point builds; yield a stub whose calls carry `metadata`.

    The environment has to hold what `authorizer_environment` sets.
    """
    gate = interceptor_mod.AuthInterceptor(main_mod.build_authorizer())

    def register(server: grpc.aio.Server) -> None:
        spliceai2_model_pb2_grpc.add_SpliceAi2ModelServicer_to_server(servicer_over(backend), server)

    async with in_process_grpc.serving(
        register, interceptors=[auth_fixture.InjectMetadata(metadata)], server_interceptors=(gate,)
    ) as channel:
        yield spliceai2_model_pb2_grpc.SpliceAi2ModelStub(channel)


def score(
    backend: backend_mod.SpliceAi2ModelBackend,
    asked: spliceai2_model_pb2.ScoreVariantRequest,
    *,
    metadata: auth_fixture.Metadata = EVIDENCE,
) -> spliceai2_model_pb2.ScoreVariantResponse:
    """The answer of one `ScoreVariant` call to `backend` as it is served, or the `grpc.aio.AioRpcError` it ends in."""

    async def call() -> spliceai2_model_pb2.ScoreVariantResponse:
        async with serving(backend, metadata=metadata) as stub:
            return await stub.ScoreVariant(asked)

    return asyncio.run(call())
