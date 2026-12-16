"""The worker against the real auth servicer: what the start and the launch gate read is what the service sends.

The other tests answer `ResolveSession` from a servicer that says what a test tells it. Here the answers are the
auth service's own, over a token store a test states: the data scope of a stored session, the mark on its verdict
for a token it does not know, and the mark on its report of a stored record it cannot state. A worker that read
any of these another way than the service writes them would end every session, or let one run that must not.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping

import grpc
import pytest

from themis.rpc import auth_pb2
from themis.services.auth import backend as auth_backend
from themis.services.auth.tests import harness as auth_harness
from themis.services.sample_metadata import fixture
from themis.services.sample_metadata.tests import harness
from themis.services.sandbox_worker import guest_launch, launch_gate, session_files, session_scope
from themis.services.sandbox_worker.tests import dataset_fakes, fake_storage, launch_fakes

_ANALYSIS_ID = harness.ANALYSIS_ID
_NO_MASK = auth_pb2.ClinVarMask()
_A_MASK = auth_pb2.ClinVarMask(
    small_variants=[auth_pb2.ClinVarMask.Interval(chromosome='chr2', start=5200, end=5200)],
    structural_variants=[auth_pb2.ClinVarMask.Interval(chromosome='chr2', start=90000, end=94999)],
)
_FAMILY_SCOPE = auth_backend.StoredSession(
    analysis_id=_ANALYSIS_ID, project_id=harness.PROJECT, scope_family_ids=('f-7',), clinvar_mask=_NO_MASK
)
_EMPTY_SCOPE = auth_backend.StoredSession(
    analysis_id=_ANALYSIS_ID, project_id=harness.PROJECT, scope_family_ids=(), clinvar_mask=_NO_MASK
)
_MALFORMED = auth_backend.MalformedSessionError(_ANALYSIS_ID, 'the record states no data scope')
_PROJECT_NOT_IN_THE_ACL = auth_backend.StoredSession(
    analysis_id=_ANALYSIS_ID, project_id='ds-gone', scope_family_ids=('f-7',), clinvar_mask=_NO_MASK
)
_LAUNCH = ['python3', '-I', 'shell.py', '120', 'ls scratch']
_LAUNCH_TIMEOUT_S = 130


def _start(channel: grpc.Channel, storage: fake_storage.FakeStorage | None = None) -> session_files.SessionFiles:
    """Run the start with the session resolved by the auth service behind `channel`.

    Raises:
        Exception: Whatever `files_at_start` raises.
    """
    if storage is None:
        storage = fake_storage.FakeStorage()
        dataset_fakes.put_objects(storage, harness.toy_dataset())
        dataset_fakes.put_reference(storage)
    backend = fixture.backend_from_seed(harness.toy_seed(), source='test')
    with (
        dataset_fakes.serving_sample_metadata(backend, harness.family_session('f-7')) as sample_metadata_channel,
        dataset_fakes.reading(storage) as reads,
    ):
        return session_files.files_at_start(
            resolver=session_scope.SessionResolver(channel, dataset_fakes.SESSION_TOKEN),
            locations=session_files.FamilyFileLocations(
                sample_metadata_channel, dataset_fakes.SESSION_TOKEN, timeout=5
            ),
            template=dataset_fakes.TEMPLATE,
            reads=reads,
            resources_bucket=dataset_fakes.RESOURCES_BUCKET,
        )


def _gated(channel: grpc.Channel) -> tuple[guest_launch.Guest, launch_fakes.FakeStarter]:
    """A guest behind the gate of an execution whose session the auth service behind `channel` resolves."""
    resolver = session_scope.SessionResolver(channel, dataset_fakes.SESSION_TOKEN)
    sandbox = launch_fakes.FakeStarter(launch_fakes.FakeProcess())
    return guest_launch.Guest(sandbox, launch_gate.LaunchGate(resolver)), sandbox


def _launch(guest: guest_launch.Guest) -> guest_launch.Ended:
    """One launch through `guest`, ended as soon as it has started.

    Raises:
        launch_gate.NoLaunchError: The gate did not pass.
    """
    with guest.launched(_LAUNCH, timeout=_LAUNCH_TIMEOUT_S, cancel=guest_launch.Cancel()) as running:
        return running.end()


def _stored(stored: auth_harness.Stored) -> Mapping[str, auth_harness.Stored]:
    return {dataset_fakes.SESSION_TOKEN: stored}


def test_a_stored_family_scope_maps_the_familys_files_and_its_launches_pass_the_gate() -> None:
    with dataset_fakes.serving_auth_service(_stored(_FAMILY_SCOPE)) as channel:
        served = _start(channel)
        guest, sandbox = _gated(channel)
        assert _launch(guest).returncode == 0
    # The family's 27 files, and the reference data with them.
    assert len(served.files) == 27 + len(dataset_fakes.REFERENCE_GUEST_PATHS)
    assert served.gate is not None
    assert sandbox.started == [_LAUNCH]


def test_a_stored_empty_scope_is_stated_as_one_and_maps_the_reference_data_alone() -> None:
    # Storage without the Project's bucket: a start that asked for it would end on a verdict.
    storage = fake_storage.FakeStorage()
    dataset_fakes.put_reference(storage)
    with dataset_fakes.serving_auth_service(_stored(_EMPTY_SCOPE)) as channel:
        served = _start(channel, storage)
    # The genome's two files and the three of the one snapshot of PanelApp Australia.
    assert set(served.files) == set(dataset_fakes.REFERENCE_GUEST_PATHS)
    assert served.gate is None
    assert all(f'/b/{dataset_fakes.RESOURCES_BUCKET}/' in asked.path for asked in storage.asked)


def test_a_stored_clinvar_mask_changes_nothing_of_the_start() -> None:
    # The evidence services apply a session's mask, each from its own resolve. The worker serves files by the
    # scope alone, so the same scope gives the same map with any mask.
    storage = fake_storage.FakeStorage()
    dataset_fakes.put_objects(storage, harness.toy_dataset())
    dataset_fakes.put_reference(storage)
    with dataset_fakes.serving_auth_service(_stored(_FAMILY_SCOPE)) as channel:
        unmasked = _start(channel, storage)
    with dataset_fakes.serving_auth_service(
        _stored(dataclasses.replace(_FAMILY_SCOPE, clinvar_mask=_A_MASK))
    ) as channel:
        masked = _start(channel, storage)
    assert dict(masked.files) == dict(unmasked.files)
    assert masked.gate is not None


@pytest.mark.parametrize(
    'bindings',
    [{'another-token': _FAMILY_SCOPE}, _stored(_PROJECT_NOT_IN_THE_ACL)],
    ids=['a token the store does not hold', 'a Project that left the ACL'],
)
def test_a_token_the_auth_service_refuses_is_the_verdict_at_start_and_no_launch_at_the_gate(
    bindings: Mapping[str, auth_harness.Stored],
) -> None:
    with dataset_fakes.serving_auth_service(bindings) as channel:
        with pytest.raises(session_files.StartVerdictError) as verdict:
            _start(channel)
        guest, sandbox = _gated(channel)
        with pytest.raises(launch_gate.SessionNoLongerResolvesError):
            _launch(guest)
    assert verdict.value.verdict is session_files.Verdict.SESSION_TOKEN
    assert sandbox.started == []


def test_a_stored_record_the_auth_service_cannot_state_is_its_own_verdict_and_no_launch() -> None:
    with dataset_fakes.serving_auth_service(_stored(_MALFORMED)) as channel:
        with pytest.raises(session_files.StartVerdictError) as verdict:
            _start(channel)
        guest, sandbox = _gated(channel)
        with pytest.raises(launch_gate.SessionRecordMalformedError):
            _launch(guest)
    assert verdict.value.verdict is session_files.Verdict.SESSION_RECORD
    # The service's details name the Analysis and the fault; the worker's verdict repeats neither.
    assert _ANALYSIS_ID not in str(verdict.value)
    assert sandbox.started == []
