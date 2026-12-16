"""Worker entrypoint: verify isolation, restore /workspace, serve one session, push what is left (sandbox-worker.md).

One trusted process per Job execution. The dispatcher claims a work item and injects its per-execution env
(``ANTHROPIC_WORK_ID`` / ``_ENVIRONMENT_ID`` / ``_SESSION_ID`` / ``_ENVIRONMENT_KEY``, plus the minted
``THEMIS_SESSION_TOKEN``); the deploy supplies the service URLs (``THEMIS_HELLO_URL`` / ``_EVIDENCE_URL`` /
``_SHEAF_URL`` / ``_AUTH_URL`` / ``_SAMPLE_METADATA_URL``), the template that names a Project's dataset storage
(``THEMIS_DATASET_STORAGE_TEMPLATE``), the resources bucket that holds the reference data
(``THEMIS_RESOURCES_BUCKET``), the fraction of sessions traced (``THEMIS_TRACE_SAMPLE_RATIO``) and, optionally,
the uid and gid bwrap runs as (``THEMIS_SANDBOX_HOST_UID`` / ``_GID``, both or neither). The worker:

1. ``Sandbox.verify()`` — a fail-closed boot gate: refuse to serve unless isolation is actually enforced here
   (empty netns, userns created, non-root guest, seccomp/arch covered). Off-platform (no bubblewrap) this raises,
   so the worker never runs model code unsandboxed. The gate's sandbox has no port forward: the first launch that
   opens the file channel's port in a guest is the self-test of step 3.
2. Resolve the session with the auth service and decide what its guest can read (``session_files``): where the
   session's data scope lists a family, ask the sample metadata service which files the session may read, check
   each one against the storage of the session's Project, and enter it in the session's file map at the generation
   storage holds of its object.
   Every session's map also holds the reference data, under names outside ``/data`` (``reference_data``),
   whatever the data scope lists. A verdict here acks and stops the work item, as one at restore does.
3. Start the file channel's process (``channel_supervisor``), which serves the map's files to the guest
   (``file_channel_process``, ``file_channel``): the worker serves no file itself. The process is given the map,
   the path of its control socket and an environment that holds none of the credentials in the worker's, and it
   runs as the worker's uid. Its port is forwarded into the launches that run the agent's commands
   (``channel_sandbox``). Once the process serves, postern's self-test of that sandbox checks the program that
   opens the port, and one launch reads a file through the whole path (``channel_proof``), both before the ack.
4. Restore ``/workspace``: a guest-side ``git clone`` of the Analysis repository over the hatch, fail-closed. The
   repository is reached through the Sheaf service, which scopes every call by the session token the worker
   presents — the worker holds no bucket credential for it.
5. Ack the work item, restore proven — this moves it out of the dispatcher's reclaimable set
   (``reclaim_older_than_ms``), so a session running longer than that window is not reclaimed and
   re-dispatched mid-flight. A spawn that dies before restore stays unacked and re-surfaces.
6. Run ``EnvironmentWorker.handle_item()`` — the SDK loop for the one claimed session. Its tools are the
   ``agent_toolset_20260401`` file tools (read/write/edit/glob/grep), each call run in a guest launch of its own
   (``file_tools``), plus ``shell`` — the sandboxed replacement for ``bash`` that marshals every command into the
   guest behind the hatch that forwards to hello, evidence and sample metadata. A session with a memory store
   attached is refused. With a dataset's files in the map, each of these launches first passes ``launch_gate``.
7. Ask the file channel's process to stop, push every branch the agent committed and left unpushed, from a guest
   without the file channel's port, wait for the process's exit, and exit. One execution serves one spawn, which
   keeps scale-to-zero.

The file channel's process is watched from its start to its stop (`_FileChannelWatch`). If it exits while nothing
asked it to, no later launch can read a file, so the worker ends the execution: it cancels the serving of the
session, as SIGTERM does, which lets the SDK stop the work item it holds and lets step 7 run, and it exits non-zero.
The worker never ends itself from the thread that learns of the exit. The serving is cancelled through a cancel
scope of anyio's and never by a cancellation of its task, which would pass the shield the SDK stops its work item
under. The worker's exit is that of whichever of SIGTERM and the process's exit asks first (`_ServingEnd`).

The session token reaches the mirror's pre-receive hook by a file under the mirror's host-only root (`_mirror`), named
by path in the sync state the hook reads; the git processes that read guest bytes — the hatches' `upload-pack` and
`receive-pack`, the hook — run with a scrubbed environment, and the guest is bound to neither the mirror root nor the
worker's environment.

Host uid mapping. With ``THEMIS_SANDBOX_HOST_UID`` set the worker (root in its container) runs bwrap as that uid,
so every file the guest creates is owned by a uid that owns nothing else on the host, and a host-side ``git`` in
``/workspace`` fails git's ownership check. The deploy has to make every bind source reachable by that uid —
the guest rootfs and ``/workspace`` are world-traversable already, and the hatch sockets and the file tools' requests
are bound from directories the worker opens to that uid for traversal here.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
import logging
import os
import pathlib
import shutil
import signal
import tempfile
import urllib.parse
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence

import anthropic
import anyio
import grpc
import postern
from anthropic.lib import environments, tools
from anthropic.lib.tools import agent_toolset
from opentelemetry import trace

from themis import sheaf
from themis.clients import id_token
from themis.clients.sheaf import store as remote_mod
from themis.clients.work_queue import client as work_queue_mod
from themis.rpc import sandbox_options_pb2
from themis.services.sandbox_worker import (
    api_tracing,
    channel_proof,
    channel_sandbox,
    channel_supervisor,
    connection_wait,
    dataset_storage,
    event_stream_tracing,
    file_checks,
    file_tools,
    git_hatches,
    guest_git,
    launch_gate,
    launch_tracing,
    object_storage,
    service_name,
    session_files,
    session_scope,
    span_failure,
    tool_tracing,
)
from themis.services.sandbox_worker import hatch as hatch_mod
from themis.services.sandbox_worker import sync as sync_mod
from themis.services.sandbox_worker import tool as tool_mod
from themis.services.sandbox_worker.guest import file_tool
from themis.sheaf.wire import bare
from themis.telemetry import tracing

# The guest rootfs the Dockerfile assembles; postern binds it read-only as the guest's system dirs.
_GUEST_ROOTFS = '/opt/guest-root'
# postern binds the rootfs's /usr, /lib and /bin but not its /etc, so the guest's system gitconfig — the ext::
# allowance and the agent's identity — is bound on its own.
_GUEST_GITCONFIG = '/etc/gitconfig'
# Where Debian's update-alternatives keeps the links some of the rootfs's commands resolve through:
# /usr/bin/awk -> /etc/alternatives/awk -> /usr/bin/gawk. Without it those commands dangle in the guest.
_GUEST_ALTERNATIVES = '/etc/alternatives'
_WORKSPACE_ROOT = '/workspace'
# The file-tool entry point the guest stage lands, run by path under -I so nothing in /workspace is on its import path.
_GUEST_FILE_TOOL = ('python3', '-I', '/usr/local/lib/python3.13/site-packages/themis/agent/file_tool.py')
# The shim each `shell` call runs its command through, landed and run the same way.
_GUEST_SHELL = ('python3', '-I', '/usr/local/lib/python3.13/site-packages/themis/agent/shell.py')
# Per-command bounds on the worker's own guest git, which runs outside any tool call; local mirror to local tree
# over a socket, a clone is disk-bound. The teardown's commands run after the ack and a push's wall time includes
# the hook's pack upload, so they get their own.
#
# The restore's commands run before the ack, after five steps that each have a bound. A launch has two bounds: the
# one the worker gives its program, and postern's own for its start, which waits for bubblewrap's report of the
# guest for at most 30 s and, with the file channel's port, for the port's opening and for its hand-over for at
# most 10 s each. The isolation self-test runs postern's launcher and then one launch, each program for at most
# `_SELF_TEST_TIMEOUT_S`: 30 s + 30 s + 30 s. The start's steps have `session_files.START_TIMEOUT_S` (300 s), and
# the start of the file channel's process has `channel_supervisor.READY_WITHIN_S` (30 s). The self-test of the
# sandbox with the file channel's port runs a third program, the one that opens the port, and its launch has the
# port: 3 x 30 s + 50 s. The proof of the file channel is one launch with the port, whose program has
# `channel_proof.PROOF_TIMEOUT_S`: 30 s + 50 s. The restore is up to seven launches of at most 30 s + 120 s, so
# the six are bounded at 640 s + 7 x 150 s, which is more than the queue's reclaim time
# of 600 s (`_RECLAIM_OLDER_THAN_MS` in `infra/__main__.py`). The bounds cap each step and do not keep the whole
# inside that time. An execution still unacked after it is not stopped: the dispatcher's next poll takes the item
# again and starts a second execution for the session beside the first.
_HYDRATE_TIMEOUT_S = 120
_TEARDOWN_TIMEOUT_S = 600
# postern's deadline for each program its self-test of a sandbox runs.
_SELF_TEST_TIMEOUT_S = 30
# How the worker's exit names the self-test of the sandbox that has the file channel's port. The page for a failed
# execution quotes it (`infra/themis_infra/sandbox.py`).
PORT_FORWARD_SELF_TEST = "self-test of the file channel's port forward"
# handle_item() reads these from the env deep in the SDK; listed here to fail loud at the boundary.
_SDK_ITEM_ENV = ('ANTHROPIC_WORK_ID', 'ANTHROPIC_ENVIRONMENT_ID', 'ANTHROPIC_SESSION_ID')
_HOST_UID_ENV = 'THEMIS_SANDBOX_HOST_UID'
_HOST_GID_ENV = 'THEMIS_SANDBOX_HOST_GID'
# The four settings the sandbox job hands the worker for a session's files, under the names the deployment's
# program gives them (`infra/tests/test_sandbox_job.py` holds the two to each other).
AUTH_URL_ENV = 'THEMIS_AUTH_URL'
SAMPLE_METADATA_URL_ENV = 'THEMIS_SAMPLE_METADATA_URL'
DATASET_STORAGE_TEMPLATE_ENV = 'THEMIS_DATASET_STORAGE_TEMPLATE'
RESOURCES_BUCKET_ENV = 'THEMIS_RESOURCES_BUCKET'
# Python adds a per-user site directory to every interpreter's path and runs the `.pth` files in it. The guest has
# no HOME and no passwd entry, so that directory is `~/.local/...` taken relative to the working directory: a file
# the agent wrote in /workspace would run at the start of every later launch, before the program the worker
# launched. This turns the per-user site directory off for every interpreter in the guest.
_GUEST_PYTHON_ENV = {'PYTHONNOUSERSITE': '1'}
# ripgrep reads the arguments in the file RIPGREP_CONFIG_PATH names before its own, and by itself passes over hidden
# files and the files git ignores. The guest stage lands two such files. The first makes ripgrep read both kinds of
# file, for the agent's own `rg`. The SDK's `grep` file tool searches with `rg` when the PATH holds one and hands
# the output to the model, so the second adds what that search needs: `$` matching before a carriage return, an
# order, a bound on a line's length, and the path before every line. Those arguments change what `rg` prints in the
# agent's shell, at the end of a pipe and in the output a later command reads, so no other launch has them.
_GUEST_RIPGREP_CONFIG = '/usr/local/share/themis/ripgreprc'
_GUEST_GREP_TOOL_RIPGREP_CONFIG = '/usr/local/share/themis/ripgreprc-grep-tool'
_RIPGREP_CONFIG_ENV = 'RIPGREP_CONFIG_PATH'
# The token file's name under the mirror root, and the name the mirror knows the repository by: for paths and log
# lines only, since which repository a call reaches is the session token's to decide.
_TOKEN_FILE = 'session-token.json'  # noqa: S105 — the file's name, not a token
# The control socket of the file channel's port forward, in a directory of its own.
_CONTROL_SOCKET = 'files-control.sock'
_REPOSITORY = 'workspace'
# The Sheaf service's verdicts on the session token itself; every other status it answers is a fault.
_TOKEN_REFUSED = frozenset({'PERMISSION_DENIED', 'UNAUTHENTICATED'})
# The session span's error type when the repository's verdict ends the session before it is served.
_RESTORE_REFUSED = 'restore_refused'
# The status the API answers the stop of a work item that is stopped already with. The SDK's own stop of the item
# it served takes it for no failure (`anthropic.lib.environments._worker`).
_ALREADY_STOPPED = 409
_logger = logging.getLogger(__name__)


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f'required environment variable {name} is unset or empty')
    return value


def _grpc_target(url: str) -> str:
    """The ``host:port`` dial target for an internal service's ``run.app`` URL."""
    host = urllib.parse.urlparse(url).netloc
    return host if ':' in host else f'{host}:443'


