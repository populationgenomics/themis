"""Tests for tools.resources.phenotype_ontology: what a term table states of an OBO release, and what is refused."""

from __future__ import annotations

import pathlib
import re
from collections.abc import Callable

import pytest

from tests.tools import conftest
from themis.family_data import phenotype_terms
from tools.resources import phenotype_ontology

_RELEASE = '2026-01-02'
_DATA_VERSION = conftest.ONTOLOGY_DATA_VERSION
_HEADER = f'format-version: 1.2\ndata-version: {_DATA_VERSION}\n'
_ALL = '[Term]\nid: XP:0000001\nname: All\n'
_GAIT = '[Term]\nid: XP:0000010\nname: Wobbly gait\n'
_OBSOLETE_GAIT = _GAIT + 'is_obsolete: true\n'
# Code points no label holds, each written raw into a name. Line feed and carriage return end the line instead,
# and a tab is the format's whitespace at either end of a value.
_CONTROLS = [0x00, 0x07, 0x0B, 0x0C, 0x1B, 0x1F, 0x7F, 0x80, 0x85, 0x9F, 0x2028, 0x2029]
# A tag and its colon at the start of a line.
_TAG = re.compile(r'^[a-z_-]+:', re.MULTILINE)


def _derive(tmp_path: pathlib.Path, text: str | bytes) -> phenotype_terms.Table:
    path = tmp_path / 'ontology.obo'
    path.write_bytes(text.encode() if isinstance(text, str) else text)
    return phenotype_ontology.derive(path, release=_RELEASE, data_version=_DATA_VERSION)


def _invented(tmp_path: pathlib.Path) -> phenotype_terms.Table:
    return _derive(tmp_path, conftest.ONTOLOGY_OBO)


def test_every_term_stanza_is_a_term_and_no_other_stanza_is(tmp_path: pathlib.Path) -> None:
    stated = re.findall(r'^\[Term\]\nid: (\S+)$', conftest.ONTOLOGY_OBO, re.MULTILINE)
    assert sorted(_invented(tmp_path).terms) == sorted(stated)


def test_the_table_states_the_release_it_was_derived_for(tmp_path: pathlib.Path) -> None:
    assert _invented(tmp_path).release == _RELEASE


def test_a_label_is_the_name_as_the_release_states_it_with_its_escapes_resolved(tmp_path: pathlib.Path) -> None:
    terms = _invented(tmp_path).terms
    assert terms['XP:0000010'].label == 'Wobbly gait'
    assert terms['XP:0000012'].label == 'obsolete Wobbly walk'
    assert terms['XP:0000040'].label == 'Blue: left sided "spot" (type, B!) [x] {y} a\\b'


def test_a_term_is_obsolete_exactly_where_the_release_marks_it(tmp_path: pathlib.Path) -> None:
    obsolete = {term_id for term_id, term in _invented(tmp_path).terms.items() if term.obsolete}
    stanzas = [stanza for stanza in conftest.ONTOLOGY_OBO.split('\n\n') if stanza.startswith('[Term]')]
    marked = {
        re.findall(r'^id: (\S+)$', stanza, re.MULTILINE)[0] for stanza in stanzas if 'is_obsolete: true' in stanza
    }
    assert obsolete == marked
    assert obsolete


def test_every_alternative_id_is_merged_into_the_term_that_lists_it(tmp_path: pathlib.Path) -> None:
    assert _invented(tmp_path).merged_into == {
        'XP:0000011': 'XP:0000010',
        'XP:0000012': 'XP:0000010',
        'XP:0000013': 'XP:0000010',
        'XP:0000014': 'XP:0000010',
        'XP:0000021': 'XP:0000020',
    }


def test_a_term_names_a_replacement_only_where_the_release_names_exactly_one(tmp_path: pathlib.Path) -> None:
    named = {term_id: term.replaced_by for term_id, term in _invented(tmp_path).terms.items() if term.replaced_by}
    assert named == {'XP:0000012': 'XP:0000010', 'XP:0000031': 'XP:0000010', 'XP:0000050': 'XP:0000012'}


