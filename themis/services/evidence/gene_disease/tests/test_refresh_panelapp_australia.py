"""The PanelApp Australia snapshot of the refresh job: the crawl, the declared columns, the written objects.

PanelApp's API is ``fake_panelapp.FakePanelApp`` behind an httpx2 ``MockTransport``, and the bucket
is an in-memory store. A written Parquet file is read back with DuckDB, as its readers do.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import json
import logging
import pathlib
import re
from collections.abc import Callable, Mapping, Sequence
from typing import override

import duckdb
import httpx2
import pytest
from google.cloud import storage as gcs

from themis.services.evidence.gene_disease.refresh import object_store
from themis.services.evidence.gene_disease.refresh.panelapp_australia import crawl, declared, publish, tables
from themis.services.evidence.gene_disease.tests import fake_panelapp

_STAMPED_PREFIX = re.compile(r'panelapp-australia/\d{4}-\d{2}-\d{2}T\d{6}Z')


class _Store(object_store.ReferenceObjectStore):
    """An in-memory object store that records the order in which objects were created."""

    def __init__(self, seed: Mapping[str, bytes] | None = None) -> None:
        self.objects: dict[str, bytes] = dict(seed) if seed is not None else {}
        self.created: list[str] = []

    @override
    async def read(self, name: str) -> bytes | None:
        return self.objects.get(name)

    @override
    async def write(self, name: str, data: bytes) -> None:
        self.objects[name] = data

    @override
    async def create(self, name: str, data: bytes, *, content_type: str) -> None:
        if name in self.objects:
            if self.objects[name] != data:
                raise FileExistsError(name)
            return
        self.objects[name] = data
        self.created.append(name)


_Handler = Callable[[httpx2.Request], httpx2.Response]


def _crawl(handler: _Handler, **options: Callable[[], datetime.datetime]) -> crawl.Snapshot:
    async def run() -> crawl.Snapshot:
        # The job's client follows redirects, which its raw downloads need.
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler), follow_redirects=True) as client:
            return await crawl.crawl(client, **options)

    return asyncio.run(run())


def _entry(snapshot: crawl.Snapshot, name: str) -> dict[str, object]:
    (row,) = (row for row in snapshot.entries if row['entity_name'] == name)
    return row


def _every_kind_of_entry(now: Callable[[], datetime.datetime] | None = None) -> fake_panelapp.FakePanelApp:
    """One panel with a reviewed gene, a gene without reviews, a gene the panel drops, an STR and a region."""
    return fake_panelapp.FakePanelApp(
        [
            fake_panelapp.panel(
                7,
                'Cardiac',
                genes=[
                    fake_panelapp.gene('REVIEWED', 'HGNC:1'),
                    fake_panelapp.gene('UNREVIEWED', 'HGNC:2'),
                    fake_panelapp.gene('DROPPED', 'HGNC:3'),
                ],
                strs=[fake_panelapp.str_entry('HTT_CAG', 'HTT', 'HGNC:4851')],
                regions=[fake_panelapp.region('ISCA-37446-Loss')],
            )
        ],
        {
            (7, 'HGNC:1'): [[fake_panelapp.review('GREEN', 'Three unrelated families.', 'Upgraded after review.')]],
            (7, 'HGNC:2'): [[]],
        },
        dropped=[(7, 'HGNC:3')],
        now=now,
    )


def _replacing(
    api: fake_panelapp.FakePanelApp, endpoint: str, answer: Callable[[httpx2.Request, httpx2.Response], httpx2.Response]
) -> _Handler:
    """``api``'s handler, with ``answer`` giving the response to each request whose path ends with ``endpoint``."""

    def handle(request: httpx2.Request) -> httpx2.Response:
        response = api.handle(request)
        return answer(request, response) if request.url.path.endswith(endpoint) else response

    return handle


