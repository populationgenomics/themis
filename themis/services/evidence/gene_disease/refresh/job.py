"""Orchestrate the weekly reference refresh: the raw dumps, then the PanelApp Australia snapshot.

``run`` refreshes the GenCC / ClinGen-validity / ClinGen-dosage files conditionally (ETag) and writes
them to the gene-disease dataset of the resources bucket, which the gene_disease interface loads on
its first call. The object names mirror that loader (``themis/services/evidence/gene_disease/backend.py``),
and the dumps are the parse contract between the job and the loader.

After the dumps, ``run`` crawls all of PanelApp Australia and writes the snapshot of the
``panelapp_australia`` package under its own prefix of the bucket. The dumps are written first, so a
crawl that fails leaves them refreshed.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable

import httpx2

from themis.services.evidence.gene_disease.refresh import object_store, raw_files
from themis.services.evidence.gene_disease.refresh.panelapp_australia import crawl, publish
from themis.services.evidence.upstreams import clingen_dosage, clingen_validity, gencc


@dataclasses.dataclass(frozen=True)
class _RawSource:
    url: str
    object_name: str
    validate: Callable[[bytes], object]


# The dataset of the raw dumps in the shared resources bucket.
_DATASET_PREFIX = 'gene-disease'

# Upstream download URLs -> the raw (verbatim) bucket objects, each paired with the server loader its
# fresh bytes are round-tripped through before the write. Object names match the server's reference
# loader; the raw bytes are the parse contract (GenCC TSV, ClinGen validity/dosage CSVs).
_RAW_SOURCES = (
    _RawSource(
        'https://search.thegencc.org/download/action/submissions-export-tsv',
        f'{_DATASET_PREFIX}/gencc/submissions.tsv',
        gencc.GenCC.from_bytes,
    ),
    _RawSource(
        'https://search.clinicalgenome.org/kb/gene-validity/download',
        f'{_DATASET_PREFIX}/clingen/validity.csv',
        clingen_validity.ClinGenValidity.from_bytes,
    ),
    _RawSource(
        'https://search.clinicalgenome.org/kb/gene-dosage/download',
        f'{_DATASET_PREFIX}/clingen/dosage.csv',
        clingen_dosage.ClinGenDosage.from_bytes,
    ),
)


@dataclasses.dataclass(frozen=True)
class RefreshReport:
    """What the run did, for the entrypoint to log.

    Attributes:
        raw_outcomes: One outcome per conditionally-refreshed raw file.
        snapshot: The PanelApp Australia snapshot written, with its prefix and counts.
    """

    raw_outcomes: list[raw_files.RefreshOutcome]
    snapshot: publish.Published


async def run(store: object_store.ReferenceObjectStore, *, client: httpx2.AsyncClient) -> RefreshReport:
    """Refresh the raw reference dumps in the bucket ``store`` writes to, then write a PanelApp Australia snapshot.

    Args:
        store: The resources-bucket object store the dumps are written to.
        client: The caller-owned async client every upstream request rides.

    Returns:
        A report of what each raw refresh did and of the snapshot.

    Raises:
        ValueError: If a fresh download fails to parse through its server loader (a format
            regression fails the job rather than poisoning the bucket), or a PanelApp Australia
            record differs from the snapshot's declared columns.
        FileExistsError: If a name of the snapshot holds other bytes than this run writes there.
    """
    raw_outcomes = [
        await raw_files.refresh_file(
            client, store, url=source.url, object_name=source.object_name, validate=source.validate
        )
        for source in _RAW_SOURCES
    ]
    snapshot = await publish.publish(store, await crawl.crawl(client))
    return RefreshReport(raw_outcomes=raw_outcomes, snapshot=snapshot)