def _host_identity() -> tuple[int, int] | None:
    """The ``(uid, gid)`` bwrap runs as, from the env; ``None`` leaves it at the worker's own.

    Raises:
        SystemExit: If one of the pair is set without the other, or either is not an integer.
    """
    uid, gid = os.environ.get(_HOST_UID_ENV), os.environ.get(_HOST_GID_ENV)
    if uid is None and gid is None:
        return None
    if uid is None or gid is None:
        raise SystemExit(f'{_HOST_UID_ENV} and {_HOST_GID_ENV} are set together or not at all')
    try:
        return int(uid), int(gid)
    except ValueError as exc:
        raise SystemExit(f'{_HOST_UID_ENV} and {_HOST_GID_ENV} must be integers: {exc}') from exc


def _storage_template() -> dataset_storage.StorageTemplate:
    """The deployment's rule for naming a Project's dataset storage, from the env.

    Raises:
        SystemExit: If it is unset, does not hold the placeholder exactly once, or names anything but a bucket.
    """
    try:
        return dataset_storage.StorageTemplate(_require(DATASET_STORAGE_TEMPLATE_ENV))
    except ValueError as exc:
        raise SystemExit(f'{DATASET_STORAGE_TEMPLATE_ENV}: {exc}') from exc


def _resources_bucket() -> str:
    """The name of the deployment's resources bucket, which holds the reference data, from the env.

    Raises:
        SystemExit: If it is unset or is no bucket name.
    """
    name = _require(RESOURCES_BUCKET_ENV)
    try:
        dataset_storage.require_storage_name(name)
    except ValueError as exc:
        raise SystemExit(f'{RESOURCES_BUCKET_ENV}: {exc}') from exc
    return name


