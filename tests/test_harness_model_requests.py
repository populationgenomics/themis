"""Every request shape that the harness sends to the model exit is one that the model exit forwards.

The harness (``apps/harness``) builds its model requests with pi-ai, and the worker's model exit forwards a
request only if every part of it is on an allowed list (`model_exit_request`). The two are written in two
languages, so a recording joins them: ``apps/harness/src/testing/model-requests.json`` holds the distinct shapes
of the requests that the harness builds for every model of pi-ai's catalogue, and the harness's own test fails
when pi-ai builds another shape than the recorded ones. This test holds each recorded shape to the model exit's
check, so a field, a kind of block or a beta feature that an upgrade of pi-ai adds fails here before a run meets
it.

A shape keeps a request's structure. Its texts, names and ids are one placeholder character, its numbers are 0,
and the schemas and arguments that the model exit passes on unread are empty objects.
"""

from __future__ import annotations

import json
import pathlib
from typing import Any

import pytest

from themis.services.sandbox_worker import model_exit_request

_RECORDED = pathlib.Path(__file__).resolve().parents[1] / 'apps' / 'harness' / 'src' / 'testing' / 'model-requests.json'
_SHAPES: list[dict[str, Any]] = json.loads(_RECORDED.read_text('utf-8'))


def test_the_recording_holds_request_shapes() -> None:
    # A recording without shapes would let every test below pass over nothing.
    assert _SHAPES


@pytest.mark.parametrize('shape', _SHAPES, ids=[f'shape {index + 1}' for index in range(len(_SHAPES))])
def test_the_model_exit_forwards_each_request_shape_that_the_harness_builds(shape: dict[str, Any]) -> None:
    headers = [(b'anthropic-version', str(shape['version']).encode())]
    if shape['betas']:
        headers.append((b'anthropic-beta', ','.join(shape['betas']).encode()))

    head = model_exit_request.check_head(shape['method'].encode(), shape['target'].encode(), headers)
    forwarded = model_exit_request.check_body(json.dumps(shape['body'], ensure_ascii=False).encode('utf-8'))

    assert list(head.betas) == shape['betas']
    assert json.loads(forwarded) == shape['body']
