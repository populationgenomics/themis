"""Crawl PanelApp Australia's API into the rows of one snapshot.

The crawl reads the panel list, keeps the panels that ``tables.belongs_in_snapshot`` admits (public
or promoted, and not a super-panel), fetches each kept panel at its current version, and then asks
for the reviews of every gene entry. PanelApp serves reviews one entry at a time and only as they are
at the request, so a snapshot is the state of PanelApp over the minutes the crawl runs, and
``Snapshot.crawled_at`` is the end of that window. A panel that turned into a super-panel between
the list and its detail is left out.

A gene entry's reviews are unknown, and ``evaluations`` is ``None``, in two cases. PanelApp answers a
gene that is listed more than once on a panel with a server error, so those entries are not
requested. PanelApp answers 404 for a gene that the panel dropped after its detail was fetched; the
crawl then reads the panel's detail a second time, and a 404 for a gene that the panel still lists
fails the crawl, as does a second reading that fails. STR and region entries get no request. Every
other failure of a request fails the crawl.

No request follows a redirect, and a ``next`` link is followed only under ``BASE_URL``, so every
request of the crawl goes to PanelApp's API. A 3xx without a redirect location, such as a 304, fails
the crawl as a 4xx does.
"""

from __future__ import annotations

import asyncio
import collections
import dataclasses
import datetime
import logging
import re
from collections.abc import Callable, Mapping, Sequence

import httpx2

from themis.services.evidence.gene_disease.refresh import _http
from themis.services.evidence.gene_disease.refresh.panelapp_australia import tables

BASE_URL = 'https://panelapp-aus.org/api/v1'

# A full crawl asks for the reviews of about 34,000 gene entries; this many requests are open at once.
_CONCURRENCY = 10

# The panel list is a few pages and an entry's reviews fit on one. The cap turns a `next` chain that
# never ends, such as a page that links to itself, into a failure.
_MAX_PAGES = 50

# The id goes into the path of the reviews request, so nothing but this form is sent.
_HGNC_ID = re.compile(r'HGNC:\d+')

# A log line or an error message about many gene entries names this many of them.
_NAMED_EXAMPLES = 5

_logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Snapshot:
    """What one crawl read, as the rows of the two tables.

    Attributes:
        crawled_at: A UTC whole second that is not before the end of the crawl's last request.
        panels: The rows of ``tables.PANELS``, by panel id.
        entries: The rows of ``tables.ENTRIES``: panel by panel, a panel's genes, then its STRs,
            then its regions, each in PanelApp's order.
        review_count: The reviews across all gene entries.
        unknown_review_count: The gene entries whose reviews are unknown.
    """

    crawled_at: datetime.datetime
    panels: list[dict[str, object]]
    entries: list[dict[str, object]]
    review_count: int
    unknown_review_count: int


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


