"""A launch that ended without its program's own result, told to the agent without the worker's own paths.

bubblewrap sets up every bind before it starts the guest, and when one fails it exits with a message that names
the host path it could not bind: a directory of the guest root, the file tools' request directory, or the socket of
a hatch, at a path of the worker's own, which the guest never sees.

Each tool's guest program writes a start line once it is running, and nothing of the workspace runs before that
program (`worker._GUEST_PYTHON_ENV`). So a failed launch without the line never ran the program, and one with the
line and no result ran it and died. The two are told apart, in the guest's terms, and what the launch wrote to
stderr goes to the worker's log.

A launch without the line is told by what its status, its stderr and its deadline flag show (`NotStarted`), and
the agent is given no cause that those do not show. The status is read as the launch produces it. bubblewrap exits
1 with a line of its own, prefixed `bwrap: `, when it cannot set the sandbox up. A status of 128 plus a signal's
number is that of a process in the sandbox that the signal killed: the guest's init, postern's static program
`postern-init`, exits with it when its child, the tool's program, is killed, and bubblewrap passes the init's status
on, or ends with that status itself when the init is killed. A negative status is the launcher's, for a process that
was itself killed by a signal: bubblewrap, or postern's launch program before it became bubblewrap.

A launch can also fail in the worker, before there is a result to read: postern raises when it cannot start
bubblewrap, hold the guest's first process, or open and hand over the port of the file channel, and its messages
name the worker's own paths and process ids. Such a failure is the platform's and never the call's, so the agent is
told that much and no more (`LaunchFaultError`), and the error itself goes to the worker's log, with its traceback,
once (`fault`).
"""

from __future__ import annotations

import enum
import logging
import re
import signal

import postern

# bubblewrap's lines for a bind it could not make: the source is gone, cannot be read, or cannot be mounted.
_BIND_NOT_MADE = re.compile(r"^bwrap: Can't (?:find source path|get type of source|bind mount) ", re.MULTILINE)
_BUBBLEWRAP_FAILED = 1
# A launch's status for a process in the sandbox that a signal killed is this plus the signal's number.
_KILLED_BASE = 128
_PLATFORM_FAULT = 'This is a fault of the platform and not of the call.'

_logger = logging.getLogger(__name__)


class GuestNotStartedError(RuntimeError):
    """A launch ended before the tool's program ran in the guest. The message reaches the agent as it is."""


class GuestDiedError(RuntimeError):
    """A tool's program started in the guest and ended without its result. The message reaches the agent as it is."""


class LaunchFaultError(RuntimeError):
    """A launch failed in the worker and gave no result to read. The message reaches the agent as it is."""


class NotStarted(enum.Enum):
    """What a launch that ended before the tool's program ran shows of why.

    Attributes:
        DEADLINE: The launcher killed the launch at its deadline.
        LAUNCHER_KILLED: The process the launcher started was killed by a signal.
        GUEST_KILLED: The status is that of a process in the sandbox that was killed by a signal.
        BIND_NOT_MADE: bubblewrap could not make one of the launch's binds.
        UNEXPLAINED: Any other status, which shows no more than itself.
    """

    DEADLINE = 'deadline'
    LAUNCHER_KILLED = 'launcher_killed'
    GUEST_KILLED = 'guest_killed'
    BIND_NOT_MADE = 'bind_not_made'
    UNEXPLAINED = 'unexplained'


def classify(result: postern.ProcResult) -> NotStarted:
    """What `result`, of a launch whose program never wrote its start line, shows of why it ended."""
    if result.timed_out:
        return NotStarted.DEADLINE
    if result.returncode < 0:
        return NotStarted.LAUNCHER_KILLED
    if _KILLED_BASE < result.returncode < _KILLED_BASE + signal.NSIG:
        return NotStarted.GUEST_KILLED
    if result.returncode == _BUBBLEWRAP_FAILED and _BIND_NOT_MADE.search(result.stderr):
        return NotStarted.BIND_NOT_MADE
    return NotStarted.UNEXPLAINED


