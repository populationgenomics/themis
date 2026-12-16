"""The files an execution's guest can read, decided once when the execution starts.

See family-data.md §"The data scope decides what a session can read" and sandbox-worker.md §"What a failure at the
start leads to". `files_at_start` runs the steps in the design's order: resolve the session, and where its data
scope lists a family, ask storage whether the worker's account can read the storage of the session's Project, ask
the sample metadata service which files the session may read, and check each one. Then, whatever the scope, ask
storage whether the account can read the resources bucket, and check the reference data (`REFERENCE_DATA`). The
result is the session's file map, which names each file by its guest path and holds the generation of its object
that storage held at the check. Each step is a span in the session's trace (`tool_tracing`), carrying how many file
sets or files it handled.

The data scope decides which families' files the map holds, and nothing else of it. Reference data is no family's
and no Project's, so every session's map holds it: the map of a scope that lists no family holds the reference data
alone, and its start asks neither the sample metadata service nor a Project's storage.

Every failure is a verdict or a fault. A verdict is something a fresh execution would meet again, and is raised as
`StartVerdictError`, whose message the worker records for a curator. Anything else that is raised is a fault, which
the worker lets propagate, and a fresh execution may not meet it again. Every failure to read reference data is a
fault: the deployment holds it, and no session's records can be wrong about it.
"""

from __future__ import annotations

import dataclasses
import enum
import logging
import time
import types
from collections.abc import Callable, Mapping, Sequence

import grpc
from google.protobuf import empty_pb2
from opentelemetry import trace

from themis.clients.auth import claim as claim_mod
from themis.clients.auth import session as session_mod
from themis.rpc import auth_pb2, sample_metadata_pb2, sample_metadata_pb2_grpc, sandbox_options_pb2
from themis.services.sandbox_worker import (
    connection_wait,
    dataset_storage,
    file_checks,
    launch_gate,
    object_storage,
    panelapp_australia,
    reference_data,
    reference_genome,
    session_scope,
    spliceai2_score_table,
    tool_tracing,
)

# The reference data the worker serves, to every session: a resource joins by being listed here. One genome is
# served, whatever the Project. A CRAM written against another assembly is served all the same, and fails when it
# is read, with the reader's own error that a sequence's checksum does not match. Of PanelApp Australia an
# execution reads one snapshot: the newest that the bucket holds at its start. Of the SpliceAI2 score table it
# reads the one build the code pins.
REFERENCE_DATA: Sequence[reference_data.Resource] = (
    reference_genome.BROAD_HG38,
    panelapp_australia.SNAPSHOT,
    spliceai2_score_table.PINNED,
)

