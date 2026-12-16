"""The shim the worker launches for one ``shell`` call, in a guest of its own.

Guest-side: shipped into the guest rootfs as ``themis/agent/shell.py`` and run by path under ``python3 -I``, so
neither the working directory nor this file's directory is on the import path. It runs one command under
``/bin/bash`` in the guest's working directory, with stdout and stderr merged into one stream in the order written,
and bounds the command's runtime and how much of its output goes back to the model.

The arguments are the command's bound in seconds and the command. This program's stdout is a sequence of lines,
each one JSON object. While the command runs, a line is a piece of what the command printed,
``{"data": <the bytes in base64>, "skipped": {"bytes": ..., "newlines": ..., "ends_with_newline": ...}}``, where
``skipped`` is there only when output was left out before the piece (`_Relay`). The last line is the result,
``{"exit": <status>, "output": <text for the model>, "timings": {"startup_s": ..., "run_s": ...}}``, after which
this program exits 0 whatever the command's status was. The timings are for the worker's trace and never for the
model: the seconds from this program's first statement to the start of the command, and the seconds until the
command's result was ready. The result has ``"killed": true`` as well, for the worker's log, only where this
program killed the command at its bound: the status does not say it, since a command can exit with `KILLED` itself.
The command writes to a pipe this program reads, never to this program's own stdout or stderr, so a launch that
exits non-zero or prints no result line did not run the command to a result.

The pieces are for whoever watches the run, and the model reads the result alone. They are passed on at a bounded
rate: a command can print faster and longer than anyone reads, so output past the rate is left out of the pieces
and counted, and the next piece says how much was left out before it. The result's text is unaffected by that.

Nor can the command reach those two descriptors by another route. It runs as this program's uid, which on Linux
could open them through ``/proc/<pid>/fd`` and write a reply of its own. So before it starts the command this
program marks itself non-dumpable (`_seal`), which closes its descriptors, memory and environment under ``/proc``
to every process without ``CAP_SYS_PTRACE``, and the guest has no capability. The one other holder of the
descriptors in the guest is postern's init, which does the same for itself.

Just before it starts the command, this program writes `STARTED` to its stderr, having checked that the shell's
executable is there. Without that line the command did not start, which the worker reads off a launch that exited
non-zero or that its launcher killed at the deadline. With the line the command may have run: a shell that could
not be started after it reads the same as one that was.

What the text holds depends on the command's status and on how much it printed, counted in characters of the output
decoded as UTF-8 with undecodable bytes replaced:

- Status 0 and at most `INLINE_LIMIT` characters: the output.
- Status 0 and more: the output is kept in a file under `OUTPUT_DIRECTORY`, cut at `FILE_LIMIT_BYTES` bytes, and the
  text names the size in characters and lines and the file, and ends with the first `PREVIEW` characters.
  The directory holds the `FILES_KEPT` most recent of these files, and an older one is removed only once a new one
  is kept. When the file cannot be kept the text says so, names the directory and ends with the first
  `INLINE_LIMIT` characters.
- Any other status: at most `FAILURE_LIMIT` characters, which are the output if it fits and otherwise its two ends
  around a line naming how much was left out, then the status. No file is kept, and one that cannot be removed is
  named in the text.

The command is killed with its whole process group once it has run for its bound, which reads as status `KILLED` and
a line naming the bound. The command runs with Python's output unbuffered: a ``python3`` whose stdout is a pipe
holds its prints in a block buffer, and a kill would lose them. Whatever the command printed before the kill is in
the result.

The shell does not wait for a process substitution or a background job. What it left running gets `SETTLE_S` after
the shell's exit to end its output and is killed then, and the text says so when the output was still open.
"""

from __future__ import annotations

import time

# Read above the other imports, whose time it is there to count.
_ENTERED = time.monotonic()

import base64
import codecs
import contextlib
import ctypes
import dataclasses
import errno
import io
import json
import os
import pathlib
import re
import selectors
import signal
import stat
import subprocess
import sys
import threading
import uuid
from collections.abc import Callable, Sequence
from typing import Literal, NotRequired, TypedDict

