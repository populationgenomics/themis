"""The tool calls that the harness forwards: each one queued, run in one guest launch, and answered.

See sandbox-worker.md §"At most four guests run at once" and agent-harness.md §"A tool call, end to end". The
harness sends a call as ``HarnessHost.RunTool`` and `ToolCalls.run` carries it out on the hatch's thread for that
rpc: it waits for one of `GUEST_SLOTS` places, passes the launch gate, runs the call in a fresh guest, and gives
the messages of the reply, which are the pieces of a ``shell`` command's output while it runs and then one result.

A call's time limit counts from its launch, so the wait for a place is no part of it. The gate's check is made
when the call has its place, immediately before the launch.

What the model reads is the result, and the worker bounds it (`bounded`). A text over the bound keeps its head and
its tail around a line that says how much was left out, and a remark on the result says so as well. An image over
the bound becomes an error. A result therefore stays below what the harness's client takes as a reply
(`harness_hatch.MAX_MESSAGE_BYTES`). It can be larger than a request that the hatch takes, so the harness fits an
image before it stores one.

Failures of a call are results too, so that the model reads them: arguments that the tool does not take, a gate
that did not pass, a launch that ended without the tool's reply, a launch that the worker could not start. Three
things are no result. A call that the harness cancelled has nobody to answer. A call that arrives while the
execution ends, or that the end cuts off, ends with a status (`ExecutionEndingError`). And a call that arrives
during the exchange that ends a run is a fault of the harness (`RunEndingError`).

A call holds a thread of the hatch for its whole length, the wait for a place included.
"""

from __future__ import annotations

import collections
import contextlib
import dataclasses
import logging
import pathlib
import threading
import time
from collections.abc import Generator, Iterator, Mapping, Sequence

from opentelemetry import context as otel_context

from themis.harness.rpc import harness_host_pb2
from themis.services.sandbox_worker import file_tools, guest_launch, launch_failure, launch_gate, tool, tool_tracing

# The most guests that serve the agent at once. A starting point, with no measurement behind it.
GUEST_SLOTS = 4
# The most characters of text in one result. `read` returns up to 256 KiB of a file and ``grep`` up to 100 KiB.
RESULT_TEXT_LIMIT = 100_000
# The most bytes of images in one result. The SDK's `read` returns an image of up to 5 MiB in base64, which is
# 3.75 MiB of bytes.
RESULT_IMAGE_LIMIT_BYTES = 4 * 1024 * 1024
TOOLS = frozenset({tool.NAME, *file_tools.FILE_TOOLS})
_TRUNCATED = 'truncated'
# How much of a command's label a log line holds.
_INTENT_LOGGED = 200
_FAULT = (
    '{name}: the worker failed while it ran this call, so what the tool did is not known: it may have changed a '
    'file or changed nothing. This is a fault of the platform and not of the call.'
)

_logger = logging.getLogger(__name__)


class ExecutionEndingError(Exception):
    """The execution is ending: a call that arrives is not run, and a call that was open is cut off."""


class RunEndingError(Exception):
    """A call arrived while the worker pushes the workspace and asks for the lease's release, after `Idle`."""


class _CancelledError(Exception):
    """The call's launch was killed on the request to cancel the call."""


class GuestSlots:
    """The places for guests that serve the agent: a fixed number, given out in the order of asking."""

    def __init__(self, capacity: int) -> None:
        """Hold `capacity` places, all free."""
        self._changed = threading.Condition()
        self._free = capacity
        self._waiting: collections.deque[object] = collections.deque()

    def acquire(self, cancel: guest_launch.Cancel) -> bool:
        """Wait for a place, behind everyone who asked earlier. Blocking.

        Returns:
            Whether the caller has a place, which it gives back with `release`. False where `cancel` was
            requested first: the caller then has none and leaves the queue.
        """
        ticket = object()
        cancel.watch(self._wake)
        try:
            with self._changed:
                self._waiting.append(ticket)
                try:
                    # The request is looked at before the place, so a call that was cancelled takes none, also
                    # where one came free in the same moment.
                    while not cancel.is_set:
                        if self._free and self._waiting[0] is ticket:
                            self._free -= 1
                            return True
                        self._changed.wait()
                    return False
                finally:
                    self._waiting.remove(ticket)
                    self._changed.notify_all()
        finally:
            cancel.unwatch(self._wake)

    def release(self) -> None:
        """Give a place back."""
        with self._changed:
            self._free += 1
            self._changed.notify_all()

    def _wake(self) -> None:
        with self._changed:
            self._changed.notify_all()


