"""The file tools, each call run in a guest launch of its own.

See sandbox-worker.md §"Every tool that touches the workspace runs in the guest". The five file tools are the
Anthropic SDK's implementations, and they run in the guest: the entry point the guest rootfs ships
(``guest/file_tool.py``) serves one call for each launch. The worker's part is the request and the reply. `request`
writes a call to a file in a host directory that every launch binds read-only, and `outcome` turns the entry
point's reply into what the model is given: text and images, or an error that it reads.

A tool result holds text and images, the two kinds of content that the harness can pass to the model
(agent-harness.md §"A tool call, end to end"). The SDK's ``read`` returns a PDF as a document block, which is
neither, so such a reply becomes an error that says so.

The worker does not import the SDK's tools. The names of the five and the two markers of the entry point's reply
are repeated here, and a test holds them to the guest's.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import dataclasses
import json
import os
import pathlib
import tempfile
import uuid
from collections.abc import Iterator, Mapping
from typing import Protocol

import postern

from themis.services.sandbox_worker import launch_failure, tool_tracing

# The entry point's `FILE_TOOLS`, `STARTED` and `TIMINGS` (`guest/file_tool.py`): the tools it serves, what it
# writes to stderr once it is about to run one, and the member of its reply that holds its timings.
FILE_TOOLS = frozenset({'read', 'write', 'edit', 'glob', 'grep'})
STARTED = '[file tool] started\n'
TIMINGS = 'timings'
# What the model is told of each file tool, with the roots as a guest has them. The SDK words its descriptions
# for whoever runs its toolset and names no root, so the declarations carry these in their place
# (`tool_declarations`).
DESCRIPTIONS: Mapping[str, str] = {
    'read': 'Read a file under /workspace or /skills. A relative path is taken from /workspace.',
    'write': (
        'Write a file under /workspace, in place of the whole content of a file that exists, and create its parent '
        'directories as needed. A relative path is taken from /workspace.'
    ),
    'edit': (
        'Replace text in a file under /workspace by exact string match. old_string has to occur exactly once in '
        'the file unless replace_all is set. A relative path is taken from /workspace.'
    ),
    'glob': (
        'List the files under /workspace or /skills that match a glob pattern, newest first. The pattern is '
        'relative to path, a directory, which is /workspace when omitted.'
    ),
    'grep': (
        'Search the contents of files under /workspace or /skills for a regular expression, and return the '
        'matching lines. path is the file or directory to search, which is /workspace when omitted.'
    ),
}
# Where every launch finds the request directory; postern binds nothing else under /run/themis.
GUEST_REQUESTS = '/run/themis/file-tool-requests'
# The largest reply is a `read` of a PDF at the SDK's 20 MiB cap, base64-encoded into JSON. The worker turns that
# reply into an error, and reads it whole to do so.
MAX_REPLY_BYTES = 32 * 1024 * 1024
# The media types of the images that the SDK's `read` returns. A reply that states another one for an image did
# not come from the SDK's tools.
IMAGE_MEDIA_TYPES = frozenset({'image/png', 'image/jpeg', 'image/gif', 'image/webp'})
_DOCUMENT = (
    '{name}: the file is a document ({media_type}), and this tool returns text and images only, so it cannot '
    'return the file'
)


class Launcher(Protocol):
    """What runs a program in a fresh guest and waits for it: `postern.Sandbox` in the worker."""

    def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult: ...


@dataclasses.dataclass(frozen=True)
class Image:
    """An image in a tool's result.

    Attributes:
        data: The image file's bytes.
        mime_type: The image's media type, such as ``image/png``.
    """

    data: bytes = dataclasses.field(repr=False)
    mime_type: str


@dataclasses.dataclass(frozen=True)
class Outcome:
    """What a tool call ended with, before the worker bounds it for the model.

    Attributes:
        blocks: The result's content in the order the model reads it: text and images.
        is_error: Whether the call failed and `blocks` says how.
    """

    blocks: tuple[str | Image, ...]
    is_error: bool


def request_directory(host_identity: tuple[int, int] | None) -> pathlib.Path:
    """A private host directory for request files, traversable by whoever bwrap runs as.

    bwrap opens the directory to bind it, and the guest opens a request in it by name, so under a host uid mapping
    the mapped uid has to get through. It need not list it, and never writes it.
    """
    path = pathlib.Path(tempfile.mkdtemp(prefix='themis-file-tool-'))
    if host_identity is not None:
        path.chmod(0o711)
    return path


@contextlib.contextmanager
def request(requests: pathlib.Path, name: str, tool_input: Mapping[str, object]) -> Iterator[str]:
    """Write one call of the tool ``name`` as a request file for the block, and give the file's path in the guest.

    Args:
        requests: The host directory that every launch binds at `GUEST_REQUESTS`.
        name: One of `FILE_TOOLS`.
        tool_input: The tool's input as the model gave it.
    """
    filename = f'{uuid.uuid4().hex}.json'
    host_path = requests / filename
    fd = os.open(host_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as file:
            os.fchmod(file.fileno(), 0o644)  # past the umask: the guest's uid reads it
            json.dump({'tool': name, 'input': tool_input}, file)
        yield f'{GUEST_REQUESTS}/{filename}'
    finally:
        host_path.unlink()


def outcome(name: str, result: postern.ProcResult, timeout: float) -> Outcome:
    """What the tool ``name`` did in the guest, per the entry point's ``result``.

    The timings the entry point returns beside that are for the worker: they go on the span of the call in progress
    (`tool_tracing.record_guest_timings`) and are no part of what is returned or raised here.

    Returns:
        The tool's result, or the error it raised, which the model reads as the SDK's own loop would have sent
        it. A result that holds a document is an error that says what the tool returns.

    Raises:
        launch_failure.GuestNotStartedError: If the launch exited non-zero, or was killed at postern's deadline,
            before the entry point said it was about to run the tool: bubblewrap did not start the guest, or the
            entry point refused its request. Nothing ran. What stderr holds may be bubblewrap's, host paths
            included, so it goes to the log alone.
        launch_failure.GuestDiedError: If the launch exited non-zero after the entry point said so: the tool
            started and its process ended without a reply, killed for memory, say. What it did is not known.
        launch_failure.NoReplyError: If the launch failed otherwise: it overflowed, was killed at postern's
            deadline after the entry point said so, or printed no reply as the entry point writes one.
    """
    # Before the start line is looked for: output cut at the cap may have lost it.
    if result.truncated:
        raise launch_failure.NoReplyError(f'{name}: the guest replied with more than {MAX_REPLY_BYTES} bytes')
    if result.timed_out:
        if STARTED in result.stderr:
            raise launch_failure.NoReplyError(f'{name}: the guest was killed after {timeout:g} s')
        raise launch_failure.not_started(name, result)
    if result.returncode != 0:
        if STARTED in result.stderr:
            raise launch_failure.died(name, result)
        raise launch_failure.not_started(name, result)
    try:
        reply = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise launch_failure.NoReplyError(f'{name}: the guest printed no reply') from error
    if not isinstance(reply, dict) or set(reply) - {TIMINGS} not in ({'content'}, {'error'}):
        raise launch_failure.NoReplyError(f'{name}: the guest printed a malformed reply')
    tool_tracing.record_guest_timings(name, reply.get(TIMINGS))
    is_error = 'error' in reply
    return _checked(name, reply['error'] if is_error else reply['content'], is_error=is_error)


def _checked(name: str, content: object, *, is_error: bool) -> Outcome:
    """``content`` as the SDK's file tools produce it: a string, or text blocks and base64 images and documents.

    Anything else came from a guest that is not running the SDK's tools, and is refused.

    Raises:
        launch_failure.NoReplyError: If ``content`` is not of that shape.
    """
    if isinstance(content, str):
        return Outcome((content,), is_error)
    if not isinstance(content, list):
        raise launch_failure.NoReplyError(f'{name}: the guest replied with content the SDK tools do not produce')
    blocks: list[str | Image] = []
    for block in content:
        read = _block(block)
        if read is None:
            raise launch_failure.NoReplyError(f'{name}: the guest replied with content the SDK tools do not produce')
        if isinstance(read, _Document):
            return Outcome((_DOCUMENT.format(name=name, media_type=read.media_type),), is_error=True)
        blocks.append(read)
    return Outcome(tuple(blocks), is_error)


@dataclasses.dataclass(frozen=True)
class _Document:
    media_type: str


def _block(block: object) -> str | Image | _Document | None:
    """One content block of the SDK's as the worker carries it, or None for a block the SDK's tools do not produce."""
    if not isinstance(block, dict):
        return None
    kind = block.get('type')
    if kind == 'text':
        text = block.get('text')
        return text if isinstance(text, str) else None
    source = block.get('source')
    if kind not in ('image', 'document') or not isinstance(source, dict) or source.get('type') != 'base64':
        return None
    media_type, data = source.get('media_type'), source.get('data')
    if not isinstance(media_type, str) or not media_type or not isinstance(data, str):
        return None
    if kind == 'document':
        return _Document(media_type)
    if media_type not in IMAGE_MEDIA_TYPES:
        return None
    try:
        decoded = base64.b64decode(data, validate=True)
    except binascii.Error:
        return None
    return Image(decoded, media_type) if decoded else None