@pytest.mark.parametrize(
    'term_id',
    [
        pytest.param('XP:0000013', id='none-named-and-an-alternative-id-of-a-current-term'),
        pytest.param('XP:0000014', id='several-named-and-an-alternative-id-of-a-current-term'),
        pytest.param('XP:0000020', id='none-named'),
        pytest.param('XP:0000030', id='several-named'),
    ],
)
def test_an_obsolete_term_for_which_the_release_names_no_one_replacement_has_none(
    tmp_path: pathlib.Path, term_id: str
) -> None:
    term = _invented(tmp_path).terms[term_id]
    assert (term.obsolete, term.replaced_by) == (True, None)


def test_the_table_does_not_depend_on_the_order_of_the_stanzas(tmp_path: pathlib.Path) -> None:
    header, *stanzas = conftest.ONTOLOGY_OBO.split('\n\n')
    reordered = '\n\n'.join([header, *reversed(stanzas)])
    assert phenotype_terms.encode(_derive(tmp_path, reordered)) == phenotype_terms.encode(_invented(tmp_path))


@pytest.mark.parametrize(
    'rewrite',
    [
        pytest.param(lambda text: text.replace('\n', '\r\n'), id='crlf'),
        pytest.param(lambda text: text.replace('\n\n', '\r\n\r\n'), id='crlf-on-some-lines'),
        pytest.param(lambda text: text.replace('\n', '\r\n').rstrip('\r\n'), id='crlf-and-no-final-line-end'),
        pytest.param(lambda text: text.rstrip('\n'), id='no-final-newline'),
        pytest.param(lambda text: text.replace('\n', ' \t\n'), id='trailing-whitespace'),
        pytest.param(lambda text: text.replace('\n', ' \t\r\n'), id='trailing-whitespace-before-crlf'),
        pytest.param(lambda text: _TAG.sub(lambda tag: f'{tag[0]}\t ', text), id='whitespace-after-the-tag'),
    ],
)
def test_line_ends_and_the_format_s_whitespace_do_not_change_the_table(
    tmp_path: pathlib.Path, rewrite: Callable[[str], str]
) -> None:
    rewritten = rewrite(conftest.ONTOLOGY_OBO)
    assert rewritten != conftest.ONTOLOGY_OBO
    assert phenotype_terms.encode(_derive(tmp_path, rewritten.encode())) == phenotype_terms.encode(_invented(tmp_path))


@pytest.mark.parametrize(
    'text',
    [
        pytest.param(f'{_HEADER}\n{_GAIT}'.replace('\n', '\r'), id='a-file-of-carriage-returns-alone'),
        pytest.param(f'{_HEADER}\n[Term]\nid: XP:0000010\nname: Wobbly gait\ris_obsolete: true\n', id='after-a-name'),
        pytest.param(f'{_HEADER}\n{_GAIT}def: "Unsteady."\ris_obsolete: true\n', id='in-a-tag-that-is-passed-over'),
        pytest.param(f'{_HEADER}\n{_GAIT}\r\r\nis_obsolete: true\n', id='before-a-line-end'),
        pytest.param(f'{_HEADER}\n{_GAIT}is_obsolete: true\r', id='last-in-the-file'),
        pytest.param(f'{_HEADER}\n{_GAIT}\n! a comment\ris_obsolete: true\n', id='in-a-comment-line'),
    ],
)
def test_a_carriage_return_that_ends_no_line_is_refused_and_never_ends_one_unseen(
    tmp_path: pathlib.Path, text: str
) -> None:
    with pytest.raises(phenotype_ontology.OntologyError, match='carriage return'):
        _derive(tmp_path, text)


