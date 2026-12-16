"""One read through the whole path of the file channel, made before the worker takes the lease.

The restore that follows the start launches without the channel's port, so without this the first tool call
would be the first to find a path that does not work, in an execution that is no longer retried. `prove` makes one
launch of the sandbox that serves the agent's commands. In it a short program asks the channel's port on the
guest's loopback for the first bytes of one file of the session's map, which the file channel's process answers
(`file_channel_process`). The worker reads the same bytes from storage itself and compares the two answers.

postern lets a guest run once its listener is queued at the control socket, whether or not the file channel's
process takes it there or takes connections from it, so this read is also the one evidence that the process serves
a launch. A proof that fails is a fault of the platform, and its message says how far the read got: no listener on
the port, a connection that the process never answered, or an answer that is not the file's.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import shlex
from collections.abc import Mapping, Sequence

from themis.services.sandbox_worker import file_channel, file_tools, object_storage, tool, tool_tracing

# postern's deadline for the proof's one launch.
PROOF_TIMEOUT_S = 30.0
# How many of the file's first bytes the proof reads.
_PROOF_BYTES = 1024
_READ_PIECE_BYTES = 64 * 1024
# The guest's side of the proof, as an argument of `python3 -I -c`: its arguments are the port, the file's name and
# the offset of the last byte to read, or -1 for an empty file. It prints one JSON object.
_PROGRAM = """\
import hashlib, http.client, json, sys
port, name, last = int(sys.argv[1]), sys.argv[2], int(sys.argv[3])
connection = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
try:
    connection.connect()
except OSError as error:
    print(json.dumps({'reached': 'nothing', 'error': type(error).__name__}))
    raise SystemExit
try:
    connection.request('GET', name, headers={'Range': f'bytes=0-{last}'} if last >= 0 else {})
    response = connection.getresponse()
    body = response.read()
except (OSError, http.client.HTTPException) as error:
    print(json.dumps({'reached': 'listener', 'error': type(error).__name__}))
    raise SystemExit
answer = {'reached': 'channel', 'status': response.status, 'tag': response.headers.get('ETag')}
print(json.dumps({**answer, 'length': len(body), 'sha256': hashlib.sha256(body).hexdigest()}))
"""

_logger = logging.getLogger(__name__)


class ChannelProofError(Exception):
    """The read through the file channel did not come back as the worker's own read of the same bytes.

    The message says how far the read got, and names neither the file nor where it lies in storage.
    """


def prove(
    sandbox: file_tools.Launcher,
    shim_argv: Sequence[str],
    files: Mapping[str, object_storage.PinnedObject],
    reads: object_storage.CloudStorage,
) -> None:
    """Read the first bytes of one file of `files` through a launch of `sandbox`, and hold them to storage's.

    Args:
        sandbox: The sandbox the agent's commands run in, whose launches have the file channel's port and carry
            the token of the span in progress (`channel_sandbox.ChannelSandbox`). What the file channel's process
            served the proof's launch is therefore a span under the proof's.
        shim_argv: The command that runs the shell shim in the guest.
        files: The session's file map, which holds at least one file: the start refuses a map without any
            (`session_files.EmptyFileMapError`), and the proof does not check for one.
        reads: Reads the same bytes from storage.

    Raises:
        ChannelProofError: The guest's read failed or gave another answer than the worker's own.
        RuntimeError: The launch ended without the shim's reply (`tool.run_command`).
        postern.IsolationError: The launch could not be started, or its port could not be opened.
        ConnectionError: The launch's listener could not be handed over at the control socket.
        object_storage.StorageFaultError: The worker's own read failed.
    """
    # A file with bytes where there is one: a read of an empty file never reaches storage.
    name, pinned = max(files.items(), key=lambda entry: entry[1].size > 0)
    last = min(pinned.size, _PROOF_BYTES) - 1
    with tool_tracing.step('sandbox.prove_file_channel') as span:
        expected = _own_read(reads, pinned, last)
        program = shlex.join(['python3', '-I', '-c', _PROGRAM, str(file_channel.GUEST_PORT), name, str(last)])
        status, output = tool.run_command(sandbox, shim_argv, program, timeout=PROOF_TIMEOUT_S)
        span.set_attribute(tool_tracing.EXIT_CODE, status)
        _require_same(status, output, expected, tag=file_channel.entity_tag(pinned), ranged=last >= 0)


def _own_read(reads: object_storage.CloudStorage, pinned: object_storage.PinnedObject, last: int) -> bytes:
    if last < 0:
        return b''
    with contextlib.closing(reads.open(pinned, first=0, last=last)) as read:
        return b''.join(read.chunks(_READ_PIECE_BYTES))


def _require_same(status: int, output: str, expected: bytes, *, tag: str, ranged: bool) -> None:
    """Pass when the guest program's `output` reports the bytes `expected` under the validator `tag`.

    Raises:
        ChannelProofError: Anything else.
    """
    if status != 0:
        _logger.error("the file channel's proof: the guest's program exited %d: %s", status, output)
        raise ChannelProofError(f"the guest's program for the proof exited with status {status}")
    try:
        answer = json.loads(output)
        reached = answer['reached']
    except (ValueError, TypeError, KeyError) as error:
        raise ChannelProofError("the guest's program for the proof printed no answer") from error
    if reached == 'nothing':
        raise ChannelProofError(
            f"nothing listens on the file channel's port of the guest's loopback ({answer.get('error')}): the "
            "launch was started without the port forward, or the file channel's process had closed the listener "
            'that was opened for the launch'
        )
    if reached == 'listener':
        raise ChannelProofError(
            f'the listener in the guest took the connection and no answer came back ({answer.get("error")}): the '
            "file channel's process did not take the connection from the listener that was handed over, or did not "
            'answer'
        )
    told = (answer.get('status'), answer.get('tag'), answer.get('length'), answer.get('sha256'))
    wanted = (206 if ranged else 200, tag, len(expected), hashlib.sha256(expected).hexdigest())
    if (told[0], told[2]) != (wanted[0], wanted[2]):
        raise ChannelProofError(
            f'the file channel answered the proof with status {told[0]} and {told[2]} bytes, where the read is of '
            f'{wanted[2]} bytes with status {wanted[0]}'
        )
    if told != wanted:
        raise ChannelProofError(
            "the file channel answered the proof with another validator or other bytes than storage's"
        )