# How long a call may wait for a service that has scaled to zero: the budget of the startup probe every service is
# deployed with, past which the platform gives the new instance up (`infra/themis_infra/cloud_run.py`).
COLD_START_S = 60.0
# The sample metadata service's own deadline for its request to the registry (`REQUEST_TIMEOUT_SECONDS` in
# `themis/services/sample_metadata/metamist.py`).
REGISTRY_REQUEST_S = 30.0
# Beyond a cold start and the service's own deadline: its work and the way there and back.
_ANSWER_MARGIN_S = 10.0
# A call's deadline lets a service that had to start still answer, and lets the sample metadata service's own
# account of a registry that ran into its deadline arrive before the worker's does. Both calls are made with
# `wait_for_ready`, so the wait for a connection is inside the same deadline and has no allowance of its own.
# Resolving the session is one attempt.
RESOLVE_TIMEOUT_S = COLD_START_S + _ANSWER_MARGIN_S
LIST_TIMEOUT_S = COLD_START_S + REGISTRY_REQUEST_S + _ANSWER_MARGIN_S
# The longest a channel of the two calls waits between two attempts to connect, where gRPC's own bound is 120 s.
# With gRPC's jitter that is 6 s of `_ANSWER_MARGIN_S` at most, for one attempt per wait while it has no connection.
RECONNECT_WAIT_S = 5.0
# Listing the file locations is attempted again when the answer is UNAVAILABLE. The attempts and the waits between
# them share the one deadline of `LIST_TIMEOUT_S`, so the step takes no longer than one attempt may. A further
# attempt needs that deadline to leave it what a service that is already running takes to answer.
LIST_RETRIES = 2
LIST_RETRY_WAIT_S = 2.0
_RUNNING_SERVICE_ANSWER_S = REGISTRY_REQUEST_S + _ANSWER_MARGIN_S
# The one request that shows whether a bucket can be read: the storage of the session's Project, and the resources
# bucket. The first of the two in a start is the worker's first request to storage, which also waits for the
# account's token and for the first connection.
STORAGE_TIMEOUT_S = 30.0
CHECKS_TIMEOUT_S = 60.0
# The reference data is one listing and some fifty files, where a session's dataset files may be two thousand.
# The resources bucket has answered a request by then, so no check waits for a token.
REFERENCE_CHECKS_TIMEOUT_S = 10.0
# What the start may take as a whole: 300 s, of which a scope that lists no family can use 110 s. A request to
# storage that is under way at a step's deadline is not interrupted and ends at its own bound, so the caller bounds
# `files_at_start` by this as well. The start runs before the worker takes the lease, as do the steps after it: the
# start of the file channel's process, the self-test of the sandbox with its port, the proof of the file channel
# and the restore. Each has a bound of its own (`worker._HYDRATE_TIMEOUT_S`).
START_TIMEOUT_S = (
    RESOLVE_TIMEOUT_S
    + (STORAGE_TIMEOUT_S + LIST_TIMEOUT_S + CHECKS_TIMEOUT_S)
    + (STORAGE_TIMEOUT_S + REFERENCE_CHECKS_TIMEOUT_S)
)

_logger = logging.getLogger(__name__)


class Verdict(enum.Enum):
    """Why a start ended on a verdict, as the session's trace names it."""

    SESSION_TOKEN = 'session_token_does_not_resolve'  # noqa: S105 — a verdict's name, not a token
    SESSION_RECORD = 'session_record_malformed'
    NO_DATA_SCOPE = 'session_states_no_data_scope'
    PROJECT_STORAGE = 'project_storage_not_readable'
    REGISTRY_RECORDS = 'registry_records_at_fault'
    FILE_CHECK = 'file_fails_a_check'
    MODEL_ACCESS = 'model_access_not_configured'


class StartVerdictError(Exception):
    """The start failed on something a fresh execution would meet again.

    The message names what is at fault and never a storage location, so it can be shown to a curator as it is.

    Attributes:
        verdict: Which of the design's verdicts it is.
    """

    def __init__(self, verdict: Verdict, message: str) -> None:
        super().__init__(message)
        self.verdict = verdict


class RegistryRecordsError(Exception):
    """The sample metadata service reports a fault in the registry's records; the message is its own."""


class EmptyFileMapError(Exception):
    """The session's file map holds no file, and the proof of the file channel at the start needs one to read.

    A fault of the deployment's reference data, which has to give every session at least one file: a resource may
    have none for a session, and a scope may list no family.
    """


@dataclasses.dataclass(frozen=True)
class SessionFiles:
    """What the guest of one execution can read: the files of its scope's families, and the reference data.

    Attributes:
        files: The file map: each file's guest path, which is the name it is read under, with the generation
            of its object that every read of the execution is of. It holds the reference data in every session,
            and at least one file.
        gate: The check in front of each launch that serves the agent; `None` when the map holds no file of a
            dataset, so that the guest reads nothing the session's access decides.
    """

    files: Mapping[str, object_storage.PinnedObject]
    gate: launch_gate.LaunchGate | None


