"""The sample registry at a site running Metamist: the port answered from Metamist's GraphQL API.

`docs/design/family-data.md` §"At a site running Metamist" gives the mapping. A Themis sample is a
sequencing group that is not archived, and its id is the sequencing group's. A file record is an analysis
that is completed and active, of a type `_RECORD_TYPES` maps to a kind, registered in the family's own
registry project. The adapter walks from a family to its participants, to the sequencing groups of
their active specimens (what Metamist calls samples), to the analyses that cover those, and answers each
analysis with every sequencing group it lists, archived ones included. Every id it answers is the one
Metamist assigned, which is what the contract keys a family, a sample and a file set by.

One call of a port method is one request: a GraphQL POST of `QUERY` for the files of any number of
families, of `DESCRIBE_QUERY` for one family's description, or of `LIST_QUERY` for the families of a
whole registry project, with no retry. One deadline covers the call's wait for a request slot, its token
and the request. The request carries an identity token of the service's own account, which the proxy in
front of Metamist demands. A test checks each query against the schema that Metamist's Python client
publishes; the service itself does not use that client.

A call is one span, `metamist.graphql`. Under it, `metamist.id_token` covers the call's identity token, which
is minted at the platform's metadata server when none is held or the held one nears its expiry. Where the
request opens a connection, the TCP connection and the TLS handshake are each a span under the call's too.
A span of work that failed has an error status and the type of the error as `error.type`, and holds nothing
of the error's text. No span holds the token, its audience or the registry's address.

A Project's listing reads three lists of the registry project and joins them here: its families, its
pedigree rows, and its participants with the sequencing groups of their active specimens. A pedigree row
places a participant in a family and holds their parents, sex and affected status. A listing holds every
family of the registry project, and is read in one request. By Metamist's query code the request costs
it six SQL statements, its check of the account's access included, whatever the number of families
(`docs/design/project-families.md` §"What a listing costs the registry").

A family's description reads the family's own fields, each participant's, and the family's pedigree
rows, which hold a participant's parents, sex and affected status. Of a participant's phenotype values
it reads four keys, the terms present and absent, the age of onset and the notes, and no other.

The Project a family is stated to belong to is read from the registry's answer: the registry project the
answer places the family in, read back through the deployment's naming template. A family the answer
places in a registry project that the template yields for no Project is left out.

A Project has no dataset where Metamist answers that it finds no registry project of the name the
template gives the Project. Metamist answers so for a project that does not exist and for one in which
the service's account has no role, and the adapter cannot tell the two apart either.

What the registry answered is judged in two places. An answer the adapter cannot read as the query's is
no usable answer, and so is every failure to get one. Three answers are unreadable: one of another shape
than Metamist's schema states, one that holds two different records under one id, and one that leaves
unstated whether a sequencing group is archived, without which nothing says whether the group is a
sample. The schema allows that null, and Metamist's own model of a sequencing group does not. A record
that registers no file where its kind needs one is passed on with an empty location there, for the
service to refuse as a fault if the record is one it offers. A participant about whom the records
themselves hold a fault is passed on as a faulty member, for the service to refuse by the participant's
id: one with a sex or affected status that is no code Metamist defines, one held in another registry
project than the family, and one the pedigree names and the family does not list.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import os
import re
import urllib.parse
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from typing import override

import anyio
import google.auth.exceptions
import httpx2
from opentelemetry import trace
from opentelemetry.util import types as attribute_types

from themis.clients import id_token
from themis.family_data import naming_template
from themis.rpc import sample_metadata_pb2
from themis.services.sample_metadata import backend as backend_mod

URL_VAR = 'THEMIS_SAMPLE_METADATA_METAMIST_URL'
AUDIENCE_VAR = 'THEMIS_SAMPLE_METADATA_METAMIST_AUDIENCE'
REGISTRY_PROJECT_TEMPLATE_VAR = 'THEMIS_SAMPLE_METADATA_REGISTRY_PROJECT_TEMPLATE'

# One deadline for a call's wait for a request slot, its token, connection, request and answer.
REQUEST_TIMEOUT_SECONDS = 30.0
# Within that deadline, how long a connection may take to open.
CONNECT_TIMEOUT_SECONDS = 10.0
# The requests held open at once; a call beyond them waits for a slot, inside its own deadline.
MAX_OPEN_REQUESTS = 8

_GRAPHQL_PATH = '/graphql'
_OPERATION = 'FamilyFileRecords'
_DESCRIBE_OPERATION = 'DescribeFamily'
_LIST_OPERATION = 'ProjectFamilies'
_COMPLETED = 'COMPLETED'
# The key under which a file object in `outputs` holds the files registered as secondary to it.
_SECONDARY_FILES = 'secondary_files'
# The other fields of Metamist's output-file model, which a file object in `outputs` carries. No key
# of them holds a further output.
_FILE_OBJECT_FIELDS = frozenset(
    {'id', 'parent_id', 'path', 'basename', 'dirname', 'nameroot', 'nameext', 'file_checksum', 'size', 'meta', 'valid'}
)
_NO_FIELDS: frozenset[str] = frozenset()
# How deep the objects of one record's `outputs` are read. Metamist nests them by the keys they were
# registered under, which are a few levels at most.
_MAX_OUTPUTS_DEPTH = 16
_OK = 200
_REFUSED = frozenset({401, 403})
_FIRST_ERROR_STATUS = 400

# A family's id is a GraphQL `Int`, so only a canonical decimal up to 2**31 - 1 names one.
_FAMILY_ID = re.compile(r'[1-9][0-9]{0,9}')
_MAX_FAMILY_ID = 2**31 - 1
# What a GraphQL error is kept of: of its path the first steps, each a field name of at most 32
# characters or a list index, and of its message the first characters.
_FIELD_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,31}')
_PATH_STEPS = 12
_MAX_PATH_INDEX = 2**31 - 1
_DROPPED_STEP = '?'
_CUT_PATH = '...'
# The response header in which Metamist reports how long it worked on a request: milliseconds to one
# decimal place, with the unit, such as `123.4ms`.
_PROCESS_TIME_HEADER = 'X-Process-Time'
_MILLISECONDS = re.compile(r'([0-9]{1,9}(?:\.[0-9]{1,3})?)ms')
# The span attribute that value is recorded under, as a number of milliseconds.
PROCESS_TIME_ATTRIBUTE = 'metamist.process_time_ms'
# The phases of opening a connection, by the name the HTTP client's `trace` extension reports each under, with
# the span each is recorded as.
_CONNECTION_PHASES = {
    'connection.connect_tcp': 'metamist.connect_tcp',
    'connection.start_tls': 'metamist.start_tls',
}
_PHASE_STARTED = 'started'
# The two states a phase ends in: with its result, or with the exception that the event's `exception` holds.
_PHASE_ENDED = frozenset({'complete', 'failed'})
_ERROR_TYPE = 'error.type'
# How Metamist's error opens for a registry project that does not exist or in which the account has no
# role. It words the two alike, so that it does not disclose which projects exist.
_NO_SUCH_PROJECT = 'Could not find projects with names:'
# How many of the GraphQL errors of one answer go to the log, and how much of each message.
_LOGGED_ERRORS = 10
_LOGGED_MESSAGE_CHARACTERS = 500

_logger = logging.getLogger(__name__)
_TRACER = trace.get_tracer(__name__)


@dataclasses.dataclass(frozen=True)
class _RecordType:
    """One analysis type that is a kind of file set, and where its record holds the set's files.

    Attributes:
        analysis_type: Metamist's name for the analysis type.
        kind: The contract's kind.
        index_suffix: For a kind of one file and its index: what the index's name ends in. The record's
            one file is the file, and the index is the secondary file registered with it under that
            suffix, or lies at the file's location plus the suffix where none is (`_indexed_file`).
            `None` for annotation tables, whose files are the record's `outputs`, each under its own key.
        meta: The values a record's `meta` has to hold for the type to mean this kind.
    """

    analysis_type: str
    kind: sample_metadata_pb2.FileSetKind
    index_suffix: str | None
    meta: tuple[tuple[str, str], ...] = ()


_RECORD_TYPES = (
    _RecordType('cram', sample_metadata_pb2.FILE_SET_KIND_ALIGNED_READS, '.crai'),
    _RecordType('gvcf', sample_metadata_pb2.FILE_SET_KIND_GENOME_VCF, '.tbi'),
    _RecordType(
        'vcf', sample_metadata_pb2.FILE_SET_KIND_SHORT_TANDEM_REPEAT_CALLS, '.tbi', meta=(('variant_type', 'tr'),)
    ),
    _RecordType('sv', sample_metadata_pb2.FILE_SET_KIND_STRUCTURAL_VARIANT_CALLS, '.tbi'),
    _RecordType('cnv', sample_metadata_pb2.FILE_SET_KIND_COPY_NUMBER_CALLS, '.tbi'),
    _RecordType('family-annotation-tables', sample_metadata_pb2.FILE_SET_KIND_ANNOTATION_TABLES, None),
)

# No filter is left to the registry's default. Three state a rule of docs/design/family-data.md:
#   sequencingGroups(activeOnly)   a sample is a sequencing group that is not archived
#   analyses(status, active)       a file set is an analysis record that is completed and active
#   analyses(type)                 a record whose type maps to no kind is no file set
# Two state a rule that is this adapter's and that the design doc does not carry:
#   samples(active)                an inactive specimen is ignored, so its sequencing groups are no samples
#   analyses(project)              a family's records are those registered in its own registry project
# One only narrows the request:
#   families(id)                   the families asked about
# The answer is still read for each property a filter names, so a record or a sequencing group counts
# only if the answer says it does. The selection is 8 levels deep, under the registry's limit of 10.
QUERY = """
query FamilyFileRecords($project: String!, $familyIds: [Int!]!, $types: [String!]!) {
  project(name: $project) {
    families(id: {in_: $familyIds}) {
      id
      project { name }
      participants {
        samples(active: {eq: true}) {
          active
          sequencingGroups(activeOnly: {eq: true}) {
            id
            archived
            analyses(
              project: {eq: $project}
              type: {in_: $types}
              status: {eq: COMPLETED}
              active: {eq: true}
            ) {
              id
              type
              status
              active
              meta
              output
              outputs
              project { name }
              sequencingGroups { id }
            }
          }
        }
      }
    }
  }
}
"""


# One family's description, in one request. It differs from `QUERY` in two ways. It asks for the
# family's and each participant's own fields. And it asks for the family's pedigree rows, which alone
# hold a participant's parents: with both `replaceWith…` flags off, a row names the family and its
# participants by the ids Metamist assigned, and the flags' defaults would put external ids there.
# Its filters on a family's records are `QUERY`'s. The selection is 8 levels deep.
DESCRIBE_QUERY = """
query DescribeFamily($project: String!, $familyIds: [Int!]!, $types: [String!]!) {
  project(name: $project) {
    pedigree(
      internalFamilyIds: $familyIds
      replaceWithParticipantExternalIds: false
      replaceWithFamilyExternalIds: false
      includeParticipantsNotInFamilies: false
    )
    families(id: {in_: $familyIds}) {
      id
      externalId
      description
      project { name }
      participants {
        id
        externalId
        phenotypes
        project { name }
        samples(active: {eq: true}) {
          active
          sequencingGroups(activeOnly: {eq: true}) {
            id
            type
            archived
            analyses(
              project: {eq: $project}
              type: {in_: $types}
              status: {eq: COMPLETED}
              active: {eq: true}
            ) {
              id
              type
              status
              active
              meta
              output
              outputs
              project { name }
              sequencingGroups { id }
            }
          }
        }
      }
    }
  }
}
"""

# The families of one registry project with their members, in one request. Nothing in it is confined to
# some families: `participants` has no filter by family. The pedigree's flags are `DESCRIBE_QUERY`'s, and
# so are the filters on a participant's specimens and their sequencing groups, which the answer is read
# back for in the same way. No analysis is asked for. The selection is 5 levels deep.
LIST_QUERY = """
query ProjectFamilies($project: String!) {
  project(name: $project) {
    pedigree(
      replaceWithParticipantExternalIds: false
      replaceWithFamilyExternalIds: false
      includeParticipantsNotInFamilies: false
    )
    families {
      id
      externalId
      project { name }
    }
    participants {
      id
      externalId
      samples(active: {eq: true}) {
        active
        sequencingGroups(activeOnly: {eq: true}) {
          type
          archived
        }
      }
    }
  }
}
"""

# The keys of a participant's `phenotypes` that are read, as Metamist's import of individual metadata
# writes them. Every other key stays behind.
_TERMS_PRESENT_KEY = 'HPO Terms (present)'
_TERMS_ABSENT_KEY = 'HPO Terms (absent)'
_AGE_OF_ONSET_KEY = 'Age of Onset'
_NOTES_KEY = 'Individual Notes'
# Metamist's codes in a pedigree row. A null is a participant for whom none is recorded.
_SEXES = {
    None: sample_metadata_pb2.SEX_UNKNOWN,
    0: sample_metadata_pb2.SEX_UNKNOWN,
    1: sample_metadata_pb2.SEX_MALE,
    2: sample_metadata_pb2.SEX_FEMALE,
}
_AFFECTED_STATUSES = {
    None: sample_metadata_pb2.AFFECTED_STATUS_UNKNOWN,
    -9: sample_metadata_pb2.AFFECTED_STATUS_UNKNOWN,
    0: sample_metadata_pb2.AFFECTED_STATUS_UNKNOWN,
    1: sample_metadata_pb2.AFFECTED_STATUS_UNAFFECTED,
    2: sample_metadata_pb2.AFFECTED_STATUS_AFFECTED,
}


class _MalformedAnswerError(Exception):
    """The registry's answer cannot be read as the query's. The message names a field and no value."""


def _mark_failed(span: trace.Span, error: BaseException) -> None:
    """Record that the work `span` covers failed: an error status and the error's type, with nothing of its text."""
    span.set_attribute(_ERROR_TYPE, f'{type(error).__module__}.{type(error).__qualname__}')
    span.set_status(trace.StatusCode.ERROR)


