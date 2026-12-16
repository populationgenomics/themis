"""One attempt at one instance of an evaluation: a case analysis run, read to what it submitted.

An attempt is one run of the case analysis scenario on one family. The caller gives the family's id in
the site's sample registry and the evaluation's id for the instance that family is. Both are inputs: nothing here
maps one to the other or looks either up. The run half creates the run, waits for its end and collects it, as it
does for any scenario. This module is the scenario's part: the request, what it requires of the create reply,
and the reading of the collected run into the attempt's directory:

    attempt.json          the attempt's inputs: what its caller stated, with null for a kickoff body left to the
                          default and for a model or an effort level left to the deployment, and the family's
                          external id that it sends
    run/                  the run half's record, the run's conversations and the clone
    rendered/record.yaml  the run's final record as text, unless the file at the record's path is another asset
                          or none, or the record cannot be rendered whole
    submission.json       the evaluation's submission document, where the run submitted one
    result.json           what the attempt came to, written last

`result.json` states facts and no verdict on the attempt: whether the run submitted, why not
where it did not, what is at fault in a submitted record beside the part that decided its submission
(`submission.deciding`), why the record was not rendered where it could not be, how the run ended as its stored
state says it, whether the round interrupted it at its deadline, and what the create reply said the deployment
applied.

The ranking alone decides which runs submit, here as in the converter (`python -m tools.run_review.case_analysis`).
A record that holds, beside its ranking, a field or an enum number that this build's schema does not name is
submitted, and the rendering, which writes a record whole or not at all, is left out with the reason in the
result.

The request states no data scope, and the scenario's default scope lists the one family and no other. It states
a ClinVar mask where the attempt's caller gives a mask file, and none otherwise. The create reply has to say
that this scope was applied, and that the mask the deployment stored has as many entries of each kind as the
request stated, which is none of either for a request without a mask. A run whose create answer was lost is
found again in the Project's list, which states neither a scope nor a mask's size, so for such a run the result
says that the reply was not seen and nothing of either.

An attempt keeps no copy of its mask. `attempt.json` holds the SHA-256 digest of the mask file and the number of
entries in each of its lists (`clinvar_mask_file.Recorded`), and nothing written here, logged or raised holds an
entry. An attempt is resumed with the inputs it was started with, so its caller gives the file again: `prepare`
refuses a file with another digest, a file for an attempt recorded without one, and no file for an attempt
recorded with one.

An attempt may state a model, by an id that the deployment offers, and an effort level, one of `EFFORT_LEVELS`.
The request carries what the attempt states. An attempt that states neither leaves both to the deployment, which
runs its default model at its default level. `attempt.json` records both, and `prepare` refuses to
resume the attempt with another model or level, and with one where the record holds none. A deployment built
before a request could state them drops both without an error. So where the attempt states either, the create
reply has to state a model, and it has to state the model and the level the attempt stated. A run whose reply
states otherwise is interrupted.

The Project's list states the model and the level of an Analysis as the reply does, so a run whose create
answer was lost is held to them by the Analysis the list holds. Where the list states no model, another model
or another level, the attempt fails on every pass and the Analysis is left running: it was found in the list by
its inputs, so it may be another round's run.

The result holds the model and the level of the reply, whether the attempt stated them or not, and neither for
a reply that was not seen. The model a run asked for is not always the model that answered: the provider can
answer a request with a fallback model, and the response's entry in the run's conversations under `run/` then
states the model that answered beside the one that was asked for. A collected run is not read where a fallback
model answered any model response of any of its conversations. It is not read either where a response was asked
of another model than the one the attempt stated, or than the reply's for an attempt that stated none.

An attempt may state a kickoff body: the text the run's kickoff has after its first line, in place of the
scenario's default body. It is an input of the Analysis, so `run/run.json` holds it among the run's inputs. An
attempt that states none leaves the field unset.

An attempt also sends the family's external id, which the Project page and the Analysis's title show as the
family's name. Its caller does not state it. `prepare` has it read once, when the attempt is first made, and
records it. A resumed attempt sends what its record holds, whatever the registry calls the family by then, so the
inputs the run half compares are the ones the attempt was recorded with. An attempt whose record has no such field is
resumed with a request that states no external id, whether its run exists yet or not. The one known exception
is such an attempt whose Analysis had an external id written into its stored inputs afterwards. Its resume goes
on once the run's record holds the Analysis's session; before that the run half compares the inputs the Project
lists for the Analysis with the request's, and refuses the run, interrupting it where the record already holds
the Analysis.

The run half compares the inputs of the Analysis the Project lists with the request's. Equal inputs show that
the app stored the body as stated. They do not show that the session's kickoff has it: the web tier writes the
kickoff from the inputs as its own build of the schema reads them, and the list does not carry the kickoff. A
web tier built without the field keeps the body among the fields it does not know, stores and lists it
unchanged, and writes the default body. The kickoff the agent was sent is the first entry of the coordinator's
conversation under `run/`.
"""

