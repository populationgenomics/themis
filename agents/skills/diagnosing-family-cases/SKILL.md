---
name: diagnosing-family-cases
description: What an agent has to know about one family's data to work its rare-disease case. Covers how the sample registry describes the family, how to open the SQL engine over the family's annotation tables, where the notes on those tables are, how a CRAM is read, and how members, zygosity, origin and phase are stated for a curator. Covers also what an analysis of a family's case ends with: a case overview and ranked entries of candidate diagnoses, each written as a typed record and embedded in a working document for a curator. Use whenever a request starts from a family (a family id, a case, a pedigree with sequencing data) and not from one named variant.
---

# Working a family's case

This skill holds what a run cannot find out for itself, and what an analysis of a family's case delivers.

## The family's data

- `services.sample_metadata().DescribeFamily` describes the family: its members, their samples and its files.
- Open the SQL engine with `themis.agent.sql.connect()`. A connection from `duckdb.connect()` sizes itself for a larger
  machine than the sandbox job, and past the job's memory the platform ends the whole run. The family's annotation
  tables are then views (`variants`, `transcripts`, …). The helper's docstring states the engine's limits
  (`python3 -c 'from themis.agent import sql; print(sql.__doc__)'`).
- pandas, numpy and polars are not installed.
- Each set of annotation tables has the pipeline's notes on it among its files, at
  `http://127.0.0.1:7375/data/<family_id>/annotation-tables-<file_set_id>/tables.md`. They say what a query of the
  tables gets wrong without an error.
- A set's manifest gives each member's sex, affected status and parents as the pipeline copied them when it wrote the
  tables, and `DescribeFamily` gives them as the registry holds them now.
- Take the HGNC id for a `gene_disease` call from the tables' `hgnc_ids` or `hgnc_id` column: one recalled from memory
  can be another gene's.
- A CRAM is decoded against `http://127.0.0.1:7375/reference/broad-hg38/genome.fa`, which no reader finds by itself:
  pass it as `reference_filename=` in `pysam` or as `samtools view -T`.

## What a run cannot see from inside

- A curator knows the family and its members by their `external_id` alone: use it in everything a person reads.
  `family_id` and `participant_id` are keys for calls and paths. A sample has only its `sample_id`.
- A zygosity, a phase or an origin that you state is read as observed. For what the data do not show, the comments on
  `Variant.Zygosity`, `Variant.Origin` and `CandidateDiagnosis.Phase` in
  `/usr/local/share/themis/widgets/candidate_diagnoses.proto` define the values to state.
- Write a variant as the family's tables hold it. The comment on `Variant` in
  `/usr/local/share/themis/widgets/candidate_diagnoses.proto` states that form.
- The phenotypes recorded for a member may be incomplete or unrelated to the diagnosis.
- A member recorded as unaffected may still have unrecognised symptoms.
- A threshold that narrows a first search, such as a cap on gnomAD frequency or on homozygous carriers, can exclude the
  diagnosis.
- Where the document shows the labels of phenotype terms, state the answer's `phenotype_ontology_release` once. The
  ontology's terms of use ask for it.
- A full text that you capture from the literature service is licensed and enters no commit. How a paper is read and
  cited is in two parts of `/workspace/skills/classifying-sequence-variants/SKILL.md`: the paragraph "The literature
  sweep" and the bullet "Citations".

## Sub-agents

A sub-agent thread has your skills and none of your context, and it reads a skill only when its brief names the file.
Name this file for work on the family's data and the classification skill's for a literature sweep. The working
document and the files under `assets/` have one writer, the thread that the request came to, and a sub-agent's brief
says so.

## What an analysis of the family's case delivers

- The two records are a `CaseOverview` in `assets/case.binpb` and a `CandidateDiagnoses` in `assets/candidates.binpb`. Their schemas, `/usr/local/share/themis/widgets/case_overview.proto` and
  `/usr/local/share/themis/widgets/candidate_diagnoses.proto`, state every field, limit and meaning in their comments,
  and `widgets.update` refuses a record that breaks one of their rules. `widgets.read` gives a record back from its
  file.

  ```python
  from themis.agent import widgets
  from themis.widgets.models import case_overview_pb2

  widgets.update('assets/case.binpb', lambda committed: case_overview_pb2.CaseOverview(phenotype_summary=summary))
  ```

- `candidate_diagnoses.fill` sets the ids of a `CandidateDiagnoses` and fills in its facts, as its docstring describes
  (`python3 -c 'from themis.agent import candidate_diagnoses; print(candidate_diagnoses.__doc__)'`).
- The working document is `/workspace/working_document.md`. It draws the two records where a line reads
  `::embed[assets/case.binpb]` and nothing else, and the next `::embed[assets/candidates.binpb]` and nothing else.
- Write the candidates record as soon as you hold one candidate that a curator should look at, write it again whenever
  the ranking changes, and once more when you close. Each time, commit and push.
- Write a candidates record with no entries only once the search has ended: it says that the search found no
  candidate.
- Copy an `ontology_id` from the source that named the disease: one recalled from memory can be another disease's.
- Classify no candidate by the classification skill's method. What ClinVar records about a variant is a fact you may
  quote.
- Finish the run without stopping to ask a question, and put what you would have asked under "Open items".

## Before the closing step

Have a sub-agent thread that has not seen your work check the working document against your queries: every statement
that something is absent, every count, and every statement that all of something was looked at. Give it the document's
path and the directory of your snippets, and correct what it finds.