@dataclasses.dataclass(frozen=True)
class _Settings:
    """What the dispatcher and the deploy hand one execution, read from the env once.

    The two credentials stay out of the repr. The rest is plain configuration.
    """

    session_token: str = dataclasses.field(repr=False)
    environment_key: str = dataclasses.field(repr=False)
    hello_url: str
    evidence_url: str
    sheaf_url: str
    auth_url: str
    sample_metadata_url: str
    storage_template: dataset_storage.StorageTemplate
    resources_bucket: str
    session_id: str
    work_id: str
    environment_id: str


def _settings() -> _Settings:
    """Every setting the worker needs, whatever the session's data scope turns out to be.

    Raises:
        SystemExit: If one is unset or empty, or the storage template or the resources bucket's name is malformed.
    """
    for name in _SDK_ITEM_ENV:
        _require(name)
    return _Settings(
        session_token=_require('THEMIS_SESSION_TOKEN'),
        environment_key=_require('ANTHROPIC_ENVIRONMENT_KEY'),
        hello_url=_require('THEMIS_HELLO_URL'),
        evidence_url=_require('THEMIS_EVIDENCE_URL'),
        sheaf_url=_require('THEMIS_SHEAF_URL'),
        auth_url=_require(AUTH_URL_ENV),
        sample_metadata_url=_require(SAMPLE_METADATA_URL_ENV),
        storage_template=_storage_template(),
        resources_bucket=_resources_bucket(),
        session_id=os.environ['ANTHROPIC_SESSION_ID'],
        work_id=os.environ['ANTHROPIC_WORK_ID'],
        environment_id=os.environ['ANTHROPIC_ENVIRONMENT_ID'],
    )


def _build_profile(
    host_identity: tuple[int, int] | None,
    requests: pathlib.Path,
    *,
    ripgrep_config: str = _GUEST_RIPGREP_CONFIG,
) -> postern.SandboxProfile:
    """The profile the worker serves with.

    The guest rootfs, one writable /workspace, the host uid mapping, and two read-only binds that are required, so
    that a launch fails rather than start without one: the rootfs's alternatives directory and the file tools'
    ``requests`` directory. The guest's environment is postern's, with ``_GUEST_PYTHON_ENV`` beside it and ripgrep
    pointed at ``ripgrep_config``: the ``grep`` tool's config for the launches that serve the file tools, and the
    general one for every other launch.
    """
    uid, gid = host_identity if host_identity is not None else (None, None)
    profile = postern.SandboxProfile(
        rootfs=pathlib.Path(_GUEST_ROOTFS),
        workspace=pathlib.Path(_WORKSPACE_ROOT),
        ro_binds=[(_GUEST_ROOTFS + _GUEST_GITCONFIG, _GUEST_GITCONFIG)],
        required_ro_binds=[
            (_GUEST_ROOTFS + _GUEST_ALTERNATIVES, _GUEST_ALTERNATIVES),
            (str(requests), file_tools.GUEST_REQUESTS),
        ],
        host_uid=uid,
        host_gid=gid,
    )
    profile.env.update(_GUEST_PYTHON_ENV)
    profile.env[_RIPGREP_CONFIG_ENV] = ripgrep_config
    return profile


def _guest(
    sandbox: launch_gate.Sandbox, gate: launch_gate.LaunchGate | None
) -> launch_tracing.TracedSandbox | launch_gate.GatedGuest:
    """What a launch that serves the agent goes through: a span over it, and ``gate`` first where there is one."""
    traced = launch_tracing.TracedSandbox(sandbox)
    return traced if gate is None else launch_gate.GatedGuest(traced, gate)


def _socket_dir(host_identity: tuple[int, int] | None) -> pathlib.Path:
    """A private directory for the hatch sockets, owned by the worker, traversable by whoever bwrap runs as.

    Every hatch socket is chmod'd world-writable by postern, so the directory is the whole host-side
    access control; and bwrap has to open each socket to bind it into the guest, so the directory
    has to be traversable by bwrap's own uid. Traversable, not owned: an owner could widen the mode
    and expose every socket in it.
    """
    path = pathlib.Path(tempfile.mkdtemp(prefix='themis-hatch-'))
    if host_identity is not None:
        path.chmod(0o711)
    return path


def _control_dir() -> pathlib.Path:
    """A private directory for the control socket of the file channel's port forward, for the worker's uid alone.

    Whatever can connect to the control socket can hand the file channel's process a listener to serve the session's
    files on. The process binds the socket and postern connects to it, both as the worker's uid, and no launch
    binds it, so the directory stays as ``mkdtemp`` makes it: the worker's own, with no access for another uid, the
    one bubblewrap runs as included.
    """
    return pathlib.Path(tempfile.mkdtemp(prefix='themis-forward-'))


def _tools_for_session(
    ctx: agent_toolset.AgentToolContext,
    shell: tools.BetaAsyncFunctionTool,
    runner: file_tools.GuestRunner,
    host_identity: tuple[int, int] | None,
) -> Sequence[environments.BetaAnyRunnableTool]:
    """The session's tools: the ``agent_toolset_20260401`` file tools, run by ``runner`` in the guest, and ``shell``.

    ``bash`` is dropped and ``shell``, which marshals into the guest, takes its place. Each call to any of them is a
    span in the session's trace. Under a host uid mapping the skills download, which the SDK has made by the time it
    asks for the tools, is opened to the guest's reading.

    Raises:
        ValueError: If ``ctx`` carries no session, or the session has a memory store attached: the worker serves
            none, so the agent would be told of memory it cannot reach. ``handle_item`` force-stops the work item
            when this raises, as it does on any error while it holds the lease.
        RuntimeError: If the SDK's toolset, ``bash`` aside, is not the file tools the guest entry point serves.
    """
    if ctx.session is None:
        raise ValueError('the tool context carries no session to check for memory stores')
    stores = [resource for resource in ctx.session.resources if resource.type == 'memory_store']
    if stores:
        raise ValueError(
            f'session {ctx.session.id} has {len(stores)} memory store(s) attached; this worker serves none'
        )
    sdk_tools = [tool for tool in agent_toolset.beta_agent_toolset_20260401(ctx) if tool.name != 'bash']
    names = sorted(tool.name for tool in sdk_tools)
    if set(names) != file_tool.FILE_TOOLS:
        raise RuntimeError(f'the SDK toolset is {names}, not the file tools the guest entry point serves')
    if host_identity is not None:
        file_tools.open_to_reading(pathlib.Path(ctx.workdir) / 'skills')
    guest_tools = [file_tools.GuestFileTool(tool, runner) for tool in sdk_tools]
    return [tool_tracing.TracedTool(tool) for tool in (*guest_tools, shell)]


