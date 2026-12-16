"""Messages API requests in the shapes pi-ai 1.8.0 builds, for the model exit's tests.

Each is written out from pi-ai's `packages/ai/src/api/anthropic-messages.ts` (`buildParams`, `convertMessages`,
`convertTools`, `insertThinkingLevelMessages`, `getBetaFeatures`) and from the Anthropic SDK that it pins
(`@anthropic-ai/sdk` 0.129.0, `client.beta.messages.create`): the SDK posts to `/v1/messages?beta=true`, moves the
body's `betas` into one comma-separated `anthropic-beta` header, and adds the headers of `SDK_HEADERS`. The field
order is the order in which pi-ai assigns the fields.
"""

from __future__ import annotations

import dataclasses
import json
from typing import Any

# What the SDK and pi-ai put on every request beside `anthropic-beta`, with the harness's placeholder key.
SDK_HEADERS = {
    'accept': 'application/json',
    'anthropic-dangerous-direct-browser-access': 'true',
    'anthropic-version': '2023-06-01',
    'content-type': 'application/json',
    'user-agent': 'pi/1.8.0 (linux; bun/1.3.0; x64)',
    'x-api-key': 'placeholder-for-the-model-exit',
    'x-stainless-arch': 'x64',
    'x-stainless-lang': 'js',
    'x-stainless-os': 'Linux',
    'x-stainless-package-version': '0.129.0',
    'x-stainless-retry-count': '0',
    'x-stainless-runtime': 'bun',
    'x-stainless-runtime-version': '1.3.0',
    'x-stainless-timeout': '600',
}

TARGET = '/v1/messages?beta=true'

# A 1x1 PNG.
_PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII='

_CACHED = {'type': 'ephemeral'}

_SHELL_TOOL = {
    'name': 'shell',
    'description': 'Run a command in the workspace.',
    'eager_input_streaming': True,
    'input_schema': {
        'type': 'object',
        'properties': {'command': {'type': 'string'}},
        'required': ['command'],
        'additionalProperties': False,
    },
}

_READ_TOOL = {
    'name': 'read',
    'description': 'Read a file of the workspace.',
    'eager_input_streaming': True,
    'input_schema': {'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path']},
}


@dataclasses.dataclass(frozen=True)
class Recorded:
    """One request: the body as pi-ai builds it, and the beta features the SDK moves into the header."""

    body: dict[str, Any]
    betas: tuple[str, ...] = ()

    @property
    def content(self) -> bytes:
        """The body's bytes, serialized as `JSON.stringify` does it."""
        return json.dumps(self.body, separators=(',', ':'), ensure_ascii=False).encode()

    @property
    def headers(self) -> dict[str, str]:
        """The request's headers. The SDK sends no `anthropic-beta` for a request without beta features."""
        return SDK_HEADERS | ({'anthropic-beta': ','.join(self.betas)} if self.betas else {})


def plain_turn() -> Recorded:
    """A first turn without tools, on a model that takes a temperature and whose thinking is switched off."""
    return Recorded(
        {
            'model': 'claude-sonnet-4-6',
            'messages': [
                {
                    'role': 'user',
                    'content': [{'type': 'text', 'text': 'Which files are new?', 'cache_control': _CACHED}],
                }
            ],
            'max_tokens': 64000,
            'stream': True,
            'system': [{'type': 'text', 'text': 'You work in a sandbox.', 'cache_control': _CACHED}],
            'temperature': 0.2,
            'thinking': {'type': 'disabled'},
        }
    )


def tools_turn() -> Recorded:
    """A turn after tool calls, on a model with a thinking budget.

    The results are a text, a text with an image, and a failed call, whose image pi-ai moves behind the results.
    """
    return Recorded(
        {
            'model': 'claude-sonnet-4-5',
            'messages': [
                {'role': 'user', 'content': 'Plot the coverage and say what you see.'},
                {
                    'role': 'assistant',
                    'content': [
                        {'type': 'text', 'text': 'I plot it first.'},
                        {'type': 'tool_use', 'id': 'toolu_01', 'name': 'shell', 'input': {'command': 'make plot'}},
                        {'type': 'tool_use', 'id': 'toolu_02', 'name': 'read', 'input': {'path': 'plot.png'}},
                        {'type': 'tool_use', 'id': 'toolu_03', 'name': 'read', 'input': {'path': 'missing.png'}},
                    ],
                },
                {
                    'role': 'user',
                    'content': [
                        {
                            'type': 'tool_result',
                            'tool_use_id': 'toolu_01',
                            'content': 'wrote plot.png',
                            'is_error': False,
                        },
                        {
                            'type': 'tool_result',
                            'tool_use_id': 'toolu_02',
                            'content': [
                                {'type': 'text', 'text': 'plot.png, 1 by 1 pixels'},
                                {
                                    'type': 'image',
                                    'source': {'type': 'base64', 'media_type': 'image/png', 'data': _PNG},
                                },
                            ],
                            'is_error': False,
                        },
                        {
                            'type': 'tool_result',
                            'tool_use_id': 'toolu_03',
                            'content': 'no such file; the nearest match is attached',
                            'is_error': True,
                        },
                        {'type': 'text', 'text': 'Image of the failed call toolu_03:'},
                        {
                            'type': 'image',
                            'source': {'type': 'base64', 'media_type': 'image/png', 'data': _PNG},
                            'cache_control': _CACHED,
                        },
                    ],
                },
            ],
            'max_tokens': 32000,
            'stream': True,
            'system': [{'type': 'text', 'text': 'You work in a sandbox.', 'cache_control': _CACHED}],
            'tools': [_SHELL_TOOL, _READ_TOOL | {'cache_control': _CACHED}],
            'thinking': {'type': 'enabled', 'budget_tokens': 1024, 'display': 'summarized'},
            'metadata': {'user_id': 'analysis-TST123'},
            'tool_choice': {'type': 'auto'},
        },
        betas=('interleaved-thinking-2025-05-14',),
    )


