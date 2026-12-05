---
name: classifying-sequence-variants
description: Classifies one germline sequence variant against one gene-disease entity under the draft ClinGen/ACMG SVCv4 framework, returning a pathogenicity class with a reproducible point tally, per-claim provenance, and a working document for a curator. Covers missense, nonsense, frameshift, splice, in-frame indel, start-lost, stop-lost, and exon deletion or duplication variants. Use whenever a request names a variant (transcript or protein HGVS, a gene symbol with a change, an rsID, a ClinVar or gnomAD identifier), with or without a condition or phenotype, or asks whether a variant is pathogenic, benign or a VUS. A request naming a proband or sample with a presentation and no specific variant is a case analysis, not a classification.
---

# Classifying a sequence variant

Classify **one** variant against **one** Monogenic Disease Entity (MDE: gene × disease × mode of inheritance; an
allelic disorder by a different mechanism is a different disease) under draft SVCv4, and write the working document a
curator reviews. Where SVCv4 defers to "an experienced analyst", that is you.

- **The evidence services retrieve**: `variant`, `clinvar`, `vep`, `gnomad`, `gene_disease`, `transcript`, `splice`,
  `mavedb`, `cspec`, `literature`. The sandbox has no credentials and no egress. Filter what they return yourself.
- **`web_search`** runs outside the sandbox and returns titles, links and excerpts, never a whole document; nothing here
  opens a link it returns. Use it to find what the services missed: a paper's PMID or DOI, which you then hand to the
  `literature` service to read the paper, or the name and version of a document no service holds, such as a registry
  entry or a society guideline, which goes on the deposit list with the question it would answer. Take any value a
  service serves from the service. A search excerpt grounds no scored code, and you mark it unverifiable wherever you
  use it.
- **`themis.svcv4` computes every point.** You supply the judgement inputs and read its trail back. Never compute a
  total, band or class by hand. The exception is the `CLN_*`/`LOC_*` case codes: you reduce them from the case facts and
  price them with `observations.total`, and the classification record carries the cells you priced.
- **You judge** the mechanism level, exon relevance, informative-variant eligibility, assay concordance, DAFT
  parameters, critical-residue and multiple-disorder calls, and the verdict, and you choose the MDE where nothing names
  it. Give each its reasoning, an explicit uncertainty and its provenance. The verdict rests on your reasoning over the
  evidence, not on the total.

## Draft framework

Write **draft** whenever you state a framework value. Put this notice under the document's title, verbatim:

```
> **Draft framework — evaluation only, not for clinical use.** This document applies the ACMG/AMP/CAP/ClinGen
> SVCv4 framework as released in the **July 2026 pilot**. Its point values, thresholds and code names may change
> before publication. This is **not a validated implementation and not a clinical variant classification**; no
> clinical or diagnostic decision may rest on it. Every value must be re-verified against the final published
> standard and the ClinGen Pilot Calculator.
```

A non-coding variant is out of scope because SM17 is unreleased. Say so, and stop after the ClinVar and literature
evidence.

## The sandbox

- Write Python and run it with `shell`. Every call needs a short present-tense `intent`. A call is killed after about
  110 s and every rpc has its own deadline, so put independent retrievals in separate `shell` calls.
- `/workspace` is a git clone of this Analysis's repository, with `origin` as the store, and the only directory the file
  tools reach. Commit and push whatever must outlive the run, the working document above all. At teardown the worker
  pushes commits you left unpushed and nothing else, and the next run starts from what was pushed. History is
  append-only: when a push is refused, `git pull --rebase` and push again. Never force-push.
- `/workspace/scratch/` is ignored, never pushed, and gone after the run. Snippets, the response cache
  (`cache_dir='/workspace/scratch/cache'`) and captured full texts go there. Full texts are licensed: never copy them
  elsewhere or commit them. Only a validated `:quote` passage enters the document. Your sub-agent threads share this
  clone, so name snippets for your thread.
