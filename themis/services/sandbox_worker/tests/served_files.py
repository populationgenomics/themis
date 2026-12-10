"""A session's files as a reader in a test's own process reaches them: by name, at one address on loopback.

`serving` stands up what a launch of the agent's commands has, without a guest: the worker's file channel over a
stand-in for storage, serving one launch whose listener is on this machine's loopback, on a port the system chose
(`local_launch`). `channel_over` is the channel alone, for a test that hands its launches over itself. What only a
real guest shows, a reader inside its own network namespace, is `test_guest_reads.py`'s to show.

Every file's bytes are a test's own.
"""

from __future__ import annotations

import contextlib
import dataclasses
import urllib.parse
from collections.abc import Iterator, Mapping

from themis.services.sandbox_worker import file_channel
from themis.services.sandbox_worker.tests import dataset_fakes, fake_storage, local_launch

_BUCKET = 'example-session-files'


@dataclasses.dataclass(frozen=True)
class Served:
    """The files of one session, being served.

    Attributes:
        port: The loopback port the launch's listener is on.
        storage: The stand-in for storage, which records every request the channel made of it.
    """

    port: int
    storage: fake_storage.FakeStorage

    @property
    def base(self) -> str:
        """The address a file's name follows."""
        return f'http://127.0.0.1:{self.port}'

    def replace(self, name: str, data: bytes) -> None:
        """Write `data` over the file `name` in storage, whose earlier bytes are the ones the channel serves."""
        self.storage.put(_BUCKET, _object_name(name), data)

    def requests_for(self, name: str) -> int:
        """How many reads of bytes of the file `name` the channel has asked storage for."""
        return len(self.offsets_asked_of(name))

    def offsets_asked_of(self, name: str) -> list[int]:
        """The offset each read of bytes of the file `name` started at, in the order the channel asked storage."""
        return [first for first, _ in self._ranges_asked_of(name)]

    def bytes_asked_of(self, name: str) -> int:
        """How many bytes of the file `name` the channel has asked storage for, over all its reads."""
        return sum(last - first + 1 for first, last in self._ranges_asked_of(name))

    def _ranges_asked_of(self, name: str) -> list[tuple[int, int]]:
        """The first and last offset of each read of bytes of the file `name`, in the order the channel asked."""
        path = f'/download/storage/v1/b/{_BUCKET}/o/{urllib.parse.quote(_object_name(name), safe="")}'
        asked = [asked.headers['range'] for asked in self.storage.media_requests() if asked.path == path]
        ranges = []
        for stated in asked:
            first, last = stated.removeprefix('bytes=').split('-')
            ranges.append((int(first), int(last)))
        return ranges


def _object_name(name: str) -> str:
    return name.removeprefix('/')


@contextlib.contextmanager
def channel_over(files: Mapping[str, bytes]) -> Iterator[tuple[file_channel.FileChannel, fake_storage.FakeStorage]]:
    """A file channel over `files`, each under its name, which serves the launches a test starts on it.

    The channel is closed after the block.

    Args:
        files: The bytes of each file, by the name a reader asks for: a path of two or more segments.

    Yields:
        The channel, and the stand-in for storage that it reads from.
    """
    storage = fake_storage.FakeStorage()
    for name, data in files.items():
        storage.put(_BUCKET, _object_name(name), data)
    with dataset_fakes.reading(storage) as reads:
        pinned = {name: reads.pin(_BUCKET, _object_name(name)) for name in files}
        with contextlib.closing(file_channel.FileChannel(pinned, reads)) as channel:
            yield channel, storage


@contextlib.contextmanager
def serving(files: Mapping[str, bytes]) -> Iterator[Served]:
    """Serve `files`, each under its name, to one launch for the block.

    Args:
        files: The bytes of each file, by the name a reader asks for: a path of two or more segments.
    """
    with channel_over(files) as (channel, storage), local_launch.launched(channel) as launch:
        yield Served(launch.port, storage)
