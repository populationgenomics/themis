"""A case analysis run's record as text: entries, an empty list and no record each read as what they are."""

from __future__ import annotations

import pathlib

import pytest
import yaml

from themis.widgets import asset
from themis.widgets.models import candidate_diagnoses_pb2, checklist_pb2
from tools.run_review import rendering, widget_record
from tools.run_review.case_analysis import candidates_record, render, submission
from tools.run_review.tests import candidate_records, clones

Record = candidate_diagnoses_pb2.CandidateDiagnoses
Diagnosis = Record.CandidateDiagnosis
Variant = Record.Variant


def _variant(pos: int, zygosity: Variant.Zygosity = Variant.ZYGOSITY_HETEROZYGOUS) -> Variant:
    return Variant(chrom='chr7', pos=pos, ref='C', alt='T', zygosity=zygosity, origin=Variant.ORIGIN_UNKNOWN)


def _blended() -> Record:
    """Two entries: a pair in trans claimed together with a second diagnosis, then one alternative."""
    return candidate_records.keyed(
        Record(
            ranked=[
                Record.Entry(
                    diagnoses=[
                        Diagnosis(
                            variants=[_variant(2000300), _variant(2000900, Variant.ZYGOSITY_HOMOZYGOUS)],
                            phase=Diagnosis.PHASE_TRANS,
                            disease='Example hearing loss',
                            inheritance=Diagnosis.INHERITANCE_AUTOSOMAL_RECESSIVE,
                        ),
                        Diagnosis(
                            variants=[_variant(3000400)],
                            disease='Example seizure disorder',
                            ontology_id='MONDO:9999900',
                            inheritance=Diagnosis.INHERITANCE_AUTOSOMAL_DOMINANT,
                        ),
                    ]
                ),
                Record.Entry(
                    diagnoses=[
                        Diagnosis(
                            variants=[_variant(4000500)],
                            disease='Example syndrome, type 1',
                            inheritance=Diagnosis.INHERITANCE_AUTOSOMAL_DOMINANT,
                        )
                    ]
                ),
            ]
        )
    )


@pytest.fixture
def clone(tmp_path: pathlib.Path) -> pathlib.Path:
    """A repository standing in for a run's clone, its `main` under `origin/` as the clone tool leaves it."""
    return clones.init(tmp_path / 'clone')


def test_the_final_record_is_rendered_from_the_tip_of_main(clone: pathlib.Path) -> None:
    clones.commit(clone, candidates_record.PATH, asset.encode(candidate_records.empty()))
    clones.commit(clone, candidates_record.PATH, asset.encode(_blended()))
    document = yaml.safe_load(render.record(clone))
    assert document['commit'] == clones.head(clone)
    assert len(document['record']['ranked']) == len(_blended().ranked)


def test_entries_keep_their_rank_and_each_groups_the_diagnoses_it_claims_together(clone: pathlib.Path) -> None:
    clones.commit(clone, candidates_record.PATH, asset.encode(_blended()))
    ranked = yaml.safe_load(render.record(clone))['record']['ranked']
    assert [[diagnosis['disease'] for diagnosis in entry['diagnoses']] for entry in ranked] == [
        [diagnosis.disease for diagnosis in entry.diagnoses] for entry in _blended().ranked
    ]


def test_a_variant_reads_with_its_zygosity_and_a_pair_with_its_phase(clone: pathlib.Path) -> None:
    clones.commit(clone, candidates_record.PATH, asset.encode(_blended()))
    pair, single = yaml.safe_load(render.record(clone))['record']['ranked'][0]['diagnoses']
    assert [variant['zygosity'] for variant in pair['variants']] == ['ZYGOSITY_HETEROZYGOUS', 'ZYGOSITY_HOMOZYGOUS']
    assert pair['phase'] == 'PHASE_TRANS'
    assert 'phase' not in single


def test_a_variant_reads_with_the_origin_that_the_record_states(clone: pathlib.Path) -> None:
    stated = _blended()
    stated.ranked[0].diagnoses[0].variants[0].origin = Variant.ORIGIN_MATERNAL
    stated.ranked[0].diagnoses[0].variants[1].origin = Variant.ORIGIN_BIPARENTAL
    clones.commit(clone, candidates_record.PATH, asset.encode(stated))
    pair = yaml.safe_load(render.record(clone))['record']['ranked'][0]['diagnoses'][0]
    assert [variant['origin'] for variant in pair['variants']] == ['ORIGIN_MATERNAL', 'ORIGIN_BIPARENTAL']