def _with_body(
    api: fake_panelapp.FakePanelApp, endpoint: str, change: Callable[[httpx2.Request], Mapping[str, object]]
) -> _Handler:
    """``api``'s handler, with ``change(request)`` laid over the JSON object of each 200 from ``endpoint``."""

    def answer(request: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
        if response.status_code != httpx2.codes.OK:
            return response
        return httpx2.Response(200, json={**response.json(), **change(request)})

    return _replacing(api, endpoint, answer)


def _with_status(
    api: fake_panelapp.FakePanelApp, endpoint: str, status: int, headers: Mapping[str, str] | None = None
) -> _Handler:
    """``api``'s handler, with every request to ``endpoint`` answered with ``status``."""
    return _replacing(api, endpoint, lambda _request, _response: httpx2.Response(status, headers=headers))


def _from_the_second_reading(
    api: fake_panelapp.FakePanelApp,
    panel_id: int,
    answer: Callable[[httpx2.Request, httpx2.Response], httpx2.Response],
) -> _Handler:
    """``api``'s handler, with ``answer`` giving the response to every reading of the panel's detail but the first."""
    detail = f'/api/v1/panels/{panel_id}/'

    def later(request: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
        return answer(request, response) if api.requested.count(detail) > 1 else response

    return _replacing(api, f'/panels/{panel_id}/', later)


async def _instant_sleep(_seconds: float) -> None:
    return None


def _written(store: _Store, table: tables.Table, directory: pathlib.Path) -> str:
    """Put the snapshot's Parquet file of ``table`` on disk and return a DuckDB expression that reads it."""
    (name,) = (name for name in store.objects if name.endswith(f'/{table.name}.parquet'))
    path = directory / f'{table.name}.parquet'
    path.write_bytes(store.objects[name])
    return f"read_parquet('{path}')"


def test_crawl_keeps_the_public_and_promoted_panels_that_are_not_super_panels() -> None:
    api = fake_panelapp.FakePanelApp(
        [
            fake_panelapp.panel(1, 'Public', genes=[fake_panelapp.gene('AAA', 'HGNC:1')]),
            fake_panelapp.panel(2, 'Promoted', status='promoted', genes=[fake_panelapp.gene('BBB', 'HGNC:2')]),
            fake_panelapp.panel(3, 'Public super-panel', child_panel_ids=[1]),
            fake_panelapp.panel(4, 'Promoted super-panel', status='promoted', child_panel_ids=[1, 2]),
            fake_panelapp.panel(5, 'On the third page of the list'),
        ],
        {(1, 'HGNC:1'): [[]], (2, 'HGNC:2'): [[]]},
        list_page_size=2,
    )
    snapshot = _crawl(api.handle)

    assert [row['id'] for row in snapshot.panels] == [1, 2, 5]
    assert {row['panel_id'] for row in snapshot.entries} == {1, 2}
    assert not any(path.startswith(('/api/v1/panels/3/', '/api/v1/panels/4/')) for path in api.requested)


def test_a_listed_panel_with_a_status_the_crawl_does_not_know_fails_the_crawl() -> None:
    api = fake_panelapp.FakePanelApp(
        [fake_panelapp.panel(1, 'Public'), fake_panelapp.panel(2, 'Retired', status='retired')]
    )

    with pytest.raises(ValueError, match=re.escape("panel 2 in the panel list has the status 'retired'")):
        _crawl(api.handle)


def test_a_panel_detail_with_a_status_the_crawl_does_not_know_fails_the_crawl() -> None:
    api = fake_panelapp.FakePanelApp([fake_panelapp.panel(1, 'Public'), fake_panelapp.panel(2, 'Retired since')])

    with pytest.raises(ValueError, match=re.escape("panel 2 (Retired since) has the status 'retired'")):
        _crawl(_with_body(api, '/panels/2/', lambda _request: {'status': 'retired'}))


def test_a_panel_whose_detail_is_a_super_panel_is_left_out_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    api = fake_panelapp.FakePanelApp(
        [
            fake_panelapp.panel(1, 'Public', genes=[fake_panelapp.gene('AAA', 'HGNC:1')]),
            fake_panelapp.panel(2, 'Super-panel since', genes=[fake_panelapp.gene('BBB', 'HGNC:2')]),
        ],
        {(1, 'HGNC:1'): [[]], (2, 'HGNC:2'): [[]]},
    )

    with caplog.at_level(logging.WARNING):
        snapshot = _crawl(_with_body(api, '/panels/2/', lambda _request: {'child_panel_ids': [1]}))

    assert [row['id'] for row in snapshot.panels] == [1]
    assert {row['panel_id'] for row in snapshot.entries} == {1}
    assert not any('/panels/2/genes/' in path for path in api.requested)
    assert any(record.levelno == logging.WARNING and 'panel 2 ' in record.getMessage() for record in caplog.records)


def test_a_panel_row_holds_the_panels_own_fields_without_its_entries() -> None:
    api = _every_kind_of_entry()
    (row,) = _crawl(api.handle).panels

    detail = api.panels[7]
    assert row == {name: value for name, value in detail.items() if name not in ('genes', 'strs', 'regions')}


def test_a_gene_entry_carries_its_reviews_with_their_comments() -> None:
    api = _every_kind_of_entry()
    snapshot = _crawl(api.handle)

    row = _entry(snapshot, 'REVIEWED')
    # The review is PanelApp's record, comments included; the fake serves comments only when asked for them.
    assert row['evaluations'] == list(api.reviews[(7, 'HGNC:1')][0])
    assert (row['panel_id'], row['panel_name'], row['panel_version']) == (7, 'Cardiac', '1.4')
    assert row['confidence_level'] == '3'
    assert snapshot.review_count == 1


def test_reviews_are_read_across_pages() -> None:
    first, second = fake_panelapp.review('AMBER', 'First page.'), fake_panelapp.review('GREEN', 'Second page.')
    api = fake_panelapp.FakePanelApp(
        [fake_panelapp.panel(7, 'Cardiac', genes=[fake_panelapp.gene('PAGED', 'HGNC:1')])],
        {(7, 'HGNC:1'): [[first], [second]]},
    )

    assert _entry(_crawl(api.handle), 'PAGED')['evaluations'] == [first, second]


def test_reviews_panelapp_cannot_serve_are_unknown_and_none_is_requested_where_none_can_be() -> None:
    api = fake_panelapp.FakePanelApp(
        [
            fake_panelapp.panel(
                7,
                'Cardiac',
                genes=[
                    fake_panelapp.gene('DROPPED', 'HGNC:3'),
                    fake_panelapp.gene('TWICE', 'HGNC:9'),
                    fake_panelapp.gene('TWICE', 'HGNC:9'),
                ],
                strs=[fake_panelapp.str_entry('HTT_CAG', 'HTT', 'HGNC:4851')],
                regions=[fake_panelapp.region('ISCA-37446-Loss')],
            )
        ],
        # A request for either would be answered, so a NULL below is the crawl's own decision.
        {(7, 'HGNC:9'): [[fake_panelapp.review('GREEN')]], (7, 'HGNC:4851'): [[fake_panelapp.review('GREEN')]]},
        dropped=[(7, 'HGNC:3')],
    )
    snapshot = _crawl(api.handle)

    assert [row['evaluations'] for row in snapshot.entries] == [None] * 5
    assert [path for path in api.requested if '/evaluations/' in path] == [
        '/api/v1/panels/7/genes/HGNC:3/evaluations/?include_comments=true'
    ]
    # The count is of gene entries: the 404 and both listings of the gene that is on the panel twice.
    assert snapshot.unknown_review_count == 3


def test_the_404s_of_a_panel_are_settled_by_one_more_reading_of_its_detail() -> None:
    api = fake_panelapp.FakePanelApp(
        [
            fake_panelapp.panel(
                7,
                'Cardiac',
                genes=[
                    fake_panelapp.gene('KEPT', 'HGNC:1'),
                    fake_panelapp.gene('DROPPED', 'HGNC:2'),
                    fake_panelapp.gene('ALSO_DROPPED', 'HGNC:3'),
                ],
            )
        ],
        {(7, 'HGNC:1'): [[]]},
        dropped=[(7, 'HGNC:2'), (7, 'HGNC:3')],
    )
    snapshot = _crawl(api.handle)

    assert {row['entity_name']: row['evaluations'] for row in snapshot.entries} == {
        'KEPT': [],
        'DROPPED': None,
        'ALSO_DROPPED': None,
    }
    # The first reading and one more, which both 404s share.
    assert api.requested.count('/api/v1/panels/7/') == 2


def test_a_404_for_the_reviews_of_a_gene_its_panel_still_lists_fails_the_crawl() -> None:
    api = fake_panelapp.FakePanelApp(
        [
            fake_panelapp.panel(
                7,
                'Cardiac',
                genes=[fake_panelapp.gene('DROPPED', 'HGNC:2'), fake_panelapp.gene('LISTED', 'HGNC:3')],
            )
        ],
        dropped=[(7, 'HGNC:2')],
    )

    with pytest.raises(ValueError, match=re.escape('panel 7 (Cardiac), gene entry LISTED')) as error:
        _crawl(api.handle)
    assert 'DROPPED' not in str(error.value)


def test_a_panel_that_is_a_super_panel_by_its_second_reading_fails_the_crawl() -> None:
    api = fake_panelapp.FakePanelApp(
        [fake_panelapp.panel(7, 'Cardiac', genes=[fake_panelapp.gene('DROPPED', 'HGNC:2')])],
        dropped=[(7, 'HGNC:2')],
    )

    def as_a_super_panel(_request: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
        return httpx2.Response(200, json={**response.json(), 'child_panel_ids': [1, 2]})

    with pytest.raises(ValueError, match=re.escape('panel 7 (Cardiac) turned into a super-panel')):
        _crawl(_from_the_second_reading(api, 7, as_a_super_panel))


def _two_genes_answered_with_404() -> fake_panelapp.FakePanelApp:
    """One panel whose detail lists three genes, two of them without reviews to serve."""
    return fake_panelapp.FakePanelApp(
        [
            fake_panelapp.panel(
                7,
                'Cardiac',
                genes=[
                    fake_panelapp.gene('KEPT', 'HGNC:1'),
                    fake_panelapp.gene('GONE', 'HGNC:2'),
                    fake_panelapp.gene('ALSO_GONE', 'HGNC:3'),
                ],
            )
        ],
        {(7, 'HGNC:1'): [[]]},
    )


def _names_the_panel_and_its_404s(error: ValueError) -> bool:
    message = str(error)
    return all(part in message for part in ('panel 7 (Cardiac)', '2 gene entries', '404', 'reading the panel again'))


# A panel that was retired while it was crawled answers 404 for every gene and then for its detail.
@pytest.mark.parametrize('status', [httpx2.codes.NOT_FOUND, httpx2.codes.SERVICE_UNAVAILABLE])
def test_a_second_reading_that_fails_fails_the_crawl_and_names_the_panel_and_its_404s(
    status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(asyncio, 'sleep', _instant_sleep)
    api = _two_genes_answered_with_404()

    with pytest.raises(ValueError, match='failed') as error:
        _crawl(_from_the_second_reading(api, 7, lambda _request, _response: httpx2.Response(status)))

    assert _names_the_panel_and_its_404s(error.value)
    cause = error.value.__cause__
    assert isinstance(cause, httpx2.HTTPStatusError)
    assert cause.response.status_code == status
    assert cause.request.url.path == '/api/v1/panels/7/'


def test_a_second_reading_that_is_the_detail_of_another_panel_fails_the_crawl_the_same_way() -> None:
    api = _two_genes_answered_with_404()

    def of_another_panel(_request: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
        return httpx2.Response(200, json={**response.json(), 'id': 8})

    with pytest.raises(ValueError, match='failed') as error:
        _crawl(_from_the_second_reading(api, 7, of_another_panel))

    assert _names_the_panel_and_its_404s(error.value)
    assert 'the detail of panel 8' in str(error.value.__cause__)


def test_the_warning_about_unknown_reviews_counts_them_and_names_only_some(caplog: pytest.LogCaptureFixture) -> None:
    names = [f'GENE{number}' for number in range(20)]
    api = fake_panelapp.FakePanelApp(
        [
            fake_panelapp.panel(
                7,
                'Cardiac',
                genes=[fake_panelapp.gene(name, f'HGNC:{number}') for number, name in enumerate(names)],
            )
        ],
        dropped=[(7, f'HGNC:{number}') for number in range(len(names))],
    )

    with caplog.at_level(logging.WARNING):
        snapshot = _crawl(api.handle)

    assert snapshot.unknown_review_count == len(names)
    (message,) = (record.getMessage() for record in caplog.records if 'serves no reviews' in record.getMessage())
    assert f'{len(names)} gene entries' in message
    assert 0 < sum(f'gene entry {name}' in f'{message};' for name in names) < len(names)


def test_a_gene_entry_without_reviews_has_an_empty_list() -> None:
    assert _entry(_crawl(_every_kind_of_entry().handle), 'UNREVIEWED')['evaluations'] == []


def test_unknown_and_empty_reviews_stay_distinct_in_the_parquet_file(tmp_path: pathlib.Path) -> None:
    store = _Store()
    asyncio.run(publish.publish(store, _crawl(_every_kind_of_entry().handle)))
    entries = _written(store, tables.ENTRIES, tmp_path)

    with duckdb.connect() as engine:
        reviews = engine.execute(
            f'SELECT entity_name, evaluations IS NULL, len(evaluations) FROM {entries}'  # noqa: S608 - a tmp_path
        ).fetchall()
        comments = engine.execute(
            f'SELECT review.rating, comment.comment FROM {entries}, '  # noqa: S608 - a tmp_path
            'unnest(evaluations) AS reviews(review), unnest(review.comments) AS comments(comment)'
        ).fetchall()

    assert {name: (unknown, count) for name, unknown, count in reviews} == {
        'REVIEWED': (False, 1),
        'UNREVIEWED': (False, 0),
        'DROPPED': (True, None),
        'HTT_CAG': (True, None),
        'ISCA-37446-Loss': (True, None),
    }
    assert sorted(comments) == [('GREEN', 'Three unrelated families.'), ('GREEN', 'Upgraded after review.')]


@pytest.mark.parametrize('table', [tables.PANELS, tables.ENTRIES], ids=lambda table: table.name)
def test_a_parquet_file_has_the_declared_columns(table: tables.Table, tmp_path: pathlib.Path) -> None:
    store = _Store()
    asyncio.run(publish.publish(store, _crawl(_every_kind_of_entry().handle)))
    written = _written(store, table, tmp_path)

    with duckdb.connect() as engine:
        described = engine.execute(f'DESCRIBE SELECT * FROM {written}').fetchall()  # noqa: S608 - a tmp_path
        # DESCRIBE prints a type in DuckDB's spelling, so DuckDB spells each declared type as well.
        declared_types = [
            (column.name, *engine.execute(f'SELECT typeof(CAST(NULL AS {declared.sql_type(column.type)}))').fetchall())
            for column in table.columns
        ]

    assert [(name, (column_type,)) for name, column_type, *_ in described] == declared_types


def _undeclared_gene_field(api: fake_panelapp.FakePanelApp) -> None:
    _genes(api)[0]['clinical_utility'] = 'high'


def _number_for_a_string(api: fake_panelapp.FakePanelApp) -> None:
    _genes(api)[0]['confidence_level'] = 3


def _boolean_for_an_integer(api: fake_panelapp.FakePanelApp) -> None:
    _entries(api, 'strs')[0]['normal_repeats'] = True


def _nested_wrong_type(api: fake_panelapp.FakePanelApp) -> None:
    gene_data = _genes(api)[0]['gene_data']
    assert isinstance(gene_data, dict)
    gene_data['alias'] = ['ALIAS', 5]


def _missing_field(api: fake_panelapp.FakePanelApp) -> None:
    del _genes(api)[0]['penetrance']


def _null_for_a_required_value(api: fake_panelapp.FakePanelApp) -> None:
    _genes(api)[0]['mode_of_inheritance'] = None


def _field_of_another_kind(api: fake_panelapp.FakePanelApp) -> None:
    _entries(api, 'strs')[0]['transcript'] = None


def _undeclared_panel_field(api: fake_panelapp.FakePanelApp) -> None:
    api.panels[7]['owner'] = 'A Curator'


def _undeclared_comment_field(api: fake_panelapp.FakePanelApp) -> None:
    flagged = fake_panelapp.review('GREEN', 'Three unrelated families.')
    comments = flagged['comments']
    assert isinstance(comments, list)
    comments[0]['flagged'] = False
    api.reviews[(7, 'HGNC:1')] = [[flagged]]


def _review_with_a_wrong_type(api: fake_panelapp.FakePanelApp) -> None:
    api.reviews[(7, 'HGNC:1')] = [[fake_panelapp.review('GREEN'), {**fake_panelapp.review('RED'), 'rating': 1}]]


def _level_outside_the_four_of_a_gene(api: fake_panelapp.FakePanelApp) -> None:
    _genes(api)[0]['confidence_level'] = '4'


def _level_outside_the_four_of_an_str(api: fake_panelapp.FakePanelApp) -> None:
    _entries(api, 'strs')[0]['confidence_level'] = 'green'


def _genes(api: fake_panelapp.FakePanelApp) -> list[dict[str, object]]:
    return _entries(api, 'genes')


def _entries(api: fake_panelapp.FakePanelApp, kind: str) -> list[dict[str, object]]:
    entries = api.panels[7][kind]
    assert isinstance(entries, list)
    return entries


@pytest.mark.parametrize(
    ('change', 'message'),
    [
        (_undeclared_gene_field, 'panel 7 (Cardiac), gene entry REVIEWED: field clinical_utility is not declared'),
        (
            _number_for_a_string,
            'panel 7 (Cardiac), gene entry REVIEWED: field confidence_level is a number where VARCHAR is declared',
        ),
        (
            _boolean_for_an_integer,
            'panel 7 (Cardiac), STR entry HTT_CAG: field normal_repeats is a boolean where BIGINT is declared',
        ),
        (
            _nested_wrong_type,
            'panel 7 (Cardiac), gene entry REVIEWED: field gene_data.alias[1] is a number where VARCHAR is declared',
        ),
        (_missing_field, 'panel 7 (Cardiac), gene entry REVIEWED: field penetrance is missing'),
        (
            _null_for_a_required_value,
            'panel 7 (Cardiac), gene entry REVIEWED: field mode_of_inheritance is null where VARCHAR is declared',
        ),
        (_field_of_another_kind, 'panel 7 (Cardiac), STR entry HTT_CAG: field transcript is not declared'),
        (_undeclared_panel_field, 'panel 7: field owner is not declared'),
        (
            _undeclared_comment_field,
            'panel 7 (Cardiac), gene entry REVIEWED: field evaluations[0].comments[0].flagged is not declared',
        ),
        (
            _review_with_a_wrong_type,
            'panel 7 (Cardiac), gene entry REVIEWED: field evaluations[1].rating is a number where VARCHAR is declared',
        ),
        (
            _level_outside_the_four_of_a_gene,
            "panel 7 (Cardiac), gene entry REVIEWED: field confidence_level is '4' where PanelApp's levels are "
            '3, 2, 1, 0',
        ),
        (
            _level_outside_the_four_of_an_str,
            "panel 7 (Cardiac), STR entry HTT_CAG: field confidence_level is 'green' where PanelApp's levels are "
            '3, 2, 1, 0',
        ),
    ],
    ids=lambda case: case.__name__.strip('_') if callable(case) else None,
)
def test_a_record_that_differs_from_its_declaration_fails_the_crawl_and_names_the_place(
    change: Callable[[fake_panelapp.FakePanelApp], None], message: str
) -> None:
    api = _every_kind_of_entry()
    change(api)

    with pytest.raises(ValueError, match=re.escape(message)):
        _crawl(api.handle)


def test_a_gene_whose_id_is_not_an_hgnc_id_is_not_put_into_a_request() -> None:
    api = fake_panelapp.FakePanelApp(
        [fake_panelapp.panel(7, 'Cardiac', genes=[fake_panelapp.gene('ODD', 'HGNC:1/../../3')])]
    )

    with pytest.raises(ValueError, match=r'gene entry ODD: field gene_data\.hgnc_id .* is not an HGNC id'):
        _crawl(api.handle)
    assert not any('/genes/' in path for path in api.requested)


def test_a_list_of_super_panels_alone_fails_the_crawl() -> None:
    api = fake_panelapp.FakePanelApp([fake_panelapp.panel(3, 'Super-panel', child_panel_ids=[1, 2])])

    with pytest.raises(ValueError, match='no panel that a snapshot holds'):
        _crawl(api.handle)


@pytest.mark.parametrize('endpoint', ['/panels/', '/evaluations/'])
def test_a_page_linking_outside_panelapp_is_not_followed(endpoint: str) -> None:
    handler = _with_body(
        _every_kind_of_entry(),
        endpoint,
        lambda _request: {'next': 'https://panelapp-aus.org.attacker.example/api/v1/panels/'},
    )

    with pytest.raises(ValueError, match=re.escape('not under https://panelapp-aus.org/api/v1')):
        _crawl(handler)


@pytest.mark.parametrize('endpoint', ['/panels/', '/evaluations/'])
def test_pages_that_never_end_are_refused(endpoint: str) -> None:
    handler = _with_body(_every_kind_of_entry(), endpoint, lambda request: {'next': str(request.url)})

    with pytest.raises(ValueError, match='looping rather than ending'):
        _crawl(handler)


def _two_pages_of_panels() -> fake_panelapp.FakePanelApp:
    return fake_panelapp.FakePanelApp(
        [fake_panelapp.panel(panel_id, f'Panel {panel_id}') for panel_id in (1, 2, 3)], list_page_size=2
    )


def _two_pages_of_reviews() -> fake_panelapp.FakePanelApp:
    return fake_panelapp.FakePanelApp(
        [fake_panelapp.panel(7, 'Cardiac', genes=[fake_panelapp.gene('PAGED', 'HGNC:1')])],
        {(7, 'HGNC:1'): [[fake_panelapp.review('AMBER')], [fake_panelapp.review('GREEN')]]},
    )


@pytest.mark.parametrize(
    ('api', 'endpoint'),
    [(_two_pages_of_panels, '/panels/'), (_two_pages_of_reviews, '/evaluations/')],
    ids=['panel list', 'reviews'],
)
def test_pages_that_hold_fewer_results_than_the_list_counts_fail_the_crawl(
    api: Callable[[], fake_panelapp.FakePanelApp], endpoint: str
) -> None:
    def one_more(request: httpx2.Request) -> dict[str, object]:
        del request
        return {'count': 4 if endpoint == '/panels/' else 3}

    with pytest.raises(ValueError, match='and its pages hold'):
        _crawl(_with_body(api(), endpoint, one_more))


@pytest.mark.parametrize(
    ('api', 'endpoint'),
    [(_two_pages_of_panels, '/panels/'), (_two_pages_of_reviews, '/evaluations/')],
    ids=['panel list', 'reviews'],
)
def test_a_count_that_changes_between_pages_fails_the_crawl(
    api: Callable[[], fake_panelapp.FakePanelApp], endpoint: str
) -> None:
    # A result left the list after the first page: the second page counts one fewer, and the pages hold that many.
    def one_fewer_on_the_second_page(request: httpx2.Request) -> dict[str, object]:
        first = 3 if endpoint == '/panels/' else 2
        return {'count': first - 1} if request.url.params.get('page') == '2' else {}

    with pytest.raises(ValueError, match='the list changed while it was read'):
        _crawl(_with_body(api(), endpoint, one_fewer_on_the_second_page))


@pytest.mark.parametrize('endpoint', ['/panels/', '/evaluations/'])
def test_a_page_without_a_count_fails_the_crawl(endpoint: str) -> None:
    with pytest.raises(ValueError, match='without an integer count'):
        _crawl(_with_body(_every_kind_of_entry(), endpoint, lambda _request: {'count': None}))


@pytest.mark.parametrize('endpoint', ['/panels/', '/panels/7/', '/evaluations/'])
def test_a_redirect_is_not_followed_and_fails_the_crawl(endpoint: str) -> None:
    elsewhere = 'https://elsewhere.example/api/v1/panels/'
    handler = _with_status(_every_kind_of_entry(), endpoint, httpx2.codes.FOUND, {'Location': elsewhere})

    # The fake fails the test on a request to another host, so the crawl sent none.
    with pytest.raises(ValueError, match=re.escape(f"the Location '{elsewhere}'")) as error:
        _crawl(handler)
    assert re.search(rf'answered https://panelapp-aus\.org/\S*{re.escape(endpoint)}\S* with 302', str(error.value))


@pytest.mark.parametrize('endpoint', ['/panels/', '/panels/7/', '/evaluations/'])
def test_a_3xx_without_a_location_fails_the_crawl_as_a_status_and_not_as_a_redirect(endpoint: str) -> None:
    with pytest.raises(httpx2.HTTPStatusError) as error:
        _crawl(_with_status(_every_kind_of_entry(), endpoint, httpx2.codes.NOT_MODIFIED))
    assert error.value.response.status_code == httpx2.codes.NOT_MODIFIED
    assert error.value.request.url.path.endswith(endpoint)


@pytest.mark.parametrize('status', [httpx2.codes.INTERNAL_SERVER_ERROR, httpx2.codes.TOO_MANY_REQUESTS])
@pytest.mark.parametrize('endpoint', ['/panels/7/', '/evaluations/'])
def test_a_request_that_still_fails_after_its_retries_fails_the_crawl(
    endpoint: str, status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(asyncio, 'sleep', _instant_sleep)

    with pytest.raises(httpx2.HTTPStatusError) as error:
        _crawl(_with_status(_every_kind_of_entry(), endpoint, status))
    assert error.value.response.status_code == status
    assert error.value.request.url.path.endswith(endpoint)


def test_a_404_on_a_later_page_of_reviews_fails_the_crawl() -> None:
    def answer(request: httpx2.Request, response: httpx2.Response) -> httpx2.Response:
        return httpx2.Response(httpx2.codes.NOT_FOUND) if request.url.params.get('page') == '2' else response

    with pytest.raises(httpx2.HTTPStatusError) as error:
        _crawl(_replacing(_two_pages_of_reviews(), '/evaluations/', answer))
    assert error.value.response.status_code == httpx2.codes.NOT_FOUND


def test_the_stamp_is_taken_after_the_last_request() -> None:
    started = datetime.datetime(2026, 11, 16, 1, 40, tzinfo=datetime.UTC)
    # Every reading of the clock is a second after the one before, whoever reads it.
    clock = (started + datetime.timedelta(seconds=tick, microseconds=250_000) for tick in range(1_000))
    api = _every_kind_of_entry(now=lambda: next(clock))

    snapshot = _crawl(api.handle, now=lambda: next(clock))

    assert snapshot.crawled_at >= max(api.request_times)
    assert snapshot.crawled_at.microsecond == 0
    assert snapshot.crawled_at.utcoffset() == datetime.timedelta(0)


def test_the_manifest_is_created_after_both_files_and_describes_them() -> None:
    store = _Store()
    snapshot = _crawl(_every_kind_of_entry().handle)
    published = asyncio.run(publish.publish(store, snapshot))

    assert _STAMPED_PREFIX.fullmatch(published.prefix)
    assert store.created == [
        f'{published.prefix}/panels.parquet',
        f'{published.prefix}/entries.parquet',
        f'{published.prefix}/manifest.json',
    ]
    manifest = json.loads(store.objects[f'{published.prefix}/manifest.json'])
    assert datetime.datetime.fromisoformat(manifest.pop('crawled_at')) == snapshot.crawled_at
    assert manifest == {
        'source': 'https://panelapp-aus.org/api/v1',
        'panel_count': len(snapshot.panels),
        'entry_count': len(snapshot.entries),
        'review_count': snapshot.review_count,
        'gene_entries_with_unknown_reviews': snapshot.unknown_review_count,
        'panels_object': store.created[0],
        'entries_object': store.created[1],
    }


@pytest.mark.parametrize('existing', ['panels.parquet', 'entries.parquet', 'manifest.json'])
def test_an_existing_object_is_not_replaced_and_the_manifest_needs_both_files(existing: str) -> None:
    snapshot = _crawl(_every_kind_of_entry().handle)
    prefix = asyncio.run(publish.publish(_Store(), snapshot)).prefix
    store = _Store({f'{prefix}/{existing}': b'an earlier run'})

    with pytest.raises(FileExistsError):
        asyncio.run(publish.publish(store, snapshot))

    assert store.objects[f'{prefix}/{existing}'] == b'an earlier run'
    assert f'{prefix}/manifest.json' not in store.created


def _number_in_a_text_column(rows: Sequence[dict[str, object]]) -> None:
    rows[0]['entity_name'] = 5


def _null_in_a_column_without_null(rows: Sequence[dict[str, object]]) -> None:
    rows[1]['panel_name'] = None


def _row_without_a_column(rows: Sequence[dict[str, object]]) -> None:
    del rows[0]['evaluations']


def _key_that_is_not_a_column(rows: Sequence[dict[str, object]]) -> None:
    rows[0]['clinical_utility'] = 'high'


@pytest.mark.parametrize(
    ('change', 'message'),
    [
        (_number_in_a_text_column, 'row 0 of the table entries: field entity_name is a number where VARCHAR'),
        (_null_in_a_column_without_null, 'row 1 of the table entries: field panel_name is null where VARCHAR'),
        (_row_without_a_column, 'row 0 of the table entries: field evaluations is missing'),
        (_key_that_is_not_a_column, 'row 0 of the table entries: field clinical_utility is not declared'),
    ],
    ids=lambda case: case.__name__.strip('_') if callable(case) else None,
)
def test_a_row_that_differs_from_the_tables_columns_is_not_written(
    change: Callable[[Sequence[dict[str, object]]], None], message: str, tmp_path: pathlib.Path
) -> None:
    rows = _crawl(_every_kind_of_entry().handle).entries
    change(rows)

    with pytest.raises(ValueError, match=re.escape(message)):
        publish.write_parquet(tables.ENTRIES, rows, tmp_path)
    assert not list(tmp_path.iterdir())


def test_a_snapshot_stamped_in_another_zone_is_not_published() -> None:
    snapshot = _crawl(_every_kind_of_entry().handle)
    local = datetime.timezone(datetime.timedelta(hours=10))
    store = _Store()

    with pytest.raises(ValueError, match='whole second in UTC'):
        asyncio.run(
            publish.publish(store, dataclasses.replace(snapshot, crawled_at=snapshot.crawled_at.astimezone(local)))
        )
    assert not store.objects


def test_the_gcs_store_creates_an_object_once(
    gcs_endpoint: str, gcs_bucket: gcs.Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('STORAGE_EMULATOR_HOST', gcs_endpoint)
    bucket_name = gcs_bucket.name
    assert bucket_name is not None
    store = object_store.GcsReferenceStore(bucket_name)
    try:
        asyncio.run(store.create('panelapp-australia/s/manifest.json', b'first', content_type='application/json'))
        with pytest.raises(FileExistsError, match='is not replaced'):
            asyncio.run(store.create('panelapp-australia/s/manifest.json', b'second', content_type='application/json'))
        assert asyncio.run(store.read('panelapp-australia/s/manifest.json')) == b'first'
    finally:
        store.close()


def test_the_gcs_store_counts_a_name_that_holds_the_same_bytes_as_created(
    gcs_endpoint: str, gcs_bucket: gcs.Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('STORAGE_EMULATOR_HOST', gcs_endpoint)
    bucket_name = gcs_bucket.name
    assert bucket_name is not None
    name = 'panelapp-australia/s/manifest.json'
    # The bucket as a retried upload finds it: the first attempt wrote the object and its response was lost.
    first_attempt = gcs_bucket.blob(name)
    first_attempt.upload_from_string(b'first', content_type='application/json')
    store = object_store.GcsReferenceStore(bucket_name)
    try:
        asyncio.run(store.create(name, b'first', content_type='application/json'))
        held = gcs_bucket.blob(name)
        held.reload()
        assert held.generation is not None
        assert held.generation == first_attempt.generation
    finally:
        store.close()
