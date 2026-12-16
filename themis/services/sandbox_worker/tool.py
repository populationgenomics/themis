"""The ``shell`` tool: its declaration, its arguments, and how the worker reads the shim's output.

See sandbox-worker.md §"A shell call has a time limit and streams its output". Every call launches the shim the
guest rootfs ships (``guest/shell.py``) in a fresh guest of the postern sandbox, with the command's time limit and
the command as arguments; ``/workspace`` is the agent's repository, and the agent commits and pushes it itself. The
launch binds the sandbox's hatches, so a ``python3`` the command spawns inherits ``$POSTERN_HATCH`` and can reach
the allowlisted internal services in code mode.

The shim's stdout is a sequence of lines, each one JSON object (`StreamReader`). While the command runs, a line is
a piece of what the command printed, which the worker passes on to the harness. The last line is the reply: the
command's exit status, the text for the model, and whether the shim killed the command at its time limit. A
command that exits 0 is a result, and one that exits non-zero is an error result that carries its output. The shim
writes the text and bounds its size, and it ends the command at its time limit, `KILL_MARGIN_S` before postern's
deadline for the launch: postern's own kill ends the whole guest, after which nothing the command printed could be
reported.

A launch that ends without the shim's reply is not a failing command. The shim says on its stderr that it started,
just before it runs the command, and nothing of the workspace runs before the shim, since the interpreter that runs
it reads no per-user site directory (`worker._GUEST_PYTHON_ENV`). So a launch that exits non-zero without that line,
or that postern kills at its deadline without it, did not run the command: bubblewrap did not start the guest, or
the shim ended before the command. One that exits non-zero with the line may have run the command and ended without
a result. The model is told each in the guest's terms and not in bubblewrap's (`launch_failure`). A launch that
was killed at its deadline after the line, or that exited 0 without a reply, raises
`launch_failure.NoReplyError`, whose message is written for the model.

The launch's stdout is the shim's alone. The command runs in the shim's guest under the shim's uid, and the shim
closes its descriptors to it (``guest/shell.py``), so the lines read here are the shim's. The worker has no secret
to give the shim for a reply to carry: what it hands a launch is its argv, which every process in the guest can
read. Stdout that does not end with the reply is a launch without one.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import errno
import json
from collections.abc import Iterator, Mapping, Sequence

import postern

from themis.services.sandbox_worker import file_tools, launch_failure, tool_tracing

NAME = 'shell'
# What a command gets before the shim kills it when the call asks for nothing else, and the most a call can ask
# for. The default is the figure the hatch's forwarding ceiling and the guest channel's default deadline sit under.
DEFAULT_TIMEOUT_S = 120
MAX_TIMEOUT_S = 30 * 60
DESCRIPTION = (
    "Run a shell command in the sandbox's /workspace and return its combined output.\n\n"
    'Each call runs the command under bash as a new process in a sandbox of its own, so no variable, changed '
    'directory or background process lasts from one call to the next, and every process the command starts is '
    'killed when the call ends. The command can write under /workspace, whose files last across calls, and '
    "under /tmp, which is new in each call. /skills and the system's own directories are read-only. The command "
    'reaches no network outside its sandbox. What it prints is shown to the user while it runs. The command is '
    'ended after '
    f'{DEFAULT_TIMEOUT_S} seconds unless timeout_s asks for more, up to {MAX_TIMEOUT_S}.'
)
# The input schema the model is given for the tool. `arguments` accepts what it describes.
INPUT_SCHEMA: Mapping[str, object] = {
    'type': 'object',
    'properties': {
        'command': {'type': 'string', 'description': 'The command, run under bash in /workspace.'},
        'intent': {
            'type': 'string',
            'description': (
                'A short present-tense phrase that says what the command does. It is shown to the user as this '
                "action's label."
            ),
        },
        'timeout_s': {
            'type': 'integer',
            'minimum': 1,
            'maximum': MAX_TIMEOUT_S,
            'description': (
                f'Seconds the command may run before it is ended: {DEFAULT_TIMEOUT_S} when omitted, '
                f'{MAX_TIMEOUT_S} at most.'
            ),
        },
    },
    'required': ['command', 'intent'],
    'additionalProperties': False,
}

# The shim's `STARTED` (`guest/shell.py`, which no worker module may import): what it writes to its stderr just
# before it runs the command. A launch that exits non-zero or is killed at its deadline without the line never ran
# the command, and what its stderr holds may be bubblewrap's text, host paths included. The command cannot make its
# own failure read that way: the line is on stderr before the command starts.
STARTED = '[shell] started\n'
# The shim's `TIMINGS`, `DATA` and `SKIPPED`: the member of its reply that holds how long it took to start and to
# run the command, and the members of a line that passes a piece of output on.
_TIMINGS = 'timings'
_DATA = 'data'
_SKIPPED = 'skipped'
# The member that the shim's reply has, as true, only for a command that the shim killed at its time limit.
_KILLED = 'killed'
# How far outside the command's time limit postern's deadline for the launch sits: room for the kill, the reply and
# the exit.
KILL_MARGIN_S = 10
# The longest line the shim writes: a piece of its `RELAY_BURST_BYTES` in base64, or a reply of its `INLINE_LIMIT`
# characters, each as at most twelve bytes of JSON, and a few lines of its own. Only a guest that is not running
# the shim writes a longer one.
MAX_LINE_BYTES = 1024 * 1024
# What postern buffers of a launch's stdout and stderr where the worker reads a launch whole (`run_command`).
MAX_REPLY_BYTES = 1024 * 1024
# The most a process's exit status can be, which the shell's status for a signal (128 + its number) stays under.
_MAX_EXIT_STATUS = 255
_NUL_IN_COMMAND = 'shell: the command contains a NUL character, which no command line can carry; remove it'
_NO_REPLY = 'shell: the guest printed no reply'
MALFORMED_REPLY = 'shell: the guest printed a malformed reply'


@dataclasses.dataclass(frozen=True)
class Reply:
    """The shim's reply to one call.

    Attributes:
        status: The command's exit status.
        output: The text for the model.
        killed: Whether the shim killed the command at its time limit. The status does not say it: a command can
            exit with the status of a killed one itself.
    """

    status: int
    output: str
    killed: bool


class ArgumentsError(ValueError):
    """A call's arguments are not what the tool takes. The message is written for the model, which corrects them."""


