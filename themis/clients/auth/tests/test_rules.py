"""Admission derived from the contract, off compiled descriptors and nothing else."""

from __future__ import annotations

import pytest
from google.protobuf import descriptor_pb2, descriptor_pool

from themis.clients.auth import context as auth_context
from themis.clients.auth import rules
from themis.rpc import (
    auth_pb2,
    literature_pb2,
    sandbox_options_pb2,
    session_store_pb2,
    sheaf_pb2,
    spliceai2_model_pb2,
)

_PROJECT = 'x'
_WEB = rules.account_email('themis-web', _PROJECT)
_JOB = rules.account_email('themis-sandbox-job', _PROJECT)
_CLU = rules.account_email('themis-clu', _PROJECT)
_EVIDENCE = rules.account_email('themis-evidence', _PROJECT)
_DISPATCHER = rules.account_email('themis-dispatcher', _PROJECT)
_SESSION = auth_pb2.SessionContext(analysis_id='a', project=auth_pb2.ProjectGrant(id='p'))
_LITERATURE = literature_pb2.DESCRIPTOR.services_by_name['Literature']
_SHEAF = sheaf_pb2.DESCRIPTOR.services_by_name['Sheaf']
_SPLICEAI2_MODEL = spliceai2_model_pb2.DESCRIPTOR.services_by_name['SpliceAi2Model']
_SESSION_STORE = session_store_pb2.DESCRIPTOR.services_by_name['SessionStore']

_SELF = sandbox_options_pb2.CALLING_AS_SELF
_AGENT_SESSION = sandbox_options_pb2.CALLING_AS_AGENT_SESSION
_WORKER_SESSION = sandbox_options_pb2.CALLING_AS_WORKER_SESSION


def _rule(service: object, method: str) -> rules.Rule:
    return rules.rule_for(service.methods_by_name[method])  # pyright: ignore[reportAttributeAccessIssue]


def _auth(
    caller: str, calling_as: sandbox_options_pb2.CallingAs, session: auth_pb2.SessionContext | None
) -> auth_context.AuthContext:
    return auth_context.AuthContext(caller=caller, calling_as=calling_as, session=session)


def test_the_same_account_id_in_another_project_is_not_the_principal() -> None:
    other = _auth(rules.account_email('themis-web', 'y'), _SELF, None)
    assert not _rule(_LITERATURE, 'DescribePaper').admits(other, project=_PROJECT)


def test_the_deny_rule_admits_nobody_but_the_developer() -> None:
    for auth in (_auth(_WEB, _SELF, _SESSION), _auth(_JOB, _AGENT_SESSION, _SESSION)):
        assert not rules.DENY.admits(auth, project=_PROJECT)
    assert rules.DENY.admits(_auth(_CLU, _SELF, None), project=_PROJECT)


def test_the_developer_identity_is_admitted_on_every_rpc_without_being_named() -> None:
    # CLU exists to exercise a deployed system by hand; the contract names it nowhere and the rule admits it
    # everywhere. Its claim rules still hold: a session it claims is resolved, and the wrong claim is not it.
    for service, method in (
        (_LITERATURE, 'Validate'),
        (_SHEAF, 'FetchPack'),
        (_LITERATURE, 'MaybeIngestPapers'),
    ):
        rule = _rule(service, method)
        assert rules.Principal('themis-clu', _SELF) not in rule.principals
        assert rule.admits(_auth(_CLU, _SELF, None), project=_PROJECT), method
        assert rule.admits(_auth(_CLU, _SELF, _SESSION), project=_PROJECT), method
        assert not rule.admits(_auth(_CLU, _AGENT_SESSION, _SESSION), project=_PROJECT), method


def test_every_member_names_an_account_and_a_claim() -> None:
    named = rules.principals()
    assert named  # the enum has named members
    assert all(p.account_id and p.calling_as != sandbox_options_pb2.CALLING_AS_UNSPECIFIED for p in named.values())
    assert sandbox_options_pb2.CALLER_UNSPECIFIED not in named


def test_the_job_account_never_calling_as_itself_and_is_named() -> None:
    assert rules.is_named(_JOB, project=_PROJECT)
    assert not rules.calling_as_self(_JOB, project=_PROJECT)
    assert rules.calling_as_self(_WEB, project=_PROJECT)
    assert not rules.is_named(rules.account_email('themis-nobody', _PROJECT), project=_PROJECT)


def test_the_evidence_account_calls_as_itself() -> None:
    assert rules.is_named(_EVIDENCE, project=_PROJECT)
    assert rules.calling_as_self(_EVIDENCE, project=_PROJECT)


@pytest.mark.parametrize('method', ['Validate', 'DescribePaper'])
def test_the_evidence_account_is_admitted_to_no_rpc_that_does_not_name_it(method: str) -> None:
    assert not _rule(_LITERATURE, method).admits(_auth(_EVIDENCE, _SELF, None), project=_PROJECT)


def test_an_rpc_naming_the_evidence_service_admits_it_without_a_session() -> None:
    assert _rule(_SPLICEAI2_MODEL, 'ScoreVariant').admits(_auth(_EVIDENCE, _SELF, None), project=_PROJECT)