class FamilyFileLocations:
    """The worker's own call to the sample metadata service, as itself within its session."""

    def __init__(
        self,
        channel: grpc.Channel,
        session_token: str,
        *,
        timeout: float = LIST_TIMEOUT_S,
        wait: Callable[[float], None] = time.sleep,
    ) -> None:
        """Bind the call to its session.

        Args:
            channel: A channel to the sample metadata service, presenting the worker's own identity.
            session_token: The session the worker serves.
            timeout: Seconds the call may take, with every further attempt and the waits between them.
            wait: Waits the seconds it is given, between one attempt and the next.
        """
        self._channel = channel
        self._stub = sample_metadata_pb2_grpc.SampleMetadataStub(channel)
        self._metadata = claim_mod.metadata_for(sandbox_options_pb2.CALLING_AS_WORKER_SESSION, session_token)
        self._timeout = timeout
        self._wait = wait

    def list(self) -> Sequence[sample_metadata_pb2.FileSetLocations]:
        """Every file set of the families of the session's data scope, with where each file lies.

        The call reads and changes nothing, so an answer of UNAVAILABLE is followed by up to `LIST_RETRIES` further
        attempts, each within what is left of the one deadline. An attempt waits for a connection within what it
        has. It does not wait for the worker's ID token: gRPC asks for the token once the channel has a connection
        and ends the attempt at once with UNAVAILABLE when it cannot be fetched, which is attempted again like the
        service's own. No other failure is attempted again: DEADLINE_EXCEEDED, and a service that was not reached,
        come when that deadline has passed, and leave no time for another attempt.

        Raises:
            RegistryRecordsError: FAILED_PRECONDITION, the service's status for a fault in a file set, a family
                with more file sets than it lists, or a scope with more files than a session may read.
            connection_wait.ServiceNotReachedError: An attempt waited for a connection to the service, and the
                deadline passed without one.
            grpc.RpcError: Any other failure: the service or the registry behind it gave no answer, on the last
                attempt when it said so with UNAVAILABLE, or an invariant between the worker and the service is
                broken.
        """
        deadline = time.monotonic() + self._timeout
        attempt = 1
        while True:
            try:
                return self._attempt(timeout=deadline - time.monotonic(), further=attempt > 1)
            except grpc.RpcError as error:
                if not isinstance(error, grpc.Call) or error.code() is not grpc.StatusCode.UNAVAILABLE:
                    raise
                left_after_the_wait = deadline - time.monotonic() - LIST_RETRY_WAIT_S
                if attempt > LIST_RETRIES or left_after_the_wait < _RUNNING_SERVICE_ANSWER_S:
                    raise
            _logger.warning(
                'attempt %d of %d to list the file locations ended with %s; the next attempt follows in %.0f s',
                attempt,
                LIST_RETRIES + 1,
                grpc.StatusCode.UNAVAILABLE.name,
                LIST_RETRY_WAIT_S,
            )
            self._wait(LIST_RETRY_WAIT_S)
            attempt += 1

    def _attempt(self, *, timeout: float, further: bool) -> Sequence[sample_metadata_pb2.FileSetLocations]:
        """One call, within `timeout` seconds, which it may spend waiting for a connection.

        Args:
            timeout: Seconds the call may take.
            further: Whether the call follows another attempt, so that `timeout` is what was left of the step's
                deadline and an error that states it says so.

        Raises:
            RegistryRecordsError: The service answered FAILED_PRECONDITION.
            connection_wait.ServiceNotReachedError: `timeout` passed without a connection to the service.
            grpc.RpcError: Any other failure.
        """
        try:
            response = connection_wait.call(
                self._stub.ListFamilyFileLocations,
                empty_pb2.Empty(),
                channel=self._channel,
                service='the sample metadata service',
                timeout=timeout,
                left_of=self._timeout if further else None,
                metadata=self._metadata,
            )
        except grpc.RpcError as error:
            if isinstance(error, grpc.Call) and error.code() is grpc.StatusCode.FAILED_PRECONDITION:
                raise RegistryRecordsError(error.details()) from error
            raise
        return response.file_sets


