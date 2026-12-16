"""Worker entrypoint: verify isolation, restore /workspace, take the lease, host the harness, end the execution.

One trusted process for each execution of the sandbox job (sandbox-worker.md). The dispatcher starts an execution
with the session's id and its token (``THEMIS_SESSION_ID``, ``THEMIS_SESSION_TOKEN``), and Cloud Run names the
execution (``CLOUD_RUN_EXECUTION``). The deploy supplies the rest (`settings_from_env`): the service URLs, the template
that names a Project's dataset storage, the resources bucket, the region, the federation rule for model requests,
the fraction of executions traced, the harness's root file system and its manifest, the skills directory, and the
host users that the agent's guests and the harness run as. The worker:

1. ``Sandbox.verify()``, a fail-closed boot gate: refuse to serve unless isolation is enforced here (empty netns,
   userns created, non-root guest, seccomp/arch covered). Off-platform (no bubblewrap) this raises, so the worker
   never runs model code unsandboxed. The gate's sandbox has no port forward: the first launch that opens the file
   channel's port in a guest is the self-test of step 3.
2. Resolve the session with the auth service and decide what its guest can read (``session_files``): where the
   session's data scope lists a family, ask the sample metadata service which files the session may read, check
   each one against the storage of the session's Project, and enter it in the session's file map at the generation
   storage holds of its object. Every session's map also holds the reference data, under names outside ``/data``
   (``reference_data``), whatever the data scope lists.
3. Start the file channel's process (``channel_supervisor``), which serves the map's files to the guest
   (``file_channel_process``, ``file_channel``): the worker serves no file itself. The process is given the map,
   the path of its control socket and an environment that holds none of the credentials in the worker's, and it
   runs as the worker's uid. Its port is forwarded into the launches that run the agent's commands
   (``channel_sandbox``). Once the process serves, postern's self-test of that sandbox checks the program that
   opens the port, and one launch reads a file through the whole path (``channel_proof``).
4. Restore ``/workspace``: a guest-side ``git clone`` of the Analysis repository over the hatch, fail-closed. The
   repository is reached through the Sheaf service, which scopes every call by the session token the worker
   presents, and the worker holds no bucket credential for it.
5. Take the writer lease from the session store (``lease``), as this execution and for the storage format of the
   image's harness (``harness_manifest``), and renew it from then on. A lease that is held elsewhere, a session
   without work and a refused storage format each end the execution here, cleanly and without a harness.
6. Launch the harness (``harness_launch``) in a sandbox of its own, with its hatch (``harness_hatch``) and the
   model exit (``model_exit``) as its two exits. The harness runs the agent loop. Each tool call it forwards is
   one guest launch (``tool_calls``): ``shell`` in the sandbox with the hatches and the file channel's port, the
   file tools in one with neither. With a dataset's files in the map, each of these launches first passes
   ``launch_gate``. Every launch that serves the agent binds the image's skills read-only at ``/skills``.
7. End the execution (``execution``). In good order the harness reports that nothing is left to run, and the
   worker pushes the workspace, has the lease released, stops the harness and the file channel's process, and
   exits. On an early end it cancels the open tool calls, stops the harness, asks the file channel's process to
   stop, and pushes without a release.

A step of 1 to 6 that fails is a failed start. The worker records its reason with the session store, where the web
tier reads it (`_recording_a_failed_start`), and exits. Nothing is pushed then, because no tool has run.

The file channel's process and the harness are watched from their start to their stop (`_FileChannelWatch`,
`_HostedHarness`). If either exits while nothing asked it to, the worker ends the execution: it cancels the
serving, as SIGTERM does, which lets step 7 run, and it exits non-zero. The worker never ends itself from the
thread that learns of an exit. The worker's exit is that of whichever cause asks first (`execution.Ending`).

The session token reaches the mirror's pre-receive hook by a file under the mirror's host-only root (`_mirror`), named
by path in the sync state the hook reads; the git processes that read guest bytes — the hatches' `upload-pack` and
`receive-pack`, the hook — run with a scrubbed environment, and the guest is bound to neither the mirror root nor the
worker's environment.

Host uid mapping. With ``THEMIS_SANDBOX_HOST_UID`` set the worker (root in its container) runs bwrap as that uid,
so every file the guest creates is owned by a uid that owns nothing else on the host, and a host-side ``git`` in
``/workspace`` fails git's ownership check. The harness's sandbox runs as a second such uid
(``THEMIS_HARNESS_HOST_UID``). The deploy has to make every bind source reachable by the uid that binds it: the
guest rootfs, the skills and ``/workspace`` for the guests, the harness's root file system for the harness. The
hatch sockets and the file tools' requests are bound from directories the worker opens to that uid for traversal.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime
import functools
import logging
import os
import pathlib
import re
import shutil
import signal
import tempfile
import time
import urllib.parse
from collections.abc import AsyncIterator, Callable, Iterator, Mapping

import anyio
import grpc
import postern
from anthropic.lib import credentials as anthropic_credentials
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.proto.resource.v1 import resource_pb2
from opentelemetry.sdk import metrics as sdk_metrics
from opentelemetry.sdk.metrics import export as metrics_export
from postern import grpc as postern_grpc

from themis import sheaf
from themis.clients import anthropic_wif, id_token
from themis.clients.sheaf import store as remote_mod
from themis.rpc import sandbox_options_pb2
from themis.services.sandbox_worker import (
    channel_proof,
    channel_sandbox,
    channel_supervisor,
    connection_wait,
    dataset_storage,
    execution,
    file_checks,
    file_tools,
    git_hatches,
    guest_git,
    guest_launch,
    harness_hatch,
    harness_launch,
    harness_manifest,
    lease,
    model_exit,
    object_storage,
    service_name,
    session_files,
    session_scope,
    span_failure,
    survived_failures,
    telemetry_relay,
    tool_calls,
    tool_tracing,
)
from themis.services.sandbox_worker import hatch as hatch_mod
from themis.services.sandbox_worker import sync as sync_mod
from themis.sheaf.wire import bare
from themis.telemetry import metrics as telemetry_metrics
from themis.telemetry import names, request_tokens, telemetry_api, tracing

# The guest rootfs the Dockerfile assembles; postern binds it read-only as the guest's system dirs.
_GUEST_ROOTFS = '/opt/guest-root'
# postern binds the rootfs's /usr, /lib and /bin but not its /etc, so the guest's system gitconfig — the ext::
# allowance and the agent's identity — is bound on its own.
_GUEST_GITCONFIG = '/etc/gitconfig'
# Where Debian's update-alternatives keeps the links some of the rootfs's commands resolve through:
# /usr/bin/awk -> /etc/alternatives/awk -> /usr/bin/gawk. Without it those commands dangle in the guest.
_GUEST_ALTERNATIVES = '/etc/alternatives'
_WORKSPACE_ROOT = '/workspace'
# Where a launch that serves the agent shows the image's skills: outside the workspace, so that nothing of them
# lies in the Analysis's repository. The file tools read there as well (`_GUEST_FILE_TOOL`).
GUEST_SKILLS = '/skills'
# The file-tool entry point the guest stage lands, run by path under -I so nothing in /workspace is on its import path.
_GUEST_FILE_TOOL = (
    'python3',
    '-I',
    '/usr/local/lib/python3.13/site-packages/themis/agent/file_tool.py',
    '--read-only-root',
    GUEST_SKILLS,
)
# The shim each `shell` call runs its command through, landed and run the same way.
_GUEST_SHELL = ('python3', '-I', '/usr/local/lib/python3.13/site-packages/themis/agent/shell.py')
# Per-command bounds on the worker's own guest git, which runs outside any tool call; local mirror to local tree
# over a socket, a clone is disk-bound. A push's wall time includes the hook's pack upload, so the pushes at the
# end of a run get their own.
#
# Each step of the start has a bound, and the bounds cap each step and not the start as a whole. A launch has two:
# the one the worker gives its program, and postern's own for its start, which waits for bubblewrap's report of the
# guest for at most 30 s and, with a forwarded port, for the port's opening and for its hand-over for at most 10 s
# each. A start that outlasts the session store's start allowance gets a second execution beside it, and the two
# meet at the lease.
_HYDRATE_TIMEOUT_S = 120
_TEARDOWN_TIMEOUT_S = 600
# postern's deadline for each program its self-test of a sandbox runs.
_SELF_TEST_TIMEOUT_S = 30
# How long the launches of cancelled tool calls may take to exit at the end of an execution, before the worker
# goes on to its push without them.
_CALLS_CLOSED_WITHIN_S = 15.0
# How long the harness may take to close after SIGTERM before it is killed, at an early end. Cloud Run kills the
# container ten seconds after its own SIGTERM, and the last push shares those seconds.
_HARNESS_STOP_GRACE_S = 3.0
# How long the harness may take to exit by itself once it was told that the lease is released.
_HARNESS_EXIT_WITHIN_S = 15.0
# How long the harness's output may take to end once the harness has exited, before the worker goes on without the
# reason that its last line may state.
_HARNESS_OUTPUT_ENDS_WITHIN_S = 5.0
# How long the last exports of the harness's telemetry and of the token counter may take.
_TELEMETRY_CLOSE_WITHIN_S = 5.0
_METRIC_EXPORT_INTERVAL = datetime.timedelta(seconds=60)
_METRIC_EXPORT_TIMEOUT = datetime.timedelta(seconds=30)
# How the worker's exit names the self-test of the sandbox that has the file channel's port. The page for a failed
# execution quotes it (`infra/themis_infra/sandbox.py`).
PORT_FORWARD_SELF_TEST = "self-test of the file channel's port forward"
# What the dispatcher hands an execution, and the name Cloud Run gives it, which is the holder of its lease.
SESSION_ID_ENV = 'THEMIS_SESSION_ID'
SESSION_TOKEN_ENV = 'THEMIS_SESSION_TOKEN'  # noqa: S105 — the variable's name, not a token
EXECUTION_ENV = 'CLOUD_RUN_EXECUTION'
_HOST_UID_ENV = 'THEMIS_SANDBOX_HOST_UID'
_HOST_GID_ENV = 'THEMIS_SANDBOX_HOST_GID'
# The host user the harness's sandbox runs as, which is not the agent guests'.
HARNESS_HOST_UID_ENV = 'THEMIS_HARNESS_HOST_UID'
HARNESS_HOST_GID_ENV = 'THEMIS_HARNESS_HOST_GID'
# The four settings the sandbox job hands the worker for a session's files, under the names the deployment's
# program gives them (`infra/tests/test_sandbox_job.py` holds the two to each other).
AUTH_URL_ENV = 'THEMIS_AUTH_URL'
SAMPLE_METADATA_URL_ENV = 'THEMIS_SAMPLE_METADATA_URL'
DATASET_STORAGE_TEMPLATE_ENV = 'THEMIS_DATASET_STORAGE_TEMPLATE'
RESOURCES_BUCKET_ENV = 'THEMIS_RESOURCES_BUCKET'
# What the job image and the deploy hand the worker for the harness: the session store, the harness's root file
# system and its manifest, the directory of the agent's skills, and the region the job's metrics are written under.
SESSION_STORE_URL_ENV = 'THEMIS_SESSION_STORE_URL'
HARNESS_ROOTFS_ENV = 'THEMIS_HARNESS_ROOTFS'
HARNESS_MANIFEST_ENV = 'THEMIS_HARNESS_MANIFEST'
SKILLS_DIR_ENV = 'THEMIS_SKILLS_DIR'
LOCATION_ENV = 'THEMIS_SANDBOX_LOCATION'
# The federation rule under which the job's account gets the access token for model requests
# (`themis.clients.anthropic_wif`). Plain ids, and no credential. The start checks them (`_check_model_access`).
FEDERATION_RULE_ID_ENV = 'ANTHROPIC_FEDERATION_RULE_ID'
ORGANIZATION_ID_ENV = 'ANTHROPIC_ORGANIZATION_ID'
SERVICE_ACCOUNT_ID_ENV = 'ANTHROPIC_SERVICE_ACCOUNT_ID'
WORKSPACE_ID_ENV = 'ANTHROPIC_WORKSPACE_ID'
# A session id names the stranded refs of its execution, so it has to be a component of a ref's name.
_SESSION_ID = re.compile(r'^[A-Za-z0-9_-]+$')
# Python adds a per-user site directory to every interpreter's path and runs the `.pth` files in it. The guest has
# no HOME and no passwd entry, so that directory is `~/.local/...` taken relative to the working directory: a file
# the agent wrote in /workspace would run at the start of every later launch, before the program the worker
# launched. This turns the per-user site directory off for every interpreter in the guest.
_GUEST_PYTHON_ENV = {'PYTHONNOUSERSITE': '1'}
# ripgrep reads the arguments in the file RIPGREP_CONFIG_PATH names before its own, and by itself passes over hidden
# files and the files git ignores. The guest stage lands two such files. The first makes ripgrep read both kinds of
# file, for the agent's own `rg`. The Anthropic SDK's `grep` file tool searches with `rg` when the PATH holds one and
# hands the output to the model, so the second adds what that search needs: `$` matching before a carriage return, an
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
# The session span's error type when the repository's verdict ends the start.
_RESTORE_REFUSED = 'restore_refused'
# The control socket of the model exit's port forward, in a directory of its own.
_MODEL_EXIT_CONTROL_SOCKET = 'model-exit-control.sock'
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


def _identity(uid_env: str, gid_env: str) -> tuple[int, int] | None:
    """A ``(uid, gid)`` bwrap runs as, from the two variables; ``None`` leaves it at the worker's own.

    Raises:
        SystemExit: If one of the pair is set without the other, or either is not an integer.
    """
    uid, gid = os.environ.get(uid_env), os.environ.get(gid_env)
    if uid is None and gid is None:
        return None
    if uid is None or gid is None:
        raise SystemExit(f'{uid_env} and {gid_env} are set together or not at all')
    try:
        return int(uid), int(gid)
    except ValueError as exc:
        raise SystemExit(f'{uid_env} and {gid_env} must be integers: {exc}') from exc


def _host_identities() -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
    """The host users of the agent's guests and of the harness, from the env; ``None`` for the worker's own.

    The two are set together, and they name different users: the kernel counts the limit on processes for each
    user across the whole job, so a harness under the guests' user would share its limit with a fork bomb.

    Raises:
        SystemExit: If a pair is malformed, if one identity is set without the other, if both name one uid, or
            if they are set and the worker is not root, from which alone postern drops bwrap to another uid.
    """
    guests = _identity(_HOST_UID_ENV, _HOST_GID_ENV)
    harness = _identity(HARNESS_HOST_UID_ENV, HARNESS_HOST_GID_ENV)
    if (guests is None) != (harness is None):
        raise SystemExit(f'{_HOST_UID_ENV} and {HARNESS_HOST_UID_ENV} are set together or not at all')
    if guests is not None and harness is not None:
        if guests[0] == harness[0]:
            raise SystemExit(f"{HARNESS_HOST_UID_ENV} is the agent guests' uid; the harness runs as a user of its own")
        if os.geteuid() != 0:
            raise SystemExit(f'{_HOST_UID_ENV} is set but the worker is not root')
    return guests, harness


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


def _directory(name: str) -> pathlib.Path:
    """The directory that the variable `name` names.

    Raises:
        SystemExit: If the variable is unset, or names no directory.
    """
    path = pathlib.Path(_require(name))
    if not path.is_dir():
        raise SystemExit(f'{name} names {path}, which is no directory')
    return path


def _harness_manifest() -> harness_manifest.HarnessManifest:
    """The manifest of the image's harness, from the file that the env names.

    Raises:
        SystemExit: If the variable is unset, or the file is missing or malformed.
    """
    try:
        return harness_manifest.read(pathlib.Path(_require(HARNESS_MANIFEST_ENV)))
    except harness_manifest.MalformedManifestError as exc:
        raise SystemExit(f'{HARNESS_MANIFEST_ENV}: {exc}') from exc


def _session_id() -> str:
    """The id of the session this execution serves, from the env.

    Raises:
        SystemExit: If it is unset, or cannot be a component of a ref's name.
    """
    session_id = _require(SESSION_ID_ENV)
    if not _SESSION_ID.match(session_id):
        raise SystemExit(f'{SESSION_ID_ENV} is no component of a ref name, which a session id has to be')
    return session_id


@dataclasses.dataclass(frozen=True)
class _Settings:
    """What the dispatcher, the platform, the image and the deploy hand one execution, read from the env once.

    The session token and the model ids stay out of the repr. The rest is plain configuration.
    """

    session_token: str = dataclasses.field(repr=False)
    session_id: str
    execution: str
    hello_url: str
    evidence_url: str
    sheaf_url: str
    auth_url: str
    sample_metadata_url: str
    session_store_url: str
    storage_template: dataset_storage.StorageTemplate
    resources_bucket: str
    location: str
    harness_rootfs: pathlib.Path
    harness: harness_manifest.HarnessManifest
    skills: pathlib.Path
    federation_rule_id: str
    organization_id: str
    service_account_id: str
    workspace_id: str
    trace_sample_ratio: str
    # The JSON list as the env states it, which the harness parses.
    agent_model_ids: str = dataclasses.field(repr=False)


def settings_from_env() -> _Settings:
    """Every setting the worker needs, whatever the session's data scope turns out to be.

    Raises:
        SystemExit: If one is unset, empty or malformed, or names a directory or a manifest that is not there.
    """
    return _Settings(
        session_token=_require(SESSION_TOKEN_ENV),
        session_id=_session_id(),
        execution=_require(EXECUTION_ENV),
        hello_url=_require('THEMIS_HELLO_URL'),
        evidence_url=_require('THEMIS_EVIDENCE_URL'),
        sheaf_url=_require('THEMIS_SHEAF_URL'),
        auth_url=_require(AUTH_URL_ENV),
        sample_metadata_url=_require(SAMPLE_METADATA_URL_ENV),
        session_store_url=_require(SESSION_STORE_URL_ENV),
        storage_template=_storage_template(),
        resources_bucket=_resources_bucket(),
        location=_require(LOCATION_ENV),
        harness_rootfs=_directory(HARNESS_ROOTFS_ENV),
        harness=_harness_manifest(),
        skills=_directory(SKILLS_DIR_ENV),
        federation_rule_id=_require(FEDERATION_RULE_ID_ENV),
        organization_id=_require(ORGANIZATION_ID_ENV),
        service_account_id=_require(SERVICE_ACCOUNT_ID_ENV),
        workspace_id=_require(WORKSPACE_ID_ENV),
        trace_sample_ratio=_require(tracing.SAMPLE_RATIO_VAR),
        agent_model_ids=_require(harness_launch.MODEL_IDS_ENV),
    )


def _check_model_access(settings: _Settings) -> None:
    """Hold the four ids of the federation to a deployment whose sandbox job is registered with Anthropic.

    A stack holds a placeholder for the job's federation rule and service account until an admin of the Anthropic
    organization has registered them. A run under it would take the lease and fail at every model request.

    Raises:
        session_files.StartVerdictError: An id is the placeholder.
    """
    stated = {
        FEDERATION_RULE_ID_ENV: settings.federation_rule_id,
        ORGANIZATION_ID_ENV: settings.organization_id,
        SERVICE_ACCOUNT_ID_ENV: settings.service_account_id,
        WORKSPACE_ID_ENV: settings.workspace_id,
    }
    unregistered = [name for name, value in stated.items() if value == anthropic_wif.UNREGISTERED_ID]
    if unregistered:
        raise session_files.StartVerdictError(
            session_files.Verdict.MODEL_ACCESS,
            'model access is not configured for this deployment, because the sandbox job is not registered with '
            f'Anthropic ({", ".join(unregistered)} still a placeholder)',
        )


def _build_profile(
    host_identity: tuple[int, int] | None,
    requests: pathlib.Path,
    *,
    skills: pathlib.Path | None = None,
    ripgrep_config: str = _GUEST_RIPGREP_CONFIG,
) -> postern.SandboxProfile:
    """The profile of a sandbox of the agent's guests.

    The guest rootfs, one writable /workspace, the host uid mapping, and read-only binds that are required, so
    that a launch fails rather than start without one: the rootfs's alternatives directory, the file tools'
    ``requests`` directory and, for a launch that serves the agent, the image's ``skills`` at `GUEST_SKILLS`. The
    worker's own git launches are built without the skills, which git reads none of. The guest's environment is
    postern's, with ``_GUEST_PYTHON_ENV`` beside it and ripgrep pointed at ``ripgrep_config``: the ``grep`` tool's
    config for the launches that serve the file tools, and the general one for every other launch.
    """
    uid, gid = host_identity if host_identity is not None else (None, None)
    required = [
        (_GUEST_ROOTFS + _GUEST_ALTERNATIVES, _GUEST_ALTERNATIVES),
        (str(requests), file_tools.GUEST_REQUESTS),
    ]
    if skills is not None:
        required.append((str(skills), GUEST_SKILLS))
    profile = postern.SandboxProfile(
        rootfs=pathlib.Path(_GUEST_ROOTFS),
        workspace=pathlib.Path(_WORKSPACE_ROOT),
        ro_binds=[(_GUEST_ROOTFS + _GUEST_GITCONFIG, _GUEST_GITCONFIG)],
        required_ro_binds=required,
        host_uid=uid,
        host_gid=gid,
    )
    profile.env.update(_GUEST_PYTHON_ENV)
    profile.env[_RIPGREP_CONFIG_ENV] = ripgrep_config
    return profile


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
    """Whether a restore error is the repository's verdict, which a fresh execution would meet again, and no fault.

    A verdict: the Sheaf service refusing the session token; a ref document that is corrupt or names a pack
    that is gone. A fault: the service out of reach or out of time, or a token file this worker wrote and
    cannot read back — the next execution writes its own.
    """
    if isinstance(exc, sheaf.ServiceFault):
        return exc.code in _TOKEN_REFUSED
    if isinstance(exc, sheaf.CredentialsUnusable):
        return False
    return isinstance(exc, sheaf.SheafError)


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
    serving, as SIGTERM does (`execution.Ending`): that lets the end of the execution run, where an exit from
    that thread would skip it. A report that is acted on once the worker has begun to
    stop the process, or once the serving is ending on an earlier cause, is logged and ends nothing.

    Attributes:
        reported: The exit that the supervisor reported, whether or not it ended anything, or `None`. It is set
            on the supervisor's thread before the report goes to the loop, so a reap that has returned finds it.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop, ending: execution.Ending) -> None:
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
    ending: execution.Ending,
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
        execution.TerminatedError: SIGTERM asked for the end while the process started.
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
    files: Mapping[str, object_storage.PinnedObject], control: pathlib.Path, ending: execution.Ending
) -> AsyncIterator[_ServingFileChannel]:
    """The file channel's process for the block: started and serving before it, stopped and reaped after it.

    The start is one step of the session's trace. An exit of the process while nothing has asked for it asks
    `ending` for the end of the serving (`_FileChannelWatch`), which the stretches of the block that it ends then
    leave as that exit's error (`execution.Ending.cancellable`).

    Whatever the block raises leaves it as it is, and a process that then does not stop cleanly is only logged. A
    block that ends without an exception raises for such a process, after everything in the block has run.

    Args:
        files: The session's file map, which the process serves.
        control: The path the process binds its control socket at.
        ending: What asks for the end of the serving.

    Raises:
        channel_supervisor.FileChannelStartError: The process could not be spawned or did not come to serve.
        file_channel_process.MalformedFileMapError: `files` is too long for the line that carries it.
        execution.TerminatedError: SIGTERM asked for the end while the process started.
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


