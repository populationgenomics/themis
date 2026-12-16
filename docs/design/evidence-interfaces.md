# Design: evidence interfaces — the curated-database half of `evidence`

> **SVCv4 is a draft standard, and this is evaluation software.** The framework was released as a **pilot in July
> 2026**; its point values, thresholds, code names, and data model **may change before publication** (target: *Genetics
> in Medicine*, ~Jan 2027), and Supplementary Material 17 (non-coding variants) is unreleased. These interfaces exist to
> **evaluate whether the framework can be run autonomously**. They are **not a validated implementation, not for
> clinical or diagnostic use, and their output is not a clinical variant classification** — the values they return are
> public-database retrievals, and any classification built on them must be re-verified against the final published
> standard and the [ClinGen Pilot Calculator](https://calculator.clinicalgenome.org/v4/pilot/ui/classification).
>
> **The design is expected to move.** How the surface is split into services and interfaces, the contracts themselves,
> and the implementations behind them will all change as the framework settles and the evaluation feeds back. What this
> doc records is a concrete base layer to iterate on.

**Related:** [`svcv4-interpretations.md`](svcv4-interpretations.md) (the clinical readings of the framework these
interfaces apply — which frequency figure, which ClinVar terms, which exon tier), [`services.md`](services.md) (the
service pattern, and how several interfaces share one deployment),
[`literature-evidence-layer.md`](literature-evidence-layer.md) (the sibling literature interface — the *other* evidence
source), [`proto.md`](proto.md) (schema and serialisation posture), [`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md)
(how an rpc becomes agent-callable), [`security.md`](security.md) (the default-on chokepoint rule the tool surface
follows), [`sandbox-worker.md`](sandbox-worker.md) (the bubblewrap guest, its empty network namespace, and the gRPC
hatch), [`../plans/self-hosted-sandbox.md`](../plans/self-hosted-sandbox.md) (the sandbox architecture around that
guest), [`run-review-loop.md`](run-review-loop.md) (the loop that reads runs against the curation worksheet),
[`../PRODUCT.md`](../PRODUCT.md) (the product frame: §4 tool layer, §6 facts + judgement, §12 current scope); terms in
[`../../GLOSSARY.md`](../../GLOSSARY.md).

## Overview

Nine gRPC interfaces on the shared `evidence` deployment — one per curated public source — take a variant and return
what that source holds about it: the non-literature evidence a single-variant ACMG **SVCv4** classification needs. They
are the structured-data counterpart to the `literature` interface beside them in the same image, which answers from
papers.

This design divides the work of variant classification into four roles and fixes where each role runs:

- **Retrieval** that needs the open internet runs as a service-side RPC, because the agent's sandbox has no network
  egress.
- **Arithmetic** over SVCv4's deterministic rules ships into the sandbox as a Python library, `themis.svcv4`, because it
  needs no egress and the point tally must be reproducible.
- **Remapping** — the error-prone coordinate and vocabulary wrangling between upstream APIs and the rule library — runs
  in service code, so the offline library never sees an upstream's serialisation quirks.
- **Judgement** — every decision the framework hands to "an experienced analyst" — stays with the model and the human
  curator.

SVCv4 dictates *what* evidence a classification needs; this document decides *how gathering each line becomes runnable*.

```
sandbox (agent + themis.svcv4)              gRPC hatch            evidence deployment
──────────────────────────────              ──────────            ───────────────────
agent calls RPC ──────────────────────────► allowlist ──────────► Variant / Vep / Gnomad / ClinVar /
                                                                  GeneDisease / Transcript / Splice /
                                                                  MaveDb / Cspec  (+ Literature)
                                                                        │
                                                                  retrieves upstream data, remaps
                                                                  coordinates/vocabularies, stamps
                                                                  Provenance
                                                                        │
agent reads facts + makes judgements ◄─────────────────────────── typed response message
        │
        ▼
calls themis.svcv4 (in-process, offline)
        │
        ▼
derivation lines + points + class
```

The design body is organised in the order the framework asks its questions: one section per evidence-collection goal,
naming the RPCs that serve it, what its upstream gives and what has to be remapped, a worked example, and the caveats
that come with the source. What each of those readings of the framework *means* clinically — which frequency figure
`POP_FRQ` compares against, which ClinVar terms count as a pathogenic assertion, what licenses an exon-relevance tier —
lives in [`svcv4-interpretations.md`](svcv4-interpretations.md).

The contracts are the nine `.proto` files under [`schema/proto/themis/rpc/`](../../schema/proto/themis/rpc). Each states
its own identifier forms, its absence semantics, and its field-to-SVCv4-code mapping; this document explains the design
choices behind those contracts without restating their field lists.

## Background

### Vocabulary

SVCv4 brings its own terms; each is used throughout and defined once here.

| Term                            | Meaning                                                                                                                                                                                                                                                                                                                                                                              |
| ------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **SVCv4**                       | ACMG/AMP/CAP/ClinGen Sequence Variant Classification v4 — the points-based successor to ACMG 2015 (`ACMG (V4)` in the glossary).                                                                                                                                                                                                                                                     |
| **SM*n***                       | SVCv4 Supplementary Material *n*: the per-topic normative supplements specifying the framework. The supplements referenced here are SM3 (frequency and the DAFT), SM4 (clinical observations), SM5 (segregation), SM6 (in-silico prediction), SM18 (mechanism and exon relevance), SM19 (informative variants), SM20 (functional assays), and SM21 (the MDE and multiple disorders). |
| **VBC**                         | The variant being classified.                                                                                                                                                                                                                                                                                                                                                        |
| **MDE**                         | Monogenic disease entity: gene × disease × mode of inheritance; a different mechanism comes as a different disease. The unit SVCv4 classifies is the MDE rather than the gene.                                                                                                                                                                                                       |
| **Evidence code**               | One scored line of evidence, named by family: `POP_FRQ` / `POP_HMZ` (frequency), `*_PRD` (in-silico prediction), `*_INF` (other classified variants at the same codon or exon), `*_FXN` (functional assays), `CLN_*` (clinical), `LOC_*` (phenotype and segregation).                                                                                                                |
| **P/LP, B/LB**                  | Pathogenic or likely pathogenic; benign or likely benign — the classification pairs ClinVar records are grouped by.                                                                                                                                                                                                                                                                  |
| **NMD / NSD**                   | Nonsense-mediated and non-stop decay: the pathways that decide whether a premature stop codon, or a missing one, leaves any protein. A **PTC** is a premature termination codon.                                                                                                                                                                                                     |
| **MAVE**                        | Multiplexed assay of variant effect — a deep mutational scan, the assay class MaveDB deposits.                                                                                                                                                                                                                                                                                       |
| **The matrix**                  | A molecular-mechanism × exon-relevance multiplier (`×1.0` / `0.5` / `0.25` / `0`) applied to *positive* predictive points.                                                                                                                                                                                                                                                           |
| **All / Most / Few**            | SM18's three exon-relevance tiers on the matrix's exon axis: how many of the gene's transcripts carry the assessed exon, and how abundant those transcripts are. SM18's *admission filter* names which transcripts count toward a tier before the tier is read.                                                                                                                      |
| **GDV gate**                    | The gene-disease-validity gate: the curated validity level of the MDE caps the final class and gates the mechanism multiplier.                                                                                                                                                                                                                                                       |
| **DAFT**                        | Disease allele frequency threshold: the frequency above which a variant is too common for the disease, and the comparator `POP_FRQ` is scored against.                                                                                                                                                                                                                               |
| **OddsPath**                    | The likelihood ratio a calibrated functional assay yields, which `*_FXN` reads.                                                                                                                                                                                                                                                                                                      |
| **VCEP**                        | A ClinGen Variant Curation Expert Panel, which may publish its own gene-specific criteria specification.                                                                                                                                                                                                                                                                             |
| **Gold stars**                  | ClinVar's 0–4 review-status scale for how a record's classification was reviewed.                                                                                                                                                                                                                                                                                                    |
| **MANE Select / Plus Clinical** | The RefSeq/Ensembl-agreed representative transcript of a gene, and the additional clinically used transcripts.                                                                                                                                                                                                                                                                       |
| **pext**                        | gnomAD's proportion-expressed-across-transcripts: how much of a gene's expression includes a given base.                                                                                                                                                                                                                                                                             |
| **Splice colour**               | The trichotomy a splice prediction routes on — likely, indeterminate, or unlikely disruptive — which each workflow prices per colour.                                                                                                                                                                                                                                                |
| **SVCv4 corpus**                | Our private checkout of the pilot's documentation set: the supplements as received, the practice variants, and our transcriptions of both. The reference's citations and the reference set point into it. Distinct from the literature corpus that the `literature` interface serves.                                                                                                |
| **Reference set**               | The variants curators have classified on the curation worksheet, which the run-review loop reads runs against ([`run-review-loop.md`](run-review-loop.md)).                                                                                                                                                                                                                          |

### SVCv4's shape drives the tool set

Under points-based ACMG, per-code points sum to a pathogenicity class, modified by two structural controls. First,
positive predictive points are scaled by the matrix, so a mechanism call and an exon-relevance call multiply into most
positive paths. Second, the GDV gate caps the resulting class and gates the mechanism multiplier itself. Each variant
type has its own workflow, but the workflows are assembled from the same recurring evidence modules — frequency,
in-silico prediction, other classified variants, functional assays, clinical observations, and phenotype and segregation
— so each module is built once and routed to by molecular consequence. These interfaces supply the public,
non-literature, non-case inputs to those modules.

### The sandbox boundary fixes where retrieval and arithmetic can live

Untrusted agent code runs inside bubblewrap with an empty network namespace, fail-closed, and reaches trusted services
only through a method-allowlisted gRPC hatch
([`sandbox-worker.md`](sandbox-worker.md#the-hatch-is-the-capability-boundary)). Trusted services egress to the internet
normally. Because the agent cannot egress at all, any retrieval that needs the open internet must run service-side;
conversely, deterministic arithmetic must ship into the sandbox image so it can run offline inside the guest. Neither
constraint requires mirroring external databases locally.

### Scale: one variant at a time

Variant classification, the building block of every Analysis, is curator-in-the-loop and evaluates one variant at a time
rather than batch-processing a VCF ([`../PRODUCT.md`](../PRODUCT.md) §12). Classifying one variant takes a couple of
dozen public REST calls. Every per-variant upstream is therefore wrapped live and stamped with its retrieval time. Two
sources are read from Themis's own storage instead, and their provenance is a release rather than a time. One is the
pinned reference release that `Variant.Locate` and `Transcript.GetStructureFromRelease` read in process
([`reference-data.md`](reference-data.md)). The other is the SpliceAI2 score table, because Illumina publishes those
scores as files and runs no service that answers for one variant
([below](#goal-does-the-variant-disrupt-splicing-and-what-does-the-product-become)). For the remaining sources, local
mirrors are the at-scale form of the same design, staged behind explicit volume and completeness triggers
([Alternatives considered](#alternatives-considered)).

## Non-goals

- **Literature-derived evidence.** Functional assays reported only in papers, clinical narrative, and de-novo and
  segregation observations from case reports belong to the `literature` interface, which owns find → fetch → distil over
  papers ([`literature-evidence-layer.md`](literature-evidence-layer.md)).
- **Case and patient-data evidence as a service concern.** The `CLN_*` and `LOC_*` codes come from patient and pedigree
  data that no public database holds, so no RPC retrieves them. The in-sandbox library still scores them from the
  analyst's categorical reading ([below](#the-library-takes-categorical-judgements-and-returns-derivations)). Patient
  data reaches the agent only as its Project's dataset, gated per Project ([`access-control.md`](access-control.md)).
- **The SVCv4 scoring and combining arithmetic as an RPC.** Deterministic scoring lives in the in-sandbox library
  [`themis.svcv4`](#the-in-sandbox-library-themissvcv4).
- **CNV and dosage classification.** Copy-number variants follow a separate ACMG framework; multi-gene events route out.
- **Evidence SVCv4 does not ask for.** No 3D-structure or PDB retrieval is included because the framework never cites
  protein structure, and critical-residue evidence comes from UniProt domains plus the calibrated predictor. No
  standalone Grantham signal is exposed because Grantham distance appears only as the missense same-codon comparator
  inside the informative-variant rules. Criteria dropped in v4 — `PP2`/`BP1` (subsumed into the calibrated predictor),
  `PP5`/`BP6` (assertion-based, discontinued), and standalone `PM2` rarity — do not re-enter through an interface.
- **Bulk annotation.** No VCF-wide batch runs are supported here; the standard pipeline produces baseline annotations
  upstream ([`../PRODUCT.md`](../PRODUCT.md) §6).
- **Running a prediction model inside this deployment.** The evidence deployment answers lookups on one CPU, and a model
  brings weights and compute that it cannot carry. The one model Themis runs, SpliceAI2, therefore has a deployment of
  its own, which the splice interface calls ([below](#one-interface-per-source-all-on-the-one-evidence-deployment)). The
  missense predictors are read from Ensembl VEP and are not hosted at all.

## Design

### Four roles: retrieve, remap, compute, judge

A frontier model serves as the analyst: everywhere SVCv4 hands a decision to "an experienced analyst", the model makes
that call under curator steering ([`../PRODUCT.md`](../PRODUCT.md) §4, §6). The interfaces and the library feed and
support that judgement across four distinct roles:

- **Retrieve** — an interface returns the upstream payload largely as-is, attaches provenance, and documents in the
  proto which SVCv4 codes each field feeds. Because the model parses raw JSON reliably, the service avoids remodelling
  fields that nothing downstream branches on.
- **Remap** — an interface returns typed values derived by the service across upstream conventions: cross-build and
  transcript projection, naming the genes on the strand that a splice score was computed for, resolving ClinVar's
  review-status phrase to gold stars, and keying MaveDB on the variant's ClinGen allele. Moving this wrangling into
  service code keeps the model from doing coordinate or vocabulary conversions by hand.
- **Compute** — `themis.svcv4` runs deterministic rule arithmetic offline inside the sandbox so the transparent point
  tally, derivation lines, and class band are reproducible and auditable — shown to the curator, not load-bearing for
  the clinical conclusion ([`../PRODUCT.md`](../PRODUCT.md) §6).
- **Judge** — the model makes every analyst call SVCv4 defines, with explicit reasoning and uncertainty that the curator
  can inspect and override:
  - choosing the MDE when the request names none, and matching which curated source record describes that MDE;
  - resolving ambiguous consequence routing;
  - scoring the mechanism level;
  - assigning the `All / Most / Few` exon-relevance tier;
  - deciding which classified variants carry distinct, non-circular evidence;
  - evaluating whether a functional assay measures the disease-relevant function and agrees with the mechanism;
  - judging the splice product's consequence;
  - choosing DAFT parameters when no curated value exists;
  - making critical-residue determinations and multiple-disorder aggregations; and
  - authoring the final holistic verdict reasoned over the claims rather than treating the rolled-up point total as the
    argument.

Most RPCs combine retrieval and remapping, and whether a field is a verbatim copy or a derived value is documented per
field in the proto.

Where choosing a parameter *after* seeing the variant's data would constitute multiple testing, the choice is fixed in
advance as policy rather than left as a per-variant judgement. In particular, predictor selection is frozen per-gene
policy, and so are two frequency choices; both are documented in [`svcv4-interpretations.md`](svcv4-interpretations.md).
Where a required judgement input remains unsettled, the framework's own disposition applies and the run reports no
class.

### One interface per source, all on the one `evidence` deployment

Nine gRPC services — one per curated source — attach to the single `evidence` server beside `literature`
([`services.md`](services.md#one-deployment-several-interfaces)). Each interface is scoped to a source because the
source is what a contract is written against: an interface's `.proto` states the identifier forms, absence semantics,
and rate limits a caller needs to read the answer, and evolves when its upstream evolves. An interface may consult a
helper upstream (such as a crosswalk registry or projection engine) behind that contract without changing whose
vocabulary it speaks. The four interfaces whose answer no single vendor owns (`variant`, `transcript`, `splice`,
`gene_disease`) are named for the domain question instead ([Alternatives considered](#alternatives-considered)). All
nine interfaces share one deployment, container image, session resolver, and outbound HTTP client pool.

Sharing a deployment has two operational consequences on this surface ([`services.md`](services.md)):

- **The sandbox agent reaches these RPCs through a narrower gate than other callers.** Cloud Run IAM is granted per
  deployment, so an authenticated backend service can reach the container, while `AuthInterceptor` enforces per-RPC
  caller admission (`admits_caller`; see [`rpc-authorization.md`](rpc-authorization.md)). The sandbox agent reaches only
  the methods listed on the hatch's allowlist, derived per RPC from `option (themis.rpc.admits_caller) = CALLER_AGENT`
  on its proto declaration ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md)).
- **The interfaces share the start of the process.** Request failures isolate per RPC, but an interface that cannot
  build its backend stops the whole container from starting. Whatever one interface does at start is also waited for by
  the first caller of every other interface on a new instance, which decides when the interfaces that answer from
  reference data read it ([below](#reference-data-is-checked-at-start-and-loaded-by-the-first-call-that-needs-it)).

A source gets a deployment of its own only when the shared one cannot carry it: dedicated model weights, hardware that
the shared instances lack, large reference data, or heavy compute. SpliceAI2's model is the one such case. It needs a
GPU. In a trial on eight of Cloud Run's CPUs one variant took 42 to 44 seconds, more than half of a handler's deadline,
and on an NVIDIA L4 the model's pass took about one second. Cloud Run attaches a GPU to every instance of a service, so
the evidence deployment could not have one for the splice interface alone. The model therefore runs as a Cloud Run
service of its own ([`services.md`](services.md#a-service-whose-adapter-ci-cannot-import)).

The split lies behind the contract. The agent and the web tier call `Splice.PredictSpliceAi2` on the evidence
deployment, and the model service has one caller, the evidence service. The model service is therefore no precedent for
giving a source a deployment because the split would be tidier. The test is still what the shared deployment cannot
carry, and it can carry every lookup of a public database. The next candidates are a local dbNSFP query service and
`ensembl-vep`, both for their reference data. Each deployment of its own costs an image, a cold start and a caller
identity, and this one also runs outside Australia ([`security.md`](security.md#one-service-runs-outside-australia)).

### Reference data is checked at start and loaded by the first call that needs it

Most interfaces hold nothing but the shared HTTP client, so building them at start costs nothing. Four RPCs answer from
reference data in the resources bucket, and that data comes in three sets.

`GeneDisease.DescribeGene` joins four tables that it reads whole from the bucket and holds in memory
([below](#goal-is-the-gene-disease-relationship-valid-and-by-what-mechanism)). `Variant.Locate` and
`Transcript.GetStructureFromRelease` read the pinned RefSeq release, which is a store of transcript records and a
genome. Opening the store loads its key and interval tables into memory ([`reference-data.md`](reference-data.md) §"Who
reads it"). On the deployed service each of these two loads takes about two seconds, and together they hold about 540
MiB ([Appendix](#appendix-start-up-and-load-measurements)).

`Splice.PredictSpliceAi2` reads the same release and a third set, the table of precomputed SpliceAI2 scores
([below](#two-tiers-behind-one-method)). The service never holds that table in memory. A look-up reads a few rows of one
chromosome's file by range.

The obvious place for the two loads is the start of the process, before the port opens. That has one strong property. A
revision whose data is missing or unreadable never becomes ready, so its deploy fails and Cloud Run keeps the previous
revision serving. The property matters more here than in most services, because an absence is scored evidence in two of
the three sets. A service that started without its gene-disease tables and answered "no source curates this gene" for
every gene would hand the agent wrong findings that look like valid ones. The score table has the same hazard, because a
substitution without a row is answered as a score below 0.05 ([below](#preconditions-run-before-either-tier)).

What breaks loading at start is who waits for it. The service scales to zero, so the first call after an idle period
waits for a new instance, and it waits for everything that instance does before it opens its port. Take a curator who
opens a paper in the web app ten minutes after the last call. The page calls `literature`, which reads neither the
tables nor the release, and with both loads at start that request would wait about four more seconds for data it never
uses. The same holds for an agent whose first call is a gnomAD look-up, or a splice prediction that the score table
answers.

So the service splits the work by what it costs. At start it checks that the pinned data is in the bucket, which takes a
few small requests. It loads the data on the first call that needs it.

```
a new instance                     first DescribeGene             a second DescribeGene,
                                                                  one second later
check: the four objects exist           │                               │
check: the release's files              │                               │
check: the score table's manifest       │                               │
port opens                              ▼                               ▼
                                   the load starts              waits for the same load
                                   on a worker thread                   │
                                        │                               │
                                   the tables are in memory ────────────┤
                                        ▼                               ▼
                                     answers                         answers

                                   every later call: an in-memory join, no read of the bucket
```

#### At start: the data is where it is pinned

The check keeps the property that made loading at start attractive, for the faults a deploy is most likely to meet: a
bucket that lacks the data, a pin that names a build the bucket does not hold, and a service account that cannot read
the bucket.

- For the gene-disease tables, the service asks the bucket for the metadata of each of the four objects. A missing
  object stops the start.
- For the release, the service opens the genome. That reads the genome's catalogue, a small file, and compares the
  checksum that Cloud Storage records for the sequence file with the one the catalogue states. The service then reads
  the store's manifest, and compares the recorded checksum of every shard and of both index files with the manifest. It
  also requires the store and the genome to be on the same assembly, and the catalogue to name every chromosome that a
  splice request can name. None of this reads a sequence or a table.
- For the score table, the service reads the manifest under the pinned prefix, which is one small object. The tool that
  copies a table into a bucket checks every file first and writes the manifest last
  ([`reference-data.md`](reference-data.md#the-spliceai2-score-table-is-built-outside-themis)), so a manifest under the
  prefix means that the whole copy arrived. The service requires the manifest to be the one that the prefix is named
  for, and to describe the release of the scores that its code is written for. It asks the bucket for none of the
  table's other files.

The service sets up one storage client and makes its own requests to the bucket through it, in the three checks and in
the loads after them. The package that reads the release, hgvs-weaver-data, reads the release's files itself and takes
their recorded checksums through the same client.

A failed check ends the process before the port opens. The startup probe then fails, the deploy fails, and the previous
revision keeps serving. The first bring-up of an environment is ordered around this check
([`deployment.md`](deployment.md#bringing-up-a-fresh-environment)).

#### On the first call: one load per instance

The first `DescribeGene` downloads and parses the four tables. The store is opened by the first call that reads it: a
`Locate`, a `GetStructureFromRelease`, or a `PredictSpliceAi2` for a variant that has to be computed.

`PredictSpliceAi2` reads the release in two ways, and only one of them needs the store. Every call compares the
request's reference allele with the genome ([below](#preconditions-run-before-either-tier)). The start check has opened
the genome already, and the comparison reads a few bases by range. A computed answer also lists the genes on each
strand, and those come from the store ([below](#tier-two-computes-what-the-table-lacks)). So a variant that the score
table answers opens no store. The first variant that the model service computes opens it, unless a `Locate` or a
`GetStructureFromRelease` came first.

The score table follows the same rule at a smaller scale. The first look-up on a chromosome opens that chromosome's
file, which reads the part of the file that says where each range of positions lies. The first look-up of all also reads
the small file of gene intervals. Each of these is a read of part of one file, and the service keeps what it read. The
rows themselves are read for each look-up.

A load runs inside the request that needs it. Cloud Run gives this service CPU only while it handles a request, so a
load started in the background once the port is open would stall until some request arrived.

A load runs on a worker thread, so the event loop keeps answering other calls while the load reads and parses.

Every caller that arrives while a load runs waits for that same load. An agent often issues several calls at once, and
two first calls must not each download and parse the tables. A caller that gives up, because its deadline passed, does
not stop the load, so the callers behind it still get its result. The opening of a score file is shared among its
callers in the same way.

A call that the service can refuse without the data starts no load. A request for a transcript on GRCh37 is refused at
once, because the pinned release is on GRCh38.

#### A load that fails is a fault, and the next call tries again

A failed load ends the call `UNAVAILABLE`, whichever data it was: the gene-disease tables, the store, or a file of the
score table. The status text says which data the service could not load, that nothing was looked up, and that the next
call tries again. It is one short sentence, because the agent reads it. The call never ends `NOT_FOUND` and never
returns an empty answer, for the same reason that the start check exists: tables that are not loaded must not read as
tables that lack the gene, and a score file that did not open must not read as a file without the row
([below](#an-upstreams-no-record-is-a-finding-and-gets-its-own-status)). The cause goes to the service's log and stays
out of the status text, because it can name a bucket and a path. The log also names the data that failed, down to the
file, so a maintainer can locate the fault from that entry.

A read of reference data while a call is answered is no load, and it fails in the same way. Such reads are the rows of a
score file, the genome's bases for the check of the reference allele, and a record of the opened store. The call ends
`UNAVAILABLE` with the same kind of text, and the next call reads again. The rule covers the read alone. A check of the
request runs before it, so a position past the end of a chromosome or an unknown transcript keeps its own status.

One kind of read is outside the rule. `Variant.Locate` places a variant through hgvs-weaver, which reads the store and
the genome itself and reports a failed read with the error that it also uses for an accession that the data lacks. A
storage fault there still ends as an item that `Locate` could not place ([open question](#open-questions)).

The service does not remember the failure. The next call that needs the data starts a new load. The alternative is a
failure that sticks until the instance is replaced, so that every later call fails at once, without repeating the work.
It lost because nothing replaces an instance that keeps receiving calls. One dropped connection to the bucket would then
fail every `DescribeGene` on that instance until the next deploy. With a new load per call, a fault that passes is gone
on the next call. The sandbox's retry helper reissues a call that ended `UNAVAILABLE`, so the agent's code usually sees
no failure at all. A fault that does not pass costs one load per call: each call waits as long as the load takes to
fail, and at most one load runs at a time, because callers share it. `UNAVAILABLE` is one of the statuses that the alert
on server faults counts ([`alerts.py`](../../infra/themis_infra/alerts.py)), so a load that keeps failing pages a
maintainer.

The service does not tell a fault that passes from one that stays. A table that does not parse, or a score file that
does not match its manifest, ends the call `UNAVAILABLE` as a dropped connection does, although no later call clears it.
The obvious refinement gives such a fault a status that is not retried. It would need a list of the errors that can
pass, for each library that reads the bucket, and an error that the list places wrongly would turn a fault that passes
into a refusal that the caller does not retry. The cost of one status for both is small: the retry helper stops after a
fixed number of attempts, and the alert pages a maintainer either way.

#### What a first call costs

| Data                          | Loaded by the first                                                  | Load on dev          | Held in memory |
| ----------------------------- | -------------------------------------------------------------------- | -------------------- | -------------- |
| The four gene-disease tables  | `DescribeGene`                                                       | about 2 s            | about 390 MiB  |
| The RefSeq store's two tables | `Locate`, `GetStructureFromRelease` or a computed `PredictSpliceAi2` | 1.9 s (1.6 to 3.1 s) | about 150 MiB  |

Both loads fit the service's deadline for one RPC many times over
([below](#every-handler-is-bounded-and-the-bound-is-a-status)): that deadline is over a minute. The sandbox's own
default deadline for a call is longer than the service's, so a slow first call ends with the service's answer and not
with a timeout on the caller's side.

A computed `PredictSpliceAi2` has a shorter budget inside that deadline, and the steps before the model service's call
come out of it. Where such a call is the one that opens the store, the open takes about two of those seconds, and three
in the slowest open measured. The budget still does what it is sized for, which is to fit a start of the model service
after a full wait for a turn ([below](#every-handler-is-bounded-and-the-bound-is-a-status)): the slowest start measured
on dev left a margin several times as long as that open.

The web app calls two RPCs of this service. `literature` reads none of this data. The splice look-up page calls
`PredictSpliceAi2` ([`splice-lookup.md`](splice-lookup.md)), so a look-up of a variant that has to be computed can be
the call that opens the store.

A new instance has two vCPUs while it starts and for ten seconds after, and one from then on
([`cloud_run.py`](../../infra/themis_infra/cloud_run.py)). A load on the call that started the instance therefore
usually runs with two, which is the condition the figures in the table were measured under. A first call that comes
later has one vCPU, shared with whatever else the instance is answering.

Each of the two loads writes its duration to the log, and so do the start checks of the tables and of the release, so
the figures for the deployed service can be read from its log.

#### What the split gives up

A deploy does not prove that the data loads, so a fault in the content of the data shows on a first call and not at the
deploy.

One such fault is a gene-disease table that this revision's parsers reject, such as a table with a renamed column. The
weekly refresh job runs every fresh table through the same parsers before it writes the object, so the bucket holds a
rejected table only when the service's revision and the job's revision disagree about the format. The HGNC set is pinned
to one release, so the service can come to reject it only through a change of that pin.

The other is a store that passes its file checks and still does not open. The package that reads a store,
hgvs-weaver-data, opens it in one step: its constructor checks the files and then loads the tables, and it offers no way
to do only the first. So the service makes the file checks itself at start, with the package's manifest reader and the
storage client, and the package repeats them when it opens the store. What the package can find only by reading the
shards and the tables stays with the load. Examples are shards that hold a different number of records from the one the
manifest states, a key file without one of its four key tables, and an interval table on another assembly. Each can
happen only to a store whose files match their recorded checksums and are wrong all the same, which means a defect in
the builder that wrote it.

In both cases the first call for that data fails on every new instance, with the status above and a page. For the store,
that includes every splice prediction that has to be computed. With the loads at start, Cloud Run would have kept the
previous revision serving. Here a maintainer has to roll the revision back.

The score table's start check is thinner than the other two. The service reads the manifest and takes it that the files
listed there are in the bucket, because the copy tool wrote the manifest last. A file that was removed or replaced after
the copy shows at the first look-up on its chromosome, where the service holds the file to the columns that its code
expects and to the row count that the manifest states. That look-up ends with the status above.

A memory limit that is too small for the loads shows in the same place. The instance is killed during a first call, and
the deploy that set the limit succeeds.

The split also moves a wait. On each instance, the first caller of `DescribeGene` and the first caller that needs the
store wait about two seconds longer than the callers after them.

### The rpc surface

The nine interfaces expose fourteen RPCs ([`themis/services/evidence/`](../../themis/services/evidence/)):

| RPC                                  | Upstream(s)                                      | Feeds                                                                       |
| ------------------------------------ | ------------------------------------------------ | --------------------------------------------------------------------------- |
| `Variant.Normalize`                  | ClinGen Allele Registry + VariantValidator + VEP | routing consequence; the canonical join key                                 |
| `Variant.Locate`                     | weaver over the pinned RefSeq release + VEP      | many variants placed on one transcript, numeric coordinates and consequence |
| `Vep.Annotate`                       | Ensembl VEP REST                                 | consequence; `MIS_PRD`; a ClinVar/gnomAD snapshot                           |
| `Gnomad.DescribeVariant`             | gnomAD GraphQL                                   | `POP_FRQ` / `POP_HMZ` inputs; exon-relevance signals                        |
| `ClinVar.DescribeVariant`            | NCBI ClinVar                                     | the `*_INF` pathogenic arm; P/LP density; expert-panel consensus            |
| `ClinVar.SearchCodingSpan`           | VariantValidator + NCBI ClinVar                  | the `*_INF` candidate set at a codon or exon, every classification          |
| `GeneDisease.DescribeGene`           | ClinGen validity + dosage + GenCC                | a gene's validity curations and mechanism signals                           |
| `Transcript.GetStructure`            | VariantValidator                                 | exon membership; splice-site distances; per-exon skip frame                 |
| `Transcript.GetStructureFromRelease` | the pinned RefSeq release                        | the same exon table, from a release that never changes                      |
| `Transcript.AssessExonRelevance`     | GTEx + gnomAD + ClinVar + VariantValidator       | the exon axis of the matrix                                                 |
| `Splice.PredictSpliceAi2`            | Illumina's SpliceAI2 scores + the model service  | the `SPL_PRD` trichotomy                                                    |
| `Splice.PredictSkipOutcome`          | VariantValidator + NCBI Nucleotide               | the aberrant transcript: frame, PTC and NMD — the null vs coding fork       |
| `MaveDb.DescribeVariant`             | MaveDB (keyed via ClinGen Allele Registry)       | `*_FXN` from public MAVE assays                                             |
| `Cspec.ListSpecifications`           | ClinGen CSpec Registry                           | a VCEP's own criterion wording and thresholds                               |

Protos: [`variant`](../../schema/proto/themis/rpc/variant.proto), [`vep`](../../schema/proto/themis/rpc/vep.proto),
[`gnomad`](../../schema/proto/themis/rpc/gnomad.proto), [`clinvar`](../../schema/proto/themis/rpc/clinvar.proto),
[`gene_disease`](../../schema/proto/themis/rpc/gene_disease.proto),
[`transcript`](../../schema/proto/themis/rpc/transcript.proto), [`splice`](../../schema/proto/themis/rpc/splice.proto),
[`mavedb`](../../schema/proto/themis/rpc/mavedb.proto), [`cspec`](../../schema/proto/themis/rpc/cspec.proto).
Authentication follows the standard service pattern: the session token arrives as gRPC request metadata and never as a
message field ([`services.md`](services.md), [`security.md`](security.md)).

Three cross-surface properties shape how callers use these fourteen RPCs:

- **VEP acts as a consolidator.** One `Vep.Annotate` call returns molecular consequence, per-transcript HGVS, MANE
  flags, six of the seven SVCv4-calibrated missense predictors, and an inline ClinVar/gnomAD snapshot, so several
  evidence modules read from one RPC and no missense predictor is self-hosted. The seventh calibrated predictor is not
  served by the public Ensembl endpoint, which matters only if a future gene-specific policy commits to it. VEP also
  returns Ensembl's precomputed scores of the first SpliceAI model. They are context only, because `SPL_PRD` reads
  SpliceAI2, whose scores are on another scale
  ([below](#goal-does-the-variant-disrupt-splicing-and-what-does-the-product-become)).
- **`Variant.Normalize` is the spine, and it accepts RefSeq accessions only.** VariantValidator serves RefSeq accessions
  and rejects Ensembl accessions, which is also why the exon-table and splice-outcome RPCs take RefSeq coding
  accessions. Accepting other identifier forms a caller may hold (VCF locus, gnomAD ID, rsID, CAID, protein HGVS) is
  deferred: each requires a different Allele Registry endpoint, a VCF locus also requires a chromosome-accession table,
  and protein HGVS has no Allele Registry route. Adding those input forms belongs in `Variant.Normalize` with its own
  provenance rather than in per-RPC format sniffers.
- **Each RPC's accepted identifier form matches its source's native key.** The frequency and SpliceAI2 RPCs take a
  positional ID (`14-23424860-G-A`); the normalisation, ClinVar, and VEP RPCs take HGVS. Every rejected form has an
  explicit reason in its contract so the caller gets an actionable error message.

### Goal: place the variant, and route it to a decision tree

Before any evidence is scored, every retrieval must refer to the exact same allele. SVCv4 selects a workflow by
molecular consequence, while each downstream source keys variants differently: a positional ID at gnomAD and in the
SpliceAI2 scores, transcript HGVS at ClinVar and VEP, an HGNC ID at `gene_disease`, and a ClinGen allele ID at MaveDB.

**RPCs.** `Variant.Normalize` is the spine ([the rpc surface](#the-rpc-surface)); `Vep.Annotate` supplies the routing
consequence; `Transcript.GetStructure` places the allele inside its transcript (exon membership, splice-site distances,
and each exon's skip frame).

**What the upstreams give, and what has to be remapped.** The ClinGen Allele Registry canonicalises the allele and holds
its crosswalks; VariantValidator validates the HGVS, projects it onto MANE Select, and yields VCF loci on GRCh37 and
GRCh38; VEP states the molecular consequence. Because none of the three returns the join keys in the exact form
downstream RPCs require, `Variant.Normalize` derives them:

- the canonical allele ID (`CA*`) is parsed out of the Allele Registry URL;
- the positional IDs are assembled from VariantValidator's VCF components;
- transcript projections from both sources are deduplicated on the unversioned accession and stamped per element with
  which source stated them; and
- the consequence term is mapped onto the routing enum that selects the SVCv4 workflow.

`Variant.Normalize` also surfaces the Allele Registry's **ClinVar crosswalk as a typed message** (variation ID, RCV
accessions, ClinVar allele ID, and preferred name) because `ClinVar.DescribeVariant` fetches the variant's record by
that VCV accession, and an empty crosswalk on a resolved allele is how a run establishes that the allele is novel
([below](#goal-what-else-has-been-classified-at-this-codon-this-exon-and-across-the-gene)).

**Worked example.** Instructing an agent to "take the first MANE Select transcript" from the Allele Registry response
fails: the registry lists a MANE pair once per accession namespace and flags both, with the Ensembl `ENST` entry first.
Selecting by flag and position yields an `ENST` accession, which the exon-table, exon-relevance, and splice-outcome RPCs
all reject. Stamping the namespace on each projection lets the caller filter by both MANE flag and `RefSeq` namespace.

**Caveats.** The projection list on `Variant.Normalize` covers only transcripts that *this allele* overlaps; transcripts
the allele does not touch are absent, making it the wrong denominator for exon inclusion across the gene
([`Transcript.AssessExonRelevance`](#goal-how-relevant-is-the-exon-the-variant-lands-in) owns the gene-wide transcript
inventory). When a variant arrives pre-annotated by the standard pipeline ([`../PRODUCT.md`](../PRODUCT.md) §6), a
caller can pass those keys straight to the fact RPCs without calling `Variant.Normalize` first.

### Goal: is the variant too common for the disease?

`POP_FRQ` and `POP_HMZ` compare the variant's population frequency against a disease-specific threshold (the DAFT), so
this goal requires an allele frequency, the quality verdict behind it, and homozygote counts — and it requires database
absence to be a usable finding, since absence from gnomAD is the rarity input.

**RPCs.** `Gnomad.DescribeVariant`, taking the positional ID produced by `Variant.Normalize`.

**What the upstream gives, and what has to be remapped.** gnomAD's GraphQL API serves per-dataset (`exome`, `genome`)
and `joint` frequency blocks, filtering allele frequencies (`faf95`) maximised over genetic-ancestry groups, homozygote
counts, per-dataset variant-QC verdicts, caveat flags, and coverage and constraint context. The service passes the
frequency payload through largely intact for `themis.svcv4` to read at `frequency.faf_from_gnomad` and
`homozygotes_from_gnomad` (while `Transcript.AssessExonRelevance` consumes the constraint and coverage tracks). What the
service adds is three boundary checks: holding the variant ID to the stricter of the spellings its consumers accept,
checking the requested dataset against the releases the RPC serves, and stamping every release the answer rests on.
Which frequency figure `POP_FRQ` is scored against, and what disqualifies one, is defined in
[`svcv4-interpretations.md`](svcv4-interpretations.md#frequency-which-figure-and-what-disqualifies-one); the RPC returns
both the `joint` figure and each dataset's QC verdict so `themis.svcv4` has both inputs.

**Worked example.** gnomAD answers a variant ID it cannot parse with **HTTP 200 carrying a null variant**, identical to
a genuine absence. Without an input shape precondition, a mistyped ID such as `17-4932566-A-T` is scored as "absent from
gnomAD" — manufacturing benign/pathogenic rarity evidence from a typo and never retrying because absence is a settled
answer ([see failure-mode rules](#where-absence-is-scored-a-precondition-is-required-not-optional)).

**Caveats.** A `NOT_FOUND` response from `Gnomad.DescribeVariant` carries no coverage distinction: "not observed at a
well-covered position" and "position not covered" return the same status, even though rarity evidence depends on the
difference ([Open questions](#open-questions)). In addition, gnomAD's rate limit is enforced per IP address. The
evidence service's calls leave from an address pool that Google shares among Cloud Run workloads
([`security.md`](security.md#calls-to-public-hosts)), so concurrent sessions can share the budget with each other and
with other callers on the same address.

**Moving off the upstream.** A local gnomAD mirror is the at-scale form of this RPC; the triggers that flip it are in
[Alternatives considered](#scale-and-framework-encoding).

### Goal: what does a calibrated predictor say about the substitution?

The `*_PRD` codes score one calibrated predictor's output for the substitution against that predictor's published
thresholds in SM6. The engineering problem is obtaining *exactly one* score from the predictor that policy selected in
advance for the gene, without exposing the remaining predictors as a menu to cherry-pick from.

**RPCs.** `Vep.Annotate`, the same call that supplies the routing consequence
([above](#goal-place-the-variant-and-route-it-to-a-decision-tree)).

**What the upstream gives, and what has to be remapped.** One VEP call carries per-transcript HGVS, exon numbers, MANE
flags, calibrated missense predictors, and a colocated ClinVar/gnomAD snapshot — provided the request explicitly enables
those flags on every call. Predictor scores arrive in two different wire formats: some are first-class VEP fields, while
others come through VEP's dbNSFP plugin as per-transcript dot-separated strings that the service resolves to a single
float per transcript (raising an error if a string names multiple conflicting values for the same transcript). The RPC
also pins GRCh38, because MANE and AlphaMissense are GRCh38-only, and rejects references that omit an assembly rather
than assuming the build.

Which predictor governs a given gene is frozen per-gene policy shipped as versioned data inside `themis.svcv4` and read
before the call
([`svcv4-interpretations.md`](svcv4-interpretations.md#in-silico-prediction-one-predictor-chosen-in-advance)).
`Vep.Annotate` serves any predictor on its allowlist, while **`themis.svcv4` enforces the single-predictor guarantee**:
its score-to-bin function scores only the predictor named by the gene's policy, reports the policy entry that selected
it, and raises on a missing or malformed gene ID. If a caller requests a second predictor on `Vep.Annotate`, its score
is returned alongside the first only as data for evaluating a future policy revision.

**Worked example.** Ensembl VEP silently ignores any request flag it does not recognise: asking for `BayesDel` under a
misspelled flag returns HTTP 200 with the score omitted, indistinguishable from the variant having no score. The RPC
therefore validates requested predictor names against a closed allowlist and rejects unknown names with
`INVALID_ARGUMENT`.

The same silent-omission hazard motivates returning each score as a typed `PredictorScore` message rather than passing
through VEP's raw JSON keys. VEP's request flag and response key spellings differ across plugins: requesting the dbNSFP
column `BayesDel_noAF_score` returns a field named `bayesdel_noaf_score`, whereas AlphaMissense returns a nested object
at `alphamissense.am_pathogenicity`. A caller looking up the request's spelling on a real response would find nothing
and report `MIS_PRD` as undetermined, while unit tests against a hand-written mock sharing the wrong key would pass. To
lock the mapping to reality, `Vep.Annotate` normalises every score onto the request's canonical predictor name and tests
that parser against a live-recorded VEP fixture checked in at
[`vep.json`](../../themis/services/evidence/upstreams/tests/fixtures/vep.json).

Attaching scores to a typed element per annotated transcript also separates two distinct absences: a transcript entry
with no `scores` element for a requested predictor means VEP had no score for it on that transcript, whereas a
transcript missing from `transcripts` altogether means VEP did not annotate that transcript. For
`NM_001042492.3:c.3496G>C` with `BayesDel` and `AlphaMissense` requested, VEP returns the MANE Select transcript as:

```json
{
  "transcript_id": "ENST00000358273.9",
  "mane_select": "NM_001042492.3",
  "bayesdel_noaf_score": 0.0531436,
  "alphamissense": {"am_class": "likely_pathogenic", "am_pathogenicity": 0.9467}
}
```

and `Vep.Annotate` remaps it to:

```textproto
transcripts {
  transcript_id: "ENST00000358273.9"
  mane_select: "NM_001042492.3"
  scores { predictor: "BayesDel" score: 0.0531436 }
  scores { predictor: "AlphaMissense" score: 0.9467 }
}
```

Because VEP annotates Ensembl transcripts only, each element carries its `mane_select` RefSeq partner so a caller
holding the MANE Select `NM_*` accession can locate its transcript. `Vep.Annotate` requests versioned transcript IDs
from VEP, and `themis.svcv4` matches an unversioned accession by base while requiring an exact version match when the
caller supplies a versioned accession, because a different version is a different transcript model.

**Caveats and moving off the upstream.** EMBL-EBI has shipped the final release of the public Ensembl REST endpoint,
freezing its Ensembl release, transcript set, MANE version, and dbNSFP branch. Responses remain reproducible and carry
their exact release stamps in `Provenance`, but annotations gradually drift from newer releases. When MANE updates a
gene to a newer RefSeq transcript version than the frozen VEP endpoint knows, `themis.svcv4`'s exact-version check
refuses to read the score off the older transcript model and reports the version VEP holds so the analyst can decide
whether to score against the older version explicitly. The long-term replacement for the frozen endpoint is a
self-hosted `ensembl-vep` deployment ([Alternatives considered](#scale-and-framework-encoding)).

#### Predictor data licensing binds on one trigger

Ensembl's public REST API serves the **commercial branch of dbNSFP** and passes licensing responsibility through to the
caller: dbNSFP is free for academic and non-profit research use and requires an annual commercial licence for use within
a for-profit organisation or in a monetised product. BayesDel itself states no licence beyond a citation request.

Our current evaluation use is academic / non-profit research, which the grant covers, and the service queries the public
API per variant without vendoring or redistributing dbNSFP data. **The trigger that requires licensing action is
commercialising or monetising the product**, at which point dbNSFP, REVEL, and ClinPred must be cleared or replaced
(Ensembl documents REVEL and ClinPred as non-commercial-use only; both return from the same VEP call, and only the
frozen per-gene policy currently keeps non-commercial predictors out of scored responses).

The policy's default predictor, AlphaMissense, is a first-class VEP field, so a request for the default names no dbNSFP
column. The service asks VEP for dbNSFP data only when a caller requests one of the predictors that the plugin serves,
which a per-gene policy entry selecting BayesDel would do.

### Goal: does the variant disrupt splicing, and what does the product become?

Every variant workflow checks for a splice effect, and the check has two parts. The first is *whether* the variant
creates or removes a splice site, which a splice predictor answers. The second is *what the transcript becomes* if an
exon is skipped: the fork between the null path (a premature termination codon and NMD) and the coding path (an in-frame
deletion), which no predictor computes.

**RPCs.** `Splice.PredictSpliceAi2` for the prediction and `Splice.PredictSkipOutcome` for the skipped-exon product
(`Transcript.GetStructure` supplies the exon table). The agent calls both. The web tier calls `PredictSpliceAi2` as
well, for the curators' splice look-up page ([`splice-lookup.md`](splice-lookup.md)), and gets the answer the agent
gets.

#### SpliceAI2 is the one splice predictor

SpliceAI2 is Illumina's successor to the SpliceAI model. For one variant on one strand it reads a long stretch of
sequence around the variant and predicts how strongly each position near the variant is used as a splice donor or
acceptor, once with the reference allele and once with the alternate allele. From the two predictions it reports four
effects: donor gain, donor loss, acceptor gain and acceptor loss. Each effect names the position where usage changes
most. It has a *delta score* between 0 and 1, the *distance* of that position from the variant, and a *reference score*
and an *alternate score*, which are the site's predicted usage with each allele. Illumina's files also state a *summary
score* for a variant, which is the largest of its four delta scores.

The scores are on another scale than those of the first SpliceAI model. Illumina equates SpliceAI scores of 0.2, 0.5 and
0.8 with SpliceAI2 scores of 0.1, 0.25 and 0.5, so a threshold written for one model cannot be applied to the other. The
thresholds that bin a SpliceAI2 score into the `SPL_PRD` trichotomy are in
[`svcv4-interpretations.md`](svcv4-interpretations.md#splice-prediction-spliceai2-under-interim-thresholds), together
with the rule that Themis scores splicing with this one predictor and consults no second.

A score belongs to a strand, because the model reads the sequence in the direction of transcription. It does not belong
to a transcript. An answer therefore has one entry per strand, and each entry lists the genes that lie on that strand at
the variant's position, by HGNC symbol, HGNC id and Ensembl gene id. A name is empty where the gene's source has none.
Where a gene on the plus strand overlaps a gene on the minus strand, the answer has two entries with different scores.

#### Two tiers behind one method

The obvious way to serve a predictor is the way the other sources are served: wrap a public service that answers for one
variant. No such service exists for SpliceAI2. Illumina publishes the model and a set of precomputed scores. The set
covers every substitution of one base inside the intervals of 20,083 protein-coding genes, on the gene's strand, and a
set of insertions and deletions. Everything else has no published score: a substitution outside every interval, an
insertion or deletion that Illumina did not compute, a substitution of several bases.

The next obvious answer is to run the model for every request, which gives one code path and one kind of answer. It
loses on cost. The model needs a GPU instance that is billed for as long as it is up and that has to start again after
an idle spell, whereas a variant of the precomputed set is answered by reading a few rows. A precomputed score is also
Illumina's own published number, which an answer can cite by release, whereas a computed score rests on Themis's run of
the model.

Illumina's set also has no file at all for some chromosomes: no insertions and deletions for chrY, and nothing for the
mitochondrial chromosome. A variant of a kind that has no file for its chromosome is computed like any other variant
that the set lacks.

So `Splice.PredictSpliceAi2` answers from two tiers. Tier one is a table of Illumina's precomputed scores, mirrored into
the resources bucket ([`reference-data.md`](reference-data.md#the-spliceai2-score-table-is-built-outside-themis)). Tier
two is the SpliceAI2 model service, which computes a score for whatever tier one does not hold. One method covers both,
so a caller asks one question, and the answer says which tier gave it. The model service runs in Singapore.
[`security.md`](security.md#the-paths-of-a-splice-score) draws the paths of both tiers and shows on which side of the
Australian border each end lies.

```
PredictSpliceAi2(variant)
  │
    ├─ 1. the id's shape, the alleles' length ───────────────────── INVALID_ARGUMENT
  ├─ 2. a chrY position in a pseudoautosomal region ───────────── FAILED_PRECONDITION
  │     the reference allele against the genome ───────────────── INVALID_ARGUMENT
  ├─ 3. tier one, the table
  │       a substitution of one base, inside a gene interval
  │           a row       → precomputed: the row's sites
  │           no row      → precomputed: all four effects below 0.05
  │       an insertion or deletion that has a row
  │                       → precomputed: the row's sites
  └─ 4. tier two, the model service: every other variant
          the model's reference lacks the reference allele ────── FAILED_PRECONDITION
          the window runs off the chromosome ──────────────────── NOT_FOUND
          no turn or no answer in time ────────────────────────── UNAVAILABLE
          otherwise       → computed: three sites for every effect
```

The table below follows five requests through those steps. The positions and scores are invented. In it, a gene on the
plus strand covers position 5,000,100 of chromosome 7, and no gene of any kind lies at position 9,000,000.

| Request            | What the table holds                                                    | Answer                                                                              |
| ------------------ | ----------------------------------------------------------------------- | ----------------------------------------------------------------------------------- |
| `7-5000100-G-A`    | A row on the plus strand: donor loss 0.62 and 0.07, three effects empty | Precomputed. Two donor-loss sites, each with its distance; three effects below 0.05 |
| `7-5000100-G-C`    | No row, at a position inside the gene's interval                        | Precomputed. All four effects below 0.05                                            |
| `7-5000100-GTT-G`  | A row whose effects are all empty                                       | Precomputed. All four effects below 0.05                                            |
| `7-5000100-GTTA-G` | No row                                                                  | Computed, on the plus strand, with three sites for each effect                      |
| `7-9000000-G-A`    | No row, and the position lies in no gene interval                       | Computed, on both strands, with three sites for each effect                         |

#### Three kinds of answer

An effect in an answer is one of three things, and each supports a different conclusion.

| Kind       | Where it comes from                                               | What the effect carries                                                                          |
| ---------- | ----------------------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| Scores     | The table holds them                                              | One to three sites, each with a delta score of 0.05 or more, with the two decimals of the file   |
| Below 0.05 | Illumina scored the variant, and the table keeps no number so low | No site: no number, no distance, no reference or alternate score                                 |
| Computed   | The model service ran                                             | Three sites, each number to two decimals whatever its size, so a computed 0.02 is stated as 0.02 |

"Below 0.05" is a statement about Illumina's published scores, so it must never appear on a computed answer. The obvious
response shape would allow it: one message per effect with an optional number, and a field that says which tier
answered. A code path could then set "computed" beside an effect without a number, for instance after a model call that
returned less than expected. A reader would take the missing number for a score under the cut, bin it as unlikely, and
score negative `SPL_PRD` points from a fault.

The response type keeps the two apart. An answer is one of two messages, and only the precomputed message has a cutoff.
In it, each effect is the list of its sites at or above the cutoff, and an empty list is the statement "below the cut".
In the computed message, each effect is the list of the model's three sites, and nothing in the message can say "below
the cut" ([`../style/general.md`](../style/general.md#make-the-invalid-state-unrepresentable)). A computed effect
without a site is therefore a malformed answer and never a low score. The model service's contract fixes three sites for
an effect, and the two readers of an answer, the SVCv4 library and the look-up page, fail on a computed effect that
lists fewer or more. The messages are in [`splice.proto`](../../schema/proto/themis/rpc/splice.proto).

#### Up to three sites for an effect

A variant often moves more than one site of the same kind. It weakens an exon's acceptor and uncovers a cryptic one a
few bases away, or it changes both ends of an exon. A curator reads such secondary sites off the panels of SpliceAI 1
and Pangolin, which show every changed position, and an answer with one site for an effect would hide them. One run of
the model scores every position of its window, and Illumina's files keep the three strongest sites of each effect. So an
effect in an answer is a list of at most three sites, the strongest first. The table tier passes on what the files hold,
and the model service picks its three as Illumina's code does ([below](#tier-two-computes-what-the-table-lacks)).

The alternative is the whole profile, a score for each of the window's 65,536 positions, as Broad's services return it
for SpliceAI 1. It would need the model for every request, because the files hold no profile. The measurement below says
how little it would add. It was taken on slices of chromosome 21 of Illumina's files, among the variants with a summary
score of 0.05 or more, and each line gives the share of them in which some effect has such a site.

| Some effect has               | Single-base changes | Insertions and deletions |
| ----------------------------- | ------------------- | ------------------------ |
| a second site of 0.05 or more | 16.5%               | 14.7%                    |
| a third site of 0.05 or more  | 5.0%                | 2.6%                     |
| a third site of 0.1 or more   | 1.1%                | 0.27%                    |
| a third site of 0.2 or more   | 0.08%               | 0.04%                    |

The first line is what one site for an effect would hide: a second site in about one scored variant in six. The other
lines bound what three sites still hide, because a fourth site of a given size can only exist where the third reaches
that size. A fourth site of 0.1 or more is possible in about one such variant in a hundred, and one of 0.2 or more in
fewer than one in a thousand.

The provenance follows the tier, and every source of an answer states when it was read. A precomputed answer names
Illumina's release, the gene set that Illumina scored, the HGNC release that the gene names are from, and the prefix of
the pinned copy, with the time at which the service read that copy. The copy holds the same at any time, so the time
says when and not which. A computed answer has two sources. One is the model service, with the model's release, the
digest of each checkpoint and the reference file that the sequence was read from. The other is the pinned RefSeq
release, from which the genes on each strand come.

Every answer also states SpliceAI2's release in a field of its own, `spliceai2_release`: the release of Illumina's
scores for a precomputed answer, and the release of the model for a computed one. A provenance entry is text for a
person or an agent to read and has no fixed form, so a reader that prints the release, such as the look-up page, takes
it from the field.

#### Preconditions run before either tier

In the table, a missing row is an answer. For a substitution inside a gene interval, no row means that all four effects
are below 0.05, which the library bins as an unlikely splice effect, and that bin scores negative `SPL_PRD` points. So a
request that states the wrong reference base must not reach the table. Take `7-5000100-C-A` at a position where the
genome has `G`. No row has that reference base, so an unchecked lookup would answer "below 0.05" for a variant that does
not exist. This is the hazard of the gnomAD lookup in another form
([below](#where-absence-is-scored-a-precondition-is-required-not-optional)): a typo is scored as evidence.

A shape check cannot catch it, because the id is well formed. The evidence service therefore compares the request's
reference allele with the genome it holds, NCBI's GRCh38 ([`reference-data.md`](reference-data.md) §"Who reads it"),
before it consults either tier. A mismatch ends the call with `INVALID_ARGUMENT`. The model service checks the reference
allele again in tier two, against the sequence that it reads itself ([below](#tier-two-computes-what-the-table-lacks)).
That second check cannot stand in for this one, because a request that the table answers never reaches the model
service.

The shape check runs before that one, and so does a check on chrY. For the shape, a request names one GRCh38 variant as
`chrom-pos-ref-alt`. Its alleles hold the four bases only, each has a maximum length, and the two differ. The cap bounds
the work of one call, because a computed answer reads a window of fixed length plus the deleted bases. A request that
fails the shape check ends with `INVALID_ARGUMENT`.

The check on chrY concerns its pseudoautosomal regions, which are copies of two regions of chrX. The reference that a
family's reads are aligned to masks them on chrY, so a variant caller places every call there on chrX. A request for a
chrY position inside them is therefore a chrX variant under another name. Without a precondition the two tiers would
treat it differently. Illumina's files have rows there, so the table would answer, whereas the model service reads the
masked reference and has no bases to compute from. The evidence service ends such a call with `FAILED_PRECONDITION`, and
the message states the same position on chrX. This check reads the position alone, so it runs before the reference
allele is compared: a request there gets the same answer whatever alleles it states.

The method compares the alleles as the caller wrote them and does not normalise them. The table writes an insertion or
deletion in VCF form, anchored on the base before it and left-aligned. A request that writes the same change another way
matches no row and is computed. Its answer is still a SpliceAI2 score for that change, at the cost of a model call where
a table read would have served.

For an insertion or deletion, a missing row has no meaning of its own: Illumina did not compute the variant, and tier
two does. That is why the table keeps every insertion and deletion row, including those whose four scores all fall under
the cut ([`reference-data.md`](reference-data.md#the-spliceai2-score-table-is-built-outside-themis)).

#### Tier two computes what the table lacks

A request to the model service carries the variant and the strands to score, and nothing else. The model service reads
the sequence around the variant itself, by range, from Themis's mirror of the Broad Institute's hg38 reference in the
resources bucket. It checks the reference allele against what it read, puts the alternate allele into the window, runs
the model for both alleles and returns three sites for each of the four effects of each strand. They are the three
positions whose score the variant moves furthest in the effect's direction, as Illumina's code ranks them, with one
addition: Illumina's code leaves the order of positions that move equally open, and the service puts the one nearest the
variant first.

The obvious split has the evidence service send the window. It holds a genome already, and the model service would then
need no access to any data. It fails on what the caller would have to know. The window is 196,608 bases long, it grows
by the deleted length for a deletion, it is centred by the model's own rule, and it must not run off the chromosome.
Those rules belong to the model and can change with its next release. A caller that built the window would hold a second
copy of them, and the two services would have to change together. So the model service owns every windowing rule, and a
caller names a variant. The cost is one grant for a service that runs outside Australia, read access to the bucket of
reference data ([`security.md`](security.md#one-service-runs-outside-australia)), and a read of the bucket in Sydney
from Singapore for each computed score.

The model service reads another copy of the genome than the evidence service checks against. The evidence service holds
NCBI's GRCh38, and the model service reads the Broad Institute's hg38 file, which is the reference that a family's reads
are aligned to. The two files differ in the pseudoautosomal regions of chrY, which only the second masks. Whether they
differ anywhere else has not been checked. A request can therefore pass the evidence service's check and fail the model
service's, where the model's file masks the sequence or otherwise disagrees at the variant's position. The model
service's contract keeps its two input faults apart, a reference allele that does not match and a window that runs off
the chromosome, and the evidence service answers each with a status of its own. For the mismatch that is
`FAILED_PRECONDITION`. The request is well formed and its reference allele is what the assembly has, so
`INVALID_ARGUMENT` would blame the caller wrongly. The message says that the model's reference file does not hold the
allele there.

The evidence service decides the strands. Its request names each strand that has a gene of the pinned RefSeq release at
the position, counting current transcripts only, and both strands where no gene lies. The service therefore scores any
variant it is given, wherever it lies. The two tiers take their strands from different gene sets as a result. A
substitution inside one of Illumina's intervals is answered for the strands that Illumina scored, also where a RefSeq
gene outside Illumina's set lies on the other strand.

The model's numbers come back unrounded. The evidence service rounds them as Illumina's writer rounds the published
files: the 32-bit value to two decimals, a half to the even digit. A computed score then equals what a published row
would hold. Without that step a computed 0.0496 would bin as unlikely, where the published 0.05 for the same variant
bins as indeterminate. The delta score and the two usage scores are each rounded on their own, so the difference of the
two usage scores can be 0.01 away from the delta score.

One kind of request has no computed answer: a variant whose window runs off the end of its chromosome, for which the
model has no input of the length it takes. The model service reports that, and the evidence service ends the call with
`NOT_FOUND` and a message that gives the reason. The mitochondrial chromosome is shorter than the window and has no file
in the table, so every mitochondrial variant ends this way. `NOT_FOUND` here says that no score exists. It leaves
`SPL_PRD` undetermined and is never read as an unlikely effect.

A substitution of several bases is computed like any other variant and carries no mark of its own.

#### The bounds of an agent-callable method

An RPC that the agent may call needs a cap on the work of one call and pacing across calls
([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md#security-what-an-exposed-rpc-asserts)). A table read is cheap. The
computed path is what the bounds are for, since the model's GPU instance is billed for as long as it is up.

For one call, a request names one variant, the allele cap bounds its window, and the handler's deadline bounds its time.
Across calls, the model service runs at most one instance, which serves one request at a time. Each instance of the
evidence service also lets one computed call through at a time, and the others wait for their turn, for 20 seconds at
most. A call whose turn does not come, or whose answer does not arrive in the time a computed answer has
([below](#every-handler-is-bounded-and-the-bound-is-a-status)), ends with `UNAVAILABLE` and names the model service, and
the guest's retry helper retries that status. The most that a loop in a sandbox can cause is therefore one GPU instance
that stays busy.

The method's description states the cost as a fact: a computed answer takes seconds, and more when the model service has
to start first. It gives no instruction to use the method sparingly, because whether a score is worth the wait is the
agent's judgement ([`../PRODUCT.md`](../PRODUCT.md) §6). On dev a computed answer took under 2 seconds end to end while
the model service was running, and 17 seconds when the model service had to start for it.

#### The product of a skipped exon

`Splice.PredictSkipOutcome` composes VariantValidator's exon structure with the RefSeq transcript sequence from NCBI
Nucleotide (`efetch`): it excises the named exon's coding span from the transcript sequence and translates the spliced
product so any premature stop codon (PTC) is read directly off the sequence rather than assumed from the frame shift. It
returns the frame shift, the aberrant product class, the PTC coordinate, and the 50-nt NMD determination computed over
the aberrant transcript's own exon junctions. Its contract states its scope explicitly: it computes the consequence *if*
the exon is skipped, not whether skipping occurs, and does not model intron retention.

#### Caveats

- The answer for a variant in a gene can also hold the entry of a gene on the other strand. `themis.svcv4` reads the
  entry for the strand of the gene under classification and fails when the answer has none, so an antisense gene never
  sets the tier.
- An effect lists at most three sites. Neither tier returns a score for every position of the window, so an effect with
  three sites can have a fourth, which is no stronger than the third.
- Two sites of one effect can have the same distance. The model scores each inserted base as a position of its own, and
  an answer counts an inserted base as the last base of the reference allele.
- SpliceAI2 scores every position within about 32,000 bases of the variant, and an effect's sites are the strongest
  among them, so a site can lie far from the variant. No caller chooses a smaller window. The answer carries each site's
  distance, and whether a distant site bears on the variant is the analyst's call.
- The table holds one release: 2.0 of Illumina's precomputed scores, on GRCh38, with gene intervals from GENCODE v48.
  The method serves no GRCh37 variant.

### Goal: what else has been classified at this codon, this exon and across the gene?

ClinVar classifications feed three distinct SVCv4 steps: the `*_INF` codes score other classified variants at the same
codon or exon (SM19), SM18's exon-relevance signal reads the gene's pathogenic-variant density, and SM3's fourth DAFT
rung reads the highest-frequency known pathogenic variant in the gene. A single ClinVar query cannot serve all three.

**RPCs.** `ClinVar.DescribeVariant` returns the queried allele's own VCV record plus the **gene's pathogenic pool**;
`ClinVar.SearchCodingSpan` returns **every** classification (including Benign, Likely Benign, and VUS) within a coding
base span. (`Transcript.AssessExonRelevance` counts its own density pool at a fixed review-status floor; see
[below](#goal-how-relevant-is-the-exon-the-variant-lands-in).)

**Why two RPCs are required.** The gene-wide pool on `DescribeVariant` is restricted to pathogenic and likely pathogenic
records by its search term, which fits the pathogenic arm of `*_INF`, SM18's P/LP density, and the DAFT. However, every
`*_INF` rule in SM19 also checks for benign, likely benign, or VUS variants at the same codon or exon. Reading that
second check off a P/LP-only gene pool silently misses benign and VUS neighbours: in our evaluation corpus, doing so
went wrong on **four of seven cases**, including one run that reported an `*_INF` code as not-determined after checking
only the pathogenic pool. Conversely, fetching all classifications across an entire gene is both unnecessary (no SVCv4
rule asks for gene-wide benign/VUS records) and unfetchable on large genes where truncation would cut off the pool
before reaching the target codon. `ClinVar.SearchCodingSpan` therefore scopes its all-classification query to the
specific codon or exon coding span that SM19 keys on.

**What the upstream gives, and what has to be remapped.** NCBI's E-utilities expose text search (`esearch`), bulk
summaries (`esummary`), and full XML record fetch (`efetch`). Four remapping steps sit on top of those endpoints:

- resolving ClinVar's review-status *phrase* to its 0–4 gold-star count;
- parsing each record's HGVS title into coding base coordinates (`c.`), so placing records against an exon table is
  coordinate arithmetic rather than regex matching over display strings;
- constructing the pool's query as an Entrez *property* term rather than a field term; and
- returning the census bounding the pool as typed state on the response.

Constructing the search term as an Entrez property term is critical because Entrez does not reject unknown field tags: a
pathogenic-significance filter written as an Entrez field tag is silently reinterpreted as a free-text query, matching
1,452 records on one test gene (of which a sampled page was 60% *Uncertain significance*) where the valid property term
matched 465 records. The service therefore issues the verified property term, echoes it verbatim in the response census,
and re-checks every returned record's classification term by term after retrieval. Which ClinVar classification strings
count as a pathogenic assertion — and why the DAFT filters the same pool through a narrower gate — is documented in
[`svcv4-interpretations.md`](svcv4-interpretations.md#which-clinvar-classifications-count-as-a-pathogenic-assertion).

**A bounded pool is typed, not caveated in prose.** Because a well-studied gene can carry thousands of P/LP records, the
pool returned by a single call may be a prefix and its count a lower bound. The response therefore carries a typed
census (`search_term`, `total_count`, `fetched_count`, and whether the list is truncated) so the caller can branch on
truncation and verify the exact six-token membership disjunction and star floor that defined the pool. Raw `esummary`
payloads (~2.3 kB per record) are omitted in favour of typed fields on each record message.

**Records whose coordinates cannot be placed are listed in `unparsed`, never dropped.** Copy-number records,
uncertain-breakpoint titles, and **short-form repeat notation** (`c.571ATG[1]`, whose base extent cannot be derived from
the title string without the reference sequence) carry no parseable coding span. Every such record is returned in the
response's `unparsed` list rather than dropped, because silently dropping an unplaced record understates the pathogenic
count of the exon it belongs to.

**Disagreement on the gene symbol fails the RPC.** An empty span census and a gene symbol that ClinVar does not index
produce the exact same empty `esearch` result, and an empty span census is a scored negative finding for `*_INF`. When
the annotation sources disagree on the gene symbol, `ClinVar.SearchCodingSpan` fails with `FAILED_PRECONDITION` so an
internal symbol mismatch is never scored as absence of informative variants.

**The queried allele's own record is fetched by identity, not by HGVS string.** ClinVar indexes an allele only under the
text expressions its submitters and curated expression list happen to carry, which often omit the caller's transcript
version: for example, `HOXA13` `NM_000522.5:c.396_398del` is a one-star record classified by two laboratories, yet a
ClinVar search for that exact `.5` string matches nothing because ClinVar indexes the allele under `.4` and under a
repeat-notation title. A string search miss read as "novel allele" would make a false scored claim about an allele two
laboratories have already classified.

Instead, `Variant.Normalize` returns the ClinGen Allele Registry's ClinVar crosswalk (variation ID, RCV accessions,
ClinVar allele ID, and preferred name), and `ClinVar.DescribeVariant` takes the `VCV*` accession from that crosswalk and
fetches the record directly:

- **An empty crosswalk on a resolved allele is the novel-allele finding**: the Allele Registry resolved the canonical
  allele and links it to no ClinVar variation.
- **A VCV accession named by the registry that ClinVar will not serve fails the RPC**: two upstreams disagree about
  whether a record exists, so `ClinVar.DescribeVariant` raises `FAILED_PRECONDITION` rather than returning an absence.

> **The novelty finding is bounded by the crosswalk's release.** Because the Allele Registry's crosswalk trails
> ClinVar's own releases slightly, a variant classified after the last crosswalk ingest reads as novel until the next
> sync. On a 30-record `MYH7` P/LP sample, 1 of 26 precise alleles sat inside that window (`VCV004884318`, `MYH7`
> `c.1543A>G`, single submitter, evaluated 2026-08-04, had a registered allele with no ClinVar link two weeks later). A
> novel-allele finding therefore means "no ClinVar variation as of the crosswalk release named in `Provenance`," a
> window that closes once the dump-backed index below replaces the live query API.

When the VCV record is returned, `ClinVar.DescribeVariant` includes the review-status *phrase* alongside the gold-star
count, because an expert-panel classification is adopted based on which panel reviewed it rather than on the star count
alone
([`svcv4-interpretations.md`](svcv4-interpretations.md#which-clinvar-classifications-count-as-a-pathogenic-assertion)).

**Moving off the upstream to a dump-backed index.** Querying a bulk dataset through a rate-limited text-search API is
the single root cause behind pool truncation, search-term fragility, missing per-submission detail on pool records (bulk
`esummary` carries none), unplaceable repeat-notation titles, and E-utilities rate limits. Ingesting ClinVar's **weekly
VCV release** and keying it on canonical SPDI resolves all five issues at once: the pool becomes a local index query,
the membership gate becomes a predicate rather than a search string, per-submission detail is available for every record
in the pool, repeat-notation titles are normalized against the reference sequence at ingest time, and the allele-to-VCV
mapping is refreshed on our own schedule. The trade-off is operating the weekly ingest and bounding freshness by the
last ingest timestamp in `Provenance`. Living with the query API is what is implemented now; the triggers that pull the
dump ingest forward are per-IP E-utilities rate limits binding at multi-session scale, an `*_INF` completeness
requirement that a bounded span search cannot meet, a need for pool-wide submission detail, or novelty findings going
stale often enough on recently classified variants to matter.

### Goal: is the gene-disease relationship valid, and by what mechanism?

Two of SVCv4's structural controls come from the gene and disease rather than the variant: the curated **validity**
level of the MDE caps the pathogenicity class and gates the mechanism multiplier (SM21), and the **mechanism** level
scales positive predictive points (SM18). Both are defined per MDE — gene × disease × mode of inheritance — and never
per gene, which shapes `GeneDisease.DescribeGene`.

**RPCs.** `GeneDisease.DescribeGene`.

**What the upstreams give, and what has to be remapped.** Unlike the variant-level goals, gene-disease validity has no
per-variant API to wrap. Its three sources are gene-level datasets: ClinGen gene-validity, ClinGen dosage sensitivity
and GenCC submissions. So the interface loads all three from a GCS bucket into memory, on its first call
([above](#reference-data-is-checked-at-start-and-loaded-by-the-first-call-that-needs-it)), and answers every lookup as
an in-memory join. **Every table is keyed by HGNC ID**, which remains stable across gene symbol retirements and
reassignments; the request takes the HGNC ID alone and carries no symbol field that could drift from it. (ClinVar
remains symbol-keyed because its upstream API searches by symbol.)

An HGNC ID is opaque, so a caller that sends the wrong one would read another gene's records as its own. The response
therefore names the gene, and the interface loads a fourth object with the three tables to do it: the HGNC complete set,
read from the reference mirror at a pinned release. The symbol returned is the one HGNC approves for the ID, and the
caller compares it with the symbol of the gene it meant.

Comparing against the approved symbol alone would mislead for a gene that HGNC has renamed. HGNC approves `IFT54` for
`HGNC:17861`, while ClinGen still records that gene as `TRAF3IP1`, and a caller's own symbol can come from an annotation
source that lags the rename in the same way. A caller that took the mismatch for a wrong ID would discard records that
belong to its gene. The response therefore also lists the gene's previous symbols, read from the same release of the
set. If the caller's symbol equals `gene_symbol` or is among `previous_symbols`, the request named the gene the caller
meant; any other symbol does not confirm that, because it names another gene today, has named more than one gene, or was
never approved for this one.

The list holds only the previous symbols that name no other gene in the set, because HGNC has moved symbols between
genes. `HGNC:363` is `AK4` today and was `AK3` before, and `AK3` is now the approved symbol of `HGNC:17376`. A caller
that means today's `AK3` and sends `HGNC:363` by mistake would otherwise find its symbol among the previous ones and
read the records of `AK4` as its own. The set also lists `AK3L1` as a previous symbol of both genes, so that symbol
would confirm either ID. So when the interface loads the set, it drops every previous symbol that the set approves for a
gene today, and it drops a previous symbol that the set lists for two or more genes from each of them. A caller whose
source still writes `AK3` or `AK3L1` for `HGNC:363` then gets no confirmation, and cannot settle from the symbol alone
which gene its source meant. HGNC's alias symbols are not among them either, because HGNC never approved an alias for
the gene and many aliases belong to several genes (`ASP` is an alias of seven).

A reader who wants to recognise the gene rather than confirm an ID has a different need: the name `IFT54` alone does not
say what the gene is, and a paper from before the rename calls it `TRAF3IP1`. So where the pinned set holds the ID, the
response also carries the set's record of the gene in `hgnc`: its approved name, every previous symbol as the set lists
it, its alias symbols, and its Ensembl and UniProt IDs, which name its pages elsewhere. These symbols are for a person
to read, never to confirm an ID: the list keeps the `AK3` that `HGNC:363` once carried, which the confirming list drops.

The three tables are refreshed weekly and the set is pinned to one release, so each side can hold an ID that the other
lacks. The answer depends on which of them hold the requested ID:

| Pinned HGNC release | Curation tables       | Answer                                                                   |
| ------------------- | --------------------- | ------------------------------------------------------------------------ |
| Holds the ID        | At least one holds it | The gene's records, under its approved symbol, with its previous symbols |
| Holds the ID        | None holds it         | A gene that no table curates, under its approved symbol                  |
| Lacks the ID        | At least one holds it | The gene's records, under the symbol the tables record, no previous ones |
| Lacks the ID        | None holds it         | `NOT_FOUND`                                                              |

An unknown ID is therefore one that the pinned release and the curation tables both lack. A real gene can still fall on
the two rows where the release lacks the ID. A gene that HGNC approved after the pinned release is answered from the
tables once one of them curates it, and until then it is answered as unknown, although HGNC knows it. A withdrawn ID is
the other case: the complete set lists approved genes only, so a withdrawn ID is absent from it, and the answer comes
from the tables for as long as they still carry the ID. Because `NOT_FOUND` can mean "not in this release" as well as
"no such gene", its status text states the pinned release, and a caller that holds a newer ID can tell the two apart.

The backend pins the release in its code, and the pin moves in a later merge than the mirror's manifest does, for the
reason the convert worker's reference builds do ([`infrastructure.md`](infrastructure.md#data-prod-starts-with)): a
service that reads a release before the reference build has mirrored it fails to start.

**Loading from a GCS bucket rather than downloading from upstreams keeps a scale-to-zero service viable.** Every new
instance loads the tables once, and GenCC's download endpoint caps near twenty requests a day, which that churn would
quickly exhaust. A weekly refresh Cloud Run Job is therefore the only process that touches those upstream hosts, and the
`evidence` service reads the three tables that the job writes to GCS.

The three tables are stored in GCS verbatim, fetched with conditional `GET` requests so unchanged files are not
rewritten.

In the same run the job writes a snapshot of PanelApp Australia. The agent reads that snapshot as files, and
`GeneDisease.DescribeGene` reads nothing from it
([below](#the-refresh-job-also-writes-a-snapshot-of-panelapp-australia)).

A request reaches no upstream. The answer is a join over the four objects in memory, so once an instance has loaded them
the RPC has no network dependency of its own. It refuses a malformed identifier and one that names no gene. It also
fails a request for a gene whose rows it cannot state as records, which are a row with no mode term and a classification
outside the vocabulary the library knows, because dropping such a row would hide a curation.

**The service matches no disease. The agent states which curation it relies on.** The obvious design lets the caller
name the disease and has the service return the curations on it. A MONDO identifier is exact, the ontology states which
term is a subtype of which, and a match in code comes out the same on every run. The rule that follows is short:
curations on exactly the requested term win, otherwise the curations on the one curated term beneath it, and otherwise
the request fails so that nothing is picked silently.

That rule decides correctly where the diagnosis and the curation sit on the same term. It is wrong, or fails a request
that has a good answer, in each of these cases:

| The gene's curations                                                          | The requested term             | What the rule does                                                     |
| ----------------------------------------------------------------------------- | ------------------------------ | ---------------------------------------------------------------------- |
| One, on a broad term, as ClinGen curates a lumped entity                      | A subtype of it, the diagnosis | Fails: it looks only beneath the requested term                        |
| `Limited` from one source on the term, `Definitive` from another on a subtype | The term                       | Gives the `Limited` record as the match, and the subtype's as no match |
| One beneath a broad term, on an allelic disorder by another mechanism         | The broad term                 | Marks the other disorder's record as the match                         |
| Two subtypes, one of which plainly fits the case                              | Their parent                   | Fails, although a reader of the case would pick at once                |
| One on a term that MONDO has since retired, beside others                     | Any term not itself curated    | Fails: an ontology lookup cannot place a retired term                  |

The rows follow from reading the rule, and their frequency in the tables is not measured. The last row has no fix inside
the rule. The tables are refreshed weekly and checked against no MONDO release, so they can hold a curation on a term
that MONDO has since retired, and an ontology lookup cannot say what such a term lies beneath. A request for a gene that
holds one such curation then fails for every term that is not itself curated.

What the rows share is that the ontology relation is a fact and its bearing on a case is a judgement. MONDO can state
that one term is a subtype of another. Whether a curation on the broader term, the narrower term or a neighbouring one
supports the entity that a presentation belongs to depends on the phenotype, the mechanism and what the curation itself
covers, and SM21 leaves that to the analyst. A rule over term identifiers cannot read any of it.

A match in the service would also have no reader in code. `themis.svcv4` never calls this service. It takes the curation
relied on from its caller, so the only consumer of a match is the agent, which still has to choose among the returned
records by their mode.

`GeneDisease.DescribeGene` therefore takes the gene alone and returns every record on every term the gene is curated
under. The agent reads them with the case in front of it and states, in the classification record, which assertion it
relies on and why that assertion bears on the entity
([`svcv4-classification-widget.md`](svcv4-classification-widget.md#the-gate-level-and-what-it-rests-on)). Code keeps
what it decides correctly every time: in the library, the gate level that a classification on ClinGen's scale reads as,
and in the service, the coverage value, the list of sources holding the gene, and the symbols.

The cost is that no code refuses a wrong pick. The pick shows in the record, which carries the curation's source,
disease term, mode term and classification beside the agent's reason, so a curator and the reviewer of an evaluation run
can check it against the entity.

A second cost is a fact that the agent has no source for. Whether MONDO places one term beneath another is an exact
lookup, which code would get right every time, and no service states it: the agent reads two terms' identifiers and
labels and says how they relate from what it knows of the ontology. A reason such as "the curated term is the broader
one" in a record is therefore the agent's statement and not a lookup's. Stating each curated term's place in MONDO on
its record would close this, and is deferred ([Alternatives considered](#clinvar-and-gene-disease-scoping)).

**The response shape follows from "per MDE" and from "as the source states it":**

- **Records are never reduced across entities, and no entity is pre-selected.** Deciding which MDE a clinical
  presentation belongs to is an analytical judgement over the full clinical picture (SM21); a gene-wide maximum would
  always take the strongest curation on the gene and discard the class cap imposed by the chosen entity.
- **Within one record, each assertion keeps its own classification.** A record is one source's statement about one
  disease term under one of the source's mode terms. GenCC files one row per submitter for it, so a record can hold
  several assertions, and they disagree on a third of GenCC's entities. Reducing them to the strongest looks like
  bookkeeping under a published vocabulary, and it turns a record with one submitter at `Definitive` and one at
  `Disputed Evidence` into a `Definitive` record. Which submitter to rely on is the same kind of judgement as which
  record, so the answer lists every assertion with its submitter and its own classification.
- **Each assertion carries the date its source states for it, verbatim.** ClinGen's table can hold one term and mode
  twice where the panel curated it again, and the later curation can be the weaker one. The table's order is not an
  order in time, so without the date two such assertions could be told apart only in the untyped rows. ClinGen states a
  classification date and GenCC a submission date, and GenCC's submitters write theirs in several forms
  (`2018-03-30 13:31:56`, `2021-09-14`), so the field is the source's text and no parsed timestamp.
- **Each source's mode of inheritance is returned verbatim in the source's own words.** See below for why the service
  does not harmonise inheritance modes across sources.
- **The answer states no gate level: the library looks it up from the assertion the agent relies on.** Curators publish
  *classifications* (`Definitive`, `Strong`, `Moderate`, `Limited`, `Disputed`, `Refuted`, `Supportive`,
  `No Known Disease Relationship`), whereas the GDV gate is keyed by the *levels* of ClinGen's framework. The obvious
  place for the lookup is the answer: each assertion carries its level, and the agent passes it on to the library. The
  level is then read off the table twice, once in the service's image for the answer and once in the sandbox's library
  for the record, and the two images deploy apart. It also hands the agent a bare level to carry from one call to the
  next, where it can come apart from the curation it was read off. So an assertion holds only what its source states,
  and the service uses the library's table only to refuse a classification outside its vocabulary. The library's
  builders take the record and the assertion that the agent relies on and look the level up themselves
  ([`svcv4-classification-widget.md`](svcv4-classification-widget.md#the-gate-level-and-what-it-rests-on)). ClinGen's
  own classifications each have a row, including the three that no level is named after. GenCC's `Supportive` has none:
  it is GenCC's term, the gate's table as the library transcribes it has no row for it, and reading it as `Limited`
  would cap every such pair at uncertain significance on a guess. An agent that relies on a `Supportive` assertion
  states the level itself, with its reason.

A gene with one ClinGen curation and three GenCC submissions that disagree is answered like this:

```
entities
├─ source: "ClinGen Gene Validity"   mondo_id: MONDO:0000101   inheritance_term: "AD"
│    assertions
│    └─ "Definitive"                        2024-04-26T18:00:00.000Z
└─ source: "GenCC"                   mondo_id: MONDO:0000101   inheritance_term: "Autosomal dominant"
     assertions
     ├─ Submitter X   "Definitive"          2018-03-30 13:31:56
     ├─ Submitter Y   "Supportive"          2021-09-14
     └─ Submitter Z   "Disputed Evidence"   2024-08-29T00:00:00.000000Z
```

**What a deploy of this contract breaks, and until when.** The request's disease parameter, the match, and each record's
single classification and gate level are retired in one change, together with the service, the library and the skill
that used them. [`proto.md`](proto.md#schema-evolution) asks a retirement to wait until nothing in flight still uses the
field. That takes two changes: the assertions are added first, and the earlier fields go once every sandbox and session
that reads them has ended. This retirement does not wait, and the skew has a cost, which the table below states. The
cost is the same in every environment, production included, because one workflow deploys each of them and `prod` is
deployed on every merge to `main` ([`deployment.md`](deployment.md)). A run that is in flight when this change deploys
and a browser tab that is open across the deploy both meet a mixture of old and new. Retiring the fields in one step is
a decision of the project's owner, taken with that cost.

The deploy workflow ([`deploy.yml`](../../.github/workflows/deploy.yml)) puts the new service and the new sandbox image
live in one step and applies the agent's skill in a later one, which does not run if a step before it fails. A running
sandbox keeps the image it started with until it exits, about a minute after its turn ends
([`sandbox-worker.md`](sandbox-worker.md)). A session keeps the agent version that it was created with, and with it the
skill, until the session ends ([runbook](../runbooks/self-hosted-sandbox.md)). A browser tab keeps the bundle it loaded.
Four mixtures follow:

| What is old                                                  | What it sees                                        | Does anything fail?                        | Until                                            |
| ------------------------------------------------------------ | --------------------------------------------------- | ------------------------------------------ | ------------------------------------------------ |
| A running sandbox, with its library and its skill            | Records with no match, classification or gate level | No, and the run can write a false sentence | The sandbox exits                                |
| The skill alone, in an earlier session                       | A contract and a library that its calls do not fit  | Yes, each such call raises in the sandbox  | The session ends                                 |
| The service alone, during a stack update or after a rollback | Records without an assertion                        | No, and the agent states the level itself  | The stack update ends, or the rollback is undone |
| A browser tab loaded before the deploy                       | A record without two fields that its rules require  | Yes, the tab draws a placeholder           | The tab is reloaded                              |

The sandbox of the first row was running when the deploy began. Nothing fails in it, and the run can still write "no
curated validity level" into the working document for a gene that has a curation. The sentence comes about like this:

1. The service ignores the disease term that the sandbox sends, and it answers without the match.
1. The sandbox's stubs read no matched record, and they read no classification and no gate level on any record.
1. The assertions arrive as fields that those stubs have no names for, and the sandbox's display helper prints them by
   number.
1. The earlier library refuses an unset level, so no class is computed from one.
1. The earlier skill tells the agent that an entity without a matched record under its mode has no curated validity
   level, and that the agent puts this to the curator.

The sentence stays in the document after the sandbox exits, until a later turn rewrites it.

The session of the second row was created before the skill was applied, and its turn starts in a new sandbox. The
contract and the library's documentation in that sandbox are current, while the earlier skill's calls use a request
field, a record field and a builder argument that are gone. Each of those calls raises in the sandbox before anything is
sent or scored.

In the third row every record arrives without an assertion, which the contract says cannot happen, and a run has no
assertion to hand to the library. A run that goes on can only state the level itself, and the record then reads "No
curation relied on" with the agent's reason.

In the fourth row a new sandbox writes a classification record that leaves the two earlier fields empty, and the rules
in the tab's bundle require both. The tab draws a placeholder with that reason in the record's place.

A deploy on its own produces the first, second and fourth rows, and of these the first can put a false statement in
front of a curator: "no curated validity level" for a gene that has one. The third can mislead a curator as well. It
needs a new sandbox to reach an older service, which a deploy allows only while the stack updates, and a rollback of the
service's image allows until it is undone. Adding the assertions in a first change and removing the earlier fields in a
second would avoid the first row.

**Why the sources' inheritance modes stay verbatim.** An obvious design maps each source's mode term onto one shared
enum so a caller can ask for "the autosomal dominant entity" and let service code select the matching record. That
mapping breaks because the two sources that curate entities do not share a vocabulary or granularity: ClinGen publishes
a two-letter code and GenCC publishes an HPO term. GenCC distinguishes X-linked dominant from X-linked recessive (which
SVCv4 routes to different rules), whereas ClinGen curates a single undifferentiated X-linked mode (`XL`), so a shared
enum must either drop GenCC's distinction or invent one for ClinGen. Moreover, any term outside the enum has nowhere to
go: GenCC files a digenic assertion (`HP:0010984`) against `CLCNKB`, and a strict mapping that rejects unknown terms
would fail every lookup of that gene.

Downstream consumers do not need a shared mode enum on the RPC response. The GDV gate reads the level that the library
looks up from the assertion the analyst relies on for the MDE, while `themis.svcv4`'s frequency and clinical observation
functions route on the framework's own five modes stated in the library's vocabulary
([`curation-surface.md`](curation-surface.md#one-vocabulary-per-concept)). Each curated record therefore carries its
source's mode term verbatim, keyed by `(source, disease_term, source_mode_term)`. For a disease curated by ClinGen as
autosomal dominant and by GenCC as autosomal recessive, the answer holds both `(ClinGen, MONDO:…, "AD")` and
`(GenCC, MONDO:…, "HP:0000007")`, and the model judges which of them bears on the MDE's mode (SM21).

The cost of leaving mode unharmonised is that service code does not verify that the record chosen by the analyst matches
the MDE's mode of inheritance: a run classifying an autosomal recessive entity off the same disease's autosomal dominant
record gets a valid gate level from the library. To keep that choice auditable, the classification record states the
curation's verbatim mode term beside the mode the run classified under, so a reviewer can check the two against each
other.

**The haploinsufficiency score sits in a gene-scoped block**, separate from the per-entity records, because ClinGen
curates dosage sensitivity per gene: the score describes the gene as a whole rather than a specific MDE. On a gene
carrying both a loss-of-function and a gain-of-function entity (SM21), attaching a gene-level haploinsufficiency score
to the chosen entity would falsely scale the multiplier on the gain-of-function path. How an analyst uses that score
when scoring the mechanism rubric — and why `Uncertain` is a floor and never a default — is documented in
[`svcv4-interpretations.md`](svcv4-interpretations.md#mechanism-a-rubric-an-analyst-scores-not-a-field-to-retrieve).

**Worked example.** In the July 2026 ClinGen snapshot, 492 of 3,017 genes carry more than one curated entity (315 of
them at more than one validity classification), GenCC's submitters disagree on 5,319 of 15,464 entities, and 1,185
`(gene, disease_term)` pairs are curated under more than one inheritance mode. A gene-wide maximum would collapse every
one of those to the strongest classification on file, whereas the answer returns each pair's records under every mode,
with every assertion, so the analyst can judge which one bears on the MDE.

#### The refresh job also writes a snapshot of PanelApp Australia

The agent that analyses a family's case asks questions that run across genes: which genes the hereditary spastic
paraplegia panel lists, at what rating and mode of inheritance, and what the curators wrote about each. A per-gene rpc
cannot list a panel, so an agent that starts from a phenotype would have to ask about thousands of genes, one call each.
A file of all panels answers such a question in one SQL query. The refresh job therefore writes a weekly snapshot of
PanelApp Australia for the agent to read as files, and this section covers how the job builds one
([`refresh/panelapp_australia/`](../../themis/services/evidence/gene_disease/refresh/panelapp_australia)).
[`family-data.md`](family-data.md) decides why the snapshots are served as files (§"Files are served as they are, and
masked data stays behind an rpc"), and [`sandbox-worker.md`](sandbox-worker.md#reference-data) decides which snapshot a
session reads.

A snapshot is one crawl of PanelApp Australia's API. It holds every panel in PanelApp's list that is not a super-panel,
every gene, STR and region entry of those panels, and each gene entry's reviews with their comments. The list serves
panels whose status is `public` or `promoted`, and the crawl keeps both. A super-panel only groups other panels, which
the crawl reads as panels of their own. The job writes two Parquet files and a manifest: one file has a row per panel,
and the other has a row per entry with its reviews nested in it. Values stay as PanelApp sends them, under PanelApp's
field names and nesting, so a row is the record that a reader of PanelApp's API documentation expects. A comment keeps
its reviewer's name, which PanelApp publishes and which lets a reader weigh who said what.

The obvious format is the API's JSON. DuckDB, the agent's SQL engine, infers the columns of a JSON file from a sample of
its first records. A field that first appears after the sample is left out of the columns without an error, and a file
of tens of thousands of entries is longer than the sample. A Parquet file carries its schema, so
[`tables.py`](../../themis/services/evidence/gene_disease/refresh/panelapp_australia/tables.py) declares each column's
type and the job writes both files with those types.

The declaration is also a check: a record with an undeclared field, without a declared one, or with a value of another
type fails the run, and the error names the panel, the entry and the field. A field that the job dropped or coerced
without failing would hide a change at PanelApp from the agent. The cost is that a field PanelApp adds, or its first
null in a field declared as never null, fails that week's run until the declaration is changed. Until then the newest
snapshot is an earlier week's.

An agent must not report that no curator has reviewed a gene when the reviews could not be read. The snapshot therefore
stores an empty list for a gene entry without reviews and a null for one whose reviews are unknown. Reviews are unknown
for a gene that a panel lists more than once, because PanelApp answers a request for such a gene with a server error and
the crawl does not send one. They are also unknown for a gene that the panel dropped after the crawl read the panel,
which PanelApp answers with a 404. The crawl checks that this is what a 404 means: it reads the panel a second time, and
a 404 for a gene that the panel still lists fails the run. STR and region entries always have a null, because the crawl
requests reviews for gene entries only.

The crawl refuses what it cannot account for, because a snapshot that silently lacked a panel or some reviews would read
as the whole of PanelApp. It fails the run on a panel whose status it has no rule for, on a paged list whose pages hold
another number of results than the list counts, and on a response that redirects or a page link that leads outside
PanelApp's API, since the crawl follows neither. One change during a crawl is settled without a failure. A panel that
gained child panels between the list and its own request has become a super-panel, so the snapshot leaves it out like
any other, and the job's log carries a warning.

A snapshot holds each review as it stood when the crawl read it, because PanelApp's API has been observed to serve only
the current reviews of a gene entry. When a curator edits a review, PanelApp replaces the review's rating, phenotypes
and mode of inheritance in place, while comments accumulate, each with its own creation time. The API gives a review's
creation time and no time of its last change, so the rating that a review shows can be later than the date it carries.
No reading of one snapshot can therefore recover what a review said on an earlier day, and the snapshots taken at that
time are the only record of it.

Each run writes under a prefix of its own, named by the UTC second by which the crawl's last request had finished, so
nothing in a snapshot is later than its stamp. The manifest is written last, and a prefix without one is not a snapshot.
The job writes an object only under a name that holds none, so it never changes a snapshot after writing it. A name that
already holds the same bytes counts as written. That makes a retried upload safe: the storage client sends an upload
again when its answer is lost, and storage refuses the second attempt because the first one took the name. A reader can
therefore pick a snapshot by its stamp and rely on it being whole and unchanging. The sandbox worker is that reader, and
it picks the newest snapshot. Nothing prunes snapshots, although no session reads an earlier one. A snapshot that is
lost cannot be made again, because PanelApp serves its current state only, so the earlier ones are the only record of
what a review said in an earlier week.

The sandbox worker starts no session while the bucket holds no complete snapshot
([`sandbox-worker.md`](sandbox-worker.md#reference-data)). In a fresh environment the job therefore has to finish one
run before a worker serves sessions
([`../runbooks/fresh-environment.md`](../runbooks/fresh-environment.md#2-first-bring-up-once-per-environment)).

The crawl runs after the three tables in the same job run. A run that fails in the crawl leaves the tables refreshed and
writes nothing of a snapshot, and a run that fails between the files and the manifest leaves a prefix without a
manifest. A table that fails to refresh ends the run before the crawl starts, so that run writes no snapshot.

The snapshot covers PanelApp Australia alone. [Its site](https://panelapp-aus.org/) states that anyone can view and
download the panels, that they are open for research use, and that each review and comment is public under its
reviewer's name.

### Goal: how relevant is the exon the variant lands in?

The matrix's second axis is SM18's `All / Most / Few` exon-relevance tier. Here the design question is not how to fetch
the inputs, but what a retrieval RPC may *conclude*: the tier scales every positive predictive path, and SM18 calibrates
neither half of its own definition.

**RPCs.** `Transcript.AssessExonRelevance`, built over the exon table returned by `Transcript.GetStructure`.

**What the upstreams give, and what has to be remapped.** Four sources compose in this RPC: VariantValidator's
per-transcript exon spans, GTEx isoform expression, gnomAD constraint and per-base pext, and ClinVar's
pathogenic-variant density. Remapping happens where they meet: pext is computed by weighting gnomAD's per-region values
over VariantValidator's exon spans, and the transcript inclusion inventory is an interval test run **natively in each
annotation namespace** (RefSeq and Ensembl), so no accession crosswalk is needed to answer the structural inclusion
question. gnomAD's MANE Select pair is the one RefSeq/Ensembl pairing published by an upstream here, and because it can
differ from the release flagged by VariantValidator's exon table, the RPC returns the pair explicitly rather than
assuming they match.

**What the RPC returns, and what it withholds.** `AssessExonRelevance` returns MANE membership, a gene-wide transcript
inventory against the assessed exon (per transcript, in both RefSeq and Ensembl annotation sets, using a four-outcome
inclusion verdict rather than a binary carries/omits boolean), GTEx expression, constraint, a per-exon **pext profile**
rather than a single scalar, ClinVar P/LP density, and **no `All / Most / Few` tier**. Computing transcript inclusion is
a structural fact the RPC owes; choosing the tier is the uncalibrated clinical judgement it must withhold
([Alternatives considered](#exon-relevance)). Why SM18's tier boundary is uncalibrated, why pext alone cannot establish
`All`, and what an empty omitting-transcript set does and does not license are detailed in
[`svcv4-interpretations.md`](svcv4-interpretations.md#exon-relevance-what-the-tiers-admit).

**Unreadable annotation records are named, neither raised on nor dropped.** Failing the whole RPC on one unreadable
transcript annotation record would take pext, constraint, density, and expression down with the inventory, while
silently dropping the record would let an unparsed transcript pass for one that lacks the exon.

**Worked example.** On the largest measured gene, the two gene-wide transcript payloads run to 1.26 MB against a 60 s
per-request upstream timeout; issuing them concurrently with the assessed transcript's own fetch keeps the inventory
cost to one extra round trip rather than three, making it practical to return the full transcript census.

**Caveats.** The ClinVar pathogenic density returned here is counted at a fixed review-status floor as a coarse burden
signal feeding no scored comparison, unlike `ClinVar.DescribeVariant`'s pool whose floor is chosen by the caller
([above](#goal-what-else-has-been-classified-at-this-codon-this-exon-and-across-the-gene)). In addition, GTEx samples no
retina, no megakaryocyte or platelet, and no trabecular meshwork, so for diseases of those tissues SM18's abundance limb
cannot be answered from GTEx at all; the tissue-specific transcript datasets that do exist ship as bulk files without a
query API, so adding them requires an offline ingest.

### Goal: has a calibrated functional assay measured this variant?

`*_FXN` (SM20) reads a calibrated functional assay's OddsPath. MaveDB is the public repository of MAVE score sets, and
the central design question for `MaveDb.DescribeVariant` is *which allele identity is queried*, because that choice
determines whether deposits are found.

**RPCs.** `MaveDb.DescribeVariant`, keyed on the variant's **ClinGen allele IDs and never on HGVS text**.

**What the upstream gives, and what has to be remapped.** MaveDB stamps every mapped variant with a ClinGen allele ID
and answers one request for each ID with that allele's measurements, making allele identity the natural lookup key. HGVS
text cannot serve even as a fallback: MaveDB's only HGVS-bearing endpoint is a full score-set dump, and MaveDB renders
each variant's protein change against the assay's own target sequence rather than a standard transcript, so no caller
HGVS string is guaranteed to match the stored string.

Two remapping rules follow:

- **Both the canonical nucleotide allele (`CA*`) and the protein allele (`PA*`) are registered and queried**, because
  one MAVE score set may deposit variants at the nucleotide level while another deposits them at the protein level, and
  MaveDB's own bridge between the two is incomplete.
- **Candidate ordering is derived by the service** — sorted by match directness, then publication date descending, then
  identifier, selecting the first *calibrated* deposit along that order or else the first *scored* deposit — rather than
  trusting MaveDB's response order. Deriving the order is necessary because published score sets for a gene typically
  sit at version 1, so an identifier tiebreak alone falls back to registration order and consults the newest scan last.
  Why this ordering reflects evidential strength, and why a depositor's primary calibration marker is honoured, is
  covered in
  [`svcv4-interpretations.md`](svcv4-interpretations.md#functional-assays-which-deposit-speaks-and-about-what).

**Worked example.** For an `LDLR` synonymous variant in our evaluation set, the canonical nucleotide allele's
protein-equivalence list in the registry is empty, while its protein allele returns two MaveDB deposits. Querying only
the canonical nucleotide ID would report "no assay covers this variant" for a variant that two deposits actually score.

**Where the RPC raises.** A deposit that marks multiple calibrations as primary provides no basis for choosing one, so
the RPC fails rather than guessing. Any deviation from MaveDB's documented response schema also raises an error
(`UNKNOWN`) rather than returning zero candidates: otherwise, a renamed upstream JSON field would return `NOT_FOUND` and
report "no assay covers this variant" for every lookup.

**Caveats.** When MaveDB genuinely holds no score set for the allele, `NOT_FOUND` means no MAVE assay exists in MaveDB,
which leaves `*_FXN` unscored from MaveDB rather than awarding benign or pathogenic points.

### Goal: does a VCEP publish its own criteria specification?

SM3 ranks a curated VCEP or community frequency threshold first among its four DAFT methods, and several other codes
defer to a panel's gene-specific wording. A curation run therefore needs a structured way to fetch and cite a panel's
specification rather than scraping ad-hoc web pages that nothing downstream can verify.

**RPCs.** `Cspec.ListSpecifications`, over the ClinGen CSpec Registry.

**What the upstream gives, and what is deliberately not remapped.** Every specification currently in the CSpec Registry
is written against the ACMG/AMP-2015 guidelines; no SVCv4 specification exists in the registry yet. Accordingly,
`Cspec.ListSpecifications` emits no SVCv4 code, point value, or pre-approved DAFT: a panel's strength tiers come back as
verbatim strings, its criteria-combining rules stay untyped, and a VCEP frequency threshold enters SM3's four-rung
ordering at the rung its own mathematical derivation earns rather than at rung 1 merely by virtue of who published it
([`svcv4-interpretations.md`](svcv4-interpretations.md#criteria-specifications-a-vcep-profile-is-acmg-2015)).
Translating a panel's ACMG-2015 rules into SVCv4 points inside the service would invent an unsanctioned mapping.

**Specifications are not snapshotted server-side.** Whereas the `literature` corpus stores paper renderings so quote
directives can be verified by a linter, Zenodo already archives each CSpec document version permanently under its DOI.
The contract states the resulting consequence explicitly: a quote from a VCEP specification is verifiable by a human
against its Zenodo DOI, not against a local corpus store that an automated linter re-reads.

**Worked example.** Three evaluation cases motivated this RPC: one gene with a VCEP specification marking the
null-variant criterion not applicable along with the panel's rationale; a second gene where the panel defines
gene-specific phenotype tiers and frequency cutoffs; and a third gene where the panel states a population-frequency
threshold with **no derivation anywhere in the registry** — an omission that the run must be able to inspect and report.

### The contracts are written against the upstreams' failure modes

Public genomic APIs frequently return failure modes that look like scientific findings if passed through uninspected.
Six cross-cutting contract rules govern how the nine interfaces map upstream responses onto gRPC status codes; per-RPC
instances are documented in each `.proto` file.

#### An upstream's "no record" is a finding, and gets its own status

Absence from gnomAD is the `POP_FRQ` rarity input; MaveDB holding no score set means no MAVE assay covers the variant; a
variant for which SpliceAI2 has no score cannot be scored at all. Because these are settled negative answers from the
source, they map to gRPC `NOT_FOUND`, reserving `UNKNOWN` for uncharacterised faults. Collapsing absence into `UNKNOWN`
would cause callers to retry settled questions and make database absence unusable as evidence.

The gRPC status taxonomy also drives the sandbox retry helper end to end: `NOT_FOUND` and `INVALID_ARGUMENT` are settled
answers and are never retried. `RESOURCE_EXHAUSTED` is never retried either, because no RPC on this surface answers a
caller with it for calling too often; it means the upstream response exceeded the transport size bound, which retrying
will only reproduce. The one RPC that paces its callers, `Splice.PredictSpliceAi2`, ends a call that it could not serve
in time with `UNAVAILABLE`, which is retried ([above](#the-bounds-of-an-agent-callable-method)). Keying retries on gRPC
status codes avoids fragile substring matching on error message text.

#### Where absence is scored, a precondition is required, not optional

Two RPCs have an absence that is *scored* as evidence, whereas MaveDB's absence simply leaves a code unapplied. For
`Gnomad.DescribeVariant` the absence is `NOT_FOUND`, the rarity input. For `Splice.PredictSpliceAi2` it is a missing row
of the score table, which the RPC answers as a score below 0.05 ([above](#preconditions-run-before-either-tier)). In
both, a request that names no real variant looks like the absence. gnomAD answers a variant ID it cannot parse with
**HTTP 200 carrying an absence** rather than an HTTP error, and the score table has no row for a variant whose reference
base is mistyped.

> **Hazard.** Without a precondition check, a caller's typo is scored as "absent from gnomAD" or as a splice score below
> 0.05. That manufactures evidence from a mistyped field, and nothing retries it, because the answer is settled.

`Gnomad.DescribeVariant` therefore enforces two guards:

1. **Syntactic precondition before the call.** The RPC validates its positional ID before issuing any HTTP request,
   rejecting malformed IDs with `INVALID_ARGUMENT`.
1. **Semantic discriminator on the response.** Because no regex can catch semantic errors such as a nonexistent contig
   or a coordinate past the end of a chromosome, the adapter also inspects gnomAD's warning/error fields to distinguish
   "cannot parse coordinate" (`INVALID_ARGUMENT`) from "variant not held in dataset" (`NOT_FOUND`).
   `Gnomad.DescribeVariant` validates the requested dataset name for the same reason: gnomAD resolves older releases
   that this RPC does not serve, which would otherwise silently change the allele-frequency denominator under a caller
   expecting v4 filtering allele frequencies.

`Splice.PredictSpliceAi2` applies the same syntactic precondition. Its semantic guard needs no response to inspect,
because the service holds the genome: it compares the request's reference allele with the genome's bases before it
consults either tier.

#### An upstream 4xx is placed on that taxonomy, not passed through

When an upstream endpoint's HTTP 4xx is a judgement *about the caller's request*, the statuses that judge the request
(400, 403, 404, 413, 414 and 422) map to `INVALID_ARGUMENT`, or to `NOT_FOUND` when that specific endpoint uses 4xx to
spell "no record" (as NCBI Nucleotide `efetch` does for an accession with no sequence), and every other status is an
upstream fault, a 410 for a removed endpoint among them. **HTTP 429 and 5xx remain retryable (`UNAVAILABLE`)**; mapping
every 4xx the same way or passing statuses through unmapped would either retry deterministic 400 errors four times with
backoff or fail fatally on a transient 429 rate limit.

This mapping is defined per **endpoint** rather than per source, because one endpoint of a source can spell "no such
entity" as HTTP 400 while another endpoint of the same source returns HTTP 200 with an empty set (ClinVar's archive
fetch does both, which is why "no record" there is handled under `FAILED_PRECONDITION` below rather than `NOT_FOUND`).

Two upstream transports are **exempt** from mapping non-429 4xx responses to `INVALID_ARGUMENT`, because a 4xx from them
is never a verdict on the caller's input field:

- gnomAD GraphQL: the caller's variant ID rides in GraphQL variables and an invalid ID comes back inside HTTP 200, so an
  HTTP 400 from gnomAD means a malformed GraphQL query document (a bug in our service, mapped to `UNKNOWN`) and an HTTP
  429 is the rate limiter (`UNAVAILABLE`).
- VEP's per-transcript consequences: `Variant.Locate` asks VEP about alleles that weaver wrote, never about the caller's
  text. An HTTP 400 there is VEP's rejection of that one allele and is reported for it alone, and a 4xx from the release
  lookup beside it, which carries no allele, is a fault of ours.

(The weekly reference-table refresh job sits outside the gRPC status taxonomy altogether because it runs offline, where
a 4xx fails the job run. The one exception is a 404 for the reviews of a PanelApp gene entry whose panel has dropped the
gene, which the job's snapshot records as unknown reviews
([above](#the-refresh-job-also-writes-a-snapshot-of-panelapp-australia)).)

> **Rule of thumb.** The test for mapping an upstream 4xx to `INVALID_ARGUMENT` is not "does a caller-chosen value reach
> this endpoint?" (it does at gnomAD's), but "is an HTTP 4xx from this endpoint the upstream's verdict on that caller
> value?" Where the answer is no, the service must enforce its own input shape precondition at the boundary instead.

#### An upstream that fails says which upstream it was

An HTTP 429 or 5xx, a connect/read/write timeout, or a dropped connection reaches the caller as `UNAVAILABLE` with a
message naming the RPC, the upstream, and what happened: for example,
`DescribeVariant: gnomAD returned 503 for …; a 5xx is usually transient`. The message states the observation rather than
promising that a retry will succeed, because an upstream 500 can be deterministic (for instance, gnomAD returns HTTP 500
for a dataset name outside its enum, which is why `DescribeVariant` validates the dataset name before calling). Naming
the failing upstream on `UNAVAILABLE` lets the agent distinguish an external database outage from a bug in our service.
The SpliceAI2 model service is named in the same way when it cannot be reached or cannot take a call in time. It is a
service of our own, but for the agent the case is the same as an upstream outage, and a later attempt may succeed.

`UNKNOWN` is reserved for faults on our side of the boundary, including unexpected upstream response schemas and two
transport failures that look like upstream outages but are not: an outbound connection-pool timeout (meaning our own
service's concurrency pool was saturated before any upstream was contacted) and a TLS verification failure (which a
retry will not clear).

To keep error trailers bounded and safe for the sandbox guest to read, error messages follow four formatting rules:

1. **Name the upstream by label or public hostname, never by full URL.** Full URLs echo query parameters added by the
   service (such as VEP's long dbNSFP column list) and can run to several kilobytes for large indels.
1. **Summarise HTML error bodies as `"an HTML error page"` rather than quoting raw markup.**
1. **Scrub credentials and mask IP addresses in quoted error bodies.** When NCBI's E-utilities rejects a keyless request
   over its rate limit, its JSON error body echoes the caller's egress IP address inside the `"api-key"` field (and
   would echo the secret key itself if one were configured):
   ```json
   {"error":"API rate limit exceeded","api-key":"203.0.113.7","count":"4","limit":"3"}
   ```
   The error formatter replaces any `"api-key"` value with `"<withheld>"` and masks any other IPv4 or IPv6 literal in
   quoted bodies (`{"error":"API rate limit exceeded","api-key":"<withheld>",...}`).
1. **Mark servicer-authored status messages explicitly for the hatch.** The sandbox gRPC hatch forwards a status's text
   to the guest only when the servicer marked it as safe to expose
   ([`sandbox-worker.md`](sandbox-worker.md#the-hatch-is-the-capability-boundary)).

#### Two sources disagreeing is neither an absence nor a bad request

Because `NOT_FOUND` is scored as evidence of absence, it must only represent what an upstream said about an identifier
chosen by the caller. When a lookup is keyed on an identifier supplied by *another upstream*, "no record" means two
sources disagree:

- `ClinVar.DescribeVariant` fetches its archive record using the `VCV*` accession named by the ClinGen Allele Registry's
  crosswalk. If ClinVar answers that it holds nothing under that accession (via HTTP 400 or an empty 200 result set),
  one source contradicts the other about whether the record exists. Reporting `NOT_FOUND` would turn that contradiction
  into a novel-allele finding; reporting `INVALID_ARGUMENT` would blame the caller for a field the service populated.
- `ClinVar.SearchCodingSpan` queries ClinVar using the gene symbol named by the exon table. If ClinVar indexes no
  records under that symbol, every coding span returns empty — which would falsely score as "no informative variant at
  this codon."

Both cross-source disagreements therefore return `FAILED_PRECONDITION`, naming both upstreams and what each returned so
the inconsistency is visible and never mis-scored.

`GeneDisease.DescribeGene` can look like a third case, because its HGNC ID usually reaches the caller from
`Variant.Normalize`, and an ID that the pinned HGNC release lacks may be one that the normalizer's source already knows.
It stays `NOT_FOUND` for two reasons. The ID is a field of the caller's request, and the service cannot tell an ID
relayed from another RPC from a mistyped one, so the status is a statement about an identifier the caller chose.
`NOT_FOUND` is also not the absence that this RPC's callers score: a gene without curations is a successful answer with
`GENE_COVERAGE_ABSENT`, given only for an ID that the release names. The status text states the release, so a caller
whose ID is newer than it reads "not in this release" and does not conclude that the gene has no curation
([above](#goal-is-the-gene-disease-relationship-valid-and-by-what-mechanism)).

#### Every handler is bounded, and the bound is a status

An unbounded handler inside a sandboxed tool call does not merely respond slowly; if it hangs until the outer shell
timeout kills the agent's script, it destroys the results of every earlier call in the same script.

The system therefore enforces three nested timeout budgets, each strictly inside the one above it:

1. the sandbox harness's limit on a single shell tool invocation;
1. the guest retry helper's limit on a whole retried RPC call; and
1. the `evidence` service's per-handler deadline.

When the per-handler deadline expires, the service cancels the in-flight upstream requests and returns
`DEADLINE_EXCEEDED` naming the RPC. Because the guest's tool budget is larger than the handler ceiling, the agent's
script survives to handle the error and keep prior results. Unlike `UNAVAILABLE`, `DEADLINE_EXCEEDED` is **not** retried
automatically, because reissuing the same slow composite call would immediately consume the remainder of the caller's
budget.

`Splice.PredictSpliceAi2` has a fourth budget inside the third, for its computed path. A computed answer has to be there
ten seconds before the handler's deadline, counted from the start of the call, so the steps before the model service's
call come out of the same time. Within it a call waits for its turn at the model service for 20 seconds at most, and the
model service's call gets whatever is left. The turn's limit is sized for a few scored calls ahead in the queue and not
for a start of the model service ahead, and what is left after a full wait is meant to cover a start for the call
itself. On dev a start after an idle spell took 13 seconds until the model service served, and the first start of a new
revision took 25 seconds, so both fit. When either limit runs out, the handler still has time left, and it ends the call
with `UNAVAILABLE`, naming the model service. The handler's own deadline would end the same call with
`DEADLINE_EXCEEDED`, which the guest does not retry, whereas a busy or starting model service is the case that a later
attempt clears.

> **Trade-off.** For chained composite RPCs that await several upstream calls in sequence, the sum of per-upstream
> timeouts can exceed the overall handler deadline, making the handler deadline a hard cut rather than a generous
> ceiling above the worst case. Bringing those per-upstream timeouts into line is what would make the handler bound
> generous rather than merely bounded.

### Provenance: every fact carries the releases it rests on

Every RPC response carries a repeated `Provenance` record — naming the source, every dataset release the answer rests
on, the exact query issued, and the retrieval timestamp ([`../PRODUCT.md`](../PRODUCT.md) §6). Stamping live retrievals
with their query timestamp and upstream versions makes every answer reproducible without operating local database
mirrors.

The release list on `Provenance` is required and must be complete on every call. When a run joins answers from two RPCs
(for example, a transcript-annotation release from VariantValidator and an expression release from GTEx), omitting the
release stamps makes a version skew between the two sources look like a biological discrepancy on the gene. If an
upstream does not include its version in the primary response payload, the adapter queries the upstream's version/info
endpoint separately; if a release stamp cannot be established, the call fails rather than returning a bare assembly name
or a partial release list.

`Provenance` is a `repeated` field on **every** response message, including single-source RPCs, so callers iterate a
single uniform field shape everywhere and a single-source RPC that later composes a second upstream does not break its
wire contract.

### The in-sandbox library: `themis.svcv4`

The deterministic SVCv4 framework logic ships into the sandbox image as an offline Python library (`themis.svcv4` under
[`themis/svcv4/`](../../themis/svcv4/)) accompanied by a skill document, imported and run by the agent in code mode.
Keeping `themis.svcv4` as an in-sandbox library rather than a gRPC service avoids a network round-trip on every
re-score, decouples rule iteration from `evidence` service deployments, and lets both the evaluation harness and
server-side Python import the exact same package.

The agent calls `themis.svcv4` with the retrieved evidence messages plus its own typed judgement inputs (the mechanism
level, the exon-relevance tier, the eligible informative variants, and the DAFT parameters), receives the transparent
point tally, derivation lines, and class band (which are shown, not load-bearing), and then authors the verdict
reasoning over the claims rather than the rolled-up score. **The library accepts the protobuf response messages
directly**: a per-source **door** function reads each response message at the documented proto paths, resolves its
vocabulary, and bins its scores into the corresponding SVCv4 code. That call flows into a **typed builder per variant
type** — one for each of SVCv4's ten consequence workflows — selected automatically from the routing consequence so the
caller supplies only the judgement inputs while the builder enforces that workflow's path structure and caps.

`themis.svcv4` implements:

- the scoring and combining engine: mapping points to pathogenicity classes, applying the 3×3 matrix multiplier to
  positive predictive points, adding informative-variant points *after* the matrix, enforcing per-code, concept, and
  category caps, taking the missense-vs-splice maximum path, and applying the GDV gate class cap;
- the splice-tier cells per workflow and per splice colour, including the two-layer combination cap across the three
  workflows that reach a splice tier;
- DAFT computation across SM3's four rungs with `POP_FRQ` binning and `POP_HMZ`;
- Grantham distance (as the missense same-codon comparator) and the four summable missense informative-variant
  sub-rules;
- NMD and NSD determination from transcript structure;
- OddsPath and animal-model calibration tables; and
- score-to-bin predictor thresholds with single-predictor-per-gene policy enforcement.

The package's data modules hold the transcribed SVCv4 reference tables and the frozen per-gene predictor policy, while
the ten workflow-diagram transcriptions remain in the private SVCv4 corpus at the revision named by the reference's
citation pin. Whenever a supplement diagram and main-text table disagree numerically, the ClinGen Pilot Calculator
serves as the tie-breaking **oracle**
([see Eval below](#eval-the-contract-runs-read-against-curations-then-the-calculator-oracle)).

**Two unscored edge-case numbers are required as explicit caller inputs rather than derived inside the library**: the
stop-lost NSD branch (routed through the null path) and the exon-duplication not-tandem cap. Because the standard
provides no worked example for either branch to verify a formula against, requiring the caller to pass the number keeps
that choice visible in the call site rather than hiding an invented rule inside the tally.

### The library takes categorical judgements and returns derivations

All seven clinical and locus codes (`CLN_*` and `LOC_*` in SM4 and SM5) are **deterministic downstream of a categorical
judgement**. The analyst's irreducible job is reading the case evidence to index the table: choosing the phenotype tier,
confirming whether each of SM4's conjuncts holds, checking parentage, recording each relative's genotype and affected
status, selecting the penetrance band, classifying in-trans phase, and picking which diagnostic yield figure applies
([`svcv4-interpretations.md`](svcv4-interpretations.md#clinical-and-locus-observations-the-categorical-readings)). The
library accepts those categorical inputs, applies the table lookup, aggregation, and caps, and returns both the awarded
points and the per-observation derivation string.

**Every scoring helper returns its human-readable derivation alongside its point total.** If a helper returned only a
bare float, a reviewer could not tell which table cell or cap produced the number — especially for confirmed versus
assumed in-trans phase (`CLN_CIS`), where the awarded points turn on a single word in a clinical referral. Each
derivation therefore states the phase *basis* and cell coordinates explicitly.

Three function signatures take unpacked inputs so a single summary argument cannot bury a required clinical reading:

- SM4's affected-proband column takes **three separate booleans** corresponding to its three conjuncts rather than a
  single pre-combined boolean;
- phenotype specificity takes the **numerator and denominator** counts rather than a pre-divided percentage; and
- the exon inclusion inventory takes the **admitted transcript set explicitly**, keeping SM18's admission filter visible
  at the call site.

In addition, the library enforces SM4's gating invariant directly: because the affected-proband code is available only
under two specific `POP_FRQ` outcomes, `themis.svcv4` rejects any tally that awards affected-proband points outside that
gate, when `POP_FRQ` is missing from the tally, or when `POP_FRQ` was marked undetermined.

**Where a clinical reading is unsettled in the standard, the library requires an explicit caller argument rather than
supplying a default.** Supplying a default boolean for SM18's waiver would silently permit double-counting the same
pathogenic variants, and defaulting a specific-versus-consistent phenotype flag to `False` would treat the *absence* of
a clinical examination as a negative examination. Those four open clinical readings are documented in
[`svcv4-interpretations.md`](svcv4-interpretations.md#clinical-and-locus-observations-the-categorical-readings), and the
fifth is the mechanism level, where `Uncertain` must never be supplied as a silent default. (Transcribing SM5's
per-co-segregation row table is the single remaining reference transcription needed to complete this module.)

The same rule — deterministic computation downstream of stated inputs belongs in `themis.svcv4` — also places six
further helpers in the library:

- the NMD/NSD structural inputs (exon structure from a transcript and PTC position from a protein HGVS);
- SM20's control-count-to-points lookup tables;
- splice-colour routing;
- exon-inventory tabulation with its pext comparison;
- the coding-prediction protein-fraction tier; and
- the missense informative-variant positional predicates (returning the matching list rather than a bare boolean).

### The shipped package carries the rules, not the evidence for them

Because `themis.svcv4` ships inside the sandbox image, its docstrings and reference data tables are readable by the
agent during an evaluation run. If a docstring or data comment included a worked example naming an evaluation gene, its
parameters, and its resulting point score, an agent classifying that gene could read the answer directly out of the
package — particularly since our reference evaluation set is drawn from the same SVCv4 practice corpus used to work out
our interpretations. Because no sandbox image copies `docs/`, all worked gene examples and empirical evidence live in
`docs/design/` (accessible to human developers and invisible to sandboxed runs).

Two authoring rules prevent benchmark leakage into `themis/svcv4/` — and **neither rule may be mentioned in comments
inside the shipped files**, because a comment noting that an example was withheld tells the model it is being evaluated
and turns every remaining gene name into a negative signal:

1. **The shipped scoring reference illustrates no rule with a specific gene.** Each scenario states its policy as a
   general condition/action pair with no gene-specific examples.
1. **Elsewhere in `themis.svcv4`, any worked docstring example must use a gene absent from the reference evaluation
   set** and must show how the result is derived from the inputs rather than stating a bare classification answer.

Because benchmark leakage is semantic (an example on a non-corpus gene can still leak a corpus case's answer if it
mirrors the case's exact parameters), this screen is enforced during code review when authoring or updating
`themis.svcv4`. Furthermore, when transcribing tables from the SVCv4 supplements into `themis.svcv4`, any worked
examples in the supplement that name genes or exon ranges in the reference set must be stripped or replaced with
non-corpus genes before transcription. General lookup grids that name no gene — such as SM3's DAFT grids for X-linked
MDEs and SM20's control-count grids for small functional assays — are kept in full because classifications cannot be
computed without them.

Unit test suites inevitably name specific test subjects and expected answers, so **sandbox container images must exclude
all test directories when packaging `themis.svcv4`**.

> **Guard deliberate omissions when re-reading from the SVCv4 corpus.** The shipped reference tables in `themis.svcv4`
> deliberately omit several cells and rules that would otherwise give away live evaluation questions, and carry no
> in-code marker saying so. Because the private SVCv4 corpus holds complete transcriptions of those tables, anyone
> syncing values from the corpus into `themis.svcv4` must check that those deliberate omissions are not accidentally
> filled in.

### Eval: the contract, runs read against curations, then the calculator oracle

Evaluation of the interfaces and rule library is split across three layers, each testing a distinct boundary:

- **Unit tests against recorded upstream fixtures and micro-cases.** Every RPC adapter is tested in CI against recorded
  upstream HTTP responses (requiring no live network access), and every `themis.svcv4` function, door, and workflow
  builder is tested against worked micro-cases. Driving each door from the service's protobuf response message and
  `classify_variant` from the variant's consequence exercises the full path from wire message to scored tally.

- **Agent runs evaluated against expert curations.** Unit tests on `themis.svcv4` only prove that the library matches
  our transcription of the rules. Whether a classification is *right* for a real variant is evaluated by the run-review
  loop, which compares full agent runs against expert-curated worksheets on the reference set
  ([`run-review-loop.md`](run-review-loop.md)). Where a curator's worksheet derives `MIS_PRD` using a different
  predictor than our frozen per-gene policy selects, both choices are valid pre-selected predictors; the run-review
  reader records that **predictor-attributable divergence** with both predictor names and scores rather than marking the
  run wrong (whereas diverging on the policy's *own* predictor is scored as an error).

- **The ClinGen Pilot Calculator oracle.** Because the
  [ClinGen Pilot Calculator](https://calculator.clinicalgenome.org/v4/pilot/ui/classification) evaluates classifications
  client-side in JavaScript, our oracle script fetches its bundle at runtime and executes it in an isolated JavaScript
  context to diff cap tables, class-boundary banding, the missense-vs-splice maximum path, and score clamping against
  `themis.svcv4`.

  Because the oracle requires a JavaScript runtime and live network fetch, it runs as a **manual verification gate
  rather than a CI job**. To prevent silent regressions between manual runs, every intentional divergence between
  `themis.svcv4` and the calculator
  ([`svcv4-interpretations.md`](svcv4-interpretations.md#where-the-standard-contradicts-itself)) is backed by a CI test
  pinning our side of the divergence against the loaded reference. The calculator oracle does not cover per-code point
  lookups (its bundle takes pre-scored code points rather than raw evidence) or the GDV gate (which the calculator does
  not implement); across everything the bundle does compute, `themis.svcv4`'s combining engine matches it outside the
  pinned divergences.

  > **Licensing of the calculator bundle (© Baylor College of Medicine).** The oracle script fetches the calculator
  > bundle at runtime and evaluates it in memory; no code or tables from the bundle are vendored, quoted, or copied into
  > tracked files, apart from noting the numeric ranges on the calculator side of our pinned divergences.

### Proto layout

The wire contract consists of **one `.proto` file per interface** under
[`schema/proto/themis/rpc/`](../../schema/proto/themis/rpc), each in package `themis.rpc.<source>`, plus
[`evidence.proto`](../../schema/proto/themis/evidence/models/evidence.proto) for the value types exchanged across
multiple interfaces.

**A message or enum lives in the shared `evidence.proto` file only when more than one interface exchanges it:**

- `Provenance` and genomic coordinate spans are exchanged by most interfaces (for example, both a ClinVar record and a
  transcript exon are placed by the same genomic span), so defining them in `evidence.proto` avoids cross-importing one
  source's RPC proto into another's.
- The molecular consequence routing enum crosses an even wider boundary: an evidence interface returns it for a variant,
  a curator records it on a worksheet, and the run-review loop compares the two using that single shared enum
  ([`curation-surface.md`](curation-surface.md#one-vocabulary-per-concept)).
- By contrast, the mode of inheritance is not in `evidence.proto` because no retrieval interface returns it in SVCv4's
  vocabulary; it lives in `svcv4.proto`. Coding-coordinate (`c.`) types live in `clinvar.proto` and the transcript
  namespace enum lives in `transcript.proto` because each has a single owning interface. `evidence.proto` declares no
  gRPC service and imports no RPC proto, keeping the dependency graph acyclic.

**Every RPC response layers three kinds of fields** following the protobuf conventions in
[`proto.md`](proto.md#external-json-and-upstream-schemas):

1. **Typed decision-bearing fields.** Any state that downstream code or the caller branches on is strongly typed,
   regardless of how raw its upstream origin is. For example, the ClinVar pool census (`search_term`, `total_count`,
   `fetched_count`, truncation flag) is typed because it determines whether a pool is complete or a prefix.
1. **Untyped upstream pass-throughs (`google.protobuf.Struct`).** Single-source upstream payload fields that Themis does
   not interpret or branch on remain in a `Struct` so the model can read them without brittle hand-written schemas. When
   an RPC composes multiple upstreams, their pass-through payloads stay in separate named fields per upstream (for
   example, `ClinVar.SearchCodingSpan` returns the VariantValidator projection in its own field rather than merging it
   with ClinVar's payload into a single `raw` field), so any field in a replay log can be attributed to its source.
1. **Generated schemas where the upstream publishes a formal schema.** For `ClinVar.DescribeVariant`, the queried
   allele's full VCV record carries rich per-submission observations, assertion methods, and citations governed by an
   official NCBI XSD. Rather than hand-transcribing that schema or collapsing it to a `Struct`, the protobuf message is
   generated from NCBI's XSD in a dedicated repository and consumed as a pinned wheel
   ([`proto.md`](proto.md#generated-upstream-schemas)).

Finally, every response ends with the repeated `Provenance` list. An RPC becomes callable from the sandbox when
annotated with `option (themis.rpc.admits_caller) = CALLER_AGENT` in its `.proto` file, from which the hatch allowlist
and guest stubs are generated ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md)).

## Alternatives considered

### Shape of the service surface

- **A single gRPC service carrying all twelve RPCs.** Rejected on both contract maintainability and naming clarity.
  Putting twelve RPCs and all of their message types into one `.proto` file forces every consumer of a gnomAD ID to
  compile ClinVar's submission model, collapses breaking-change detection into a single baseline across twelve
  independently evolving upstreams, and bloats the file beyond what a reader or model context window should hold. Naming
  also degrades under a single service: three interfaces each define a `DescribeVariant` RPC qualified by their service
  name (`Gnomad`, `ClinVar`, `MaveDb`), whereas a single service would have to bake the source names into the method
  names. Splitting one service and `.proto` file per source aligns the contract boundary with the upstream that owns it
  while still running all nine services in one deployment.
- **Deploying each evidence interface as a separate Cloud Run service.** Rejected because the sandbox's bubblewrap guest
  has no network egress of its own and reaches every tool through the same gRPC hatch; separate deployments would add
  cold starts, container images, and hatch-routing configuration without adding security isolation or improving per-RPC
  failure isolation.
- **Exposing the `themis.svcv4` scoring engine as a gRPC service.** Rejected because rule arithmetic requires no network
  egress or secrets and iterates frequently; wrapping it in an RPC would add a network hop on every re-score and couple
  scoring changes to service deployments.
- **Adding a standalone transcript-inventory RPC.** Rejected for now because `Transcript.AssessExonRelevance` already
  takes the exact gene/exon key that scopes the inventory and already joins the transcript sources by genomic interval.
  Adding a thirteenth RPC would pay the full forwarder, allowlist, fixture, and servicer cost for a second consumer that
  does not exist yet.
- **Fully typing every field of every upstream JSON payload in protobuf.** Rejected because the agent parses raw JSON in
  `Struct` fields reliably; hand-maintaining protobuf schemas for non-load-bearing upstream fields adds churn whenever
  an upstream adds a field. Where an upstream publishes an official schema (such as ClinVar's VCV XSD), we generate the
  protobuf schema rather than hand-authoring it ([Proto layout](#proto-layout)).
- **Letting the model perform the SVCv4 point arithmetic in prose.** In the gene-first assessment run, the model applied
  SVCv4 formulas and tables in prose with no library check. Even though the point total is shown rather than
  load-bearing, the shown tally and derivation lines must still be arithmetic that the curator can trust: a prose tally
  silently drifts on rounding, caps (`NUL` + `SPL` cap, `*_INF` + `CMM` cap), and table boundaries
  ([`../PRODUCT.md`](../PRODUCT.md) §6). Moving the published arithmetic into `themis.svcv4` makes the displayed tally
  deterministic and auditable while leaving the categorical judgements and the verdict reasoning with the analyst.
- **Letting the model choose which in-silico predictor to use per variant.** Rejected because SM6 prohibits choosing a
  predictor after seeing the scores (which constitutes multiple testing across correlated metapredictors). Predictor
  selection is therefore fixed once per gene in advance as frozen policy.

### Identifiers and keys

- **Accepting a positional variant ID on `Vep.Annotate` and routing it to Ensembl's region endpoint.** Although
  Ensembl's region endpoint returns the required predictor scores, accepting positional IDs on `Vep.Annotate` was
  rejected for two reasons: `Variant.Normalize` returns both GRCh37 and GRCh38 positional IDs whose strings do not
  self-identify their assembly (risking silent wrong-build queries), and converting a VCF-style padded indel ID into an
  Ensembl region span introduces a second coordinate normaliser prone to off-by-one errors.
- **Accepting Ensembl `ENST*` accessions on `Variant.Normalize` or `Transcript.GetStructure`.** Rejected because
  VariantValidator — which underpins both canonicalisation and coding-coordinate arithmetic — serves RefSeq coding
  accessions and holds no Ensembl records. The cross-namespace join needed for exon relevance is solved on genomic
  interval coordinates instead, testing inclusion natively inside each namespace.
- **Taking a ClinGen allele ID (`CA*`) directly on `MaveDb.DescribeVariant`.** Rejected for now because a canonical
  nucleotide `CA*` ID matches only nucleotide-level MaveDB deposits, whereas missense and synonymous variants are
  frequently assayed in protein-level deposits keyed on a `PA*` protein allele ID that is not currently surfaced on
  `Variant.Normalize`. Taking the variant expression lets `MaveDb.DescribeVariant` expand both the nucleotide and
  protein allele IDs through the Allele Registry in one place. Surfacing the `PA*` protein allele ID on the
  `Variant.Normalize` response would remove that extra hop, at the cost of a proto field and a per-transcript choice the
  caller then has to make correctly.
- **Accepting genomic HGVS (`NC_*:g.*`) on `MaveDb.DescribeVariant`.** Omitted because no upstream tool in the workflow
  emits genomic HGVS as its primary key, and keeping the accepted input forms small keeps validation errors clear.
- **Using Ensembl's transcript-lookup endpoint for `Transcript.GetStructure`.** Rejected on three counts: it is keyed on
  Ensembl accessions rather than RefSeq, it returns genomic exon bounds without coding (`c.`) coordinates (forcing the
  caller to sum CDS lengths by hand), and Ensembl's transcript alignment can differ from RefSeq's alignment used across
  the rest of the surface.
- **Requiring the caller to pass the premature termination codon (PTC) position into `Splice.PredictSkipOutcome`**
  rather than fetching the transcript sequence. Rejected because the caller cannot determine where a frameshifted
  reading frame hits a stop codon without the nucleotide sequence either; fetching the cached RefSeq sequence from NCBI
  Nucleotide lets the RPC read the actual PTC off the spliced sequence.
- **Enforcing a short character-length cap on positional variant IDs as a syntax rule.** Replaced with a length check of
  its own, which returns a dedicated error message. A tight per-allele character limit rejected valid 1 kb deletions
  returned by `Variant.Normalize` with a misleading "invalid format" error, blocking frequency and splice calls on large
  indels. A well-formed ID of that length is answered: gnomAD sends the ID in a `POST` body and accepts any length
  within the small-variant release, and `Splice.PredictSpliceAi2` computes a score for it. An allele past the length
  bound belongs to gnomAD's structural-variant release, which these RPCs do not serve.

### ClinVar and gene-disease scoping

- **Fetching a gene-wide all-classification ClinVar pool** instead of `ClinVar.SearchCodingSpan`. Rejected because
  SM19's informative-variant rules key on a single codon or exon, and on large genes an all-classification gene-wide
  pool exceeds the fetch bound and truncates before covering the target codon.
- **Sweeping a ClinVar string search across transcript versions** (`.3`, `.4`, `.5`) to find an allele indexed under an
  older RefSeq version. Rejected as the primary lookup route because each version guess costs a rate-limited E-utilities
  round trip, and the motivating `HOXA13` failure is indexed under a repeat notation that no transcript-version sweep
  would generate.
- **Running a fallback string search when the Allele Registry's ClinVar crosswalk is empty**, to catch variants
  classified since the last crosswalk sync. Rejected because it reintroduces the exact string-search hazards that
  motivated identity keying (including NCBI E-utilities tokenising an unquoted HGVS string and matching a *different*
  allele at the same codon) and forces every novelty result to carry an enum explaining which path answered. Crosswalk
  lag is bounded, stamped in `Provenance`, and eliminated completely when moving to the weekly VCV dump.
- **Keeping ClinVar on the live E-utilities query API permanently.** Rejected as an end state because a local index
  built from ClinVar's weekly VCV release resolves truncation, search-term sensitivity, missing pool-wide submission
  detail, unplaced repeat notation, and crosswalk lag simultaneously; what the query API does not cost is any change to
  the RPC surface, which is why living with the query API in the meantime is not a dead end
  ([above](#goal-what-else-has-been-classified-at-this-codon-this-exon-and-across-the-gene)).
- **Scoping `GeneDisease.DescribeGene` by a free-text disease substring filter** and taking the maximum validity across
  matching records. Rejected because substring matching fails silently in three ways: a natural clinical phrasing that
  is not a substring of the curator's label drops the ClinGen curation; a short substring matches multiple distinct
  disease entities and the maximum erases the class cap required by SM21's multiple-disorder rule; and in proto3 an
  empty string is indistinguishable from an unset filter, silently returning the gene-wide maximum by default.
- **Taking the disease as a MONDO ID and matching it in the service**, under the ontology's subclass closure read from
  EBI's OLS: the requested term's own curations, else those of the single curated subtype, else `FAILED_PRECONDITION`.
  Its appeal is a code-side check: an unmatched or ambiguous term raises, whereas a wrong pick from an unfiltered list
  yields a valid gate level without raising. Rejected because the check holds only where the diagnosis and the curation
  sit on the same term. The rule fails or misleads for a curation on a broader term, a stronger curation on a subtype, a
  single subtype that is another disorder, several subtypes and a retired term
  ([above](#goal-is-the-gene-disease-relationship-valid-and-by-what-mechanism)), and a failed request returns none of
  the gene's curations. The match also has no reader in code, and it puts a network call to an ontology service on the
  request path. The audit that the check stands for rests on the classification record instead, which states the
  curation relied on and the reason.
- **Reducing one source's assertions on a record to the strongest classification.** Rejected because GenCC's submitters
  disagree on 5,319 of 15,464 entities, and the strongest of a `Definitive` and a `Disputed Evidence` submission is not
  a statement any submitter made. The same holds for two ClinGen rows on one term and mode, where the later curation can
  be the weaker one, which is why each assertion carries its source's date.
- **Reading GenCC's `Supportive` as the `Limited` gate level.** Rejected because the gate's table is keyed by the levels
  of ClinGen's framework and has no row for it, so the mapping is a guess that caps every such pair at uncertain
  significance. The assertion keeps its classification, and the agent states the level with its reason.
- **Stating each assertion's gate level in the answer.** Its appeal is that the agent reads the level where it reads the
  classification. Rejected because the level is then read off the table in two images that deploy apart, and because the
  agent carries a bare level from the answer to the library, where nothing ties it to the curation it came from
  ([above](#goal-is-the-gene-disease-relationship-valid-and-by-what-mechanism)).
- **Defining a finer harmonised inheritance-mode enum** that splits X-linked dominant from X-linked recessive across
  ClinGen and GenCC. Rejected because ClinGen's undifferentiated `XL` code still cannot map to either split member
  without inventing a subtype, any GenCC mode outside the enum (such as digenic `HP:0010984` on `CLCNKB`) still fails
  the lookup for the entire gene, and nothing downstream requires the service to filter records by mode
  ([above](#goal-is-the-gene-disease-relationship-valid-and-by-what-mechanism)).
- **Stating each curated term's place in MONDO as a fact on its record**: its ancestors, its current label and whether
  MONDO has retired it, written by the weekly refresh job into the reference tables. That passes the test the match
  failed, because it states the ontology's relation and leaves its bearing to the reader, and it needs no network at
  request time. Until it exists the agent states the relation between two terms from its own knowledge, and nothing
  checks that statement. Deferred until a run shows that the agent lacks the relation, at the cost of one more object in
  GCS that the service cannot start without.
- **Mounting the GCS reference bucket via Cloud Run FUSE** instead of using the `google-cloud-storage` client library.
  We chose the client library because it matches repository convention, adds no deploy-time volume mount lifecycle, and
  reads the four small reference files once into memory.

### Start-up and reference data

- **Keeping one instance running.** A minimum of one instance removes the whole cold start for every caller, which is
  more than this design does: besides the two loads it removes the container's start and the Python imports, a median of
  about eight seconds on dev ([Appendix](#appendix-start-up-and-load-measurements)). With an instance always up, both
  loads could also run at start, and a deploy would then prove that the data loads. It costs a standing charge in every
  environment: an idle instance of 1 vCPU and 2 GiB is about US$19 per 30 days at Cloud Run's Tier 1 list rates, and
  Sydney is a Tier 2 region, where the rates are higher. Not taken while the split is enough, because the split costs
  nothing to run. It stays the option to take if the rest of the cold start proves too slow for the web app's literature
  look-ups, and it would cover the first instance only, so an instance added under load would still start cold.
- **Starting the loads in the background once the port is open.** The first caller of `DescribeGene` would then wait for
  the rest of a load and not for all of it. Rejected because the service has CPU only while it handles a request, so a
  background load makes progress only while some other call is being answered, and because every instance would then
  hold 540 MiB whether or not a caller ever asks for a gene or a transcript.
- **A warm-up call from the web app.** The page would call a cheap RPC when it loads, so that the instance starts before
  the curator opens a paper. It hides the start only when the curator pauses first, it does nothing for the agent, and
  it makes the page depend on how another service starts.
- **Lazy imports for the import share of the start.** Python 3.15 can defer a module's import to its first use
  ([PEP 810](https://peps.python.org/pep-0810/)), which would shorten the part of the start that this design leaves
  alone. It is independent of the split and not taken yet: it needs the images on Python 3.15, which waits for 3.15
  wheels of hgvs-weaver and seq-smith. A missing module would also fail on first use and not at start, which is the
  trade described above without a cheap check to keep at start.

### Exon relevance

- **Returning an `All / Most / Few` tier enum on `AssessExonRelevanceResponse`.** Rejected because two of SM18's three
  admission filters state no numeric test or threshold in the standard, and its single quoted pext figure is for an exon
  already settled by the MANE Select rule — leaving the `All`-versus-`Most` boundary uncalibrated. Emitting a tier enum
  from the RPC would encode an invented cutoff as if it were the standard's verdict.
- **Returning a `"no transcript omits the exon"` boolean** instead of the four-outcome transcript inventory. Rejected
  because a boolean reads as a finished `All` verdict, whereas SM18 licenses `All` only together with an expression
  abundance check that the boolean cannot establish. An empty `spans_but_skips` bucket carries the exact same structural
  fact without reading as "the RPC concluded `All`."
- **Renaming the evaluation module's exon-inclusion bucket keys to match the proto enum names now.** Deferred to the
  next evaluation-corpus schema bump: the evaluation module partitions the exact same four outcomes under key names
  pinned by existing reference measurements in the corpus.

### Scale and framework encoding

- **Operating local mirrors of gnomAD and the other per-variant databases now.** Staged behind explicit triggers rather
  than rejected: mirroring hundreds of gigabytes of genomic data to answer a couple of dozen single-variant queries per
  session is unnecessary when live retrievals stamped with `Provenance` are reproducible and the trusted `evidence`
  service egresses normally. The triggers that move a per-variant source to a local mirror are multi-session throughput
  binding against per-IP upstream rate limits, or a hard latency, availability, or offline requirement. ClinVar is the
  one source with its own decided end state (the weekly VCV index above), while the gene-disease reference tables and
  the SpliceAI2 scores sit outside the question because they have no per-variant live API.
- **Remaining on the frozen public Ensembl VEP REST API indefinitely.** Because EMBL-EBI has shipped the final release
  of the legacy Ensembl REST endpoint, its Ensembl release, MANE pairings, and dbNSFP snapshot are frozen and will
  gradually drift from current annotations (making `Provenance`'s release stamps essential). The announced Ensembl
  GraphQL successor is a lookup of pre-computed consequences for *catalogued* variants only — so it cannot annotate
  novel variants — and is scoped to gene and transcript consequences while reporting errors inside HTTP 200 responses.
  The end state for this upstream is therefore a self-hosted `ensembl-vep` deployment, which accepts HGVS directly.
  Nothing forces the move while the frozen endpoint serves.
- **Leaving the clinical and locus codes (`CLN_*`, `LOC_*`) out of `themis.svcv4`** and having a linter require the
  classification document to show per-cell arithmetic in prose. Rejected because only three of the seven codes in SM4
  and SM5 are 2D grids, one is a formula, one ships as an unkeyed value list, and capped code families cannot
  simultaneously satisfy "terms name cells" and "terms sum to the capped total." Having `themis.svcv4` compute the score
  and emit the derivation line retires the prose-math check altogether.
- **Adopting an upstream machine-readable encoding of SVCv4 instead of writing `themis.svcv4`.** No upstream executable
  encoding of the scoring rules exists:
  [`clingen-data-model/svcv4-model`](https://github.com/clingen-data-model/svcv4-model) (MIT) models only the
  *Classification* output structure while explicitly leaving the *Method* model (the rules and thresholds that evaluate
  evidence and produce workflow scores) to CSpec outside that repository and outside GA4GH VA-Spec. In `svcv4-model`,
  scores are bare floats with a single numeric constraint across the model, its classification enum is a placeholder
  without VUS subclasses, its one worked example contradicts its own threshold and cites a nonexistent code, and only
  the clinical workflows are sketched. Meanwhile, GA4GH VA-Spec ships no SVCv4 profile and CSpec's published
  specifications are all ACMG-2015 vintage. When a VA-Spec SVCv4 profile matures, it should be adopted at the output
  boundary where classifications are exported; only CSpec shipping machine-executable SVCv4 rule sets could replace
  `themis.svcv4`'s scoring engine.
- **Naming interfaces for the SVCv4 evidence category (`frequency`, `criteria`) rather than for the upstream source
  (`gnomad`, `cspec`).** Rejected because a caller must know the source's identifier forms, absence semantics, and
  release cadence to interpret the response, and source names remain stable when SVCv4 renames a code or moves a rule
  between supplements. The four interfaces not named for a single vendor (`variant`, `transcript`, `splice`,
  `gene_disease`) are the four that compose multiple upstreams behind one contract.

## Open questions

Unresolved points in this design are listed below; the framework's own contradictions and the clinical readings applied
to them live in [`svcv4-interpretations.md`](svcv4-interpretations.md).

- **Absence carries no coverage distinction.** A caller receiving `NOT_FOUND` from `Gnomad.DescribeVariant` cannot
  distinguish "not observed at a well-covered position" from "position not covered in exomes or genomes," which is the
  distinction rarity evidence (`POP_FRQ`) rests on. Whether absence becomes a typed coverage-annotated field on
  responses whose absence is scored is undecided.
- **Which ClinVar requirement pulls the weekly VCV dump forward first.** Whether NCBI E-utilities can sustain both the
  classified-variant pool behind `*_INF` and SM18's exon-level pathogenic density at usable query cost, or whether exon
  density — a count that must be complete across the gene to be meaningful — triggers the local VCV dump ingest ahead of
  rate limits.
- **Rate limits at multi-session scale.** gnomAD's rate limit is enforced per IP address, and the evidence service's
  calls leave from an address pool that Google shares among Cloud Run workloads
  ([`security.md`](security.md#calls-to-public-hosts)). Concurrent curation sessions that leave from one address share
  one budget, with each other and with any other caller on that address. How many concurrent curators that budget
  tolerates before firing the mirror or self-hosting trigger has not yet been measured.
- Whether NCBI's GRCh38 and the Broad Institute's hg38 file differ outside the pseudoautosomal regions of chrY has not
  been checked. Where they do, a variant that the table lacks has no SpliceAI2 score at all, because the model service
  cannot compute one ([above](#tier-two-computes-what-the-table-lacks)).
- **What the start checks cost on the deployed service.** From a laptop the checks of the gene-disease tables and of the
  release took about four seconds, most of it the set-up of a storage client for each, and about one second once the
  clients were connected ([Appendix](#appendix-start-up-and-load-measurements)). The service sets up one client for all
  three sets. On Cloud Run the credential comes from the metadata server and the bucket is in the same region, so the
  figure should be well under a second, and it has not been measured there.
- **A failed read under hgvs-weaver ends as a variant that could not be placed.** `Variant.Locate` reports, for each
  variant, either its position or the reason it could not be placed, and it takes hgvs-weaver's errors as such reasons.
  hgvs-weaver raises one error for a read that failed and for an accession that the data lacks, and it keeps no trace of
  the cause. So a storage fault during a placement comes back as an unplaced variant, with the error's text, where every
  other read of reference data ends the call `UNAVAILABLE`
  ([above](#a-load-that-fails-is-a-fault-and-the-next-call-tries-again)). Telling the two apart needs a distinct error
  from hgvs-weaver, or readers of the store and the genome that note a failed read for the call that made it.
- **Whether hgvs-weaver-data should check a store apart from opening it.** The service repeats the package's file checks
  at start because the package offers them only as part of opening a store ([above](#what-the-split-gives-up)). A
  function in the package that reads the manifest and checks every file against it, which the package's constructor
  would call, would let the service drop its copy and would keep the two from drifting apart. Checking the key and
  interval tables at start as well would mean reading them, which is the cost the split avoids.

## Appendix: start-up and load measurements

The dev deployment runs the service with 1 vCPU, raised to two while an instance starts. The figures below are read from
the logs of 39 instances that started between 13 November and 10 December 2026, and each of those instances ran both
loads during its start, which is how the loads were timed.

| Span                                                         | Median | Range         |
| ------------------------------------------------------------ | ------ | ------------- |
| Cloud Run starts the instance, to the first successful probe | 11.9 s | 5.7 to 21.7 s |
| Cloud Run starts the instance, to the store's open beginning | 8.3 s  | 2.0 to 16.4 s |
| The store's open                                             | 1.9 s  | 1.6 to 3.1 s  |
| The store is open, to the first successful probe             | 2.2 s  | 1.6 to 5.1 s  |

The second row is mostly the container's start and the Python imports, which the split leaves alone. The service logged
no line for the load of the gene-disease tables, so the last row only bounds that load from above: the row also holds
the registration of the remaining interfaces and up to a second of waiting for the next probe.

From a laptop against the dev bucket, the store opened in 2.6 to 3.4 seconds over three runs, and the tables loaded in
3.4 to 3.8 seconds. The start checks took 3.8 seconds there: 2.1 for the release and 1.3 for the tables, with the rest
spent creating the first storage client. With the clients already connected, the release's checks took 0.8 seconds and
the four metadata requests for the tables 0.25 seconds. These figures leave out the read of the score table's manifest,
which is one more small object. They were taken with a storage client for each of the two sets, where the service sets
up one for all three.

The memory figures are the ones that the deployment's memory limit is sized from
([`evidence.py`](../../infra/themis_infra/evidence.py)): about 390 MiB resident for the parsed gene-disease tables, with
a peak of about 430 MiB while they parse, and about 150 MiB for the store's tables.
