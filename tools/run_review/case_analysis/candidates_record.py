"""Where a case analysis run's record lives, and how it is read (docs/design/analysis-scenarios.md §"The record")."""

from __future__ import annotations

import pathlib

from themis.widgets.models import candidate_diagnoses_pb2
from tools.run_review import widget_record

PATH = 'assets/candidates.binpb'


def decode(data: bytes, where: str) -> tuple[candidate_diagnoses_pb2.CandidateDiagnoses, str | None]:
    """The record that the widget asset `data` carries, and why the file is not drawn, as `widget_record.decode`.

    Raises:
        widget_record.RecordError: If the bytes are no asset of the record's type.
    """
    return widget_record.decode(data, candidate_diagnoses_pb2.CandidateDiagnoses, where)


def final(
    repository: pathlib.Path,
) -> widget_record.Held[candidate_diagnoses_pb2.CandidateDiagnoses] | widget_record.NotHeld:
    """The record in the final revision of the run's clone `repository`, or that the run left none.

    Raises:
        widget_record.RecordError: If what the record's path names is not a file holding an asset of its type.
        widget_record.RepositoryError: If `repository` cannot be read as the run's clone.
    """
    return widget_record.final(repository, PATH, candidate_diagnoses_pb2.CandidateDiagnoses)