async def crawl(client: httpx2.AsyncClient, *, now: Callable[[], datetime.datetime] = _utc_now) -> Snapshot:
    """Read every public or promoted panel that is not a super-panel, with its entries and their reviews.

    Args:
        client: The caller-owned async client every request rides.
        now: The clock the snapshot is stamped from, read once after the last request; it returns
            an aware time.

    Returns:
        The snapshot's rows and counts.

    Raises:
        httpx2.HTTPStatusError: If PanelApp's last answer to a request, after its retries, has a
            status outside 2xx. A redirect to a location and a 404 for the first page of a list are
            excepted, and so is every answer to the second reading of a panel.
        ValueError: If no panel is left for a snapshot, a panel has a status outside
            ``tables.KEPT_STATUSES``, PanelApp answers a request with a redirect to a location or
            the panel list with 404, a response has an unexpected shape, a paged list links outside
            PanelApp's API, does not end or does not hold the number of results it counts, or a
            record differs from its declaration in ``tables``. Also if PanelApp answers 404 for the
            reviews of a gene entry and the second reading of its panel fails, still lists the
            gene, or is that of a super-panel.
    """
    semaphore = asyncio.Semaphore(_CONCURRENCY)
    panel_ids = await _listed_panel_ids(client, semaphore)
    fetched = await asyncio.gather(*(_fetch_panel(client, semaphore, panel_id) for panel_id in sorted(panel_ids)))
    panels = [panel for panel in fetched if panel is not None]
    if not panels:
        raise ValueError('PanelApp lists no panel that a snapshot holds; no snapshot is written')
    reviews = await asyncio.gather(*(_fetch_panel_reviews(client, semaphore, panel) for panel in panels))
    crawled_at = _whole_second_not_before(now().astimezone(datetime.UTC))

    entries: list[dict[str, object]] = []
    review_count = 0
    unknown: list[str] = []
    for panel, gene_reviews in zip(panels, reviews, strict=True):
        for gene, evaluations in zip(panel.entries[tables.EntryKind.GENE], gene_reviews, strict=True):
            entries.append(tables.entry_row(panel, gene, evaluations))
            if evaluations is None:
                unknown.append(panel.place(tables.EntryKind.GENE, gene))
            else:
                review_count += len(evaluations)
        for kind in (tables.EntryKind.STR, tables.EntryKind.REGION):
            entries.extend(tables.entry_row(panel, entry, None) for entry in panel.entries[kind])
    if unknown:
        _logger.warning('PanelApp serves no reviews for %d gene entries, among them: %s', len(unknown), _some(unknown))
    return Snapshot(
        crawled_at=crawled_at,
        panels=[panel.row for panel in panels],
        entries=entries,
        review_count=review_count,
        unknown_review_count=len(unknown),
    )


async def _listed_panel_ids(client: httpx2.AsyncClient, semaphore: asyncio.Semaphore) -> list[int]:
    """The ids of the listed panels that ``tables.belongs_in_snapshot`` admits."""
    listed = await _fetch_results(client, semaphore, f'{BASE_URL}/panels/', 'the PanelApp panel list')
    if listed is None:
        raise ValueError('PanelApp answered the panel list with 404')
    panel_ids: list[int] = []
    for panel in listed:
        if not isinstance(panel, dict):
            raise ValueError(f'the PanelApp panel list holds {panel!r}, which is not a JSON object')
        panel_id, status, children = panel.get('id'), panel.get('status'), panel.get('child_panel_ids')
        if type(panel_id) is not int or not isinstance(status, str) or not isinstance(children, list):
            raise ValueError(
                f'the PanelApp panel list holds a panel without an integer id, a status and a child_panel_ids '
                f'array: id {panel_id!r}, status {status!r}, child_panel_ids {children!r}'
            )
        if tables.belongs_in_snapshot(status, children, f'PanelApp panel {panel_id} in the panel list'):
            panel_ids.append(panel_id)
    repeated = sorted(panel_id for panel_id, count in collections.Counter(panel_ids).items() if count > 1)
    if repeated:
        raise ValueError(f'the PanelApp panel list holds panels {repeated} more than once')
    return panel_ids


async def _fetch_panel(client: httpx2.AsyncClient, semaphore: asyncio.Semaphore, panel_id: int) -> tables.Panel | None:
    """A listed panel from its detail; ``None``, with a warning, if the detail is that of a super-panel."""
    panel = await _read_panel(client, semaphore, panel_id)
    if panel is None:
        _logger.warning(
            'PanelApp panel %d was listed without child panels and its detail has some; the snapshot leaves it out',
            panel_id,
        )
    return panel


async def _read_panel(client: httpx2.AsyncClient, semaphore: asyncio.Semaphore, panel_id: int) -> tables.Panel | None:
    response = await _get(client, semaphore, f'{BASE_URL}/panels/{panel_id}/')
    response.raise_for_status()
    return tables.read_panel(response.json(), panel_id)


