"""Drive the real SessionToolRunner over a faked event stream (sandbox-worker.md §"The design is verifiable offline").

Mocks Anthropic at the narrowest seam — ``client.beta.sessions.events`` — and runs the *real*
``anthropic.lib.environments.SessionToolRunner`` against our ``shell`` tool, so the dispatch contract is exercised end
to end (tool-call event in → command runs in the sandbox → result posted back) without a live session, credentials,
or bwrap. The sandbox itself is faked here; real isolation is covered in ``test_session_integration.py`` on a bwrap
host.
"""

from __future__ import annotations

import asyncio
import pathlib
from typing import Any, cast

from anthropic import AsyncAnthropic
from anthropic.lib import environments

from themis.services.sandbox_worker import tool
from themis.services.sandbox_worker.tests import fakes


async def _drain(runner: environments.SessionToolRunner) -> list[environments.DispatchedToolCall]:
    return [call async for call in runner]


def _runner(events: fakes.FakeEvents, shell: object) -> environments.SessionToolRunner:
    # the fakes are structural stand-ins; cast past the concrete SDK types the signatures name
    return environments.SessionToolRunner(
        cast('AsyncAnthropic', fakes.FakeClient(events)), 'sid', tools=[cast('Any', shell)], max_idle=None
    )


def test_tool_call_runs_in_the_sandbox_and_posts_a_result(tmp_path: pathlib.Path) -> None:
    workspace_dir = tmp_path / 'ws'
    workspace_dir.mkdir()

    sandbox = fakes.FakeSandbox(workspace_dir, lambda _c: fakes.shell_reply('hi from guest'))
    shell = tool.make_shell(sandbox, fakes.SHELL_ARGV, timeout=30)

    events = fakes.FakeEvents(
        [
            fakes.tool_use_event('tu-1', 'shell', {'command': 'echo hi', 'intent': 'say hi'}),
            fakes.idle_end_turn_event(),
            fakes.terminated_event(),
        ]
    )

    calls = asyncio.run(_drain(_runner(events, shell)))

    # the command was dispatched to our tool and marshaled into the sandbox, as the shim's last argument
    assert len(sandbox.calls) == 1
    assert sandbox.calls[0][-1] == 'echo hi'
    dispatched = [c for c in calls if c.name == 'shell']
    assert len(dispatched) == 1
    call = dispatched[0]
    assert not call.is_error
    result = cast('Any', call.result)
    assert result['content'][0]['text'] == 'hi from guest'

    # the result was posted back over the (faked) events transport as a custom_tool_result
    posted = [e for e in events.sent if e['type'] == 'user.custom_tool_result']
    assert len(posted) == 1
    assert posted[0]['custom_tool_use_id'] == 'tu-1'


def test_a_failing_command_is_posted_as_an_error_result_and_the_session_goes_on(tmp_path: pathlib.Path) -> None:
    """A non-zero exit is the model's to read, as the SDK's bash reports it: an errored result, not a worker fault."""
    replies = iter([fakes.shell_reply('no such file\n[exit] 2', status=2), fakes.shell_reply('recovered')])
    sandbox = fakes.FakeSandbox(tmp_path, lambda _c: next(replies))
    shell = tool.make_shell(sandbox, fakes.SHELL_ARGV, timeout=30)
    events = fakes.FakeEvents(
        [
            fakes.tool_use_event('tu-1', 'shell', {'command': 'cat missing', 'intent': 'read a file'}),
            fakes.tool_use_event('tu-2', 'shell', {'command': 'echo recovered', 'intent': 'carry on'}),
            fakes.idle_end_turn_event(),
            fakes.terminated_event(),
        ]
    )

    failed, succeeded = asyncio.run(_drain(_runner(events, shell)))

    assert failed.is_error
    assert not succeeded.is_error
    first, second = (e for e in events.sent if e['type'] == 'user.custom_tool_result')
    assert (first['custom_tool_use_id'], first['is_error']) == ('tu-1', True)
    assert first['content'][0]['text'] == 'no such file\n[exit] 2'
    assert (second['custom_tool_use_id'], second['is_error']) == ('tu-2', False)


def test_unowned_tool_call_is_left_pending_not_answered(tmp_path: pathlib.Path) -> None:
    workspace_dir = tmp_path / 'ws'
    workspace_dir.mkdir()
    sandbox = fakes.FakeSandbox(workspace_dir, lambda _c: fakes.shell_reply(''))
    shell = tool.make_shell(sandbox, fakes.SHELL_ARGV, timeout=30)

    events = fakes.FakeEvents(
        [
            fakes.tool_use_event('tu-2', 'some_other_tool', {'x': 1}),
            fakes.idle_end_turn_event(),
            fakes.terminated_event(),
        ]
    )

    calls = asyncio.run(_drain(_runner(events, shell)))

    # a tool this runner does not own is observed but not executed or answered (split-client contract)
    assert sandbox.calls == []
    assert events.sent == []
    unowned = [c for c in calls if c.name == 'some_other_tool']
    assert len(unowned) == 1
    assert not unowned[0].posted
