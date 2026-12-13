"""Request preconditions the evidence interfaces hold their callers to, shared across interfaces.

They live beside the interfaces rather than inside a backend so they bind the fixture and live
adapters alike — the protos state them unconditionally. `gnomad` and `splice` need theirs most,
because for those two an absence is the evidence. gnomAD reports an id it cannot parse in the same
*success* carrying no variant as an id it does not hold, told apart only by a message, and the
precomputed SpliceAI2 scores have no row for a variant that scores below their cutoff. The checks
here refuse a malformed field before either source is asked.

Each takes the rpc's name for the message, since one function serves several rpcs.
"""

from __future__ import annotations

import re
from typing import NamedTuple

from themis.common import trailer
from themis.services.evidence import errors

# Coding accessions only: the exon table is reported in c. coordinates and the splice outcome is
# translated from the CDS, neither of which an NR_ transcript has.
_TRANSCRIPT_ACCESSION = re.compile(r'NM_\d{1,15}\.\d{1,5}')
_GENOME_BUILDS = ('GRCh38', 'GRCh37')

# ClinVar's variation accession, zero-padded to nine digits. No version suffix: a version names one
# revision of the record, and these rpcs answer about the variation as ClinVar currently holds it.
_VCV_ACCESSION = re.compile(r'VCV\d{9}')

# An HGNC id, `HGNC:nnnn`. Case-insensitive, unlike the positional id below: the reference tables key
# on the id upper-cased, so `hgnc:1100` resolves and refusing it would reject a request they answer.
# No leading zero: the tables key on the number as HGNC writes it, so `HGNC:01100` would key nothing.
_HGNC_ID = re.compile(r'HGNC:[1-9][0-9]{0,6}', re.IGNORECASE)

# A gnomAD/VCF positional id, `chrom-pos-ref-alt`, in the one spelling `Variant.Normalize` emits.
# Stricter than gnomAD, which also reads `CHR1:…:g:a` and refuses a contig that does not exist ("0",
# "23", "99") itself (measured 2026-12-11). The allele runs are unbounded here: a large indel spells
# a long id and that is a well-formed allele, not a malformed field.
#
# `M`/`MT` are in the set and are real, and gnomAD answers them.
_POSITIONAL_ID = re.compile(r'(?:chr)?(?:[1-9]|1\d|2[0-2]|MT|[XYM])-\d{1,12}-[ACGTN]+-[ACGTN]+')

# The longest positional id `Gnomad.DescribeVariant` takes: the rpc's own cap on the text one call
# sends to gnomAD, and no limit of gnomAD's, which takes the id in a POST body. No allele of gnomAD's
# short-variant callsets comes near it, and a 1 kb deletion's 1019-character id is under it. An id
# of 100 kB gnomAD answered with a 200 carrying the data of a query nobody sent (measured 2026-12-11).
_MAX_POSITIONAL_ID = 4000

# A variant SpliceAI2 is asked about: a positional id whose alleles are runs of the four bases.
# Neither Illumina's precomputed scores nor the model's service holds an allele with an N.
_SPLICEAI2_VARIANT = re.compile(r'(?:chr)?([1-9]|1\d|2[0-2]|MT|[XYM])-(\d{1,12})-([ACGT]+)-([ACGT]+)')

# The longest allele the SpliceAI2 model's service takes (themis/rpc/spliceai2_model.proto).
_MAX_SPLICEAI2_ALLELE = 10_000

# How much of a rejected id a message repeats. An error message is clipped whole to fit a gRPC
# trailer, so echoing an over-long id would push the diagnosis past the cut and lose it.
_ECHOED_ID = 80


def require_genome_build(rpc: str, genome_build: str) -> None:
    """Reject a genome build here rather than after an upstream round-trip.

    Raises:
        errors.InvalidRequestError: If `genome_build` is not one the upstreams serve.
    """
    if genome_build not in _GENOME_BUILDS:
        raise errors.InvalidRequestError(
            f'{rpc} takes genome_build {" or ".join(_GENOME_BUILDS)}; got {genome_build!r}'
        )


