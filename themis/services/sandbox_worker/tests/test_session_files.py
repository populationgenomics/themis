"""What an execution's guest can read when it starts, and what each failure at the start leads to.

Each failure is a case under a name that says what happened. The auth service answers as a case tells it, the
sample metadata service is the real one over a seeded registry, and storage is a stand-in for its API that the
worker's own client reads, so the statuses a case meets are the ones the services send.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import datetime
import enum
import functools
import logging
import re
import time
from collections.abc import Callable, Iterator, Sequence
from typing import override

import grpc
import pytest

from themis.reference_data import panelapp_australia_snapshot, spliceai2_scores
from themis.rpc import auth_pb2
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import fixture, metamist
from themis.services.sample_metadata.tests import harness
from themis.services.sandbox_worker import (
    connection_wait,
    file_checks,
    launch_gate,
    object_storage,
    panelapp_australia,
    reference_data,
    session_files,
    session_scope,
)
from themis.services.sandbox_worker.tests import dataset_fakes, fake_storage

# How long a stalling service takes, well past the deadline a test gives the worker's call. A call without its
# deadline would wait this long and then succeed.
_STALL_S = 5.0
# Stamps of snapshots of PanelApp Australia either side of the one `dataset_fakes.put_reference` puts.
_AN_EARLIER_STAMP = panelapp_australia_snapshot.stamp(
    panelapp_australia_snapshot.parse_stamp(dataset_fakes.SNAPSHOT_STAMP) - datetime.timedelta(days=7)
)
_A_LATER_STAMP = panelapp_australia_snapshot.stamp(
    panelapp_australia_snapshot.parse_stamp(dataset_fakes.SNAPSHOT_STAMP) + datetime.timedelta(days=1)
)
# A build of the SpliceAI2 score table other than the one `dataset_fakes.put_reference` puts and the code pins.
_ANOTHER_BUILD_ID = 'fedcba9876543210'


class _NoAnswerBackend(harness.FilesOnlyBackend):
    """A registry that gives no usable answer."""

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        raise backend_mod.RegistryUnavailableError('the registry is down')


class _NoAnswerAtFirstBackend(harness.FilesOnlyBackend):
    """The toy dataset's registry, which gives no usable answer to its first request and answers every later one."""

    def __init__(self) -> None:
        self._registry = fixture.backend_from_seed(harness.toy_seed(), source='test')
        self._asked_before = False

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        if not self._asked_before:
            self._asked_before = True
            raise backend_mod.RegistryUnavailableError('the registry is down')
        return await self._registry.list_family_file_locations(project_id, family_ids)


class _RecordTwiceBackend(harness.FilesOnlyBackend):
    """A registry adapter that breaks the port's contract, which the service answers with INTERNAL."""

    def __init__(self) -> None:
        self._registry = fixture.backend_from_seed(harness.toy_seed(), source='test')

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        answered = await self._registry.list_family_file_locations(project_id, family_ids)
        return {
            family_id: dataclasses.replace(family, records=family.records * 2) for family_id, family in answered.items()
        }


class _NotingBackend(harness.FilesOnlyBackend):
    """A registry that notes each request for file locations and leaves the answer to another."""

    def __init__(self, registry: backend_mod.SampleMetadataBackend, asked: list[Sequence[str]]) -> None:
        self._registry = registry
        self._asked = asked

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        self._asked.append(family_ids)
        return await self._registry.list_family_file_locations(project_id, family_ids)


class _Reached(enum.Enum):
    """When the worker's channel to a service gets its connection.

    Attributes:
        AT_ONCE: At the channel's first attempt to connect.
        LATE: At its second attempt: the first is refused.
        NEVER: Nothing listens where the channel leads.
        NOT_AGAIN: Before the worker's first call. The worker's first wait between two attempts at a call takes
            the connection away, and no later attempt to connect brings one back.
        AGAIN_LATE: As `NOT_AGAIN`, but for the channel's second attempt to connect after the loss, which brings
            a connection back.
    """

    AT_ONCE = enum.auto()
    LATE = enum.auto()
    NEVER = enum.auto()
    NOT_AGAIN = enum.auto()
    AGAIN_LATE = enum.auto()


@dataclasses.dataclass
class _Scene:
    """One start: what the auth service answers, what the registry holds, and what storage holds. A case changes a part.

    Attributes:
        auth: What `ResolveSession` answers.
        dataset: The seeded dataset of Project `ds-a`.
        backend: The registry adapter; `None` builds the fixture one over `dataset`.
        storage: Storage, holding an object for every file the toy dataset registers and the reference data.
        auth_reached: When the worker's channel to the auth service gets its connection.
        sample_metadata_reached: The same for the sample metadata service.
        auth_stall_s: Seconds the auth service waits before it answers.
        deadline_s: The deadline of the worker's call to the sample metadata service.
        registry_asked: The families each request to the registry named, in the order the requests came.
        waits: The seconds of each wait the worker asked for between two attempts at that call. None is slept.
    """

    auth: dataset_fakes.Answer = dataclasses.field(default_factory=lambda: harness.family_session('f-7'))
    dataset: dict[str, object] = dataclasses.field(default_factory=harness.toy_dataset)
    backend: backend_mod.SampleMetadataBackend | None = None
    storage: fake_storage.FakeStorage = dataclasses.field(default_factory=fake_storage.FakeStorage)
    auth_reached: _Reached = _Reached.AT_ONCE
    sample_metadata_reached: _Reached = _Reached.AT_ONCE
    auth_stall_s: float = 0
    deadline_s: float = 5
    registry_asked: list[Sequence[str]] = dataclasses.field(default_factory=list)
    waits: list[float] = dataclasses.field(default_factory=list)

    def __post_init__(self) -> None:
        dataset_fakes.put_objects(self.storage, harness.toy_dataset())
        dataset_fakes.put_reference(self.storage)

    def session(self) -> auth_pb2.SessionContext:
        """The session the sample metadata service resolves the worker's claim to."""
        return self.auth if isinstance(self.auth, auth_pb2.SessionContext) else harness.family_session('f-7')

    def asked_of(self, bucket: str) -> list[fake_storage.Asked]:
        """The requests storage received for `bucket`."""
        return [asked for asked in self.storage.asked if f'/b/{bucket}/' in asked.path]


