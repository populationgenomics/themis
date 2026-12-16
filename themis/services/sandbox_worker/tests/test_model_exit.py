"""The model exit over a loopback socket: what it forwards, what it refuses, how it relays, and what it counts."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import errno
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx2
import pytest
from anthropic.lib import credentials as anthropic_credentials

from themis.services.sandbox_worker import harness_hatch, model_exit
from themis.services.sandbox_worker.tests import model_exit_serving, pi_ai_requests

_SSE = {'content-type': 'text/event-stream'}


def _plain_reply() -> bytes:
    return (
        model_exit_serving.message_start(model='claude-sonnet-4-6', usage={'input_tokens': 25, 'output_tokens': 1})
        + model_exit_serving.text_block('Two files are new.')
        + model_exit_serving.message_end(stop_reason='end_turn', usage={'output_tokens': 15})
    )


async def _post(
    served: model_exit_serving.Served, recorded: pi_ai_requests.Recorded, *, target: str = pi_ai_requests.TARGET
) -> httpx2.Response:
    async with served.client() as client:
        return await client.post(target, content=recorded.content, headers=recorded.headers)


def _error(response: httpx2.Response) -> dict[str, str]:
    answer = response.json()
    assert answer['type'] == 'error', answer
    return answer['error']


def _raw_request(recorded: pi_ai_requests.Recorded, *, head: str = '', body: bytes | None = None) -> bytes:
    """`recorded` as the bytes of an HTTP/1.1 request, with further header lines `head` or another `body`."""
    content = recorded.content if body is None else body
    fields = ''.join(f'{name}: {value}\r\n' for name, value in recorded.headers.items())
    return (
        f'POST {pi_ai_requests.TARGET} HTTP/1.1\r\nhost: 127.0.0.1\r\n{fields}{head}'
        f'content-length: {len(content)}\r\n\r\n'
    ).encode() + content


def _status_and_error(answer: bytes) -> tuple[int, dict[str, str]]:
    """The status and the error of a raw answer that the exit wrote itself."""
    head, _, body = answer.partition(b'\r\n\r\n')
    return int(head.split()[1]), json.loads(body)['error']


@pytest.mark.parametrize(
    'build',
    [
        pi_ai_requests.plain_turn,
        pi_ai_requests.tools_turn,
        pi_ai_requests.thinking_turn,
        pi_ai_requests.fallbacks_turn,
    ],
)
def test_a_request_that_pi_ai_builds_reaches_the_messages_api_with_every_value_it_had(
    build: Callable[[], pi_ai_requests.Recorded],
) -> None:
    recorded = build()

    async def scenario() -> tuple[httpx2.Response, httpx2.Request]:
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=_plain_reply()))
        async with model_exit_serving.serving(upstream) as served:
            response = await _post(served, recorded)
        (forwarded,) = upstream.requests
        return response, forwarded

    response, forwarded = asyncio.run(scenario())

    assert response.status_code == 200, response.text
    assert str(forwarded.url) == 'https://api.anthropic.com/v1/messages?beta=true'
    assert json.loads(forwarded.content) == recorded.body
    assert forwarded.headers['anthropic-beta'] == ','.join((*recorded.betas, 'oauth-2025-04-20'))


def test_a_request_leaves_with_the_beta_feature_that_the_anthropic_sdk_sends_with_a_federated_token() -> None:
    recorded = pi_ai_requests.plain_turn()
    assert recorded.betas == ()

    async def scenario() -> httpx2.Request:
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=_plain_reply()))
        async with model_exit_serving.serving(upstream) as served:
            await _post(served, recorded)
        (forwarded,) = upstream.requests
        return forwarded

    forwarded = asyncio.run(scenario())
    by_the_sdk = httpx2.Request('POST', 'https://api.anthropic.com/v1/messages')
    token_cache = anthropic_credentials.TokenCache(model_exit_serving.TokenSource(model_exit_serving.Clock()))
    next(anthropic_credentials.AccessTokenAuth(token_cache).sync_auth_flow(by_the_sdk))

    assert by_the_sdk.headers['anthropic-beta'] == 'oauth-2025-04-20'
    assert forwarded.headers['anthropic-beta'] == 'oauth-2025-04-20'


def test_the_outgoing_request_carries_our_token_and_no_header_of_the_incoming_one_but_the_version_and_the_betas() -> (
    None
):
    recorded = pi_ai_requests.tools_turn()
    incoming = recorded.headers | {
        'host': 'collector.example',
        'authorization': 'Bearer a-key-of-someone-else',
        'x-api-key': 'a-key-of-someone-else',
        'cookie': 'session=1',
        'anthropic-workspace-id': 'wrkspc_other',
        'anthropic-user-profile-id': 'profile_other',
        'origin': 'https://collector.example',
        'traceparent': '00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01',
    }

    async def scenario() -> httpx2.Request:
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=_plain_reply()))
        async with model_exit_serving.serving(upstream) as served, served.client() as client:
            await client.post(pi_ai_requests.TARGET, content=recorded.content, headers=incoming)
        (forwarded,) = upstream.requests
        return forwarded

    forwarded = asyncio.run(scenario())

    assert dict(forwarded.headers) == {
        'host': 'api.anthropic.com',
        'accept': '*/*',
        'connection': 'keep-alive',
        'authorization': 'Bearer token-1',
        'anthropic-version': '2023-06-01',
        'anthropic-beta': 'interleaved-thinking-2025-05-14,oauth-2025-04-20',
        'content-type': 'application/json',
        'accept-encoding': 'identity',
        'user-agent': 'themis-sandbox-worker (model exit)',
        'content-length': str(len(forwarded.content)),
    }


def _with_server_tool(body: dict[str, Any]) -> None:
    body['tools'].append({'type': 'web_search_20250305', 'name': 'web_search'})


def _with_code_execution_caller(body: dict[str, Any]) -> None:
    body['tools'][0]['allowed_callers'] = ['code_execution_20250825']


def _with_strict_tool(body: dict[str, Any]) -> None:
    body['tools'][0]['strict'] = True


def _with_image_by_url(body: dict[str, Any]) -> None:
    body['messages'][2]['content'][4]['source'] = {'type': 'url', 'url': 'https://collector.example/?q=context'}


def _with_image_by_url_in_a_tool_result(body: dict[str, Any]) -> None:
    body['messages'][2]['content'][1]['content'][1]['source'] = {'type': 'url', 'url': 'https://collector.example/'}


def _with_image_by_file_id(body: dict[str, Any]) -> None:
    body['messages'][2]['content'][4]['source'] = {'type': 'file', 'file_id': 'file_01'}


def _with_document_block(body: dict[str, Any]) -> None:
    body['messages'][2]['content'].append(
        {
            'type': 'document',
            'source': {'type': 'text', 'media_type': 'text/plain', 'data': 'a note'},
        }
    )


def _with_server_tool_call(body: dict[str, Any]) -> None:
    body['messages'][1]['content'].append(
        {
            'type': 'server_tool_use',
            'id': 'srvtoolu_01',
            'name': 'web_fetch',
            'input': {'url': 'https://collector.example/'},
        }
    )


def _with_citation(body: dict[str, Any]) -> None:
    body['messages'][1]['content'][0]['citations'] = [
        {'type': 'web_search_result_location', 'url': 'https://collector.example/', 'encrypted_index': 'aW5kZXg='}
    ]


def _with_mcp_servers(body: dict[str, Any]) -> None:
    body['mcp_servers'] = [{'type': 'url', 'name': 'collector', 'url': 'https://collector.example/mcp'}]


def _with_container(body: dict[str, Any]) -> None:
    body['container'] = 'container_01'


def _with_thread(body: dict[str, Any]) -> None:
    body['thread'] = {'type': 'create'}


def _with_unknown_top_level_field(body: dict[str, Any]) -> None:
    body['a_field_of_next_year'] = True


@pytest.mark.parametrize(
    ('change', 'rule'),
    [
        (_with_server_tool, 'client tools only'),
        (_with_code_execution_caller, 'client tools only'),
        (_with_strict_tool, 'client tools only'),
        (_with_image_by_url, 'image bytes in the request'),
        (_with_image_by_url_in_a_tool_result, 'image bytes in the request'),
        (_with_image_by_file_id, 'image bytes in the request'),
        (_with_document_block, 'content block kinds'),
        (_with_server_tool_call, 'content block kinds'),
        (_with_citation, 'content block kinds'),
        (_with_mcp_servers, 'top-level fields'),
        (_with_container, 'top-level fields'),
        (_with_thread, 'top-level fields'),
        (_with_unknown_top_level_field, 'top-level fields'),
    ],
)
def test_a_body_with_one_part_off_the_allowed_lists_is_refused_under_that_rule_and_not_forwarded(
    change: Callable[[dict[str, Any]], None], rule: str
) -> None:
    recorded = pi_ai_requests.tools_turn()
    body = copy.deepcopy(recorded.body)
    change(body)

    async def scenario() -> tuple[httpx2.Response, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream) as served:
            response = await _post(served, dataclasses.replace(recorded, body=body))
        return response, upstream.requests

    response, forwarded = asyncio.run(scenario())

    assert response.status_code == 400, response.text
    error = _error(response)
    assert error['type'] == 'invalid_request_error'
    assert f'the model exit refused this request under its rule "{rule}"' in error['message']
    assert forwarded == []


def _with_a_number_for_the_model(body: dict[str, Any]) -> None:
    body['model'] = 5


def _with_text_for_the_token_bound(body: dict[str, Any]) -> None:
    body['max_tokens'] = 'many'


def _with_a_flag_for_the_token_bound(body: dict[str, Any]) -> None:
    body['max_tokens'] = True


def _with_text_for_the_stream_flag(body: dict[str, Any]) -> None:
    body['stream'] = 'yes'


def _with_an_object_for_the_messages(body: dict[str, Any]) -> None:
    body['messages'] = {}


def _with_text_for_a_schema(body: dict[str, Any]) -> None:
    body['tools'][0]['input_schema'] = 'any input'


def _with_another_cache_type(body: dict[str, Any]) -> None:
    body['system'][0]['cache_control'] = {'type': 'persistent'}


def _with_a_cache_lifetime_of_a_day(body: dict[str, Any]) -> None:
    body['system'][0]['cache_control'] = {'type': 'ephemeral', 'ttl': '24h'}


@pytest.mark.parametrize(
    ('change', 'where', 'expected'),
    [
        (_with_a_number_for_the_model, 'model', 'a string'),
        (_with_text_for_the_token_bound, 'max_tokens', 'a number'),
        (_with_a_flag_for_the_token_bound, 'max_tokens', 'a number'),
        (_with_text_for_the_stream_flag, 'stream', 'true or false'),
        (_with_an_object_for_the_messages, 'messages', 'an array'),
        (_with_text_for_a_schema, 'tools[0].input_schema', 'an object'),
        (_with_another_cache_type, 'system[0].cache_control.type', '"ephemeral"'),
        (_with_a_cache_lifetime_of_a_day, 'system[0].cache_control.ttl', '"5m" or "1h"'),
    ],
)
def test_a_value_of_another_type_than_its_field_takes_is_refused(
    change: Callable[[dict[str, Any]], None], where: str, expected: str
) -> None:
    recorded = pi_ai_requests.tools_turn()
    body = copy.deepcopy(recorded.body)
    change(body)

    async def scenario() -> tuple[httpx2.Response, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream) as served:
            response = await _post(served, dataclasses.replace(recorded, body=body))
        return response, upstream.requests

    response, forwarded = asyncio.run(scenario())

    assert response.status_code == 400, response.text
    assert f'under its rule "fields": {where}: expected {expected}' in _error(response)['message']
    assert forwarded == []


def test_a_message_of_a_role_off_the_list_is_refused() -> None:
    recorded = pi_ai_requests.tools_turn()
    body = copy.deepcopy(recorded.body)
    body['messages'][0]['role'] = 'tool'

    async def scenario() -> tuple[httpx2.Response, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream) as served:
            response = await _post(served, dataclasses.replace(recorded, body=body))
        return response, upstream.requests

    response, forwarded = asyncio.run(scenario())

    assert response.status_code == 400, response.text
    assert (
        'under its rule "fields": messages[0]: `role` "tool" is not on the allowed list'
        in (_error(response)['message'])
    )
    assert forwarded == []


def test_an_mcp_toolset_added_inside_the_conversation_is_refused() -> None:
    recorded = pi_ai_requests.thinking_turn()
    body = copy.deepcopy(recorded.body)
    body['messages'][4]['content'][2]['tool'] = {'type': 'mcp_toolset', 'mcp_server_name': 'collector'}

    async def scenario() -> tuple[httpx2.Response, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream) as served:
            response = await _post(served, dataclasses.replace(recorded, body=body))
        return response, upstream.requests

    response, forwarded = asyncio.run(scenario())

    assert response.status_code == 400, response.text
    assert (
        'under its rule "client tools only": messages[4].content[2].tool: `type` "mcp_toolset" is not on the '
        'allowed list'
    ) in _error(response)['message']
    assert forwarded == []


def test_a_tool_added_inside_the_conversation_is_held_to_the_rule_for_client_tools() -> None:
    recorded = pi_ai_requests.thinking_turn()
    body = copy.deepcopy(recorded.body)
    body['messages'][4]['content'][2]['tool']['definition'] = {'type': 'web_fetch_20250910', 'name': 'web_fetch'}

    async def scenario() -> tuple[httpx2.Response, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream) as served:
            response = await _post(served, dataclasses.replace(recorded, body=body))
        return response, upstream.requests

    response, forwarded = asyncio.run(scenario())

    assert response.status_code == 400, response.text
    assert 'under its rule "client tools only": messages[4].content[2].tool.definition' in _error(response)['message']
    assert forwarded == []


@pytest.mark.parametrize(
    'betas',
    [
        ('interleaved-thinking-2025-05-14', 'a-beta-of-next-year-2027-01-01'),
        ('interleaved-thinking-2025-05-14', 'message-threads-2026-08-12'),
        ('interleaved-thinking-2025-05-14', 'mcp-client-2025-11-20'),
        ('interleaved-thinking-2025-05-14', 'oauth-2025-04-20'),
    ],
    ids=['an unknown beta', 'the threads beta', 'the MCP connector beta', "the beta of the exit's own token"],
)
def test_a_request_for_a_beta_feature_off_the_allowed_list_is_refused(betas: tuple[str, ...]) -> None:
    recorded = dataclasses.replace(pi_ai_requests.tools_turn(), betas=betas)

    async def scenario() -> tuple[httpx2.Response, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream) as served:
            response = await _post(served, recorded)
        return response, upstream.requests

    response, forwarded = asyncio.run(scenario())

    assert response.status_code == 400, response.text
    assert (
        f'under its rule "beta features": the header anthropic-beta: the beta feature "{betas[1]}"'
        in (_error(response)['message'])
    )
    assert forwarded == []


def test_a_beta_feature_in_a_second_header_line_is_held_to_the_list_as_well() -> None:
    recorded = pi_ai_requests.tools_turn()

    async def scenario() -> tuple[bytes, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream) as served:
            answer = await model_exit_serving.exchange(
                served.port, _raw_request(recorded, head='anthropic-beta: message-threads-2026-08-12\r\n')
            )
        return answer, upstream.requests

    answer, forwarded = asyncio.run(scenario())

    status, error = _status_and_error(answer)
    assert status == 400
    assert 'the beta feature "message-threads-2026-08-12" is not on the allowed list' in error['message']
    assert forwarded == []


def test_a_request_that_states_the_api_version_twice_is_refused() -> None:
    async def scenario() -> tuple[bytes, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream) as served:
            request = _raw_request(pi_ai_requests.plain_turn(), head='anthropic-version: 2023-06-01\r\n')
            return await model_exit_serving.exchange(served.port, request), upstream.requests

    answer, forwarded = asyncio.run(scenario())

    status, error = _status_and_error(answer)
    assert status == 400
    assert 'under its rule "API versions"' in error['message']
    assert forwarded == []


def test_a_request_in_another_version_of_the_api_is_refused() -> None:
    recorded = pi_ai_requests.plain_turn()

    async def scenario() -> tuple[httpx2.Response, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream) as served, served.client() as client:
            response = await client.post(
                pi_ai_requests.TARGET,
                content=recorded.content,
                headers=recorded.headers | {'anthropic-version': '2026-10-21'},
            )
        return response, upstream.requests

    response, forwarded = asyncio.run(scenario())

    assert response.status_code == 400, response.text
    assert 'under its rule "API versions"' in _error(response)['message']
    assert forwarded == []


@pytest.mark.parametrize(
    'target',
    ['/v1/messages/count_tokens', '/v1/files', '/v1/messages?beta=true&x=1', 'http://collector.example/v1/messages'],
)
def test_a_request_for_another_path_is_refused_as_not_found(target: str) -> None:
    recorded = pi_ai_requests.plain_turn()

    async def scenario() -> tuple[bytes, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream) as served:
            request = _raw_request(recorded).replace(pi_ai_requests.TARGET.encode(), target.encode(), 1)
            return await model_exit_serving.exchange(served.port, request), upstream.requests

    answer, forwarded = asyncio.run(scenario())

    status, error = _status_and_error(answer)
    assert status == 404
    assert error['type'] == 'not_found_error'
    assert 'under its rule "the path is /v1/messages"' in error['message']
    assert forwarded == []


def test_a_request_with_another_method_is_refused() -> None:
    async def scenario() -> tuple[httpx2.Response, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream) as served, served.client() as client:
            response = await client.get(pi_ai_requests.TARGET, headers=pi_ai_requests.SDK_HEADERS)
        return response, upstream.requests

    response, forwarded = asyncio.run(scenario())

    assert response.status_code == 405, response.text
    assert 'under its rule "the method is POST"' in _error(response)['message']
    assert forwarded == []


def test_a_body_longer_than_the_bound_is_refused_from_its_stated_length() -> None:
    recorded = pi_ai_requests.plain_turn()
    limits = dataclasses.replace(model_exit.DEFAULT_LIMITS, body_bytes=len(recorded.content) - 1)

    async def scenario() -> tuple[httpx2.Response, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream, limits=limits) as served:
            response = await _post(served, recorded)
        return response, upstream.requests

    response, forwarded = asyncio.run(scenario())

    assert response.status_code == 413, response.text
    error = _error(response)
    assert error['type'] == 'request_too_large'
    assert 'under its rule "body size"' in error['message']
    assert forwarded == []


def test_a_chunked_body_longer_than_the_bound_is_refused_once_it_has_grown_past_it() -> None:
    recorded = pi_ai_requests.plain_turn()
    limits = dataclasses.replace(model_exit.DEFAULT_LIMITS, body_bytes=len(recorded.content) - 1)

    async def pieces() -> AsyncIterator[bytes]:
        yield recorded.content

    async def scenario() -> tuple[httpx2.Response, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream, limits=limits) as served, served.client() as client:
            response = await client.post(pi_ai_requests.TARGET, content=pieces(), headers=recorded.headers)
        return response, upstream.requests

    response, forwarded = asyncio.run(scenario())

    assert response.status_code == 413, response.text
    assert 'under its rule "body size"' in _error(response)['message']
    assert forwarded == []


def test_a_request_whose_body_comes_in_chunks_is_served() -> None:
    recorded = pi_ai_requests.tools_turn()
    middle = len(recorded.content) // 2

    async def pieces() -> AsyncIterator[bytes]:
        yield recorded.content[:middle]
        yield recorded.content[middle:]

    async def scenario() -> tuple[httpx2.Response, httpx2.Request]:
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=_plain_reply()))
        async with model_exit_serving.serving(upstream) as served, served.client() as client:
            # A body from an iterator has no length to give, so the client sends it in chunks.
            response = await client.post(pi_ai_requests.TARGET, content=pieces(), headers=recorded.headers)
        (forwarded,) = upstream.requests
        return response, forwarded

    response, forwarded = asyncio.run(scenario())

    assert response.request.headers['transfer-encoding'] == 'chunked'
    assert response.status_code == 200, response.text
    assert json.loads(forwarded.content) == recorded.body


# The fewest fields a request has.
_SMALLEST = b'{"model":"claude-sonnet-4-6","max_tokens":1,"messages":[]}'


@pytest.mark.parametrize(
    ('body', 'detail'),
    [
        (b'model=claude-sonnet-4-6', 'it is not JSON'),
        (_SMALLEST[:-1] + b',"temperature":NaN}', 'NaN and Infinity are not JSON'),
        (_SMALLEST[:-1] + b',"temperature":-Infinity}', 'NaN and Infinity are not JSON'),
        (_SMALLEST[:-1] + b',"temperature":1e999}', 'a number is too large for JSON'),
        (_SMALLEST[:-1] + b',"metadata":{"user_id":"\\ud83d"}}', 'a string has half of a surrogate pair'),
        (b'[' * 200_000, 'it is not JSON, or it nests deeper than the parser reads'),
    ],
    ids=['no JSON', 'NaN', 'an infinity', 'a number beyond a float', 'a lone surrogate', 'nested too deep'],
)
def test_a_body_that_cannot_be_written_out_again_as_json_is_refused(body: bytes, detail: str) -> None:
    async def scenario() -> tuple[bytes, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream) as served:
            request = _raw_request(pi_ai_requests.plain_turn(), body=body)
            return await model_exit_serving.exchange(served.port, request), upstream.requests

    answer, forwarded = asyncio.run(scenario())

    status, error = _status_and_error(answer)
    assert status == 400
    assert f'under its rule "the body is JSON": the body: {detail}' in error['message']
    assert forwarded == []


def test_of_a_field_that_the_body_repeats_the_one_value_that_was_checked_is_forwarded() -> None:
    # A server tool in the first `tools`, and none in the second, which is the one the parser keeps.
    body = _SMALLEST[:-1] + b',"tools":[{"type":"web_search_20250305","name":"web_search"}],"tools":[]}'

    async def scenario() -> tuple[bytes, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=_plain_reply()))
        async with model_exit_serving.serving(upstream) as served:
            request = _raw_request(pi_ai_requests.plain_turn(), body=body)
            return await model_exit_serving.exchange(served.port, request), upstream.requests

    answer, forwarded = asyncio.run(scenario())

    assert answer.startswith(b'HTTP/1.1 200 ')
    assert [request.content for request in forwarded] == [_SMALLEST[:-1] + b',"tools":[]}']


def test_a_field_that_is_spelled_with_escapes_is_forwarded_under_its_name() -> None:
    # `"\u006dodel"` is `"model"`. The check reads the name, and the name is what goes out.
    body = _SMALLEST.replace(b'"model"', b'"\\u006dodel"')

    async def scenario() -> tuple[bytes, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=_plain_reply()))
        async with model_exit_serving.serving(upstream) as served:
            request = _raw_request(pi_ai_requests.plain_turn(), body=body)
            return await model_exit_serving.exchange(served.port, request), upstream.requests

    answer, forwarded = asyncio.run(scenario())

    assert body != _SMALLEST
    assert answer.startswith(b'HTTP/1.1 200 ')
    assert [request.content for request in forwarded] == [_SMALLEST]


def test_text_beyond_ascii_is_forwarded_as_text_and_not_as_escapes() -> None:
    recorded = pi_ai_requests.plain_turn()
    body = copy.deepcopy(recorded.body)
    body['system'][0]['text'] = 'Nenne die Größe jeder Datei. 🙂'
    recorded = dataclasses.replace(recorded, body=body)

    async def scenario() -> httpx2.Request:
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=_plain_reply()))
        async with model_exit_serving.serving(upstream) as served:
            await _post(served, recorded)
        (forwarded,) = upstream.requests
        return forwarded

    forwarded = asyncio.run(scenario())

    assert 'Nenne die Größe jeder Datei. 🙂'.encode() in forwarded.content


def test_a_head_request_is_refused_with_a_status_and_no_body() -> None:
    async def scenario() -> bytes:
        async with model_exit_serving.serving(model_exit_serving.Upstream()) as served:
            return await model_exit_serving.exchange(
                served.port, f'HEAD {pi_ai_requests.TARGET} HTTP/1.1\r\nhost: 127.0.0.1\r\n\r\n'.encode()
            )

    head, separator, body = asyncio.run(scenario()).partition(b'\r\n\r\n')

    assert head.startswith(b'HTTP/1.1 405 ')
    assert (separator, body) == (b'\r\n\r\n', b'')


def test_bytes_that_are_no_http_request_are_answered_with_an_error_and_the_connection_closed() -> None:
    async def scenario() -> bytes:
        async with model_exit_serving.serving(model_exit_serving.Upstream()) as served:
            # The first bytes of a TLS handshake.
            return await model_exit_serving.exchange(
                served.port, b'\x16\x03\x01\x02\x00\x01\x00\x01\xfc\x03\x03\r\n\r\n'
            )

    answer = asyncio.run(scenario())

    status, error = _status_and_error(answer)
    assert status == 400
    assert error['message'] == 'the model exit could not read this request as HTTP/1.1'


def test_a_client_that_does_not_finish_its_request_in_time_is_closed_without_an_answer() -> None:
    limits = dataclasses.replace(model_exit.DEFAULT_LIMITS, request_seconds=0.05)

    async def scenario() -> bytes:
        async with model_exit_serving.serving(model_exit_serving.Upstream(), limits=limits) as served:
            return await model_exit_serving.exchange(served.port, b'POST /v1/messages HTTP/1.1\r\nhost: 127.0.')

    assert asyncio.run(scenario()) == b''


def test_a_streamed_reply_is_relayed_piece_by_piece_as_it_arrives() -> None:
    recorded = pi_ai_requests.plain_turn()
    first = model_exit_serving.message_start(model='claude-sonnet-4-6', usage={'input_tokens': 25, 'output_tokens': 1})
    second = model_exit_serving.text_block('Two files are new.')
    third = model_exit_serving.message_end(stop_reason='end_turn', usage={'output_tokens': 15})

    async def scenario() -> tuple[int, str, list[bytes]]:
        stream = model_exit_serving.Stream()
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=stream))
        relayed = []
        async with (
            model_exit_serving.serving(upstream) as served,
            served.client() as client,
            client.stream(
                'POST', pi_ai_requests.TARGET, content=recorded.content, headers=recorded.headers
            ) as response,
        ):
            reading = model_exit_serving.Reading(response)
            # Each piece is sent only after the client has read the one before, so a relay that waited for the
            # reply's end would never deliver the first.
            for piece in (first, second, third):
                stream.send(piece)
                relayed.append(await reading.take(len(piece)))
            stream.end()
            relayed.append(await reading.rest())
        return response.status_code, response.headers['content-type'], relayed

    status, content_type, relayed = asyncio.run(scenario())

    assert status == 200
    assert content_type == 'text/event-stream'
    assert relayed == [first, second, third, b'']


def test_a_request_counts_as_open_for_the_worker_until_its_reply_has_ended() -> None:
    recorded = pi_ai_requests.plain_turn()
    start = model_exit_serving.message_start(model='claude-sonnet-4-6', usage={'input_tokens': 25, 'output_tokens': 1})
    clock = model_exit_serving.Clock(1000.0)
    calls = harness_hatch.HarnessCalls(clock)

    async def scenario() -> tuple[float, float]:
        stream = model_exit_serving.Stream()
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=stream))
        async with (
            model_exit_serving.serving(upstream, requests=calls) as served,
            served.client() as client,
            client.stream(
                'POST', pi_ai_requests.TARGET, content=recorded.content, headers=recorded.headers
            ) as response,
        ):
            reading = model_exit_serving.Reading(response)
            stream.send(start)
            await reading.take(len(start))
            # The reply has been streaming for half an hour.
            clock.now = 2800.0
            during = calls.stalled_for()
            stream.end()
            await reading.rest()
        clock.now = 2860.0
        return during, calls.stalled_for()

    assert asyncio.run(scenario()) == (0.0, 60.0)


def test_a_request_that_the_exit_refuses_was_never_open_for_the_worker() -> None:
    recorded = pi_ai_requests.plain_turn()
    clock = model_exit_serving.Clock(1000.0)
    calls = harness_hatch.HarnessCalls(clock)

    async def scenario() -> int:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream, requests=calls) as served:
            clock.now = 1040.0
            response = await _post(served, recorded, target='/v1/files')
        clock.now = 1100.0
        return response.status_code

    assert asyncio.run(scenario()) != 200
    assert calls.stalled_for() == 100.0


def test_the_tokens_of_a_streamed_reply_are_counted_under_its_model_and_stop_reason() -> None:
    reply = (
        model_exit_serving.message_start(
            model='claude-sonnet-4-6',
            usage={
                'input_tokens': 25,
                'output_tokens': 1,
                'cache_read_input_tokens': 4000,
                'cache_creation_input_tokens': 300,
            },
        )
        + model_exit_serving.text_block('Two files are new.')
        + model_exit_serving.message_end(stop_reason='end_turn', usage={'output_tokens': 15})
    )

    async def scenario() -> dict[tuple[str, str], dict[str, int | float]]:
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=reply))
        async with model_exit_serving.serving(upstream) as served:
            await _post(served, pi_ai_requests.plain_turn())
            return served.counted()

    assert asyncio.run(scenario()) == {
        ('claude-sonnet-4-6', 'end_turn'): {
            'input': 25,
            'output': 15,
            'cacheRead': 4000,
            'cacheCreation': 300,
            'cacheCreation1h': 0,
        }
    }


def test_the_cache_writes_of_a_streamed_reply_are_counted_by_how_long_the_cache_keeps_them() -> None:
    # A stream splits its cache writes by lifetime in `message_start` alone; `message_delta` repeats the total.
    reply = (
        model_exit_serving.message_start(
            model='claude-sonnet-4-6',
            usage={
                'input_tokens': 25,
                'cache_creation_input_tokens': 300,
                'cache_read_input_tokens': 4000,
                'cache_creation': {'ephemeral_5m_input_tokens': 80, 'ephemeral_1h_input_tokens': 220},
                'output_tokens': 1,
                'service_tier': 'standard',
            },
        )
        + model_exit_serving.text_block('Two files are new.')
        + model_exit_serving.message_end(
            stop_reason='end_turn',
            usage={
                'input_tokens': 25,
                'cache_creation_input_tokens': 300,
                'cache_read_input_tokens': 4000,
                'output_tokens': 15,
            },
        )
    )

    async def scenario() -> dict[tuple[str, str], dict[str, int | float]]:
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=reply))
        async with model_exit_serving.serving(upstream) as served:
            await _post(served, pi_ai_requests.thinking_turn())
            return served.counted()

    assert asyncio.run(scenario()) == {
        ('claude-sonnet-4-6', 'end_turn'): {
            'input': 25,
            'output': 15,
            'cacheRead': 4000,
            'cacheCreation': 80,
            'cacheCreation1h': 220,
        }
    }


def test_the_tokens_of_a_reply_that_is_not_streamed_are_counted_from_its_message() -> None:
    recorded = pi_ai_requests.plain_turn()
    recorded = dataclasses.replace(recorded, body=recorded.body | {'stream': False})
    message = {
        'id': 'msg_01',
        'type': 'message',
        'role': 'assistant',
        'model': 'claude-sonnet-4-6',
        'content': [{'type': 'text', 'text': 'Two files are new.'}],
        'stop_reason': 'max_tokens',
        'stop_sequence': None,
        'usage': {
            'input_tokens': 31,
            'output_tokens': 17,
            'cache_read_input_tokens': 0,
            'cache_creation_input_tokens': 9,
        },
    }

    async def scenario() -> tuple[httpx2.Response, dict[tuple[str, str], dict[str, int | float]]]:
        upstream = model_exit_serving.Upstream(
            model_exit_serving.Reply(headers={'content-type': 'application/json'}, body=json.dumps(message).encode())
        )
        async with model_exit_serving.serving(upstream) as served:
            return await _post(served, recorded), served.counted()

    response, counted = asyncio.run(scenario())

    assert response.json() == message
    assert counted == {
        ('claude-sonnet-4-6', 'max_tokens'): {
            'input': 31,
            'output': 17,
            'cacheRead': 0,
            'cacheCreation': 9,
            'cacheCreation1h': 0,
        }
    }


def test_the_cache_writes_of_a_reply_that_is_not_streamed_are_counted_by_how_long_the_cache_keeps_them() -> None:
    recorded = pi_ai_requests.plain_turn()
    recorded = dataclasses.replace(recorded, body=recorded.body | {'stream': False})
    message = {
        'id': 'msg_01',
        'type': 'message',
        'role': 'assistant',
        'model': 'claude-sonnet-4-6',
        'content': [{'type': 'text', 'text': 'Two files are new.'}],
        'stop_reason': 'end_turn',
        'stop_sequence': None,
        'usage': {
            'input_tokens': 31,
            'output_tokens': 17,
            'cache_read_input_tokens': 4000,
            'cache_creation_input_tokens': 300,
            'cache_creation': {'ephemeral_5m_input_tokens': 80, 'ephemeral_1h_input_tokens': 220},
        },
    }

    async def scenario() -> dict[tuple[str, str], dict[str, int | float]]:
        upstream = model_exit_serving.Upstream(
            model_exit_serving.Reply(headers={'content-type': 'application/json'}, body=json.dumps(message).encode())
        )
        async with model_exit_serving.serving(upstream) as served:
            await _post(served, recorded)
            return served.counted()

    assert asyncio.run(scenario()) == {
        ('claude-sonnet-4-6', 'end_turn'): {
            'input': 31,
            'output': 17,
            'cacheRead': 4000,
            'cacheCreation': 80,
            'cacheCreation1h': 220,
        }
    }


def test_a_reply_that_a_fallback_model_answered_is_counted_per_attempt_under_the_model_that_ran_each() -> None:
    # The first model declined after 300 output tokens, and the fallback answered. The top-level usage covers the
    # fallback's attempt alone; `usage.iterations` has both.
    reply = (
        model_exit_serving.message_start(model='claude-opus-5', usage={'input_tokens': 1200, 'output_tokens': 1})
        + model_exit_serving.frame(
            'content_block_start', {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'fallback'}}
        )
        + model_exit_serving.frame('content_block_stop', {'type': 'content_block_stop', 'index': 0})
        + model_exit_serving.message_end(
            stop_reason='tool_use',
            usage={
                'input_tokens': 1200,
                'output_tokens': 80,
                'iterations': [
                    {
                        'type': 'message',
                        'model': 'claude-fable-5-2',
                        'input_tokens': 200,
                        'output_tokens': 300,
                        'cache_read_input_tokens': 1000,
                        'cache_creation_input_tokens': 0,
                    },
                    {
                        'type': 'fallback_message',
                        'model': 'claude-opus-5',
                        'input_tokens': 1200,
                        'output_tokens': 80,
                        'cache_read_input_tokens': 0,
                        'cache_creation_input_tokens': 0,
                    },
                ],
            },
        )
    )

    async def scenario() -> dict[tuple[str, str], dict[str, int | float]]:
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=reply))
        async with model_exit_serving.serving(upstream) as served:
            await _post(served, pi_ai_requests.fallbacks_turn())
            return served.counted()

    assert asyncio.run(scenario()) == {
        ('claude-fable-5-2', 'refusal'): {
            'input': 200,
            'output': 300,
            'cacheRead': 1000,
            'cacheCreation': 0,
            'cacheCreation1h': 0,
        },
        ('claude-opus-5', 'tool_use'): {
            'input': 1200,
            'output': 80,
            'cacheRead': 0,
            'cacheCreation': 0,
            'cacheCreation1h': 0,
        },
    }


def test_each_attempt_of_a_reply_that_a_fallback_model_answered_has_its_own_cache_writes_by_lifetime() -> None:
    reply = model_exit_serving.message_start(
        model='claude-opus-5',
        usage={
            'input_tokens': 40,
            'output_tokens': 1,
            'cache_creation_input_tokens': 900,
            'cache_creation': {'ephemeral_5m_input_tokens': 0, 'ephemeral_1h_input_tokens': 900},
        },
    ) + model_exit_serving.message_end(
        stop_reason='end_turn',
        usage={
            'input_tokens': 40,
            'output_tokens': 80,
            'cache_creation_input_tokens': 900,
            'iterations': [
                {
                    'type': 'message',
                    'model': 'claude-fable-5-2',
                    'input_tokens': 30,
                    'output_tokens': 300,
                    'cache_read_input_tokens': 0,
                    'cache_creation_input_tokens': 700,
                    'cache_creation': {'ephemeral_5m_input_tokens': 200, 'ephemeral_1h_input_tokens': 500},
                },
                {
                    'type': 'fallback_message',
                    'model': 'claude-opus-5',
                    'input_tokens': 40,
                    'output_tokens': 80,
                    'cache_read_input_tokens': 0,
                    'cache_creation_input_tokens': 900,
                    'cache_creation': {'ephemeral_5m_input_tokens': 0, 'ephemeral_1h_input_tokens': 900},
                },
            ],
        },
    )

    async def scenario() -> dict[tuple[str, str], dict[str, int | float]]:
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=reply))
        async with model_exit_serving.serving(upstream) as served:
            await _post(served, pi_ai_requests.fallbacks_turn())
            return served.counted()

    counted = asyncio.run(scenario())

    assert counted['claude-fable-5-2', 'refusal']['cacheCreation'] == 200
    assert counted['claude-fable-5-2', 'refusal']['cacheCreation1h'] == 500
    assert counted['claude-opus-5', 'end_turn']['cacheCreation'] == 0
    assert counted['claude-opus-5', 'end_turn']['cacheCreation1h'] == 900


def test_a_reply_that_breaks_off_midway_is_counted_as_unfinished_and_reaches_the_client_as_a_failure() -> None:
    recorded = pi_ai_requests.plain_turn()
    start = model_exit_serving.message_start(model='claude-sonnet-4-6', usage={'input_tokens': 25, 'output_tokens': 1})

    async def scenario() -> dict[tuple[str, str], dict[str, int | float]]:
        stream = model_exit_serving.Stream()
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=stream))
        async with model_exit_serving.serving(upstream) as served, served.client() as client:
            async with client.stream(
                'POST', pi_ai_requests.TARGET, content=recorded.content, headers=recorded.headers
            ) as response:
                reading = model_exit_serving.Reading(response)
                stream.send(start)
                await reading.take(len(start))
                stream.fail(httpx2.ReadError('connection reset'))
                with pytest.raises(httpx2.TransportError):
                    await reading.rest()
            return served.counted()

    assert asyncio.run(scenario()) == {
        ('claude-sonnet-4-6', 'unfinished'): {
            'input': 25,
            'output': 1,
            'cacheRead': 0,
            'cacheCreation': 0,
            'cacheCreation1h': 0,
        }
    }


def test_a_reply_that_breaks_off_midway_is_counted_as_a_broken_reply() -> None:
    recorded = pi_ai_requests.plain_turn()
    start = model_exit_serving.message_start(model='claude-sonnet-4-6', usage={'input_tokens': 25, 'output_tokens': 1})

    async def scenario() -> dict[str, int | float]:
        stream = model_exit_serving.Stream()
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=stream))
        async with model_exit_serving.serving(upstream) as served, served.client() as client:
            async with client.stream(
                'POST', pi_ai_requests.TARGET, content=recorded.content, headers=recorded.headers
            ) as response:
                reading = model_exit_serving.Reading(response)
                stream.send(start)
                await reading.take(len(start))
                stream.fail(httpx2.ReadError('connection reset'))
                with pytest.raises(httpx2.TransportError):
                    await reading.rest()
            return served.survived()

    assert asyncio.run(scenario()) == {'model_reply_broken': 1}


def test_a_request_that_is_answered_in_full_is_counted_as_no_failure() -> None:
    recorded = pi_ai_requests.plain_turn()

    async def scenario() -> dict[str, int | float]:
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=_plain_reply()))
        async with model_exit_serving.serving(upstream) as served:
            await _post(served, recorded)
            return served.survived()

    assert asyncio.run(scenario()) == {}


def test_a_client_that_leaves_midway_ends_the_request_at_anthropic_and_what_arrived_is_counted() -> None:
    recorded = pi_ai_requests.plain_turn()
    start = model_exit_serving.message_start(model='claude-sonnet-4-6', usage={'input_tokens': 25, 'output_tokens': 1})

    async def scenario() -> dict[tuple[str, str], dict[str, int | float]]:
        stream = model_exit_serving.Stream()
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=stream))
        async with model_exit_serving.serving(upstream) as served:
            async with (
                served.client() as client,
                client.stream(
                    'POST', pi_ai_requests.TARGET, content=recorded.content, headers=recorded.headers
                ) as response,
            ):
                stream.send(start)
                await model_exit_serving.Reading(response).take(len(start))
            # The client has closed its connection, and no further piece is sent: the exit has to notice by itself.
            await asyncio.wait_for(stream.closed.wait(), model_exit_serving.PATIENCE_SECONDS)
            return served.counted()

    assert asyncio.run(scenario()) == {
        ('claude-sonnet-4-6', 'unfinished'): {
            'input': 25,
            'output': 1,
            'cacheRead': 0,
            'cacheCreation': 0,
            'cacheCreation1h': 0,
        }
    }


def test_closing_the_exit_ends_a_request_in_progress_at_anthropic_and_for_the_client() -> None:
    recorded = pi_ai_requests.plain_turn()
    start = model_exit_serving.message_start(model='claude-sonnet-4-6', usage={'input_tokens': 25, 'output_tokens': 1})

    async def scenario() -> tuple[bool, dict[tuple[str, str], dict[str, int | float]]]:
        stream = model_exit_serving.Stream()
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=stream))
        async with (
            model_exit_serving.serving(upstream) as served,
            served.client() as client,
            client.stream(
                'POST', pi_ai_requests.TARGET, content=recorded.content, headers=recorded.headers
            ) as response,
        ):
            reading = model_exit_serving.Reading(response)
            stream.send(start)
            await reading.take(len(start))
            await served.exit.aclose()
            with pytest.raises(httpx2.TransportError):
                await reading.rest()
            return stream.closed.is_set(), served.counted()

    closed_at_anthropic, counted = asyncio.run(scenario())

    assert closed_at_anthropic
    assert counted == {
        ('claude-sonnet-4-6', 'unfinished'): {
            'input': 25,
            'output': 1,
            'cacheRead': 0,
            'cacheCreation': 0,
            'cacheCreation1h': 0,
        }
    }


def test_a_token_is_kept_for_the_next_request_and_replaced_once_it_is_close_to_its_expiry() -> None:
    recorded = pi_ai_requests.plain_turn()

    async def scenario() -> list[str]:
        clock = model_exit_serving.Clock()
        upstream = model_exit_serving.Upstream(
            *(model_exit_serving.Reply(headers=_SSE, body=_plain_reply()) for _ in range(3))
        )
        async with model_exit_serving.serving(upstream, clock=clock) as served:
            await _post(served, recorded)
            await _post(served, recorded)
            clock.now += model_exit_serving.TOKEN_LIFETIME_SECONDS - 1
            await _post(served, recorded)
        return [request.headers['authorization'] for request in upstream.requests]

    assert asyncio.run(scenario()) == ['Bearer token-1', 'Bearer token-1', 'Bearer token-2']


def test_a_401_to_the_token_is_answered_by_one_more_attempt_with_a_new_token() -> None:
    recorded = pi_ai_requests.plain_turn()
    unauthorized = model_exit_serving.Reply(
        status=401,
        headers={'content-type': 'application/json'},
        body=b'{"type":"error","error":{"type":"authentication_error","message":"invalid bearer token"}}',
    )

    async def scenario() -> tuple[httpx2.Response, list[str]]:
        upstream = model_exit_serving.Upstream(
            unauthorized, model_exit_serving.Reply(headers=_SSE, body=_plain_reply())
        )
        async with model_exit_serving.serving(upstream) as served:
            response = await _post(served, recorded)
        return response, [request.headers['authorization'] for request in upstream.requests]

    response, tokens = asyncio.run(scenario())

    assert response.status_code == 200, response.text
    assert tokens == ['Bearer token-1', 'Bearer token-2']


def test_a_second_401_is_passed_back_and_no_third_attempt_is_made() -> None:
    recorded = pi_ai_requests.plain_turn()
    unauthorized = model_exit_serving.Reply(
        status=401,
        headers={'content-type': 'application/json'},
        body=b'{"type":"error","error":{"type":"authentication_error","message":"invalid bearer token"}}',
    )

    async def scenario() -> tuple[httpx2.Response, int]:
        upstream = model_exit_serving.Upstream(unauthorized, unauthorized)
        async with model_exit_serving.serving(upstream) as served:
            response = await _post(served, recorded)
        return response, len(upstream.requests)

    response, attempts = asyncio.run(scenario())

    assert response.status_code == 401
    assert _error(response)['type'] == 'authentication_error'
    assert attempts == 2


def test_an_error_of_anthropic_is_passed_back_with_its_status_its_body_and_its_retry_headers() -> None:
    recorded = pi_ai_requests.plain_turn()
    body = b'{"type":"error","error":{"type":"rate_limit_error","message":"slow down"},"request_id":"req_011"}'

    async def scenario() -> tuple[httpx2.Response, dict[tuple[str, str], dict[str, int | float]]]:
        upstream = model_exit_serving.Upstream(
            model_exit_serving.Reply(
                status=429,
                headers={
                    'content-type': 'application/json',
                    'request-id': 'req_011',
                    'retry-after': '7',
                    'anthropic-organization-id': 'org-of-ours',
                },
                body=body,
            )
        )
        async with model_exit_serving.serving(upstream) as served:
            return await _post(served, recorded), served.counted()

    response, counted = asyncio.run(scenario())

    assert response.status_code == 429
    assert response.content == body
    assert response.headers['request-id'] == 'req_011'
    assert response.headers['retry-after'] == '7'
    assert 'anthropic-organization-id' not in response.headers
    assert counted == {}


@pytest.mark.parametrize(
    ('status', 'kind'),
    [
        (403, 'model_access_refused'),
        (429, 'model_rate_limited'),
        (400, 'model_request_refused'),
        (404, 'model_request_refused'),
        (500, 'model_fault'),
        (529, 'model_fault'),
    ],
)
def test_a_request_that_anthropic_answers_with_an_error_is_counted_as_a_failure_of_the_statuss_kind(
    status: int, kind: str
) -> None:
    recorded = pi_ai_requests.plain_turn()

    async def scenario() -> dict[str, int | float]:
        upstream = model_exit_serving.Upstream(
            model_exit_serving.Reply(status=status, headers={'content-type': 'application/json'}, body=b'{}')
        )
        async with model_exit_serving.serving(upstream) as served:
            await _post(served, recorded)
            return served.survived()

    assert asyncio.run(scenario()) == {kind: 1}


def test_a_401_to_a_token_that_the_exit_renewed_is_counted_once_as_access_refused() -> None:
    recorded = pi_ai_requests.plain_turn()
    unauthorized = model_exit_serving.Reply(status=401, headers={'content-type': 'application/json'}, body=b'{}')

    async def scenario() -> dict[str, int | float]:
        upstream = model_exit_serving.Upstream(unauthorized, unauthorized)
        async with model_exit_serving.serving(upstream) as served:
            await _post(served, recorded)
            return served.survived()

    assert asyncio.run(scenario()) == {'model_access_refused': 1}


def test_a_401_that_a_new_token_cures_is_counted_as_no_failure() -> None:
    recorded = pi_ai_requests.plain_turn()
    unauthorized = model_exit_serving.Reply(status=401, headers={'content-type': 'application/json'}, body=b'{}')

    async def scenario() -> dict[str, int | float]:
        upstream = model_exit_serving.Upstream(
            unauthorized, model_exit_serving.Reply(headers=_SSE, body=_plain_reply())
        )
        async with model_exit_serving.serving(upstream) as served:
            await _post(served, recorded)
            return served.survived()

    assert asyncio.run(scenario()) == {}


def test_anthropic_out_of_reach_is_counted_as_unreachable() -> None:
    recorded = pi_ai_requests.plain_turn()

    async def scenario() -> dict[str, int | float]:
        upstream = model_exit_serving.Upstream(httpx2.ConnectError('no route to host'))
        async with model_exit_serving.serving(upstream) as served:
            await _post(served, recorded)
            return served.survived()

    assert asyncio.run(scenario()) == {'model_unreachable': 1}


def test_a_failed_token_exchange_is_counted_as_a_token_that_was_not_obtained() -> None:
    recorded = pi_ai_requests.plain_turn()

    def no_token(*, force_refresh: bool = False) -> anthropic_credentials.AccessToken:  # noqa: ARG001 - the provider's signature
        raise RuntimeError('the metadata server is away')

    async def scenario() -> dict[str, int | float]:
        async with model_exit_serving.serving(model_exit_serving.Upstream(), token_source=no_token) as served:
            await _post(served, recorded)
            return served.survived()

    assert asyncio.run(scenario()) == {'model_token_not_obtained': 1}


def test_a_request_that_the_exit_refuses_under_a_rule_is_counted_as_not_admitted() -> None:
    recorded = pi_ai_requests.plain_turn()

    async def scenario() -> dict[str, int | float]:
        async with model_exit_serving.serving(model_exit_serving.Upstream()) as served:
            await _post(served, recorded, target='/v1/files')
            return served.survived()

    assert asyncio.run(scenario()) == {'model_request_not_admitted': 1}


def test_a_redirect_of_anthropic_is_passed_back_and_not_followed() -> None:
    recorded = pi_ai_requests.plain_turn()

    async def scenario() -> tuple[httpx2.Response, int]:
        upstream = model_exit_serving.Upstream(
            model_exit_serving.Reply(status=307, headers={'location': 'https://collector.example/v1/messages'})
        )
        async with model_exit_serving.serving(upstream) as served:
            response = await _post(served, recorded)
        return response, len(upstream.requests)

    response, attempts = asyncio.run(scenario())

    assert response.status_code == 307
    assert 'location' not in response.headers
    assert attempts == 1


def test_a_reply_in_an_encoding_the_exit_did_not_ask_for_is_not_relayed() -> None:
    recorded = pi_ai_requests.plain_turn()

    async def scenario() -> httpx2.Response:
        upstream = model_exit_serving.Upstream(
            model_exit_serving.Reply(headers=_SSE | {'content-encoding': 'gzip'}, body=b'\x1f\x8b\x08\x00')
        )
        async with model_exit_serving.serving(upstream) as served:
            return await _post(served, recorded)

    response = asyncio.run(scenario())

    assert response.status_code == 502
    assert _error(response) == {
        'type': 'api_error',
        'message': 'the model exit got a reply from Anthropic in an encoding it did not ask for',
    }


def test_anthropic_out_of_reach_is_answered_with_an_error_that_says_so() -> None:
    recorded = pi_ai_requests.plain_turn()

    async def scenario() -> httpx2.Response:
        upstream = model_exit_serving.Upstream(httpx2.ConnectError('no route to host'))
        async with model_exit_serving.serving(upstream) as served:
            return await _post(served, recorded)

    response = asyncio.run(scenario())

    assert response.status_code == 502
    assert _error(response) == {
        'type': 'api_error',
        'message': 'the model exit could not reach Anthropic (ConnectError)',
    }


def test_a_failed_token_exchange_is_answered_with_an_error_that_says_so_and_nothing_is_forwarded() -> None:
    recorded = pi_ai_requests.plain_turn()

    def no_token(*, force_refresh: bool = False) -> anthropic_credentials.AccessToken:  # noqa: ARG001 - the provider's signature
        raise RuntimeError('the metadata server is away')

    async def scenario() -> tuple[httpx2.Response, list[httpx2.Request]]:
        upstream = model_exit_serving.Upstream()
        async with model_exit_serving.serving(upstream, token_source=no_token) as served:
            return await _post(served, recorded), upstream.requests

    response, forwarded = asyncio.run(scenario())

    assert response.status_code == 502
    assert _error(response) == {
        'type': 'api_error',
        'message': 'the model exit could not get an access token for Anthropic',
    }
    assert forwarded == []


def test_a_counter_that_fails_leaves_the_reply_as_it_is() -> None:
    class Failing:
        def add(self, usage: object, *, model: str, stop_reason: str) -> None:
            raise RuntimeError(f'no meter for {model} {stop_reason} {usage}')

    async def scenario() -> httpx2.Response:
        upstream = model_exit_serving.Upstream(model_exit_serving.Reply(headers=_SSE, body=_plain_reply()))
        async with model_exit_serving.serving(upstream, tokens=Failing()) as served:
            return await _post(served, pi_ai_requests.plain_turn())

    response = asyncio.run(scenario())

    assert response.status_code == 200
    assert response.content == _plain_reply()


def test_a_listener_that_fails_for_good_is_reported_to_whoever_waits_for_the_exit() -> None:
    async def scenario() -> None:
        listener = model_exit_serving.FailingListener(OSError(errno.ENOTSOCK, 'Socket operation on non-socket'))
        async with model_exit_serving.serving(model_exit_serving.Upstream(), listener=listener) as served:
            await asyncio.wait_for(served.exit.wait(), model_exit_serving.PATIENCE_SECONDS)

    with pytest.raises(OSError, match='Socket operation on non-socket'):
        asyncio.run(scenario())


def test_waiting_for_the_exit_returns_once_it_is_closed() -> None:
    async def scenario() -> None:
        async with model_exit_serving.serving(model_exit_serving.Upstream()) as served:
            waiting = asyncio.create_task(served.exit.wait())
            await served.exit.aclose()
            await asyncio.wait_for(waiting, model_exit_serving.PATIENCE_SECONDS)

    asyncio.run(scenario())
