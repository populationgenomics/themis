"""Tests for the /convert worker: the body→producer→status decision and the assembled app over HTTP.

The status mapping runs offline against a fake producer (no GCS, no network). Integration tests drive
the real producer and the assembled aiohttp app (`build_app`) over a fake-gcs bucket (Docker-gated)
with the transcription converter stubbed at the `litcache.anthropic_ocr` seam, verifying routing,
startup validation and tracing, producer-raise→500 propagation, per-call federation credentials, and
request-token recording. The Claude API transcription itself is `tests/litcache/test_anthropic_ocr.py`'s.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import dataclasses
import datetime
import functools
import json
import pathlib
import threading
import typing
import uuid
from collections import abc

import aiohttp.test_utils
import aiohttp.web
import anthropic.types
import pytest
from anthropic.lib import credentials as anthropic_credentials
from google.api_core import exceptions as api_exceptions
from google.auth import credentials
from google.cloud import storage
from opentelemetry import trace
from opentelemetry.sdk import metrics as sdk_metrics
from opentelemetry.sdk import trace as sdk_trace
from opentelemetry.sdk.metrics import export as metrics_export
from opentelemetry.sdk.trace.export import in_memory_span_exporter

from themis.clients import anthropic_wif
from themis.litcache import anthropic_ocr, joblog, metadata_fields, ocr, variant_reference, work, writer
from themis.litcache import outcome as outcome_mod
from themis.litcache import produce as produce_mod
from themis.litcache.models import litcache_pb2, work_pb2
from themis.reference import stores
from themis.services.convert_worker import __main__ as main_mod
from themis.services.convert_worker import handler as handler_mod
from themis.telemetry import metrics as telemetry_metrics
from themis.telemetry import names, startup, tracing
from themis.testing import in_memory_metrics, litcache_pedigrees, litcache_variants

_DOC_ID = '9f3a0000-0000-4000-8000-000000000010'
_OTHER_DOC_ID = '9f3a0000-0000-4000-8000-000000000011'
_TEXT_PDF = pathlib.Path(__file__).resolve().parents[4] / 'tests' / 'fixtures' / 'litcache' / 'nonoa' / 'source.pdf'
_CAPTURED_AT = datetime.datetime(2026, 7, 1, tzinfo=datetime.UTC)
# The delivery Cloud Tasks names on every request it makes.
_DELIVERY = {
    'X-CloudTasks-QueueName': 'themis-work-interactive',
    'X-CloudTasks-TaskName': '9f3a--main_text',
    'X-CloudTasks-TaskRetryCount': '2',
}

_PDF_BYTES = b'%PDF-1.7 seed'

# The worker's Anthropic federation identity: plaintext ids, not credentials, so the deployed values
# differ only in being real (docs/runbooks/claude-api-wif.md).
_FEDERATION_ENV = {
    'ANTHROPIC_FEDERATION_RULE_ID': 'fdrl_test',
    'ANTHROPIC_ORGANIZATION_ID': '00000000-0000-4000-8000-000000000000',
    'ANTHROPIC_SERVICE_ACCOUNT_ID': 'svac_test',
    'ANTHROPIC_WORKSPACE_ID': 'wrkspc_test',
}


_RESOURCES_BUCKET = 'themis-test-resources'
_SERVICE = 'themis-convert-worker'
# The variables startup reads on its way to the network: each names a resource it then reaches for, or the share
# of traces it exports. At a ratio of 0 the trace pipeline installs nothing, so no test needs credentials for it.
_RESOURCE_ENV = {
    'THEMIS_FULLTEXT_BUCKET': 'themis-test-fulltext',
    'THEMIS_RESOURCES_BUCKET': _RESOURCES_BUCKET,
    'K_SERVICE': _SERVICE,
    tracing.SAMPLE_RATIO_VAR: '0',
}


class _References:
    """Stands in for `variant_reference.References`: what startup reads of it, and what it was opened with."""

    def __init__(self, root: str, builds: stores.Builds, *, storage_client: storage.Client | None) -> None:
        self.root = root
        self.builds = builds
        self.storage_client = storage_client

    @staticmethod
    def weaver_version() -> str:
        return litcache_variants.VALIDATION.weaver_version

    @staticmethod
    def versions() -> list[object]:
        return list(litcache_variants.VALIDATION.stores)


def _set_startup_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set every variable startup reads, and stand in for the reference stores it opens."""
    for name, value in (_FEDERATION_ENV | _RESOURCE_ENV).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv('THEMIS_CONVERT_CONCURRENCY', '4')
    monkeypatch.setattr(variant_reference, 'References', _References)


class _Provider(sdk_metrics.MeterProvider):
    """An in-memory pipeline standing in for the Telemetry API one, counting the shutdowns it is asked for."""

    def __init__(self) -> None:
        self.reader = metrics_export.InMemoryMetricReader()
        super().__init__(metric_readers=[self.reader], shutdown_on_exit=False)
        self.shutdowns = 0

    @typing.override
    def shutdown(self, timeout_millis: float = 30_000) -> None:
        self.shutdowns += 1
        super().shutdown(timeout_millis=timeout_millis)


def _stub_meter_provider(monkeypatch: pytest.MonkeyPatch) -> _Provider:
    """Stand the in-memory pipeline in for the Telemetry API one, which needs the metadata server and ADC."""
    provider = _Provider()
    monkeypatch.setattr(telemetry_metrics, 'service_meter_provider', lambda _service: provider)
    return provider