@dataclasses.dataclass(frozen=True)
class _Started:
    served: session_files.SessionFiles
    auth: dataset_fakes.AuthService


def _nothing() -> None:
    """What a wait does to a connection that stays."""


@dataclasses.dataclass(frozen=True)
class _Dialled:
    """The worker's channel to a service.

    Attributes:
        channel: The channel.
        at_the_first_wait: What the worker's first wait between two attempts at a call does to its connection.
    """

    channel: grpc.Channel
    at_the_first_wait: Callable[[], None] = _nothing


@contextlib.contextmanager
def _channel(reached: _Reached, server: contextlib.AbstractContextManager[str]) -> Iterator[_Dialled]:
    """The worker's channel to the service that `server` serves once it is entered, and yields the target of."""
    match reached:
        case _Reached.AT_ONCE:
            with server as target, grpc.insecure_channel(target) as channel:
                yield _Dialled(channel)
        case _Reached.LATE:
            with dataset_fakes.reached_late(server) as channel:
                yield _Dialled(channel)
        case _Reached.NEVER:
            with grpc.insecure_channel(dataset_fakes.UNREACHABLE) as channel:
                yield _Dialled(channel)
        case _Reached.NOT_AGAIN:
            with dataset_fakes.severable(server) as severable:
                yield _Dialled(severable.channel, functools.partial(severable.sever, refusing=None))
        case _Reached.AGAIN_LATE:
            with dataset_fakes.severable(server) as severable:
                yield _Dialled(severable.channel, functools.partial(severable.sever, refusing=1))


def _start(scene: _Scene) -> _Started:
    """Run the start over `scene`.

    Raises:
        Exception: Whatever `files_at_start` raises.
    """
    registry = scene.backend or fixture.backend_from_seed(harness.seed({harness.PROJECT: scene.dataset}), source='test')
    backend = _NotingBackend(registry, scene.registry_asked)
    auth = dataset_fakes.AuthService(scene.auth, stall_s=scene.auth_stall_s)
    token, deadline_s = dataset_fakes.SESSION_TOKEN, scene.deadline_s
    with (
        _channel(scene.auth_reached, dataset_fakes.auth_server(auth)) as auth_dialled,
        _channel(
            scene.sample_metadata_reached, dataset_fakes.sample_metadata_server(backend, scene.session())
        ) as sample_metadata_dialled,
        dataset_fakes.reading(scene.storage) as reads,
    ):

        def wait(seconds: float) -> None:
            if not scene.waits:
                sample_metadata_dialled.at_the_first_wait()
            scene.waits.append(seconds)

        served = session_files.files_at_start(
            resolver=session_scope.SessionResolver(auth_dialled.channel, token),
            locations=session_files.FamilyFileLocations(
                sample_metadata_dialled.channel, token, timeout=deadline_s, wait=wait
            ),
            template=dataset_fakes.TEMPLATE,
            reads=reads,
            resources_bucket=dataset_fakes.RESOURCES_BUCKET,
        )
    return _Started(served, auth)


def _dataset_files(served: session_files.SessionFiles) -> dict[str, object_storage.PinnedObject]:
    """The dataset's part of the file map: every file but the reference data's."""
    return {
        guest_path: pinned
        for guest_path, pinned in served.files.items()
        if guest_path not in dataset_fakes.REFERENCE_GUEST_PATHS
    }


def test_a_family_scope_maps_every_file_of_the_scopes_families_and_nothing_else() -> None:
    scene = _Scene()
    started = _start(scene)
    by_guest_path = _dataset_files(started.served)
    # Family f-7 of the toy dataset: 9 indexed file sets and two sets of tables, of 3 and 6 files.
    assert len(by_guest_path) == 27
    assert '/data/f-7/s-712/s-712.cram' in by_guest_path
    assert '/data/f-7/annotation-tables-57/variants.parquet' in by_guest_path
    assert all(path.startswith('/data/f-7/') for path in by_guest_path)  # nothing of family f-8
    # Each entry is one object of the Project's storage, under the name the registry holds.
    bucket = dataset_fakes.STORAGE.name
    assert all(pinned.bucket == bucket for pinned in by_guest_path.values())
    assert by_guest_path['/data/f-7/s-712/s-712.cram'].name == 'cram/inst-0042.cram'
    # A file of a set of tables keeps its own name in the guest, a table or not.
    tables = 'tables/genome/fam-19'
    assert by_guest_path['/data/f-7/annotation-tables-57/tables.md'].name == f'{tables}/tables.md'
    assert by_guest_path['/data/f-7/annotation-tables-57/manifest.json'].name == f'{tables}/manifest.json'
    assert isinstance(started.served.gate, launch_gate.LaunchGate)
    # Beside the family's files the map holds the reference data, and nothing else.
    assert set(started.served.files) - set(by_guest_path) == set(dataset_fakes.REFERENCE_GUEST_PATHS)


def test_each_file_is_mapped_at_the_generation_storage_held_when_the_execution_started() -> None:
    scene = _Scene()
    started = _start(scene)
    pinned = started.served.files['/data/f-7/s-712/s-712.cram']
    # A replacement after the start has another generation, which the map does not follow.
    replaced = scene.storage.put(pinned.bucket, pinned.name, b'a rerun')
    assert pinned.generation != replaced
    assert pinned.size == len(pinned.name)


