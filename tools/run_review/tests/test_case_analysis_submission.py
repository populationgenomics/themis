"""Candidate diagnoses as a submission to an evaluation: what the contract accepts converts, and nothing else.

The record's contract and the evaluation's specification are held to each other over the contract's own case file:
every record the contract accepts becomes a document that states its ranking value for value and breaks no rule
of the specification, and every one it refuses becomes none. The records built here state all that a record holds
beside its ranking (`candidate_records.judged`), so a document equal to the ranking shows that none of it is
submitted.
"""

from __future__ import annotations

import copy
import json
import pathlib
from collections.abc import Callable, Mapping, Sequence
from typing import cast

import protovalidate
import pytest
from google.protobuf import descriptor, json_format, message

from themis.widgets import asset
from themis.widgets.models import candidate_diagnoses_pb2
from themis.widgets.tests import case_files
from tools.run_review import widget_record
from tools.run_review.case_analysis import candidates_record, submission
from tools.run_review.tests import candidate_records, clones, submission_rules

Record = candidate_diagnoses_pb2.CandidateDiagnoses
Diagnosis = Record.CandidateDiagnosis
Variant = Record.Variant

_INSTANCE = 'instance-a'
_CASES = json.loads(case_files.CANDIDATE_DIAGNOSES_CASES.read_text('utf-8'))['cases']
_REFUSED = [case for case in _CASES if case['rules']]

# The specification's word for each member that states something, by the member's name.
_ZYGOSITY_WORDS = {
    'ZYGOSITY_HETEROZYGOUS': 'heterozygous',
    'ZYGOSITY_HOMOZYGOUS': 'homozygous',
    'ZYGOSITY_HEMIZYGOUS': 'hemizygous',
    'ZYGOSITY_UNKNOWN': 'unknown',
    'ZYGOSITY_HOMOPLASMIC': 'homoplasmic',
    'ZYGOSITY_HETEROPLASMIC': 'heteroplasmic',
}
_PHASE_WORDS = {'PHASE_TRANS': 'trans', 'PHASE_CIS': 'cis', 'PHASE_UNKNOWN': 'unknown'}
_INHERITANCE_WORDS = {
    'INHERITANCE_AUTOSOMAL_DOMINANT': 'AD',
    'INHERITANCE_AUTOSOMAL_RECESSIVE': 'AR',
    'INHERITANCE_X_LINKED_DOMINANT': 'XLD',
    'INHERITANCE_X_LINKED_RECESSIVE': 'XLR',
    'INHERITANCE_MITOCHONDRIAL': 'MT',
    'INHERITANCE_IMPRINTED': 'IMPRINTED',
}
_PARENT_OF_ORIGIN_WORDS = {'PARENT_OF_ORIGIN_PATERNAL': 'paternal', 'PARENT_OF_ORIGIN_MATERNAL': 'maternal'}
_DISOMY_WORDS = {'DISOMY_ISODISOMY': 'isodisomy', 'DISOMY_HETERODISOMY': 'heterodisomy', 'DISOMY_MIXED': 'mixed'}


def _parsed(record: Mapping[str, object]) -> Record:
    return json_format.ParseDict(dict(record), Record())


def _variant(pos: int = 2000300, **fields: object) -> Variant:
    stated = {
        'chrom': 'chr7',
        'pos': pos,
        'ref': 'C',
        'alt': 'T',
        'zygosity': 'ZYGOSITY_HETEROZYGOUS',
        'origin': 'ORIGIN_UNKNOWN',
    } | fields
    return json_format.ParseDict(stated, Variant())


def _deletion(alt: str = '<DEL>') -> Variant:
    return _variant(2004500, ref='T', alt=alt, end=2009800)


def _disomy(**fields: object) -> Variant:
    """A uniparental disomy of the whole of chr15 from the father, with `fields` laid over it."""
    stated = {
        'chrom': 'chr15',
        'pos': 1,
        'ref': 'N',
        'alt': '<UPD>',
        'end': 101991189,
        'parent_of_origin': 'PARENT_OF_ORIGIN_PATERNAL',
    } | fields
    return json_format.ParseDict(stated, Variant())


def _imprinted(disomy: Variant) -> Diagnosis:
    """The diagnosis that is the uniparental disomy `disomy` itself."""
    return _diagnosis([disomy], disease='Example imprinting disorder', inheritance='INHERITANCE_IMPRINTED')


def _diagnosis(variants: Sequence[Variant] | None = None, **fields: object) -> Diagnosis:
    """One diagnosis of one variant that breaks no rule, with `variants` and `fields` laid over it."""
    stated = {'disease': 'Example syndrome, type 1', 'inheritance': 'INHERITANCE_AUTOSOMAL_DOMINANT'} | fields
    diagnosis = json_format.ParseDict(stated, Diagnosis())
    diagnosis.variants.extend([_variant()] if variants is None else variants)
    return diagnosis


def _answer(*diagnoses: Diagnosis) -> Record:
    """The ranking of one entry that claims `diagnoses` together, with no key and nothing else stated."""
    return Record(ranked=[Record.Entry(diagnoses=diagnoses)])


def _of(*diagnoses: Diagnosis) -> Record:
    """The record of one entry that claims `diagnoses` together, with all that a record states beside its ranking."""
    return candidate_records.judged(_answer(*diagnoses))


def _three_entries_that_all_differ() -> Record:
    """Entries, diagnoses and variants that no reordering, and no change to one value, turns into one another."""
    blended = Record.Entry(
        diagnoses=[
            _diagnosis(
                [_variant(2000300, ref='CAG', alt='C'), _deletion()],
                phase='PHASE_TRANS',
                disease='First disease',
                ontology_id='MONDO:9999901',
                inheritance='INHERITANCE_AUTOSOMAL_RECESSIVE',
            ),
            _diagnosis(
                [_variant(3000400, chrom='chrX', ref='A', alt='ATG', zygosity='ZYGOSITY_HEMIZYGOUS')],
                disease='Second disease',
                inheritance='INHERITANCE_X_LINKED_RECESSIVE',
            ),
        ]
    )
    on_y = _diagnosis(
        [_variant(4000500, chrom='chrY', ref='TC', alt='GA', zygosity='ZYGOSITY_HEMIZYGOUS')],
        disease='Third disease',
        ontology_id='OMIM:000002',
    )
    mitochondrial = _diagnosis(
        [
            _variant(5000, chrom='chrM', ref='A', alt='G', zygosity='ZYGOSITY_HETEROPLASMIC'),
            _variant(6000, chrom='chrM', ref='AT', alt='A', zygosity='ZYGOSITY_HOMOPLASMIC'),
        ],
        phase='PHASE_UNKNOWN',
        disease='  A label with spaces around it  ',
        inheritance='INHERITANCE_MITOCHONDRIAL',
    )
    return candidate_records.judged(Record(ranked=[blended, *_answer(on_y).ranked, *_answer(mitochondrial).ranked]))


# Letters outside ASCII, one of them written as a letter and a combining accent, two spaces in a row and a full stop.
_LABEL = f'Zz  Störung der Atmungskette, forme e{chr(0x0301)}tendue.'


def _five_entries_in_no_order() -> Record:
    """Entries and diagnoses that are sorted under no key a conversion could sort them by.

    The entries are out of order by their number of diagnoses, by label and by whether an ontology id is stated,
    and the diagnoses of an entry by label, by mode of inheritance and by number of variants. The last two
    entries differ.
    """

    def single(pos: int, disease: str, inheritance: str, ontology_id: str = '') -> Diagnosis:
        variants = [_variant(pos)]
        return _diagnosis(variants, disease=disease, inheritance=f'INHERITANCE_{inheritance}', ontology_id=ontology_id)

    def pair(pos: int, disease: str, inheritance: str, ontology_id: str = '') -> Diagnosis:
        variants = [_variant(pos), _variant(pos + 700)]
        return _diagnosis(
            variants,
            phase='PHASE_CIS',
            disease=disease,
            inheritance=f'INHERITANCE_{inheritance}',
            ontology_id=ontology_id,
        )

    far_along_chr13 = _diagnosis(
        [_variant(114_000_001, chrom='chr13')],
        disease='Kk disease',
        inheritance='INHERITANCE_MITOCHONDRIAL',
        ontology_id='ORPHA:000003',
    )
    entries = [
        [
            pair(1000, 'Mm disease', 'AUTOSOMAL_RECESSIVE', 'MONDO:9999901'),
            single(3000, 'Bb disease', 'X_LINKED_DOMINANT'),
        ],
        [single(4000, _LABEL, 'AUTOSOMAL_DOMINANT')],
        [
            far_along_chr13,
            pair(6000, 'Aa disease', 'AUTOSOMAL_DOMINANT'),
            single(8000, 'Tt disease', 'X_LINKED_RECESSIVE', 'OMIM:000004'),
        ],
        [pair(9000, 'Cc disease', 'AUTOSOMAL_RECESSIVE', 'MONDO:9999905')],
        [
            single(11000, 'Yy disease', 'X_LINKED_DOMINANT'),
            single(12000, 'Dd disease', 'AUTOSOMAL_DOMINANT', 'OMIM:000006'),
        ],
    ]
    return candidate_records.judged(Record(ranked=[Record.Entry(diagnoses=diagnoses) for diagnoses in entries]))


