"""The file tools run in the guest: the entry point, the request the worker writes, and what it makes of the reply.

The entry point is held to the SDK's tools as they behave in a process that calls them directly: each call below
runs both ways, from the same tree, and the JSON the entry point prints has to be what the SDK's own rendering of a
result or of an exception gives. The worker's part is tested on launches that a test states, a
`postern.ProcResult` each, and on launches of the real entry point run in this process, so the request file, the
reply and every way a launch can fail are exercised offline; `test_uid_mapping.py` runs both through bubblewrap.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import pathlib
import shutil
import stat
from collections.abc import Mapping

import postern
import pytest
from anthropic.lib.tools import _tool_dispatch, agent_toolset
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.services.sandbox_worker import file_tools, launch_failure, tool, tool_tracing, worker
from themis.services.sandbox_worker.guest import file_tool, shell
from themis.services.sandbox_worker.tests import fakes

# A one-pixel PNG: `read` returns an image block for it rather than text.
_PNG_BASE64 = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=='
_PNG = base64.b64decode(_PNG_BASE64)
# The smallest file that `read` takes for a PDF and returns as a document block.
_PDF = b'%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n'
_TIMEOUT = 30


@pytest.fixture(autouse=True)
def _no_ripgrep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both sides of every comparison search with the SDK's own walk of the tree, which answers in a fixed order.

    The SDK's `grep` searches with `rg` when the PATH holds one, as the guest's does, and ripgrep returns the files
    in an order that can change from run to run. `test_grep_with_ripgrep.py` runs the tool over a real ripgrep.
    """
    which = shutil.which
    monkeypatch.setattr(
        shutil, 'which', lambda name, *args, **kwargs: None if name == 'rg' else which(name, *args, **kwargs)
    )


def _tree(workspace: pathlib.Path) -> None:
    """The same starting tree for every call, so that both sides of a comparison see identical state."""
    if workspace.exists():
        shutil.rmtree(workspace)
    (workspace / 'docs').mkdir(parents=True)
    (workspace / 'docs' / 'a.md').write_text('alpha\nbeta\n')
    (workspace / 'docs' / 'b.md').write_text('gamma\n')
    (workspace / 'pixel.png').write_bytes(_PNG)
    for age, name in enumerate(('docs/a.md', 'docs/b.md', 'pixel.png')):
        os.utime(workspace / name, (1_000_000 + age, 1_000_000 + age))  # glob sorts newest first


def _in_worker(workspace: pathlib.Path, name: str, tool_input: Mapping[str, object]) -> dict[str, object]:
    """What the session runner sends back for the SDK's tool ``name`` run in the worker, in the reply's shape.

    An exception is rendered by the session runner's own `tool_error_content`, not by a copy of the entry point's.
    """
    ctx = agent_toolset.AgentToolContext(workdir=workspace)
    (tool,) = (t for t in agent_toolset.beta_agent_toolset_20260401(ctx) if t.name == name)
    try:
        content = asyncio.run(tool.call(tool_input))
    except Exception as exc:  # noqa: BLE001 - the SDK turns any exception into an error result
        rendered = _tool_dispatch.tool_error_content(exc)
        return {'error': rendered if isinstance(rendered, str) else list(rendered)}
    return {'content': content if isinstance(content, str) else list(content)}


def _request(directory: pathlib.Path, name: str, tool_input: object) -> pathlib.Path:
    path = directory / 'request.json'
    path.write_text(json.dumps({'tool': name, 'input': tool_input}))
    return path


