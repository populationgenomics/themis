"""Which of a gene's transcripts a paper's mentions of the gene fit, in the paper's own numbering.

A variant named against a gene symbol does not say which transcript the paper numbered against. Each transcript is a
hypothesis the paper's mentions can test: a stated base or residue holds on it or not. One mention fitting one
transcript proves little (an exonic substitution passes on an arbitrary transcript a good share of the time), but
the chance that a wrong transcript fits falls with every further mention it holds, so every version the stores hold
is tried.

Where the mentions single transcripts out, every mention of the gene gains its change moved onto each of them, so
which of them the choice takes does not depend on which the agent happened to write.

Only candidates without a numbering rewrite are tried: an offset or a legacy-numbering rewrite is the agent's
answer to the question this asks of the printed numbering.

Where the mentions single nothing out, `spread` places each change on every current transcript of its gene instead,
and the validation step's anchor order chooses among the placements.
"""

from __future__ import annotations

import collections
import dataclasses
from collections.abc import Callable, Iterable, Sequence

import weaver

from themis.litcache import variant_reference
from themis.litcache.models import variants_pb2

# The rewrites that renumber a printed change; a candidate made with one is not the paper's own numbering.
NUMBERING_REWRITES = frozenset({variants_pb2.REWRITE_KIND_NUMBERING})
# The rewrites only the validation step makes.
DERIVED_REWRITES = frozenset(
    {
        variants_pb2.REWRITE_KIND_TRANSCRIPT_FIT,
        variants_pb2.REWRITE_KIND_VERSION_UPDATE,
        variants_pb2.REWRITE_KIND_TRANSCRIPT_SPREAD,
        variants_pb2.REWRITE_KIND_PRINTED_PARTNER,
    }
)
# Mentions that must hold on every transcript singled out, counting only those holding on some transcript of the gene:
# one holding on none (a misprint, say) says nothing of which the paper numbered against.
_MIN_CHECKABLE = 3


@dataclasses.dataclass(frozen=True)
class _Sequence:
    transcript: str
    protein: str | None


@dataclasses.dataclass(frozen=True)
class Fit:
    """Which transcripts a mention set's genes fit.

    Attributes:
        fitted: Parallel to the mention set's mentions, the transcripts in `transcripts`, and their proteins: a
            transcript singled out at several versions counts at the one named there, so which version the agent
            wrote does not decide the choice.
        transcripts: Parallel to the mention set's mentions, the transcripts singled out, one version of each: its
            MANE version where that is singled out, else its newest singled out; MANE first, then RefSeq, then by
            accession.
    """

    fitted: list[frozenset[str]]
    transcripts: list[tuple[str, ...]]


def _accession(candidate: variants_pb2.Candidate) -> str:
    return candidate.hgvs.partition(':')[0]


def _sources(candidates: Iterable[variants_pb2.Candidate]) -> list[tuple[variants_pb2.Candidate, str, str]]:
    """The agent's c. and p. changes in the paper's numbering: each as candidate, coordinate type, part after ':'."""
    found = []
    for candidate in candidates:
        if any(r.kind in NUMBERING_REWRITES or r.kind in DERIVED_REWRITES for r in candidate.rewrites):
            continue
        try:
            kind = weaver.parse(candidate.hgvs).coordinate_type
        except weaver.HGVSError:
            continue
        if kind in ('c', 'p'):
            found.append((candidate, kind, candidate.hgvs.partition(':')[2]))
    return found


def moved(target: str | None, change: str) -> str | None:
    """A change moved onto `target`, in weaver's spelling so two readings' spellings name it alike; None if none."""
    if target is None:
        return None
    try:
        return weaver.parse(f'{target}:{change}').format()
    except weaver.HGVSError:
        return None


def _changes(mention: variants_pb2.Mention) -> list[tuple[str, str]]:
    """The mention's c. and p. changes in the paper's numbering, each as its coordinate type and the part after ':'."""
    return list(dict.fromkeys((kind, change) for _, kind, change in _sources(mention.candidates)))


def _sequences(gene: str, references: variant_reference.References) -> list[_Sequence]:
    """Every version the stores hold of every current transcript of the gene, with the protein each encodes."""
    found = []
    for t in references.transcripts(gene):
        base = t.accession.partition('.')[0]
        for transcript in references.held_versions(base) or [t.accession]:
            found.append(_Sequence(transcript, references.protein_of(transcript)))
    return list(dict.fromkeys(found))