_ACCEPTED = [case for case in _CASES if not case['rules']]
_FURTHER = [
    pytest.param(_three_entries_that_all_differ(), id='three entries that all differ'),
    pytest.param(_five_entries_in_no_order(), id='five entries in no order'),
]
_CONVERTED = [*(pytest.param(_parsed(case['record']), id=case['name']) for case in _ACCEPTED), *_FURTHER]
# The accepted records that hold no uniparental disomy, which `_stated` says a second time. What a uniparental
# disomy becomes is given as literals, in the tests of one further down.
_STATED = [
    *(
        pytest.param(_parsed(case['record']), id=case['name'])
        for case in _ACCEPTED
        if '<UPD>' not in json.dumps(case['record'])
    ),
    *_FURTHER,
]


def _stated_variant(variant: Variant) -> dict[str, object]:
    stated: dict[str, object] = {'chrom': variant.chrom, 'pos': variant.pos, 'ref': variant.ref, 'alt': variant.alt}
    if variant.alt.startswith('<'):
        stated['end'] = variant.end
    stated['zygosity'] = _ZYGOSITY_WORDS[Variant.Zygosity.Name(variant.zygosity)]
    return stated


def _stated_diagnosis(diagnosis: Diagnosis) -> dict[str, object]:
    stated: dict[str, object] = {'variants': [_stated_variant(variant) for variant in diagnosis.variants]}
    if len(diagnosis.variants) >= 2:
        stated['phase'] = _PHASE_WORDS[Diagnosis.Phase.Name(diagnosis.phase)]
    stated['disease'] = diagnosis.disease
    if diagnosis.ontology_id:
        stated['ontology_id'] = diagnosis.ontology_id
    stated['inheritance'] = _INHERITANCE_WORDS[Diagnosis.Inheritance.Name(diagnosis.inheritance)]
    return stated


def _stated(record: Record, instance: str) -> dict[str, object]:
    """What the specification has a submission state for `record`, said here a second time from its own text.

    The keys are in the order of the specification's own examples, so the text of the two can be compared.
    """
    return {
        'instance': instance,
        'ranked': [
            {'diagnoses': [_stated_diagnosis(diagnosis) for diagnosis in entry.diagnoses]} for entry in record.ranked
        ],
    }


def _only_diagnosis(document: submission.Json) -> dict[str, object]:
    [entry] = _list(document['ranked'])
    [diagnosis] = _list(_object(entry)['diagnoses'])
    return _object(diagnosis)


def _list(value: object) -> list[object]:
    assert isinstance(value, list)
    return value


