"""YAML for what a model cannot read: the run's record, the curators' stored rows, and the registration.

The record and the rows are protobuf messages, so each is written as `rendering` writes a message. What
each file is, and what an absent field means, is stated in `#` comments at its top. The registration
states its mode of inheritance under the member name the record's entity uses
(docs/design/run-review-loop.md §"Code renders, and the reader compares").
"""

from __future__ import annotations

import datetime
import pathlib
from collections.abc import Sequence

from themis.curation import rows
from themis.svcv4.models import svcv4_pb2
from themis.widgets.models import svcv4_classification_pb2
from tools.run_review import rendering, widget_record
from tools.run_review.variant_classification import reference

RECORD_PATH = 'assets/svcv4.binpb'

_RECORD_HEADING = "The run's classification record."


def record(repository: pathlib.Path) -> str:
    """The run's final classification record as YAML, or a `record: null` with the reason the run left none.

    Raises:
        widget_record.RecordError: If the record does not decode.
        rendering.RenderError: If the record holds a field or an enum number its schema does not name.
        widget_record.RepositoryError: If `repository` cannot be read as the run's clone.
    """
    final = widget_record.final(repository, RECORD_PATH, svcv4_classification_pb2.Svcv4Classification)
    return rendering.final_record(final, heading=_RECORD_HEADING, path=RECORD_PATH)


def registration(stored: reference.StoredReference, decoded: reference.DecodedReference) -> str:
    """The registration as YAML: the variant, the entity and clinical context both sides were given, and who answered.

    Raises:
        ValueError: If the registration's mode of inheritance is not one the framework names, or no curator's
            submission is complete, so there is no reference to render.
    """
    if not decoded.complete:
        raise ValueError(f'{stored.registration.variant_id}: no curator submitted a complete worksheet')
    registered = stored.registration
    return rendering.document(
        [
            'The registration: the variant as the manager registered it, against the entity that is the question, '
            'the disease under the mode of inheritance, with the clinical context the manager wrote. Every curator '
            'was shown it read-only, and the run was told the entity, then this clinical context without its '
            "surrounding whitespace, in the kickoff's clinical context.",
            'clingen_allele_id is empty where the manager registered none.',
            'curators.in_reference: the curators whose latest submission is the reference.',
            'curators.left_out: those whose latest submission left the consequence class or the class unset, which '
            'is left out of the reference, each with what it left unset.',
            'curators.outstanding: those assigned who had not submitted when the round was prepared, who are absent '
            'from the reference.',
        ],
        {
            'variant': f'{registered.transcript}:{registered.hgvs_c}',
            'gene': registered.gene,
            'clingen_allele_id': registered.clingen_allele_id,
            'disease': registered.disease_label,
            'mondo_id': registered.mondo_id,
            'mode_of_inheritance': svcv4_pb2.ModeOfInheritance.Name(registered.mode),
            'clinical_context': registered.clinical_context,
            'curators': {
                'in_reference': [item.submission.label for item in decoded.complete],
                'left_out': [{'curator': item.label, 'reason': item.reason} for item in decoded.incomplete],
                'outstanding': list(stored.outstanding),
            },
        },
    )


def submission(decoded: reference.Decoded) -> str:
    """One curator's latest submission as YAML: its dates and history, then every row, worksheet-level sections first.

    Raises:
        rendering.RenderError: If a row holds a field or an enum number its schema does not name.
        ValueError: If a submission's time carries no time zone, so it names no instant.
    """
    item = decoded.submission
    return rendering.document(
        [
            f"Curator {item.label}'s latest submission, answered against workflows version `workflows_version`.",
            'history: every submission by this curator, oldest first, with the note the curator left with it; the '
            'last is the one below.',
            'rows: every row of the latest submission by workflow id, worksheet-level sections first.',
            rendering.DEFAULTS,
        ],
        {
            'curator': item.label,
            'submitted_at': _instant(item.submitted_at),
            'workflows_version': item.workflows_version,
            'history': [{'at': _instant(h.at), 'note': h.note} for h in item.history],
            'rows': {
                workflow_id: rendering.message_fields(
                    getattr(decoded.assessments[workflow_id], rows.kind_of(workflow_id))
                )
                for workflow_id in _row_order(list(decoded.assessments))
            },
        },
    )


def _instant(at: datetime.datetime) -> str:
    """`at` in RFC 3339.

    Raises:
        ValueError: If `at` carries no time zone.
    """
    if at.tzinfo is None:
        raise ValueError(f'{at.isoformat()} carries no time zone, so it names no instant')
    return at.isoformat()


def _row_order(workflow_ids: Sequence[str]) -> list[str]:
    sections = [row for row in rows.KIND_OF if row in workflow_ids]
    return sections + sorted(wid for wid in workflow_ids if wid not in rows.KIND_OF)
