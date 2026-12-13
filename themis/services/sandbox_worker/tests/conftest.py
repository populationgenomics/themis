"""Shared fixtures for the sandbox_worker tests.

The bubblewrap platform gates, the gate on the SQL engine's HTTP extension, the gate on the socket type of a port
forward's control socket, the guest channel's reset, the pinned build of the SpliceAI2 score table, and an
Analysis repository served over real hatches — the
mirror running, as the worker's does, over a `RemoteStore` to the sheaf servicer, here in-process over a local
backend (the harness `themis/clients/sheaf/tests/conftest.py` holds).
"""

from __future__ import annotations

import dataclasses
import errno
import os
import pathlib
import shutil
import socket
import tempfile
from collections.abc import Iterator

import postern
import pytest
from postern import stream

from themis import sheaf
from themis.clients.auth.tests import fixture_session
from themis.clients.sheaf import store as remote_mod
from themis.clients.sheaf.tests import conftest as remote_conftest
from themis.reference_data import spliceai2_scores
from themis.services.sandbox_worker import git_hatches
from themis.services.sandbox_worker.guest import channel
from themis.services.sandbox_worker.tests import dataset_fakes
from themis.sheaf.wire import bare

# Names the unpacked file of the SQL engine's `httpfs` extension for the platform the tests run on.
HTTPFS_EXTENSION_ENV = 'THEMIS_HTTPFS_EXTENSION'


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """A `sandbox_root` test is a `sandbox` test too, so the two CI marker expressions stay a partition."""
    for item in items:
        if item.get_closest_marker('sandbox_root') is not None:
            item.add_marker(pytest.mark.sandbox)


@pytest.fixture(autouse=True)
def _fresh_hatch_channel() -> Iterator[None]:
    """The guest channel is memoised per process, so it has to be dropped around every test that dials one."""
    channel.to_hatch.cache_clear()
    yield
    channel.to_hatch.cache_clear()


