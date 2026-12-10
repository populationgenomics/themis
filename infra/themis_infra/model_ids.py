"""The form of a stack's list of model ids, checked as the stack states it.

`themis:anthropicAgentModelIds` is one JSON list of the ids of the models a deployment offers. `tools.agents`
refuses a malformed list when the deploy applies the agent, after the stack has been updated. The program
refuses it first, so a bad value fails a preview. `tools/agents/config.py` (`parse_model_ids`) holds the rule a
second time, because the program cannot import that module; `infra/tests/test_model_ids.py` holds the two to
one table of lists.
"""

from __future__ import annotations

import json

CONFIG_KEY = 'themis:anthropicAgentModelIds'
_REFUSAL = (
    f'{CONFIG_KEY} must be a JSON list of one or more model ids, each a string with no whitespace around it '
    'and none listed twice'
)


def checked(text: str) -> str:
    """`text` as it is, provided it is a list of model ids in the form its readers accept.

    Raises:
        ValueError: If `text` is not a JSON list of one or more non-blank strings, none with whitespace before
            or after it and no two of them equal. The message quotes nothing of `text`: an id is confidential,
            and Pulumi prints the message.
    """
    try:
        entries = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(_REFUSAL) from e
    if not isinstance(entries, list) or not entries:
        raise ValueError(_REFUSAL)
    if not all(isinstance(entry, str) and entry and entry == entry.strip() for entry in entries):
        raise ValueError(_REFUSAL)
    if len(set(entries)) != len(entries):
        raise ValueError(_REFUSAL)
    return text