class ModelExitStoppedError(Exception):
    """The model exit stopped accepting the harness's connections, so no further model request can leave."""

    def __init__(self, error: BaseException) -> None:
        super().__init__(f'the model exit stopped serving ({type(error).__name__})')


@dataclasses.dataclass(frozen=True)
class HarnessSide:
    """What the worker reaches the harness and the session store through, and where the harness's telemetry goes.

    `_harness_side` builds it for an execution. A test hands `_serve` one made of stand-ins.

    Attributes:
        lease_port: The session store's lease rpcs for the worker's session.
        session_store: The channel the harness's storage calls are forwarded over.
        launcher: Launches the harness.
        token_source: Exchanges the job's identity for the access token of a model request.
        tokens: Counts the tokens of each model response.
        failures: Counts each failure that the execution outlives.
        telemetry: Takes the harness's export requests once they carry the worker's resource.
        trace_resource: The resource that replaces a trace export's own.
        metric_resource: The resource that replaces a metrics export's own.
    """

    lease_port: lease.LeasePort
    session_store: grpc.Channel
    launcher: harness_launch.Launcher
    token_source: anthropic_credentials.AccessTokenProvider
    tokens: model_exit.TokenCounter
    failures: survived_failures.SurvivedFailures
    telemetry: telemetry_relay.Sink
    trace_resource: resource_pb2.Resource
    metric_resource: resource_pb2.Resource


