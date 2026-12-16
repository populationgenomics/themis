"""One attempt against a scripted session and app: the request, the reply it is held to, and what it is read to."""

from __future__ import annotations

import dataclasses
import datetime
import json
import pathlib
import shutil
from collections.abc import Callable
from typing import override

import pytest
from google.protobuf import json_format

from themis.widgets import asset
from themis.widgets.models import candidate_diagnoses_pb2
from themis.workbench.models import workbench_pb2
from themis.workbench.rpc import workbench_pb2 as workbench_rpc_pb2
from tools.run_review import rounds, widget_record
from tools.run_review.case_analysis import attempt, candidates_record, clinvar_mask_file, submission
from tools.run_review.run import runner
from tools.run_review.tests import candidate_records, clones, mask_files, scripted

Record = candidate_diagnoses_pb2.CandidateDiagnoses
Diagnosis = Record.CandidateDiagnosis
Variant = Record.Variant

FAMILY = 'f-7'
INSTANCE = 'instance-a'
ATTEMPT = attempt.Attempt(project_id='p', family_id=FAMILY, instance=INSTANCE)
ENDS = (scripted.KICKOFF, scripted.WORKING, (10, scripted.ANSWERED))


def _candidates() -> Record:
    """Two entries of one diagnosis each, with all that a record states beside its ranking."""
    variant = Variant(
        chrom='chr7',
        pos=2000300,
        ref='C',
        alt='T',
        zygosity=Variant.ZYGOSITY_HETEROZYGOUS,
        origin=Variant.ORIGIN_DE_NOVO,
    )
    first = Diagnosis(
        variants=[variant], disease='Example syndrome, type 1', inheritance=Diagnosis.INHERITANCE_AUTOSOMAL_DOMINANT
    )
    on_x = Variant(
        chrom='chrX',
        pos=3000400,
        ref='A',
        alt='ATG',
        zygosity=Variant.ZYGOSITY_HEMIZYGOUS,
        origin=Variant.ORIGIN_MATERNAL,
    )
    second = Diagnosis(
        variants=[on_x], disease='Example myopathy', inheritance=Diagnosis.INHERITANCE_X_LINKED_RECESSIVE
    )
    return candidate_records.judged(Record(ranked=[Record.Entry(diagnoses=[first]), Record.Entry(diagnoses=[second])]))


def _unphased() -> bytes:
    pair = _candidates()
    pair.ranked[0].diagnoses[0].variants.add(
        chrom='chr7',
        pos=2000900,
        ref='C',
        alt='T',
        zygosity=Variant.ZYGOSITY_HETEROZYGOUS,
        origin=Variant.ORIGIN_DE_NOVO,
        id='variant-2',
    )
    return clones.asset(pair)


def _newer_field() -> bytes:
    newer = _candidates()
    newer.ranked[0].MergeFromString(clones.UNKNOWN_FIELD)
    return asset.encode(newer)


def _applied(
    *family_ids: str,
    mask_size: tuple[int, int] | None = (0, 0),
    model_id: str | None = None,
    effort: workbench_pb2.Effort = workbench_pb2.EFFORT_UNSPECIFIED,
) -> workbench_pb2.CreateAnalysisResponse:
    """A create reply's statement: the data scope that lists `family_ids`, and a mask of `mask_size`, or no size.

    It states the model `model_id` at the level `effort`, and neither unless a test gives them.
    """
    applied = workbench_pb2.CreateAnalysisResponse(
        data_scope=workbench_pb2.DataScope(family_ids=family_ids), model_id=model_id, effort=effort
    )
    if mask_size is not None:
        applied.clinvar_mask_size.CopyFrom(mask_files.size_reply(mask_size))
    return applied


def _harness(*script: tuple[int, scripted.Stored], record: bytes | None) -> scripted.Harness:
    """A session that follows `script`, an app that applies the family's scope, and a clone holding `record`."""
    h = scripted.harness(*script)
    h.app.applied = _applied(FAMILY)
    h.repository = clones.left_by_a_run(candidates_record.PATH, record)
    return h


def _execute(h: scripted.Harness, attempt_dir: pathlib.Path) -> attempt.Result | None:
    return attempt.execute(ATTEMPT, attempt_dir, timing=scripted.TIMING, deps=h.deps())


def _result(attempt_dir: pathlib.Path) -> rounds.Json:
    written = rounds.read_json(attempt_dir / attempt.RESULT)
    assert written is not None
    return written


def test_the_request_names_the_family_and_states_neither_a_scope_nor_a_mask_nor_the_instance() -> None:
    request = ATTEMPT.run_request().create_request()
    assert request.project_id == 'p'
    assert request.inputs.case_analysis.family_id == FAMILY
    assert not request.HasField('data_scope')
    assert not request.HasField('clinvar_mask')
    assert INSTANCE.encode() not in request.SerializeToString()


def test_the_request_of_an_attempt_that_states_no_kickoff_body_is_the_one_that_names_the_family_alone() -> None:
    family_alone = workbench_pb2.CreateAnalysisRequest(
        project_id='p',
        inputs=workbench_pb2.AnalysisInputs(case_analysis=workbench_pb2.CaseAnalysisInputs(family_id='f-7')),
    )
    request = attempt.Attempt(project_id='p', family_id='f-7', instance=INSTANCE).run_request().create_request()
    assert request.SerializeToString() == family_alone.SerializeToString()


def test_the_request_of_an_attempt_that_states_a_kickoff_body_holds_the_text_as_it_is() -> None:
    made = dataclasses.replace(ATTEMPT, kickoff_body=' One.\r\n\r\nTwo. \n')
    request = made.run_request().create_request()
    assert request.inputs.case_analysis.kickoff_body == ' One.\r\n\r\nTwo. \n'
    assert request.inputs.case_analysis.family_id == FAMILY
    assert not request.HasField('data_scope')
    assert not request.HasField('clinvar_mask')


@pytest.mark.parametrize('family_id', ['', 'a family', 'f/7', 'f' * 65])
def test_a_family_id_the_create_would_refuse_is_refused_before_anything_is_created(
    tmp_path: pathlib.Path, family_id: str
) -> None:
    h = _harness(*ENDS, record=None)
    made = attempt.Attempt(project_id='p', family_id=family_id, instance=INSTANCE)
    with pytest.raises(attempt.AttemptError, match='CreateAnalysis would refuse the attempt'):
        attempt.execute(made, tmp_path, timing=scripted.TIMING, deps=h.deps())
    assert h.app.created == 0


def test_an_instance_id_no_submission_can_state_is_refused_before_anything_is_created(tmp_path: pathlib.Path) -> None:
    h = _harness(*ENDS, record=None)
    made = attempt.Attempt(project_id='p', family_id=FAMILY, instance=' instance-a')
    with pytest.raises(submission.InstanceIdError):
        attempt.execute(made, tmp_path, timing=scripted.TIMING, deps=h.deps())
    assert h.app.created == 0


