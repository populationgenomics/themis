"""Variant validation: fitting transcripts, updating versions, anchoring, and choosing each mention's allele."""

from __future__ import annotations

import collections.abc
import itertools

import pytest

from themis.litcache import variant_fit, variant_reference, variant_validate
from themis.litcache.models import variants_pb2
from themis.testing import litcache_variants


@pytest.fixture(scope='module')
def references(tmp_path_factory: pytest.TempPathFactory) -> variant_reference.References:
    return litcache_variants.build_references(tmp_path_factory.mktemp('variant-validate-refs'))


def _candidate(
    hgvs: str,
    *,
    flanking: str | None = None,
    renumbered: bool = False,
    declared: bool = False,
    repaired: bool = False,
) -> variants_pb2.Candidate:
    candidate = variants_pb2.Candidate(hgvs=hgvs)
    if flanking is not None:
        candidate.flanking = flanking
    if renumbered:
        candidate.rewrites.add(kind=variants_pb2.REWRITE_KIND_NUMBERING, declared=declared)
    if repaired:
        candidate.rewrites.add(kind=variants_pb2.REWRITE_KIND_NOTATION)
    return candidate


def _mention(
    *candidates: str | variants_pb2.Candidate,
    verbatim: str = 'c.10A>G',
    gene: str | None = 'GENE1',
    species: variants_pb2.Species = variants_pb2.SPECIES_HUMAN,
    line: int | None = 1,
) -> variants_pb2.Mention:
    mention = variants_pb2.Mention(verbatim=verbatim, known_species=species)
    if gene is not None:
        mention.gene = gene
    if line is not None:
        mention.occurrences.add(line=line, context=variants_pb2.CONTEXT_OBSERVED)
    for item in candidates:
        mention.candidates.append(_candidate(item) if isinstance(item, str) else item)
    return mention


def _validate(
    references: variant_reference.References,
    *mentions: variants_pb2.Mention,
    text: str = 'Results.\n',
    builds: collections.abc.Sequence[tuple[str, str]] = (),
    conventions: collections.abc.Sequence[tuple[str | None, str]] = (),
) -> tuple[variants_pb2.MentionSet, variants_pb2.Verdicts, variants_pb2.VariantValidationConstruction]:
    mention_set = variants_pb2.MentionSet(mentions=mentions)
    for build, sentence in builds:
        mention_set.builds.add(build=build, sentence=sentence)
    for gene, sentence in conventions:
        mention_set.conventions.add(gene=gene, sentence=sentence)
    return variant_validate.validate(mention_set, text=text, references=references)


# --- anchors and ranking --------------------------------------------------------


def test_among_stated_transcripts_that_hold_mane_is_taken(references: variant_reference.References) -> None:
    mention = _mention('NM_000102.1:c.10A>G', 'NM_000101.1:c.10A>G')
    _, verdicts, construction = _validate(references, mention, text='Numbered on NM_000102.1 and NM_000101.1.')

    verdict = verdicts.mentions[0]
    assert [c.anchor for c in verdict.candidates[:2]] == [
        variants_pb2.ANCHOR_STATED_ACCESSION,
        variants_pb2.ANCHOR_STATED_ACCESSION,
    ]
    assert (verdict.choice, verdict.chosen) == (variants_pb2.CHOICE_CHOSEN, 1)
    assert verdict.nucleotide_vrs_id.startswith('ga4gh:VA.')
    assert verdict.protein_vrs_id.startswith('ga4gh:VA.')
    assert construction == variant_validate.construction(references)


def test_a_declared_numbering_convention_breaks_a_tie_at_one_anchor(references: variant_reference.References) -> None:
    sentence = 'Residues are numbered from the mature peptide.'
    mention = _mention(
        _candidate('NM_000102.1:c.10A>G'),
        _candidate('NM_000103.1:c.13G>A', renumbered=True, declared=True),
        verbatim='4A>G',
    )
    _, verdicts, _ = _validate(
        references,
        mention,
        text=f'Methods. {sentence} Numbered on NM_000102.1 and NM_000103.1.',
        conventions=[('GENE1', sentence)],
    )

    verdict = verdicts.mentions[0]
    assert (verdict.choice, verdict.chosen) == (variants_pb2.CHOICE_CHOSEN, 1)


def test_a_printed_stretch_found_once_in_the_genes_mane_sequence_anchors_its_candidate(
    references: variant_reference.References,
) -> None:
    # Split across the occurrence's line and the next, with both RefSeq and Ensembl MANE holding the sequence.
    flank = litcache_variants.UNIQUE_FLANK
    half = len(flank) // 2
    text = f'intro\nflanked by {flank[:half]}\n{flank[half:]} c.10A>G\nend'
    mention = _mention(_candidate('NM_000103.1:c.10A>G', flanking=flank), line=2)

    _, verdicts, _ = _validate(references, mention, text=text)

    assert verdicts.mentions[0].candidates[0].anchor == variants_pb2.ANCHOR_FLANKING
    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_CHOSEN


def test_a_stretch_printed_twice_overlapping_in_the_gene_does_not_anchor(
    references: variant_reference.References,
) -> None:
    text = f'in {litcache_variants.OVERLAPPING_FLANK}, c.10A>G'
    mention = _mention(_candidate('NM_000103.1:c.10A>G', flanking=litcache_variants.OVERLAPPING_FLANK), line=1)

    _, verdicts, _ = _validate(references, mention, text=text)

    assert verdicts.mentions[0].candidates[0].anchor == variants_pb2.ANCHOR_OTHER_TRANSCRIPT


def test_an_occurrence_past_the_end_of_the_text_raises_misplaced_occurrence_error(
    references: variant_reference.References,
) -> None:
    mention = _mention(_candidate('NM_000103.1:c.10A>G', flanking=litcache_variants.UNIQUE_FLANK), line=5)

    with pytest.raises(variant_validate.MisplacedOccurrenceError, match='past'):
        _validate(references, mention, text='line 1\nline 2')


@pytest.mark.parametrize(
    ('sentence', 'expected'),
    [
        ('Positions are on GRCh37.', variants_pb2.ANCHOR_GENOMIC_STATED_BUILD),
        ('—…', variants_pb2.ANCHOR_GENOMIC_UNSTATED_BUILD),
        ('.', variants_pb2.ANCHOR_GENOMIC_UNSTATED_BUILD),
    ],
)
def test_a_declaration_counts_only_where_the_text_bears_its_sentence_out(
    references: variant_reference.References, sentence: str, expected: variants_pb2.Anchor
) -> None:
    mention = _mention(f'{litcache_variants.CHROM_37}:g.1505A>G', verbatim='g.1505A>G', gene=None)
    _, verdicts, _ = _validate(
        references,
        mention,
        text='Methods. Positions are on GRCh37. Variants were called with GATK.',
        builds=[('GRCh37', sentence)],
    )

    verdict = verdicts.mentions[0]
    assert verdict.candidates[0].anchor == expected
    assert verdict.choice == variants_pb2.CHOICE_CHOSEN
    assert verdict.nucleotide_vrs_id == ''  # off GRCh38


# --- transcript fit (without_derived -> fit -> update -> complete) --------------


def test_the_transcript_holding_every_checkable_mention_is_singled_out_and_outranks_mane(
    references: variant_reference.References,
) -> None:
    # c.10A>G and c.20C>T hold on all isoforms; c.30G>A holds on NM_000102.1 alone; c.40T>C holds on none.
    mentions = [
        _mention('NM_000101.1:c.10A>G', verbatim='c.10A>G'),
        _mention('NM_000102.1:c.20C>T', verbatim='c.20C>T'),
        _mention('NM_000101.1:c.30G>A', verbatim='c.30G>A'),
        _mention('NM_000101.1:c.40T>C', verbatim='c.40T>C'),
    ]

    completed, verdicts, _ = _validate(references, *mentions)

    assert [[c.hgvs for c in m.candidates if not variant_fit.placed(c)] for m in completed.mentions] == [
        ['NM_000101.1:c.10A>G', 'NM_000102.1:c.10A>G'],
        ['NM_000102.1:c.20C>T'],
        ['NM_000101.1:c.30G>A', 'NM_000102.1:c.30G>A'],
        # Moved by the fit too, but chosen nowhere: a rerun makes it again, so it is not kept.
        ['NM_000101.1:c.40T>C'],
    ]
    assert [r.kind for r in completed.mentions[0].candidates[1].rewrites] == [variants_pb2.REWRITE_KIND_TRANSCRIPT_FIT]
    # On c.10A>G, both MANE (index 0) and NM_000102.1 (index 1) validate; ANCHOR_GENE_FIT outranks ANCHOR_MANE.
    assert [c.anchor for c in verdicts.mentions[0].candidates] == [
        variants_pb2.ANCHOR_MANE,
        variants_pb2.ANCHOR_GENE_FIT,
    ]
    assert (verdicts.mentions[0].choice, verdicts.mentions[0].chosen) == (variants_pb2.CHOICE_CHOSEN, 1)
    assert (verdicts.mentions[2].choice, verdicts.mentions[2].chosen) == (variants_pb2.CHOICE_CHOSEN, 1)
    assert verdicts.mentions[3].choice == variants_pb2.CHOICE_NONE

    # Re-validating a completed set strips derived candidates first, so it stays idempotent.
    again_completed, again_verdicts, _ = variant_validate.validate(completed, text='Results.\n', references=references)
    assert again_completed == completed
    assert again_verdicts == verdicts


