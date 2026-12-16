"""The restore and the last push are spans over the mirror's sync and each git command the worker runs in the guest.

The repository is a real one behind the hatches, and the guest's git runs host-side (`fakes.HostGitSandbox`), so
the commands are the ones that a restore and the push at the end of an execution make.
"""

from __future__ import annotations

import asyncio
import pathlib
import types
from typing import cast

import postern
import pytest
from opentelemetry import trace
from opentelemetry.sdk import trace as sdk_trace
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.services.sandbox_worker import (
    execution,
    git_hatches,
    guest_git,
    guest_launch,
    lease,
    tool_calls,
    tool_tracing,
    worker,
)
from themis.services.sandbox_worker import sync as sync_mod
from themis.services.sandbox_worker.tests import conftest, fakes, lease_fakes, survived_failure_counts

_SESSION = 'sesn_test0001'
_SECRET = 'refs/heads/variant-c.1A-G'
_GIT_KEYS = {tool_tracing.EXIT_CODE, 'error.type'}


def _workspace_sync(
    analysis: conftest.Analysis, workspace: pathlib.Path
) -> tuple[sync_mod.WorkspaceSync, guest_git.GuestGit, fakes.HostGitSandbox]:
    workspace.mkdir()
    guest = fakes.HostGitSandbox(workspace)
    repository = guest_git.GuestGit(
        guest,
        analysis.hatches,
        fetch_url=fakes.HostGitSandbox.url(analysis.upload_pack),
        push_url=fakes.HostGitSandbox.url(analysis.receive_pack),
        hydrate_timeout=60,
        teardown_timeout=60,
        execution='execution-under-test',
    )
    return sync_mod.WorkspaceSync(workspace=workspace, repository=repository, guest_owner=None), repository, guest


class _NoLaunch:
    """A sandbox for the tool calls of an execution in which the harness sends none."""

    def start(self, argv: list[str]) -> guest_launch.Process:
        raise AssertionError(f'no tool call is made here, and {argv} was launched')


def _no_tool_calls(requests: pathlib.Path) -> tool_calls.ToolCalls:
    guest = guest_launch.Guest(_NoLaunch(), None)
    return tool_calls.ToolCalls(
        tool_calls.Guests(
            shell=guest, shim=fakes.SHELL_ARGV, files=guest, file_tool=fakes.SHELL_ARGV, requests=requests
        )
    )


def _never_released() -> None:
    raise AssertionError('the last push released the lease')


def _children(
    recorded: in_memory_span_exporter.InMemorySpanExporter, parent_name: str
) -> tuple[sdk_trace.ReadableSpan, list[sdk_trace.ReadableSpan]]:
    """The one span named ``parent_name`` and the spans directly under it, in the order they started."""
    spans = recorded.get_finished_spans()
    (parent,) = (span for span in spans if span.name == parent_name)
    assert parent.context is not None
    children = [span for span in spans if span.parent is not None and span.parent.span_id == parent.context.span_id]
    return parent, sorted(children, key=lambda span: span.start_time or 0)


def _shown(spans: list[sdk_trace.ReadableSpan]) -> str:
    """Everything a reader of the trace is shown of ``spans``."""
    return repr([(span.name, dict(span.attributes or {}), span.status.description, span.events) for span in spans])