def _left_out(text: str, room: int) -> tuple[str, int]:
    """`text` cut to at most `room` characters, and how many of its characters were left out.

    What is kept is the head and the tail around a line that says how much was left out, or nothing where `room`
    does not hold that line.
    """
    omitted = len(text) - room
    while True:
        marker = f'\n[{omitted:,} characters left out]\n'
        shown = room - len(marker)
        if shown < 0:
            # No room for the line itself: the text is left out whole, and the result's remark counts it.
            return '', len(text)
        if len(text) - shown == omitted:
            break
        omitted = len(text) - shown
    head = shown // 2
    return text[:head] + marker + text[len(text) - (shown - head) :], omitted


def bounded(name: str, outcome: file_tools.Outcome) -> harness_host_pb2.ToolResult:
    """What the model receives for `outcome`, the result of a call of the tool `name`.

    The texts of a result share `RESULT_TEXT_LIMIT` characters in their order. A text past its share keeps its
    head and its tail, and a remark says how much was left out. A result whose images hold more than
    `RESULT_IMAGE_LIMIT_BYTES` becomes an error that says so, without the images.
    """
    images = sum(len(block.data) for block in outcome.blocks if isinstance(block, file_tools.Image))
    if images > RESULT_IMAGE_LIMIT_BYTES:
        return error_result(
            f'{name}: the image is {images:,} bytes, more than the {RESULT_IMAGE_LIMIT_BYTES:,} bytes that a '
            'result carries'
        )
    result = harness_host_pb2.ToolResult(is_error=outcome.is_error)
    room, omitted = RESULT_TEXT_LIMIT, 0
    for block in outcome.blocks:
        if isinstance(block, file_tools.Image):
            image = harness_host_pb2.ToolImage(data=block.data, mime_type=block.mime_type)
            result.content.append(harness_host_pb2.ToolContent(image=image))
            continue
        text = _sendable(block)
        if len(text) > room:
            text, cut = _left_out(text, room)
            omitted += cut
        room -= len(text)
        if text or not omitted:
            result.content.append(harness_host_pb2.ToolContent(text=text))
    if omitted:
        result.diagnostics.append(
            harness_host_pb2.ToolDiagnostic(
                severity=harness_host_pb2.ToolDiagnostic.SEVERITY_WARN,
                code=_TRUNCATED,
                message=(
                    f"{omitted:,} characters were left out of the middle of the result's text, which is bounded "
                    f'at {RESULT_TEXT_LIMIT:,} characters'
                ),
            )
        )
    return result


def error_result(message: str) -> harness_host_pb2.ToolResult:
    """A result that tells the model, in `message`, why a call gave nothing else."""
    return harness_host_pb2.ToolResult(content=[harness_host_pb2.ToolContent(text=_sendable(message))], is_error=True)


def _sendable(text: str) -> str:
    """`text` as a message field carries it: a lone surrogate, as a file name with a stray byte gives one, replaced."""
    return text.encode('utf-8', 'replace').decode('utf-8')


@dataclasses.dataclass(frozen=True)
class Guests:
    """Where the calls of an execution are launched.

    Attributes:
        shell: The sandbox the agent's commands run in, with the hatches and the file channel's port.
        shim: The command that runs the shell shim in that guest.
        files: The sandbox the file tools run in, with no hatch and no port.
        file_tool: The command that runs the file tools' entry point in that guest.
        requests: The host directory that the file tools' launches read their requests from.
    """

    shell: guest_launch.Guest
    shim: Sequence[str]
    files: guest_launch.Guest
    file_tool: Sequence[str]
    requests: pathlib.Path


