"""Test doubles for the worker's path to a Project's dataset.

Storage is `fake_storage`'s stand-in for the JSON API, which the worker's own client reads: `put_objects` and
`put_reference` fill it with the objects of a seeded dataset and of the reference data, and `reading` serves it
for a block. The auth service is a servicer that answers as a test tells it, or the real one over a token store a
test states, and the sample metadata service is the real one behind its gate over a seeded fixture registry, all on
loopback: the worker's clients meet real statuses. Every id and location is invented, and the toy dataset is the
sample metadata harness's.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime
import queue
from collections.abc import Iterator, Mapping
from typing import override

import grpc
import grpc.aio

from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth import session as session_mod
from themis.common import authored_status
from themis.reference_data import panelapp_australia_snapshot, spliceai2_scores
from themis.rpc import auth_pb2, auth_pb2_grpc, sample_metadata_pb2_grpc
from themis.services.auth import acl_holder
from themis.services.auth import servicer as auth_servicer_mod
from themis.services.auth.tests import harness as auth_harness
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import servicer as servicer_mod
from themis.services.sample_metadata.tests import harness
from themis.services.sandbox_worker import connection_wait, dataset_storage, object_storage, reference_genome
from themis.services.sandbox_worker.tests import fake_storage, loopback_link
from themis.testing import auth as auth_fixture
from themis.testing import in_process_grpc

SESSION_TOKEN = 'the-session-token'
# The storage template under which Project `ds-a` has the harness's storage.
TEMPLATE = dataset_storage.StorageTemplate('gs://example-{project}')
STORAGE = TEMPLATE.storage_of(harness.PROJECT)
# The resources bucket of the deployment a test stands for.
RESOURCES_BUCKET = 'example-resources'
REFERENCE = reference_genome.BROAD_HG38
# The guest paths of the reference genome's two files.
GENOME_GUEST_PATHS = [REFERENCE.guest_fasta, REFERENCE.guest_index]
# The stamp of the one snapshot of PanelApp Australia that `put_reference` puts.
SNAPSHOT_STAMP = panelapp_australia_snapshot.stamp(datetime.datetime(2024, 11, 18, 1, 42, tzinfo=datetime.UTC))
# The guest paths of that snapshot's three files.
SNAPSHOT_GUEST_PATHS = [
    panelapp_australia_snapshot.guest_path(file_name) for file_name in panelapp_australia_snapshot.file_names()
]
# The build of the SpliceAI2 score table that `put_reference` puts, and that the code pins in every test of the
# worker (`conftest.py`).
SCORE_TABLE_BUILD_ID = '0123456789abcdef'
# The guest paths of the score table's files: its 48 Parquet files and its manifest.
SCORE_TABLE_GUEST_PATHS = [spliceai2_scores.guest_path(file_name) for file_name in spliceai2_scores.guest_file_names()]
# The guest paths of the reference data that every session reads.
REFERENCE_GUEST_PATHS = [*GENOME_GUEST_PATHS, *SNAPSHOT_GUEST_PATHS, *SCORE_TABLE_GUEST_PATHS]
# What the reference data costs a session's start in requests to storage: one for the bucket, one that lists
# the snapshots, and one for each file.
REFERENCE_REQUESTS = 2 + len(REFERENCE_GUEST_PATHS)
# A loopback port nothing listens on.
UNREACHABLE = '127.0.0.1:1'
# gRPC waits a second and more between two attempts to connect; a channel with these waits a tenth of one.
_QUICK_RECONNECT = connection_wait.reconnecting_within(0.1)
# How long a test waits for a channel to report a state that is under way.
_REPORT_TIMEOUT_S = 10.0


def put_objects(storage: fake_storage.FakeStorage, dataset: Mapping[str, object]) -> None:
    """Put an object into the Project's storage for every file the seeded `dataset`'s records register.

    Each object holds its own name, so no two hold the same bytes.
    """
    records = dataset['records']
    assert isinstance(records, list)
    storage.create_bucket(STORAGE.name)
    for record in records:
        for uri in record['files'].values():
            name = uri.removeprefix(f'{STORAGE.uri}/')
            storage.put(STORAGE.name, name, name.encode())


def put_reference(storage: fake_storage.FakeStorage) -> None:
    """Put the reference data into the resources bucket, as the deployment's jobs leave it.

    The reference genome's two objects are there as the mirror holds them, one snapshot of PanelApp Australia
    as the refresh job writes one, stamped `SNAPSHOT_STAMP`, and one copy of the SpliceAI2 score table as the copy
    tool leaves one, with the build id `SCORE_TABLE_BUILD_ID`. Each object holds its own name.
    """
    for name in (REFERENCE.fasta_object, REFERENCE.index_object):
        storage.put(RESOURCES_BUCKET, name, name.encode())
    put_snapshot(storage, SNAPSHOT_STAMP)
    put_score_table(storage, SCORE_TABLE_BUILD_ID)


def snapshot_objects(stamp: str) -> list[str]:
    """The names of the three objects of the snapshot of PanelApp Australia stamped `stamp`, the manifest last."""
    return [
        panelapp_australia_snapshot.object_name(stamp, file_name)
        for file_name in panelapp_australia_snapshot.file_names()
    ]


def put_snapshot(storage: fake_storage.FakeStorage, stamp: str) -> None:
    """Put a whole snapshot of PanelApp Australia stamped `stamp` into the resources bucket."""
    for name in snapshot_objects(stamp):
        storage.put(RESOURCES_BUCKET, name, name.encode())


def score_table_objects(build_id: str) -> list[str]:
    """The names of the objects of the copy of the SpliceAI2 score table with the build id `build_id`.

    They are in the order the copy tool writes them: the provenance first and the manifest last.
    """
    return [spliceai2_scores.object_name(build_id, file_name) for file_name in spliceai2_scores.file_names()]


def put_score_table(storage: fake_storage.FakeStorage, build_id: str) -> None:
    """Put a whole copy of the SpliceAI2 score table with the build id `build_id` into the resources bucket."""
    for name in score_table_objects(build_id):
        storage.put(RESOURCES_BUCKET, name, name.encode())


@contextlib.contextmanager
def reading(storage: fake_storage.FakeStorage) -> Iterator[object_storage.CloudStorage]:
    """The worker's storage client over `storage`, served on loopback for the block."""
    with fake_storage.serving(storage) as endpoint:
        reads = object_storage.CloudStorage(object_storage.connection_pool(connections=8), endpoint=endpoint)
        try:
            yield reads
        finally:
            reads.close()