@contextlib.contextmanager
def _span(name: str, attributes: Mapping[str, attribute_types.AttributeValue] | None = None) -> Iterator[trace.Span]:
    """A span over the block, which an exception out of the block marks failed."""
    # OpenTelemetry's default recording puts an exception's message and its chained stack trace on the span, and
    # misses a cancellation.
    with _TRACER.start_as_current_span(
        name, attributes=attributes, record_exception=False, set_status_on_exception=False
    ) as span:
        try:
            yield span
        except BaseException as error:
            _mark_failed(span, error)
            raise


class _ConnectionSpans:
    """Records the opening of one request's connection: a span for each phase, under the span current at its start.

    The HTTP client reports each phase's start and its end, and reports neither for a request that it sends on a
    connection its pool holds already. A phase that fails, or that the call's deadline cuts off, ends with an
    error status and the error's type. The address and the error's text are not recorded.

    The client awaits the hook inside the request, so an exception out of it would fail the request. An event
    the hook cannot place is therefore ignored: one of another phase, one in a state it does not know, and the
    end of a phase whose start it was not given.
    """

    def __init__(self) -> None:
        self._open: dict[str, trace.Span] = {}

    async def on_event(self, event: str, info: Mapping[str, object]) -> None:
        """Take one event of the client's `trace` extension, which names a phase and how far it has got."""
        phase, _, state = event.rpartition('.')
        if phase not in _CONNECTION_PHASES:
            return
        if state == _PHASE_STARTED:
            self._open[phase] = _TRACER.start_span(_CONNECTION_PHASES[phase])
            return
        if state not in _PHASE_ENDED:
            return
        span = self._open.pop(phase, None)
        if span is None:
            return
        error = info.get('exception')
        if isinstance(error, BaseException):
            _mark_failed(span, error)
        span.end()


