"""The declarations of the agent's six tools, as the harness reads them from the committed file.

The file is generated from the implementations, and the tests hold it to them: it is what the module renders now,
and an input that the guest's implementation of a file tool takes is one that the tool's declared schema takes.
"""

from __future__ import annotations

import json
import pathlib

import jsonschema
import pytest

from themis.services.sandbox_worker import file_tools, tool, tool_declarations, worker
from themis.services.sandbox_worker.guest import file_tool


def _committed() -> list[dict[str, object]]:
    return json.loads(tool_declarations.PATH.read_text('utf-8'))


def test_the_committed_file_is_what_the_implementations_render() -> None:
    assert tool_declarations.PATH.read_text('utf-8') == tool_declarations.rendered(), (
        f'{tool_declarations.PATH.name} is out of date: run '
        '`python -m themis.services.sandbox_worker.tool_declarations` and commit the file'
    )


def test_the_six_tools_are_declared_in_the_order_the_model_is_shown_them() -> None:
    assert [declared['name'] for declared in _committed()] == ['shell', 'read', 'write', 'edit', 'glob', 'grep']


def test_shell_is_declared_as_the_worker_checks_its_calls() -> None:
    shell = _committed()[0]

    assert shell == {'name': 'shell', 'description': tool.DESCRIPTION, 'input_schema': tool.INPUT_SCHEMA}


@pytest.mark.parametrize('name', ['read', 'write', 'edit', 'glob', 'grep'])
def test_a_file_tool_is_declared_with_the_workers_description_and_none_of_the_sdks_input_class(name: str) -> None:
    (declared,) = (each for each in _committed() if each['name'] == name)

    assert declared['description'] == file_tools.DESCRIPTIONS[name]
    schema = declared['input_schema']
    assert isinstance(schema, dict)
    assert 'description' not in schema


@pytest.mark.parametrize(
    ('name', 'reads_the_skills'),
    [('shell', True), ('read', True), ('glob', True), ('grep', True), ('write', False), ('edit', False)],
)
def test_a_description_names_the_directories_that_the_tool_reaches_as_a_guest_has_them(
    name: str, reads_the_skills: bool
) -> None:
    (declared,) = (each for each in _committed() if each['name'] == name)

    description = declared['description']
    assert isinstance(description, str)
    assert worker._WORKSPACE_ROOT in description
    assert (worker.GUEST_SKILLS in description) == reads_the_skills


@pytest.mark.parametrize('name', ['shell', 'read', 'write', 'edit', 'glob', 'grep'])
def test_every_tool_is_declared_with_a_description_and_a_schema_of_an_object(name: str) -> None:
    (declared,) = (each for each in _committed() if each['name'] == name)

    assert set(declared) == {'name', 'description', 'input_schema'}
    assert isinstance(declared['description'], str)
    assert declared['description']
    schema = declared['input_schema']
    assert isinstance(schema, dict)
    assert schema['type'] == 'object'
    jsonschema.Draft202012Validator.check_schema(schema)


@pytest.mark.parametrize(
    ('name', 'tool_input'),
    [
        ('read', {'file_path': 'notes.md'}),
        ('read', {'file_path': 'notes.md', 'view_range': [1, 1]}),
        ('write', {'file_path': 'new/summary.md', 'content': 'gamma\n'}),
        ('edit', {'file_path': 'notes.md', 'old_string': 'beta', 'new_string': 'delta'}),
        ('glob', {'pattern': '**/*.md'}),
        ('grep', {'pattern': 'alpha'}),
    ],
    ids=['read', 'read a range', 'write', 'edit', 'glob', 'grep'],
)
def test_an_input_that_the_guests_tool_takes_is_one_that_the_declared_schema_takes(
    tmp_path: pathlib.Path, name: str, tool_input: dict[str, str | list[int]]
) -> None:
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'notes.md').write_text('alpha\nbeta\n', 'utf-8')
    request = tmp_path / 'request.json'
    request.write_text(json.dumps({'tool': name, 'input': tool_input}), 'utf-8')
    (declared,) = (each for each in _committed() if each['name'] == name)

    schema = declared['input_schema']
    assert isinstance(schema, dict)

    reply = file_tool.run(request, str(workspace))

    assert 'error' not in reply
    assert isinstance(reply['content'], str)
    jsonschema.Draft202012Validator(schema).validate(tool_input)


@pytest.mark.parametrize(
    ('name', 'tool_input'),
    [
        ('read', {}),
        ('write', {'file_path': 'summary.md'}),
        ('edit', {'file_path': 'notes.md', 'old_string': 'beta'}),
        ('glob', {}),
        ('grep', {}),
    ],
)
def test_an_input_that_the_declared_schema_refuses_is_one_that_the_guests_tool_refuses(
    tmp_path: pathlib.Path, name: str, tool_input: dict[str, str | list[int]]
) -> None:
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'notes.md').write_text('alpha\nbeta\n', 'utf-8')
    request = tmp_path / 'request.json'
    request.write_text(json.dumps({'tool': name, 'input': tool_input}), 'utf-8')
    (declared,) = (each for each in _committed() if each['name'] == name)

    schema = declared['input_schema']
    assert isinstance(schema, dict)

    reply = file_tool.run(request, str(workspace))

    assert 'content' not in reply
    assert not jsonschema.Draft202012Validator(schema).is_valid(tool_input)
