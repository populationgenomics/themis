"""What the worker tells a harness, the profile of the harness's sandbox, and the harness's output in the job's log.

The launch itself needs bubblewrap, so `harness_launch.PosternLauncher` is under test in `test_harness_sandbox.py`,
where a stand-in for the harness runs in the sandbox that the launcher builds. The wait for the hand-over of the
launch's port needs none, and runs here over a launch that the test ends (`_Launched`).
"""

from __future__ import annotations

import asyncio
import logging
import pathlib
import socket
from collections.abc import AsyncIterator, Sequence
from typing import override

import postern
import pytest
from opentelemetry import context as otel_context
from opentelemetry import trace
from postern import forward

from themis.services.sandbox_worker import harness_launch

# How long a scenario may take before it fails the test in place of hanging.
_WAIT_S = 10.0


def test_a_harness_is_told_the_model_exits_address_the_sample_ratio_and_the_model_ids_as_they_were_given() -> None:
    told = harness_launch.environment(
        sample_ratio='0.25', model_ids='["model-a", "model-b"]', span=otel_context.Context()
    )

    # Without a span in the context there is no trace for the harness to record under.
    assert told == {
        'THEMIS_MODEL_EXIT_URL': 'http://127.0.0.1:7376',
        'THEMIS_TRACE_SAMPLE_RATIO': '0.25',
        'THEMIS_ANTHROPIC_AGENT_MODEL_IDS': '["model-a", "model-b"]',
    }


def test_a_harness_is_told_the_trace_context_of_the_span_it_records_under() -> None:
    span = trace.NonRecordingSpan(
        trace.SpanContext(
            trace_id=0x0AF7651916CD43DD8448EB211C80319C,
            span_id=0xB7AD6B7169203331,
            is_remote=False,
            trace_flags=trace.TraceFlags(trace.TraceFlags.SAMPLED),
        )
    )

    told = harness_launch.environment(
        sample_ratio='1', model_ids='["model-a"]', span=trace.set_span_in_context(span, otel_context.Context())
    )

    assert told['TRACEPARENT'] == '00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01'


def test_the_harnesss_profile_binds_no_workspace_of_the_analysis() -> None:
    profile = harness_launch.profile(pathlib.Path('/opt/harness-root'), (61001, 61002), {})

    # None has postern make a private empty directory for the launch.
    assert profile.workspace is None


def test_the_harnesss_profile_caps_no_address_space() -> None:
    profile = harness_launch.profile(pathlib.Path('/opt/harness-root'), (61001, 61002), {})

    assert profile.rlimit_as is None


@pytest.mark.parametrize(
    ('host_identity', 'mapped'),
    [((61001, 61002), (61001, 61002)), (None, (None, None))],
    ids=['a host user of its own', "the worker's own user"],
)
def test_the_harnesss_profile_runs_as_the_host_user_it_is_given(
    host_identity: tuple[int, int] | None, mapped: tuple[int | None, int | None]
) -> None:
    profile = harness_launch.profile(pathlib.Path('/opt/harness-root'), host_identity, {})

    assert (profile.host_uid, profile.host_gid) == mapped


def test_the_harnesss_profile_has_its_root_file_system_and_the_binds_it_is_given() -> None:
    profile = harness_launch.profile(
        pathlib.Path('/opt/harness-root'), None, {}, required_ro_binds=[('/opt/interpreter', '/opt/interpreter')]
    )

    assert profile.rootfs == pathlib.Path('/opt/harness-root')
    assert profile.required_ro_binds == [('/opt/interpreter', '/opt/interpreter')]
    assert profile.ro_binds == []


def test_the_harnesss_environment_is_what_it_is_told_and_the_path() -> None:
    told = {'THEMIS_MODEL_EXIT_URL': 'http://127.0.0.1:7376', 'THEMIS_TRACE_SAMPLE_RATIO': '0.25'}

    profile = harness_launch.profile(pathlib.Path('/opt/harness-root'), None, told)

    assert profile.env == {
        'PATH': '/usr/local/bin:/usr/bin:/bin',
        'THEMIS_MODEL_EXIT_URL': 'http://127.0.0.1:7376',
        'THEMIS_TRACE_SAMPLE_RATIO': '0.25',
    }