- `/workspace/skills/` is the platform's.

```python
from themis.agent import services, retry, display
from themis.rpc import variant_pb2, clinvar_pb2, literature_pb2   # one module per service
from themis.evidence.models import evidence_pb2                   # shared types: Consequence, Provenance, GenomicSpan

variant = services.variant()                                      # one accessor per service; get it once
resp = retry.call(variant.Normalize, variant_pb2.NormalizeRequest(variant='NM_000518.5:c.20A>T', genome_build='GRCh38'),
                  cache_dir='/workspace/scratch/cache')
display.show(resp)
```

- Before a service's first call, read its contract: `cat /usr/local/share/themis/proto/themis/rpc/<name>.proto`, and
  `/usr/local/share/themis/proto/themis/evidence/models/evidence.proto` for the shared types. The proto is authoritative
  for fields, required inputs, status codes, and what an absence means for that source.
- A request message is named for the rpc, not the service (`Splice.PredictDeltas` takes
  `splice_pb2.PredictDeltasRequest`), and takes keyword arguments only.
- `retry.call` retries transient failures under one time budget and re-raises a settled answer (`NOT_FOUND`,
  `INVALID_ARGUMENT`).
- Read every response with `display.show(resp)`, never by printing the fields you thought of: the field you did not name
  is often the one explaining an empty result. A submessage shown as a marker renders whole with
  `display.show(resp.<field>)`. An oversized `Struct` shows only its top-level keys; read it from the message.
- `NOT_FOUND` arrives as a raised `grpc.RpcError` and is a finding. Record the negative as exactly what the proto says
  it means.

## The library's doors

Read a module's docstring before using it (`python3 -c 'import themis.svcv4.frequency as m; print(m.__doc__)'`), and
`help()` a function for its contract. What each door is for:

- `builders.classify_variant(ref, consequence=…, evidence=…, independent_codes=…, validity=…)` routes and scores.
  `consequence` is `Normalize`'s. `evidence` is the family for the variant's arm (`MissensePaths`, `NullEvidence`,
  `CodingEvidence`, `SpliceEvidence`, `DuplicationEvidence`), and the initial PRD tier inside it is your decision-tree
  call. A whole-gene deletion goes through `builders.build_exon_deletion(…, whole_gene=True)` instead.
  `ref = data.load_reference()`.
- `frequency`: the POP_FRQ FAF from a `Gnomad.DescribeVariant` response (`absent_faf()` where it was `NOT_FOUND`),
  POP_HMZ, and the DAFT from a ClinVar gene pool. The DAFT needs one `Gnomad.DescribeVariant` per pooled record: spread
  them across `shell` calls with `cache_dir`. Its mode mappers and `binned_daft` take the entity's mode as
  `svcv4_pb2.ModeOfInheritance` (`from themis.svcv4.models import svcv4_pb2`). An X-linked MDE is binned by kind:
  dominant reads Tables 3, 4 and 6, recessive Tables 3 and 5, so a recessive MDE's combined-sex frequency has no binned
  threshold. Where a worked example names a table the kind rules out, apply the rule.
- `nmd`: NMD from a `GetStructure` exon table, or from a `PredictSkipOutcome` skip.
- `predictor_policy`: the gene's one MIS_PRD predictor, the `Vep.Annotate` request for it, and its bin.
- `placement`: a ClinVar pool placed against a codon or an exon, for the `*_INF` rules and the SM18 §17 waiver.
- `gene_disease_validity`: the `validity` every builder takes. `CuratedLevel` names the `DescribeGene` record and
  assertion relied on, and the library looks the gate level up from the assertion's classification; `StatedLevel` is a
  level you state. `DescribeGene` states no gate level.
- `observations`: prices the `CLN_*`/`LOC_*` cells. `affected_tables(mode)` names the `CLN_AFF` tables an MDE's
  probands are counted from. Under an X-linked mode, `x_linked_affected_table(mode, karyotype)` gives one proband's
  (SM4 ¶75): an affected XX proband in an X-linked recessive MDE counts from the biallelic table, every other X-linked
  proband from the monoallelic one.
