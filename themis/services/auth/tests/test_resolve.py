"""``ResolveSession`` over an in-process server as deployed: ungated, and answering from the current ACL."""

from __future__ import annotations

import asyncio
import dataclasses
import logging

import grpc
import grpc.aio
import pytest

from themis.clients.auth import claim as claim_mod
from themis.clients.auth import session as session_mod
from themis.common import authored_status
from themis.rpc import auth_pb2
from themis.services.auth import backend as auth_backend
from themis.services.auth import servicer as servicer_mod
from themis.services.auth.tests import harness
from themis.testing import auth as auth_fixture

_ASD = auth_pb2.ProjectGrant(id='asd')


async def _resolve(served: harness.Served, token: str) -> auth_pb2.SessionContext:
    # No credential at all: the gate passes this rpc through, as admission is derived through it.
    return await served.stub.ResolveSession(auth_pb2.ResolveTokenRequest(session_token=token))


async def _code(served: harness.Served, token: str) -> grpc.StatusCode:
    try:
        await _resolve(served, token)
    except grpc.aio.AioRpcError as e:
        return e.code()
    return grpc.StatusCode.OK


def _acl_with(**projects: object) -> bytes:
    return harness.acl_version({**harness.ACL, 'projects': projects})


def _resolved(stored: auth_backend.StoredSession) -> auth_pb2.SessionContext:
    async def run() -> auth_pb2.SessionContext:
        async with harness.serving(stored) as served:
            return await _resolve(served, harness.TOKEN)

    return asyncio.run(run())


def test_a_token_resolves_to_its_analysis_and_its_project_s_grant() -> None:
    context = _resolved(harness.PLAIN)
    assert (context.analysis_id, context.project) == (harness.ANALYSIS_ID, _ASD)


_A_MASK = auth_pb2.ClinVarMask(
    small_variants=[
        auth_pb2.ClinVarMask.Interval(chromosome='chr2', start=5200, end=5200),
        auth_pb2.ClinVarMask.Interval(chromosome='chr2', start=5310, end=5312),
    ],
    structural_variants=[auth_pb2.ClinVarMask.Interval(chromosome='chr2', start=90000, end=94999)],
)
_MASKS = pytest.mark.parametrize('clinvar_mask', [auth_pb2.ClinVarMask(), _A_MASK], ids=['the empty mask', 'a mask'])


@pytest.mark.parametrize('scope_family_ids', [(), ('f-1',)])
def test_a_session_with_the_empty_mask_states_a_mask_and_lists_no_entry(scope_family_ids: tuple[str, ...]) -> None:
    context = _resolved(
        dataclasses.replace(harness.PLAIN, scope_family_ids=scope_family_ids, clinvar_mask=auth_pb2.ClinVarMask())
    )
    # Stated and empty, which a service serves; a context that carried no mask would be refused.
    assert context.HasField('clinvar_mask')
    assert context.clinvar_mask == auth_pb2.ClinVarMask()


@pytest.mark.parametrize('scope_family_ids', [(), ('f-1',)])
def test_a_session_s_clinvar_mask_lists_its_entries_as_stored(scope_family_ids: tuple[str, ...]) -> None:
    context = _resolved(dataclasses.replace(harness.PLAIN, scope_family_ids=scope_family_ids, clinvar_mask=_A_MASK))
    assert context.HasField('clinvar_mask')
    assert context.clinvar_mask == _A_MASK


@_MASKS
def test_a_session_with_the_empty_scope_states_a_scope_and_lists_no_family(clinvar_mask: auth_pb2.ClinVarMask) -> None:
    context = _resolved(dataclasses.replace(harness.PLAIN, clinvar_mask=clinvar_mask, scope_family_ids=()))
    # Stated and empty, which a service serves; a context that carried no scope would be refused.
    assert context.HasField('data_scope')
    assert not context.data_scope.family_ids


@_MASKS
@pytest.mark.parametrize('scope_family_ids', [('f-1',), ('f-2', 'f-1', 'f-3')])
def test_a_session_s_data_scope_lists_its_families_as_stored(
    scope_family_ids: tuple[str, ...], clinvar_mask: auth_pb2.ClinVarMask
) -> None:
    context = _resolved(
        dataclasses.replace(harness.PLAIN, clinvar_mask=clinvar_mask, scope_family_ids=scope_family_ids)
    )
    assert context.HasField('data_scope')
    assert tuple(context.data_scope.family_ids) == scope_family_ids


def test_the_gate_s_in_process_resolver_states_the_data_scope_and_the_clinvar_mask_as_the_rpc_does() -> None:
    stored = dataclasses.replace(harness.PLAIN, clinvar_mask=_A_MASK, scope_family_ids=('f-1',))

    async def run() -> list[auth_pb2.SessionContext]:
        async with harness.serving(stored) as served:
            resolver = servicer_mod.in_process_session_resolver(
                servicer_mod.Servicer(served.backend, served.acl, operator=harness.OPERATOR)
            )
            return [await resolver(harness.TOKEN), await _resolve(served, harness.TOKEN)]

    in_process, over_the_wire = asyncio.run(run())
    assert in_process == over_the_wire
    assert in_process.clinvar_mask == _A_MASK
    assert list(in_process.data_scope.family_ids) == ['f-1']


_FAULT = 'the record states no data scope'