@pytest.mark.parametrize(
    'session',
    [harness.family_session('f-7'), harness.empty_scope_session()],
    ids=['a family scope', 'the empty scope'],
)
def test_every_scopes_map_holds_the_reference_genome_under_its_fixed_names(session: auth_pb2.SessionContext) -> None:
    # The genome is no family's and no Project's, so no scope decides whether a session reads it.
    started = _start(_Scene(auth=session))
    genome, index = (started.served.files[guest_path] for guest_path in dataset_fakes.GENOME_GUEST_PATHS)
    # Each is one object of the resources bucket, under the name the mirror gives it.
    assert (genome.bucket, genome.name) == (dataset_fakes.RESOURCES_BUCKET, dataset_fakes.REFERENCE.fasta_object)
    assert (index.bucket, index.name) == (dataset_fakes.RESOURCES_BUCKET, dataset_fakes.REFERENCE.index_object)


@dataclasses.dataclass
class _FilelessResource:
    """A resource of reference data that has no file.

    Attributes:
        id: The resource's id.
        directory: The directory of the resources bucket its objects would lie under.
    """

    id: str = 'fileless'
    directory: str = 'toy/fileless'

    def files(
        self, *, bucket: str, reads: object_storage.CloudStorage, deadline: float
    ) -> Sequence[reference_data.ReferenceFile]:
        del bucket, reads, deadline
        return ()


@pytest.mark.parametrize(
    'make_resources',
    [lambda: (), lambda: (_FilelessResource(),)],
    ids=['no resource', 'a resource with no file'],
)
def test_a_map_without_any_file_is_a_fault_that_says_what_the_reference_data_owes_every_session(
    monkeypatch: pytest.MonkeyPatch, make_resources: Callable[[], Sequence[reference_data.Resource]]
) -> None:
    # A resource may have no file, and the empty scope adds none. The proof of the file channel
    # reads a file of the map, so a map without one is refused here and never reaches it.
    monkeypatch.setattr(session_files, 'REFERENCE_DATA', make_resources())
    scene = _Scene(auth=harness.empty_scope_session(), sample_metadata_reached=_Reached.NEVER)
    with pytest.raises(session_files.EmptyFileMapError, match='holds no file') as fault:
        _start(scene)
    assert 'reference data has to give every session at least one' in str(fault.value)


def test_a_familys_files_alone_make_a_map_the_start_accepts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_files, 'REFERENCE_DATA', (_FilelessResource(),))
    started = _start(_Scene())
    assert started.served.files
    assert all(guest_path.startswith('/data/f-7/') for guest_path in started.served.files)


def test_a_resources_bucket_that_refuses_the_account_is_a_fault_where_no_resource_has_a_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Storage is asked about the bucket whatever the resources answer, so the fault does not wait for a resource
    # that has a file.
    monkeypatch.setattr(session_files, 'REFERENCE_DATA', (_FilelessResource(),))
    scene = _Scene()
    scene.storage.refuse(dataset_fakes.RESOURCES_BUCKET)
    with pytest.raises(reference_data.ReferenceFaultError, match='refuses the sandbox account'):
        _start(scene)


def test_the_map_holds_the_objects_of_the_reference_data_and_nothing_else_of_the_resources_bucket() -> None:
    # The bucket holds every reference mirror and build of the deployment, every earlier snapshot, and every
    # build of the score table that was ever copied in.
    scene = _Scene()
    scene.storage.put(dataset_fakes.RESOURCES_BUCKET, 'reference/another/genome.fa', b'another assembly')
    dataset_fakes.put_snapshot(scene.storage, _AN_EARLIER_STAMP)
    dataset_fakes.put_score_table(scene.storage, _ANOTHER_BUILD_ID)
    started = _start(scene)
    of_the_bucket = [p.name for p in started.served.files.values() if p.bucket == dataset_fakes.RESOURCES_BUCKET]
    # Of the pinned build, the map holds every object but the first, which says where the copy came from.
    provenance, *of_the_score_table = dataset_fakes.score_table_objects(dataset_fakes.SCORE_TABLE_BUILD_ID)
    assert provenance.endswith('/provenance.json')
    assert sorted(of_the_bucket) == sorted(
        [
            dataset_fakes.REFERENCE.fasta_object,
            dataset_fakes.REFERENCE.index_object,
            *dataset_fakes.snapshot_objects(dataset_fakes.SNAPSHOT_STAMP),
            *of_the_score_table,
        ]
    )