@contextlib.contextmanager
def _harness_side(settings: _Settings, harness_identity: tuple[int, int] | None) -> Iterator[HarnessSide]:
    """The harness's side of one execution on the platform, closed when the block is left.

    The token counter and the counter of failures that the execution outlives export every minute and once more
    when the block is left. Their series carry the job's name, its region and this execution as their instance,
    since two executions that wrote one series would overwrite each other's counts.

    Raises:
        google.auth.exceptions.DefaultCredentialsError: No Application Default Credentials are configured.
        ValueError: The credentials name no project.
    """
    credentials, project = telemetry_api.application_default_credentials()
    placed = {
        telemetry_metrics.CLOUD_REGION: settings.location,
        telemetry_metrics.SERVICE_INSTANCE_ID: settings.execution,
    }
    reader = metrics_export.PeriodicExportingMetricReader(
        telemetry_metrics.telemetry_api_exporter(credentials, timeout=_METRIC_EXPORT_TIMEOUT),
        export_interval_millis=_METRIC_EXPORT_INTERVAL.total_seconds() * 1000,
        export_timeout_millis=_METRIC_EXPORT_TIMEOUT.total_seconds() * 1000,
    )
    meters = sdk_metrics.MeterProvider(
        metric_readers=[reader],
        resource=telemetry_metrics.workload_resource(
            project=project, service_name=service_name.SERVICE_NAME, attributes=placed
        ),
        shutdown_on_exit=False,
    )
    harness = {
        telemetry_api.GCP_PROJECT_ID: project,
        telemetry_metrics.SERVICE_NAME: telemetry_relay.HARNESS_SERVICE_NAME,
    }
    control_dir = _control_dir()
    store = grpc.secure_channel(
        _grpc_target(settings.session_store_url),
        id_token.channel_credentials(settings.session_store_url),
        options=harness_hatch.SESSION_STORE_CHANNEL_OPTIONS,
    )
    telemetry = grpc.secure_channel(
        _grpc_target(telemetry_api.ENDPOINT), telemetry_api.channel_credentials(credentials)
    )
    try:
        yield HarnessSide(
            lease_port=lease.SessionStoreLease(store, session_token=settings.session_token),
            session_store=store,
            launcher=harness_launch.PosternLauncher(
                rootfs=settings.harness_rootfs,
                command=settings.harness.command,
                host_identity=harness_identity,
                control=control_dir / _MODEL_EXIT_CONTROL_SOCKET,
            ),
            token_source=anthropic_wif.credentials(
                federation_rule_id=settings.federation_rule_id,
                organization_id=settings.organization_id,
                service_account_id=settings.service_account_id,
                workspace_id=settings.workspace_id,
            ),
            tokens=request_tokens.RequestTokens(meters.get_meter(names.METER_NAME)),
            failures=survived_failures.SurvivedFailures(meters.get_meter(names.METER_NAME)),
            telemetry=telemetry_relay.TelemetryApiSink(telemetry),
            trace_resource=telemetry_relay.resource(harness),
            metric_resource=telemetry_relay.resource({**harness, **placed}),
        )
    finally:
        try:
            meters.shutdown(timeout_millis=_TELEMETRY_CLOSE_WITHIN_S * 1000)
        except Exception:
            _logger.exception('the last export of the token counter failed')
        telemetry.close()
        store.close()
        shutil.rmtree(control_dir, ignore_errors=True)


