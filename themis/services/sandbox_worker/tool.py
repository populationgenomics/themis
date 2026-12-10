"""The ``shell`` tool the worker exposes to the agent.

See sandbox-worker.md §"Every tool that touches the workspace runs in the guest".

``EnvironmentWorker`` dispatches each ``custom_tool_use`` to this ``@beta_async_tool``; its inferred name/schema is
``shell(command, intent)``. Every call launches the shim the guest rootfs ships (``guest/shell.py``) in a fresh guest
of the postern sandbox, with the command as one argument; ``/workspace`` is the agent's repository, and the agent
commits and pushes it itself. The launch binds the sandbox's hatches, so a ``python3`` the command spawns inherits
``$POSTERN_HATCH`` and can reach the allowlisted internal services in code mode.

What the model is given follows the SDK's own ``bash`` tool (``anthropic.lib.tools.agent_toolset``), whose contract
it knows: a command that exits 0 is a result, and one that exits non-zero is a ``ToolError`` carrying its output,
which the session runner posts with ``is_error`` set. The shim writes the text and bounds its size, and it bounds
the command's runtime a margin inside postern's deadline: postern's own kill is a SIGKILL of the whole guest, after
which nothing the command printed could be reported.

A launch that ends without the shim's reply is not a failing command. The shim says on its stderr that it started,
just before it runs the command, and nothing of the workspace runs before the shim, since the interpreter that runs
it reads no per-user site directory (`worker._GUEST_PYTHON_ENV`). So a launch that exits non-zero without that line,
or that postern kills at its deadline without it, did not run the command: bubblewrap did not start the guest, or
the shim ended before the command. One that exits non-zero with the line may have run the command and ended without
a result. The model is told each in the guest's terms and not in bubblewrap's (`launch_failure`). A launch that
postern killed at its deadline after the line, that overflowed, or that exited 0 without a reply raises
``RuntimeError``. The session runner posts all of these with ``is_error`` set, as the ``repr`` of the error.

A command that no launch can carry is the model's to correct, so it is a ``ToolError`` with a plain message too. A
command that holds a NUL character is refused before any launch, and one too long for the launch's argument list is
refused by the kernel, so that the launch raises ``postern.IsolationError`` from an ``OSError`` with ``E2BIG``. A
launch gate's refusal (``launch_gate.NoLaunchError``) is written for the model and propagates as it is. Any other
error a launch raises is a fault of the platform, and its text can name the worker's own paths and process ids, so
the model is given ``launch_failure.LaunchFaultError`` in its place and the error goes to the log. The audit log
has a line for each of these calls.

The launch's stdout is the shim's alone. The command runs in the shim's guest under the shim's uid, and the shim
closes its descriptors to it (``guest/shell.py``), so the one JSON object read here is the shim's reply. The worker
has no secret to give the shim for a reply to carry: what it hands a launch is its argv, which every process in the
guest can read. Stdout that is not that one object is a launch without a reply.
"""

from __future__ import annotations

import errno
import functools
import json
import logging
from collections.abc import Sequence

import postern
from anthropic.lib import tools
from anyio import to_thread

from themis.services.sandbox_worker import file_tools, launch_failure, launch_gate, tool_tracing

_logger = logging.getLogger(__name__)

# The shim's `STARTED` (`guest/shell.py`, which no worker module may import): what it writes to its stderr just
# before it runs the command. A launch that exits non-zero or is killed at its deadline without the line never ran
# the command, and what its stderr holds may be bubblewrap's text, host paths included. The command cannot make its
# own failure read that way: the line is on stderr before the command starts.
_STARTED = '[shell] started\n'
# The shim's `TIMINGS`: the member of its reply that holds how long it took to start and to run the command.
_TIMINGS = 'timings'
# The bound one `shell` call gets, under the SDK's per-tool deadline (anthropic.lib TOOL_TIMEOUT, 150 s): a sandbox
# run that outlives that makes the SDK abort the (non-cancellable) tool call, reporting a spurious timeout. The one
# figure every other bound — the hatch's forwarding ceiling, the guest channel's default deadline, the shim's own —
# sits under.
SHELL_TIMEOUT_S = 120
# How far inside postern's deadline the shim's own bound sits: room for the kill, the reply and the exit.
_KILL_MARGIN_S = 10
# What a command gets before the shim kills it, under the tool's default bound; the shim names its bound to the
# model when it fires.
COMMAND_TIMEOUT_S = SHELL_TIMEOUT_S - _KILL_MARGIN_S
# What postern buffers of one launch's stdout and stderr before it discards the rest. The shim's reply is its
# `INLINE_LIMIT` characters and a few lines of its own at most, and JSON escapes a character in at most twelve
# bytes, so only a guest that is not running the shim gets this far.
MAX_REPLY_BYTES = 1024 * 1024
# The most a process's exit status can be, which the shell's status for a signal (128 + its number) stays under.
_MAX_EXIT_STATUS = 255
_NUL_IN_COMMAND = 'shell: the command contains a NUL character, which no command line can carry; remove it'


