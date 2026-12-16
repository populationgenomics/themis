"""The declarations of the agent's six tools, as the harness offers them to the model.

See agent-harness.md §"A tool call, end to end". The harness declares each tool to the model with a name, a
description and the schema of its arguments, and the code that carries a call out is the worker's and the
guest's. Those are two descriptions of the same tools, so the declarations are generated from the implementations
and committed as `tool_declarations.json` beside this module, which the harness reads. Each of the five file tools
is declared with the input schema of the Anthropic SDK's implementation, which runs in the guest
(``guest/file_tool.py``), and with the description in `file_tools.DESCRIPTIONS`, and ``shell`` as `tool` declares
it. A test fails when the committed file differs from what this module generates.

Run ``python -m themis.services.sandbox_worker.tool_declarations`` to write the file again, after a change to a
description or to ``shell``'s schema, or an upgrade of the SDK.

The worker does not import this module: it loads the SDK's tools, which only the guest runs.
"""

from __future__ import annotations

import json
import pathlib
from collections.abc import Mapping

from anthropic.lib.tools import agent_toolset

from themis.services.sandbox_worker import file_tools, tool

PATH = pathlib.Path(__file__).with_name('tool_declarations.json')
# The order in which the model is shown the tools.
_FILE_TOOL_ORDER = ('read', 'write', 'edit', 'glob', 'grep')


def declarations() -> list[dict[str, object]]:
    """Each tool's name, description and input schema, ``shell`` first.

    Raises:
        RuntimeError: The SDK's toolset, its ``bash`` aside, is not the five file tools that the worker serves.
    """
    context = agent_toolset.AgentToolContext(workdir='/workspace')
    declared = {
        each.name: each.to_dict() for each in agent_toolset.beta_agent_toolset_20260401(context) if each.name != 'bash'
    }
    if set(declared) != file_tools.FILE_TOOLS or set(_FILE_TOOL_ORDER) != file_tools.FILE_TOOLS:
        raise RuntimeError(f'the SDK toolset is {sorted(declared)}, not the file tools the worker serves')
    if set(file_tools.DESCRIPTIONS) != file_tools.FILE_TOOLS:
        raise RuntimeError(f'the described tools are {sorted(file_tools.DESCRIPTIONS)}, not the file tools')
    shell = {'name': tool.NAME, 'description': tool.DESCRIPTION, 'input_schema': tool.INPUT_SCHEMA}
    return [
        shell,
        *(
            {
                'name': name,
                'description': file_tools.DESCRIPTIONS[name],
                'input_schema': _input_schema(declared[name]),
            }
            for name in _FILE_TOOL_ORDER
        ),
    ]


def _input_schema(declared: Mapping[str, object]) -> dict[str, object]:
    """The SDK's schema of a file tool's input, without the documentation of the SDK's input class.

    That text is written for whoever runs the SDK's toolset: it speaks of the runner's working directory, where
    the agent has /workspace.
    """
    schema = declared.get('input_schema')
    if not isinstance(schema, dict):
        raise RuntimeError('the SDK declares a file tool without an input schema')
    return {key: value for key, value in schema.items() if key != 'description'}


def rendered() -> str:
    """The text of the committed file."""
    return json.dumps(declarations(), indent=2, ensure_ascii=False) + '\n'


def main() -> None:
    """Write the declarations to `PATH`."""
    PATH.write_text(rendered(), 'utf-8')


if __name__ == '__main__':
    main()