@dataclasses.dataclass(frozen=True)
class Arguments:
    """One ``shell`` call as the model asked for it.

    Attributes:
        command: What the shim runs under bash.
        intent: The model's label for the action, which the worker logs beside the exit status.
        timeout_s: Seconds the command may run before the shim ends it.
    """

    command: str
    intent: str
    timeout_s: int

    @property
    def launch_timeout(self) -> float:
        """The deadline postern gets for the call's launch, `KILL_MARGIN_S` after the command's own."""
        return self.timeout_s + KILL_MARGIN_S


def arguments(given: Mapping[str, object]) -> Arguments:
    """The call that `given`, the model's arguments, asks for.

    Raises:
        ArgumentsError: A member is missing, unknown or of another type than `INPUT_SCHEMA` gives it, the time
            limit is outside 1 to `MAX_TIMEOUT_S`, or the command holds a NUL character.
    """
    unknown = sorted(set(given) - {'command', 'intent', 'timeout_s'})
    if unknown:
        raise ArgumentsError(f'shell: unknown argument(s) {", ".join(unknown)}; shell takes command, intent, timeout_s')
    command, intent = given.get('command'), given.get('intent')
    if not isinstance(command, str):
        raise ArgumentsError('shell: command is required and is a string')
    if not isinstance(intent, str):
        raise ArgumentsError('shell: intent is required and is a string')
    timeout_s = given.get('timeout_s', DEFAULT_TIMEOUT_S)
    # JSON has one kind of number, so a whole number can arrive as a float, which the schema's `integer` admits.
    if type(timeout_s) is float and timeout_s.is_integer():
        timeout_s = int(timeout_s)
    if type(timeout_s) is not int or not 1 <= timeout_s <= MAX_TIMEOUT_S:
        raise ArgumentsError(f'shell: timeout_s is a whole number of seconds from 1 to {MAX_TIMEOUT_S}')
    if '\0' in command:
        raise ArgumentsError(_NUL_IN_COMMAND)
    return Arguments(command=command, intent=intent, timeout_s=timeout_s)


def argv(shim: Sequence[str], call: Arguments) -> list[str]:
    """The launch's command line: the shim, the command's time limit and the command."""
    return [*shim, str(call.timeout_s), call.command]