# What this program writes to its stderr once it is about to start the command.
STARTED = '[shell] started\n'
# The printed reply's member that holds the timings.
TIMINGS = 'timings'
SHELL = '/bin/bash'
INLINE_LIMIT = 30_000
PREVIEW = 2_000
FAILURE_LIMIT = 10_000
# The workspace is held in the worker's memory, so the kept files are bounded in size and in number: together they
# take 50 MB at most, and the file of a command still running 5 MB more.
FILE_LIMIT_BYTES = 5_000_000
FILES_KEPT = 10
# Git-ignored by the repository's own `.gitignore` and refused by the push hook, so it lasts as long as the run.
OUTPUT_DIRECTORY = '/workspace/scratch/shell-output'
KILLED = 124
NO_OUTPUT = '(no output)'
# How long after the shell's exit its output may take to end, for what the shell started and did not wait for.
SETTLE_S = 0.5
LEFT_RUNNING = (
    '[shell] processes of the command were still running after it ended and were killed, so the output may be '
    'incomplete; `wait` in the command makes it wait for them'
)
# The members of a line that passes a piece of the command's output on.
DATA = 'data'
SKIPPED = 'skipped'
# How much output is passed on at once after a quiet stretch, and how fast the allowance for more grows. A command
# that prints at the rate for its whole bound of 30 minutes has about 14 MiB passed on.
RELAY_BURST_BYTES = 64 * 1024
RELAY_BYTES_PER_S = 8 * 1024
# Once output was left out, nothing more is passed on until the allowance has grown to this, so a command that
# prints without pause gets a few larger pieces each second and not one of a few bytes at every read.
RELAY_RESUME_BYTES = 4 * 1024
# The least time between two writes of pieces.
RELAY_INTERVAL_S = 0.2
_CHUNK_BYTES = 64 * 1024
# The most a pipe holds: Linux lets a process without privilege grow one to 1 MiB.
_PIPE_CAPACITY = 1024 * 1024
_KEPT_NAME = re.compile(r'[0-9a-f]{32}\.txt')
_PR_SET_DUMPABLE = 4  # linux/prctl.h


class Reply(TypedDict):
    """The command's status and the text the model is given for it, which this program prints beside its timings.

    ``killed`` is there only for a command that this program killed at its bound.
    """

    exit: int
    output: str
    killed: NotRequired[Literal[True]]


@dataclasses.dataclass(frozen=True)
class _Ended:
    """How a command ended.

    Attributes:
        status: Its exit status.
        killed: Whether this program killed it at its bound.
        left_running: Whether processes it started still held its output open when the wait for them was over.
    """

    status: int
    killed: bool
    left_running: bool


def _reason(exc: OSError) -> str:
    return exc.strerror or type(exc).__name__


def _prune(kept: pathlib.Path, others: int) -> None:
    """Remove all but the ``others`` most recently written of the kept files beside ``kept``, which stays.

    A file under another name is the model's own and stays too.
    """
    directory = kept.parent
    written: list[tuple[int, str]] = []
    with os.scandir(directory) as entries:
        for entry in entries:
            if entry.name == kept.name or not _KEPT_NAME.fullmatch(entry.name):
                continue
            try:
                status = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISREG(status.st_mode):
                written.append((status.st_mtime_ns, entry.name))
    written.sort()
    for _, name in written[: max(len(written) - others, 0)]:
        (directory / name).unlink(missing_ok=True)


