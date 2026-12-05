"""transcript_for: the candidate a change printed without an accession is written as, or what the stores say instead."""

from __future__ import annotations

import json
from typing import Any

import pytest

from themis.litcache import variant_reference, variant_tools
from themis.testing import litcache_variants


@pytest.fixture(scope='module')
def references(tmp_path_factory: pytest.TempPathFactory) -> variant_reference.References:
    return litcache_variants.build_references(tmp_path_factory.mktemp('variant-transcript-for-refs'))


def _ask(
    references: variant_reference.References,
    markdown: str,
    *,
    gene: str = 'GENE1',
    c: str | None = None,
    p: str | None = None,
    dismissed: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    toolbox = variant_tools.Toolbox(references, rendering=markdown, reads_rendering=True, pdf_bytes=None, hits=None)
    answer = toolbox.call('transcript_for', {'gene': gene, 'c': c, 'p': p, 'dismissed': dismissed or []})
    assert isinstance(answer, str)
    return json.loads(answer)


def test_a_change_holding_on_mane_is_written_there_when_the_paper_prints_no_accession(
    references: variant_reference.References,
) -> None:
    answer = _ask(references, 'GENE1 c.30C>T was found.\n', c='c.30C>T')

    assert answer['c'] == {'candidate': 'NM_000101.1:c.30C>T', 'on': 'MANE'}


def test_a_change_holding_on_a_printed_accession_is_written_there_before_mane(
    references: variant_reference.References,
) -> None:
    # c.30C>T holds on MANE NM_000101.1 and on NM_000103.1, which the paper prints.
    answer = _ask(references, 'GENE1 was numbered on NM_000103.1.\n', c='c.30C>T')

    assert answer['c'] == {'candidate': 'NM_000103.1:c.30C>T', 'on': 'stated accession'}


def test_a_dismissed_printed_accession_is_passed_over(references: variant_reference.References) -> None:
    answer = _ask(
        references,
        'GENE1 was numbered on NM_000103.1.\n',
        c='c.30C>T',
        dismissed=[{'accession': 'NM_000103.1', 'reason': 'the expression construct'}],
    )

    assert answer['c'] == {'candidate': 'NM_000101.1:c.30C>T', 'on': 'MANE'}


def test_a_dismissed_accession_the_paper_does_not_print_is_refused(references: variant_reference.References) -> None:
    with pytest.raises(variant_tools.ToolInputError, match='not an accession the paper prints'):
        _ask(
            references,
            'GENE1 c.30C>T was found.\n',
            c='c.30C>T',
            dismissed=[{'accession': 'NM_000103.1', 'reason': 'the expression construct'}],
        )


def test_a_change_holding_only_on_an_unnamed_transcript_is_not_written_there_without_its_protein(
    references: variant_reference.References,
) -> None:
    # c.30 is G on NM_000102.1 alone; MANE has C, the complement of the printed G.
    answer = _ask(references, 'GENE1 c.30G>A was found.\n', c='c.30G>A')

    facts = answer['c']
    assert facts['choice'] == 'none'
    assert [h['transcript'] for h in facts['holds_on']] == ['NM_000102.1']
    assert facts['mane'] == {'transcript': 'NM_000101.1', 'check': 'reference disagrees', 'base_at_position': 'C'}
    assert facts['complemented_on_mane']['candidate'] == 'NM_000101.1:c.30C>T'
    assert facts['complemented_on_mane']['check'] == 'validated'


def test_a_p_change_is_written_in_three_letter_form_on_the_mane_protein(
    references: variant_reference.References,
) -> None:
    # c.1..3 is ATG and c.4..6 AAA on every GENE1 transcript: Lys2.
    answer = _ask(references, 'GENE1 K2R was found.\n', p='p.K2R')

    assert answer['p'] == {'candidate': 'NP_000101.1:p.Lys2Arg', 'on': 'MANE'}


def test_a_change_without_its_level_prefix_is_refused(references: variant_reference.References) -> None:
    with pytest.raises(variant_tools.ToolInputError, match=r'c: give the c\. change'):
        _ask(references, 'GENE1 30C>T was found.\n', c='30C>T')


def test_a_paper_without_a_rendering_is_not_offered_transcript_for(references: variant_reference.References) -> None:
    toolbox = variant_tools.Toolbox(references, rendering=None, reads_rendering=False, pdf_bytes=b'%PDF', hits=None)

    assert 'transcript_for' not in {tool['name'] for tool in toolbox.definitions}
    with pytest.raises(variant_tools.ToolInputError, match='no tool is named transcript_for'):
        toolbox.call('transcript_for', {'gene': 'GENE1', 'c': 'c.30C>T', 'p': None, 'dismissed': []})


def test_the_protein_of_a_printed_transcript_can_be_dismissed(references: variant_reference.References) -> None:
    answer = _ask(
        references,
        'GENE1 was numbered on NM_000103.1.\n',
        p='p.K2R',
        dismissed=[{'accession': 'NP_000103.1', 'reason': 'the expression construct'}],
    )

    assert answer['p'] == {'candidate': 'NP_000101.1:p.Lys2Arg', 'on': 'MANE'}


def test_a_p_change_does_not_follow_its_c_change_onto_a_dismissed_protein(
    references: variant_reference.References,
) -> None:
    answer = _ask(
        references,
        'GENE1 was numbered on NM_000103.1.\n',
        c='c.29C>T',
        p='p.Thr10Ile',
        dismissed=[{'accession': 'NP_000103.1', 'reason': 'the expression construct'}],
    )

    # NM_000103.1 encodes NP_000103.1; without the dismissal the p. change would follow the c. change there.
    assert answer['p'] == {'candidate': 'NP_000101.1:p.Thr10Ile', 'on': 'MANE'}


def test_a_position_past_the_end_of_mane_reports_no_base_there(references: variant_reference.References) -> None:
    answer = _ask(references, 'GENE1 c.99999C>T was found.\n', c='c.99999C>T')

    assert 'base_at_position' not in answer['c']['mane']
    assert 'complemented_on_mane' not in answer['c']


def test_a_change_in_a_gene_without_mane_or_a_printed_accession_is_not_chosen_alone(
    references: variant_reference.References,
) -> None:
    # VER1 has no MANE transcript; c.5T>C holds on NM_000200.3 and NM_000201.1, at different genome positions.
    toolbox = variant_tools.Toolbox(
        references, rendering='VER1 c.5T>C was found.\n', reads_rendering=True, pdf_bytes=None, hits=None
    )
    answer = json.loads(
        str(toolbox.call('transcript_for', {'gene': 'VER1', 'c': 'c.5T>C', 'p': None, 'dismissed': []}))
    )

    assert answer['c']['choice'] == 'none'
    assert answer['c']['grch38_positions'] == 2


def test_a_change_that_does_not_parse_is_refused_for_a_gene_without_mane(
    references: variant_reference.References,
) -> None:
    toolbox = variant_tools.Toolbox(
        references, rendering='VER1 was studied.\n', reads_rendering=True, pdf_bytes=None, hits=None
    )

    with pytest.raises(variant_tools.ToolInputError, match='does not parse'):
        toolbox.call('transcript_for', {'gene': 'VER1', 'c': 'c.garbage', 'p': None, 'dismissed': []})


def test_a_c_change_is_written_on_the_transcript_encoding_the_protein_the_paper_prints_for_a_gene_without_mane(
    references: variant_reference.References,
) -> None:
    # VER1 has no MANE transcript; NM_000201.1 encodes NP_000201.1.
    answer = _ask(references, 'VER1 protein NP_000201.1\nc.5T>C p.Phe2Ser\n', gene='VER1', c='c.5T>C', p='p.Phe2Ser')

    assert answer['c']['candidate'] == 'NM_000201.1:c.5T>C'


def test_a_change_without_a_protein_prediction_still_reports_its_genome_position(
    references: variant_reference.References,
) -> None:
    # c.30C= names no change, so it is not chosen; it projects to the genome but predicts no protein change.
    answer = _ask(references, 'GENE1 c.30C= was found.\n', c='c.30C=')

    mane = next(h for h in answer['c']['holds_on'] if h['transcript'] == 'NM_000101.1')
    assert mane['grch38'] == 'NC_000001.11:g.206C='
    assert mane['predicts'] == 'not projected'


def test_a_c_change_in_a_gene_without_mane_is_chosen_where_it_predicts_its_printed_protein_change(
    references: variant_reference.References,
) -> None:
    # VER1 has no MANE transcript; c.106C>A holds on ENST00000000205.1 alone, where it predicts p.Leu36Met.
    answer = _ask(references, 'VER1 c.106C>A p.Leu36Met\n', gene='VER1', c='c.106C>A', p='p.Leu36Met')

    assert answer['c']['candidate'] == 'ENST00000000205.1:c.106C>A'


def test_a_c_change_is_written_on_the_transcript_encoding_a_printed_protein_at_a_superseded_version(
    references: variant_reference.References,
) -> None:
    # NM_000200.1 encodes NP_000200.1; the current transcript is NM_000200.3.
    answer = _ask(references, 'VER1 protein NP_000200.1\nc.5T>C p.Phe2Ser\n', gene='VER1', c='c.5T>C', p='p.Phe2Ser')

    assert answer['c']['candidate'] == 'NM_000200.1:c.5T>C'


def test_an_intronic_substitution_printed_with_the_other_strands_bases_is_given_complemented_on_mane(
    references: variant_reference.References,
) -> None:
    # c.24+2 is T on MANE, in the splice donor after exon 1; the paper prints the other strand's A>G.
    answer = _ask(references, 'GENE1 c.24+2A>G was found.\n', c='c.24+2A>G')

    facts = answer['c']
    assert facts['complemented_on_mane']['candidate'] == 'NM_000101.1:c.24+2T>C'
    assert facts['complemented_on_mane']['check'] == 'validated'