def test_three_variants_of_a_diagnosis_read_in_the_order_the_record_holds_them_under_their_one_phase(
    clone: pathlib.Path,
) -> None:
    diagnosis = Diagnosis(
        variants=[_variant(2000300), _variant(2000900), _variant(2000100)],
        phase=Diagnosis.PHASE_UNKNOWN,
        disease='Example hearing loss',
        inheritance=Diagnosis.INHERITANCE_AUTOSOMAL_RECESSIVE,
    )
    three = candidate_records.keyed(Record(ranked=[Record.Entry(diagnoses=[diagnosis])]))
    clones.commit(clone, candidates_record.PATH, asset.encode(three))
    diagnosis = yaml.safe_load(render.record(clone))['record']['ranked'][0]['diagnoses'][0]
    assert [variant['pos'] for variant in diagnosis['variants']] == [2000300, 2000900, 2000100]
    assert diagnosis['phase'] == 'PHASE_UNKNOWN'


def test_an_entry_and_a_diagnosis_list_a_rating_with_its_reason_only_where_they_state_one(clone: pathlib.Path) -> None:
    rated = _blended()
    rated.ranked[0].diagnoses[1].variant_evidence.CopyFrom(
        Record.Rating(level=Record.STRENGTH_WEAK, reason='One variant found for a recessive disease.')
    )
    rated.ranked[1].phenotype_fit.CopyFrom(
        Record.Rating(level=Record.STRENGTH_MODERATE, reason='The seizures are left open.')
    )
    clones.commit(clone, candidates_record.PATH, asset.encode(rated))
    blended, partly_fitting = yaml.safe_load(render.record(clone))['record']['ranked']
    unrated, thin_evidence = blended['diagnoses']
    assert partly_fitting['phenotype_fit'] == {'level': 'STRENGTH_MODERATE', 'reason': 'The seizures are left open.'}
    assert 'phenotype_fit' not in blended
    assert thin_evidence['variant_evidence'] == {
        'level': 'STRENGTH_WEAK',
        'reason': 'One variant found for a recessive disease.',
    }
    assert 'variant_evidence' not in unrated
    assert 'variant_evidence' not in partly_fitting['diagnoses'][0]


def test_the_call_on_the_list_and_its_summary_are_read_before_the_entries(clone: pathlib.Path) -> None:
    called = _blended()
    called.outcome = Record.OUTCOME_POSSIBLE_CANDIDATE
    called.summary = 'One possible candidate, with its second variant not found.'
    called.set_aside.add(candidate='GENE4', reason='Its variant is common in the population.')
    clones.commit(clone, candidates_record.PATH, asset.encode(called))
    stated = yaml.safe_load(render.record(clone))['record']
    assert list(stated) == ['outcome', 'summary', 'ranked', 'set_aside']
    assert stated['outcome'] == 'OUTCOME_POSSIBLE_CANDIDATE'
    assert stated['summary'] == 'One possible candidate, with its second variant not found.'
    assert stated['set_aside'] == [{'candidate': 'GENE4', 'reason': 'Its variant is common in the population.'}]


def test_the_reasoning_of_an_entry_and_the_terms_it_and_its_diagnoses_name_are_read(clone: pathlib.Path) -> None:
    reasoned = _blended()
    reasoned.ranked[0].rationale = 'Both diagnoses are needed to explain the hearing loss and the seizures.'
    reasoned.ranked[0].against = 'The pair is not confirmed in trans by a parent.'
    reasoned.ranked[0].unexplained_term_ids.extend(['TST:0000003', 'TST:0000004'])
    reasoned.ranked[0].diagnoses[1].explained_term_ids.append('TST:0000005')
    clones.commit(clone, candidates_record.PATH, asset.encode(reasoned))
    entry = yaml.safe_load(render.record(clone))['record']['ranked'][0]
    assert entry['rationale'] == 'Both diagnoses are needed to explain the hearing loss and the seizures.'
    assert entry['against'] == 'The pair is not confirmed in trans by a parent.'
    assert entry['unexplained_term_ids'] == ['TST:0000003', 'TST:0000004']
    assert entry['diagnoses'][1]['explained_term_ids'] == ['TST:0000005']