def _command_bound(timeout: float) -> float:
    """How long a command runs before the shim kills it, under postern's deadline ``timeout``.

    Raises:
        ValueError: If ``timeout`` leaves the command no time inside the kill margin, or exceeds the
            tool's budget, past which the SDK abandons the call.
    """
    bound = timeout - _KILL_MARGIN_S
    if bound <= 0:
        raise ValueError(f'a shell timeout of {timeout} s leaves nothing inside the {_KILL_MARGIN_S} s kill margin')
    if timeout > SHELL_TIMEOUT_S:
        raise ValueError(f'a shell timeout of {timeout} s exceeds the {SHELL_TIMEOUT_S} s the SDK allows a tool call')
    return bound


def _members(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """A JSON object's members, for ``json.loads``, which would keep the last of a key that repeats.

    Raises:
        ValueError: If a key repeats.
    """
    members = dict(pairs)
    if len(members) != len(pairs):
        raise ValueError('a key repeats')
    return members


def _reply(result: postern.ProcResult, timeout: float) -> tuple[int, str]:
    """The shim's reply, read off the launch that ended as ``result``: the command's status and the model's text.

    The timings the shim prints beside the two are for the worker: they go on the span of the call in progress
    (`tool_tracing.record_guest_timings`) and are no part of what is returned.

    Raises:
        launch_failure.GuestNotStartedError: If the launch exited non-zero, or was killed at postern's deadline,
            before the shim said it was about to run the command: bubblewrap did not start the guest, or the shim
            ended first. The command did not run. What stderr holds may be bubblewrap's, host paths included, so
            it goes to the log alone.
        launch_failure.GuestDiedError: If the launch exited non-zero after the shim said so: the shim ended
            without a reply, killed for memory, say. Whether the command ran and what it did are not known.
        RuntimeError: If the launch ended without a reply otherwise: it overflowed, was killed at postern's
            deadline after the shim said so, or printed something else. What the command did is then not known
            from the launch. The message quotes nothing the launch printed to stdout.
    """
    # Before the start line is looked for: output cut at the cap may have lost it.
    if result.truncated:
        raise RuntimeError(f'shell: the guest printed more than {MAX_REPLY_BYTES} bytes')
    if result.timed_out:
        if _STARTED in result.stderr:
            raise RuntimeError(f'shell: the guest was killed after {timeout:g} s')
        raise launch_failure.not_started('shell', result)
    if result.returncode != 0:
        if _STARTED in result.stderr:
            raise launch_failure.died('shell', result)
        raise launch_failure.not_started('shell', result)
    if not result.stdout.strip():
        raise RuntimeError('shell: the guest printed no reply')
    try:
        reply = json.loads(result.stdout, object_pairs_hook=_members)
    except ValueError as exc:
        raise RuntimeError('shell: the guest printed a malformed reply') from exc
    if not isinstance(reply, dict) or set(reply) - {_TIMINGS} != {'exit', 'output'}:
        raise RuntimeError('shell: the guest printed a malformed reply')
    status, output = reply['exit'], reply['output']
    if type(status) is not int or not 0 <= status <= _MAX_EXIT_STATUS or not isinstance(output, str):
        raise RuntimeError('shell: the guest printed a malformed reply')
    tool_tracing.record_guest_timings('shell', reply.get(_TIMINGS))
    return status, output


def run_command(sandbox: file_tools.Launcher, argv: Sequence[str], command: str, *, timeout: float) -> tuple[int, str]:
    """Run ``command`` through the shim in a fresh guest of ``sandbox``, for the worker's own use. Blocking.

    Args:
        sandbox: Launches the guest.
        argv: The command that runs the shim in the guest.
        command: What the shim runs under its shell.
        timeout: postern's deadline for the launch; the command is killed ``_KILL_MARGIN_S`` before it.

    Returns:
        The command's exit status and what the shim gives for it as the model's text.

    Raises:
        ValueError: If ``timeout`` is outside what the shim can run a command under.
        RuntimeError: If the launch ended without the shim's reply, as `_reply` tells each way that happens.
    """
    launched = sandbox.run([*argv, str(_command_bound(timeout)), command], timeout=timeout, max_output=MAX_REPLY_BYTES)
    return _reply(launched, timeout)


def _too_long(command: str, error: Exception) -> tools.ToolError | None:
    """The tool error for ``command`` when ``error``, raised by its launch, says it is too long to pass to a guest.

    Returns:
        The tool error, or None when the launch failed for a reason the command does not explain.
    """
    # `execve` answers E2BIG for arguments past its size limits, and the command is the one argument of a launch
    # whose size varies. postern raises `IsolationError` from the `OSError` of the refused spawn.
    refused = error.__cause__
    if isinstance(error, postern.IsolationError) and isinstance(refused, OSError) and refused.errno == errno.E2BIG:
        return tools.ToolError(
            f'shell: the command is too long to pass to the sandbox ({len(command):,} characters); '
            'shorten it, or write it to a script file and run that'
        )
    return None


def make_shell(
    sandbox: file_tools.Launcher, argv: Sequence[str], *, timeout: float = SHELL_TIMEOUT_S
) -> tools.BetaAsyncFunctionTool:
    """Build the ``shell`` tool bound to ``sandbox``.

    Args:
        sandbox: Launches each call in a fresh guest: `postern.Sandbox`, or one behind a launch gate.
        argv: The command that runs the shim in the guest; the command's bound and the command are appended to it.
        timeout: postern's deadline for one launch; the command is killed ``_KILL_MARGIN_S`` before it.

    Raises:
        ValueError: If ``timeout`` is outside what the shim can run a command under.
    """
    bound = _command_bound(timeout)

    @tools.beta_async_tool
    async def shell(command: str, intent: str) -> str:
        """Run a shell command in the sandbox's ``/workspace`` and return its combined output.

        The command runs with no network access and no filesystem outside ``/workspace`` (persisted across
        calls). Every process the command starts is killed when the call ends. Reach the allowlisted internal
        services in code mode — write Python and run it (``python3 -c '…'`` or ``python3 script.py``).
        ``intent`` is a short present-tense phrase naming what the command does; it is shown to the user as
        this action's label.
        """
        if '\0' in command:
            _logger.info('shell [%s] not launched: a NUL character in the command', intent)
            raise tools.ToolError(_NUL_IN_COMMAND)
        launch = functools.partial(
            sandbox.run, [*argv, str(bound), command], timeout=timeout, max_output=MAX_REPLY_BYTES
        )
        try:
            result = await to_thread.run_sync(launch)
        except launch_gate.NoLaunchError as exc:
            _logger.warning('shell [%s] not launched: %s', intent, type(exc).__name__)
            raise
        except Exception as exc:
            too_long = _too_long(command, exc)
            if too_long is None:
                _logger.warning('shell [%s] launch raised %s', intent, type(exc).__name__)
                raise launch_failure.fault('shell', exc) from None
            _logger.info('shell [%s] not launched: the command is too long', intent)
            raise too_long from exc
        try:
            status, output = _reply(result, timeout)
        except RuntimeError:
            # The command may have run all the same, so the audit has a line for this call too, saying how its
            # launch ended.
            _logger.warning(
                'shell [%s] no reply: launch exit=%d timed_out=%s truncated=%s',
                intent,
                result.returncode,
                result.timed_out,
                result.truncated,
            )
            raise
        # intent is the model's own label for the action; logging it (with the exit code) gives a
        # worker-side audit of what ran in the sandbox, alongside the BFF's per-event copy.
        _logger.info('shell [%s] exit=%d', intent, status)
        tool_tracing.record_exit_status(status)
        if status != 0:
            raise tools.ToolError(output)
        return output

    return shell
