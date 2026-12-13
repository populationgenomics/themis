"""The live backend: the reference read by range, and the model run over it.

A call reads the bases around the variant in one read of the reference FASTA file, on a worker thread,
checks the reference allele against them, and runs the model over the two sequences once for each strand
the request names. A variant whose window leaves the chromosome is refused before anything is read.

Every pass of the model runs on one thread the backend owns, so two calls never hold the model's memory
at once. A call that is cancelled leaves its pass running on that thread, and the next call's passes wait
behind it.

`THEMIS_SPLICEAI2_MODEL_REFERENCE_FASTA` names the FASTA file, as a `gs://<bucket>/<object>` URI or an
absolute path. Its index is the file of the same name with `.fai` added. `THEMIS_SPLICEAI2_MODEL_DEVICE`
says what the model runs on, `cuda` or `cpu`. Neither has a default, and a start on `cuda` fails where no
GPU is attached.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import os
import pathlib
import time
from concurrent import futures
from typing import override

import numpy as np
from google.auth import exceptions as auth_exceptions
from google.cloud import storage

from themis.rpc import spliceai2_model_pb2
from themis.services.spliceai2_model import backend, effects, reference, sequences
from themis.services.spliceai2_model import model as model_mod

REFERENCE_FASTA_VAR = 'THEMIS_SPLICEAI2_MODEL_REFERENCE_FASTA'
DEVICE_VAR = 'THEMIS_SPLICEAI2_MODEL_DEVICE'
DEVICES = ('cuda', 'cpu')
# The chromosomes a request may name (`ScoreVariantRequest.chromosome`).
CHROMOSOMES = tuple(f'chr{name}' for name in (*range(1, 23), 'X', 'Y', 'M'))

_INDEX_SUFFIX = '.fai'
_GCS_SCHEME = 'gs://'

_logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Settings:
    """What the live backend is told by its environment.

    Attributes:
        reference_fasta: The FASTA file's address, a `gs://` URI or an absolute path.
        device: What the model runs on, one of `DEVICES`.
    """

    reference_fasta: str
    device: str


def settings_from_env() -> Settings:
    """The live backend's settings, or `SystemExit`."""
    reference_fasta = os.environ.get(REFERENCE_FASTA_VAR)
    if not reference_fasta:
        raise SystemExit(
            f'{REFERENCE_FASTA_VAR} is required for the live backend: the reference FASTA file, as a '
            'gs://<bucket>/<object> URI or an absolute path'
        )
    if reference_fasta.startswith(_GCS_SCHEME):
        try:
            reference.parse_gcs_uri(reference_fasta)
        except ValueError as e:
            raise SystemExit(f'{REFERENCE_FASTA_VAR}: {e}') from e
    elif not pathlib.PurePosixPath(reference_fasta).is_absolute():
        raise SystemExit(f'{REFERENCE_FASTA_VAR} is neither a gs://<bucket>/<object> URI nor an absolute path')
    device = os.environ.get(DEVICE_VAR)
    if device not in DEVICES:
        raise SystemExit(f'{DEVICE_VAR} is required for the live backend (expected "cuda" or "cpu")')
    return Settings(reference_fasta=reference_fasta, device=device)


def open_genome(reference_fasta: str, stack: contextlib.AsyncExitStack) -> reference.ReferenceGenome:
    """The genome of the FASTA file at `reference_fasta`, its index read, or `SystemExit`.

    Args:
        reference_fasta: The file's address, as `Settings.reference_fasta` holds it.
        stack: Owns the storage client that reads a `gs://` file, for as long as the server runs.
    """
    try:
        if reference_fasta.startswith(_GCS_SCHEME):
            client = stack.enter_context(contextlib.closing(storage.Client()))
            fasta = reference.GcsObject(client, reference_fasta)
            index = reference.GcsObject(client, f'{reference_fasta}{_INDEX_SUFFIX}')
        else:
            fasta = reference.LocalFile(pathlib.Path(reference_fasta))
            index = reference.LocalFile(pathlib.Path(f'{reference_fasta}{_INDEX_SUFFIX}'))
        return reference.ReferenceGenome.opened(fasta, index, CHROMOSOMES)
    # The storage client raises the second where the platform states no project to bill a request to.
    except (auth_exceptions.DefaultCredentialsError, OSError) as e:
        raise SystemExit(
            f'{REFERENCE_FASTA_VAR}: the platform states no credential or no project to read the reference with'
        ) from e
    except (ValueError, backend.ReferenceUnreadableError) as e:
        raise SystemExit(f'{REFERENCE_FASTA_VAR}: the reference cannot be opened: {e}') from e