def test_a_user_s_verdict_note_and_tick_are_read_only_where_one_was_set(clone: pathlib.Path) -> None:
    judged_by_a_user = _blended()
    judged_by_a_user.ranked[1].verdict = Record.VERDICT_NOT_VIABLE
    judged_by_a_user.ranked[1].note = 'The variant is an artefact in the reads.'
    judged_by_a_user.ranked[1].diagnoses[0].variants[0].reads_checked = True
    clones.commit(clone, candidates_record.PATH, asset.encode(judged_by_a_user))
    untouched, judged = yaml.safe_load(render.record(clone))['record']['ranked']
    assert (judged['verdict'], judged['note']) == ('VERDICT_NOT_VIABLE', 'The variant is an artefact in the reads.')
    assert judged['diagnoses'][0]['variants'][0]['reads_checked'] is True
    assert not {'verdict', 'note'} & set(untouched)
    assert 'reads_checked' not in untouched['diagnoses'][0]['variants'][0]


def _facts_line(clone: pathlib.Path, record: Record) -> object:
    """How the rendering of `record` in `clone` lays out the facts of the first variant it ranks."""
    clones.commit(clone, candidates_record.PATH, asset.encode(record))
    return yaml.safe_load(render.record(clone))['record']['ranked'][0]['diagnoses'][0]['variants'][0]['facts']


def _gene_facts_line(clone: pathlib.Path, record: Record) -> object:
    """How the rendering of `record` in `clone` lays out the facts about the gene of the first diagnosis it ranks."""
    clones.commit(clone, candidates_record.PATH, asset.encode(record))
    return yaml.safe_load(render.record(clone))['record']['ranked'][0]['diagnoses'][0]['gene_facts']


def test_the_facts_about_a_variant_read_as_one_line_under_the_variant_that_names_their_blocks(
    clone: pathlib.Path,
) -> None:
    with_facts = _blended()
    with_facts.ranked[0].diagnoses[0].variants[0].facts.CopyFrom(candidate_records.FACTS_FOUND)
    clones.commit(clone, candidates_record.PATH, asset.encode(with_facts))
    with_them, without = yaml.safe_load(render.record(clone))['record']['ranked'][0]['diagnoses'][0]['variants']
    assert with_them['facts'] == 'calls, annotation, population, scores, clinvar, constraint'
    assert 'facts' not in without


def test_a_source_that_answered_that_it_holds_nothing_of_a_variant_reads_as_that_and_not_as_a_block_of_facts(
    clone: pathlib.Path,
) -> None:
    """The population source with no entry for the variant, and ClinVar without a record of it."""
    with_facts = _blended()
    with_facts.ranked[0].diagnoses[0].variants[0].facts.CopyFrom(
        Record.VariantFacts(
            population=Record.Population(source=Record.Source(name='variants')),
            clinvar=Record.ClinVar(no_record=True, source=Record.Source(name='ClinVar.DescribeVariant')),
            gaps=[
                Record.Gap(block=Record.Gap.BLOCK_CALLS, reason='The tables hold no row for the variant.'),
                Record.Gap(block=Record.Gap.BLOCK_SCORES, reason='No predictor covers the variant.'),
            ],
        )
    )
    assert _facts_line(clone, with_facts) == (
        'population (no entry), clinvar (no record); gaps: calls (The tables hold no row for the variant.); scores '
        '(No predictor covers the variant.)'
    )


@pytest.mark.parametrize(
    'population',
    [
        Record.Population(joint=Record.JointCounts(allele_count=3)),
        Record.Population(exomes=Record.CallsetCounts(allele_count=2)),
        Record.Population(genomes=Record.CallsetCounts(allele_count=1)),
    ],
    ids=['the joint counts', 'the exome callset', 'the genome callset'],
)
def test_a_population_block_that_holds_one_line_of_counts_reads_as_a_block_that_is_held(
    clone: pathlib.Path, population: Record.Population
) -> None:
    with_facts = _blended()
    facts = with_facts.ranked[0].diagnoses[0].variants[0].facts
    facts.population.CopyFrom(population)
    facts.population.source.name = 'variants'
    assert _facts_line(clone, with_facts) == 'population'