def test_a_run_that_left_a_record_submits_it_and_the_result_says_how_the_session_ended(
    tmp_path: pathlib.Path,
) -> None:
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    result = _execute(h, tmp_path)
    assert result is not None
    assert (result.submitted, result.why_not, result.reason, result.entries) == (True, None, None, 2)
    assert (tmp_path / attempt.SUBMISSION).read_text('utf-8') == submission.serialised(
        submission.document(_candidates(), INSTANCE)
    )
    assert 'Example myopathy' in (tmp_path / attempt.RENDERED_DIR / attempt.RENDERED_RECORD).read_text('utf-8')
    written = _result(tmp_path)
    stated = rounds.Fields(written, 'result')
    assert (stated.text('instance'), stated.text('family_id'), stated.text('analysis_id')) == (INSTANCE, FAMILY, 'an_1')
    assert (stated.flag('submitted'), stated.integer('entries')) == (True, 2)
    assert (tmp_path / stated.text('submission')).is_file()
    assert (tmp_path / stated.text('rendering')).is_file()
    assert stated.mapping('applied') == {
        'reply_seen': True,
        'data_scope': {'families': [FAMILY]},
        'clinvar_mask_size': {'small_variant_entries': 0, 'structural_variant_entries': 0},
        'model_id': None,
        'effort': None,
    }
    session = rounds.Fields(written['session'], 'session')
    assert (session.text('ending'), session.flag('interrupted_at_deadline'), session.integer('errors')) == (
        'ended',
        False,
        0,
    )
    assert (session.optional_text('reason'), session.optional_text('detail')) == (None, None)
    assert session.optional_text('workspace_not_saved') is None
    assert session.integer('deadline_seconds') == scripted.TIMING.deadline.total_seconds()
    started = datetime.datetime.fromisoformat(session.text('started'))
    assert datetime.datetime.fromisoformat(session.text('finished')) - started >= datetime.timedelta(minutes=10)
    assert (tmp_path / session.text('trace')).is_file()


_RANKING = {
    'ranked': [
        {
            'diagnoses': [
                {
                    'variants': [
                        {
                            'chrom': 'chr7',
                            'pos': 2000300,
                            'ref': 'CAG',
                            'alt': 'C',
                            'zygosity': 'ZYGOSITY_HETEROZYGOUS',
                            'origin': 'ORIGIN_PATERNAL',
                        },
                        {
                            'chrom': 'chr7',
                            'pos': 2004500,
                            'ref': 'T',
                            'alt': '<DEL>',
                            'end': 2009800,
                            'zygosity': 'ZYGOSITY_HOMOZYGOUS',
                            'origin': 'ORIGIN_BIPARENTAL',
                        },
                    ],
                    'phase': 'PHASE_TRANS',
                    'disease': 'Störung der Atmungskette',
                    'ontology_id': 'MONDO:9999901',
                    'inheritance': 'INHERITANCE_AUTOSOMAL_RECESSIVE',
                },
                {
                    'variants': [
                        {
                            'chrom': 'chr15',
                            'pos': 1,
                            'ref': 'N',
                            'alt': '<UPD>',
                            'end': 101991189,
                            'parent_of_origin': 'PARENT_OF_ORIGIN_PATERNAL',
                            'disomy': 'DISOMY_ISODISOMY',
                        }
                    ],
                    'disease': 'Example imprinting disorder',
                    'inheritance': 'INHERITANCE_IMPRINTED',
                },
            ]
        },
        {
            'diagnoses': [
                {
                    'variants': [
                        {
                            'chrom': 'chrX',
                            'pos': 3000400,
                            'ref': 'A',
                            'alt': 'ATG',
                            'zygosity': 'ZYGOSITY_HEMIZYGOUS',
                            'origin': 'ORIGIN_MATERNAL',
                        }
                    ],
                    'disease': 'Example myopathy',
                    'inheritance': 'INHERITANCE_X_LINKED_RECESSIVE',
                }
            ]
        },
    ]
}
# The submission file of `_RANKING` for `instance-a`, as the evaluation reads one.
_SUBMISSION_FILE = """\
{
 "instance": "instance-a",
 "ranked": [
  {
   "diagnoses": [
    {
     "variants": [
      {
       "chrom": "chr7",
       "pos": 2000300,
       "ref": "CAG",
       "alt": "C",
       "zygosity": "heterozygous"
      },
      {
       "chrom": "chr7",
       "pos": 2004500,
       "ref": "T",
       "alt": "<DEL>",
       "end": 2009800,
       "zygosity": "homozygous"
      }
     ],
     "phase": "trans",
     "disease": "St\\u00f6rung der Atmungskette",
     "ontology_id": "MONDO:9999901",
     "inheritance": "AR"
    },
    {
     "variants": [
      {
       "chrom": "chr15",
       "pos": 1,
       "ref": "N",
       "alt": "<UPD>",
       "end": 101991189,
       "parent_of_origin": "paternal",
       "disomy": "isodisomy"
      }
     ],
     "disease": "Example imprinting disorder",
     "inheritance": "IMPRINTED"
    }
   ]
  },
  {
   "diagnoses": [
    {
     "variants": [
      {
       "chrom": "chrX",
       "pos": 3000400,
       "ref": "A",
       "alt": "ATG",
       "zygosity": "hemizygous"
      }
     ],
     "disease": "Example myopathy",
     "inheritance": "XLR"
    }
   ]
  }
 ]
}
"""


def test_the_submission_file_holds_the_ranking_byte_for_byte_and_nothing_else_that_the_record_states(
    tmp_path: pathlib.Path,
) -> None:
    """Its keys in their order, its indentation and separators, its escapes and the line feed that closes it.

    The record states a call, ratings, reasons, terms, citations, a user's marks and evidence beside the ranking.
    """
    record = candidate_records.judged(json_format.ParseDict(_RANKING, Record()))
    h = _harness(*ENDS, record=asset.encode(record))
    made = attempt.Attempt(project_id='p', family_id=FAMILY, instance='instance-a')
    assert attempt.execute(made, tmp_path, timing=scripted.TIMING, deps=h.deps()) is not None
    assert (tmp_path / attempt.SUBMISSION).read_bytes() == _SUBMISSION_FILE.encode('ascii')


def test_a_run_that_found_no_candidate_submits_an_empty_list(tmp_path: pathlib.Path) -> None:
    h = _harness(*ENDS, record=asset.encode(candidate_records.empty()))
    result = _execute(h, tmp_path)
    assert result is not None
    assert (result.submitted, result.entries) == (True, 0)
    assert json.loads((tmp_path / attempt.SUBMISSION).read_text('utf-8')) == {'instance': INSTANCE, 'ranked': []}


def test_a_run_that_left_an_empty_list_and_made_no_call_submits_nothing(tmp_path: pathlib.Path) -> None:
    h = _harness(*ENDS, record=clones.asset(Record()))
    result = _execute(h, tmp_path)
    assert result is not None
    assert (result.submitted, result.why_not, result.entries) == (False, 'record_at_fault', None)
    assert not (tmp_path / attempt.SUBMISSION).exists()


def test_a_run_whose_record_is_at_fault_beside_its_ranking_submits_and_the_result_notes_the_fault(
    tmp_path: pathlib.Path,
) -> None:
    """The rule of `submission.deciding`, as an attempt's files show it."""
    faulty = _candidates()
    faulty.ranked[0].citations.add(doc_id='no-document')
    h = _harness(*ENDS, record=clones.asset(faulty))
    result = _execute(h, tmp_path)
    assert result is not None
    assert (result.submitted, result.why_not, result.reason, result.entries) == (True, None, None, 2)
    assert (tmp_path / attempt.SUBMISSION).read_text('utf-8') == submission.serialised(
        submission.document(_candidates(), INSTANCE)
    )
    noted = _result(tmp_path)['note']
    assert isinstance(noted, str)
    assert 'ranked[0].citations[1].doc_id' in noted
    assert 'does not draw this file' in (tmp_path / attempt.RENDERED_DIR / attempt.RENDERED_RECORD).read_text('utf-8')