def thinking_turn() -> Recorded:
    """A turn on a model whose effort travels in system-role messages and whose tools change in the conversation."""
    return Recorded(
        {
            'model': 'claude-opus-5',
            'messages': [
                {'role': 'user', 'content': 'Read the report.'},
                {'role': 'system', 'content': [], 'output_config': {'effort': 'high'}},
                {
                    'role': 'assistant',
                    'content': [
                        {'type': 'thinking', 'thinking': 'The report is one file.', 'signature': 'c2lnbmF0dXJl'},
                        {'type': 'redacted_thinking', 'data': 'cmVkYWN0ZWQ='},
                        {'type': 'tool_use', 'id': 'toolu_01', 'name': 'read', 'input': {'path': 'report.md'}},
                    ],
                },
                {
                    'role': 'user',
                    'content': [
                        {
                            'type': 'tool_result',
                            'tool_use_id': 'toolu_01',
                            'content': 'Three sections.',
                            'is_error': False,
                        }
                    ],
                },
                {
                    'role': 'system',
                    'content': [
                        {'type': 'text', 'text': 'The shell is available from here on.'},
                        {'type': 'tool_removal', 'tool': {'type': 'tool_reference', 'name': 'glob'}},
                        {
                            'type': 'tool_addition',
                            'tool': {'type': 'tool_definition', 'definition': _SHELL_TOOL},
                            'cache_control': _CACHED | {'ttl': '1h'},
                        },
                    ],
                },
                {'role': 'system', 'content': [], 'output_config': {'effort': 'xhigh'}},
            ],
            'max_tokens': 128000,
            'stream': True,
            'system': [{'type': 'text', 'text': 'You work in a sandbox.', 'cache_control': _CACHED | {'ttl': '1h'}}],
            'tools': [
                _READ_TOOL | {'cache_control': _CACHED | {'ttl': '1h'}},
                {
                    'name': '__pi_deferred_placeholder__',
                    'description': 'Reserved placeholder. Never available. Never call this.',
                    'input_schema': {'type': 'object', 'properties': {}, 'required': []},
                    'defer_loading': True,
                },
            ],
            'thinking': {
                'type': 'adaptive',
                'display': 'summarized',
                'block_binding': {'prefix_mismatch_behavior': 'drop_block'},
            },
            'output_config': {'effort': 'low'},
        },
        betas=(
            'mid-conversation-output-config-2026-07-01',
            'thinking-binding-controls-2026-08-01',
            'inline-tools-2026-09-15',
        ),
    )


def fallbacks_turn() -> Recorded:
    """A turn on a model for which pi-ai's catalogue lists a fallback model."""
    return Recorded(
        {
            'model': 'claude-fable-5-2',
            'messages': [
                {'role': 'user', 'content': [{'type': 'text', 'text': 'Summarise the run.', 'cache_control': _CACHED}]},
                {'role': 'system', 'content': [], 'output_config': {'effort': 'medium'}},
            ],
            'max_tokens': 128000,
            'stream': True,
            'system': [{'type': 'text', 'text': 'You work in a sandbox.', 'cache_control': _CACHED}],
            'thinking': {
                'type': 'adaptive',
                'display': 'summarized',
                'block_binding': {'prefix_mismatch_behavior': 'drop_block'},
            },
            'output_config': {'effort': 'low'},
            'fallbacks': [{'model': 'claude-opus-5'}],
        },
        betas=(
            'server-side-fallback-2026-07-01',
            'mid-conversation-output-config-2026-07-01',
            'thinking-binding-controls-2026-08-01',
        ),
    )