def http_client() -> httpx2.AsyncClient:
    """The client the adapter's requests go out on, for its owner to hold open while it serves.

    Redirects are not followed: the only address a request goes to is the configured one. The pool
    holds a connection for each request that may be open at once.
    """
    return httpx2.AsyncClient(
        timeout=httpx2.Timeout(REQUEST_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
        limits=httpx2.Limits(max_connections=MAX_OPEN_REQUESTS, max_keepalive_connections=MAX_OPEN_REQUESTS),
        follow_redirects=False,
    )


class MetamistBackend(backend_mod.SampleMetadataBackend):
    """Metamist, asked as the service's own account for one registry project a call."""

    def __init__(
        self,
        *,
        http_client: httpx2.AsyncClient,
        graphql_url: str,
        registry_project: naming_template.NamingTemplate,
        authorization: Callable[[], str],
        timeout_seconds: float,
        max_open_requests: int,
    ) -> None:
        """Hold what a call needs; nothing is requested until one is made.

        Args:
            http_client: The client requests go out on. Its owner closes it.
            graphql_url: The address of Metamist's GraphQL endpoint.
            registry_project: The deployment's template for a Project's name in the registry.
            authorization: Answers the `Authorization` value that carries an identity token of the
                service's own account for the registry's audience. Blocking; called once a call, on a
                thread.
            timeout_seconds: The deadline of one call's token, connection, request and answer.
            max_open_requests: How many requests are held open at once.
        """
        self._http_client = http_client
        self._graphql_url = graphql_url
        self._registry_project = registry_project
        self._authorization = authorization
        self._timeout_seconds = timeout_seconds
        self._open_requests = asyncio.Semaphore(max_open_requests)

    @override
    async def list_project_families(self, project_id: str) -> list[backend_mod.ListedFamily]:
        registry_project = self._registry_project_name(project_id)
        answer = await self._ask(_LIST_OPERATION, LIST_QUERY, {'project': registry_project})
        try:
            return _listed_families(answer, self._registry_project)
        except _MalformedAnswerError as e:
            raise backend_mod.RegistryUnavailableError(f"the registry's answer is malformed: {e}") from e

    def _registry_project_name(self, project_id: str) -> str:
        """The name of the registry project that holds the dataset of the Project `project_id`.

        Raises:
            backend_mod.RegistryUnavailableError: The Project has no id to name one by.
        """
        try:
            return self._registry_project.name_of(project_id)
        except ValueError as e:
            raise backend_mod.RegistryUnavailableError('a Project without an id names no registry project') from e

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        registry_project = self._registry_project_name(project_id)
        asked = {family_id for family_id in family_ids if _names_a_family(family_id)}
        if not asked:
            return {}
        variables = {
            'project': registry_project,
            'familyIds': sorted(int(family_id) for family_id in asked),
            'types': _record_type_names(),
        }
        answer = await self._ask(_OPERATION, QUERY, variables)
        try:
            return _families(answer, asked, self._registry_project)
        except _MalformedAnswerError as e:
            raise backend_mod.RegistryUnavailableError(f"the registry's answer is malformed: {e}") from e

    @override
    async def describe_family(self, project_id: str, family_id: str) -> backend_mod.FamilyDescription | None:
        registry_project = self._registry_project_name(project_id)
        if not _names_a_family(family_id):
            return None
        variables = {'project': registry_project, 'familyIds': [int(family_id)], 'types': _record_type_names()}
        answer = await self._ask(_DESCRIBE_OPERATION, DESCRIBE_QUERY, variables)
        try:
            return _description(answer, family_id, self._registry_project)
        except _MalformedAnswerError as e:
            raise backend_mod.RegistryUnavailableError(f"the registry's answer is malformed: {e}") from e

    async def _ask(self, operation: str, query: str, variables: Mapping[str, object]) -> object:
        """Send `query` once with `variables`, and return the answer's `data`.

        The deadline starts before the wait for a request slot, so a call behind stalled ones fails in its
        own time. The deadline is a cancel scope of anyio's, because `asyncio.timeout` can lose it. The HTTP
        client opens a connection inside a scope of anyio's and cancels that scope itself once the
        connection is open. If `asyncio.timeout` cancels the task at the same moment, the scope treats the
        cancellation as the one it asked for and drops it, and the call waits for the client's read
        timeout. A scope of anyio's around the call cancels the call again until it has left the scope.

        A failure whose own text may repeat what the registry sent is raised without it as a cause.

        Raises:
            backend_mod.RegistryUnavailableError: Whatever kept a usable answer from arriving.
        """
        try:
            # The span ends inside the `try`, so it is marked with the type of the error as it was raised.
            with _span('metamist.graphql', {'graphql.operation.name': operation}) as span:
                with anyio.fail_after(self._timeout_seconds):
                    async with self._open_requests:
                        response = await self._request(query, variables)
                process_time_ms = _process_time_ms(response)
                if process_time_ms is not None:
                    span.set_attribute(PROCESS_TIME_ATTRIBUTE, process_time_ms)
                return _data(response)
        except backend_mod.RegistryUnavailableError:
            raise
        except TimeoutError as e:
            raise backend_mod.RegistryUnavailableError(
                f'the registry did not answer within {self._timeout_seconds:g} s'
            ) from e
        except (httpx2.ConnectError, httpx2.ConnectTimeout) as e:
            raise backend_mod.RegistryUnavailableError('the registry could not be reached') from e
        except httpx2.TimeoutException as e:
            raise backend_mod.RegistryUnavailableError(
                f'the registry did not answer in time ({type(e).__name__})'
            ) from e
        except google.auth.exceptions.GoogleAuthError as e:
            raise backend_mod.RegistryUnavailableError(
                f"no identity token of the service's account could be had ({type(e).__name__})"
            ) from None
        except Exception as e:  # noqa: BLE001 — the port raises one error for every failure to get an answer
            raise backend_mod.RegistryUnavailableError(
                f'the request to the registry failed ({type(e).__name__})'
            ) from None

    async def _request(self, query: str, variables: Mapping[str, object]) -> httpx2.Response:
        # A token is minted only where none is held or the held one nears its expiry, so most of these spans are short.
        with _span('metamist.id_token'):
            authorization = await asyncio.to_thread(self._authorization)
        return await self._http_client.post(
            self._graphql_url,
            headers={'Authorization': authorization},
            json={'query': query, 'variables': dict(variables)},
            extensions={'trace': _ConnectionSpans().on_event},
        )


def backend_from_env(stack: contextlib.AsyncExitStack) -> MetamistBackend:
    """The Metamist backend the environment configures, or `SystemExit`.

    `THEMIS_SAMPLE_METADATA_METAMIST_URL` is Metamist's base address, an `https://` URL without the
    `/graphql` path, which the adapter adds.
    `THEMIS_SAMPLE_METADATA_METAMIST_AUDIENCE` is the audience that the proxy in front of Metamist expects
    of an identity token. `THEMIS_SAMPLE_METADATA_REGISTRY_PROJECT_TEMPLATE` is a Project's name in the
    registry, with `{project}` for the Project's id. The token is that of the account the process runs as,
    from the platform's metadata server, which is asked for the account here. No refusal repeats a
    setting's value or a part of it.

    Args:
        stack: Owns the HTTP client, and closes it when the server has stopped.
    """
    try:
        graphql_url = graphql_endpoint(_require(URL_VAR))
    except ValueError as e:
        raise SystemExit(f'{URL_VAR}: {e}') from e
    audience = _require(AUDIENCE_VAR)
    try:
        registry_project = naming_template.NamingTemplate.parse(_require(REGISTRY_PROJECT_TEMPLATE_VAR))
    except ValueError as e:
        raise SystemExit(f'{REGISTRY_PROJECT_TEMPLATE_VAR}: {e}') from e
    try:
        authorization = id_token.http_authorization(audience)
    except google.auth.exceptions.GoogleAuthError as e:
        raise SystemExit(
            'the metamist backend presents the identity of the account the service runs as, and the platform '
            f'states none ({type(e).__name__})'
        ) from e
    client = http_client()
    stack.push_async_callback(client.aclose)
    return MetamistBackend(
        http_client=client,
        graphql_url=graphql_url,
        registry_project=registry_project,
        authorization=authorization,
        timeout_seconds=REQUEST_TIMEOUT_SECONDS,
        max_open_requests=MAX_OPEN_REQUESTS,
    )


def graphql_endpoint(base_url: str) -> str:
    """The address of the GraphQL endpoint of the Metamist at `base_url`.

    The base address is the form the setting takes: `/graphql` is added to it here, and a URL that already
    ends in it is refused.

    Raises:
        ValueError: `base_url` is not an `https://` URL with a host, a valid port where it names one, and
            beyond those a path alone, or it holds whitespace or is the endpoint itself. An identity
            token goes to this address, so it is never sent in the clear. The message repeats no part of
            the URL, and no cause that would is kept.
    """
    if any(character.isspace() for character in base_url):
        raise ValueError("the registry's URL holds no whitespace")
    try:
        parts = urllib.parse.urlsplit(base_url)
        hostname, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError("the host or the port of the registry's URL is not valid") from None
    if parts.scheme != 'https' or not hostname:
        raise ValueError('the registry is reached at an https:// URL with a host')
    if port == 0:
        raise ValueError("the port of the registry's URL is not valid")
    if '@' in parts.netloc or '?' in base_url or '#' in base_url:
        raise ValueError("the registry's URL holds no credentials, query or fragment")
    if base_url.rstrip('/').endswith(_GRAPHQL_PATH):
        raise ValueError("the registry's URL is its base address, to which the GraphQL path is added, not the endpoint")
    endpoint = base_url.rstrip('/') + _GRAPHQL_PATH
    try:
        httpx2.URL(endpoint)
    except httpx2.InvalidURL:
        raise ValueError("the registry's URL is not one the HTTP client accepts") from None
    return endpoint


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f'{name} is required for the metamist backend, and it is unset or empty')
    return value


