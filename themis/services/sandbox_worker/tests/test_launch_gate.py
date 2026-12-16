"""The check in front of each launch of an execution whose guest can read dataset files.

The gate asks a real auth servicer on loopback, which answers what a test tells it. That a launch behind a gate
that did not pass is never started is `test_guest_launch.py`'s to show.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import grpc
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.services.sample_metadata.tests import harness
from themis.services.sandbox_worker import launch_gate, session_scope
from themis.services.sandbox_worker.tests import dataset_fakes


def _gate(channel: grpc.Channel) -> launch_gate.LaunchGate:
    return launch_gate.LaunchGate(session_scope.SessionResolver(channel, dataset_fakes.SESSION_TOKEN))


@pytest.fixture
def auth() -> dataset_fakes.AuthService:
    return dataset_fakes.AuthService(harness.family_session('f-7'))


@pytest.fixture
def gate(auth: dataset_fakes.AuthService) -> Iterator[launch_gate.LaunchGate]:
    """The gate of an execution whose guest can read files, over an auth service that resolves the session."""
    with dataset_fakes.serving_auth(auth) as channel:
        yield _gate(channel)


def test_every_check_resolves_the_session_again(gate: launch_gate.LaunchGate, auth: dataset_fakes.AuthService) -> None:
    gate.check()
    gate.check()

    assert auth.calls == 2


def test_a_session_that_no_longer_resolves_does_not_pass(
    gate: launch_gate.LaunchGate, auth: dataset_fakes.AuthService
) -> None:
    # The Project left the ACL after the file map was made.
    auth.answer = grpc.StatusCode.PERMISSION_DENIED

    with pytest.raises(launch_gate.SessionNoLongerResolvesError, match='no longer resolves'):
        gate.check()


def test_a_stored_record_the_auth_service_cannot_read_does_not_pass_and_is_told_apart(
    gate: launch_gate.LaunchGate, auth: dataset_fakes.AuthService
) -> None:
    auth.answer = grpc.StatusCode.INTERNAL

    with pytest.raises(launch_gate.SessionRecordMalformedError, match='stored record') as raised:
        gate.check()

    # The agent is told in the gate's words, without the detail the auth service sent.
    assert 'as the auth service says' not in str(raised.value)


@pytest.mark.parametrize(
    'answer',
    [
        grpc.StatusCode.UNAVAILABLE,
        dataset_fakes.Unmarked(grpc.StatusCode.UNAVAILABLE),
        dataset_fakes.Unmarked(grpc.StatusCode.INTERNAL),
        # The platform's refusal of the worker's own call says nothing about the session.
        dataset_fakes.Unmarked(grpc.StatusCode.PERMISSION_DENIED),
    ],
    ids=['UNAVAILABLE from the service', 'UNAVAILABLE', 'INTERNAL', 'PERMISSION_DENIED from the platform'],
)
def test_an_auth_service_that_cannot_be_asked_does_not_pass_and_is_told_apart(
    gate: launch_gate.LaunchGate, auth: dataset_fakes.AuthService, answer: dataset_fakes.Answer
) -> None:
    # Failing open here would let a guest run whenever the check could not be made.
    auth.answer = answer

    with pytest.raises(launch_gate.SessionCheckUnavailableError, match='outage') as raised:
        gate.check()

    assert not isinstance(raised.value, launch_gate.SessionNoLongerResolvesError)


def test_an_auth_service_out_of_reach_does_not_pass() -> None:
    with (
        grpc.insecure_channel(dataset_fakes.UNREACHABLE) as channel,
        pytest.raises(launch_gate.SessionCheckUnavailableError),
    ):
        _gate(channel).check()


def test_an_auth_service_that_stalls_does_not_pass_at_the_gates_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without the deadline the check would wait out the stall and then pass.
    monkeypatch.setattr(launch_gate, 'RESOLVE_TIMEOUT_S', 0.2)
    stalling = dataset_fakes.AuthService(harness.family_session('f-7'), stall_s=5)
    started = time.monotonic()

    with dataset_fakes.serving_auth(stalling) as channel, pytest.raises(launch_gate.SessionCheckUnavailableError):
        _gate(channel).check()

    assert time.monotonic() - started < stalling.stall_s


def test_the_gate_passes_again_when_the_auth_service_answers_again(
    gate: launch_gate.LaunchGate, auth: dataset_fakes.AuthService
) -> None:
    auth.answer = grpc.StatusCode.UNAVAILABLE
    with pytest.raises(launch_gate.SessionCheckUnavailableError):
        gate.check()
    auth.answer = harness.family_session('f-7')

    gate.check()

    assert auth.calls == 2


def test_a_check_that_passes_is_a_span_without_a_word_of_the_session(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter, gate: launch_gate.LaunchGate
) -> None:
    gate.check()

    (span,) = recorded_spans.get_finished_spans()
    assert span.name == 'sandbox.launch_gate'
    assert span.status.status_code is trace.StatusCode.UNSET
    assert not span.attributes


def test_a_check_that_does_not_pass_marks_its_span_with_the_type_of_the_refusal(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
    gate: launch_gate.LaunchGate,
    auth: dataset_fakes.AuthService,
) -> None:
    auth.answer = grpc.StatusCode.PERMISSION_DENIED

    with pytest.raises(launch_gate.SessionNoLongerResolvesError):
        gate.check()

    (span,) = recorded_spans.get_finished_spans()
    assert span.name == 'sandbox.launch_gate'
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.attributes == {'error.type': f'{launch_gate.__name__}.SessionNoLongerResolvesError'}
    assert not span.events
    assert dataset_fakes.SESSION_TOKEN not in repr((span.attributes, span.status.description, span.events))
