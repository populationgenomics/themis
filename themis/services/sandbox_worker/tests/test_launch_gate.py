"""The check in front of each launch of an execution whose guest can read dataset files."""

from __future__ import annotations

import asyncio
import json
import pathlib
import time
from collections.abc import Iterator

import grpc
import postern
import pytest
from anthropic.lib import tools
from anthropic.lib.tools import _beta_session_runner

from themis.services.sample_metadata.tests import harness
from themis.services.sandbox_worker import file_tools, launch_gate, session_scope
from themis.services.sandbox_worker import tool as tool_mod
from themis.services.sandbox_worker.tests import dataset_fakes

_SHELL_ARGV = ('python3', '-I', 'shell.py')
_FILE_TOOL_ARGV = ('python3', '-I', 'file_tool.py')
# The two launches the worker makes through the gate: the shell's program on a command, and a file tool's on a
# request.
_SHELL_LAUNCH = [*_SHELL_ARGV, '110', 'ls scratch']
_FILE_TOOL_LAUNCH = [*_FILE_TOOL_ARGV, '/run/themis/file-tool-requests/request.json']
_LISTING = {'command': 'ls scratch', 'intent': 'listing the scratch directory'}


class _Sandbox:
    """Stands in for `postern.Sandbox`: records each launch and what it was given.

    Attributes:
        launches: Each launch's arguments.
        result: What the next launch ends with; a successful run when unset.
    """

    def __init__(self) -> None:
        self.launches: list[tuple[list[str], float, int | None]] = []
        self.result: postern.ProcResult | None = None

    def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult:
        self.launches.append((argv, timeout, max_output))
        if self.result is not None:
            return self.result
        return postern.ProcResult(returncode=0, stdout='{"content": "ok"}', stderr='')


class _Execution:
    """One execution whose guest can read files: its auth service, its sandbox, and the guest behind the gate."""

    def __init__(self, channel: grpc.Channel, auth: dataset_fakes.AuthService) -> None:
        self.auth = auth
        self.sandbox = _Sandbox()
        resolver = session_scope.SessionResolver(channel, dataset_fakes.SESSION_TOKEN)
        self.guest = launch_gate.GatedGuest(self.sandbox, launch_gate.LaunchGate(resolver))


@pytest.fixture
def execution() -> Iterator[_Execution]:
    auth = dataset_fakes.AuthService(harness.family_session('f-7'))
    with dataset_fakes.serving_auth(auth) as channel:
        yield _Execution(channel, auth)


def test_every_launch_resolves_the_session_first_and_passes_its_arguments_on(execution: _Execution) -> None:
    assert execution.guest.run(_SHELL_LAUNCH, timeout=5, max_output=10).ok
    assert execution.guest.run(_FILE_TOOL_LAUNCH).ok
    assert execution.auth.calls == 2
    assert execution.sandbox.launches == [(_SHELL_LAUNCH, 5, 10), (_FILE_TOOL_LAUNCH, 60, None)]


def test_a_session_that_no_longer_resolves_gets_no_launch(execution: _Execution) -> None:
    # The Project left the ACL after the file map was made.
    execution.auth.answer = grpc.StatusCode.PERMISSION_DENIED
    with pytest.raises(launch_gate.SessionNoLongerResolvesError, match='no longer resolves'):
        execution.guest.run(_SHELL_LAUNCH)
    with pytest.raises(launch_gate.SessionNoLongerResolvesError):
        execution.guest.run(_FILE_TOOL_LAUNCH)
    assert execution.sandbox.launches == []


def test_a_stored_record_the_auth_service_cannot_read_gets_no_launch_and_is_told_apart(
    execution: _Execution,
) -> None:
    execution.auth.answer = grpc.StatusCode.INTERNAL
    with pytest.raises(launch_gate.SessionRecordMalformedError, match='stored record') as raised:
        execution.guest.run(_SHELL_LAUNCH)
    assert 'as the auth service says' not in repr(raised.value)  # the agent is sent the exception's repr
    assert execution.sandbox.launches == []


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
def test_an_auth_service_that_cannot_be_asked_gets_no_launch_and_is_told_apart(
    execution: _Execution, answer: dataset_fakes.Answer
) -> None:
    # Failing open here would let a guest run whenever the check could not be made.
    execution.auth.answer = answer
    with pytest.raises(launch_gate.SessionCheckUnavailableError, match='outage') as raised:
        execution.guest.run(_SHELL_LAUNCH)
    assert not isinstance(raised.value, launch_gate.SessionNoLongerResolvesError)
    assert execution.sandbox.launches == []


def test_an_auth_service_out_of_reach_gets_no_launch() -> None:
    with grpc.insecure_channel(dataset_fakes.UNREACHABLE) as channel:
        execution = _Execution(channel, dataset_fakes.AuthService(harness.family_session('f-7')))
        with pytest.raises(launch_gate.SessionCheckUnavailableError):
            execution.guest.run(_SHELL_LAUNCH)
    assert execution.sandbox.launches == []