class TerminatedError(Exception):
    """SIGTERM asked the execution to end."""

    def __init__(self) -> None:
        super().__init__('terminated by SIGTERM; teardown attempted')


class _ServingEnd:
    """What asked the serving of the session to end, and the cancel scope of anyio's that it is ended through.

    SIGTERM and an exit of the file channel's process that nothing asked for each end the execution. The stretches
    of the serving that such a request has to end run inside `cancellable`, a cancel scope of anyio's, and the
    request cancels the scope that is open. The SDK stops the work item it holds inside a shielded scope of
    anyio's. A cancellation that anyio delivers waits at such a scope until the scope is left, where a
    `Task.cancel` passes it, ends the stop's request before its answer and leaves an acknowledged item that
    nothing stops. So nothing here cancels a task.

    The first cause is the one the execution ends on. A later one is logged and changes nothing.

    Attributes:
        cause: What first asked for the end, ``signal.SIGTERM`` or the error of the process's exit. `None` while
            nothing has.
    """

    def __init__(self) -> None:
        self.cause: signal.Signals | channel_supervisor.FileChannelDiedError | None = None
        self._ended: Exception | None = None
        self._scope: anyio.CancelScope | None = None

    def ask(self, cause: signal.Signals | channel_supervisor.FileChannelDiedError) -> bool:
        """End the serving for `cause`, unless an earlier cause has asked for its end. Called on the event loop.

        Returns:
            Whether `cause` is what the serving ends on.
        """
        named, level = (
            (cause.name, logging.WARNING) if isinstance(cause, signal.Signals) else (str(cause), logging.ERROR)
        )
        if self.cause is not None:
            _logger.log(level, '%s; the execution was ending already', named)
            return False
        _logger.log(level, '%s; cancelling the serving of the session', named)
        self.cause = cause
        self._ended = TerminatedError() if isinstance(cause, signal.Signals) else cause
        if self._scope is not None:
            self._scope.cancel()
        return True

    def check(self) -> None:
        """Raise the error of the cause that has asked for the end, where one has.

        Raises:
            TerminatedError: SIGTERM asked first.
            channel_supervisor.FileChannelDiedError: The exit of the file channel's process asked first.
        """
        if self._ended is not None:
            raise self._ended

    @contextlib.contextmanager
    def cancellable(self) -> Iterator[None]:
        """A stretch of the serving that a request for its end cancels.

        The block is left before anything of the teardown runs, so no cancellation reaches the teardown. Where a
        cause has asked for the end, what leaves the block is that cause's error, whatever the block did. What
        the block itself raised meanwhile, as a task group of the SDK's loop raises what its tasks raised in
        place of a cancellation, is logged with its traceback and is the cause of that error.

        Raises:
            TerminatedError: SIGTERM asked for the end, before the block or in it.
            channel_supervisor.FileChannelDiedError: The exit of the file channel's process did.
        """
        self.check()
        self._scope = anyio.CancelScope()
        try:
            with self._scope:
                yield
        except (Exception, SystemExit) as raised:
            if self._ended is None or raised is self._ended:
                raise
            _logger.error('the serving raised while a request for its end was ending it', exc_info=raised)
            raise self._ended from raised
        finally:
            self._scope = None
        self.check()


async def _stop_item(work_queue: work_queue_mod.WorkQueue, work_id: str) -> None:
    """Stop a work item at once. An item that is stopped already is as this would leave it, and no failure.

    Raises:
        Exception: The request failed in any other way.
    """
    try:
        await work_queue.stop(work_id)
    except anthropic.APIStatusError as error:
        if error.status_code != _ALREADY_STOPPED:
            raise
        _logger.info('the work item %s was stopped already', work_id)


async def _fail_item(work_queue: work_queue_mod.WorkQueue, work_id: str) -> None:
    """Ack and stop an item whose session can never be served: acked to stop reclaim, stopped to end it.

    The two requests are made inside a shielded scope, so a request for the serving's end that arrives meanwhile
    waits for both answers: an item that the API has acknowledged is stopped here.

    Raises:
        Exception: A request failed. An acknowledgement that failed is followed by no stop.
    """
    with anyio.CancelScope(shield=True):
        await work_queue.ack(work_id)
        await _stop_item(work_queue, work_id)


async def _ack_to_serve(
    work_queue: work_queue_mod.WorkQueue, work_id: str, ending: _ServingEnd, channel_process: _ServingFileChannel
) -> None:
    """Acknowledge the work item whose session the caller goes on to serve, unless something has asked for the end.

    The queue hands an acknowledged item to no other execution. So nothing is acknowledged once a cause has asked
    for the end, an exit of the file channel's process that the event loop has not been told of yet included: the
    item then stays for a fresh execution. The acknowledgement is made inside a shielded scope, and so has its
    answer whatever arrives meanwhile. Where a cause asked for the end meanwhile, the SDK's loop never starts, so
    the item is stopped here, by the request that loop ends an item with. That stop is the worker's own duty: the
    SDK stops only an item that `handle_item` was given.

    Raises:
        TerminatedError: SIGTERM asked for the end, before the acknowledgement or before its answer.
        channel_supervisor.FileChannelDiedError: The exit of the file channel's process did.
        Exception: The acknowledgement failed. No stop follows it.
    """
    channel_process.heed()
    ending.check()
    # An acknowledged item is always stopped by this execution or served by the SDK's loop, which stops it.
    with anyio.CancelScope(shield=True):
        await work_queue.ack(work_id)
        if ending.cause is not None:
            _logger.warning('the work item %s was acknowledged as a cancellation arrived; stopping it', work_id)
            try:
                await _stop_item(work_queue, work_id)
            except Exception:
                _logger.exception('the stop of the acknowledged work item %s failed', work_id)
    ending.check()


def _remove_mirror(root: pathlib.Path, token_file: pathlib.Path) -> None:
    """Remove the mirror's directory: the token file first, then every entry that can be removed.

    Nothing is raised, so the execution ends as it would have otherwise. A directory that is still there afterwards
    is logged as an error with the first entry that could not be removed: what is left of it can hold the history
    of the session's workspace, and the session token where the token file is among what is left.
    """
    failures: list[tuple[str, BaseException]] = []

    def note(_function: Callable[..., object], path: str, failure: BaseException) -> None:
        failures.append((path, failure))

    try:
        token_file.unlink(missing_ok=True)
    except OSError as failure:
        failures.append((os.fspath(token_file), failure))
    shutil.rmtree(root, onexc=note)
    if root.exists():
        _logger.error(
            "the mirror's directory %s was not removed: %s (the first of %d failures)",
            root,
            next((f'{path}: {failure}' for path, failure in failures), None),
            len(failures),
        )