@dataclasses.dataclass(frozen=True)
class Unmarked:
    """A status as the platform in front of the auth service answers it, without the servicer's mark.

    A caller that may not invoke the service gets PERMISSION_DENIED this way, and the service never sees the call.
    """

    code: grpc.StatusCode


Answer = auth_pb2.SessionContext | grpc.StatusCode | Unmarked


# The statuses the auth servicer marks as its own (`themis/services/auth/servicer.py`): its verdict on a token,
# and a stored record it cannot state. Its UNAVAILABLE on a stale ACL carries no mark.
_MARKED_BY_THE_SERVICE = frozenset({grpc.StatusCode.PERMISSION_DENIED, grpc.StatusCode.INTERNAL})


class AuthService(auth_pb2_grpc.AuthServicer):
    """An auth service whose `ResolveSession` gives `answer`: a session, or the status it fails with.

    A bare status code is the service's own status, marked where the real servicer marks it
    (`test_auth_service_contract.py` holds the worker to the real one). `Unmarked` is a code without the mark.

    Attributes:
        answer: What the next call gets; a test may change it between calls.
        stall_s: Seconds each call waits before it answers.
        calls: How often `ResolveSession` was called.
    """

    def __init__(self, answer: Answer, *, stall_s: float = 0) -> None:
        self.answer = answer
        self.stall_s = stall_s
        self.calls = 0

    @override
    async def ResolveSession(
        self, request: auth_pb2.ResolveTokenRequest, context: grpc.aio.ServicerContext
    ) -> auth_pb2.SessionContext:
        self.calls += 1
        assert request.session_token == SESSION_TOKEN
        await asyncio.sleep(self.stall_s)
        if isinstance(self.answer, Unmarked):
            await context.abort(self.answer.code, 'as the platform says')
        if isinstance(self.answer, grpc.StatusCode):
            if self.answer in _MARKED_BY_THE_SERVICE:
                await authored_status.abort(context, self.answer, 'as the auth service says')
            await context.abort(self.answer, 'as the auth service says')
        return self.answer

    @override
    async def GetAccess(
        self, request: auth_pb2.GetAccessRequest, context: grpc.aio.ServicerContext
    ) -> auth_pb2.GetAccessResponse:
        del request
        await context.abort(grpc.StatusCode.UNIMPLEMENTED, 'the worker never asks what a person may reach')


@contextlib.contextmanager
def auth_server(service: AuthService) -> Iterator[str]:
    """`service` on loopback; yields its target."""
    with in_process_grpc.serving_in_thread(
        lambda server: auth_pb2_grpc.add_AuthServicer_to_server(service, server)
    ) as target:
        yield target


@contextlib.contextmanager
def serving_auth(service: AuthService) -> Iterator[grpc.Channel]:
    """A channel to `service` on loopback."""
    with auth_server(service) as target, grpc.insecure_channel(target) as channel:
        yield channel


@contextlib.contextmanager
def reached_late(server: contextlib.AbstractContextManager[str]) -> Iterator[grpc.Channel]:
    """A channel whose first attempt to connect to its service fails, and whose next one reaches it.

    The channel connects when a call is first made on it, and a call that does not wait for a connection fails
    with that first attempt. The channel dials a link in front of the server (`loopback_link`), which refuses the
    one connection.

    Args:
        server: Serves for the block and yields its target, as `auth_server` does.
    """
    with (
        server as target,
        loopback_link.to(target, refusing=1) as link,
        grpc.insecure_channel(link.target, options=_QUICK_RECONNECT) as channel,
    ):
        yield channel