async def _fetch_panel_reviews(
    client: httpx2.AsyncClient, semaphore: asyncio.Semaphore, panel: tables.Panel
) -> list[list[dict[str, object]] | None]:
    """The reviews of each gene entry of ``panel``, in the order of its gene entries.

    Raises:
        ValueError: If PanelApp answers 404 for the reviews of a gene that the panel still lists.
    """
    genes = panel.entries[tables.EntryKind.GENE]
    hgnc_ids = [_hgnc_id(panel, gene) for gene in genes]
    listings = collections.Counter(hgnc_ids)

    async def reviews_of(gene: Mapping[str, object], hgnc_id: str) -> list[dict[str, object]] | None:
        if listings[hgnc_id] > 1:
            return None
        return await _fetch_reviews(client, semaphore, panel, gene, hgnc_id)

    reviews = await asyncio.gather(*(reviews_of(gene, hgnc_id) for gene, hgnc_id in zip(genes, hgnc_ids, strict=True)))
    not_found = [
        (gene, hgnc_id)
        for gene, hgnc_id, evaluations in zip(genes, hgnc_ids, reviews, strict=True)
        if evaluations is None and listings[hgnc_id] == 1
    ]
    if not_found:
        await _check_the_panel_dropped(client, semaphore, panel, not_found)
    return reviews


async def _check_the_panel_dropped(
    client: httpx2.AsyncClient,
    semaphore: asyncio.Semaphore,
    panel: tables.Panel,
    not_found: Sequence[tuple[Mapping[str, object], str]],
) -> None:
    """Fail unless ``panel`` has dropped every gene whose reviews PanelApp answered with 404.

    The panel's detail is read once more, after the 404s, and that one request covers all of them.

    Args:
        client: The client the request rides.
        semaphore: The crawl's bound on open requests.
        panel: The panel as its detail described it before the reviews were requested.
        not_found: The gene entries whose reviews PanelApp answered with 404, each with its HGNC id.

    Raises:
        ValueError: If the second reading fails, the panel still lists one of the genes, or the
            panel is a super-panel by this reading. The error of a reading that failed is the cause.
    """
    try:
        current = await _read_panel(client, semaphore, panel.id)
    except (httpx2.HTTPError, ValueError) as e:
        raise ValueError(
            f'PanelApp answered the reviews of {len(not_found)} gene entries of panel {panel.id} ({panel.name}) with '
            '404, and reading the panel again, which shows whether it dropped the genes, failed'
        ) from e
    if current is None:
        raise ValueError(
            f'PanelApp panel {panel.id} ({panel.name}) turned into a super-panel while its reviews were read'
        )
    listed = {_hgnc_id(current, gene) for gene in current.entries[tables.EntryKind.GENE]}
    still_listed = [panel.place(tables.EntryKind.GENE, gene) for gene, hgnc_id in not_found if hgnc_id in listed]
    if still_listed:
        raise ValueError(
            f'PanelApp answered the reviews of {len(still_listed)} gene entries with 404 although their panel still '
            f'lists the genes, among them: {_some(still_listed)}'
        )


async def _fetch_reviews(
    client: httpx2.AsyncClient,
    semaphore: asyncio.Semaphore,
    panel: tables.Panel,
    gene: Mapping[str, object],
    hgnc_id: str,
) -> list[dict[str, object]] | None:
    """The reviews of one gene entry with their comments; ``None`` if PanelApp answers 404."""
    place = panel.place(tables.EntryKind.GENE, gene)
    url = f'{BASE_URL}/panels/{panel.id}/genes/{hgnc_id}/evaluations/?include_comments=true'
    results = await _fetch_results(client, semaphore, url, f'the reviews of {place}')
    if results is None:
        return None
    return tables.read_reviews(results, place)


