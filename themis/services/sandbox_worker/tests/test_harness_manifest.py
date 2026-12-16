"""The harness manifest: what the worker reads of the harness in its image, and what stops it at its start."""

from __future__ import annotations

import pathlib

import pytest

from themis.services.sandbox_worker import harness_manifest

_VALID = """\
{
  "storage_format": 3,
  "command": ["/usr/local/bin/bun", "/usr/local/lib/themis-harness/main.js"],
  "pi_version": "1.8.0"
}
"""


def test_a_manifest_gives_the_storage_format_the_command_and_the_version() -> None:
    assert harness_manifest.parse(_VALID, source='manifest.json') == harness_manifest.HarnessManifest(
        storage_format=3,
        command=('/usr/local/bin/bun', '/usr/local/lib/themis-harness/main.js'),
        pi_version='1.8.0',
    )


@pytest.mark.parametrize('storage_format', [1, 2_147_483_647])
def test_a_storage_format_at_either_bound_is_taken(storage_format: int) -> None:
    text = f'{{"storage_format": {storage_format}, "command": ["/usr/bin/harness"], "pi_version": "1.8.0"}}'

    assert harness_manifest.parse(text, source='manifest.json').storage_format == storage_format


@pytest.mark.parametrize(
    ('text', 'rule'),
    [
        ('', 'is no JSON'),
        ('{"storage_format": 1,', 'is no JSON'),
        ('[1, ["/usr/bin/harness"], "1.8.0"]', 'an object with exactly the members'),
        ('{"storage_format": 1, "command": ["/usr/bin/harness"]}', 'an object with exactly the members'),
        (
            '{"storage_format": 1, "command": ["/usr/bin/harness"], "pi_version": "1.8.0", "more": 1}',
            'an object with exactly the members',
        ),
        ('{"storage_format": 0, "command": ["/usr/bin/harness"], "pi_version": "1.8.0"}', 'storage_format is'),
        (
            '{"storage_format": 2147483648, "command": ["/usr/bin/harness"], "pi_version": "1.8.0"}',
            'storage_format is',
        ),
        ('{"storage_format": 1.0, "command": ["/usr/bin/harness"], "pi_version": "1.8.0"}', 'storage_format is'),
        ('{"storage_format": "1", "command": ["/usr/bin/harness"], "pi_version": "1.8.0"}', 'storage_format is'),
        ('{"storage_format": true, "command": ["/usr/bin/harness"], "pi_version": "1.8.0"}', 'storage_format is'),
        ('{"storage_format": 1, "command": "/usr/bin/harness", "pi_version": "1.8.0"}', 'command is a list'),
        ('{"storage_format": 1, "command": [], "pi_version": "1.8.0"}', 'command is a list'),
        ('{"storage_format": 1, "command": ["/usr/bin/harness", 7], "pi_version": "1.8.0"}', 'command is a list'),
        ('{"storage_format": 1, "command": ["/usr/bin/harness", ""], "pi_version": "1.8.0"}', 'command is a list'),
        (
            '{"storage_format": 1, "command": ["/usr/bin/harness", "a\\u0000b"], "pi_version": "1.8.0"}',
            'command holds a NUL character',
        ),
        ('{"storage_format": 1, "command": ["bun", "main.js"], "pi_version": "1.8.0"}', 'an absolute path'),
        ('{"storage_format": 1, "command": ["/usr/bin/harness"], "pi_version": ""}', 'pi_version is'),
        ('{"storage_format": 1, "command": ["/usr/bin/harness"], "pi_version": 18}', 'pi_version is'),
    ],
    ids=[
        'empty',
        'cut off',
        'no object',
        'a member missing',
        'a member too many',
        'storage format below its bound',
        'storage format above its bound',
        'storage format a fraction',
        'storage format a string',
        'storage format a boolean',
        'command a string',
        'command empty',
        'command with a number',
        'command with an empty word',
        'command with a NUL',
        'command by a relative path',
        'version empty',
        'version a number',
    ],
)
def test_a_manifest_that_breaks_a_rule_is_refused_with_its_source_and_the_rule(text: str, rule: str) -> None:
    with pytest.raises(harness_manifest.MalformedManifestError, match=rule) as refused:
        harness_manifest.parse(text, source='/etc/themis/harness-manifest.json')

    assert str(refused.value).startswith('/etc/themis/harness-manifest.json: ')


def test_a_manifest_is_read_from_its_file(tmp_path: pathlib.Path) -> None:
    path = tmp_path / 'harness-manifest.json'
    path.write_text(_VALID, 'utf-8')

    assert harness_manifest.read(path) == harness_manifest.HarnessManifest(
        storage_format=3,
        command=('/usr/local/bin/bun', '/usr/local/lib/themis-harness/main.js'),
        pi_version='1.8.0',
    )


def test_a_manifest_file_that_is_missing_is_refused_with_its_path(tmp_path: pathlib.Path) -> None:
    path = tmp_path / 'harness-manifest.json'

    with pytest.raises(harness_manifest.MalformedManifestError, match='cannot be read') as refused:
        harness_manifest.read(path)

    assert str(refused.value).startswith(f'{path}: ')


def test_a_manifest_file_that_is_not_utf8_is_refused_with_its_path(tmp_path: pathlib.Path) -> None:
    path = tmp_path / 'harness-manifest.json'
    path.write_bytes(b'{"pi_version": "\xff"}')

    with pytest.raises(harness_manifest.MalformedManifestError, match='cannot be read') as refused:
        harness_manifest.read(path)

    assert str(refused.value).startswith(f'{path}: ')


def test_a_manifest_file_that_breaks_a_rule_is_refused_with_its_path(tmp_path: pathlib.Path) -> None:
    path = tmp_path / 'harness-manifest.json'
    path.write_text('{"storage_format": 1, "command": ["bun"], "pi_version": "1.8.0"}', 'utf-8')

    with pytest.raises(harness_manifest.MalformedManifestError, match='an absolute path') as refused:
        harness_manifest.read(path)

    assert str(refused.value).startswith(f'{path}: ')