def _use_gcs_emulator(
    monkeypatch: pytest.MonkeyPatch, gcs_endpoint: str, bucket_name: str | None
) -> list[storage.Client]:
    """Point ``storage.Client()`` at ``gcs_endpoint`` with a fresh client per open so cleanup may close it."""
    assert bucket_name is not None
    real_client = storage.Client
    created: list[storage.Client] = []

    def make_client() -> storage.Client:
        client = real_client(
            project='themis-test',
            credentials=credentials.AnonymousCredentials(),
            client_options={'api_endpoint': gcs_endpoint},
        )
        created.append(client)
        return client

    monkeypatch.setenv('THEMIS_FULLTEXT_BUCKET', bucket_name)
    monkeypatch.setattr(storage, 'Client', make_client)
    return created


def _boot(app: aiohttp.web.Application) -> None:
    """Start and stop ``app`` through aiohttp's server lifecycle."""

    async def run() -> None:
        async with aiohttp.test_utils.TestServer(app):
            pass

    asyncio.run(run())


def _lazy_bucket(name: str = 'unused') -> storage.Bucket:
    """A bucket handle the fake producer never touches — no network, so the status tests need no GCS."""
    client = storage.Client(project='themis-test', credentials=credentials.AnonymousCredentials())
    return client.bucket(name)


@dataclasses.dataclass(frozen=True)
class _Call:
    doc_id: str
    targets: tuple[str, ...]
    attempt: joblog.Attempt


def _producer(result: outcome_mod.Readiness, seen: list[_Call] | None = None) -> handler_mod.Producer:
    async def produce(
        _bucket: storage.Bucket, doc_id: str, /, *, targets: abc.Collection[str], attempt: joblog.Attempt
    ) -> outcome_mod.Readiness:
        if seen is not None:
            seen.append(_Call(doc_id, tuple(targets), attempt))
        return result

    return produce


def _raising() -> handler_mod.Producer:
    async def produce(_bucket: storage.Bucket, _doc_id: str, /, **_request: object) -> outcome_mod.Readiness:
        raise RuntimeError('transient fetch failure')

    return produce


def _run(
    body: bytes,
    produce: handler_mod.Producer,
    *,
    content_type: str = 'application/json',
    headers: dict[str, str] | None = None,
) -> int:
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        return asyncio.run(
            handler_mod.process_conversion(
                _lazy_bucket(),
                body,
                content_type=content_type,
                headers=_DELIVERY if headers is None else headers,
                produce=produce,
                executor=executor,
            )
        )


def _request(doc_id: str = _DOC_ID, targets: tuple[str, ...] = (work.MAIN_TEXT_TARGET,)) -> bytes:
    return work_pb2.WorkRequest(doc_id=doc_id, targets=targets).SerializeToString()


@pytest.mark.parametrize(
    'targets', [(), (work.MAIN_TEXT_TARGET,), ('transcription',), (work.MAIN_TEXT_TARGET, 'locate')]
)
def test_a_request_reaches_the_producer_with_its_targets_and_delivery(targets: tuple[str, ...]) -> None:
    seen: list[_Call] = []
    status = _run(
        _request(targets=targets),
        _producer(outcome_mod.Readiness.READY, seen),
        content_type=work.WORK_REQUEST_MEDIA_TYPE,
    )
    assert status == 200
    (call,) = seen
    assert (call.doc_id, call.targets) == (_DOC_ID, targets)
    assert (call.attempt.queue, call.attempt.task, call.attempt.retry_count) == (
        'themis-work-interactive',
        '9f3a--main_text',
        2,
    )
    uuid.UUID(call.attempt.id)


def test_each_request_is_an_attempt_of_its_own() -> None:
    seen: list[_Call] = []
    for _ in range(2):
        _run(_request(), _producer(outcome_mod.Readiness.READY, seen), content_type=work.WORK_REQUEST_MEDIA_TYPE)
    assert seen[0].attempt.id != seen[1].attempt.id


@pytest.mark.parametrize('missing', ['X-CloudTasks-QueueName', 'X-CloudTasks-TaskName', 'X-CloudTasks-TaskRetryCount'])
def test_a_request_cloud_tasks_did_not_deliver_is_bad_request(missing: str) -> None:
    seen: list[_Call] = []
    headers = {k: v for k, v in _DELIVERY.items() if k != missing}
    status = _run(
        _request(),
        _producer(outcome_mod.Readiness.READY, seen),
        content_type=work.WORK_REQUEST_MEDIA_TYPE,
        headers=headers,
    )
    assert status == 400
    assert not seen


@pytest.mark.parametrize('retry_count', ['-1', '\u00b2', '4294967296'])
def test_a_retry_count_that_is_not_a_count_is_bad_request(retry_count: str) -> None:
    status = _run(
        _request(),
        _producer(outcome_mod.Readiness.READY),
        content_type=work.WORK_REQUEST_MEDIA_TYPE,
        headers={**_DELIVERY, 'X-CloudTasks-TaskRetryCount': retry_count},
    )
    assert status == 400


