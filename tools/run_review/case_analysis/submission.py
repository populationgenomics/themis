"""The candidate diagnoses of a case analysis as a submission to an evaluation.

The evaluation takes one JSON document for each of its case instances: the instance's id, and a ranked list of
entries that each hold the candidate diagnoses claimed together. The record holds that list among much else, so
`document` converts the list field by field. Every name the submission uses is in the tables below, a key for each
field of the record that the submission's format has a place for and a word for each member of its vocabularies,
and nothing else in this module spells one.

The ranking alone reaches the evaluation: the entries in their order, the diagnoses of each, and of a diagnosis its
variants, phase, disease, ontology id and mode of inheritance. A submission states no member of the family, as the
record names none. Whom its candidate diagnoses are about follows from the run's kickoff text, where that names a
member. The format has no place for anything else the record states, which the four `..._FIELDS_LEFT_OUT` tables
list by field: the call on the list and its summary, the candidates set aside, the keys that tell entries, diagnoses
and variants apart, the ratings of an entry and of a diagnosis with their reasons, an entry's rationale, what speaks
against it, its citations and the terms and features it leaves unexplained, the gene of a diagnosis, the terms and
features it explains and the facts about its gene, the transcript a variant names, its origin and the facts about
it, and what a user set on an entry or a variant. A field left out that holds a message is left out with all that
the message holds.

A run submits what it left, and the ranking alone decides whether what it left is a submission. `deciding` is that
rule: it returns the record with every field of the four tables cleared, and a record is a submission when what
it returns keeps the contract's rules. Those are the rules of a variant, of the variants of a diagnosis and their
phase, of a disease and its ontology id, of a mode of inheritance and of an entry. One rule of the contract has a
field left out be stated, the origin of a variant, so nothing that `deciding` returns keeps it:
`RULES_OF_FIELDS_LEFT_OUT` names it, and it is not asked. A fault in any other part of the record, such as a
reason longer than the contract allows, a key in a form that the contract does not admit, a variant that states no
origin or a block of facts that breaks a rule, costs the run nothing that the evaluation reads. The ranking is
submitted as it would be without the fault, and `Submitted.note` says what is at fault beside it.

A ranking with no entry is a submission with no entries where the record states the outcome that there is no
strong candidate, which the contract has every empty list state. An empty list with another outcome, or none,
is the record of a run that had not made its call: its ranking breaks that rule, and it submits nothing. A run
that left no record submits nothing either, which is not a submission with an empty list, so `of_run` returns the
two as different types.

Nothing is converted by default, and each refusal says whose fault it is. `InvalidRecordError` and
`widget_record.RecordError` are about what the run left: a ranking that breaks the contract's rules, a file in
another encoding than assets are written in, or a file that is no asset of the record's type. `UnmappedError` is
this module falling behind the contract: the ranking holds a field or an enum number that a newer schema declares,
or a member that has no word in the tables. What a newer schema declares in a part that the submission leaves out
stops nothing, and the note says that the record holds it.
"""

from __future__ import annotations

import dataclasses
import json
import pathlib
from collections.abc import Mapping

from google.protobuf import descriptor, message

from themis.widgets.models import candidate_diagnoses_pb2
from tools.run_review import protos, widget_record
from tools.run_review.case_analysis import candidates_record

type Json = dict[str, object]

_Record = candidate_diagnoses_pb2.CandidateDiagnoses
_Diagnosis = _Record.CandidateDiagnosis
_Variant = _Record.Variant

# The key that names the instance answered, which the record has no field for.
INSTANCE_KEY = 'instance'

# The submission's key for each field of the record's messages, by the field's name.
RECORD_KEYS: Mapping[str, str] = {'ranked': 'ranked'}
ENTRY_KEYS: Mapping[str, str] = {'diagnoses': 'diagnoses'}
DIAGNOSIS_KEYS: Mapping[str, str] = {
    'variants': 'variants',
    'phase': 'phase',
    'disease': 'disease',
    'ontology_id': 'ontology_id',
    'inheritance': 'inheritance',
}
VARIANT_KEYS: Mapping[str, str] = {
    'chrom': 'chrom',
    'pos': 'pos',
    'ref': 'ref',
    'alt': 'alt',
    'end': 'end',
    'zygosity': 'zygosity',
    'parent_of_origin': 'parent_of_origin',
    'disomy': 'disomy',
}

