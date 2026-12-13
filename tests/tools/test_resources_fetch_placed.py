"""Tests for tools.resources.fetch_placed: a directory gets a placed object only with the bytes the manifest pins."""

from __future__ import annotations

import hashlib
import pathlib
import uuid

import pytest
from google.cloud import storage

from tools.resources import fetch_placed

_FIRST = b'the first checkpoint'
_SECOND = b'the second checkpoint'
_MANIFEST = """
dataset = "reference"

[[table]]
id = "a-table"
source = "s"
version = "1"
role = "summary"
suffix = "tsv.gz"
url = "https://example.org/a.tsv.gz"
licence = "public-domain"
consumer = "tests"

[[placed]]
id = "weights"
source = "lab"
version = "2.0"
publisher = "https://example.org/lab/model"
revision = "r7"
licence = "lab-terms"
consumer = "tests"
objects = [
  {{ name = "model-01.bin", published-as = "first/model.bin", sha256 = "{first}" }},
  {{ name = "model-02.bin", published-as = "second/model.bin", sha256 = "{second}" }},
]
"""


@pytest.fixture
def resources(gcs_client: storage.Client, gcs_endpoint: str, monkeypatch: pytest.MonkeyPatch) -> storage.Bucket:
    """The resources bucket of a project of this test's own, in the emulator the command's client reaches."""
    monkeypatch.setenv('STORAGE_EMULATOR_HOST', gcs_endpoint)
    bucket = gcs_client.bucket(f'p{uuid.uuid4().hex}-resources')
    bucket.create()
    return bucket


def _fetch(resources: storage.Bucket, tmp_path: pathlib.Path, *, first: bytes, second: bytes) -> pathlib.Path:
    """Run the command for the set `weights`, pinned to the SHA-256 of `first` and `second`; the directory it fills."""
    manifest = tmp_path / 'reference.toml'
    manifest.write_text(
        _MANIFEST.format(first=hashlib.sha256(first).hexdigest(), second=hashlib.sha256(second).hexdigest()), 'utf-8'
    )
    directory = tmp_path / 'weights'
    directory.mkdir()
    project = str(resources.name).removesuffix('-resources')
    fetch_placed.main(['--manifest', str(manifest), '--project', project, '--set', 'weights', '--into', str(directory)])
    return directory


def test_objects_with_the_pinned_sha256_are_copied_under_their_names(
    resources: storage.Bucket, tmp_path: pathlib.Path
) -> None:
    resources.blob('reference/lab/2.0/model-01.bin').upload_from_string(_FIRST)
    resources.blob('reference/lab/2.0/model-02.bin').upload_from_string(_SECOND)
    directory = _fetch(resources, tmp_path, first=_FIRST, second=_SECOND)
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == {
        'model-01.bin': _FIRST,
        'model-02.bin': _SECOND,
    }


def test_a_missing_object_fails_the_run_with_what_to_place_where(
    resources: storage.Bucket, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    resources.blob('reference/lab/2.0/model-02.bin').upload_from_string(_SECOND)
    with pytest.raises(SystemExit) as stopped:
        _fetch(resources, tmp_path, first=_FIRST, second=_SECOND)
    assert stopped.value.code == 1
    [error] = [line for line in capsys.readouterr().err.splitlines() if line.startswith('::error::')]
    assert f'gs://{resources.name}/reference/lab/2.0/model-01.bin is missing' in error
    assert 'download first/model.bin at revision r7 of https://example.org/lab/model' in error
    assert f'place it at gs://{resources.name}/reference/lab/2.0/model-01.bin' in error


def test_a_missing_object_leaves_no_file_and_does_not_stop_the_copy_of_the_next(
    resources: storage.Bucket, tmp_path: pathlib.Path
) -> None:
    resources.blob('reference/lab/2.0/model-02.bin').upload_from_string(_SECOND)
    with pytest.raises(SystemExit):
        _fetch(resources, tmp_path, first=_FIRST, second=_SECOND)
    assert [path.name for path in (tmp_path / 'weights').iterdir()] == ['model-02.bin']


def test_an_object_with_other_bytes_fails_the_run_and_leaves_no_file(
    resources: storage.Bucket, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    resources.blob('reference/lab/2.0/model-01.bin').upload_from_string(b'some other file')
    resources.blob('reference/lab/2.0/model-02.bin').upload_from_string(_SECOND)
    with pytest.raises(SystemExit) as stopped:
        _fetch(resources, tmp_path, first=_FIRST, second=_SECOND)
    assert stopped.value.code == 1
    [error] = [line for line in capsys.readouterr().err.splitlines() if line.startswith('::error::')]
    assert 'weights/model-01.bin' in error
    assert 'the manifest pins another' in error
    assert [path.name for path in (tmp_path / 'weights').iterdir()] == ['model-02.bin']


def test_a_set_the_manifest_does_not_declare_is_refused(resources: storage.Bucket, tmp_path: pathlib.Path) -> None:
    manifest = tmp_path / 'reference.toml'
    manifest.write_text(_MANIFEST.format(first='ab' * 32, second='cd' * 32), 'utf-8')
    project = str(resources.name).removesuffix('-resources')
    with pytest.raises(SystemExit, match="declares no placed set 'wieghts'"):
        fetch_placed.main(
            ['--manifest', str(manifest), '--project', project, '--set', 'wieghts', '--into', str(tmp_path)]
        )