def _outcome(
    changes: Iterable[tuple[str, str]], sequence: _Sequence, check: Callable[[str], variants_pb2.Outcome.ValueType]
) -> str:
    """'holds' if a change validates on the sequence, 'fails' if one is contradicted and none holds, else 'silent'."""
    contradicted = False
    for kind, change in changes:
        on = sequence.transcript if kind == 'c' else sequence.protein
        if on is None:
            continue
        outcome = check(f'{on}:{change}')
        if outcome == variants_pb2.OUTCOME_VALIDATED:
            return 'holds'
        contradicted |= outcome == variants_pb2.OUTCOME_REFERENCE_DISAGREES
    return 'fails' if contradicted else 'silent'


def _single_out(
    sequences: Sequence[_Sequence], outcomes: dict[tuple[int, str], str], indices: Sequence[int]
) -> list[_Sequence]:
    """The sequences holding every checkable mention, of at least `_MIN_CHECKABLE`, while another fails one."""
    checkable = [i for i in indices if any(outcomes[i, s.transcript] == 'holds' for s in sequences)]
    if len(checkable) < _MIN_CHECKABLE:
        return []
    fitted = [s for s in sequences if all(outcomes[i, s.transcript] == 'holds' for i in checkable)]
    others = [s for s in sequences if s not in fitted]
    if not fitted or not any(outcomes[i, s.transcript] == 'fails' for s in others for i in checkable):
        return []
    return fitted


def _preference(sequence: _Sequence, references: variant_reference.References) -> tuple[bool, bool, str, int]:
    """MANE first, then RefSeq, then the newest version."""
    base, _, version = sequence.transcript.partition('.')
    return (not references.is_mane(sequence.transcript), base.startswith('ENS'), base, -int(version or 0))


def fit(mention_set: variants_pb2.MentionSet, references: variant_reference.References) -> Fit:
    """Fit each gene's transcripts to the paper's human mentions of the gene.

    Candidates the validation step derived are not tried: they repeat a change the agent wrote.

    Args:
        mention_set: What the extraction step recorded.
        references: The reference stores.

    Returns:
        Per mention, the transcripts and proteins its gene's mentions single out, and one version of each transcript.
    """
    checked: dict[str, variants_pb2.Outcome.ValueType] = {}

    def check(expression: str) -> variants_pb2.Outcome.ValueType:
        if expression not in checked:
            checked[expression] = references.check(expression).outcome
        return checked[expression]

    by_gene: dict[str, list[int]] = collections.defaultdict(list)
    for index, mention in enumerate(mention_set.mentions):
        if not mention.HasField('gene') or mention.known_species != variants_pb2.SPECIES_HUMAN:
            continue
        gene = references.current_symbol(mention.gene)
        if gene is not None:
            by_gene[gene].append(index)
    fitted: list[frozenset[str]] = [frozenset() for _ in mention_set.mentions]
    transcripts: list[tuple[str, ...]] = [() for _ in mention_set.mentions]
    for gene, indices in by_gene.items():
        changes = {i: _changes(mention_set.mentions[i]) for i in indices}
        sequences = _sequences(gene, references)
        outcomes = {(i, s.transcript): _outcome(changes[i], s, check) for s in sequences for i in indices}
        singled = sorted(_single_out(sequences, outcomes, indices), key=lambda s: _preference(s, references))
        # `singled` is sorted MANE first, then newest version first within an accession: per base, the MANE version
        # where one is singled out, else the newest.
        newest = tuple(dict.fromkeys(s.transcript.partition('.')[0] for s in singled))
        chosen = tuple(next(s.transcript for s in singled if s.transcript.startswith(f'{b}.')) for b in newest)
        accessions = frozenset(
            a for s in singled if s.transcript in chosen for a in (s.transcript, s.protein) if a is not None
        )
        for i in indices:
            fitted[i] = accessions
            transcripts[i] = chosen
    return Fit(fitted, transcripts)


