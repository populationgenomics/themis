"""`ListFamilyFileLocations` behind a gate that resolves each session through the auth servicer itself.

The other tests state a session by hand. Here the session is what the auth servicer answers for a
stored record, over the client a deployed service resolves through, so the scope this service reads is
the scope the auth service states. Both servers run in process.
"""

from __future__ import annotations

import asyncio

import grpc

from themis.clients.auth import session as session_mod
from themis.rpc import auth_pb2, sample_metadata_pb2
from themis.services.auth import backend as auth_backend
from themis.services.auth.tests import harness as auth_harness
from themis.services.sample_metadata import fixture
from themis.services.sample_metadata.tests import harness

# The Project of the auth harness's ACL that its tokens are bound to.
_PROJECT = 'asd'


def _stored(*family_ids: str) -> auth_backend.StoredSession:
    """A stored session of the Project whose data scope lists `family_ids`, which is the empty scope for none."""
    return auth_backend.StoredSession(
        analysis_id=auth_harness.ANALYSIS_ID,
        project_id=_PROJECT,
        scope_family_ids=family_ids,
        clinvar_mask=auth_pb2.ClinVarMask(),
    )


def _list_locations(
    stored: auth_harness.Stored, session_token: str = auth_harness.TOKEN
) -> sample_metadata_pb2.ListFamilyFileLocationsResponse | harness.Refusal:
    """The worker's call in the session `session_token` names, where the auth service's store holds `stored`."""
    backend = fixture.backend_from_seed(harness.seed({_PROJECT: harness.toy_dataset()}), source='test')

    async def run() -> sample_metadata_pb2.ListFamilyFileLocationsResponse | harness.Refusal:
        async with auth_harness.serving(stored) as auth:
            session_resolver = session_mod._session_resolver_over_stub(auth.stub)
            worker = harness.listing(harness.worker_in_session(session_token))
            return await harness.call(backend, session_resolver, worker)

    return asyncio.run(run())


def _guest_directories(response: sample_metadata_pb2.ListFamilyFileLocationsResponse) -> set[str]:
    """The family directory of every guest path in `response`."""
    return {'/'.join(file.guest_path.split('/')[:3]) for file_set in response.file_sets for file in file_set.files}


def test_a_stored_family_scope_is_the_scope_the_service_answers_for() -> None:
    response = _list_locations(_stored('f-7'))
    assert isinstance(response, sample_metadata_pb2.ListFamilyFileLocationsResponse)
    assert _guest_directories(response) == {'/data/f-7'}
    assert '81' not in {file_set.file_set_id for file_set in response.file_sets}  # the CRAM of `f-8`


def test_every_family_of_a_stored_scope_is_answered() -> None:
    response = _list_locations(_stored('f-7', 'f-8'))
    assert isinstance(response, sample_metadata_pb2.ListFamilyFileLocationsResponse)
    assert _guest_directories(response) == {'/data/f-7', '/data/f-8'}


def test_a_stored_empty_scope_is_answered_with_no_file_set() -> None:
    response = _list_locations(_stored())
    assert isinstance(response, sample_metadata_pb2.ListFamilyFileLocationsResponse)
    assert not response.file_sets


def test_a_stored_record_the_auth_service_cannot_state_ends_the_call_before_the_servicer() -> None:
    stored = auth_backend.MalformedSessionError(auth_harness.ANALYSIS_ID, 'the record states no data scope')
    refusal = _list_locations(stored)
    assert isinstance(refusal, harness.Refusal)
    assert refusal.code is grpc.StatusCode.INTERNAL
    assert 'the auth service could not resolve the session' in refusal.details


def test_a_token_the_auth_service_does_not_hold_is_denied() -> None:
    refusal = _list_locations(_stored('f-7'), session_token='a-token-the-store-does-not-hold')
    assert isinstance(refusal, harness.Refusal)
    assert refusal.code is grpc.StatusCode.PERMISSION_DENIED
