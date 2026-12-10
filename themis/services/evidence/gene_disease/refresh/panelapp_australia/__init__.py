"""A snapshot of all of PanelApp Australia, written as two Parquet files.

One snapshot holds every public or promoted panel that is not a super-panel, every entry on those
panels, and the reviews of every gene entry with their comments, as PanelApp's API served them during
one crawl.
Each run of the refresh job writes one snapshot under its own prefix in the resources bucket:

- ``panelapp-australia/<stamp>/panels.parquet`` has one row per panel.
- ``panelapp-australia/<stamp>/entries.parquet`` has one row per gene, STR or region entry of a panel.
- ``panelapp-australia/<stamp>/manifest.json`` is written last. A prefix without it is an unfinished
  snapshot, and a reader treats it as absent.

``<stamp>`` is the UTC second by which the crawl's last request had finished, such as
``2026-11-16T014200Z``. No object under ``panelapp-australia/`` is overwritten.

Field names, nesting and values are PanelApp's. The column types are declared in ``tables``, and a
record that differs from them fails the run.

- ``declared``: column types, and the check of a JSON value against one.
- ``tables``: the columns of the two tables.
- ``crawl``: the requests to PanelApp's API.
- ``publish``: the Parquet files and the manifest.
"""

from __future__ import annotations
