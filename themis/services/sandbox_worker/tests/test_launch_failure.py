"""What a launch that never ran its program is taken for, and what the agent is told of each kind and of a fault.

The classification is handed the evidence a launch leaves, its status, its stderr and its deadline flag, in the
forms bubblewrap and the launcher produce them. That a real launch produces those forms is for the tests that
launch one (`test_session_integration.py`).
"""

from __future__ import annotations

import logging
import signal

import postern
import pytest

from themis.services.sandbox_worker import launch_failure

_HOST_PATH = '/tmp/themis-hatch-x/files.sock'  # noqa: S108 — text in a message, never opened
# A process that aborted before it became bubblewrap, with a library's line on its stderr.
_ABORTED_BEFORE_EXEC = postern.ProcResult(
    -signal.SIGABRT,
    '',
    'ev_epoll1_linux.cc:373] (event_engine) Epoll1Poller:0x1 encountered epoll_wait error: Bad file descriptor',
)
_SOURCE_GONE = postern.ProcResult(1, '', f"bwrap: Can't find source path {_HOST_PATH}: No such file or directory")
_EVIDENCE = [
    pytest.param(_ABORTED_BEFORE_EXEC, launch_failure.NotStarted.LAUNCHER_KILLED, id='the launcher was aborted'),
    pytest.param(
        postern.ProcResult(-signal.SIGKILL, '', ''), launch_failure.NotStarted.LAUNCHER_KILLED, id='bubblewrap killed'
    ),
    pytest.param(postern.ProcResult(-1, '', ''), launch_failure.NotStarted.LAUNCHER_KILLED, id='status -1'),
    pytest.param(
        postern.ProcResult(128 + signal.SIGKILL, '', ''), launch_failure.NotStarted.GUEST_KILLED, id='the guest killed'
    ),
    # The statuses of a process killed by a signal are those from 129 to 128 plus the last signal's number.
    pytest.param(postern.ProcResult(127, '', ''), launch_failure.NotStarted.UNEXPLAINED, id='status 127'),
    pytest.param(postern.ProcResult(128, '', ''), launch_failure.NotStarted.UNEXPLAINED, id='status 128'),
    pytest.param(postern.ProcResult(129, '', ''), launch_failure.NotStarted.GUEST_KILLED, id='status 129'),
    pytest.param(
        postern.ProcResult(128 + signal.NSIG - 1, '', ''),
        launch_failure.NotStarted.GUEST_KILLED,
        id='the status of the last signal',
    ),
    pytest.param(
        postern.ProcResult(128 + signal.NSIG, '', ''),
        launch_failure.NotStarted.UNEXPLAINED,
        id='the status past the last signal',
    ),
    pytest.param(postern.ProcResult(255, '', ''), launch_failure.NotStarted.UNEXPLAINED, id='status 255'),
    pytest.param(_SOURCE_GONE, launch_failure.NotStarted.BIND_NOT_MADE, id='a bind source is gone'),
    pytest.param(
        postern.ProcResult(1, '', f"bwrap: unrelated warning\nbwrap: Can't find source path {_HOST_PATH}: gone"),
        launch_failure.NotStarted.BIND_NOT_MADE,
        id="a bind's line after another line",
    ),
    pytest.param(
        postern.ProcResult(1, '', f"bwrap: Can't get type of source {_HOST_PATH}: Permission denied"),
        launch_failure.NotStarted.BIND_NOT_MADE,
        id='a bind source cannot be read',
    ),
    pytest.param(
        postern.ProcResult(1, '', f"bwrap: Can't bind mount {_HOST_PATH} on /newroot/run/postern/x: Permission denied"),
        launch_failure.NotStarted.BIND_NOT_MADE,
        id='a bind cannot be mounted',
    ),
    pytest.param(
        postern.ProcResult(124, '', f'bwrap: binding {_HOST_PATH}\n[postern] timed out', timed_out=True),
        launch_failure.NotStarted.DEADLINE,
        id='killed at the deadline',
    ),
    pytest.param(
        postern.ProcResult(1, '', 'bwrap: No permissions to create new namespace'),
        launch_failure.NotStarted.UNEXPLAINED,
        id='bubblewrap failed on something that is no bind',
    ),
    # A bind that was not made is bubblewrap's own status with bubblewrap's own line: neither alone is one.
    pytest.param(
        postern.ProcResult(1, '', f"the entry point quotes bwrap: Can't find source path {_HOST_PATH}"),
        launch_failure.NotStarted.UNEXPLAINED,
        id="status 1, a bind's words in a line that is not bubblewrap's",
    ),
    pytest.param(
        postern.ProcResult(2, '', f"bwrap: Can't find source path {_HOST_PATH}: No such file or directory"),
        launch_failure.NotStarted.UNEXPLAINED,
        id="bubblewrap's line for a bind, another status",
    ),
    pytest.param(postern.ProcResult(2, '', 'usage: file_tool.py'), launch_failure.NotStarted.UNEXPLAINED, id='other'),
]


