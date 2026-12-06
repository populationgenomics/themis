"""The HTTP client a litcache step gives the Anthropic SDK, which sends each request body gzip-compressed.

A request carrying page images is mostly base64, which spends a byte on every six bits of image. Gzip takes that third
back, so an image costs about its encoded size in egress. The Messages API accepts a gzip-encoded request body.
"""

from __future__ import annotations

import gzip
from typing import Any, override

import anthropic
import httpx2

# Image data is already compressed, so the fastest level recovers the base64 overhead as well as the slowest.
_LEVEL = 1


def gzipped(request: httpx2.Request) -> httpx2.Request:
    """The request with its body gzip-compressed and marked so; one with no body, or an encoded one, as it is."""
    if 'content-encoding' in request.headers:
        return request
    body = request.content
    if not body:
        return request
    headers = [(name, value) for name, value in request.headers.multi_items() if name.lower() != 'content-length']
    return httpx2.Request(
        request.method,
        request.url,
        headers=[*headers, ('content-encoding', 'gzip')],
        content=gzip.compress(body, compresslevel=_LEVEL),
        extensions=request.extensions,
    )


class GzipClient(anthropic.DefaultAsyncHttpxClient):
    """The SDK's default async client, with its timeouts, limits and keep-alive, sending request bodies gzipped."""

    @override
    async def send(self, request: httpx2.Request, **kwargs: Any) -> httpx2.Response:
        return await super().send(gzipped(request), **kwargs)