@pytest.fixture(autouse=True)
def _a_pinned_score_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the build of the SpliceAI2 score table that `dataset_fakes.put_reference` puts, whatever the code pins.

    Every start names the files of the pinned build, so a test of a start needs the pin to name a build its
    storage holds. A test that is about the pin sets it in its own body.
    """
    monkeypatch.setattr(spliceai2_scores, 'PINNED_BUILD_ID', dataset_fakes.SCORE_TABLE_BUILD_ID)


@pytest.fixture(scope='session')
def seqpacket() -> None:
    """Gate a test on ``AF_UNIX`` sockets of the type ``SOCK_SEQPACKET``: skipped off-platform, an error under CI.

    The control socket of a port forward is one: postern's ``forward.Receiver`` binds it and ``forward.hand_over``
    connects to it. Linux, where the worker runs, has the type, and macOS has not. A skip in CI is
    indistinguishable from a pass, and the suite's CI jobs run on Linux, so there the absence is an error, as
    bubblewrap's is for `bubblewrap`.

    Raises:
        RuntimeError: If the socket type is absent under CI.
    """
    try:
        socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET).close()
    except OSError as error:
        if error.errno != errno.EPROTONOSUPPORT:
            raise
        if os.environ.get('CI'):
            raise RuntimeError(
                'AF_UNIX has no SOCK_SEQPACKET here: the tests that bind a control socket of a port forward cannot run'
            ) from error
        pytest.skip('needs AF_UNIX sockets of the type SOCK_SEQPACKET, as Linux has')


@pytest.fixture(scope='session')
def bubblewrap() -> None:
    """Gate a bwrap-backed test on a launchable sandbox: skipped off-platform, an error under CI.

    A skip in CI is indistinguishable from a pass, and the job that installs bubblewrap is the only
    place these run. GitHub Actions sets ``CI``, so one fixture serves both: skip where bwrap cannot
    exist, fail where it was meant to.

    To run the gated tests from a machine without bubblewrap (macOS, say), give them a privileged
    Linux container — bubblewrap needs unprivileged user namespaces, which some kernels restrict::

        docker run --rm -it --privileged -v "$PWD":/w -w /w python:3.13-slim bash -c '
          apt-get update && apt-get install -y bubblewrap samtools bcftools tabix ripgrep && pip install uv &&
          sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true &&
          uv run --group test pytest themis/services/sandbox_worker/tests'

    Raises:
        RuntimeError: If bubblewrap is absent under CI.
    """
    if postern.available():
        return
    if os.environ.get('CI'):
        raise RuntimeError('bubblewrap is not on PATH: the sandbox integration tests cannot run')
    pytest.skip('needs Linux + bubblewrap')


@pytest.fixture(scope='session')
def bubblewrap_root(bubblewrap: None) -> None:
    """Gate a test of the host uid mapping: bwrap drops to ``host_uid`` only from a root worker.

    The ``pytest-sandbox`` CI job runs the ``sandbox_root`` tests under ``sudo``; anywhere else they
    skip, and under CI without root they error, as `bubblewrap` does without bwrap.

    Raises:
        RuntimeError: If the process is not root under CI.
    """
    del bubblewrap
    if os.geteuid() == 0:
        return
    if os.environ.get('CI'):
        raise RuntimeError('not root: the host uid mapping tests must run under sudo')
    pytest.skip('needs root, to drop bwrap to a dedicated uid')


def require_httpfs_extension() -> pathlib.Path:
    """Gate a test on the SQL engine's ``httpfs`` extension: skipped where no file is named, an error under CI.

    The engine reads a file at an HTTP address with this extension. Its wheel is built without it, and the worker
    image fetches it when it is built (the guest stage of the worker's Dockerfile). A test gets the file that
    ``THEMIS_HTTPFS_EXTENSION`` names, which has to be the unpacked extension for the engine's version and for the
    platform the tests run on. The ``pytest`` CI job fetches the file the image is built with.

    To run the gated tests elsewhere, download
    ``https://extensions.duckdb.org/v<engine version>/<platform>/httpfs.duckdb_extension.gz``, where
    ``PRAGMA platform`` gives the platform, unpack it, and name the unpacked file in the variable.

    Returns:
        The extension's file.

    Raises:
        RuntimeError: If no file is named under CI.
    """
    named = os.environ.get(HTTPFS_EXTENSION_ENV)
    if named:
        return pathlib.Path(named)
    if os.environ.get('CI'):
        raise RuntimeError(f'{HTTPFS_EXTENSION_ENV} names no file: the tests that read through the engine cannot run')
    pytest.skip(f"needs the SQL engine's httpfs extension, named in {HTTPFS_EXTENSION_ENV}")


@pytest.fixture(scope='session')
def httpfs_extension() -> pathlib.Path:
    """The SQL engine's ``httpfs`` extension, for a test that `require_httpfs_extension` lets run."""
    return require_httpfs_extension()


@dataclasses.dataclass(frozen=True)
class Analysis:
    """One Analysis repository and the two hatches serving it.

    `store` is the in-process store over the same backend — the oracle a test reads the truth from; `remote`
    is what the mirror runs over.
    """

    backend: sheaf.LocalBackend
    store: sheaf.Store
    remote: remote_mod.RemoteStore
    hatches: git_hatches.GitHatches

    @property
    def upload_pack(self) -> stream.StreamHatch:
        """The fetch hatch."""
        return self.hatches.hatches[0]

    @property
    def receive_pack(self) -> stream.StreamHatch:
        """The push hatch."""
        return self.hatches.hatches[1]


@pytest.fixture
def analysis(tmp_path: pathlib.Path) -> Iterator[Analysis]:
    """An empty Analysis repository behind the sheaf servicer, mirrored over a `RemoteStore`, on started hatches.

    The token file sits beside the mirror as the worker's does; the hook rebuilds the remote from the
    descriptor in the sync state and reads the same file. The sockets live under their own short temp
    dir: a Unix socket path has to fit ``sun_path``, which pytest's own temp paths do not leave room for.
    """
    backend = sheaf.LocalBackend(tmp_path / 'store')
    mirror_root = tmp_path / 'mirror'
    mirror_root.mkdir()
    socket_dir = pathlib.Path(tempfile.mkdtemp(prefix='hatch-'))
    with (
        remote_conftest.serving(backend) as target,
        remote_mod.RemoteStore(
            target, remote_conftest.write_token_file(mirror_root / 'token.json', fixture_session.GOOD_TOKEN), repo='ws'
        ) as remote,
    ):
        hatches = git_hatches.GitHatches(
            bare.BareRepo(remote, mirror_root / 'mirror.git'), protection=git_hatches.PROTECTION, socket_dir=socket_dir
        )
        for hatch in hatches.hatches:
            hatch.start()
        try:
            yield Analysis(backend, remote_conftest.direct(backend), remote, hatches)
        finally:
            hatches.close()
            shutil.rmtree(socket_dir, ignore_errors=True)