@contextlib.contextmanager
def _mirror(sheaf_url: str, session_token: str) -> Iterator[bare.BareRepo]:
    """The bare mirror of the Analysis repository over the Sheaf service, at a host-only path.

    The token file the mirror and its hook present is written beside the mirror, owner-readable
    only, and removed with the mirror on exit; the root is a fresh private directory the guest is
    never bound to. Exiting closes the store's channel, so a caller closes whatever still serves
    the mirror before leaving the block. A root that the exit could not remove is logged as an error.
    """
    root = pathlib.Path(tempfile.mkdtemp(prefix='themis-mirror-'))
    token_file = root / _TOKEN_FILE
    try:
        remote_mod.write_credentials(
            token_file,
            remote_mod.Credentials(
                session_token=session_token, bearer=None, calling_as=sandbox_options_pb2.CALLING_AS_WORKER_SESSION
            ),
        )
        with remote_mod.RemoteStore(sheaf_url, token_file, repo=_REPOSITORY) as remote:
            yield bare.BareRepo(remote, root / 'mirror.git')
    finally:
        _remove_mirror(root, token_file)


def _is_verdict(exc: Exception) -> bool:
    """Whether a restore error is the repository's verdict a respawn would meet again, rather than a fault it might not.

    A verdict: the Sheaf service refusing the session token; a ref document that is corrupt or names a pack
    that is gone. A fault: the service out of reach or out of time, or a token file this worker wrote and
    cannot read back — the next spawn writes its own.
    """
    if isinstance(exc, sheaf.ServiceFault):
        return exc.code in _TOKEN_REFUSED
    if isinstance(exc, sheaf.CredentialsUnusable):
        return False
    return isinstance(exc, sheaf.SheafError)


async def _files_or_fail_item(
    start: Callable[[], session_files.SessionFiles], work_queue: work_queue_mod.WorkQueue, work_id: str
) -> session_files.SessionFiles | session_files.Verdict:
    """Decide what the execution's guest can read of the dataset; on a verdict, ack + stop the work item instead.

    The steps run before the ack, so a fault propagates and leaves the item for a fresh spawn, as a fault at restore
    does (`_restore_or_fail_item`).

    Args:
        start: `session_files.files_at_start`, bound to its collaborators. Blocking, so it runs on a thread.
        work_queue: Where the item is acked and stopped.
        work_id: The claimed work item.

    Returns:
        The session's file map with the gate in front of its launches, or the verdict the item was ended on.

    Raises:
        TimeoutError: If the start ran past `session_files.START_TIMEOUT_S`. Its thread ends when the request it
            waits on does, at that request's own bound.
        Exception: Any other failure of the start that is not a verdict.
    """
    try:
        return await asyncio.wait_for(asyncio.to_thread(start), session_files.START_TIMEOUT_S)
    except session_files.StartVerdictError as exc:
        _logger.error('the start ended on a verdict; acking and stopping the work item %s: %s', work_id, exc)
        await _fail_item(work_queue, work_id)
        return exc.verdict


async def _restore_or_fail_item(
    workspace_sync: sync_mod.WorkspaceSync,
    work_queue: work_queue_mod.WorkQueue,
    work_id: str,
    ending: _ServingEnd,
    channel_process: _ServingFileChannel,
) -> bool:
    """Restore ``/workspace``, then ack the work item; on a verdict, ack + stop it instead.

    The ack is deferred until restore proves: acking moves the item out of the dispatcher's reclaimable set
    (``reclaim_older_than_ms``), so a session outliving that window is not reclaimed and re-dispatched
    mid-flight, while a spawn that dies before restore stays unacked and correctly re-surfaces. A verdict
    (`_is_verdict`) is terminal: a respawn would hit the same failure, so the item is acked to stop
    reclaim and stopped to end it, rather than left to loop. Anything else — a guest git failure, a local disk
    write, the service out of reach — is not terminal: it propagates, leaving the item unacked so reclaim
    retries it on a fresh spawn, which can clear a node-local fault or outlive an outage.

    Returns:
        Whether restore succeeded and the caller should serve the session.

    Raises:
        Exception: Any restore error that is not a verdict — propagated uncaught so the unacked item
            reclaims onto a fresh spawn. And what `_ack_to_serve` raises where something has asked for the end.
    """
    try:
        await workspace_sync.restore()
    except Exception as exc:
        if not _is_verdict(exc):
            raise
        _logger.exception('restore failed; acking and stopping the work item %s', work_id)
        await _fail_item(work_queue, work_id)
        return False
    _logger.info('restored /workspace; acking work item %s', work_id)
    await _ack_to_serve(work_queue, work_id, ending, channel_process)
    return True


@contextlib.contextmanager
def _refusing_to_serve(self_test: str) -> Iterator[None]:
    """Turn what stops one of postern's self-tests in the block into the worker's exit, which names ``self_test``.

    Raises:
        SystemExit: If the self-test's answer is that the sandbox does not launch here as it has to, or if a fault
            of the host or of this process stops the self-test before its answer. The message says which.
    """
    try:
        yield
    except (postern.IsolationError, RuntimeError) as exc:
        raise SystemExit(f'{self_test} failed, refusing to serve: {exc}') from exc
    except OSError as exc:
        # An exit prints its message alone, so the traceback that locates the fault goes to the log.
        _logger.exception('%s did not complete', self_test)
        raise SystemExit(f'{self_test} did not complete, refusing to serve: {type(exc).__name__}: {exc}') from exc


def _verify_isolation(profile: postern.SandboxProfile) -> None:
    """The boot gate: run postern's isolation self-test under ``profile``, and return only if it passes.

    The self-test's sandbox has no port forward, so its one launch opens no port in its guest and hands no listener
    over. The sandbox with the file channel's forward has a self-test of its own once the file channel's process
    serves (`_verify_port_forward`).

    Building the sandbox and its one launch are one step of the session's trace, and the step's span carries the
    type of what stopped it.

    Args:
        profile: The profile the worker serves with.

    Raises:
        SystemExit: If postern rejects the profile, if isolation is not enforced here, or if a fault of the host or
            of this process stops the self-test before its answer. The message says which.
    """
    sandbox: postern.Sandbox | None = None
    try:
        with _refusing_to_serve('isolation self-test'), tool_tracing.step('sandbox.self_test'):
            sandbox = postern.Sandbox(profile)
            sandbox.verify(timeout=_SELF_TEST_TIMEOUT_S)
    except ValueError as exc:
        # Only building the sandbox checks the profile: the same type out of the launch is a defect.
        if sandbox is not None:
            raise
        raise SystemExit(f'invalid sandbox profile, refusing to serve: {exc}') from exc


def _verify_port_forward(forwarded: postern.Sandbox) -> None:
    """Run postern's self-test of the sandbox that has the file channel's port, and return only if it passes.

    With a forward, the self-test also holds the program that opens a launch's port to postern's own version, and
    its one launch hands a listener over at the control socket like any other. So this runs once the file channel's
    process listens there. The launch is given no token: the process serves it and records no span for it.

    The self-test is one step of the session's trace, and the step's span carries the type of what stopped it.

    Args:
        forwarded: The sandbox the agent's commands run in, built with the file channel's port forward.

    Raises:
        SystemExit: If the self-test does not pass, or if a fault of the host or of this process stops it before
            its answer, a control socket that takes no connection among them. The message says which.
    """
    with _refusing_to_serve(PORT_FORWARD_SELF_TEST), tool_tracing.step('sandbox.self_test_port_forward'):
        forwarded.verify(timeout=_SELF_TEST_TIMEOUT_S)


