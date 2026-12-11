"""A stand-in for Metamist's GraphQL endpoint, for the adapter's tests.

It serves HTTP on the loopback interface and executes each query it receives over `SCHEMA`, the schema
that the pinned `metamist` client bundles. An answer therefore has the shape Metamist's would for that
query, and a field the schema does not hold is a GraphQL error. It honours no filter but the project's
name: it answers everything a test put under a node, and records the filters each field was asked
with. Every id and location is invented. Imported by the test modules as a module.

The `metamist` package is imported here for that schema file alone. It is a test dependency, and the
service's image holds neither it nor anything it brings.
"""

from __future__ import annotations

import contextlib
import dataclasses
import http.server
import json
import threading
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from typing import override

import graphql
from metamist import graphql as metamist_graphql

from themis.family_data import naming_template
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import metamist
from themis.testing import loopback

# The registry project of Project `ds-a` under `TEMPLATE`, and its storage.
PROJECT = 'ds-a'
TEMPLATE = '{project}-test'
REGISTRY_PROJECT = 'ds-a-test'
STORAGE = 'gs://example-ds-a'
TOKEN = 'an-identity-token-of-the-service'
AUTHORIZATION = f'Bearer {TOKEN}'
# The account Metamist takes the stand-in's caller for, as its errors name it.
CALLER = 'sample-metadata@example.org'

SCHEMA = graphql.build_schema(metamist_graphql.get_local_schema())

Node = dict[str, object]


def analysis(
    record_id: int,
    analysis_type: str,
    groups: Sequence[str],
    *,
    output: str | None = None,
    outputs: object = None,
    meta: Mapping[str, object] | None = None,
    status: str = 'COMPLETED',
    active: bool | None = True,
    registered_in: str = REGISTRY_PROJECT,
) -> Node:
    """An analysis over the sequencing groups `groups`, completed and active unless stated.

    `output` and `outputs` read back as Metamist shapes them for each way a record is registered. Given
    `output` alone, the record was registered as a plain string: `output` is that location and `outputs`
    the file's object. Given `outputs` alone, it was registered as file objects, and `output` is `''`.
    Given neither, it registered nothing: `output` is null and `outputs` an empty object.
    """
    if outputs is None:
        outputs = file_object(output) if output else {}
    elif output is None:
        output = ''
    return {
        'id': record_id,
        'type': analysis_type,
        'status': status,
        'active': active,
        'meta': dict(meta or {}),
        'output': output,
        'outputs': outputs,
        'project': {'name': registered_in},
        'sequencingGroups': [{'id': group_id} for group_id in groups],
    }


def file_object(path: str, **secondary_files: Node) -> Node:
    """A file as Metamist reads it back in `outputs`, with the secondary files registered with it by key.

    The fields are those of Metamist's output-file model, in its order.
    """
    dirname, _, basename = path.rpartition('/')
    nameroot, dot, extension = basename.rpartition('.')
    return {
        'id': 1,
        'parent_id': None,
        'path': path,
        'basename': basename,
        'dirname': f'{dirname}/',
        'nameroot': nameroot,
        'nameext': f'{dot}{extension}',
        'file_checksum': 'DG+fhg==',
        'size': 19,
        'meta': None,
        'valid': True,
        'secondary_files': dict(secondary_files),
    }


def sequencing_group(
    group_id: str, *analyses: Node, archived: bool | None = False, sequencing_type: str = 'genome'
) -> Node:
    return {'id': group_id, 'type': sequencing_type, 'archived': archived, 'analyses': list(analyses)}


def specimen(*groups: Node, active: bool | None = True) -> Node:
    """What Metamist calls a sample: the specimen that `groups` were sequenced from."""
    return {'active': active, 'sequencingGroups': list(groups)}


def participant(
    *groups: Node,
    participant_id: int = 1,
    external_id: str = 'inst-0000',
    phenotypes: Mapping[str, object] | None = None,
    held_in: str = REGISTRY_PROJECT,
) -> Node:
    """A participant with one active specimen that `groups` were sequenced from, or with no specimen."""
    return {
        'id': participant_id,
        'externalId': external_id,
        'phenotypes': dict(phenotypes or {}),
        'project': {'name': held_in},
        'samples': [specimen(*groups)] if groups else [],
    }


def family(
    family_id: int,
    *participants: Node,
    placed_in: str = REGISTRY_PROJECT,
    external_id: str = 'fam-00',
    description: str | None = None,
) -> Node:
    return {
        'id': family_id,
        'externalId': external_id,
        'description': description,
        'project': {'name': placed_in},
        'participants': list(participants),
    }


