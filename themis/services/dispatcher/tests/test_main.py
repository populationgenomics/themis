"""The settings the dispatcher's entrypoint requires."""

from __future__ import annotations

import pytest

from themis.services.dispatcher import __main__ as main_mod

_ENV = {
    'THEMIS_SESSION_STORE_URL': 'https://themis-session-store-abc123-ts.a.run.app',
    'THEMIS_SESSION_TOKEN_KEY_VERSION': (
        'projects/example-project/locations/australia-southeast1/keyRings/themis/cryptoKeys/session-token'
        '/cryptoKeyVersions/1'
    ),
    'THEMIS_SANDBOX_JOB_PROJECT': 'example-project',
    'THEMIS_SANDBOX_JOB_REGION': 'australia-southeast1',
    'THEMIS_SANDBOX_JOB_NAME': 'themis-sandbox',
}


def test_the_settings_are_read_from_the_environment() -> None:
    settings = main_mod.settings_from(_ENV)

    assert settings == main_mod.Settings(
        session_store_url='https://themis-session-store-abc123-ts.a.run.app',
        session_token_key_version=(
            'projects/example-project/locations/australia-southeast1/keyRings/themis/cryptoKeys/session-token'
            '/cryptoKeyVersions/1'
        ),
        job_project='example-project',
        job_region='australia-southeast1',
        job_name='themis-sandbox',
    )


@pytest.mark.parametrize('missing', sorted(_ENV))
def test_the_process_ends_before_it_serves_when_a_setting_is_missing(
    missing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in _ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv(missing)

    with pytest.raises(SystemExit, match=missing):
        main_mod.main()


def test_an_empty_setting_counts_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in _ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv('THEMIS_SESSION_STORE_URL', '')

    with pytest.raises(SystemExit, match='THEMIS_SESSION_STORE_URL'):
        main_mod.main()