def test_the_facts_about_a_gene_read_as_one_line_under_its_diagnosis_that_names_the_symbol_and_the_blocks(
    clone: pathlib.Path,
) -> None:
    with_facts = _blended()
    with_facts.ranked[0].diagnoses[0].hgnc_id = 'HGNC:99011'
    with_facts.ranked[0].diagnoses[0].gene_facts.CopyFrom(
        Record.GeneFacts(
            gene_symbol='GENE2',
            validity=[
                Record.Validity(
                    source='An invented curation',
                    statements=[Record.Validity.Statement(classification='Definitive')],
                )
            ],
            validity_source=Record.Source(name='GeneDisease.DescribeGene'),
            gaps=[Record.Gap(block=Record.Gap.BLOCK_PANELS, reason='The panel tables could not be read.')],
        )
    )
    assert _gene_facts_line(clone, with_facts) == (
        'GENE2: validity; gaps: panels (The panel tables could not be read.)'
    )


def test_a_block_that_is_held_and_has_a_gap_reads_among_the_blocks_and_among_the_gaps(clone: pathlib.Path) -> None:
    """The gap of a block that the record holds says what the block lacks."""
    with_facts = _blended()
    with_facts.ranked[0].diagnoses[0].variants[0].facts.CopyFrom(
        Record.VariantFacts(
            population=Record.Population(
                joint=Record.JointCounts(allele_count=3), source=Record.Source(name='variants')
            ),
            gaps=[
                Record.Gap(block=Record.Gap.BLOCK_POPULATION, reason='The tables hold no count of homozygotes.'),
                Record.Gap(block=Record.Gap.BLOCK_CLINVAR, reason='The tables hold no ClinVar column.'),
            ],
        )
    )
    assert _facts_line(clone, with_facts) == (
        'population; gaps: population (The tables hold no count of homozygotes.); clinvar (The tables hold no ClinVar '
        'column.)'
    )


def test_a_list_that_is_empty_beside_its_own_source_reads_as_a_list_with_no_entry(clone: pathlib.Path) -> None:
    """It is told from a block that the record neither holds nor gives a gap for. The facts state no symbol."""
    with_facts = _blended()
    with_facts.ranked[0].diagnoses[0].hgnc_id = 'HGNC:99012'
    with_facts.ranked[0].diagnoses[0].gene_facts.panels_source.name = 'panelapp_australia.entries'
    assert _gene_facts_line(clone, with_facts) == 'panels (no entry in the list)'


def test_calls_that_are_empty_beside_their_source_read_as_a_list_with_no_entry(clone: pathlib.Path) -> None:
    """The source holds the variant and lists no member as sequenced, which is no gap of the calls."""
    with_facts = _blended()
    with_facts.ranked[0].diagnoses[0].variants[0].facts.CopyFrom(
        Record.VariantFacts(calls_source=Record.Source(name='variants'))
    )
    assert _facts_line(clone, with_facts) == 'calls (no entry in the list)'


def test_facts_that_hold_neither_a_block_nor_a_gap_read_as_holding_no_block(clone: pathlib.Path) -> None:
    """A record that breaks no rule can hold them, and the variant is not read as one that holds no facts."""
    with_facts = _blended()
    with_facts.ranked[0].diagnoses[0].variants[0].facts.SetInParent()
    assert _facts_line(clone, with_facts) == 'no block'


def test_an_empty_list_reads_as_a_record_with_no_entry_and_not_as_no_record(clone: pathlib.Path) -> None:
    clones.commit(clone, candidates_record.PATH, asset.encode(candidate_records.empty()))
    text = render.record(clone)
    assert f'# {render.NO_CANDIDATE}\n' in text
    assert yaml.safe_load(text) == {
        'commit': clones.head(clone),
        'record': {'outcome': 'OUTCOME_NO_STRONG_CANDIDATE'},
    }


def test_an_empty_list_at_fault_beside_its_ranking_reads_as_no_candidate_found_as_its_run_submits_it(
    clone: pathlib.Path,
) -> None:
    """The rule of `submission.deciding`, seen from the rendering: the run submits the empty list."""
    faulty = candidate_records.empty()
    faulty.set_aside.add(candidate='GENE6')
    clones.commit(clone, candidates_record.PATH, clones.asset(faulty))
    text = render.record(clone)
    assert f'# {render.NO_CANDIDATE}\n' in text
    assert f'# {rendering.NOT_DRAWN} ' in text
    submitted = submission.of_run(clone, 'instance-a')
    assert isinstance(submitted, submission.Submitted)
    assert submitted.document['ranked'] == []