@dataclasses.dataclass(frozen=True)
class Skipped:
    """Output that the shim left out before a piece, as `themis.harness.rpc.ToolOutput.Skipped` carries it."""

    bytes: int
    newlines: int
    ends_with_newline: bool


@dataclasses.dataclass(frozen=True)
class Piece:
    """A piece of what the command printed, passed on while the command runs.

    Attributes:
        data: The bytes as the command wrote them.
        skipped: What was left out before `data`, or None.
    """

    data: bytes
    skipped: Skipped | None


def _members(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """A JSON object's members, for ``json.loads``, which would keep the last of a key that repeats.

    Raises:
        ValueError: If a key repeats.
    """
    members = dict(pairs)
    if len(members) != len(pairs):
        raise ValueError('a key repeats')
    return members


def _count(value: object) -> int:
    # A count travels on as a `uint64` of `themis.harness.rpc.ToolOutput.Skipped`.
    if type(value) is not int or not 0 <= value < 2**64:
        raise ValueError('not a count')
    return value


def _piece(line: Mapping[str, object]) -> Piece:
    """The piece that one line of the shim's stdout passes on.

    Raises:
        ValueError: The line is no piece as the shim writes one.
    """
    if set(line) - {_SKIPPED} != {_DATA}:
        raise ValueError('not the members of a piece')
    data = line[_DATA]
    if not isinstance(data, str):
        raise ValueError('the data is no string')
    try:
        decoded = base64.b64decode(data, validate=True)
    except binascii.Error as error:
        raise ValueError('the data is no base64') from error
    if _SKIPPED not in line:
        return Piece(decoded, None)
    skipped = line[_SKIPPED]
    if not isinstance(skipped, dict) or set(skipped) != {'bytes', 'newlines', 'ends_with_newline'}:
        raise ValueError('not the members of what was left out')
    if type(skipped['ends_with_newline']) is not bool:
        raise ValueError('not a flag')
    return Piece(decoded, Skipped(_count(skipped['bytes']), _count(skipped['newlines']), skipped['ends_with_newline']))


class StreamReader:
    """Reads the shim's stdout as it arrives: the pieces of the command's output, then the reply.

    `feed` takes the bytes of stdout in the order they arrive and gives the pieces that they complete. Once the
    launch has ended, `reply` gives what the last line holds. A stdout that is not the shim's makes the reader
    `malformed`: it gives no further piece and has no reply.

    Attributes:
        malformed: Whether stdout held a line that the shim does not write: one longer than `MAX_LINE_BYTES`, one
            that is no JSON object, or a line after the reply.
    """

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._reply: dict[str, object] | None = None
        self.malformed = False

    def feed(self, chunk: bytes) -> Iterator[Piece]:
        """Take the next bytes of the shim's stdout, and give each piece of output that they complete."""
        if self.malformed:
            return
        self._buffer += chunk
        while not self.malformed:
            end = self._buffer.find(b'\n')
            if end < 0:
                self.malformed = len(self._buffer) > MAX_LINE_BYTES
                return
            line = bytes(self._buffer[:end])
            del self._buffer[: end + 1]
            piece = self._line(line)
            if piece is not None:
                yield piece

    def _line(self, line: bytes) -> Piece | None:
        if self._reply is not None or len(line) > MAX_LINE_BYTES:
            self.malformed = True
            return None
        try:
            members = json.loads(line, object_pairs_hook=_members)
            if not isinstance(members, dict):
                raise ValueError('not an object')
            if _DATA not in members:
                self._reply = members
                return None
            return _piece(members)
        except ValueError:
            self.malformed = True
            return None

    def reply(self) -> tuple[Reply, object] | None:
        """The shim's reply and, beside it, the shim's timings as they were printed, or None without a reply.

        A reply is the last line of a stdout that was read whole: none follows it, and no bytes follow its line
        feed.
        """
        if self.malformed or self._buffer or self._reply is None:
            return None
        reply = self._reply
        if set(reply) - {_TIMINGS, _KILLED} != {'exit', 'output'}:
            return None
        status, output = reply['exit'], reply['output']
        if type(status) is not int or not 0 <= status <= _MAX_EXIT_STATUS or not isinstance(output, str):
            return None
        if _KILLED in reply and reply[_KILLED] is not True:
            return None
        return Reply(status, output, killed=_KILLED in reply), reply.get(_TIMINGS)


def reply(result: postern.ProcResult, reader: StreamReader, timeout: float) -> Reply:
    """The shim's reply, read off the launch that ended as `result`.

    The timings the shim prints beside the reply are for the worker: they go on the span of the call in progress
    (`tool_tracing.record_guest_timings`) and are no part of what is returned.

    Args:
        result: How the launch ended, and its stderr. Its stdout is not read here.
        reader: What read the launch's stdout.
        timeout: postern's deadline for the launch, for the message of a launch that was killed at it.

    Raises:
        launch_failure.GuestNotStartedError: If the launch exited non-zero, or was killed at postern's deadline,
            before the shim said it was about to run the command: bubblewrap did not start the guest, or the shim
            ended first. The command did not run. What stderr holds may be bubblewrap's, host paths included, so
            it goes to the log alone.
        launch_failure.GuestDiedError: If the launch exited non-zero after the shim said so: the shim ended
            without a reply, killed for memory, say. Whether the command ran and what it did are not known.
        launch_failure.NoReplyError: If the launch ended without a reply otherwise: it was killed at postern's
            deadline after the shim said so, or its stdout was not the shim's. What the command did is then not
            known from the launch. The message quotes nothing the launch printed to stdout.
    """
    if result.timed_out:
        if STARTED in result.stderr:
            raise launch_failure.NoReplyError(f'shell: the guest was killed after {timeout:g} s')
        raise launch_failure.not_started(NAME, result)
    if result.returncode != 0:
        if STARTED in result.stderr:
            raise launch_failure.died(NAME, result)
        raise launch_failure.not_started(NAME, result)
    read = reader.reply()
    if read is None:
        raise launch_failure.NoReplyError(MALFORMED_REPLY if reader.malformed else _NO_REPLY)
    replied, timings = read
    tool_tracing.record_guest_timings(NAME, timings)
    return replied


def run_command(sandbox: file_tools.Launcher, shim: Sequence[str], command: str, *, timeout: float) -> tuple[int, str]:
    """Run ``command`` through the shim in a fresh guest of ``sandbox``, for the worker's own use. Blocking.

    The launch is read whole once it has ended, and the pieces of the command's output are dropped.

    Args:
        sandbox: Launches the guest.
        shim: The command that runs the shim in the guest.
        command: What the shim runs under its shell.
        timeout: postern's deadline for the launch. The shim ends the command `KILL_MARGIN_S` before it.

    Returns:
        The command's exit status and what the shim gives for it as the model's text.

    Raises:
        ValueError: If ``timeout`` leaves the command no time inside the kill margin.
        launch_failure.NoReplyError: If the launch ended without the shim's reply, or printed more than
            `MAX_REPLY_BYTES`.
        launch_failure.GuestNotStartedError: As `reply` raises it.
        launch_failure.GuestDiedError: As `reply` raises it.
    """
    bound = timeout - KILL_MARGIN_S
    if bound <= 0:
        raise ValueError(f'a shell timeout of {timeout} s leaves nothing inside the {KILL_MARGIN_S} s kill margin')
    launched = sandbox.run([*shim, str(bound), command], timeout=timeout, max_output=MAX_REPLY_BYTES)
    if launched.truncated:
        raise launch_failure.NoReplyError(f'shell: the guest printed more than {MAX_REPLY_BYTES} bytes')
    reader = StreamReader()
    for _ in reader.feed(launched.stdout.encode('utf-8')):
        pass
    replied = reply(launched, reader, timeout)
    return replied.status, replied.output


def too_long(command: str, error: Exception) -> str | None:
    """What the model is told when ``error``, raised by the launch of ``command``, says the command is too long.

    Returns:
        The message, or None when the launch failed for a reason the command does not explain.
    """
    # `execve` answers E2BIG for arguments past its size limits, and the command is the one argument of a launch
    # whose size varies. postern raises `IsolationError` from the `OSError` of the refused spawn.
    refused = error.__cause__
    if isinstance(error, postern.IsolationError) and isinstance(refused, OSError) and refused.errno == errno.E2BIG:
        return (
            f'shell: the command is too long to pass to the sandbox ({len(command):,} characters); '
            'shorten it, or write it to a script file and run that'
        )
    return None
