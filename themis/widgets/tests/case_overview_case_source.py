"""The source of the case overview's case file: records in JSON form, each with the rules it breaks.

`case_files` writes what `cases` returns to apps/web/src/widgets/case-overview-cases.test-support.json, which the
Python and the TypeScript suite both read, so the two protovalidate runtimes are held to one table. A test reads the
file through `case_files.CASE_OVERVIEW_CASES`. A record is written with its proto field names, the form `json_format`
gives with field names preserved.
"""

from __future__ import annotations

type Json = dict[str, object]

_NON_BLANK = 'case_overview.phenotype_summary.non_blank'
_PATTERN = 'string.pattern'
_MAX_LEN = 'string.max_len'
_SUMMARY_LENGTH = 600
_NOTE_LENGTH = 4000
_TERM_LENGTH = 32
_TERMS = 8

# An overview as a run and a user leave it: the summary, the terms it highlights, and a user's tick and note.
JSON_FORM: Json = {
    'phenotype_summary': 'Global developmental delay and seizures from infancy in the one affected child.',
    'highlighted_term_ids': ['HP:0001263', 'HP:0001250'],
    'summary_accurate': True,
    'note': 'The seizures began later than the record says.',
}


def _overview(**changes: object) -> Json:
    """One overview that breaks no rule, with `changes` laid over its fields."""
    return {'phenotype_summary': 'Seizures from infancy.'} | changes


def _terms(count: int) -> list[str]:
    return [f'HP:{number:07d}' for number in range(1, count + 1)]


def _accepted() -> list[tuple[str, Json]]:
    return [
        ('a summary alone', _overview()),
        ('a summary of one character', _overview(phenotype_summary='x')),
        (f'a summary of {_SUMMARY_LENGTH} characters', _overview(phenotype_summary='x' * _SUMMARY_LENGTH)),
        # The bound counts characters, so a character of two bytes counts once.
        (
            f'a summary of {_SUMMARY_LENGTH} characters of two bytes each',
            _overview(phenotype_summary='é' * _SUMMARY_LENGTH),
        ),
        ('a summary of two lines', _overview(phenotype_summary='Seizures from infancy.\nShort stature.')),
        ('a summary that begins and ends in a space', _overview(phenotype_summary=' Seizures. ')),
        ('a highlighted term', _overview(highlighted_term_ids=['HP:0001250'])),
        (f'{_TERMS} highlighted terms', _overview(highlighted_term_ids=_terms(_TERMS))),
        (
            f'a term id of {_TERM_LENGTH} characters',
            _overview(highlighted_term_ids=['HP:' + '0' * (_TERM_LENGTH - 3)]),
        ),
        ('a term id from another ontology', _overview(highlighted_term_ids=['MP:0000001'])),
        ('a term id of letters, digits and underscores', _overview(highlighted_term_ids=['Ab_1:c_2'])),
        ('an overview a user ticked as accurate', _overview(summary_accurate=True)),
        (f'a note of {_NOTE_LENGTH} characters', _overview(note='x' * _NOTE_LENGTH)),
    ]


def _refused() -> list[tuple[str, Json, list[str]]]:
    blank = ['', ' ', '\n', ' \t\r\n ']
    terms = ['', 'Seizure', 'HP:', ':0001250', '1HP:0001250', 'HP 0001250', 'HP:0001250 ', 'HP:0001250\n', 'HP:1,HP:2']
    return [
        *((f'the summary {text!r}', _overview(phenotype_summary=text), [_NON_BLANK]) for text in blank),
        (
            f'a summary of {_SUMMARY_LENGTH + 1} characters',
            _overview(phenotype_summary='x' * (_SUMMARY_LENGTH + 1)),
            [_MAX_LEN],
        ),
        (f'{_TERMS + 1} highlighted terms', _overview(highlighted_term_ids=_terms(_TERMS + 1)), ['repeated.max_items']),
        (
            'one highlighted term twice',
            _overview(highlighted_term_ids=['HP:0001250', 'HP:0001263', 'HP:0001250']),
            ['repeated.unique'],
        ),
        *((f'the highlighted term {term!r}', _overview(highlighted_term_ids=[term]), [_PATTERN]) for term in terms),
        (
            f'a term id of {_TERM_LENGTH + 1} characters',
            _overview(highlighted_term_ids=['HP:' + '0' * (_TERM_LENGTH - 2)]),
            [_MAX_LEN],
        ),
        (f'a note of {_NOTE_LENGTH + 1} characters', _overview(note='x' * (_NOTE_LENGTH + 1)), [_MAX_LEN]),
    ]


def cases() -> Json:
    """The case file's content: the record whose JSON form is held, and the cases.

    A case's `rules` are the ids of the rules its record breaks, sorted; none for a record that is accepted.
    """
    accepted, refused = _accepted(), _refused()
    names = [name for name, *_ in [*accepted, *refused]]
    if len(names) != len(set(names)):
        raise ValueError(f'case names used twice: {sorted({name for name in names if names.count(name) > 1})}')
    return {
        'json_form': JSON_FORM,
        'cases': [
            *({'name': name, 'record': record, 'rules': []} for name, record in accepted),
            *({'name': name, 'record': record, 'rules': sorted(rules)} for name, record, rules in refused),
        ],
    }