@pytest.mark.parametrize('scope', [('f-7',), ()], ids=['a family scope', 'the empty scope'])
def test_every_session_reads_the_build_of_the_score_table_that_the_code_pins(
    scope: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = _Scene(auth=harness.family_session(*scope))
    dataset_fakes.put_score_table(scene.storage, _ANOTHER_BUILD_ID)
    monkeypatch.setattr(spliceai2_scores, 'PINNED_BUILD_ID', _ANOTHER_BUILD_ID)
    started = _start(scene)
    assert set(started.served.files) - set(_dataset_files(started.served)) == set(dataset_fakes.REFERENCE_GUEST_PATHS)
    of_the_table = [started.served.files[guest_path].name for guest_path in dataset_fakes.SCORE_TABLE_GUEST_PATHS]
    assert of_the_table == dataset_fakes.score_table_objects(_ANOTHER_BUILD_ID)[1:]


@pytest.mark.parametrize('scope', [('f-7',), ()], ids=['a family scope', 'the empty scope'])
def test_every_session_reads_the_newest_snapshot_of_panelapp_that_the_bucket_holds(scope: tuple[str, ...]) -> None:
    scene = _Scene(auth=harness.family_session(*scope))
    dataset_fakes.put_snapshot(scene.storage, _AN_EARLIER_STAMP)
    dataset_fakes.put_snapshot(scene.storage, _A_LATER_STAMP)
    started = _start(scene)
    assert set(started.served.files) - set(_dataset_files(started.served)) == set(dataset_fakes.REFERENCE_GUEST_PATHS)
    of_the_snapshot = [started.served.files[guest_path].name for guest_path in dataset_fakes.SNAPSHOT_GUEST_PATHS]
    assert of_the_snapshot == dataset_fakes.snapshot_objects(_A_LATER_STAMP)


def test_the_empty_scope_maps_the_reference_data_alone_and_asks_neither_the_registry_nor_a_projects_storage(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The sample metadata service would answer such a session, so being out of reach proves it was not asked.
    scene = _Scene(auth=harness.empty_scope_session(), sample_metadata_reached=_Reached.NEVER)
    with caplog.at_level(logging.INFO, logger=session_files.__name__):
        started = _start(scene)
    assert set(started.served.files) == set(dataset_fakes.REFERENCE_GUEST_PATHS)
    # No launch waits on a check of the session: who reads reference data is not the session's access to decide.
    assert started.served.gate is None
    assert scene.registry_asked == []
    assert scene.asked_of(dataset_fakes.STORAGE.name) == []
    # What the start costs every session in requests to storage: one for the bucket, one that lists the
    # snapshots of PanelApp Australia, and one for each file.
    assert len(scene.storage.asked) == dataset_fakes.REFERENCE_REQUESTS
    assert scene.asked_of(dataset_fakes.RESOURCES_BUCKET) == scene.storage.asked
    assert started.auth.calls == 1
    assert "the session's data scope names no family" in caplog.text


def test_a_family_scope_whose_families_have_no_file_sets_maps_the_reference_data_alone() -> None:
    scene = _Scene(dataset=harness.dataset({'f-7': harness.family('s-711')}, []))
    started = _start(scene)
    assert set(started.served.files) == set(dataset_fakes.REFERENCE_GUEST_PATHS)
    # The guest reads no file of a dataset, so no launch waits on a check of the session.
    assert started.served.gate is None
    assert len(scene.registry_asked) == 1


class _StallingBackend(harness.FilesOnlyBackend):
    """A registry that answers after the worker's deadline."""

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        await asyncio.sleep(_STALL_S)
        return {}


def _deadline_exceeded(scene: _Scene) -> None:
    """Run the start over a `scene` that stalls, and require the call's own deadline to have ended it."""
    started = time.monotonic()
    with pytest.raises(grpc.RpcError) as fault:
        _start(scene)
    assert isinstance(fault.value, grpc.Call)
    assert fault.value.code() is grpc.StatusCode.DEADLINE_EXCEEDED
    assert time.monotonic() - started < _STALL_S


def test_an_auth_service_that_stalls_is_a_fault_at_the_starts_deadline_for_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_files, 'RESOLVE_TIMEOUT_S', 0.2)
    _deadline_exceeded(_Scene(auth_stall_s=_STALL_S))


def test_the_calls_wait_out_a_cold_start_and_the_services_own_deadline() -> None:
    # Both services scale to zero, and the sample metadata service gives its registry request a deadline of its
    # own. A worker that gave up first would never see the service's account of a registry that ran into it.
    assert session_files.REGISTRY_REQUEST_S == metamist.REQUEST_TIMEOUT_SECONDS
    assert session_files.RESOLVE_TIMEOUT_S > session_files.COLD_START_S
    assert session_files.LIST_TIMEOUT_S > session_files.COLD_START_S + metamist.REQUEST_TIMEOUT_SECONDS
    # Either call waits for its connection, which comes at one of the channel's attempts to connect. gRPC lets the
    # wait between two attempts run a fifth over its bound, and the longest still ends inside the margin.
    assert 1.2 * session_files.RECONNECT_WAIT_S < session_files._ANSWER_MARGIN_S
    # The bound on the whole start is the sum of its steps', so no step is cut short by it. Storage is asked
    # whether a bucket can be read twice: the Project's storage, and the resources bucket.
    steps = (
        session_files.RESOLVE_TIMEOUT_S,
        session_files.STORAGE_TIMEOUT_S,
        session_files.LIST_TIMEOUT_S,
        session_files.CHECKS_TIMEOUT_S,
        session_files.STORAGE_TIMEOUT_S,
        session_files.REFERENCE_CHECKS_TIMEOUT_S,
    )
    assert sum(steps) == session_files.START_TIMEOUT_S


class _StoppedClock:
    """Stands in for the `time` module in `session_files`: a clock that stays at the reading it was made at.

    A step's deadline is then that reading plus the step's bound, whatever the steps before it took.
    """

    def __init__(self) -> None:
        self.now = time.monotonic()

    def monotonic(self) -> float:
        return self.now


_DATASET_BOUNDS = [
    (dataset_fakes.STORAGE.name, session_files.STORAGE_TIMEOUT_S),
    ('the checks of the dataset files', session_files.CHECKS_TIMEOUT_S),
]
_REFERENCE_BOUNDS = [
    (dataset_fakes.RESOURCES_BUCKET, session_files.STORAGE_TIMEOUT_S),
    ('the checks of the reference files', session_files.REFERENCE_CHECKS_TIMEOUT_S),
]


@pytest.mark.parametrize(
    ('session', 'expected'),
    [
        (harness.family_session('f-7'), [*_DATASET_BOUNDS, *_REFERENCE_BOUNDS]),
        (harness.empty_scope_session(), _REFERENCE_BOUNDS),
    ],
    ids=['a family scope', 'the empty scope'],
)
def test_each_request_about_a_bucket_and_each_run_of_checks_has_its_own_bound(
    monkeypatch: pytest.MonkeyPatch, session: auth_pb2.SessionContext, expected: list[tuple[str, float]]
) -> None:
    # For the empty scope the request about the resources bucket is the start's first to storage, and waits for
    # the account's token and a connection as well. It has the bound of the request about a Project's storage in
    # every start, and the checks of the reference files, which follow it, keep their shorter one.
    clock = _StoppedClock()
    monkeypatch.setattr(session_files, 'time', clock)
    bounds: list[tuple[str, float]] = []
    probe = file_checks.require_readable

    def noted_probe(reads: object_storage.CloudStorage, bucket: str, *, deadline: float) -> None:
        bounds.append((bucket, deadline - clock.now))
        probe(reads, bucket, deadline=deadline)

    def noted(step: str, checks: Callable[..., dict[str, object_storage.PinnedObject]]) -> Callable[..., object]:
        def noted_checks(*args: object, deadline: float, **kwargs: object) -> dict[str, object_storage.PinnedObject]:
            bounds.append((step, deadline - clock.now))
            return checks(*args, deadline=deadline, **kwargs)

        return noted_checks

    monkeypatch.setattr(file_checks, 'require_readable', noted_probe)
    monkeypatch.setattr(
        file_checks, 'checked_files', noted('the checks of the dataset files', file_checks.checked_files)
    )
    monkeypatch.setattr(
        reference_data, 'checked_files', noted('the checks of the reference files', reference_data.checked_files)
    )
    _start(_Scene(auth=session))
    assert [step for step, _ in bounds] == [step for step, _ in expected]
    assert [bound for _, bound in bounds] == pytest.approx([bound for _, bound in expected])


def test_a_sample_metadata_service_that_stalls_is_a_fault_at_the_calls_deadline() -> None:
    _deadline_exceeded(_Scene(backend=_StallingBackend(), deadline_s=0.2))


@pytest.mark.parametrize(
    'make_scene',
    [lambda: _Scene(auth_reached=_Reached.LATE), lambda: _Scene(sample_metadata_reached=_Reached.LATE)],
    ids=['the auth service', 'the sample metadata service'],
)
def test_a_service_reached_only_after_a_failed_attempt_to_connect_still_answers_the_start(
    make_scene: Callable[[], _Scene], caplog: pytest.LogCaptureFixture
) -> None:
    # A fresh worker's first connections can come late. Each call waits for its own inside its deadline.
    scene = make_scene()
    started = _start(scene)
    assert '/data/f-7/s-712/s-712.cram' in _dataset_files(started.served)
    # The wait is the call's own: each service was asked once, and no further attempt was made.
    assert started.auth.calls == 1
    assert len(scene.registry_asked) == 1
    assert scene.waits == []
    assert _retry_lines(caplog) == []


def test_an_auth_service_not_reached_within_the_starts_deadline_for_it_is_a_fault_that_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(session_files, 'RESOLVE_TIMEOUT_S', 0.3)
    with pytest.raises(connection_wait.ServiceNotReachedError, match='the auth service could not be reached') as fault:
        _start(_Scene(auth_reached=_Reached.NEVER))
    assert 'within 0.3 s' in str(fault.value)


def test_a_sample_metadata_service_not_reached_within_the_calls_deadline_is_a_fault_without_a_further_attempt(
    caplog: pytest.LogCaptureFixture,
) -> None:
    scene = _Scene(sample_metadata_reached=_Reached.NEVER, deadline_s=0.3)
    started = time.monotonic()
    with pytest.raises(
        connection_wait.ServiceNotReachedError, match='the sample metadata service could not be reached'
    ) as fault:
        _start(scene)
    assert 'within 0.3 s' in str(fault.value)
    # The one attempt had the whole deadline to wait in, and nothing follows it.
    assert 0.3 <= time.monotonic() - started < _STALL_S
    assert scene.waits == []
    assert _retry_lines(caplog) == []


def test_storage_that_stalls_under_the_checks_is_a_fault_at_their_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_files, 'CHECKS_TIMEOUT_S', 0.2)
    scene = _Scene()
    # Every answer for an object waits, and the probe of the storage before them does not.
    pin = object_storage.CloudStorage.pin

    def slow_pin(reads: object_storage.CloudStorage, bucket: str, name: str) -> object_storage.PinnedObject:
        time.sleep(0.5)
        return pin(reads, bucket, name)

    monkeypatch.setattr(object_storage.CloudStorage, 'pin', slow_pin)
    started = time.monotonic()
    with pytest.raises(TimeoutError, match='deadline'):
        _start(scene)
    assert time.monotonic() - started < _STALL_S