from __future__ import annotations

import dataclasses
import functools
import pathlib
import shutil
from collections.abc import Callable, Mapping
from typing import cast

import protovalidate

from themis.workbench.models import workbench_pb2
from tools.run_review import rendering, rounds, widget_record
from tools.run_review.case_analysis import clinvar_mask_file, render, submission
from tools.run_review.run import conversations, runner, state

ATTEMPT = 'attempt.json'
RESULT = 'result.json'
SUBMISSION = 'submission.json'
RENDERED_DIR = 'rendered'
RENDERED_RECORD = 'record.yaml'

# Why a run submitted nothing: it left no record, or what it left at the record's path is at fault.
NO_RECORD = 'no_record'
RECORD_AT_FAULT = 'record_at_fault'

_EFFORT_PREFIX = 'EFFORT_'
# The effort levels an attempt can state, each by the word its caller states it with: every member of the
# contract's `Effort` but the unspecified one, which is no level.
EFFORT_LEVELS: Mapping[str, workbench_pb2.Effort] = {
    name.removeprefix(_EFFORT_PREFIX).lower(): cast('workbench_pb2.Effort', number)
    for name, number in workbench_pb2.Effort.items()
    if number != workbench_pb2.EFFORT_UNSPECIFIED
}
_LEVEL_OF: Mapping[int, str] = {number: level for level, number in EFFORT_LEVELS.items()}


class AttemptError(Exception):
    """An attempt cannot be made from the inputs given, or its directory holds another attempt's.

    It is also raised for a collected run that cannot be read as the attempt's: one with a model response that a
    fallback model answered, or that was asked of another model than the attempt stated or its create reply
    states, or one whose reply states an effort level this build of the contract lacks.
    """


