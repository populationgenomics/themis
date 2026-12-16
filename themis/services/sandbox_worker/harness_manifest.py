"""The harness manifest: what the harness's build tells the worker about the harness in the image.

See agent-harness.md §"The launch" and session-store.md §"The storage format of an older harness is refused". The
worker launches the harness and takes the writer lease for it, and it knows nothing of the harness's build. The
build therefore writes one JSON file into the image, and the worker reads it once at its start:

```json
{
  "storage_format": 1,
  "command": ["/usr/local/bin/themis-harness"],
  "pi_version": "1.8.0"
}
```

- ``storage_format`` is the number that the storage package declares for the pinned Pi version. The worker states
  it when it asks for the lease (`themis.rpc.session_store.TakeLeaseRequest.storage_format`).
- ``command`` is the harness's command line, as paths inside the harness's sandbox. postern binds the root file
  system's ``/usr`` there, with ``/bin``, ``/sbin``, ``/lib`` and ``/lib64`` where the root has them, so every
  path of the command lies under one of those.
- ``pi_version`` is the exact version of Pi Durable that the harness was built against. The worker logs it.

The object has these three members and no other. A file that is missing, is no JSON, or breaks one of these rules
stops the worker at its start.
"""

from __future__ import annotations

import dataclasses
import json
import pathlib

# The bounds of `TakeLeaseRequest.storage_format`.
_MIN_STORAGE_FORMAT = 1
_MAX_STORAGE_FORMAT = 2_147_483_647
_MEMBERS = frozenset({'storage_format', 'command', 'pi_version'})


class MalformedManifestError(ValueError):
    """The harness manifest is missing or breaks a rule of its format. The message names the file and the rule."""


@dataclasses.dataclass(frozen=True)
class HarnessManifest:
    """The harness of one image.

    Attributes:
        storage_format: The storage format that the harness reads and writes.
        command: The harness's command line inside its sandbox, the program first.
        pi_version: The version of Pi Durable that the harness was built against.
    """

    storage_format: int
    command: tuple[str, ...]
    pi_version: str


def parse(text: str, *, source: str) -> HarnessManifest:
    """The manifest that `text` holds.

    Args:
        text: The file's content.
        source: What names the file in an error.

    Raises:
        MalformedManifestError: `text` is no JSON object of the three members, or a member breaks its rule.
    """
    try:
        document = json.loads(text)
    except ValueError as error:
        raise MalformedManifestError(f'{source}: the harness manifest is no JSON: {error}') from error
    if not isinstance(document, dict) or set(document) != _MEMBERS:
        raise MalformedManifestError(
            f'{source}: the harness manifest is an object with exactly the members {sorted(_MEMBERS)}'
        )
    storage_format, command, pi_version = document['storage_format'], document['command'], document['pi_version']
    if type(storage_format) is not int or not _MIN_STORAGE_FORMAT <= storage_format <= _MAX_STORAGE_FORMAT:
        raise MalformedManifestError(
            f'{source}: storage_format is a whole number from {_MIN_STORAGE_FORMAT} to {_MAX_STORAGE_FORMAT}'
        )
    if not isinstance(command, list) or not command or not all(isinstance(word, str) and word for word in command):
        raise MalformedManifestError(f'{source}: command is a list of at least one non-empty string')
    if any('\0' in word for word in command):
        raise MalformedManifestError(f'{source}: command holds a NUL character, which no command line can carry')
    if not command[0].startswith('/'):
        raise MalformedManifestError(f"{source}: command names its program by an absolute path in the harness's root")
    if not isinstance(pi_version, str) or not pi_version:
        raise MalformedManifestError(f'{source}: pi_version is a non-empty string')
    return HarnessManifest(storage_format=storage_format, command=tuple(command), pi_version=pi_version)


def read(path: pathlib.Path) -> HarnessManifest:
    """The manifest in the file at `path`.

    Raises:
        MalformedManifestError: The file cannot be read as UTF-8 text, or `parse` refuses its content.
    """
    try:
        text = path.read_text('utf-8')
    except (OSError, UnicodeDecodeError) as error:
        raise MalformedManifestError(f'{path}: the harness manifest cannot be read: {error}') from error
    return parse(text, source=str(path))
