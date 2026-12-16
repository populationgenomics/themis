"""The operator client over a transport that answers what a test gives it: what a call sends, and what it raises."""

from __future__ import annotations

import io
from collections.abc import Callable

import pytest
import requests
import requests.adapters

from themis.rpc import sample_metadata_pb2
from themis.workbench.rpc import workbench_pb2 as workbench_rpc_pb2
from tools import clu, web_app

_ORIGIN = 'https://app.example.org'
_ACCOUNT = 'themis-clu@a-project.iam.gserviceaccount.com'
_WORKBENCH = workbench_rpc_pb2.DESCRIPTOR.services_by_name['Workbench']
_LISTING = sample_metadata_pb2.ListProjectFamiliesResponse(
    families=[sample_metadata_pb2.ListedFamily(family_id='f-7', external_id='fam-19')]
)


class _Signed:
    """Credentials that hold a token already, so the client signs nothing through IAM."""

    valid = True
    token = 'a-bearer'  # noqa: S105 — fixture token


def _reply(body: bytes) -> requests.Response:
    response = requests.Response()
    response.status_code = 200
    response.headers['Content-Type'] = 'application/proto'
    response.raw = io.BytesIO(body)
    return response


def _client(
    monkeypatch: pytest.MonkeyPatch, answer: Callable[[requests.PreparedRequest], requests.Response]
) -> web_app.Workbench:
    """The client, with `answer` in place of the transport."""
    monkeypatch.setattr(clu, 'iap_jwt_credentials', lambda *_: _Signed())
    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', lambda _adapter, request, **_: answer(request))
    return web_app.Workbench(_ORIGIN, _ACCOUNT)


def test_the_family_listing_is_asked_of_the_rpc_that_takes_its_request_and_the_request_names_the_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[requests.PreparedRequest] = []

    def answer(request: requests.PreparedRequest) -> requests.Response:
        sent.append(request)
        return _reply(_LISTING.SerializeToString())

    listing = _client(monkeypatch, answer).list_project_families('prj_1')

    assert listing == _LISTING
    [request] = sent
    rpcs = f'{_ORIGIN}/api/rpc/{_WORKBENCH.full_name}/'
    assert request.method == 'POST'
    assert request.url is not None
    assert request.url.startswith(rpcs)
    rpc = _WORKBENCH.methods_by_name[request.url.removeprefix(rpcs)]
    assert rpc.input_type.full_name == sample_metadata_pb2.ListProjectFamiliesRequest.DESCRIPTOR.full_name
    assert rpc.output_type.full_name == sample_metadata_pb2.ListProjectFamiliesResponse.DESCRIPTOR.full_name
    assert isinstance(request.body, bytes)
    stated = sample_metadata_pb2.ListProjectFamiliesRequest.FromString(request.body)
    assert stated == sample_metadata_pb2.ListProjectFamiliesRequest(project_id='prj_1')


@pytest.mark.parametrize(
    ('thread_id', 'cursor', 'stated'),
    [
        (None, None, workbench_rpc_pb2.ReadStoredConversationRequest(analysis_id='an_1')),
        ('7', 104, workbench_rpc_pb2.ReadStoredConversationRequest(analysis_id='an_1', thread_id='7', cursor=104)),
    ],
    ids=["the coordinator's conversation from its start", "a sub-agent's from a cursor"],
)
def test_a_stored_conversation_is_asked_of_the_rpc_that_takes_its_request_with_the_thread_and_the_cursor_given(
    monkeypatch: pytest.MonkeyPatch,
    thread_id: str | None,
    cursor: int | None,
    stated: workbench_rpc_pb2.ReadStoredConversationRequest,
) -> None:
    sent: list[requests.PreparedRequest] = []
    stored = workbench_rpc_pb2.StoredConversation(entries=['{"id": 105}'], cursor=105)
    stored.session.lease_state = workbench_rpc_pb2.StoredSessionState.LEASE_STATE_LIVE

    def answer(request: requests.PreparedRequest) -> requests.Response:
        sent.append(request)
        return _reply(stored.SerializeToString())

    reply = _client(monkeypatch, answer).read_stored_conversation('an_1', thread_id, cursor)

    assert reply == stored
    [request] = sent
    assert request.url == f'{_ORIGIN}/api/rpc/{_WORKBENCH.full_name}/ReadStoredConversation'
    assert isinstance(request.body, bytes)
    assert workbench_rpc_pb2.ReadStoredConversationRequest.FromString(request.body) == stated


@pytest.mark.parametrize(
    'broken',
    [
        requests.exceptions.ChunkedEncodingError('the connection broke off inside the body'),
        requests.exceptions.ContentDecodingError('the body is not the gzip its headers state'),
    ],
    ids=['cut short', 'not decodable'],
)
def test_an_answer_whose_body_does_not_arrive_whole_may_come_if_asked_again_and_the_app_may_have_acted(
    monkeypatch: pytest.MonkeyPatch, broken: requests.RequestException
) -> None:
    def answer(_: requests.PreparedRequest) -> requests.Response:
        raise broken

    with pytest.raises(web_app.UnavailableError, match='ListProjectFamilies: incomplete reply') as raised:
        _client(monkeypatch, answer).list_project_families('prj_1')
    assert isinstance(raised.value, web_app.TRANSIENT_ERRORS)
    assert not isinstance(raised.value, web_app.NOT_ACTED_ON)


def test_a_200_whose_body_is_not_the_reply_s_message_is_neither_asked_again_nor_taken_as_not_acted_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inside_a_family = _LISTING.SerializeToString()[:-3]
    client = _client(monkeypatch, lambda _: _reply(inside_a_family))
    with pytest.raises(web_app.RpcError, match='unexpected reply: a 200 whose body is no ListProject') as raised:
        client.list_project_families('prj_1')
    assert not isinstance(raised.value, (*web_app.TRANSIENT_ERRORS, *web_app.NOT_ACTED_ON))
