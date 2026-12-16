"""The resources bucket the evidence image reads its reference sets from, and the client it reads through.

The pinned RefSeq release and the table of precomputed SpliceAI2 scores both lie in it
(docs/design/reference-data.md, "Who reads it"), each under a prefix its reader pins in code. So do the
gene-disease reference tables, which a weekly job refreshes in place.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import os
from collections.abc import Callable

from google.cloud import storage

_RESOURCES_BUCKET_VAR = 'THEMIS_RESOURCES_BUCKET'


@dataclasses.dataclass(frozen=True)
class Resources:
    """Where the reference sets lie, and what reads them.

    Attributes:
        root: A resources bucket as `gs://<bucket>`, or a local directory laid out as one.
        storage_client: The client a `gs://` root is read through. A local root is read through none.
    """

    root: str
    storage_client: storage.Client | None


def opener_from_env(stack: contextlib.AsyncExitStack) -> Callable[[], Resources]:
    """What names the bucket of `THEMIS_RESOURCES_BUCKET` and builds its client on first call, and answers them after.

    Only an interface whose live adapter reads a reference set calls it, so a fixture deployment needs no bucket.

    Args:
        stack: Closes the storage client once the server has stopped.

    Returns:
        A callable raising `SystemExit` when the bucket is unset.
    """

    @functools.cache
    def opened() -> Resources:
        bucket = os.environ.get(_RESOURCES_BUCKET_VAR)
        if not bucket:
            raise SystemExit(
                f'{_RESOURCES_BUCKET_VAR} is required for a live backend that reads a reference set from the bucket'
            )
        client = storage.Client()
        stack.callback(client.close)
        return Resources(root=f'gs://{bucket}', storage_client=client)

    return opened
