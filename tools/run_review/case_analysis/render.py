"""YAML for what a model cannot read of a case analysis run: its record, as `rendering` writes a message.

The record is written whole, the call on the list and its summary first, but for the facts that a variant holds
about itself and a diagnosis about its gene. A reader of a run reads what the run judged, so the facts are one line
here, where the record holds them: the blocks that they hold, and each block that is absent or lacks something
with the reason the record gives. The facts in the blocks stay in the record's file.

An empty list and no record read apart (docs/design/analysis-scenarios.md §"How a run ends").
"""

from __future__ import annotations

import pathlib
import typing
from collections.abc import Sequence

from google.protobuf import descriptor, message

from themis.widgets.models import candidate_diagnoses_pb2
from tools.run_review import rendering, widget_record
from tools.run_review.case_analysis import candidates_record, submission

_Record = candidate_diagnoses_pb2.CandidateDiagnoses

_HEADING = "The run's candidate diagnoses."
_LIST_FIELDS = ('outcome: the call on the list as a whole.',)
_ENTRY_FIELDS = (
    "ranked: the entries, best first; an entry's rank is its place in the list.",
    'diagnoses: the candidate diagnoses that one entry claims together; two entries are alternatives.',
    'variants: the one or more variants of a diagnosis, each as a call file on GRCh38 states it, with its zygosity '
    'in the affected member that the diagnosis explains and its origin, which says where the copies that the member '
    'carries came from. A variant in bases has no end. A uniparental disomy, which is in no call file, has the '
    'alternate allele <UPD>, and in place of a zygosity and an origin a parent_of_origin and, where the run stated '
    'one, a disomy.',
    'transcript: the transcript that the run named for a variant, and its reason. A variant that does not list it is '
    "read on the MANE Select transcript that the family's tables state for its diagnosis's gene, and for a gene "
    'without one its facts hold no consequence.',
    'phase: one for the two or more variants of a diagnosis, a <UPD> not counted. PHASE_TRANS: between them the '
    "variants lie on both of the member's copies of the chromosome. PHASE_CIS: all lie on one and the same copy and "
    'on no other. PHASE_UNKNOWN: the data do not show which, or the variants do not all lie on one pair of '
    'chromosomes, or they are on chrM. A diagnosis of one variant has none, with or without a <UPD> beside it.',
    'ontology_id: left out for a disease with no id in MONDO, OMIM or Orphanet.',
    'phenotype_fit: how well the diagnoses of an entry, taken together, explain what the registry records of the '
    'family. An entry that does not list it states nothing about the fit, which is no claim that the fit is good.',
    'variant_evidence: how strong the evidence is that the variants of a diagnosis cause the disease. A diagnosis '
    'that does not list it states nothing about the evidence, which is no claim that the evidence is strong.',
    'segregation: how well the variants of a diagnosis go with the disease in the family, by how the sequenced '
    "members carry them. A diagnosis leaves it out where the family's data say nothing about segregation.",
    'explained_term_ids, unexplained_term_ids: phenotype terms by the ids the registry gives them: those a diagnosis '
    'explains, and those recorded as present in an affected member that an entry leaves unexplained.',
    'explained_features, unexplained_features: the same two lists for the features that the registry records in '
    "free text alone, each in the run's words.",
    'verdict, note, reads_checked: set by a user of the working document and not by the run.',
)
_FACTS_FIELDS = (
    'facts, gene_facts: the facts about a variant and about the gene of a diagnosis, each block filled from its '
    'source, as one line. The line of a gene begins with its symbol where the facts state one. Then come the '
    'blocks that the record holds, with `(no record)` or `(no entry)` after a block whose source answered that it '
    'holds nothing of the variant, and `(no entry in the list)` after a list that is empty beside its own source: '
    'the source lists no sequenced member, holds no curation of the gene, or holds no gene entry for the gene. '
    'After '
    '`gaps:` comes each block that the record does not hold or that lacks something, with the reason the record '
    'gives. The facts themselves are in the record.',
)
NO_CANDIDATE = (
    'The record holds no entry: an empty list, which says that the run searched and found no candidate, a weak one '
    'included.'
)
# The fields of a message of facts that are no block of facts: where a block came from, and what the blocks lack.
_NO_BLOCK = frozenset({_Record.Source.DESCRIPTOR.full_name, _Record.Gap.DESCRIPTOR.full_name})
_SOURCE_SUFFIX = '_source'
_BLOCK_PREFIX = 'BLOCK_'