class LiveBackend(backend.SpliceAi2ModelBackend):
    """Scores a variant with the model, over bases read from the reference."""

    def __init__(self, genome: reference.ReferenceGenome, site_model: model_mod.SpliceSiteModel) -> None:
        self._genome = genome
        self._model = site_model
        self._passes = futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix='spliceai2-model')

    def close(self) -> None:
        """Take no further pass. One that is running ends by itself."""
        self._passes.shutdown(wait=False, cancel_futures=True)

    async def first_pass(self) -> None:
        """Read one window of the reference and run the model over it once, so a start fails where every call would.

        The window is the first one of the first chromosome that is long enough to hold one.

        Raises:
            ValueError: No chromosome a request may name has as many bases as the model reads.
            backend.ReferenceUnreadableError: The reference could not be read.
            backend.ModelFaultError: The model did not score the window.
        """
        long_enough = [name for name in CHROMOSOMES if self._genome.length(name) >= model_mod.INPUT_LENGTH]
        if not long_enough:
            raise ValueError(f'no chromosome has the {model_mod.INPUT_LENGTH:,} bases the model reads')
        bases = await asyncio.to_thread(self._genome.bases, long_enough[0], 0, model_mod.INPUT_LENGTH)
        await asyncio.get_running_loop().run_in_executor(self._passes, self._site_scores, bases.upper(), 1)

    @override
    async def score_variant(
        self, request: spliceai2_model_pb2.ScoreVariantRequest
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        start, length = sequences.window(request.position, request.reference_allele, request.alternate_allele)
        began = time.monotonic()
        bases = await asyncio.to_thread(self._genome.bases, request.chromosome, start, length)
        with_reference, with_alternate = sequences.with_each_allele(
            bases, request.reference_allele, request.alternate_allele
        )
        read = time.monotonic()
        strands = await asyncio.get_running_loop().run_in_executor(
            self._passes,
            self._score,
            with_reference,
            with_alternate,
            tuple(request.strands),
            len(request.reference_allele),
            len(request.alternate_allele),
        )
        _logger.info(
            'scored a variant on %d strand(s): the reference read took %.3f s, the wait and the passes %.3f s',
            len(strands),
            read - began,
            time.monotonic() - read,
        )
        return spliceai2_model_pb2.ScoreVariantResponse(
            strands=strands,
            model_version=model_mod.MODEL_VERSION,
            checkpoint_sha256=self._model.checkpoint_sha256,
            reference_fasta_uri=self._genome.uri,
        )

    def _score(
        self,
        with_reference: str,
        with_alternate: str,
        strands: tuple[int, ...],
        reference_length: int,
        alternate_length: int,
    ) -> list[spliceai2_model_pb2.StrandScores]:
        scored = []
        for strand in strands:
            found = effects.strongest(
                self._site_scores(with_reference, strand),
                self._site_scores(with_alternate, strand),
                strand=strand,
                reference_length=reference_length,
                alternate_length=alternate_length,
            )
            scored.append(
                spliceai2_model_pb2.StrandScores(
                    strand=strand,
                    donor_gain=[_site(site) for site in found.donor_gain],
                    donor_loss=[_site(site) for site in found.donor_loss],
                    acceptor_gain=[_site(site) for site in found.acceptor_gain],
                    acceptor_loss=[_site(site) for site in found.acceptor_loss],
                )
            )
        return scored

    def _site_scores(self, sequence: str, strand: int) -> np.ndarray:
        """The model's scores of one sequence on one strand, held to what the model states of them.

        Raises:
            backend.ModelFaultError: The pass raised, or its scores are not a number between 0 and 1 for each
                scored position.
        """
        try:
            scores = self._model.site_scores(sequences.encoded(sequence, strand))
            effects.require_scores(scores, of='a sequence')
        # torch raises RuntimeError for a fault of the device, running out of its memory included.
        except (ValueError, RuntimeError) as e:
            raise backend.ModelFaultError(f'{type(e).__name__}: {e}') from e
        return scores


def _site(found: effects.Site) -> spliceai2_model_pb2.Site:
    return spliceai2_model_pb2.Site(
        delta_score=found.delta_score,
        distance=found.distance,
        reference_score=found.reference_score,
        alternate_score=found.alternate_score,
    )
