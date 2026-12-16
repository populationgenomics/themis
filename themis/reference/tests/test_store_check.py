"""`store_check` on each kind of path a store's files are read from.

A `gs://` store's manifest is read by the package's own storage client, which cannot be pointed at the emulator, so
`check_store` runs only on a local store, through the evidence service's start-up check
(`themis/services/evidence/tests/test_release_loading.py`). What it does differently under `gs://` is driven
directly here instead: the read of an object's recorded checksum, and where a file the manifest names lies.
"""

from __future__ import annotations

import pathlib

import pytest
from google.cloud import storage

from themis.reference import store_check

# The CRC-32C check value: the checksum of these nine bytes, as the algorithm's definition states it.
_CHECK_INPUT = b'123456789'
_CHECK_VALUE = 'e3069283'


def test_a_local_files_crc32c_is_computed_from_its_bytes(tmp_path: pathlib.Path) -> None:
    file = tmp_path / 'keys.bagz'
    file.write_bytes(_CHECK_INPUT)

    assert store_check.crc32c_of(str(file), None) == _CHECK_VALUE


def test_an_objects_crc32c_is_read_from_what_the_bucket_records(
    gcs_client: storage.Client, gcs_bucket: storage.Bucket
) -> None:
    gcs_bucket.blob('store/keys.bagz').upload_from_string(_CHECK_INPUT)

    assert store_check.crc32c_of(f'gs://{gcs_bucket.name}/store/keys.bagz', gcs_client) == _CHECK_VALUE


def test_an_object_the_bucket_lacks_is_missing_rather_than_unchecked(
    gcs_client: storage.Client, gcs_bucket: storage.Bucket
) -> None:
    with pytest.raises(FileNotFoundError, match=r'store/keys\.bagz'):
        store_check.crc32c_of(f'gs://{gcs_bucket.name}/store/keys.bagz', gcs_client)


def test_an_objects_crc32c_is_not_read_without_a_client() -> None:
    with pytest.raises(ValueError, match='storage client'):
        store_check.crc32c_of('gs://a-bucket/store/keys.bagz', None)


@pytest.mark.parametrize(
    ('root', 'relative', 'joined'),
    [
        ('gs://a-bucket/stores/b1', 'keys.bagz', 'gs://a-bucket/stores/b1/keys.bagz'),
        ('gs://a-bucket/stores/b1', '../shards/s1.bagz', 'gs://a-bucket/stores/shards/s1.bagz'),
        ('/data/stores/b1', '../shards/s1.bagz', '/data/stores/shards/s1.bagz'),
    ],
)
def test_a_file_the_manifest_names_is_found_relative_to_the_store(root: str, relative: str, joined: str) -> None:
    assert store_check._joined(root, relative) == joined


@pytest.mark.parametrize(
    ('relative', 'reason'),
    [('/etc/keys.bagz', 'absolute'), ('gs://another-bucket/keys.bagz', 'absolute'), ('../../../x.bagz', 'climbs out')],
)
def test_a_manifest_cannot_name_a_file_outside_the_stores_bucket(relative: str, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        store_check._joined('gs://a-bucket/stores/b1', relative)