_HarnessSideFactory = Callable[[_Settings, tuple[int, int] | None], contextlib.AbstractContextManager[HarnessSide]]


def _status_of(raised: BaseException) -> str | None:
    """How a failed call of a service is told in a record, or None for an error that is no such call."""
    if not isinstance(raised, grpc.RpcError) or not isinstance(raised, grpc.Call):
        return None
    return f'{raised.code().name} from a service'


class _Start:
    """How far the start of an execution has got, and the record of a start that fails.

    A start that fails records its reason with the session store, where the web tier reads it (sandbox-worker.md
    §"What a failure at the start leads to"). The reason is for a curator and an operator. A verdict's own message
    is written for a curator and goes in as it is, and so does the reason that a harness gave for not starting.
    Any other error's text can name the worker's paths or an address, so the reason has the step that failed and
    the error's type. A start that SIGTERM ended records nothing: no step of it failed.

    A verdict is recorded as final, because an execution that is started again would meet it again: the session
    store then starts none until a new inbound message arrives. The verdicts are a `StartVerdictError`, the
    repository's verdict at the restore, and a harness that could not start on what the worker told it. Every
    other failure is a fault that can pass, and is recorded as one that a later start may not meet.

    Attributes:
        step: What the start is doing, in words that follow "while".
        over: Whether the start is over, because the harness runs or the lease was not granted. A failure after
            that is none of the start.
    """

    def __init__(self, port: lease.LeasePort, holder: str, ending: execution.Ending) -> None:
        self._port = port
        self._holder = holder
        self._ending = ending
        self.step = "reading the deployment's settings"
        self.over = False

    async def record(self, error: BaseException, *, final: bool) -> None:
        """Record why the start failed. A record that the session store does not take is logged and raises nothing.

        Args:
            error: What ended the start.
            final: Whether `error` is a verdict, which a start of another execution would meet again.
        """
        if isinstance(error, session_files.StartVerdictError):
            reason = f'the start of the execution failed while {self.step}: {error}'
        elif isinstance(error, execution.HarnessExitedError) and error.cannot_start is not None:
            reason = f'the start of the execution failed while {self.step}: {error.cannot_start}'
        else:
            # A refused self-test leaves as the worker's exit, whose cause is what postern raised.
            raised = error.__cause__ if isinstance(error, SystemExit) and error.__cause__ is not None else error
            # A failed call of a service is told by its status. Its class is grpc's own, and its text has an address.
            told = _status_of(raised) or type(raised).__name__
            reason = f'the start of the execution failed while {self.step} ({told})'
        record = functools.partial(self._port.record_start_failure, holder=self._holder, reason=reason, final=final)
        recording = asyncio.ensure_future(asyncio.to_thread(record))
        with anyio.CancelScope(shield=True):
            await asyncio.wait([recording])
        try:
            recording.result()
        except lease.LeaseLostError:
            _logger.info('the failed start was not recorded: another execution serves the Analysis')
        except lease.StoreUnreachableError as unreached:
            _logger.error('the failed start was not recorded: %s', unreached)

    @contextlib.asynccontextmanager
    async def recording(self) -> AsyncIterator[None]:
        """Record the error that leaves the block while the start is not over, and let it go on."""
        try:
            yield
        except (Exception, SystemExit) as error:
            if not self.over and not isinstance(error, execution.TerminatedError):
                await self.record(error, final=isinstance(error, session_files.StartVerdictError))
            raise