def test_a_restore_is_a_span_over_the_mirrors_sync_and_each_git_command(
    analysis: conftest.Analysis, tmp_path: pathlib.Path, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    workspace_sync, _, guest = _workspace_sync(analysis, tmp_path / 'ws')

    async def restore() -> None:
        with tool_tracing.session(_SESSION):
            await workspace_sync.restore()

    asyncio.run(restore())

    _, (restored,) = _children(recorded_spans, 'sandbox session')
    assert restored.name == 'sandbox.restore'
    # The clone ran on a thread, and its steps are still the restore's children.
    _, steps = _children(recorded_spans, 'sandbox.restore')
    sync, *commands = steps
    assert sync.name == 'sandbox.sync_mirror'
    assert sync.attributes == {tool_tracing.REFS_COUNT: 0}
    # Every git command the guest ran is a span named for its subcommand, beside the one launch that is not git's.
    git = [span.name for span in commands if span.name != 'git.write_gitignore']
    assert git == [f'git.{argv[1]}' for argv in guest.calls]
    assert len(commands) == len(git) + 1
    for command in commands:
        assert command.attributes is not None
        assert set(command.attributes) <= _GIT_KEYS
        assert isinstance(command.attributes[tool_tracing.EXIT_CODE], int)
    # An empty repository has no HEAD: the command that asked exited non-zero, and that was its answer.
    (asked,) = (span for span in commands if span.name == 'git.rev-parse')
    assert asked.attributes is not None
    assert asked.attributes[tool_tracing.EXIT_CODE] != 0
    assert all(span.status.status_code is trace.StatusCode.UNSET for span in steps)
    shown = _shown([restored, *steps])
    assert 'ext::' not in shown
    assert str(tmp_path) not in shown
    assert str(analysis.upload_pack.socket_path) not in shown


def test_the_last_push_is_a_teardown_span_over_each_git_command_of_the_push(
    analysis: conftest.Analysis, tmp_path: pathlib.Path, recorded_spans: in_memory_span_exporter.InMemorySpanExporter
) -> None:
    workspace_sync, repository, guest = _workspace_sync(analysis, tmp_path / 'ws')
    asyncio.run(workspace_sync.restore())
    assert guest.run(['git', 'checkout', '-q', '-b', _SECRET.removeprefix('refs/heads/')]).ok
    restore_commands = len(guest.calls)
    recorded_spans.clear()
    # The renewal before the push confirms the lease, so the branches are pushed and not stranded.
    port = lease_fakes.FakeLeasePort(renew=[lease_fakes.EXPIRES_AT])

    async def last_push() -> None:
        run_end = execution.RunEnd(
            session_id=_SESSION,
            held=lease.HeldLease(port, lease.Grant(7, lease_fakes.EXPIRES_AT)),
            tools=_no_tool_calls(tmp_path),
            repository=repository,
            ending=execution.Ending(),
            loop=asyncio.get_running_loop(),
            released=_never_released,
            failures=survived_failure_counts.Counted().failures,
        )
        await asyncio.to_thread(worker._last_push, run_end)

    asyncio.run(last_push())

    teardown, commands = _children(recorded_spans, 'sandbox.teardown')
    assert teardown.status.status_code is trace.StatusCode.UNSET
    assert [span.name for span in commands] == [f'git.{argv[1]}' for argv in guest.calls[restore_commands:]]
    assert 'git.push' in [span.name for span in commands]
    assert all(set(span.attributes or {}) <= _GIT_KEYS for span in commands)
    # The branch the agent named is in the commands' arguments, and in no span.
    assert any(_SECRET in ' '.join(argv) for argv in guest.calls[restore_commands:])
    shown = _shown([teardown, *commands])
    assert _SECRET not in shown
    assert _SESSION not in shown


class _RefusingGuest:
    """A guest in which every command fails, saying something of the repository on its stderr."""

    def run(self, argv: list[str], *, timeout: float = 60) -> postern.ProcResult:
        del argv, timeout
        return postern.ProcResult(128, '', f'fatal: cannot lock ref {_SECRET}')

    def run_python(self, code: str, *, timeout: float = 60) -> postern.ProcResult:
        del code, timeout
        return postern.ProcResult(1, '', f'cannot write under {_SECRET}')


class _SyncedHatches:
    """Hatches whose mirror is in step with a store that holds no ref."""

    def sync(self) -> types.SimpleNamespace:
        return types.SimpleNamespace(refs={})


def test_a_git_command_the_restore_needed_marks_its_span_when_it_fails_and_says_nothing_git_said(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    repository = guest_git.GuestGit(
        _RefusingGuest(),
        cast('git_hatches.GitHatches', _SyncedHatches()),
        fetch_url='ext::fetch',
        push_url='ext::push',
        hydrate_timeout=1,
        teardown_timeout=1,
        execution='execution-under-test',
    )

    with pytest.raises(guest_git.GitError, match='cannot lock ref'):
        repository.hydrate()

    sync, clone = sorted(recorded_spans.get_finished_spans(), key=lambda span: span.start_time or 0)
    assert sync.name == 'sandbox.sync_mirror'
    assert clone.name == 'git.clone'
    assert clone.status.status_code is trace.StatusCode.ERROR
    assert clone.attributes == {tool_tracing.EXIT_CODE: 128, 'error.type': f'{guest_git.__name__}.GitError'}
    assert not clone.events
    assert _SECRET not in _shown([sync, clone])