def test_the_result_of_a_run_whose_record_is_at_fault_nowhere_has_no_note(tmp_path: pathlib.Path) -> None:
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    _execute(h, tmp_path)
    assert _result(tmp_path)['note'] is None


def test_a_run_that_left_no_record_submits_nothing_and_writes_no_document(tmp_path: pathlib.Path) -> None:
    h = _harness(*ENDS, record=None)
    result = _execute(h, tmp_path)
    assert result is not None
    assert (result.submitted, result.why_not, result.entries, result.submission) == (False, 'no_record', None, None)
    assert result.reason is not None
    assert 'holds no assets/candidates.binpb' in result.reason
    assert not (tmp_path / attempt.SUBMISSION).exists()
    assert 'record: null' in (tmp_path / attempt.RENDERED_DIR / attempt.RENDERED_RECORD).read_text('utf-8')
    assert _result(tmp_path)['submitted'] is False


def test_a_record_that_breaks_its_rules_is_the_run_s_and_is_rendered_and_not_submitted(tmp_path: pathlib.Path) -> None:
    h = _harness(*ENDS, record=_unphased())
    result = _execute(h, tmp_path)
    assert result is not None
    assert (result.submitted, result.why_not) == (False, 'record_at_fault')
    assert result.reason is not None
    assert 'two or more variants state a phase' in result.reason
    assert not (tmp_path / attempt.SUBMISSION).exists()
    assert result.rendering == 'rendered/record.yaml'
    assert 'does not draw this file' in (tmp_path / attempt.RENDERED_DIR / attempt.RENDERED_RECORD).read_text('utf-8')


def test_a_file_that_is_another_widget_s_asset_is_the_run_s_and_has_no_rendering(tmp_path: pathlib.Path) -> None:
    h = _harness(*ENDS, record=clones.checklist_asset())
    result = _execute(h, tmp_path)
    assert result is not None
    assert (result.submitted, result.why_not, result.rendering) == (False, 'record_at_fault', None)
    assert not (tmp_path / attempt.RENDERED_DIR).exists()


def test_a_record_the_tooling_is_behind_fails_the_reading_and_leaves_no_result(tmp_path: pathlib.Path) -> None:
    """The run is collected, so the next pass reads it again once the tooling has caught up."""
    h = _harness(*ENDS, record=_newer_field())
    with pytest.raises(submission.UnmappedError):
        _execute(h, tmp_path)
    assert not (tmp_path / attempt.RESULT).exists()
    assert not (tmp_path / attempt.SUBMISSION).exists()
    assert h.app.created == 1


def _newer_verdict() -> bytes:
    newer = _candidates()
    newer.ranked[0].verdict = 99  # pyright: ignore[reportAttributeAccessIssue]
    return clones.asset(newer)


def _newer_field_in_the_facts() -> bytes:
    newer = _candidates()
    newer.ranked[0].diagnoses[0].variants[0].facts.MergeFromString(clones.UNKNOWN_FIELD)
    return asset.encode(newer)


@pytest.mark.parametrize(
    ('record', 'named'),
    [
        (_newer_verdict(), 'Entry.verdict enum number(s) [99]'),
        (_newer_field_in_the_facts(), 'VariantFacts field number(s) [1000]'),
    ],
    ids=["a newer schema's verdict", "a newer schema's field in the facts"],
)
def test_a_record_the_tooling_is_behind_beside_its_ranking_submits_and_the_result_says_why_it_is_not_rendered(
    tmp_path: pathlib.Path, record: bytes, named: str
) -> None:
    """The ranking alone decides which runs submit: the converter prints this submission too."""
    h = _harness(*ENDS, record=record)
    result = _execute(h, tmp_path)
    assert result is not None
    assert (result.submitted, result.entries, result.rendering) == (True, 2, None)
    assert (tmp_path / attempt.SUBMISSION).read_text('utf-8') == submission.serialised(
        submission.document(_candidates(), INSTANCE)
    )
    assert not (tmp_path / attempt.RENDERED_DIR).exists()
    not_rendered = _result(tmp_path)['rendering_error']
    assert isinstance(not_rendered, str)
    assert named in not_rendered


def test_the_result_of_a_run_whose_record_is_rendered_states_no_error_of_the_rendering(tmp_path: pathlib.Path) -> None:
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    _execute(h, tmp_path)
    assert _result(tmp_path)['rendering_error'] is None


def test_a_run_interrupted_at_its_deadline_is_read_and_the_result_says_it_was_interrupted(
    tmp_path: pathlib.Path,
) -> None:
    h = _harness(scripted.KICKOFF, scripted.WORKING, record=asset.encode(_candidates()))
    result = _execute(h, tmp_path)
    assert result is not None
    assert result.submitted
    assert (result.session['ending'], result.session['interrupted_at_deadline']) == ('interrupted', True)
    assert len(rounds.Fields(result.session, 'session').texts('interrupts')) == 1


def test_a_run_whose_interrupt_at_the_deadline_was_not_stored_is_not_said_to_be_interrupted_at_its_deadline(
    tmp_path: pathlib.Path,
) -> None:
    # The run ends a minute after the deadline by itself, and the web tier finds nothing to stop at the deadline.
    h = _harness(scripted.KICKOFF, scripted.WORKING, (61, scripted.ANSWERED), record=asset.encode(_candidates()))
    h.app.unstored_interrupts = 1
    result = _execute(h, tmp_path)
    assert result is not None
    assert len(h.app.interrupted) == 1
    assert (result.session['ending'], result.session['interrupted_at_deadline']) == ('ended', False)
    assert result.session['interrupts'] == []


def test_a_run_that_failed_is_read_and_the_result_says_why_it_failed(tmp_path: pathlib.Path) -> None:
    failed = scripted.failed('model_error', '529 overloaded')
    h = _harness(scripted.KICKOFF, scripted.WORKING, (10, failed), record=None)
    result = _execute(h, tmp_path)
    assert result is not None
    assert (result.submitted, result.session['ending']) == (False, 'failed')
    assert (result.session['reason'], result.session['detail']) == ('model_error', '529 overloaded')


def test_the_result_says_that_the_last_push_of_the_run_failed(tmp_path: pathlib.Path) -> None:
    unsaved = dataclasses.replace(
        scripted.ANSWERED,
        last_outcome=(
            workbench_rpc_pb2.StoredSessionState.WorkerOutcome.KIND_WORKSPACE_NOT_SAVED,
            'the push was refused',
        ),
    )
    h = _harness(scripted.KICKOFF, scripted.WORKING, (10, unsaved), record=asset.encode(_candidates()))
    result = _execute(h, tmp_path)
    assert result is not None
    assert result.session['workspace_not_saved'] == 'the push was refused'