@dataclasses.dataclass(frozen=True)
class _Verdict:
    """A row whose outcome is a verdict: which one, and what its message has to name."""

    verdict: session_files.Verdict
    names: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class _Fault:
    """A row whose outcome is a fault: the error that propagates."""

    error: type[Exception]
    code: grpc.StatusCode | None = None


def _two_active_crams(scene: _Scene) -> None:
    records = scene.dataset['records']
    assert isinstance(records, list)
    records.append(harness.indexed('24', harness.ALIGNED_READS, ['s-712'], 'cram/inst-0042-rerun.cram'))


def _too_many_file_sets(scene: _Scene) -> None:
    sets = [harness.indexed(str(1000 + n), harness.SV_CALLS, ['s-712'], f'sv/{n}.vcf.gz') for n in range(129)]
    scene.dataset = harness.dataset({'f-7': harness.family('s-712')}, sets)


def _too_many_files(scene: _Scene) -> None:
    names = ['manifest.json', *(f't{n}.parquet' for n in range(15))]
    families = {f'f-{n}': harness.family(f's-{n}') for n in (1, 2)}
    sets = [harness.tables(f'{n}{k:03}', [f's-{n}'], names) for n in (1, 2) for k in range(65)]
    scene.dataset = harness.dataset(families, sets)
    scene.auth = harness.family_session('f-1', 'f-2')


def _missing_index(scene: _Scene) -> None:
    records = scene.dataset['records']
    assert isinstance(records, list)
    # Registered and never written: the storage holds no object under these names.
    records.append(harness.indexed('43', harness.SV_CALLS, ['s-712'], 'sv/never-written.vcf.gz'))


def _set(**changes: object) -> Callable[[_Scene], None]:
    def change(scene: _Scene) -> None:
        for name, value in changes.items():
            setattr(scene, name, value)

    return change


def _storage(act: Callable[[fake_storage.FakeStorage], object]) -> Callable[[_Scene], None]:
    def change(scene: _Scene) -> None:
        act(scene.storage)

    return change


def _without_the_projects_storage(scene: _Scene) -> None:
    scene.storage = fake_storage.FakeStorage()
    dataset_fakes.put_reference(scene.storage)


