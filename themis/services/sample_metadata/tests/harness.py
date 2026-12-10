"""The harness the sample metadata tests share: a seeded registry, sessions, and the server as deployed.

The server runs behind the auth interceptor with the shared authorization fixture's callers, over the
fixture backend built from a seed document, and resolves the one token its callers' claims carry to
whichever session a test states. Every id and location is invented; the toy dataset is the one
`docs/design/family-data.md` walks through. Imported by the test modules as a module.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import override

import grpc
import grpc.aio
from google.protobuf import empty_pb2

from themis.clients.auth import claim as claim_mod
from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth import session as session_mod
from themis.common import authored_status
from themis.family_data import phenotype_terms
from themis.rpc import auth_pb2, sample_metadata_pb2, sample_metadata_pb2_grpc, sandbox_options_pb2
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import fixture, phenotype_labels
from themis.services.sample_metadata import servicer as servicer_mod
from themis.testing import auth as auth_fixture
from themis.testing import in_process_grpc

PROJECT = 'ds-a'
STORAGE = 'gs://example-ds-a'
# The release of the phenotype ontology that `labels` stands for.
RELEASE = '2026-09-01'
ANALYSIS_ID = 'an_00000000-0000-4000-8000-000000000000'
_TOKEN = 'a-session-token'

# The callers the rpc meets, as the gate sees them, each naming the one session a test states.
WORKER: auth_fixture.Metadata = (
    *auth_fixture.SANDBOX_JOB,
    *auth_fixture.claim(sandbox_options_pb2.CALLING_AS_WORKER_SESSION, _TOKEN),
)
WORKER_UNRESOLVED_SESSION: auth_fixture.Metadata = (
    *auth_fixture.SANDBOX_JOB,
    *auth_fixture.claim(sandbox_options_pb2.CALLING_AS_WORKER_SESSION, 'a-token-that-does-not-resolve'),
)
AGENT: auth_fixture.Metadata = (
    *auth_fixture.SANDBOX_JOB,
    *auth_fixture.claim(sandbox_options_pb2.CALLING_AS_AGENT_SESSION, _TOKEN),
)
WEB: auth_fixture.Metadata = auth_fixture.WEB
WEB_IN_SESSION: auth_fixture.Metadata = (
    *auth_fixture.WEB,
    *auth_fixture.claim(sandbox_options_pb2.CALLING_AS_SELF, _TOKEN),
)
OPERATOR: auth_fixture.Metadata = auth_fixture.CLU
OPERATOR_IN_SESSION: auth_fixture.Metadata = (
    *auth_fixture.CLU,
    *auth_fixture.claim(sandbox_options_pb2.CALLING_AS_SELF, _TOKEN),
)

Seed = dict[str, object]

# Characters that Python's `str.strip` removes and ECMAScript's `trim` keeps. A check of "non-blank" written
# with one accepts ids that the other refuses, which a rule on the characters themselves does not.
SEPARATORS_PYTHON_STRIPS = ('\x1c', '\x1d', '\x1e', '\x1f', '\x85')

# The contract's names for the kinds, as a seed states them.
ALIGNED_READS = 'FILE_SET_KIND_ALIGNED_READS'
GENOME_VCF = 'FILE_SET_KIND_GENOME_VCF'
REPEAT_CALLS = 'FILE_SET_KIND_SHORT_TANDEM_REPEAT_CALLS'
SV_CALLS = 'FILE_SET_KIND_STRUCTURAL_VARIANT_CALLS'
CNV_CALLS = 'FILE_SET_KIND_COPY_NUMBER_CALLS'
TABLES = 'FILE_SET_KIND_ANNOTATION_TABLES'


def indexed(
    record_id: str, kind: str, samples: Sequence[str], name: str, *, storage: str = STORAGE
) -> dict[str, object]:
    """A seeded record of one file at `name` in the dataset's storage, its index at `name` plus `.idx`."""
    files = {'file': f'{storage}/{name}', 'index': f'{storage}/{name}.idx'}
    return {'id': record_id, 'kind': kind, 'samples': list(samples), 'files': files}


