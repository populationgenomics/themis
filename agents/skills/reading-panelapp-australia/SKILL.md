---
name: reading-panelapp-australia
description: "PanelApp Australia's gene panels as two tables for SQL: every public panel, its gene, STR and region entries with their confidence level and mode of inheritance, and the curators' reviews and comments. Where the tables are, and what they do not show."
---

# PanelApp Australia as tables

- The tables are the views `panelapp_australia.panels` and `panelapp_australia.entries` of
  `themis.agent.sql.connect()`. `http://127.0.0.1:7375/reference/panelapp-australia/manifest.json` has `crawled_at`,
  the time of the snapshot.
- `entries` has one row for each gene, STR or region on each panel, each with that panel's `confidence_level`.
- Super-panels are left out. Their member panels are in the tables under their own names.
- `entries.evaluations` is NULL where the reviews are unknown, and an empty list where PanelApp has none.
- A review's `created` is the date of its first version. Its rating, phenotypes and mode of inheritance can be from a
  later edit. Each comment has its own `created`.
