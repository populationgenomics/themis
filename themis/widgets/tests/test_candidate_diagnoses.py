"""The rules on the candidate diagnoses of a family's case, as protovalidate's Python runtime reads them.

The widget helper, the working-document linter and the push hook validate the record here, through the asset
module, and the browser validates it again in TypeScript (apps/web/src/widgets/candidate-diagnoses.test.ts). Both
suites read the cases in apps/web/src/widgets/candidate-diagnoses-cases.test-support.json, which
`candidate_diagnoses_case_source` holds and `case_files` writes, so the two runtimes are shown to accept and refuse
the same records.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping

import protovalidate
import pytest
from google.protobuf import any_pb2, json_format

from themis.widgets import asset, ownership
from themis.widgets.models import candidate_diagnoses_pb2
from themis.widgets.tests import case_files

_FILE = json.loads(case_files.CANDIDATE_DIAGNOSES_CASES.read_text('utf-8'))
_CASES = _FILE['cases']
_Record = candidate_diagnoses_pb2.CandidateDiagnoses


def _record(stated: dict[str, object]) -> candidate_diagnoses_pb2.CandidateDiagnoses:
    return json_format.ParseDict(stated, _Record())


@pytest.mark.parametrize(
    ('stated', 'rules'),
    [(case['record'], case['rules']) for case in _CASES],
    ids=[case['name'] for case in _CASES],
)
def test_a_record_breaks_exactly_the_rules_its_case_names(stated: dict[str, object], rules: list[str]) -> None:
    violated = sorted(violation.proto.rule_id for violation in protovalidate.collect_violations(_record(stated)))
    assert violated == rules


def test_the_cases_hold_records_that_are_accepted_and_ones_that_are_refused() -> None:
    assert any(case['rules'] for case in _CASES)
    assert any(not case['rules'] for case in _CASES)


def test_a_record_s_json_form_keeps_the_field_names_and_leaves_unset_fields_out() -> None:
    """With field names preserved, a record reads as it was written: numbers, enum names, no absent field."""
    record = _record(_FILE['json_form'])
    assert json_format.MessageToDict(record, preserving_proto_field_name=True) == _FILE['json_form']


def test_a_record_round_trips_through_its_asset() -> None:
    record = _record(_FILE['json_form'])
    assert asset.decode(asset.encode(record)) == record


def test_an_empty_list_is_an_asset() -> None:
    """A run that found no candidate writes an empty list that calls no strong candidate."""
    empty = _Record(outcome=_Record.OUTCOME_NO_STRONG_CANDIDATE)
    data = asset.encode(empty)
    assert data == base64.b64decode(_FILE['empty_asset'])
    assert asset.decode(data) == empty


@pytest.mark.parametrize(
    ('stated', 'rules'),
    [(case['record'], case['rules']) for case in _CASES],
    ids=[case['name'] for case in _CASES],
)
def test_the_asset_module_writes_and_reads_exactly_the_records_that_break_no_rule(
    stated: dict[str, object], rules: list[str]
) -> None:
    record = _record(stated)
    wrapped = any_pb2.Any()
    wrapped.Pack(record)
    if rules:
        with pytest.raises(asset.AssetError, match='fails its rules'):
            asset.encode(record)
        with pytest.raises(asset.AssetError, match='fails its rules'):
            asset.decode(wrapped.SerializeToString())
    else:
        assert asset.decode(asset.encode(record)) == record


def test_a_refusal_names_the_diagnosis_that_broke_the_rule() -> None:
    refused = next(case for case in _CASES if case['name'] == 'one variant stated in trans')
    with pytest.raises(asset.AssetError, match=r'ranked\[0\]\.diagnoses\[0\]: two or more variants state a phase'):
        asset.encode(_record(refused['record']))


_TABLES = {'name': 'variants', 'versions': ['tables-2026-01']}
_ROW = {'chrom': 'chr7', 'pos': 2000300, 'ref': 'C', 'alt': 'T'}
_FACTS = {'population': {'joint': {'allele_count': '3'}, 'source': _TABLES}}
_GENE_FACTS = {'gene_symbol': 'GENE1'}


def test_a_diagnosis_of_nine_variants_is_an_asset() -> None:
    """The variants of a diagnosis have no upper limit."""
    carried = {'zygosity': 'ZYGOSITY_HETEROZYGOUS', 'origin': 'ORIGIN_MATERNAL'}
    nine = [_ROW | carried | {'id': f'v{place}', 'pos': 2000300 + place} for place in range(1, 10)]
    diagnosis = {
        'id': 'd1',
        'variants': nine,
        'phase': 'PHASE_CIS',
        'disease': 'Example syndrome, type 1',
        'inheritance': 'INHERITANCE_AUTOSOMAL_DOMINANT',
    }

    record = _record({'ranked': [{'id': 'e1', 'diagnoses': [diagnosis]}]})

    assert asset.decode(asset.encode(record)) == record


def _variants(count: int) -> list[dict[str, object]]:
    """`count` variants on consecutive bases, each as a member carries it."""
    carried = {'zygosity': 'ZYGOSITY_HETEROZYGOUS', 'origin': 'ORIGIN_MATERNAL'}
    return [_ROW | carried | {'id': f'v{place}', 'pos': 2000300 + place} for place in range(count)]


def _entry_of(*variants: list[dict[str, object]]) -> candidate_diagnoses_pb2.CandidateDiagnoses:
    """A list of one entry, with a diagnosis for each of `variants`."""
    diagnoses = [
        {
            'id': f'd{number}',
            'variants': each,
            'phase': 'PHASE_CIS',
            'disease': 'Example syndrome, type 1',
            'inheritance': 'INHERITANCE_AUTOSOMAL_DOMINANT',
        }
        for number, each in enumerate(variants)
    ]
    return _record({'ranked': [{'id': 'e1', 'diagnoses': diagnoses}]})


# The variants of a diagnosis have no `max_items`, so the two tests below state a size in its place: 1,000 variants in
# each of an entry's three diagnoses. The validator stops a rule that takes more than 10,000 steps of its loops, and
# apps/web/src/widgets/candidate-diagnoses.test.ts holds the browser's validator to the same two records.


def test_an_entry_of_three_diagnoses_of_1000_variants_that_differ_in_the_last_one_alone_is_an_asset() -> None:
    """Among the records it admits, the rule between an entry's diagnoses compares the most variants on this one."""
    shared = _variants(999)
    last = _variants(1002)[999:]
    record = _entry_of([*shared, last[0]], [*shared, last[1]], [*shared, last[2]])

    assert asset.decode(asset.encode(record)) == record