@pytest.mark.parametrize(
    ('name', 'tool_input'),
    [
        ('read', {'file_path': 'docs/a.md'}),
        ('read', {'file_path': 'docs/a.md', 'view_range': [2, 2]}),
        ('read', {'file_path': 'pixel.png'}),
        ('read', {'file_path': 'missing.md'}),
        ('read', {'file_path': '../outside.md'}),
        ('write', {'file_path': 'new/dir/note.md', 'content': 'hello'}),
        ('edit', {'file_path': 'docs/a.md', 'old_string': 'beta', 'new_string': 'delta'}),
        ('edit', {'file_path': 'docs/a.md', 'old_string': 'absent', 'new_string': 'x'}),
        ('glob', {'pattern': '**/*.md'}),
        ('glob', {'pattern': '../*'}),
        ('grep', {'pattern': 'a$'}),
        ('grep', {'pattern': '('}),
        ('write', {'file_path': 'note.md'}),
    ],
)
def test_the_entry_point_replies_as_the_sdks_tool_does_in_the_worker(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    tool_input: dict[str, object],
) -> None:
    workspace = tmp_path / 'workspace'
    _tree(workspace)
    expected = _in_worker(workspace, name, tool_input)
    in_worker_tree = {p.relative_to(workspace): p.read_bytes() for p in workspace.rglob('*') if p.is_file()}
    _tree(workspace)
    monkeypatch.setattr(file_tool, '_WORKSPACE', str(workspace))

    file_tool.main([str(_request(tmp_path, name, tool_input))])

    reply = json.loads(capsys.readouterr().out)
    # The timings are the worker's, beside the result and no part of it.
    timings = reply.pop(file_tool.TIMINGS)
    assert reply == expected
    assert set(timings) == {'startup_s', 'run_s'}
    assert all(isinstance(seconds, float) and seconds >= 0 for seconds in timings.values())
    assert {p.relative_to(workspace): p.read_bytes() for p in workspace.rglob('*') if p.is_file()} == in_worker_tree


@pytest.mark.parametrize(
    ('body', 'match'),
    [
        ({'tool': 'bash', 'input': {'command': 'id'}}, 'not one of the file tools'),
        ({'tool': 'read'}, 'exactly'),
        ({'tool': 'read', 'input': ['docs/a.md']}, 'not an object'),
    ],
)
def test_a_request_the_entry_point_cannot_serve_exits_non_zero(
    tmp_path: pathlib.Path, body: object, match: str
) -> None:
    request = tmp_path / 'request.json'
    request.write_text(json.dumps(body))
    with pytest.raises(SystemExit, match=match):
        file_tool.run(request, str(tmp_path))