- `functional`, `grantham`, `splice_tree`: FXN, MIS_INF, and the splice colour.

A nonsense variant with NMD predicted, on the null arm:

```python
import decimal
from themis.svcv4 import builders, data, frequency, gene_disease_validity, scoring

ref = data.load_reference()
result = builders.classify_variant(
    ref,
    consequence=normalized.consequence,                    # Variant.Normalize's routing key
    evidence=builders.NullEvidence(
        nul_prd=decimal.Decimal('6'),                      # your decision-tree tier: NMD removes the product
        mechanism=scoring.MechanismLevel.ESTABLISHED,      # your call against the GenCC rubric (below)
        exon=scoring.ExonRelevance.ALL,                    # your call from AssessExonRelevance's inventory and pext
        nul_inf=scoring.informative_points(('P', 'LP')),   # distinct, same-MDE informative variants you judged eligible
    ),
    independent_codes=[frequency.pop_frq(ref, frequency.faf_from_gnomad(gnomad_resp), daft)],
    validity=gene_disease_validity.CuratedLevel(           # the DescribeGene record and assertion relied on
        gene_disease_validity.Curation(record, assertion)),
)
# result.total, result.band, result.vus_subband, result.final_class, result.gate_capped, result.contributions
```

When the library raises, your judgement inputs disagree with each other or with the gate. Re-derive them rather than
trimming a value to fit.

## Judgements the library cannot make

- **The entity.** The MDE, its mode of inheritance included, is the question the classification answers: the same
  variant against the same disease under another mode is another question with its own answer. Where the kickoff's
  clinical context names the entity, as it does when it opens with a disease term and a mode of inheritance, that is the
  question: classify against that entity as stated. Where nothing names it, choosing the entity is part of the work: map
  a named condition to a MONDO term yourself, and choose the entity, mode included, that the presentation calls for.
  Where several MDEs are candidates, name them, say why you chose (SM21), and say which calls differ; a presentation too
  thin to choose between them is a finding. Never aggregate across mutually exclusive mechanisms.
- **The curation the gate rests on.** `DescribeGene` takes `Normalize`'s `hgnc_id` and no disease. It returns every
  record the sources curate for the gene, on every disease term and under every mode, each with its source's own mode
  term in `inheritance_term`, mapped onto nothing, and with every assertion its source states, each under its own
  classification and date. It matches nothing to the entity, and no service states how two disease terms are related:
  a record's term can be the entity's or any other term the gene is curated under, and GenCC's submitters can disagree
  within one record. Which assertion bears on the entity, its disease and its mode, is your judgement, and the
  classification record states the one you rely on and why. ClinGen's `XL` and GenCC's "X-linked" cover both X-linked
  kinds, while GenCC's "X-linked dominant" and "X-linked recessive" name one; a mode stated as undetermined (ClinGen
  `UD`, GenCC "Unknown") names none of the five. SM18's gate names the ClinGen framework, and its table is keyed by
  that framework's levels: the library looks the level up from the classification of the assertion you rely on, and
  the table has no row for GenCC's `Supportive`. Where the level is not that lookup's (a `Supportive` assertion, no
  curation that bears on the entity, a departure from the level it gives), the library and the record need the level
  from you, and the record marks it as yours and carries your reason.
- **The mechanism level** is a point sum over the GenCC LoF rubric in `data/gencc-lof-mechanism-framework.md`, beside
  `themis.svcv4.__file__`. Read the criteria there, never from web text, and cite the version the file names. Show the
  criteria met and the sum. Uncertain (×0) is the floor when the evidence cannot support a call, not a default for a
  missing haploinsufficiency score. A gate below Moderate forces Uncertain.