@pytest.mark.parametrize(
    'auth',
    [
        _auth(_WEB, _SELF, None),
        _auth(_JOB, _AGENT_SESSION, _SESSION),
        _auth(_EVIDENCE, _AGENT_SESSION, _SESSION),
    ],
    ids=['the-web-tier', 'the-agent', 'the-evidence-account-claiming-an-agent-session'],
)
def test_an_rpc_naming_only_the_evidence_service_admits_no_other_principal(auth: auth_context.AuthContext) -> None:
    assert not _rule(_SPLICEAI2_MODEL, 'ScoreVariant').admits(auth, project=_PROJECT)


def test_the_dispatcher_account_calls_as_itself() -> None:
    assert rules.is_named(_DISPATCHER, project=_PROJECT)
    assert rules.calling_as_self(_DISPATCHER, project=_PROJECT)


def test_the_wake_decision_admits_the_dispatcher_with_a_session_in_its_self_claim() -> None:
    assert _rule(_SESSION_STORE, 'DecideWake').admits(_auth(_DISPATCHER, _SELF, _SESSION), project=_PROJECT)


def test_the_list_of_waiting_sessions_admits_the_dispatcher_without_a_session() -> None:
    assert _rule(_SESSION_STORE, 'ListWaitingSessions').admits(_auth(_DISPATCHER, _SELF, None), project=_PROJECT)


@pytest.mark.parametrize(
    'method', ['Commit', 'ReadRecord', 'ReadInbound', 'TakeLease', 'AppendInbound', 'FindInbound', 'ReadTranscript']
)
def test_the_dispatcher_is_admitted_to_no_rpc_that_reads_or_writes_a_session(method: str) -> None:
    assert not _rule(_SESSION_STORE, method).admits(_auth(_DISPATCHER, _SELF, _SESSION), project=_PROJECT)


@pytest.mark.parametrize('method', ['AppendInbound', 'FindInbound', 'ReadTranscript'])
def test_the_web_tiers_session_store_rpcs_admit_it(method: str) -> None:
    assert _rule(_SESSION_STORE, method).admits(_auth(_WEB, _SELF, _SESSION), project=_PROJECT)


@pytest.mark.parametrize('method', ['Commit', 'AckInbound', 'TakeLease', 'ReleaseLease', 'DecideWake'])
def test_the_web_tier_is_admitted_to_no_rpc_of_the_writer_or_the_dispatcher(method: str) -> None:
    assert not _rule(_SESSION_STORE, method).admits(_auth(_WEB, _SELF, _SESSION), project=_PROJECT)


def test_a_commit_admits_the_worker_with_a_session_that_resolved() -> None:
    assert _rule(_SESSION_STORE, 'Commit').admits(_auth(_JOB, _WORKER_SESSION, _SESSION), project=_PROJECT)


def test_a_commit_does_not_admit_the_worker_when_its_session_did_not_resolve() -> None:
    assert not _rule(_SESSION_STORE, 'Commit').admits(_auth(_JOB, _WORKER_SESSION, None), project=_PROJECT)


@pytest.mark.parametrize('method', [method.name for method in _SESSION_STORE.methods])
def test_no_session_store_rpc_admits_the_agent(method: str) -> None:
    # A guest that could write the transcript could rewrite what the model is shown as its own history.
    assert not _rule(_SESSION_STORE, method).admits(_auth(_JOB, _AGENT_SESSION, _SESSION), project=_PROJECT)


def test_admitting_the_unspecified_member_is_refused() -> None:
    # Built by hand: no committed contract names CALLER_UNSPECIFIED, and this check is what keeps it so.
    pool = descriptor_pool.DescriptorPool()
    for dependency in (descriptor_pb2.DESCRIPTOR, sandbox_options_pb2.DESCRIPTOR):
        proto = descriptor_pb2.FileDescriptorProto()
        dependency.CopyToProto(proto)
        pool.Add(proto)
    file = descriptor_pb2.FileDescriptorProto(
        name='t/bad.proto', package='t.bad', syntax='proto3', dependency=[sandbox_options_pb2.DESCRIPTOR.name]
    )
    file.message_type.add(name='E')
    method = file.service.add(name='S').method.add(name='Call', input_type='.t.bad.E', output_type='.t.bad.E')
    method.options.Extensions[sandbox_options_pb2.admits_caller].append(  # pyright: ignore[reportArgumentType]
        sandbox_options_pb2.CALLER_UNSPECIFIED
    )
    pool.Add(file)
    with pytest.raises(ValueError, match='CALLER_UNSPECIFIED'):
        rules.rule_for(pool.FindMethodByName('t.bad.S.Call'))


@pytest.mark.parametrize('name', sorted(rules.UNGATED_METHODS))
def test_an_ungated_rpc_is_declared_and_names_no_caller(name: str) -> None:
    # Passing it through has to be the only admission it gets: a caller its contract named would read as gated.
    assert rules.rule_for(descriptor_pool.Default().FindMethodByName(name)) == rules.DENY


def test_a_path_is_ungated_only_for_an_ungated_rpc() -> None:
    assert rules.is_ungated('/themis.rpc.auth.Auth/ResolveSession')
    assert not rules.is_ungated('/themis.rpc.auth.Auth/GetAccess')


@pytest.mark.parametrize(
    'path',
    [
        '/themis.rpc.auth.Auth.ResolveSession',
        '//themis.rpc.auth.Auth/ResolveSession/',
        'themis.rpc.auth.Auth/ResolveSession',
    ],
)
def test_only_the_exact_path_of_an_ungated_rpc_is_ungated(path: str) -> None:
    assert not rules.is_ungated(path)
