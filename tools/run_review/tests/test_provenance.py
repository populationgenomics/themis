"""What a run was made of, read from its session's builds and its conversations' stored settings."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import pytest
from google.protobuf import timestamp_pb2

from themis.workbench.models import workbench_pb2
from themis.workbench.rpc import workbench_pb2 as workbench_rpc_pb2
from tools.run_review.run import conversations, provenance

_Build = workbench_rpc_pb2.StoredSessionState.Build
# 2026-10-05T09:00:00Z.
_NINE = timestamp_pb2.Timestamp(seconds=1_791_190_800)


def _build(
    image_commit: str = 'commit-a',
    *,
    since: timestamp_pb2.Timestamp | None = _NINE,
    library_version: str = '1.8.0',
    skills: Mapping[str, str] | None = None,
) -> workbench_rpc_pb2.StoredSessionState.Build:
    held = {'svcv4-classification': 'digest-a'} if skills is None else skills
    return _Build(
        since=since,
        image_commit=image_commit,
        library_version=library_version,
        skills=[_Build.Skill(name=name, digest=digest) for name, digest in held.items()],
    )


def _conversation(
    settings: dict[str, object] | None,
    *,
    thread_id: str | None = None,
    entries: int = 1,
    builds: Sequence[workbench_rpc_pb2.StoredSessionState.Build] = (_build(),),
) -> conversations.Conversation:
    return conversations.Conversation(
        thread_id=thread_id,
        records=(),
        entries=tuple({'id': number, 'kind': 'pi.user'} for number in range(1, entries + 1)),
        cursor=entries or None,
        settings=settings,
        live_state={},
        submissions=(),
        thread_ids=(),
        session=workbench_rpc_pb2.StoredSessionState(builds=builds),
        agent_turn=None,
    )


def _settings(model_id: str, effort: str) -> dict[str, object]:
    return {'model': {'provider': 'anthropic', 'modelId': model_id}, 'thinkingLevel': effort, 'cwd': '/workspace'}


def test_each_conversation_s_model_and_effort_are_read_the_coordinator_s_first() -> None:
    read = provenance.read(
        _conversation(_settings('model-a', 'high')), [_conversation(_settings('model-a', 'low'), thread_id='7')]
    )
    assert read.conversations == (
        provenance.Settings(conversation='coordinator', provider='anthropic', model_id='model-a', effort='high'),
        provenance.Settings(conversation='7', provider='anthropic', model_id='model-a', effort='low'),
    )


def test_a_run_that_failed_before_it_had_a_conversation_has_no_settings_to_record() -> None:
    assert provenance.read(_conversation(None, entries=0, builds=()), []) == provenance.Provenance((), ())


def test_a_run_that_failed_before_it_had_a_conversation_records_the_build_of_a_loop_that_opened_its_session() -> None:
    read = provenance.read(_conversation(None, entries=0, builds=[_build('commit-a')]), [])
    assert (read.conversations, [build.image_commit for build in read.builds]) == ((), ['commit-a'])


def test_the_builds_that_wrote_the_session_are_read_oldest_first_each_with_the_time_it_applied_from() -> None:
    builds = [
        _build('commit-a', since=timestamp_pb2.Timestamp(seconds=1_791_190_800), skills={'svcv4': 'digest-a'}),
        _build(
            'commit-b',
            since=timestamp_pb2.Timestamp(seconds=1_791_192_600),
            library_version='1.9.0',
            skills={'literature': 'digest-l', 'svcv4': 'digest-b'},
        ),
    ]
    assert provenance.read(_conversation(_settings('model-a', 'high'), builds=builds), []).builds == (
        provenance.Build(
            since='2026-10-05T09:00:00+00:00',
            image_commit='commit-a',
            library_version='1.8.0',
            skills=(provenance.Skill('svcv4', 'digest-a'),),
        ),
        provenance.Build(
            since='2026-10-05T09:30:00+00:00',
            image_commit='commit-b',
            library_version='1.9.0',
            skills=(provenance.Skill('literature', 'digest-l'), provenance.Skill('svcv4', 'digest-b')),
        ),
    )


def test_the_builds_are_those_of_the_conversation_read_last() -> None:
    """A deploy landed between the two reads, and the later reply holds the build of the worker it started."""
    coordinator = _conversation(_settings('model-a', 'high'), builds=[_build('commit-a')])
    reviewer = _conversation(
        _settings('model-a', 'high'), thread_id='7', builds=[_build('commit-a'), _build('commit-b')]
    )
    read = provenance.read(coordinator, [reviewer])
    assert [build.image_commit for build in read.builds] == ['commit-a', 'commit-b']


def test_a_run_with_a_conversation_and_no_build_is_refused() -> None:
    with pytest.raises(provenance.ProvenanceError, match='has a conversation, and no build is recorded'):
        provenance.read(_conversation(_settings('model-a', 'high'), builds=()), [])


@pytest.mark.parametrize(
    ('build', 'reason'),
    [
        (_build(since=None), 'states no time it applied from, no image commit or no library version'),
        (_build(''), 'states no time it applied from, no image commit or no library version'),
        (_build(library_version=''), 'states no time it applied from, no image commit or no library version'),
        (_build(skills={'svcv4': ''}), 'a skill of a build states no name or no digest'),
    ],
    ids=['no time', 'no image commit', 'no library version', 'a skill without its digest'],
)
def test_a_build_that_lacks_what_a_comparison_needs_is_refused(
    build: workbench_rpc_pb2.StoredSessionState.Build, reason: str
) -> None:
    with pytest.raises(provenance.ProvenanceError, match=reason):
        provenance.read(_conversation(_settings('model-a', 'high'), builds=[build]), [])


def test_a_conversation_with_entries_and_no_settings_is_refused() -> None:
    with pytest.raises(provenance.ProvenanceError, match='coordinator has no stored settings'):
        provenance.read(_conversation(None), [])


@pytest.mark.parametrize(
    'settings',
    [
        {'thinkingLevel': 'high'},
        {'model': 'model-a', 'thinkingLevel': 'high'},
        {'model': {'provider': 'anthropic'}, 'thinkingLevel': 'high'},
        {'model': {'provider': 'anthropic', 'modelId': 'model-a'}},
    ],
    ids=['no model', 'a model that is no object', 'a model without its id', 'no effort level'],
)
def test_settings_that_state_no_model_or_no_effort_level_are_refused(settings: dict[str, object]) -> None:
    with pytest.raises(provenance.ProvenanceError, match='state no model with its provider, or no effort level'):
        provenance.read(_conversation(_settings('model-a', 'high')), [_conversation(settings, thread_id='7')])


def test_a_conversation_that_asks_for_another_model_than_the_create_reply_stated_is_a_disagreement() -> None:
    read = provenance.read(
        _conversation(_settings('model-a', 'high')), [_conversation(_settings('model-b', 'high'), thread_id='7')]
    )
    reply = workbench_pb2.CreateAnalysisResponse(id='an_1', model_id='model-a')
    assert provenance.disagreement(read, reply) == (
        "the create reply states the model 'model-a', and 7 asks for 'model-b'"
    )


@pytest.mark.parametrize(
    'reply',
    [workbench_pb2.CreateAnalysisResponse(id='an_1', model_id='model-a'), workbench_pb2.CreateAnalysisResponse(), None],
    ids=['the same model', 'a reply that states no model', 'a reply never seen'],
)
def test_no_disagreement_is_reported_without_a_stated_model_that_differs(
    reply: workbench_pb2.CreateAnalysisResponse | None,
) -> None:
    read = provenance.read(_conversation(_settings('model-a', 'high')), [])
    assert provenance.disagreement(read, reply) is None