def test_a_run_that_was_not_collected_has_no_result_until_a_later_pass_collects_it(tmp_path: pathlib.Path) -> None:
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.clone_fails = True
    assert _execute(h, tmp_path) is None
    assert not (tmp_path / attempt.RESULT).exists()
    h.clone_fails = False
    result = _execute(h, tmp_path)
    assert result is not None
    assert (h.app.created, result.submitted) == (1, True)


@pytest.mark.parametrize(
    ('applied', 'reason'),
    [
        (workbench_pb2.CreateAnalysisResponse(), 'states no data scope'),
        (_applied(), 'the families \\[\\]'),
        (_applied('f-8'), "the families \\['f-8'\\]"),
        (_applied(FAMILY, 'f-8'), "the families \\['f-7', 'f-8'\\]"),
        (_applied(FAMILY, mask_size=None), 'states no size of a ClinVar mask'),
        (_applied(FAMILY, mask_size=(1, 0)), '1 small-variant and 0 structural-variant entries, .* stated 0 and 0'),
        (_applied(FAMILY, mask_size=(0, 1)), '0 small-variant and 1 structural-variant entries, .* stated 0 and 0'),
    ],
    ids=[
        'no scope applied',
        'the empty scope',
        'another family',
        'a second family',
        'no mask size',
        'a small-variant entry where none was stated',
        'a structural-variant entry where none was stated',
    ],
)
def test_a_reply_that_states_another_scope_or_another_mask_size_fails_the_attempt_before_it_waits(
    tmp_path: pathlib.Path, applied: workbench_pb2.CreateAnalysisResponse, reason: str
) -> None:
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.app.applied = applied
    with pytest.raises(runner.RefusedReplyError, match=reason):
        _execute(h, tmp_path)
    assert h.clock.at == scripted.START
    assert not (tmp_path / attempt.RESULT).exists()


def _masked(tmp_path: pathlib.Path) -> tuple[attempt.Attempt, clinvar_mask_file.Stated]:
    """The attempt with the mask file of `mask_files`, written outside the attempt's directory, and its mask."""
    stated = clinvar_mask_file.read(mask_files.write(tmp_path))
    return dataclasses.replace(ATTEMPT, clinvar_mask=stated.recorded), stated


def test_an_attempt_with_a_mask_file_sends_its_entries_and_the_result_states_the_size_the_reply_confirmed(
    tmp_path: pathlib.Path,
) -> None:
    made, stated = _masked(tmp_path)
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.app.applied = _applied(FAMILY, mask_size=mask_files.SIZE)
    result = attempt.execute(made, tmp_path / 'attempt', clinvar_mask=stated, timing=scripted.TIMING, deps=h.deps())
    assert result is not None
    assert [sent.clinvar_mask for sent in h.app.requests] == [mask_files.request_mask()]
    assert result.applied['clinvar_mask_size'] == {'small_variant_entries': 2, 'structural_variant_entries': 1}


def test_nothing_an_attempt_with_a_mask_file_writes_or_logs_holds_an_entry(tmp_path: pathlib.Path) -> None:
    given, stated = _masked(tmp_path)
    attempt_dir = tmp_path / 'attempt'
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.app.applied = _applied(FAMILY, mask_size=mask_files.SIZE)
    made = attempt.prepare(attempt_dir, given, _listed_as('fam-19'), clinvar_mask=stated)
    result = attempt.execute(made, attempt_dir, clinvar_mask=stated, timing=scripted.TIMING, deps=h.deps())
    recorded = rounds.read_json(attempt_dir / attempt.ATTEMPT)
    assert recorded is not None
    assert recorded['clinvar_mask'] == dataclasses.asdict(stated.recorded)
    assert sorted(dataclasses.asdict(stated.recorded)) == [
        'sha256',
        'small_variant_entries',
        'structural_variant_entries',
    ]
    # The record, the run's directory with its stored reply and conversations, the rendering, the submission and the
    # result are all under the attempt's directory.
    assert (attempt_dir / attempt.RESULT).is_file()
    said = [*mask_files.texts_under(attempt_dir), *h.logged, repr(made), repr(result), repr(made.run_request(stated))]
    assert mask_files.positions_in(said) == []


@pytest.mark.parametrize(
    ('mask_size', 'reason'),
    [
        (None, 'states no size of a ClinVar mask'),
        ((0, 0), '0 small-variant and 0 structural-variant entries, .* stated 2 and 1'),
        ((2, 0), '2 small-variant and 0 structural-variant entries, .* stated 2 and 1'),
        ((1, 2), '1 small-variant and 2 structural-variant entries, .* stated 2 and 1'),
    ],
    ids=['no mask size', 'the empty mask', 'a list left out', 'the sizes the other way round'],
)
def test_a_reply_that_does_not_state_the_size_of_the_attempt_s_mask_fails_the_attempt_before_it_waits(
    tmp_path: pathlib.Path, mask_size: tuple[int, int] | None, reason: str
) -> None:
    made, stated = _masked(tmp_path)
    attempt_dir = tmp_path / 'attempt'
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.app.applied = _applied(FAMILY, mask_size=mask_size)
    for _ in range(2):
        with pytest.raises(runner.RefusedReplyError, match=reason) as refused:
            attempt.execute(made, attempt_dir, clinvar_mask=stated, timing=scripted.TIMING, deps=h.deps())
        assert mask_files.positions_in([str(refused.value)]) == []
    assert (h.app.created, h.clock.at) == (1, scripted.START)
    assert not (attempt_dir / attempt.RESULT).exists()
    assert mask_files.positions_in([*mask_files.texts_under(attempt_dir), *h.logged]) == []


_RULE_BREAKERS = {
    'a chromosome without its prefix': {'chrom': '7', 'start': 1110001, 'end': 1110003},
    'a start of zero': {'chrom': 'chr7', 'start': 0, 'end': 1110003},
    'a start after its end': {'chrom': 'chr7', 'start': 1110003, 'end': 1110001},
}


@pytest.mark.parametrize('entry', _RULE_BREAKERS.values(), ids=_RULE_BREAKERS.keys())
@pytest.mark.parametrize('kind', ['small', 'structural'])
def test_a_mask_that_breaks_a_rule_of_the_create_request_is_refused_before_anything_is_created_and_not_quoted(
    tmp_path: pathlib.Path, kind: str, entry: mask_files.Entry
) -> None:
    lists = {'small': [*mask_files.SMALL], 'structural': [*mask_files.STRUCTURAL]}
    lists[kind].append(entry)
    stated = clinvar_mask_file.read(mask_files.write(tmp_path, mask_files.document(**lists)))
    made = dataclasses.replace(ATTEMPT, clinvar_mask=stated.recorded)
    h = _harness(*ENDS, record=None)
    with pytest.raises(attempt.AttemptError, match='CreateAnalysis would refuse the attempt') as refused:
        attempt.execute(made, tmp_path / 'attempt', clinvar_mask=stated, timing=scripted.TIMING, deps=h.deps())
    assert mask_files.positions_in([str(refused.value)]) == []
    assert h.app.requests == []


def test_a_mask_list_past_the_create_request_s_bound_is_refused_before_anything_is_created(
    tmp_path: pathlib.Path,
) -> None:
    small = [{'chrom': 'chr7', 'start': 1110001 + position, 'end': 1110001 + position} for position in range(257)]
    stated = clinvar_mask_file.read(mask_files.write(tmp_path, mask_files.document(small, [])))
    made = dataclasses.replace(ATTEMPT, clinvar_mask=stated.recorded)
    with pytest.raises(attempt.AttemptError, match='CreateAnalysis would refuse the attempt') as refused:
        made.run_request(stated)
    assert '11100' not in str(refused.value)