def _names_a_family(family_id: str) -> bool:
    return _FAMILY_ID.fullmatch(family_id) is not None and int(family_id) <= _MAX_FAMILY_ID


def _process_time_ms(response: httpx2.Response) -> float | None:
    """How long Metamist says it worked on the request, or `None` where it does not say so in its own form."""
    stated = _MILLISECONDS.fullmatch(response.headers.get(_PROCESS_TIME_HEADER, ''))
    return float(stated.group(1)) if stated else None


def _data(response: httpx2.Response) -> object:
    """The `data` of a GraphQL answer that reports no error.

    Raises:
        backend_mod.RegistryUnavailableError: The response is an HTTP error or a redirect, its body is no
            GraphQL result, or the result holds `errors`, with or without `data` beside them. The
            message repeats nothing of the body. The errors' own messages go to the log, where they
            tell a query the registry rejected from an access it refused.
    """
    status = response.status_code
    if status in _REFUSED:
        raise backend_mod.RegistryUnavailableError(f"the registry refused the service's account (HTTP {status})")
    if status >= _FIRST_ERROR_STATUS:
        raise backend_mod.RegistryUnavailableError(f'the registry failed (HTTP {status})')
    if status != _OK:
        raise backend_mod.RegistryUnavailableError(f"the registry's answer is not a GraphQL result (HTTP {status})")
    try:
        result = response.json()
    except (ValueError, RecursionError):  # not JSON, or JSON nested deeper than the parser reads
        result = None
    if not isinstance(result, dict):
        raise backend_mod.RegistryUnavailableError("the registry's answer is not a GraphQL result")
    errors = result.get('errors')
    if errors:
        entries: list[object] = errors if isinstance(errors, list) else [errors]
        _logger.warning(
            'the registry answered %d GraphQL error(s), of which the first %d: %s',
            len(entries),
            min(len(entries), _LOGGED_ERRORS),
            json.dumps([_logged(entry) for entry in entries[:_LOGGED_ERRORS]]),
        )
        if _holds_no_such_project(entries):
            raise backend_mod.NoDatasetError(_graphql_errors(entries))
        raise backend_mod.RegistryUnavailableError(_graphql_errors(entries))
    if 'data' not in result:
        raise backend_mod.RegistryUnavailableError("the registry's answer is not a GraphQL result")
    return result['data']


