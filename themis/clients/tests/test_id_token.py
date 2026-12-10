"""The runtime SA's ID token as an HTTP `Authorization` value, over credentials that stand in for the platform's."""

from __future__ import annotations

import datetime
from typing import override

import google.auth.credentials
import google.auth.transport
import grpc
import pytest

from themis.clients import id_token


class _Minted(google.auth.credentials.Credentials):
    """Credentials that mint `token-1`, `token-2`, … at each refresh, each good for an hour."""

    built: list[_Minted]

    def __init__(
        self, request: google.auth.transport.Request, *, target_audience: str, use_metadata_identity_endpoint: bool
    ) -> None:
        super().__init__()
        del request
        self.audience = target_audience
        self.from_the_identity_endpoint = use_metadata_identity_endpoint
        self.refreshes = 0
        self.built.append(self)

    @override
    def refresh(self, request: google.auth.transport.Request) -> None:
        del request
        self.refreshes += 1
        self.token = f'token-{self.refreshes}'
        self.expiry = datetime.datetime.now(datetime.UTC).replace(tzinfo=None) + datetime.timedelta(hours=1)

    def expire(self) -> None:
        self.expiry = datetime.datetime.now(datetime.UTC).replace(tzinfo=None) - datetime.timedelta(seconds=1)


@pytest.fixture
def minted(monkeypatch: pytest.MonkeyPatch) -> list[_Minted]:
    """Every credentials object the helper builds while the platform's are stood in for."""
    built: list[_Minted] = []
    monkeypatch.setattr(_Minted, 'built', built, raising=False)
    monkeypatch.setattr(id_token.compute_engine, 'IDTokenCredentials', _Minted)
    return built


def test_the_authorization_value_is_a_bearer_token_minted_for_the_audience(minted: list[_Minted]) -> None:
    authorization = id_token.http_authorization('an-audience')
    assert authorization() == 'Bearer token-1'
    (credentials,) = minted
    assert (credentials.audience, credentials.from_the_identity_endpoint) == ('an-audience', True)


def test_a_token_is_reused_until_it_nears_expiry_and_then_minted_again(minted: list[_Minted]) -> None:
    authorization = id_token.http_authorization('an-audience')
    assert [authorization(), authorization()] == ['Bearer token-1', 'Bearer token-1']
    minted[0].expire()
    assert [authorization(), authorization()] == ['Bearer token-2', 'Bearer token-2']


def test_channel_credentials_are_minted_the_same_way(minted: list[_Minted]) -> None:
    assert isinstance(id_token.channel_credentials('https://callee.example'), grpc.ChannelCredentials)
    (credentials,) = minted
    assert (credentials.audience, credentials.from_the_identity_endpoint) == ('https://callee.example', True)
