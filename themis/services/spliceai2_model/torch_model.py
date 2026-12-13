"""Illumina's checkpoints, run with torch: the one module of the service that imports `torch` and `spliceai2`.

Only the service's image installs the two (pyproject's `spliceai2_model` group), so nothing that CI runs
imports this module. The image's build imports it, and one test runs it where a developer names a
directory of checkpoints (`tests/test_torch_model.py`).

A pass is the part of `spliceai2.model.VariantAnnotator.forward` that scores splice sites: each
checkpoint's `forward` and `forward_1d`, a sigmoid, and the mean over the checkpoints, cast to 32 bits.
On a GPU it runs in 16-bit mixed precision, which is what Illumina's own scoring sets, and on a CPU in
32 bits. Illumina's scoring also compiles the model and predicts junctions, and neither is done here.
"""

from __future__ import annotations

import contextlib
import hashlib
import pathlib
from collections.abc import Sequence
from typing import override

import numpy as np

# Neither import resolves where pyright runs: the `lint` group leaves out the `spliceai2_model` group, which alone
# installs torch and spliceai2.
import torch  # pyright: ignore[reportMissingImports]
from spliceai2 import model as illumina  # pyright: ignore[reportMissingImports]

from themis.services.spliceai2_model import model as model_mod


class TorchModel(model_mod.SpliceSiteModel):
    """The checkpoints on one device."""

    def __init__(self, checkpoints: Sequence[illumina.SpliceAI2], sha256: Sequence[str], device: torch.device) -> None:
        self._checkpoints = list(checkpoints)
        self._sha256 = tuple(sha256)
        self._device = device

    @property
    @override
    def checkpoint_sha256(self) -> Sequence[str]:
        return self._sha256

    @override
    def site_scores(self, encoded: np.ndarray) -> np.ndarray:
        on_gpu = self._device.type == 'cuda'
        precision = torch.autocast('cuda', dtype=torch.float16) if on_gpu else contextlib.nullcontext()
        with torch.inference_mode(), precision:
            sequence = torch.from_numpy(encoded).to(self._device).float().unsqueeze(0)
            scores = torch.stack(
                [self._site_logits(checkpoint, sequence).sigmoid() for checkpoint in self._checkpoints]
            )
            mean = scores.mean(dim=0).float()
        return mean[0].cpu().numpy()

    @staticmethod
    def _site_logits(checkpoint: illumina.SpliceAI2, sequence: torch.Tensor) -> torch.Tensor:
        # spliceai2 is unannotated and sums its heads onto a float, which is what pyright reads where the package is
        # installed; the sum is a tensor.
        return checkpoint.forward_1d(checkpoint.forward(sequence))  # pyright: ignore[reportReturnType]


def load(directory: pathlib.Path, device: str) -> TorchModel:
    """The checkpoints of `directory`, on `device`, each file's SHA-256 taken as it is read.

    Args:
        directory: Holds every file of `model.CHECKPOINT_NAMES`.
        device: `cuda` or `cpu`.

    Raises:
        OSError: A checkpoint file cannot be read.
        RuntimeError: `device` is `cuda` and no GPU is attached.
    """
    if device == 'cuda' and not torch.cuda.is_available():
        raise RuntimeError('the model is to run on cuda, and torch finds no GPU')
    checkpoints, sha256 = [], []
    for name in model_mod.CHECKPOINT_NAMES:
        path = directory / name
        with path.open('rb') as file:
            sha256.append(hashlib.file_digest(file, 'sha256').hexdigest())
        checkpoint = illumina.SpliceAI2.load_from_checkpoint(str(path), map_location='cpu')
        checkpoints.append(checkpoint.eval().float().to(device))
    return TorchModel(checkpoints, sha256, torch.device(device))
