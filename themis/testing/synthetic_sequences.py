"""The sequences of the synthetic RefSeq release, generated from a fixed seed rather than committed.

`reference_release` builds its store from inputs in `synthetic_release/`. The ones that carry sequence (the
chromosome, the transcript and protein sets, the alignments with their read sequences, and the historical GenBank
record) are written here at build time, so no test file commits a nucleotide run. The rest of the release is
committed beside them and names only coordinates.

The chromosome is 3,200 seeded random bases with four genes written over it, GT-AG splice sites at their introns,
each CDS of random codons with no internal stop. Two have each transcript's exons spliced from it:

- TSTFWD, plus strand: `NM_900001.2`, exons g.301-360, g.501-590 and g.801-920, a 30-base 5' UTR and a 67-codon CDS
  whose codon 5 is AAA (Lys) and codon 6 GAG (Glu). `NM_900001.1` is the same transcript with its first exon
  starting ten bases later.
- TSTREV, minus strand: `NM_900002.1`, exons g.2901-2950 (wholly 5' UTR), g.2601-2700 and g.2301-2420, a 60-base
  5' UTR and a 61-codon CDS.

Two more genes align to it with gaps, as a record that differs from the genome does. Each has a 130-base transcript:
a 20-base 5' UTR (n.1-20), a 30-codon CDS (n.21-110, c.1-90) and a 20-base 3' UTR. Read 5' to 3' on the transcript,
both align alike, the genome-only bases (`D`) of each gap left as drawn:

- exon 1, n.1-50: n.1-10 aligned (wholly UTR), 4 genome-only bases, n.11-25 aligned (c.1-5 the CDS part), n.26-27
  (c.6-7) on the transcript alone (`I`), n.28-50 aligned (c.8-30);
- exon 2, n.51-130: n.51-90 aligned (c.31-70), 3 genome-only bases, n.91-130 aligned (c.71-90 then UTR).

TSTGAPF (`NM_900011.1`, plus strand) lies at exons g.1001-1052 and g.1101-1183, so n.11 is g.1015, n.28 g.1030,
n.51 g.1101 and n.91 g.1144. TSTGAPR (`NM_900012.1`, minus strand) lies at exons g.1701-1752 and g.1501-1583, read
downward, so n.1 is g.1752, n.11 g.1738, n.28 g.1723, n.51 g.1583 and n.91 g.1540.

The draws run in a fixed order from one seed, so every base is the same on every run; a test may name one.
"""

from __future__ import annotations

import dataclasses
import itertools
import pathlib
import random

_SEED = 20261119
CHROMOSOME = 'NC_000099.1'
_LENGTH = 3200
_STOPS = frozenset({'TAA', 'TAG', 'TGA'})
_CODE = dict(
    zip(
        (''.join(c) for c in itertools.product('TCAG', repeat=3)),
        'FFLLSSSSYY**CC*WLLLLPPPPHHQQRRRRIIIMTTTTNNKKSSRRVVVVAAAADDEEGGGG',
        strict=True,
    )
)
_FWD_EXONS = ((301, 360), (501, 590), (801, 920))
_FWD_OLD_EXONS = ((311, 360), (501, 590), (801, 920))
_REV_EXONS = ((2901, 2950), (2601, 2700), (2301, 2420))  # transcript order, highest coordinate first
# Each gapped exon's cigar in transcript orientation, `=` aligned, `I` transcript-only, `D` genome-only.
_GAPPED_CIGARS = (((10, '='), (4, 'D'), (15, '='), (2, 'I'), (23, '=')), ((40, '='), (3, 'D'), (40, '=')))
_GAP_FWD_EXONS = ((1001, 1052), (1101, 1183))
_GAP_REV_EXONS = ((1701, 1752), (1501, 1583))  # transcript order, highest coordinate first


@dataclasses.dataclass(frozen=True)
class _Sequences:
    genome: str
    fwd: str  # NM_900001.2
    fwd_old: str  # NM_900001.1
    rev: str  # NM_900002.1
    fwd_protein: str
    rev_protein: str
    gap: str  # NM_900011.1 and NM_900012.1 alike
    gap_protein: str


def _reverse_complement(sequence: str) -> str:
    return sequence.translate(str.maketrans('ACGT', 'TGCA'))[::-1]


def _cds(rng: random.Random, codons: int, fixed: dict[int, str]) -> str:
    """ATG, random codons that are neither a stop nor ATG, then TAA; `fixed` overrides codons by 1-based number."""
    drawn = ['ATG']
    while len(drawn) < codons - 1:
        codon = ''.join(rng.choice('ACGT') for _ in range(3))
        if codon not in _STOPS and codon != 'ATG':
            drawn.append(codon)
    for number, codon in fixed.items():
        drawn[number - 1] = codon
    drawn.append('TAA')
    return ''.join(drawn)


def _utr(rng: random.Random, length: int) -> str:
    return ''.join(rng.choice('ACGT') for _ in range(length)).replace('ATG', 'ACG')