# The fields of the record, of an entry, of a diagnosis and of a variant that the submission's format has no key
# for, by the field's name. A field here that holds a message is left out whole, so the messages below it have no
# table. `deciding` clears these fields, so no rule about one decides whether a record is a submission. The tests
# hold every field of the four messages to be in a key table or here.
RECORD_FIELDS_LEFT_OUT: frozenset[str] = frozenset({'outcome', 'summary', 'set_aside'})
ENTRY_FIELDS_LEFT_OUT: frozenset[str] = frozenset(
    {
        'id',
        'phenotype_fit',
        'unexplained_term_ids',
        'unexplained_features',
        'rationale',
        'against',
        'citations',
        'verdict',
        'note',
    }
)
DIAGNOSIS_FIELDS_LEFT_OUT: frozenset[str] = frozenset(
    {'id', 'hgnc_id', 'variant_evidence', 'segregation', 'explained_term_ids', 'explained_features', 'gene_facts'}
)
VARIANT_FIELDS_LEFT_OUT: frozenset[str] = frozenset({'id', 'reads_checked', 'transcript', 'origin', 'facts'})

# The rules of the contract, by id, that have a field left out be stated. What `deciding` returns breaks each for
# want of the field and for no fault of the ranking, so a ranking is held to every rule of the contract but these.
RULES_OF_FIELDS_LEFT_OUT: frozenset[str] = frozenset({'variant.origin_unless_upd'})

# The submission's word for each member of the record's vocabularies. A member numbered 0 states nothing and has none.
ZYGOSITY_WORDS: Mapping[_Variant.Zygosity, str] = {
    _Variant.ZYGOSITY_HETEROZYGOUS: 'heterozygous',
    _Variant.ZYGOSITY_HOMOZYGOUS: 'homozygous',
    _Variant.ZYGOSITY_HEMIZYGOUS: 'hemizygous',
    _Variant.ZYGOSITY_UNKNOWN: 'unknown',
    _Variant.ZYGOSITY_HOMOPLASMIC: 'homoplasmic',
    _Variant.ZYGOSITY_HETEROPLASMIC: 'heteroplasmic',
}
PARENT_OF_ORIGIN_WORDS: Mapping[_Variant.ParentOfOrigin, str] = {
    _Variant.PARENT_OF_ORIGIN_PATERNAL: 'paternal',
    _Variant.PARENT_OF_ORIGIN_MATERNAL: 'maternal',
}
DISOMY_WORDS: Mapping[_Variant.Disomy, str] = {
    _Variant.DISOMY_ISODISOMY: 'isodisomy',
    _Variant.DISOMY_HETERODISOMY: 'heterodisomy',
    _Variant.DISOMY_MIXED: 'mixed',
}
PHASE_WORDS: Mapping[_Diagnosis.Phase, str] = {
    _Diagnosis.PHASE_TRANS: 'trans',
    _Diagnosis.PHASE_CIS: 'cis',
    _Diagnosis.PHASE_UNKNOWN: 'unknown',
}
INHERITANCE_WORDS: Mapping[_Diagnosis.Inheritance, str] = {
    _Diagnosis.INHERITANCE_AUTOSOMAL_DOMINANT: 'AD',
    _Diagnosis.INHERITANCE_AUTOSOMAL_RECESSIVE: 'AR',
    _Diagnosis.INHERITANCE_X_LINKED_DOMINANT: 'XLD',
    _Diagnosis.INHERITANCE_X_LINKED_RECESSIVE: 'XLR',
    _Diagnosis.INHERITANCE_MITOCHONDRIAL: 'MT',
    _Diagnosis.INHERITANCE_IMPRINTED: 'IMPRINTED',
}


class InstanceIdError(Exception):
    """An instance id that cannot name the instance a submission answers; the message says why."""


class InvalidRecordError(Exception):
    """What the run left is no record to submit: what decides it breaks the rules of the contract, or the file does."""


class UnmappedError(Exception):
    """The record holds what this module has no submission form for; a fault of the tooling, not of the run.

    Either a field or an enum number that these stubs do not name, as a newer schema's writer sets and as a record
    keeps of a field retired since it was written, or a member of a vocabulary that has no word in the tables above.
    """


@dataclasses.dataclass(frozen=True)
class Submitted:
    """What a run that left a record submits; its list of entries is empty where the run found no candidate.

    `note` says what is at fault in the record beside the part that `deciding` returns: a rule that the record
    breaks there, or something that this build's schema does not name. It is None for a record with no such
    fault, and the document is the same with a note as without one.
    """

    document: Json
    note: str | None


