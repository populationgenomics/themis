"""The pinned release at the service's start and on the first rpc that reads it.

The start checks that the release is whole where it is pinned and loads none of it; the first
`GetStructureFromRelease` or `Locate` opens its store. Driven on the synthetic release
(`themis.testing.reference_release`), each test on a copy of its own, since each removes or alters a file. The
transcript rpc stands for both: it reaches no upstream, and the two read the release through the same
`release.CheckedRelease`. `Splice.PredictSpliceAi2` reads it too, and its tests are with the splice interface's.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import pathlib
from collections.abc import AsyncIterator, Callable
from typing import override

import bagz
import grpc
import grpc.aio
import httpx2
import pytest
from weaver_data_provider import genome as genome_mod
from weaver_data_provider import store as store_mod
from weaver_data_provider.build import genome as genome_build
from weaver_data_provider.v1 import bundle_pb2, store_pb2

from themis.common import authored_status
from themis.rpc import transcript_pb2, transcript_pb2_grpc, variant_pb2, variant_pb2_grpc
from themis.services.evidence import reference_load
from themis.services.evidence import release as release_mod
from themis.services.evidence.tests import authz
from themis.services.evidence.transcript import backend as transcript_backend
from themis.services.evidence.transcript import servicer as servicer_mod
from themis.services.evidence.variant import backend as variant_backend
from themis.services.evidence.variant import servicer as variant_servicer
from themis.testing import reference_release

_STORE = reference_release.BUILDS.refseq38
_GENOME = reference_release.BUILDS.genome38
_MANE_SELECT = transcript_pb2.GetStructureRequest(transcript='NM_900001.2', genome_build='GRCh38')


@pytest.fixture
def root(tmp_path: pathlib.Path) -> pathlib.Path:
    return reference_release.build(tmp_path / 'release')


def _checked(root: pathlib.Path) -> release_mod.CheckedRelease:
    """The service's start-up check of the release under `root`, and what it hands the adapters that read it."""
    return release_mod.check_release(str(root), reference_release.BUILDS, storage_client=None)


def _no_network(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError(f'GetStructureFromRelease reached the network: {request.url}')


class _Arrivals(transcript_backend.LiveBackend):
    """The live backend, telling a test when two `GetStructureFromRelease` calls have reached it."""

    def __init__(self, http_client: httpx2.AsyncClient, release: release_mod.CheckedRelease) -> None:
        super().__init__(http_client, release)
        self._arrived = 0
        self.two_arrived = asyncio.Event()

    @override
    async def get_structure_from_release(
        self, request: transcript_pb2.GetStructureRequest
    ) -> transcript_pb2.GetStructureResponse:
        self._arrived += 1
        if self._arrived == 2:
            self.two_arrived.set()
        return await super().get_structure_from_release(request)


@contextlib.asynccontextmanager
async def _serving_backend(
    release: release_mod.CheckedRelease,
) -> AsyncIterator[tuple[transcript_pb2_grpc.TranscriptAsyncStub, _Arrivals]]:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(_no_network)) as http_client:
        backend = _Arrivals(http_client, release)

        def register(server: grpc.aio.Server) -> None:
            transcript_pb2_grpc.add_TranscriptServicer_to_server(servicer_mod.Servicer(backend), server)

        async with authz.gated(register) as channel:
            yield transcript_pb2_grpc.TranscriptStub(channel), backend


@contextlib.asynccontextmanager
async def _serving(release: release_mod.CheckedRelease) -> AsyncIterator[transcript_pb2_grpc.TranscriptAsyncStub]:
    async with _serving_backend(release) as (stub, _):
        yield stub


@pytest.mark.parametrize(
    'missing',
    [
        f'{_GENOME}/{genome_mod.CATALOGUE}',
        f'{_GENOME}/{genome_mod.BLOCKS}',
        f'{_STORE}/{store_mod.MANIFEST}',
        f'{_STORE}/{store_mod.KEYS}',
        f'{_STORE}/{store_mod.INTERVALS}',
    ],
)
def test_the_start_refuses_a_release_with_a_file_missing(root: pathlib.Path, missing: str) -> None:
    (root / missing).unlink()

    with pytest.raises(FileNotFoundError, match=pathlib.PurePosixPath(missing).name.replace('.', r'\.')):
        _checked(root)


def test_the_start_refuses_a_release_with_a_shard_missing(root: pathlib.Path) -> None:
    shard = min((root / 'shards').glob('*.bagz'))
    shard.unlink()

    with pytest.raises(FileNotFoundError, match=shard.name):
        _checked(root)


def test_the_start_refuses_a_store_file_that_differs_from_what_its_manifest_records(root: pathlib.Path) -> None:
    keys = root / _STORE / store_mod.KEYS
    keys.write_bytes(keys.read_bytes() + b'\x00')

    with pytest.raises(ValueError, match=rf'{store_mod.KEYS}: crc32c \w+, the manifest records \w+'):
        _checked(root)