def test_a_request_is_not_made_with_another_mask_than_the_attempt_records(tmp_path: pathlib.Path) -> None:
    made, stated = _masked(tmp_path)
    other = clinvar_mask_file.read(mask_files.write(tmp_path, mask_files.document([], []), name='other.json'))
    for attempted, given in ((made, None), (made, other), (ATTEMPT, stated)):
        with pytest.raises(ValueError, match='is not the one of the mask file'):
            attempted.run_request(given)


def test_a_run_found_after_its_answer_was_lost_is_read_and_the_result_says_the_reply_was_not_seen(
    tmp_path: pathlib.Path,
) -> None:
    """The Project's list states neither a scope nor a mask's size, so nothing is said of either."""
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.app.applied = _applied('f-8')
    h.app.create_fails_after_creating = True
    with pytest.raises(scripted.UnreachableError):
        _execute(h, tmp_path)
    h.app.create_fails_after_creating = False
    result = _execute(h, tmp_path)
    assert result is not None
    assert result.submitted
    assert result.applied == {
        'reply_seen': False,
        'data_scope': None,
        'clinvar_mask_size': None,
        'model_id': None,
        'effort': None,
    }


# An effort level's number that no build of the contract has, as a deployment ahead of the tooling may state one.
_LEVEL_AHEAD = 99


@pytest.mark.parametrize(
    ('model_id', 'effort', 'applied', 'reason'),
    [
        ('model-a', None, _applied(FAMILY), 'states no model'),
        (None, 'high', _applied(FAMILY), 'states no model'),
        (
            'model-a',
            None,
            _applied(FAMILY, model_id='model-b'),
            "the model 'model-b', where the attempt stated 'model-a'",
        ),
        (
            None,
            'high',
            _applied(FAMILY, model_id='model-a'),
            'no effort level, where the attempt stated the effort level high',
        ),
        (
            None,
            'high',
            _applied(FAMILY, model_id='model-a', effort=workbench_pb2.EFFORT_LOW),
            'the effort level low, where the attempt stated the effort level high',
        ),
        (
            None,
            'high',
            _applied(FAMILY, model_id='model-a', effort=_LEVEL_AHEAD),  # pyright: ignore[reportArgumentType]
            'the effort level 99, where the attempt stated the effort level high',
        ),
        (
            'model-a',
            'high',
            _applied(FAMILY, model_id='model-a', effort=workbench_pb2.EFFORT_MAX),
            'the effort level max, where the attempt stated the effort level high',
        ),
    ],
    ids=[
        'a model stated and none replied',
        'a level stated and no model replied',
        'another model',
        'no level',
        'another level',
        'a level the tooling is behind',
        'the model stated and another level',
    ],
)
def test_a_reply_that_does_not_state_the_model_and_the_effort_level_the_attempt_stated_fails_it_before_it_waits(
    tmp_path: pathlib.Path,
    model_id: str | None,
    effort: str | None,
    applied: workbench_pb2.CreateAnalysisResponse,
    reason: str,
) -> None:
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.app.applied = applied
    made = dataclasses.replace(ATTEMPT, model_id=model_id, effort=effort)
    with pytest.raises(runner.RefusedReplyError, match=reason):
        attempt.execute(made, tmp_path, timing=scripted.TIMING, deps=h.deps())
    assert h.clock.at == scripted.START
    assert not (tmp_path / attempt.RESULT).exists()


@pytest.mark.parametrize('effort', ['unspecified', 'higher'], ids=['the member that is no level', 'no member'])
def test_an_effort_level_the_contract_does_not_have_is_refused_before_anything_is_created(
    tmp_path: pathlib.Path, effort: str
) -> None:
    h = _harness(*ENDS, record=None)
    made = dataclasses.replace(ATTEMPT, effort=effort)
    with pytest.raises(attempt.AttemptError, match='an attempt states one of the effort levels'):
        attempt.execute(made, tmp_path, timing=scripted.TIMING, deps=h.deps())
    assert h.app.created == 0


def test_the_result_states_the_model_and_the_effort_level_of_the_reply_to_an_attempt_that_stated_neither(
    tmp_path: pathlib.Path,
) -> None:
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.app.applied = _applied(FAMILY, model_id='model-a', effort=workbench_pb2.EFFORT_MEDIUM)
    h.session.model_id = 'model-a'
    result = _execute(h, tmp_path)
    assert result is not None
    assert (result.applied['model_id'], result.applied['effort']) == ('model-a', 'medium')


def test_a_reply_with_an_effort_level_the_tooling_is_behind_fails_the_reading_and_leaves_no_result(
    tmp_path: pathlib.Path,
) -> None:
    """The attempt stated no level, so the reply is held to none, and the run is collected before it is read."""
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.app.applied = _applied(FAMILY, model_id='model-a', effort=_LEVEL_AHEAD)  # pyright: ignore[reportArgumentType]
    h.session.model_id = 'model-a'
    with pytest.raises(attempt.AttemptError, match='an effort level numbered 99'):
        _execute(h, tmp_path)
    assert not (tmp_path / attempt.RESULT).exists()
    assert not (tmp_path / attempt.SUBMISSION).exists()
    assert h.app.created == 1


def test_a_collected_run_whose_responses_were_asked_of_another_model_than_its_create_reply_states_is_not_read(
    tmp_path: pathlib.Path,
) -> None:
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.app.applied = _applied(FAMILY, model_id='model-a')
    h.session.model_id = 'model-b'
    with pytest.raises(
        attempt.AttemptError, match=r"was asked of 'model-b', and the create reply states the model 'model-a'"
    ):
        _execute(h, tmp_path)
    assert not (tmp_path / attempt.RESULT).exists()
    assert not (tmp_path / attempt.SUBMISSION).exists()
    assert h.app.created == 1


def _answered_with_a_fallback_in_the_reviewer_s_conversation() -> scripted.Stored:
    """A run in which `model-b` answered one request of the reviewer, whatever model the session asks for."""
    reviewer = scripted.SubAgent(
        scripted.REVIEWER,
        (
            scripted.user(3, 'Read the draft against the evidence.', conversation=7),
            scripted.response(4, 'The draft holds.', conversation=7, answered_by='model-b'),
        ),
        scripted.NO_RUN,
    )
    return dataclasses.replace(scripted.ANSWERED, sub_agents=(reviewer,))


def test_a_collected_run_with_one_response_that_a_fallback_model_answered_is_not_read(tmp_path: pathlib.Path) -> None:
    """Every request asked for `model-a`, as the attempt stated, and the provider had `model-b` answer one."""
    stored = _answered_with_a_fallback_in_the_reviewer_s_conversation()
    h = _harness(scripted.KICKOFF, scripted.WORKING, (10, stored), record=asset.encode(_candidates()))
    h.app.applied = _applied(FAMILY, model_id='model-a')
    h.session.model_id = 'model-a'
    made = dataclasses.replace(ATTEMPT, model_id='model-a')
    with pytest.raises(
        attempt.AttemptError,
        match=r"entry 4 of the conversation '7' was asked of 'model-a' and answered by 'model-b'",
    ):
        attempt.execute(made, tmp_path, timing=scripted.TIMING, deps=h.deps())
    assert not (tmp_path / attempt.RESULT).exists()
    assert not (tmp_path / attempt.SUBMISSION).exists()