@dataclasses.dataclass(frozen=True)
class Attempt:
    """What one attempt is made from: the Project, the family, the instance's id, the kickoff body, the family's name.

    `family_id` is the id the site's sample registry assigns the family, which the run is created with.
    `instance` is the evaluation's id for the same case, which only the submission states. `kickoff_body` is the
    text the run's kickoff has after its first line, sent as it is; None for the scenario's default body.
    `clinvar_mask` is what the attempt records of the mask file its caller gave, the file's digest and the size
    of its two lists and no entry; None for an attempt without a mask file.
    `family_external_id` is what the submitting clinic or laboratory calls the family, sent as the name the
    Analysis shows for it. It is None in an attempt as its caller states it, which `prepare` completes, and in an
    attempt whose record holds none.
    `model_id` is the model the run is created on, by the provider's id, and `effort` the effort level it runs
    at, one of `EFFORT_LEVELS`. None leaves the model, or the level, to the deployment.
    """

    project_id: str
    family_id: str
    instance: str
    kickoff_body: str | None = None
    clinvar_mask: clinvar_mask_file.Recorded | None = None
    family_external_id: str | None = None
    model_id: str | None = None
    effort: str | None = None

    def run_request(self, clinvar_mask: clinvar_mask_file.Stated | None = None) -> runner.RunRequest:
        """The request the run half creates the attempt's run from, checked against the create request's own rules.

        Args:
            clinvar_mask: The mask as the attempt's mask file states it, which the request carries; None for an
                attempt without a mask file.

        Raises:
            AttemptError: If `CreateAnalysis` would refuse the request, as it does a family id that is not
                path-safe, a kickoff body, an external id or a model id that is blank or longer than the contract
                allows, and a mask that breaks a rule of the contract. The message quotes no entry of the mask.
                Also if the effort level is none of `EFFORT_LEVELS`.
            submission.InstanceIdError: If the instance id is not one a submission can state.
            ValueError: If `clinvar_mask` is not of the file the attempt records, or is given for an attempt
                that records none.
        """
        if self.clinvar_mask != (None if clinvar_mask is None else clinvar_mask.recorded):
            raise ValueError("the ClinVar mask given is not the one of the mask file the attempt's record names")
        submission.require_instance(self.instance)
        if self.effort is not None and self.effort not in EFFORT_LEVELS:
            raise AttemptError(
                f'an attempt states one of the effort levels {", ".join(EFFORT_LEVELS)}, not {self.effort!r}'
            )
        effort = workbench_pb2.EFFORT_UNSPECIFIED if self.effort is None else EFFORT_LEVELS[self.effort]
        inputs = workbench_pb2.AnalysisInputs(
            # A `kickoff_body` or a `family_external_id` of None leaves its field unset.
            case_analysis=workbench_pb2.CaseAnalysisInputs(
                family_id=self.family_id, kickoff_body=self.kickoff_body, family_external_id=self.family_external_id
            )
        )
        request = runner.RunRequest(
            project_id=self.project_id,
            inputs=inputs,
            clinvar_mask=None if clinvar_mask is None else clinvar_mask.mask,
            model_id=self.model_id,
            effort=effort,
            refuses=functools.partial(refusal, self.family_id, self.mask_size(), self.model_id, effort),
            # The list is read in the reply's place only where it can hold the run to something.
            refuses_listed=(
                None
                if self.model_id is None and self.effort is None
                else functools.partial(model_refusal, self.model_id, effort)
            ),
        )
        try:
            protovalidate.validate(request.create_request())
        except protovalidate.ValidationError as e:
            raise AttemptError(f'CreateAnalysis would refuse the attempt: {e}') from e
        return request

    def mask_size(self) -> tuple[int, int]:
        """How many small-variant and structural-variant entries the attempt's mask has: none for no mask file."""
        if self.clinvar_mask is None:
            return (0, 0)
        return (self.clinvar_mask.small_variant_entries, self.clinvar_mask.structural_variant_entries)

    @classmethod
    def from_json(cls, raw: object, where: str) -> Attempt:
        fields = rounds.Fields(raw, where)
        # A record without the field is of an attempt that was given no mask file.
        mask = fields.mapping_where_recorded('clinvar_mask')
        recorded_mask = None if mask is None else clinvar_mask_file.Recorded.from_json(mask, f'{where}: `clinvar_mask`')
        attempt = cls(
            project_id=fields.text('project_id'),
            family_id=fields.text('family_id'),
            instance=fields.text('instance'),
            # A record without the field is of an attempt that stated no body.
            kickoff_body=fields.optional_text_where_recorded('kickoff_body'),
            clinvar_mask=recorded_mask,
            # An attempt whose record has no such field is resumed with no external id.
            family_external_id=fields.text_where_recorded('family_external_id'),
            # A record without the two fields is of an attempt that stated neither a model nor a level.
            model_id=fields.optional_text_where_recorded('model_id'),
            effort=fields.optional_text_where_recorded('effort'),
        )
        fields.finish()
        return attempt


@dataclasses.dataclass(frozen=True)
class Result:
    """What an attempt came to, as `result.json` holds it.

    `why_not` and `reason` are None for a run that submitted. `entries` is the number of entries submitted, 0
    for a run that found no candidate. `note` says what is at fault in the record of a run that submitted,
    beside the part that decided its submission (`submission.Submitted.note`); it is None for a record with no
    such fault and for a run that submitted nothing. `submission` and `rendering` name files beside the
    result, or are None where there is none. `rendering_error` says why a record that the run left was not
    rendered, as `rendering.RenderError` says it; it is None where there is a rendering, and where the file at
    the record's path is another asset or none. `session` says how the run ended, and `applied` what the
    create reply said the deployment applied to the run.
    """

    instance: str
    family_id: str
    analysis_id: str
    submitted: bool
    why_not: str | None
    reason: str | None
    entries: int | None
    note: str | None
    submission: str | None
    rendering: str | None
    rendering_error: str | None
    session: rounds.Json
    applied: rounds.Json