def test_a_superseded_transcript_version_holding_every_checkable_mention_is_singled_out(
    references: variant_reference.References,
) -> None:
    # Current NM_000200.3 fails c.22C>A and c.55A>G; superseded NM_000200.2 (reached via held_versions) holds all three.
    mentions = [
        _mention('NM_000200.3:c.5T>C', verbatim='c.5T>C', gene='VER1'),
        _mention('NM_000200.3:c.22C>A', verbatim='c.22C>A', gene='VER1'),
        _mention('NM_000200.3:c.55A>G', verbatim='c.55A>G', gene='VER1'),
    ]

    completed, verdicts, _ = _validate(references, *mentions)

    assert [m.candidates[-1].hgvs for m in completed.mentions] == [
        'NM_000200.2:c.5T>C',
        'NM_000200.2:c.22C>A',
        'NM_000200.2:c.55A>G',
    ]
    assert [v.candidates[-1].anchor for v in verdicts.mentions] == [variants_pb2.ANCHOR_GENE_FIT] * 3
    assert [(v.choice, v.chosen) for v in verdicts.mentions] == [(variants_pb2.CHOICE_CHOSEN, 1)] * 3


def test_an_unchecked_change_on_a_transcript_the_mentions_single_out_is_taken(
    references: variant_reference.References,
) -> None:
    mentions = [
        _mention('NM_000101.1:c.10A>G', verbatim='c.10A>G'),
        _mention('NM_000101.1:c.20C>T', verbatim='c.20C>T'),
        _mention('NM_000101.1:c.30G>A', verbatim='c.30G>A'),
        _mention('NM_000103.1:c.15del', verbatim='c.15del'),
    ]

    _, verdicts, _ = _validate(references, *mentions)

    unchecked = verdicts.mentions[3]
    assert [c.outcome for c in unchecked.candidates] == [
        variants_pb2.OUTCOME_NOTHING_TO_CHECK,
        variants_pb2.OUTCOME_NOTHING_TO_CHECK,
    ]
    assert (unchecked.choice, unchecked.chosen) == (variants_pb2.CHOICE_CHOSEN, 1)


def test_a_former_symbol_joins_its_genes_mentions(references: variant_reference.References) -> None:
    mentions = [
        _mention('NM_000101.1:c.10A>G', verbatim='c.10A>G', gene='GENE1'),
        _mention('NM_000101.1:c.20C>T', verbatim='c.20C>T', gene='GENE1'),
        _mention('NM_000101.1:c.30G>A', verbatim='c.30G>A', gene='OLDGENE1'),
    ]

    _, verdicts, _ = _validate(references, *mentions)

    assert [v.candidates[-1].anchor for v in verdicts.mentions] == [variants_pb2.ANCHOR_GENE_FIT] * 3


def test_version_updates_and_transcript_fit_compose_without_conflict(
    references: variant_reference.References,
) -> None:
    mentions = [
        _mention('NM_000101.1:c.10A>G', 'NP_000200.1:p.Phe2Ala', verbatim='c.10A>G'),
        _mention('NM_000101.1:c.20C>T', verbatim='c.20C>T'),
        _mention('NM_000101.1:c.30G>A', verbatim='c.30G>A'),
    ]

    completed, _, _ = _validate(references, *mentions)

    assert [c.hgvs for c in completed.mentions[0].candidates if not variant_fit.placed(c)] == [
        'NM_000101.1:c.10A>G',
        'NP_000200.1:p.Phe2Ala',
        'NP_000200.3:p.Phe2Ala',
        'NM_000102.1:c.10A>G',
    ]


def test_a_renumbered_candidate_is_not_tried_in_the_fit(references: variant_reference.References) -> None:
    completed, _, _ = _validate(
        references,
        _mention('NM_000101.1:c.10A>G', verbatim='c.10A>G'),
        _mention('NM_000101.1:c.20C>T', verbatim='c.20C>T'),
        _mention(_candidate('NM_000101.1:c.30G>A', renumbered=True), verbatim='c.30G>A'),
    )

    assert [[c.hgvs for c in m.candidates if not variant_fit.placed(c)] for m in completed.mentions] == [
        ['NM_000101.1:c.10A>G'],
        ['NM_000101.1:c.20C>T'],
        ['NM_000101.1:c.30G>A'],
    ]


def test_a_renumbered_candidate_is_not_moved_onto_the_singled_out_transcript(
    references: variant_reference.References,
) -> None:
    completed, _, _ = _validate(
        references,
        _mention('NM_000101.1:c.10A>G', verbatim='c.10A>G'),
        _mention('NM_000101.1:c.20C>T', verbatim='c.20C>T'),
        _mention('NM_000101.1:c.30G>A', verbatim='c.30G>A'),
        _mention(_candidate('NM_000101.1:c.25A>G', renumbered=True), verbatim='1A>G'),
    )

    assert [c.hgvs for c in completed.mentions[3].candidates] == ['NM_000101.1:c.25A>G']


def test_mentions_without_a_known_human_gene_are_left_out_of_the_fit(
    references: variant_reference.References,
) -> None:
    unknown = [_mention(f'NM_000101.1:{c}', verbatim=c, gene='UNKNOWN') for c in ('c.10A>G', 'c.20C>T', 'c.30G>A')]
    mouse = [
        _mention(f'NM_000101.1:{c}', verbatim=c, species=variants_pb2.SPECIES_MOUSE)
        for c in ('c.10A>G', 'c.20C>T', 'c.30G>A')
    ]

    completed, verdicts, _ = _validate(references, *unknown, *mouse)

    assert all(len([c for c in m.candidates if not variant_fit.placed(c)]) == 1 for m in completed.mentions)
    assert all(v.candidates[0].anchor != variants_pb2.ANCHOR_GENE_FIT for v in verdicts.mentions)


def test_fewer_than_three_checkable_mentions_single_nothing_out(
    references: variant_reference.References,
) -> None:
    completed, _, _ = _validate(
        references,
        _mention('NM_000101.1:c.20C>T', verbatim='c.20C>T'),
        _mention('NM_000101.1:c.30G>A', verbatim='c.30G>A'),
    )

    assert all(len([c for c in m.candidates if not variant_fit.placed(c)]) == 1 for m in completed.mentions)


def test_mentions_every_isoform_holds_single_nothing_out(references: variant_reference.References) -> None:
    completed, verdicts, _ = _validate(
        references,
        _mention('NM_000101.1:c.4A>G', verbatim='c.4A>G'),
        _mention('NM_000101.1:c.10A>G', verbatim='c.10A>G'),
        _mention('NM_000101.1:c.20C>T', verbatim='c.20C>T'),
    )

    assert all(len([c for c in m.candidates if not variant_fit.placed(c)]) == 1 for m in completed.mentions)
    assert [v.candidates[0].anchor for v in verdicts.mentions] == [variants_pb2.ANCHOR_MANE] * 3


# --- version updates and choice -------------------------------------------------


def test_a_change_and_its_version_update_at_one_rank_choose_the_update(
    references: variant_reference.References,
) -> None:
    mention = _mention('NP_000200.1:p.Phe2Ala', verbatim='F2A', gene='VER1')
    completed, verdicts, _ = _validate(references, mention, text='Numbered on NP_000200.1 and NP_000200.3.')

    assert [c.hgvs for c in completed.mentions[0].candidates] == ['NP_000200.1:p.Phe2Ala', 'NP_000200.3:p.Phe2Ala']
    verdict = verdicts.mentions[0]
    assert (verdict.choice, verdict.chosen) == (variants_pb2.CHOICE_CHOSEN, 1)


def test_a_protein_change_written_only_on_unnamed_proteins_is_not_chosen(
    references: variant_reference.References,
) -> None:
    # p.Phe2Ala holds on NP_000200.1, its update NP_000200.3 and NP_000201.1; the paper names none of them.
    mention = _mention('NP_000200.1:p.Phe2Ala', 'NP_000201.1:p.Phe2Ala', verbatim='F2A', gene='VER1')
    _, verdicts, _ = _validate(references, mention)

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_NONE