def _without_the_resources_bucket(scene: _Scene) -> None:
    scene.storage = fake_storage.FakeStorage()
    dataset_fakes.put_objects(scene.storage, harness.toy_dataset())


def _without_a_snapshot(scene: _Scene) -> None:
    for name in dataset_fakes.snapshot_objects(dataset_fakes.SNAPSHOT_STAMP):
        scene.storage.remove(dataset_fakes.RESOURCES_BUCKET, name)


_PROJECT_STORAGE = dataset_fakes.STORAGE.name
_RESOURCES = dataset_fakes.RESOURCES_BUCKET
_REFERENCE = dataset_fakes.REFERENCE
_PANELS_OBJECT, _ENTRIES_OBJECT, _MANIFEST_OBJECT = dataset_fakes.snapshot_objects(dataset_fakes.SNAPSHOT_STAMP)
_A_SCORE_FILE_OBJECT = spliceai2_scores.object_name(dataset_fakes.SCORE_TABLE_BUILD_ID, 'indel/chr7.parquet')

# Each failure at the start, with what makes it happen and the outcome it has to have.
_FAILURES: dict[str, tuple[Callable[[_Scene], None], _Verdict | _Fault]] = {
    'The auth service refuses the session token': (
        _set(auth=grpc.StatusCode.PERMISSION_DENIED),
        _Verdict(session_files.Verdict.SESSION_TOKEN, ('session token',)),
    ),
    # Without the auth service's mark the refusal is the platform's, of the worker's own call: a missing right to
    # invoke the service must not end every session's work item.
    "The platform refuses the worker's call to the auth service": (
        _set(auth=dataset_fakes.Unmarked(grpc.StatusCode.PERMISSION_DENIED)),
        _Fault(grpc.RpcError, grpc.StatusCode.PERMISSION_DENIED),
    ),
    "The auth service cannot read the session's stored record": (
        _set(auth=grpc.StatusCode.INTERNAL),
        _Verdict(session_files.Verdict.SESSION_RECORD, ('stored record',)),
    ),
    'The auth service fails without saying that the stored record is at fault': (
        _set(auth=dataset_fakes.Unmarked(grpc.StatusCode.INTERNAL)),
        _Fault(grpc.RpcError, grpc.StatusCode.INTERNAL),
    ),
    'The auth service says it cannot answer now': (
        _set(auth=grpc.StatusCode.UNAVAILABLE),
        _Fault(grpc.RpcError, grpc.StatusCode.UNAVAILABLE),
    ),
    'The platform finds no identity on the call to the auth service': (
        _set(auth=dataset_fakes.Unmarked(grpc.StatusCode.UNAUTHENTICATED)),
        _Fault(grpc.RpcError, grpc.StatusCode.UNAUTHENTICATED),
    ),
    'The resolved session states no data scope': (
        _set(auth=harness.scopeless_session()),
        _Verdict(session_files.Verdict.NO_DATA_SCOPE, ('no data scope',)),
    ),
    "The Project's storage refuses the sandbox account": (
        _storage(lambda storage: storage.refuse(_PROJECT_STORAGE)),
        _Verdict(session_files.Verdict.PROJECT_STORAGE, ("Project 'ds-a'",)),
    ),
    "The Project's storage does not exist under its name": (
        _without_the_projects_storage,
        _Verdict(session_files.Verdict.PROJECT_STORAGE, ("Project 'ds-a'",)),
    ),
    'The sample metadata service reports a fault in one file set, such as two active CRAMs': (
        _two_active_crams,
        _Verdict(session_files.Verdict.REGISTRY_RECORDS, ('s-712', 'FILE_SET_KIND_ALIGNED_READS')),
    ),
    'A family has more file sets than the sample metadata service will list': (
        _too_many_file_sets,
        _Verdict(session_files.Verdict.REGISTRY_RECORDS, ("'f-7'", '128')),
    ),
    "The scope's families have more files than a session may read": (
        _too_many_files,
        _Verdict(session_files.Verdict.REGISTRY_RECORDS, ('2048',)),
    ),
    "A file fails one of the worker's checks": (
        _missing_index,
        _Verdict(session_files.Verdict.FILE_CHECK, ('it exists in that storage as an object', "file set '43'")),
    ),
    'Storage fails in any other way': (
        _storage(lambda storage: storage.failing.append(501)),
        _Fault(object_storage.StorageFaultError),
    ),
    # A 401 is about the token the request carried, which a fresh spawn gets anew, and not about the Project.
    "Storage does not take the worker's token": (
        _storage(lambda storage: storage.failing.append(401)),
        _Fault(object_storage.StorageFaultError),
    ),
    'The sample metadata service is reachable and the registry gives it no usable answer': (
        _set(backend=_NoAnswerBackend()),
        _Fault(grpc.RpcError, grpc.StatusCode.UNAVAILABLE),
    ),
    # The reference data is the deployment's to hold and to grant, and no session's records name it: a
    # failure to read it is never a verdict, whichever way it fails.
    "The resources bucket lacks the reference genome's FASTA": (
        _storage(lambda storage: storage.remove(_RESOURCES, _REFERENCE.fasta_object)),
        _Fault(reference_data.ReferenceFaultError),
    ),
    "The resources bucket lacks the index of the reference genome's FASTA": (
        _storage(lambda storage: storage.remove(_RESOURCES, _REFERENCE.index_object)),
        _Fault(reference_data.ReferenceFaultError),
    ),
    'The resources bucket holds no snapshot of PanelApp Australia': (
        _without_a_snapshot,
        _Fault(reference_data.ReferenceFaultError),
    ),
    "The resources bucket lacks a table's file of the snapshot of PanelApp Australia": (
        _storage(lambda storage: storage.remove(_RESOURCES, _ENTRIES_OBJECT)),
        _Fault(reference_data.ReferenceFaultError),
    ),
    'The resources bucket holds a manifest of PanelApp Australia under a prefix that is no stamp': (
        _storage(lambda storage: storage.put(_RESOURCES, _MANIFEST_OBJECT.replace('T', ' '))),
        _Fault(reference_data.ReferenceFaultError),
    ),
    "The resources bucket lacks a chromosome's file of the pinned build of the SpliceAI2 score table": (
        _storage(lambda storage: storage.remove(_RESOURCES, _A_SCORE_FILE_OBJECT)),
        _Fault(reference_data.ReferenceFaultError),
    ),
    'The resources bucket refuses the sandbox account': (
        _storage(lambda storage: storage.refuse(_RESOURCES)),
        _Fault(reference_data.ReferenceFaultError),
    ),
    'The resources bucket does not exist under its name': (
        _without_the_resources_bucket,
        _Fault(reference_data.ReferenceFaultError),
    ),
}


