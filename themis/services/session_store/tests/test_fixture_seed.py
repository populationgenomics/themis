"""The seed of the fixture backend: what it must state, and what an Analysis outside it meets."""

from __future__ import annotations

import grpc
import pytest

from themis.rpc import session_store_pb2
from themis.services.session_store import fixture
from themis.services.session_store.tests import harness


def test_a_seed_gives_the_session_id_of_each_analysis() -> None:
    seed = '{"analyses": {"ana-1": "sesn-1", "ana-2": "sesn-2"}}'

    assert fixture.parse_seed(seed, var_name='SEED') == {'ana-1': 'sesn-1', 'ana-2': 'sesn-2'}


def test_a_seed_may_state_a_deployment_without_an_analysis() -> None:
    assert fixture.parse_seed('{"analyses": {}}', var_name='SEED') == {}


@pytest.mark.parametrize(
    ('seed', 'said'),
    [
        (None, 'SEED is required'),
        ('{not json', 'not valid JSON'),
        ('[]', 'the one key "analyses"'),
        ('{}', 'the one key "analyses"'),
        ('{"analyses": {}, "sessions": {}}', 'the one key "analyses"'),
        ('{"analyses": []}', 'analysis id -> non-empty session id'),
        ('{"analyses": {"ana-1": 7}}', 'analysis id -> non-empty session id'),
        ('{"analyses": {"ana-1": ""}}', 'analysis id -> non-empty session id'),
        ('{"analyses": {"ana-1": "sesn-1", "ana-2": "sesn-1"}}', 'the same session id'),
    ],
    ids=[
        'unset',
        'not-json',
        'not-an-object',
        'no-analyses',
        'an-unknown-section',
        'analyses-not-an-object',
        'a-session-id-that-is-no-string',
        'an-empty-session-id',
        'one-session-id-for-two-analyses',
    ],
)
def test_a_malformed_seed_stops_the_start(seed: str | None, said: str) -> None:
    with pytest.raises(SystemExit, match=said):
        fixture.parse_seed(seed, var_name='SEED')


def test_an_append_for_an_analysis_outside_the_seed_fails_and_stores_nothing() -> None:
    store = fixture.FixtureStorage({harness.OTHER_ANALYSIS_ID: harness.OTHER_SESSION_ID})

    with harness.serving(store) as served:
        with pytest.raises(grpc.RpcError):
            harness.append(served, 'r-1')
        response = served.stub.ReadInbound(session_store_pb2.ReadInboundRequest(), metadata=harness.worker())

    assert list(response.messages) == []
    assert served.wake_ups.enqueued == []
