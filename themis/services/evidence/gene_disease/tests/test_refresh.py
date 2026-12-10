"""The weekly reference-refresh job: dump-shape contract, ETag skip, retry, and what a failed crawl leaves written.

Upstream HTTP is served by an httpx2 ``MockTransport``; the bucket is an in-memory fake. The raw
GenCC/ClinGen dumps are served from the very fixtures the server's loaders parse, so a produced dump
is asserted by round-tripping it back through those loaders, which checks the parse contract and
pins no payload. The PanelApp Australia snapshot the same run writes has its own tests in
``test_refresh_panelapp_australia.py``; here its crawl is served by ``fake_panelapp``.
"""

from __future__ import annotations

import asyncio
import json
import pathlib
from collections.abc import Awaitable, Callable, Mapping
from typing import override

import httpx2
import pytest

from themis.reference_data import panelapp_australia_snapshot
from themis.services.evidence.gene_disease import backend as gene_disease_backend
from themis.services.evidence.gene_disease.refresh import job
from themis.services.evidence.gene_disease.refresh import object_store as refresh_store
from themis.services.evidence.gene_disease.tests import fake_panelapp
from themis.services.evidence.upstreams import clingen_dosage, clingen_validity, gencc

_FIXTURES = pathlib.Path(__file__).resolve().parents[2] / 'upstreams' / 'tests' / 'fixtures'
_GENCC_TSV = (_FIXTURES / 'gencc.tsv').read_bytes()
_VALIDITY_CSV = (_FIXTURES / 'clingen_validity.csv').read_bytes()
_DOSAGE_CSV = (_FIXTURES / 'clingen_dosage.csv').read_bytes()

_Handler = Callable[[httpx2.Request], httpx2.Response]


class _FakeStore(refresh_store.ReferenceObjectStore):
    """An in-memory object store recording every write, for asserting what the refresh touched."""

    def __init__(self, seed: Mapping[str, bytes] | None = None) -> None:
        self.objects: dict[str, bytes] = dict(seed) if seed is not None else {}
        self.writes: list[str] = []

    @override
    async def read(self, name: str) -> bytes | None:
        return self.objects.get(name)

    @override
    async def write(self, name: str, data: bytes) -> None:
        self.objects[name] = data
        self.writes.append(name)

    @override
    async def create(self, name: str, data: bytes, *, content_type: str) -> None:
        if name in self.objects:
            if self.objects[name] != data:
                raise FileExistsError(name)
            return
        await self.write(name, data)


_PANEL_ID = 9001


@pytest.fixture
def panelapp() -> fake_panelapp.FakePanelApp:
    """PanelApp Australia with one panel of one reviewed gene."""
    return fake_panelapp.FakePanelApp(
        [fake_panelapp.panel(_PANEL_ID, 'Cardiac', genes=[fake_panelapp.gene('MYH7', 'HGNC:7577')])],
        {(_PANEL_ID, 'HGNC:7577'): [[fake_panelapp.review('GREEN', 'Established gene.')]]},
    )


def _handler(
    panelapp: fake_panelapp.FakePanelApp,
    *,
    gencc_etag: str | None = None,
    gencc_status: Callable[[], int] | None = None,
) -> _Handler:
    """Route the raw downloads (served from fixtures) and the PanelApp API, which ``panelapp`` answers.

    ``gencc_etag`` makes the GenCC endpoint answer 304 when ``If-None-Match`` matches it. ``gencc_status``,
    when set, is a callable returning the status for each GenCC call (to script a transient failure).
    """

    def handler(request: httpx2.Request) -> httpx2.Response:
        host, path = request.url.host, request.url.path
        if host == 'search.thegencc.org':
            if gencc_status is not None:
                status = gencc_status()
                if status != 200:
                    return httpx2.Response(status, json={})
            if gencc_etag is not None and request.headers.get('If-None-Match') == gencc_etag:
                return httpx2.Response(httpx2.codes.NOT_MODIFIED)
            return httpx2.Response(200, content=_GENCC_TSV, headers={'ETag': '"gencc-v1"'})
        if path == '/kb/gene-validity/download':
            return httpx2.Response(200, content=_VALIDITY_CSV, headers={'ETag': '"validity-v1"'})
        if path == '/kb/gene-dosage/download':
            return httpx2.Response(200, content=_DOSAGE_CSV, headers={'ETag': '"dosage-v1"'})
        if host == 'panelapp-aus.org':
            return panelapp.handle(request)
        raise AssertionError(f'unexpected request {request.url}')

    return handler


def _run[T](handler: _Handler, call: Callable[[httpx2.AsyncClient], Awaitable[T]]) -> T:
    async def run() -> T:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
            return await call(client)

    return asyncio.run(run())