@dataclasses.dataclass(frozen=True)
class NotSubmitted:
    """A run that left no record submits nothing, and `reason` says which way it left none."""

    reason: str


def deciding(record: candidate_diagnoses_pb2.CandidateDiagnoses) -> candidate_diagnoses_pb2.CandidateDiagnoses:
    """What of `record` decides whether it is a submission: its ranking alone, as a record of its own.

    This function is the whole of that rule. `document` holds what it returns to the contract's rules and to the
    schema these stubs have, and holds the rest of the record to nothing. A function that returned `record`
    itself would hold the whole record to its contract.

    Every field of the four `..._FIELDS_LEFT_OUT` tables is cleared, so no rule about what one holds is asked. Two
    of them are then stated again, because rules of the ranking read them. Each entry, diagnosis and variant gets
    its place in its list as its key, since the contract has each state a key. A
    list with no entry keeps the outcome that the record states, since the contract admits an empty list under
    one outcome only. A variant's origin is not stated again, because nothing but the run can state one, so what
    is returned is held to the contract's rules apart from `RULES_OF_FIELDS_LEFT_OUT`.
    """
    alone = _Record()
    alone.CopyFrom(record)
    _clear(alone, RECORD_FIELDS_LEFT_OUT)
    if not alone.ranked:
        alone.outcome = record.outcome
    for rank, entry in enumerate(alone.ranked):
        _clear(entry, ENTRY_FIELDS_LEFT_OUT)
        entry.id = str(rank)
        for place, diagnosis in enumerate(entry.diagnoses):
            _clear(diagnosis, DIAGNOSIS_FIELDS_LEFT_OUT)
            diagnosis.id = str(place)
            for position, variant in enumerate(diagnosis.variants):
                _clear(variant, VARIANT_FIELDS_LEFT_OUT)
                variant.id = str(position)
    return alone


def document(record: candidate_diagnoses_pb2.CandidateDiagnoses, instance: str) -> Json:
    """The submission that states `record` as the answer to the evaluation's case instance `instance`.

    The entries, the diagnoses of an entry and the variants of a diagnosis keep the record's order, and every
    value that the submission has a key for is stated as the record holds it. Every other field of the record
    (`RECORD_FIELDS_LEFT_OUT`, `ENTRY_FIELDS_LEFT_OUT`, `DIAGNOSIS_FIELDS_LEFT_OUT`, `VARIANT_FIELDS_LEFT_OUT`) is
    left out, because the submission's format has no place for it, so the ranking alone reaches the evaluation. A
    field the record leaves unset has no key: the end of a variant in bases, the phase of a diagnosis of one
    variant, with or without a uniparental disomy beside it, the ontology id of a disease that has none, the
    zygosity of a uniparental disomy, its kind of disomy where the record states none, and the parent of origin
    and kind of disomy of every other variant. A diagnosis states as many variants as the record holds for it, and
    the phase that the record holds for them, whatever their chromosomes.

    Only what `deciding` returns of the record is held to anything. `beside` says what else is at fault.

    Args:
        record: The candidate diagnoses a run wrote.
        instance: The evaluation's id for the case instance the run worked on, which the record does not hold. It
            is stated as given.

    Returns:
        The submission as a value `json` serialises.

    Raises:
        InstanceIdError: If `instance` is empty, begins or ends with a space, or is not printable text.
        UnmappedError: If what decides holds a field or an enum number its schema does not name, or a vocabulary
            member that has no word.
        InvalidRecordError: If what decides breaks a rule of the contract, such as a variant with no zygosity or
            an empty list that does not state that there is no strong candidate, or holds a field its schema
            names in a wire type other than the field's.
    """
    require_instance(instance)
    decides = deciding(record)
    if miswritten := protos.miswritten(decides):
        raise InvalidRecordError(
            f'{record.DESCRIPTOR.full_name} holds a field its schema names in a wire type other than its own '
            f'({"; ".join(miswritten)}), which no writer of the schema leaves'
        )
    _require_mapped(decides)
    if (broken := widget_record.rules_fault(decides, apart_from=RULES_OF_FIELDS_LEFT_OUT)) is not None:
        raise InvalidRecordError(f'the record is no submission: {broken}')
    return {INSTANCE_KEY: instance, RECORD_KEYS['ranked']: [_entry(entry) for entry in record.ranked]}


