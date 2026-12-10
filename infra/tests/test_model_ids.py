"""The program and `tools.agents` accept the same lists of model ids and refuse the same ones.

The program cannot import `tools.agents`, so each holds the rule: `themis_infra.model_ids.checked` for a preview,
`tools.agents.config.parse_model_ids` for the agent step. One table of lists runs through both, so a rule changed in
one of them fails here until the other follows. A list the program accepted and the tool refused would fail the
deploy after the stack was updated.
"""

from __future__ import annotations

import pytest

from themis_infra import model_ids
from tools.agents import config as agents_config

_ACCEPTED = [
    pytest.param('["model-a"]', ('model-a',), id='one-id'),
    pytest.param('["model-b", "model-a"]', ('model-b', 'model-a'), id='two-ids-in-their-order'),
    pytest.param(' ["model-a"]\n', ('model-a',), id='whitespace-around-the-list'),
]
_REFUSED = [
    pytest.param('model-a', id='a-bare-id'),
    pytest.param('"model-a"', id='one-id-as-a-string'),
    pytest.param('{"model-a": "model-b"}', id='an-object'),
    pytest.param('[]', id='an-empty-list'),
    pytest.param('["model-a", "model-b"', id='an-unfinished-list'),
    pytest.param('["model-a", 3]', id='entry-not-a-string'),
    pytest.param('["model-a", ["model-b"]]', id='entry-a-list'),
    pytest.param('["model-a", ""]', id='entry-empty'),
    pytest.param('[" \\t", "model-b"]', id='entry-blank'),
    pytest.param('[" model-a", "model-b"]', id='entry-with-a-leading-space'),
    pytest.param('["model-a", "model-b "]', id='entry-with-a-trailing-space'),
    pytest.param('["model-a", "model-b\\n"]', id='entry-with-a-trailing-newline'),
    pytest.param('["model-a", "model-b", "model-a"]', id='one-model-twice'),
]


@pytest.mark.parametrize(('text', 'ids'), _ACCEPTED)
def test_a_list_the_program_accepts_is_one_the_tool_reads(text: str, ids: tuple[str, ...]) -> None:
    assert model_ids.checked(text) == text
    assert agents_config.parse_model_ids(text) == ids


@pytest.mark.parametrize('text', _REFUSED)
def test_a_list_the_tool_refuses_is_one_the_program_refuses_and_neither_quotes_it(text: str) -> None:
    with pytest.raises(ValueError, match=model_ids.CONFIG_KEY) as program_refusal:
        model_ids.checked(text)
    with pytest.raises(agents_config.ConfigError) as tool_refusal:
        agents_config.parse_model_ids(text)
    # An id is confidential, and both messages are printed: Pulumi's to a preview, the tool's to the deploy's log.
    assert 'model-' not in str(program_refusal.value)
    assert 'model-' not in str(tool_refusal.value)
