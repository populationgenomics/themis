"""Every stack output a deploy step reads off the Pulumi step is one the program exports, in every stack.

GitHub Actions gives a step that reads an output the Pulumi step did not set the empty string, with no error. A
renamed or dropped export therefore reaches the migrations or the agent step as an unset variable, after
`pulumi up` has already run.
"""

from __future__ import annotations

import pathlib
import re

import pytest

from themis_infra import capture

_WORKFLOW = pathlib.Path(__file__).resolve().parents[2] / '.github' / 'workflows' / 'deploy.yml'
_READ = re.compile(r'steps\.pulumi\.outputs\.(\w+)')


@pytest.mark.parametrize('stack', capture.stack_names())
def test_the_deploy_workflow_reads_only_outputs_the_program_exports(
    stack: str, stack_programs: dict[str, capture.Capture]
) -> None:
    read = set(_READ.findall(_WORKFLOW.read_text('utf-8')))
    assert read, 'the pattern finds no stack output that the deploy workflow reads'
    exported = set(stack_programs[stack].outputs)
    assert read <= exported, f'read by the deploy workflow and not exported: {sorted(read - exported)}'