class Severable:
    """A channel to a service whose connection a test can take away.

    Attributes:
        channel: The channel, which dials a link in front of the service's server.
    """

    def __init__(self, channel: grpc.Channel, link: loopback_link.Link) -> None:
        """Connect `channel`, which dials `link`, and return once it has reported its connection.

        Raises:
            queue.Empty: The channel did not report a connection within `_REPORT_TIMEOUT_S`.
        """
        self.channel = channel
        self._link = link
        self._reported: queue.Queue[grpc.ChannelConnectivity] = queue.Queue()
        channel.subscribe(self._reported.put, try_to_connect=True)
        while self._reported.get(timeout=_REPORT_TIMEOUT_S) is not grpc.ChannelConnectivity.READY:
            pass

    def sever(self, *, refusing: int | None) -> None:
        """Take away the connection the channel has, and return once the channel has reported the loss.

        The channel connects again when a call is next made on it.

        Args:
            refusing: How many of its attempts to connect fail before the channel has a connection again; `None`
                has every one fail.

        Raises:
            queue.Empty: The channel did not report the loss within `_REPORT_TIMEOUT_S`.
        """
        self._link.cut(refusing=refusing)
        assert self._reported.get(timeout=_REPORT_TIMEOUT_S) is grpc.ChannelConnectivity.IDLE


@contextlib.contextmanager
def severable(server: contextlib.AbstractContextManager[str]) -> Iterator[Severable]:
    """A channel to `server`'s service that has its connection from the first, until a test takes it away.

    Args:
        server: Serves for the block and yields its target, as `auth_server` does.
    """
    with (
        server as target,
        loopback_link.to(target) as link,
        grpc.insecure_channel(link.target, options=_QUICK_RECONNECT) as channel,
    ):
        yield Severable(channel, link)


@contextlib.contextmanager
def serving_auth_service(bindings: Mapping[str, auth_harness.Stored]) -> Iterator[grpc.Channel]:
    """A channel to the real auth servicer, served as deployed.

    Args:
        bindings: What the token store binds each token to, or the error it raises for it. The ACL lists
            Project `ds-a` and no other.
    """
    document = {'format': 1, 'projects': {harness.PROJECT: {'managers': [auth_harness.JOHN], 'curators': []}}}
    backend = auth_harness.Backend(bindings, auth_harness.acl_version(document))
    acl = asyncio.run(
        acl_holder.AclHolder.load(
            backend.read_acl,
            read_timeout_seconds=auth_harness.READ_TIMEOUT_SECONDS,
            refresh_after_seconds=auth_harness.REFRESH_AFTER_SECONDS,
            staleness_limit_seconds=auth_harness.STALENESS_LIMIT_SECONDS,
            clock=auth_harness.Clock(),
            outcomes=auth_harness.unrecorded(),
        )
    )
    servicer = auth_servicer_mod.Servicer(backend, acl, operator=auth_harness.OPERATOR)
    authorizer = dataclasses.replace(
        auth_fixture.authorizer(), session_resolver=auth_servicer_mod.in_process_session_resolver(servicer)
    )
    with (
        in_process_grpc.serving_in_thread(
            lambda server: auth_pb2_grpc.add_AuthServicer_to_server(servicer, server),
            server_interceptors=(interceptor_mod.AuthInterceptor(authorizer),),
        ) as target,
        grpc.insecure_channel(target) as channel,
    ):
        yield channel


@contextlib.contextmanager
def sample_metadata_server(
    backend: backend_mod.SampleMetadataBackend, session: auth_pb2.SessionContext
) -> Iterator[str]:
    """The sample metadata service over `backend`, served as deployed; yields its target.

    The gate takes every caller for the sandbox job's account, since a loopback channel presents no ID token, and
    resolves `SESSION_TOKEN` to `session`.
    """

    async def session_resolver(session_token: str) -> auth_pb2.SessionContext:
        if session_token != SESSION_TOKEN:
            raise session_mod.UnresolvedSessionError
        return session

    authorizer = dataclasses.replace(
        auth_fixture.authorizer(),
        session_resolver=session_resolver,
        verify_caller=auth_fixture.caller_presumed(auth_fixture.SANDBOX_JOB_EMAIL),
    )
    servicer = servicer_mod.Servicer(backend, harness.labels())
    with in_process_grpc.serving_in_thread(
        lambda server: sample_metadata_pb2_grpc.add_SampleMetadataServicer_to_server(servicer, server),
        server_interceptors=(interceptor_mod.AuthInterceptor(authorizer),),
    ) as target:
        yield target


@contextlib.contextmanager
def serving_sample_metadata(
    backend: backend_mod.SampleMetadataBackend, session: auth_pb2.SessionContext
) -> Iterator[grpc.Channel]:
    """A channel to the sample metadata service as `sample_metadata_server` serves it."""
    with sample_metadata_server(backend, session) as target, grpc.insecure_channel(target) as channel:
        yield channel