def refusal(
    family_id: str,
    mask_size: tuple[int, int],
    model_id: str | None,
    effort: workbench_pb2.Effort,
    reply: workbench_pb2.CreateAnalysisResponse,
) -> str | None:
    """Why a create reply is not one an attempt at `family_id` can go on from; None for one that is.

    The reply has to state a data scope that lists that one family alone, which is the scenario's default, and
    the size of the ClinVar mask the deployment stored, which has to be `mask_size`: the number of small-variant
    entries and of structural-variant entries that the request stated.

    `model_id` and `effort` are the model and the effort level the request stated, which the reply is held to
    as `model_refusal` holds it.
    """
    if not reply.HasField('data_scope'):
        return (
            'it states no data scope, as a deployment that applies none answers, so nothing holds the agent to '
            f'family {family_id}'
        )
    stated = list(reply.data_scope.family_ids)
    if stated != [family_id]:
        return f'it states the data scope of the families {stated}, where the attempt needs {family_id} alone'
    if not reply.HasField('clinvar_mask_size'):
        return (
            'it states no size of a ClinVar mask, as a deployment that stores none answers, so nothing shows that '
            "the attempt's mask was stored"
        )
    stored = (reply.clinvar_mask_size.small_variant_entries, reply.clinvar_mask_size.structural_variant_entries)
    if stored != mask_size:
        return (
            f'it states a ClinVar mask of {stored[0]} small-variant and {stored[1]} structural-variant entries, '
            f'where the attempt stated {mask_size[0]} and {mask_size[1]}'
        )
    return model_refusal(model_id, effort, reply)


def model_refusal(
    model_id: str | None,
    effort: workbench_pb2.Effort,
    stating: workbench_pb2.CreateAnalysisResponse | workbench_pb2.Analysis,
) -> str | None:
    """Why the model and the effort level `stating` states are not what an attempt stated; None where they are.

    `stating` is the create reply, or the Analysis as the Project lists it for a run whose reply was never
    seen: both state the model and the level the deployment recorded for the Analysis. `model_id` and `effort`
    are what the request stated, None and `EFFORT_UNSPECIFIED` for one it left to the deployment. Where it
    stated either, `stating` has to state a model, and what the request stated has to be what `stating`
    states. It is held to nothing where the request stated neither.
    """
    if model_id is None and effort == workbench_pb2.EFFORT_UNSPECIFIED:
        return None
    if not stating.HasField('model_id'):
        return (
            'it states no model, as a deployment that takes neither a model nor an effort level from a request '
            'states none, so nothing shows that the run has what the attempt stated'
        )
    if model_id is not None and stating.model_id != model_id:
        return f'it states the model {stating.model_id!r}, where the attempt stated {model_id!r}'
    if effort not in (workbench_pb2.EFFORT_UNSPECIFIED, stating.effort):
        return f'it states {_stated_level(stating.effort)}, where the attempt stated {_stated_level(effort)}'
    return None


def _stated_level(effort: int) -> str:
    """How a refusal gives an effort level: by its word, and by its number where this build of the contract lacks it."""
    if effort == workbench_pb2.EFFORT_UNSPECIFIED:
        return 'no effort level'
    return f'the effort level {_LEVEL_OF.get(effort, effort)}'