class _HostedHarness:
    """The harness of one execution and the model exit that serves it, from the launch to the stop.

    The harness's launch is watched. An exit while nothing asked for it, and a model exit that stops accepting,
    each ask for the end of the execution on the event loop, as SIGTERM does.
    """

    def __init__(self, ending: execution.Ending) -> None:
        self._ending = ending
        self._running: harness_launch.Running | None = None
        self._exit: model_exit.ModelExit | None = None
        self._stopping = False
        self._logging: asyncio.Future[str | None] | None = None
        self._tasks: list[asyncio.Future[None]] = []

    @property
    def launched(self) -> bool:
        """Whether the harness was launched, so that a tool may have run."""
        return self._running is not None

    async def launch(
        self,
        side: HarnessSide,
        door: postern_grpc.GrpcHatch,
        told: Mapping[str, str],
        calls: harness_hatch.HarnessCalls,
    ) -> None:
        """Launch the harness with `door` as its hatch, and serve its model exit, which notes each request on `calls`.

        Raises:
            Exception: The launch could not be started, or its port could not be opened or handed over.
        """
        self._running = await side.launcher.launch(door, told)
        self._exit = model_exit.ModelExit(
            self._running.listener,
            token_source=side.token_source,
            tokens=side.tokens,
            requests=calls,
            failures=side.failures,
            clock=time.time,
        )
        await self._exit.start()
        self._logging = asyncio.ensure_future(self._log(self._running))
        self._tasks = [
            asyncio.ensure_future(self._watch(self._running, self._logging)),
            asyncio.ensure_future(self._watch_exit(self._exit)),
        ]

    async def _log(self, running: harness_launch.Running) -> str | None:
        try:
            return await harness_launch.log_output(running)
        except Exception as unread:
            # A harness whose output nobody reads blocks on its next line, with the lease held.
            _logger.exception("the reading of the harness's output failed")
            self._ending.ask(unread)
            return None

    async def _watch(self, running: harness_launch.Running, logging_it: asyncio.Future[str | None]) -> None:
        try:
            status = await running.wait()
        except Exception as unwatched:
            # Without its watch an exit of the harness would go unseen, and the execution would hold its lease.
            _logger.exception("the wait for the harness's exit failed")
            self._ending.ask(unwatched)
            return
        cannot_start: str | None = None
        if status == harness_launch.CANNOT_START_STATUS:
            # The reason is the harness's last line, which is read once its output has ended.
            with contextlib.suppress(TimeoutError):
                cannot_start = await asyncio.wait_for(asyncio.shield(logging_it), _HARNESS_OUTPUT_ENDS_WITHIN_S)
        if not self._stopping and not self._ending.finished:
            self._ending.ask(execution.HarnessExitedError(status, cannot_start=cannot_start))

    async def _watch_exit(self, exit_: model_exit.ModelExit) -> None:
        try:
            await exit_.wait()
        except Exception as error:
            _logger.exception('the model exit stopped serving')
            if not self._stopping:
                self._ending.ask(ModelExitStoppedError(error))

    async def stop(self, *, in_good_order: bool) -> None:
        """Stop the harness and its model exit, and wait for the launch to end.

        Args:
            in_good_order: Whether the harness was told that the lease is released, after which it exits by
                itself. Otherwise it is sent SIGTERM, so that it closes its storage, and killed after
                `_HARNESS_STOP_GRACE_S`.
        """
        running, exit_ = self._running, self._exit
        if running is None:
            return
        self._stopping = True
        within = _HARNESS_EXIT_WITHIN_S if in_good_order else _HARNESS_STOP_GRACE_S + 2
        try:
            if not in_good_order:
                running.terminate(grace=_HARNESS_STOP_GRACE_S)
            try:
                status = await asyncio.wait_for(running.wait(), within)
            except TimeoutError:
                _logger.warning('the harness did not exit within %g s; its launch is ended', within)
            else:
                _logger.info('the harness exited with status %d', status)
            if exit_ is not None:
                await exit_.aclose()
        finally:
            await running.aclose()
            tasks = [*self._tasks, *([self._logging] if self._logging is not None else [])]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def _serve(ending: execution.Ending, *, harness_side: _HarnessSideFactory = _harness_side) -> None:
    settings = settings_from_env()
    host_identity, harness_identity = _host_identities()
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
            side = cleanup.enter_context(harness_side(settings, harness_identity))
            start = _Start(side.lease_port, settings.execution, ending)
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
            files_at_start = functools.partial(
                session_files.files_at_start,
                resolver=session_scope.SessionResolver(auth_sync, settings.session_token),
                locations=session_files.FamilyFileLocations(sample_metadata_sync, settings.session_token),
                template=settings.storage_template,
                reads=reads,
                resources_bucket=settings.resources_bucket,
            )
            try:
                async with start.recording():
                    with ending.cancellable():
                        _check_model_access(settings)
                        start.step = 'checking the isolation of the sandbox'
                        _verify_isolation(_build_profile(host_identity, requests))
                        _logger.info(
                            'isolation verified; serving session %s as %s', settings.session_id, settings.execution
                        )
                        start.step = "deciding which files the session's guest reads"
                        served = await asyncio.wait_for(
                            asyncio.to_thread(files_at_start), session_files.START_TIMEOUT_S
                        )
                    start.step = "starting the file channel's process"
                    async with _file_channel(served.files, control, ending) as channel_process:
                        await _serve_session(
                            settings,
                            side,
                            span,
                            served,
                            reads,
                            host_identity,
                            harness_identity,
                            requests,
                            control,
                            sample_metadata_sync,
                            channel_process=channel_process,
                            ending=ending,
                            start=start,
                        )
            except session_files.StartVerdictError as verdict:
                # Recorded by the block above. A verdict is no fault of the platform, so the execution ends clean.
                _logger.error('the start ended on a verdict: %s', verdict)
                span_failure.mark_failed(span, verdict.verdict.value)
            finally:
                auth_sync.close()
                sample_metadata_sync.close()