def _rewrite_manifest(root: pathlib.Path, edit: Callable[[store_pb2.StoreManifest], None]) -> None:
    """Pass the store's manifest through `edit` and write it back as the builder writes one."""
    store = root / _STORE
    manifest = store_mod.read_manifest(str(store))
    edit(manifest)
    zstd = bagz.Writer.Options(compression=bagz.CompressionZstd())
    with bagz.Writer(str(store / store_mod.MANIFEST), zstd) as writer:
        writer.write(manifest.SerializeToString())


def test_the_start_refuses_a_manifest_that_records_no_digest_for_an_index_file(root: pathlib.Path) -> None:
    def drop_the_keys_entry(manifest: store_pb2.StoreManifest) -> None:
        kept = [entry for entry in manifest.index_files if entry.path != store_mod.KEYS]
        del manifest.index_files[:]
        manifest.index_files.extend(kept)

    _rewrite_manifest(root, drop_the_keys_entry)

    with pytest.raises(ValueError, match=rf"records no digest for \['{store_mod.KEYS}'\]"):
        _checked(root)


def test_the_start_refuses_a_digest_it_cannot_check(root: pathlib.Path) -> None:
    def record_an_md5(manifest: store_pb2.StoreManifest) -> None:
        manifest.shards[0].digest_algorithm = 'md5'

    _rewrite_manifest(root, record_an_md5)

    with pytest.raises(ValueError, match='cannot check a md5 digest'):
        _checked(root)


def test_the_start_refuses_a_store_and_a_genome_on_different_assemblies(root: pathlib.Path) -> None:
    genome_build.build_genome(root / 'inputs' / 'genome.fna.gz', root / 'genome37', assembly=bundle_pb2.ASSEMBLY_GRCH37)
    builds = dataclasses.replace(reference_release.BUILDS, genome38='genome37')

    with pytest.raises(ValueError, match='different assemblies'):
        release_mod.check_release(str(root), builds, storage_client=None)


def test_the_first_call_opens_the_store_the_start_checked(root: pathlib.Path) -> None:
    release = _checked(root)

    async def run() -> transcript_pb2.GetStructureResponse:
        async with _serving(release) as stub:
            return await stub.GetStructureFromRelease(_MANE_SELECT)

    assert asyncio.run(run()).gene == 'TSTFWD'


def test_the_store_is_opened_by_the_first_call_and_not_again_by_the_second(root: pathlib.Path) -> None:
    built = reference_release.open_built(root)
    opens = reference_release.StoreOpens(built)
    release = reference_release.checked(built, open_store=opens)

    async def run() -> tuple[int, int, int]:
        async with _serving(release) as stub:
            before = opens.count
            await stub.GetStructureFromRelease(_MANE_SELECT)
            after_the_first = opens.count
            await stub.GetStructureFromRelease(_MANE_SELECT)
            return before, after_the_first, opens.count

    assert asyncio.run(run()) == (0, 1, 1)


def test_two_first_calls_at_once_wait_for_one_open_of_the_store(root: pathlib.Path) -> None:
    built = reference_release.open_built(root)
    opens = reference_release.StoreOpens(built, held=True)
    release = reference_release.checked(built, open_store=opens)

    async def run() -> list[str]:
        async with _serving_backend(release) as (stub, backend):
            first = asyncio.ensure_future(stub.GetStructureFromRelease(_MANE_SELECT))
            second = asyncio.ensure_future(stub.GetStructureFromRelease(_MANE_SELECT))
            # Both calls are waiting for the store before its open may finish.
            await backend.two_arrived.wait()
            opens.let_through.set()
            return [(await first).gene, (await second).gene]

    assert asyncio.run(run()) == ['TSTFWD', 'TSTFWD']
    assert opens.count == 1


def test_a_store_that_does_not_open_fails_the_call_as_a_fault_and_never_as_an_unknown_transcript(
    root: pathlib.Path,
) -> None:
    release = _checked(root)
    (root / _STORE / store_mod.KEYS).unlink()

    async def run() -> grpc.aio.AioRpcError:
        async with _serving(release) as stub:
            with pytest.raises(grpc.aio.AioRpcError) as failed:
                await stub.GetStructureFromRelease(_MANE_SELECT)
            return failed.value

    failure = asyncio.run(run())
    assert failure.code() == grpc.StatusCode.UNAVAILABLE
    assert authored_status.authored(failure)
    details = failure.details() or ''
    assert 'the pinned RefSeq GRCh38 release' in details
    assert str(root) not in details


def test_the_call_after_a_failed_open_opens_the_store_again(root: pathlib.Path) -> None:
    release = _checked(root)
    keys = root / _STORE / store_mod.KEYS
    held = keys.read_bytes()

    async def run() -> tuple[grpc.StatusCode, transcript_pb2.GetStructureResponse]:
        async with _serving(release) as stub:
            keys.unlink()
            with pytest.raises(grpc.aio.AioRpcError) as failed:
                await stub.GetStructureFromRelease(_MANE_SELECT)
            keys.write_bytes(held)
            return failed.value.code(), await stub.GetStructureFromRelease(_MANE_SELECT)

    code, answer = asyncio.run(run())
    assert code == grpc.StatusCode.UNAVAILABLE
    assert answer.gene == 'TSTFWD'


