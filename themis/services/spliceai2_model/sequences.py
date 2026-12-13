"""The model's input for a variant, built from the reference as Illumina's `spliceai2` release 2.0 builds it.

The rules are those of `spliceai2.dataset.VariantDataset` and its `_one_hot_encode`:

- The model reads 196,608 bases with the variant's position at index 98,304. For a variant whose reference
  allele is longer than its alternate allele the read is longer by the difference, so that the sequence with
  the alternate allele still fills the model's input.
- The bases are upper-cased, and the request's reference allele has to be what they hold at the position.
- The sequence with the alternate allele is the same bases with the reference allele replaced, cut to the
  model's input at its end.
- A letter other than A, C, G and T is encoded as an A.
- The minus strand is the reverse complement of the encoded sequence. So a letter that was encoded as an A
  is read as a T there.
"""

from __future__ import annotations

import numpy as np

from themis.common import trailer
from themis.services.spliceai2_model import backend
from themis.services.spliceai2_model import model as model_mod

# The index of the variant's position in the model's input.
_VARIANT_INDEX = model_mod.INPUT_LENGTH // 2
# The row of an encoded sequence that says the assembly is GRCh38.
_GRCH38_ROW = 4
# How much of the reference a mismatch's message repeats.
_SHOWN_BASES = 64


def _row_of_each_byte() -> np.ndarray:
    """Each byte's row: A, and every letter that is no base, in row 0."""
    rows = np.zeros(256, dtype=np.intp)
    rows[ord('C')], rows[ord('G')], rows[ord('T')] = 1, 2, 3
    rows.flags.writeable = False
    return rows


_ROW_OF_BYTE = _row_of_each_byte()


def window(position: int, reference_allele: str, alternate_allele: str) -> tuple[int, int]:
    """Where the bases lie that the model reads around a variant.

    Args:
        position: The position of the reference allele's first base, counted from 1.
        reference_allele: The reference allele.
        alternate_allele: The alternate allele.

    Returns:
        The first base's index on the chromosome, counted from 0 and negative where the model would read
        from before the chromosome's start, and the number of bases.
    """
    deleted = max(0, len(reference_allele) - len(alternate_allele))
    return (position - 1) - _VARIANT_INDEX, model_mod.INPUT_LENGTH + deleted


def with_each_allele(bases: str, reference_allele: str, alternate_allele: str) -> tuple[str, str]:
    """The model's sequence with the reference allele and with the alternate allele.

    Args:
        bases: The reference's letters over `window` of the variant, in the case the file holds them.
        reference_allele: The reference allele, in upper case.
        alternate_allele: The alternate allele, in upper case.

    Returns:
        The two sequences, each of the model's input length, in upper case.

    Raises:
        backend.ReferenceAlleleMismatchError: The reference holds other bases at the variant's position.
    """
    bases = bases.upper()
    held = bases[_VARIANT_INDEX:][: len(reference_allele)]
    if held != reference_allele:
        raise backend.ReferenceAlleleMismatchError(
            f'the reference sequence holds {trailer.clipped(held, _SHOWN_BASES)} at the position, '
            'which is not the reference allele'
        )
    with_alternate = bases[:_VARIANT_INDEX] + alternate_allele + bases[_VARIANT_INDEX + len(reference_allele) :]
    return bases[: model_mod.INPUT_LENGTH], with_alternate[: model_mod.INPUT_LENGTH]


def encoded(sequence: str, strand: int) -> np.ndarray:
    """A sequence as the model takes it, in the direction the strand is read.

    Args:
        sequence: Upper-case letters along the forward strand.
        strand: +1 or -1.

    Returns:
        `model.CHANNELS` rows of one unsigned byte per letter: a 1 in the letter's row and in the row of
        the assembly, and 0 elsewhere.
    """
    letters = np.frombuffer(sequence.encode('ascii'), dtype=np.uint8)
    rows = np.zeros((model_mod.CHANNELS, len(letters)), dtype=np.uint8)
    rows[_ROW_OF_BYTE[letters], np.arange(len(letters))] = 1
    rows[_GRCH38_ROW] = 1
    if strand == -1:
        # The four base rows in reverse order are their complements: A and T swap, and C and G.
        rows[:4] = rows[:4][::-1, ::-1].copy()
    return rows
