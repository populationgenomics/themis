"""A tool call run as the worker runs one, for the tests that launch real guests.

The harness's hatch hands every call to `tool_calls.ToolCalls.run`, so a test that runs a call through it takes
the worker's own path into the guest: the place among the guests, the launch, the reply read while the guest
writes it, and the result bounded for the model. `run` reads one call to its end. `shell_calls` and
`file_tool_calls` build the calls of a test whose guests have the host's userland and that launches one kind of
tool, and `with_host_userland` turns a profile of the worker's into one for such a guest.
"""

from __future__ import annotations

import dataclasses
import os
import pathlib
import threading
from collections.abc import Iterable, Mapping, Sequence

import postern
from opentelemetry import context as otel_context

from themis.harness.rpc import harness_host_pb2
from themis.services.sandbox_worker import guest_launch, tool_calls


@dataclasses.dataclass(frozen=True)
class Answered:
    """What one call gave.

    Attributes:
        result: The call's result, which the model reads.
        output: The pieces of output that were passed on before the result, joined in their order.
    """

    result: harness_host_pb2.ToolResult
    output: bytes


class NoGuest:
    """Stands in for the sandbox of a tool that the scenario does not call. A launch in it is a fault of the test."""

    def start(self, argv: list[str]) -> guest_launch.Process:
        raise AssertionError(f'the scenario launches nothing in this sandbox, and was asked to launch {argv[0]}')


def shell_calls(sandbox: guest_launch.Starter, shim: Sequence[str]) -> tool_calls.ToolCalls:
    """The tool calls of an execution without a launch gate whose ``shell`` launches `shim` in `sandbox`.

    A file tool's call launches nothing and comes back as an error result.
    """
    return tool_calls.ToolCalls(
        tool_calls.Guests(
            shell=guest_launch.Guest(sandbox, None),
            shim=shim,
            files=guest_launch.Guest(NoGuest(), None),
            file_tool=(),
            # No directory, so no request of a file tool can be written.
            requests=pathlib.Path(os.devnull),
        )
    )


def file_tool_calls(
    sandbox: guest_launch.Starter, file_tool: Sequence[str], requests: pathlib.Path
) -> tool_calls.ToolCalls:
    """The tool calls of an execution without a launch gate whose file tools launch `file_tool` in `sandbox`.

    A ``shell`` call launches nothing and comes back as an error result.

    Args:
        sandbox: Launches the file tools' guests, and binds `requests` at `file_tools.GUEST_REQUESTS`.
        file_tool: The command that runs the file tools' entry point in the guest.
        requests: The host directory that the launches read their requests from.
    """
    return tool_calls.ToolCalls(
        tool_calls.Guests(
            shell=guest_launch.Guest(NoGuest(), None),
            shim=(),
            files=guest_launch.Guest(sandbox, None),
            file_tool=file_tool,
            requests=requests,
        )
    )


def answered(messages: Sequence[harness_host_pb2.RunToolResponse]) -> Answered:
    """What a call gave, from `messages`, the whole of its reply or the rest of it.

    Raises:
        AssertionError: The messages are not pieces of output followed by one result.
    """
    kinds = [message.WhichOneof('event') for message in messages]
    if not kinds or kinds != ['output'] * (len(kinds) - 1) + ['result']:
        raise AssertionError(f'the reply is not pieces of output and then one result: {kinds}')
    return Answered(messages[-1].result, b''.join(message.output.data for message in messages[:-1]))


def run(calls: tool_calls.ToolCalls, name: str, arguments: Mapping[str, object]) -> Answered:
    """Run one call of the tool `name` to its end, as a call that the harness sent and did not cancel. Blocking.

    Raises:
        AssertionError: The reply is not pieces of output followed by one result.
    """
    return answered(list(calls.run(name, arguments, parent=otel_context.Context(), cancel=guest_launch.Cancel())))


def follow(reply: Iterable[harness_host_pb2.RunToolResponse], answering: threading.Event) -> Answered:
    """Read `reply`, the messages of a call in progress, to its end, and set `answering` at its first message.

    For a test that reads several calls at once, each on a thread of its own.

    Raises:
        AssertionError: The reply is not pieces of output followed by one result.
    """
    messages: list[harness_host_pb2.RunToolResponse] = []
    for message in reply:
        messages.append(message)
        answering.set()
    return answered(messages)


def text(result: harness_host_pb2.ToolResult) -> str:
    """The text of `result`: its text blocks, joined."""
    return ''.join(block.text for block in result.content)


def with_host_userland(
    served: postern.SandboxProfile, *, workspace: pathlib.Path, binds: Sequence[tuple[str, str]]
) -> postern.SandboxProfile:
    """A profile of the worker's, for a guest that has the host's userland in the place of the guest rootfs.

    The profile keeps the environment, the host identity and the required binds whose sources lie outside the
    guest rootfs. The binds from the rootfs are left out, because no host has their sources.

    Args:
        served: The profile as `worker._build_profile` made it.
        workspace: The host directory that the guest gets as ``/workspace``.
        binds: Further required read-only binds, for the programs the test launches.
    """
    outside_the_rootfs = [bind for bind in served.required_ro_binds if not bind[0].startswith(f'{served.rootfs}/')]
    return dataclasses.replace(
        served, rootfs=None, workspace=workspace, ro_binds=[], required_ro_binds=[*binds, *outside_the_rootfs]
    )