class _Printing(harness_launch.Running):
    """A harness that prints the given chunks, and nothing else of which is asked.

    Attributes:
        paused: Set where the output reaches a None among the chunks, which is once everything before it was read.
        resume: What the output waits for at that None.
    """

    def __init__(self, chunks: Sequence[tuple[str, bytes] | None]) -> None:
        self._chunks = chunks
        self.paused = asyncio.Event()
        self.resume = asyncio.Event()

    @override
    async def output(self) -> AsyncIterator[tuple[str, bytes]]:
        for chunk in self._chunks:
            if chunk is None:
                self.paused.set()
                await self.resume.wait()
            else:
                yield chunk

    @override
    async def wait(self) -> int:
        raise AssertionError('the scenario does not wait for the harness')

    @override
    def terminate(self, *, grace: float) -> None:
        raise AssertionError('the scenario does not stop the harness')

    @override
    async def aclose(self) -> None:
        raise AssertionError('the scenario does not end the launch')


def _logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The messages that `harness_launch` logged, in their order."""
    return [record.getMessage() for record in caplog.records if record.name == harness_launch.__name__]


def _log(caplog: pytest.LogCaptureFixture, chunks: Sequence[tuple[str, bytes]]) -> list[str]:
    """What is logged of a harness that prints `chunks` and ends."""
    caplog.set_level(logging.INFO, logger=harness_launch.__name__)
    asyncio.run(harness_launch.log_output(_Printing(chunks)))
    return _logged(caplog)


def test_each_line_of_the_harnesss_output_is_one_record_wherever_the_chunks_end(
    caplog: pytest.LogCaptureFixture,
) -> None:
    chunks = [('stdout', b'first li'), ('stdout', b'ne\nsecond line\nthi'), ('stdout', b'rd line\n')]

    assert _log(caplog, chunks) == [
        'harness stdout: first line',
        'harness stdout: second line',
        'harness stdout: third line',
    ]


def test_a_line_is_logged_when_it_is_complete_and_not_when_the_output_ends(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=harness_launch.__name__)

    async def scenario() -> list[str]:
        running = _Printing([('stdout', b'started\n'), None, ('stdout', b'stopped\n')])
        logging_it = asyncio.ensure_future(harness_launch.log_output(running))
        await asyncio.wait_for(running.paused.wait(), 10)
        while_the_harness_runs = _logged(caplog)
        running.resume.set()
        await asyncio.wait_for(logging_it, 10)
        return while_the_harness_runs

    assert asyncio.run(scenario()) == ['harness stdout: started']
    assert _logged(caplog) == ['harness stdout: started', 'harness stdout: stopped']


def test_the_lines_of_stdout_and_of_stderr_are_kept_apart(caplog: pytest.LogCaptureFixture) -> None:
    chunks = [('stdout', b'out'), ('stderr', b'an error\n'), ('stdout', b'put\n')]

    assert _log(caplog, chunks) == ['harness stderr: an error', 'harness stdout: output']


def test_a_line_over_the_bound_is_logged_in_pieces_of_the_bounds_length(caplog: pytest.LogCaptureFixture) -> None:
    bound = harness_launch._MAX_LINE_BYTES
    chunks = [('stdout', b'a' * bound + b'b' * bound + b'end\n')]

    assert _log(caplog, chunks) == [
        'harness stdout: ' + 'a' * bound,
        'harness stdout: ' + 'b' * bound,
        'harness stdout: end',
    ]


def test_a_line_of_the_bounds_length_whose_line_feed_comes_later_ends_without_an_empty_record(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bound = harness_launch._MAX_LINE_BYTES
    chunks = [('stdout', b'a' * bound), ('stdout', b'\nnext\n')]

    assert _log(caplog, chunks) == ['harness stdout: ' + 'a' * bound, 'harness stdout: next']


def test_a_line_over_the_bound_is_logged_before_its_line_feed_has_come(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=harness_launch.__name__)
    bound = harness_launch._MAX_LINE_BYTES

    async def scenario() -> list[str]:
        running = _Printing([('stderr', b'a' * bound + b'rest'), None])
        logging_it = asyncio.ensure_future(harness_launch.log_output(running))
        await asyncio.wait_for(running.paused.wait(), 10)
        while_the_harness_runs = _logged(caplog)
        running.resume.set()
        await asyncio.wait_for(logging_it, 10)
        return while_the_harness_runs

    assert asyncio.run(scenario()) == ['harness stderr: ' + 'a' * bound]


def test_a_last_line_without_a_line_feed_is_logged_when_the_output_ends(caplog: pytest.LogCaptureFixture) -> None:
    chunks = [('stdout', b'a whole line\n'), ('stderr', b'cut off')]

    assert _log(caplog, chunks) == ['harness stdout: a whole line', 'harness stderr: cut off']


class _Launched(postern.AsyncProcess):
    """A started launch of postern's, of which the wait for the hand-over uses the exit and what it printed.

    Nothing is launched, so every other member of `postern.AsyncProcess` fails on use.

    Attributes:
        exited: The launch's exit status, which the test sets. The launch runs until then.
    """

    def __init__(self, *, stderr: str = '') -> None:
        self._stderr = stderr
        self.exited: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    @override
    async def wait(self) -> int:
        return await asyncio.shield(self.exited)

    @override
    async def communicate(self, timeout: float | None = None, *, max_output: int | None = None) -> postern.ProcResult:
        del timeout, max_output
        return postern.ProcResult(await self.wait(), '', self._stderr)


def _no_hand_over() -> asyncio.Future[forward.Handoff]:
    """The receipt of a hand-over that never comes."""
    return asyncio.get_running_loop().create_future()


def test_a_launch_that_exits_before_any_hand_over_raises_with_its_status_and_without_what_it_printed() -> None:
    async def scenario() -> None:
        launched = _Launched(stderr="bwrap: Can't find source path /srv/harness-root/usr: No such file\n")
        launched.exited.set_result(1)
        await harness_launch._handed_over(_no_hand_over(), launched)

    with pytest.raises(harness_launch.LaunchEndedError) as raised:
        asyncio.run(asyncio.wait_for(scenario(), _WAIT_S))

    assert str(raised.value) == "the harness's launch ended with status 1 before the harness ran"


def test_what_a_launch_that_exited_before_any_hand_over_printed_to_stderr_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def scenario() -> None:
        launched = _Launched(stderr="bwrap: Can't find source path /srv/harness-root/usr: No such file\n")
        launched.exited.set_result(1)
        await harness_launch._handed_over(_no_hand_over(), launched)

    with caplog.at_level(logging.ERROR, logger=harness_launch.__name__), pytest.raises(harness_launch.LaunchEndedError):
        asyncio.run(asyncio.wait_for(scenario(), _WAIT_S))

    (logged,) = _logged(caplog)
    assert "bwrap: Can't find source path /srv/harness-root/usr: No such file" in logged


def test_a_hand_over_that_arrives_while_the_launch_runs_is_returned() -> None:
    async def scenario(handoff: forward.Handoff) -> forward.Handoff:
        receiving: asyncio.Future[forward.Handoff] = asyncio.get_running_loop().create_future()
        receiving.set_result(handoff)
        return await harness_launch._handed_over(receiving, _Launched())

    ours, theirs = socket.socketpair()
    with theirs, forward.Handoff(7376, socket.socket(), ours) as handoff:
        returned = asyncio.run(asyncio.wait_for(scenario(handoff), _WAIT_S))

    assert returned is handoff


def test_a_launch_that_neither_hands_its_port_over_nor_exits_in_time_is_a_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(harness_launch, '_HANDOFF_WITHIN_S', 0.05)

    async def scenario() -> None:
        await harness_launch._handed_over(_no_hand_over(), _Launched())

    with pytest.raises(TimeoutError, match=r'was not handed over within 0\.05 s'):
        asyncio.run(asyncio.wait_for(scenario(), _WAIT_S))


@pytest.mark.parametrize(
    ('chunks', 'reason'),
    [
        (
            [('stderr', b'harness: cannot start: THEMIS_MODEL_EXIT_URL is not set\n')],
            'THEMIS_MODEL_EXIT_URL is not set',
        ),
        (
            [('stderr', b'harness: cannot start: THEMIS_MODEL_EXIT_URL is not set\n'), ('stdout', b'a later line\n')],
            'THEMIS_MODEL_EXIT_URL is not set',
        ),
        (
            [('stderr', b'harness: cannot start: THEMIS_MODEL_EXIT_URL is not set\nharness: failed: Error\n')],
            None,
        ),
        ([('stdout', b'harness: cannot start: THEMIS_MODEL_EXIT_URL is not set\n')], None),
        ([('stderr', b'harness: the lease is released\n')], None),
        ([], None),
    ],
    ids=[
        'the last line of stderr',
        'a later line on stdout',
        'a later line on stderr',
        'the line on stdout',
        'another last line',
        'no output',
    ],
)
def test_the_reason_that_a_harness_gives_for_not_starting_is_read_from_the_last_line_of_its_stderr(
    chunks: Sequence[tuple[str, bytes]], reason: str | None
) -> None:
    assert asyncio.run(harness_launch.log_output(_Printing(chunks))) == reason
