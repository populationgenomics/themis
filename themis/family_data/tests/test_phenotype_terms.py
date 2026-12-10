"""The phenotype term table: the rules a table holds, and its one serialisation. Every term is invented."""

from __future__ import annotations

import json

import pytest

from themis.family_data import phenotype_terms

_RELEASE = '2026-01-02'
_GAIT = phenotype_terms.Term('Wobbly gait')
# 10 is current, with the alternative ids 11 (no term), 12 (replaced by 10), 13 (no replacement) and 15
# (replaced by 1). 20 is obsolete with no replacement, with the alternative ids 21 (no term) and 22 (no
# replacement). 50 is replaced by 12, which is obsolete itself.
_TERMS = {
    'XP:0000001': phenotype_terms.Term('All'),
    'XP:0000010': _GAIT,
    'XP:0000012': phenotype_terms.Term('obsolete Wobbly walk', obsolete=True, replaced_by='XP:0000010'),
    'XP:0000013': phenotype_terms.Term('obsolete Unsteady stride', obsolete=True),
    'XP:0000015': phenotype_terms.Term('obsolete Everything', obsolete=True, replaced_by='XP:0000001'),
    'XP:0000020': phenotype_terms.Term('obsolete Vague finding', obsolete=True),
    'XP:0000022': phenotype_terms.Term('obsolete Vaguer finding', obsolete=True),
    'XP:0000050': phenotype_terms.Term('obsolete Old finding', obsolete=True, replaced_by='XP:0000012'),
}
_MERGED_INTO = {
    'XP:0000011': 'XP:0000010',
    'XP:0000012': 'XP:0000010',
    'XP:0000013': 'XP:0000010',
    'XP:0000015': 'XP:0000010',
    'XP:0000021': 'XP:0000020',
    'XP:0000022': 'XP:0000020',
}

# The form and the bounds `sample_metadata.proto` states for a term id, a label and a release name.
_CONTRACT_MAX_TERM_ID_CHARS = 32
_CONTRACT_MAX_LABEL_CHARS = 255
_CONTRACT_MAX_RELEASE_CHARS = 64
# Code points no label holds: C0 controls, DEL, C1 controls, and the line and paragraph separators.
_REFUSED_IN_A_LABEL = [0x00, 0x09, 0x0A, 0x0D, 0x1F, 0x7F, 0x80, 0x85, 0x9F, 0x2028, 0x2029]


def _table(
    *,
    release: str = _RELEASE,
    terms: dict[str, phenotype_terms.Term] | None = None,
    merged_into: dict[str, str] | None = None,
) -> phenotype_terms.Table:
    return phenotype_terms.Table(
        release=release,
        terms=_TERMS if terms is None else terms,
        merged_into=_MERGED_INTO if merged_into is None else merged_into,
    )


def test_an_id_stands_for_its_own_term() -> None:
    assert _table().term('XP:0000010') is _GAIT


def test_an_alternative_id_stands_for_the_term_it_was_merged_into() -> None:
    assert _table().term('XP:0000011') is _GAIT


@pytest.mark.parametrize('term_id', sorted(_TERMS.keys() & _MERGED_INTO.keys()))
def test_an_id_that_is_a_term_and_an_alternative_id_stands_for_its_own_term(term_id: str) -> None:
    assert _table().term(term_id) is _TERMS[term_id]


@pytest.mark.parametrize('term_id', ['XP:9999999', 'xp:0000010', 'XP:0000010 ', ''])
def test_an_id_the_release_does_not_state_stands_for_no_term(term_id: str) -> None:
    assert _table().term(term_id) is None