def require_hgnc_id(rpc: str, hgnc_id: str) -> None:
    """Hold the gene to the HGNC id the reference tables are keyed on.

    A symbol, or an id carrying padding or a leading zero, keys none of the tables — unchecked it
    comes back as "no source carries this gene", a statement about the tables rather than about the
    request that produced it. Padding is refused rather than stripped: the id is a table key, not
    text sent to an upstream, so there is nothing to clean it up for.

    An unset field is the separate message, because it is a different mistake with a different
    remedy: the caller has an id to supply and did not.

    Raises:
        errors.InvalidRequestError: If `hgnc_id` is empty, or is not an HGNC id.
    """
    if not hgnc_id:
        raise errors.InvalidRequestError(
            f'{rpc} carries no hgnc_id; the reference tables key on HGNC id, which Variant.Normalize '
            'supplies on the NormalizeResponse'
        )
    if _HGNC_ID.fullmatch(hgnc_id) is None:
        raise errors.InvalidRequestError(
            f'{rpc} takes the gene as an HGNC id ("HGNC:" and digits, without a leading zero); got {hgnc_id!r}'
        )


def require_vcv_accession(rpc: str, vcv: str) -> None:
    """Hold a ClinVar variation accession to the zero-padded form efetch resolves.

    A bare numeric UID is what forces the check: efetch takes one with a 200 carrying an empty
    `<set/>`, so unchecked it reads back as ClinVar holding no archive for a variation whose archive
    it holds — an absence manufactured out of a padding difference.

    Raises:
        errors.InvalidRequestError: If `vcv` is not `VCV` and nine digits.
    """
    if _VCV_ACCESSION.fullmatch(vcv) is None:
        raise errors.InvalidRequestError(
            f'{rpc} takes vcv as a zero-padded ClinVar variation accession, e.g. VCV000704508, as '
            f"Variant.Normalize's clinvar_variations states it; got {vcv!r}"
        )


def require_transcript(rpc: str, transcript: str) -> None:
    """Reject anything but the bare versioned RefSeq coding accession the exon-table rpcs take.

    Raises:
        errors.InvalidRequestError: If `transcript` is not one — an unversioned accession would name
            an exon structure the caller cannot reproduce, and an Ensembl one has no RefSeq record.
    """
    if _TRANSCRIPT_ACCESSION.fullmatch(transcript) is None:
        raise errors.InvalidRequestError(
            f'{rpc} takes a versioned RefSeq coding transcript accession, e.g. NM_001042492.3; got {transcript!r}'
        )


def require_positional_id(rpc: str, field: str, variant: str) -> None:
    """Hold a `chrom-pos-ref-alt` field to that shape, and to the length `Gnomad.DescribeVariant` takes.

    gnomAD answers a malformed id with a *success* carrying a null variant, as it answers an id it
    does not hold, and only the message beside it tells the two apart (`upstreams.gnomad`). For
    `Gnomad` the absence IS the evidence (PRODUCT §6: rarity), so a typo read as one would be scored
    as a finding about the variant. The shape check keeps a caller's mistake from resting on the
    wording of that message.

    Length is judged apart from shape and says so, because the two are different faults with
    different remedies: a well-formed id of a large indel is `Variant.Normalize`'s own output, and
    reporting it as the wrong *kind* of identifier sends the caller to look for a typo that is not
    there.

    Raises:
        errors.InvalidRequestError: If `variant` is not `chrom-pos-ref-alt`, or is longer than
            `_MAX_POSITIONAL_ID` characters.
    """
    echoed = trailer.clipped(variant, _ECHOED_ID)
    if _POSITIONAL_ID.fullmatch(variant) is None:
        raise errors.InvalidRequestError(
            f'{rpc} takes {field} as a gnomAD-style chrom-pos-ref-alt id, e.g. 17-31232881-G-C; got {echoed!r}'
        )
    if len(variant) > _MAX_POSITIONAL_ID:
        raise errors.InvalidRequestError(
            f'{rpc} takes {field} as an id of at most {_MAX_POSITIONAL_ID} characters, and this is a '
            f'well-formed id of {len(variant)} characters ({echoed!r}). The allele is a multi-kilobase indel, '
            'and gnomAD holds an allele that size in its structural-variant release rather than in the '
            'short-variant callsets these frequencies come from.'
        )