def beside(record: candidate_diagnoses_pb2.CandidateDiagnoses) -> str | None:
    """What is at fault in a record that `document` converts, beside the part that decided it; None for no fault.

    A rule of the contract that the record breaks, and a field or an enum number that the schema, as these stubs
    have it, does not name, are each said, in that order.
    """
    found: list[str] = []
    if (broken := widget_record.rules_fault(record)) is not None:
        found.append(broken)
    if undeclared := protos.undeclared(record):
        found.append(f'it holds what the schema, as this build has it, does not name ({"; ".join(undeclared)})')
    return '; '.join(found) if found else None


def submits(record: candidate_diagnoses_pb2.CandidateDiagnoses, fault: str | None) -> bool:
    """Whether `of_file` and `of_run` convert a record that `widget_record.decode` read with `fault` against its file.

    They do where the file is not at fault (`file_fault`), and what decides of the record (`deciding`) holds
    nothing that its schema, as these stubs have it, does not name and keeps the contract's rules apart from
    `RULES_OF_FIELDS_LEFT_OUT`. Where this is False they raise, `UnmappedError` or `InvalidRecordError`.
    """
    decides = deciding(record)
    return (
        file_fault(record, fault) is None
        and not protos.undeclared(decides)
        and widget_record.rules_fault(decides, apart_from=RULES_OF_FIELDS_LEFT_OUT) is None
    )


def file_fault(record: candidate_diagnoses_pb2.CandidateDiagnoses, fault: str | None) -> str | None:
    """What `widget_record.decode` says against a record's file and not against the record's own rules, or None.

    `fault` is the second value of `widget_record.decode`. A fault that is the record's own rules, in the words
    `widget_record.rules_fault` has for them, is none of the file: `document` asks the rules of what decides
    alone. Any other fault is of the file, such as another encoding than assets are written in.
    """
    return None if fault is None or fault == widget_record.rules_fault(record) else fault


def of_file(data: bytes, where: str, instance: str) -> Submitted:
    """What the record in a file's bytes `data` submits for `instance`.

    Args:
        data: The bytes of a record file, a widget asset as a run commits it.
        where: What names the file in an error, such as its path.
        instance: As `document` takes it.

    Raises:
        InstanceIdError: If `instance` is not an id `document` takes.
        widget_record.RecordError: If the bytes are no asset of the record's type.
        UnmappedError: If what decides of the record holds what `document` has no form for.
        InvalidRecordError: If what decides of the record breaks a rule, or the file is in another encoding than
            assets are written in.
    """
    require_instance(instance)
    record, fault = candidates_record.decode(data, where)
    return _of_read(record, fault, where, instance)


def of_run(repository: pathlib.Path, instance: str) -> Submitted | NotSubmitted:
    """What the run collected in the clone `repository` submits for `instance`: its final record, or nothing.

    Raises:
        InstanceIdError: If `instance` is not an id `document` takes.
        widget_record.RepositoryError: If `repository` cannot be read as the run's clone.
        widget_record.RecordError: If what the record's path names is not a file holding an asset of its type.
        UnmappedError: If what decides of the record the run left holds what `document` has no form for.
        InvalidRecordError: If what decides of the record the run left breaks a rule, or its file is in another
            encoding than assets are written in.
    """
    require_instance(instance)
    final = candidates_record.final(repository)
    if isinstance(final, widget_record.Held):
        return _of_read(final.record, final.fault, f'{candidates_record.PATH} at {final.commit}', instance)
    if final.commit is None:
        return NotSubmitted(reason='the run pushed no commit to main')
    return NotSubmitted(reason=f'the final revision of main, {final.commit}, holds no {candidates_record.PATH}')


def serialised(document: Json) -> str:
    """The text of a submission document as this tooling writes one: JSON in ASCII, its keys in the order stated."""
    return json.dumps(document, indent=1) + '\n'


def require_instance(instance: str) -> None:
    """Refuse an instance id that would not name one instance once written into a submission.

    Raises:
        InstanceIdError: If `instance` is empty, begins or ends with a space, or is not printable text.
    """
    if not instance:
        raise InstanceIdError('the instance id is empty, so the submission would answer no instance')
    # Not printable: a control or format character, a lone surrogate, a separator other than the space, or a code
    # point that is private or unassigned.
    if not instance.isprintable():
        raise InstanceIdError(f'the instance id {instance!r} holds a character that is not printable text')
    if instance.startswith(' ') or instance.endswith(' '):
        raise InstanceIdError(f'the instance id {instance!r} begins or ends with a space')