@pytest.mark.parametrize(
    'term_id',
    [
        pytest.param('', id='empty'),
        pytest.param('XP', id='no-colon'),
        pytest.param('XP:', id='no-local-id'),
        pytest.param(':0000010', id='no-prefix'),
        pytest.param('1P:0000010', id='prefix-starts-with-a-digit'),
        pytest.param('XP:00:10', id='two-colons'),
        pytest.param('XP:0000010\n', id='trailing-newline'),
        pytest.param('XP: 0000010', id='space'),
        pytest.param('XP:000001' + chr(0x0661), id='non-ascii-digit'),
        pytest.param('XP:' + '0' * (_CONTRACT_MAX_TERM_ID_CHARS - 2), id='too-long'),
    ],
)
def test_an_id_that_is_not_of_the_contract_s_form_is_refused(term_id: str) -> None:
    with pytest.raises(phenotype_terms.TableError, match='no term id'):
        _table(terms={**_TERMS, term_id: phenotype_terms.Term('Invented')})
    with pytest.raises(phenotype_terms.TableError, match='no term id'):
        _table(merged_into={**_MERGED_INTO, term_id: 'XP:0000010'})


def test_an_id_of_the_contract_s_longest_form_is_held() -> None:
    longest = 'XP:' + '0' * (_CONTRACT_MAX_TERM_ID_CHARS - 3)
    assert _table(terms={**_TERMS, longest: _GAIT}).term(longest) is _GAIT


@pytest.mark.parametrize('label', ['', ' \t', 'x' * (_CONTRACT_MAX_LABEL_CHARS + 1)])
def test_a_label_that_is_blank_or_past_the_contract_s_bound_is_refused(label: str) -> None:
    with pytest.raises(phenotype_terms.TableError, match='label'):
        _table(terms={**_TERMS, 'XP:0000060': phenotype_terms.Term(label)})


def test_a_label_at_the_contract_s_bound_is_held() -> None:
    longest = phenotype_terms.Term('é' * _CONTRACT_MAX_LABEL_CHARS)
    assert _table(terms={**_TERMS, 'XP:0000060': longest}).term('XP:0000060') is longest


@pytest.mark.parametrize('label', ['Wobbly{}gait', '{}Wobbly gait', 'Wobbly gait{}'], ids=['inside', 'first', 'last'])
@pytest.mark.parametrize(
    'code_point', _REFUSED_IN_A_LABEL, ids=[f'U+{code_point:04X}' for code_point in _REFUSED_IN_A_LABEL]
)
def test_a_label_holding_a_control_character_or_a_line_separator_is_refused(code_point: int, label: str) -> None:
    with pytest.raises(phenotype_terms.TableError, match='control character'):
        _table(terms={**_TERMS, 'XP:0000060': phenotype_terms.Term(label.format(chr(code_point)))})


@pytest.mark.parametrize('code_point', [0x20, 0xA0, 0xAD, 0x301, 0x200D, 0x1F9B5])
def test_a_label_holding_any_other_character_is_held(code_point: int) -> None:
    term = phenotype_terms.Term(f'Wobbly{chr(code_point)}gait')
    assert _table(terms={**_TERMS, 'XP:0000060': term}).term('XP:0000060') is term


@pytest.mark.parametrize('release', ['', '  ', 'r' * (_CONTRACT_MAX_RELEASE_CHARS + 1)])
def test_a_release_name_that_is_blank_or_past_the_contract_s_bound_is_refused(release: str) -> None:
    with pytest.raises(phenotype_terms.TableError, match='release'):
        _table(release=release)


def test_a_table_without_terms_is_refused() -> None:
    with pytest.raises(phenotype_terms.TableError, match='no term'):
        _table(terms={}, merged_into={})


@pytest.mark.parametrize(
    ('merged_into', 'match'),
    [
        pytest.param({'XP:0000011': 'XP:0000099'}, 'merged into XP:0000099, which is no term', id='into-no-term'),
        pytest.param({'XP:0000011': 'XP:0000021'}, 'which is no term', id='into-an-alternative-id'),
        pytest.param({'XP:0000010': 'XP:0000010'}, 'an alternative id of itself', id='into-itself'),
        pytest.param({'XP:0000020': 'XP:0000020'}, 'an alternative id of itself', id='an-obsolete-term-into-itself'),
        pytest.param({'XP:0000010': 'XP:0000020'}, 'XP:0000010 is a current term', id='a-current-term'),
    ],
)
def test_an_alternative_id_that_no_lookup_can_answer_from_is_refused(merged_into: dict[str, str], match: str) -> None:
    with pytest.raises(phenotype_terms.TableError, match=match):
        _table(merged_into=merged_into)


