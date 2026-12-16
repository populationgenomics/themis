"""The entry point the worker launches for one file-tool call, in a guest of its own.

Guest-side: shipped into the guest rootfs as ``themis/agent/file_tool.py`` and run by path under ``python3 -I``, so
neither the working directory nor this file's directory is on the import path. It runs one of the SDK's own file tools
— read, write, edit, glob or grep — as the guest's uid, against ``/workspace`` (sandbox-worker.md §"Every tool that
touches the workspace runs in the guest").

The arguments are any number of ``--read-only-root DIR`` pairs and then the path of a request file, a JSON object
``{"tool": <name>, "input": <the tool's input>}``. A read-only root is a directory outside ``/workspace`` that the
tools may read and may not change, as the image's skills are. The
result is one JSON object on stdout: ``{"content": ...}`` holding what the tool returned, a string or a list of content
blocks, or ``{"error": ...}`` holding what the session runner would have sent back with ``is_error`` set had the tool
raised in the worker — a ``ToolError``'s own content, or the ``repr`` of any other exception. A request this program
cannot serve, which only a broken worker sends, exits non-zero with the reason on stderr.

Just before it runs the tool, the program writes ``STARTED`` to stderr. A run that ends without a reply tells the
worker by that line whether the tool may have changed the workspace: without it, nothing ran.

Beside the result the reply has a ``TIMINGS`` member, ``{"startup_s": ..., "run_s": ...}``, for the worker's trace
and never for the model: the seconds from this program's first statement to the start of the tool, most of which
its imports take, and the seconds the tool took.
"""

from __future__ import annotations

import time

# Read above the other imports, whose time it is there to count.
_ENTERED = time.monotonic()

import asyncio
import json
import pathlib
import sys
from collections.abc import Sequence

from anthropic.lib import tools
from anthropic.lib.tools import agent_toolset

FILE_TOOLS = frozenset({'read', 'write', 'edit', 'glob', 'grep'})
# What this program writes to stderr once it is about to run a tool.
STARTED = '[file tool] started\n'
# The reply's member that holds the timings.
TIMINGS = 'timings'
# Where postern binds the workspace in every guest.
_WORKSPACE = '/workspace'
_READ_ONLY_ROOT = '--read-only-root'


def _request(path: pathlib.Path) -> tuple[str, dict[str, object]]:
    """The tool name and input a request file holds.

    Raises:
        SystemExit: If the file is not a request for one of the file tools.
    """
    request = json.loads(path.read_text('utf-8'))
    if not isinstance(request, dict) or set(request) != {'tool', 'input'}:
        raise SystemExit(f'{path}: a request is an object with exactly "tool" and "input"')
    name, tool_input = request['tool'], request['input']
    if name not in FILE_TOOLS:
        raise SystemExit(f'{path}: {name!r} is not one of the file tools {sorted(FILE_TOOLS)}')
    if not isinstance(tool_input, dict):
        raise SystemExit(f'{path}: the input to {name} is not an object')
    return name, tool_input


def run(request_path: pathlib.Path, workdir: str, read_only_roots: Sequence[str] = ()) -> dict[str, object]:
    """Serve the request at ``request_path`` against ``workdir``, as the reply this program prints.

    Args:
        request_path: The request file.
        workdir: The directory the tools resolve paths against and may change.
        read_only_roots: Directories outside ``workdir`` that the tools may read and may not change.

    Raises:
        SystemExit: If the file is not a request for one of the file tools.
    """
    name, tool_input = _request(request_path)
    roots = [pathlib.Path(root) for root in read_only_roots]
    ctx = agent_toolset.AgentToolContext(workdir=workdir, allowed_roots=roots, read_only_roots=roots)
    (tool,) = (t for t in agent_toolset.beta_agent_toolset_20260401(ctx) if t.name == name)
    sys.stderr.write(STARTED)
    sys.stderr.flush()
    started = time.monotonic()
    result = _result(tool, tool_input)
    return {**result, TIMINGS: {'startup_s': started - _ENTERED, 'run_s': time.monotonic() - started}}


def _result(tool: tools.BetaAsyncFunctionTool, tool_input: dict[str, object]) -> dict[str, object]:
    """What ``tool`` returned for ``tool_input``, or what the session runner would have sent back for its raising."""
    try:
        content = asyncio.run(tool.call(tool_input))
    except tools.ToolError as exc:
        return {'error': exc.content if isinstance(exc.content, str) else list(exc.content)}
    except Exception as exc:  # noqa: BLE001 — the reply carries it, as the session runner would have
        return {'error': repr(exc)}
    return {'content': content if isinstance(content, str) else list(content)}


def main(argv: Sequence[str]) -> None:
    """Serve the request that ``argv`` names, with the read-only roots it names, and print the reply.

    Raises:
        SystemExit: If ``argv`` is not read-only roots and one request, or the file is not a request for one of
            the file tools.
    """
    *options, request = argv or ['']
    if not request or request == _READ_ONLY_ROOT or len(options) % 2 or set(options[::2]) - {_READ_ONLY_ROOT}:
        raise SystemExit(f'usage: file_tool.py [{_READ_ONLY_ROOT} DIR]... REQUEST')
    json.dump(run(pathlib.Path(request), _WORKSPACE, options[1::2]), sys.stdout)


if __name__ == '__main__':
    main(sys.argv[1:])
