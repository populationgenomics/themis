"""The model as the rest of the live backend sees it: one encoded sequence in, a score per position out.

The live backend builds the model's input and reads its output in modules that need no torch, and calls
the model through `SpliceSiteModel`. `torch_model.py` implements it over Illumina's checkpoints, and a
test implements it over something it can state the scores of.

The lengths are those of Illumina's `spliceai2` release 2.0: its scoring reads 196,608 bases, and the
checkpoints crop 131,072 of them, which leaves the middle 65,536 scored.
"""

from __future__ import annotations

import abc
from collections.abc import Sequence

import numpy as np

# Illumina's release of the model: the release of the `spliceai2` package pyproject pins, and of the checkpoints
# the image holds.
MODEL_VERSION = '2.0'

# The checkpoint files, by the names the image's build gives them in `__main__.WEIGHTS_DIRECTORY`.
CHECKPOINT_NAMES = ('model-01.ckpt', 'model-02.ckpt')

# How many bases the model reads, the variant's position at index `INPUT_LENGTH // 2`.
INPUT_LENGTH = 196_608
# How many positions it scores: the middle of what it reads.
SCORED_LENGTH = 65_536
# The rows of an encoded sequence: one for each base, then one for each assembly the model was trained on.
CHANNELS = 14


class SpliceSiteModel(abc.ABC):
    """The mean over Illumina's checkpoints of each position's use as a splice donor and as a splice acceptor."""

    @property
    @abc.abstractmethod
    def checkpoint_sha256(self) -> Sequence[str]:
        """The SHA-256 of each checkpoint file the scores are the mean over, in lower-case hexadecimal."""

    @abc.abstractmethod
    def site_scores(self, encoded: np.ndarray) -> np.ndarray:
        """Score one sequence. It blocks for as long as a pass of the model takes.

        Args:
            encoded: The sequence as `sequences.encoded` builds it: `CHANNELS` rows of `INPUT_LENGTH`
                unsigned bytes, in the direction the scored strand is read.

        Returns:
            Two rows of `SCORED_LENGTH` 32-bit floats between 0 and 1, the donor scores and the acceptor
            scores. Column `i` is the position at column `i + (INPUT_LENGTH - SCORED_LENGTH) // 2` of
            `encoded`.
        """