def _holds_no_such_project(entries: Sequence[object]) -> bool:
    """Whether the errors are Metamist's answer for a registry project that it does not hold for the account.

    That answer is one error at the query's `project` field whose message opens with `_NO_SUCH_PROJECT`.
    Any other answer is not read as it, a reworded one included, and stays a registry that gave no
    usable answer.
    """
    if len(entries) != 1 or not isinstance(entries[0], dict):
        return False
    message, path = entries[0].get('message'), entries[0].get('path')
    return path == ['project'] and isinstance(message, str) and message.startswith(_NO_SUCH_PROJECT)


def _logged(entry: object) -> dict[str, object]:
    """One GraphQL error as the log holds it: its message, cut to a bound, and its bounded path."""
    message = entry.get('message') if isinstance(entry, dict) else entry
    return {'message': str(message)[:_LOGGED_MESSAGE_CHARACTERS], 'path': _bounded_path(entry)}


def _bounded_path(entry: object) -> list[str | int] | None:
    """The first steps of an error's path, each a short field name or a list index, or `None` where it has no list.

    A step of any other form is `?`, and a path with more steps than are kept ends in `...`.
    """
    path = entry.get('path') if isinstance(entry, dict) else None
    if not isinstance(path, list):
        return None
    steps: list[str | int] = []
    for step in path[:_PATH_STEPS]:
        if (isinstance(step, str) and _FIELD_NAME.fullmatch(step)) or (
            isinstance(step, int) and not isinstance(step, bool) and 0 <= step <= _MAX_PATH_INDEX
        ):
            steps.append(step)
        else:
            steps.append(_DROPPED_STEP)
    if len(path) > _PATH_STEPS:
        steps.append(_CUT_PATH)
    return steps


def _graphql_errors(entries: Sequence[object]) -> str:
    """How many errors the registry answered and at which fields, without a word of their messages.

    The fields are those of the errors that are logged: the field names of each bounded path.
    """
    paths = set()
    for entry in entries[:_LOGGED_ERRORS]:
        fields = [step for step in _bounded_path(entry) or () if isinstance(step, str) and _FIELD_NAME.fullmatch(step)]
        if fields:
            paths.add('.'.join(fields))
    where = f' at {", ".join(sorted(paths))}' if paths else ''
    return f'the registry answered {len(entries)} GraphQL error(s){where}'


def _families(
    answer: object, asked: Collection[str], registry_project: naming_template.NamingTemplate
) -> dict[str, backend_mod.FamilyRecords]:
    """The asked families the answer holds, each with the Project its registry project is the name of.

    Raises:
        _MalformedAnswerError: The answer is not of the query's shape, or holds one family twice.
    """
    held: dict[str, backend_mod.FamilyRecords] = {}
    answered: set[str] = set()
    for family in _items(_field(answer, 'project', 'the answer'), 'families', 'project'):
        family_id = str(_whole(family, 'id', 'a family'))
        if family_id in answered:
            raise _MalformedAnswerError('project.families holds one family twice')
        answered.add(family_id)
        placed_in = _text(_field(family, 'project', 'a family'), 'name', "a family's project")
        project_id = registry_project.project_of(placed_in)
        if family_id in asked and project_id is not None:
            held[family_id] = _family_records(family, project_id, placed_in)
    return held


def _family_records(family: object, project_id: str, placed_in: str) -> backend_mod.FamilyRecords:
    """One family's samples and records, reached through active specimens' sequencing groups that are not archived.

    The registry answers an analysis under each sequencing group it covers, and the copies are one record.

    Raises:
        _MalformedAnswerError: The family is not of the query's shape, or two records that differ share
            an id: an id is the registry's key for one analysis, so the answer contradicts itself.
    """
    sample_ids: set[str] = set()
    records: dict[str, backend_mod.FileRecord] = {}
    for participant in _items(family, 'participants', 'a family'):
        for specimen in _items(participant, 'samples', 'a participant'):
            if not _flag(specimen, 'active', 'a specimen'):
                continue
            for group in _items(specimen, 'sequencingGroups', 'a specimen'):
                if _flag(group, 'archived', 'a sequencing group'):
                    continue
                sample_ids.add(_text(group, 'id', 'a sequencing group'))
                for analysis in _items(group, 'analyses', 'a sequencing group'):
                    record = _record(analysis, placed_in)
                    if record is None:
                        continue
                    if records.setdefault(record.record_id, record) != record:
                        raise _MalformedAnswerError('two analyses that differ share one id')
    return backend_mod.FamilyRecords(
        project_id=project_id, sample_ids=frozenset(sample_ids), records=tuple(records.values())
    )