@pytest.mark.parametrize(('result', 'kind'), _EVIDENCE)
def test_a_launch_is_taken_for_what_its_status_and_stderr_show(
    result: postern.ProcResult, kind: launch_failure.NotStarted
) -> None:
    assert launch_failure.classify(result) is kind


def test_every_kind_has_evidence_here() -> None:
    assert {param.values[1] for param in _EVIDENCE} == set(launch_failure.NotStarted)


@pytest.mark.parametrize(('result', 'kind'), _EVIDENCE)
def test_the_agent_is_told_that_nothing_ran_and_no_cause_the_evidence_does_not_show(
    result: postern.ProcResult, kind: launch_failure.NotStarted, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger=launch_failure.__name__):
        told = str(launch_failure.not_started('shell', result))
    # True of every launch whose program never wrote its start line.
    assert 'nothing ran' in told
    assert 'fault of the platform' in told
    # That the sandbox could not be set up is said only where bubblewrap said a bind was not made.
    assert ('could not be set up' in told) == (kind is launch_failure.NotStarted.BIND_NOT_MADE)
    # No launch binds a file of the session, so none is offered as a cause.
    assert not any(cause in told for cause in ('/data', '/reference', 'storage'))
    # Nothing of the worker's own: bubblewrap's words and the host's paths stay in the log, with the status.
    assert 'bwrap' not in told
    assert _HOST_PATH not in told
    assert 'epoll' not in told
    (line,) = [record.getMessage() for record in caplog.records]
    assert f'status {result.returncode} ' in line
    assert result.stderr in line


@pytest.mark.parametrize(
    ('result', 'name'),
    [
        pytest.param(_ABORTED_BEFORE_EXEC, 'SIGABRT', id='the launcher'),
        pytest.param(postern.ProcResult(128 + signal.SIGKILL, '', ''), 'SIGKILL', id='the guest'),
    ],
)
def test_a_launch_killed_by_a_signal_is_told_with_the_signal(result: postern.ProcResult, name: str) -> None:
    assert name in str(launch_failure.not_started('read', result))


def test_a_signal_without_a_name_is_told_by_its_number() -> None:
    named = {member.value for member in signal.Signals}
    nameless = next(number for number in range(1, 1000) if number not in named)
    told = str(launch_failure.not_started('read', postern.ProcResult(-nameless, '', '')))
    assert f'signal {nameless}' in told


@pytest.mark.parametrize(
    ('error', 'told_as'),
    [
        pytest.param(
            postern.IsolationError(f'cannot start {_HOST_PATH}: [Errno 2] No such file or directory'),
            'the sandbox could not start this call',
            id='postern could not start the launch',
        ),
        pytest.param(
            ConnectionError(f'port forward 7375: cannot hand the listener to {_HOST_PATH!r}: [Errno 111]'),
            'the sandbox could not start this call',
            id='postern could not hand the port over',
        ),
        pytest.param(
            ChildProcessError('bwrap (pid 4242) was reaped by something else in this process'),
            'what the tool did is not known',
            id='the launch was lost',
        ),
    ],
)
def test_a_launch_that_raised_in_the_worker_is_told_as_a_fault_of_the_platform_and_logged_whole(
    error: Exception, told_as: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger=launch_failure.__name__):
        told = str(launch_failure.fault('grep', error))
    assert told.startswith('grep: ')
    assert told_as in told
    assert 'fault of the platform' in told
    # Nothing of the worker's own: postern's words, the host's paths and its process ids stay in the log.
    assert not any(own in told for own in (_HOST_PATH, '4242', '7375', 'bwrap', 'Errno'))
    (record,) = caplog.records
    assert record.exc_info is not None
    assert record.exc_info[1] is error


def test_a_launch_that_shows_no_cause_is_told_with_its_status_alone() -> None:
    told = str(launch_failure.not_started('grep', postern.ProcResult(2, '', 'usage: file_tool.py')))
    assert 'status 2' in told
