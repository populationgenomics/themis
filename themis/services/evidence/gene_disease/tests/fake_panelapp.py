"""A stand-in for PanelApp Australia's API, with records in the shape the API sends them.

``FakePanelApp.handle`` is an httpx2 ``MockTransport`` handler for the three endpoints the snapshot
crawl reads: the paged panel list, a panel's detail, and a gene entry's reviews. The record builders
return every field PanelApp sends, so a record passes the snapshot's declared columns until a test
changes it.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Callable, Collection, Mapping, Sequence

import httpx2

_API = 'https://panelapp-aus.org/api/v1'
_PANEL_PATH = re.compile(r'/api/v1/panels/(\d+)/')
_REVIEWS_PATH = re.compile(r'/api/v1/panels/(\d+)/genes/([^/]+)/evaluations/')
_ENTRY_LISTS = ('genes', 'strs', 'regions')


def gene_data(symbol: str, hgnc_id: str) -> dict[str, object]:
    """A ``gene_data`` object as PanelApp attaches it to an entry."""
    return {
        'alias': [f'{symbol}-ALIAS'],
        'biotype': 'protein_coding',
        'hgnc_id': hgnc_id,
        'gene_name': f'{symbol} gene',
        'omim_gene': ['600000'],
        'alias_name': None,
        'gene_symbol': symbol,
        'hgnc_symbol': symbol,
        'hgnc_release': '2017-11-03',
        'ensembl_genes': {
            'GRch37': {'82': {'location': '1:100-200', 'ensembl_id': 'ENSG00000000001'}},
            'GRch38': {'90': {'location': '1:150-250', 'ensembl_id': 'ENSG00000000001'}},
        },
        'hgnc_date_symbol_changed': None,
    }


def gene(symbol: str, hgnc_id: str) -> dict[str, object]:
    """A gene entry of a panel detail."""
    return {
        'gene_data': gene_data(symbol, hgnc_id),
        'entity_type': 'gene',
        'entity_name': symbol,
        'confidence_level': '3',
        'penetrance': None,
        'mode_of_pathogenicity': None,
        'publications': ['12345678'],
        'evidence': ['Expert Review Green'],
        'phenotypes': [f'{symbol} disease, MIM# 123456'],
        'mode_of_inheritance': 'BIALLELIC, autosomal or pseudoautosomal',
        'tags': [],
        'transcript': None,
    }


def str_entry(name: str, symbol: str, hgnc_id: str) -> dict[str, object]:
    """An STR entry of a panel detail."""
    return {
        'gene_data': gene_data(symbol, hgnc_id),
        'entity_type': 'str',
        'entity_name': name,
        'confidence_level': '3',
        'penetrance': None,
        'publications': [],
        'evidence': ['Expert Review Green'],
        'phenotypes': [],
        'mode_of_inheritance': 'MONOALLELIC, autosomal or pseudoautosomal, imprinted status unknown',
        'repeated_sequence': 'CAG',
        'chromosome': '4',
        'grch37_coordinates': [3076604, 3076660],
        'grch38_coordinates': [3074877, 3074933],
        'normal_repeats': 26,
        'pathogenic_repeats': 40,
        'tags': [],
    }


def region(name: str) -> dict[str, object]:
    """A region entry of a panel detail; PanelApp sends most regions without ``gene_data``."""
    return {
        'gene_data': None,
        'entity_type': 'region',
        'entity_name': name,
        'verbose_name': f'{name} recurrent region',
        'confidence_level': '3',
        'penetrance': None,
        'mode_of_pathogenicity': None,
        'haploinsufficiency_score': '3',
        'triplosensitivity_score': None,
        'required_overlap_percentage': 60,
        'type_of_variants': 'cnv_loss',
        'publications': [],
        'evidence': ['Expert Review Green'],
        'phenotypes': [],
        'mode_of_inheritance': 'MONOALLELIC, autosomal or pseudoautosomal, imprinted status unknown',
        'chromosome': '22',
        'grch37_coordinates': None,
        'grch38_coordinates': [18924718, 21111383],
        'tags': [],
    }


def panel(
    panel_id: int,
    name: str,
    *,
    genes: Sequence[Mapping[str, object]] = (),
    strs: Sequence[Mapping[str, object]] = (),
    regions: Sequence[Mapping[str, object]] = (),
    status: str = 'public',
    child_panel_ids: Sequence[int] = (),
) -> dict[str, object]:
    """A panel detail: the panel's own fields and its three entry lists."""
    return {
        'id': panel_id,
        'hash_id': None,
        'name': name,
        'disease_group': '',
        'disease_sub_group': '',
        'description': f'{name} panel',
        'status': status,
        'version': '1.4',
        'version_created': '2026-10-01T02:03:04.123456+10:00',
        'relevant_disorders': [],
        'stats': {'number_of_genes': len(genes), 'number_of_strs': len(strs), 'number_of_regions': len(regions)},
        'types': [{'name': 'Rare Disease', 'slug': 'rare-disease', 'description': 'Rare disease panels'}],
        'child_panel_ids': list(child_panel_ids),
        'genes': list(genes),
        'strs': list(strs),
        'regions': list(regions),
    }