def _object(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return value


@pytest.mark.parametrize('record', _STATED)
def test_a_record_its_contract_accepts_is_stated_value_for_value_at_every_position(record: Record) -> None:
    """Every entry, diagnosis and variant at its place, every value as the record holds it, the keys in order."""
    document = submission.document(record, _INSTANCE)
    assert document == _stated(record, _INSTANCE)
    assert json.dumps(document) == json.dumps(_stated(record, _INSTANCE))


@pytest.mark.parametrize('record', _CONVERTED)
def test_a_record_its_contract_accepts_is_a_submission_the_specification_accepts(record: Record) -> None:
    document = submission.document(record, _INSTANCE)
    assert submission_rules.broken(document, _INSTANCE) == []
    assert json.loads(json.dumps(document)) == document


def _ranking_alone(record: Record) -> Record:
    """What `record` ranks and nothing else that it states, said a second time field by field.

    The fields are those that the specification gives a submission a key for, so a variant states no origin. Each
    entry, diagnosis and variant has its place in its list as its key, and a list with no entry keeps its outcome,
    which the contract's rule for an empty list reads.
    """
    alone = Record() if record.ranked else Record(outcome=record.outcome)
    for rank, entry in enumerate(record.ranked):
        kept = alone.ranked.add(id=f'entry-{rank}')
        for place, diagnosis in enumerate(entry.diagnoses):
            claim = kept.diagnoses.add(
                id=f'diagnosis-{place}',
                phase=diagnosis.phase,
                disease=diagnosis.disease,
                ontology_id=diagnosis.ontology_id,
                inheritance=diagnosis.inheritance,
            )
            for position, variant in enumerate(diagnosis.variants):
                claim.variants.add(
                    id=f'variant-{position}',
                    chrom=variant.chrom,
                    pos=variant.pos,
                    ref=variant.ref,
                    alt=variant.alt,
                    end=variant.end,
                    zygosity=variant.zygosity,
                    parent_of_origin=variant.parent_of_origin,
                    disomy=variant.disomy,
                )
    return alone


# The rule of the contract that has a variant state its origin, a field that the specification gives no key.
_ORIGIN_IS_STATED = 'variant.origin_unless_upd'


def _ranking_rules_broken(record: Record) -> list[str]:
    """The id of each rule of the contract that what `record` ranks breaks, taken alone; none for a ranking it accepts.

    The rule that a variant states its origin is none of them: a ranking states no origin.
    """
    broken = [violation.proto.rule_id for violation in protovalidate.collect_violations(_ranking_alone(record))]
    return [rule for rule in broken if rule != _ORIGIN_IS_STATED]


def test_the_second_statement_of_a_submission_is_the_document_the_specification_writes_for_a_record() -> None:
    """`_stated` is held to a literal, so that a fault it shares with the conversion does not pass unseen."""
    pair = _diagnosis(
        [_variant(2000300, chrom='chr7', ref='C', alt='T'), _variant(2004500, ref='T', alt='<DEL>', end=2009800)],
        phase='PHASE_TRANS',
        disease='Example syndrome, type 1',
        ontology_id='MONDO:9999900',
        inheritance='INHERITANCE_AUTOSOMAL_RECESSIVE',
    )
    on_x = _diagnosis(
        [_variant(3000400, chrom='chrX', ref='A', alt='ATG', zygosity='ZYGOSITY_HEMIZYGOUS')],
        disease='Example myopathy',
        inheritance='INHERITANCE_X_LINKED_RECESSIVE',
    )
    record = Record(ranked=[*_answer(pair).ranked, *_answer(on_x).ranked])
    assert json.dumps(_stated(record, 'instance-b')) == (
        '{"instance": "instance-b", "ranked": ['
        '{"diagnoses": [{"variants": ['
        '{"chrom": "chr7", "pos": 2000300, "ref": "C", "alt": "T", "zygosity": "heterozygous"}, '
        '{"chrom": "chr7", "pos": 2004500, "ref": "T", "alt": "<DEL>", "end": 2009800, "zygosity": "heterozygous"}], '
        '"phase": "trans", "disease": "Example syndrome, type 1", "ontology_id": "MONDO:9999900", '
        '"inheritance": "AR"}]}, '
        '{"diagnoses": [{"variants": ['
        '{"chrom": "chrX", "pos": 3000400, "ref": "A", "alt": "ATG", "zygosity": "hemizygous"}], '
        '"disease": "Example myopathy", "inheritance": "XLR"}]}]}'
    )


def test_the_second_statement_of_what_decides_holds_the_ranking_under_keys_of_its_own_and_nothing_else() -> None:
    """`_ranking_alone` is held to a literal, for a record that states all a record holds beside its ranking."""
    pair = _diagnosis(
        [_variant(2000300, chrom='chr7', ref='C', alt='T'), _variant(2004500, ref='T', alt='<DEL>', end=2009800)],
        phase='PHASE_CIS',
        disease='Example syndrome, type 1',
        ontology_id='MONDO:9999900',
        inheritance='INHERITANCE_AUTOSOMAL_DOMINANT',
    )
    assert _ranking_alone(_of(pair)) == Record(
        ranked=[
            Record.Entry(
                id='entry-0',
                diagnoses=[
                    Diagnosis(
                        id='diagnosis-0',
                        variants=[
                            Variant(
                                id='variant-0',
                                chrom='chr7',
                                pos=2000300,
                                ref='C',
                                alt='T',
                                zygosity=Variant.ZYGOSITY_HETEROZYGOUS,
                            ),
                            Variant(
                                id='variant-1',
                                chrom='chr7',
                                pos=2004500,
                                ref='T',
                                alt='<DEL>',
                                end=2009800,
                                zygosity=Variant.ZYGOSITY_HETEROZYGOUS,
                            ),
                        ],
                        phase=Diagnosis.PHASE_CIS,
                        disease='Example syndrome, type 1',
                        ontology_id='MONDO:9999900',
                        inheritance=Diagnosis.INHERITANCE_AUTOSOMAL_DOMINANT,
                    )
                ],
            )
        ]
    )


def test_the_second_statement_of_what_decides_keeps_the_outcome_of_a_list_with_no_entry() -> None:
    called = Record(outcome=Record.OUTCOME_NO_STRONG_CANDIDATE, summary='The search found no candidate.')
    assert _ranking_alone(called) == Record(outcome=Record.OUTCOME_NO_STRONG_CANDIDATE)


# The rule of the contract that an enum number breaks which its vocabulary, as these stubs have it, lacks.
_NUMBER_OUTSIDE_THE_VOCABULARY = 'enum.defined_only'
_REFUSED_RECORDS = [(str(case['name']), _parsed(case['record'])) for case in _REFUSED]
# The contract's refused records, by what the contract says of what they rank, taken alone: that it breaks a rule,
# that it holds a number its vocabulary lacks, or nothing.
_RANKING_BREAKS_A_RULE = [
    pytest.param(record, id=name)
    for name, record in _REFUSED_RECORDS
    if _ranking_rules_broken(record) and _NUMBER_OUTSIDE_THE_VOCABULARY not in _ranking_rules_broken(record)
]
_RANKING_HOLDS_A_NUMBER_ITS_VOCABULARY_LACKS = [
    pytest.param(record, id=name)
    for name, record in _REFUSED_RECORDS
    if _NUMBER_OUTSIDE_THE_VOCABULARY in _ranking_rules_broken(record)
]
_FAULT_BESIDE_THE_RANKING = [
    pytest.param(record, id=name) for name, record in _REFUSED_RECORDS if not _ranking_rules_broken(record)
]


def test_the_case_file_holds_records_of_every_kind() -> None:
    assert len(_CONVERTED) > len(_STATED) > len(_FURTHER)
    assert _RANKING_BREAKS_A_RULE
    assert _RANKING_HOLDS_A_NUMBER_ITS_VOCABULARY_LACKS
    assert _FAULT_BESIDE_THE_RANKING


@pytest.mark.parametrize('record', _RANKING_BREAKS_A_RULE)
def test_a_record_whose_ranking_breaks_a_rule_of_the_contract_is_the_run_s_fault_and_no_submission(
    record: Record,
) -> None:
    with pytest.raises(submission.InvalidRecordError):
        submission.document(record, _INSTANCE)


@pytest.mark.parametrize('record', _RANKING_HOLDS_A_NUMBER_ITS_VOCABULARY_LACKS)
def test_a_record_whose_ranking_holds_a_number_its_vocabulary_lacks_is_the_tooling_s_fault_and_no_submission(
    record: Record,
) -> None:
    """Such a number is one that a newer schema declares, whatever rule the ranking breaks beside it."""
    with pytest.raises(submission.UnmappedError):
        submission.document(record, _INSTANCE)


@pytest.mark.parametrize('record', _FAULT_BESIDE_THE_RANKING)
def test_a_record_the_contract_refuses_for_a_fault_beside_its_ranking_submits_what_the_ranking_alone_does(
    record: Record,
) -> None:
    """The rule of `submission.deciding`: a fault that the evaluation never reads costs the run no submission."""
    assert submission.document(record, _INSTANCE) == submission.document(_ranking_alone(record), _INSTANCE)
    assert submission.beside(record) is not None


@pytest.mark.parametrize(('member', 'word'), _ZYGOSITY_WORDS.items())
def test_a_variant_states_its_zygosity_in_the_submission_s_word(member: str, word: str) -> None:
    document = submission.document(_of(_diagnosis([_variant(zygosity=member)])), _INSTANCE)
    [variant] = _list(_only_diagnosis(document)['variants'])
    assert _object(variant)['zygosity'] == word


@pytest.mark.parametrize(('member', 'word'), _PHASE_WORDS.items())
def test_a_pair_states_its_phase_in_the_submission_s_word(member: str, word: str) -> None:
    pair = _diagnosis([_variant(), _variant(2000900)], phase=member)
    assert _only_diagnosis(submission.document(_of(pair), _INSTANCE))['phase'] == word


@pytest.mark.parametrize(('member', 'word'), _PHASE_WORDS.items())
def test_three_variants_state_their_one_phase_in_the_submission_s_word(member: str, word: str) -> None:
    three = _diagnosis([_variant(), _variant(2000900), _variant(2001500)], phase=member)
    assert _only_diagnosis(submission.document(_of(three), _INSTANCE))['phase'] == word


@pytest.mark.parametrize(('member', 'word'), _PHASE_WORDS.items())
def test_variants_on_two_chromosomes_state_the_phase_that_the_record_holds_for_them(member: str, word: str) -> None:
    """The contract's word for them is `unknown`, and a record that holds another is stated as it stands."""
    apart = _diagnosis([_variant(2000300, chrom='chr7'), _variant(3000400, chrom='chr9')], phase=member)
    assert _only_diagnosis(submission.document(_of(apart), _INSTANCE))['phase'] == word


@pytest.mark.parametrize(('member', 'word'), _PHASE_WORDS.items())
def test_variants_on_chrm_state_the_phase_that_the_record_holds_for_them(member: str, word: str) -> None:
    """The contract's word for them is `unknown`, and a record that holds another is stated as it stands."""
    mitochondrial = _diagnosis(
        [
            _variant(5000, chrom='chrM', zygosity='ZYGOSITY_HOMOPLASMIC'),
            _variant(6000, chrom='chrM', zygosity='ZYGOSITY_HETEROPLASMIC'),
        ],
        phase=member,
        inheritance='INHERITANCE_MITOCHONDRIAL',
    )
    assert _only_diagnosis(submission.document(_of(mitochondrial), _INSTANCE))['phase'] == word


@pytest.mark.parametrize(
    ('positions', 'phase'),
    [
        ([2000300], 'PHASE_UNSPECIFIED'),
        ([2000300, 2000100], 'PHASE_TRANS'),
        ([2000300, 2000100, 2000900], 'PHASE_TRANS'),
        ([2000300, 2000100, 2000900, 2000200, 2000800, 2000400, 2000700, 2000500], 'PHASE_TRANS'),
    ],
    ids=['one variant', 'two', 'three', 'eight'],
)
def test_a_diagnosis_states_each_of_its_variants_at_the_place_the_record_holds_it(
    positions: list[int], phase: str
) -> None:
    diagnosis = _diagnosis([_variant(pos) for pos in positions], phase=phase)
    stated = _list(_only_diagnosis(submission.document(_of(diagnosis), _INSTANCE))['variants'])
    assert [_object(variant)['pos'] for variant in stated] == positions


@pytest.mark.parametrize(
    'origin',
    ['ORIGIN_DE_NOVO', 'ORIGIN_MATERNAL', 'ORIGIN_PATERNAL', 'ORIGIN_BIPARENTAL', 'ORIGIN_INHERITED', 'ORIGIN_UNKNOWN'],
)
def test_a_variant_is_stated_key_for_key_with_no_word_for_the_origin_that_it_states(origin: str) -> None:
    carried = _variant(2000300, chrom='chr7', ref='C', alt='T', zygosity='ZYGOSITY_HETEROZYGOUS', origin=origin)
    [variant] = _list(_only_diagnosis(submission.document(_of(_diagnosis([carried])), _INSTANCE))['variants'])
    assert json.dumps(variant) == (
        '{"chrom": "chr7", "pos": 2000300, "ref": "C", "alt": "T", "zygosity": "heterozygous"}'
    )


@pytest.mark.parametrize(
    ('member', 'word'),
    [(member, word) for member, word in _INHERITANCE_WORDS.items() if member != 'INHERITANCE_IMPRINTED'],
)
def test_a_diagnosis_states_its_mode_of_inheritance_in_the_submission_s_word(member: str, word: str) -> None:
    document = submission.document(_of(_diagnosis(inheritance=member)), _INSTANCE)
    assert _only_diagnosis(document)['inheritance'] == word


def test_a_uniparental_disomy_alone_is_stated_under_the_imprinted_mode() -> None:
    alone = _diagnosis([_disomy()], inheritance='INHERITANCE_IMPRINTED')
    assert _only_diagnosis(submission.document(_of(alone), _INSTANCE))['inheritance'] == 'IMPRINTED'


def test_a_whole_chromosome_uniparental_disomy_is_stated_key_for_key_as_the_specification_writes_one() -> None:
    disomy = _disomy(
        chrom='chr15',
        pos=1,
        ref='N',
        end=101991189,
        parent_of_origin='PARENT_OF_ORIGIN_PATERNAL',
        disomy='DISOMY_ISODISOMY',
    )
    [variant] = _list(_only_diagnosis(submission.document(_of(_imprinted(disomy)), _INSTANCE))['variants'])
    assert json.dumps(variant) == (
        '{"chrom": "chr15", "pos": 1, "ref": "N", "alt": "<UPD>", "end": 101991189, '
        '"parent_of_origin": "paternal", "disomy": "isodisomy"}'
    )


@pytest.mark.parametrize(('member', 'word'), _PARENT_OF_ORIGIN_WORDS.items())
def test_a_uniparental_disomy_states_its_parent_of_origin_in_the_submission_s_word(member: str, word: str) -> None:
    document = submission.document(_of(_imprinted(_disomy(parent_of_origin=member))), _INSTANCE)
    [variant] = _list(_only_diagnosis(document)['variants'])
    assert _object(variant)['parent_of_origin'] == word


@pytest.mark.parametrize(('member', 'word'), _DISOMY_WORDS.items())
def test_a_uniparental_disomy_states_its_kind_of_disomy_in_the_submission_s_word(member: str, word: str) -> None:
    document = submission.document(_of(_imprinted(_disomy(disomy=member))), _INSTANCE)
    [variant] = _list(_only_diagnosis(document)['variants'])
    assert _object(variant)['disomy'] == word


def test_a_uniparental_disomy_that_states_no_kind_of_disomy_has_no_such_key() -> None:
    document = submission.document(_of(_imprinted(_disomy(disomy='DISOMY_UNSPECIFIED'))), _INSTANCE)
    [variant] = _list(_only_diagnosis(document)['variants'])
    assert 'disomy' not in _object(variant)


def test_a_uniparental_disomy_has_no_zygosity_key() -> None:
    [variant] = _list(_only_diagnosis(submission.document(_of(_imprinted(_disomy())), _INSTANCE))['variants'])
    assert 'zygosity' not in _object(variant)


@pytest.mark.parametrize('variant', [_variant(), _deletion()], ids=['a variant in bases', 'a symbolic deletion'])
def test_a_variant_that_is_no_uniparental_disomy_has_neither_of_its_keys(variant: Variant) -> None:
    [stated] = _list(_only_diagnosis(submission.document(_of(_diagnosis([variant])), _INSTANCE))['variants'])
    assert not {'parent_of_origin', 'disomy'} & set(_object(stated))


def test_a_homozygous_variant_with_a_uniparental_disomy_beside_it_is_stated_key_for_key_with_no_phase() -> None:
    beside = _diagnosis(
        [
            _variant(2000300, chrom='chr7', ref='C', alt='T', zygosity='ZYGOSITY_HOMOZYGOUS'),
            _disomy(
                chrom='chr7',
                pos=1,
                ref='N',
                end=159345973,
                parent_of_origin='PARENT_OF_ORIGIN_PATERNAL',
                disomy='DISOMY_MIXED',
            ),
        ],
        disease='Example enzyme deficiency',
        ontology_id='MONDO:9999900',
        inheritance='INHERITANCE_AUTOSOMAL_RECESSIVE',
    )
    assert json.dumps(_only_diagnosis(submission.document(_of(beside), _INSTANCE))) == (
        '{"variants": ['
        '{"chrom": "chr7", "pos": 2000300, "ref": "C", "alt": "T", "zygosity": "homozygous"}, '
        '{"chrom": "chr7", "pos": 1, "ref": "N", "alt": "<UPD>", "end": 159345973, '
        '"parent_of_origin": "paternal", "disomy": "mixed"}], '
        '"disease": "Example enzyme deficiency", "ontology_id": "MONDO:9999900", "inheritance": "AR"}'
    )


def test_two_variants_with_a_uniparental_disomy_beside_them_are_stated_key_for_key_with_their_phase() -> None:
    beside = _diagnosis(
        [
            _variant(2000300, chrom='chr7', ref='C', alt='T', zygosity='ZYGOSITY_HOMOZYGOUS'),
            _variant(2000900, chrom='chr7', ref='G', alt='A', zygosity='ZYGOSITY_HOMOZYGOUS'),
            _disomy(
                chrom='chr7',
                pos=1,
                ref='N',
                end=159345973,
                parent_of_origin='PARENT_OF_ORIGIN_MATERNAL',
                disomy='DISOMY_ISODISOMY',
            ),
        ],
        phase='PHASE_TRANS',
        disease='Example enzyme deficiency',
        inheritance='INHERITANCE_AUTOSOMAL_RECESSIVE',
    )
    assert json.dumps(_only_diagnosis(submission.document(_of(beside), _INSTANCE))) == (
        '{"variants": ['
        '{"chrom": "chr7", "pos": 2000300, "ref": "C", "alt": "T", "zygosity": "homozygous"}, '
        '{"chrom": "chr7", "pos": 2000900, "ref": "G", "alt": "A", "zygosity": "homozygous"}, '
        '{"chrom": "chr7", "pos": 1, "ref": "N", "alt": "<UPD>", "end": 159345973, '
        '"parent_of_origin": "maternal", "disomy": "isodisomy"}], '
        '"phase": "trans", "disease": "Example enzyme deficiency", "inheritance": "AR"}'
    )


@pytest.mark.parametrize(('chrom', 'length'), submission_rules.CHROMOSOME_LENGTHS.items())
def test_a_symbolic_allele_that_ends_at_the_last_base_of_its_chromosome_is_a_submission(
    chrom: str, length: int
) -> None:
    """The contract and the transcribed rules hold one length for each of the 25 chromosomes."""
    deletion = _variant(100, chrom=chrom, ref='T', alt='<DEL>', end=length)
    document = submission.document(_of(_diagnosis([deletion])), _INSTANCE)
    assert submission_rules.broken(document, _INSTANCE) == []


@pytest.mark.parametrize(('chrom', 'length'), submission_rules.CHROMOSOME_LENGTHS.items())
def test_a_symbolic_allele_that_ends_one_base_beyond_its_chromosome_is_the_run_s_fault(chrom: str, length: int) -> None:
    deletion = _variant(100, chrom=chrom, ref='T', alt='<DEL>', end=length + 1)
    with pytest.raises(submission.InvalidRecordError, match='beyond the last base of the chromosome'):
        submission.document(_of(_diagnosis([deletion])), _INSTANCE)


_VOCABULARIES = [
    (Variant.Zygosity.DESCRIPTOR, _ZYGOSITY_WORDS, submission_rules.ZYGOSITIES, submission.ZYGOSITY_WORDS),
    (
        Variant.ParentOfOrigin.DESCRIPTOR,
        _PARENT_OF_ORIGIN_WORDS,
        submission_rules.PARENTS_OF_ORIGIN,
        submission.PARENT_OF_ORIGIN_WORDS,
    ),
    (Variant.Disomy.DESCRIPTOR, _DISOMY_WORDS, submission_rules.DISOMIES, submission.DISOMY_WORDS),
    (Diagnosis.Phase.DESCRIPTOR, _PHASE_WORDS, submission_rules.PHASES, submission.PHASE_WORDS),
    (
        Diagnosis.Inheritance.DESCRIPTOR,
        _INHERITANCE_WORDS,
        submission_rules.MODES_OF_INHERITANCE,
        submission.INHERITANCE_WORDS,
    ),
]
_VOCABULARY_IDS = ['zygosity', 'parent of origin', 'disomy', 'phase', 'inheritance']


@pytest.mark.parametrize(('enum', 'words', 'vocabulary'), [case[:3] for case in _VOCABULARIES], ids=_VOCABULARY_IDS)
def test_the_words_pair_the_record_s_vocabulary_with_the_specification_s_one_to_one(
    enum: descriptor.EnumDescriptor, words: Mapping[str, str], vocabulary: frozenset[str]
) -> None:
    """Every member but the unset one has a word, and every word of the specification has a member."""
    assert sorted(words) == sorted(value.name for value in enum.values if value.number != 0)
    assert sorted(words.values()) == sorted(vocabulary)


@pytest.mark.parametrize(
    ('enum', 'words', 'table'), [(case[0], case[1], case[3]) for case in _VOCABULARIES], ids=_VOCABULARY_IDS
)
def test_the_conversion_s_table_holds_the_specification_s_word_for_every_member_of_a_vocabulary(
    enum: descriptor.EnumDescriptor, words: Mapping[str, str], table: Mapping[int, str]
) -> None:
    """With the test above: a member added to the contract has no word here until the table gains one."""
    assert {enum.values_by_number[member].name: word for member, word in table.items()} == words


# Each message the conversion reads, with the table of its keys and the table of its fields left out.
_TABLES = [
    (Record.DESCRIPTOR, submission.RECORD_KEYS, submission.RECORD_FIELDS_LEFT_OUT),
    (Record.Entry.DESCRIPTOR, submission.ENTRY_KEYS, submission.ENTRY_FIELDS_LEFT_OUT),
    (Diagnosis.DESCRIPTOR, submission.DIAGNOSIS_KEYS, submission.DIAGNOSIS_FIELDS_LEFT_OUT),
    (Variant.DESCRIPTOR, submission.VARIANT_KEYS, submission.VARIANT_FIELDS_LEFT_OUT),
]


@pytest.mark.parametrize(('declared', 'keys', 'left_out'), _TABLES, ids=['record', 'entry', 'diagnosis', 'variant'])
def test_every_field_of_a_message_the_conversion_reads_has_a_key_in_the_submission_or_is_left_out_by_name(
    declared: descriptor.Descriptor, keys: Mapping[str, str], left_out: frozenset[str]
) -> None:
    """A field added to the contract is one the conversion has to decide on before it can drop it unseen."""
    assert set(keys) | left_out == {field.name for field in declared.fields}
    assert set(keys) & left_out == set()


def test_the_messages_the_conversion_has_tables_for_are_the_record_and_those_a_field_with_a_key_holds() -> None:
    """With the test above, for every message of the record that has no table: it is left out whole, by name.

    A message that a field with a key holds is one the conversion reads into, so its fields each need a key or a
    place in a table of fields left out. Any other message hangs below a field that such a table names.
    """
    read_into = {
        field.message_type.full_name
        for declared, keys, _ in _TABLES
        for field in declared.fields
        if field.name in keys and field.message_type is not None
    }
    assert read_into | {Record.DESCRIPTOR.full_name} == {declared.full_name for declared, _, _ in _TABLES}


def _fields_set(held: message.Message) -> set[str]:
    """The full name of every field that `held`, or a message of the record's contract anywhere inside it, sets.

    A message that another contract declares, as a gene's transcript map, counts as the one field that holds it.
    """
    names: set[str] = set()
    for field, value in held.ListFields():
        names.add(field.full_name)
        if field.message_type is not None and field.message_type.full_name.startswith(
            f'{Record.DESCRIPTOR.full_name}.'
        ):
            for item in value if field.is_repeated else [value]:
                names |= _fields_set(item)
    return names


def _fields_declared(declared: descriptor.Descriptor) -> set[str]:
    """The full name of every field of the message `declared` and of the messages declared inside it."""
    names = {field.full_name for field in declared.fields}
    for nested in declared.nested_types:
        names |= _fields_declared(nested)
    return names


def test_a_record_with_every_field_set_states_exactly_the_keys_of_the_tables() -> None:
    """With the two tests above: each field that has a key reaches the submission, under that key, and no other does.

    The record sets every field of every message the contract declares, the facts about a variant and about a
    gene included. No one variant sets every field, because a zygosity and an origin exclude a parent of origin.
    The variant's keys are therefore those of a deletion and of a uniparental disomy together, and the two are in
    two diagnoses, of which the one of two variants other than a uniparental disomy sets a phase.
    """
    pair = _diagnosis([_deletion(), _variant()], phase='PHASE_CIS', ontology_id='MONDO:9999900')
    record = _of(pair, _imprinted(_disomy(disomy='DISOMY_ISODISOMY')))
    declared = _fields_declared(cast('descriptor.Descriptor', Record.DESCRIPTOR))
    assert _fields_set(record) == declared, 'the record leaves a field of the contract unset'
    document = submission.document(record, _INSTANCE)
    [entry] = _list(document['ranked'])
    phased, imprinted = (_object(diagnosis) for diagnosis in _list(_object(entry)['diagnoses']))
    deletion = _object(_list(phased['variants'])[0])
    [disomy] = _list(imprinted['variants'])
    assert set(document) == {submission.INSTANCE_KEY, *submission.RECORD_KEYS.values()}
    assert set(_object(entry)) == set(submission.ENTRY_KEYS.values())
    assert set(phased) == set(submission.DIAGNOSIS_KEYS.values())
    assert set(deletion) | set(_object(disomy)) == set(submission.VARIANT_KEYS.values())


def _weak_fit() -> Record:
    rated = candidate_records.keyed(_answer(_diagnosis(ontology_id='MONDO:9999900')))
    rated.ranked[0].phenotype_fit.level = Record.STRENGTH_WEAK
    return rated


def _weak_evidence() -> Record:
    rated = candidate_records.keyed(_answer(_diagnosis(ontology_id='MONDO:9999900')))
    rated.ranked[0].diagnoses[0].variant_evidence.level = Record.STRENGTH_WEAK
    return rated


@pytest.mark.parametrize(
    'stating_more',
    [_weak_fit(), _weak_evidence(), candidate_records.judged(_answer(_diagnosis(ontology_id='MONDO:9999900')))],
    ids=["an entry's weak phenotype fit", "a diagnosis's weak variant evidence", 'all that a record states'],
)
def test_a_record_is_the_submission_of_its_ranking_with_nothing_else_stated(stating_more: Record) -> None:
    ranking_alone = candidate_records.keyed(_answer(_diagnosis(ontology_id='MONDO:9999900')))
    assert stating_more != ranking_alone
    assert submission.of_file(asset.encode(stating_more), 'the file', _INSTANCE) == submission.of_file(
        asset.encode(ranking_alone), 'the file', _INSTANCE
    )


# More characters than the contract lets any text that it bounds have.
_TOO_LONG = 100_000


def _no_keys(record: Record) -> None:
    record.ranked[0].ClearField('id')
    record.ranked[0].diagnoses[0].ClearField('id')
    record.ranked[0].diagnoses[0].variants[0].ClearField('id')


def _a_reason_longer_than_the_contract_allows(record: Record) -> None:
    record.ranked[0].phenotype_fit.reason = 'r' * _TOO_LONG


def _a_reason_without_a_level(record: Record) -> None:
    record.ranked[0].diagnoses[0].variant_evidence.ClearField('level')


def _a_summary_longer_than_the_contract_allows(record: Record) -> None:
    record.summary = 's' * _TOO_LONG


def _a_candidate_set_aside_for_no_reason(record: Record) -> None:
    record.set_aside.add(candidate='GENE6')


def _a_term_id_that_is_no_curie(record: Record) -> None:
    record.ranked[0].unexplained_term_ids.append('no curie')
    record.ranked[0].diagnoses[0].explained_term_ids.append('no curie')


def _a_citation_of_no_document(record: Record) -> None:
    record.ranked[0].citations.add(doc_id='no-document')


def _a_gene_id_of_another_form(record: Record) -> None:
    record.ranked[0].diagnoses[0].hgnc_id = 'GENE7'


def _a_user_s_note_longer_than_the_contract_allows(record: Record) -> None:
    record.ranked[0].note = 'n' * _TOO_LONG


def _a_variant_that_states_no_origin(record: Record) -> None:
    record.ranked[0].diagnoses[0].variants[0].ClearField('origin')


def _an_origin_of_a_newer_schema(record: Record) -> None:
    record.ranked[0].diagnoses[0].variants[0].origin = 99  # pyright: ignore[reportAttributeAccessIssue]


def _facts_about_a_variant_that_break_a_rule(record: Record) -> None:
    facts = record.ranked[0].diagnoses[0].variants[0].facts
    facts.clinvar.review_stars = 5
    facts.scores[0].points = '+2.0'


def _facts_about_a_gene_that_break_a_rule(record: Record) -> None:
    """Three lines more than the one that `_two_entries` gives the gene's facts, where the contract takes three."""
    gaps = record.ranked[0].diagnoses[0].gene_facts.gaps
    gaps.add(block=Record.Gap.BLOCK_VALIDITY, reason='A second line.')
    gaps.add(block=Record.Gap.BLOCK_PANELS, reason='A third line.')
    gaps.add(block=Record.Gap.BLOCK_TRANSCRIPT_MAP, reason='A fourth line.')


def _a_verdict_and_an_outcome_of_a_newer_schema(record: Record) -> None:
    record.outcome = 99  # pyright: ignore[reportAttributeAccessIssue]
    record.ranked[0].verdict = 99  # pyright: ignore[reportAttributeAccessIssue]


def _a_field_of_a_newer_schema_in_the_facts(record: Record) -> None:
    record.ranked[0].diagnoses[0].variants[0].facts.MergeFromString(clones.UNKNOWN_FIELD)
    record.ranked[0].diagnoses[0].gene_facts.validity[0].MergeFromString(clones.UNKNOWN_FIELD)


_FAULTS_BESIDE_THE_RANKING = [
    _no_keys,
    _a_reason_longer_than_the_contract_allows,
    _a_reason_without_a_level,
    _a_summary_longer_than_the_contract_allows,
    _a_candidate_set_aside_for_no_reason,
    _a_term_id_that_is_no_curie,
    _a_citation_of_no_document,
    _a_gene_id_of_another_form,
    _a_user_s_note_longer_than_the_contract_allows,
    _a_variant_that_states_no_origin,
    _an_origin_of_a_newer_schema,
    _facts_about_a_variant_that_break_a_rule,
    _facts_about_a_gene_that_break_a_rule,
    _a_verdict_and_an_outcome_of_a_newer_schema,
    _a_field_of_a_newer_schema_in_the_facts,
]


def _two_entries() -> Record:
    """Two entries of one diagnosis each, with all that a record states beside its ranking."""
    second = _diagnosis([_variant(3000400)], disease='Example myopathy')
    return candidate_records.judged(
        Record(ranked=[*_answer(_diagnosis(ontology_id='MONDO:9999900')).ranked, *_answer(second).ranked])
    )


@pytest.mark.parametrize('fault', _FAULTS_BESIDE_THE_RANKING, ids=lambda fault: fault.__name__.lstrip('_'))
def test_a_fault_beside_the_ranking_costs_no_submission_and_the_file_submits_the_bytes_it_would_without_it(
    fault: Callable[[Record], None],
) -> None:
    """The rule of `submission.deciding`, for each kind of thing a record holds that the evaluation never reads."""
    faulty = _two_entries()
    fault(faulty)
    without = submission.of_file(asset.encode(_two_entries()), 'the file', _INSTANCE)
    submitted = submission.of_file(clones.asset(faulty), 'the file', _INSTANCE)
    assert submission.serialised(submitted.document) == submission.serialised(without.document)
    assert without.note is None
    assert submitted.note is not None


@pytest.mark.parametrize(
    ('fault', 'said'),
    [
        (_a_reason_longer_than_the_contract_allows, 'ranked[0].phenotype_fit.reason: '),
        (_a_variant_that_states_no_origin, 'ranked[0].diagnoses[0].variants[0]: a variant states its origin'),
        (_an_origin_of_a_newer_schema, 'Variant.origin enum number(s) [99]'),
        (_facts_about_a_gene_that_break_a_rule, 'ranked[0].diagnoses[0].gene_facts.gaps: '),
        (_a_verdict_and_an_outcome_of_a_newer_schema, 'Entry.verdict enum number(s) [99]'),
        (_a_field_of_a_newer_schema_in_the_facts, 'VariantFacts field number(s) [1000]'),
    ],
    ids=[
        'a rule of a field',
        'the rule of an origin',
        'a newer origin',
        'a rule of the facts',
        'a newer enum number',
        'a newer field',
    ],
)
def test_the_note_of_a_submitted_record_says_what_is_at_fault_beside_its_ranking(
    fault: Callable[[Record], None], said: str
) -> None:
    faulty = _two_entries()
    fault(faulty)
    note = submission.of_file(clones.asset(faulty), 'the file', _INSTANCE).note
    assert note is not None
    assert said in note


def test_a_fault_in_the_ranking_costs_the_submission_whatever_else_is_at_fault_and_the_refusal_says_the_ranking_s() -> (
    None
):
    faulty = _of(_diagnosis([_variant(), _variant(2000900)], ontology_id='MONDO:9999900'))
    _a_reason_longer_than_the_contract_allows(faulty)
    with pytest.raises(submission.InvalidRecordError) as refused:
        submission.of_file(clones.asset(faulty), 'the file', _INSTANCE)
    assert 'ranked[0].diagnoses[0]: two or more variants state a phase' in str(refused.value)
    assert 'phenotype_fit' not in str(refused.value)


def test_a_refusal_says_every_rule_that_the_ranking_breaks_and_not_the_rule_of_the_origin_that_it_leaves_out() -> None:
    """Two variants with no phase, of which the second states no zygosity and neither states an origin."""
    faulty = _of(
        _diagnosis(
            [
                _variant(2000300, origin='ORIGIN_UNSPECIFIED'),
                _variant(2000900, zygosity='ZYGOSITY_UNSPECIFIED', origin='ORIGIN_UNSPECIFIED'),
            ],
            phase='PHASE_UNSPECIFIED',
        )
    )
    with pytest.raises(submission.InvalidRecordError) as refused:
        submission.document(faulty, _INSTANCE)
    assert 'ranked[0].diagnoses[0]: two or more variants state a phase' in str(refused.value)
    assert 'ranked[0].diagnoses[0].variants[1]: a variant states a zygosity' in str(refused.value)
    assert 'a variant states its origin' not in str(refused.value)


def test_a_record_in_another_encoding_is_no_submission_although_its_only_broken_rule_is_beside_the_ranking() -> None:
    faulty = _two_entries()
    _a_reason_longer_than_the_contract_allows(faulty)
    with pytest.raises(submission.InvalidRecordError, match='an encoding other than'):
        submission.of_file(clones.asset(faulty) + clones.UNKNOWN_FIELD, 'the file', _INSTANCE)


def test_a_field_of_a_newer_schema_on_a_message_of_the_ranking_is_the_tooling_s_fault_beside_a_fault_elsewhere() -> (
    None
):
    newer = _two_entries()
    _a_reason_longer_than_the_contract_allows(newer)
    newer.ranked[1].diagnoses[0].MergeFromString(clones.UNKNOWN_FIELD)
    with pytest.raises(submission.UnmappedError, match=r'CandidateDiagnosis field number\(s\) \[1000\]'):
        submission.of_file(clones.asset(newer), 'the file', _INSTANCE)


def test_a_diagnosis_of_one_variant_has_no_phase_key() -> None:
    assert 'phase' not in _only_diagnosis(submission.document(_of(_diagnosis()), _INSTANCE))


@pytest.mark.parametrize('count', [1, 2, 3])
def test_an_entry_holds_each_of_its_diagnoses_in_the_order_claimed(count: int) -> None:
    diagnoses = [_diagnosis([_variant(2000300 + n)], disease=f'Example disease {n}') for n in range(count)]
    [entry] = _list(submission.document(_of(*diagnoses), _INSTANCE)['ranked'])
    stated = [_object(diagnosis)['disease'] for diagnosis in _list(_object(entry)['diagnoses'])]
    assert stated == [f'Example disease {n}' for n in range(count)]


@pytest.mark.parametrize('allele', ['<DEL>', '<DUP>', '<INV>'])
def test_a_symbolic_allele_states_its_end(allele: str) -> None:
    deletion = _deletion(allele)
    [variant] = _list(_only_diagnosis(submission.document(_of(_diagnosis([deletion])), _INSTANCE))['variants'])
    assert _object(variant)['alt'] == allele
    assert _object(variant)['end'] == deletion.end


def test_an_allele_in_bases_has_no_end_key() -> None:
    [variant] = _list(_only_diagnosis(submission.document(_of(_diagnosis()), _INSTANCE))['variants'])
    assert 'end' not in _object(variant)


@pytest.mark.parametrize('ontology_id', ['MONDO:9999900', 'OMIM:000000', 'ORPHA:000000'])
def test_an_ontology_id_is_stated_as_the_record_writes_it(ontology_id: str) -> None:
    document = submission.document(_of(_diagnosis(ontology_id=ontology_id)), _INSTANCE)
    assert _only_diagnosis(document)['ontology_id'] == ontology_id


def test_a_disease_with_no_ontology_id_has_no_such_key() -> None:
    assert 'ontology_id' not in _only_diagnosis(submission.document(_of(_diagnosis()), _INSTANCE))


@pytest.mark.parametrize(
    'empty',
    [candidate_records.empty(), candidate_records.judged(Record())],
    ids=['the outcome alone', 'the outcome, a summary and a candidate set aside'],
)
def test_an_empty_list_that_states_that_there_is_no_strong_candidate_is_a_submission_with_no_entries(
    empty: Record,
) -> None:
    assert empty.outcome == Record.OUTCOME_NO_STRONG_CANDIDATE
    assert submission.document(empty, _INSTANCE) == {'instance': _INSTANCE, 'ranked': []}


@pytest.mark.parametrize(
    'outcome', ['OUTCOME_UNSPECIFIED', 'OUTCOME_STRONG_CANDIDATE', 'OUTCOME_POSSIBLE_CANDIDATE'], ids=str
)
def test_an_empty_list_under_another_outcome_is_the_record_of_a_run_that_made_no_call_and_is_no_submission(
    outcome: str,
) -> None:
    uncalled = json_format.ParseDict({'outcome': outcome}, Record())
    with pytest.raises(submission.InvalidRecordError, match='a list that holds no entry states the outcome'):
        submission.of_file(clones.asset(uncalled), 'the file', _INSTANCE)


def test_an_empty_list_under_an_outcome_of_a_newer_schema_is_the_tooling_s_fault() -> None:
    newer = Record(outcome=99)  # pyright: ignore[reportArgumentType]
    with pytest.raises(submission.UnmappedError, match=r'outcome enum number\(s\) \[99\]'):
        submission.of_file(clones.asset(newer), 'the file', _INSTANCE)


@pytest.mark.parametrize('instance', ['another-instance', 'Instance_B.2', 'two  words', 'x', 'ínstance-ä'])
def test_the_instance_id_is_stated_as_the_caller_gives_it(instance: str) -> None:
    assert submission.document(_of(_diagnosis()), instance)['instance'] == instance


_NOT_PRINTABLE = 'is not printable text'
_REFUSED_INSTANCES = [
    ('empty', '', 'is empty'),
    ('a leading space', ' instance-a', 'begins or ends with a space'),
    ('a trailing space', 'instance-a ', 'begins or ends with a space'),
    ('a trailing line feed', 'instance-a\n', _NOT_PRINTABLE),
    ('a tab', 'instance\ta', _NOT_PRINTABLE),
    ('a null', 'instance\x00a', _NOT_PRINTABLE),
    ('a delete', 'instance\x7fa', _NOT_PRINTABLE),
    (
        'a lone surrogate, as an undecodable argument byte leaves',
        b'instance-\xff'.decode('utf-8', 'surrogateescape'),
        _NOT_PRINTABLE,
    ),
    ('a trailing zero-width space', 'instance-a' + chr(0x200B), _NOT_PRINTABLE),
    ('a leading byte-order mark', chr(0xFEFF) + 'instance-a', _NOT_PRINTABLE),
    ('a line separator inside', 'instance' + chr(0x2028) + 'a', _NOT_PRINTABLE),
    ('a no-break space inside', 'instance' + chr(0x00A0) + 'a', _NOT_PRINTABLE),
    ('a private-use code point', 'instance-' + chr(0xE000), _NOT_PRINTABLE),
    ('an unassigned code point', 'instance-' + chr(0x0378), _NOT_PRINTABLE),
]


@pytest.mark.parametrize(
    ('instance', 'reason'), [case[1:] for case in _REFUSED_INSTANCES], ids=[case[0] for case in _REFUSED_INSTANCES]
)
def test_an_instance_id_that_would_not_name_one_instance_is_refused(instance: str, reason: str) -> None:
    with pytest.raises(submission.InstanceIdError, match=reason):
        submission.document(Record(), instance)


def test_a_field_a_newer_schema_declares_is_the_tooling_s_fault_and_is_not_dropped() -> None:
    record = _of(_diagnosis())
    record.ranked[0].diagnoses[0].variants[0].MergeFromString(clones.UNKNOWN_FIELD)
    with pytest.raises(submission.UnmappedError, match=r'Variant field number\(s\) \[1000\]'):
        submission.document(record, _INSTANCE)


def test_an_enum_number_a_newer_schema_declares_is_the_tooling_s_fault() -> None:
    record = _of(_diagnosis())
    record.ranked[0].diagnoses[0].variants[0].zygosity = 99  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(submission.UnmappedError, match=r'Variant\.zygosity enum number\(s\) \[99\]'):
        submission.document(record, _INSTANCE)


@pytest.mark.parametrize(
    ('table', 'words', 'member', 'name', 'record'),
    [
        (
            'ZYGOSITY_WORDS',
            submission.ZYGOSITY_WORDS,
            Variant.ZYGOSITY_HOMOPLASMIC,
            'ZYGOSITY_HOMOPLASMIC',
            _of(_diagnosis([_variant(zygosity='ZYGOSITY_HOMOPLASMIC')])),
        ),
        (
            'PARENT_OF_ORIGIN_WORDS',
            submission.PARENT_OF_ORIGIN_WORDS,
            Variant.PARENT_OF_ORIGIN_MATERNAL,
            'PARENT_OF_ORIGIN_MATERNAL',
            _of(_imprinted(_disomy(parent_of_origin='PARENT_OF_ORIGIN_MATERNAL'))),
        ),
        (
            'DISOMY_WORDS',
            submission.DISOMY_WORDS,
            Variant.DISOMY_MIXED,
            'DISOMY_MIXED',
            _of(_imprinted(_disomy(disomy='DISOMY_MIXED'))),
        ),
        (
            'PHASE_WORDS',
            submission.PHASE_WORDS,
            Diagnosis.PHASE_CIS,
            'PHASE_CIS',
            _of(_diagnosis([_variant(), _variant(2000900)], phase='PHASE_CIS')),
        ),
        (
            'INHERITANCE_WORDS',
            submission.INHERITANCE_WORDS,
            Diagnosis.INHERITANCE_IMPRINTED,
            'INHERITANCE_IMPRINTED',
            _of(_imprinted(_disomy())),
        ),
    ],
    ids=['zygosity', 'parent of origin', 'disomy', 'phase', 'inheritance'],
)
def test_a_member_the_stubs_name_and_the_tables_lack_is_the_tooling_s_fault(
    monkeypatch: pytest.MonkeyPatch, table: str, words: Mapping[int, str], member: int, name: str, record: Record
) -> None:
    monkeypatch.setattr(submission, table, {held: word for held, word in words.items() if held != member})
    with pytest.raises(submission.UnmappedError, match=f'{name} has no word'):
        submission.document(record, _INSTANCE)


def test_a_declared_field_in_another_wire_type_is_the_run_s_fault_and_no_newer_writer_s() -> None:
    record = _of(_diagnosis())
    # The field `pos`, a varint, written length-delimited: a parser keeps it under its number, unread.
    record.ranked[0].diagnoses[0].variants[0].MergeFromString(bytes([Variant.POS_FIELD_NUMBER << 3 | 2, 0x01, 0x05]))
    with pytest.raises(submission.InvalidRecordError, match='a wire type other than its own'):
        submission.document(record, _INSTANCE)


@pytest.fixture
def clone(tmp_path: pathlib.Path) -> pathlib.Path:
    """A repository standing in for a run's clone, its `main` under `origin/` as the clone tool leaves it."""
    return clones.init(tmp_path / 'clone')


def test_a_run_that_pushed_no_commit_submits_nothing(clone: pathlib.Path) -> None:
    result = submission.of_run(clone, _INSTANCE)
    assert isinstance(result, submission.NotSubmitted)
    assert 'pushed no commit' in result.reason


def test_a_run_whose_final_revision_holds_no_record_submits_nothing(clone: pathlib.Path) -> None:
    clones.commit(clone, 'working_document.md', b'# draft\n')
    result = submission.of_run(clone, _INSTANCE)
    assert isinstance(result, submission.NotSubmitted)
    assert clones.head(clone) in result.reason


def test_a_run_that_found_no_candidate_submits_an_empty_list_which_is_not_nothing(clone: pathlib.Path) -> None:
    clones.commit(clone, candidates_record.PATH, asset.encode(candidate_records.empty()))
    result = submission.of_run(clone, _INSTANCE)
    assert isinstance(result, submission.Submitted)
    assert result.document['ranked'] == []


def test_a_run_submits_the_record_of_its_final_revision(clone: pathlib.Path) -> None:
    first, last = _of(_diagnosis(disease='An earlier ranking')), _three_entries_that_all_differ()
    clones.commit(clone, candidates_record.PATH, asset.encode(first))
    clones.commit(clone, candidates_record.PATH, asset.encode(last))
    assert submission.of_run(clone, _INSTANCE) == submission.Submitted(document=_stated(last, _INSTANCE), note=None)


def test_a_clone_that_lost_its_record_is_not_a_run_that_submits_nothing(clone: pathlib.Path) -> None:
    clones.commit(clone, candidates_record.PATH, asset.encode(candidate_records.empty()))
    clones.lose_object(clone, f'HEAD:{candidates_record.PATH}')
    with pytest.raises(widget_record.RepositoryError):
        submission.of_run(clone, _INSTANCE)


def test_a_final_record_that_breaks_its_rules_is_the_run_s_fault_and_every_broken_rule_is_named(
    clone: pathlib.Path,
) -> None:
    unphased = _diagnosis([_variant(), _variant(2000900, zygosity='ZYGOSITY_UNSPECIFIED')])
    clones.commit(clone, candidates_record.PATH, clones.asset(_of(unphased)))
    with pytest.raises(submission.InvalidRecordError) as refused:
        submission.of_run(clone, _INSTANCE)
    assert 'ranked[0].diagnoses[0]: two or more variants state a phase' in str(refused.value)
    assert 'ranked[0].diagnoses[0].variants[1]: a variant states a zygosity' in str(refused.value)


def test_a_final_record_the_working_document_would_not_draw_is_the_run_s_fault(clone: pathlib.Path) -> None:
    """A valid record in another encoding than the asset module writes parses, and is still no asset."""
    clones.commit(clone, candidates_record.PATH, asset.encode(_of(_diagnosis())) + clones.UNKNOWN_FIELD)
    with pytest.raises(submission.InvalidRecordError, match='an encoding other than'):
        submission.of_run(clone, _INSTANCE)


def test_a_final_record_holding_a_newer_schema_s_enum_number_is_the_tooling_s_fault(clone: pathlib.Path) -> None:
    """This build's rules refuse the number too, and that is not read as the run breaking them."""
    newer = _of(_diagnosis())
    newer.ranked[0].diagnoses[0].inheritance = 99  # pyright: ignore[reportAttributeAccessIssue]
    clones.commit(clone, candidates_record.PATH, clones.asset(newer))
    with pytest.raises(submission.UnmappedError, match=r'inheritance enum number\(s\) \[99\]'):
        submission.of_run(clone, _INSTANCE)


def test_a_final_record_holding_a_newer_schema_s_field_is_the_tooling_s_fault(clone: pathlib.Path) -> None:
    newer = _of(_diagnosis())
    newer.ranked[0].MergeFromString(clones.UNKNOWN_FIELD)
    clones.commit(clone, candidates_record.PATH, asset.encode(newer))
    with pytest.raises(submission.UnmappedError, match=r'Entry field number\(s\) \[1000\]'):
        submission.of_run(clone, _INSTANCE)


def test_a_record_path_holding_another_widget_is_the_run_s_fault(clone: pathlib.Path) -> None:
    clones.commit(clone, candidates_record.PATH, clones.checklist_asset())
    with pytest.raises(widget_record.RecordError, match=r'holds themis\.widgets\.models\.Checklist'):
        submission.of_run(clone, _INSTANCE)


def test_an_instance_id_is_refused_for_a_run_that_left_no_record_too(clone: pathlib.Path) -> None:
    with pytest.raises(submission.InstanceIdError, match='is empty'):
        submission.of_run(clone, '')


def test_a_record_file_is_read_as_the_record_of_a_run_is() -> None:
    record = _three_entries_that_all_differ()
    assert submission.of_file(asset.encode(record), 'the file', _INSTANCE).document == _stated(record, _INSTANCE)
    with pytest.raises(submission.InvalidRecordError, match='an encoding other than'):
        submission.of_file(asset.encode(record) + clones.UNKNOWN_FIELD, 'the file', _INSTANCE)
    with pytest.raises(widget_record.RecordError, match='holds no widget asset'):
        submission.of_file(b'', 'the file', _INSTANCE)


def test_an_instance_id_is_refused_before_a_record_file_is_read() -> None:
    """Whatever the file holds, so a bad id is never reported as a fault of the record."""
    with pytest.raises(submission.InstanceIdError, match='is empty'):
        submission.of_file(b'', 'the file', '')


def _valid_submission() -> dict[str, object]:
    """Six entries, of a pair in trans, a structural variant, a uniparental disomy and a variant beside one first.

    The fifth is a deletion written in bases, whose reference allele of two bases ends at the last base of chr7.
    The sixth is three variants of unknown phase with a uniparental disomy after them.
    """
    pair = _diagnosis([_variant(), _variant(2000900)], phase='PHASE_TRANS', ontology_id='MONDO:9999900')
    beside = _diagnosis(
        [_variant(2000300, zygosity='ZYGOSITY_HOMOZYGOUS'), _disomy(chrom='chr7', end=159345973)],
        inheritance='INHERITANCE_AUTOSOMAL_RECESSIVE',
    )
    three = _diagnosis(
        [_variant(2000300), _variant(2000900), _variant(2001500), _disomy(chrom='chr7', end=159345973)],
        phase='PHASE_UNKNOWN',
        inheritance='INHERITANCE_AUTOSOMAL_RECESSIVE',
    )
    entries = [
        *_answer(pair).ranked,
        *_answer(_diagnosis([_deletion()])).ranked,
        *_answer(_imprinted(_disomy(disomy='DISOMY_ISODISOMY'))).ranked,
        *_answer(beside).ranked,
        *_answer(_diagnosis([_variant(159345972, chrom='chr7', ref='CA', alt='C')])).ranked,
        *_answer(three).ranked,
    ]
    return submission.document(candidate_records.judged(Record(ranked=entries)), _INSTANCE)


def _whole(document: dict[str, object]) -> dict[str, object]:
    return document


def _first_entry(document: dict[str, object]) -> dict[str, object]:
    return _object(_list(document['ranked'])[0])


def _pair(document: dict[str, object]) -> dict[str, object]:
    return _object(_list(_first_entry(document)['diagnoses'])[0])


def _sequence_variant(document: dict[str, object]) -> dict[str, object]:
    return _object(_list(_pair(document)['variants'])[0])


def _diagnosis_of_one_variant(document: dict[str, object]) -> dict[str, object]:
    """The candidate diagnosis of the structural variant alone, which states no phase."""
    second_entry = _object(_list(document['ranked'])[1])
    return _object(_list(second_entry['diagnoses'])[0])


def _structural_variant(document: dict[str, object]) -> dict[str, object]:
    return _object(_list(_diagnosis_of_one_variant(document)['variants'])[0])


def _imprinted_diagnosis(document: dict[str, object]) -> dict[str, object]:
    third_entry = _object(_list(document['ranked'])[2])
    return _object(_list(third_entry['diagnoses'])[0])


def _uniparental_disomy(document: dict[str, object]) -> dict[str, object]:
    return _object(_list(_imprinted_diagnosis(document)['variants'])[0])


def _variant_beside_a_disomy(document: dict[str, object]) -> dict[str, object]:
    """The candidate diagnosis of one variant and a uniparental disomy."""
    fourth_entry = _object(_list(document['ranked'])[3])
    return _object(_list(fourth_entry['diagnoses'])[0])


def _deletion_in_bases(document: dict[str, object]) -> dict[str, object]:
    """The variant whose reference allele of two bases ends at the last base of chr7."""
    fifth_entry = _object(_list(document['ranked'])[4])
    return _object(_list(_object(_list(fifth_entry['diagnoses'])[0])['variants'])[0])


def _three_variants_beside_a_disomy(document: dict[str, object]) -> dict[str, object]:
    """The candidate diagnosis of three variants and a uniparental disomy, which is the last of its variants."""
    sixth_entry = _object(_list(document['ranked'])[5])
    return _object(_list(sixth_entry['diagnoses'])[0])


def _to(value: object) -> Callable[[object], object]:
    return lambda _: value


def _with_a_second_disomy(variants: object) -> object:
    """The variants with one more after them: their last, a uniparental disomy, over a shorter stretch."""
    return [*_list(variants), _object(_list(variants)[-1]) | {'end': 5000000}]


def _times(count: int) -> Callable[[object], object]:
    """The first item of a list, `count` times over."""
    return lambda items: _list(items)[:1] * count


# What breaks a rule, the object it is done to, the key, and the key's new value from its old one; None drops the key.
_SPOILED: list[tuple[str, Callable[[dict[str, object]], dict[str, object]], str, Callable[[object], object] | None]] = [
    ('a third key in the submission', _whole, 'run', _to('one')),
    ('no instance', _whole, 'instance', None),
    ('an instance that is a list', _whole, 'instance', _to([_INSTANCE])),
    ('eleven entries', _whole, 'ranked', _times(11)),
    ('a second key in an entry', _first_entry, 'rank', _to(1)),
    ('an entry of no diagnosis', _first_entry, 'diagnoses', _to([])),
    ('an entry of four diagnoses', _first_entry, 'diagnoses', _times(4)),
    ('the same variants twice in an entry', _first_entry, 'diagnoses', _times(2)),
    ('a key the specification does not name', _pair, 'rationale', _to('it fits')),
    ('a null ontology id', _pair, 'ontology_id', _to(None)),
    ('an id from another ontology', _pair, 'ontology_id', _to('HP:0000001')),
    ('a pair with no phase', _pair, 'phase', None),
    ('a phase outside the vocabulary', _pair, 'phase', _to('compound')),
    ('a phase that is a list', _pair, 'phase', _to(['trans'])),
    ('a phase on one variant', _pair, 'variants', _times(1)),
    ('a phase on a variant and a uniparental disomy', _variant_beside_a_disomy, 'phase', _to('unknown')),
    ('one variant twice', _pair, 'variants', _times(2)),
    ('no variant', _diagnosis_of_one_variant, 'variants', _to([])),
    ('three variants and a uniparental disomy with no phase', _three_variants_beside_a_disomy, 'phase', None),
    ('two uniparental disomies', _three_variants_beside_a_disomy, 'variants', _with_a_second_disomy),
    ('no disease', _pair, 'disease', _to('')),
    ('a disease of 201 characters', _pair, 'disease', _to('d' * 201)),
    ('a mode outside the vocabulary', _pair, 'inheritance', _to('SD')),
    ('a mode that is an object', _pair, 'inheritance', _to({'mode': 'AD'})),
    ('no zygosity', _sequence_variant, 'zygosity', None),
    ("the record's name for a zygosity", _sequence_variant, 'zygosity', _to('ZYGOSITY_HETEROZYGOUS')),
    ('a zygosity that is a list', _sequence_variant, 'zygosity', _to(['heterozygous'])),
    ('an end on an allele in bases', _sequence_variant, 'end', _to(2000300)),
    ('a chromosome outside the 25', _sequence_variant, 'chrom', _to('chr23')),
    ('a chromosome that is a list', _sequence_variant, 'chrom', _to(['chr7'])),
    ('position 0', _sequence_variant, 'pos', _to(0)),
    ('a position one base beyond chr7', _sequence_variant, 'pos', _to(159345974)),
    ('a reference allele that ends one base beyond chr7', _deletion_in_bases, 'pos', _to(159345973)),
    ('a reference allele in lower case', _sequence_variant, 'ref', _to('c')),
    ('an alternate allele equal to the reference allele', _sequence_variant, 'alt', _to('C')),
    ('an alternate allele that is a list', _sequence_variant, 'alt', _to(['T'])),
    ('a symbolic allele outside the four', _sequence_variant, 'alt', _to('<INS>')),
    ('a parent of origin on a variant in bases', _sequence_variant, 'parent_of_origin', _to('paternal')),
    ('a kind of disomy on a structural variant', _structural_variant, 'disomy', _to('isodisomy')),
    ('a uniparental disomy with a zygosity', _uniparental_disomy, 'zygosity', _to('homozygous')),
    ('a uniparental disomy with no parent of origin', _uniparental_disomy, 'parent_of_origin', None),
    ('a parent of origin outside the two', _uniparental_disomy, 'parent_of_origin', _to('both')),
    ("the record's name for a parent of origin", _uniparental_disomy, 'parent_of_origin', _to('PATERNAL')),
    ('a kind of disomy outside the three', _uniparental_disomy, 'disomy', _to('partial')),
    ('a kind of disomy that is a list', _uniparental_disomy, 'disomy', _to(['isodisomy'])),
    ('a uniparental disomy alone under another mode', _imprinted_diagnosis, 'inheritance', _to('AR')),
    ('a symbolic allele with no end', _structural_variant, 'end', None),
    ('a symbolic allele that ends before its position', _structural_variant, 'end', _to(1)),
    ('a symbolic allele that ends one base beyond chr7', _structural_variant, 'end', _to(159345974)),
    ('a symbolic allele beside two reference bases', _structural_variant, 'ref', _to('TC')),
]


@pytest.mark.parametrize(('part', 'key', 'change'), [case[1:] for case in _SPOILED], ids=[case[0] for case in _SPOILED])
def test_the_transcribed_rules_refuse_a_document_that_breaks_one(
    part: Callable[[dict[str, object]], dict[str, object]], key: str, change: Callable[[object], object] | None
) -> None:
    """The check the accepted cases pass is one a broken document fails, so passing it says something."""
    document = copy.deepcopy(_valid_submission())
    assert submission_rules.broken(document, _INSTANCE) == []
    spoiled = part(document)
    if change is None:
        del spoiled[key]
    else:
        spoiled[key] = change(spoiled.get(key))
    assert submission_rules.broken(document, _INSTANCE)


def test_the_transcribed_rules_refuse_a_submission_for_another_instance() -> None:
    assert submission_rules.broken(_valid_submission(), 'another-instance')