async def _fetch_results(
    client: httpx2.AsyncClient, semaphore: asyncio.Semaphore, url: str, what: str
) -> list[object] | None:
    """The ``results`` of a paged PanelApp list, across its pages; ``None`` if the first page is a 404.

    A ``next`` link is text from PanelApp, so only a link under ``BASE_URL`` is followed. Each page
    gives the ``count`` of the whole list. A list that changes while its pages are read can skip a
    result without repeating another, and then the pages hold another number of results than the
    first page counted.

    Raises:
        httpx2.HTTPStatusError: If a page other than a first-page 404 fails after its retries.
        ValueError: If a page is not a ``count``, ``results`` and ``next`` envelope, ``next`` is
            not under ``BASE_URL``, the pages go on past ``_MAX_PAGES``, or the pages disagree on
            ``count`` or do not hold that many results.
    """
    results: list[object] = []
    count: int | None = None
    for page in range(_MAX_PAGES):
        response = await _get(client, semaphore, url)
        if page == 0 and response.status_code == httpx2.codes.NOT_FOUND:
            return None
        response.raise_for_status()
        payload = response.json()
        if (
            not isinstance(payload, dict)
            or type(payload.get('count')) is not int
            or not isinstance(payload.get('results'), list)
            or 'next' not in payload
        ):
            raise ValueError(f'PanelApp answered {what} without an integer count, a results array and a next link')
        if count is not None and payload['count'] != count:
            raise ValueError(
                f'PanelApp counted {count} results in {what} on the first page and {payload["count"]} on page '
                f'{page + 1}, so the list changed while it was read'
            )
        count = payload['count']
        results.extend(payload['results'])
        following = payload['next']
        if following is None:
            if len(results) != count:
                raise ValueError(f'PanelApp counted {count} results in {what} and its pages hold {len(results)}')
            return results
        if not isinstance(following, str) or not following.startswith(f'{BASE_URL}/'):
            raise ValueError(f'{what} page on to {following!r}, which is not under {BASE_URL}')
        url = following
    raise ValueError(f'{what} page on past {_MAX_PAGES} pages; PanelApp is looping rather than ending')


async def _get(client: httpx2.AsyncClient, semaphore: asyncio.Semaphore, url: str) -> httpx2.Response:
    """Send one GET to PanelApp without following a redirect.

    Returns:
        PanelApp's answer with any status but a redirect. A 304 is no redirect, and neither is
        another 3xx without a ``Location``.

    Raises:
        ValueError: If PanelApp answers with a redirect: 301, 302, 303, 307 or 308 with a
            ``Location``.
    """
    async with semaphore:
        response = await _http.request_with_retry(client, 'GET', url, follow_redirects=False)
    if response.has_redirect_location:
        raise ValueError(
            f'PanelApp answered {url} with {response.status_code} and the Location '
            f'{response.headers["location"]!r}; the crawl follows no redirect'
        )
    return response


def _some(places: Sequence[str]) -> str:
    """The first ``_NAMED_EXAMPLES`` of ``places``, for a log line or error message that also gives their number."""
    return '; '.join(places[:_NAMED_EXAMPLES])


def _hgnc_id(panel: tables.Panel, gene: Mapping[str, object]) -> str:
    gene_data = gene['gene_data']
    hgnc_id = gene_data.get('hgnc_id') if isinstance(gene_data, dict) else None
    if not isinstance(hgnc_id, str) or _HGNC_ID.fullmatch(hgnc_id) is None:
        raise ValueError(
            f'{panel.place(tables.EntryKind.GENE, gene)}: field gene_data.hgnc_id is {hgnc_id!r}, which is not '
            'an HGNC id, so the reviews of the entry cannot be requested'
        )
    return hgnc_id


def _whole_second_not_before(instant: datetime.datetime) -> datetime.datetime:
    """``instant`` rounded up to a whole second, so that the stamp is never earlier than the crawl's end."""
    floor = instant.replace(microsecond=0)
    return floor if floor == instant else floor + datetime.timedelta(seconds=1)
