"""Behaviour tests for the session resolver + servicer guard.

The resolver and the guard — ``require_session`` — are exercised over real
in-process ``grpc.aio`` servers (a real ``ServicerContext``, real metadata, real status codes); the credential-bearing
``session_resolver``/``id_token`` construction only works on GCE and is validated at deploy.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import AsyncIterator
from typing import override

import grpc
import grpc.aio
import protovalidate
import pytest

from themis.clients.auth import session
from themis.clients.auth.tests import fixture_session
from themis.common import authored_status
from themis.rpc import auth_pb2, auth_pb2_grpc
from themis.testing import in_process_grpc
from themis.workbench.models import workbench_pb2


class _ResolveOnly(auth_pb2_grpc.AuthServicer):
    """An auth service serving only ``ResolveSession``, which each stub below implements."""

    @override
    async def GetAccess(
        self, request: auth_pb2.GetAccessRequest, context: grpc.aio.ServicerContext
    ) -> auth_pb2.GetAccessResponse:
        del request
        await context.abort(grpc.StatusCode.UNIMPLEMENTED, 'this stub serves ResolveSession alone')


class _StubAuth(_ResolveOnly):
    """A minimal auth service: resolves ``good`` to a binding, aborts every other token.

    ``abort_code`` selects the failure: ``PERMISSION_DENIED`` models an unresolvable token,
    any other code (e.g. ``UNAVAILABLE``) models a transport/backend failure. ``details`` is what the
    abort says, and ``authored`` whether it carries the mark of a status the servicer wrote itself.
    Left unsaid, a ``PERMISSION_DENIED`` carries the mark and any other code does not, which is how the
    auth service answers an unresolvable token and a stale ACL.
    """

    def __init__(
        self,
        abort_code: grpc.StatusCode = grpc.StatusCode.PERMISSION_DENIED,
        details: str = 'unknown token',
        *,
        authored: bool | None = None,
    ) -> None:
        self._abort_code = abort_code
        self._details = details
        self._authored = abort_code is grpc.StatusCode.PERMISSION_DENIED if authored is None else authored

    @override
    async def ResolveSession(
        self, request: auth_pb2.ResolveTokenRequest, context: grpc.aio.ServicerContext
    ) -> auth_pb2.SessionContext:
        if request.session_token != 'good':
            if self._authored:
                await authored_status.abort(context, self._abort_code, self._details)
            await context.abort(self._abort_code, self._details)
        return auth_pb2.SessionContext(analysis_id='a1', project=auth_pb2.ProjectGrant(id='p1'))


class _GuardServicer(_ResolveOnly):
    """Hosts ``require_session`` so it runs under a real context; returns the resolved binding."""

    def __init__(self, session_resolver: session.SessionResolver) -> None:
        self._session_resolver = session_resolver

    @override
    async def ResolveSession(
        self, request: auth_pb2.ResolveTokenRequest, context: grpc.aio.ServicerContext
    ) -> auth_pb2.SessionContext:
        return await session.require_session(context, self._session_resolver)


@contextlib.asynccontextmanager
async def _serving(servicer: auth_pb2_grpc.AuthServicer) -> AsyncIterator[auth_pb2_grpc.AuthAsyncStub]:
    async with in_process_grpc.serving(
        lambda server: auth_pb2_grpc.add_AuthServicer_to_server(servicer, server)
    ) as channel:
        yield auth_pb2_grpc.AuthStub(channel)


def test_session_resolver_returns_the_binding() -> None:
    async def run() -> auth_pb2.SessionContext:
        async with _serving(_StubAuth()) as stub:
            return await session._session_resolver_over_stub(stub)('good')

    result = asyncio.run(run())
    assert result.project.id == 'p1'
    assert result.analysis_id == 'a1'


@pytest.mark.parametrize('authored', [True, False])
def test_session_resolver_maps_permission_denied_to_unresolved(authored: bool) -> None:
    # The auth service's own denial carries the mark, the platform's refusal of the call none: read alike.
    async def run() -> auth_pb2.SessionContext:
        async with _serving(_StubAuth(authored=authored)) as stub:
            return await session._session_resolver_over_stub(stub)('nope')

    with pytest.raises(session.UnresolvedSessionError):
        asyncio.run(run())


def test_session_resolver_propagates_non_permission_denied() -> None:
    # An auth outage (UNAVAILABLE) must surface loudly, not masquerade as a bad token.
    async def run() -> auth_pb2.SessionContext:
        async with _serving(_StubAuth(grpc.StatusCode.UNAVAILABLE)) as stub:
            return await session._session_resolver_over_stub(stub)('nope')

    with pytest.raises(grpc.aio.AioRpcError) as exc_info:
        asyncio.run(run())
    assert exc_info.value.code() is grpc.StatusCode.UNAVAILABLE


def test_require_session_returns_the_binding() -> None:
    async def run() -> auth_pb2.SessionContext:
        async with _serving(_GuardServicer(fixture_session.resolve_fixture_session)) as stub:
            return await stub.ResolveSession(
                auth_pb2.ResolveTokenRequest(),
                metadata=fixture_session.GOOD_METADATA,
            )

    result = asyncio.run(run())
    assert result.project.id == fixture_session.PROJECT_ID


def test_require_session_missing_token_is_unauthenticated() -> None:
    async def run() -> None:
        async with _serving(_GuardServicer(fixture_session.resolve_fixture_session)) as stub:
            await stub.ResolveSession(auth_pb2.ResolveTokenRequest())

    with pytest.raises(grpc.aio.AioRpcError) as exc_info:
        asyncio.run(run())
    assert exc_info.value.code() is grpc.StatusCode.UNAUTHENTICATED


def test_require_session_unresolvable_token_is_permission_denied() -> None:
    async def run() -> None:
        async with _serving(_GuardServicer(fixture_session.resolve_fixture_session)) as stub:
            await stub.ResolveSession(
                auth_pb2.ResolveTokenRequest(),
                metadata=fixture_session.session_metadata('bad'),
            )

    with pytest.raises(grpc.aio.AioRpcError) as exc_info:
        asyncio.run(run())
    assert exc_info.value.code() is grpc.StatusCode.PERMISSION_DENIED


def test_require_session_passes_an_unavailable_auth_service_on_as_unavailable() -> None:
    failure = _guarded_failure(_StubAuth(grpc.StatusCode.UNAVAILABLE, 'stale ACL'))
    assert failure.code() is grpc.StatusCode.UNAVAILABLE
    assert failure.details() == 'the auth service is unavailable: stale ACL'


def _guarded_failure(auth: _StubAuth) -> grpc.aio.AioRpcError:
    """How a call ends at a servicer whose guard resolves through a real auth stub, against ``auth``."""

    async def run() -> None:
        async with _serving(auth) as auth_stub:
            resolver = session._session_resolver_over_stub(auth_stub)
            async with _serving(_GuardServicer(resolver)) as stub:
                await stub.ResolveSession(
                    auth_pb2.ResolveTokenRequest(), metadata=fixture_session.session_metadata('nope')
                )

    with pytest.raises(grpc.aio.AioRpcError) as exc_info:
        asyncio.run(run())
    return exc_info.value


@pytest.mark.parametrize('authored', [True, False])
def test_require_session_answers_a_denied_resolve_in_its_own_words_and_unmarked(authored: bool) -> None:
    said = "the session's Project is not in the ACL"
    failure = _guarded_failure(_StubAuth(grpc.StatusCode.PERMISSION_DENIED, said, authored=authored))
    assert failure.code() is grpc.StatusCode.PERMISSION_DENIED
    assert failure.details() == 'session token could not be resolved'
    assert not authored_status.authored(failure)


_UNRESOLVED_BY_AUTH = 'the auth service could not resolve the session'


def test_require_session_passes_a_session_record_the_auth_service_cannot_state_on_as_internal() -> None:
    stated = 'the session record of Analysis an_1 is malformed: the record states no data scope'
    failure = _guarded_failure(_StubAuth(grpc.StatusCode.INTERNAL, stated, authored=True))
    assert failure.code() is grpc.StatusCode.INTERNAL
    assert failure.details() == f'{_UNRESOLVED_BY_AUTH}: {stated}'


@pytest.mark.parametrize(
    ('code', 'authored'),
    [
        # As grpc makes one of a channel that broke under the call: it says nothing about the session record.
        pytest.param(grpc.StatusCode.INTERNAL, False, id='internal-without-the-mark'),
        pytest.param(grpc.StatusCode.UNKNOWN, False, id='unknown'),
        pytest.param(grpc.StatusCode.UNKNOWN, True, id='unknown-the-auth-service-wrote'),
        pytest.param(grpc.StatusCode.DEADLINE_EXCEEDED, False, id='deadline-exceeded'),
        pytest.param(grpc.StatusCode.UNAUTHENTICATED, False, id='unauthenticated'),
        pytest.param(grpc.StatusCode.NOT_FOUND, True, id='not-found-the-auth-service-wrote'),
    ],
)
def test_require_session_propagates_a_failed_resolve_with_no_meaning_here(
    code: grpc.StatusCode, authored: bool
) -> None:
    failure = _guarded_failure(_StubAuth(code, 'Received RST_STREAM with error code 2', authored=authored))
    assert failure.code() is grpc.StatusCode.UNKNOWN  # the raise surfaced under no status of the guard's choosing
    assert 'the auth service' not in (failure.details() or '')


@pytest.mark.parametrize(
    ('code', 'authored', 'status'),
    [
        (grpc.StatusCode.UNAVAILABLE, False, (grpc.StatusCode.UNAVAILABLE, 'the auth service is unavailable')),
        (grpc.StatusCode.INTERNAL, True, (grpc.StatusCode.INTERNAL, _UNRESOLVED_BY_AUTH)),
        (grpc.StatusCode.INTERNAL, False, None),
    ],
)
def test_a_failed_resolve_that_says_nothing_is_passed_on_without_details(
    code: grpc.StatusCode, authored: bool, status: tuple[grpc.StatusCode, str] | None
) -> None:
    trailers = grpc.aio.Metadata((authored_status.AUTHORED_METADATA, '1')) if authored else grpc.aio.Metadata()
    assert session.failed_resolve_status(grpc.aio.AioRpcError(code, grpc.aio.Metadata(), trailers)) == status


@pytest.mark.parametrize(
    ('auth_url', 'expected'),
    [
        ('https://auth-abc-uc.a.run.app', 'auth-abc-uc.a.run.app:443'),
        ('https://auth-abc-uc.a.run.app/', 'auth-abc-uc.a.run.app:443'),
        ('http://localhost:50051', 'localhost:50051'),
    ],
)
def test_target_yields_host_port(auth_url: str, expected: str) -> None:
    assert session.grpc_target(auth_url) == expected


def test_session_resolver_from_env_requires_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('THEMIS_AUTH_URL', raising=False)
    with pytest.raises(SystemExit):
        session.session_resolver_from_env()


_BINDING = {'analysis_id': 'a1', 'project': {'id': 'p1'}}
_NO_VALID_MASK = 'no valid ClinVar mask: the ClinVar mask'
_EMPTY_MASK = {'clinvar_mask': {}}
_EMPTY_SCOPE = {'data_scope': {}}
_ENTRY = {'chromosome': 'chr2', 'start': 5200, 'end': 5200}


def _scope(*family_ids: str) -> dict[str, object]:
    return {'data_scope': {'family_ids': list(family_ids)}}


def _mask(**lists: list[dict[str, object]]) -> dict[str, object]:
    return {'clinvar_mask': lists}


def _seeded(binding: dict[str, object]) -> auth_pb2.SessionContext:
    session_resolver = session.fixture_session_resolver_from_json(json.dumps({'tok': binding}), var_name='V')

    async def run() -> auth_pb2.SessionContext:
        return await session_resolver('tok')

    return asyncio.run(run())


def test_fixture_resolver_resolves_a_seeded_bearer() -> None:
    context = _seeded({**_BINDING, **_EMPTY_SCOPE, **_EMPTY_MASK})
    assert context.project.id == 'p1'
    assert context.analysis_id == 'a1'


_A_MASK = auth_pb2.ClinVarMask(
    small_variants=[auth_pb2.ClinVarMask.Interval(chromosome='chr2', start=5200, end=5200)],
    structural_variants=[auth_pb2.ClinVarMask.Interval(chromosome='chr2', start=90000, end=94999)],
)


@pytest.mark.parametrize(
    ('clinvar_mask', 'stated'),
    [
        pytest.param(_EMPTY_MASK, auth_pb2.ClinVarMask(), id='the-empty-mask'),
        pytest.param(
            _mask(small_variants=[], structural_variants=[]), auth_pb2.ClinVarMask(), id='the-empty-mask-as-two-lists'
        ),
        pytest.param(
            _mask(small_variants=[_ENTRY], structural_variants=[{**_ENTRY, 'start': 90000, 'end': 94999}]),
            _A_MASK,
            id='an-entry-in-each-list',
        ),
        pytest.param(
            _mask(smallVariants=[_ENTRY], structuralVariants=[{**_ENTRY, 'start': 90000, 'end': 94999}]),
            _A_MASK,
            id='an-entry-in-each-list-in-camel-case',
        ),
    ],
)
@pytest.mark.parametrize(
    ('data_scope', 'family_ids'),
    [
        pytest.param(_EMPTY_SCOPE, [], id='the-empty-scope'),
        pytest.param(_scope(), [], id='the-empty-scope-as-an-empty-list'),
        pytest.param(_scope('f-2', 'f-1'), ['f-2', 'f-1'], id='two-families'),
    ],
)
def test_fixture_resolver_seeds_a_data_scope_and_a_clinvar_mask_each_empty_or_not(
    clinvar_mask: dict[str, object],
    stated: auth_pb2.ClinVarMask,
    data_scope: dict[str, object],
    family_ids: list[str],
) -> None:
    context = _seeded({**_BINDING, **data_scope, **clinvar_mask})
    assert context.HasField('data_scope')
    assert context.HasField('clinvar_mask')
    assert (list(context.data_scope.family_ids), context.clinvar_mask) == (family_ids, stated)


@pytest.mark.parametrize(
    ('binding', 'refusal'),
    [
        pytest.param({**_BINDING, **_EMPTY_SCOPE}, 'must state its ClinVar mask', id='no-clinvar-mask-stated'),
        pytest.param({**_BINDING, **_EMPTY_MASK}, 'must state its data scope', id='no-data-scope-stated'),
        pytest.param(
            {**_BINDING, **_EMPTY_SCOPE, **_mask(small_variants=[{**_ENTRY, 'start': 5201}])},
            f'{_NO_VALID_MASK} holds a small-variant entry whose start lies after its end',
            id='mask-entry-starting-after-its-end',
        ),
        pytest.param(
            {**_BINDING, **_EMPTY_SCOPE, **_mask(structural_variants=[{**_ENTRY, 'start': 0}])},
            f'{_NO_VALID_MASK} holds a structural-variant entry that starts before base 1',
            id='mask-entry-starting-at-base-0',
        ),
        pytest.param(
            {**_BINDING, **_EMPTY_SCOPE, **_mask(small_variants=[{**_ENTRY, 'chromosome': '2'}])},
            f'{_NO_VALID_MASK} holds a small-variant entry on a chromosome that GRCh38 does not name',
            id='mask-entry-on-an-unprefixed-chromosome',
        ),
        pytest.param(
            {**_BINDING, **_EMPTY_SCOPE, **_mask(small_variants=[_ENTRY] * 257)},
            f'{_NO_VALID_MASK} lists more than 256 small-variant entries',
            id='mask-list-over-its-bound',
        ),
        pytest.param(
            {**_BINDING, **_EMPTY_SCOPE, **_mask(positions=[_ENTRY])},
            'has no field named "positions"',
            id='mask-with-an-unknown-list',
        ),
        pytest.param(
            {**_BINDING, **_EMPTY_MASK, **_scope('f-1', 'f/2')},
            'no valid data scope: the data scope holds an id that is not path-safe',
            id='family-id-not-path-safe',
        ),
        pytest.param(
            {**_BINDING, **_EMPTY_MASK, **_scope('f-1', 'f-1')},
            'no valid data scope: the data scope lists a family twice',
            id='repeated-family-id',
        ),
        pytest.param(
            {**_BINDING, **_EMPTY_MASK, **_scope('f-1', '\ud800')},
            'Unpaired surrogate',
            id='lone-surrogate-family-id',
        ),
    ],
)
def test_fixture_resolver_refuses_a_binding_the_auth_service_could_not_answer(
    binding: dict[str, object], refusal: str
) -> None:
    with pytest.raises(SystemExit, match=rf'V binding .*{re.escape(refusal)}'):
        session.fixture_session_resolver_from_json(json.dumps({'tok': binding}), var_name='V')


def _is_a_valid_clinvar_mask(mask: auth_pb2.ClinVarMask) -> bool:
    try:
        session.validate_clinvar_mask(mask)
    except ValueError:
        return False
    return True


def _a_create_request_may_state_the_mask(mask: auth_pb2.ClinVarMask) -> bool:
    request = workbench_pb2.CreateAnalysisRequest(
        project_id='validation',
        inputs=workbench_pb2.AnalysisInputs(free_form=workbench_pb2.FreeFormInputs(prompt='Summarise the cohort.')),
    )
    # The two contracts declare the mask apart; the bytes of one parse as the other.
    request.clinvar_mask.ParseFromString(mask.SerializeToString())
    return not protovalidate.collect_violations(request)


def _entries(chromosome: str, start: int, end: int, *, count: int = 1) -> list[auth_pb2.ClinVarMask.Interval]:
    return [auth_pb2.ClinVarMask.Interval(chromosome=chromosome, start=start, end=end)] * count


@pytest.mark.parametrize('mask_list', ['small_variants', 'structural_variants'])
@pytest.mark.parametrize(
    ('entries', 'valid'),
    [
        pytest.param([], True, id='no-entry'),
        pytest.param(_entries('chr2', 5200, 5200), True, id='one-base'),
        pytest.param(_entries('chr2', 5310, 5312), True, id='three-bases'),
        pytest.param(_entries('chr1', 1, 1), True, id='the-first-base'),
        pytest.param(_entries('chr22', 5200, 5200), True, id='chr22'),
        pytest.param(_entries('chrX', 5200, 5200), True, id='chrX'),
        pytest.param(_entries('chrY', 5200, 5200), True, id='chrY'),
        pytest.param(_entries('chrM', 5200, 5200), True, id='chrM'),
        pytest.param(_entries('chr2', 1, 2**32 - 1), True, id='an-end-beyond-every-chromosome'),
        pytest.param(_entries('chr2', 5200, 5200, count=256), True, id='256-entries'),
        pytest.param(_entries('chr2', 5200, 5200, count=257), False, id='257-entries'),
        pytest.param(_entries('chr2', 0, 5200), False, id='a-start-of-0'),
        pytest.param(_entries('chr2', 0, 0), False, id='an-entry-at-base-0'),
        pytest.param(_entries('chr2', 5201, 5200), False, id='a-start-after-its-end'),
        pytest.param(_entries('', 5200, 5200), False, id='no-chromosome'),
        pytest.param(_entries('2', 5200, 5200), False, id='no-chr-prefix'),
        pytest.param(_entries('chr0', 5200, 5200), False, id='chr0'),
        pytest.param(_entries('chr02', 5200, 5200), False, id='a-padded-number'),
        pytest.param(_entries('chr23', 5200, 5200), False, id='chr23'),
        pytest.param(_entries('chrx', 5200, 5200), False, id='lower-case-x'),
        pytest.param(_entries('chrMT', 5200, 5200), False, id='chrMT'),
        pytest.param(_entries('chr2\n', 5200, 5200), False, id='a-trailing-newline'),
        pytest.param(_entries('chr2 ', 5200, 5200), False, id='a-trailing-space'),
        pytest.param(
            [*_entries('chr2', 5200, 5200), *_entries('chr2', 5201, 5200)], False, id='one-bad-entry-among-good'
        ),
    ],
)
def test_a_clinvar_mask_is_valid_exactly_when_the_python_rule_runtime_lets_a_create_request_state_it(
    mask_list: str, entries: list[auth_pb2.ClinVarMask.Interval], valid: bool
) -> None:
    mask = auth_pb2.ClinVarMask(**{mask_list: entries})
    assert _a_create_request_may_state_the_mask(mask) is valid
    assert _is_a_valid_clinvar_mask(mask) is valid


@pytest.mark.parametrize(
    'entries', [_entries('chr2', 5200777, 5200776), _entries('chr2', 0, 5200777), _entries('chr23', 5200777, 5200777)]
)
def test_a_refused_clinvar_mask_is_named_without_quoting_an_entry(entries: list[auth_pb2.ClinVarMask.Interval]) -> None:
    with pytest.raises(ValueError, match='the ClinVar mask') as refused:
        session.validate_clinvar_mask(auth_pb2.ClinVarMask(small_variants=entries))
    assert '5200777' not in str(refused.value)
    assert 'chr2' not in str(refused.value)


def _is_a_valid_data_scope(family_ids: list[str]) -> bool:
    try:
        session.validate_data_scope(family_ids)
    except ValueError:
        return False
    return True


def _a_create_request_may_state(family_ids: list[str]) -> bool:
    request = workbench_pb2.CreateAnalysisRequest(
        project_id='validation',
        inputs=workbench_pb2.AnalysisInputs(free_form=workbench_pb2.FreeFormInputs(prompt='Summarise the cohort.')),
    )
    request.data_scope.SetInParent()
    request.data_scope.family_ids.extend(family_ids)
    return not protovalidate.collect_violations(request)


@pytest.mark.parametrize(
    ('family_ids', 'valid'),
    [
        pytest.param(['7'], True, id='a-digit'),
        pytest.param(['f-7'], True, id='letters-digits-hyphen'),
        pytest.param(['F_7'], True, id='upper-case-and-underscore'),
        pytest.param(['-'], True, id='a-hyphen-alone'),
        pytest.param(['_'], True, id='an-underscore-alone'),
        pytest.param(['f' * 64], True, id='64-characters'),
        pytest.param(['f-2', 'f-1'], True, id='two-families'),
        pytest.param([], True, id='no-family'),
        pytest.param([''], False, id='an-empty-id'),
        pytest.param(['f' * 65], False, id='65-characters'),
        pytest.param(['f 7'], False, id='a-space'),
        pytest.param([' '], False, id='a-space-alone'),
        pytest.param(['f-7\n'], False, id='a-trailing-newline'),
        pytest.param(['f\x007'], False, id='a-control-character'),
        pytest.param(['f/7'], False, id='a-slash'),
        pytest.param(['f.7'], False, id='a-dot'),
        pytest.param(['..'], False, id='dots-alone'),
        pytest.param(['f\u00e97'], False, id='a-non-ascii-letter'),
        pytest.param(['f\uff17'], False, id='a-non-ascii-digit'),
        pytest.param(['f-1', 'f 2'], False, id='one-bad-id-among-good'),
        pytest.param(['f-1', 'f-1'], False, id='a-family-twice'),
        pytest.param(['f-1', 'f-2', 'f-1'], False, id='a-family-twice-apart'),
    ],
)
def test_a_data_scope_is_valid_exactly_when_the_python_rule_runtime_lets_a_create_request_state_it(
    family_ids: list[str], valid: bool
) -> None:
    assert _a_create_request_may_state(family_ids) is valid
    assert _is_a_valid_data_scope(family_ids) is valid


def test_a_data_scope_past_a_create_request_s_bound_on_its_length_is_valid_all_the_same() -> None:
    family_ids = [f'f-{index}' for index in range(257)]
    assert not _a_create_request_may_state(family_ids)
    assert _is_a_valid_data_scope(family_ids)


@pytest.mark.parametrize('family_ids', [['fam-9', None], ['fam-9', 7], [['fam-9']], ['fam-9', 'fam-9']])
def test_a_refused_data_scope_is_named_without_quoting_an_id(family_ids: list[object]) -> None:
    with pytest.raises(ValueError, match='the data scope') as refused:
        session.validate_data_scope(family_ids)
    assert 'fam-9' not in str(refused.value)


def test_fixture_resolver_unknown_bearer_is_unresolved() -> None:
    session_resolver = session.fixture_session_resolver_from_json('{}', var_name='V')

    async def run() -> auth_pb2.SessionContext:
        return await session_resolver('nope')

    with pytest.raises(session.UnresolvedSessionError):
        asyncio.run(run())