def files_at_start(
    *,
    resolver: session_scope.SessionResolver,
    locations: FamilyFileLocations,
    template: dataset_storage.StorageTemplate,
    reads: object_storage.CloudStorage,
    resources_bucket: str,
) -> SessionFiles:
    """Decide what the execution's guest can read: the files of its scope's families, and the reference data. Blocking.

    Args:
        resolver: Resolves the worker's session.
        locations: Asks the sample metadata service which files the session may read.
        template: Names the storage of the session's Project.
        reads: Asks storage about that storage, about the resources bucket and about each object.
        resources_bucket: The deployment's resources bucket, which holds the reference data.

    Raises:
        StartVerdictError: The auth service refuses the session token or cannot read the session's stored
            record, the session states no data scope, the Project's storage refuses the worker or does not
            exist, the sample metadata service reports a fault in the registry's records, or a file fails one
            of the worker's checks.
        Exception: Any fault: the auth service or the sample metadata service out of reach, the platform's
            refusal of the worker's call to either, storage that could not be reached or did not answer in
            time, a resources bucket that refuses the worker or lacks a file of the reference data, or a map
            that would hold no file (`EmptyFileMapError`).
    """
    session, scope = _resolved_session(resolver)
    of_families = _scope_files(session, scope, locations=locations, template=template, reads=reads)
    reference = _reference_files(bucket=resources_bucket, reads=reads)
    _logger.info('the guest reads %d files of reference data', len(reference))
    files = {**of_families, **reference}
    if not files:
        raise EmptyFileMapError(
            "the session's file map holds no file: the deployment's reference data has to give every session at "
            'least one, because the proof of the file channel at the start reads one'
        )
    # The gate asks again whether the session resolves, which decides what it reads of a dataset and nothing of
    # the reference data.
    gate = launch_gate.LaunchGate(resolver) if of_families else None
    return SessionFiles(files=types.MappingProxyType(files), gate=gate)


def _resolved_session(
    resolver: session_scope.SessionResolver,
) -> tuple[auth_pb2.SessionContext, tuple[str, ...]]:
    """The worker's session as the auth service resolves it, and the families of its data scope.

    Raises:
        StartVerdictError: The auth service refuses the session token or cannot read the session's stored
            record, or the session states no data scope.
        Exception: Any fault of the call to the auth service.
    """
    try:
        with tool_tracing.step('sandbox.resolve_session', kind=trace.SpanKind.CLIENT):
            session = resolver.resolve(timeout=RESOLVE_TIMEOUT_S, wait_for_ready=True)
    except session_mod.UnresolvedSessionError as error:
        raise StartVerdictError(
            Verdict.SESSION_TOKEN,
            'the auth service refuses the session token: the session is unknown, expired or revoked, or its '
            'Project is no longer in the ACL',
        ) from error
    except session_scope.MalformedSessionRecordError as error:
        raise StartVerdictError(
            Verdict.SESSION_RECORD,
            "the auth service cannot read the session's stored record: its data scope or its ClinVar mask is "
            'malformed, and stays so until the record is corrected',
        ) from error
    try:
        return session, session_scope.data_scope(session)
    except session_scope.NoDataScopeError as error:
        raise StartVerdictError(
            Verdict.NO_DATA_SCOPE,
            'the resolved session states no data scope, as an auth service that predates data scopes answers; '
            'the worker serves files by the scope and does not start without one',
        ) from error