@pytest.mark.parametrize('failure', _FAILURES)
def test_a_failure_at_the_start_is_a_verdict_or_a_fault(failure: str) -> None:
    arrange, outcome = _FAILURES[failure]
    scene = _Scene()
    arrange(scene)
    if isinstance(outcome, _Verdict):
        with pytest.raises(session_files.StartVerdictError) as verdict:
            _start(scene)
        assert verdict.value.verdict is outcome.verdict
        message = str(verdict.value)
        assert all(name in message for name in outcome.names), message
        # A verdict is shown to a curator as it is: it never says where a file lies.
        assert dataset_fakes.STORAGE.name not in message
        # Every verdict falls before the reference data's turn, so the resources bucket was never asked.
        assert scene.asked_of(_RESOURCES) == []
    else:
        with pytest.raises(outcome.error) as fault:
            _start(scene)
        assert not isinstance(fault.value, session_files.StartVerdictError)
        if outcome.code is not None:
            assert isinstance(fault.value, grpc.Call)
            assert fault.value.code() is outcome.code


def test_a_start_fails_while_the_code_pins_no_build_of_the_score_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spliceai2_scores, 'PINNED_BUILD_ID', None)
    scene = _Scene(auth=harness.empty_scope_session(), sample_metadata_reached=_Reached.NEVER)
    with pytest.raises(RuntimeError, match=r'set PINNED_BUILD_ID in themis/reference_data/spliceai2_scores\.py'):
        _start(scene)


_REFERENCE_FAULTS = [
    failure
    for failure, (_, outcome) in _FAILURES.items()
    if isinstance(outcome, _Fault) and outcome.error is reference_data.ReferenceFaultError
]


@pytest.mark.parametrize('failure', _REFERENCE_FAULTS)
def test_reference_data_that_cannot_be_read_is_a_fault_for_a_session_of_the_empty_scope_too(failure: str) -> None:
    # Reference data is served to every session, so its fault ends the start of one that reads no family's file.
    arrange, _ = _FAILURES[failure]
    scene = _Scene(auth=harness.empty_scope_session(), sample_metadata_reached=_Reached.NEVER)
    arrange(scene)
    with pytest.raises(reference_data.ReferenceFaultError):
        _start(scene)
    assert scene.asked_of(dataset_fakes.STORAGE.name) == []


def _retry_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The lines the worker logged about a further attempt to list the file locations."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == session_files.__name__ and record.levelno == logging.WARNING
    ]


def test_an_unavailable_answer_is_followed_by_an_attempt_whose_answer_is_the_file_map(
    caplog: pytest.LogCaptureFixture,
) -> None:
    scene = _Scene(backend=_NoAnswerAtFirstBackend(), deadline_s=session_files.LIST_TIMEOUT_S)
    started = _start(scene)
    assert '/data/f-7/s-712/s-712.cram' in _dataset_files(started.served)
    assert len(scene.registry_asked) == 2
    assert scene.waits == [session_files.LIST_RETRY_WAIT_S]
    (line,) = _retry_lines(caplog)
    assert f'attempt 1 of {session_files.LIST_RETRIES + 1}' in line
    assert 'UNAVAILABLE' in line
    # The line names neither the session nor a family of its scope.
    assert dataset_fakes.SESSION_TOKEN not in line
    assert 'f-7' not in line


def test_unavailable_at_every_attempt_is_the_fault_once_the_attempts_are_used_up(
    caplog: pytest.LogCaptureFixture,
) -> None:
    scene = _Scene(backend=_NoAnswerBackend(), deadline_s=session_files.LIST_TIMEOUT_S)
    with pytest.raises(grpc.RpcError) as fault:
        _start(scene)
    assert isinstance(fault.value, grpc.Call)
    assert fault.value.code() is grpc.StatusCode.UNAVAILABLE
    assert len(scene.registry_asked) == session_files.LIST_RETRIES + 1
    assert scene.waits == [session_files.LIST_RETRY_WAIT_S] * session_files.LIST_RETRIES
    assert len(_retry_lines(caplog)) == session_files.LIST_RETRIES