@pytest.mark.parametrize(
    ('term', 'match'),
    [
        pytest.param(phenotype_terms.Term('Current', replaced_by='XP:0000010'), 'without being obsolete', id='current'),
        pytest.param(
            phenotype_terms.Term('obsolete Lost', obsolete=True, replaced_by='XP:0000099'), 'no term', id='unknown'
        ),
        pytest.param(
            phenotype_terms.Term('obsolete Loop', obsolete=True, replaced_by='XP:0000060'), 'the term itself', id='self'
        ),
        pytest.param(
            phenotype_terms.Term('obsolete Lost', obsolete=True, replaced_by='XP:0000061'),
            'no term',
            id='an-alternative-id',
        ),
    ],
)
def test_a_replacement_that_cannot_be_answered_from_is_refused(term: phenotype_terms.Term, match: str) -> None:
    with pytest.raises(phenotype_terms.TableError, match=match):
        _table(terms={**_TERMS, 'XP:0000060': term}, merged_into={**_MERGED_INTO, 'XP:0000061': 'XP:0000060'})


def test_a_table_survives_its_serialisation() -> None:
    assert phenotype_terms.decode(phenotype_terms.encode(_table())) == _table()


def test_equal_tables_encode_to_the_same_bytes_whatever_order_they_were_filled_in() -> None:
    reordered = _table(terms=dict(reversed(_TERMS.items())), merged_into=dict(reversed(_MERGED_INTO.items())))
    assert phenotype_terms.encode(reordered) == phenotype_terms.encode(_table())


def test_a_label_outside_ascii_survives_its_serialisation() -> None:
    table = _table(terms={**_TERMS, 'XP:0000060': phenotype_terms.Term('Café-au-lait ≤ 5 mm "spot"')})
    assert phenotype_terms.decode(phenotype_terms.encode(table)) == table


def _document(**changes: object) -> bytes:
    document = json.loads(phenotype_terms.encode(_table()))
    return json.dumps({**document, **changes}).encode()


@pytest.mark.parametrize(
    'data',
    [
        pytest.param(b'', id='empty'),
        pytest.param(b'{"format": 1', id='truncated'),
        pytest.param(b'\xff\xfe', id='not-utf-8'),
        pytest.param(b'[]', id='not-an-object'),
        pytest.param(_document(format=phenotype_terms.FORMAT + 1), id='another-format'),
        pytest.param(_document(format=str(phenotype_terms.FORMAT)), id='format-as-a-string'),
        pytest.param(_document(extra={}), id='unknown-key'),
        pytest.param(_document(release=20260102), id='release-not-a-string'),
        pytest.param(_document(terms=[]), id='terms-not-an-object'),
        pytest.param(_document(terms={'XP:0000010': 'Wobbly gait'}), id='term-not-an-object'),
        pytest.param(_document(terms={'XP:0000010': {}}), id='term-without-a-label'),
        pytest.param(_document(terms={'XP:0000010': {'label': 'Wobbly gait', 'consider': []}}), id='unknown-term-key'),
        pytest.param(
            _document(terms={'XP:0000010': {'label': 'Wobbly gait', 'obsolete': 1}}), id='obsolete-not-a-flag'
        ),
        pytest.param(
            _document(terms={'XP:0000010': {'label': 'Wobbly gait', 'obsolete': True, 'replaced_by': None}}),
            id='replacement-not-a-string',
        ),
        pytest.param(_document(merged_into={'XP:0000011': 10}), id='merged-into-not-a-string'),
        pytest.param(
            b'{"format": 1, "release": "r", "merged_into": {}, '
            b'"terms": {"XP:0000010": {"label": "a"}, "XP:0000010": {"label": "b"}}}',
            id='a-term-twice',
        ),
    ],
)
def test_bytes_that_are_no_table_of_this_format_are_refused(data: bytes) -> None:
    with pytest.raises(phenotype_terms.TableError):
        phenotype_terms.decode(data)


def test_a_document_whose_table_breaks_a_rule_is_refused() -> None:
    with pytest.raises(phenotype_terms.TableError, match='merged into XP:0000099'):
        phenotype_terms.decode(_document(merged_into={'XP:0000011': 'XP:0000099'}))