def _translate(cds: str) -> str:
    return ''.join(_CODE[cds[i : i + 3]] for i in range(0, len(cds), 3)).rstrip('*')


def _write_exons(genome: list[str], exons: tuple[tuple[int, int], ...], transcript: str, *, minus: bool) -> None:
    offset = 0
    for start, end in exons:
        piece = transcript[offset : offset + end - start + 1]
        genome[start - 1 : end] = list(_reverse_complement(piece) if minus else piece)
        offset += end - start + 1


def _gapped_genomic(exons: tuple[tuple[int, int], ...], *, minus: bool) -> list[int | None]:
    """The genomic base each transcript base aligns to, in transcript order; `None` for one the genome lacks."""
    aligned: list[int | None] = []
    for (start, end), cigar in zip(exons, _GAPPED_CIGARS, strict=True):
        position, step = (end, -1) if minus else (start, 1)
        for n, op in cigar:
            for _ in range(n):
                if op in '=I':
                    aligned.append(position if op == '=' else None)
                if op in '=D':
                    position += step
        if position != (start - 1 if minus else end + 1):
            raise ValueError(f'a gapped cigar does not consume exon g.{start}-{end}')
    return aligned


def _write_gapped(genome: list[str], exons: tuple[tuple[int, int], ...], transcript: str, *, minus: bool) -> None:
    for base, position in zip(transcript, _gapped_genomic(exons, minus=minus), strict=True):
        if position is not None:
            genome[position - 1] = _reverse_complement(base) if minus else base


def _splice_sites(genome: list[str], exons: tuple[tuple[int, int], ...], *, minus: bool) -> None:
    """GT-AG at each intron, `exons` in transcript order."""
    if minus:
        for start, _ in exons[:-1]:
            genome[start - 3 : start - 1] = list('AC')
        for _, end in exons[1:]:
            genome[end : end + 2] = list('CT')
    else:
        for _, end in exons[:-1]:
            genome[end : end + 2] = list('GT')
        for start, _ in exons[1:]:
            genome[start - 3 : start - 1] = list('AG')


def _generate() -> _Sequences:
    rng = random.Random(_SEED)  # noqa: S311 — invented test data, not a secret
    genome = [rng.choice('ACGT') for _ in range(_LENGTH)]

    fwd_cds = _cds(rng, 67, {5: 'AAA', 6: 'GAG'})
    fwd = _utr(rng, 30) + fwd_cds + _utr(rng, 39)
    _write_exons(genome, _FWD_EXONS, fwd, minus=False)
    _splice_sites(genome, _FWD_EXONS, minus=False)

    rev_cds = _cds(rng, 61, {})
    rev = _utr(rng, 50) + _utr(rng, 10) + rev_cds + _utr(rng, 27)
    _write_exons(genome, _REV_EXONS, rev, minus=True)
    _splice_sites(genome, _REV_EXONS, minus=True)

    gap_cds = _cds(rng, 30, {})
    gap = _utr(rng, 20) + gap_cds + _utr(rng, 20)
    for exons, minus in ((_GAP_FWD_EXONS, False), (_GAP_REV_EXONS, True)):
        _write_gapped(genome, exons, gap, minus=minus)
        _splice_sites(genome, exons, minus=minus)

    sequences = _Sequences(
        genome=''.join(genome),
        fwd=fwd,
        fwd_old=fwd[10:],
        rev=rev,
        fwd_protein=_translate(fwd_cds),
        rev_protein=_translate(rev_cds),
        gap=gap,
        gap_protein=_translate(gap_cds),
    )
    _check(sequences)
    return sequences


def _check(sequences: _Sequences) -> None:
    """Raises `ValueError` unless each transcript splices from the chromosome and each CDS reads through."""
    genome = sequences.genome
    spliced = {
        'NM_900001.2': (''.join(genome[s - 1 : e] for s, e in _FWD_EXONS), sequences.fwd),
        'NM_900001.1': (''.join(genome[s - 1 : e] for s, e in _FWD_OLD_EXONS), sequences.fwd_old),
        'NM_900002.1': (''.join(_reverse_complement(genome[s - 1 : e]) for s, e in _REV_EXONS), sequences.rev),
    }
    for accession, exons, minus in (('NM_900011.1', _GAP_FWD_EXONS, False), ('NM_900012.1', _GAP_REV_EXONS, True)):
        aligned = zip(sequences.gap, _gapped_genomic(exons, minus=minus), strict=True)
        from_genome = ''.join(
            base if g is None else _reverse_complement(genome[g - 1]) if minus else genome[g - 1] for base, g in aligned
        )
        spliced[accession] = (from_genome, sequences.gap)
    for accession, (from_genome, transcript) in spliced.items():
        if from_genome != transcript:
            raise ValueError(f'{accession} does not splice from the synthetic chromosome')
    if any('*' in protein for protein in (sequences.fwd_protein, sequences.rev_protein, sequences.gap_protein)):
        raise ValueError('a synthetic CDS has an internal stop')


def _wrapped(sequence: str, width: int = 70) -> str:
    return '\n'.join(sequence[i : i + width] for i in range(0, len(sequence), width))