def test_a_collected_run_whose_every_response_came_from_the_model_the_attempt_stated_is_read(
    tmp_path: pathlib.Path,
) -> None:
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.app.applied = _applied(FAMILY, model_id='model-a')
    h.session.model_id = 'model-a'
    made = dataclasses.replace(ATTEMPT, model_id='model-a')
    result = attempt.execute(made, tmp_path, timing=scripted.TIMING, deps=h.deps())
    assert result is not None
    assert result.submitted


def test_a_collected_run_with_a_fallback_answer_is_not_read_where_nothing_states_the_model_it_was_to_ride(
    tmp_path: pathlib.Path,
) -> None:
    """The attempt stated no model and the create reply states none. The response's own entry shows the fallback."""
    stored = _answered_with_a_fallback_in_the_reviewer_s_conversation()
    h = _harness(scripted.KICKOFF, scripted.WORKING, (10, stored), record=asset.encode(_candidates()))
    with pytest.raises(attempt.AttemptError, match=r"answered by 'model-b', a fallback model"):
        _execute(h, tmp_path)
    assert not (tmp_path / attempt.RESULT).exists()


def test_a_run_that_answered_without_a_model_response_in_its_coordinator_s_conversation_is_not_read(
    tmp_path: pathlib.Path,
) -> None:
    """A transcript in which the check finds no response to hold to a model has not been checked."""
    answered = scripted.answered(scripted.user(1, 'Analyse the case.'))
    h = _harness(scripted.KICKOFF, scripted.WORKING, (10, answered), record=asset.encode(_candidates()))
    with pytest.raises(attempt.AttemptError, match="its coordinator's conversation holds no model response"):
        _execute(h, tmp_path)
    assert not (tmp_path / attempt.RESULT).exists()


def test_a_reply_with_an_effort_level_the_tooling_is_behind_is_logged_when_it_arrives(tmp_path: pathlib.Path) -> None:
    """Before the run is waited for, so its operator learns of it ahead of the reading that fails."""
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.app.applied = _applied(FAMILY, model_id='model-a', effort=_LEVEL_AHEAD)  # pyright: ignore[reportArgumentType]
    h.session.model_id = 'model-a'
    logged: list[tuple[datetime.datetime, str]] = []
    deps = dataclasses.replace(h.deps(), log=lambda line: logged.append((h.clock.at, line)))
    with pytest.raises(attempt.AttemptError):
        attempt.execute(ATTEMPT, tmp_path, timing=scripted.TIMING, deps=deps)
    assert [at for at, line in logged if 'an effort level numbered 99' in line] == [scripted.START]


@pytest.mark.parametrize(
    ('model_id', 'effort', 'applied', 'reason'),
    [
        (
            'model-b',
            None,
            _applied(FAMILY, model_id='model-a'),
            "the model 'model-a', where the attempt stated 'model-b'",
        ),
        (
            None,
            'high',
            _applied(FAMILY, model_id='model-a', effort=workbench_pb2.EFFORT_LOW),
            'the effort level low, where the attempt stated the effort level high',
        ),
        ('model-b', None, _applied(FAMILY), 'states no model'),
    ],
    ids=['another model listed', 'another level listed', 'no model listed'],
)
def test_a_run_found_after_its_answer_was_lost_is_refused_on_every_pass_and_left_running_where_the_list_states_other(
    tmp_path: pathlib.Path,
    model_id: str | None,
    effort: str | None,
    applied: workbench_pb2.CreateAnalysisResponse,
    reason: str,
) -> None:
    """The app lists an Analysis with the model and the level that its reply states.

    An Analysis found in the list may be another round's run, so nothing interrupts it, and no pass waits for it.
    """
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.app.applied = applied
    made = dataclasses.replace(ATTEMPT, model_id=model_id, effort=effort)
    h.app.create_fails_after_creating = True
    with pytest.raises(scripted.UnreachableError):
        attempt.execute(made, tmp_path, timing=scripted.TIMING, deps=h.deps())
    h.app.create_fails_after_creating = False
    for _ in range(2):
        with pytest.raises(runner.RefusedReplyError, match=reason) as refused:
            attempt.execute(made, tmp_path, timing=scripted.TIMING, deps=h.deps())
        assert 'was not interrupted' in str(refused.value)
    assert (h.app.created, h.app.interrupted, h.clock.at) == (1, [], scripted.START)
    assert not (tmp_path / attempt.RESULT).exists()


def test_a_run_found_after_its_answer_was_lost_goes_on_where_the_list_states_the_model_and_the_level_of_the_attempt(
    tmp_path: pathlib.Path,
) -> None:
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.app.applied = _applied(FAMILY, model_id='model-b', effort=workbench_pb2.EFFORT_HIGH)
    h.session.model_id = 'model-b'
    made = dataclasses.replace(ATTEMPT, model_id='model-b', effort='high')
    h.app.create_fails_after_creating = True
    with pytest.raises(scripted.UnreachableError):
        attempt.execute(made, tmp_path, timing=scripted.TIMING, deps=h.deps())
    h.app.create_fails_after_creating = False
    result = attempt.execute(made, tmp_path, timing=scripted.TIMING, deps=h.deps())
    assert result is not None
    assert (result.submitted, result.applied['reply_seen']) == (True, False)
    assert (h.app.created, h.app.interrupted) == (1, [])


def test_a_collected_run_whose_responses_were_asked_of_another_model_than_the_attempt_stated_is_not_read(
    tmp_path: pathlib.Path,
) -> None:
    """The create reply was not seen, and the Analysis is listed with the model the attempt stated."""
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.app.applied = _applied(FAMILY, model_id='model-b')
    h.session.model_id = 'model-a'
    made = dataclasses.replace(ATTEMPT, model_id='model-b')
    h.app.create_fails_after_creating = True
    with pytest.raises(scripted.UnreachableError):
        attempt.execute(made, tmp_path, timing=scripted.TIMING, deps=h.deps())
    h.app.create_fails_after_creating = False
    with pytest.raises(
        attempt.AttemptError, match=r"was asked of 'model-a', and the attempt stated the model 'model-b'"
    ):
        attempt.execute(made, tmp_path, timing=scripted.TIMING, deps=h.deps())
    assert not (tmp_path / attempt.RESULT).exists()
    assert h.app.created == 1


def test_a_run_s_record_holds_the_kickoff_body_among_its_inputs_and_the_analysis_is_created_with_it(
    tmp_path: pathlib.Path,
) -> None:
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    made = dataclasses.replace(ATTEMPT, kickoff_body='Search the mitochondrial genome only.')
    assert attempt.execute(made, tmp_path, timing=scripted.TIMING, deps=h.deps()) is not None
    record = runner.load(tmp_path / rounds.RUN_DIR)
    assert record is not None
    stated = rounds.Fields(record.inputs, 'inputs').mapping('case_analysis')
    assert stated['kickoff_body'] == 'Search the mitochondrial genome only.'
    assert h.app.analyses[-1].inputs.case_analysis.kickoff_body == 'Search the mitochondrial genome only.'


