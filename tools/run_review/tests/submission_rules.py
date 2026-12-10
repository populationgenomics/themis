"""The rules the evaluation's specification puts on a submission, transcribed for the tests.

This repository takes nothing from the evaluation's code, so `broken` states the specification's rules a second
time, apart from the converter under test: the keys that a submission, an entry, a candidate diagnosis and a
variant hold, which of those keys may be left out, and the values each takes. An optional key is left out where
it does not apply, and it is never null.

The specification names the keys, the limits and the vocabularies. For the form of a variant and of a disease id
it points to the evaluation's own schema, and those forms are transcribed from there: the 25 chromosome names, the
letters of an allele, a position of at least 1, and the three ontology prefixes before a number.

A candidate diagnosis holds one variant or more, and the specification sets no maximum. Three rules tie one key to
another: `phase` is stated exactly by a candidate diagnosis that holds two or more variants other than a `<UPD>`,
`end` exactly beside a symbolic allele and not before `pos`, and `ref` is one base beside a symbolic allele. A
variant also lies within its chromosome: its `pos` and its last base are at most the length of `chrom` on GRCh38.
The last base is `end` beside a symbolic allele, and for an allele in bases it is `pos` plus the length of `ref`,
less one. `broken` has no rule for `pos` itself, because a `pos` beyond the chromosome puts the last base beyond
it too, or the `end` before `pos`. `CHROMOSOME_LENGTHS` holds the 25 lengths, taken from the index of the
reference that `resources/reference.toml` pins as `broad-hg38`. The specification ties no word to a chromosome
and no mode of inheritance to one. A zygosity that cannot apply where its variant lies, or a phase that
contradicts the zygosities of its variants or the chromosomes they lie on, is read as written, so `broken` does
not refuse it. The word `unknown` is a phase like the other two.

One rule holds the candidate diagnoses of an entry to each other: no two of them have the same variants, so an
entry holds at most one candidate diagnosis on a given set of them. A variant counts by its `chrom`, `pos`, `ref`,
`alt` and `end`, in any order and whatever else it and its candidate diagnosis state. One deletion that removes
two disease genes is therefore one candidate diagnosis with one disease, as for a contiguous gene deletion. The
record's contract has the same rule, `entry.diagnoses.distinct_variants`, so a run meets it when it writes the
record.

A uniparental disomy is the symbolic allele `<UPD>`, and five more rules hold it. A candidate diagnosis holds at
most one, alone or beside its other variants. It states `parent_of_origin` and may state `disomy`, and no other
variant holds either key. It has no `zygosity`, which every other variant states for itself. A candidate
diagnosis whose only variant is a `<UPD>` is stated under the mode `IMPRINTED`, a mode that any other candidate
diagnosis may state as well. A `<UPD>` is not counted among the variants that state a `phase`, so a candidate
diagnosis of one variant and a `<UPD>` has none, and one of two variants and a `<UPD>` has the phase of the two.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from collections.abc import Set as AbstractSet

ENTRY_LIMIT = 10
DIAGNOSIS_LIMIT = 3
ZYGOSITIES = frozenset({'heterozygous', 'homozygous', 'hemizygous', 'homoplasmic', 'heteroplasmic', 'unknown'})
PHASES = frozenset({'trans', 'cis', 'unknown'})
MODES_OF_INHERITANCE = frozenset({'AD', 'AR', 'XLD', 'XLR', 'MT', 'IMPRINTED'})
PARENTS_OF_ORIGIN = frozenset({'paternal', 'maternal'})
DISOMIES = frozenset({'isodisomy', 'heterodisomy', 'mixed'})
# The number of bases of each chromosome on GRCh38.
CHROMOSOME_LENGTHS: Mapping[str, int] = {
    'chr1': 248956422,
    'chr2': 242193529,
    'chr3': 198295559,
    'chr4': 190214555,
    'chr5': 181538259,
    'chr6': 170805979,
    'chr7': 159345973,
    'chr8': 145138636,
    'chr9': 138394717,
    'chr10': 133797422,
    'chr11': 135086622,
    'chr12': 133275309,
    'chr13': 114364328,
    'chr14': 107043718,
    'chr15': 101991189,
    'chr16': 90338345,
    'chr17': 83257441,
    'chr18': 80373285,
    'chr19': 58617616,
    'chr20': 64444167,
    'chr21': 46709983,
    'chr22': 50818468,
    'chrX': 156040895,
    'chrY': 57227415,
    'chrM': 16569,
}

_CHROMOSOMES = frozenset(CHROMOSOME_LENGTHS)
_BASES = re.compile(r'[ACGTN]+')
_UNIPARENTAL_DISOMY = '<UPD>'
_SYMBOLIC = frozenset({'<DEL>', '<DUP>', '<INV>', _UNIPARENTAL_DISOMY})
_IMPRINTED = 'IMPRINTED'
_DISEASE_ID = re.compile(r'(MONDO|OMIM|ORPHA):[0-9]+')
_DISEASE_LENGTH = 200

type _Identity = tuple[object, object, object, object, object]


def broken(document: object, instance: str) -> list[str]:
    """The rules `document` breaks as a submission for `instance`, each named once per place; none for a valid one."""
    fields = _fields(document, required={'instance', 'ranked'})
    if fields is None:
        return ['a submission holds `instance` and `ranked`, and nothing else']
    found: list[str] = []
    if fields['instance'] != instance:
        found.append('`instance` is the id of the instance answered')
    ranked = fields['ranked']
    if not isinstance(ranked, list) or len(ranked) > ENTRY_LIMIT:
        return [*found, f'`ranked` is a list of at most {ENTRY_LIMIT} entries']
    for entry in ranked:
        found += _entry(entry)
    return found


def _fields(
    value: object, *, required: AbstractSet[str], optional: AbstractSet[str] = frozenset()
) -> dict[str, object] | None:
    """`value` as an object holding every required key, no key besides the optional ones, and no null; else None."""
    if not isinstance(value, dict):
        return None
    fields = {key: item for key, item in value.items() if isinstance(key, str) and item is not None}
    if len(fields) != len(value) or not required <= set(fields) <= required | optional:
        return None
    return fields


def _entry(entry: object) -> list[str]:
    fields = _fields(entry, required={'diagnoses'})
    if fields is None:
        return ['an entry holds `diagnoses`, and nothing else']
    diagnoses = fields['diagnoses']
    if not isinstance(diagnoses, list) or not 1 <= len(diagnoses) <= DIAGNOSIS_LIMIT:
        return [f'an entry holds 1 to {DIAGNOSIS_LIMIT} candidate diagnoses']
    found: list[str] = []
    variant_sets: list[frozenset[_Identity]] = []
    for diagnosis in diagnoses:
        broken_here, identities = _diagnosis(diagnosis)
        found += broken_here
        variant_sets.append(frozenset(identities))
    if not found and len(set(variant_sets)) != len(variant_sets):
        found.append('no two candidate diagnoses of an entry have the same variants')
    return found


def _diagnosis(diagnosis: object) -> tuple[list[str], list[_Identity]]:
    """The rules a candidate diagnosis breaks, and what identifies each of its variants."""
    fields = _fields(diagnosis, required={'variants', 'disease', 'inheritance'}, optional={'phase', 'ontology_id'})
    if fields is None:
        return ['a candidate diagnosis holds `variants`, `disease` and `inheritance`, and may hold two more'], []
    variants = fields['variants']
    if not isinstance(variants, list) or len(variants) < 1:
        return ['a candidate diagnosis holds one variant or more'], []
    found: list[str] = []
    identities: list[_Identity] = []
    for variant in variants:
        broken_here, identity = _variant(variant)
        found += broken_here
        identities.append(identity)
    if not found and len(set(identities)) != len(identities):
        found.append('the variants of a candidate diagnosis differ in `chrom`, `pos`, `ref`, `alt` or `end`')
    disomies = sum(1 for variant in variants if _is_disomy(variant))
    if disomies > 1:
        found.append('a candidate diagnosis holds at most one `<UPD>`')
    if ('phase' in fields) != (len(variants) - disomies >= 2):
        found.append(
            'two or more variants other than a `<UPD>` state `phase`, and no other candidate diagnosis has such a key'
        )
    elif 'phase' in fields and not _one_of(fields['phase'], PHASES):
        found.append('`phase` is one of the three words')
    disease = fields['disease']
    if not isinstance(disease, str) or not 1 <= len(disease) <= _DISEASE_LENGTH:
        found.append(f'`disease` is a label of 1 to {_DISEASE_LENGTH} characters')
    ontology_id = fields.get('ontology_id')
    if 'ontology_id' in fields and not (isinstance(ontology_id, str) and _DISEASE_ID.fullmatch(ontology_id)):
        found.append('`ontology_id` is an id in MONDO, OMIM or Orphanet')
    if not _one_of(fields['inheritance'], MODES_OF_INHERITANCE):
        found.append('`inheritance` is one of the six modes')
    elif len(variants) == 1 and identities[0][3] == _UNIPARENTAL_DISOMY and fields['inheritance'] != _IMPRINTED:
        found.append('a `<UPD>` that is the only variant of a candidate diagnosis is stated under `IMPRINTED`')
    return found, identities


def _is_disomy(variant: object) -> bool:
    return isinstance(variant, dict) and variant.get('alt') == _UNIPARENTAL_DISOMY


def _variant(variant: object) -> tuple[list[str], _Identity]:
    """The rules a variant breaks, and what identifies it among the variants of its entry."""
    nothing: _Identity = (None, None, None, None, None)
    fields = _fields(
        variant,
        required={'chrom', 'pos', 'ref', 'alt'},
        optional={'end', 'zygosity', 'parent_of_origin', 'disomy'},
    )
    if fields is None:
        return ['a variant holds `chrom`, `pos`, `ref` and `alt`, and may hold four more'], nothing
    chrom, pos, ref, alt, end = (fields.get(key) for key in ('chrom', 'pos', 'ref', 'alt', 'end'))
    found: list[str] = []
    symbolic = _one_of(alt, _SYMBOLIC)
    if not _one_of(chrom, _CHROMOSOMES):
        found.append('`chrom` is one of the 25 chromosome names')
    if not _is_position(pos):
        found.append('`pos` is a whole number of at least 1')
    if not (isinstance(ref, str) and _BASES.fullmatch(ref)):
        found.append('`ref` is written in bases')
    if not (symbolic or (isinstance(alt, str) and _BASES.fullmatch(alt))):
        found.append('`alt` is written in bases, or is one of the four symbolic alleles')
    if alt == ref:
        found.append('`alt` differs from `ref`')
    if symbolic != ('end' in fields):
        found.append('`end` comes with a symbolic allele, and with no other')
    if symbolic and isinstance(ref, str) and len(ref) != 1:
        found.append('beside a symbolic allele `ref` is one base')
    if 'end' in fields and not (_is_position(end) and _is_position(pos) and _not_before(end, pos)):
        found.append('`end` is a whole number that does not lie before `pos`')
    elif 'end' in fields and isinstance(chrom, str) and _beyond(end, CHROMOSOME_LENGTHS.get(chrom)):
        found.append('`end` does not lie beyond the last base of `chrom` on GRCh38')
    if not symbolic and isinstance(chrom, str) and _beyond(_last_base(pos, ref), CHROMOSOME_LENGTHS.get(chrom)):
        found.append('the last base of `ref` does not lie beyond the last base of `chrom` on GRCh38')
    found += _carried(fields, uniparental=alt == _UNIPARENTAL_DISOMY)
    return found, (chrom, pos, ref, alt, end) if not found else nothing


def _carried(fields: dict[str, object], *, uniparental: bool) -> list[str]:
    """The rules a variant breaks in the keys that say how it is carried, for a `<UPD>` or for any other variant."""
    found: list[str] = []
    if ('zygosity' in fields) == uniparental:
        found.append('a variant states `zygosity`, and a `<UPD>` has no such key')
    elif 'zygosity' in fields and not _one_of(fields['zygosity'], ZYGOSITIES):
        found.append('`zygosity` is one of the six words')
    if ('parent_of_origin' in fields) != uniparental:
        found.append('a `<UPD>` states `parent_of_origin`, and no other variant has such a key')
    elif uniparental and not _one_of(fields['parent_of_origin'], PARENTS_OF_ORIGIN):
        found.append('`parent_of_origin` is one of the two words')
    if 'disomy' in fields and not uniparental:
        found.append('only a `<UPD>` has the key `disomy`')
    elif 'disomy' in fields and not _one_of(fields['disomy'], DISOMIES):
        found.append('`disomy` is one of the three words')
    return found


def _one_of(value: object, words: AbstractSet[str]) -> bool:
    """Whether `value` is one of `words`; a value JSON has that is no string, such as a list, is not."""
    return isinstance(value, str) and value in words


def _is_position(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _not_before(end: object, pos: object) -> bool:
    return isinstance(end, int) and isinstance(pos, int) and end >= pos


def _last_base(pos: object, ref: object) -> int | None:
    """The position of the last base that `ref` holds from `pos` on; None where one of the two is not well formed."""
    if not (isinstance(pos, int) and _is_position(pos) and isinstance(ref, str) and _BASES.fullmatch(ref)):
        return None
    return pos + len(ref) - 1


def _beyond(position: object, length: int | None) -> bool:
    """Whether `position` lies past a chromosome of `length` bases; None is a chromosome outside the 25, which has none.

    A `position` of None is the last base of a variant that has none to state, and lies past nothing.
    """
    return isinstance(position, int) and length is not None and position > length
