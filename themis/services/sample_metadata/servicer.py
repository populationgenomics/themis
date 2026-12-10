"""The sample metadata servicer: the registry's answers, confined to the session the call carries.

Subclasses the generated `themis.rpc.sample_metadata_pb2_grpc.SampleMetadataServicer`. The Project and
the data scope come from the session the auth interceptor resolved from the caller's claim, and from no
request. The servicer asks the port only about families the session may read, uses a family only if
the port states it belongs to the session's Project, derives a family's file sets through `file_sets`
and its description through `description`, and raises every refusal as a `StatusError`. The gate ends
the worker's call with it. The agent's call ends with it marked as the servicer's own
(`themis/common/authored_status.py`), which is what lets the sandbox hatch pass the details on.
Contract: `schema/proto/themis/rpc/sample_metadata.proto`; design: `docs/design/family-data.md`.

`DescribeFamily` is called by untrusted code. One call reads one family in one request to the registry
and refuses a family beyond the contract's bounds, and the registry client holds a fixed number of
requests open across calls (`metamist.MAX_OPEN_REQUESTS`). The only outbound request goes to the
registry's configured address, with the family's id as a query variable.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import override

import grpc
import grpc.aio
from google.protobuf import empty_pb2

from themis.clients.auth import context as context_mod
from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth import session as session_mod
from themis.common import authored_status
from themis.family_data import guest_paths
from themis.rpc import auth_pb2, sample_metadata_pb2, sample_metadata_pb2_grpc
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import description as description_mod
from themis.services.sample_metadata import file_sets as file_sets_mod
from themis.services.sample_metadata import phenotype_labels

MAX_FILES_PER_SESSION = 2048
MAX_FAMILY_ID_CHARACTERS = 255

# One wording for a family outside the session's Project, one outside its data scope and an id that names nothing.
_NO_SUCH_FAMILY = 'the session has no such family'

_logger = logging.getLogger(__name__)


def _session() -> auth_pb2.SessionContext:
    """The session the call's claim named.

    Raises:
        interceptor_mod.StatusError: INVALID_ARGUMENT when the admitted call named no session, which only the
            operator's account can do, since no request names a Project or a scope.
    """
    session = context_mod.current().session
    if session is None:
        raise interceptor_mod.StatusError(
            grpc.StatusCode.INVALID_ARGUMENT,
            'every sample metadata rpc answers for the session its claim names, and this call named none',
        )
    return session


def _project_id(session: auth_pb2.SessionContext) -> str:
    """The session's Project.

    Raises:
        interceptor_mod.StatusError: INTERNAL when the session states none.
    """
    if not session.project.id:
        raise interceptor_mod.StatusError(grpc.StatusCode.INTERNAL, 'the session states no Project')
    return session.project.id


def _data_scope(session: auth_pb2.SessionContext) -> list[str]:
    """The families of the session's data scope, in the scope's order: none for a session that reads no family.

    The list is held to the rule the auth service states one under (`session.validate_data_scope`): each id
    path-safe, none listed twice. The auth service refuses a stored scope that breaks it, so a session that
    does so reached this service from an auth service that broke its contract.

    Raises:
        interceptor_mod.StatusError: INTERNAL when the session states no data scope, which is not the empty
            one, or states a list that breaks the rule.
    """
    if not session.HasField('data_scope'):
        raise interceptor_mod.StatusError(grpc.StatusCode.INTERNAL, 'the session states no data scope')
    family_ids = list(session.data_scope.family_ids)
    try:
        session_mod.validate_data_scope(family_ids)
    except ValueError as e:
        raise interceptor_mod.StatusError(
            grpc.StatusCode.INTERNAL, f'the session states a data scope the auth service may not state: {e}'
        ) from e
    return family_ids


def _named(what: str, ident: str) -> str:
    """`what` with its id where the id is path-safe, and without it otherwise: a status repeats no unchecked id."""
    return f'{what} {ident!r}' if guest_paths.is_path_safe(ident) else f'a {what} whose id is not path-safe'


def _require_port_contract(families: Sequence[tuple[str, backend_mod.FamilyRecords]]) -> None:
    """Check what the port promises of an answer and the registry cannot break.

    Raises:
        interceptor_mod.StatusError: INTERNAL when the adapter answered a record twice for one family, or one
            sample for two families.
    """
    family_of_sample: dict[str, str] = {}
    for family_id, family in families:
        seen: set[str] = set()
        for record in family.records:
            if record.record_id in seen:
                raise interceptor_mod.StatusError(
                    grpc.StatusCode.INTERNAL,
                    f'the registry adapter answered {_named("record", record.record_id)} twice for '
                    f'{_named("family", family_id)}; the port answers a record once',
                )
            seen.add(record.record_id)
        for sample_id in family.sample_ids:
            if sample_id in family_of_sample:
                first = _named('family', family_of_sample[sample_id])
                raise interceptor_mod.StatusError(
                    grpc.StatusCode.INTERNAL,
                    f'the registry adapter answered one sample for both {first} and {_named("family", family_id)}; '
                    'a sample belongs to one family',
                )
            family_of_sample[sample_id] = family_id


def _require_description_contract(family_id: str, description: backend_mod.FamilyDescription) -> None:
    """Check what the port promises of a family's description and the registry cannot break.

    Raises:
        interceptor_mod.StatusError: INTERNAL when the adapter answered a member, a sample or a record
            twice.
    """
    family = _named('family', family_id)
    participant_ids = [member.participant_id for member in (*description.members, *description.faulty_members)]
    if len(set(participant_ids)) != len(participant_ids):
        raise interceptor_mod.StatusError(
            grpc.StatusCode.INTERNAL,
            f'the registry adapter answered one member twice for {family}; the port answers a member once',
        )
    sample_ids = [sample.sample_id for member in description.members for sample in member.samples]
    if len(set(sample_ids)) != len(sample_ids):
        raise interceptor_mod.StatusError(
            grpc.StatusCode.INTERNAL,
            f'the registry adapter answered one sample twice for {family}; a sample is one sequencing of one member',
        )
    record_ids = [record.record_id for record in description.records]
    if len(set(record_ids)) != len(record_ids):
        raise interceptor_mod.StatusError(
            grpc.StatusCode.INTERNAL,
            f'the registry adapter answered one record twice for {family}; the port answers a record once',
        )


def _locations(family_id: str, file_set: file_sets_mod.FileSet) -> sample_metadata_pb2.FileSetLocations:
    """One file set's answer to the worker.

    Raises:
        file_sets_mod.RegistryFaultError: A file's storage location is not of the contract's form.
    """
    for file in file_set.files:
        if file_sets_mod.object_name(file.storage_uri) is None:
            raise file_sets_mod.RegistryFaultError(
                f'record {file_set.file_set_id!r} in family {family_id!r}: the storage location registered for '
                f'{file.guest_path} is not {file_sets_mod.STORAGE_URI_RULE}'
            )
    return sample_metadata_pb2.FileSetLocations(
        file_set_id=file_set.file_set_id,
        files=[
            sample_metadata_pb2.FileLocation(storage_uri=file.storage_uri, guest_path=file.guest_path)
            for file in file_set.files
        ],
    )


class Servicer(sample_metadata_pb2_grpc.SampleMetadataServicer):
    """Answers from the registry behind `backend`, for the session each call carries and no further."""

    def __init__(self, backend: backend_mod.SampleMetadataBackend, labels: phenotype_labels.PhenotypeLabels) -> None:
        """Answer from `backend`, and label a member's phenotype terms from `labels`.

        Args:
            backend: The site's sample registry.
            labels: The release of the phenotype ontology a description's term labels come from.
        """
        self._backend = backend
        self._labels = labels

    @override
    async def DescribeFamily(
        self, request: sample_metadata_pb2.DescribeFamilyRequest, context: grpc.aio.ServicerContext
    ) -> sample_metadata_pb2.DescribeFamilyResponse:
        try:
            return await self._describe_family(request.family_id)
        except interceptor_mod.StatusError as status:
            # Marked as this servicer's own, so the sandbox hatch passes the details on to the agent.
            await authored_status.abort(context, status.code, status.details)

    async def _describe_family(self, family_id: str) -> sample_metadata_pb2.DescribeFamilyResponse:
        """The description of the family `family_id`, where the session may read it.

        One call reads one family, in one request to the registry. A family outside the session's data
        scope is refused before the registry is asked, which is every family where the scope lists none.

        Raises:
            interceptor_mod.StatusError: Each status the contract gives `DescribeFamily`.
        """
        session = _session()
        project_id = _project_id(session)
        scope = _data_scope(session)
        if not family_id.strip() or len(family_id) > MAX_FAMILY_ID_CHARACTERS:
            raise interceptor_mod.StatusError(
                grpc.StatusCode.INVALID_ARGUMENT,
                f'a family id is non-blank and has at most {MAX_FAMILY_ID_CHARACTERS} characters',
            )
        if family_id not in scope:
            raise interceptor_mod.StatusError(grpc.StatusCode.NOT_FOUND, _NO_SUCH_FAMILY)
        try:
            described = await self._backend.describe_family(project_id, family_id)
        except backend_mod.RegistryUnavailableError as e:
            _logger.exception('the sample registry gave no usable answer')
            raise interceptor_mod.StatusError(
                grpc.StatusCode.UNAVAILABLE, 'the sample registry gave no usable answer'
            ) from e
        if described is None or described.project_id != project_id:
            raise interceptor_mod.StatusError(grpc.StatusCode.NOT_FOUND, _NO_SUCH_FAMILY)
        _require_description_contract(family_id, described)
        try:
            return description_mod.describe(family_id, described, labels=self._labels)
        except file_sets_mod.RegistryFaultError as e:
            raise interceptor_mod.StatusError(grpc.StatusCode.FAILED_PRECONDITION, str(e)) from e

    async def _families_of_the_session(
        self, project_id: str, family_ids: list[str]
    ) -> list[tuple[str, backend_mod.FamilyRecords]]:
        """The scope's families that the registry holds in the session's Project, in the scope's order.

        A family the port answers for another Project, or unasked, is dropped like one the registry does
        not hold, and no status or message tells the two apart.

        Raises:
            interceptor_mod.StatusError: UNAVAILABLE when the registry gave no usable answer; INTERNAL when
                what the adapter answered for those families breaks the port's contract.
        """
        try:
            answered = await self._backend.list_family_file_locations(project_id, family_ids)
        except backend_mod.RegistryUnavailableError as e:
            _logger.exception('the sample registry gave no usable answer')
            raise interceptor_mod.StatusError(
                grpc.StatusCode.UNAVAILABLE, 'the sample registry gave no usable answer'
            ) from e
        families = [
            (family_id, answered[family_id])
            for family_id in family_ids
            if family_id in answered and answered[family_id].project_id == project_id
        ]
        _require_port_contract(families)
        return families

    @override
    async def ListFamilyFileLocations(
        self, request: empty_pb2.Empty, context: grpc.aio.ServicerContext
    ) -> sample_metadata_pb2.ListFamilyFileLocationsResponse:
        del request, context
        session = _session()
        project_id = _project_id(session)
        family_ids = _data_scope(session)
        if not family_ids:
            return sample_metadata_pb2.ListFamilyFileLocationsResponse()
        families = await self._families_of_the_session(project_id, family_ids)
        try:
            locations = [
                _locations(family_id, file_set)
                for family_id, family in families
                for file_set in file_sets_mod.family_file_sets(family_id, family)
            ]
        except file_sets_mod.RegistryFaultError as e:
            raise interceptor_mod.StatusError(grpc.StatusCode.FAILED_PRECONDITION, str(e)) from e
        files = sum(len(file_set.files) for file_set in locations)
        if files > MAX_FILES_PER_SESSION:
            raise interceptor_mod.StatusError(
                grpc.StatusCode.FAILED_PRECONDITION,
                f"the families of the session's scope have {files} files; "
                f'a session reads at most {MAX_FILES_PER_SESSION}',
            )
        return sample_metadata_pb2.ListFamilyFileLocationsResponse(file_sets=locations)
