"""A loopback HTTP server that answers every request with an event stream, for tests that need a real connection.

The SDK's own client connects to it over TCP, so a test sees what a transport in the process cannot show: the
socket of the connection, and the error a reset of that connection raises through the HTTP client.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import struct
from collections.abc import AsyncIterator, Awaitable, Callable

_HEAD = b'HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\ntransfer-encoding: chunked\r\n\r\n'

# The timeout, in seconds, a test gives the client it connects with. The SDK's own lets a read wait ten minutes, so
# a body that never did what its test waits for would hold the test that long.
CLIENT_TIMEOUT_S = 5.0

Body = Callable[[asyncio.StreamWriter], Awaitable[None]]


def chunk(data: bytes) -> bytes:
    """`data` framed as one chunk of a chunked body."""
    return f'{len(data):x}\r\n'.encode() + data + b'\r\n'


def reset(writer: asyncio.StreamWriter) -> None:
    """Abort the connection of `writer`, so that its peer is sent a reset and no end of the stream."""
    connection = writer.get_extra_info('socket')
    # Lingering for zero seconds makes the close a reset.
    connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
    writer.transport.abort()


@contextlib.asynccontextmanager
async def serving(body: Body) -> AsyncIterator[str]:
    """Serve on a loopback port for the length of the block.

    Each request is answered with the head of an event stream, and `body` then writes what follows on the
    connection and decides how it ends.

    Yields:
        The server's base URL.
    """
    answering: set[asyncio.Task[None]] = set()

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        answering.add(task)
        try:
            await reader.readuntil(b'\r\n\r\n')
            writer.write(_HEAD)
            await writer.drain()
            await body(writer)
            # Until the client leaves or the block ends: a close from this side would end the stream for it.
            with contextlib.suppress(ConnectionError):
                await reader.read()
        finally:
            writer.close()

    server = await asyncio.start_server(answer, '127.0.0.1', 0)
    try:
        yield f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'
    finally:
        server.close()
        # A test that failed midway leaves a body waiting, which must not outlive the block.
        for task in answering:
            task.cancel()
        await asyncio.gather(*answering, return_exceptions=True)