def _of_read(
    record: candidate_diagnoses_pb2.CandidateDiagnoses, fault: str | None, where: str, instance: str
) -> Submitted:
    """What a record submits as `widget_record.decode` read it from `where`, with what it says against the file.

    Raises:
        UnmappedError: If what decides of the record holds what `document` has no form for.
        InvalidRecordError: If what decides of the record breaks a rule, or the file is at fault (`file_fault`).
    """
    # Before the fault is read: a number a newer schema declares breaks this build's rules, and is not the run's.
    _require_mapped(deciding(record))
    if (of_file := file_fault(record, fault)) is not None:
        raise InvalidRecordError(f'{where} is not a record that the working document draws: {of_file}')
    try:
        stated = document(record, instance)
    except InvalidRecordError as e:
        raise InvalidRecordError(f'{where}: {e}') from e
    return Submitted(document=stated, note=beside(record))


def _clear(held: message.Message, left_out: frozenset[str]) -> None:
    for name in left_out:
        held.ClearField(name)


def _require_mapped(record: candidate_diagnoses_pb2.CandidateDiagnoses) -> None:
    """Refuse a record holding a field or an enum number that its schema, as these stubs have it, does not name.

    Raises:
        UnmappedError: If it holds one.
    """
    if undeclared := protos.undeclared(record):
        raise UnmappedError(
            f'{record.DESCRIPTOR.full_name} holds what its schema does not name ({"; ".join(undeclared)}): a newer '
            'writer set it, so regenerate the stubs and give it a form in the submission before converting, or it '
            'was retired after it was written'
        )


def _entry(entry: candidate_diagnoses_pb2.CandidateDiagnoses.Entry) -> Json:
    return {ENTRY_KEYS['diagnoses']: [_diagnosis(diagnosis) for diagnosis in entry.diagnoses]}


def _diagnosis(diagnosis: candidate_diagnoses_pb2.CandidateDiagnoses.CandidateDiagnosis) -> Json:
    stated: Json = {DIAGNOSIS_KEYS['variants']: [_variant(variant) for variant in diagnosis.variants]}
    if diagnosis.phase != _Diagnosis.PHASE_UNSPECIFIED:
        stated[DIAGNOSIS_KEYS['phase']] = _word(PHASE_WORDS, diagnosis.phase, _Diagnosis.Phase.DESCRIPTOR)
    stated[DIAGNOSIS_KEYS['disease']] = diagnosis.disease
    if diagnosis.ontology_id != '':
        stated[DIAGNOSIS_KEYS['ontology_id']] = diagnosis.ontology_id
    stated[DIAGNOSIS_KEYS['inheritance']] = _word(
        INHERITANCE_WORDS, diagnosis.inheritance, _Diagnosis.Inheritance.DESCRIPTOR
    )
    return stated


def _variant(variant: candidate_diagnoses_pb2.CandidateDiagnoses.Variant) -> Json:
    stated: Json = {
        VARIANT_KEYS['chrom']: variant.chrom,
        VARIANT_KEYS['pos']: variant.pos,
        VARIANT_KEYS['ref']: variant.ref,
        VARIANT_KEYS['alt']: variant.alt,
    }
    if variant.end != 0:
        stated[VARIANT_KEYS['end']] = variant.end
    if variant.zygosity != _Variant.ZYGOSITY_UNSPECIFIED:
        stated[VARIANT_KEYS['zygosity']] = _word(ZYGOSITY_WORDS, variant.zygosity, _Variant.Zygosity.DESCRIPTOR)
    if variant.parent_of_origin != _Variant.PARENT_OF_ORIGIN_UNSPECIFIED:
        stated[VARIANT_KEYS['parent_of_origin']] = _word(
            PARENT_OF_ORIGIN_WORDS, variant.parent_of_origin, _Variant.ParentOfOrigin.DESCRIPTOR
        )
    if variant.disomy != _Variant.DISOMY_UNSPECIFIED:
        stated[VARIANT_KEYS['disomy']] = _word(DISOMY_WORDS, variant.disomy, _Variant.Disomy.DESCRIPTOR)
    return stated


def _word[MemberT: int](words: Mapping[MemberT, str], member: MemberT, enum: descriptor.EnumDescriptor) -> str:
    """The submission's word for `member` of `enum`, which the stubs name and the record's rules admit.

    Raises:
        UnmappedError: If the table holds no word for it, so the table is behind the contract.
    """
    if member not in words:
        raise UnmappedError(
            f'{enum.full_name} member {enum.values_by_number[member].name} has no word in the submission; give it '
            'one in the table of its vocabulary'
        )
    return words[member]