class _Capture:
    """The command's output as it arrives, held in bounded memory whatever its size.

    Attributes:
        total: How many characters the command has printed.
        lines: How many lines they make, where a last line without a newline counts as one.
        head: The first `INLINE_LIMIT` of them.
        tail: The last `FAILURE_LIMIT` of them.
        file: The file the output is kept in, from the moment it outgrows `INLINE_LIMIT`.
        kept: How many characters `file` holds.
        file_error: Why the output is in no file, when it outgrew `INLINE_LIMIT` and is in none.
        remove_error: Why `file` is still there, when it was to be removed and could not be.
    """

    def __init__(self, directory: pathlib.Path) -> None:
        """Start with no output; a kept file goes under ``directory``, which is created when first needed."""
        self.directory = directory
        self.total = 0
        self.lines = 0
        self.head = ''
        self.tail = ''
        self.file: pathlib.Path | None = None
        self.kept = 0
        self.file_error: str | None = None
        self.remove_error: str | None = None
        self._decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        self._writer: io.BufferedWriter | None = None
        self._room = FILE_LIMIT_BYTES
        self._newlines = 0

    def feed(self, chunk: bytes, *, final: bool = False) -> None:
        """Take the next bytes of output; ``final`` says none follow, so an unfinished character is replaced."""
        text = self._decoder.decode(chunk, final)
        if not text:
            return
        seen = self.total
        self.total += len(text)
        self._newlines += text.count('\n')
        self.lines = self._newlines + (0 if text.endswith('\n') else 1)
        if self.total > INLINE_LIMIT:
            # Until now `head` held everything, so the file starts whole.
            self._keep(text if seen > INLINE_LIMIT else self.head + text)
        if seen < INLINE_LIMIT:
            self.head += text[: INLINE_LIMIT - seen]
        self.tail = (self.tail + text)[-FAILURE_LIMIT:]

    def finish(self, *, keep_file: bool) -> None:
        """Take the output as complete, and close the file or, without ``keep_file``, remove it.

        A file that is kept takes the place of the oldest when `FILES_KEPT` are there already. Neither can fail: a
        file that cannot be kept leaves `file_error`, and one that cannot be removed leaves `remove_error`.
        """
        self.feed(b'', final=True)
        if self._writer is None or self.file is None:
            return
        if not keep_file:
            with contextlib.suppress(OSError):
                self._writer.close()
            self._writer = None
            try:
                self.file.unlink(missing_ok=True)
            except OSError as exc:
                self.remove_error = _reason(exc)
            else:
                self.file = None
            return
        try:
            # A write to a file the command has removed succeeds, so only its name can tell.
            in_place = os.path.samestat(os.fstat(self._writer.fileno()), os.stat(self.file, follow_symlinks=False))
            self._writer.close()
        except FileNotFoundError:
            in_place = False
        except OSError as exc:
            self._give_up(_reason(exc))
            return
        if not in_place:
            self._give_up('it was removed while the command ran')
            return
        self._writer = None
        try:
            _prune(self.file, FILES_KEPT - 1)
        except OSError as exc:
            self._give_up(_reason(exc))

    def _keep(self, text: str) -> None:
        if self.file_error is not None or self._room == 0:
            return
        data = text.encode('utf-8')
        room = self._room - len(data)
        if room < 0:
            # The cut can fall inside a character, and decoding drops the bytes of one that is cut.
            text = data[: self._room].decode('utf-8', 'ignore')
            data = text.encode('utf-8')
            room = 0
        try:
            if self._writer is None:
                self.directory.mkdir(parents=True, exist_ok=True)
                self.file = self.directory / f'{uuid.uuid4().hex}.txt'
                self._writer = open(self.file, 'xb')  # noqa: SIM115
            self._writer.write(data)
        except OSError as exc:
            self._give_up(_reason(exc))
            return
        self._room = room
        self.kept += len(text)

    def _give_up(self, reason: str) -> None:
        """Have no file: the command has run, so its result still goes back, saying why the output is in none."""
        self.file_error = reason
        with contextlib.suppress(OSError):
            if self._writer is not None:
                self._writer.close()
        with contextlib.suppress(OSError):
            if self.file is not None:
                self.file.unlink(missing_ok=True)
        self._writer = None
        self.file = None


class _Piece:
    """One piece of output to pass on, and what was left out before it."""

    def __init__(self) -> None:
        self.skipped_bytes = 0
        self.skipped_newlines = 0
        self.skipped_ends_with_newline = False
        self.data = bytearray()

    def line(self) -> bytes:
        """The piece as one line of this program's stdout."""
        members: dict[str, object] = {DATA: base64.b64encode(self.data).decode('ascii')}
        if self.skipped_bytes:
            members[SKIPPED] = {
                'bytes': self.skipped_bytes,
                'newlines': self.skipped_newlines,
                'ends_with_newline': self.skipped_ends_with_newline,
            }
        return json.dumps(members).encode('ascii') + b'\n'