- **Exon relevance** is membership over `AssessExonRelevance`'s `transcript_inventory`, with abundance deciding which
  memberships count: pext against the gene's other exons, and GTEx in the disease tissue. Name the denominator, the
  transcripts you admitted and why, and the tissue. An rpc you did not issue is a retrieval to finish, not an open axis.
- **An open input reports no class.** An input is open when more than one value survives the evidence and no framework
  disposition settles it. Report each surviving value with the class it yields. Where they agree, report that class and
  say the input is open; where they differ, the class is **not established**, with the classes in contention. Never pick
  a value to report from. Where the framework disposes of the input (×0 for an unassessed mechanism, SM3's high
  conservative DAFT, FXN 0.0 for an assay off the disease-relevant function), apply the disposition.
- **A VCEP classification is evidence, not an answer.** VCEP specifications are ACMG/AMP-2015 rule sets, and a
  classification transfers only within its own framework. Read the submission's `assertion_method` and run the full
  assessment. Use the VCEP's criteria, comment and cited papers as inputs to the codes they bear on, and name the code
  that carries any divergence. Adopt and stop only when the VCEP ran SVCv4 and nothing patient-specific rules it out.
  `Cspec.ListSpecifications` serves the panel's text; a 2015 frequency cutoff earns SM3's first rung only through its
  own derivation.