@pytest.mark.parametrize('code_point', [0xA0, 0x0C, 0x2028], ids=['no-break-space', 'form-feed', 'line-separator'])
@pytest.mark.parametrize(
    ('text', 'error', 'match'),
    [
        pytest.param(
            f'{_HEADER}\n[Term]\nid: XP:0000010{{}}\nname: Wobbly gait\n',
            phenotype_terms.TableError,
            'no term id',
            id='an-id',
        ),
        pytest.param(
            f'{_HEADER}\n{_GAIT}alt_id: XP:0000011{{}}\n', phenotype_terms.TableError, 'no term id', id='alt-id'
        ),
        pytest.param(
            f'{_HEADER}\n{_OBSOLETE_GAIT}replaced_by: XP:0000001{{}}\n\n{_ALL}',
            phenotype_ontology.OntologyError,
            'no term of the file',
            id='a-replacement',
        ),
        pytest.param(
            f'{_HEADER}\n{_GAIT}is_obsolete: true{{}}\n',
            phenotype_ontology.OntologyError,
            'neither true nor false',
            id='a-flag',
        ),
        pytest.param(
            f'format-version: 1.2\ndata-version: {_DATA_VERSION}{{}}\n\n{_GAIT}',
            phenotype_ontology.OntologyError,
            'data-version',
            id='the-data-version',
        ),
    ],
)
def test_whitespace_other_than_the_format_s_after_a_value_is_refused_with_the_value(
    tmp_path: pathlib.Path, text: str, error: type[Exception], match: str, code_point: int
) -> None:
    with pytest.raises(error, match=match):
        _derive(tmp_path, text.format(chr(code_point)))


def test_a_tab_inside_a_name_is_refused(tmp_path: pathlib.Path) -> None:
    with pytest.raises(phenotype_terms.TableError, match='control character'):
        _derive(tmp_path, f'{_HEADER}\n[Term]\nid: XP:0000010\nname: Wobbly\tgait\n')


@pytest.mark.parametrize('kind', ['Typedef', 'Instance'])
def test_a_stanza_of_another_kind_the_format_defines_is_passed_over(tmp_path: pathlib.Path, kind: str) -> None:
    table = _derive(tmp_path, f'{_HEADER}\n{_GAIT}\n[{kind}]\nid: XP:0000020\nname: Not a term\n')
    assert list(table.terms) == ['XP:0000010']


@pytest.mark.parametrize('kind', ['term', 'TERM', 'Terms', 'Term ', '', 'Annotation'])
def test_a_stanza_of_a_kind_the_format_does_not_define_is_refused(tmp_path: pathlib.Path, kind: str) -> None:
    with pytest.raises(phenotype_ontology.OntologyError, match='a stanza of kind'):
        _derive(tmp_path, f'{_HEADER}\n{_GAIT}\n[{kind}]\nid: XP:0000020\nname: Not a term\n')


@pytest.mark.parametrize(
    'header',
    [
        pytest.param('format-version: 1.2\n', id='no-data-version'),
        pytest.param('data-version: hp/releases/2025-12-31\n', id='another-release'),
        pytest.param(f'data-version: mp/releases/{_RELEASE}\n', id='another-ontology'),
        pytest.param(f'data-version: {_RELEASE}\n', id='the-release-name-alone'),
        pytest.param(f'data-version: x{_DATA_VERSION}\n', id='a-longer-value-ending-in-it'),
        pytest.param(f'data-version: {_DATA_VERSION}x\n', id='a-longer-value-starting-with-it'),
        pytest.param(f'data-version: {_DATA_VERSION}\ndata-version: {_DATA_VERSION}\n', id='two-data-versions'),
    ],
)
def test_a_file_whose_header_does_not_state_the_expected_data_version_is_refused(
    tmp_path: pathlib.Path, header: str
) -> None:
    with pytest.raises(phenotype_ontology.OntologyError, match='data-version'):
        _derive(tmp_path, f'{header}\n{_GAIT}')