class _Relay:
    """Passes the command's output on while the command runs, at a bounded rate.

    An allowance of bytes grows at `RELAY_BYTES_PER_S` up to `RELAY_BURST_BYTES`. Output within the allowance is
    queued as pieces, and `flush` writes what is queued at most every `RELAY_INTERVAL_S`. Output past the allowance
    is left out and counted, and the piece that follows says how much was left out before it.
    """

    def __init__(self, write: Callable[[bytes], None], clock: Callable[[], float] = time.monotonic) -> None:
        """Pass pieces to `write`, which takes whole lines, by the time `clock` gives in seconds."""
        self._write = write
        self._clock = clock
        self._allowance = float(RELAY_BURST_BYTES)
        self._grown_at = clock()
        self._written_at = self._grown_at - RELAY_INTERVAL_S
        self._skipping = False
        self._pieces: list[_Piece] = []

    def feed(self, chunk: bytes) -> None:
        """Take the next bytes of the command's output."""
        now = self._clock()
        self._allowance = min(RELAY_BURST_BYTES, self._allowance + (now - self._grown_at) * RELAY_BYTES_PER_S)
        self._grown_at = now
        if self._skipping and self._allowance >= RELAY_RESUME_BYTES:
            self._skipping = False
        taken = 0 if self._skipping else min(len(chunk), int(self._allowance))
        if taken:
            self._allowance -= taken
            self._open_piece().data += chunk[:taken]
        if taken < len(chunk):
            self._skip(chunk[taken:])

    def _open_piece(self) -> _Piece:
        if not self._pieces:
            self._pieces.append(_Piece())
        return self._pieces[-1]

    def _skip(self, left_out: bytes) -> None:
        # What is left out goes before the data of a piece, so data that is queued already ends its piece.
        if not self._pieces or (not self._skipping and self._pieces[-1].data):
            self._pieces.append(_Piece())
        self._skipping = True
        piece = self._pieces[-1]
        piece.skipped_bytes += len(left_out)
        piece.skipped_newlines += left_out.count(b'\n')
        piece.skipped_ends_with_newline = left_out.endswith(b'\n')

    def due_in(self) -> float | None:
        """The seconds until queued pieces may be written, or None while nothing is queued."""
        if not self._pieces:
            return None
        return max(0.0, self._written_at + RELAY_INTERVAL_S - self._clock())

    def flush(self, *, final: bool = False) -> None:
        """Write the queued pieces if the interval since the last write has passed, or at any time when `final`."""
        if not self._pieces or (not final and self.due_in()):
            return
        pieces, self._pieces = self._pieces, []
        self._written_at = self._clock()
        self._write(b''.join(piece.line() for piece in pieces))


class _Output:
    """Where the command's output goes as it is read: into the capture for the result, and on through the relay."""

    def __init__(self, capture: _Capture, relay: _Relay) -> None:
        self._capture = capture
        self.relay = relay

    def feed(self, chunk: bytes) -> None:
        """Take the next bytes of output."""
        self._capture.feed(chunk)
        self.relay.feed(chunk)


def _announce_exit(process: subprocess.Popen[bytes], announce: int) -> None:
    process.wait()
    os.close(announce)


def _follow(output: int, exited: int, capture: _Output, deadline: float, settle: float) -> tuple[bool, bool]:
    """Feed ``capture`` from ``output`` until the shell has exited and its output has ended, or time is up.

    The relay's queued pieces are written between the reads, also while the command prints nothing.

    The shell does not wait for a process substitution or a background job, and either can hold the pipe open past
    the shell's exit. So the output gets ``settle`` seconds after the exit to end, and is left there if it has not.

    Returns:
        Whether the shell was still running at ``deadline``, and whether its output had yet to end when the wait was
        over.
    """
    running, flowing = True, True
    with selectors.DefaultSelector() as selector:
        selector.register(output, selectors.EVENT_READ)
        selector.register(exited, selectors.EVENT_READ)
        while running or flowing:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            due = capture.relay.due_in()
            ready = {key.fd for key, _ in selector.select(remaining if due is None else min(remaining, due))}
            capture.relay.flush()
            if exited in ready:
                selector.unregister(exited)
                running = False
                deadline = time.monotonic() + settle
            if output in ready:
                chunk = os.read(output, _CHUNK_BYTES)
                if chunk:
                    capture.feed(chunk)
                else:
                    selector.unregister(output)
                    flowing = False
    return running, flowing