async def _serve_session(
    settings: _Settings,
    side: HarnessSide,
    span: trace.Span,
    served: session_files.SessionFiles,
    reads: object_storage.CloudStorage,
    host_identity: tuple[int, int] | None,
    harness_identity: tuple[int, int] | None,
    requests: pathlib.Path,
    control: pathlib.Path,
    sample_metadata_sync: grpc.Channel,
    *,
    channel_process: _ServingFileChannel,
    ending: execution.Ending,
    start: _Start,
) -> None:
    """Prove the file channel, restore ``/workspace``, take the lease, host the harness, and end the execution.

    The launches that run the agent's ``shell`` commands have the file channel's port, through which the guest
    reads the files of the session's map from the file channel's process. That sandbox passes postern's self-test
    and one of its launches proves the channel, both before the restore. Those launches and the file tools' pass
    the execution's gate first, where it has one. A file tool reaches nothing beyond ``/workspace``, so its launches
    have no hatch and no port. The worker's own git at restore and at the end launches without the channel: git
    reads none of the session's files, and without the port nothing a repository's hooks or config run can read one
    through it. Those launches need no gate either, so an auth outage or a revoked session does not cost the last
    push. Only the launches with the port pay for it: postern holds a guest and opens the port for a launch of the
    one sandbox that was built with the forward.

    Everything up to the end of the run is a stretch that a cause for the execution's end cancels
    (`execution.Ending.cancellable`). The stop of the harness and of the file channel's process, the push and
    what follows them run once that stretch is left, so no cancellation reaches them.

    Args:
        settings: The execution's settings.
        side: The session store, the harness's launcher and where the harness's telemetry goes.
        span: The session's span, marked failed when the restore ends on a verdict.
        served: The session's file map, and the gate in front of each launch that serves the agent.
        reads: Reads the bytes of the proof's one read from storage.
        host_identity: The ``(uid, gid)`` bwrap runs the agent's guests as.
        harness_identity: The ``(uid, gid)`` bwrap runs the harness as.
        requests: The file tools' request directory.
        control: The path of the control socket of the file channel's port forward, where `channel_process`
            listens.
        sample_metadata_sync: The caller's channel to the sample metadata service, which the hatch forwards over
            and the caller closes.
        channel_process: The file channel's process, which serves the files of `served` and which the caller
            reaps if this has not.
        ending: What ends the execution.
        start: The start of the execution, which records the step that fails.

    Raises:
        Exception: Any fault of the start, the self-test of the forwarded sandbox, the proof of the file channel
            and the launch of the harness among them, and the error of the cause that ended the execution early.
    """
    gate = served.gate
    start.step = 'building the sandboxes and the hatches'
    profile = _build_profile(host_identity, requests, skills=settings.skills)
    file_tool_profile = _build_profile(
        host_identity, requests, skills=settings.skills, ripgrep_config=_GUEST_GREP_TOOL_RIPGREP_CONFIG
    )
    hello_credentials = id_token.channel_credentials(settings.hello_url)
    evidence_credentials = id_token.channel_credentials(settings.evidence_url)
    # The hatches run a synchronous grpc.server, so their forwarders dial over synchronous channels, as does the
    # mirror's store.
    hello_sync = grpc.secure_channel(_grpc_target(settings.hello_url), hello_credentials)
    evidence_sync = grpc.secure_channel(_grpc_target(settings.evidence_url), evidence_credentials)
    socket_dir = _socket_dir(host_identity)
    # A directory of its own for the harness's hatch, which no launch of the agent's binds.
    harness_socket_dir = _socket_dir(harness_identity)
    hatch = hatch_mod.build_hatch(
        hello_channel=hello_sync,
        evidence_channel=evidence_sync,
        sample_metadata_channel=sample_metadata_sync,
        session_token=settings.session_token,
        socket_path=socket_dir / 'hatch.sock',
    )
    with contextlib.ExitStack() as closing:
        closing.callback(shutil.rmtree, harness_socket_dir, ignore_errors=True)
        closing.callback(shutil.rmtree, socket_dir, ignore_errors=True)
        closing.callback(evidence_sync.close)
        closing.callback(hello_sync.close)
        closing.callback(hatch.close)
        # The mirror is the one host-side git, at a path the guest never sees.
        mirror = closing.enter_context(_mirror(settings.sheaf_url, settings.session_token))
        hatches = git_hatches.GitHatches(mirror, protection=git_hatches.PROTECTION, socket_dir=socket_dir)
        closing.callback(hatches.close)
        service_hatches = [hatch, *hatches.hatches]
        forwarded = postern.Sandbox(profile, hatch=service_hatches, forwards=[channel_sandbox.port_forward(control)])
        sandbox = channel_sandbox.ChannelSandbox(forwarded)
        closing.callback(sandbox.close)
        # No hatch and no port: a file tool reaches nothing beyond /workspace.
        file_sandbox = closing.enter_context(postern.Sandbox(file_tool_profile))
        # The hatches of the agent's sandbox, without the file channel's port and without the skills.
        git_sandbox = closing.enter_context(
            postern.Sandbox(_build_profile(host_identity, requests), hatch=service_hatches)
        )
        # Reaped before anything a launch used is closed.
        closing.callback(channel_process.reap)
        fetch_url, push_url = hatches.guest_urls(profile)
        repository = guest_git.GuestGit(
            git_sandbox,
            hatches,
            fetch_url=fetch_url,
            push_url=push_url,
            hydrate_timeout=_HYDRATE_TIMEOUT_S,
            teardown_timeout=_TEARDOWN_TIMEOUT_S,
            execution=guest_git.ref_component(settings.execution),
        )
        workspace_sync = sync_mod.WorkspaceSync(
            workspace=sandbox.workspace, repository=repository, guest_owner=host_identity
        )
        with ending.cancellable():
            start.step = "testing the sandbox that has the file channel's port"
            await asyncio.to_thread(_verify_port_forward, forwarded)
            start.step = 'proving the file channel'
            # From the sandbox itself: the session was resolved a moment ago, and the proof is the worker's own.
            await asyncio.to_thread(channel_proof.prove, sandbox, _GUEST_SHELL, served.files, reads)
            start.step = 'restoring the workspace'
            try:
                await workspace_sync.restore()
            except Exception as exc:
                if not _is_verdict(exc):
                    raise
                _logger.exception('the restore ended on a verdict of the repository')
                await start.record(exc, final=True)
                start.over = True
                span_failure.mark_failed(span, _RESTORE_REFUSED)
                return
            _logger.info('restored /workspace; asking for the lease')
            # An exit of the file channel's process that the event loop has not acted on yet ends the start here.
            channel_process.heed()
            ending.check()
            start.step = 'taking the writer lease'
            held = await _lease_taken(side.lease_port, settings)
            if isinstance(held, lease.Refusal):
                start.over = True
                _logger.info('the lease was not granted (%s); the execution ends without a harness', held.value)
                return
            start.step = 'launching the harness'
        guests = tool_calls.Guests(
            shell=guest_launch.Guest(sandbox, gate),
            shim=_GUEST_SHELL,
            files=guest_launch.Guest(file_sandbox, gate),
            file_tool=_GUEST_FILE_TOOL,
            requests=requests,
        )
        await _host_harness(
            settings,
            side,
            held,
            tool_calls.ToolCalls(guests),
            repository,
            harness_socket_dir / 'hatch.sock',
            channel_process=channel_process,
            ending=ending,
            start=start,
        )