def test_an_unavailable_answer_late_in_the_deadline_is_the_fault_without_a_further_attempt(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # What the deadline leaves after the wait is less than a running service may take to answer.
    scene = _Scene(backend=_NoAnswerBackend(), deadline_s=session_files.LIST_RETRY_WAIT_S + 1)
    with pytest.raises(grpc.RpcError) as fault:
        _start(scene)
    assert isinstance(fault.value, grpc.Call)
    assert fault.value.code() is grpc.StatusCode.UNAVAILABLE
    assert len(scene.registry_asked) == 1
    assert scene.waits == []
    assert _retry_lines(caplog) == []


def test_a_further_attempt_waits_for_its_connection_as_the_first_does(caplog: pytest.LogCaptureFixture) -> None:
    # The service answers the first attempt with UNAVAILABLE. The connection is gone by the second, and the
    # channel's first attempt to connect again fails. An attempt that did not wait would end there, and leave the
    # answer to a third.
    scene = _Scene(
        backend=_NoAnswerAtFirstBackend(),
        sample_metadata_reached=_Reached.AGAIN_LATE,
        deadline_s=session_files.LIST_TIMEOUT_S,
    )
    started = _start(scene)
    assert '/data/f-7/s-712/s-712.cram' in _dataset_files(started.served)
    assert len(scene.registry_asked) == 2
    assert scene.waits == [session_files.LIST_RETRY_WAIT_S]
    assert len(_retry_lines(caplog)) == 1


def test_a_service_not_reached_at_a_further_attempt_is_a_fault_that_says_what_was_left_of_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A further attempt follows when the deadline leaves it what a running service takes to answer, here 0.1 s.
    monkeypatch.setattr(session_files, '_RUNNING_SERVICE_ANSWER_S', 0.1)
    monkeypatch.setattr(session_files, 'LIST_RETRY_WAIT_S', 0.0)
    scene = _Scene(backend=_NoAnswerBackend(), sample_metadata_reached=_Reached.NOT_AGAIN, deadline_s=0.6)
    with pytest.raises(
        connection_wait.ServiceNotReachedError, match='the sample metadata service could not be reached'
    ) as fault:
        _start(scene)
    # The service answered the first attempt, with UNAVAILABLE. The second had the rest of the step's deadline,
    # which the fault does not pass off as the deadline.
    assert len(scene.registry_asked) == 1
    assert scene.waits == [0.0]
    assert re.search(r'within the 0\.\d s that were left of 0\.6 s', str(fault.value))


def test_a_fault_in_the_registrys_records_is_the_verdict_after_the_one_attempt(
    caplog: pytest.LogCaptureFixture,
) -> None:
    scene = _Scene(deadline_s=session_files.LIST_TIMEOUT_S)
    _two_active_crams(scene)
    with pytest.raises(session_files.StartVerdictError) as verdict:
        _start(scene)
    assert verdict.value.verdict is session_files.Verdict.REGISTRY_RECORDS
    assert len(scene.registry_asked) == 1
    assert scene.waits == []
    assert _retry_lines(caplog) == []


def test_a_status_other_than_unavailable_is_the_fault_after_the_one_attempt(
    caplog: pytest.LogCaptureFixture,
) -> None:
    scene = _Scene(backend=_RecordTwiceBackend(), deadline_s=session_files.LIST_TIMEOUT_S)
    with pytest.raises(grpc.RpcError) as fault:
        _start(scene)
    assert isinstance(fault.value, grpc.Call)
    assert fault.value.code() is grpc.StatusCode.INTERNAL
    assert len(scene.registry_asked) == 1
    assert scene.waits == []
    assert _retry_lines(caplog) == []


@pytest.mark.parametrize(
    ('lacking', 'resource_id'),
    [
        (dataset_fakes.REFERENCE.fasta_object, dataset_fakes.REFERENCE.id),
        (dataset_fakes.REFERENCE.index_object, dataset_fakes.REFERENCE.id),
        (_PANELS_OBJECT, panelapp_australia.SNAPSHOT.id),
        (_ENTRIES_OBJECT, panelapp_australia.SNAPSHOT.id),
    ],
    ids=['the FASTA', 'its index', "the snapshot's panels", "the snapshot's entries"],
)
def test_a_missing_file_of_the_reference_data_is_named_to_the_operator(lacking: str, resource_id: str) -> None:
    scene = _Scene()
    scene.storage.remove(_RESOURCES, lacking)
    with pytest.raises(reference_data.ReferenceFaultError, match='it exists in that storage') as fault:
        _start(scene)
    # The object's name tells whoever reads the log what the mirror, or the snapshot under a manifest, lacks.
    assert lacking in str(fault.value)
    assert repr(resource_id) in str(fault.value)


def test_a_verdict_on_the_stored_record_repeats_nothing_the_auth_service_said() -> None:
    # The record is what is malformed, so no value from it, and no text built around one, goes into the verdict.
    with pytest.raises(session_files.StartVerdictError) as verdict:
        _start(_Scene(auth=grpc.StatusCode.INTERNAL))
    assert 'as the auth service says' not in str(verdict.value)


def test_a_session_that_stops_resolving_between_the_two_calls_is_a_fault_a_fresh_spawn_settles() -> None:
    # The sample metadata service's gate denies a claim whose session does not resolve; the next spawn's own
    # ResolveSession is what reads that as a verdict.
    scene = _Scene()
    backend = fixture.backend_from_seed(harness.toy_seed(), source='test')
    with (
        dataset_fakes.serving_auth(dataset_fakes.AuthService(harness.family_session('f-7'))) as auth_channel,
        dataset_fakes.serving_sample_metadata(backend, harness.family_session('f-7')) as sample_metadata_channel,
        dataset_fakes.reading(scene.storage) as reads,
        pytest.raises(grpc.RpcError) as fault,
    ):
        session_files.files_at_start(
            resolver=session_scope.SessionResolver(auth_channel, dataset_fakes.SESSION_TOKEN),
            locations=session_files.FamilyFileLocations(sample_metadata_channel, 'a-token-that-stopped-resolving'),
            template=dataset_fakes.TEMPLATE,
            reads=reads,
            resources_bucket=dataset_fakes.RESOURCES_BUCKET,
        )
    assert isinstance(fault.value, grpc.Call)
    assert fault.value.code() is grpc.StatusCode.PERMISSION_DENIED


def test_a_session_whose_project_id_is_no_slug_is_a_fault_before_storage_is_asked_anything() -> None:
    session = harness.family_session('f-7', project='../ds-a')
    scene = _Scene()
    with (
        dataset_fakes.serving_auth(dataset_fakes.AuthService(session)) as channel,
        dataset_fakes.reading(scene.storage) as reads,
        pytest.raises(ValueError, match='slug'),
    ):
        session_files.files_at_start(
            resolver=session_scope.SessionResolver(channel, dataset_fakes.SESSION_TOKEN),
            locations=session_files.FamilyFileLocations(channel, dataset_fakes.SESSION_TOKEN),
            template=dataset_fakes.TEMPLATE,
            reads=reads,
            resources_bucket=dataset_fakes.RESOURCES_BUCKET,
        )
    assert scene.storage.asked == []
