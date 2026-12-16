"""The weekly gene-disease reference-refresh job.

Fetches the ClinGen and GenCC downloads and writes them to the GCS bucket as the reference dumps
the gene_disease interface loads on its first call
(``themis/services/evidence/gene_disease/backend.py``). Run as
``python -m themis.services.evidence.gene_disease.refresh``. The bucket layout is the parse contract
shared with that loader: ``gencc/submissions.tsv``, ``clingen/validity.csv`` and
``clingen/dosage.csv``, each stored verbatim. The job also crawls all of PanelApp Australia and
writes a snapshot of two Parquet files and a manifest under ``panelapp-australia/`` (the
``panelapp_australia`` package).

These fetches stay off ``themis.services.evidence.errors`` — that taxonomy classifies a 4xx for a
gRPC caller, and this job has none and sends none a caller chose. A non-retryable status here fails
the run; ``_http`` retries only what a retry can clear.
"""

from __future__ import annotations