def prepare(
    attempt_dir: pathlib.Path,
    stated: Attempt,
    listed_external_id: Callable[[], str],
    *,
    clinvar_mask: clinvar_mask_file.Stated | None = None,
) -> Attempt:
    """Record a new attempt in a new directory, or take up the attempt the directory holds already.

    `stated` is the attempt as its caller states it, without the family's external id. A new attempt gets the
    one `listed_external_id` returns, and its record holds it. For a directory that holds the attempt already,
    `listed_external_id` is not called: the attempt is resumed with the external id in its record, and without
    one where the record has no such field. What `listed_external_id` raises propagates, and nothing is recorded.

    `clinvar_mask` is the mask as the mask file of `stated` states it, None for an attempt without a mask file.
    A new attempt's request is checked with it before the attempt is recorded.

    Returns:
        The attempt to execute: `stated` with the external id it sends, or with none.

    Raises:
        ValueError: If `stated` holds an external id, which is never the caller's to state, or `clinvar_mask`
            is not of the mask file that `stated` records.
        AttemptError: If the directory exists and holds no attempt, or holds one made from other inputs, a
            kickoff body among them: another text, or one where this attempt states none. A model and an
            effort level are held to the recorded ones in the same way. For the mask file,
            if the directory's attempt was recorded with one and this attempt has none, was recorded without
            one and this attempt has one, or was recorded with a file of another digest. For a new attempt,
            if `CreateAnalysis` would refuse its request with the external id listed.
        rounds.RoundError: If its record of them is not one.
    """
    if stated.family_external_id is not None:
        raise ValueError('an attempt is prepared from what its caller states, which holds no external id')
    recorded = rounds.read_json(attempt_dir / ATTEMPT)
    if recorded is None:
        if attempt_dir.exists():
            raise AttemptError(f'{attempt_dir} exists and holds no {ATTEMPT}, so it is not an attempt to resume')
        made = dataclasses.replace(stated, family_external_id=listed_external_id())
        made.run_request(clinvar_mask)
        rounds.write_json(attempt_dir / ATTEMPT, dataclasses.asdict(made))
        return made
    held = Attempt.from_json(recorded, str(attempt_dir / ATTEMPT))
    _require_same_mask_file(attempt_dir, held.clinvar_mask, stated.clinvar_mask)
    given = dataclasses.asdict(dataclasses.replace(stated, family_external_id=held.family_external_id))
    differing = [name for name, value in dataclasses.asdict(held).items() if given[name] != value]
    if differing:
        raise AttemptError(
            f'{attempt_dir} holds an attempt made from other inputs than these, which differ in '
            f'{", ".join(differing)}; a second attempt at an instance goes into another round'
        )
    return held


def _require_same_mask_file(
    attempt_dir: pathlib.Path,
    held: clinvar_mask_file.Recorded | None,
    given: clinvar_mask_file.Recorded | None,
) -> None:
    """Pass when the mask file given now is the one the attempt in `attempt_dir` was recorded with, or neither has one.

    Raises:
        AttemptError: If one has a mask file and the other has none, or the two files differ.
    """
    if held == given:
        return
    resumed = 'an attempt is resumed with the mask file it was started with'
    if given is None:
        raise AttemptError(
            f'{attempt_dir} holds an attempt recorded with a ClinVar mask file, and none is given now; {resumed}'
        )
    if held is None:
        raise AttemptError(
            f'{attempt_dir} holds an attempt recorded without a ClinVar mask file, and one is given now; an '
            'attempt is resumed with the inputs it was started with'
        )
    raise AttemptError(
        f'{attempt_dir} holds an attempt recorded with a ClinVar mask file of another SHA-256 digest or other '
        f'sizes than the file given now; {resumed}'
    )


def execute(
    attempt: Attempt,
    attempt_dir: pathlib.Path,
    *,
    clinvar_mask: clinvar_mask_file.Stated | None = None,
    timing: runner.Timing,
    deps: runner.Deps,
) -> Result | None:
    """Create the attempt's run, or resume the one its directory records, and read it once it is collected.

    Args:
        attempt: The attempt, as `prepare` passed it.
        attempt_dir: The attempt's directory.
        clinvar_mask: The mask as the attempt's mask file states it; None for an attempt without a mask file.
        timing: The round's bounds on the run.
        deps: What the run half reaches the deployment through.

    Returns:
        The result, which `result.json` holds too; None for a run that was not collected, whose `run.json` says
        what stopped it.

    Raises:
        AttemptError: If `CreateAnalysis` would refuse the attempt's request, or the collected run is not one
            `read` reads as the attempt's.
        submission.InstanceIdError: If the instance id is not one a submission can state.
        runner.RefusedReplyError: If the create reply states another data scope than the family's, no size of a
            ClinVar mask, or another size than the attempt's mask has. For an attempt that states a model or an
            effort level, also if the reply states no model, another model or another level, or the Project's
            list does where the reply was never seen.
        runner.RunError: As the run half raises it.
        rounds.OtherScenarioError: If the directory records a run of a scenario this harness does not have, which
            is neither resumed nor read.
        widget_record.RepositoryError: If the collected clone cannot be read.
        submission.UnmappedError: If what decides of the record holds what the submission has no form for.
        ValueError: If `clinvar_mask` is not of the file the attempt records.
    """
    request = attempt.run_request(clinvar_mask)
    record = runner.execute(request, attempt_dir / rounds.RUN_DIR, timing=timing, deps=deps)
    if record.collected_at is None:
        return None
    return read(attempt, attempt_dir, record, timing)