def review(rating: str, *comments: str) -> dict[str, object]:
    """A review of a gene entry, as the evaluations endpoint returns it with ``include_comments=true``."""
    return {
        'created': '2026-02-03T04:05:06.123456+10:00',
        'rating': rating,
        'mode_of_pathogenicity': None,
        'publications': ['12345678'],
        'phenotypes': None,
        'moi': 'BIALLELIC, autosomal or pseudoautosomal',
        'current_diagnostic': False,
        'clinically_relevant': None,
        'comments': [
            {'created': '2026-02-03T04:05:07.123456+10:00', 'comment': text, 'user_name': 'A Curator'}
            for text in comments
        ],
    }


class FakePanelApp:
    """PanelApp's panel list, panel details and reviews, served from canned records.

    Attributes:
        panels: The panel details, by panel id.
        reviews: The pages of reviews of a gene entry, by panel id and HGNC id. A gene entry without
            a key is answered with 404, and one page that is an empty list is "no reviews".
        dropped: Gene entries, by panel id and HGNC id, that the panel drops once its detail has
            been served: the first detail lists them, a later one does not, and their reviews are
            answered with 404.
        requested: The path and query of every request, in order.
        request_times: The time ``now`` gave as each request was answered.
    """

    def __init__(
        self,
        panels: Sequence[dict[str, object]],
        reviews: Mapping[tuple[int, str], Sequence[Sequence[Mapping[str, object]]]] | None = None,
        *,
        dropped: Collection[tuple[int, str]] = (),
        list_page_size: int = 100,
        now: Callable[[], datetime.datetime] | None = None,
    ) -> None:
        self.panels = {_panel_id(detail): detail for detail in panels}
        self.reviews = dict(reviews) if reviews is not None else {}
        self.dropped = frozenset(dropped)
        self._details_served: set[int] = set()
        self.requested: list[str] = []
        self.request_times: list[datetime.datetime] = []
        self._list_page_size = list_page_size
        self._now = now

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        """Answer one request to the API; a request to an endpoint the crawl does not read fails the test."""
        if request.url.host != 'panelapp-aus.org':
            raise AssertionError(f'unexpected request {request.url}')
        self.requested.append(request.url.raw_path.decode())
        if self._now is not None:
            self.request_times.append(self._now())
        path = request.url.path
        page = int(request.url.params.get('page', '1'))
        if path == '/api/v1/panels/':
            return self._panel_list(page)
        if (detail := _PANEL_PATH.fullmatch(path)) is not None:
            return self._detail(int(detail.group(1)))
        if (reviews := _REVIEWS_PATH.fullmatch(path)) is not None:
            return self._reviews(request, int(reviews.group(1)), reviews.group(2), page)
        raise AssertionError(f'unexpected PanelApp request {request.url}')

    def _detail(self, panel_id: int) -> httpx2.Response:
        detail = self.panels[panel_id]
        if panel_id not in self._details_served:
            self._details_served.add(panel_id)
            return httpx2.Response(200, json=detail)
        return httpx2.Response(
            200, json={**detail, 'genes': [gene for gene in _genes(detail) if not self._is_dropped(panel_id, gene)]}
        )

    def _is_dropped(self, panel_id: int, gene: Mapping[str, object]) -> bool:
        gene_data = gene['gene_data']
        return isinstance(gene_data, dict) and (panel_id, gene_data['hgnc_id']) in self.dropped

    def _panel_list(self, page: int) -> httpx2.Response:
        listed = [
            {name: value for name, value in detail.items() if name not in _ENTRY_LISTS}
            for detail in self.panels.values()
        ]
        start = (page - 1) * self._list_page_size
        following = f'{_API}/panels/?page={page + 1}' if start + self._list_page_size < len(listed) else None
        return httpx2.Response(
            200, json={'count': len(listed), 'next': following, 'results': listed[start : start + self._list_page_size]}
        )

    def _reviews(self, request: httpx2.Request, panel_id: int, hgnc_id: str, page: int) -> httpx2.Response:
        pages = self.reviews.get((panel_id, hgnc_id))
        if pages is None or (panel_id, hgnc_id) in self.dropped:
            return httpx2.Response(httpx2.codes.NOT_FOUND, json={'detail': 'Not found.'})
        with_comments = request.url.params.get('include_comments') == 'true'
        results = [
            dict(result) if with_comments else {name: value for name, value in result.items() if name != 'comments'}
            for result in pages[page - 1]
        ]
        following = f'{request.url.copy_set_param("page", page + 1)}' if page < len(pages) else None
        return httpx2.Response(
            200, json={'count': sum(len(results) for results in pages), 'next': following, 'results': results}
        )


def _genes(detail: Mapping[str, object]) -> list[dict[str, object]]:
    genes = detail['genes']
    if not isinstance(genes, list):
        raise TypeError(f'a fake panel needs a list of genes, not {genes!r}')
    return genes


def _panel_id(detail: Mapping[str, object]) -> int:
    panel_id = detail['id']
    if not isinstance(panel_id, int):
        raise TypeError(f'a fake panel needs an integer id, not {panel_id!r}')
    return panel_id