async def _lease_taken(port: lease.LeasePort, settings: _Settings) -> lease.HeldLease | lease.Refusal:
    """Ask the session store for the lease, and wait for its answer whatever asks for the execution's end meanwhile.

    The call is made on a thread that nothing reaches, over a channel that the end of the execution closes. So
    the wait is inside a shielded scope, and the worker knows the answer before it goes on to end.

    Raises:
        lease.StoreUnreachableError: The session store could not be reached.
    """
    take = functools.partial(
        lease.take, port, holder=settings.execution, storage_format=settings.harness.storage_format
    )
    taking = asyncio.ensure_future(asyncio.to_thread(take))
    with anyio.CancelScope(shield=True):
        await asyncio.wait([taking])
    return taking.result()


def _idle(run_end: execution.RunEnd, session: otel_context.Context, timer: datetime.datetime | None) -> bool:
    """The exchange that ends a run, as a span of the session's trace. Called on a thread of the harness's hatch."""
    with tool_tracing.step('sandbox.idle', parent=session):
        return run_end.idle(timer)


def _last_push(run_end: execution.RunEnd) -> None:
    with tool_tracing.step('sandbox.teardown'):
        run_end.last_push()


async def _host_harness(
    settings: _Settings,
    side: HarnessSide,
    held: lease.HeldLease,
    tools: tool_calls.ToolCalls,
    repository: guest_git.GuestGit,
    socket_path: pathlib.Path,
    *,
    channel_process: _ServingFileChannel,
    ending: execution.Ending,
    start: _Start,
) -> None:
    """Hold the lease, launch the harness, serve it until the execution ends, and end it.

    The end has one order on every way out (sandbox-worker.md §"The end of an execution"). The open tool calls
    are cancelled and their launches killed, the harness is stopped, the file channel's process is asked to stop,
    and the workspace is pushed. After a run that ended in good order the push has been made already, before the
    release, and the harness exits by itself.

    Raises:
        Exception: A failed launch of the harness, or the error of the cause that ended the execution early.
    """
    loop = asyncio.get_running_loop()
    session = otel_context.get_current()
    run_over = asyncio.Event()
    run_end = execution.RunEnd(
        session_id=settings.session_id,
        held=held,
        tools=tools,
        repository=repository,
        ending=ending,
        loop=loop,
        released=run_over.set,
        failures=side.failures,
    )
    relay = telemetry_relay.Relay(side.telemetry)
    calls = harness_hatch.HarnessCalls(time.monotonic)
    host = harness_hatch.HarnessHost(
        tools=tools,
        idle=functools.partial(_idle, run_end, session),
        telemetry=relay,
        trace_resource=side.trace_resource,
        metric_resource=side.metric_resource,
        session=session,
        calls=calls,
    )
    door = harness_hatch.build_hatch(
        session_store_channel=side.session_store,
        session_token=settings.session_token,
        lease_epoch=held.epoch,
        host=host,
        socket_path=socket_path,
    )
    hosted = _HostedHarness(ending)
    renewing = asyncio.ensure_future(_renewed(held, ending))
    watching = asyncio.ensure_future(_harness_watched(calls, ending))
    try:
        relay.start()
        try:
            with ending.cancellable():
                told = harness_launch.environment(
                    sample_ratio=settings.trace_sample_ratio, model_ids=settings.agent_model_ids, span=session
                )
                # Shielded, so that a cause which arrives meanwhile finds a harness that this can stop, and never a
                # launch that was cut off half way.
                with anyio.CancelScope(shield=True):
                    await hosted.launch(side, door, told, calls)
                start.over = True
                _logger.info('the harness runs under the lease of epoch %d', held.epoch)
                await run_over.wait()
        finally:
            # The harness is stopped from here on, and its silence is no cause.
            watching.cancel()
            await _ended(tools, hosted, channel_process, run_end, in_good_order=ending.finished)
            cause = ending.cause
            if isinstance(cause, execution.HarnessExitedError) and cause.cannot_start is not None:
                # The lease is still held, so the session store takes the record (`RecordStartFailure`).
                await start.record(cause, final=True)
        if ending.finished:
            _logger.info('the run of session %s ended and the lease is released', settings.session_id)
    finally:
        renewing.cancel()
        # Cancelled above on every way out but a failed start of the relay.
        watching.cancel()
        await asyncio.gather(renewing, watching, return_exceptions=True)
        await asyncio.to_thread(relay.close, _TELEMETRY_CLOSE_WITHIN_S)
        door.close()