def _sam_row(accession: str, exons: tuple[tuple[int, int], ...], transcript: str, *, minus: bool) -> str:
    ordered = sorted(exons)
    cigar = []
    for k, (start, end) in enumerate(ordered):
        if k:
            cigar.append(f'{start - ordered[k - 1][1] - 1}N')
        cigar.append(f'{end - start + 1}=')
    read = _reverse_complement(transcript) if minus else transcript
    return (
        f'{accession}\t{16 if minus else 0}\t{CHROMOSOME}\t{ordered[0][0]}\t255\t{"".join(cigar)}\t*\t0\t0\t{read}\t*'
    )


def _gapped_sam_row(accession: str, exons: tuple[tuple[int, int], ...], transcript: str, *, minus: bool) -> str:
    """Its alignment, the cigar written left to right on the genome as a BAM states it."""
    in_genome_order = sorted(zip(exons, _GAPPED_CIGARS, strict=True), key=lambda exon_cigar: exon_cigar[0][0])
    cigar = []
    for k, ((start, _), ops) in enumerate(in_genome_order):
        if k:
            cigar.append(f'{start - in_genome_order[k - 1][0][1] - 1}N')
        cigar.extend(f'{n}{op}' for n, op in (reversed(ops) if minus else ops))
    read = _reverse_complement(transcript) if minus else transcript
    first = in_genome_order[0][0][0]
    return f'{accession}\t{16 if minus else 0}\t{CHROMOSOME}\t{first}\t255\t{"".join(cigar)}\t*\t0\t0\t{read}\t*'


def _genbank_with_origin(sequences: _Sequences) -> str:
    """The historical shard's GenBank record of `NM_900001.1`, which carries its sequence and translation."""
    lines = [
        f'LOCUS       NM_900001  {len(sequences.fwd_old)} bp    mRNA    linear   PRI 01-JAN-2000',
        'DEFINITION  synthetic test transcript.',
        'ACCESSION   NM_900001',
        'VERSION     NM_900001.1',
        'FEATURES             Location/Qualifiers',
        '     CDS             21..221',
        '                     /codon_start=1',
        '                     /protein_id="NP_900001.1"',
        f'                     /translation="{sequences.fwd_protein}"',
        'ORIGIN',
    ]
    for i in range(0, len(sequences.fwd_old), 60):
        chunk = sequences.fwd_old[i : i + 60].lower()
        lines.append(f'{i + 1:>9} ' + ' '.join(chunk[j : j + 10] for j in range(0, len(chunk), 10)))
    lines.append('//')
    return '\n'.join(lines) + '\n'


def write(into: pathlib.Path) -> None:
    """Write the sequence-bearing inputs into `into`, named as `reference_release` reads them."""
    sequences = _generate()
    header = f'@HD\tVN:1.6\tSO:coordinate\n@SQ\tSN:{CHROMOSOME}\tLN:{_LENGTH}\n'
    files = {
        'genome.fna': f'>{CHROMOSOME} synthetic test chromosome, invented sequence\n{_wrapped(sequences.genome)}\n',
        'rna.fna': (
            f'>NM_900001.2 synthetic TSTFWD mRNA\n{_wrapped(sequences.fwd)}\n'
            f'>NM_900002.1 synthetic TSTREV mRNA\n{_wrapped(sequences.rev)}\n'
            f'>NM_900011.1 synthetic TSTGAPF mRNA\n{_wrapped(sequences.gap)}\n'
            f'>NM_900012.1 synthetic TSTGAPR mRNA\n{_wrapped(sequences.gap)}\n'
        ),
        'protein.faa': (
            f'>NP_900001.2 synthetic TSTFWD protein\n{_wrapped(sequences.fwd_protein)}\n'
            f'>NP_900002.1 synthetic TSTREV protein\n{_wrapped(sequences.rev_protein)}\n'
            f'>NP_900011.1 synthetic TSTGAPF protein\n{_wrapped(sequences.gap_protein)}\n'
            f'>NP_900012.1 synthetic TSTGAPR protein\n{_wrapped(sequences.gap_protein)}\n'
        ),
        'alignments.sam': (
            header
            + _sam_row('NM_900001.2', _FWD_EXONS, sequences.fwd, minus=False)
            + '\n'
            + _gapped_sam_row('NM_900011.1', _GAP_FWD_EXONS, sequences.gap, minus=False)
            + '\n'
            + _gapped_sam_row('NM_900012.1', _GAP_REV_EXONS, sequences.gap, minus=True)
            + '\n'
            + _sam_row('NM_900002.1', _REV_EXONS, sequences.rev, minus=True)
            + '\n'
        ),
        'historical-alignments.sam': (
            header + _sam_row('NM_900001.1', _FWD_OLD_EXONS, sequences.fwd_old, minus=False) + '\n'
        ),
        'historical.gbff': _genbank_with_origin(sequences),
    }
    for name, text in files.items():
        (into / name).write_text(text, 'utf-8')