@pytest.mark.parametrize(
    'body',
    [
        pytest.param(b'\xff\xff\xff', id='not a WorkRequest'),
        pytest.param(_request(doc_id='9f3a'), id='doc_id not a uuid'),
        pytest.param(_request(targets=('extract_variants',)), id='a target no step answers to'),
        pytest.param(_request(targets=('extract_variants', work.MAIN_TEXT_TARGET)), id='main text and an unknown'),
    ],
)
def test_a_request_the_worker_cannot_answer_is_bad_request(body: bytes) -> None:
    seen: list[_Call] = []
    status = _run(body, _producer(outcome_mod.Readiness.READY, seen), content_type=work.WORK_REQUEST_MEDIA_TYPE)
    assert status == 400
    assert not seen


def test_a_body_of_another_media_type_is_bad_request() -> None:
    status = _run(_request(), _producer(outcome_mod.Readiness.READY), content_type='application/octet-stream')
    assert status == 400


def test_a_legacy_body_asks_for_the_main_text() -> None:
    seen: list[_Call] = []
    status = _run(json.dumps({'doc_id': _DOC_ID}).encode(), _producer(outcome_mod.Readiness.READY, seen))
    assert status == 200
    assert [(c.doc_id, c.targets) for c in seen] == [(_DOC_ID, (work.MAIN_TEXT_TARGET,))]


def test_no_full_text_terminal_is_also_2xx() -> None:
    # A terminal NO_FULL_TEXT is settled — Cloud Tasks must stop retrying, so it is 2xx like READY.
    status = _run(json.dumps({'doc_id': _DOC_ID}).encode(), _producer(outcome_mod.Readiness.NO_FULL_TEXT))
    assert status == 200


def test_non_json_body_is_bad_request() -> None:
    status = _run(b'not json', _producer(outcome_mod.Readiness.READY))
    assert status == 400


def test_body_without_doc_id_is_bad_request() -> None:
    status = _run(json.dumps({'not_doc_id': 'x'}).encode(), _producer(outcome_mod.Readiness.READY))
    assert status == 400


def test_empty_doc_id_is_bad_request() -> None:
    status = _run(json.dumps({'doc_id': ''}).encode(), _producer(outcome_mod.Readiness.READY))
    assert status == 400


def test_non_object_body_is_bad_request() -> None:
    status = _run(json.dumps(['doc_id']).encode(), _producer(outcome_mod.Readiness.READY))
    assert status == 400


def test_non_utf8_body_is_bad_request() -> None:
    # json.loads on non-UTF-8 bytes raises UnicodeDecodeError, not JSONDecodeError; both are malformed.
    status = _run(b'\xff\xfe\xff', _producer(outcome_mod.Readiness.READY))
    assert status == 400


def test_producer_failure_propagates_for_cloud_tasks_to_retry() -> None:
    # A raised producer error is not mapped to a status; it propagates so the HTTP layer 500s and
    # Cloud Tasks retries rather than the worker swallowing a transient failure as "done".
    with pytest.raises(RuntimeError, match='transient'):
        _run(json.dumps({'doc_id': _DOC_ID}).encode(), _raising())


# --- the span around a request ---

_JSON_REQUEST = json.dumps({'doc_id': _DOC_ID}).encode()


def _request_span(recorded: in_memory_span_exporter.InMemorySpanExporter) -> sdk_trace.ReadableSpan:
    [span] = [span for span in recorded.get_finished_spans() if span.name == 'POST /convert']
    return span


