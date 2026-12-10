"""A span over each launch that serves the agent, from the spawn of its guest to the guest's exit.

Every launch of the ``shell`` tool and of the file tools goes through a `TracedSandbox`, behind the launch gate
where the execution has one, so a tool call's span divides into the gate's check (`launch_gate`) and the launch.
The launch's span carries the exit status of the launch and the size of what it printed, and never what it was
asked to run or what it printed. The launcher reports a launch once it has ended, so the span has no parts.

A launch whose guest can read through the file channel is served by the file channel's process, which records what
it served the launch as a span of its own, `sandbox.file_requests`, under the launch's (`launch_serving`). The
sandbox of those launches gives each launch the token of the span in progress (`channel_sandbox`), which is this
one, and this span carries none of those counts.
"""

from __future__ import annotations

import postern
from opentelemetry import trace

from themis.services.sandbox_worker import launch_gate, span_failure, tool_tracing

# What marks a launch's span failed, by how the launch ended.
TIMED_OUT = 'timed_out'
OUTPUT_TRUNCATED = 'output_truncated'
NONZERO_EXIT = 'nonzero_exit'


def _size(text: str) -> int:
    # A tool's reply is JSON in ASCII, whose length is its size without a copy.
    return len(text) if text.isascii() else len(text.encode('utf-8', 'replace'))


def _failure(result: postern.ProcResult) -> str | None:
    if result.timed_out:
        return TIMED_OUT
    if result.truncated:
        return OUTPUT_TRUNCATED
    return None if result.returncode == 0 else NONZERO_EXIT


class TracedSandbox:
    """A sandbox whose every launch is a span.

    Each tool's guest program exits 0 whatever the tool or the command did, so a launch that exits non-zero, times
    out or overflows did not end with the program's reply, and its span is marked failed.
    """

    def __init__(self, sandbox: launch_gate.Sandbox) -> None:
        """Trace the launches of `sandbox`, which launches each guest."""
        self._sandbox = sandbox

    def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult:
        """Run `argv` in a fresh guest, as `postern.Sandbox.run` does."""
        with tool_tracing.step('sandbox.launch') as span:
            return _record(span, self._sandbox.run(argv, timeout=timeout, max_output=max_output))


def _record(span: trace.Span, result: postern.ProcResult) -> postern.ProcResult:
    span.set_attribute(tool_tracing.EXIT_CODE, result.returncode)
    span.set_attribute(tool_tracing.LAUNCH_OUTPUT_SIZE, _size(result.stdout) + _size(result.stderr))
    failure = _failure(result)
    if failure is not None:
        span_failure.mark_failed(span, failure)
    return result