def _description(
    answer: object, family_id: str, registry_project: naming_template.NamingTemplate
) -> backend_mod.FamilyDescription | None:
    """The family `family_id` as the answer holds it, or `None` where the answer holds no such family.

    A family the answer places in a registry project that the template yields for no Project is not held.

    Metamist answers a family's participants whichever registry project holds each, and pedigree rows only
    for participants of the project asked. So a participant held elsewhere has no row, and is answered as a
    faulty member by the project the answer states for them. A row for a participant the family does not
    list is answered as one too: Metamist lists a participant only if it holds an external id for them.

    Raises:
        _MalformedAnswerError: The answer is not of the query's shape, holds the family twice, holds no
            pedigree row or two for one of its own project's participants, or holds two records that differ
            under one id.
    """
    project = _field(answer, 'project', 'the answer')
    found = [
        family
        for family in _items(project, 'families', 'project')
        if str(_whole(family, 'id', 'a family')) == family_id
    ]
    if not found:
        return None
    if len(found) > 1:
        raise _MalformedAnswerError('project.families holds one family twice')
    family = found[0]
    placed_in = _text(_field(family, 'project', 'a family'), 'name', "a family's project")
    project_id = registry_project.project_of(placed_in)
    if project_id is None:
        return None
    rows = _pedigree_rows(_items(project, 'pedigree', 'project'), family_id)
    members: list[backend_mod.MemberRecord] = []
    faulty: list[backend_mod.FaultyMember] = []
    records: dict[str, backend_mod.FileRecord] = {}
    listed: set[int] = set()
    for participant in _items(family, 'participants', 'a family'):
        participant_id = _whole(participant, 'id', 'a participant')
        listed.add(participant_id)
        held_in = _text(_field(participant, 'project', 'a participant'), 'name', "a participant's project")
        if held_in != placed_in:
            faulty.append(
                backend_mod.FaultyMember(str(participant_id), backend_mod.MemberFault.OUTSIDE_THE_FAMILYS_DATASET)
            )
            continue
        if participant_id not in rows:
            raise _MalformedAnswerError("the pedigree holds no row for one of the family's participants")
        member = _member(participant, rows[participant_id], placed_in, records)
        if isinstance(member, backend_mod.FaultyMember):
            faulty.append(member)
        else:
            members.append(member)
    faulty.extend(
        backend_mod.FaultyMember(str(participant_id), backend_mod.MemberFault.NOT_AMONG_THE_PARTICIPANTS)
        for participant_id in rows
        if participant_id not in listed
    )
    return backend_mod.FamilyDescription(
        project_id=project_id,
        external_id=_text(family, 'externalId', 'a family'),
        description=_optional_text(family, 'description', 'a family'),
        members=tuple(members),
        faulty_members=tuple(faulty),
        records=tuple(records.values()),
    )


def _listed_families(
    answer: object, registry_project: naming_template.NamingTemplate
) -> list[backend_mod.ListedFamily]:
    """The registry project's families, each with the members its pedigree rows name.

    A family the answer places in a registry project that the template yields for no Project is left out.
    A pedigree row about a family the answer does not hold is passed over: Metamist answers a row for each
    of the project's participants, whichever project holds the family.

    Args:
        answer: The `data` of the registry's answer to `LIST_QUERY`.
        registry_project: The deployment's template for a Project's name in the registry.

    Raises:
        _MalformedAnswerError: The answer is not of the query's shape, holds one family or one participant
            twice, or holds two pedigree rows that place one participant in one family.
    """
    project = _field(answer, 'project', 'the answer')
    rows = _pedigree_rows_by_family(_items(project, 'pedigree', 'project'))
    participants: dict[int, object] = {}
    for participant in _items(project, 'participants', 'project'):
        participant_id = _whole(participant, 'id', 'a participant')
        if participant_id in participants:
            raise _MalformedAnswerError('project.participants holds one participant twice')
        participants[participant_id] = participant
    listed: list[backend_mod.ListedFamily] = []
    answered: set[str] = set()
    for family in _items(project, 'families', 'project'):
        family_id = str(_whole(family, 'id', 'a family'))
        if family_id in answered:
            raise _MalformedAnswerError('project.families holds one family twice')
        answered.add(family_id)
        placed_in = _text(_field(family, 'project', 'a family'), 'name', "a family's project")
        project_id = registry_project.project_of(placed_in)
        if project_id is None:
            continue
        listed.append(_listed_family(family, family_id, project_id, rows.get(family_id, {}), participants))
    return listed


def _listed_family(
    family: object, family_id: str, project_id: str, rows: Mapping[int, object], participants: Mapping[int, object]
) -> backend_mod.ListedFamily:
    """One family with the member each of its pedigree rows is about.

    Raises:
        _MalformedAnswerError: The family, a row or a participant is not of the query's shape.
    """
    members: list[backend_mod.ListedMember] = []
    faulty: list[backend_mod.FaultyMember] = []
    for participant_id, row in rows.items():
        member = _listed_member(participant_id, row, participants.get(participant_id))
        if isinstance(member, backend_mod.FaultyMember):
            faulty.append(member)
        else:
            members.append(member)
    return backend_mod.ListedFamily(
        family_id=family_id,
        project_id=project_id,
        external_id=_text(family, 'externalId', 'a family'),
        members=tuple(members),
        faulty_members=tuple(faulty),
    )


def _listed_member(
    participant_id: int, row: object, participant: object | None
) -> backend_mod.ListedMember | backend_mod.FaultyMember:
    """The participant a pedigree row is about, as a member of the row's family.

    A row about a participant the project does not list, which is `participant` of `None`, is answered as
    a faulty member: Metamist lists a participant only if it holds an external id for them. So is a row
    that holds a whole number for sex or affected status that is no code Metamist defines.

    Raises:
        _MalformedAnswerError: The row or the participant is not of the query's shape.
    """
    sex = _coded(row, 'sex', _SEXES)
    affected = _coded(row, 'affected', _AFFECTED_STATUSES)
    father, mother = _parent(row, 'paternal_id'), _parent(row, 'maternal_id')
    if participant is None:
        return backend_mod.FaultyMember(str(participant_id), backend_mod.MemberFault.NOT_AMONG_THE_PARTICIPANTS)
    if sex is None:
        return backend_mod.FaultyMember(str(participant_id), backend_mod.MemberFault.UNDEFINED_SEX)
    if affected is None:
        return backend_mod.FaultyMember(str(participant_id), backend_mod.MemberFault.UNDEFINED_AFFECTED_STATUS)
    return backend_mod.ListedMember(
        participant_id=str(participant_id),
        external_id=_text(participant, 'externalId', 'a participant'),
        sex=sex,
        affected=affected,
        father_participant_id=father,
        mother_participant_id=mother,
        sequencing_types=_sequencing_types(participant),
    )


def _sequencing_types(participant: object) -> tuple[str, ...]:
    """What was sequenced for each sample of a participant.

    A sample is a sequencing group that is not archived, of a specimen that is active, as in a family's
    description.

    Raises:
        _MalformedAnswerError: The participant is not of the query's shape.
    """
    sequencing_types: list[str] = []
    for specimen in _items(participant, 'samples', 'a participant'):
        if not _flag(specimen, 'active', 'a specimen'):
            continue
        for group in _items(specimen, 'sequencingGroups', 'a specimen'):
            if _flag(group, 'archived', 'a sequencing group'):
                continue
            sequencing_types.append(_text(group, 'type', 'a sequencing group'))
    return tuple(sequencing_types)


def _pedigree_rows_by_family(rows: Sequence[object]) -> dict[str, dict[int, object]]:
    """Every pedigree row, by the id of the family it places a participant in and then by that participant's id.

    Raises:
        _MalformedAnswerError: A row is not of Metamist's shape, or two rows place one participant in one
            family.
    """
    by_family: dict[str, dict[int, object]] = {}
    for row in rows:
        # With `replaceWithFamilyExternalIds` off, Metamist writes the family's id as the text of its number.
        family_id = str(_field(row, 'family_id', 'a pedigree row'))
        participant_id = _whole(row, 'individual_id', 'a pedigree row')
        of_family = by_family.setdefault(family_id, {})
        if participant_id in of_family:
            raise _MalformedAnswerError('the pedigree holds two rows for one participant of one family')
        of_family[participant_id] = row
    return by_family