class FileChannelStopError(Exception):
    """The file channel's process did not end with status 0 when the execution stopped it.

    Attributes:
        status: What the process was reaped with: its exit status, or the negative of the number of the signal
            that ended it, which is that of the kill where it outlasted the wait for its exit. A status that the
            supervisor could not read (`channel_supervisor.StatusUnknown`) is none that shows a clean stop.
    """

    def __init__(self, status: int | channel_supervisor.StatusUnknown) -> None:
        ended = channel_supervisor.how_it_ended(status)
        super().__init__(f"the file channel's process did not stop cleanly: it {ended}")
        self.status = status


class _FileChannelWatch:
    """What the exit of the file channel's process does to the execution while nothing has asked for it.

    The supervisor reports such an exit on a thread of its own (`channel_supervisor.FileChannelProcess`), and
    `died` records the report and hands it to the event loop. On the loop, the report asks for the end of the
    serving, as SIGTERM does (`_ServingEnd`): that lets the SDK stop the work item it holds and lets the teardown
    run, where an exit from that thread would skip both. A report that is acted on once the worker has begun to
    stop the process, or once the serving is ending on an earlier cause, is logged and ends nothing.

    Attributes:
        reported: The exit that the supervisor reported, whether or not it ended anything, or `None`. It is set
            on the supervisor's thread before the report goes to the loop, so a reap that has returned finds it.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop, ending: _ServingEnd) -> None:
        """Watch on `loop`, which runs the serving whose end `ending` holds."""
        self._loop = loop
        self._ending = ending
        self._stopping = False
        self._heeded = False
        self.reported: channel_supervisor.FileChannelDiedError | None = None

    def died(self, error: channel_supervisor.FileChannelDiedError) -> None:
        """Record the process's exit and hand it to the event loop. Called on the supervisor's thread, at most once.

        The call can come at any moment from the spawn until the reap has returned, a stop that was asked meanwhile
        included. So it uses the loop alone, which is there before the spawn and outlasts the reap, and it leaves
        the reap to the task that serves.
        """
        self.reported = error
        self._loop.call_soon_threadsafe(self.heed)

    def stopping(self) -> None:
        """From here on the worker stops the process itself, and its exit ends nothing."""
        self._stopping = True

    def heed(self) -> None:
        """Act on a report that nothing has acted on yet. Called on the event loop.

        The loop calls it for each report. The worker calls it where it has to know of an exit before it goes on:
        a report is recorded on the supervisor's thread at once, and the loop's own call comes at its next turn.
        """
        if self.reported is None or self._heeded:
            return
        self._heeded = True
        if self._stopping:
            _logger.error('%s; the execution was ending already', self.reported)
        else:
            self._ending.ask(self.reported)


class _ServingFileChannel:
    """The file channel's process of one execution from the moment it serves: its stop and its reap."""

    def __init__(self, process: channel_supervisor.FileChannelProcess, watch: _FileChannelWatch) -> None:
        self._process = process
        self._watch = watch
        self._status: int | channel_supervisor.StatusUnknown | None = None

    def heed(self) -> None:
        """Have an exit of the process that was reported, and not acted on yet, ask for the serving's end now."""
        self._watch.heed()

    def stop(self) -> None:
        """Ask the process to stop, without waiting for it. A launch with its port then fails or is cut short."""
        self._watch.stopping()
        self._process.stop()

    def reap(self) -> int | channel_supervisor.StatusUnknown:
        """Ask the process to stop if nothing has, and wait for its exit, which the supervisor bounds by a kill.

        Blocking, for up to `channel_supervisor.STOP_WITHIN_S` and the kill after it. A second call waits for
        nothing and logs nothing.

        Returns:
            The process's exit status, or the negative of the number of the signal that ended it, or
            `channel_supervisor.StatusUnknown` where the supervisor could not read it. A status that is not 0
            is logged as an error here, unless the supervisor reported the exit as one that nothing had asked
            for: the report is logged where the event loop is told of it.
        """
        if self._status is None:
            self._watch.stopping()
            self._status = self._process.reap()
            if self._status != 0 and self._watch.reported is None:
                _logger.error('%s', FileChannelStopError(self._status))
        return self._status


async def _started_file_channel(
    files: Mapping[str, object_storage.PinnedObject],
    control: pathlib.Path,
    watch: _FileChannelWatch,
    ending: _ServingEnd,
) -> _ServingFileChannel:
    """Start the file channel's process on a thread, and return once it serves.

    The start blocks for up to `channel_supervisor.READY_WITHIN_S`, and nothing reaches its thread. So the wait
    for it is inside a shielded scope, and a request for the serving's end that arrives meanwhile waits for the
    start. This then reaps what the start started, which nothing else holds, and raises that request's error.

    Args:
        files: The session's file map, which the process serves.
        control: The path the process binds its control socket at.
        watch: What an exit of the process is reported to while nothing has asked for it.
        ending: What asks for the end of the serving.

    Raises:
        channel_supervisor.FileChannelStartError: The process could not be spawned or did not come to serve.
        file_channel_process.MalformedFileMapError: `files` is too long for the line that carries it.
        ValueError: The worker's environment lacks a setting that the process's is built from.
        TerminatedError: SIGTERM asked for the end while the process started.
        channel_supervisor.FileChannelDiedError: The process exited before its start had returned.
    """
    start = functools.partial(
        channel_supervisor.FileChannelProcess.started,
        files,
        control,
        environment=channel_supervisor.environment(os.environ),
        died=watch.died,
    )
    starting = asyncio.ensure_future(asyncio.to_thread(start))
    with anyio.CancelScope(shield=True):
        await asyncio.wait([starting])
    channel = _ServingFileChannel(starting.result(), watch)
    if ending.cause is not None:
        channel.reap()
        ending.check()
    return channel


@contextlib.asynccontextmanager
async def _file_channel(
    files: Mapping[str, object_storage.PinnedObject], control: pathlib.Path, ending: _ServingEnd
) -> AsyncIterator[_ServingFileChannel]:
    """The file channel's process for the block: started and serving before it, stopped and reaped after it.

    The start is one step of the session's trace. An exit of the process while nothing has asked for it asks
    `ending` for the end of the serving (`_FileChannelWatch`), which the stretches of the block that it ends then
    leave as that exit's error (`_ServingEnd.cancellable`).

    Whatever the block raises leaves it as it is, and a process that then does not stop cleanly is only logged. A
    block that ends without an exception raises for such a process, after everything in the block has run.

    Args:
        files: The session's file map, which the process serves.
        control: The path the process binds its control socket at.
        ending: What asks for the end of the serving.

    Raises:
        channel_supervisor.FileChannelStartError: The process could not be spawned or did not come to serve.
        file_channel_process.MalformedFileMapError: `files` is too long for the line that carries it.
        TerminatedError: SIGTERM asked for the end while the process started.
        channel_supervisor.FileChannelDiedError: The process exited before its start had returned.
        FileChannelStopError: The block ended without an exception, and the process did not stop with status 0.
    """
    watch = _FileChannelWatch(asyncio.get_running_loop(), ending)
    with tool_tracing.step('sandbox.start_file_channel'), ending.cancellable():
        channel = await _started_file_channel(files, control, watch, ending)
    try:
        yield channel
    except BaseException:
        channel.reap()
        raise
    status = channel.reap()
    if status != 0:
        raise FileChannelStopError(status)