def test_a_data_version_stated_in_a_stanza_is_not_the_header_s(tmp_path: pathlib.Path) -> None:
    with pytest.raises(phenotype_ontology.OntologyError, match='the header states 0 `data-version` lines'):
        _derive(tmp_path, f'format-version: 1.2\n\n{_GAIT}data-version: {_DATA_VERSION}\n')


@pytest.mark.parametrize(
    ('stanzas', 'match'),
    [
        pytest.param(_GAIT + '\n' + _GAIT, 'XP:0000010 is a term twice', id='an-id-twice'),
        pytest.param(
            _GAIT + 'alt_id: XP:0000011\n\n[Term]\nid: XP:0000020\nname: Other\nalt_id: XP:0000011\n',
            'XP:0000011 is claimed as an alternative id twice',
            id='an-alternative-id-of-two-terms',
        ),
        pytest.param(
            _GAIT + 'alt_id: XP:0000011\nalt_id: XP:0000011\n',
            'XP:0000011 is claimed as an alternative id twice',
            id='an-alternative-id-twice-in-one-term',
        ),
        pytest.param('[Term]\nname: Wobbly gait\n', '0 `id` lines', id='no-id'),
        pytest.param('[Term]\nid: XP:0000010\nid: XP:0000011\nname: Wobbly gait\n', '2 `id` lines', id='two-ids'),
        pytest.param('[Term]\nid: XP:0000010\n', '0 `name` lines', id='no-name'),
        pytest.param(_GAIT + 'name: Unsteady gait\n', '2 `name` lines', id='two-names'),
        pytest.param(_GAIT + 'is_obsolete: yes\n', 'neither true nor false', id='obsolete-not-a-flag'),
        pytest.param(_GAIT + 'is_obsolete: true\nis_obsolete: true\n', '2 `is_obsolete` lines', id='obsolete-twice'),
        pytest.param('[Term]\nid: XP:0000010\nname: Gait ! wobbly\n', "unescaped '!'", id='a-comment-in-a-name'),
        pytest.param('[Term]\nid: XP:0000010\nname: Gait {wobbly}\n', "unescaped '{'", id='qualifiers-in-a-name'),
        pytest.param('[Term]\nid: XP:0000010\nname: Gait \\q\n', 'unknown escape', id='an-unknown-escape'),
        pytest.param('[Term]\nid: XP:0000010\nname: Wobbly \\\ngait\n', 'trailing backslash', id='a-continued-line'),
        pytest.param(_GAIT + 'no tag on this line\n', 'neither a stanza header nor', id='a-line-without-a-tag'),
        pytest.param('[Term\nid: XP:0000010\nname: Wobbly gait\n', 'neither a stanza header nor', id='a-broken-header'),
        pytest.param(
            _GAIT + 'replaced_by: XP:0000001\n\n' + _ALL, 'without being obsolete', id='a-current-term-replaced'
        ),
        pytest.param(
            _GAIT + 'replaced_by: XP:0000001\nreplaced_by: XP:0000002\n\n' + _ALL,
            'without being obsolete',
            id='a-current-term-replaced-twice',
        ),
        pytest.param(_OBSOLETE_GAIT + 'replaced_by: XP:0000099\n', 'no term of the file', id='an-unknown-replacement'),
        pytest.param(
            _OBSOLETE_GAIT + 'replaced_by: XP:0000001\nreplaced_by: XP:0000099\n\n' + _ALL,
            "'XP:0000099', which is no term of the file",
            id='an-unknown-replacement-among-several',
        ),
        pytest.param(
            _OBSOLETE_GAIT + 'replaced_by: XP:0000001 {source="x"}\n\n' + _ALL,
            'no term of the file',
            id='qualifiers-on-a-replacement',
        ),
        pytest.param(
            _OBSOLETE_GAIT + 'replaced_by: XP:0000002\n\n' + _ALL + 'alt_id: XP:0000002\n',
            'no term of the file',
            id='a-replacement-that-is-only-an-alternative-id',
        ),
    ],
)
def test_a_file_that_cannot_be_read_with_certainty_or_contradicts_itself_is_refused(
    tmp_path: pathlib.Path, stanzas: str, match: str
) -> None:
    with pytest.raises(phenotype_ontology.OntologyError, match=match):
        _derive(tmp_path, f'{_HEADER}\n{stanzas}')