def _pedigree_rows(rows: Sequence[object], family_id: str) -> dict[int, object]:
    """The rows of the family `family_id`, by the id of the participant each is about.

    Raises:
        _MalformedAnswerError: A row is not of Metamist's shape, or two rows are about one participant.
    """
    by_participant: dict[int, object] = {}
    for row in rows:
        # With `replaceWithFamilyExternalIds` off, Metamist writes the family's id as the text of its number.
        if str(_field(row, 'family_id', 'a pedigree row')) != family_id:
            continue
        participant_id = _whole(row, 'individual_id', 'a pedigree row')
        if participant_id in by_participant:
            raise _MalformedAnswerError('the pedigree holds two rows for one participant')
        by_participant[participant_id] = row
    return by_participant


def _member(
    participant: object,
    row: object,
    placed_in: str,
    records: dict[str, backend_mod.FileRecord],
) -> backend_mod.MemberRecord | backend_mod.FaultyMember:
    """One participant as a member, with each record made from a sample of theirs entered in `records`.

    A participant whose row holds a whole number for sex or affected status that is no code Metamist
    defines is answered as a faulty member.

    Raises:
        _MalformedAnswerError: The participant or the row is not of the query's shape, or two records that
            differ share an id.
    """
    phenotypes = _field(participant, 'phenotypes', 'a participant')
    if not isinstance(phenotypes, dict):
        raise _MalformedAnswerError('the field phenotypes of a participant is no object')
    samples: dict[str, backend_mod.SampleRecord] = {}
    for specimen in _items(participant, 'samples', 'a participant'):
        if not _flag(specimen, 'active', 'a specimen'):
            continue
        for group in _items(specimen, 'sequencingGroups', 'a specimen'):
            if _flag(group, 'archived', 'a sequencing group'):
                continue
            sample_id = _text(group, 'id', 'a sequencing group')
            samples[sample_id] = backend_mod.SampleRecord(
                sample_id=sample_id, sequencing_type=_text(group, 'type', 'a sequencing group')
            )
            for analysis in _items(group, 'analyses', 'a sequencing group'):
                record = _record(analysis, placed_in)
                if record is not None and records.setdefault(record.record_id, record) != record:
                    raise _MalformedAnswerError('two analyses that differ share one id')
    participant_id = str(_whole(participant, 'id', 'a participant'))
    sex = _coded(row, 'sex', _SEXES)
    affected = _coded(row, 'affected', _AFFECTED_STATUSES)
    if sex is None:
        return backend_mod.FaultyMember(participant_id, backend_mod.MemberFault.UNDEFINED_SEX)
    if affected is None:
        return backend_mod.FaultyMember(participant_id, backend_mod.MemberFault.UNDEFINED_AFFECTED_STATUS)
    return backend_mod.MemberRecord(
        participant_id=participant_id,
        external_id=_text(participant, 'externalId', 'a participant'),
        sex=sex,
        affected=affected,
        father_participant_id=_parent(row, 'paternal_id'),
        mother_participant_id=_parent(row, 'maternal_id'),
        phenotype_terms_present=_terms(phenotypes.get(_TERMS_PRESENT_KEY)),
        phenotype_terms_absent=_terms(phenotypes.get(_TERMS_ABSENT_KEY)),
        age_of_onset=_free_text(phenotypes.get(_AGE_OF_ONSET_KEY)),
        notes=_free_text(phenotypes.get(_NOTES_KEY)),
        samples=tuple(samples.values()),
    )


def _coded[Value](row: object, name: str, codes: Mapping[int | None, Value]) -> Value | None:
    """What the code under `name` in a pedigree row stands for, or `None` for a whole number that is no code.

    Raises:
        _MalformedAnswerError: The field is absent, or holds what is neither a whole number nor null.
    """
    code = _field(row, name, 'a pedigree row')
    if isinstance(code, bool) or not (code is None or isinstance(code, int)):
        raise _MalformedAnswerError(f'the field {name} of a pedigree row is neither a whole number nor null')
    return codes.get(code)


def _parent(row: object, name: str) -> str | None:
    """The id of the parent a pedigree row names under `name`, or `None` where it names none."""
    parent = _field(row, name, 'a pedigree row')
    if parent is None:
        return None
    if isinstance(parent, bool) or not isinstance(parent, int):
        raise _MalformedAnswerError(f'the field {name} of a pedigree row is neither an id nor null')
    return str(parent)


def _terms(recorded: object) -> tuple[str, ...]:
    """The term ids a participant's phenotype value records.

    Metamist's import stores the ids of one key as one string, joined by commas. A list of strings is read
    as the ids themselves. Any other value, and a list entry that is no string, is answered as an empty id,
    which is no term id, so that the service refuses the member as a fault in the registry. The import joins
    the ids of several columns without dropping a repeat, so an id is answered once, where it first stands.
    """
    if recorded is None:
        return ()
    if isinstance(recorded, str):
        term_ids = [term_id.strip() for term_id in recorded.split(',') if term_id.strip()]
    elif isinstance(recorded, list):
        term_ids = [term_id.strip() if isinstance(term_id, str) else '' for term_id in recorded]
    else:
        term_ids = ['']
    return tuple(dict.fromkeys(term_ids))


def _free_text(recorded: object) -> str:
    """A participant's phenotype value as text: a string as it is, and any other value as its JSON text."""
    if recorded is None:
        return ''
    if isinstance(recorded, str):
        return recorded
    return json.dumps(recorded, ensure_ascii=False)


def _record_type_names() -> list[str]:
    """Metamist's names for the analysis types that map to a kind, each once: what both queries ask for."""
    return sorted({record_type.analysis_type for record_type in _RECORD_TYPES})


def _record(analysis: object, placed_in: str) -> backend_mod.FileRecord | None:
    """The analysis as a file record, or `None` where it is no completed and active record of a kind in `placed_in`."""
    record_id = str(_whole(analysis, 'id', 'an analysis'))
    completed = _text(analysis, 'status', 'an analysis') == _COMPLETED
    active = _field(analysis, 'active', 'an analysis') is True
    here = _text(_field(analysis, 'project', 'an analysis'), 'name', "an analysis's project") == placed_in
    analysis_type = _text(analysis, 'type', 'an analysis')
    record_type = _record_type(analysis_type, _field(analysis, 'meta', 'an analysis'))
    if record_type is None or not (completed and active and here):
        return None
    sample_ids = tuple(
        _text(group, 'id', "an analysis's sequencing group")
        for group in _items(analysis, 'sequencingGroups', 'an analysis')
    )
    return backend_mod.FileRecord(
        record_id=record_id, kind=record_type.kind, sample_ids=sample_ids, files=_files(record_type, analysis)
    )