async def _serve(ending: _ServingEnd) -> None:
    settings = _settings()
    host_identity = _host_identity()
    if host_identity is not None and os.geteuid() != 0:
        # postern drops bwrap to the mapped uid only from root.
        raise SystemExit(f'{_HOST_UID_ENV} is set but the worker is not root')
    requests = file_tools.request_directory(host_identity)
    control_dir = _control_dir()
    control = control_dir / _CONTROL_SOCKET
    # For the start's checks, which make that many requests at once, and the one read of the proof. The files that
    # the guest reads go through the storage client of the file channel's process.
    reads = object_storage.as_instance_account(connections=file_checks.REQUESTS_AT_ONCE)
    with contextlib.ExitStack() as cleanup:
        # Run last to first once the sandboxes are closed and the file channel's process is reaped, which unlinks
        # its control socket as it stops. Each runs whether or not the one before it raised.
        cleanup.callback(shutil.rmtree, requests, ignore_errors=True)
        cleanup.callback(shutil.rmtree, control_dir, ignore_errors=True)
        cleanup.callback(reads.close)
        # The session's id is the dispatcher's to hand over, so the span that carries it opens before the first step.
        with tool_tracing.session(settings.session_id) as span:
            _verify_isolation(_build_profile(host_identity, requests))
            _logger.info('isolation verified; serving session %s (work %s)', settings.session_id, settings.work_id)

            # The start's two calls wait for their connection, which comes at one of the channel's attempts to connect.
            reconnecting = connection_wait.reconnecting_within(session_files.RECONNECT_WAIT_S)
            # The session check before a launch runs on the launch's thread, so these are synchronous channels too.
            auth_sync = grpc.secure_channel(
                _grpc_target(settings.auth_url), id_token.channel_credentials(settings.auth_url), options=reconnecting
            )
            # One channel for the start's own call and the hatch's forwarder: who is calling is each call's metadata.
            sample_metadata_sync = grpc.secure_channel(
                _grpc_target(settings.sample_metadata_url),
                id_token.channel_credentials(settings.sample_metadata_url),
                options=reconnecting,
            )
            try:
                async with anthropic.AsyncAnthropic(
                    auth_token=settings.environment_key,
                    default_headers={'anthropic-beta': environments.MANAGED_AGENTS_BETA},
                    # Outermost first: a connection of the event stream is the parent of its request.
                    middleware=[event_stream_tracing.TracedEventStream(), api_tracing.traced_request],
                ) as client:
                    work_queue = work_queue_mod.AnthropicWorkQueue(client, environment_id=settings.environment_id)
                    start = functools.partial(
                        session_files.files_at_start,
                        resolver=session_scope.SessionResolver(auth_sync, settings.session_token),
                        locations=session_files.FamilyFileLocations(sample_metadata_sync, settings.session_token),
                        template=settings.storage_template,
                        reads=reads,
                        resources_bucket=settings.resources_bucket,
                    )
                    with ending.cancellable():
                        served = await _files_or_fail_item(start, work_queue, settings.work_id)
                    if isinstance(served, session_files.Verdict):
                        span_failure.mark_failed(span, served.value)
                        return
                    async with _file_channel(served.files, control, ending) as channel_process:
                        await _serve_session(
                            settings,
                            client,
                            work_queue,
                            span,
                            served,
                            reads,
                            host_identity,
                            requests,
                            control,
                            sample_metadata_sync,
                            channel_process=channel_process,
                            ending=ending,
                        )
            finally:
                auth_sync.close()
                sample_metadata_sync.close()