def test_a_record_with_entries_is_not_said_to_have_found_no_candidate(clone: pathlib.Path) -> None:
    clones.commit(clone, candidates_record.PATH, asset.encode(_blended()))
    text = render.record(clone)
    assert render.NO_CANDIDATE not in text
    assert rendering.NOT_DRAWN not in text


def test_a_record_with_entries_is_rendered_under_a_line_on_how_to_read_each_of_its_fields(
    clone: pathlib.Path,
) -> None:
    clones.commit(clone, candidates_record.PATH, asset.encode(_blended()))
    assert {
        'outcome',
        'ranked',
        'diagnoses',
        'variants',
        'transcript',
        'phase',
        'ontology_id',
        'phenotype_fit',
        'variant_evidence',
        'segregation',
        'explained_term_ids, unexplained_term_ids',
        'explained_features, unexplained_features',
        'verdict, note, reads_checked',
    } <= _explained(render.record(clone))


def _explained(text: str) -> set[str]:
    """The fields that the comment lines at the top of a rendering say how to read."""
    header = [line for line in text.splitlines() if line.startswith('#')]
    return {line.removeprefix('# ').partition(':')[0] for line in header}


def _facts_about_a_variant() -> Record:
    with_facts = _blended()
    with_facts.ranked[1].diagnoses[0].variants[0].facts.SetInParent()
    return with_facts


def _facts_about_a_gene() -> Record:
    with_facts = _blended()
    with_facts.ranked[1].diagnoses[0].hgnc_id = 'HGNC:99011'
    with_facts.ranked[1].diagnoses[0].gene_facts.gene_symbol = 'GENE2'
    return with_facts


@pytest.mark.parametrize(
    'with_facts', [_facts_about_a_variant(), _facts_about_a_gene()], ids=['about a variant', 'about a gene']
)
def test_a_record_that_holds_facts_is_rendered_under_a_line_on_how_to_read_them(
    clone: pathlib.Path, with_facts: Record
) -> None:
    clones.commit(clone, candidates_record.PATH, asset.encode(with_facts))
    assert 'facts, gene_facts' in _explained(render.record(clone))


def test_a_record_that_holds_no_facts_is_rendered_with_no_line_on_how_to_read_them(clone: pathlib.Path) -> None:
    clones.commit(clone, candidates_record.PATH, asset.encode(_blended()))
    assert 'facts, gene_facts' not in _explained(render.record(clone))


def _unphased() -> Record:
    unphased = _blended()
    unphased.ranked[0].diagnoses[0].ClearField('phase')
    return unphased


@pytest.mark.parametrize(
    ('data', 'reading'),
    [
        (asset.encode(_blended()), 'drawn'),
        (asset.encode(candidate_records.empty()), 'drawn'),
        (clones.asset(_unphased()), 'not drawn'),
        (clones.asset(Record()), 'not drawn'),
        (asset.encode(_blended()) + clones.UNKNOWN_FIELD, 'not drawn'),
        (asset.encode(candidate_records.empty()) + clones.UNKNOWN_FIELD, 'not drawn'),
        (b'\xff\xff\xff', 'no record'),
        (clones.checklist_asset(), 'no record'),
    ],
    ids=[
        'a record',
        'an empty list',
        'a record whose ranking breaks a rule',
        'an empty list that states no outcome',
        'a record in another encoding',
        'an empty list in another encoding',
        'bytes that are no asset',
        'another widget',
    ],
)
def test_the_rendering_and_the_submission_read_one_file_alike(clone: pathlib.Path, data: bytes, reading: str) -> None:
    """What the working document draws is submitted, and is rendered with nothing said against it.

    A file that it does not draw for its encoding, or for a rule that the ranking breaks, is rendered under what
    is said against it and submits nothing. An empty list that states no outcome is one of those, and is not said
    to have found no candidate.
    """
    clones.commit(clone, candidates_record.PATH, data)
    if reading == 'no record':
        with pytest.raises(widget_record.RecordError):
            render.record(clone)
        with pytest.raises(widget_record.RecordError):
            submission.of_run(clone, 'instance-a')
        return
    text = render.record(clone)
    if reading == 'drawn':
        assert rendering.NOT_DRAWN not in text
        assert isinstance(submission.of_run(clone, 'instance-a'), submission.Submitted)
    else:
        assert f'# {rendering.NOT_DRAWN} ' in text
        assert render.NO_CANDIDATE not in text
        with pytest.raises(submission.InvalidRecordError):
            submission.of_run(clone, 'instance-a')