def _record_type(analysis_type: str, meta: object) -> _RecordType | None:
    held: Mapping[object, object] = meta if isinstance(meta, dict) else {}
    for record_type in _RECORD_TYPES:
        if record_type.analysis_type == analysis_type and all(
            held.get(key) == value for key, value in record_type.meta
        ):
            return record_type
    return None


def _files(record_type: _RecordType, analysis: object) -> backend_mod.IndexedFile | backend_mod.TableFiles:
    """The record's files in the shape its kind has, with an empty location where it registers none."""
    outputs = _field(analysis, 'outputs', 'an analysis')
    if record_type.index_suffix is None:
        by_key: Mapping[object, object] = outputs if isinstance(outputs, dict) else {}
        # `outputs` that is itself a file object is a record of one file, with no key to hold a file under.
        if isinstance(by_key.get('path'), str):
            by_key = {}
        return backend_mod.TableFiles(uri_by_key={str(key): _registered_path(entry) for key, entry in by_key.items()})
    return _indexed_file(_field(analysis, 'output', 'an analysis'), outputs, record_type.index_suffix)


@dataclasses.dataclass(frozen=True)
class _MainFile:
    """A file `outputs` registers in its own right, with the files registered as secondary to it."""

    path: str
    secondary_paths: tuple[str, ...]


def _indexed_file(output: object, outputs: object, index_suffix: str) -> backend_mod.IndexedFile:
    """The one file of a record and its index, from either way Metamist holds a record of one file.

    Registered as a plain string, the location reads back as `output`, and `outputs` is the file's object
    with no secondary file. Registered as a file object, `output` reads back as `''` and the object lies
    in `outputs`, at its root or under keys, with the secondary files it was registered with. The index
    is the secondary file whose location ends in the index's suffix. Where the record registers none, the
    index lies beside the file, by the format's convention.

    The adapter does not choose between files. A record has no location here where it registers no file
    or more than one, where `output` and the one file disagree, and where the one file's location ends
    in the index's suffix: Metamist keeps only the last of several outputs registered as plain strings,
    so a file and its index registered that way read back as the index alone. A record that registers
    several candidates for the index has no index location.

    Raises:
        _MalformedAnswerError: `outputs` is nested deeper than `_MAX_OUTPUTS_DEPTH`.
    """
    files = _main_files(outputs)
    stated = output if isinstance(output, str) else ''
    if len(files) > 1 or (stated and files and files[0].path != stated):
        return backend_mod.IndexedFile(file_uri='', index_uri='')
    location = stated or (files[0].path if files else '')
    if not location or location.endswith(index_suffix):
        return backend_mod.IndexedFile(file_uri='', index_uri='')
    indexes = [path for file in files for path in file.secondary_paths if path.endswith(index_suffix)]
    if not indexes:
        return backend_mod.IndexedFile(file_uri=location, index_uri=location + index_suffix)
    return backend_mod.IndexedFile(file_uri=location, index_uri=indexes[0] if len(indexes) == 1 else '')


def _main_files(outputs: object) -> list[_MainFile]:
    """Every file `outputs` registers in its own right, wherever in it the file's object lies.

    A file object is an object with a `path`. It can lie at the root, under a key, under nested keys, and
    beside other keys in an object that is itself a file object: Metamist merges an output registered as
    a plain string into the root. What lies under a file object's `secondary_files` is secondary to it at
    any depth, since a key with a dot in it reads back as nested objects.

    Raises:
        _MalformedAnswerError: `outputs` is nested deeper than `_MAX_OUTPUTS_DEPTH`.
    """
    files: list[_MainFile] = []
    pending: list[tuple[object, int]] = [(outputs, 0)]
    while pending:
        node, depth = pending.pop()
        if isinstance(node, list):
            children: list[object] = node
        elif isinstance(node, dict):
            path = node.get('path')
            if isinstance(path, str):
                files.append(_MainFile(path, tuple(_paths_beneath(node.get(_SECONDARY_FILES), depth + 1))))
            own = _FILE_OBJECT_FIELDS if isinstance(path, str) else _NO_FIELDS
            children = [value for key, value in node.items() if key != _SECONDARY_FILES and key not in own]
        else:
            continue
        _require_depth(depth + 1, children)
        pending.extend((child, depth + 1) for child in children)
    return files


def _paths_beneath(node: object, depth: int) -> list[str]:
    """Where every file object at or beneath `node` lies.

    Raises:
        _MalformedAnswerError: `node` is nested deeper than `_MAX_OUTPUTS_DEPTH`.
    """
    paths: list[str] = []
    pending: list[tuple[object, int]] = [(node, depth)]
    while pending:
        current, at = pending.pop()
        if isinstance(current, list):
            children: list[object] = current
        elif isinstance(current, dict):
            path = current.get('path')
            if isinstance(path, str) and path:
                paths.append(path)
            children = list(current.values())
        else:
            continue
        _require_depth(at + 1, children)
        pending.extend((child, at + 1) for child in children)
    return paths


def _require_depth(depth: int, children: Sequence[object]) -> None:
    """Refuse to walk objects or lists that lie deeper in `outputs` than the bound."""
    if depth > _MAX_OUTPUTS_DEPTH and any(isinstance(child, dict | list) for child in children):
        raise _MalformedAnswerError(f'the outputs of an analysis are nested deeper than {_MAX_OUTPUTS_DEPTH} levels')


def _registered_path(entry: object) -> str:
    """Where the file an output registers lies, or `''` where the entry is no file object."""
    path = entry.get('path') if isinstance(entry, dict) else None
    return path if isinstance(path, str) else ''


def _field(node: object, name: str, what: str) -> object:
    if not isinstance(node, dict) or name not in node:
        raise _MalformedAnswerError(f'{what} holds no field {name}')
    return node[name]


def _items(node: object, name: str, what: str) -> list[object]:
    value = _field(node, name, what)
    if not isinstance(value, list):
        raise _MalformedAnswerError(f'the field {name} of {what} is no list')
    return value


def _text(node: object, name: str, what: str) -> str:
    value = _field(node, name, what)
    if not isinstance(value, str):
        raise _MalformedAnswerError(f'the field {name} of {what} is no string')
    return value


def _optional_text(node: object, name: str, what: str) -> str:
    """The string under `name`, with a null read as no text."""
    value = _field(node, name, what)
    if value is None:
        return ''
    if not isinstance(value, str):
        raise _MalformedAnswerError(f'the field {name} of {what} is neither a string nor null')
    return value


def _whole(node: object, name: str, what: str) -> int:
    value = _field(node, name, what)
    if not isinstance(value, int) or isinstance(value, bool):
        raise _MalformedAnswerError(f'the field {name} of {what} is no integer')
    return value


def _flag(node: object, name: str, what: str) -> bool:
    value = _field(node, name, what)
    if not isinstance(value, bool):
        raise _MalformedAnswerError(f'the field {name} of {what} is neither true nor false')
    return value