def tables(
    record_id: str, samples: Sequence[str], file_names: Sequence[str], *, storage: str = STORAGE
) -> dict[str, object]:
    """A seeded set of annotation tables with a file of each of `file_names` in one directory of the storage.

    Each file is registered under the key that is its name up to the first dot, as `manifest.json` is under
    `manifest`.

    Raises:
        ValueError: Two of `file_names` are the same up to the first dot, so one key would hold both.
    """
    objects = {name.partition('.')[0]: f'tables/{record_id}/{name}' for name in file_names}
    if len(objects) != len(file_names):
        raise ValueError('two file names are the same up to the first dot; state their keys with keyed_tables')
    return keyed_tables(record_id, samples, objects, storage=storage)


def keyed_tables(
    record_id: str, samples: Sequence[str], objects: Mapping[str, str], *, storage: str = STORAGE
) -> dict[str, object]:
    """A seeded set of annotation tables holding, under each key of `objects`, the object of that name."""
    files = {key: f'{storage}/{name}' for key, name in objects.items()}
    return {'id': record_id, 'kind': TABLES, 'samples': list(samples), 'files': files}


def member(
    external_id: str | None = 'inst-0000',
    *,
    sex: str = 'SEX_UNKNOWN',
    affected: str = 'AFFECTED_STATUS_UNKNOWN',
    father: str | None = None,
    mother: str | None = None,
    present: Sequence[str] = (),
    absent: Sequence[str] = (),
    age_of_onset: str = '',
    notes: str = '',
    samples: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """A seeded member called `external_id`, with nothing recorded about them but what is stated."""
    return {
        'external_id': external_id,
        'sex': sex,
        'affected': affected,
        'father': father,
        'mother': mother,
        'phenotype_terms_present': list(present),
        'phenotype_terms_absent': list(absent),
        'age_of_onset': age_of_onset,
        'notes': notes,
        'samples': dict(samples or {}),
    }


def family(
    *samples: str,
    external_id: str | None = 'fam-00',
    description: str = '',
    members: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """A seeded family of `members`, or else of one member for each of `samples`, a genome of theirs."""
    if members is None:
        members = {
            f'p-of-{sample_id}': member(f'inst-of-{sample_id}', samples={sample_id: 'genome'}) for sample_id in samples
        }
    return {'external_id': external_id, 'description': description, 'members': dict(members)}


def seed(datasets: Mapping[str, object]) -> Seed:
    """The seed document over `datasets`, each a Project id with its dataset."""
    return {'datasets': dict(datasets)}


def dataset(families: Mapping[str, object], records: Sequence[object]) -> dict[str, object]:
    return {'families': dict(families), 'records': list(records)}


def toy_dataset() -> dict[str, object]:
    """Dataset `ds-a` of family-data.md: family `f-7` with its records, and a second family `f-8`.

    Record `91` is made from samples of both families, so it is no family's file set.
    """
    child = member(
        'inst-0042',
        sex='SEX_FEMALE',
        affected='AFFECTED_STATUS_AFFECTED',
        father='p-73',
        mother='p-72',
        present=['HP:0001263'],
        absent=['HP:0001250'],
        age_of_onset='Infantile onset',
        notes='Hypotonia from birth.',
        samples={'s-711': 'exome', 's-712': 'genome'},
    )
    mother = member('inst-0043', sex='SEX_FEMALE', affected='AFFECTED_STATUS_UNAFFECTED', samples={'s-721': 'genome'})
    father = member('inst-0044', sex='SEX_MALE', affected='AFFECTED_STATUS_UNAFFECTED')
    return dataset(
        {
            'f-7': family(
                external_id='fam-19',
                description='Developmental delay in the child. Parents unaffected.',
                members={'p-71': child, 'p-72': mother, 'p-73': father},
            ),
            'f-8': family('s-811', external_id='fam-20'),
        },
        [
            indexed('11', ALIGNED_READS, ['s-711'], 'exome/cram/inst-0042.cram'),
            indexed('12', GENOME_VCF, ['s-711'], 'exome/gvcf/inst-0042.g.vcf.gz'),
            indexed('21', ALIGNED_READS, ['s-712'], 'cram/inst-0042.cram'),
            indexed('22', GENOME_VCF, ['s-712'], 'gvcf/inst-0042.g.vcf.gz'),
            indexed('23', REPEAT_CALLS, ['s-712'], 'str/inst-0042.vcf.gz'),
            indexed('31', ALIGNED_READS, ['s-721'], 'cram/inst-0043.cram'),
            indexed('32', GENOME_VCF, ['s-721'], 'gvcf/inst-0043.g.vcf.gz'),
            indexed('33', REPEAT_CALLS, ['s-721'], 'str/inst-0043.vcf.gz'),
            indexed('41', SV_CALLS, ['s-712', 's-721'], 'sv/fam-19.vcf.gz'),
            keyed_tables(
                '56',
                ['s-711'],
                {
                    'manifest': 'tables/exome/fam-19/manifest.json',
                    'variants': 'tables/exome/fam-19/variants.parquet',
                    'transcripts': 'tables/exome/fam-19/transcripts.parquet',
                },
            ),
            keyed_tables(
                '57',
                ['s-712', 's-721'],
                {
                    'manifest': 'tables/genome/fam-19/manifest.json',
                    'variants': 'tables/genome/fam-19/variants.parquet',
                    'transcripts': 'tables/genome/fam-19/transcripts.parquet',
                    'sv': 'tables/genome/fam-19/sv.parquet',
                    'repeats': 'tables/genome/fam-19/repeats.parquet',
                    'notes': 'tables/genome/fam-19/tables.md',
                },
            ),
            indexed('81', ALIGNED_READS, ['s-811'], 'cram/inst-0050.cram'),
            indexed('91', SV_CALLS, ['s-712', 's-811'], 'sv/both.vcf.gz'),
        ],
    )


def toy_seed() -> Seed:
    return seed({PROJECT: toy_dataset()})


def family_session(*family_ids: str, project: str = PROJECT) -> auth_pb2.SessionContext:
    """A session of `project` whose data scope lists `family_ids`."""
    return auth_pb2.SessionContext(
        analysis_id=ANALYSIS_ID,
        project=auth_pb2.ProjectGrant(id=project),
        data_scope=auth_pb2.DataScope(family_ids=family_ids),
        clinvar_mask=auth_pb2.ClinVarMask(),
    )


def empty_scope_session() -> auth_pb2.SessionContext:
    """A session that states its data scope, which lists no family."""
    return family_session()


def scopeless_session() -> auth_pb2.SessionContext:
    """A session that states no data scope, which is not the empty one."""
    return auth_pb2.SessionContext(analysis_id=ANALYSIS_ID, project=auth_pb2.ProjectGrant(id=PROJECT))


def projectless_session() -> auth_pb2.SessionContext:
    """A session with a data scope that states no Project."""
    return auth_pb2.SessionContext(analysis_id=ANALYSIS_ID, data_scope=auth_pb2.DataScope(family_ids=['f-7']))


@dataclasses.dataclass(frozen=True)
class Refusal:
    """How a call ended in place of an answer.

    Attributes:
        code: The status code.
        details: The status's details.
        authored: Whether the servicer marked the details as its own, which is what lets the sandbox
            hatch pass them on to the agent.
    """

    code: grpc.StatusCode
    details: str
    authored: bool = False


class FilesOnlyBackend(backend_mod.SampleMetadataBackend):
    """The base of a test's backend that is asked which files a session can read, and nothing else."""

    @override
    async def describe_family(self, project_id: str, family_id: str) -> backend_mod.FamilyDescription | None:
        raise AssertionError('this test describes no family')

    @override
    async def list_project_families(self, project_id: str) -> list[backend_mod.ListedFamily]:
        raise AssertionError("this test lists no Project's families")


def worker_in_session(session_token: str) -> auth_fixture.Metadata:
    """The worker calling as itself within the session `session_token` names."""
    return (
        *auth_fixture.SANDBOX_JOB,
        *auth_fixture.claim(sandbox_options_pb2.CALLING_AS_WORKER_SESSION, session_token),
    )


def agent_in_session(session_token: str) -> auth_fixture.Metadata:
    """The agent's call as the hatch forwards it, within the session `session_token` names."""
    return (
        *auth_fixture.SANDBOX_JOB,
        *auth_fixture.claim(sandbox_options_pb2.CALLING_AS_AGENT_SESSION, session_token),
    )


def labels() -> phenotype_labels.PhenotypeLabels:
    """A small release of the ontology: two current terms, an obsolete one with its replacement, and a merged id."""
    return phenotype_labels.PhenotypeLabels(
        phenotype_terms.Table(
            release=RELEASE,
            terms={
                'HP:0001263': phenotype_terms.Term(label='Global developmental delay'),
                'HP:0001250': phenotype_terms.Term(label='Seizure'),
                'HP:0000002': phenotype_terms.Term(
                    label='A term no longer used', obsolete=True, replaced_by='HP:0001250'
                ),
            },
            merged_into={'HP:0000003': 'HP:0001263'},
        )
    )


async def call[Response](
    backend: backend_mod.SampleMetadataBackend,
    session_resolver: session_mod.SessionResolver,
    rpc: Callable[[sample_metadata_pb2_grpc.SampleMetadataAsyncStub], Awaitable[Response]],
) -> Response | Refusal:
    """Make one call on `backend` behind a gate that resolves sessions through `session_resolver`.

    Args:
        backend: The registry the servicer answers from.
        session_resolver: What the gate resolves a claim's session token through.
        rpc: Makes the call on the stub it is given.
    """
    authorizer = dataclasses.replace(auth_fixture.authorizer(), session_resolver=session_resolver)
    servicer = servicer_mod.Servicer(backend, labels())
    async with in_process_grpc.serving(
        lambda server: sample_metadata_pb2_grpc.add_SampleMetadataServicer_to_server(servicer, server),
        server_interceptors=(interceptor_mod.AuthInterceptor(authorizer),),
    ) as channel:
        try:
            return await rpc(sample_metadata_pb2_grpc.SampleMetadataStub(channel))
        except grpc.aio.AioRpcError as e:
            return Refusal(code=e.code(), details=e.details() or '', authored=authored_status.authored(e))


def listing(
    metadata: auth_fixture.Metadata,
) -> Callable[
    [sample_metadata_pb2_grpc.SampleMetadataAsyncStub], Awaitable[sample_metadata_pb2.ListFamilyFileLocationsResponse]
]:
    """The `ListFamilyFileLocations` call that `metadata`'s caller makes."""

    async def rpc(
        stub: sample_metadata_pb2_grpc.SampleMetadataAsyncStub,
    ) -> sample_metadata_pb2.ListFamilyFileLocationsResponse:
        return await stub.ListFamilyFileLocations(empty_pb2.Empty(), metadata=claim_mod.pairs(metadata))

    return rpc


def describing(
    family_id: str, metadata: auth_fixture.Metadata
) -> Callable[
    [sample_metadata_pb2_grpc.SampleMetadataAsyncStub], Awaitable[sample_metadata_pb2.DescribeFamilyResponse]
]:
    """The `DescribeFamily` call for `family_id` that `metadata`'s caller makes."""

    async def rpc(
        stub: sample_metadata_pb2_grpc.SampleMetadataAsyncStub,
    ) -> sample_metadata_pb2.DescribeFamilyResponse:
        request = sample_metadata_pb2.DescribeFamilyRequest(family_id=family_id)
        return await stub.DescribeFamily(request, metadata=claim_mod.pairs(metadata))

    return rpc


def describe_for_the_web(
    backend: backend_mod.SampleMetadataBackend,
    project_id: str,
    family_id: str,
    metadata: auth_fixture.Metadata = WEB,
) -> sample_metadata_pb2.DescribeProjectFamilyResponse | Refusal:
    """Call `DescribeProjectFamily` on `backend` behind the gate, as `metadata`'s caller.

    A session the caller presents resolves through the shared fixture, to a session of another Project.
    """

    async def rpc(
        stub: sample_metadata_pb2_grpc.SampleMetadataAsyncStub,
    ) -> sample_metadata_pb2.DescribeProjectFamilyResponse:
        request = sample_metadata_pb2.DescribeProjectFamilyRequest(project_id=project_id, family_id=family_id)
        return await stub.DescribeProjectFamily(request, metadata=claim_mod.pairs(metadata))

    return asyncio.run(call(backend, auth_fixture.resolving_to(auth_fixture.SESSION), rpc))


def resolve_reads_for_the_web(
    backend: backend_mod.SampleMetadataBackend,
    project_id: str,
    family_id: str,
    sample_id: str,
    metadata: auth_fixture.Metadata = WEB,
) -> sample_metadata_pb2.ResolveProjectSampleReadsResponse | Refusal:
    """Call `ResolveProjectSampleReads` on `backend` behind the gate, as `metadata`'s caller.

    A session the caller presents resolves through the shared fixture, to a session of another Project.
    """

    async def rpc(
        stub: sample_metadata_pb2_grpc.SampleMetadataAsyncStub,
    ) -> sample_metadata_pb2.ResolveProjectSampleReadsResponse:
        request = sample_metadata_pb2.ResolveProjectSampleReadsRequest(
            project_id=project_id, family_id=family_id, sample_id=sample_id
        )
        return await stub.ResolveProjectSampleReads(request, metadata=claim_mod.pairs(metadata))

    return asyncio.run(call(backend, auth_fixture.resolving_to(auth_fixture.SESSION), rpc))


def _resolving_to(session: auth_pb2.SessionContext) -> session_mod.SessionResolver:
    async def session_resolver(session_token: str) -> auth_pb2.SessionContext:
        if session_token != _TOKEN:
            raise session_mod.UnresolvedSessionError
        return session

    return session_resolver


def list_locations(
    backend: backend_mod.SampleMetadataBackend,
    session: auth_pb2.SessionContext,
    metadata: auth_fixture.Metadata = WORKER,
) -> sample_metadata_pb2.ListFamilyFileLocationsResponse | Refusal:
    """Call `ListFamilyFileLocations` on `backend` behind the gate, as `metadata`'s caller, in `session`."""
    return asyncio.run(call(backend, _resolving_to(session), listing(metadata)))


def describe(
    backend: backend_mod.SampleMetadataBackend,
    session: auth_pb2.SessionContext,
    family_id: str,
    metadata: auth_fixture.Metadata = AGENT,
) -> sample_metadata_pb2.DescribeFamilyResponse | Refusal:
    """Call `DescribeFamily` for `family_id` on `backend` behind the gate, as `metadata`'s caller, in `session`."""
    return asyncio.run(call(backend, _resolving_to(session), describing(family_id, metadata)))


def described(
    document: object, session: auth_pb2.SessionContext, family_id: str
) -> sample_metadata_pb2.DescribeFamilyResponse:
    """The agent's description of `family_id` over the fixture backend seeded with `document`."""
    result = describe(fixture.backend_from_seed(document, source='test'), session, family_id)
    assert isinstance(result, sample_metadata_pb2.DescribeFamilyResponse), result
    return result


def not_described(
    document: object, session: auth_pb2.SessionContext, family_id: str, metadata: auth_fixture.Metadata = AGENT
) -> Refusal:
    """The refusal of the description of `family_id` over the fixture backend seeded with `document`."""
    result = describe(fixture.backend_from_seed(document, source='test'), session, family_id, metadata)
    assert isinstance(result, Refusal), result
    return result


def answered(
    document: object, session: auth_pb2.SessionContext, metadata: auth_fixture.Metadata = WORKER
) -> sample_metadata_pb2.ListFamilyFileLocationsResponse:
    """The answer to the worker over the fixture backend seeded with `document`; a refusal fails the test."""
    result = list_locations(fixture.backend_from_seed(document, source='test'), session, metadata)
    assert isinstance(result, sample_metadata_pb2.ListFamilyFileLocationsResponse), result
    return result


def refused(document: object, session: auth_pb2.SessionContext, metadata: auth_fixture.Metadata = WORKER) -> Refusal:
    """The refusal of a call over the fixture backend seeded with `document`; an answer fails the test."""
    result = list_locations(fixture.backend_from_seed(document, source='test'), session, metadata)
    assert isinstance(result, Refusal), result
    return result
