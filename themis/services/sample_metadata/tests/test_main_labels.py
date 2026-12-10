"""The entrypoint's read of the phenotype term table: where each backend reads it from, and that it is required.

A read from the bucket that does not complete ends the process with one message, whatever stopped it.
"""

from __future__ import annotations

import dataclasses
import pathlib
import tomllib
from collections.abc import Sequence

import google.resumable_media
import pytest
import requests
from google.api_core import exceptions as api_exceptions
from google.auth import exceptions as auth_exceptions
from google.cloud import storage

from themis.family_data import phenotype_terms
from themis.services.sample_metadata import __main__ as main_mod
from themis.services.sample_metadata import phenotype_labels

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
_BACKEND_VAR = 'THEMIS_SAMPLE_METADATA_BACKEND'
_TABLE = phenotype_terms.Table(
    release='2026-09-01', terms={'HP:0001263': phenotype_terms.Term(label='Global developmental delay')}, merged_into={}
)
_BUCKET = 'a-resources-bucket'
# What an error of the storage client may quote: a signed address and a request's credential.
_SIGNATURE = 'X-Goog-Signature=5a1f0c'
_TOKEN = 'ya29.a-stand-in'
_QUOTED = f'GET https://storage.googleapis.com/{_BUCKET}/terms.json?{_SIGNATURE}: Bearer {_TOKEN}'


