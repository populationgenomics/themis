"""A link to a server on loopback that a test can cut, for a channel whose connection comes late or is lost.

A channel dials the link in place of the server. The link listens on one port of its own for as long as it lives,
and the server behind it runs throughout, so a service that comes into reach late needs no port to change hands.
"""

from __future__ import annotations

import contextlib
import socket
import threading
from collections.abc import Iterator

_LOOPBACK = '127.0.0.1'
_JOIN_TIMEOUT_S = 10.0


class Link:
    """Relays each connection made to it on to its server, or refuses it.

    A refused connection is accepted and closed at once, which a channel takes for a failed attempt to connect.

    Attributes:
        target: The `host:port` a channel dials.
    """

    def __init__(self, server: str, *, refusing: int | None) -> None:
        """Listen for connections to relay to `server`.

        Args:
            server: The `host:port` of the server behind the link.
            refusing: How many connections are refused before the first is relayed; `None` refuses every one.
        """
        host, port = server.rsplit(':', 1)
        self._server = (host, int(port))
        self._listener = socket.create_server((_LOOPBACK, 0))
        self.target = f'{_LOOPBACK}:{self._listener.getsockname()[1]}'
        self._lock = threading.Lock()
        self._refusing = refusing
        self._relayed: list[socket.socket] = []
        self._closed = False
        self._fault: OSError | None = None
        self._threads = [threading.Thread(target=self._accept, name='loopback-link', daemon=True)]
        self._threads[0].start()

    def cut(self, *, refusing: int | None) -> None:
        """Close every connection the link relays, and refuse the next ones made to it.

        Args:
            refusing: How many connections are refused before one is relayed again; `None` refuses every one.
        """
        with self._lock:
            self._refusing = refusing
            relayed, self._relayed = self._relayed, []
        for connection in relayed:
            _close(connection)

    def close(self) -> None:
        """Stop listening and close every connection.

        Raises:
            RuntimeError: The link could not connect to its server for a connection it was to relay, or one of its
                threads did not end.
        """
        with self._lock:
            self._closed = True
            relayed, self._relayed = self._relayed, []
        for connection in relayed:
            _close(connection)
        # A blocked `accept` is not woken by the close of its socket on every platform; a connection wakes it.
        with contextlib.suppress(OSError), socket.create_connection(self._listener.getsockname()):
            pass
        for thread in self._threads:
            thread.join(timeout=_JOIN_TIMEOUT_S)
        self._listener.close()
        if any(thread.is_alive() for thread in self._threads):
            raise RuntimeError(f'a thread of the link did not end within {_JOIN_TIMEOUT_S:.0f} s')
        if self._fault is not None:
            raise RuntimeError(f'the link could not connect to its server at {self._server}') from self._fault

    def _accept(self) -> None:
        while True:
            arriving, _ = self._listener.accept()
            # One step with `cut` and `close`: a connection is relayed before them and closed by them, or refused.
            with self._lock:
                if self._closed:
                    arriving.close()
                    return
                if self._refusing is None or self._refusing > 0:
                    self._refusing = None if self._refusing is None else self._refusing - 1
                    arriving.close()
                    continue
                try:
                    onward = socket.create_connection(self._server)
                except OSError as error:
                    self._fault = error
                    arriving.close()
                    continue
                self._relayed += [arriving, onward]
                pumps = [
                    threading.Thread(target=_pump, args=(arriving, onward), name='loopback-link-out', daemon=True),
                    threading.Thread(target=_pump, args=(onward, arriving), name='loopback-link-back', daemon=True),
                ]
                self._threads += pumps
            for pump in pumps:
                pump.start()


def _pump(source: socket.socket, sink: socket.socket) -> None:
    """Pass on what `source` sends until either end closes, then close both."""
    with contextlib.suppress(OSError):
        while data := source.recv(65536):
            sink.sendall(data)
    _close(source)
    _close(sink)


def _close(connection: socket.socket) -> None:
    # The shutdown wakes a thread blocked in `recv` on the socket, which a close alone does not on every platform.
    with contextlib.suppress(OSError):
        connection.shutdown(socket.SHUT_RDWR)
    connection.close()


@contextlib.contextmanager
def to(server: str, *, refusing: int | None = 0) -> Iterator[Link]:
    """A link to the server at `server` for the block.

    Args:
        server: The `host:port` of a server on loopback, which serves for the whole block.
        refusing: How many connections the link refuses before it relays the first; `None` refuses every one.
    """
    link = Link(server, refusing=refusing)
    try:
        yield link
    finally:
        link.close()