def read(attempt: Attempt, attempt_dir: pathlib.Path, record: runner.RunRecord, timing: runner.Timing) -> Result:
    """Read a collected run into the attempt's directory: the rendering, the submission and the result.

    The clone is read whole before anything in the directory changes, so a reading that fails leaves what an
    earlier one wrote. Then the earlier files go, the result first, and the new ones are written, the result
    last: a directory that holds a result holds exactly the files that result names.

    A record that cannot be rendered whole, as one that holds a field or an enum number its schema does not name,
    is read all the same: the result says why there is no rendering, and what the record submits is written.

    Raises:
        AttemptError: If the run was not collected, a fallback model answered a model response of it, a
            response was asked of another model than the attempt stated, or than its create reply states for an
            attempt that stated none, or the reply states an effort level this build of the contract lacks.
        widget_record.RepositoryError: If the clone cannot be read.
        submission.UnmappedError: If what decides of the record holds what the submission has no form for.
        rounds.RoundError: If the run's directory holds no conversations as collected.
        conversations.StoredFormError: If a collected entry is not in the form read here.
    """
    if record.collected_at is None or record.created is None or record.ending is None:
        raise AttemptError(f'{attempt_dir}: the run was not collected, so there is nothing to read')
    reply = record.created.reply()
    _require_model_answered(attempt, attempt_dir, record.ending, reply)
    applied = _applied(attempt_dir, reply)
    repository = attempt_dir / rounds.RUN_DIR / runner.REPOSITORY
    why_not: str | None = None
    reason: str | None = None
    entries: int | None = None
    note: str | None = None
    document: str | None = None
    try:
        outcome = submission.of_run(repository, attempt.instance)
    except (widget_record.RecordError, submission.InvalidRecordError) as e:
        why_not, reason = RECORD_AT_FAULT, str(e)
    else:
        if isinstance(outcome, submission.NotSubmitted):
            why_not, reason = NO_RECORD, outcome.reason
        else:
            ranked = outcome.document[submission.RECORD_KEYS['ranked']]
            if not isinstance(ranked, list):
                raise TypeError(f'the submission ranks {type(ranked).__name__}, not a list of entries')
            entries = len(ranked)
            note = outcome.note
            document = submission.serialised(outcome.document)
    rendered, rendering_error = _rendered(repository)
    result = Result(
        instance=attempt.instance,
        family_id=attempt.family_id,
        analysis_id=record.created.analysis_id,
        submitted=document is not None,
        why_not=why_not,
        reason=reason,
        entries=entries,
        note=note,
        submission=None if document is None else SUBMISSION,
        rendering=None if rendered is None else f'{RENDERED_DIR}/{RENDERED_RECORD}',
        rendering_error=rendering_error,
        session=_session(record, record.created, record.ending, timing),
        applied=applied,
    )
    for earlier in (RESULT, SUBMISSION):
        (attempt_dir / earlier).unlink(missing_ok=True)
    shutil.rmtree(attempt_dir / RENDERED_DIR, ignore_errors=True)
    if rendered is not None:
        rounds.publish(attempt_dir / RENDERED_DIR / RENDERED_RECORD, rendered.encode('utf-8'))
    if document is not None:
        rounds.publish(attempt_dir / SUBMISSION, document.encode('utf-8'))
    rounds.write_json(attempt_dir / RESULT, dataclasses.asdict(result))
    return result


def _rendered(repository: pathlib.Path) -> tuple[str | None, str | None]:
    """The run's record as text, or why the record that the run left has no rendering.

    Both are None where the file at the record's path is another asset or none.
    """
    try:
        return render.record(repository), None
    except widget_record.RecordError:
        return None, None
    except rendering.RenderError as e:
        return None, str(e)


def _session(
    record: runner.RunRecord, created: runner.Created, ending: runner.Ending, timing: runner.Timing
) -> rounds.Json:
    """How the run ended, as its stored state and the round's own interrupts say it.

    `errors` counts the model requests that failed, which the agent loop retries. `workspace_not_saved` is the
    reason the last worker recorded where its last push failed, so that the clone lacks the commits the agent
    had not pushed by then.
    """
    return {
        'ending': ending.kind,
        'reason': ending.reason,
        'detail': ending.detail,
        'interrupted_at_deadline': len(record.interrupts) > 0,
        'interrupts': list(record.interrupts),
        'deadline_seconds': int(timing.deadline.total_seconds()),
        'errors': len(record.errors),
        'workspace_not_saved': ending.workspace_not_saved,
        'started': created.created_at,
        'finished': ending.observed_at,
        'trace': f'{rounds.RUN_DIR}/{runner.CONVERSATIONS}',
    }