class _WithoutTheBody(scripted.App):
    """An app that creates a case analysis without the kickoff body its request states."""

    @override
    def create_analysis(self, request: workbench_pb2.CreateAnalysisRequest) -> workbench_pb2.CreateAnalysisResponse:
        reply = super().create_analysis(request)
        self.analyses[-1].inputs.case_analysis.ClearField('kickoff_body')
        return reply


def test_an_analysis_listed_without_the_kickoff_body_the_attempt_states_fails_the_attempt_before_it_waits(
    tmp_path: pathlib.Path,
) -> None:
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    h.app = _WithoutTheBody(h.session, applied=_applied(FAMILY))
    made = dataclasses.replace(ATTEMPT, kickoff_body='Search the mitochondrial genome only.')
    with pytest.raises(runner.RunError, match='lists it with other inputs than the request stated'):
        attempt.execute(made, tmp_path, timing=scripted.TIMING, deps=h.deps())
    assert h.clock.at == scripted.START
    assert not (tmp_path / attempt.RESULT).exists()


def test_a_later_pass_reads_a_collected_attempt_again_and_creates_nothing(tmp_path: pathlib.Path) -> None:
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    first = _execute(h, tmp_path)
    (tmp_path / attempt.RENDERED_DIR / 'stale.yaml').write_text('from an earlier reading\n', 'utf-8')
    assert _execute(h, tmp_path) == first
    assert h.app.created == 1
    assert not (tmp_path / attempt.RENDERED_DIR / 'stale.yaml').exists()


def test_an_attempt_whose_collected_run_was_written_for_a_scenario_the_harness_does_not_have_is_not_read(
    tmp_path: pathlib.Path,
) -> None:
    """Its directory keeps the result and the submission that the harness with that scenario wrote."""
    run = runner.RunRecord(
        inputs={'scenario_of_another_harness': {'family_id': FAMILY}}, collected_at='2026-10-05T10:30:00+00:00'
    )
    rounds.write_json(tmp_path / rounds.RUN_DIR / runner.RUN_RECORD, dataclasses.asdict(run))
    (tmp_path / attempt.RESULT).write_text('{"submitted": true}\n', 'utf-8')
    (tmp_path / attempt.SUBMISSION).write_text('{"instance": "instance-a", "ranked": []}\n', 'utf-8')
    h = _harness(*ENDS, record=None)
    with pytest.raises(
        rounds.OtherScenarioError,
        match=r"run\.json .*the scenario 'scenario_of_another_harness'",
    ):
        _execute(h, tmp_path)
    assert (tmp_path / attempt.RESULT).read_text('utf-8') == '{"submitted": true}\n'
    assert (tmp_path / attempt.SUBMISSION).read_text('utf-8') == '{"instance": "instance-a", "ranked": []}\n'
    assert h.app.created == 0


def test_a_reading_that_no_longer_submits_removes_the_submission_an_earlier_one_wrote(tmp_path: pathlib.Path) -> None:
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    _execute(h, tmp_path)
    assert (tmp_path / attempt.SUBMISSION).is_file()
    clones.commit(tmp_path / rounds.RUN_DIR / runner.REPOSITORY, candidates_record.PATH, clones.checklist_asset())
    result = _execute(h, tmp_path)
    assert result is not None
    assert (result.submitted, result.submission, result.rendering) == (False, None, None)
    assert sorted(path.name for path in tmp_path.iterdir()) == [attempt.RESULT, rounds.RUN_DIR]


@pytest.mark.parametrize('lost', ['the clone', 'what the tooling reads'], ids=['no clone', 'tooling behind'])
def test_a_reading_that_fails_leaves_the_result_of_an_earlier_one_as_it_was(tmp_path: pathlib.Path, lost: str) -> None:
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    _execute(h, tmp_path)
    kept = {
        name: (tmp_path / name).read_bytes()
        for name in (attempt.RESULT, attempt.SUBMISSION, f'{attempt.RENDERED_DIR}/{attempt.RENDERED_RECORD}')
    }
    repository = tmp_path / rounds.RUN_DIR / runner.REPOSITORY
    if lost == 'the clone':
        shutil.rmtree(repository)
        with pytest.raises(widget_record.RepositoryError):
            _execute(h, tmp_path)
    else:
        clones.commit(repository, candidates_record.PATH, _newer_field())
        with pytest.raises(submission.UnmappedError):
            _execute(h, tmp_path)
    assert {name: (tmp_path / name).read_bytes() for name in kept} == kept


