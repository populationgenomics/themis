"""The file channel's real process, reading from a stand-in for storage, for the tests of the whole path.

`serving` starts the process as the worker does, through its supervisor and with the environment the supervisor
builds for it, so the program, its command line, the file map's line, its readiness and its control socket are the
real ones. One thing differs: the process reads from a stand-in for storage that a test serves on loopback
(`fake_storage.serving`), where the real one reads from Cloud Storage as the account of the instance it runs on.

The process's environment is built from nothing and carries no address of storage, so the stand-in's endpoint
reaches the process on its command line. For that the supervisor is given this module as the program: run as
``python -m`` it takes the endpoint as its first argument, has the process build its storage client over that
endpoint, and then runs the real entry point on the rest of the command line.

The process binds its control socket with `postern.forward.Receiver`, so a test that starts it runs where the
platform has the socket's type (the `seqpacket` fixture), which a test that needs bubblewrap does anyway.
"""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Iterator, Mapping

from themis.services.sandbox_worker import channel_supervisor, file_channel_process, object_storage
from themis.telemetry import tracing


@contextlib.contextmanager
def serving(
    files: Mapping[str, object_storage.PinnedObject], endpoint: str, control: str | os.PathLike[str]
) -> Iterator[channel_supervisor.FileChannelProcess]:
    """The real process for the block, serving `files` from the stand-in for storage at `endpoint`.

    The process records no trace, so what it served a launch is read off the stand-in's record of its requests.
    After a block that ended without an exception, the process has to have stopped when it was asked to, with
    status 0, and not before.

    Args:
        files: The session's file map, pinned in the stand-in.
        endpoint: Where the stand-in's API is served (`fake_storage.serving`).
        control: The path the process binds its control socket at, short enough for one
            (`local_launch.control_path`).
    """
    deaths: list[channel_supervisor.FileChannelDiedError] = []
    process = channel_supervisor.FileChannelProcess.started(
        files,
        control,
        environment=channel_supervisor.environment({tracing.SAMPLE_RATIO_VAR: '0'}),
        died=deaths.append,
        # The supervisor's own command, with this module in the place of the entry point's.
        command=(*channel_supervisor.COMMAND[:-1], __name__, endpoint),
    )
    try:
        yield process
    except BaseException:
        process.reap()
        raise
    status = process.reap()
    assert (deaths, status) == ([], 0)


def main() -> None:
    """Run the real entry point with its storage client over the endpoint that the command line states first."""
    endpoint = sys.argv.pop(1)

    def over_the_stand_in(*, connections: int) -> object_storage.CloudStorage:
        return object_storage.CloudStorage(object_storage.connection_pool(connections=connections), endpoint=endpoint)

    # The entry point builds its client by this name, and takes no client from its caller.
    object_storage.as_instance_account = over_the_stand_in
    file_channel_process.main()


if __name__ == '__main__':
    main()
