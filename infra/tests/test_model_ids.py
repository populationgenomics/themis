"""The program accepts a list of model ids in the form its readers take, and refuses any other without quoting it.

The readers are the web service and the harness in the sandbox job, both TypeScript, which the program cannot
import. Each refuses a malformed list as it starts, after the stack has been updated;
`themis_infra.model_ids.checked` holds the rule for a preview.
"""

from __future__ import annotations

import pytest

from themis_infra import model_ids


@pytest.mark.parametrize(
    'text',
    [
        pytest.param('["model-a"]', id='one-id'),
        pytest.param('["model-b", "model-a"]', id='two-ids'),
        pytest.param(' ["model-a"]\n', id='whitespace-around-the-list'),
    ],
)
def test_a_well_formed_list_is_passed_on_as_it_is(text: str) -> None:
    assert model_ids.checked(text) == text


@pytest.mark.parametrize(
    'text',
    [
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
    ],
)
def test_a_malformed_list_is_refused_and_none_of_it_is_quoted(text: str) -> None:
    with pytest.raises(ValueError, match=model_ids.CONFIG_KEY) as refusal:
        model_ids.checked(text)
    # An id is confidential, and Pulumi prints the message to a preview.
    assert 'model-' not in str(refusal.value)