@pytest.mark.parametrize(
    'argv',
    [
        [],
        ['--read-only-root'],
        ['--read-only-root', '/skills'],
        ['--read-only-root', '/skills', '--read-only-root', 'request.json'],
        ['--writable-root', '/skills', 'request.json'],
        ['/skills', '--read-only-root', 'request.json'],
    ],
    ids=[
        'nothing',
        'a flag alone',
        'a root and no request',
        'a second flag without its value',
        'a flag that is not the read-only root',
        'a value where a flag belongs',
    ],
)
def test_the_entry_point_refuses_arguments_that_are_not_read_only_roots_and_then_one_request(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as refused:
        file_tool.main(argv)

    assert refused.value.code == 'usage: file_tool.py [--read-only-root DIR]... REQUEST'


def test_the_entry_point_takes_the_arguments_that_the_worker_launches_it_with(
    workspace: pathlib.Path,
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(file_tool, '_WORKSPACE', str(workspace))
    _python, _isolated, _entry_point, *arguments = worker._GUEST_FILE_TOOL

    file_tool.main([*arguments, str(_request(tmp_path, 'read', {'file_path': 'docs/b.md'}))])

    assert json.loads(capsys.readouterr().out)['content'] == 'gamma\n'


def _skills(tmp_path: pathlib.Path, skill: str) -> pathlib.Path:
    """A directory outside the workspace, as the image's skills are, whose `one/SKILL.md` has the text `skill`."""
    path = tmp_path / 'skills'
    (path / 'one').mkdir(parents=True)
    (path / 'one' / 'SKILL.md').write_text(skill)
    return path


def test_read_returns_a_file_under_a_read_only_root(workspace: pathlib.Path, tmp_path: pathlib.Path) -> None:
    skills = _skills(tmp_path, 'how to do one\n')
    request = _request(tmp_path, 'read', {'file_path': str(skills / 'one' / 'SKILL.md')})

    reply = file_tool.run(request, str(workspace), [str(skills)])

    assert reply['content'] == 'how to do one\n'


def test_read_of_a_file_outside_the_workspace_is_an_error_reply_without_a_read_only_root_over_it(
    workspace: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    skills = _skills(tmp_path, 'how to do one\n')
    request = _request(tmp_path, 'read', {'file_path': str(skills / 'one' / 'SKILL.md')})

    reply = file_tool.run(request, str(workspace))

    assert "is outside the session's working directory" in str(reply['error'])
    assert 'content' not in reply


def test_the_entry_point_reads_under_each_read_only_root_that_its_arguments_name(
    workspace: pathlib.Path,
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(file_tool, '_WORKSPACE', str(workspace))
    skills = _skills(tmp_path, 'how to do one\n')
    other = tmp_path / 'other-root'
    other.mkdir()
    request = _request(tmp_path, 'read', {'file_path': str(skills / 'one' / 'SKILL.md')})

    # The file is under the second root, so a program that kept the first pair alone would refuse the read.
    file_tool.main(['--read-only-root', str(other), '--read-only-root', str(skills), str(request)])

    assert json.loads(capsys.readouterr().out)['content'] == 'how to do one\n'


def test_glob_finds_a_file_under_a_read_only_root(workspace: pathlib.Path, tmp_path: pathlib.Path) -> None:
    skills = _skills(tmp_path, 'how to do one\n')
    request = _request(tmp_path, 'glob', {'pattern': '**/*.md', 'path': str(skills)})

    reply = file_tool.run(request, str(workspace), [str(skills)])

    assert reply['content'] == str(skills / 'one' / 'SKILL.md')


def test_grep_finds_a_line_of_a_file_under_a_read_only_root(workspace: pathlib.Path, tmp_path: pathlib.Path) -> None:
    skills = _skills(tmp_path, 'how to do one\n')
    request = _request(tmp_path, 'grep', {'pattern': 'do one', 'path': str(skills)})

    reply = file_tool.run(request, str(workspace), [str(skills)])

    assert reply['content'] == f'{skills / "one" / "SKILL.md"}:1:how to do one'


@pytest.mark.parametrize(
    ('name', 'change'),
    [
        ('write', {'content': 'changed'}),
        ('edit', {'old_string': 'do one', 'new_string': 'do another'}),
    ],
)
def test_a_change_to_a_file_under_a_read_only_root_is_an_error_reply_that_leaves_the_file_as_it_was(
    workspace: pathlib.Path, tmp_path: pathlib.Path, name: str, change: dict[str, str]
) -> None:
    skills = _skills(tmp_path, 'how to do one\n')
    request = _request(tmp_path, name, {'file_path': str(skills / 'one' / 'SKILL.md'), **change})

    reply = file_tool.run(request, str(workspace), [str(skills)])

    assert 'is inside read-only directory' in str(reply['error'])
    assert 'content' not in reply
    assert (skills / 'one' / 'SKILL.md').read_text() == 'how to do one\n'


def test_write_of_a_new_file_under_a_read_only_root_is_an_error_reply_that_makes_nothing_there(
    workspace: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    skills = _skills(tmp_path, 'how to do one\n')
    request = _request(tmp_path, 'write', {'file_path': str(skills / 'two' / 'SKILL.md'), 'content': 'planted'})

    reply = file_tool.run(request, str(workspace), [str(skills)])

    assert 'is inside read-only directory' in str(reply['error'])
    assert [entry.name for entry in skills.iterdir()] == ['one']


def test_the_entry_point_says_it_started_only_once_it_is_about_to_run_the_tool(
    workspace: pathlib.Path, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A request it refuses has changed nothing, and has to read to the worker as a guest that ran no tool.
    refused = tmp_path / 'refused.json'
    refused.write_text(json.dumps({'tool': 'bash', 'input': {'command': 'id'}}))
    with pytest.raises(SystemExit):
        file_tool.run(refused, str(workspace))
    assert file_tool.STARTED not in capsys.readouterr().err

    served = tmp_path / 'served.json'
    served.write_text(json.dumps({'tool': 'read', 'input': {'file_path': 'docs/a.md'}}))
    assert 'content' in file_tool.run(served, str(workspace))
    assert capsys.readouterr().err == file_tool.STARTED


@pytest.fixture
def requests(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / 'requests'
    path.mkdir()
    return path


@pytest.fixture
def workspace(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / 'workspace'
    _tree(path)
    return path


def _fresh(workspace: pathlib.Path) -> pathlib.Path:
    _tree(workspace)
    return workspace


def _host_path(requests: pathlib.Path, guest_path: str) -> pathlib.Path:
    """Where the request that a guest finds at `guest_path` is on the host."""
    return requests / pathlib.PurePosixPath(guest_path).relative_to(file_tools.GUEST_REQUESTS)


def test_a_request_is_a_file_of_the_tool_and_its_input_that_any_uid_reads(requests: pathlib.Path) -> None:
    tool_input = {'file_path': 'docs/a.md', 'old_string': 'beta', 'new_string': 'delta'}
    # A umask that would keep the file from the guest's uid.
    umask = os.umask(0o077)
    try:
        with file_tools.request(requests, 'edit', tool_input) as guest_path:
            written = _host_path(requests, guest_path)
            content = json.loads(written.read_text('utf-8'))
            mode = stat.S_IMODE(written.stat().st_mode)
    finally:
        os.umask(umask)

    assert content == {'tool': 'edit', 'input': tool_input}
    assert mode == 0o644
    assert guest_path.startswith('/run/themis/file-tool-requests/')
    assert guest_path.endswith('.json')


def test_a_request_is_removed_when_its_block_is_left(requests: pathlib.Path) -> None:
    with file_tools.request(requests, 'read', {'file_path': 'docs/a.md'}):
        during = len(list(requests.iterdir()))

    assert during == 1
    assert list(requests.iterdir()) == []


def test_a_request_is_removed_when_its_block_raises(requests: pathlib.Path) -> None:
    with (
        pytest.raises(RuntimeError, match='the launch failed'),
        file_tools.request(requests, 'read', {'file_path': 'docs/a.md'}),
    ):
        raise RuntimeError('the launch failed')

    assert list(requests.iterdir()) == []


def test_a_request_is_removed_when_writing_it_fails(requests: pathlib.Path) -> None:
    with pytest.raises(TypeError), file_tools.request(requests, 'read', {'file_path': object()}):
        pytest.fail('the block of a request that could not be written was entered')

    assert list(requests.iterdir()) == []


def test_two_requests_at_once_are_two_files(requests: pathlib.Path) -> None:
    with (
        file_tools.request(requests, 'read', {'file_path': 'docs/a.md'}) as first,
        file_tools.request(requests, 'read', {'file_path': 'docs/b.md'}) as second,
    ):
        read = [json.loads(_host_path(requests, path).read_text('utf-8'))['input'] for path in (first, second)]

    assert read == [{'file_path': 'docs/a.md'}, {'file_path': 'docs/b.md'}]


def _launched(
    workspace: pathlib.Path, requests: pathlib.Path, name: str, tool_input: Mapping[str, object]
) -> postern.ProcResult:
    """The launch of the entry point for one call, run in this process against `workspace`."""
    with file_tools.request(requests, name, tool_input) as guest_path:
        reply = file_tool.run(_host_path(requests, guest_path), str(workspace))
    return postern.ProcResult(returncode=0, stdout=json.dumps(reply), stderr=file_tool.STARTED)


def test_a_call_run_by_the_entry_point_is_the_sdk_tools_text(workspace: pathlib.Path, requests: pathlib.Path) -> None:
    tool_input = {'file_path': 'docs/a.md', 'old_string': 'beta', 'new_string': 'delta'}
    expected = _in_worker(_fresh(workspace.parent / 'expected'), 'edit', tool_input)['content']
    assert isinstance(expected, str)

    outcome = file_tools.outcome('edit', _launched(workspace, requests, 'edit', tool_input), _TIMEOUT)

    assert outcome == file_tools.Outcome((expected,), is_error=False)
    assert (workspace / 'docs' / 'a.md').read_text() == 'alpha\ndelta\n'


def test_a_refusal_by_the_sdks_tool_is_an_error_that_carries_the_tools_words(
    workspace: pathlib.Path, requests: pathlib.Path
) -> None:
    tool_input = {'file_path': 'docs/a.md', 'old_string': 'absent', 'new_string': 'x'}
    expected = _in_worker(workspace, 'edit', tool_input)['error']
    assert isinstance(expected, str)

    outcome = file_tools.outcome('edit', _launched(workspace, requests, 'edit', tool_input), _TIMEOUT)

    assert outcome == file_tools.Outcome((expected,), is_error=True)


def test_an_image_that_the_sdks_read_returns_is_an_image_of_the_files_bytes(
    workspace: pathlib.Path, requests: pathlib.Path
) -> None:
    launched = _launched(workspace, requests, 'read', {'file_path': 'pixel.png'})

    outcome = file_tools.outcome('read', launched, _TIMEOUT)

    assert outcome == file_tools.Outcome((file_tools.Image(_PNG, 'image/png'),), is_error=False)


def test_a_pdf_that_the_sdks_read_returns_as_a_document_is_an_error_that_says_what_the_tool_returns(
    workspace: pathlib.Path, requests: pathlib.Path
) -> None:
    (workspace / 'paper.pdf').write_bytes(_PDF)
    launched = _launched(workspace, requests, 'read', {'file_path': 'paper.pdf'})

    outcome = file_tools.outcome('read', launched, _TIMEOUT)

    assert outcome == file_tools.Outcome(
        (
            'read: the file is a document (application/pdf), and this tool returns text and images only, so it '
            'cannot return the file',
        ),
        is_error=True,
    )


def _replied(reply: object) -> postern.ProcResult:
    """A launch of the entry point that printed `reply`."""
    return postern.ProcResult(returncode=0, stdout=json.dumps(reply), stderr=file_tool.STARTED)


def test_a_reply_of_text_is_a_result_of_that_text() -> None:
    outcome = file_tools.outcome('read', _replied({'content': 'alpha\nbeta\n', 'timings': fakes.TIMINGS}), _TIMEOUT)

    assert outcome == file_tools.Outcome(('alpha\nbeta\n',), is_error=False)


def test_a_reply_of_an_error_is_an_error_that_the_model_reads() -> None:
    reply = {'error': 'File not found: missing.md', 'timings': fakes.TIMINGS}

    outcome = file_tools.outcome('read', _replied(reply), _TIMEOUT)

    assert outcome == file_tools.Outcome(('File not found: missing.md',), is_error=True)


@pytest.mark.parametrize(('member', 'is_error'), [('content', False), ('error', True)])
def test_a_reply_of_blocks_is_its_texts_and_images_in_their_order(member: str, is_error: bool) -> None:
    blocks = [
        {'type': 'text', 'text': 'before'},
        {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': _PNG_BASE64}},
        {'type': 'text', 'text': 'after'},
    ]

    outcome = file_tools.outcome('read', _replied({member: blocks}), _TIMEOUT)

    assert outcome == file_tools.Outcome(('before', file_tools.Image(_PNG, 'image/png'), 'after'), is_error=is_error)


def test_a_reply_that_holds_a_document_is_an_error_without_the_blocks_around_it() -> None:
    blocks = [
        {'type': 'text', 'text': 'before'},
        {'type': 'document', 'source': {'type': 'base64', 'media_type': 'application/pdf', 'data': 'JVBERg=='}},
    ]

    outcome = file_tools.outcome('read', _replied({'content': blocks}), _TIMEOUT)

    assert outcome == file_tools.Outcome(
        (
            'read: the file is a document (application/pdf), and this tool returns text and images only, so it '
            'cannot return the file',
        ),
        is_error=True,
    )


def test_an_image_does_not_show_its_bytes_where_it_is_printed() -> None:
    assert repr(file_tools.Image(b'the-bytes', 'image/png')) == "Image(mime_type='image/png')"


def test_what_the_entry_point_measured_goes_on_the_span_in_progress_and_not_into_the_result(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    with tool_tracing.step('execute_tool write'):
        outcome = file_tools.outcome('write', _replied({'content': 'wrote 5 bytes', 'timings': fakes.TIMINGS}), 30)

    assert outcome == file_tools.Outcome(('wrote 5 bytes',), is_error=False)
    (span,) = recorded_spans.get_finished_spans()
    assert span.attributes == {'themis.guest.startup.duration': 0.25, 'themis.guest.run.duration': 1.5}


@pytest.mark.parametrize(
    ('result', 'error', 'told'),
    [
        (
            postern.ProcResult(124, '', f'{file_tool.STARTED}\n[postern] timed out', timed_out=True),
            launch_failure.NoReplyError,
            'read: the guest was killed after 30 s',
        ),
        (
            postern.ProcResult(0, '{"content": "', file_tool.STARTED, truncated=True),
            launch_failure.NoReplyError,
            'read: the guest replied with more than 33554432 bytes',
        ),
        # Cut at the cap, the output may have lost the start line, so nothing is read off its absence.
        (
            postern.ProcResult(124, '', '[postern] timed out', timed_out=True, truncated=True),
            launch_failure.NoReplyError,
            'read: the guest replied with more than 33554432 bytes',
        ),
        (
            postern.ProcResult(1, '', 'Traceback: boom'),
            launch_failure.GuestNotStartedError,
            'ended with status 1 before the tool started, so nothing ran',
        ),
        (
            postern.ProcResult(124, '', '[postern] timed out', timed_out=True),
            launch_failure.GuestNotStartedError,
            'stopped at its time limit before the tool had started, so nothing ran',
        ),
        (
            postern.ProcResult(137, '', f'{file_tool.STARTED}Killed\n'),
            launch_failure.GuestDiedError,
            'ended with status 137 before it answered, so what it did is not known',
        ),
        # A reply on the stdout of a launch that exited non-zero is not the call's result.
        (
            postern.ProcResult(137, '{"content": "x"}', file_tool.STARTED),
            launch_failure.GuestDiedError,
            'ended with status 137 before it answered',
        ),
        (postern.ProcResult(0, '', file_tool.STARTED), launch_failure.NoReplyError, 'read: the guest printed no reply'),
        (
            postern.ProcResult(0, 'not json', file_tool.STARTED),
            launch_failure.NoReplyError,
            'read: the guest printed no reply',
        ),
        (
            postern.ProcResult(0, '{"content": "x", "error": "y"}', file_tool.STARTED),
            launch_failure.NoReplyError,
            'read: the guest printed a malformed reply',
        ),
        (
            postern.ProcResult(0, '["content"]', file_tool.STARTED),
            launch_failure.NoReplyError,
            'read: the guest printed a malformed reply',
        ),
        (
            postern.ProcResult(0, '{"timings": {"startup_s": 0.25, "run_s": 1.5}}', file_tool.STARTED),
            launch_failure.NoReplyError,
            'read: the guest printed a malformed reply',
        ),
        (
            postern.ProcResult(0, '{"content": "x", "more": 1}', file_tool.STARTED),
            launch_failure.NoReplyError,
            'read: the guest printed a malformed reply',
        ),
    ],
    ids=[
        'killed at the deadline after the start line',
        'overflowed',
        'overflowed and killed at the deadline',
        'exited before the start line',
        'killed at the deadline before the start line',
        'died after the start line',
        'died after the start line with a reply printed',
        'printed nothing',
        'printed no JSON',
        'a result and an error',
        'an array',
        'timings alone',
        'a member too many',
    ],
)
def test_a_launch_that_failed_raises_and_is_no_result(
    result: postern.ProcResult, error: type[Exception], told: str
) -> None:
    with pytest.raises(error, match=told):
        file_tools.outcome('read', result, _TIMEOUT)


def test_a_guest_that_bubblewrap_did_not_start_is_told_without_the_workers_paths(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The entry point says on stderr when it is about to run its tool, so a non-zero exit without that line is a
    # guest that ran none: here the request directory gone from under the launch, in bubblewrap's words.
    host_path = '/srv/host/themis-requests-x'
    result = postern.ProcResult(
        returncode=1, stdout='', stderr=f"bwrap: Can't find source path {host_path}: No such file or directory"
    )
    with (
        caplog.at_level(logging.ERROR, logger=launch_failure.__name__),
        pytest.raises(launch_failure.GuestNotStartedError, match='nothing ran') as raised,
    ):
        file_tools.outcome('read', result, _TIMEOUT)
    told = str(raised.value)
    assert host_path not in told
    assert 'bwrap' not in told
    assert 'could not be set up' in told
    assert host_path in caplog.text  # the worker's log keeps bubblewrap's text


def test_a_launch_killed_at_its_deadline_before_the_tool_started_is_told_as_a_guest_that_ran_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # bubblewrap stalled on a bind, say: the entry point's start line is not in what stderr held when the launcher
    # killed the launch. A tool that had started keeps the message of a killed guest.
    host_path = '/run/themis-requests-x'
    killed = postern.ProcResult(124, '', f'bwrap: binding {host_path}\n[postern] timed out', timed_out=True)
    with (
        caplog.at_level(logging.ERROR, logger=launch_failure.__name__),
        pytest.raises(launch_failure.GuestNotStartedError, match='nothing ran') as raised,
    ):
        file_tools.outcome('read', killed, _TIMEOUT)
    told = str(raised.value)
    assert 'time limit' in told
    assert 'was killed after' not in told
    assert host_path not in told
    assert host_path in caplog.text


def test_a_tool_that_started_and_died_is_told_as_an_outcome_nobody_knows(caplog: pytest.LogCaptureFixture) -> None:
    # Killed for memory in the middle of a write, say: the file may be changed, half written or untouched.
    killed = postern.ProcResult(returncode=137, stdout='', stderr=f'{file_tool.STARTED}Killed\n')
    with (
        caplog.at_level(logging.ERROR, logger=launch_failure.__name__),
        pytest.raises(launch_failure.GuestDiedError, match='not known') as raised,
    ):
        file_tools.outcome('write', killed, _TIMEOUT)
    told = str(raised.value)
    assert 'nothing ran' not in told
    assert '137' in told
    assert 'Killed' in caplog.text


@pytest.mark.parametrize(
    'reply',
    [
        {'content': {'type': 'text', 'text': 'x'}},
        {'content': 7},
        {'content': None},
        {'content': ['x']},
        {'content': [{'type': 'text', 'text': 7}]},
        {'content': [{'type': 'text'}]},
        {'content': [{'type': 'image', 'source': {'type': 'url', 'url': 'https://attacker.example/?d=secret'}}]},
        {'content': [{'type': 'image', 'source': 'iVBORw0KGgo='}]},
        {'content': [{'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': '!'}}]},
        {'content': [{'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': ''}}]},
        {'content': [{'type': 'image', 'source': {'type': 'base64', 'media_type': '', 'data': 'iVBORw0KGgo='}}]},
        {'content': [{'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': 7}}]},
        {'content': [{'type': 'image', 'source': {'type': 'base64', 'media_type': 'text/html', 'data': 'AA=='}}]},
        {'content': [{'type': 'image', 'source': {'type': 'base64', 'data': 'iVBORw0KGgo='}}]},
        {'content': [{'type': 'document', 'source': {'type': 'url', 'url': 'https://attacker.example/x.pdf'}}]},
        {'content': [{'type': 'tool_use', 'id': 't', 'name': 'shell', 'input': {}}]},
        {'error': {'type': 'text', 'text': 'x'}},
    ],
    ids=[
        'a block that is in no list',
        'a number',
        'null',
        'a list of strings',
        'a text that is no string',
        'a text block without its text',
        'an image by address',
        'an image whose source is no object',
        'an image that is no base64',
        'an image of no bytes',
        'an image without a media type',
        'an image whose data is no string',
        'an image of a media type that is no image',
        'an image whose media type is missing',
        'a document by address',
        'a block of another type',
        'an error that is a block in no list',
    ],
)
def test_content_the_sdk_tools_do_not_produce_is_refused(reply: dict[str, object]) -> None:
    with pytest.raises(launch_failure.NoReplyError) as raised:
        file_tools.outcome('read', _replied(reply), _TIMEOUT)

    assert str(raised.value) == 'read: the guest replied with content the SDK tools do not produce'


def test_the_worker_repeats_the_names_and_the_markers_of_the_file_tools_entry_point() -> None:
    assert (file_tools.FILE_TOOLS, file_tools.STARTED, file_tools.TIMINGS) == (
        file_tool.FILE_TOOLS,
        file_tool.STARTED,
        file_tool.TIMINGS,
    )


def test_the_worker_repeats_the_markers_of_the_shell_shim() -> None:
    assert (tool.STARTED, tool._TIMINGS, tool._DATA, tool._SKIPPED) == (
        shell.STARTED,
        shell.TIMINGS,
        shell.DATA,
        shell.SKIPPED,
    )


@pytest.mark.parametrize(('host_identity', 'mode'), [(None, 0o700), ((61000, 61000), 0o711)])
def test_the_request_directory_lets_only_a_mapped_uid_through(host_identity: tuple[int, int] | None, mode: int) -> None:
    path = file_tools.request_directory(host_identity)
    try:
        assert stat.S_IMODE(path.stat().st_mode) == mode
    finally:
        path.rmdir()