@dataclasses.dataclass
class _Storage:
    """Stands in for the storage client: each download ends as the next of `outcomes`, the last one from then on.

    Attributes:
        outcomes: What each download in turn returns or raises.
        downloads: The timeout and the retry each download was asked for, in order.
        objects: The bucket and the object each download was of.
    """

    outcomes: Sequence[bytes | Exception]
    downloads: list[tuple[object, object]] = dataclasses.field(default_factory=list)
    objects: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    _bucket: str = ''
    _object: str = ''

    def bucket(self, name: str) -> _Storage:
        self._bucket = name
        return self

    def blob(self, name: str) -> _Storage:
        self._object = name
        return self

    def download_as_bytes(self, *, timeout: object, retry: object) -> bytes:
        self.downloads.append((timeout, retry))
        self.objects.append((self._bucket, self._object))
        outcome = self.outcomes[min(len(self.downloads), len(self.outcomes)) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def close(self) -> None:
        pass


def _reading_from(monkeypatch: pytest.MonkeyPatch, *outcomes: bytes | Exception) -> _Storage:
    """The `metamist` backend's environment, with a storage client whose downloads end as `outcomes` in turn.

    The pauses between attempts are taken out, and the budget is cut to a twentieth of a second.
    """
    stand_in = _Storage(outcomes)
    monkeypatch.setattr(main_mod.storage, 'Client', lambda: stand_in)
    monkeypatch.setattr(main_mod, '_TERM_TABLE_MAX_PAUSE_SECONDS', 0.0)
    monkeypatch.setattr(main_mod, 'TERM_TABLE_DOWNLOAD_BUDGET_SECONDS', 0.05)
    monkeypatch.setenv(_BACKEND_VAR, 'metamist')
    monkeypatch.setenv(main_mod.RESOURCES_BUCKET_VAR, _BUCKET)
    return stand_in


@pytest.fixture
def table_file(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / phenotype_terms.FILE_NAME
    path.write_bytes(phenotype_terms.encode(_TABLE))
    return path


def test_the_fixture_backend_reads_the_table_from_the_file_its_variable_names(
    monkeypatch: pytest.MonkeyPatch, table_file: pathlib.Path
) -> None:
    monkeypatch.setenv(_BACKEND_VAR, 'fixture')
    monkeypatch.setenv(main_mod.FIXTURE_PHENOTYPE_TERMS_VAR, str(table_file))
    labels = main_mod.build_labels()
    assert labels.release == '2026-09-01'
    assert labels.label('HP:0001263').label == 'Global developmental delay'


@pytest.mark.parametrize('value', [None, ''], ids=['unset', 'empty'])
def test_the_fixture_backend_does_not_start_without_its_table(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    monkeypatch.setenv(_BACKEND_VAR, 'fixture')
    if value is None:
        monkeypatch.delenv(main_mod.FIXTURE_PHENOTYPE_TERMS_VAR, raising=False)
    else:
        monkeypatch.setenv(main_mod.FIXTURE_PHENOTYPE_TERMS_VAR, value)
    with pytest.raises(SystemExit, match=main_mod.FIXTURE_PHENOTYPE_TERMS_VAR):
        main_mod.build_labels()


def test_a_file_that_is_not_there_refuses_to_start(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    monkeypatch.setenv(_BACKEND_VAR, 'fixture')
    monkeypatch.setenv(main_mod.FIXTURE_PHENOTYPE_TERMS_VAR, str(tmp_path / 'no-such-file.json'))
    with pytest.raises(SystemExit, match='cannot be read'):
        main_mod.build_labels()


@pytest.mark.parametrize('content', [b'', b'not json', b'{"format": 1}'], ids=['empty', 'not-json', 'not-a-table'])
def test_a_file_that_is_no_term_table_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, content: bytes
) -> None:
    path = tmp_path / 'terms.json'
    path.write_bytes(content)
    monkeypatch.setenv(_BACKEND_VAR, 'fixture')
    monkeypatch.setenv(main_mod.FIXTURE_PHENOTYPE_TERMS_VAR, str(path))
    with pytest.raises(SystemExit, match='is no term table'):
        main_mod.build_labels()


def test_the_metamist_backend_does_not_start_without_the_resources_bucket_s_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(_BACKEND_VAR, 'metamist')
    monkeypatch.delenv(main_mod.RESOURCES_BUCKET_VAR, raising=False)
    with pytest.raises(SystemExit, match=main_mod.RESOURCES_BUCKET_VAR):
        main_mod.build_labels()


def test_the_metamist_backend_reads_the_pinned_build_s_table_from_the_resources_bucket(
    monkeypatch: pytest.MonkeyPatch, gcs_endpoint: str, gcs_bucket: storage.Bucket
) -> None:
    gcs_bucket.blob(phenotype_labels.TERM_TABLE_OBJECT).upload_from_string(phenotype_terms.encode(_TABLE))
    monkeypatch.setenv('STORAGE_EMULATOR_HOST', gcs_endpoint)
    monkeypatch.setenv(_BACKEND_VAR, 'metamist')
    monkeypatch.setenv(main_mod.RESOURCES_BUCKET_VAR, str(gcs_bucket.name))
    assert main_mod.build_labels().release == '2026-09-01'


def test_a_bucket_without_the_pinned_build_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, gcs_endpoint: str, gcs_bucket: storage.Bucket
) -> None:
    # A table under another build's prefix is not the pinned one.
    gcs_bucket.blob(
        f'reference-phenotype-terms/hpo/2026-09-01/0000000000000000/{phenotype_terms.FILE_NAME}'
    ).upload_from_string(phenotype_terms.encode(_TABLE))
    monkeypatch.setenv('STORAGE_EMULATOR_HOST', gcs_endpoint)
    monkeypatch.setenv(_BACKEND_VAR, 'metamist')
    monkeypatch.setenv(main_mod.RESOURCES_BUCKET_VAR, str(gcs_bucket.name))
    with pytest.raises(SystemExit, match='lacks the pinned term table'):
        main_mod.build_labels()


def test_each_request_for_the_table_has_the_timeout_and_leaves_retrying_to_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _reading_from(monkeypatch, phenotype_terms.encode(_TABLE))
    assert main_mod.build_labels().release == '2026-09-01'
    assert client.objects == [(_BUCKET, phenotype_labels.TERM_TABLE_OBJECT)]
    # With a retry of its own the client would pause and ask again past the budget.
    assert client.downloads == [(main_mod.TERM_TABLE_REQUEST_TIMEOUT_SECONDS, None)]


@pytest.mark.parametrize(
    'failure',
    [
        requests.ConnectionError(_QUOTED),
        requests.Timeout(_QUOTED),
        api_exceptions.ServiceUnavailable(_QUOTED),
        auth_exceptions.TransportError(requests.ConnectionError(_QUOTED)),
    ],
    ids=lambda failure: type(failure).__name__,
)
def test_a_request_that_fails_in_passing_is_made_again(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    client = _reading_from(monkeypatch, failure, phenotype_terms.encode(_TABLE))
    assert main_mod.build_labels().release == '2026-09-01'
    assert client.downloads == [(main_mod.TERM_TABLE_REQUEST_TIMEOUT_SECONDS, None)] * 2


@pytest.mark.parametrize(
    ('failure', 'reason', 'attempts'),
    [
        pytest.param(api_exceptions.Forbidden(_QUOTED), 'may not read it', 1, id='no-grant'),
        pytest.param(api_exceptions.NotFound(_QUOTED), 'lacks the pinned term table', 1, id='no-object'),
        pytest.param(api_exceptions.BadRequest(_QUOTED), r'BadRequest \(HTTP 400\)', 1, id='another-answer'),
        pytest.param(auth_exceptions.RefreshError(_QUOTED), 'RefreshError', 1, id='no-credential'),
        pytest.param(google.resumable_media.DataCorruption(None, _QUOTED), 'DataCorruption', 1, id='corrupt-bytes'),
        pytest.param(requests.exceptions.ContentDecodingError(_QUOTED), 'ContentDecodingError', 1, id='transport'),
        pytest.param(
            requests.ConnectionError(_QUOTED), 'no attempt completed within .* ConnectionError', None, id='unreachable'
        ),
        pytest.param(
            api_exceptions.ServiceUnavailable(_QUOTED),
            r'no attempt completed within .* ServiceUnavailable \(HTTP 503\)',
            None,
            id='unavailable',
        ),
    ],
)
def test_a_read_that_does_not_complete_ends_the_start_with_the_setting_and_the_table(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, reason: str, attempts: int | None
) -> None:
    client = _reading_from(monkeypatch, failure)
    with pytest.raises(SystemExit, match=reason) as stopped:
        main_mod.build_labels()
    message = str(stopped.value)
    assert message.startswith(f'{main_mod.RESOURCES_BUCKET_VAR}: ')
    assert f'gs://{_BUCKET}/{phenotype_labels.TERM_TABLE_OBJECT}' in message
    # An error's own text quotes the request, so none of it is in the message.
    assert _SIGNATURE not in message
    assert _TOKEN not in message
    assert 'Bearer' not in message
    # A failure that may pass is asked again until the budget is spent; any other ends the start at once.
    assert attempts is None or len(client.downloads) == attempts
    assert stopped.value.__cause__ is not None


def test_the_budget_ends_a_read_whose_every_attempt_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _reading_from(monkeypatch, api_exceptions.ServiceUnavailable(_QUOTED))
    monkeypatch.setattr(main_mod, 'TERM_TABLE_DOWNLOAD_BUDGET_SECONDS', 0.0)
    with pytest.raises(SystemExit, match='no attempt completed within 0 s'):
        main_mod.build_labels()
    # Time has passed by the first failure, so no second attempt begins.
    assert len(client.downloads) == 1


def test_the_pinned_object_is_the_table_s_file_under_a_build_of_the_term_tables() -> None:
    # The build writes `<root>/<source>/<version>/<build id>/<file>` (tools/resources/build.py).
    root, source, version, build_id, name = phenotype_labels.TERM_TABLE_OBJECT.split('/')
    assert (root, name) == ('reference-phenotype-terms', phenotype_terms.FILE_NAME)
    assert source
    assert version
    assert len(build_id) == 16
    assert set(build_id) <= set('0123456789abcdef')


def test_the_pinned_build_is_of_the_release_the_reference_manifest_pins() -> None:
    manifest = tomllib.loads((_REPO_ROOT / 'resources' / 'reference.toml').read_text('utf-8'))
    (ontology,) = [entry for entry in manifest['table'] if entry['id'] == 'hpo-ontology']
    prefix = f'reference-phenotype-terms/{ontology["source"]}/{ontology["version"]}/'
    assert phenotype_labels.TERM_TABLE_BUILD.startswith(prefix)


def test_no_backend_selected_names_the_selector(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(_BACKEND_VAR, raising=False)
    with pytest.raises(SystemExit, match=_BACKEND_VAR):
        main_mod.build_labels()