class SpliceAi2Variant(NamedTuple):
    """A variant as `PredictSpliceAi2` takes it, with its chromosome named one way.

    Attributes:
        chromosome: `chr1` to `chr22`, `chrX`, `chrY` or `chrM`, whichever of its names the request used.
        pos: The position of the first base of `ref`, counted from 1.
        ref: The reference allele, as the request wrote it.
        alt: The alternate allele, as the request wrote it.
    """

    chromosome: str
    pos: int
    ref: str
    alt: str


def require_spliceai2_variant(rpc: str, field: str, variant: str) -> SpliceAi2Variant:
    """Hold a variant to the form SpliceAI2 scores: `chrom-pos-ref-alt`, with bounded alleles of the four bases.

    A variant the precomputed scores hold no row for is answered as scoring below their cutoff where
    its position is covered, so an id that is not one would otherwise be read as a low score.

    Returns:
        The variant's four parts.

    Raises:
        errors.InvalidRequestError: If `variant` is not `chrom-pos-ref-alt` with alleles of A, C, G and T,
            an allele is longer than the model's service takes, or the two alleles are the same, which
            is no variant.
    """
    echoed = trailer.clipped(variant, _ECHOED_ID)
    match = _SPLICEAI2_VARIANT.fullmatch(variant)
    if match is None:
        raise errors.InvalidRequestError(
            f'{rpc} takes {field} as a GRCh38 chrom-pos-ref-alt id whose alleles hold only A, C, G and T, '
            f'e.g. 17-31232881-G-C; got {echoed!r}'
        )
    name, pos, ref, alt = match.groups()
    longest = max(len(ref), len(alt))
    if longest > _MAX_SPLICEAI2_ALLELE:
        raise errors.InvalidRequestError(
            f'{rpc} takes alleles of at most {_MAX_SPLICEAI2_ALLELE:,} bases, and {field} has one of '
            f'{longest:,} ({echoed!r})'
        )
    if ref == alt:
        raise errors.InvalidRequestError(
            f'{rpc} takes a variant, whose alternate allele differs from its reference allele; got {echoed!r}'
        )
    return SpliceAi2Variant(chromosome=f'chr{"M" if name == "MT" else name}', pos=int(pos), ref=ref, alt=alt)


def require_cds_range(rpc: str, start: int, end: int) -> None:
    """Hold a c. span to two coordinates in transcript order.

    Plain integer order *is* transcript order across the two representable regions: every 5'UTR
    coordinate is negative and every CDS one positive, so c.-20 < c.-1 < c.1 sorts as written.

    Raises:
        errors.InvalidRequestError: If either endpoint is 0 — c. numbering has none, so this is where
            an unset field is caught — or if the range descends.
    """
    for name, position in (('cds_start', start), ('cds_end', end)):
        if position == 0:
            raise errors.InvalidRequestError(
                f"{rpc} takes {name} as a c. coordinate (negative = 5'UTR), and c. numbering has no 0; "
                'an unset field arrives as one'
            )
    if end < start:
        raise errors.InvalidRequestError(
            f'{rpc} takes cds_start..cds_end in transcript order; got c.{start} to c.{end}'
        )


def require_gene(rpc: str, gene: str, *, purpose: str, context: str = '') -> str:
    """The HGNC symbol an rpc scopes its query by, stripped so no upstream is sent the padding.

    Raises:
        errors.InvalidRequestError: If it is empty.
    """
    stripped = gene.strip()
    if not stripped:
        detail = f'{rpc} takes an HGNC symbol {purpose}; got an empty gene'
        raise errors.InvalidRequestError(f'{detail} {context}' if context else detail)
    return stripped