def _read_ready(output: int, capture: _Output) -> bool:
    """Feed ``capture`` what ``output`` holds, without waiting for more.

    Returns:
        Whether the output ended there. It did not if the pipe was left open, or gave more than a pipe can hold,
        which only a process still writing to it explains.
    """
    read = 0
    with selectors.DefaultSelector() as selector:
        selector.register(output, selectors.EVENT_READ)
        while read <= _PIPE_CAPACITY and selector.select(0):
            chunk = os.read(output, _CHUNK_BYTES)
            if not chunk:
                return True
            capture.feed(chunk)
            read += len(chunk)
    return False


def _execute(command: str, bound: float, settle: float, capture: _Output) -> _Ended:
    """Run ``command`` for at most ``bound`` seconds, its output into ``capture``."""
    deadline = time.monotonic() + bound
    # The command is the model's own, and running it is what the guest is for. Its pid is its process group.
    with subprocess.Popen(  # noqa: S603
        [SHELL, '-c', '--', command],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        env=dict(os.environ, PYTHONUNBUFFERED='1'),
    ) as process:
        assert process.stdout is not None  # noqa: S101
        output = process.stdout.fileno()
        exited, announce = os.pipe()
        waiter = threading.Thread(target=_announce_exit, args=(process, announce))
        try:
            waiter.start()
            running, flowing = _follow(output, exited, capture, deadline, settle)
            # A pipe no process holds open gives all it has and then its end without a wait, however late it is
            # read, so a slow reader is not mistaken for a process left running.
            left_running = not running and flowing and not _read_ready(output, capture)
        finally:
            # After a normal exit too: nothing the command left running holds the pipe or outlives the call. A group
            # that is gone answers ESRCH, and one of zombies alone answers EPERM on macOS.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
            if waiter.ident is not None:
                waiter.join()
            os.close(exited)
        _read_ready(output, capture)
    status = process.returncode
    if running and status == -signal.SIGKILL:
        return _Ended(KILLED, killed=True, left_running=False)
    return _Ended(status if status >= 0 else 128 - status, killed=False, left_running=left_running)


def _shown(text: str) -> str:
    text = text.rstrip('\n')
    return text if text.strip() else ''


def _succeeded(capture: _Capture, ended: _Ended) -> str:
    """The text for a command that exited 0."""
    notes = [LEFT_RUNNING] if ended.left_running else []
    if capture.total <= INLINE_LIMIT:
        return '\n'.join([_shown(capture.head) or NO_OUTPUT, *notes])
    lines = f'{capture.lines:,} line' if capture.lines == 1 else f'{capture.lines:,} lines'
    size = (
        f'[shell] the output is {capture.total:,} characters in {lines}, '
        f'more than the {INLINE_LIMIT:,} characters returned inline'
    )
    if capture.file is None:
        lost = (
            f'{size}; the full output could not be kept in a file under {capture.directory} ({capture.file_error}); '
            f'its first {INLINE_LIMIT:,} characters follow'
        )
        return '\n'.join([lost, *notes, capture.head])
    if capture.kept < capture.total:
        where = f'its first {capture.kept:,} characters are in {capture.file} and the rest was discarded'
    else:
        where = f'all of it is in {capture.file}'
    preview = f'[shell] its first {PREVIEW:,} characters follow'
    return '\n'.join([f'{size}; {where}', preview, *notes, capture.head[:PREVIEW]])


def _two_ends(capture: _Capture, room: int) -> str:
    """The output's head and tail around a line naming what lies between them, ``room`` characters in all."""
    omitted = capture.total - room
    while True:
        marker = f'\n[shell] {omitted:,} characters left out\n'
        shown = room - len(marker)
        if capture.total - shown == omitted:
            break
        omitted = capture.total - shown
    first = shown // 2
    return capture.head[:first] + marker + capture.tail[first - shown :]