def _malformed_failures() -> tuple[grpc.aio.AioRpcError, grpc.aio.AioRpcError]:
    """How a resolve of a malformed session record ends: over the rpc, and at the gate of another rpc."""
    malformed = auth_backend.MalformedSessionError(harness.ANALYSIS_ID, _FAULT)

    async def failure(call: grpc.aio.UnaryUnaryCall) -> grpc.aio.AioRpcError:
        with pytest.raises(grpc.aio.AioRpcError) as failed:
            await call
        return failed.value

    async def run() -> tuple[grpc.aio.AioRpcError, grpc.aio.AioRpcError]:
        async with harness.serving(malformed) as served:
            over_the_rpc = served.stub.ResolveSession(auth_pb2.ResolveTokenRequest(session_token=harness.TOKEN))
            # The gate resolves the session this claim carries before GetAccess runs.
            through_the_gate = served.stub.GetAccess(
                auth_pb2.GetAccessRequest(email=harness.JOHN),
                metadata=claim_mod.pairs(auth_fixture.WEB_WITH_SESSION),
            )
            return await failure(over_the_rpc), await failure(through_the_gate)

    return asyncio.run(run())


def test_a_malformed_session_record_is_internal_whether_resolved_by_the_rpc_or_by_the_gate() -> None:
    over_the_rpc, through_the_gate = _malformed_failures()
    assert over_the_rpc.code() is through_the_gate.code() is grpc.StatusCode.INTERNAL
    details = over_the_rpc.details()
    assert details == through_the_gate.details()
    assert details is not None
    assert harness.ANALYSIS_ID in details
    assert _FAULT in details


def test_resolve_session_marks_its_internal_as_its_own_so_a_resolver_can_tell_it_from_the_transport_s() -> None:
    over_the_rpc, _ = _malformed_failures()
    assert authored_status.authored(over_the_rpc)
    # What a data-plane service's resolver makes of that answer.
    status = session_mod.failed_resolve_status(over_the_rpc)
    assert status is not None
    code, details = status
    assert code is grpc.StatusCode.INTERNAL
    assert details.endswith(f'the session record of Analysis {harness.ANALYSIS_ID} is malformed: {_FAULT}')


def test_a_malformed_session_record_is_logged_once_per_resolve_as_an_error(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR, logger=servicer_mod.__name__):
        _malformed_failures()
    logged = [record for record in caplog.records if record.name == servicer_mod.__name__]
    assert [record.levelno for record in logged] == [logging.ERROR, logging.ERROR]  # the rpc, then the gate
    for record in logged:
        assert harness.ANALYSIS_ID in record.getMessage()
        assert _FAULT in record.getMessage()


def test_an_unknown_token_is_permission_denied() -> None:
    async def run() -> grpc.StatusCode:
        async with harness.serving() as served:
            return await _code(served, 'nope')

    assert asyncio.run(run()) is grpc.StatusCode.PERMISSION_DENIED


def test_resolve_session_marks_both_of_its_denials_as_its_own() -> None:
    # The platform refuses a caller without the invoker grant under the same code, and that refusal has no mark.
    async def denial(served: harness.Served, token: str) -> grpc.aio.AioRpcError:
        with pytest.raises(grpc.aio.AioRpcError) as denied:
            await _resolve(served, token)
        return denied.value

    async def run() -> tuple[grpc.aio.AioRpcError, grpc.aio.AioRpcError]:
        async with harness.serving() as served:
            unknown = await denial(served, 'nope')
            served.backend.acl = _acl_with(epi=harness.ACL['projects']['epi'])  # pyright: ignore[reportIndexIssue]
            await served.acl.refresh()
            return unknown, await denial(served, harness.TOKEN)

    unknown, project_gone = asyncio.run(run())
    assert (unknown.code(), unknown.details()) == (
        grpc.StatusCode.PERMISSION_DENIED,
        'session token could not be resolved',
    )
    assert (project_gone.code(), project_gone.details()) == (
        grpc.StatusCode.PERMISSION_DENIED,
        "the session's Project is not in the ACL",
    )
    assert authored_status.authored(unknown)
    assert authored_status.authored(project_gone)


def test_a_token_whose_project_left_the_acl_stops_resolving_at_the_next_refresh() -> None:
    async def run() -> list[grpc.StatusCode]:
        async with harness.serving() as served:
            before = await _code(served, harness.TOKEN)
            served.backend.acl = _acl_with(epi=harness.ACL['projects']['epi'])  # pyright: ignore[reportIndexIssue]
            await served.acl.refresh()
            return [before, await _code(served, harness.TOKEN)]

    assert asyncio.run(run()) == [grpc.StatusCode.OK, grpc.StatusCode.PERMISSION_DENIED]


def test_every_call_is_unavailable_once_the_copy_is_stale_and_resolves_again_once_a_version_loads() -> None:
    async def run() -> list[grpc.StatusCode]:
        async with harness.serving() as served:
            served.backend.acl = OSError('secret unreachable')
            served.clock.advance(harness.STALENESS_LIMIT_SECONDS + 1)
            await served.acl.refresh()
            stale = [await _code(served, harness.TOKEN), await _code(served, 'nope')]
            served.backend.acl = harness.acl_version()
            await served.acl.refresh()
            return [*stale, await _code(served, harness.TOKEN)]

    assert asyncio.run(run()) == [grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.OK]