def _a_citation_of_no_document() -> Record:
    faulty = _blended()
    faulty.ranked[0].citations.add(doc_id='no-document')
    return faulty


def _a_variant_that_states_no_origin() -> Record:
    faulty = _blended()
    faulty.ranked[0].diagnoses[0].variants[1].ClearField('origin')
    return faulty


@pytest.mark.parametrize(
    ('faulty', 'said'),
    [
        (_a_citation_of_no_document(), 'ranked[0].citations[0].doc_id'),
        (_a_variant_that_states_no_origin(), 'ranked[0].diagnoses[0].variants[1]: a variant states its origin'),
    ],
    ids=['a citation of no document', 'a variant that states no origin'],
)
def test_a_record_at_fault_beside_its_ranking_is_rendered_under_the_fault_and_is_submitted_all_the_same(
    clone: pathlib.Path, faulty: Record, said: str
) -> None:
    """The rule of `submission.deciding`, seen from the rendering: the two readings differ for such a record."""
    clones.commit(clone, candidates_record.PATH, clones.asset(faulty))
    text = render.record(clone)
    assert f'# {rendering.NOT_DRAWN} ' in text
    assert said in text
    assert isinstance(submission.of_run(clone, 'instance-a'), submission.Submitted)


def test_a_run_without_a_commit_is_said_to_have_left_no_record(clone: pathlib.Path) -> None:
    text = render.record(clone)
    assert 'pushed no commit to main' in text
    assert yaml.safe_load(text) == {'commit': None, 'record': None}


def test_a_run_whose_final_revision_holds_no_record_produced_nothing_to_compare(clone: pathlib.Path) -> None:
    clones.commit(clone, 'working_document.md', b'# draft\n')
    text = render.record(clone)
    assert f'holds no `{candidates_record.PATH}`' in text
    assert yaml.safe_load(text) == {'commit': clones.head(clone), 'record': None}


def test_a_record_that_breaks_its_rules_is_still_read_under_the_rule_it_breaks(clone: pathlib.Path) -> None:
    """A run interrupted mid-edit can leave one, and its reader is shown what the run left."""
    clones.commit(clone, candidates_record.PATH, clones.asset(_unphased()))
    text = render.record(clone)
    assert 'two or more variants state a phase' in text
    pair = yaml.safe_load(text)['record']['ranked'][0]['diagnoses'][0]
    assert 'phase' not in pair
    assert len(pair['variants']) == 2


def test_an_enum_number_the_schema_does_not_name_fails_the_rendering(clone: pathlib.Path) -> None:
    newer = _blended()
    newer.ranked[0].diagnoses[0].variants[0].zygosity = 99  # pyright: ignore[reportAttributeAccessIssue]
    clones.commit(clone, candidates_record.PATH, clones.asset(newer))
    with pytest.raises(rendering.RenderError, match=r'Variant\.zygosity enum number\(s\) \[99\]'):
        render.record(clone)


def test_an_enum_number_the_schema_does_not_name_inside_the_facts_fails_the_rendering(
    clone: pathlib.Path,
) -> None:
    """A variant's facts are one line in the rendering, and a block that the line cannot name is not dropped from it."""
    newer = _blended()
    newer.ranked[0].diagnoses[0].variants[0].facts.gaps.add(
        block=99,  # pyright: ignore[reportArgumentType]
        reason='A block of a newer schema.',
    )
    clones.commit(clone, candidates_record.PATH, clones.asset(newer))
    with pytest.raises(rendering.RenderError, match=r'Gap\.block enum number\(s\) \[99\]'):
        render.record(clone)


def test_a_record_path_holding_another_widget_fails(clone: pathlib.Path) -> None:
    clones.commit(clone, candidates_record.PATH, clones.asset(checklist_pb2.Checklist()))
    with pytest.raises(widget_record.RecordError, match=r'not the themis\.widgets\.models\.CandidateDiagnoses asset'):
        render.record(clone)