async def _renewed(held: lease.HeldLease, ending: execution.Ending) -> None:
    """Renew `held` until it is released or lost. A loss, and a renewing that fails, each end the execution."""
    try:
        await lease.renewing(held, lost=ending.ask, renew=asyncio.to_thread, pause=asyncio.sleep)
    except Exception as unrenewed:
        # Without its renewals the lease would run out under a harness that still runs.
        _logger.exception('the renewing of the lease failed')
        ending.ask(unrenewed)


async def _harness_watched(calls: harness_hatch.HarnessCalls, ending: execution.Ending) -> None:
    """End the execution once the harness is silent or its run has stopped advancing.

    The harness is silent when it has made no call on its hatch for `harness_hatch.SILENT_AFTER_S`, and its run has
    stopped when it has not advanced for `harness_hatch.STALLED_AFTER_S`. A harness that hangs keeps its launch,
    and so does one whose loop turns under a run that moves no more. The worker would renew the lease under either
    until the job's timeout.
    """
    cause = await harness_hatch.unresponsive(
        calls,
        silent_after=harness_hatch.SILENT_AFTER_S,
        stalled_after=harness_hatch.STALLED_AFTER_S,
        pause=asyncio.sleep,
    )
    ending.ask(cause)


async def _ended(
    tools: tool_calls.ToolCalls,
    hosted: _HostedHarness,
    channel_process: _ServingFileChannel,
    run_end: execution.RunEnd,
    *,
    in_good_order: bool,
) -> None:
    """End what served the run, in the one order of every way out. A step that fails is logged, and the rest run."""
    try:
        tools.shut()
        if not await asyncio.to_thread(tools.wait_closed, _CALLS_CLOSED_WITHIN_S):
            _logger.error('a tool call was still open %g s after the execution began to end', _CALLS_CLOSED_WITHIN_S)
    except Exception:
        _logger.exception('the open tool calls could not be ended')
    try:
        await hosted.stop(in_good_order=in_good_order)
    except Exception:
        _logger.exception('the harness could not be stopped')
    try:
        # No launch with the file channel's port follows: the push launches in the sandbox without it.
        channel_process.stop()
    except Exception:
        _logger.exception("the file channel's process could not be asked to stop")
    if hosted.launched and not in_good_order:
        try:
            await asyncio.to_thread(_last_push, run_end)
        except Exception:
            _logger.exception('the push at the end of the execution failed')


async def _serve_until_terminated(*, harness_side: _HarnessSideFactory = _harness_side) -> None:
    """Run `_serve`, turning SIGTERM into a cause for the execution's end so the last push gets its chance.

    Cloud Run delivers SIGTERM on the task timeout and on cancellation, then SIGKILL after a short
    grace period; left as the default, the process dies with the agent's unpushed commits. The handler asks
    `execution.Ending` for the end instead, which cancels the stretch of the serving that is under way and leaves
    the end of the execution to run. Best-effort: the push has to fit in what remains of the grace period.

    Raises:
        execution.TerminatedError: SIGTERM arrived and nothing had ended the execution before it.
        Exception: The error of another cause that ended the execution first.
    """
    loop = asyncio.get_running_loop()
    ending = execution.Ending()
    loop.add_signal_handler(signal.SIGTERM, ending.ask, signal.SIGTERM)
    try:
        await _serve(ending, harness_side=harness_side)
        ending.check()
    finally:
        loop.remove_signal_handler(signal.SIGTERM)


# What ends an execution early with a message of its own and nothing else to say.
_CAUSES = (
    execution.TerminatedError,
    execution.HarnessExitedError,
    execution.HarnessSilentError,
    execution.RunStalledError,
    execution.ReleaseUnansweredError,
    lease.LeaseLostError,
    ModelExitStoppedError,
    FileChannelStopError,
)


def main() -> None:
    logging.basicConfig(level=os.environ.get('THEMIS_LOG', 'INFO'))
    # A Job sets none of the markers the GCP detector reads to recognise Cloud Run, so it would probe as GCE instead.
    tracing.install_from_env(service_name.SERVICE_NAME, detectors=())
    try:
        asyncio.run(_serve_until_terminated())
    except channel_supervisor.FileChannelDiedError as died:
        raise SystemExit(f'{died}; the execution was ended') from None
    except _CAUSES as cause:
        raise SystemExit(str(cause)) from None


if __name__ == '__main__':
    main()