def test_an_auth_service_that_stalls_gets_no_launch_at_the_gates_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without the deadline the check would wait out the stall and then let the launch through.
    monkeypatch.setattr(launch_gate, 'RESOLVE_TIMEOUT_S', 0.2)
    stalling = dataset_fakes.AuthService(harness.family_session('f-7'), stall_s=5)
    started = time.monotonic()
    with dataset_fakes.serving_auth(stalling) as channel:
        execution = _Execution(channel, stalling)
        with pytest.raises(launch_gate.SessionCheckUnavailableError):
            execution.guest.run(_SHELL_LAUNCH)
    assert time.monotonic() - started < stalling.stall_s
    assert execution.sandbox.launches == []


def test_the_gates_deadline_fits_inside_the_sdks_deadline_for_one_tool_call() -> None:
    # Past the SDK's deadline the runner abandons the call, whatever the launch then returns.
    assert launch_gate.RESOLVE_TIMEOUT_S + tool_mod.SHELL_TIMEOUT_S < _beta_session_runner.TOOL_TIMEOUT


_FAILED_OUTPUT = "ls: cannot access 'scratch': No such file or directory\n[exit] 2"
# The shell's program exits 0 with a reply whatever its command did.
_COMMAND_FAILED = postern.ProcResult(
    returncode=0, stdout=json.dumps({'exit': 2, 'output': _FAILED_OUTPUT}), stderr=tool_mod._STARTED
)
_COMMAND_SUCCEEDED = postern.ProcResult(
    returncode=0, stdout=json.dumps({'exit': 0, 'output': 'shell-output'}), stderr=tool_mod._STARTED
)
_NOT_STARTED = postern.ProcResult(returncode=1, stdout='', stderr='bwrap: setting up uid map: Permission denied')


@pytest.mark.parametrize(
    'ended',
    [_NOT_STARTED, _COMMAND_FAILED, _COMMAND_SUCCEEDED],
    ids=['exits non-zero', 'replies with a failed command', 'replies with success'],
)
def test_a_launch_the_gate_let_through_keeps_its_own_result(execution: _Execution, ended: postern.ProcResult) -> None:
    execution.sandbox.result = ended
    assert execution.guest.run(_SHELL_LAUNCH) is ended
    assert execution.guest.run(_FILE_TOOL_LAUNCH) is ended


def test_the_session_recovers_when_the_auth_service_answers_again(execution: _Execution) -> None:
    execution.auth.answer = grpc.StatusCode.UNAVAILABLE
    with pytest.raises(launch_gate.SessionCheckUnavailableError):
        execution.guest.run(_SHELL_LAUNCH)
    execution.auth.answer = harness.family_session('f-7')
    assert execution.guest.run(_SHELL_LAUNCH).ok


def test_a_shell_call_passes_the_gate_and_then_launches_its_command(execution: _Execution) -> None:
    execution.sandbox.result = _COMMAND_SUCCEEDED
    shell = tool_mod.make_shell(execution.guest, _SHELL_ARGV)
    assert asyncio.run(shell.call(_LISTING)) == 'shell-output'
    assert execution.auth.calls == 1
    ((argv, _, _),) = execution.sandbox.launches
    assert argv == [*_SHELL_ARGV, str(tool_mod.COMMAND_TIMEOUT_S), _LISTING['command']]


def test_a_shell_command_that_fails_behind_the_gate_is_a_tool_error_carrying_its_output(
    execution: _Execution,
) -> None:
    execution.sandbox.result = _COMMAND_FAILED
    shell = tool_mod.make_shell(execution.guest, _SHELL_ARGV)
    with pytest.raises(tools.ToolError) as raised:
        asyncio.run(shell.call(_LISTING))
    assert raised.value.content == _FAILED_OUTPUT


def test_a_refused_launch_fails_the_shell_call_without_running_the_command(execution: _Execution) -> None:
    shell = tool_mod.make_shell(execution.guest, _SHELL_ARGV)
    execution.auth.answer = grpc.StatusCode.PERMISSION_DENIED
    with pytest.raises(launch_gate.NoLaunchError):
        asyncio.run(shell.call(_LISTING))
    assert execution.sandbox.launches == []


def test_a_refused_launch_fails_the_file_tool_call_and_leaves_no_request_behind(
    execution: _Execution, tmp_path: pathlib.Path
) -> None:
    requests = tmp_path / 'requests'
    requests.mkdir()
    runner = file_tools.GuestRunner(execution.guest, requests, _FILE_TOOL_ARGV, 30)
    execution.auth.answer = grpc.StatusCode.PERMISSION_DENIED
    with pytest.raises(launch_gate.NoLaunchError):
        asyncio.run(runner.call('read', {'file_path': 'notes.md'}))
    assert execution.sandbox.launches == []
    assert list(requests.iterdir()) == []