async def _serve_session(
    settings: _Settings,
    client: anthropic.AsyncAnthropic,
    work_queue: work_queue_mod.WorkQueue,
    span: trace.Span,
    served: session_files.SessionFiles,
    reads: object_storage.CloudStorage,
    host_identity: tuple[int, int] | None,
    requests: pathlib.Path,
    control: pathlib.Path,
    sample_metadata_sync: grpc.Channel,
    *,
    channel_process: _ServingFileChannel,
    ending: _ServingEnd,
) -> None:
    """Prove the file channel, restore ``/workspace``, serve the session, and push what is left.

    The launches that run the agent's ``shell`` commands have the file channel's port, through which the guest
    reads the files of the session's map from the file channel's process. That sandbox passes postern's self-test
    and one of its launches proves the channel, both before the restore. Those launches and the file tools' pass
    the execution's gate first, where it has one. A file tool reaches nothing beyond ``/workspace``, so its launches
    have no hatch and no port. The worker's own git at restore and teardown launches without the channel: git reads
    none of the session's files, and without the port nothing a repository's hooks or config run can read one
    through it. Those launches need no gate either, so an auth outage or a revoked session does not cost the
    teardown push. Only the launches with the port pay for it: postern holds a guest and opens the port for a launch
    of the one sandbox that was built with the forward.

    The file channel's process is asked to stop as soon as the session's loop has ended, since the teardown's
    launches have no port of it, and its exit is waited for once the teardown has run, before anything a launch
    used is closed.

    Everything up to the end of the session's loop is one stretch that a request for the serving's end cancels
    (`_ServingEnd.cancellable`). The stop of the process, the push and what follows them run once that stretch is
    left, so no cancellation reaches them.

    Args:
        settings: The execution's settings.
        client: The Anthropic client the session loop runs over.
        work_queue: Where the work item is acked, or stopped on a verdict at restore.
        span: The session's span, marked failed when the restore ends on a verdict.
        served: The session's file map, and the gate in front of each launch that serves the agent.
        reads: Reads the bytes of the proof's one read from storage.
        host_identity: The ``(uid, gid)`` bwrap runs as.
        requests: The file tools' request directory.
        control: The path of the control socket of the file channel's port forward, where `channel_process`
            listens.
        sample_metadata_sync: The caller's channel to the sample metadata service, which the hatch forwards over
            and the caller closes.
        channel_process: The file channel's process, which serves the files of `served` and which the caller
            reaps if this has not.
        ending: What asks for the end of the serving.

    Raises:
        Exception: Any fault before the ack, the self-test of the forwarded sandbox and the proof of the file
            channel among them, which leaves the work item for a fresh spawn.
        TerminatedError: SIGTERM asked for the end of the serving.
        channel_supervisor.FileChannelDiedError: The exit of the file channel's process did.
    """
    session_id, work_id, gate = settings.session_id, settings.work_id, served.gate
    profile = _build_profile(host_identity, requests)
    file_tool_profile = _build_profile(host_identity, requests, ripgrep_config=_GUEST_GREP_TOOL_RIPGREP_CONFIG)
    hello_credentials = id_token.channel_credentials(settings.hello_url)
    evidence_credentials = id_token.channel_credentials(settings.evidence_url)
    # The hatch runs a synchronous grpc.server, so its forwarders dial over synchronous channels, as does the
    # mirror's store.
    hello_sync = grpc.secure_channel(_grpc_target(settings.hello_url), hello_credentials)
    evidence_sync = grpc.secure_channel(_grpc_target(settings.evidence_url), evidence_credentials)
    socket_dir = _socket_dir(host_identity)
    hatch = hatch_mod.build_hatch(
        hello_channel=hello_sync,
        evidence_channel=evidence_sync,
        sample_metadata_channel=sample_metadata_sync,
        session_token=settings.session_token,
        socket_path=socket_dir / 'hatch.sock',
    )
    # The mirror is the one host-side git, at a path the guest never sees.
    with _mirror(settings.sheaf_url, settings.session_token) as mirror:
        hatches = git_hatches.GitHatches(mirror, protection=git_hatches.PROTECTION, socket_dir=socket_dir)
        service_hatches = [hatch, *hatches.hatches]
        forwarded = postern.Sandbox(profile, hatch=service_hatches, forwards=[channel_sandbox.port_forward(control)])
        sandbox = channel_sandbox.ChannelSandbox(forwarded)
        # No hatch and no port: a file tool reaches nothing beyond /workspace.
        file_sandbox = postern.Sandbox(file_tool_profile)
        # The hatches of the agent's sandbox, without the file channel's port.
        git_sandbox = postern.Sandbox(_build_profile(host_identity, requests), hatch=service_hatches)
        guest, file_guest = _guest(sandbox, gate), _guest(file_sandbox, gate)
        fetch_url, push_url = hatches.guest_urls(profile)
        repository = guest_git.GuestGit(
            git_sandbox,
            hatches,
            fetch_url=fetch_url,
            push_url=push_url,
            hydrate_timeout=_HYDRATE_TIMEOUT_S,
            teardown_timeout=_TEARDOWN_TIMEOUT_S,
        )
        workspace_sync = sync_mod.WorkspaceSync(
            workspace=sandbox.workspace, repository=repository, guest_owner=host_identity
        )
        loop_began = False
        try:
            try:
                with ending.cancellable():
                    await asyncio.to_thread(_verify_port_forward, forwarded)
                    # From the sandbox itself: the session was resolved a moment ago, and the proof is the worker's own.
                    await asyncio.to_thread(channel_proof.prove, sandbox, _GUEST_SHELL, served.files, reads)
                    if not await _restore_or_fail_item(workspace_sync, work_queue, work_id, ending, channel_process):
                        span_failure.mark_failed(span, _RESTORE_REFUSED)
                        return
                    shell = tool_mod.make_shell(guest, _GUEST_SHELL)
                    runner = file_tools.GuestRunner(file_guest, requests, _GUEST_FILE_TOOL, tool_mod.SHELL_TIMEOUT_S)
                    # No check for a request to end lies between the acknowledgement and the SDK's loop, which
                    # stops the acknowledged item when such a request cancels it.
                    loop_began = True
                    await _session_loop(client, sandbox.workspace, shell, runner, host_identity)
            except BaseException:
                if loop_began:
                    # As below: the stop is asked before the push on every way out of the session's loop.
                    channel_process.stop()
                    # The session loop failing is no reason to lose what the agent committed: push, then
                    # re-raise.
                    try:
                        await workspace_sync.teardown(session_id)
                    except Exception:
                        _logger.exception('teardown after a failed session loop failed too')
                raise
            # No launch with the file channel's port follows: the teardown launches in the sandbox without it.
            channel_process.stop()
            await workspace_sync.teardown(session_id)
            _logger.info('session %s complete; branches pushed', session_id)
        finally:
            channel_process.reap()
            hatch.close()
            hatches.close()
            hello_sync.close()
            evidence_sync.close()
            sandbox.close()
            file_sandbox.close()
            git_sandbox.close()
            shutil.rmtree(socket_dir, ignore_errors=True)


async def _session_loop(
    client: anthropic.AsyncAnthropic,
    workdir: pathlib.Path,
    shell: tools.BetaAsyncFunctionTool,
    runner: file_tools.GuestRunner,
    host_identity: tuple[int, int] | None,
) -> None:
    """Serve the claimed session with the SDK's loop, until the session ends or the loop is cancelled."""
    # The SDK asks for the tools once it has retrieved the session and downloaded its skills, and attaches to the
    # event stream after that.
    with tool_tracing.until_called('sandbox.sdk_start') as sdk_started:

        def tools_for(ctx: agent_toolset.AgentToolContext) -> Sequence[environments.BetaAnyRunnableTool]:
            sdk_started()
            return _tools_for_session(ctx, shell, runner, host_identity)

        worker = environments.EnvironmentWorker(
            client,
            tools=tools_for,
            workdir=workdir,
            # Off, so no store is downloaded: `_tools_for_session` refuses a session that has one.
            memory_sync_interval=None,
        )
        await worker.handle_item()


async def _serve_until_terminated() -> None:
    """Run `_serve`, turning SIGTERM into a request for the serving's end so the teardown push gets its chance.

    Cloud Run delivers SIGTERM on the task timeout and on cancellation, then SIGKILL after a short
    grace period; left as the default, the process dies with the agent's unpushed commits. The handler asks
    `_ServingEnd` for the end instead, which cancels the stretch of the serving that is under way and leaves the
    teardown to run. Best-effort: the cancellation is delivered only once the in-flight tool call returns, and
    the push then has to fit in what remains of the grace period.

    Raises:
        TerminatedError: SIGTERM arrived and no exit of the file channel's process had asked for the end before
            it, whether it cancelled anything or arrived during the teardown.
    """
    loop = asyncio.get_running_loop()
    ending = _ServingEnd()
    loop.add_signal_handler(signal.SIGTERM, ending.ask, signal.SIGTERM)
    try:
        await _serve(ending)
        ending.check()
    finally:
        loop.remove_signal_handler(signal.SIGTERM)


def main() -> None:
    logging.basicConfig(level=os.environ.get('THEMIS_LOG', 'INFO'))
    # A Job sets none of the markers the GCP detector reads to recognise Cloud Run, so it would probe as GCE instead.
    tracing.install_from_env(service_name.SERVICE_NAME, detectors=())
    try:
        asyncio.run(_serve_until_terminated())
    except TerminatedError as terminated:
        raise SystemExit(str(terminated)) from None
    except channel_supervisor.FileChannelDiedError as died:
        raise SystemExit(f'{died}; the execution was ended') from None
    except FileChannelStopError as unclean:
        raise SystemExit(str(unclean)) from None


if __name__ == '__main__':
    main()