def _signal_name(number: int) -> str:
    try:
        return signal.Signals(number).name
    except ValueError:
        return f'signal {number}'


def _not_started_message(tool_name: str, result: postern.ProcResult) -> str:
    """What the agent is told of a launch that `classify` puts in each class: what is known, and no cause beyond it."""
    match classify(result):
        case NotStarted.DEADLINE:
            return (
                f'{tool_name}: the launch for this call was stopped at its time limit before the tool had started, '
                f'so nothing ran. {_PLATFORM_FAULT}'
            )
        case NotStarted.LAUNCHER_KILLED:
            return (
                f'{tool_name}: the process that sets up the sandbox for this call was killed by '
                f'{_signal_name(-result.returncode)} before the tool started, so nothing ran. {_PLATFORM_FAULT}'
            )
        case NotStarted.GUEST_KILLED:
            return (
                f'{tool_name}: the launch for this call ended with status {result.returncode}, the status of a '
                f'process in the sandbox that was killed by {_signal_name(result.returncode - _KILLED_BASE)}, '
                f'before the tool started, so nothing ran. {_PLATFORM_FAULT}'
            )
        case NotStarted.BIND_NOT_MADE:
            return f'{tool_name}: the sandbox for this call could not be set up, so nothing ran. {_PLATFORM_FAULT}'
        case NotStarted.UNEXPLAINED:
            return (
                f'{tool_name}: the launch for this call ended with status {result.returncode} before the tool '
                f'started, so nothing ran. {_PLATFORM_FAULT}'
            )


def not_started(tool_name: str, result: postern.ProcResult) -> GuestNotStartedError:
    """The error for a call of `tool_name` whose launch produced `result` without its program running.

    Args:
        tool_name: The tool the agent called.
        result: What the launch ended with. Its stderr is logged and is no part of the error.
    """
    _logger.error(
        '%s: the launch ended with status %d before the guest ran (%s): %s',
        tool_name,
        result.returncode,
        classify(result).value,
        result.stderr.strip(),
    )
    return GuestNotStartedError(_not_started_message(tool_name, result))


def fault(tool_name: str, error: Exception) -> LaunchFaultError:
    """The error for a call of `tool_name` whose launch raised `error` in the worker.

    postern raises `postern.IsolationError` where it could not start a launch or open the launch's port, and
    `ConnectionError` where it could not hand the port's listener over, as when the file channel's process is gone.
    Both come before the guest runs. Any other error says nothing of how far the launch got.

    The log record made here is the one place that holds `error` with its traceback. The caller raises what is
    returned with `from None`, so the session runner's own record of the tool's error, which has the traceback of
    whatever the tool raised and of that error's causes, does not hold it a second time.

    Args:
        tool_name: The tool the agent called.
        error: What the launch raised. It is logged with its traceback and is no part of the error.
    """
    _logger.error('%s: the launch failed in the worker (%s)', tool_name, type(error).__name__, exc_info=error)
    if isinstance(error, (postern.IsolationError, ConnectionError)):
        return LaunchFaultError(f'{tool_name}: the sandbox could not start this call. {_PLATFORM_FAULT}')
    return LaunchFaultError(
        f'{tool_name}: the launch for this call failed in the worker, so what the tool did is not known: it may '
        f'have changed a file or changed nothing. {_PLATFORM_FAULT}'
    )


def died(tool_name: str, result: postern.ProcResult) -> GuestDiedError:
    """The error for a call of `tool_name` whose program started and ended as `result`, without its own result.

    Args:
        tool_name: The tool the agent called.
        result: What the launch ended with. Its stderr is logged and is no part of the error.
    """
    _logger.error(
        '%s: the guest started and ended with status %d without a result: %s',
        tool_name,
        result.returncode,
        result.stderr.strip(),
    )
    return GuestDiedError(
        f'{tool_name}: the tool started in the sandbox and ended with status {result.returncode} before it '
        'answered, so what it did is not known: it may have changed a file or changed nothing. This is a fault of '
        'the platform and not of the call.'
    )