def test_a_source_whose_update_ranks_lower_does_not_yield(references: variant_reference.References) -> None:
    mention = _mention('NP_000200.1:p.Phe2Ala', 'NP_000201.1:p.Phe2Ala', verbatim='F2A', gene='VER1')
    _, verdicts, _ = _validate(references, mention, text='Numbered on NP_000200.1 and NP_000201.1.')

    verdict = verdicts.mentions[0]
    assert [c.anchor for c in verdict.candidates[:3]] == [
        variants_pb2.ANCHOR_STATED_ACCESSION,
        variants_pb2.ANCHOR_STATED_ACCESSION,
        variants_pb2.ANCHOR_STATED_OTHER_VERSION,
    ]
    assert verdict.choice == variants_pb2.CHOICE_AMBIGUOUS


def test_only_the_source_of_an_update_yields_to_it(references: variant_reference.References) -> None:
    # .1 updates to .3; .2 differs within the window of Phe2 so it stays on .2 and competes with .3.
    mention = _mention('NP_000200.1:p.Phe2Ala', 'NP_000200.2:p.Phe2Ala', verbatim='F2A', gene='VER1')
    completed, verdicts, _ = _validate(
        references, mention, text='Numbered on NP_000200.1, NP_000200.2 and NP_000200.3.'
    )

    assert [c.hgvs for c in completed.mentions[0].candidates] == [
        'NP_000200.1:p.Phe2Ala',
        'NP_000200.2:p.Phe2Ala',
        'NP_000200.3:p.Phe2Ala',
    ]
    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_AMBIGUOUS


# --- placement on every transcript, guesses, and printed pairs --------------------


def test_a_change_on_an_unnamed_transcript_is_taken_on_mane_where_it_holds_there(
    references: variant_reference.References,
) -> None:
    completed, verdicts, _ = _validate(references, _mention('NM_000103.1:c.40A>G', verbatim='c.40A>G'))

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000101.1:c.40A>G'
    assert verdict.candidates[verdict.chosen].anchor == variants_pb2.ANCHOR_MANE


