"""Serving a gRPC server until Cloud Run stops it, so the telemetry it holds is exported before the process ends.

Cloud Run sends SIGTERM when it stops an instance, and kills the process ten seconds later. A meter provider exports
on a timer, so whatever the last interval recorded is lost unless the process shuts the provider down in that window.
`serve_until_stopped` turns SIGTERM into a stop: it lets in-flight calls finish within `STOP_GRACE`, then returns, and
the service's entry point shuts its telemetry down within `FLUSH_TIMEOUT` — the two together inside the ten seconds.
"""

from __future__ import annotations

import asyncio
import datetime
import signal

import grpc.aio

# How long in-flight calls may run on after SIGTERM, before they are cancelled.
STOP_GRACE = datetime.timedelta(seconds=5)
# How long each final export, metrics and spans, may take once the server has stopped.
FLUSH_TIMEOUT = datetime.timedelta(seconds=2)


async def serve_until_stopped(server: grpc.aio.Server) -> None:
    """Wait until the server terminates or SIGTERM arrives; then stop the server.

    Args:
        server: A started server.
    """
    loop = asyncio.get_running_loop()
    stopping = asyncio.Event()
    loop.add_signal_handler(signal.SIGTERM, stopping.set)
    terminated = asyncio.create_task(server.wait_for_termination())
    signalled = asyncio.create_task(stopping.wait())
    try:
        await asyncio.wait({terminated, signalled}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
        signalled.cancel()
        # Not cancelled first: the server's shutdown awaits the termination this task waits on, and fails once that
        # wait is cancelled. The stop completes it.
        await server.stop(STOP_GRACE.total_seconds())
        await terminated