def test_run_writes_every_dump_the_server_loads_parseable_by_its_loaders(panelapp: fake_panelapp.FakePanelApp) -> None:
    store = _FakeStore()
    report = _run(_handler(panelapp), lambda client: job.run(store, client=client))

    # Every dump the server loads from the job at startup is present, under the names the loader itself
    # holds — the job and the loader agree on the dataset prefix or the service starts to a missing dump.
    for name in gene_disease_backend._REFRESHED_OBJECTS:
        assert name in store.objects

    # Raw dumps are stored verbatim: the bytes parse through the exact loaders the server uses.
    submissions = gencc.GenCC.from_bytes(store.objects[gene_disease_backend._GENCC_OBJECT])
    validity = clingen_validity.ClinGenValidity.from_bytes(store.objects[gene_disease_backend._VALIDITY_OBJECT])
    dosage = clingen_dosage.ClinGenDosage.from_bytes(store.objects[gene_disease_backend._DOSAGE_OBJECT])
    assert submissions.lookup('HGNC:1100').held is not None
    assert validity.lookup('HGNC:1100').held is not None
    assert dosage.lookup('HGNC:1100').held is not None

    # Each ETag-bearing raw refresh stored a fresh sidecar.
    assert all(outcome.changed and outcome.etag_stored for outcome in report.raw_outcomes)


def test_run_writes_a_complete_panelapp_australia_snapshot_and_reports_it(panelapp: fake_panelapp.FakePanelApp) -> None:
    store = _FakeStore()
    report = _run(_handler(panelapp), lambda client: job.run(store, client=client))

    snapshot = report.snapshot
    manifest = json.loads(store.objects[f'{snapshot.prefix}/manifest.json'])
    assert manifest['panels_object'] in store.objects
    assert manifest['entries_object'] in store.objects
    assert (snapshot.panel_count, snapshot.entry_count, snapshot.review_count, snapshot.unknown_review_count) == (
        manifest['panel_count'],
        manifest['entry_count'],
        manifest['review_count'],
        manifest['gene_entries_with_unknown_reviews'],
    )
    assert snapshot.panel_count == len(panelapp.panels)


def test_a_failed_crawl_leaves_the_dumps_refreshed_and_writes_nothing_of_a_snapshot(
    panelapp: fake_panelapp.FakePanelApp,
) -> None:
    panelapp.panels[_PANEL_ID]['owner'] = 'A field the snapshot does not declare'
    store = _FakeStore()

    with pytest.raises(ValueError, match='field owner is not declared'):
        _run(_handler(panelapp), lambda client: job.run(store, client=client))

    assert all(name in store.objects for name in gene_disease_backend._REFRESHED_OBJECTS)
    assert not any(name.startswith(panelapp_australia_snapshot.OBJECTS_PREFIX) for name in store.objects)


def test_conditional_get_304_leaves_the_dump_unwritten(panelapp: fake_panelapp.FakePanelApp) -> None:
    store = _FakeStore(seed={f'{gene_disease_backend._GENCC_OBJECT}.etag': b'"gencc-v1"'})
    report = _run(_handler(panelapp, gencc_etag='"gencc-v1"'), lambda client: job.run(store, client=client))

    gencc_outcome = next(o for o in report.raw_outcomes if o.object_name == gene_disease_backend._GENCC_OBJECT)
    assert not gencc_outcome.changed
    assert gene_disease_backend._GENCC_OBJECT not in store.writes  # the unchanged dump was not rewritten
    # The other files (no seeded ETag) are still refreshed.
    assert gene_disease_backend._VALIDITY_OBJECT in store.writes
    assert gene_disease_backend._DOSAGE_OBJECT in store.writes


def test_transient_5xx_is_retried(panelapp: fake_panelapp.FakePanelApp, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asyncio, 'sleep', _instant_sleep)
    calls = iter([503, 200, 200, 200, 200])
    store = _FakeStore()
    _run(_handler(panelapp, gencc_status=lambda: next(calls)), lambda client: job.run(store, client=client))
    assert gene_disease_backend._GENCC_OBJECT in store.objects  # the retry recovered after the 503


def test_transient_transport_error_is_retried(
    panelapp: fake_panelapp.FakePanelApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(asyncio, 'sleep', _instant_sleep)
    base = _handler(panelapp)
    blips = iter([httpx2.ConnectError('transient'), None])

    def flaky_gencc(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == 'search.thegencc.org' and (blip := next(blips)) is not None:
            raise blip
        return base(request)

    store = _FakeStore()
    _run(flaky_gencc, lambda client: job.run(store, client=client))
    assert gene_disease_backend._GENCC_OBJECT in store.objects  # the retry recovered after the transport blip


def test_malformed_download_raises_before_writing_the_bucket(panelapp: fake_panelapp.FakePanelApp) -> None:
    base = _handler(panelapp)

    def comma_gencc(request: httpx2.Request) -> httpx2.Response:
        # GenCC as commas where the loader parses tabs: the header collapses -> the loader raises.
        if request.url.host == 'search.thegencc.org':
            return httpx2.Response(200, content=_GENCC_TSV.replace(b'\t', b','), headers={'ETag': '"gencc-v1"'})
        return base(request)

    store = _FakeStore()
    with pytest.raises(ValueError, match='did not parse through the server loader'):
        _run(comma_gencc, lambda client: job.run(store, client=client))
    assert gene_disease_backend._GENCC_OBJECT not in store.objects  # the unparseable bytes never reached the bucket


async def _instant_sleep(_seconds: float) -> None:
    return None