def record(repository: pathlib.Path) -> str:
    """The run's final candidate diagnoses as YAML, or a `record: null` with the reason the run left none.

    A record that holds no entry is said to have found no candidate where its run submits the empty list
    (`submission.submits`), whatever is at fault in it beside what decides that.

    Raises:
        widget_record.RecordError: If the record does not decode.
        widget_record.RepositoryError: If `repository` cannot be read as the run's clone.
        rendering.RenderError: If the record holds a field or an enum number its schema does not name.
    """
    final = candidates_record.final(repository)
    notes: list[str] = []
    if isinstance(final, widget_record.Held):
        if len(final.record.ranked) == 0 and submission.submits(final.record, final.fault):
            notes.append(NO_CANDIDATE)
        notes += _LIST_FIELDS
        if len(final.record.ranked) > 0:
            notes += _ENTRY_FIELDS
        if _holds_facts(final.record):
            notes += _FACTS_FIELDS
    return rendering.final_record(final, heading=_HEADING, path=candidates_record.PATH, notes=notes, fields=_fields)


def _holds_facts(held: candidate_diagnoses_pb2.CandidateDiagnoses) -> bool:
    """Whether a variant of `held` holds facts, or a diagnosis facts about its gene."""
    return any(
        diagnosis.HasField('gene_facts') or any(variant.HasField('facts') for variant in diagnosis.variants)
        for entry in held.ranked
        for diagnosis in entry.diagnoses
    )


def _fields(held: candidate_diagnoses_pb2.CandidateDiagnoses) -> dict[str, object]:
    """The record as `rendering.message_fields` lays it out, its call and summary first and its facts in lines.

    Raises:
        rendering.RenderError: If the record holds a field or an enum number its schema does not name.
    """
    fields = rendering.message_fields(held)
    # The JSON mapping leaves an empty repeated field and an unset message out, and so does this.
    if held.ranked:
        fields['ranked'] = [_entry(entry) for entry in held.ranked]
    return {key: fields[key] for key in ('outcome', 'summary') if key in fields} | fields


def _entry(entry: candidate_diagnoses_pb2.CandidateDiagnoses.Entry) -> dict[str, object]:
    fields = rendering.message_fields(entry)
    if entry.diagnoses:
        fields['diagnoses'] = [_diagnosis(diagnosis) for diagnosis in entry.diagnoses]
    return fields


def _diagnosis(diagnosis: candidate_diagnoses_pb2.CandidateDiagnoses.CandidateDiagnosis) -> dict[str, object]:
    fields = rendering.message_fields(diagnosis)
    if diagnosis.variants:
        fields['variants'] = [_variant(variant) for variant in diagnosis.variants]
    if diagnosis.HasField('gene_facts'):
        about = diagnosis.gene_facts
        blocks = _blocks(about, about.gaps)
        fields['gene_facts'] = f'{about.gene_symbol}: {blocks}' if about.gene_symbol else blocks
    return fields


def _variant(variant: candidate_diagnoses_pb2.CandidateDiagnoses.Variant) -> dict[str, object]:
    fields = rendering.message_fields(variant)
    if variant.HasField('facts'):
        fields['facts'] = _blocks(variant.facts, variant.facts.gaps)
    return fields


def _blocks(facts: message.Message, gaps: Sequence[candidate_diagnoses_pb2.CandidateDiagnoses.Gap]) -> str:
    """One line for a message of facts: the blocks it holds, and each block it gives a gap for with the reason.

    A block is a field of the message that holds a message or a list of them and is neither a source nor a gap, so
    the line names whatever blocks the schema declares. A block that says its source answered with nothing has
    that after its name (`_answered_nothing`). A list that is empty beside its own source, which is the field
    named after it with `_SOURCE_SUFFIX`, has the contract's words for that state after its name. A gap may be about
    a block that the message holds, which then lacks what the reason says.
    """
    held = {field.name: value for field, value in facts.ListFields()}
    blocks: list[str] = []
    for field in typing.cast('descriptor.Descriptor', facts.DESCRIPTOR).fields:
        if field.message_type is None or field.message_type.full_name in _NO_BLOCK:
            continue
        if field.name in held:
            answered = _answered_nothing(held[field.name])
            blocks.append(field.name if answered is None else f'{field.name} ({answered})')
        elif f'{field.name}{_SOURCE_SUFFIX}' in held:
            blocks.append(f'{field.name} (no entry in the list)')
    line = ', '.join(blocks) if blocks else 'no block'
    if not gaps:
        return line
    reasons = '; '.join(f'{_block(gap)} ({gap.reason})' for gap in gaps)
    return f'{line}; gaps: {reasons}'


def _answered_nothing(block: object) -> str | None:
    """What a block says of a source that answered that it holds nothing of the variant; None for any other block."""
    # A population block of its source alone: the contract's form for a source that holds no entry.
    if isinstance(block, _Record.Population) and [field.name for field, _ in block.ListFields()] == ['source']:
        return 'no entry'
    if isinstance(block, _Record.ClinVar) and block.no_record:
        return 'no record'
    return None


def _block(gap: candidate_diagnoses_pb2.CandidateDiagnoses.Gap) -> str:
    """The block a gap is about, by the name of the field that would hold it."""
    return _Record.Gap.Block.Name(gap.block).removeprefix(_BLOCK_PREFIX).lower()