def _require_model_answered(
    attempt: Attempt,
    attempt_dir: pathlib.Path,
    ending: runner.Ending,
    reply: workbench_pb2.CreateAnalysisResponse | None,
) -> None:
    """Hold every model response of the run to the model the run asked for, in every conversation.

    A response states the model its request named and, where the provider answered with a fallback model, the
    model that answered. A run with one response of a fallback model did not ride the model it asked for, whether
    or not the attempt knows which model that was.

    The model a request names has to be the one the run was to have, where that is known. It is the model the
    attempt stated, whether or not its create reply was seen. For an attempt that stated none it is the model of
    the reply, which the result gives as the run's. An attempt that stated none, with a reply that states none or
    was never seen, holds the requests to no model.

    Raises:
        AttemptError: If a response states no model, was answered by another model than it was asked of, or
            was asked of another model than the run was to have. Also if the run ended with an answer and its
            coordinator's conversation holds no model response, so that nothing was checked.
        rounds.RoundError: If the run's directory holds no conversations as collected.
        conversations.StoredFormError: If a collected entry is not in the form read here.
    """
    if attempt.model_id is not None:
        expected, stated_by = attempt.model_id, 'the attempt stated'
    elif reply is not None and reply.HasField('model_id'):
        expected, stated_by = reply.model_id, 'the create reply states'
    else:
        expected, stated_by = None, ''
    collected = runner.collected_entries(attempt_dir / rounds.RUN_DIR)
    for name, entries in collected.items():
        for entry_id, response in conversations.model_responses(name, entries):
            where = f'{attempt_dir}: the model response in entry {entry_id} of the conversation {name!r}'
            asked = response.get('model')
            answered = response.get('responseModel', asked)
            if not isinstance(asked, str):
                raise AttemptError(f'{where} states no model; the run is collected and was not read')
            if answered != asked:
                raise AttemptError(
                    f'{where} was asked of {asked!r} and answered by {answered!r}, a fallback model, so the run did '
                    'not ride the model it asked for throughout; the run is collected and was not read'
                )
            if expected is not None and asked != expected:
                raise AttemptError(
                    f'{where} was asked of {asked!r}, and {stated_by} the model {expected!r}; the run is collected '
                    'and was not read'
                )
    answered_run = ending.kind == state.Kind.ENDED.value
    if answered_run and not any(
        conversations.model_responses(conversations.COORDINATOR, collected.get(conversations.COORDINATOR, ()))
    ):
        raise AttemptError(
            f"{attempt_dir}: the run ended with an answer, and its coordinator's conversation holds no model "
            'response, so no response was held to a model; the run is collected and was not read'
        )


def _applied(attempt_dir: pathlib.Path, reply: workbench_pb2.CreateAnalysisResponse | None) -> rounds.Json:
    """What the create reply said the deployment applied, for a reply `refusal` accepted or one never seen.

    `model_id` is None for a reply that states no model, and `effort` for one that states no level.

    Raises:
        AttemptError: If the reply states an effort level this build of the contract lacks.
    """
    if reply is None:
        return {'reply_seen': False, 'data_scope': None, 'clinvar_mask_size': None, 'model_id': None, 'effort': None}
    if reply.effort != workbench_pb2.EFFORT_UNSPECIFIED and reply.effort not in _LEVEL_OF:
        raise AttemptError(
            f'{attempt_dir}: the create reply states an effort level numbered {reply.effort}, which this build '
            'of the contract lacks; the run is collected, and a harness built with that level reads it'
        )
    return {
        'reply_seen': True,
        'data_scope': {'families': list(reply.data_scope.family_ids)},
        'clinvar_mask_size': {
            'small_variant_entries': reply.clinvar_mask_size.small_variant_entries,
            'structural_variant_entries': reply.clinvar_mask_size.structural_variant_entries,
        },
        'model_id': reply.model_id if reply.HasField('model_id') else None,
        'effort': _LEVEL_OF.get(reply.effort),
    }