class ToolCalls:
    """The tool calls of one execution: which are open, and the places their launches run in.

    Every method is safe from any thread. `run` is called on the hatch's thread for a call, and `shut`,
    `begin_idle` and the waits from wherever the execution's end is decided.
    """

    def __init__(self, guests: Guests, *, slots: int = GUEST_SLOTS) -> None:
        """Serve calls through `guests`, at most `slots` launches at once."""
        self._guests = guests
        self._slots = GuestSlots(slots)
        self._changed = threading.Condition()
        self._open: set[guest_launch.Cancel] = set()
        self._shut = False
        self._idle = False

    def shut(self) -> None:
        """End the serving of calls for good: refuse every later call, and cancel the open ones.

        A cancelled call that waits for a place leaves the queue, and the launch of one that runs is killed.
        `wait_closed` tells when the last of them has ended.
        """
        with self._changed:
            self._shut = True
            cancels = list(self._open)
            self._changed.notify_all()
        for cancel in cancels:
            try:
                cancel.set()
            except Exception:
                # One launch that could not be killed keeps no other call open.
                _logger.exception('an open tool call could not be cancelled')

    def wait_closed(self, timeout: float) -> bool:
        """Wait until no call is open, which means that every launch that served the agent has exited. Blocking.

        Returns:
            Whether that came within `timeout` seconds.
        """
        with self._changed:
            return self._changed.wait_for(lambda: not self._open, timeout)

    def begin_idle(self, timeout: float) -> bool:
        """Close the door to calls for the exchange that ends a run, once no call is open. Blocking.

        A call that the harness cancelled can still be ending its launch when the harness reports that nothing
        is left to run, so this waits for the open calls. From its return until `end_idle`, a call that arrives
        is refused (`RunEndingError`).

        Returns:
            Whether the door is closed. False where a call was still open after `timeout` seconds, or the
            serving was shut: nothing changed then.
        """
        with self._changed:
            if not self._changed.wait_for(lambda: self._shut or not self._open, timeout) or self._shut:
                return False
            self._idle = True
            return True

    def end_idle(self) -> None:
        """Open the door to calls again, when the harness goes back to work."""
        with self._changed:
            self._idle = False

    def run(
        self,
        name: str,
        arguments: Mapping[str, object],
        *,
        parent: otel_context.Context,
        cancel: guest_launch.Cancel,
    ) -> Iterator[harness_host_pb2.RunToolResponse]:
        """Carry out one call, and give the messages of its reply as they come: output, then one result.

        The caller iterates on one thread and closes the iterator when the harness has gone. The call's place
        and its launch are released when the iterator ends or is closed, after the launch's process has exited.

        Args:
            name: The tool, one of `TOOLS`.
            arguments: The call's arguments as the model gave them.
            parent: The context of the span the call's own span belongs under.
            cancel: The request that the harness cancelled the call. The worker makes the same request of every
                open call when the execution ends.

        Raises:
            ExecutionEndingError: The execution is ending, so the call was not run, or was cut off.
            RunEndingError: The call arrived during the exchange that ends a run.
        """
        self._admit(cancel)
        try:
            with tool_tracing.tool_call(name, parent) as span:
                result = yield from self._answered(name, arguments, cancel)
                if result is None:
                    return
                if result.is_error:
                    tool_tracing.mark_result_is_error(span)
                yield harness_host_pb2.RunToolResponse(result=result)
        finally:
            with self._changed:
                self._open.discard(cancel)
                self._changed.notify_all()

    def _admit(self, cancel: guest_launch.Cancel) -> None:
        """Count a call as open.

        Raises:
            ExecutionEndingError: The serving was shut.
            RunEndingError: The exchange that ends a run is under way.
        """
        with self._changed:
            if self._shut:
                raise ExecutionEndingError
            if self._idle:
                raise RunEndingError
            self._open.add(cancel)

    def _answered(
        self, name: str, arguments: Mapping[str, object], cancel: guest_launch.Cancel
    ) -> Generator[harness_host_pb2.RunToolResponse, None, harness_host_pb2.ToolResult | None]:
        """Run the call in its place, and return its result, or None for a call that the harness cancelled.

        Raises:
            ExecutionEndingError: The execution's end cut the call off.
        """
        try:
            call = tool.arguments(arguments) if name == tool.NAME else None
        except tool.ArgumentsError as error:
            return error_result(str(error))
        with tool_tracing.step('sandbox.guest_queue'):
            placed = self._slots.acquire(cancel)
        if not placed:
            return self._cut_off()
        try:
            if call is not None:
                outcome = yield from self._shell(call, cancel)
            else:
                outcome = self._file_tool(name, arguments, cancel)
        except _CancelledError:
            return self._cut_off()
        except (launch_gate.NoLaunchError, launch_failure.NoReplyError) as error:
            _logger.warning('%s gave no result: %s', name, type(error).__name__)
            return error_result(str(error))
        except (launch_failure.GuestNotStartedError, launch_failure.GuestDiedError) as error:
            return error_result(str(error))
        except launch_failure.LaunchFaultError as error:
            return error_result(str(error))
        except Exception:
            # What the worker itself got wrong. Its text can name the worker's own paths, so it goes to the log.
            _logger.exception('%s: the call failed in the worker', name)
            return error_result(_FAULT.format(name=name))
        finally:
            self._slots.release()
        return bounded(name, outcome)

    def _cut_off(self) -> None:
        """Say nothing for a call that the harness cancelled.

        Raises:
            ExecutionEndingError: The request came from the execution's end, which the harness is still to hear.
        """
        with self._changed:
            if self._shut:
                raise ExecutionEndingError

    def _shell(
        self, call: tool.Arguments, cancel: guest_launch.Cancel
    ) -> Generator[harness_host_pb2.RunToolResponse, None, file_tools.Outcome]:
        """Run one ``shell`` call: give the pieces of the command's output as they come, and return its outcome."""
        reader = tool.StreamReader()
        began = time.monotonic()
        try:
            launching = self._guests.shell.launched(
                tool.argv(self._guests.shim, call), timeout=call.launch_timeout, cancel=cancel
            )
            with launching as running:
                for chunk in running.stdout():
                    for piece in reader.feed(chunk):
                        yield harness_host_pb2.RunToolResponse(output=_output(piece))
                    if reader.malformed:
                        running.kill()
                        break
                ended = running.end()
        except launch_gate.NoLaunchError:
            raise
        except guest_launch.NotLaunchedError:
            raise _CancelledError from None
        except Exception as error:  # noqa: BLE001 - `_not_launched` logs it with its traceback
            raise self._not_launched(tool.NAME, error, command=call.command) from None
        elapsed = time.monotonic() - began
        label = _label(call.intent)
        if ended.cancelled:
            # The command ran until it was cut off, so the audit has a line for this call too.
            _logger.info('shell [%s] cancelled', label)
            raise _CancelledError
        if reader.malformed:
            # The worker killed this launch itself, so its status says nothing of the guest.
            _logger.warning('shell [%s] no reply: the launch printed what the shim does not write', label)
            raise launch_failure.NoReplyError(tool.MALFORMED_REPLY)
        try:
            replied = tool.reply(ended.as_result(), reader, call.launch_timeout)
        except RuntimeError:
            # The command may have run all the same, so the audit has a line for this call too, saying how its
            # launch ended.
            _logger.warning(
                'shell [%s] no reply: launch exit=%d timed_out=%s', label, ended.returncode, ended.timed_out
            )
            raise
        if replied.killed:
            # The time is the launch's, from its start in the worker to its end.
            _logger.info(
                'shell [%s] killed at its time limit: limit_s=%d elapsed_s=%.1f', label, call.timeout_s, elapsed
            )
        # The intent is the model's own label for the action. Logged with the exit status, it is the worker's
        # audit of what ran in the sandbox.
        _logger.info('shell [%s] exit=%d', label, replied.status)
        tool_tracing.record_exit_status(replied.status)
        return file_tools.Outcome((replied.output,), is_error=replied.status != 0)

    def _file_tool(self, name: str, arguments: Mapping[str, object], cancel: guest_launch.Cancel) -> file_tools.Outcome:
        """Run one call of the file tool `name` in a guest, and return what its entry point replied."""
        stdout, truncated = bytearray(), False
        timeout = tool.DEFAULT_TIMEOUT_S
        try:
            with contextlib.ExitStack() as launch:
                request = launch.enter_context(file_tools.request(self._guests.requests, name, arguments))
                running = launch.enter_context(
                    self._guests.files.launched([*self._guests.file_tool, request], timeout=timeout, cancel=cancel)
                )
                for chunk in running.stdout():
                    room = file_tools.MAX_REPLY_BYTES - len(stdout)
                    stdout += chunk[:room]
                    if len(chunk) > room:
                        truncated = True
                        running.kill()
                        break
                ended = running.end(truncated=truncated)
        except launch_gate.NoLaunchError:
            raise
        except guest_launch.NotLaunchedError:
            raise _CancelledError from None
        except Exception as error:  # noqa: BLE001 - `_not_launched` logs it with its traceback
            raise self._not_launched(name, error) from None
        if ended.cancelled:
            raise _CancelledError
        result = ended.as_result(bytes(stdout).decode('utf-8', 'replace'), truncated=truncated)
        return file_tools.outcome(name, result, timeout)

    @staticmethod
    def _not_launched(name: str, error: Exception, *, command: str | None = None) -> Exception:
        """What a call ends with when its launch raised `error` in the worker, which is logged here."""
        told = tool.too_long(command, error) if command is not None else None
        if told is not None:
            _logger.info('shell not launched: the command is too long')
            return launch_failure.NoReplyError(told)
        return launch_failure.fault(name, error)


def _label(intent: str) -> str:
    """The model's label of a command as a log line holds it: cut at a bound, and on one line."""
    return ''.join(character if character.isprintable() else ' ' for character in intent[:_INTENT_LOGGED])


def _output(piece: tool.Piece) -> harness_host_pb2.ToolOutput:
    output = harness_host_pb2.ToolOutput(data=piece.data)
    if piece.skipped is not None:
        output.skipped.bytes = piece.skipped.bytes
        output.skipped.newlines = piece.skipped.newlines
        output.skipped.ends_with_newline = piece.skipped.ends_with_newline
    return output