def test_an_entry_with_two_diagnoses_of_the_same_1000_variants_in_another_order_is_refused_by_its_rule() -> None:
    """The first diagnosis differs from the two others in its last variant alone, so no comparison ends early."""
    same = _variants(1000)
    other_last = _variants(1001)[1000]
    record = _entry_of([*same[:999], other_last], same, same[::-1])

    violated = [violation.proto.rule_id for violation in protovalidate.collect_violations(record)]

    assert violated == ['entry.diagnoses.distinct_variants']


def _one_variant(
    *,
    pos: int = 2000300,
    transcript: Mapping[str, str] | None = None,
    facts: Mapping[str, object] | None = _FACTS,
    gene_facts: Mapping[str, object] | None = _GENE_FACTS,
) -> candidate_diagnoses_pb2.CandidateDiagnoses:
    """The entry `e1` of the diagnosis `d1`, on the gene HGNC:99990, of the variant `v1` at `pos`.

    The variant names `transcript`, or none. It holds `facts` and its diagnosis `gene_facts`, or none where one is
    None.
    """
    named = {} if transcript is None else {'transcript': transcript}
    of_variant = {} if facts is None else {'facts': facts}
    of_gene = {} if gene_facts is None else {'gene_facts': gene_facts}
    stated = {'id': 'v1', 'pos': pos, 'zygosity': 'ZYGOSITY_HETEROZYGOUS', 'origin': 'ORIGIN_DE_NOVO'}
    return _record(
        {
            'ranked': [
                {
                    'id': 'e1',
                    'diagnoses': [
                        {
                            'id': 'd1',
                            'variants': [_ROW | named | stated | of_variant],
                            'disease': 'Example syndrome, type 1',
                            'inheritance': 'INHERITANCE_AUTOSOMAL_DOMINANT',
                            'hgnc_id': 'HGNC:99990',
                        }
                        | of_gene
                    ],
                }
            ],
        }
    )


# What a later fill can leave in the place of `_FACTS`.
_VARIANT_REFILLED = [
    {'population': {'joint': {'allele_count': '4'}, 'source': _TABLES}},
    None,
    _FACTS | {'gaps': [{'block': 'BLOCK_CLINVAR', 'reason': 'made without ClinVar'}]},
]
_VARIANT_REFILLS = ["the variant's facts changed", "the variant's facts removed", "a line added to the variant's facts"]
# What a later fill can leave in the place of `_GENE_FACTS`.
_GENE_REFILLED = [
    {'gene_symbol': 'GENE1A'},
    None,
    _GENE_FACTS | {'gaps': [{'block': 'BLOCK_VALIDITY', 'reason': 'no answer'}]},
]
_GENE_REFILLS = ["the gene's facts changed", "the gene's facts removed", "a line added to the gene's facts"]
_VERDICT_CLEARED = 'ranked[e1].verdict cleared: its diagnoses changed; the user reviews it again'