def test_a_store_that_does_not_open_is_logged_with_its_cause(
    root: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The caller is told only that the load failed, so the log is the one record of why."""
    cause = OSError('the bucket did not answer')
    release = reference_release.checked(
        reference_release.open_built(root), open_store=reference_release.StoreOpens(cause)
    )
    caplog.set_level(logging.ERROR, logger=reference_load.__name__)

    async def run() -> None:
        async with _serving(release) as stub:
            with pytest.raises(grpc.aio.AioRpcError):
                await stub.GetStructureFromRelease(_MANE_SELECT)

    asyncio.run(run())
    [record] = [r for r in caplog.records if r.name == reference_load.__name__]
    assert record.exc_info is not None
    assert record.exc_info[1] is cause
    assert _STORE in record.getMessage()


# A storage fault as a read of the bucket raises one: its text holds the object's path.
_STORAGE_FAULT = 'gs://tst-resources/shards/tst.bagz: connection reset'


def test_a_read_of_the_store_that_fails_ends_a_structure_call_as_a_fault_and_the_log_names_the_store(
    root: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    release = reference_release.checked(reference_release.open_with_faults(root, store=OSError(_STORAGE_FAULT)))
    caplog.set_level(logging.ERROR, logger=reference_load.__name__)

    async def run() -> grpc.aio.AioRpcError:
        async with _serving(release) as stub:
            with pytest.raises(grpc.aio.AioRpcError) as failed:
                await stub.GetStructureFromRelease(_MANE_SELECT)
            return failed.value

    failure = asyncio.run(run())
    assert failure.code() == grpc.StatusCode.UNAVAILABLE
    assert authored_status.authored(failure)
    details = failure.details() or ''
    assert 'could not read the pinned RefSeq GRCh38 release' in details
    assert 'tst-resources' not in details
    assert _STORE not in details
    [record] = [r for r in caplog.records if r.name == reference_load.__name__]
    assert _STORE in record.getMessage()


@contextlib.asynccontextmanager
async def _serving_variant(release: release_mod.CheckedRelease) -> AsyncIterator[variant_pb2_grpc.VariantAsyncStub]:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(_no_network)) as http_client:
        backend = variant_backend.LiveBackend(http_client, release)

        def register(server: grpc.aio.Server) -> None:
            variant_pb2_grpc.add_VariantServicer_to_server(variant_servicer.Servicer(backend), server)

        async with authz.gated(register) as channel:
            yield variant_pb2_grpc.VariantStub(channel)


def test_a_read_of_the_store_that_fails_ends_a_locate_call_as_a_fault_and_never_as_an_unknown_target(
    root: pathlib.Path,
) -> None:
    release = reference_release.checked(reference_release.open_with_faults(root, store=OSError(_STORAGE_FAULT)))
    request = variant_pb2.LocateRequest(
        transcript='NM_900001.2',
        genome_build='GRCh38',
        variants=[variant_pb2.VariantExpression(hgvs='NM_900001.2:c.13A>G')],
    )

    async def run() -> grpc.aio.AioRpcError:
        async with _serving_variant(release) as stub:
            with pytest.raises(grpc.aio.AioRpcError) as failed:
                await stub.Locate(request)
            return failed.value

    failure = asyncio.run(run())
    assert failure.code() == grpc.StatusCode.UNAVAILABLE
    assert authored_status.authored(failure)
    details = failure.details() or ''
    assert 'could not read the pinned RefSeq GRCh38 release' in details
    assert 'tst-resources' not in details


def test_a_structure_request_on_another_build_is_refused_without_opening_the_store(root: pathlib.Path) -> None:
    release = _checked(root)
    (root / _STORE / store_mod.KEYS).unlink()  # an open would fail, and the call would end UNAVAILABLE

    async def run() -> grpc.aio.AioRpcError:
        async with _serving(release) as stub:
            with pytest.raises(grpc.aio.AioRpcError) as refused:
                await stub.GetStructureFromRelease(
                    transcript_pb2.GetStructureRequest(transcript='NM_900001.2', genome_build='GRCh37')
                )
            return refused.value

    assert asyncio.run(run()).code() == grpc.StatusCode.FAILED_PRECONDITION


def test_a_locate_request_on_another_build_is_refused_without_opening_the_store(root: pathlib.Path) -> None:
    release = _checked(root)
    (root / _STORE / store_mod.KEYS).unlink()  # an open would fail, and the call would end UNAVAILABLE
    request = variant_pb2.LocateRequest(
        transcript='NM_900001.2',
        genome_build='GRCh37',
        variants=[variant_pb2.VariantExpression(hgvs='NM_900001.2:c.13A>G')],
    )

    async def run() -> grpc.aio.AioRpcError:
        async with _serving_variant(release) as stub:
            with pytest.raises(grpc.aio.AioRpcError) as refused:
                await stub.Locate(request)
            return refused.value

    assert asyncio.run(run()).code() == grpc.StatusCode.FAILED_PRECONDITION
