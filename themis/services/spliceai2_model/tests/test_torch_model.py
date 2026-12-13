"""Illumina's checkpoints, run on a CPU and held to scores Illumina published. A developer opts in; CI never runs it.

The test is skipped unless `THEMIS_SPLICEAI2_WEIGHTS_DIR` names a directory that holds the two checkpoint
files under `model.CHECKPOINT_NAMES`. Opting in takes three more things:

- the `spliceai2_model` dependency group beside `test`, which brings torch and Illumina's package;
- `THEMIS_SPLICEAI2_MODEL_REFERENCE_FASTA`, the GRCh38 FASTA file the service is to read, as a deployment
  names it;
- `THEMIS_SPLICEAI2_PUBLISHED_SCORES_DIR`, a directory with `variants.tsv` (`chrom`, `pos`, `ref`, `alt`,
  `strand`) and `expected.tsv`, the same rows as Illumina's precomputed score files hold them. Those rows
  are Illumina's and stay outside the repo.

It builds the live backend as the entry point does, so it covers the deferred import of the torch module,
the load of the checkpoints, the first pass, and the read of the real reference. A pass takes some seconds
on a CPU and several gigabytes of memory.
"""

from __future__ import annotations

import asyncio
import contextlib
import csv
import os
import pathlib

import numpy as np
import pytest

from themis.rpc import spliceai2_model_pb2
from themis.services.spliceai2_model import __main__ as main_mod
from themis.services.spliceai2_model import live
from themis.services.spliceai2_model import model as model_mod
from themis.telemetry import startup

_WEIGHTS_VAR = 'THEMIS_SPLICEAI2_WEIGHTS_DIR'
_PUBLISHED_VAR = 'THEMIS_SPLICEAI2_PUBLISHED_SCORES_DIR'
_EFFECTS = ('donor_gain', 'donor_loss', 'acceptor_gain', 'acceptor_loss')
_RANKS = (0, 1, 2)
# Illumina's cut for its filtered set. A published site under it is compared only at rank 0.
_CUTOFF = 0.05
_COLUMNS = ('delta_score', 'dist', 'ref_score', 'alt_score')
_STRANDS = {'+': 1, '-': -1}
# A hundredth and the half of one that rounding takes from an unrounded score.
_ONE_HUNDREDTH = 0.015


def _rows(path: pathlib.Path) -> list[dict[str, str]]:
    with path.open(encoding='utf-8', newline='') as file:
        return list(csv.DictReader(file, delimiter='\t'))


def _as_published(score: float) -> float:
    """A score as Illumina's writer rounds it: a 32-bit float, to two decimals."""
    return round(float(np.round(np.float32(score), 2)), 2)


def _sites(scores: spliceai2_model_pb2.StrandScores) -> list[spliceai2_model_pb2.Site]:
    """One strand's twelve sites: each effect's three, strongest first, in the order of `_EFFECTS`."""
    return [*scores.donor_gain, *scores.donor_loss, *scores.acceptor_gain, *scores.acceptor_loss]


def _published(row: dict[str, str], column: str) -> list[float]:
    """One column of a published row's twelve sites, in the order `_sites` has them."""
    return [float(row[f'{effect}_{column}_{rank}']) for effect in _EFFECTS for rank in _RANKS]


async def _score_each(
    requests: list[spliceai2_model_pb2.ScoreVariantRequest],
) -> list[spliceai2_model_pb2.ScoreVariantResponse]:
    async with contextlib.AsyncExitStack() as stack:
        backend = await main_mod.build_backend(stack, startup.StartupClock())
        return [await backend.score_variant(request) for request in requests]


@pytest.mark.skipif(_WEIGHTS_VAR not in os.environ, reason=f'{_WEIGHTS_VAR} names no directory of checkpoints')
def test_the_checkpoints_score_illumina_s_published_variants_as_illumina_published_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    weights = pathlib.Path(os.environ[_WEIGHTS_VAR])
    published = pathlib.Path(os.environ[_PUBLISHED_VAR])
    assert live.REFERENCE_FASTA_VAR in os.environ, f'{live.REFERENCE_FASTA_VAR} names no reference FASTA file'
    variants, expected = _rows(published / 'variants.tsv'), _rows(published / 'expected.tsv')
    assert variants, 'the published variants are none'
    assert len(variants) == len(expected)
    monkeypatch.setattr(main_mod, 'WEIGHTS_DIRECTORY', weights)
    monkeypatch.setenv('THEMIS_SPLICEAI2_MODEL_BACKEND', 'live')
    monkeypatch.setenv(live.DEVICE_VAR, 'cpu')

    answers = asyncio.run(
        _score_each(
            [
                spliceai2_model_pb2.ScoreVariantRequest(
                    chromosome=row['chrom'],
                    position=int(row['pos']),
                    reference_allele=row['ref'],
                    alternate_allele=row['alt'],
                    strands=[_STRANDS[row['strand']]],
                )
                for row in variants
            ]
        )
    )

    scored = [answer.strands[0] for answer in answers]
    # A second or third site is compared where Illumina published 0.05 or more for it. Under that, the deltas
    # of many positions lie within the difference between 16 and 32 bits, and their order is not Illumina's.
    compared = [
        (site, {column: values[index] for column, values in published.items()})
        for scores, published in zip(
            scored,
            ({column: _published(row, column) for column in _COLUMNS} for row in expected),
            strict=True,
        )
        for index, site in enumerate(_sites(scores))
        if index % len(_RANKS) == 0 or published['delta_score'][index] >= _CUTOFF
    ]
    assert [site.distance for site, _ in compared] == [published['dist'] for _, published in compared]
    assert [_as_published(site.delta_score) for site, _ in compared] == [
        published['delta_score'] for _, published in compared
    ]
    # Illumina wrote its files from a GPU in 16 bits, and a CPU scores in 32: a score near the middle of two
    # hundredths may round the other way, which the deltas of these rows are known not to.
    assert [site.reference_score for site, _ in compared] == pytest.approx(
        [published['ref_score'] for _, published in compared], abs=_ONE_HUNDREDTH
    )
    assert [site.alternate_score for site, _ in compared] == pytest.approx(
        [published['alt_score'] for _, published in compared], abs=_ONE_HUNDREDTH
    )
    assert {answer.model_version for answer in answers} == {model_mod.MODEL_VERSION}
    assert {len(answer.checkpoint_sha256) for answer in answers} == {len(model_mod.CHECKPOINT_NAMES)}
