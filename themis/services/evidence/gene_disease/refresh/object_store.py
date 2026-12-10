"""The refresh job's object store: read the stored ETag, write the reference dumps and snapshots.

The weekly refresh reads each upstream's previously stored ETag (a ``<object>.etag`` sidecar) to
issue a conditional GET, and writes the fresh dump plus its new ETag back. A snapshot's objects are
created once and never replaced, so they go through ``create``. The GCS client retries an upload
whose response was lost, and the retry of an upload that had landed finds the object in place, so
``create`` succeeds on a name that holds exactly the bytes it was given. The GCS-backed store
imports google-cloud-storage lazily at construction, so importing this module — and the in-memory
store the tests inject — needs neither the library nor GCS credentials. Blocking GCS calls offload
to a worker thread.
"""

from __future__ import annotations

import abc
import asyncio
import base64
import hashlib
from typing import override


class ReferenceObjectStore(abc.ABC):
    """A byte-keyed object store: an absent object reads as ``None``; ``write`` overwrites, ``create`` does not."""

    @abc.abstractmethod
    async def read(self, name: str) -> bytes | None:
        """Return the object's bytes, or ``None`` if it does not exist."""

    @abc.abstractmethod
    async def write(self, name: str, data: bytes) -> None:
        """Write ``data`` to ``name``, overwriting any existing object."""

    @abc.abstractmethod
    async def create(self, name: str, data: bytes, *, content_type: str) -> None:
        """Write ``data`` to ``name`` unless the name holds an object.

        A name that holds exactly ``data`` is left as it is and the call succeeds, whichever call
        wrote the object.

        Args:
            name: The object's name.
            data: The object's bytes.
            content_type: The media type stored with the object.

        Raises:
            FileExistsError: If ``name`` holds other bytes than ``data``, or an object whose bytes
                the store cannot tell from ``data``; the object is left as it is.
            google.api_core.exceptions.GoogleAPICallError: From ``GcsReferenceStore``, if GCS fails
                or refuses the upload, or the read of the checksum of an object that the upload
                found under ``name``. GCS answers that read with ``NotFound`` for an object that was
                deleted since the upload.
        """


class GcsReferenceStore(ReferenceObjectStore):
    """A :class:`ReferenceObjectStore` over a single GCS bucket.

    google-cloud-storage is imported at construction (not module load) so importing this module,
    and the fake store the tests use, needs neither the library nor GCS credentials. The store owns
    its GCS client; ``close`` releases it (``contextlib.closing`` at the call site).
    """

    def __init__(self, bucket: str) -> None:
        from google.cloud import storage as gcs  # noqa: PLC0415 — deferred so the tests skip google-cloud-storage

        self._client = gcs.Client()
        self._bucket = self._client.bucket(bucket)

    def close(self) -> None:
        """Release the client's pooled HTTP connections."""
        self._client.close()

    @override
    async def read(self, name: str) -> bytes | None:
        return await asyncio.to_thread(self._read_blocking, name)

    def _read_blocking(self, name: str) -> bytes | None:
        from google.api_core import exceptions as api_exceptions  # noqa: PLC0415 — deferred with the client library

        try:
            return self._bucket.blob(name).download_as_bytes()
        except api_exceptions.NotFound:
            return None

    @override
    async def write(self, name: str, data: bytes) -> None:
        await asyncio.to_thread(self._bucket.blob(name).upload_from_string, data)

    @override
    async def create(self, name: str, data: bytes, *, content_type: str) -> None:
        await asyncio.to_thread(self._create_blocking, name, data, content_type)

    def _create_blocking(self, name: str, data: bytes, content_type: str) -> None:
        from google.api_core import exceptions as api_exceptions  # noqa: PLC0415 - deferred with the client library

        blob = self._bucket.blob(name)
        try:
            # Generation 0 matches only a name without a live object, so GCS refuses the upload with 412 otherwise.
            # The precondition also turns on the client's retry, and GCS answers the retry of an upload that
            # landed with 412 as well.
            blob.upload_from_string(data, content_type=content_type, if_generation_match=0)
        except api_exceptions.PreconditionFailed as e:
            blob.reload()
            held = f'gs://{self._bucket.name}/{name}'
            # GCS states no MD5 for a composite object, and no upload of this store makes one.
            if blob.md5_hash is None:
                raise FileExistsError(
                    f'{held} holds an object whose MD5 GCS does not state, so it cannot be told from the bytes of '
                    'this write, and is not replaced'
                ) from e
            if blob.md5_hash != base64.b64encode(hashlib.md5(data, usedforsecurity=False).digest()).decode('ascii'):
                raise FileExistsError(f'{held} holds other bytes and is not replaced') from e