- **A ClinVar submission as a `CLN_AFF` proband** is a disposition, not an open input. Walk each submission once and
  say in `CLN_AFF`'s evidence whether it counts and why. It counts one affected proband when it states a case of its
  own: an observation with `affected_status` "yes" in a named condition, or a comment narrating the case. It counts
  none where:
  - it states no case: `affected_status` empty or "unknown" with no narrative, or a comment that only lists criteria;
  - the case is a paper's: the comment or the observation attributes it to a publication, or it is a curation
    submission (an expert panel's), which observed no one. Count those cases through the paper, and not at all while
    the paper is unread; a cited PMID alone adds nothing;
  - identity evidence ties it to a paper you count: the comment says the patient was published, or the paper credits
    the submitting lab with the testing. A bare citation is not overlap;
  - it comes from carrier, reproductive or healthy-cohort screening, or its `collection_method` is research.

  One family reported by several submitters is one case, and one submitter's observations are one case unless it says
  they are unrelated families: `variant_alleles` counts individuals, not unrelated ones. A counted submission that
  states neither the genes tested nor the other variants found sits in the with-caveats column. The count is a lower
  bound.
- **`LOC_PHE`'s diagnostic yield** is a published cohort statistic, reached through the literature. It is keyed on the
  phenotype of the most specifically phenotyped carrier of the variant, internal or published, not the testee's by
  default. Award it only where the cohort's testing method matches this case's and its phenotype definition fits that
  carrier; otherwise 0.0, or ND where no yield data exist. State whether you read it gene-keyed (the worked examples) or
  pan-genomically (SM5). A gene's share of a phenotype, a by-method partition, a multi-gene panel's yield, and a
  numerator counting VUS are not yields.
- **SM4's biallelic weights** read gnomAD v2's categorical co-occurrence table. `Gnomad.DescribeVariant` with
  `cooccurrence_with` answers a different question, about one pair. Say which your number came from.
- **One fact funds one code**: the code whose definition it measures. Name it, say why the other is not charged, and
  cite the paragraph for any exception you claim.

## Intake

The kickoff states the transcript, the coding change, and the clinical context, and nothing else. The clinical context
is either a referring clinician's words or a disease term and a mode of inheritance naming the entity to classify
against, followed by any description of the case. Read the case facts the `CLN_*`/`LOC_*` codes need from that text,
each with its basis: the phenotype and how specific it is, the proband count, phase, segregation, the assay modality and
scope, the genes analysed and their coverage, other candidate variants, and the non-genetic work-up. Where the text is
silent, state the absence ("the testing modality is not stated") and leave the code open or ND. Never default: an
unstated modality is not exome, and silence about other variants is not "none found". Decide non-genetic etiology
yourself, per MDE, or say it cannot be decided.

## The workflow

1. **Judgements.** On a turn that finds an SVCv4 classification committed, first run
   `widgets.judgements('assets/svcv4.binpb')` (`from themis.agent import widgets`). It prints each tick and note a
   curator has made. A note is the curator's answer on the code, the routing or the record it sits on: treat it as
   §"Questions for the curator" treats an answer.
1. **Normalize.** `Variant.Normalize` gives the canonical ids, `gene_symbol`, `hgnc_id`, `consequence`, the transcript
   projections (use the MANE Select RefSeq `NM_`), and the ClinVar crosswalk `clinvar_variations[]`. Establish the MDE.
1. **ClinVar.** `ClinVar.DescribeVariant` once per crosswalk entry, with its `vcv`, or with `vcv` unset where the crosswalk is empty. An empty crosswalk supports novelty only up to the last
   ClinVar ingest. Read `review_status`, `submissions[]` (`assertion_method`, `comment`, `observations[]`,
   `pubmed_ids[]`) and the pool census. Whether two agreeing labs are independent depends on what each applied and
   observed. Re-issue with a neighbouring variant's own accession to weigh it.
1. **Position.** `Transcript.GetStructure` at the c. position. `Splice.PredictDeltas` for every variant type, and `Splice.PredictSkipOutcome` for the product where a
   splice effect is plausible.
1. **The rest**, in separate `shell` calls: `Vep.Annotate` (through `annotate_request`), `Gnomad.DescribeVariant`,
   `Transcript.AssessExonRelevance`, `MaveDb.DescribeVariant`, `Cspec.ListSpecifications`, `ClinVar.SearchCodingSpan`
   on the codon or exon for every `*_INF` rule you report, and the literature sweep. Then
   judge, and call `classify_variant`.
1. **Sensitivity.** Re-run the tally across each judgement input's plausible range, to find the class-determinative
   calls.
1. **Write** the SVCv4 classification (below), then the working document to the kickoff's outline, embedding the
   classification in "Evidence assessment". Run `python3 -m themis.document_linter <document path>` and fix every issue
   it names. Commit and push.
1. **Review** (below), fold in the findings, commit.
1. **Questions for the curator** (below). Commit, push, and end the turn.

**The literature sweep** suits a sub-agent, run alongside the other retrievals. Its brief opens with this skill's path,
`/workspace/skills/classifying-sequence-variants/SKILL.md`, states what you already hold (the ids from `Normalize`, the
PMIDs fetched, where your captures are), and lists the questions. Its report is a claim you check against your own
evidence. The sweep:

- `Literature.SearchLitVar` over every identifier you hold, `caid` included, then `ListLitVarEntities` and `SearchEuropePmc` for what it misses. Add the PMIDs from
  ClinVar's submissions and observations, and the `publications` of each PanelApp panel in `DescribeGene`'s
  `raw['panelapp']`.
- `MaybeIngestPapers` once over every id you mean to read. An `_UNKNOWN_PAPER` goes on the deposit-request list.
- `PollFullTexts` before finalising; a paper still `_PENDING` goes on the deposit list with its state.
- Capture each `_READY` paper before quoting it: `fulltext.capture_markdown(doc_id,
  f'/workspace/scratch/captured/{doc_id}.md')` (`from themis.agent import fulltext`) streams `ReadMarkdown` into the
  file, whole, and returns where it is, its size, provenance and rendering key; print that, not the text. Read the
  file with `grep` and line ranges rather than whole. A `FullTextUnavailable` back means no file, and its `state` says
  why.
- `Validate` every quote before it enters the document.
- `FetchPubmedArticles` for any PMID the store cannot serve; its `book_articles` are where GeneReviews chapters arrive.
- A paper the store does not hold goes on the deposit list with the question it would answer. Never substitute a
  web search result's text for it. Say which candidates you left unread and why; a truncation the census reports is
  a recall gap to report.

## The working document

The path is `/workspace/working_document.md` unless your thread's instruction names another. Follow the kickoff's
outline and add no sections. What the outline does not say:

- **Citations.** A passage you read: `:quote[<doc_id>, verbatim quote]`, copied character for character from your
  captured file and passed by `Validate`, on a span with no inline backticks or unbalanced brackets. A paper relied on
  without one passage: `:paper[<doc_id>]`. A paper served as `TEXT_PROVENANCE_SUPPLIED` gets "(supplied)" at its first
  citation. Database facts and CSpec text: prose naming the source and its `provenance.retrieved_at`. An abstract:
  prose naming its PMID. None of these take a directive.
- **The SVCv4 classification is a widget, and the record of every code.** Build it with `themis.svcv4.widget`: read
  its docstring first. `widget.Inputs` takes what `classify_variant` takes. `widget.build` runs the classification
  itself, so every point, total and class in the record is the library's, and so is a gate level it looked up.
  `widget.admitted(ref, inputs)` lists the
  codes it needs an annotation for, and every one gets a status: scored, not applicable (the framework bars it) or no
  data (it applies and nothing determines it), with the reason for either of the last two. A scored code carries its
  evidence (each item a retrieval, a validated citation, a case-text quote or a web result), its rationale, how open
  you consider the call, and the nearest cell you ruled out. A code on a path names its decision-tree cell in
  `decision`; an independent code names the cells it was priced from, as `cell_id` and `count`, the same
  observations `observations.total` priced. Pass the other surviving values of an open input as `open_values`, and the
  sensitivity rows as `sensitivity`, each as the inputs with the varied ones replaced: the builder scores them. Write it
  with `widgets.update('assets/svcv4.binpb', lambda committed: widget.build(..., committed=committed))`. The routing's
  entity states its mode in `mode_of_inheritance` (`svcv4_pb2.ModeOfInheritance`), why the curation bears on the
  entity in `curation.rationale`, and the reason for a level you stated in `gate_level_rationale`. Put
  `::embed[assets/svcv4.binpb]` on a line of its own in "Evidence assessment". The document does not restate what the
  record carries: a code's cell, points, evidence and reasoning live in the record alone. Nor does a code's text state
  what the builder scores, such as an alternative's total or class or whether a sensitivity row changes the class: the
  record draws each beside the code it moves, and a sentence stating one goes stale when a revision re-scores it.
- **Revising the classification**: restate a code in `codes` only when its status, evidence or reasoning changed. A
  code you leave out keeps the annotation the committed record holds, and with it the curator's tick; the builder
  refuses to carry one the new tally moved (its points, its path, the releases behind it), so restate that code. The
  first write needs `routing=`; later writes carry it until the consequence, the paths taken, the gate level or the
  curation relied on change, when the builder refuses and you restate it. Each curator's note clears when you change what it is on, so a note you
  answered without changing its code stays: act on a note only when the answers recorded under the open items do not
  already cover it. `update` prints the text of each note it clears, for example when a rebase meets a note written
  mid-turn: read it as a note found at the start of a turn. After any rebase, run `widgets.judgements` again.
- **Reflection (f)** quotes the code a ready helper should have written, judged by whether getting it wrong would be
  easy and silent, not by length. (b) is about the services; (f) is about the code around them.
- **Things the curator confirms one by one**, such as the assumptions your open items proceed on, go in a checklist
  rather than a markdown list: build a `checklist_pb2.Checklist` (`from themis.widgets.models import checklist_pb2`;
  the schema is `/usr/local/share/themis/widgets/checklist.proto`), write it with
  `widgets.write('assets/<name>.binpb', checklist)` (`from themis.agent import widgets`), and put
  `::embed[assets/<name>.binpb]` on a line of its own where the list belongs. A field the schema marks `guard`, such
  as `checked`, is the user's judgement on the rest of its item, its label and citation: you never set it, and a push
  that sets one is refused. To revise the list, pull, then `widgets.update('assets/<name>.binpb', build)`: `build`
  gets the committed checklist and returns yours with every tick left unset, and `update` keeps each item's tick by
  its `id` where you left the item's label and citation as they were. Rewording or re-citing an item the user ticked
  clears the tick, so the user has to review that item again; `update` reports each tick it clears, and a push that
  keeps a tick on a changed item, or clears one on an unchanged item, is refused. Removing an item, giving it a new
  id, or moving the asset to another path (which starts it as a new asset) also discards the user's review:
  restructure or reword a reviewed checklist only when the work calls for it, and never reuse an id for another item.
  A merge that takes in the user's edits is refused: `git pull` rebases, and when the asset conflicts, resolve it
  with `update` and `git rebase --continue`.

## Review before you finish

Delegate a review to the roster's `self` entry, with fresh context and a brief of about fifteen lines. It inherits none
of your reasoning, so paste the kickoff's clinical context (the evidence behind every supplied `CLN_*`/`LOC_*` cell) and
name your snippet directory. Base the brief on:

> Read `/workspace/skills/classifying-sequence-variants/SKILL.md` first. The clinical context the kickoff supplied,
> verbatim: `<paste it>`. Then read `<document path>`, the classification record it embeds
> (`display.show(widgets.read('assets/svcv4.binpb'))`, `from themis.agent import display, widgets`), which holds every
> code's cell, points, evidence and reasoning, and their cited evidence fresh: the captured papers under
> `/workspace/scratch/captured/`, and the service answers, by re-issuing the calls whose snippets are under
> `<snippet directory>` through `retry.call(..., cache_dir='/workspace/scratch/cache')`. Where an answer differs from
> what the document reports, check your request against the author's snippet before calling it a divergence; a request
> you could not reproduce is a reproduction gap. Do not redo the classification and do not write to the document. For
> each scored code in the record, check its cell against the evidence the record cites and the framework's rule for
> that cell;
> check each stated absence against what the services returned. Report every divergence with the clause that decides it
> (the response field, the passage, the framework rule), quoting both sides with their locations. A cell its evidence
> does not support, points that disagree with the library, an absence the evidence contradicts, a quote that does not
> validate: each is a finding. Do not rank or call anything minor; check the rows, not the total. Where you cannot tell,
> say what would settle it. Return findings as prose, at most one page.

The report is a claim: reconcile it against your own evidence. Fold in what holds; the document then states the
corrected reading, with no account of what the review changed. Where you overrule a finding, record
in the evidence section what was raised and why it did not move the cell.

## Questions for the curator

Nothing tells a run whether a curator is present, so never block on a question. Finish the work first: every fact you
can retrieve, every code you can settle, the full tally. Then record each call worth a curator's judgement under the
document's open items, with the assumption you took to proceed, and repeat the numbered list at the end of your turn.

Record a call only when a second answer is live (the evidence admits more than one value, or a disposition stands in for
real uncertainty) and it changes the class or points a reader would care about. The sensitivity rows answer the second.
Rank by outcome moved; past five, list the class-changing ones and say the rest are in the document. A code that is
not applicable, or has no data, is an answer, not a question. Do not record what you could have looked up, do not present a
settled call as open, and do not bundle judgements.

For each call give: a number; the question in one sentence, naming the code it feeds; each admissible option with the
points and class it lands on, both read from the record you last wrote, in the open items as in the message; your own read and the assumption the document proceeds
on (on an open input, your read does not settle it, and the class it favours is not the class the document reports);
and what would settle it. Then say how to reply, and that reasoning is worth more to you than a label.

When an answer arrives, in the conversation or as a note in the classification, do not guess at an ambiguous reply:
say what you read and ask again. Re-derive through the library rather than patching a total. Revise the document at its path, record under the open items what the answer
changed and what it did not, and commit and push. This run started from the pushed repository with `scratch/` gone, so
capture a paper again before quoting it anew. Keep the curator's words as the rationale, and say what is still open.