def pedigree_row(
    family_id: int,
    participant_id: int,
    *,
    father: int | None = None,
    mother: int | None = None,
    sex: object = None,
    affected: object = None,
) -> Node:
    """A pedigree row as Metamist writes it with both of its flags for external ids off."""
    return {
        'family_id': str(family_id),
        'individual_id': participant_id,
        'paternal_id': father,
        'maternal_id': mother,
        'sex': sex,
        'affected': affected,
        'notes': None,
    }


@dataclasses.dataclass(frozen=True)
class Received:
    """One request as it arrived."""

    path: str
    authorization: str | None
    query: str
    variables: Mapping[str, object]


@dataclasses.dataclass(frozen=True)
class Reply:
    """A reply sent as it is, in place of the query's execution.

    Attributes:
        status: The HTTP status.
        body: The bytes sent.
        location: The `Location` header, for a redirect.
        declared_length: The `Content-Length` announced where it is not the body's, which makes the
            connection close short of what was promised.
    """

    status: int
    body: bytes
    location: str | None = None
    declared_length: int | None = None


@dataclasses.dataclass
class Registry:
    """What the stand-in holds, how it replies, and what it was asked.

    Attributes:
        families: The families each registry project answers, by the project's name. A project that is
            no key here is answered as Metamist answers one that does not exist or in which the caller
            has no role: a GraphQL error that it could not find the project.
        no_read_role: The registry projects in which the caller has a role and none that reads, each
            answered with the GraphQL error Metamist has for that.
        pedigrees: The pedigree rows each registry project answers, by the project's name.
        participants: The participants each registry project answers as its own, by the project's name.
            A project that is no key here answers each participant its families hold that is held in
            it, once.
        reply: Set to have every request answered with it.
        stall: Set to have every request wait until the stand-in stops.
        hold: Set to have every request wait until `release` is called or the stand-in stops, and be
            answered then.
        process_seconds: Set to have every reply state it as Metamist's `X-Process-Time` header does:
            in milliseconds to one decimal place, with the unit.
        process_time_header: Set to have every reply carry this text as that header instead.
        received: Every request, in order.
        filters: The arguments each field was asked with, by field name, without the unset ones.
        most_open: The most requests that were open at one time. A request is open until the stand-in has
            its reply, also after its caller has closed it.
    """

    families: dict[str, list[Node]] = dataclasses.field(default_factory=dict)
    no_read_role: set[str] = dataclasses.field(default_factory=set)
    pedigrees: dict[str, list[Node]] = dataclasses.field(default_factory=dict)
    participants: dict[str, list[Node]] = dataclasses.field(default_factory=dict)
    reply: Reply | None = None
    stall: bool = False
    hold: bool = False
    process_seconds: float | None = None
    process_time_header: str | None = None
    received: list[Received] = dataclasses.field(default_factory=list)
    filters: dict[str, list[Mapping[str, object]]] = dataclasses.field(default_factory=dict)
    most_open: int = 0
    _open: int = 0
    _open_changed: threading.Condition = dataclasses.field(default_factory=threading.Condition)
    _released: threading.Event = dataclasses.field(default_factory=threading.Event)
    _stopped: threading.Event = dataclasses.field(default_factory=threading.Event)

    def _resolve(self, source: object, info: graphql.GraphQLResolveInfo, **arguments: object) -> object:
        stated = {
            name: {operator: operand for operator, operand in value.items() if operand is not None}
            if isinstance(value, dict)
            else value
            for name, value in arguments.items()
            if value is not None
        }
        if stated:
            self.filters.setdefault(info.field_name, []).append(stated)
        if info.parent_type.name == 'Query':
            name = arguments.get('name')
            if info.field_name != 'project' or not isinstance(name, str):
                raise graphql.GraphQLError(f'the stand-in answers no {info.field_name}')
            if name in self.no_read_role:
                # The wording of Metamist's `NoProjectAccess`.
                raise graphql.GraphQLError(
                    f'{CALLER} does not have reader access to resources from the following project(s), or they '
                    f'may not exist: {name!r}'
                )
            if name not in self.families:
                # The wording of the `NotFoundError` that Metamist's check of a project's name raises.
                raise graphql.GraphQLError(f'Could not find projects with names: "{name}"')
            return {'name': name, 'families': self.families[name], 'pedigree': self.pedigrees.get(name, [])}
        if not isinstance(source, dict):
            raise graphql.GraphQLError(f'{info.parent_type.name}.{info.field_name} is asked of no object')
        if info.parent_type.name == 'GraphQLProject' and info.field_name == 'participants':
            return self._participants(source['name'])
        return source.get(info.field_name)

    def _participants(self, name: str) -> list[Node]:
        """The participants of the registry project `name`: those stated for it, or else those its families hold."""
        if name in self.participants:
            return self.participants[name]
        held: dict[object, Node] = {}
        for family in self.families[name]:
            participants = family['participants']
            assert isinstance(participants, list)
            for participant in participants:
                if participant.get('project') == {'name': name}:
                    held.setdefault(participant['id'], participant)
        return list(held.values())

    def answer(self, received: Received) -> Reply:
        """The reply to one request: the canned one, or the query executed over what the registry holds."""
        self.received.append(received)
        with self._open_changed:
            self._open += 1
            self.most_open = max(self.most_open, self._open)
            self._open_changed.notify_all()
        try:
            if self.stall:
                self._stopped.wait()
            elif self.hold:
                self._released.wait()
            if self.reply is not None:
                return self.reply
            result = graphql.graphql_sync(
                SCHEMA,
                received.query,
                variable_values=dict(received.variables),
                field_resolver=self._resolve,
            )
            return Reply(200, json.dumps(result.formatted).encode())
        finally:
            with self._open_changed:
                self._open -= 1

    def wait_until_open(self, count: int, timeout_seconds: float) -> bool:
        """Wait for `count` requests to be open at one time.

        Returns:
            Whether they were within `timeout_seconds`.
        """
        with self._open_changed:
            return self._open_changed.wait_for(lambda: self._open >= count, timeout_seconds)

    def release(self) -> None:
        """Let every held request be answered, and hold none that arrives later."""
        self._released.set()

    def stop(self) -> None:
        self._stopped.set()
        self._released.set()