def test_the_result_is_the_last_file_a_reading_writes(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """So a directory that holds a result holds the files the result names."""
    h = _harness(*ENDS, record=asset.encode(_candidates()))
    written: list[str] = []
    publish = rounds.publish

    def recorded(path: pathlib.Path, data: bytes) -> None:
        if tmp_path / rounds.RUN_DIR not in path.parents:
            written.append(path.name)
        publish(path, data)

    monkeypatch.setattr(rounds, 'publish', recorded)
    _execute(h, tmp_path)
    assert sorted(written[:-1]) == sorted([attempt.RENDERED_RECORD, attempt.SUBMISSION])
    assert written[-1] == attempt.RESULT


def _listed_as(external_id: str) -> Callable[[], str]:
    """A read of the family listing that finds the family called `external_id`."""
    return lambda: external_id


def _not_read() -> str:
    """The read of the family listing, where an attempt has to be prepared without one."""
    pytest.fail('the family listing was read')


def test_a_directory_holds_one_attempt(tmp_path: pathlib.Path) -> None:
    attempt_dir = tmp_path / 'attempt'
    attempt.prepare(attempt_dir, ATTEMPT, _listed_as('fam-19'))
    attempt.prepare(attempt_dir, ATTEMPT, _not_read)
    recorded = rounds.read_json(attempt_dir / attempt.ATTEMPT)
    assert recorded is not None
    assert (recorded['project_id'], recorded['family_id'], recorded['instance']) == ('p', FAMILY, INSTANCE)
    other = attempt.Attempt(project_id='p', family_id='f-8', instance=INSTANCE)
    with pytest.raises(attempt.AttemptError, match=r'holds an attempt made from other inputs.* differ in family_id;'):
        attempt.prepare(attempt_dir, other, _not_read)


def test_an_attempt_s_record_holds_the_text_of_the_kickoff_body_it_states(tmp_path: pathlib.Path) -> None:
    attempt_dir = tmp_path / 'attempt'
    stated = dataclasses.replace(ATTEMPT, kickoff_body=' One.\r\n\r\nTwo. \n')
    attempt.prepare(attempt_dir, stated, _listed_as('fam-19'))
    recorded = rounds.read_json(attempt_dir / attempt.ATTEMPT)
    assert recorded is not None
    assert recorded['kickoff_body'] == ' One.\r\n\r\nTwo. \n'


def test_a_record_that_names_no_kickoff_body_is_of_an_attempt_that_stated_none(tmp_path: pathlib.Path) -> None:
    attempt_dir = tmp_path / 'attempt'
    rounds.write_json(attempt_dir / attempt.ATTEMPT, {'project_id': 'p', 'family_id': FAMILY, 'instance': INSTANCE})
    attempt.prepare(attempt_dir, ATTEMPT, _not_read)
    with pytest.raises(attempt.AttemptError, match='differ in kickoff_body;'):
        attempt.prepare(
            attempt_dir, dataclasses.replace(ATTEMPT, kickoff_body='Search the mitochondrial genome only.'), _not_read
        )


def test_a_new_attempt_has_the_listed_external_id_and_a_later_pass_has_the_recorded_one(tmp_path: pathlib.Path) -> None:
    """The listing is read once: the later pass is given no read, and an attempt that differs in nothing stated."""
    attempt_dir = tmp_path / 'attempt'
    made = attempt.prepare(attempt_dir, ATTEMPT, _listed_as('Fam 19/β'))
    assert made == dataclasses.replace(ATTEMPT, family_external_id='Fam 19/β')
    assert made.run_request().inputs.case_analysis.family_external_id == 'Fam 19/β'
    assert attempt.prepare(attempt_dir, ATTEMPT, _not_read) == made


def test_an_attempt_whose_record_has_no_external_id_is_resumed_with_a_request_that_states_none(
    tmp_path: pathlib.Path,
) -> None:
    attempt_dir = tmp_path / 'attempt'
    rounds.write_json(
        attempt_dir / attempt.ATTEMPT,
        {'project_id': 'p', 'family_id': FAMILY, 'instance': INSTANCE, 'kickoff_body': None},
    )
    resumed = attempt.prepare(attempt_dir, ATTEMPT, _not_read)
    assert resumed.family_external_id is None
    assert not resumed.run_request().inputs.case_analysis.HasField('family_external_id')


@pytest.mark.parametrize(
    'external_id', ['', ' \t', 'x' * 256], ids=['empty', 'blank', 'longer than the contract takes']
)
def test_a_listed_external_id_the_create_would_refuse_is_refused_before_the_attempt_is_recorded(
    tmp_path: pathlib.Path, external_id: str
) -> None:
    attempt_dir = tmp_path / 'attempt'
    with pytest.raises(attempt.AttemptError, match=r'CreateAnalysis would refuse the attempt.*family_external_id'):
        attempt.prepare(attempt_dir, ATTEMPT, _listed_as(external_id))
    assert not attempt_dir.exists()


def test_an_attempt_is_not_prepared_from_one_that_states_an_external_id(tmp_path: pathlib.Path) -> None:
    """The external id is the listing's or the record's, so a caller's own has nothing to be checked against."""
    attempt_dir = tmp_path / 'attempt'
    with pytest.raises(ValueError, match='holds no external id'):
        attempt.prepare(attempt_dir, dataclasses.replace(ATTEMPT, family_external_id='fam-19'), _not_read)
    assert not attempt_dir.exists()


def _other_mask(tmp_path: pathlib.Path) -> clinvar_mask_file.Stated:
    """The mask of a second mask file, which lists one entry more than the first."""
    held = mask_files.document([*mask_files.SMALL, {'chrom': 'chr3', 'start': 4440004, 'end': 4440004}])
    return clinvar_mask_file.read(mask_files.write(tmp_path, held, name='other.json'))


_WITH = 'the mask file'
_OTHER = 'another mask file'


def _prepared(
    attempt_dir: pathlib.Path, mask: clinvar_mask_file.Stated | None, listed_external_id: Callable[[], str]
) -> attempt.Attempt:
    """Prepare the attempt as a caller with the mask file of `mask` states it, or one with no mask file for None."""
    stated = dataclasses.replace(ATTEMPT, clinvar_mask=None if mask is None else mask.recorded)
    return attempt.prepare(attempt_dir, stated, listed_external_id, clinvar_mask=mask)


@pytest.mark.parametrize(
    ('recorded', 'given', 'reason'),
    [
        (_WITH, None, 'recorded with a ClinVar mask file, and none is given now'),
        (None, _WITH, 'recorded without a ClinVar mask file, and one is given now'),
        (_WITH, _OTHER, 'recorded with a ClinVar mask file of another SHA-256 digest'),
    ],
    ids=['no file where one is recorded', 'a file where none is recorded', 'a file with another digest'],
)
def test_an_attempt_is_not_resumed_with_another_mask_file_than_it_was_started_with(
    tmp_path: pathlib.Path, recorded: str | None, given: str | None, reason: str
) -> None:
    masks = {None: None, _WITH: _masked(tmp_path)[1], _OTHER: _other_mask(tmp_path)}
    attempt_dir = tmp_path / 'attempt'
    _prepared(attempt_dir, masks[recorded], _listed_as('fam-19'))
    before = (attempt_dir / attempt.ATTEMPT).read_bytes()
    with pytest.raises(attempt.AttemptError, match=reason):
        _prepared(attempt_dir, masks[given], _not_read)
    assert (attempt_dir / attempt.ATTEMPT).read_bytes() == before


def test_an_attempt_is_resumed_with_the_mask_file_it_was_started_with(tmp_path: pathlib.Path) -> None:
    attempt_dir = tmp_path / 'attempt'
    made = _prepared(attempt_dir, _masked(tmp_path)[1], _listed_as('fam-19'))
    assert _prepared(attempt_dir, _masked(tmp_path)[1], _not_read) == made
    assert made.clinvar_mask == _masked(tmp_path)[1].recorded


def test_a_record_that_names_no_mask_file_is_of_an_attempt_that_was_given_none(tmp_path: pathlib.Path) -> None:
    attempt_dir = tmp_path / 'attempt'
    rounds.write_json(attempt_dir / attempt.ATTEMPT, {'project_id': 'p', 'family_id': FAMILY, 'instance': INSTANCE})
    attempt.prepare(attempt_dir, ATTEMPT, _not_read)
    with pytest.raises(attempt.AttemptError, match='recorded without a ClinVar mask file'):
        _prepared(attempt_dir, _masked(tmp_path)[1], _not_read)


def test_a_new_attempt_s_mask_is_held_to_the_create_request_s_rules_before_the_attempt_is_recorded(
    tmp_path: pathlib.Path,
) -> None:
    small = [*mask_files.SMALL, {'chrom': 'chr7', 'start': 1110003, 'end': 1110001}]
    mask = clinvar_mask_file.read(mask_files.write(tmp_path, mask_files.document(small)))
    attempt_dir = tmp_path / 'attempt'
    with pytest.raises(attempt.AttemptError, match='CreateAnalysis would refuse the attempt') as refused:
        _prepared(attempt_dir, mask, _listed_as('fam-19'))
    assert mask_files.positions_in([str(refused.value)]) == []
    assert not attempt_dir.exists()


def test_an_attempt_is_not_prepared_with_another_mask_than_its_caller_s_file_states(tmp_path: pathlib.Path) -> None:
    given, _ = _masked(tmp_path)
    attempt_dir = tmp_path / 'attempt'
    with pytest.raises(ValueError, match='is not the one of the mask file'):
        attempt.prepare(attempt_dir, given, _listed_as('fam-19'), clinvar_mask=_other_mask(tmp_path))
    assert not attempt_dir.exists()


def test_a_directory_that_exists_and_holds_no_attempt_is_not_adopted(tmp_path: pathlib.Path) -> None:
    """As the directory of a classification variant is, with its own run in it."""
    (tmp_path / rounds.RUN_DIR).mkdir()
    with pytest.raises(attempt.AttemptError, match=r'holds no attempt\.json'):
        attempt.prepare(tmp_path, ATTEMPT, _not_read)
    assert not (tmp_path / attempt.ATTEMPT).exists()