def _failed(capture: _Capture, ended: _Ended, bound: float) -> str:
    """The text for a command that exited non-zero or was killed, `FAILURE_LIMIT` characters at most."""
    closing: list[str] = []
    if ended.killed:
        closing.append(f'[shell] command killed after {bound:g} s')
    if ended.left_running:
        closing.append(LEFT_RUNNING)
    if capture.remove_error is not None:
        closing.append(
            f'[shell] the output was left in {capture.file}, which could not be removed ({capture.remove_error})'
        )
    closing.append(f'[exit] {ended.status}')
    trailer = '\n'.join(closing)
    room = FAILURE_LIMIT - len(trailer) - 1
    body = _shown(capture.head if capture.total <= room else _two_ends(capture, room))
    return f'{body}\n{trailer}' if body else trailer


def _discard(_line: bytes) -> None:
    """Take a line of pieces and pass it on to nobody."""


def run(
    command: str,
    *,
    bound: float,
    settle: float,
    directory: pathlib.Path,
    relay: Callable[[bytes], None] = _discard,
) -> Reply:
    """Run ``command`` under bash and give its status and the text the model is given for it.

    Args:
        command: The model's command, passed to ``bash -c`` as one argument.
        bound: Seconds the command may run before it is killed with its process group.
        settle: Seconds the output may take to end once the command has exited, before what it left running is
            killed.
        directory: Where an output longer than `INLINE_LIMIT` is kept.
        relay: Takes the lines that pass the command's output on while it runs (`_Relay`). Every piece has
            been given to it when this returns.
    """
    capture = _Capture(directory)
    passing_on = _Relay(relay)
    try:
        ended = _execute(command, bound, settle, _Output(capture, passing_on))
    except BaseException:
        capture.finish(keep_file=False)
        raise
    passing_on.flush(final=True)
    capture.finish(keep_file=ended.status == 0)
    if ended.status == 0:
        return {'exit': 0, 'output': _succeeded(capture, ended)}
    reply: Reply = {'exit': ended.status, 'output': _failed(capture, ended, bound)}
    if ended.killed:
        reply['killed'] = True
    return reply


def _seal() -> None:
    """Deny every process that lacks ``CAP_SYS_PTRACE`` this process's descriptors, memory and environment.

    Raises:
        OSError: If the kernel refuses, which leaves this program's stdout open to the command.
    """
    if ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _require_shell() -> None:
    """Pass when `SHELL` is a file this process may execute.

    Raises:
        FileNotFoundError: If it is no file.
        PermissionError: If this process may not execute it.
    """
    if not os.path.isfile(SHELL):
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), SHELL)
    if not os.access(SHELL, os.X_OK):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), SHELL)


def _write_out(lines: bytes) -> None:
    """Write whole lines to this program's stdout at once, so that the worker reads each piece as it is made."""
    sys.stdout.buffer.write(lines)
    sys.stdout.buffer.flush()


def main(argv: Sequence[str]) -> None:
    """Run the command ``argv`` names under the bound it names, and print the pieces of its output and the reply.

    Raises:
        SystemExit: If ``argv`` is not a bound and a command.
        ValueError: If the bound is not a number.
        OSError: If the shell cannot be executed, or this process cannot be closed to the command.
    """
    if len(argv) != 2:
        raise SystemExit('usage: shell.py BOUND_SECONDS COMMAND')
    bound = float(argv[0])
    _require_shell()
    # The guest is Linux. Elsewhere there is no `/proc/<pid>/fd` for a command to open.
    if sys.platform == 'linux':
        _seal()
    sys.stderr.write(STARTED)
    sys.stderr.flush()
    started = time.monotonic()
    reply = run(argv[1], bound=bound, settle=SETTLE_S, directory=pathlib.Path(OUTPUT_DIRECTORY), relay=_write_out)
    timings = {'startup_s': started - _ENTERED, 'run_s': time.monotonic() - started}
    _write_out(json.dumps({**reply, TIMINGS: timings}).encode('ascii') + b'\n')


if __name__ == '__main__':
    main(sys.argv[1:])