@pytest.mark.parametrize('facts', _VARIANT_REFILLED, ids=_VARIANT_REFILLS)
def test_a_changed_fact_of_a_variant_clears_the_verdict_on_the_entry(facts: Mapping[str, object] | None) -> None:
    """The facts lie beneath the entry, and its guards ignore nothing."""
    old = _one_variant(facts=_FACTS)
    old.ranked[0].verdict = _Record.VERDICT_VIABLE
    new = _one_variant(facts=facts)

    carried, cleared = ownership.carry(old, new)

    assert isinstance(carried, _Record)
    assert carried.ranked[0].verdict == _Record.VERDICT_UNSPECIFIED
    assert [str(each) for each in cleared] == [_VERDICT_CLEARED]


@pytest.mark.parametrize('gene_facts', _GENE_REFILLED, ids=_GENE_REFILLS)
def test_a_changed_fact_of_a_gene_clears_the_verdict_on_the_entry(gene_facts: Mapping[str, object] | None) -> None:
    old = _one_variant(gene_facts=_GENE_FACTS)
    old.ranked[0].verdict = _Record.VERDICT_VIABLE
    new = _one_variant(gene_facts=gene_facts)

    carried, cleared = ownership.carry(old, new)

    assert isinstance(carried, _Record)
    assert carried.ranked[0].verdict == _Record.VERDICT_UNSPECIFIED
    assert [str(each) for each in cleared] == [_VERDICT_CLEARED]


@pytest.mark.parametrize('facts', _VARIANT_REFILLED, ids=_VARIANT_REFILLS)
def test_a_changed_fact_of_a_variant_keeps_the_tick_on_its_reads(facts: Mapping[str, object] | None) -> None:
    """The tick's guard ignores the variant's facts: the reads are of the allele, whatever a source states of it."""
    old = _one_variant(facts=_FACTS)
    old.ranked[0].diagnoses[0].variants[0].reads_checked = True
    new = _one_variant(facts=facts)

    carried, cleared = ownership.carry(old, new)

    assert isinstance(carried, _Record)
    assert carried.ranked[0].diagnoses[0].variants[0].reads_checked is True
    assert cleared == []


def test_a_change_that_alters_a_fact_and_leaves_the_verdict_set_breaks_the_rule() -> None:
    old = _one_variant(facts=_FACTS)
    old.ranked[0].verdict = _Record.VERDICT_VIABLE
    new = _one_variant(facts={'population': {'joint': {'allele_count': '4'}, 'source': _TABLES}})
    new.ranked[0].verdict = _Record.VERDICT_VIABLE

    assert [str(violation) for violation in ownership.violations(old, new)] == [
        f'ranked[e1].verdict {ownership.NOT_CLEARED}'
    ]


def test_a_user_s_judgements_on_an_entry_and_its_variant_are_cleared_when_the_variant_s_position_changes() -> None:
    old = _one_variant()
    old.ranked[0].verdict = _Record.VERDICT_VIABLE
    old.ranked[0].diagnoses[0].variants[0].reads_checked = True
    new = _one_variant(pos=2000301)

    carried, cleared = ownership.carry(old, new)

    assert isinstance(carried, _Record)
    assert carried.ranked[0].verdict == _Record.VERDICT_UNSPECIFIED
    assert carried.ranked[0].diagnoses[0].variants[0].reads_checked is False
    assert sorted(str(each) for each in cleared) == [
        'ranked[e1].diagnoses[d1].variants[v1].reads_checked cleared: its pos changed; the user reviews it again',
        'ranked[e1].verdict cleared: its diagnoses changed; the user reviews it again',
    ]


_ON_ENSEMBL = {'accession': 'ENST00000999990.1', 'reason': 'The exon that holds the variant is in this one alone.'}
_ON_REFSEQ = {'accession': 'NM_999990.2', 'reason': 'The laboratory reports on this transcript.'}


@pytest.mark.parametrize(
    ('before', 'after'),
    [(None, _ON_ENSEMBL), (_ON_ENSEMBL, _ON_REFSEQ), (_ON_ENSEMBL, None)],
    ids=['a transcript named', 'another transcript named', 'the named transcript removed'],
)
def test_a_changed_transcript_clears_the_verdict_on_the_entry_and_keeps_the_tick_on_the_variant_s_reads(
    before: Mapping[str, str] | None, after: Mapping[str, str] | None
) -> None:
    """The reads are of the allele, whatever transcript it is read on; the entry's claim is on the transcript."""
    old = _one_variant(transcript=before)
    old.ranked[0].verdict = _Record.VERDICT_VIABLE
    old.ranked[0].diagnoses[0].variants[0].reads_checked = True
    new = _one_variant(transcript=after)

    carried, cleared = ownership.carry(old, new)

    assert isinstance(carried, _Record)
    assert carried.ranked[0].diagnoses[0].variants[0].reads_checked is True
    assert carried.ranked[0].verdict == _Record.VERDICT_UNSPECIFIED
    assert [str(each) for each in cleared] == [
        'ranked[e1].verdict cleared: its diagnoses changed; the user reviews it again'
    ]