def test_a_change_written_on_an_accession_without_its_version_is_placed_on_the_current_one(
    references: variant_reference.References,
) -> None:
    mention = _mention('NM_000202:c.4G>A', verbatim='c.4G>A', gene='VER1')
    completed, verdicts, _ = _validate(references, mention, text='Numbered on NM_000202.\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000202.2:c.4G>A'


def test_a_change_holding_only_where_it_was_placed_is_not_chosen(references: variant_reference.References) -> None:
    # c.4 is G on NM_000202.2, where the agent wrote it, and T on NM_000200.3 and NM_000201.1, where it was placed.
    _, verdicts, _ = _validate(references, _mention('NM_000202.2:c.4T>G', verbatim='c.4T>G', gene='VER1'))

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_NONE


def test_a_change_the_agent_wrote_on_an_unnamed_transcript_is_not_chosen_alone(
    references: variant_reference.References,
) -> None:
    # c.1A>G holds on every VER1 transcript, and the paper names none of them.
    _, verdicts, _ = _validate(references, _mention('NM_000202.2:c.1A>G', verbatim='c.1A>G', gene='VER1'))

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_NONE


def test_alleles_left_level_on_unnamed_transcripts_take_refseq_over_a_longer_ensembl_transcript(
    references: variant_reference.References,
) -> None:
    # c.10T>C holds on NM_000202.2 (11 residues) and ENST00000000205.1 (44 residues) alone, as the printed p.Phe4Leu.
    mention = _mention('NM_000202.2:c.10T>C', 'NP_000202.2:p.Phe4Leu', verbatim='c.10T>C (p.F4L)', gene='VER1')
    completed, verdicts, _ = _validate(references, mention)

    verdict = verdicts.mentions[0]
    assert verdict.choice == variants_pb2.CHOICE_CHOSEN
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000202.2:c.10T>C'


def test_alleles_left_level_on_unnamed_transcripts_take_a_predicted_refseq_model_over_a_longer_ensembl_one(
    references: variant_reference.References,
) -> None:
    # c.13A>G holds on XM_000206.1 (35 residues) and ENST00000000205.1 (45 residues) alone, as the printed p.Lys5Glu.
    mention = _mention('XM_000206.1:c.13A>G', 'XP_000206.1:p.Lys5Glu', verbatim='c.13A>G (p.K5E)', gene='VER1')
    completed, verdicts, _ = _validate(references, mention)

    verdict = verdicts.mentions[0]
    assert verdict.choice == variants_pb2.CHOICE_CHOSEN
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'XM_000206.1:c.13A>G'


def test_the_verdicts_keep_only_a_chosen_placement(references: variant_reference.References) -> None:
    mention = _mention('NM_000202.2:c.1A>G', 'NP_000202.2:p.Met1Val', verbatim='c.1A>G (p.M1V)', gene='VER1')
    completed, _, _ = _validate(references, mention)

    assert [c.hgvs for c in completed.mentions[0].candidates] == [
        'NM_000202.2:c.1A>G',
        'NP_000202.2:p.Met1Val',
        'NM_000204.1:c.1A>G',
    ]


def test_a_guessed_choice_is_anchored_on_the_tie_break(references: variant_reference.References) -> None:
    mention = _mention('NM_000202.2:c.1A>G', 'NP_000202.2:p.Met1Val', verbatim='c.1A>G (p.M1V)', gene='VER1')
    _, verdicts, _ = _validate(references, mention)

    verdict = verdicts.mentions[0]
    assert verdict.choice == variants_pb2.CHOICE_CHOSEN
    assert verdict.candidates[verdict.chosen].anchor == variants_pb2.ANCHOR_TIE_BREAK


def test_different_changes_left_level_on_unnamed_transcripts_are_not_guessed_between(
    references: variant_reference.References,
) -> None:
    # Both are start losses, as the row prints (p.Met1?), and hold on every VER1 transcript.
    c_mention = _mention('NM_000202.2:c.1A>G', 'NM_000202.2:c.1A>C', verbatim='c.1A>G', gene='VER1')
    p_mention = _mention('NP_000999.1:p.Met1?', verbatim='p.Met1?', gene='VER1')
    _, verdicts, _ = _validate(references, c_mention, p_mention, text='c.1A>G p.Met1?\n')

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_AMBIGUOUS


def test_the_protein_change_printed_beside_a_c_change_overrules_mane(
    references: variant_reference.References,
) -> None:
    # c.28A>G predicts p.Thr10Ala on MANE (NM_000101.1) and p.Lys10Glu on NM_000102.1; the row prints p.Lys10Glu.
    c_mention = _mention('NM_000103.1:c.28A>G', verbatim='c.28A>G', line=4)
    p_mention = _mention('NP_000102.1:p.Lys10Glu', verbatim='p.Lys10Glu', line=4)
    completed, verdicts, _ = _validate(references, c_mention, p_mention, text='a\nb\nc\nrow\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000102.1:c.28A>G'


def test_the_pair_settled_on_one_transcript_and_its_protein_is_reported_by_mention_index(
    references: variant_reference.References,
) -> None:
    # c.28A>G predicts p.Lys10Glu on NM_000102.1, so the row's two mentions are settled on it and on NP_000102.1.
    c_mention = _mention('NM_000103.1:c.28A>G', verbatim='c.28A>G', line=4)
    p_mention = _mention('NP_000102.1:p.Lys10Glu', verbatim='p.Lys10Glu', line=4)
    agents = variants_pb2.MentionSet(mentions=[c_mention, p_mention])
    completed, verdicts, _ = variant_validate.validate(agents, text='a\nb\nc\nrow\n', references=references)
    for own, mention, verdict in zip(agents.mentions, completed.mentions, verdicts.mentions, strict=True):
        verdict.derived.extend(mention.candidates[len(own.candidates) :])

    assert variant_validate.settled_pairs(agents, verdicts, references) == [(0, 1)]


def test_a_line_printing_two_changes_of_a_gene_does_not_settle_a_coding_change_with_the_other_protein_change(
    references: variant_reference.References,
) -> None:
    # Both are chosen on MANE and its protein, but c.28A>G predicts p.Thr10Ala there, not p.Lys2Arg.
    c_mention = _mention('NM_000101.1:c.28A>G', verbatim='c.28A>G', line=1)
    p_mention = _mention('NP_000101.1:p.Lys2Arg', verbatim='p.Lys2Arg', line=1)
    agents = variants_pb2.MentionSet(mentions=[c_mention, p_mention])
    completed, verdicts, _ = variant_validate.validate(agents, text='c.28A>G and p.Lys2Arg\n', references=references)
    for own, mention, verdict in zip(agents.mentions, completed.mentions, verdicts.mentions, strict=True):
        verdict.derived.extend(mention.candidates[len(own.candidates) :])

    assert variant_validate.settled_pairs(agents, verdicts, references) == []


@pytest.mark.parametrize('printed', ['p.Glu11AsnfsTer5', 'p.Glu11fs'])
def test_a_frameshift_settles_with_its_protein_change_printed_with_or_without_the_new_residue(
    references: variant_reference.References, printed: str
) -> None:
    # c.30del on MANE predicts p.(Glu11AsnfsTer?); papers often print it as p.Glu11fs.
    c_mention = _mention('NM_000101.1:c.30del', verbatim='c.30del', line=1)
    p_mention = _mention(f'NP_000101.1:{printed}', verbatim=printed, line=1)
    agents = variants_pb2.MentionSet(mentions=[c_mention, p_mention])
    completed, verdicts, _ = variant_validate.validate(agents, text=f'c.30del {printed}\n', references=references)
    for own, mention, verdict in zip(agents.mentions, completed.mentions, verdicts.mentions, strict=True):
        verdict.derived.extend(mention.candidates[len(own.candidates) :])

    assert variant_validate.settled_pairs(agents, verdicts, references) == [(0, 1)]


def test_a_frameshift_printed_without_its_new_residue_beside_a_c_change_overrules_mane(
    references: variant_reference.References,
) -> None:
    # c.28delA predicts p.Thr10ProfsTer on MANE (NM_000101.1) and p.Lys10ArgfsTer on NM_000102.1; the row prints
    # p.Lys10fs.
    c_mention = _mention('NM_000103.1:c.28delA', verbatim='c.28delA', line=4)
    p_mention = _mention('NP_000102.1:p.Lys10fs', verbatim='p.Lys10fs', line=4)
    completed, verdicts, _ = _validate(references, c_mention, p_mention, text='a\nb\nc\nrow\n')

    verdict = verdicts.mentions[0]
    assert verdict.choice == variants_pb2.CHOICE_CHOSEN
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000102.1:c.28delA'


def test_a_protein_change_printed_on_another_line_does_not_pair(references: variant_reference.References) -> None:
    c_mention = _mention('NM_000103.1:c.28A>G', verbatim='c.28A>G', line=2)
    p_mention = _mention('NP_000102.1:p.Lys10Glu', verbatim='p.Lys10Glu', line=4)
    completed, verdicts, _ = _validate(references, c_mention, p_mention, text='a\nb\nc\nrow\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000101.1:c.28A>G'


def test_a_printed_protein_change_does_not_overrule_a_stated_accession(
    references: variant_reference.References,
) -> None:
    # The paper prints NM_000101.1, where c.28A>G predicts p.Thr10Ala; the row prints p.Lys10Glu (NM_000102.1's).
    c_mention = _mention('NM_000101.1:c.28A>G', verbatim='c.28A>G', line=1)
    p_mention = _mention('NP_000102.1:p.Lys10Glu', verbatim='p.Lys10Glu', line=1)
    completed, verdicts, _ = _validate(references, c_mention, p_mention, text='NM_000101.1 c.28A>G p.Lys10Glu\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000101.1:c.28A>G'


def test_a_c_change_on_a_stated_transcript_moves_its_printed_protein_change_onto_that_transcripts_protein(
    references: variant_reference.References,
) -> None:
    # The agent wrote p.Ala2Thr on the current NP_000202.2; the paper prints NM_000202.1, which encodes NP_000202.1.
    c_mention = _mention('NM_000202.1:c.4G>A', verbatim='c.4G>A', gene='VER1', line=1)
    p_mention = _mention('NP_000202.2:p.Ala2Thr', verbatim='p.Ala2Thr', gene='VER1', line=1)
    completed, verdicts, _ = _validate(references, c_mention, p_mention, text='NM_000202.1 c.4G>A p.Ala2Thr\n')

    verdict = verdicts.mentions[1]
    assert completed.mentions[1].candidates[verdict.chosen].hgvs == 'NP_000202.1:p.Ala2Thr'


def test_a_guess_its_printed_partner_settles_carries_no_guess_marker(
    references: variant_reference.References,
) -> None:
    # c.1A>G holds on every VER1 transcript, so it is guessed onto NM_000200.3; the paper prints NP_000201.1 beside it.
    c_mention = _mention('NM_000202.2:c.1A>G', verbatim='c.1A>G', gene='VER1', line=1)
    p_mention = _mention('NP_000201.1:p.Met1Val', verbatim='p.Met1Val', gene='VER1', line=1)
    completed, verdicts, _ = _validate(references, c_mention, p_mention, text='NP_000201.1 c.1A>G p.Met1Val\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000201.1:c.1A>G'
    assert [c.anchor for c in verdict.candidates].count(variants_pb2.ANCHOR_TIE_BREAK) == 0


def test_a_start_loss_on_a_stated_transcript_moves_its_printed_protein_change_onto_that_transcripts_protein(
    references: variant_reference.References,
) -> None:
    # c.1A>G is predicted as p.Met1?; the row prints the residue the new codon reads, p.Met1Val.
    c_mention = _mention('NM_000202.1:c.1A>G', verbatim='c.1A>G', gene='VER1', line=1)
    p_mention = _mention('NP_000202.2:p.Met1Val', verbatim='p.Met1Val', gene='VER1', line=1)
    completed, verdicts, _ = _validate(references, c_mention, p_mention, text='NM_000202.1 c.1A>G p.Met1Val\n')

    verdict = verdicts.mentions[1]
    assert completed.mentions[1].candidates[verdict.chosen].hgvs == 'NP_000202.1:p.Met1Val'


def test_a_partner_holding_a_c_change_is_not_re_chosen_as_a_protein_change(
    references: variant_reference.References,
) -> None:
    stated = _mention('NM_000202.1:c.4G>A', verbatim='c.4G>A', gene='VER1', line=1)
    both = _mention('NM_000202.2:c.4G>A', 'NP_000202.2:p.Ala2Thr', verbatim='c.4G>A (p.A2T)', gene='VER1', line=1)
    completed, verdicts, _ = _validate(references, stated, both, text='NM_000202.1 c.4G>A; c.4G>A (p.A2T)\n')

    verdict = verdicts.mentions[1]
    assert completed.mentions[1].candidates[verdict.chosen].hgvs == 'NM_000202.1:c.4G>A'


def test_a_c_change_written_with_its_protein_change_is_guessed_like_one_written_alone(
    references: variant_reference.References,
) -> None:
    # c.1A>G holds on every VER1 transcript and p.Met1Val on every VER1 protein; NM_000204.1 codes the most.
    mention = _mention('NM_000202.2:c.1A>G', 'NP_000202.2:p.Met1Val', verbatim='c.1A>G (p.M1V)', gene='VER1')
    completed, verdicts, _ = _validate(references, mention)

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000204.1:c.1A>G'


def test_a_c_change_written_with_its_protein_change_is_guessed_only_where_it_predicts_that_change(
    references: variant_reference.References,
) -> None:
    # c.4T>G holds on NM_000200.3 and NM_000201.1 as p.Phe2Val, and on the longer NM_000204.1 as p.Cys2Gly.
    mention = _mention('NM_000201.1:c.4T>G', 'NP_000201.1:p.Phe2Val', verbatim='c.4T>G (p.F2V)', gene='VER1')
    completed, verdicts, _ = _validate(references, mention)

    verdict = verdicts.mentions[0]
    assert verdict.choice == variants_pb2.CHOICE_CHOSEN
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000200.3:c.4T>G'


@pytest.mark.parametrize('verbatim', ['c.4G>A', 'c.4G>A (p.T2A)'])
def test_a_protein_change_the_string_does_not_print_does_not_lift_the_veto(
    references: variant_reference.References, verbatim: str
) -> None:
    # c.4G>A predicts p.Ala2Thr on the unnamed NM_000202.1; the string prints no protein change, or prints it backwards.
    mention = _mention('NM_000202.1:c.4G>A', 'NP_000202.1:p.Ala2Thr', verbatim=verbatim, gene='VER1')
    _, verdicts, _ = _validate(references, mention)

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_NONE


@pytest.mark.parametrize('written', ['NM_000204.1', 'NM_000201.1'])
def test_placements_predicting_the_printed_protein_change_are_guessed_between_whoever_wrote_them(
    references: variant_reference.References, written: str
) -> None:
    # c.4T>G holds on NM_000204.1 as p.Cys2Gly; it predicts the printed p.Phe2Val on NM_000200.3 and NM_000201.1.
    # The p. change is written on a protein the stores do not hold.
    c_mention = _mention(f'{written}:c.4T>G', verbatim='c.4T>G', gene='VER1', line=1)
    p_mention = _mention('NP_000999.1:p.Phe2Val', verbatim='p.Phe2Val', gene='VER1', line=1)
    completed, verdicts, _ = _validate(references, c_mention, p_mention, text='c.4T>G p.Phe2Val\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000200.3:c.4T>G'
    assert verdict.candidates[verdict.chosen].anchor == variants_pb2.ANCHOR_TIE_BREAK


def test_a_protein_change_a_guess_settles_is_marked_as_a_guess(references: variant_reference.References) -> None:
    # c.1A>G is guessed onto NM_000204.1; p.Met1Val, written on a protein the stores do not hold, follows it there.
    c_mention = _mention('NM_000202.2:c.1A>G', verbatim='c.1A>G', gene='VER1', line=1)
    p_mention = _mention('NP_000999.1:p.Met1Val', verbatim='p.Met1Val', gene='VER1', line=1)
    completed, verdicts, _ = _validate(references, c_mention, p_mention, text='c.1A>G p.Met1Val\n')

    verdict = verdicts.mentions[1]
    assert completed.mentions[1].candidates[verdict.chosen].hgvs == 'NP_000204.1:p.Met1Val'
    assert verdict.candidates[verdict.chosen].anchor == variants_pb2.ANCHOR_TIE_BREAK


def test_a_start_loss_does_not_pair_with_a_residue_its_new_codon_does_not_read(
    references: variant_reference.References,
) -> None:
    # c.1A>G makes GTG, Val; the row prints p.Met1Thr. Paired, the c. change would be guessed among the VER1
    # transcripts and the p. change would follow it; unpaired, each holds only on sequences the paper does not name.
    c_mention = _mention('NM_000202.1:c.1A>G', verbatim='c.1A>G', gene='VER1', line=1)
    p_mention = _mention('NP_000202.2:p.Met1Thr', verbatim='p.Met1Thr', gene='VER1', line=1)
    _, verdicts, _ = _validate(references, c_mention, p_mention, text='c.1A>G p.Met1Thr\n')

    assert verdicts.mentions[1].choice == variants_pb2.CHOICE_NONE


def test_a_placement_predicting_the_printed_protein_change_is_chosen_where_the_agents_candidate_fails(
    references: variant_reference.References,
) -> None:
    # c.106C>A is past the end of NM_000202.2, where the agent wrote it; it holds on ENST00000000205.1 alone, predicting
    # the printed p.Leu36Met. The p. change is written on a protein the stores do not hold.
    c_mention = _mention('NM_000202.2:c.106C>A', verbatim='c.106C>A', gene='VER1', line=1)
    p_mention = _mention('NP_000999.1:p.Leu36Met', verbatim='p.Leu36Met', gene='VER1', line=1)
    completed, verdicts, _ = _validate(references, c_mention, p_mention, text='c.106C>A p.Leu36Met\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'ENST00000000205.1:c.106C>A'


def test_a_partner_the_agent_names_pairs_two_mentions_printed_on_different_lines(
    references: variant_reference.References,
) -> None:
    # As above, but the p. change is printed on the next line; the c. change's occurrence names it.
    c_mention = _mention('NM_000202.2:c.106C>A', verbatim='c.106C>A', gene='VER1', line=1)
    c_mention.occurrences[0].partner = 'p.Leu36Met'
    p_mention = _mention('NP_000999.1:p.Leu36Met', verbatim='p.Leu36Met', gene='VER1', line=2)
    completed, verdicts, _ = _validate(references, c_mention, p_mention, text='c.106C>A\np.Leu36Met\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'ENST00000000205.1:c.106C>A'


def test_a_partner_string_printed_in_two_rows_names_the_mention_in_the_namers_row(
    references: variant_reference.References,
) -> None:
    # Rows 1 and 3 each print K→E, with no position, so each is its own mention. Row 1's c. change names K→E; row 3's
    # names nothing and pairs by its line, where c.28A>G predicts the printed p.Lys10Glu on NM_000102.1, not on MANE.
    row1_c = _mention('NM_000101.1:c.30C>T', verbatim='c.30C>T', gene='GENE1', line=1)
    row1_c.occurrences[0].partner = 'K→E'
    row1_p = _mention('NP_000102.1:p.Lys10Glu', verbatim='K→E', gene='GENE1', line=1)
    row3_c = _mention('NM_000103.1:c.28A>G', verbatim='c.28A>G', gene='GENE1', line=3)
    row3_p = _mention('NP_000102.1:p.Lys10Glu', verbatim='K→E', gene='GENE1', line=3)
    completed, verdicts, _ = _validate(
        references, row1_c, row1_p, row3_c, row3_p, text='NP_000102.1 c.30C>T K→E\nb\nc.28A>G K→E\n'
    )

    verdict = verdicts.mentions[2]
    assert verdict.choice == variants_pb2.CHOICE_CHOSEN
    assert completed.mentions[2].candidates[verdict.chosen].hgvs == 'NM_000102.1:c.28A>G'


def test_a_mention_whose_named_partner_is_recorded_does_not_also_pair_by_its_line(
    references: variant_reference.References,
) -> None:
    # The line prints p.Leu36Met, but the c. change's occurrence names p.Leu36Val, recorded on another line without a
    # candidate, so that no fit of the gene's mentions chooses for it.
    c_mention = _mention('NM_000202.2:c.106C>A', verbatim='c.106C>A', gene='VER1', line=1)
    c_mention.occurrences[0].partner = 'p.Leu36Val'
    p_mention = _mention('NP_000999.1:p.Leu36Met', verbatim='p.Leu36Met', gene='VER1', line=1)
    named = _mention(verbatim='p.Leu36Val', gene='VER1', line=2)
    _, verdicts, _ = _validate(references, c_mention, p_mention, named, text='c.106C>A p.Leu36Met\np.Leu36Val\n')

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_NONE


def test_a_mention_whose_named_partner_was_never_recorded_pairs_by_its_line(
    references: variant_reference.References,
) -> None:
    c_mention = _mention('NM_000202.2:c.106C>A', verbatim='c.106C>A', gene='VER1', line=1)
    c_mention.occurrences[0].partner = 'p.Leu36Val'
    p_mention = _mention('NP_000999.1:p.Leu36Met', verbatim='p.Leu36Met', gene='VER1', line=1)
    completed, verdicts, _ = _validate(references, c_mention, p_mention, text='c.106C>A p.Leu36Met\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'ENST00000000205.1:c.106C>A'


def test_a_printed_accession_dismissed_for_a_mention_is_not_stated_for_it(
    references: variant_reference.References,
) -> None:
    # c.30C>T holds on MANE NM_000101.1 and on NM_000103.1, which the paper prints for a construct.
    mention = _mention('NM_000103.1:c.30C>T', 'NM_000101.1:c.30C>T', verbatim='c.30C>T', gene='GENE1', line=1)
    mention.dismissed_accessions.add(accession='NM_000103.1', reason='the expression construct')
    completed, verdicts, _ = _validate(references, mention, text='c.30C>T in a construct on NM_000103.1\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000101.1:c.30C>T'


def test_a_dismissed_protein_is_not_stated_through_the_printed_transcript_encoding_it(
    references: variant_reference.References,
) -> None:
    # The paper prints NM_000103.1, which encodes NP_000103.1; p.Lys2Arg holds on it and on MANE's NP_000101.1.
    mention = _mention('NP_000103.1:p.Lys2Arg', 'NP_000101.1:p.Lys2Arg', verbatim='p.Lys2Arg', gene='GENE1', line=1)
    mention.dismissed_accessions.add(accession='NP_000103.1', reason='the expression construct')
    completed, verdicts, _ = _validate(references, mention, text='p.Lys2Arg in a construct on NM_000103.1\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NP_000101.1:p.Lys2Arg'


def test_a_c_change_left_unchosen_follows_its_stated_printed_partners_protein(
    references: variant_reference.References,
) -> None:
    # c.5T>G fails on NM_000202.2, where the agent wrote it, and predicts p.Phe2Cys on NM_000200.3 and NM_000201.1
    # alike, so it is left ambiguous; the paper prints NP_000201.1 beside it.
    c_mention = _mention('NM_000202.2:c.5T>G', verbatim='c.5T>G', gene='VER1', line=1)
    p_mention = _mention('NP_000201.1:p.Phe2Cys', verbatim='p.Phe2Cys', gene='VER1', line=1)
    completed, verdicts, _ = _validate(references, c_mention, p_mention, text='c.5T>G NP_000201.1:p.Phe2Cys\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000201.1:c.5T>G'


def test_a_stated_protein_moves_its_printed_c_partner_onto_an_older_transcript_version(
    references: variant_reference.References,
) -> None:
    # The paper prints NP_000202.1, encoded by NM_000202.1 alone; the agent wrote c.4G>A on the current NM_000202.2.
    c_mention = _mention('NM_000202.2:c.4G>A', verbatim='c.4G>A', gene='VER1', line=1)
    p_mention = _mention('NP_000202.1:p.Ala2Thr', verbatim='p.Ala2Thr', gene='VER1', line=1)
    completed, verdicts, _ = _validate(references, c_mention, p_mention, text='c.4G>A NP_000202.1:p.Ala2Thr\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000202.1:c.4G>A'


def test_a_guess_its_stated_partner_confirms_carries_no_guess_marker(
    references: variant_reference.References,
) -> None:
    # c.1A>G is guessed onto NM_000204.1; the paper prints its protein, NP_000204.1, beside it.
    c_mention = _mention('NM_000202.2:c.1A>G', verbatim='c.1A>G', gene='VER1', line=1)
    p_mention = _mention('NP_000204.1:p.Met1Val', verbatim='p.Met1Val', gene='VER1', line=1)
    completed, verdicts, _ = _validate(references, c_mention, p_mention, text='c.1A>G NP_000204.1:p.Met1Val\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000204.1:c.1A>G'
    assert verdict.candidates[verdict.chosen].anchor != variants_pb2.ANCHOR_TIE_BREAK


# --- no-allele descriptions, allele identity, and protein spellings -------------


@pytest.mark.parametrize(
    'hgvs',
    [
        'NM_000101.1:c.4A=',
        'NP_000101.1:p.(?)',
        'NP_000101.1:p.?',
        'NM_000101.1:r.?',
        'NP_000101.1:p.(=)',
        'NM_000101.1:r.spl?',
        'NM_000101.1:r.(spl?)',
    ],
)
def test_a_description_naming_no_allele_is_never_chosen(references: variant_reference.References, hgvs: str) -> None:
    _, verdicts, _ = _validate(references, _mention(hgvs, verbatim=hgvs))

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_NONE


def test_two_nucleotide_changes_sharing_a_protein_change_are_not_one_allele_without_their_alleles() -> None:
    placed_only_on_an_alternate_locus = variant_validate.Identity(
        'NM_000301.1:c.6A>T', protein='ga4gh:VA.lys2asn', at_nucleotide=True
    )
    on_the_genome = variant_validate.Identity(
        'NM_000301.2:c.6A>C', allele='ga4gh:VA.g6c', protein='ga4gh:VA.lys2asn', at_nucleotide=True
    )

    assert not placed_only_on_an_alternate_locus.same(on_the_genome)


def test_a_synonymous_change_at_a_position_names_an_allele(references: variant_reference.References) -> None:
    _, verdicts, _ = _validate(references, _mention('NP_000101.1:p.(Lys2=)', verbatim='p.(Lys2=)'))

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_CHOSEN
    assert verdicts.mentions[0].protein_vrs_id.startswith('ga4gh:VA.')


def test_two_nucleotide_changes_projecting_to_different_loci_are_ambiguous(
    references: variant_reference.References,
) -> None:
    # NM_000102.1 and NM_000103.1 share exon 1's coding sequence at different genomic loci; both c.4del predict
    # p.Lys2fs.
    mention = _mention('NM_000102.1:c.4del', 'NM_000103.1:c.4del', verbatim='c.4del')
    _, verdicts, _ = _validate(references, mention, text='Numbered on NM_000102.1 and NM_000103.1.')

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_AMBIGUOUS


def test_a_transcript_and_genomic_change_projecting_to_one_locus_choose_one_allele(
    references: variant_reference.References,
) -> None:
    mention = _mention(
        'NM_000103.1:c.4del',
        f'{litcache_variants.CHROM_38}:g.404del',
        verbatim=f'NM_000103.1:c.4del ({litcache_variants.CHROM_38}:g.404del)',
    )
    _, verdicts, _ = _validate(references, mention)

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_CHOSEN


def test_a_c_change_and_its_p_change_choose_the_nucleotide_candidate(
    references: variant_reference.References,
) -> None:
    mention = _mention('NP_000101.1:p.Lys2Arg', 'NM_000101.1:c.5A>G', verbatim='K2R')
    _, verdicts, _ = _validate(references, mention, text='NM_000101.1 (NP_000101.1).')

    verdict = verdicts.mentions[0]
    assert (verdict.choice, verdict.chosen) == (variants_pb2.CHOICE_CHOSEN, 1)
    assert verdict.nucleotide_vrs_id.startswith('ga4gh:VA.')
    assert verdict.protein_vrs_id.startswith('ga4gh:VA.')


def test_a_c_change_and_a_different_p_change_are_ambiguous(references: variant_reference.References) -> None:
    mention = _mention('NP_000101.1:p.Lys2Thr', 'NM_000101.1:c.5A>G', verbatim='K2T')
    _, verdicts, _ = _validate(references, mention, text='NM_000101.1 (NP_000101.1).')

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_AMBIGUOUS


@pytest.mark.parametrize(
    'order',
    list(itertools.permutations(('NP_000101.1:p.Lys2Asn', 'NM_000101.1:c.6A>T', 'NM_000101.1:c.6A>C'))),
)
def test_candidates_naming_two_alleles_are_ambiguous_in_any_order(
    references: variant_reference.References, order: tuple[str, str, str]
) -> None:
    # Both c.6A>T and c.6A>C predict p.Lys2Asn, while naming distinct nucleotide alleles.
    _, verdicts, _ = _validate(references, _mention(*order, verbatim='K2N'), text='NM_000101.1 (NP_000101.1).')

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_AMBIGUOUS


@pytest.mark.parametrize(
    'spellings',
    [
        ('NP_000101.1:p.K2R', 'ENSP00000000101.1:p.Lys2Arg', 'NP_000101.1:p.(Lys2Arg)'),
        ('NP_000101.1:p.Lys2*', 'ENSP00000000101.1:p.Lys2Ter', 'NP_000101.1:p.(Lys2*)'),
        (
            'NP_000101.1:p.Lys2fs',
            'ENSP00000000101.1:p.Lys2fsTer8',
            'NP_000101.1:p.K2fs*8',
            'ENSP00000000101.1:p.(Lys2fs*?)',
        ),
    ],
)
def test_spellings_of_one_protein_change_across_accessions_of_one_sequence_choose_one_allele(
    references: variant_reference.References, spellings: tuple[str, ...]
) -> None:
    _, verdicts, _ = _validate(references, _mention(*spellings, verbatim='p.Lys2'))

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_CHOSEN


@pytest.mark.parametrize(
    ('first', 'second'),
    [
        ('NP_000101.1:p.Lys2Arg', 'ENSP00000000101.1:p.Lys2Thr'),
        ('NP_000101.1:p.Lys2fs', 'ENSP00000000101.1:p.Lys2Argfs*8'),
    ],
)
def test_different_protein_changes_across_accessions_of_one_sequence_are_ambiguous(
    references: variant_reference.References, first: str, second: str
) -> None:
    _, verdicts, _ = _validate(references, _mention(first, second, verbatim='p.Lys2'))

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_AMBIGUOUS


@pytest.mark.parametrize(
    ('second', 'expected'),
    [
        ('NM_000101.1:c.(1_6)del', variants_pb2.CHOICE_CHOSEN),
        ('NM_000101.1:c.(4_9)del', variants_pb2.CHOICE_AMBIGUOUS),
    ],
)
def test_expressions_nothing_resolves_to_vrs_compare_as_written(
    references: variant_reference.References, second: str, expected: variants_pb2.Choice
) -> None:
    mention = _mention('NM_000101.1:c.(1_6)del', _candidate(second, repaired=True), verbatim='del')
    _, verdicts, _ = _validate(references, mention)

    assert verdicts.mentions[0].choice == expected
    assert verdicts.mentions[0].nucleotide_vrs_id == ''


# --- reversed printed substitutions ---------------------------------------------


@pytest.mark.parametrize(
    ('hgvs', 'verbatim'),
    [
        ('NP_000101.1:p.Lys2Arg', 'p.R2K'),
        ('NP_000101.1:p.(Lys2Arg)', 'GENE1 Arg2Lys'),
        ('NM_000101.1:c.5A>G', 'c.5G>A'),
    ],
)
def test_a_candidate_stating_the_printed_substitution_backwards_is_caught(
    references: variant_reference.References, hgvs: str, verbatim: str
) -> None:
    _, verdicts, _ = _validate(references, _mention(hgvs, verbatim=verbatim))

    verdict = verdicts.mentions[0]
    assert verdict.candidates[0].outcome == variants_pb2.OUTCOME_REVERSES_PRINTED
    assert verdict.choice == variants_pb2.CHOICE_NONE


@pytest.mark.parametrize(
    ('hgvs', 'verbatim'),
    [
        ('NP_000101.1:p.Lys2Arg', 'p.K2R'),  # the printed change
        ('NP_000101.1:p.Lys2Arg', 'p.R5K'),  # another position, as a numbering offset gives
        ('NP_000101.1:p.Ala5Val', 'C677T'),  # a base change printed in the shape of a residue change
        ('NM_000101.1:c.24+2T>C', 'c.24+2C>T'),  # an intronic offset is not a coding position
        ('NP_000101.1:p.Lys2Arg', 'p.R2K / p.K2R'),  # the paper prints both directions
        ('NP_000101.1:p.Lys2Lys', 'p.K2K'),  # names no residue change
    ],
)
def test_a_candidate_not_stating_the_printed_substitution_backwards_passes(
    references: variant_reference.References, hgvs: str, verbatim: str
) -> None:
    _, verdicts, _ = _validate(references, _mention(hgvs, verbatim=verbatim))

    assert verdicts.mentions[0].candidates[0].outcome == variants_pb2.OUTCOME_VALIDATED


@pytest.mark.parametrize('written', ['NM_000200.1', 'NM_000200.2', 'NM_000200.3', 'NM_000201.1'])
def test_a_change_on_transcripts_the_fit_singles_out_is_named_alike_whichever_version_the_agent_wrote(
    references: variant_reference.References, written: str
) -> None:
    # VER1's three mentions hold on every version of NM_000200 and on NM_000201.1, and fail on its other transcripts.
    mentions = [_mention(f'{written}:{c}', verbatim=c, gene='VER1') for c in ('c.5T>C', 'c.8T>C', 'c.11T>C')]
    completed, verdicts, _ = _validate(references, *mentions)

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000200.3:c.5T>C'


def test_a_guess_between_transcripts_the_fit_singles_out_is_marked_as_a_guess(
    references: variant_reference.References,
) -> None:
    # NM_000200.3 and NM_000201.1 put c.5T>C at different places on the genome, so choosing one is a guess.
    mentions = [_mention(f'NM_000201.1:{c}', verbatim=c, gene='VER1') for c in ('c.5T>C', 'c.8T>C', 'c.11T>C')]
    _, verdicts, _ = _validate(references, *mentions)

    verdict = verdicts.mentions[0]
    assert verdict.candidates[verdict.chosen].anchor == variants_pb2.ANCHOR_TIE_BREAK


@pytest.mark.parametrize(
    'written',
    [('NP_000200.1:p.Phe2Ala',), ('NP_000200.3:p.Phe2Ala',), ('NP_000200.1:p.Phe2Ala', 'NP_000200.3:p.Phe2Ala')],
)
def test_a_change_two_printed_protein_versions_agree_on_is_named_on_the_newer_whichever_the_agent_wrote(
    references: variant_reference.References, written: tuple[str, ...]
) -> None:
    mention = _mention(*written, verbatim='F2A', gene='VER1')
    completed, verdicts, _ = _validate(references, mention, text='Numbered on NP_000200.1 and NP_000200.3.')

    verdict = verdicts.mentions[0]
    assert verdict.choice == variants_pb2.CHOICE_CHOSEN
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NP_000200.3:p.Phe2Ala'


@pytest.mark.parametrize('change', ['p.F2S', 'p.Phe2Ser'])
def test_a_guess_between_proteins_the_fit_singles_out_is_made_whichever_spelling_the_agent_wrote(
    references: variant_reference.References, change: str
) -> None:
    # The fit singles out NM_000200.3 and NM_000201.1; the p. change is moved from NP_000201.1 to NP_000200.3.
    mentions = [_mention(f'NM_000201.1:{c}', verbatim=c, gene='VER1', line=1) for c in ('c.5T>C', 'c.8T>C', 'c.11T>C')]
    p_mention = _mention(f'NP_000201.1:{change}', verbatim='F2S', gene='VER1', line=3)
    completed, verdicts, _ = _validate(references, *mentions, p_mention, text='a\nb\nc\n')

    verdict = verdicts.mentions[3]
    assert verdict.choice == variants_pb2.CHOICE_CHOSEN
    assert completed.mentions[3].candidates[verdict.chosen].hgvs == 'NP_000200.3:p.Phe2Ser'


@pytest.mark.parametrize('written', ['NM_000200.1', 'NM_000200.3'])
def test_a_change_two_printed_versions_put_at_different_places_is_ambiguous_whichever_the_agent_wrote(
    references: variant_reference.References, written: str
) -> None:
    # NM_000200.1 puts c.5 at g.605 and NM_000200.3 at g.805: the paper prints both, and nothing says which numbers it.
    mentions = [_mention(f'{written}:{c}', verbatim=c, gene='VER1', line=2) for c in ('c.5T>C', 'c.8T>C', 'c.11T>C')]
    _, verdicts, _ = _validate(references, *mentions, text='Numbered on NM_000200.1 and NM_000200.3.\nResults.\n')

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_AMBIGUOUS


@pytest.mark.parametrize('written', ['NM_000202.1', 'NM_000202.2'])
def test_a_change_two_printed_versions_put_at_one_place_is_named_on_the_newer_whichever_the_agent_wrote(
    references: variant_reference.References, written: str
) -> None:
    # NM_000202.1 and NM_000202.2 share their first exon, where c.4 is.
    mention = _mention(f'{written}:c.4G>A', verbatim='c.4G>A', gene='VER1', line=2)
    completed, verdicts, _ = _validate(references, mention, text='Numbered on NM_000202.1 and NM_000202.2.\nResults.\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000202.2:c.4G>A'


@pytest.mark.parametrize('written', ['NM_000200.1', 'NM_000200.3', 'NM_000201.1'])
def test_a_change_is_named_on_the_version_the_paper_prints_whichever_sequence_the_agent_wrote(
    references: variant_reference.References, written: str
) -> None:
    mentions = [_mention(f'{written}:{c}', verbatim=c, gene='VER1', line=2) for c in ('c.5T>C', 'c.8T>C', 'c.11T>C')]
    completed, verdicts, _ = _validate(references, *mentions, text='Numbered on NM_000200.1.\nResults.\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000200.1:c.5T>C'


@pytest.mark.parametrize('written', ['NM_000101.1', 'NM_000103.1'])
def test_a_deletion_stating_no_base_is_named_on_the_printed_accession_whichever_the_agent_wrote(
    references: variant_reference.References, written: str
) -> None:
    mention = _mention(f'{written}:c.30del', verbatim='c.30del', gene='GENE1', line=1)
    completed, verdicts, _ = _validate(references, mention, text='GENE1 c.30del on NM_000103.1\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000103.1:c.30del'


@pytest.mark.parametrize('written', ['NP_000101.1:p.K2R', 'NP_000101.1:p.Lys2Arg'])
def test_a_change_placed_on_a_printed_accession_is_named_in_one_spelling_whichever_the_agent_wrote(
    references: variant_reference.References, written: str
) -> None:
    mention = _mention(written, verbatim='p.K2R', gene='GENE1', line=1)
    completed, verdicts, _ = _validate(references, mention, text='GENE1 p.K2R; numbered on NM_000103.1\n')

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NP_000103.1:p.Lys2Arg'


def test_a_c_change_does_not_follow_its_p_change_onto_a_dismissed_transcript(
    references: variant_reference.References,
) -> None:
    # The p. change is on NP_000103.1, which NM_000103.1 encodes; the c. mention dismisses NM_000103.1.
    c_mention = _mention('NM_000101.1:c.29C>T', verbatim='c.29C>T', gene='GENE1', line=2)
    c_mention.dismissed_accessions.add(accession='NM_000103.1', reason='the expression construct')
    p_mention = _mention('NP_000103.1:p.Thr10Ile', verbatim='p.Thr10Ile', gene='GENE1', line=2)
    completed, verdicts, _ = _validate(
        references,
        c_mention,
        p_mention,
        text='GENE1 protein NP_000103.1; construct NM_000103.1\nc.29C>T p.Thr10Ile\n',
    )

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000101.1:c.29C>T'


def test_a_c_change_does_not_follow_its_p_change_onto_the_transcript_of_a_dismissed_protein(
    references: variant_reference.References,
) -> None:
    # The paper prints only the protein NP_000103.1, which NM_000103.1 encodes; the c. mention dismisses the protein.
    c_mention = _mention('NM_000101.1:c.29C>T', verbatim='c.29C>T', gene='GENE1', line=2)
    c_mention.dismissed_accessions.add(accession='NP_000103.1', reason='the expression construct')
    p_mention = _mention('NP_000103.1:p.Thr10Ile', verbatim='p.Thr10Ile', gene='GENE1', line=2)
    completed, verdicts, _ = _validate(
        references, c_mention, p_mention, text='GENE1 construct NP_000103.1\nc.29C>T p.Thr10Ile\n'
    )

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000101.1:c.29C>T'


def test_a_strand_rewrite_complementing_a_to_t_is_not_a_reversal_of_the_printed_change(
    references: variant_reference.References,
) -> None:
    # c.10 is A on NM_000101.1; the paper prints the other strand's bases, T>A.
    candidate = variants_pb2.Candidate(hgvs='NM_000101.1:c.10A>T')
    candidate.rewrites.add(kind=variants_pb2.REWRITE_KIND_STRAND)
    _, verdicts, _ = _validate(references, _mention(candidate, verbatim='c.10T>A'))

    assert verdicts.mentions[0].candidates[0].outcome == variants_pb2.OUTCOME_VALIDATED


def test_a_transcript_the_fit_singles_out_does_not_anchor_a_mention_that_dismisses_it(
    references: variant_reference.References,
) -> None:
    # The three mentions single out NM_000102.1; the first dismisses it, and c.10A>G holds on MANE too.
    first = _mention('NM_000101.1:c.10A>G', verbatim='c.10A>G')
    first.dismissed_accessions.add(accession='NM_000102.1', reason='an isoform the paper names for other variants')
    completed, verdicts, _ = _validate(
        references,
        first,
        _mention('NM_000102.1:c.20C>T', verbatim='c.20C>T'),
        _mention('NM_000101.1:c.30G>A', verbatim='c.30G>A'),
        text='Results on NM_000102.1.\n',
    )

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000101.1:c.10A>G'


def test_an_older_version_printed_beside_the_accession_unversioned_is_placed_on(
    references: variant_reference.References,
) -> None:
    # c.56C>T holds on NM_000200.1 alone; the paper prints NM_000200 bare (the newest is .3) and at .1.
    mention = _mention('NM_000200.3:c.56C>T', verbatim='c.56C>T', gene='VER1', line=3)
    completed, verdicts, _ = _validate(
        references, mention, text='VER1 (NM_000200)\nNumbered on NM_000200.1.\nc.56C>T\n'
    )

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NM_000200.1:c.56C>T'


def _printed_pair_mentions() -> list[variants_pb2.Mention]:
    """Two c. changes, each on its own printed transcript, that predict one printed p. change, Phe2Leu."""
    c4 = _mention('NM_000200.3:c.4T>C', verbatim='c.4T>C', gene='VER1', line=2)
    c4.dismissed_accessions.add(accession='NM_000201.1', reason='numbers the other row')
    c4.occurrences[0].partner = 'p.Phe2Leu'
    c6 = _mention('NM_000201.1:c.6C>G', verbatim='c.6C>G', gene='VER1', line=3)
    c6.dismissed_accessions.add(accession='NM_000200.3', reason='numbers the other row')
    c6.occurrences[0].partner = 'p.Phe2Leu'
    p = _mention('NP_000200.3:p.Phe2Leu', verbatim='p.Phe2Leu', gene='VER1', line=2)
    p.occurrences.add(line=3, context=variants_pb2.CONTEXT_OBSERVED)
    return [c4, c6, p]


@pytest.mark.parametrize('order', list(itertools.permutations(range(3))))
def test_a_p_change_two_c_changes_settle_is_chosen_alike_whatever_order_they_were_recorded_in(
    references: variant_reference.References, order: tuple[int, ...]
) -> None:
    mentions = [_printed_pair_mentions()[k] for k in order]
    completed, verdicts, _ = _validate(
        references, *mentions, text='Numbered on NM_000200.3 and NM_000201.1.\nrow\nrow\n'
    )

    p = order.index(2)
    assert completed.mentions[p].candidates[verdicts.mentions[p].chosen].hgvs == 'NP_000201.1:p.Phe2Leu'


_OLDER = variant_validate.NamedAllele('NM_000202.1:c.4G>A', variants_pb2.ANCHOR_OTHER_TRANSCRIPT)
_NEWER = variant_validate.NamedAllele('NM_000202.2:c.4G>A', variants_pb2.ANCHOR_OTHER_TRANSCRIPT)


@pytest.mark.parametrize('names', [(_OLDER, _NEWER), (_NEWER, _OLDER)])
def test_an_allele_checked_under_two_names_in_a_paper_takes_the_same_one_whichever_comes_first(
    references: variant_reference.References, names: tuple[variant_validate.NamedAllele, ...]
) -> None:
    # c.4G>A puts the change at one genome position on NM_000202.1 and .2; at one anchor the newer version names it.
    assert variant_validate.name_of(names, references) == 'NM_000202.2:c.4G>A'


def test_an_allele_checked_under_two_names_takes_the_one_on_the_firmer_anchor(
    references: variant_reference.References,
) -> None:
    # The naming order alone would take the newer version; the older is on an accession the paper prints.
    stated = variant_validate.NamedAllele('NM_000202.1:c.4G>A', variants_pb2.ANCHOR_STATED_ACCESSION)

    assert variant_validate.name_of([_NEWER, stated], references) == 'NM_000202.1:c.4G>A'


@pytest.mark.parametrize(
    'written', [('NP_000101.1:p.K2R', 'NP_000101.1:p.Lys2Arg'), ('NP_000101.1:p.Lys2Arg', 'NP_000101.1:p.K2R')]
)
def test_one_allele_written_two_ways_on_one_protein_is_named_in_weavers_spelling(
    references: variant_reference.References, written: tuple[str, str]
) -> None:
    completed, verdicts, _ = _validate(references, _mention(*written, verbatim='K2R'))

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NP_000101.1:p.Lys2Arg'


def test_a_mention_dismissing_the_transcript_the_fit_singles_out_is_not_chosen_there(
    references: variant_reference.References,
) -> None:
    # The three mentions single out NM_000102.1; the first, written on the unnamed NM_000103.1, dismisses it, so it
    # has nothing to be chosen on.
    first = _mention('NM_000103.1:c.10A>G', verbatim='c.10A>G')
    first.dismissed_accessions.add(accession='NM_000102.1', reason='an isoform the paper names for other variants')
    completed, verdicts, _ = _validate(
        references,
        first,
        _mention('NM_000102.1:c.20C>T', verbatim='c.20C>T'),
        _mention('NM_000101.1:c.30G>A', verbatim='c.30G>A'),
        text='Results on NM_000102.1.\n',
    )

    assert verdicts.mentions[0].choice == variants_pb2.CHOICE_NONE
    assert [c.hgvs for c in completed.mentions[0].candidates] == ['NM_000103.1:c.10A>G']


def test_the_protein_of_a_dismissed_fit_transcript_does_not_anchor_a_p_change_on_the_fit(
    references: variant_reference.References,
) -> None:
    # The c. mentions single out NM_000102.1; the p. mention dismisses it, and p.Arg4Gly holds on MANE's protein too.
    p = _mention('NP_000101.1:p.Arg4Gly', verbatim='p.Arg4Gly')
    p.dismissed_accessions.add(accession='NM_000102.1', reason='an isoform the paper names for other variants')
    completed, verdicts, _ = _validate(
        references,
        p,
        _mention('NM_000102.1:c.20C>T', verbatim='c.20C>T', line=2),
        _mention('NM_000101.1:c.30G>A', verbatim='c.30G>A', line=3),
        _mention('NM_000101.1:c.10A>G', verbatim='c.10A>G', line=4),
        text='a\nb\nc\nd\n',
    )

    verdict = verdicts.mentions[0]
    assert completed.mentions[0].candidates[verdict.chosen].hgvs == 'NP_000101.1:p.Arg4Gly'


def test_a_strand_rewrite_that_reverses_the_complemented_printed_change_is_a_reversal(
    references: variant_reference.References,
) -> None:
    # The paper prints C>T at c.10, G>A on the transcript's strand; A>G states that backwards.
    candidate = variants_pb2.Candidate(hgvs='NM_000101.1:c.10A>G')
    candidate.rewrites.add(kind=variants_pb2.REWRITE_KIND_STRAND)
    _, verdicts, _ = _validate(references, _mention(candidate, verbatim='c.10C>T'))

    assert verdicts.mentions[0].candidates[0].outcome == variants_pb2.OUTCOME_REVERSES_PRINTED