@pytest.mark.parametrize(
    ('stanzas', 'match'),
    [
        pytest.param('[Term]\nid: XP_0000010\nname: Wobbly gait\n', 'no term id', id='an-id-that-is-no-curie'),
        pytest.param(_GAIT + 'alt_id: XP:0000011 {source="x"}\n', 'no term id', id='qualifiers-on-an-id'),
        pytest.param('[Term]\nid: XP:0000010\nname: \\W\n', 'label', id='a-blank-name'),
        pytest.param(_GAIT + 'alt_id: XP:0000010\n', 'an alternative id of itself', id='an-alternative-id-of-itself'),
        pytest.param(
            _GAIT + 'alt_id: XP:0000001\n\n' + _ALL,
            'XP:0000001 is a current term and also an alternative id',
            id='an-alternative-id-that-is-a-current-term',
        ),
        pytest.param(_OBSOLETE_GAIT + 'replaced_by: XP:0000010\n', 'the term itself', id='a-term-replaced-by-itself'),
    ],
)
def test_a_release_that_states_what_no_table_holds_is_refused(tmp_path: pathlib.Path, stanzas: str, match: str) -> None:
    with pytest.raises(phenotype_terms.TableError, match=match):
        _derive(tmp_path, f'{_HEADER}\n{stanzas}')


@pytest.mark.parametrize('name', ['Wobbly{}gait', '{}Wobbly gait', 'Wobbly gait{}'], ids=['inside', 'first', 'last'])
@pytest.mark.parametrize('code_point', _CONTROLS, ids=[f'U+{code_point:04X}' for code_point in _CONTROLS])
def test_a_name_holding_a_control_character_or_a_line_separator_is_refused(
    tmp_path: pathlib.Path, code_point: int, name: str
) -> None:
    with pytest.raises(phenotype_terms.TableError, match='control character'):
        _derive(tmp_path, f'{_HEADER}\n[Term]\nid: XP:0000010\nname: {name.format(chr(code_point))}\n')


@pytest.mark.parametrize('name', ['Wobbly{}gait', '{}Wobbly gait', 'Wobbly gait{}'], ids=['inside', 'first', 'last'])
@pytest.mark.parametrize('escape', ['\\n', '\\t'])
def test_an_escape_that_stands_for_a_newline_or_a_tab_is_resolved_and_the_name_refused(
    tmp_path: pathlib.Path, escape: str, name: str
) -> None:
    with pytest.raises(phenotype_terms.TableError, match='control character'):
        _derive(tmp_path, f'{_HEADER}\n[Term]\nid: XP:0000010\nname: {name.format(escape)}\n')


def test_a_file_that_is_not_utf_8_is_refused(tmp_path: pathlib.Path) -> None:
    with pytest.raises(UnicodeDecodeError):
        _derive(tmp_path, _HEADER.encode() + b'\n[Term]\nid: XP:0000010\nname: Caf\xe9\n')


def test_a_trailing_comment_on_an_id_or_a_flag_is_dropped(tmp_path: pathlib.Path) -> None:
    text = f'{_HEADER}\n{_GAIT}\n[Term]\nid: XP:0000012 ! the old id\nname: obsolete Walk\n'
    text += 'is_obsolete: true ! retired\nreplaced_by: XP:0000010 ! Wobbly gait\n'
    assert _derive(tmp_path, text).terms['XP:0000012'] == phenotype_terms.Term(
        'obsolete Walk', obsolete=True, replaced_by='XP:0000010'
    )