def complete(
    mention_set: variants_pb2.MentionSet, result: Fit, references: variant_reference.References
) -> variants_pb2.MentionSet:
    """The mention set with each mention's changes moved onto every transcript its gene's mentions single out.

    One candidate per change in the paper's own numbering and transcript singled out: on the transcript (a c. change)
    or its protein (a p. change), each marked with a transcript-fit rewrite, unless the mention already holds it. A
    mention gains none on a transcript it dismissed, nor on its protein, nor on a protein it dismissed.

    Args:
        mention_set: The agent's candidates, perhaps with others derived from them, but none moved by a fit.
        result: The fit of the agent's candidates.
        references: The reference stores.

    Returns:
        A completed copy; the candidates it had keep their order and come first.
    """
    out = variants_pb2.MentionSet()
    out.CopyFrom(mention_set)
    for mention, transcripts in zip(out.mentions, result.transcripts, strict=True):
        sources = _sources(list(mention.candidates))
        held = {c.hgvs for c in mention.candidates}
        dismissed = {d.accession.strip().partition('.')[0] for d in mention.dismissed_accessions}
        for transcript in transcripts:
            if transcript.partition('.')[0] in dismissed:
                continue
            protein = references.protein_of(transcript)
            for source, kind, change in sources:
                target = transcript if kind == 'c' else protein
                hgvs = moved(target, change)
                if hgvs is None or hgvs in held or (target or '').partition('.')[0] in dismissed:
                    continue
                held.add(hgvs)
                added = mention.candidates.add(hgvs=hgvs, rewrites=source.rewrites)
                added.rewrites.add(
                    kind=variants_pb2.REWRITE_KIND_TRANSCRIPT_FIT,
                    note=(
                        f"moved from {_accession(source)} to {target}, which the paper's mentions of {mention.gene} fit"
                    ),
                    source=source.hgvs,
                )
    return out


def spread(
    mention_set: variants_pb2.MentionSet, result: Fit, references: variant_reference.References
) -> variants_pb2.MentionSet:
    """The mention set with each change moved onto every current transcript of its gene, where no fit singles one out.

    Which transcripts the agent wrote a bare change on varies from one reading to the next; placing it on all of them
    leaves the choice to the anchor rank alone, so MANE's is taken where the change holds there; a change holding only
    on other transcripts is not chosen on one alone, since a single base holds on some transcript by chance.

    A mention the agent renumbered is not placed: it prints a numbering that is no transcript's. Nor is a change placed
    on another version of an accession the agent wrote at a held version: `variant_versions.update` compared the two
    around the change and has answered. An accession written without a version, or at one not held, is never
    compared, so its other versions are placed.

    Args:
        mention_set: The agent's candidates, perhaps completed by `complete`.
        result: The fit of the agent's candidates.
        references: The reference stores.

    Returns:
        A copy with the added candidates after those it had, each marked with a transcript-spread rewrite.
    """
    out = variants_pb2.MentionSet()
    out.CopyFrom(mention_set)
    for mention, fitted in zip(out.mentions, result.fitted, strict=True):
        if fitted or not mention.HasField('gene') or mention.known_species != variants_pb2.SPECIES_HUMAN:
            continue
        if any(r.kind in NUMBERING_REWRITES for c in mention.candidates for r in c.rewrites):
            continue
        gene = references.current_symbol(mention.gene)
        if gene is None:
            continue
        sources = _sources(list(mention.candidates))
        held = {c.hgvs for c in mention.candidates}
        written = {
            _accession(c).partition('.')[0]
            for c in mention.candidates
            if _accession(c) in references.held_versions(_accession(c))
        }
        for transcript in references.transcripts(gene):
            for source, kind, change in sources:
                target = transcript.accession if kind == 'c' else transcript.protein
                if target is None or target.partition('.')[0] in written:
                    continue
                hgvs = moved(target, change)
                if hgvs is None or hgvs in held:
                    continue
                held.add(hgvs)
                added = mention.candidates.add(hgvs=hgvs, rewrites=source.rewrites)
                added.rewrites.add(
                    kind=variants_pb2.REWRITE_KIND_TRANSCRIPT_SPREAD,
                    note=f'moved from {_accession(source)} to {target}, a current transcript of {gene}',
                    source=source.hgvs,
                )
    return out


def placed(candidate: variants_pb2.Candidate) -> bool:
    """Whether the validation step placed this candidate on another sequence of its gene than the agent wrote."""
    return any(r.kind == variants_pb2.REWRITE_KIND_TRANSCRIPT_SPREAD for r in candidate.rewrites)


def without_derived(mention_set: variants_pb2.MentionSet) -> variants_pb2.MentionSet:
    """The mention set with the candidates an earlier validation derived dropped: the agent's alone."""
    out = variants_pb2.MentionSet()
    out.CopyFrom(mention_set)
    for mention in out.mentions:
        kept = [c for c in mention.candidates if not any(r.kind in DERIVED_REWRITES for r in c.rewrites)]
        del mention.candidates[:]
        mention.candidates.extend(kept)
    return out