def _scope_files(
    session: auth_pb2.SessionContext,
    scope: Sequence[str],
    *,
    locations: FamilyFileLocations,
    template: dataset_storage.StorageTemplate,
    reads: object_storage.CloudStorage,
) -> dict[str, object_storage.PinnedObject]:
    """The files of the families of `scope`, each checked: none for a scope that lists no family, which asks nothing.

    Raises:
        StartVerdictError: The Project's storage refuses the worker or does not exist, the sample metadata
            service reports a fault in the registry's records, or a file fails one of the worker's checks.
        Exception: Any fault of the sample metadata service or of storage.
    """
    if not scope:
        _logger.info("the session's data scope names no family: the guest reads no file of a dataset")
        return {}
    project_id = session.project.id
    storage = template.storage_of(project_id)
    try:
        files, file_sets = _dataset_files(locations, storage, reads)
    except object_storage.StorageRefusedError as error:
        raise StartVerdictError(
            Verdict.PROJECT_STORAGE,
            f'the storage of the dataset of Project {project_id!r} refuses the sandbox account, or does not exist '
            "under the name the deployment's storage template gives it",
        ) from error
    _logger.info(
        'the guest reads %d files of %d file sets of the dataset of Project %s', len(files), file_sets, project_id
    )
    return files


def _dataset_files(
    locations: FamilyFileLocations, storage: dataset_storage.Storage, reads: object_storage.CloudStorage
) -> tuple[dict[str, object_storage.PinnedObject], int]:
    """The dataset's part of the file map, and how many file sets it is of.

    Raises:
        StartVerdictError: The sample metadata service reports a fault in the registry's records, or a file
            fails one of the worker's checks.
        object_storage.StorageRefusedError: Storage refuses the worker's account, or holds no storage under
            the Project's name.
        Exception: Any fault of the sample metadata service or of storage.
    """
    with tool_tracing.step('sandbox.probe_dataset_storage', kind=trace.SpanKind.CLIENT):
        file_checks.require_readable(reads, storage.name, deadline=time.monotonic() + STORAGE_TIMEOUT_S)
    try:
        with tool_tracing.step('sandbox.list_file_locations', kind=trace.SpanKind.CLIENT) as span:
            file_sets = locations.list()
            span.set_attribute(tool_tracing.FILE_SETS_COUNT, len(file_sets))
            span.set_attribute(tool_tracing.FILES_COUNT, sum(len(file_set.files) for file_set in file_sets))
    except RegistryRecordsError as error:
        raise StartVerdictError(
            Verdict.REGISTRY_RECORDS, f"the sample metadata service reports a fault in the registry's records: {error}"
        ) from error
    try:
        with tool_tracing.step('sandbox.check_dataset_files', kind=trace.SpanKind.CLIENT) as span:
            files = file_checks.checked_files(
                file_sets, storage=storage, reads=reads, deadline=time.monotonic() + CHECKS_TIMEOUT_S
            )
            span.set_attribute(tool_tracing.FILES_COUNT, len(files))
    except file_checks.FileCheckError as error:
        raise StartVerdictError(Verdict.FILE_CHECK, str(error)) from error
    return files, len(file_sets)


def _reference_files(*, bucket: str, reads: object_storage.CloudStorage) -> dict[str, object_storage.PinnedObject]:
    """The reference data's part of the file map, the same for every session.

    The request that shows the resources bucket can be read has the bound of the one for a Project's storage, in
    every start: it is the first request to storage where the scope lists no family. The checks have their own.

    Raises:
        reference_data.ReferenceFaultError: The bucket refuses the worker or does not exist, or lacks a file.
        Exception: Any other fault of storage or of a resource.
    """
    with tool_tracing.step('sandbox.probe_resources_bucket', kind=trace.SpanKind.CLIENT):
        reference_data.require_readable(reads, bucket, deadline=time.monotonic() + STORAGE_TIMEOUT_S)
    with tool_tracing.step('sandbox.check_reference_files', kind=trace.SpanKind.CLIENT) as span:
        files = reference_data.checked_files(
            REFERENCE_DATA, bucket=bucket, reads=reads, deadline=time.monotonic() + REFERENCE_CHECKS_TIMEOUT_S
        )
        span.set_attribute(tool_tracing.FILES_COUNT, len(files))
    return files