def test_a_request_is_a_span_naming_its_paper_its_job_log_attempt_and_its_status(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    seen: list[_Call] = []

    status = _run(_JSON_REQUEST, _producer(outcome_mod.Readiness.READY, seen))

    attributes = _request_span(recorded_spans).attributes or {}
    assert attributes['litcache.doc_id'] == _DOC_ID
    assert attributes['litcache.attempt_id'] == seen[0].attempt.id
    assert attributes['litcache.targets'] == seen[0].targets
    assert attributes['http.response.status_code'] == status


def test_a_span_the_producer_starts_on_its_own_thread_is_a_child_of_the_requests(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    async def produce(_bucket: storage.Bucket, _doc_id: str, /, **_request: object) -> outcome_mod.Readiness:
        with trace.get_tracer(__name__).start_as_current_span('a step'):
            return outcome_mod.Readiness.READY

    _run(_JSON_REQUEST, produce)

    request = _request_span(recorded_spans)
    [step] = [span for span in recorded_spans.get_finished_spans() if span.name == 'a step']
    assert request.context is not None
    assert step.parent is not None
    assert step.parent.span_id == request.context.span_id


def test_a_request_continues_the_trace_its_traceparent_header_names(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    # Cloud Run sets the header on every request it forwards, and writes the same trace id on its request log.
    trace_id, parent_id = '0af7651916cd43dd8448eb211c80319c', 'b7ad6b7169203331'

    _run(
        _JSON_REQUEST,
        _producer(outcome_mod.Readiness.READY),
        headers={**_DELIVERY, 'traceparent': f'00-{trace_id}-{parent_id}-01'},
    )

    span = _request_span(recorded_spans)
    assert span.context is not None
    assert span.parent is not None
    assert format(span.context.trace_id, '032x') == trace_id
    assert format(span.parent.span_id, '016x') == parent_id


def test_a_request_whose_producer_raises_is_a_failed_span_that_carries_no_message(
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    # A producer's error can quote the paper it was reading; the span names the error's type alone.
    with pytest.raises(RuntimeError):
        _run(_JSON_REQUEST, _raising())

    span = _request_span(recorded_spans)
    assert span.status.status_code is trace.StatusCode.ERROR
    assert span.status.description is None
    assert (span.attributes or {})['error.type'] == 'builtins.RuntimeError'
    assert not span.events


def test_a_paper_not_in_the_corpus_is_settled_at_2xx() -> None:
    async def produce(_bucket: storage.Bucket, doc_id: str, /, **_request: object) -> outcome_mod.Readiness:
        raise produce_mod.PaperNotInCorpusError(doc_id)

    assert _run(json.dumps({'doc_id': _DOC_ID}).encode(), produce) == 200


def test_a_request_deferred_before_a_spending_step_is_delivered_again() -> None:
    async def produce(_bucket: storage.Bucket, _doc_id: str, /, **_request: object) -> outcome_mod.Readiness:
        raise produce_mod.DeferredError('variants is expected to run 0:25:00')

    status = _run(_request(targets=('variants',)), produce, content_type=work.WORK_REQUEST_MEDIA_TYPE)

    # Retried, as any status but 2xx is; and not 429 or a 5xx, which Cloud Tasks reads as overload and slows the queue.
    assert 400 <= status < 500
    assert status != 429


def test_a_missing_object_other_than_the_manifest_is_retried_not_dropped() -> None:
    # The seed blob a manifest names, absent from the bucket: a live paper, not an unknown one. It
    # must reach the transport as a 500 — settling it at 200 deletes the task and strands the paper
    # PENDING with no marker.
    async def produce(_bucket: storage.Bucket, _doc_id: str, /, **_request: object) -> outcome_mod.Readiness:
        raise api_exceptions.NotFound('sources/pdf/<hash>.pdf')

    with pytest.raises(api_exceptions.NotFound):
        _run(json.dumps({'doc_id': _DOC_ID}).encode(), produce)


# --- integration: the real producer through the handler over fake-gcs ---


def _pdf_source() -> writer.SourceInput:
    return writer.SourceInput(
        handle='pdf',
        media_type=litcache_pb2.SourceFormat.SOURCE_FORMAT_PDF,
        kind=litcache_pb2.SourceKind.SOURCE_KIND_SEED,
        data=_PDF_BYTES,
        licence='',
        licence_basis=litcache_pb2.LicenceBasis.LICENCE_BASIS_ARTIFACT,
        access=litcache_pb2.Access(unknown=litcache_pb2.UnknownAccess()),
        captured_at=_CAPTURED_AT,
    )


def _write_pdf_paper(bucket: storage.Bucket) -> None:
    source = litcache_pb2.MetadataSource()
    source.pubmed.article.medline_citation.pmid.value = '29089047'
    metadata = litcache_pb2.SourcedMetadata(metadata=metadata_fields.fill(source), source=source)
    writer.write_paper(
        bucket,
        writer.PaperInput(
            doc_id=_DOC_ID,
            external_ids=litcache_pb2.ExternalIds(doi='10.1/abc'),
            claim_key='doi:10.1/abc',
            equivalence=litcache_pb2.Equivalence(edges=[], canonical_doc_id=_DOC_ID),
            retraction=litcache_pb2.Retraction(),
            sources=[_pdf_source()],
            renderings=[],
            metadata=metadata.SerializeToString(),
        ),
    )


def _write_unfetchable_pdf_paper(bucket: storage.Bucket, doc_id: str = _DOC_ID) -> None:
    """Seed a ``binhash``-keyed PDF paper so the free OA steps have no input and ``transcription`` runs directly."""
    binhash = doc_id.replace('-', '') * 2
    source = litcache_pb2.MetadataSource()
    source.pubmed.article.medline_citation.pmid.value = '29089047'
    metadata = litcache_pb2.SourcedMetadata(metadata=metadata_fields.fill(source), source=source)
    writer.write_paper(
        bucket,
        writer.PaperInput(
            doc_id=doc_id,
            external_ids=litcache_pb2.ExternalIds(),
            claim_key=f'binhash:{binhash}',
            equivalence=litcache_pb2.Equivalence(edges=[], canonical_doc_id=doc_id),
            retraction=litcache_pb2.Retraction(),
            sources=[_pdf_source()],
            renderings=[],
            metadata=metadata.SerializeToString(),
        ),
    )


def _post_convert(app: aiohttp.web.Application, *bodies: bytes) -> list[int]:
    headers = {**_DELIVERY, 'Content-Type': work.WORK_REQUEST_MEDIA_TYPE}

    async def drive() -> list[int]:
        async with aiohttp.test_utils.TestClient(aiohttp.test_utils.TestServer(app)) as client:
            responses = [await client.post('/convert', data=body, headers=headers) for body in bodies]
            return [response.status for response in responses]

    return asyncio.run(drive())


def test_handler_runs_the_real_producer_and_commits_a_rendering(gcs_bucket: storage.Bucket) -> None:
    _write_pdf_paper(gcs_bucket)

    async def fetch(_article_ids: object, **_kwargs: object) -> None:
        return None  # no OA XML: force the PDF LLM-OCR branch

    async def convert(_pdf_bytes: bytes, *, timeout: float | None) -> ocr.OcrRendering:
        del timeout
        return ocr.OcrRendering(markdown='# OCR full text\n', model='claude-sonnet-5', converter_version='1.1')

    async def no_pdf_located(_article_ids: object) -> None:
        return None

    produce = functools.partial(
        produce_mod.run,
        fetch=fetch,
        fetch_pdf=no_pdf_located,
        convert_pdf=convert,
        variants=litcache_variants.UNUSED,
        figures=litcache_pedigrees.UNUSED_FIGURES,
        pedigrees=litcache_pedigrees.UNUSED,
        now=lambda: _CAPTURED_AT,
    )
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        status = asyncio.run(
            handler_mod.process_conversion(
                gcs_bucket,
                _request(),
                content_type=work.WORK_REQUEST_MEDIA_TYPE,
                headers=_DELIVERY,
                produce=produce,
                executor=executor,
            )
        )
    assert status == 200
    assert outcome_mod.read_readiness(gcs_bucket, _DOC_ID) is outcome_mod.Readiness.READY
    manifest = litcache_pb2.Manifest.FromString(gcs_bucket.blob(writer.manifest_path(_DOC_ID)).download_as_bytes())
    rendering = manifest.records[manifest.refs['markdown']]
    assert rendering.rendering.converter == litcache_pb2.Converter.CONVERTER_LLM_OCR


def test_the_assembled_app_serves_its_routes_over_the_startup_bucket(
    gcs_bucket: storage.Bucket, gcs_endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Drives the app `main` actually builds, startup included, so the wiring between build_app and
    # _on_startup is covered: a revision that never binds the bucket passes its startup probe and
    # then 500s every task, because /healthz answers without touching it.
    _set_startup_env(monkeypatch)
    _use_gcs_emulator(monkeypatch, gcs_endpoint, gcs_bucket.name)
    _stub_meter_provider(monkeypatch)
    app = main_mod.build_app(startup.StartupClock())

    async def drive() -> tuple[int, int, int, int]:
        async with aiohttp.test_utils.TestClient(aiohttp.test_utils.TestServer(app)) as client:
            healthz = await client.get('/healthz')
            headers = {**_DELIVERY, 'Content-Type': f'{work.WORK_REQUEST_MEDIA_TYPE}; charset=utf-8'}
            malformed = await client.post('/convert', data=b'\xff\xff\xff', headers=headers)
            unknown = await client.post('/convert', data=_request(), headers=headers)
            # A task enqueued before the body was a WorkRequest, as Cloud Tasks delivers it.
            legacy = await client.post(
                '/convert',
                data=json.dumps({'doc_id': _DOC_ID}).encode(),
                headers={**_DELIVERY, 'Content-Type': 'application/json; charset=UTF-8'},
            )
            return healthz.status, malformed.status, unknown.status, legacy.status

    healthz_status, malformed_status, unknown_status, legacy_status = asyncio.run(drive())

    assert healthz_status == 200
    assert malformed_status == 400
    # The corpus holds no such paper: settled, not retried, so the budget is spent only on failures
    # a later attempt could clear.
    assert unknown_status == 200
    assert legacy_status == 200


def test_a_request_blocked_on_a_synchronous_call_holds_up_no_other() -> None:
    # The producer blocks on the store's synchronous client. Run on the server's event loop, one such
    # wait would stall every request the instance is serving: here the first would never see the second.
    second_ran = threading.Event()

    async def produce(_bucket: storage.Bucket, doc_id: str, /, **_request: object) -> outcome_mod.Readiness:
        if doc_id == _DOC_ID:
            if not second_ran.wait(timeout=10):
                raise AssertionError('the second request did not run while the first was blocked')
        else:
            second_ran.set()
        return outcome_mod.Readiness.READY

    async def both(executor: concurrent.futures.Executor) -> list[int]:
        return await asyncio.gather(
            *(
                handler_mod.process_conversion(
                    _lazy_bucket(),
                    _request(doc_id=doc_id),
                    content_type=work.WORK_REQUEST_MEDIA_TYPE,
                    headers=_DELIVERY,
                    produce=produce,
                    executor=executor,
                )
                for doc_id in (_DOC_ID, _OTHER_DOC_ID)
            )
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        assert asyncio.run(both(executor)) == [200, 200]


def test_concurrent_requests_render_through_the_one_pdfium_thread() -> None:
    # Each request's producer runs on a loop of its own and awaits the shared pdfium thread from there,
    # the way a transcription renders its pages.
    pdf_bytes = _TEXT_PDF.read_bytes()
    rendered: list[int] = []

    async def produce(_bucket: storage.Bucket, _doc_id: str, /, **_request: object) -> outcome_mod.Readiness:
        rendered.append(len(await anthropic_ocr.render(pdf_bytes)))
        return outcome_mod.Readiness.READY

    async def many(executor: concurrent.futures.Executor) -> list[int]:
        return await asyncio.gather(
            *(
                handler_mod.process_conversion(
                    _lazy_bucket(),
                    _request(doc_id=f'9f3a0000-0000-4000-8000-0000000001{n:02d}'),
                    content_type=work.WORK_REQUEST_MEDIA_TYPE,
                    headers=_DELIVERY,
                    produce=produce,
                    executor=executor,
                )
                for n in range(8)
            )
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        assert asyncio.run(many(executor)) == [200] * 8
    assert len(rendered) == 8
    assert set(rendered) == {rendered[0]}
    assert rendered[0] > 0


def test_a_producer_failure_reaches_the_transport_as_a_500(
    gcs_bucket: storage.Bucket, gcs_endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The retry contract rests on the assembled app letting a producer raise become the 500 Cloud Tasks retries.
    _write_unfetchable_pdf_paper(gcs_bucket)
    _set_startup_env(monkeypatch)
    _use_gcs_emulator(monkeypatch, gcs_endpoint, gcs_bucket.name)
    _stub_meter_provider(monkeypatch)

    async def failing_convert(
        _pdf_bytes: bytes, *, timeout: float | None = None, **_kwargs: object
    ) -> ocr.OcrRendering:
        del timeout
        raise RuntimeError('transient fetch failure')

    monkeypatch.setattr(anthropic_ocr, 'convert_pdf', failing_convert)
    app = main_mod.build_app(startup.StartupClock())

    assert _post_convert(app, _request(targets=('transcription',))) == [500]
    assert outcome_mod.read_readiness(gcs_bucket, _DOC_ID) is outcome_mod.Readiness.PENDING


# --- entrypoint env wiring (fail loud) ---


@pytest.mark.parametrize('missing', sorted(_RESOURCE_ENV))
def test_startup_requires_each_variable_naming_a_resource_before_it_reaches_for_any(
    missing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A start that reached the network first would report an unreadable bucket, or hang, in place of the variable.
    _set_startup_env(monkeypatch)
    monkeypatch.delenv(missing)

    def reached(*_args: object, **_kwargs: object) -> typing.NoReturn:
        raise AssertionError(f'reached for a resource with {missing} unset')

    monkeypatch.setattr(storage, 'Client', reached)
    monkeypatch.setattr(variant_reference, 'References', reached)
    monkeypatch.setattr(telemetry_metrics, 'service_meter_provider', reached)
    with pytest.raises(SystemExit, match=missing):
        _boot(main_mod.build_app(startup.StartupClock()))


def test_startup_refuses_a_bucket_that_does_not_exist(monkeypatch: pytest.MonkeyPatch, gcs_endpoint: str) -> None:
    # A named-but-absent bucket has to fail the startup probe: /healthz never touches the bucket, so a
    # revision that starts anyway goes live and 500s every task until the queue drops it.
    _set_startup_env(monkeypatch)
    _use_gcs_emulator(monkeypatch, gcs_endpoint, f'themis-absent-{uuid.uuid4().hex}')
    with pytest.raises(SystemExit, match='does not exist or is not readable'):
        _boot(main_mod.build_app(startup.StartupClock()))


@pytest.mark.parametrize('value', [None, '', '0', '-1', 'four'])
def test_startup_requires_a_positive_request_concurrency(value: str | None, monkeypatch: pytest.MonkeyPatch) -> None:
    # A pool smaller than the service's per-instance limit would cap the instance below it silently.
    _set_startup_env(monkeypatch)
    if value is None:
        monkeypatch.delenv('THEMIS_CONVERT_CONCURRENCY')
    else:
        monkeypatch.setenv('THEMIS_CONVERT_CONCURRENCY', value)
    with pytest.raises(SystemExit, match='THEMIS_CONVERT_CONCURRENCY'):
        _boot(main_mod.build_app(startup.StartupClock()))


@pytest.mark.parametrize('missing', sorted(_FEDERATION_ENV))
def test_startup_requires_each_anthropic_federation_id(missing: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # The property the deleted unconfigured-converter stub used to hold, moved a stage earlier: a
    # worker that cannot authenticate must never serve, rather than burning a retry budget per paper.
    # Checked before the bucket read, so the missing identifier is what the operator is told.
    _set_startup_env(monkeypatch)
    monkeypatch.delenv(missing, raising=False)
    with pytest.raises(SystemExit, match=missing):
        _boot(main_mod.build_app(startup.StartupClock()))


def test_startup_opens_the_pinned_reference_builds_through_the_fulltext_buckets_client(
    gcs_bucket: storage.Bucket, gcs_endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # hgvs-weaver-data makes storage clients of its own for an open handed none, and each one authenticates and
    # connects inside the startup probe's budget.
    _set_startup_env(monkeypatch)
    clients = _use_gcs_emulator(monkeypatch, gcs_endpoint, gcs_bucket.name)
    _stub_meter_provider(monkeypatch)
    opened: list[_References] = []

    def opening(root: str, builds: stores.Builds, *, storage_client: storage.Client | None) -> _References:
        opened.append(_References(root, builds, storage_client=storage_client))
        return opened[-1]

    monkeypatch.setattr(variant_reference, 'References', opening)

    _boot(main_mod.build_app(startup.StartupClock()))

    [client] = clients
    [references] = opened
    assert references.root == f'gs://{_RESOURCES_BUCKET}'
    assert references.builds is stores.BUILDS
    assert references.storage_client is client


def test_startup_installs_the_trace_pipeline_under_the_services_name_before_it_starts_a_span(
    gcs_bucket: storage.Bucket,
    gcs_endpoint: str,
    monkeypatch: pytest.MonkeyPatch,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    # The interactive and bulk services run one image, so the name is what tells their traces apart. A span
    # started before the pipeline is in is never recorded, and each step under it would be a trace of its own.
    del recorded_spans  # with no recording provider, no span is ever current and the check below could not fail
    _set_startup_env(monkeypatch)
    _use_gcs_emulator(monkeypatch, gcs_endpoint, gcs_bucket.name)
    _stub_meter_provider(monkeypatch)
    installed: list[tuple[str, bool]] = []

    def install(service: str) -> None:
        installed.append((service, trace.get_current_span().get_span_context().is_valid))

    monkeypatch.setattr(tracing, 'install_from_env', install)

    _boot(main_mod.build_app(startup.StartupClock()))

    assert installed == [(_SERVICE, False)]


def test_a_cold_start_is_one_trace_whose_steps_are_spans_under_its_root(
    gcs_bucket: storage.Bucket,
    gcs_endpoint: str,
    monkeypatch: pytest.MonkeyPatch,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    _set_startup_env(monkeypatch)
    _use_gcs_emulator(monkeypatch, gcs_endpoint, gcs_bucket.name)
    _stub_meter_provider(monkeypatch)

    _boot(main_mod.build_app(startup.StartupClock()))

    finished = recorded_spans.get_finished_spans()
    [root] = [span for span in finished if span.parent is None]
    assert root.name == startup.ROOT_SPAN
    assert root.context is not None
    steps = [span for span in finished if span is not root]
    assert steps
    assert all(span.parent is not None and span.parent.span_id == root.context.span_id for span in steps)


def test_a_start_that_exits_leaves_its_trace_marked_failed(
    gcs_endpoint: str,
    monkeypatch: pytest.MonkeyPatch,
    recorded_spans: in_memory_span_exporter.InMemorySpanExporter,
) -> None:
    # A start fails loud with SystemExit, which OpenTelemetry alone would let through as a span that succeeded.
    _set_startup_env(monkeypatch)
    _use_gcs_emulator(monkeypatch, gcs_endpoint, f'themis-absent-{uuid.uuid4().hex}')

    with pytest.raises(SystemExit):
        _boot(main_mod.build_app(startup.StartupClock()))

    finished = recorded_spans.get_finished_spans()
    assert finished
    assert all(span.status.status_code is trace.StatusCode.ERROR for span in finished)


def test_cleanup_exports_the_last_token_counts_before_it_flushes_spans(
    gcs_bucket: storage.Bucket, gcs_endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Cloud Run leaves a stopping instance ten seconds. If they run out, the export still to come is the one
    # lost, and that must not be the token counts of the last interval.
    _set_startup_env(monkeypatch)
    _use_gcs_emulator(monkeypatch, gcs_endpoint, gcs_bucket.name)
    provider = _stub_meter_provider(monkeypatch)
    shutdowns_before_each_flush: list[int] = []
    monkeypatch.setattr(tracing, 'flush', lambda _timeout: shutdowns_before_each_flush.append(provider.shutdowns))

    _boot(main_mod.build_app(startup.StartupClock()))

    assert shutdowns_before_each_flush == [1]


# --- the Claude converter the entrypoint binds, driven through POST /convert ---


def test_convert_mints_a_fresh_federation_credential_for_each_transcription(
    gcs_bucket: storage.Bucket, gcs_endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A provider per call, not one shared: the client closes the provider it is handed, so a shared
    # one would be spent after the first transcription.
    _write_unfetchable_pdf_paper(gcs_bucket, _DOC_ID)
    _write_unfetchable_pdf_paper(gcs_bucket, _OTHER_DOC_ID)
    _set_startup_env(monkeypatch)
    _use_gcs_emulator(monkeypatch, gcs_endpoint, gcs_bucket.name)
    _stub_meter_provider(monkeypatch)
    issued: list[anthropic_credentials.AccessTokenProvider | None] = []

    async def convert(
        _pdf_bytes: bytes,
        *,
        timeout: float | None = None,
        credentials: anthropic_ocr.CredentialsFactory | None = None,
        **_kwargs: object,
    ) -> ocr.OcrRendering:
        del timeout
        provider = credentials() if credentials is not None else None
        issued.append(provider)
        if isinstance(provider, anthropic_credentials.WorkloadIdentityCredentials):
            provider.close()
        return ocr.OcrRendering(markdown='# transcribed\n', model='claude-sonnet-5', converter_version='1.1')

    monkeypatch.setattr(anthropic_ocr, 'convert_pdf', convert)
    app = main_mod.build_app(startup.StartupClock())

    statuses = _post_convert(
        app,
        _request(_DOC_ID, targets=('transcription',)),
        _request(_OTHER_DOC_ID, targets=('transcription',)),
    )
    assert statuses == [200, 200]
    assert len(issued) == 2
    assert isinstance(issued[0], anthropic_credentials.WorkloadIdentityCredentials)
    assert isinstance(issued[1], anthropic_credentials.WorkloadIdentityCredentials)
    assert issued[0] is not issued[1]


def test_convert_passes_each_federation_id_to_the_credential_argument_it_names(
    gcs_bucket: storage.Bucket, gcs_endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two of the four transposed is the worst failure this wiring has: every id is present and
    # well-formed, the revision deploys healthy, and only the first token exchange fails.
    _write_unfetchable_pdf_paper(gcs_bucket)
    _set_startup_env(monkeypatch)
    monkeypatch.setenv('ANTHROPIC_FEDERATION_RULE_ID', 'fdrl_worker_9')
    monkeypatch.setenv('ANTHROPIC_ORGANIZATION_ID', '11111111-2222-4333-8444-555555555555')
    monkeypatch.setenv('ANTHROPIC_SERVICE_ACCOUNT_ID', 'svac_worker_9')
    monkeypatch.setenv('ANTHROPIC_WORKSPACE_ID', 'wrkspc_worker_9')
    _use_gcs_emulator(monkeypatch, gcs_endpoint, gcs_bucket.name)
    _stub_meter_provider(monkeypatch)
    real_credentials = anthropic_wif.credentials
    seen_kwargs: list[dict[str, str]] = []

    def recording_credentials(
        *,
        federation_rule_id: str,
        organization_id: str,
        service_account_id: str,
        workspace_id: str,
    ) -> anthropic_credentials.WorkloadIdentityCredentials:
        seen_kwargs.append(
            {
                'federation_rule_id': federation_rule_id,
                'organization_id': organization_id,
                'service_account_id': service_account_id,
                'workspace_id': workspace_id,
            }
        )
        return real_credentials(
            federation_rule_id=federation_rule_id,
            organization_id=organization_id,
            service_account_id=service_account_id,
            workspace_id=workspace_id,
        )

    async def convert(
        _pdf_bytes: bytes,
        *,
        timeout: float | None = None,
        credentials: anthropic_ocr.CredentialsFactory | None = None,
        **_kwargs: object,
    ) -> ocr.OcrRendering:
        del timeout
        provider = credentials() if credentials is not None else None
        if isinstance(provider, anthropic_credentials.WorkloadIdentityCredentials):
            provider.close()
        return ocr.OcrRendering(markdown='# transcribed\n', model='claude-sonnet-5', converter_version='1.1')

    monkeypatch.setattr(anthropic_wif, 'credentials', recording_credentials)
    monkeypatch.setattr(anthropic_ocr, 'convert_pdf', convert)
    app = main_mod.build_app(startup.StartupClock())

    assert _post_convert(app, _request(targets=('transcription',))) == [200]
    assert seen_kwargs == [
        {
            'federation_rule_id': 'fdrl_worker_9',
            'organization_id': '11111111-2222-4333-8444-555555555555',
            'service_account_id': 'svac_worker_9',
            'workspace_id': 'wrkspc_worker_9',
        }
    ]


def test_convert_records_transcription_tokens_on_the_apps_meter_provider(
    gcs_bucket: storage.Bucket, gcs_endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The counter has to be on the app's own provider, or what a transcription records is never exported.
    _write_unfetchable_pdf_paper(gcs_bucket)
    _set_startup_env(monkeypatch)
    _use_gcs_emulator(monkeypatch, gcs_endpoint, gcs_bucket.name)
    provider = _stub_meter_provider(monkeypatch)

    async def convert(
        _pdf_bytes: bytes,
        *,
        timeout: float | None = None,
        tokens: ocr.TokenCounter,
        **_kwargs: object,
    ) -> ocr.OcrRendering:
        del timeout
        usage = anthropic.types.Usage.model_construct(input_tokens=3, output_tokens=4)
        tokens.add(usage, model='claude-sonnet-5', stop_reason='end_turn')
        return ocr.OcrRendering(markdown='# transcribed\n', model='claude-sonnet-5', converter_version='1.1')

    monkeypatch.setattr(anthropic_ocr, 'convert_pdf', convert)
    app = main_mod.build_app(startup.StartupClock())

    assert _post_convert(app, _request(targets=('transcription',))) == [200]
    assert outcome_mod.read_readiness(gcs_bucket, _DOC_ID) is outcome_mod.Readiness.READY
    assert set(in_memory_metrics.collected(provider.reader)) == {names.REQUEST_TOKENS}


def test_a_converter_failure_that_is_not_terminal_leaves_the_paper_pending(gcs_bucket: storage.Bucket) -> None:
    # A revoked or misconfigured federation rule fails the token exchange, which is not an OcrError:
    # it propagates, the worker returns 5xx, Cloud Tasks retries, and the paper stays PENDING. The
    # transcription settles for OcrError alone; settling on our own misconfiguration would write the
    # paper off.
    _write_pdf_paper(gcs_bucket)

    async def no_oa(_article_ids: object, **_kwargs: object) -> None:
        return None  # no OA XML: reach the PDF branch

    async def refused(_pdf_bytes: bytes, *, timeout: float | None) -> ocr.OcrRendering:
        del timeout
        raise anthropic_credentials.WorkloadIdentityError('invalid_grant', status_code=400)

    assert not issubclass(anthropic_credentials.WorkloadIdentityError, ocr.OcrError)
    with pytest.raises(anthropic_credentials.WorkloadIdentityError):
        asyncio.run(
            produce_mod.run(
                gcs_bucket,
                _DOC_ID,
                targets=(work.MAIN_TEXT_TARGET,),
                attempt=joblog.Attempt(id=str(uuid.uuid4()), queue='q', task='t', retry_count=0),
                fetch=no_oa,
                convert_pdf=refused,
                variants=litcache_variants.UNUSED,
                figures=litcache_pedigrees.UNUSED_FIGURES,
                pedigrees=litcache_pedigrees.UNUSED,
                now=lambda: _CAPTURED_AT,
            )
        )

    assert outcome_mod.read_outcome(gcs_bucket, _DOC_ID) is None
    assert outcome_mod.read_readiness(gcs_bucket, _DOC_ID) is outcome_mod.Readiness.PENDING