@contextlib.contextmanager
def serving(registry: Registry, *, keep_alive: bool = False) -> Iterator[str]:
    """Serve `registry` on a loopback port for the block, and yield its base URL.

    Args:
        registry: What the stand-in holds and how it replies.
        keep_alive: Whether a connection stays open for further requests. Otherwise the stand-in closes each
            connection after its one reply.
    """

    class Handler(http.server.BaseHTTPRequestHandler):
        # The handler closes a connection after one reply unless it speaks HTTP/1.1.
        protocol_version = 'HTTP/1.1' if keep_alive else 'HTTP/1.0'

        def do_POST(self) -> None:
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            reply = registry.answer(
                Received(
                    path=self.path,
                    authorization=self.headers.get('Authorization'),
                    query=payload['query'],
                    variables=payload.get('variables') or {},
                )
            )
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):  # the caller gave up waiting
                self.send_response(reply.status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(reply.declared_length or len(reply.body)))
                if reply.location is not None:
                    self.send_header('Location', reply.location)
                if registry.process_time_header is not None:
                    self.send_header('X-Process-Time', registry.process_time_header)
                elif registry.process_seconds is not None:
                    # Metamist's own formatting, from its `add_process_time_header` middleware.
                    self.send_header('X-Process-Time', f'{round(registry.process_seconds * 1000, 1)}ms')
                self.end_headers()
                self.wfile.write(reply.body)

        @override
        def log_message(self, format: str, *args: object) -> None:
            del format, args

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    server.block_on_close = False
    # `shutdown` returns within one poll interval.
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_address[1]}'
    finally:
        registry.stop()
        server.shutdown()
        server.server_close()
        thread.join()


@contextlib.contextmanager
def unused_url() -> Iterator[str]:
    """The base URL of a loopback port that nothing listens on, for the block: no other process is given the port."""
    with loopback.held_port() as port:
        yield f'http://127.0.0.1:{port}'


@contextlib.asynccontextmanager
async def backend(
    base_url: str,
    *,
    template: str = TEMPLATE,
    authorization: Callable[[], str] = lambda: AUTHORIZATION,
    timeout_seconds: float = 10.0,
    max_open_requests: int = 8,
) -> AsyncIterator[metamist.MetamistBackend]:
    """The adapter pointed at the stand-in at `base_url`, on the client the service builds, for the block."""
    async with metamist.http_client() as http_client:
        yield metamist.MetamistBackend(
            http_client=http_client,
            graphql_url=f'{base_url}/graphql',
            registry_project=naming_template.NamingTemplate.parse(template),
            authorization=authorization,
            timeout_seconds=timeout_seconds,
            max_open_requests=max_open_requests,
        )


class OpenedForEachCall(backend_mod.SampleMetadataBackend):
    """The adapter at `base_url`, opened inside whichever event loop a call runs in."""

    def __init__(self, base_url: str) -> None:
        self._base_url = base_url

    @override
    async def list_project_families(self, project_id: str) -> list[backend_mod.ListedFamily]:
        async with backend(self._base_url) as opened:
            return await opened.list_project_families(project_id)

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        async with backend(self._base_url) as opened:
            return await opened.list_family_file_locations(project_id, family_ids)

    @override
    async def describe_family(self, project_id: str, family_id: str) -> backend_mod.FamilyDescription | None:
        async with backend(self._base_url) as opened:
            return await opened.describe_family(project_id, family_id)
