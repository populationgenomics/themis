# Design: Analysis scenarios

**Related:** [`workspace-model.md`](workspace-model.md) (the Analysis entity this shapes);
[`workbench-navigation.md`](workbench-navigation.md) (the pages that render these); [`proto.md`](proto.md) (schema and
binary serialization); [`frontend-framework.md`](frontend-framework.md) (the BFF that renders the kickoff and persists
the inputs); [`migrations.md`](migrations.md) (the deploy ordering that migration `0008` runs under);
[`agent-runtime.md`](agent-runtime.md) (the agent that every scenario runs, with its skills and its tool surface, and
how an Analysis's model and effort are applied); [`conversation-view.md`](conversation-view.md) (where the kickoff turn
is read back); [`document-widgets.md`](document-widgets.md) (the widget framework that the two widgets of a case
analysis are built on); [`access-control.md`](access-control.md) (families in the sample registry, and the data scope
that bounds what an Analysis's agent reads); [`family-data.md`](family-data.md) (how the agent reads a family's records
and files).

## Overview

In the workbench, an Analysis can investigate a single coding variant, a family's case, or an exploratory question
([`workspace-model.md`](workspace-model.md)). Starting every Analysis from a single free-form prompt box left required
identifiers unchecked before a run began, made two runs of the same case comparable only by coincidence, and forced
every UI surface to title an Analysis using the opening characters of a clinical vignette.

This design replaces the free-form prompt with typed **scenarios**. Creating an Analysis fills in a scenario template,
represented on the wire and in Cloud SQL as a protobuf `oneof` (`AnalysisInputs` in
[`workbench.proto`](../../schema/proto/themis/workbench/models/workbench.proto)). When the backend-for-frontend (BFF)
creates an Analysis, it persists `AnalysisInputs` as a single binary protobuf column and renders the opening user turn
of the Analysis's conversation from those inputs ([`kickoff.ts`](../../apps/web/src/server/kickoff.ts)). Every UI
surface—the Project page's list, the Analysis page app bar, and page titles—derives its labels deterministically from
the stored `AnalysisInputs` through one shared module ([`scenario.ts`](../../apps/web/src/lib/scenario.ts)).

One scenario, case analysis, works on a family's case. It names the family by the id that the site's sample registry
assigns it, and its request carries no proband and no clinical context, because the registry already records who is
affected and with what. A case analysis ends in a ranked list of candidate diagnoses: at most ten entries, each holding
the diagnoses that the agent claims together, usually one. The list holds weak candidates beside strong ones, and it
says how strong each is. An entry rates how well its diagnoses fit the recorded phenotype, a diagnosis rates the
evidence that its variants cause the disease, and the list as a whole states an outcome, such as that its first entry is
a strong candidate. Classifying a candidate variant under the SVCv4 framework is no part of the scenario. It is the work
of a variant classification, which a curator starts as an Analysis of its own.

The working document of a case analysis opens with two widgets, Case and Candidates, which were designed with the
analysts who read them. An analyst should get up to speed on the case and on the result in one scan, and then open the
evidence wherever they doubt it. Each widget is drawn from a typed record that the agent writes, so a curator reads the
same form for every family and a tool reads the same record without parsing prose. The records divide their content by
who can vouch for it. The agent writes judgement: the ranking, the ratings with their reasons, the reasoning behind each
entry. Facts about a variant or a gene are fetched by code from the family's annotation tables and the evidence
services, and each is stored with its source. Facts about the family are in no record at all, because the workbench
reads them from the registry when it draws a widget. A curator's own judgements, such as a verdict on an entry, are
fields that only a curator can set.

## Background

[`workspace-model.md`](workspace-model.md) defines an Analysis around a specific clinical focus: variant-led, case-led,
or cohort-led. Collapsing those distinct workflows into an unstructured chat prompt meant the platform had no record of
which clinical object an Analysis was about.

Creating and displaying an Analysis spans the browser form and the server layer
([`frontend-framework.md`](frontend-framework.md)):

- The **create composer** ([`apps/web/src/app/project/`](../../apps/web/src/app/project)) is the form on the Project
  page where a curator chooses a scenario, enters its fields, and starts an Analysis.
- The **BFF** is the Next.js server layer ([`data-plane.ts`](../../apps/web/src/server/adapters/live/data-plane.ts) and
  [`sql.ts`](../../apps/web/src/server/adapters/live/sql.ts)) that validates the request, stores the Analysis row in
  Cloud SQL, stores the rendered kickoff for the agent to pick up
  ([`session-store.md`](session-store.md#inbound-messages)), and renders the pages that list and open Analyses.

## Non-goals

- **Cohort-query scenarios in this initial set.** Cohort-query analyses belong to the broader workspace model
  ([`workspace-model.md`](workspace-model.md)), and adding a new scenario later only requires adding a `oneof` branch
  and its switch arms (§"Identity is derived"). This document scopes the initial set to single-variant classification,
  case analysis, and free-form exploration.
- **Renaming an Analysis.** Every surface derives the Analysis title from `AnalysisInputs`, which the BFF writes once at
  creation time (§Storage). If a curator enters the wrong transcript or family id, they create a new Analysis; adding a
  rename path would require a read-modify-write cycle on an immutable payload whose only reader is the naming surface.
- **Resolving the identifiers.** Whether a transcript exists, is versioned, or carries the coding change it is paired
  with—or whether a family id names a family in the Project's dataset—is the run's business and never the boundary's.
  That is a permanent split, not a gap: resolution needs the data sources the run has and the boundary does not.

## Design

### A scenario is a template; creating an Analysis fills it in

A **scenario** is the platform's unit of specialization ([`PRODUCT.md`](../PRODUCT.md) §4). Every scenario runs the same
agent with the same tool surface, so a scenario specializes an Analysis through its guiding prompt and its kickoff. The
guiding prompt is a skill, and the agent's definition carries it beside the skills of the other scenarios
([`agent-runtime.md`](agent-runtime.md)). The opening kickoff turn names the task and carries the working document's
section outline (§"The kickoff text is rendered, not stored").

To run one of those specialized workflows on a specific case, the curator must supply the instance data that the
workflow operates on. A scenario therefore also defines a **template**: a fixed set of input fields that the create
composer asks the curator to fill in, and that the guiding prompt in the agent's definition expects to receive in the
opening turn.

An obvious way to represent the chosen scenario and its inputs is a scenario enum alongside a flat struct of optional
fields. That representation breaks as soon as a caller sets the enum to `VARIANT_CLASSIFICATION` while omitting `hgvs_c`
or leaving `family_id` populated from another scenario; every consumer then has to validate that the populated fields
match the enum.

Instead, [`workbench.proto`](../../schema/proto/themis/workbench/models/workbench.proto) models `AnalysisInputs` as a
required `oneof scenario`, with one message type per scenario:

```
Composer (composer.tsx)
  variant: "NM_001382309.1:c.332del"
  clinicalContext: "Proband with global developmental delay and hypotonia; de novo."
        │
        │ splitVariant() -> CreateAnalysisRequest { project_id, inputs }
        ▼
BFF (data-plane.ts)
  inputs.scenario = variantClassification {
    transcript: "NM_001382309.1",
    hgvs_c: "c.332del",
    clinical_context: "Proband with global developmental delay and hypotonia; de novo."
  }
        │
        ├──── kickoffText(inputs) (kickoff.ts)
        │       └──► Kickoff stored for the agent (opening user turn + outline)
        │              └──► Read back as the first turn in conversation-view.md
        │
        └──── toBinary(AnalysisInputsSchema, inputs) (sql.ts)
                └──► Cloud SQL `analyses.inputs` (bytea)
                       └──► Decoded on read and projected via scenario.ts
                              ├──► Project page group ("NM_001382309.1:c.332del") and row (context)
                              └──► Analysis page app bar ("NM_001382309.1:c.332del" / "Variant classification")
```

Putting the fields inside the `oneof` branch binds the scenario choice and its required inputs into a single structure.
Which `oneof` member is set identifies the scenario, and the fields inside that member hold what the curator entered.
There is no separate enum to drift out of sync with the payload, and no way to name a scenario without supplying its
message.

### The three scenarios

The model defines three scenarios, each a member of `AnalysisInputs` in
[`workbench.proto`](../../schema/proto/themis/workbench/models/workbench.proto).

- **`variant_classification`** (`VariantClassificationInputs`) classifies one coding variant within a clinical picture:

  - `transcript` and `hgvs_c` hold the transcript accession and the coding change against it (for example,
    `NM_001382309.1` and `c.332del`). Curators copy and paste a variant identifier as a single string such as
    `NM_001382309.1:c.332del`, so the create composer presents a single `Variant` input field and splits it on the first
    colon via `splitVariant` in [`scenario.ts`](../../apps/web/src/lib/scenario.ts). The protobuf model stores
    `transcript` and `hgvs_c` as two fields so downstream tools that resolve the transcript and the coding change
    separately receive pre-split values. Both fields are public nomenclature and carry no patient-identifying
    information.
  - `clinical_context` holds the free-text clinical summary (phenotype, inheritance, and excluded candidates).

- **`case_analysis`** (`CaseAnalysisInputs`) analyses the case of one family and ranks the candidate diagnoses it finds
  (§"Case analysis"):

  - `family_id` names the family by the id that the site's sample registry assigns it. That id is unique across the
    registry, and it carries nothing that a submitting institution chose. It is path-safe, which means 1 to 64
    characters of letters, digits, `_` and `-`, because a family's files reach the agent under a directory named by this
    id.
  - `kickoff_body` is optional. It holds the body of the kickoff, which is everything after the first line, where the
    creator edited the default (§"The kickoff text is rendered, not stored"). The editable body is a testing aid for
    maintainers. An Analysis created with a stated body was not given the scenario's kickoff. This doc says that a
    creator cannot state a focus or a clinical detail at creation, that two runs of a scenario are comparable, and that
    the kickoff of a case analysis closes with the outline. Each of those statements holds for an Analysis whose inputs
    state no body, and the stored inputs show whether an Analysis states one.
  - `family_external_id` is optional. It holds the family's external id as the creator stated it when the Analysis was
    created. An external id is what the submitting clinic or laboratory calls the family, and a curator knows the family
    by that name alone (§"The clinical picture is read from the registry"). The field is a label for the people who read
    the Project page and the Analysis's title, which show the family's name from the stored inputs as they show every
    other scenario's identity (§"Identity is derived"). `family_id` stays the key. The data scope, the kickoff's first
    line and the names of the family's files are built from `family_id`, and nothing is built from the name. The BFF
    stores the name as the request states it and checks it against nothing, as it looks nothing up for `family_id`. A
    creator that has the family's name sends it. The run-review harness ([`tools/run_review`](../../tools/run_review))
    is a tool that creates Analyses from the registry's id. Before it creates one, it asks the BFF for the listing of
    the Project's families and sends the external id that the listing gives for its family. An Analysis that is created
    without a name is shown by the registry's id.

  The scenario has no other field. It names no proband, and it has no `clinical_context` (§"A family scenario names a
  family").

- **`free_form`** (`FreeFormInputs`) is the escape hatch for exploratory work that no structured scenario covers yet:

  - `prompt` holds the task description in the curator's own words.

  The composer's form for it has a second, optional field, Families, where the creator chooses, among the Project's
  families, the ones that the agent may read ([`project-families.md`](project-families.md) §"Choosing a family when
  creating an Analysis"). The composer sends the registry's ids of the chosen families as the request's data scope,
  which is no part of the inputs (§"The family and the data scope"), and it enables Create only for a list that meets
  the contract's rules for such a scope.

  Modeling `free_form` as a `oneof` branch inside `AnalysisInputs` keeps it inside the same exhaustive `switch`
  statements as structured scenarios across the BFF and UI.

A member cannot be added to the proto ahead of the code that renders it. The test in
[`scenario.test.ts`](../../apps/web/src/lib/scenario.test.ts) fails for any scenario in the proto that is not named,
labelled and rendered, and the test in [`kickoff.test.ts`](../../apps/web/src/server/kickoff.test.ts) fails for any
scenario in the proto that has no kickoff. The test in
[`data-scope.test.ts`](../../apps/web/src/server/data-scope.test.ts) fails for any scenario in the proto that has no
default data scope (§"The family and the data scope"). A member is therefore added in the same PR as its labels, its
kickoff template and its default scope, as the `case_analysis` member is (§"What each contract change carries").

### A family scenario names a family

A family scenario is a scenario whose inputs name one family, and whose Analysis is about that family's case. Case
analysis is the one family scenario. What it produces is decided further down (§"Case analysis"). This section decides
how it starts, and the decision holds for any later scenario of the kind.

A family scenario has to tell the agent which case to work on. The obvious answer is the proband's sample id. A referral
is about one person, a diagnostic analysis works outward from that person, and one id is all a curator has to type.

That answer breaks on what a case is. A site's sample registry holds families, the participants who are their members,
each member's samples, and the files made from those samples ([`access-control.md`](access-control.md) §"Families,
participants and samples"). A case is everything the registry holds about one family. A sample id names one sequencing
of one member, so it names less than the case: a child who was sequenced as an exome and later as a genome has two
sample ids, and the parents have ids of their own. A case also grows. A parent is sequenced a year after the child, a
second assay is run, a new round of annotation is registered. An input that names the family follows all of that, while
a sample id stays where it was typed.

So the kickoff of a family scenario names one family, by the id the registry assigns it. Being about exactly one family
is a property of a family scenario and of no other. The registry's families are open to every scenario, and a later
scenario such as gene discovery across a whole Project would name no family at all.

Follow one case analysis from creation to the agent's first reads. Family `f-7` has an affected child, `p-71`, with an
exome sample `s-711` and a genome sample `s-712`. The mother, `p-72`, is unaffected and has the genome sample `s-721`.
The father, `p-73`, is unaffected and has not been sequenced.

```
Create composer, or a tool that creates Analyses
  CreateAnalysis {
    project_id: "ds-a"
    inputs: caseAnalysis { family_id: "f-7" }
  }
        │
        ▼
BFF
  stores the inputs
  the request states no data scope, so stores the scope [f-7] with the session
  kickoff: its first line names family f-7, and the scenario's body follows
        │
        ▼
Agent, at run time
  from the registry    family f-7, called fam-19, and its description
                       p-71 (inst-0042) child, affected; p-72 (inst-0043) mother and p-73 (inst-0044) father, unaffected
                       each member's phenotype terms present and absent, age of onset and notes
  the family's files   the CRAMs of s-711, s-712 and s-721, and the family's structural-variant calls
  family f-8           no such family
```

#### No proband

The kickoff names no proband, the index patient of a case, and nothing in Themis derives one. A registry need not mark
one. What it does record, for each member, is whether they are affected, and that is all the analysis asks of it.

The analysis does not need a proband either. The agent reads each member's affected status from the registry and
considers every affected member. Where a family has several, it works under the assumption that they share a cause and
under the assumption that they do not. Take a family with two affected sisters and unaffected parents. Under the first
assumption the agent looks for what both sisters carry and the parents' genomes allow, such as a pair of variants in one
gene, one inherited from each parent. Under the second it reads each sister on her own, which is how it finds a de novo
variant that only one of them carries. Naming one sister the proband would decide between the two assumptions before any
data was read.

The cost is that a curator who wants the analysis to centre on one member cannot say so at creation. They say it in the
conversation once the run has started.

#### The clinical picture is read from the registry

The agent learns the family's structure, who is affected, and the phenotypes from the registry while it runs, through
the sample metadata service's `DescribeFamily` ([`family-data.md`](family-data.md)). The family's record gives its
description, the free text recorded about the family as a whole. Each member's record gives their parents, sex and
affected status, their phenotype terms present and absent, their age of onset and their notes.

The registry also says what the family and its members are called. Each has an external id, the name under which the
submitting clinic or laboratory knows them, such as `fam-19` for family `f-7` and `inst-0042` for its child. A curator
knows a family by that name alone. So the agent writes the external ids in the working document and uses them when it
talks to a curator. The registry's own ids stay the keys. The kickoff's `family_id`, a member's id and the names of a
family's files are built from them, because they are unique in the registry, and prose has no need of them.

The obvious design gives a family scenario a `clinical_context` field, as variant classification has, and the curator
pastes the referral prose into it. A variant classification needs that field, because a variant arrives without a
patient record and the prose is the only place the patient is described. A field would also let a curator add something
the registry does not hold yet. It fails for a case because the registry already holds the pedigree and the phenotypes
of every member. Typed prose becomes a second copy that can disagree with the registry, and two runs of one case are
then given whatever each creator happened to type. A pasted referral letter also arrives whole, with whatever names and
dates it carries, while a site commits to keeping its registry's metadata free of direct identifiers
([`infrastructure.md`](infrastructure.md)). A benchmark adds one more reason. An instance's presentation is registered
with its family, so the harness passes the family's id, and a benchmark run reads its case through the same path a
curator's run does.

The cost is that a clinical detail missing from the registry cannot be given at creation. It goes into the registry
first, or the curator tells the agent in the conversation.

#### The family and the data scope

Every Analysis has a data scope, which states which of its Project's data the agent may read: a list of families, which
may be empty ([`access-control.md`](access-control.md) §"The data scope of an Analysis"). The scope is separate from the
inputs. `family_id` says which case the Analysis is about, and the scope says what its agent may read. The scope belongs
to the Analysis's session and is no part of `AnalysisInputs`.

A request that states no scope gets its scenario's default. For a variant classification and for a free-form request the
default is the empty list, so the agent reads nothing from the registry. Neither kickoff names a family, and an agent
reads a family's records only where the creator of its Analysis named that family. A free-form Analysis that is to read
a family therefore states the family in its scope.

A family scenario whose request states no scope gets its one family as its scope. The creator then names the family
once, and the agent reads about that family and about nothing else in the Project. Who belongs to the family is read
from the registry on each call, so the father's genome is part of the run from the day it is registered for `f-7`. A
request may state a wider scope instead, such as a list that adds related families whose genomes the agent should
compare. A stated list has to include the kickoff's family, because the agent could not otherwise read the case it was
asked to work on. The BFF checks that by comparing the ids, so it also refuses the empty list as the scope of a family
scenario.

The BFF looks nothing up in the registry at creation, as for every scenario. A family id that names no family in the
Project's dataset grants nothing, so a mistyped `family_id` shows up when the agent finds no family to read. A mistyped
id among the other families of a stated scope is one family that the agent cannot read, and the run carries on.

A tool that creates Analyses without the browser, such as [`tools/run_review`](../../tools/run_review) or a benchmark
harness, sends the same `family_id` to the BFF's `CreateAnalysis`. Such a tool can state a `kickoff_body` as well, as
the create composer can. The run-review harness takes the body of a case analysis's kickoff from a text file that its
caller names, sends it with the inputs, and records it with the run, so that a resumed run is held to the same text. A
benchmark registers each instance as one family and starts a run with the id the registry assigned it.

A case analysis can be an evaluation session, which hides ClinVar's records at chosen positions from the agent. Those
positions are the session's ClinVar mask. Like the scope, the mask belongs to the session, and a tool states it when it
creates the Analysis ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §"The ClinVar mask"). The run-review harness
reads the mask of a case analysis from a file that its caller names. The harness keeps no copy of the entries, so that
its record of an attempt does not show which positions the session hides. The record holds the file's digest and the
number of entries in each of the mask's two lists. The checks on the file, and what a resumed attempt requires of it,
are in the harness's code ([`tools/run_review/case_analysis/`](../../tools/run_review/case_analysis/)).

The create composer offers the Project's families by the names that curators know them by, their external ids, and sends
the registry's id of the family that the curator picks ([`project-families.md`](project-families.md) §"Choosing a family
when creating an Analysis"). For a case analysis the composer sends that family's external id as well, which the
Analysis stores as the name that the Project page and its title show. The run-review harness sends the name too, which
it reads from the same listing of the Project's families before it creates the Analysis.

### Case analysis

A curator who opens a family's case wants to know where to look first: which of the family's variants could explain the
presentation, and which explanation is the likeliest. Case analysis is the scenario that answers this. The agent reads
the family's records and its sequencing data, looks for variants that could explain the phenotype in whole or in part,
given the way the members carry them, and ends with a ranked list of candidate diagnoses. For each entry of the list it
says how well the entry fits the family, how good the evidence for it is, and why it ranks where it does.

The list is not a diagnosis, and the working document says so under its title.

#### One family scenario

A family's case raises a search and, after it, classifications. The search asks which of all the variants that the
family's members carry could explain the presentation. A classification takes one variant that the search found and
classifies it under the SVCv4 framework. Case analysis does the search and stops there. Its agent does not classify its
candidates. A curator who wants a candidate classified starts a variant classification for it, as a separate Analysis in
the same Project.

The two are separate Analyses because they have different units. A classification is made for one variant against one
disease entity. It has a record, a widget and a review loop of its own
([`svcv4-classification-widget.md`](svcv4-classification-widget.md)), and a curator checks it code by code. A case
analysis is about a family, and its list can hold ten entries. A run that also classified its candidates would grow with
its list. Two runs of one family would then be comparable only where both happened to classify the same candidates,
although comparable runs are what a scenario's fixed kickoff is for (§"The kickoff text is rendered, not stored"). Kept
apart, each classification is a run that can be repeated and reviewed on its own.

What a case analysis delivers was decided with the analysts who read it. They asked for a first view that brings them up
to speed on the case and on the result in one scan, with the evidence one or two steps away wherever they doubt a
statement. The rest of this section designs that view and the records behind it.

The decision has costs. A classification is a second Analysis that a curator starts by hand, and nothing connects the
two: an entry does not show the class that a classification reached for its variant (§Open questions). The design also
stops short of a conclusion of the case. A curator can record a verdict on each entry (§"A curator's judgements"), and
what a signed-off case holds beyond those verdicts is not designed. §"Alternatives considered" weighs a second family
scenario that would make a first pass and leave the rest to this one.

#### Two widgets, and who writes what

The working document of a case analysis opens with its title and then two widgets, Case and Candidates, with nothing
between them. Here is the top of the document for a second family, `fam-23`: a child with seizures and a hearing loss
whose parents were both sequenced. Every value is invented, and the sketch shows what the widgets hold, which is not
necessarily how the component lays it out:

```
fam-23: Example seizure disorder with Example hearing loss
This list of candidate diagnoses is not a diagnosis.

┌─ Case ─────────────────────────────────────────────────────────────────────────────────────────────┐
│   □──┬──○     fam-23 · 3 of 3 members sequenced · 1 affected · onset in infancy                    │
│      ■        "Seizures from the first week of life, and a hearing loss in both ears."             │
│                                                                      [ ] Accurate    Add a note    │
│               Seizure · Sensorineural hearing impairment · 3 more present · 2 absent               │
│               Genome   inst-0051, inst-0052, inst-0053                                             │
│ ▸ Members, phenotype terms and data                                                                │
└────────────────────────────────────────────────────────────────────────────────────────────────────┘
┌─ Candidates ───────────────────────────────────────────────────────────────────────────────────────┐
│ Strong candidate   GENE1 with GENE2                                                                │
│ "A dominant seizure disorder and a recessive hearing loss together explain both findings."         │
│                                                                                                    │
│ ▸ 1  ┌ GENE1   Example seizure disorder · autosomal dominant         variant evidence   strong     │
│      │   chr2:1000200 G>A       missense    heterozygous   de novo                                 │
│      │ and                                                                                         │
│      └ GENE2   Example hearing loss · autosomal recessive            variant evidence   moderate   │
│          chr7:2000300 C>T       missense    heterozygous   maternal                 in trans       │
│          chr7:2004500 <DEL>     deletion    heterozygous   paternal                                │
│        2 diagnoses, claimed together                                 phenotype fit      strong     │
│                                                [ Viable ]  [ Follow up ]  [ Not viable ]    Note   │
│                                                                                                    │
│ ▸ 2    GENE3   Example syndrome, type 1 · autosomal dominant         variant evidence   weak       │
│          chr11:3000400 CAG>C    frameshift  heterozygous   maternal                                │
│                                                                      phenotype fit      strong     │
│                                                [ Viable ]  [ Follow up ]  [ Not viable ]    Note   │
│                                                                                                    │
│ ▸ Set aside (3)   GENE4, GENE5, a deletion on chr9                                                 │
└────────────────────────────────────────────────────────────────────────────────────────────────────┘

## Search
...
```

The Case widget says who the family is and what the affected members present with. The Candidates widget opens on the
outcome and one sentence from the agent, and then has one row for each entry and one line for each variant. Each `▸`
opens more. On the Candidates widget the detail has three levels: an entry's reasoning, a diagnosis's evidence, and
everything that the record holds about one variant.

Each widget is drawn from a record of its own. A record is a widget payload, which the agent writes to a file and embeds
in the document ([`document-widgets.md`](document-widgets.md)). The Case widget's record is a `CaseOverview`
([`case_overview.proto`](../../schema/proto/themis/widgets/models/case_overview.proto)) in `assets/case.binpb`. The
Candidates widget's record is a `CandidateDiagnoses`
([`candidate_diagnoses.proto`](../../schema/proto/themis/widgets/models/candidate_diagnoses.proto)) in
`assets/candidates.binpb`. They are two records because a widget is one file of one type, and because the two change at
different times: the agent can write the Case record once it has read the registry, and it rewrites the candidates
whenever its ranking changes. §"Alternatives considered" weighs one record for both.

Much of what a widget shows is not in its record, and some of what a record holds was not written by the agent. The
design sorts everything that a reader sees by who can vouch for it:

| What a reader sees                                                                                                                                                                                                                                                                                                            | Who supplies it                                                                                 | Where it is kept                                                                                           |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------- |
| The ranking, the outcome and its one-sentence summary, the ratings with their reasons, each entry's reasoning and what speaks against it, the phenotype terms and features that an entry explains or leaves open, the candidates set aside, and the Case widget's phenotype summary with the terms and features it highlights | The agent, as its judgement                                                                     | The two records                                                                                            |
| The family's members with their sex, affected status and parents, their phenotype terms with labels, age of onset and notes, their samples, and which data exists for whom                                                                                                                                                    | The sample registry, read by the web tier when a widget is drawn                                | No record                                                                                                  |
| How the affected member carries each variant: its zygosity, where the member's copies of it came from, and the phase of a diagnosis's variants                                                                                                                                                                                | The agent, as part of its claim                                                                 | The candidates record, on the variant and the diagnosis                                                    |
| What the family's tables state of a variant in each member, its annotation on a transcript, its population counts, predictor scores, constraint values and ClinVar record, and a gene's validity and panel entries                                                                                                            | A builder in the agent's sandbox, from the family's annotation tables and the evidence services | The candidates record, beneath the variant and the diagnosis that they bear on, each block with its source |
| A call's allele balance, the count of carriers among the sequenced affected members, the label of a stated id, the order of a gene's curations, and the window and the tracks of the reads view                                                                                                                               | The widget, as presentation of what the rows above state (§"What stays in the web app")         | Nowhere                                                                                                    |
| The tick that the phenotype summary is accurate, the verdict on an entry, the tick that a variant's reads were checked, and the notes                                                                                                                                                                                         | A curator                                                                                       | The two records, in fields that only a user can set                                                        |

The subsections below take these rows up one at a time. The family comes first, because both records refer to it. The
shape of the candidates record follows, and the remaining subsections build on it.

#### The family in a record and in the registry

The Case widget shows the family: a small pedigree, the members with their sex and whether they are affected, each
affected member's phenotype terms, the age of onset, and which data exists for whom. The Candidates widget needs the
family as well, to say which member a genotype belongs to.

The obvious design has the agent write these facts into a record. The agent has just read them through `DescribeFamily`
(§"The clinical picture is read from the registry"), and a record that holds them draws the same family at every
revision, whatever happens to the registry afterwards.

That design copies participant data into a store from which nothing is removed. A pushed revision of a working document
is kept indefinitely, and every later member of the Project can read it ([`document-widgets.md`](document-widgets.md)
§"Widgets over live data carry references, not bytes"). A note on a member's phenotype that the site corrects or removes
in the registry would stay in every revision that had copied it. The copy would also be typed by a model, so a dropped
phenotype term or a mistyped sex would be drawn as the registry's record.

The opposite rule, that no record holds any fact about the family, cannot hold either, because an analysis of a family
consists of facts about the family. The candidates record states how the affected member carries each variant and where
the member's copies of it came from. Its calls hold every sequenced member's genotype at that variant, with the read
counts. An entry lists the member's phenotype terms that it explains. A rule that forbade these would forbid the
analysis. The useful question is which party can vouch for a fact, and when.

So a record holds what the analysis establishes about the family, and the registry's own description of the family is
read when a widget is drawn.

A record holds a fact about the family where the run established it or rests a claim on it. The agent states what takes
judgement: a variant's zygosity in the affected member, where the member's copies of it came from, the phase of a
diagnosis's variants, which recorded terms and features a diagnosis explains and which an entry leaves open, and a
summary of the phenotype. The builder writes what it can look up exactly, which is each member's genotype at a candidate
variant, from the family's tables. Each of these is a statement of the run at its revision. It names a member's sample
and a phenotype term by the registry's ids, and it has no field for a name, a label or a passage of the registry's free
text.

The description of the family comes from the registry at the drawing: the members with their external ids, sex and
affected status, their parents, the label of each phenotype term, the age of onset, the notes, and which data exists for
whom. The workbench already reads this for a member of the Project, for the family list, through the web tier's
`DescribeProjectFamily` ([`project-families.md`](project-families.md) §"The web tier's rpcs"), and a widget uses the
same path. When it is drawn, the browser asks the web tier for the family of the Analysis, the web tier checks that the
reader is a member of the Project, and the sample metadata service reads the registry. There are three reasons to read
the description then and to store no copy. It is a lookup that the web tier can make exactly, for the one family that
the Analysis names, so nothing is gained by having a model type it into a record. The registry is where it is corrected,
and a correction should reach every document that shows it. And a member's notes are participant data whose reader is
checked at each read, which a copy in a kept revision would stop.

A record names no family. The Analysis that it was written in names one in its inputs, and that is the family the
browser asks for. Of the registry's own description, a record holds only keys into the registry's answer. A
`CaseOverview` holds what the agent writes about the phenotype: a summary in one or two sentences, and the ids of at
most eight recorded phenotype terms that tell the most about the diagnosis. The widget finds those ids in the registry's
answer and draws the terms with their labels. In the same way a genotype in the candidates record names a sample by the
registry's id, and the widget finds the member whose sample it is.

Terms are only a part of what a registry records about a phenotype. A site often describes a member in the free text of
their notes, and codes few terms or none. Take a man whose record holds no term and the note "Hearing loss in both ears
since his twenties. Poor night vision since school age. Kidney cysts on ultrasound." A record that could list only term
ids would have nothing to list for him. No entry could say which part of his phenotype it explains, and the Candidates
widget would draw two empty lists under each diagnosis, which a curator reads as a diagnosis that explains nothing.

So beside each list of term ids a record has a list of features. A feature is one finding of the free text that no
recorded term states, in a few words that the agent writes, such as "Hearing loss in both ears from his twenties". It is
one line of at most 120 characters. The Case record highlights up to eight features in a list of their own, so a record
at its limits highlights eight terms and eight features. The candidates record lists the features that a diagnosis
explains and that an entry leaves unexplained (§"The reasoning of an entry").

A phenotype that the registry records as a term stays in a list of term ids, so that it is drawn with the registry's
label and follows a correction of that label. What a note adds to a recorded term, such as the age at which a recorded
hearing loss began, can be a feature of its own. A feature is written in words, and the record's rules refuse one that
is an ontology id and nothing else. Without that rule an agent could list a term that it chose itself as a feature, and
the widget would draw the id as if it were the agent's wording of a finding. §"The agent codes the free text as terms"
gives the reasons against a record that holds such terms.

A widget draws a feature as it is written, and a curator can tell it from a term. In the Candidates widget a term has
its id beside its label and a feature has none. In the Case widget a term's chip says in how many members the registry
records it, while a feature's chip holds only its words and says on hover that the analysis states it from the family's
free text.

A feature is the agent's statement, as the summary is. The registry's own text is still read when a widget is drawn, for
a reader whose access is checked: the Case widget shows each member's notes in the family's record, and no field of a
record is there to copy them. What a feature list changes is how much of a note's content a kept revision holds in the
agent's words. The summary and an entry's reasoning already restate the notes, and the features add an itemised form of
the same content. Nothing checks that a feature's words differ from the note's, and a short feature such as "Kidney
cysts" cannot differ from them.

Take the document above. Its Case record holds the quoted summary and the term ids of "Seizure" and "Sensorineural
hearing impairment". Its candidates record holds, for the variant on chromosome 2, the genotypes of the three samples
and the agent's statement that the child carries it on one copy and that it arose new in the child. The pedigree, the
names `inst-0051` to `inst-0053`, the two labels, the counts of the other terms and the line that says who has a genome
are drawn from the registry's answer at the moment a curator opens the document. The widget draws the members as the
registry lists them and puts no word of its own on the family: it does not call three sequenced members a trio, or a
member the proband's mother.

The line between the two has a cost on each side. A fact in a record is as old as its revision. A genotype stays as the
tables held it when the run read them, and a statement that rests on the registry's record of a member's sex or parents
stays as written when that record is corrected. A fact from the registry is as new as the drawing. If a term is added to
the child's record a month later, the Case widget lists it, while the summary and every entry's explained and
unexplained terms were written before it existed. Nothing in the document marks either difference. A term id in a record
that the registry has since dropped matches nothing in the answer. A feature that the site later records as a term stays
a feature in the revisions written before. The Case widget then shows the new term in the family's record and the
feature as a chip, and nothing connects the two. A feature also outlives the note it came from. When a site corrects or
removes a note, every revision that listed a feature from it still lists the feature, and so does the current one until
the Analysis is continued. Nothing compares a feature with the registry when it is drawn, which is why the hover on its
chip in the Case widget calls it a statement of the analysis. The widgets also depend on the registry whenever they are
drawn: while it is unavailable they show the agent's fields and no family. And they are complete only in an Analysis
whose inputs name a family. In any other Analysis the Case widget shows the agent's summary and says that there is no
family record to show beside it. §"Alternatives considered" weighs a snapshot of the family in the record.

#### The record

The candidates are a typed record, a `CandidateDiagnoses`, in the widget asset `assets/candidates.binpb`. The record has
two readers. The workbench draws it as the Candidates widget, so a curator sees the candidates in the same form for
every family. The run-review loop reads the decoded record and never parses the document's prose for it, as it does with
the record of a classification run ([`run-review-loop.md`](run-review-loop.md)).

The obvious shape is a flat list of candidate diagnoses, best first. It says all that most families need, because most
presentations have one cause. It breaks on a blended presentation, where an affected member has two conditions, each
with its own cause, and neither alone explains what the registry records. Take the child of the document above, with
seizures and a hearing loss. An agent may conclude that a variant in one gene explains the seizures and that two
variants in another gene explain the hearing loss. That is one answer made of two diagnoses. In a flat list the agent
can only write them at ranks 1 and 2, and a reader takes two ranks as alternatives: the first explanation, or else the
second. A flat list cannot tell "both together" from "either".

So the record has two levels. A `CandidateDiagnoses` holds a list of at most ten entries, best first. An entry holds one
to three `CandidateDiagnosis` messages, and no two of them have the same variants. The agent claims an entry's diagnoses
together, as all present in the family at once, and two entries are alternatives. Most entries hold one diagnosis. Each
diagnosis is one claim: this disease, under this mode of inheritance, caused by these variants, carried in this way.

The rule that an entry's diagnoses differ in their variants comes from the submission format of an evaluation. The
run-review harness restates a run's list in that format, and the format's specification has the rule. An entry can
therefore hold at most one diagnosis on a given set of variants. Two diagnoses have the same variants where they hold
the same set, each variant by its chromosome, position, alleles and end, in any order and whatever zygosities, origins
and phase they state. Take one deletion that removes two disease genes, in a child with both diseases. It is one
diagnosis on that variant with one disease, as for a contiguous gene deletion, and it cannot be two diagnoses of one
entry. The cost is that such a diagnosis names one gene or none, so the record holds the facts of at most one of the two
genes. The record has the rule, and not the submission format alone, so that a run meets it when it writes the record. A
run that met it only in the submission format would have its whole list refused there and would submit nothing.

Here are the entries of the document above, from a run on that child and both parents, with the fields that state each
claim:

```
assets/candidates.binpb       the entries of a CandidateDiagnoses, best first

entry 1     two diagnoses, claimed together
  variants      chr2    1000200   G > A                      heterozygous   de novo
  disease       "Example seizure disorder"     ontology_id   MONDO:9999900
  inheritance   autosomal dominant

  variants      chr7    2000300   C > T                      heterozygous   maternal
                chr7    2004500   T > <DEL>, end 2009800     heterozygous   paternal
  phase         trans
  disease       "Example hearing loss"         no ontology id
  inheritance   autosomal recessive

entry 2     one diagnosis
  variants      chr11   3000400   CAG > C                    heterozygous   maternal
  disease       "Example syndrome, type 1"     ontology_id   OMIM:000000
  inheritance   autosomal dominant
```

The first entry is a blended answer. It claims that the child has two conditions. One is a dominant seizure disorder,
from a variant that the child carries on one copy of chromosome 2. The other is a recessive hearing loss, from a
single-base change and a deletion of about five kilobases that lie on different copies of chromosome 7: the mother
carries one of them and the father the other. The second entry is the alternative that the agent ranks below it, a
single syndrome that would explain both findings, from a deletion of two bases on chromosome 11.

Whether two diagnoses share an entry follows from what the agent claims. An agent that concludes that a member has two
conditions writes both diagnoses into one entry. An agent that is unsure between two explanations writes two entries and
ranks them. How well supported a diagnosis is does not decide where it goes. A diagnosis with thin evidence shares an
entry with a well-supported one when the agent claims that the member has both conditions, and it is an entry of its own
when it is an alternative. In either place it rates its own evidence (§"Ratings and an outcome").

The rank of an entry is its place in the list, so the record has no rank field that could disagree with the order. The
list stops at ten entries because a curator reads the list to its end, and because the limit makes the agent choose: an
analysis that returns every variant it could not exclude has not narrowed the search. Weak candidates are listed (§"Two
ratings and an outcome"), so a run can hold more than ten candidates. The limit then removes those that the agent ranks
lowest, and they go to the record's list of candidates set aside, with the limit as the reason (§"Candidates set
aside"). An entry stops at three diagnoses because a presentation with two causes is uncommon and one with three is
rare, and an entry with room for more would let the agent claim everything it found at once. Both numbers are
judgements. Ten is meant to be as long as a list can be and still be read in one sitting. The list may be empty, which
is what a run writes when it searched and found no candidate, a weak one included.

A diagnosis names one or more variants, which have to differ. Most name one. A recessive diagnosis usually names two,
one on each copy of a gene. Two causes in two genes are two diagnoses in one entry. One disease that needs a variant in
each of two genes is one diagnosis, since the record does not require a diagnosis's variants to lie on one chromosome. A
diagnosis can also name a uniparental disomy among its variants, as the passage on the disomy further down explains.

A diagnosis needs room for more than two variants because a variant is written as the family's tables hold it, and the
tables can hold one change as several rows. Take a change of two adjacent bases on one copy of a gene and a single-base
change on the other copy. The tables hold three rows, so the diagnosis names three variants.

The list of a diagnosis's variants has no upper limit. The limits on entries and on diagnoses make the agent choose
among answers. How many variants one diagnosis names is not such a choice: it follows from the changes that the
diagnosis claims and from the rows in which the tables hold them. The record's rules compare a diagnosis's variants with
each other and with those of the entry's other diagnoses, and they stay cheap for any list that a diagnosis can need:
one validation of a record of ten entries, each of three diagnoses of 30 variants, takes about 20 milliseconds, and
about 65 milliseconds where every variant also holds every block of facts, with 150 ClinVar conditions, and every gene
100 curations and 300 panels.

Because the list has no limit, the contract states no size up to which its rules have to be evaluated, and five of the
record's rules loop over a diagnosis's variants. The Python validator stops a rule after 10,000 steps of its loops and
raises an error where the verdict would be. Four of the five rules take one step for each variant of a diagnosis. The
fifth, that no two diagnoses of an entry have the same variants, takes one step for each variant of the entry and one
more for each variant that it compares between two diagnoses. Two diagnoses that differ in their last variant alone are
compared to the end, so an entry of three such diagnoses costs nine steps for each variant of a diagnosis, and the
validator stops the rule from 1,109 variants in each. That budget is the list's ceiling in practice: the validator
refuses a record above it with the budget's error, which names the rule and none of its words. The browser's validator
has no such budget, and a costly rule there delays the drawing of the widget. It reads a list that a rule built with
`map` from the start on every lookup, so the fifth rule looks a variant up in the other diagnosis's variants joined to
one text, and the entry of three diagnoses takes about 0.4 seconds at 1,000 variants each. A test in each validator
holds the rules to that size, 1,000 variants in each of an entry's three diagnoses. It stands in for the test at a
list's limit that the style guide asks of every rule across fields
([`general.md`](../style/general.md#make-the-invalid-state-unrepresentable)).

Each variant is written the way a VCF row states it, on GRCh38: the chromosome, the 1-based position, the reference
allele and one alternate allele, which differs from the reference allele. The chromosome is one of 25 names, `chr1` to
`chr22`, `chrX`, `chrY` and `chrM`, as GRCh38 call files spell them. Call files also hold alternate contigs and unplaced
scaffolds. The record admits none of those, so a variant on another sequence of the assembly cannot be stated. The
alleles of a sequence variant are upper-case bases, `N` included, of any length, and the agent writes them as the
family's tables hold the variant. A structural variant has one reference base, a symbolic alternate allele and an end
that is not before the position. Its symbolic allele is exactly one of three, a deletion, a duplication or an inversion,
and it is written without a subtype, so a caller's subtyped spelling, such as a tandem duplication, becomes the plain
one. A fourth symbolic allele states a uniparental disomy, which has a passage of its own further down. Only a symbolic
allele states an end. A deletion that a caller wrote out in bases is therefore stated by its bases, and the same variant
has one form in the record. With these fields each variant states how the affected member carries it, which is described
below.

The obvious form is the one that the classification record uses, HGVS expressions
([`svcv4_classification.proto`](../../schema/proto/themis/widgets/models/svcv4_classification.proto)). A coding
expression on a transcript cannot write a deletion that spans several genes, or a variant between genes, and one variant
has as many coding expressions as it has transcripts and transcript versions. A genomic expression avoids both problems.
But HGVS places an ambiguous change, such as a deleted base in a run of the same base, at its rightmost position, and
the family's call files place it at the leftmost. Every variant would then be converted on its way into the record. A
VCF row is the form in which the call files already hold their variants, so the agent copies a variant where HGVS would
have it translate one.

Two variants are the same variant when their fields are equal, and nothing in Themis spells a variant another way after
the agent wrote it. The agent writes a sequence variant in the form in which the family's tables hold it: one row for
each alternate allele, left-aligned and trimmed as `bcftools norm` writes it, an insertion or a deletion with one base
before it. Two adjacent substitutions that the tables hold as two rows are two variants. Where the tables hold no row of
a change, the agent writes it as one row in the same form. The record's rules check the shape of a row and do not check
that form. The builder looks a variant up in the tables as the record states it, and where no row equals it, a line on
each block says so.

The obvious alternative is a reader that trims and shifts alleles before it compares them, so that `CAG > CTG` at one
position and `A > T` one base further on count as one variant. The tables' form is made once, by the annotation
pipeline, with the reference sequence at hand. A second routine in a reader can disagree with that form. Where it
agrees, it hides from the agent that the agent wrote another form than the tables hold, and the next reader without the
routine finds nothing. A structural variant has no single spelling at all, because two callers can place its ends a few
bases apart. Equal fields are the test there too, and the builder takes a structural variant's calls from the record of
`sv` with its position, end and type.

Writing a change as the tables' rows has a cost. Each row is annotated by itself, so where two rows change one codon
between them, no fact shows the combined change. Two single-base consequences stand in the record where the two bases
together make one amino-acid change or a stop, and the agent says so in the entry's reasoning.

No message in Themis's own contracts states a variant in this form. The shared `GenomicSpan`
([`evidence.proto`](../../schema/proto/themis/evidence/models/evidence.proto)) is an interval, with no chromosome and no
alleles, and the classification record's variant is HGVS text. The gnomAD id that `Variant.Normalize` returns
([`variant.proto`](../../schema/proto/themis/rpc/variant.proto)) comes closest, since it holds the same four values. It
is a single string, though, and it has no form for a structural variant. The ClinGen allele id that the evidence
services join on exists only for a registered sequence variant, and `Variant.Normalize` reaches it only from an HGVS
expression on a transcript. So the record declares a message of its own for a variant.

All of the record's messages are nested in the payload, as the sibling payloads nest theirs: the entry, the candidate
diagnosis with its vocabularies, and the variant. The obvious home for the variant is beside `GenomicSpan`, among the
value types that contracts share, where a later contract could reuse it. But the type has one reader, and it is no plain
variant. It is a variant as an affected member carries it: the fields of the VCF row, and the zygosity or the parent of
origin, fields that only this record means. A shared home would also change what every consumer of the shared evidence
types has to ship, for a type that none of them uses. A later contract that needs a variant in VCF form declares one
then, or shares one with this record at that point.

How the variants are carried is stated in three fields. The obvious design has one, a `configuration` on the diagnosis:
heterozygous, homozygous or hemizygous for one variant, and `trans` or `cis` for a pair. That one word stands for things
that a diagnostic report states separately: how many copies of a variant a person has, which parent each copy came from,
and whether two variants lie on the same copy of a chromosome. For a pair it also assumes that both variants are
heterozygous, so it cannot say that one variant of a pair is homozygous and the other heterozygous.

So each variant states its `zygosity`, which is how the affected member that the diagnosis explains carries the variant.
The one exception is a uniparental disomy, which states something else in that place and is described further down. For
a variant in the nuclear genome it says on how many of the member's copies the variant lies: heterozygous, homozygous or
hemizygous. Hemizygous means that the variant is on that member's only copy at that place. A male's X or Y outside the
pseudoautosomal regions is the common case, and a variant that lies opposite a deletion of its place on the other copy
is another. For a variant in mitochondrial DNA, on `chrM`, it says whether every sampled copy of the mitochondrial
genome carries the variant, which is homoplasmic, or only a share of the copies, which is heteroplasmic. For either kind
of variant it may be `unknown`, and that is a statement that the data do not show the zygosity.

The share itself has no field: the record states neither the level of heteroplasmy nor the mosaicism of a nuclear
variant.

Each variant also states its `origin`, which is where the member's copies of it came from. It is de novo where the
variant arose new in the member, maternal or paternal where every copy that the member carries is from that parent, and
biparental where the member has one copy from each. Two further values say what the data leave open. `inherited` says
that a parent passed the variant on and the data do not show which parent, as where the member and both parents are
heterozygous. `unknown` says that the data do not show where the variant came from at all. §"Where a shown value is
established" argues why the agent states the origin and no code derives it.

A diagnosis of two or more variants also states one `phase`, and a diagnosis of one variant states none. The variants
are in `trans` when, between them, they lie on both of the member's copies of the chromosome. They are in `cis` when all
lie on one and the same copy and on no other. The cases follow from that definition. In every row but the last, the
variants all lie on one pair of chromosomes:

| The variants of the diagnosis                                                                       | Its phase                                           |
| --------------------------------------------------------------------------------------------------- | --------------------------------------------------- |
| One variant, heterozygous or homozygous                                                             | None: one variant states no phase                   |
| Two heterozygous variants on different copies                                                       | `trans`                                             |
| One homozygous and one heterozygous variant                                                         | `trans`, because both copies then carry a variant   |
| Three heterozygous variants, two on one copy and the third on the other                             | `trans`                                             |
| Three heterozygous variants on one copy                                                             | `cis`                                               |
| Two or three hemizygous variants on a male's X                                                      | `cis`, because the member has one copy              |
| Three heterozygous variants, of which two are shown on different copies and the third is not placed | `trans`, because the two already lie on both copies |
| Three heterozygous variants, of which two are shown on one copy and the third is not placed         | `unknown`                                           |
| Variants on two chromosomes, or in mitochondrial DNA                                                | `unknown`, because the definition has no answer     |

`unknown` therefore has two uses. It says that the data do not show whether the variants lie on both copies or all on
one. It is also the value where the definition has no answer. It is never the word for a mixed arrangement: variants of
which some share a copy and others do not lie on both copies between them, so they are in `trans`. One word serves both
uses because no reader of the record tells them apart, and the cost is that a diagnosis of two variants in `trans` in
one gene and a third on another chromosome states `unknown`, although the phase of the two is known.

The obvious other reading gives variants on two chromosomes a phase by their parents: `trans` when they lie on copies
from both parents, `cis` when all lie on copies from one, and `cis` for any variants in mitochondrial DNA. A phase is a
statement about the two copies of one chromosome, though, and from which parent the member has a variant is what the
variant's origin states. A phase by parents would state the origins a second time, in a field that could disagree with
them. So `unknown` stays the value there, and a reader who wants the parents reads the origins.

The phase is one word for the whole diagnosis, so for three or more variants it does not say which of them share a copy.
The origins show it wherever the parents were sequenced: a heterozygous variant of maternal origin lies on the copy from
the mother. Where the phase rests on reads alone, the agent says in the entry's reasoning which variants share a copy.
The obvious addition is a copy label on each variant. Wherever no parent anchors the two copies, their names are
arbitrary, so one arrangement would have two spellings, and a rewrite that swapped the labels would clear a curator's
tick although the claim had not changed. Everywhere else the label would repeat the origin.

The member in these definitions is the affected member that the diagnosis explains. The record has no proband (§"No
proband") and no field that names the member, which §Open questions takes up.

The record's rules hold the three statements to their shape and not to each other. They require a zygosity and an origin
on every variant but a disomy, and a phase exactly on a diagnosis of two or more variants, and the widget helper writes
no record that breaks them. They do not refuse a zygosity that cannot apply to the chromosome, such as hemizygous on
`chrM`, or a phase that the zygosities rule out, such as `cis` beside a homozygous variant. The obvious design makes
each such contradiction a rule of the record. A refused record costs a run its whole list, though, where a list with one
doubtful word is still worth a curator's time. So correctness of these statements is the agent's, and the builder helps:
when it fills the record it checks the statements against each other and prints each contradiction that it finds on its
standard error, where the agent reads it in the result of its call. The cost is that a contradiction which the agent
leaves standing is in the record, and only a reader catches it.

The builder reports a state only where the record's own definitions rule it out, such as `cis` beside a homozygous
variant, which lies on both copies. Two states look like contradictions and can each be true, so it reports neither. Two
hemizygous variants in `trans` are two variants on one autosome that each lie opposite a different deletion: each is on
the member's only copy at its place, and the two are on different copies. Two heterozygous variants of maternal origin
in `trans` are true of a child with trisomy 21 who has two of the mother's copies of the chromosome. A line about either
would be wrong for that family, and an agent that trusted it could change a correct statement to make the line go away.

The agent states what the data show, says `unknown` where they do not, and never guesses. All three values rest on the
family's table of variants, which holds a call for each sequenced member. A member's call gives the zygosity, and the
parents' calls beside it give the origin.

A call in the tables is three statements: the genotype as the caller wrote it, whether the member carries the allele,
and a zygosity. The tables work the last two out from the alleles of the genotype alone. They have no rule by sex,
chromosome or region and no word for a hemizygous call. A caller writes most calls on a male's X or Y outside the
pseudoautosomal regions with one allele, which the tables word as homozygous-alternate, and it writes some of them with
two alleles, heterozygous ones among them. The tables also hold one row for each alternate allele of a site and write
every other allele in that row as the reference allele, so a call that does not carry the row's allele covers a member
with the reference alone and a member whose alleles at the site are other alternate alleles.

The obvious record words each call for the curator, hemizygous for a one-allele call on X or Y and homozygous for every
other homozygous-alternate call. That rule is right in the common case alone. A boy whose X the caller wrote with two
alleles would read as homozygous, and a one-allele call on an autosome, which a caller can write, would too. So a call
in the record holds the tables' three statements as they are, and the widget words them without adding to them: "this
allele only" for the tables' homozygous-alternate, which is true of a genotype of one allele and of a genotype of two,
and the tables' own "hom ref" where no allele of the genotype is the row's, with the genotype's text beside either. The
widget reads no word off a member's sex, the chromosome or the number of alleles in a genotype's text. A call that
states nothing of the allele is drawn apart from a call without it, because a parent with no call does not show that the
parent lacks the variant. The agent reads the member's sex, the chromosome and the site's other rows to tell hemizygous
from homozygous, and states the result in the variant's `zygosity`. The table holds calls on the mitochondrial genome
like any other, and there the member's read counts for the allele show whether nearly all reads carry it or only a
share. The phase of a diagnosis with a homozygous variant, and of hemizygous variants, follows from the zygosities
alone. For two heterozygous variants the parents' genotypes give it: one variant from each parent means `trans`. It is
`unknown` when the parents' genotypes do not settle it and no read spans both variants. Take family `f-7` above, whose
father has not been sequenced. The child is heterozygous for two variants in one gene. The mother carries the first and
not the second, and the two lie too far apart for one read to cover both. The second then came from the father, which
puts the two on different copies, or it arose new in the child, which could put it on either copy. The data cannot say
which, so the agent states both variants as heterozygous, the first as maternal, the origin of the second as `unknown`,
and their phase as `unknown`.

Some diagnoses rest on no change of sequence. In a uniparental disomy an affected member has both copies of a
chromosome, or of a stretch of one, from the same parent. It causes disease in two ways. Some regions of the genome are
imprinted, which means that a gene there is active only on the copy from one of the parents. A member whose two copies
both come from the other parent then has no active copy. The second way needs an isodisomy, in which the member's two
copies are copies of one of the parent's two. A recessive variant that the parent carries on that one copy is then on
both of the member's copies, although the other parent does not carry it.

The obvious way to state the second case is the homozygous variant alone, under the recessive mode, which the record
could always say. That statement is correct, and the record keeps it. It leaves out what a curator needs to check it,
because only one parent carries the variant, and the family's genotypes do not fit recessive inheritance until the
disomy is stated as well. The first case cannot be stated that way at all. Its diagnosis has no variant to name, and a
diagnosis holds at least one.

So the record states a uniparental disomy as a variant of its own, with the symbolic allele `<UPD>`. Its position and
its end give the stretch that the member has from one parent, and a whole chromosome is stated from position 1 to the
chromosome's length. A disomy lies on no number of copies, so it has no zygosity. In that place it states the parent of
origin, paternal or maternal. It may also state the kind of disomy: an isodisomy, a heterodisomy, in which the member
has the parent's two different copies, or a mix of the two along the stretch. The kind is left out where the data do not
show it. Here are both cases, with invented values:

```
entry 1     one diagnosis
  variants      chr15   1         N > <UPD>, end 101991189   paternal origin, isodisomy
  disease       "Example imprinting disorder"  no ontology id
  inheritance   imprinted

entry 2     one diagnosis
  variants      chr7    2000300   C > T                      homozygous
                chr7    1         N > <UPD>, end 159345973   maternal origin, isodisomy
  disease       "Example enzyme deficiency"    no ontology id
  inheritance   autosomal recessive
```

In the first entry the disomy is the diagnosis. It is the only variant, and the diagnosis states the mode `imprinted`,
which the record's rules require of a diagnosis whose only variant is a disomy. The rules do not reserve the mode for a
disomy. A deletion or a sequence variant within an imprinted region causes an imprinting disorder as well, and its
diagnosis states the same mode. In the second entry the diagnosis is the recessive variant, stated as it would be
without the disomy, and the disomy stands beside it as the diagnosis's second variant.

Beside other variants a disomy says how the member came to carry them as stated. In the second entry an isodisomy made
the variant homozygous. A heterodisomy can account for two variants: the member has both of the mother's copies of a
gene, each with one variant, so two variants of maternal origin lie in `trans`.

A disomy is not counted among the variants that state a phase. A phase says how variants lie on the member's copies of a
chromosome. A disomy lies on no single copy, because it says where both copies came from, so nothing is in `trans` or in
`cis` with it. A diagnosis of one variant and a disomy therefore states no phase, and a diagnosis of two variants and a
disomy states the phase of the two. The obvious alternative counts the disomy, and has a diagnosis of one variant and a
disomy state `unknown`, as variants on two chromosomes do. Those are still variants that each lie on a copy. Beside a
disomy, `unknown` would say that the data leave open a question that does not arise, and a reader that counts a phase as
the mark of two phased variants would count two where the diagnosis has one. So the record's rules refuse any phase on a
diagnosis of one variant and a disomy, as they do on a diagnosis of one variant. A diagnosis holds at most one disomy,
because its other variants could not say which of two disomies accounts for them. No rule ties a disomy to the variants
beside it, and the record takes a disomy beside variants that it does not account for as written.

A whole-chromosome disomy is the reason that the record's rules know how long each chromosome is. A caller's row gives
the end of a structural variant, but the agent writes the end of such a disomy itself, as the chromosome's length. A
wrong length would otherwise pass until a reader checked the record against the assembly, after the run had ended and
the agent could no longer correct it. So the rules hold every end, of a structural variant as of a disomy, to the last
base of its chromosome, and carry the lengths of the 25 chromosomes on GRCh38 for that. The rules take any shorter end,
so a length from the older assembly passes where it is the shorter one. The agent therefore does not type the length
from memory: the builder's module holds the 25 lengths as a table that the agent reads, and a test holds that table to
the lengths in the rules, which are hand-written and which no generator fills. With the lengths in the rules, a sequence
variant is held to them too, so the last base of its reference allele lies within its chromosome.

Stating a disomy as a variant has costs. A variant in the record is no longer always a row that a call file holds,
because no caller writes `<UPD>`: the agent concludes a disomy from the genotypes of the member and the parents along
the chromosome. And the fields of a disomy share a message with the fields of every other variant, so the record's rules
have to refuse a zygosity on a disomy, and a parent of origin or a kind of disomy on any other variant. A message of its
own for the disomy, beside the variants of a diagnosis, could not hold those states. It lost because a reader that
restates the list in another format, as the run-review harness does, converts a diagnosis's variants field by field, and
that format states a disomy as one of the diagnosis's variants. With two messages the conversion would have to merge
them, and to choose an order that the record no longer stated.

`disease` is the label of one disease, at most 200 characters. It is required, and a label of whitespace alone is
refused, because a diagnosis without a disease claims nothing that a curator could check. `ontology_id` is optional and
holds one id. The id is written with the prefix `MONDO:`, `OMIM:` or `ORPHA:` and the number as that ontology writes it,
leading zeros included. MONDO writes every id with seven digits, so a MONDO id of another length is refused when the
record is written. The agent takes the id from the source that named the disease and never from memory, and the sources
differ in the vocabulary they use: the gene-disease service is keyed on MONDO terms, while clinical records and papers
more often cite an OMIM or Orphanet number. The agent writes the id in the record's form, so an Orphanet id that a
source writes in another way is rewritten to the `ORPHA:` prefix. No step translates between the vocabularies. An id
that has no such form, such as the number of a phenotypic series, is left out, and so is the field for a disease that
has no id in any of the three. The cost is that a reader who compares two diagnoses by id may first need a
cross-reference between vocabularies.

`inheritance` is required, and it is one of six modes: autosomal dominant, autosomal recessive, X-linked dominant,
X-linked recessive, mitochondrial or imprinted. A diagnosis whose variant lies in mitochondrial DNA states the
mitochondrial mode. A diagnosis whose only variant is a uniparental disomy states the imprinted mode, which the record's
rules require of it, and so does any other diagnosis of an imprinting disorder, which no rule checks. Unlike `zygosity`
and `phase` the field has no `unknown`, because the mode is part of what a diagnosis claims, as it is part of a
Monogenic disease entity. The list is a vocabulary of its own. The SVCv4 framework's `ModeOfInheritance`
([`svcv4.proto`](../../schema/proto/themis/svcv4/models/svcv4.proto)) holds the modes that the framework's rules route
on, which include a semidominant mode and no mitochondrial one, and a candidate diagnosis is not classified under the
framework.

A diagnosis also names the gene that it rests on, by the gene's HGNC id. That id is the key under which the evidence
services and the SVCv4 predictor policy know a gene, and the builder looks the gene's facts up by it (§"Facts with their
sources"). The record holds the id to the form that those services accept, so an id that a service would refuse is
refused when the record is written. The field is empty where a diagnosis rests on no single gene, as for a uniparental
disomy or a deletion that spans several genes.

What a variant does to a gene depends on the transcript that it is read on. A gene has several transcripts, and a change
that alters an amino acid on one of them can lie in an intron of another. Most diagnoses are read on one agreed
transcript of the gene, its MANE Select transcript, and the obvious design reads every variant there. That design fails
a diagnosis that rests on another transcript. Take a gene whose disease affects the retina, where the retina makes a
transcript with one more exon. A variant in that exon is a missense change on the retinal transcript and an intronic
change on the MANE Select transcript. A record that showed it on the MANE Select transcript alone would describe a
different variant from the one that the agent ranked.

So a variant may name a transcript, by its versioned RefSeq or Ensembl accession, with the agent's reason in one line.
The record's rules refuse a transcript without a reason, so the record holds no unexplained departure from the default.
They also refuse one in a diagnosis that names no gene. A variant that names no transcript is read on the MANE Select
transcript of its diagnosis's gene, as the family's tables state it. A gene without one has no default, and its variants
show no consequence until the agent names a transcript (§"Facts with their sources"). Which transcript a variant is read
on is the agent's judgement. The variant's consequence on that transcript is a fact, so the builder looks it up (§"Facts
with their sources"), and the widget marks the transcript as the run's choice wherever it shows the variant.

#### Ratings and an outcome

The list holds weak candidates beside strong ones. The obvious rule would admit a candidate only when its disease
explains what the registry records of the family, and when its variants are shown to cause that disease. A list under
that rule is short, and every entry on it is worth a curator's time. The rule fails the families that the list matters
most to. Themis is built for cases that have gone without a diagnosis ([`../PRODUCT.md`](../PRODUCT.md) §2), and in such
a case it is common that no candidate passes both tests. A run under that rule would give the family an empty list, and
the leads that it did find would stay out of the list that a curator reads first. So a candidate is not kept off the
list for being weak. A weak candidate is an entry like any other, and the record says where it is weak.

A candidate can be weak in two ways, which are independent of each other. In the first, the evidence that the variants
cause the disease is good, and the disease fits the recorded phenotype poorly or explains only a part of it. In the
second, the disease fits, and the evidence that the variants cause it is thin: a variant's effect is uncertain, say, or
a recessive disease has one variant found and no second. The two leave a curator with different questions. The first is
a question about the phenotype, such as whether the registry's record of it is complete. The second is a question about
the variant, such as what further evidence would settle its effect. A single rating of a candidate would not say which
of the two it raises.

So the record has a rating for each of the two, phenotype fit and variant evidence, and the two ratings sit at different
levels of it, because they rate different things. The evidence that certain variants cause a certain disease is a fact
about one diagnosis, so `variant_evidence` is a field of the diagnosis. The obvious place for the fit is beside it. That
works while an entry holds one diagnosis, and it breaks on a blended entry. Take the child with seizures and a hearing
loss again. The seizure disorder explains the seizures and nothing of the hearing loss, so on its own it fits the
recorded phenotype only in part. In the blended entry that is no weakness of the answer, because the entry's other
diagnosis explains the hearing loss. The fit can only be judged for an entry's diagnoses taken together, and a rating on
each diagnosis would need a rule for what it says beside another diagnosis. So `phenotype_fit` is a field of the entry,
where it needs no such rule. An entry is not held to explain all that the registry records of the family, and its rating
says how far it falls short.

Each rating has a level, which is strong, moderate or weak, and a reason of one line. The record's contract defines the
three levels of each rating, in the comment on the rating's field
([`candidate_diagnoses.proto`](../../schema/proto/themis/widgets/models/candidate_diagnoses.proto)), and this doc does
not repeat them. Variant evidence is measured by how well established it is that these variants cause the disease.
Phenotype fit is measured against the recorded phenotype of the affected members. Here are the seizure disorder as an
entry of its own and one further entry that the same run could have written, with invented values:

```
an entry    one diagnosis
  phenotype fit      weak      "Explains the seizures and not the hearing loss."
  variants           chr2    1000200   G > A                      heterozygous
  disease            "Example seizure disorder"     ontology_id   MONDO:9999900
  inheritance        autosomal dominant
  variant evidence   strong    "Reported as the cause in several unrelated families, and de novo here."

an entry    one diagnosis
  phenotype fit      strong    "The syndrome includes seizures and hearing loss."
  variants           chr13   6000700   T > C                      heterozygous
  disease            "Example syndrome, type 2"     no ontology id
  inheritance        autosomal recessive
  variant evidence   weak      "One variant found, and no second in the gene."
```

The first entry leaves the hearing loss unexplained, so the agent rates its fit as weak. The rating is the entry's: the
blended entry with the same diagnosis in it explains both findings and rates its fit as strong. The second entry is a
recessive syndrome that would explain both findings, so its fit is strong. The child carries one variant in its gene and
the run found no second, so the diagnosis rates its variant evidence as weak.

A rating has three levels because the first thing that a reader asks of the leading entry is how good it is. The
smallest statement that serves weak candidates is a marker, set where a candidate is weak and absent otherwise. Under a
marker, an entry whose variant is an established cause of its disease and an entry that needs a segregation study first
are drawn alike, and the first view cannot tell an analyst which of the two they are looking at. §"Alternatives
considered" says what the marker does better.

A rating is a statement that the agent makes. An entry or a diagnosis without one makes no statement on that side, so a
reader cannot take the absence as a claim that the fit is good or that the evidence is strong, and the widget draws an
unset fit or variant evidence as "not rated". A rating of the variant evidence is also no classification of a variant.
It is the agent's reading of the evidence for one diagnosis, and an SVCv4 class is the result of a variant
classification (§"One family scenario"). No rule of the record ties a rating to any other field, beyond the rule that a
reason comes with a level.

A diagnosis can state a third rating, its segregation: how well its variants go with the disease in the family, by how
the sequenced members carry them. The obvious design has the widget work this out. The record holds a call for every
sequenced member, the registry says who is affected, and the diagnosis states its mode of inheritance, so code can count
the members whose genotype fits the mode. That count is right where the disease is fully penetrant, every member's
status is recorded correctly and each variant acts alone. It misleads in the families where a curator most needs the
reading. Take a dominant variant that five affected members of a family carry, and that one unaffected aunt carries too.
A rule that assumes full penetrance says that the variant does not segregate. An analyst who knows that the disease
often starts late in life reads the same calls as support for the diagnosis. A parent who is mosaic for the variant, a
member whose recorded phenotype is incomplete, and two variants that lie on one copy break the rule as well. So the
reading is a judgement, and the agent states it (§"Where a shown value is established"). `segregation` is a rating on
the diagnosis beside `variant_evidence`, with the same three levels and a reason of one line, and the comment on the
field defines what each level says. The variant evidence can still rest on how the variants segregate. The segregation
rating states that one part by itself, so that a curator can hold it against the members' calls.

The agent leaves the segregation unset where the family's data say nothing about it, as where one member alone is
sequenced. The widget then draws no line for it, where an unset fit or variant evidence reads "not rated". The two
differ because a family with one sequenced member has no segregation to rate, and "not rated" would read as a rating
that the agent skipped. What the widget shows of the calls is what they state. An entry's pedigree draws each sequenced
member's genotype in one colour, whatever the mode of inheritance. In a family with two or more sequenced affected
members, a variant's line also counts the affected members whose call says that they carry the variant, such as "2 of
2", which is a count of stated values (§"What stays in the web app"). The cost is that a curator has no reading of the
calls that is independent of the agent's.

The record has no field for a confidence in an entry. The order of the list already says which answer the agent holds
likeliest, and a confidence beside it would be a number that the agent asserts, with nothing to check it against. A
rating differs from a confidence in what a reader can do with it. It says which part of a claim is strong or weak, and
its reason says why, so a curator can check that part: the fit against what the registry records of the family, and the
variant evidence against the facts that the record holds for the variant (§"Facts with their sources").

Above the entries the record states an outcome for the list as a whole: that its first entry is a strong candidate, that
it is a possible candidate, or that the list holds no strong candidate. A summary of the result in one sentence goes
with it. An analyst reads these two before anything else on the widget.

The obvious design computes the outcome from the ratings of the first entry, so that the two cannot disagree. The
outcome does not follow from them. An entry has one rating of its fit and one rating of the variant evidence for each of
its diagnoses, and no rule says what a strong fit with moderate evidence amounts to. Whether the first entry is likely
the explanation also depends on things that neither rating covers, such as how close the second entry comes. Take two
runs on a child whose parents were not sequenced. Both end with the same variant of uncertain effect in a gene that fits
the phenotype, and both rate the fit as strong and the variant evidence as weak. One run can hold that this is a
possible candidate. The other can hold that nothing is convincing without the parents' genotypes, and call it no strong
candidate. Either call can be defended, and a curator can dispute it.

So the outcome is the agent's own call, stated beside the ratings. The record has one rule for it: a list with no entry
states the outcome "no strong candidate". An outcome that claims a candidate therefore needs an entry, and an empty list
cannot leave its outcome unstated (§"How a run ends"). A list of leads of which none convinces can state "no strong
candidate" as well, as in the second run above. The cost is that nothing checks an outcome against the ratings beneath
it. A record can say "strong candidate" over an entry whose ratings are weak, and only a reader catches that.

Nothing in the design says where a weak candidate ranks, either against a stronger one or against one that is weak in
the other way. The list is best first as the agent judges it, whatever the ratings say. The design has no ranking rule
until runs show where agents place weak candidates (§Open questions).

The ratings and the outcome have two readers. The widget draws them for the curator: the outcome and the summary at its
top, the fit once on its entry, and the variant evidence beside its diagnosis, with the segregation under it where the
diagnosis states one. The run-review harness shows them in its rendering of a run's list to whoever reads the run in the
run-review loop. No evaluation reads them. Where the harness restates a list as a submission to an evaluation, that
format holds the entries with their diagnoses and variants and has no place for a rating, an outcome or a reason, and
the harness leaves them out.

#### The reasoning of an entry

A curator who doubts an entry wants to know why it ranks where it does and what speaks against it. That is reasoning
with sources, and the obvious home for it is the document: one paragraph for each entry below the widget, in the
widget's order. Prose is where the agent argues everything else, and prose has directives for citing a paper and a
quote.

That design splits one entry across two places that only their order connects, and a curator's verdict shows where it
breaks. A verdict on an entry is a guard, which is a field that clears when the agent changes what it judges, and a
guard protects only what lies in its own message and beneath it (§"A curator's judgements"). Suppose a curator marks
entry 1 as viable after reading that its variant arose de novo. The agent later finds that it misread the father's
genotype and rewrites its reasoning. With the reasoning in a paragraph of the document, the verdict stands over an
argument that the curator never saw. With the reasoning in the entry, the rewrite clears the verdict. A reader of the
first design also goes back and forth between a row of the widget and a paragraph further down, and after every
re-ranking the paragraphs have to be reordered to match.

So the reasoning is part of the entry. An entry holds its rationale, which says why it ranks where it does, and a
separate statement of what speaks against it. It also holds citations, each a document of the literature store with an
optional quote, which is the pattern that the other payloads use ([`document-widgets.md`](document-widgets.md)
§"Patterns a payload follows"). The widget shows the start of the rationale on a closed entry and the whole of it when
the entry is opened.

The comparison with the phenotype is typed as well. A diagnosis lists the recorded phenotype terms that it explains. An
entry lists the terms recorded as present in an affected member that it leaves unexplained. Both name the terms by the
registry's ids, so the widget draws them with the registry's labels (§"The family in a record and in the registry"). The
two lists sit at different levels for the reason that the ratings do: a term is explained by one diagnosis, and it is
unexplained only when no diagnosis of the entry explains it. In the blended entry above, the seizure disorder lists the
seizure terms, the hearing loss lists the hearing term, and the entry leaves none open. As an entry of its own, the
seizure disorder leaves the hearing term unexplained, which is what its weak fit sums up in a word. A curator checks a
fit rating against these lists.

Each of the two lists has a second one beside it for the features that the registry records in free text alone (§"The
family in a record and in the registry"). A diagnosis lists the features that it explains, and an entry lists the
features of an affected member that it leaves unexplained. The widget draws features after terms: among what a diagnosis
explains, among what its entry leaves unexplained, and among what another diagnosis of the entry explains. For the man
with the note on his hearing, his night vision and his kidney cysts, an entry of two diagnoses can state that one
explains "Hearing loss in both ears from his twenties", that the other explains "Poor night vision since school age",
and that the entry leaves "Kidney cysts" unexplained.

A term has an id, and a feature has only its words. Under a diagnosis the widget lists what the entry's other diagnoses
explain, and for that it treats two features of one entry as the same feature exactly when their words are the same. It
compares nothing else, because a rule that matched two wordings of one finding would be a judgement in the web app
(§"What stays in the web app"). The field's comment states this comparison, so that the agent writes a feature with the
same words wherever an entry lists it. Where the agent words one feature in two ways, the widget draws two features. The
record's rules narrow how two texts of one feature can differ without the agent meaning it: a feature is one line of
words with one space between them, and it holds no other whitespace and no character that is not drawn.

A feature's free wording has one more cost that a term's id does not have. A continuation that words a feature
differently has changed the record. A reworded highlighted feature clears the curator's tick and note on the summary,
and a reworded feature of an entry clears the entry's verdict and note (§"A curator's judgements").

The obvious alternative states each feature once. An entry would hold its features, each with a key, and a diagnosis
would refer to the features that it explains by key, so that two wordings of one feature could not exist in one entry.
That shape needs a key that the agent writes for every feature and a rule across fields that refuses a reference to no
feature. A rule across fields that fails costs a reader the whole record
([`general.md`](../style/general.md#make-the-invalid-state-unrepresentable)), while two wordings of one feature cost a
curator one row that is drawn twice. The term lists have the same nested shape, and they need no such rule because an id
has one spelling.

The features are lists of their own, and the term lists do not hold a second kind of element. A record's schema grows by
addition ([`proto.md`](proto.md) §"Schema evolution"), so the term lists stay as they are, and one new list that could
hold either kind would give a term two places to be stated.

Reasoning in a record has costs. A field of a record is plain text of bounded length, with no markdown and none of the
document's directives, so an argument that needs a table or a figure has no place in it. The document below the widgets
also no longer reads as the whole analysis: a reader of the markdown file alone finds the search and the open items, and
has to decode the record for the result.

#### Candidates set aside

A run considers more candidates than it lists. Some it rules out, and some fall off the end of the list because ten
entries rank above them. A curator needs to see both kinds, to know what was considered and to disagree with a removal.

So the record has a second list, of the candidates set aside. Each says what was set aside and why: what excludes the
candidate, or that ten entries rank above it. What was set aside is stated as plain text, because it is often no
variant. It can be a gene in which no variant survived a filter, or a region. Weakness alone is no reason to set a
candidate aside, because a weak candidate is listed with its ratings: a poor fit to the recorded phenotype excludes no
candidate. Where a reason says that something is absent, it names the search that it rests on (§"The search behind each
statement").

The obvious home for these is a section of the document, beside the search that produced them. They are in the record
because the widget draws them under the entries, as one closed row that names what was set aside. A reader then sees
what the list leaves out in the place where they read the list, and a tool that reads the record gets what was
considered together with what was listed.

#### Facts with their sources

An entry's ratings and its reasoning rest on facts: how each member carries a variant, how common it is in the
population, what the predictors say about it, what ClinVar holds, and how well established the gene's link to the
disease is. An analyst who doubts a rating wants those facts beside it.

The obvious design has the agent write them. It looked every one of them up during its search, so they are in its
context, and a record with a few more fields costs it little. That design breaks on what a reader can then trust. A
count that a model typed reads exactly like a count that was copied from a source, and nothing in a record tells the two
apart. Removing that doubt is what a widget is for ([`document-widgets.md`](document-widgets.md) §Overview). An allele
count with a digit dropped still looks like an allele count.

So code fills the facts. The guest SDK has a builder, `themis.agent.candidate_diagnoses`
([`candidate_diagnoses.py`](../../themis/services/sandbox_worker/guest/candidate_diagnoses.py)), to which the agent
gives its judgement: the entries with their diagnoses, their variants, their ratings and their reasoning. For each
variant and each gene the builder fetches the facts itself, inside the sandbox, and writes them into the record as typed
blocks. Each block names its source, which is the table or the rpc that answered, and the versions of the datasets
behind the answer. In a diagnosis's evidence the widget says a block's source and its versions in the help on the
block's heading, which opens on hover and on keyboard focus, and a variant's full evidence lists each block's source
under the block. The source lists every dataset that the block reads, by the annotation source and the type that the
annotator gives the dataset in the tables' manifest. The pipeline joins some columns from a file, as it does gnomAD's
constraint values, and the manifest states the file's name and no version of it. Such a dataset is listed by the name
that the manifest gives the file's source and by the file's name. The constraint block is the exception. Its values are
in two tables, and each value is joined from a file of its own. Its source lists the tables and the files of the values
that the block holds, and of no other value. A dataset whose source the manifest lacks is listed with the words
`no version stated`, so a missing version does not look like a dataset that was not read; a source that the annotator
has renamed reads the same, because its manifest looks like one without the source. A manifest that has the source and
not the type that the block reads has the type under another name, and the builder refuses such tables before it asks
any service. A block holds no time of retrieval, so two builds from unchanged sources write the same bytes.

The facts lie with the claim that they bear on. A variant holds the facts about it, and a diagnosis holds the facts
about its gene. A reader finds a variant's population counts in the variant, and no code joins the two after the record
is written. Two diagnoses can read one variant on two genes or on two transcripts, and each then holds the variant with
the facts that fit its own reading. A gene that two diagnoses name has its facts in both. The builder writes every block
anew each time it fills the record, so the facts are about the variant as it was stated at that fill. A curator's
verdict on an entry covers the facts beneath it, which §"A curator's judgements" argues, and §"Alternatives considered"
weighs keeping the facts in lists beside the ranking.

| Block of facts   | What it tells a reader                                                                                                                                                                                                                  | Where the builder reads it                                                                               |
| ---------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| Calls            | What the tables state of each sequenced member at the variant: the genotype as written, whether the member carries the allele and the tables' zygosity, with the read depth, the reads that carry the variant, and the genotype quality | The family's annotation tables                                                                           |
| Annotation       | The variant on one transcript of the gene: its HGVS names, every consequence term that the tables state for it there, and its gene                                                                                                      | The family's annotation tables                                                                           |
| Population       | How often the variant is seen in gnomAD: the joint counts, and what each callset counts, overall and by ancestry group, with the homozygotes and the hemizygotes                                                                        | The family's annotation tables                                                                           |
| Predictor scores | The REVEL, AlphaMissense and SpliceAI2 scores, and for a missense change the score of the SVCv4 policy's predictor with the initial points of the framework's threshold table                                                           | The family's annotation tables                                                                           |
| Constraint       | gnomAD's constraint where the variant lies: the regional missense constraint and the MPC score on the variant's transcript, and the genomic constraint of the 1 kb window around the variant                                            | The family's annotation tables                                                                           |
| ClinVar          | ClinVar's aggregate record of the variant: its classification, its review stars and the conditions it names                                                                                                                             | The family's annotation tables                                                                           |
| Gene validity    | The gene's links to diseases as ClinGen and GenCC curate them, each with its disease, its mode of inheritance and every statement that the source holds of it: a classification, its submitter and its date                             | The gene-disease service, in one call for each gene                                                      |
| Panels           | The gene's entries on PanelApp Australia's panels, each with its confidence level and its mode of inheritance                                                                                                                           | The snapshot of PanelApp Australia that every session reads                                              |
| Gene view        | One transcript of the gene with the diagnosis's sequence variants on it, each coloured by the first of its consequence terms                                                                                                            | The variants from the family's annotation tables, and the transcript's exons from the transcript service |

The first six blocks belong to a variant and the last three to a diagnosis's gene. The policy's predictor is marked
because the SVCv4 framework's predictor policy selects one predictor for a gene ([`themis/svcv4`](../../themis/svcv4)).
An analyst sees which score the framework would count, and the initial points that the framework's threshold table gives
that score, without a classification being run. The framework multiplies positive initial points by a factor for the
gene's mechanism and for how relevant the exon is. Both are judgements of a classification, so the framework can count
less than the points shown, down to nothing, and the widget's help says so.

The annotation holds every consequence term that the tables state for the variant on its transcript, in the tables'
order, which the annotation pipeline sorts by severity. The obvious record holds the first term alone, the most severe.
A substitution in the last base of an exon then reads as a missense change, and nothing says that the annotator also
places it in the splice region. The first term is a pick out of the annotator's list, and which term matters for a
diagnosis depends on how the variant acts. So the record holds the list, the widget draws every term, and the policy's
predictor is looked up where the list holds a missense change at any place.

The annotation and the policy's predictor are on one transcript. For a variant that names a transcript (§"The record"),
it is that transcript, and the builder reads the consequence and the HGVS names from the variant's row on it in the
tables. For every other variant it is the gene's MANE Select transcript, which the tables state with the variant's names
on it. A variant that names the gene's MANE Select transcript is read from the same columns as a variant that names
none, so the two cannot show different consequences.

A gene without a MANE Select transcript has no default. The obvious fallback is the gene's canonical Ensembl transcript,
or the transcript on which the variant has its most severe consequence. Either depends on the rows that the tables hold
for the variant, so two variants of one gene could be described on two transcripts, with nothing to show that a choice
was made. Which transcript a variant is read on is the agent's judgement, and a fallback would make that judgement in
code. So the annotation of such a variant holds the genomic name alone, and its line lists the canonical Ensembl
transcripts on which the tables hold the variant, for the agent to name one.

The annotation marks its transcript as MANE Select where the tables state that accession as the gene's MANE Select
transcript. A MANE Select transcript has two accessions, one of RefSeq and one of Ensembl, and the tables state one of
them. A transcript without the mark can therefore still be the MANE Select transcript, under its other accession. So a
missing mark states nothing, and the widget's help text says so.

The builder takes nothing from another transcript. Where the tables hold no row of the variant on the transcript that it
names, the annotation holds the genomic name alone, and a line says which transcript has no row. The annotation also
holds the genomic name alone where the row states a gene other than the diagnosis's, or states no gene, because the
annotation would otherwise carry the diagnosis's gene for a transcript that the tables do not give it. Take the variant
in the retinal exon. Its facts show a missense change on the retinal transcript. Had the agent named a version of that
transcript that the tables do not hold, the facts would show no consequence, and they would not show the intronic one of
the MANE Select transcript. A wrong version is the likeliest slip in an accession, so the line then also gives the
version under which the tables hold the variant. Two diagnoses can read one variant on two transcripts, which is one
reason that each holds the variant with facts of its own.

The builder asks no service for a variant's consequence or for its position on a transcript. The annotation and the
policy's predictor take both from the variant's rows in the tables, and so does any view that places the record's
variants along the gene's transcript. Each is an exact lookup by the variant's fields as the record states them. Two
views of one record can then not show two consequences for one variant, which a second annotator behind a service could
produce.

Most facts come from the family's annotation tables ([`family-data.md`](family-data.md)). The agent's own search reads
these tables, so the record shows the values that its ranking rests on. The builder reads named columns of the tables.
It never opens a member's genome VCF or any other call file.

Reading named columns makes Themis depend on the tables' columns, and the annotation pipeline owns those
([`family-data.md`](family-data.md) §Non-goals). The obvious safeguard is a copy of the pipeline's column contract in
this repository, which the builder is checked against. A copy has nothing to keep it true: the pipeline changes its
contract without telling the copy, and a check against a stale copy passes. So Themis keeps no copy. The builder names
every column that it reads in one place, each with the type it expects, and nothing else in Themis names one. What makes
that safe is a rule that the pipeline keeps. Under one version of the tables no column changes its name, its type or its
meaning, and none is removed. A column may be added, and the version then stays as it is.

The builder holds the pipeline to that rule before it does anything else. It reads the tables' version from the set's
manifest and refuses a version that it was not written for. It then checks that every column it names is there with the
type it expects. A failure names the version, or the table and the column, and no service has been asked by then. The
two checks catch different faults. The check of the columns finds one that is gone or retyped. Only the version can tell
that a column has come to mean something else, which is why the builder refuses an unknown version even where every
column is present.

The population block states gnomAD's numbers as its sources state them, and it never adds two of them. gnomAD has an
exome callset and a genome callset. The tables hold three statements about an allele. One is the joint statement over
both callsets, from an archive that holds a count, a frequency and the homozygotes and nothing else. The other two are
each callset's own counts, with an allele number and with every ancestry group that the callset counts.

The obvious block has one line: the joint count, and beside it an allele number and ancestry groups that are summed over
the two callsets. That line mixes statements. The joint archive states no allele number, and a callset that does not
hold the allele states none either, so a sum can be a denominator that no source states. Take an allele that the genome
callset holds and the exome callset does not. Only the genomes count the Amish group, so that group has a count and an
allele number. Every other group has the genomes' half of a sum whose other half is missing. A reader of the summed
table sees one group with a denominator and nine without, and cannot tell why.

So the block holds the three statements side by side. The joint line has the count, the frequency and the homozygotes as
the archive states them, and no allele number. Each callset that holds the allele has its own count, allele number and
homozygotes, and its ancestry groups, each with its own denominator. A callset that does not hold the allele has
nothing. Where the joint archive lacks an allele that a callset holds, as for an insertion that gnomAD writes at another
position, the block has the callset's line and no joint line. The widget shows the joint line and the callsets as rows
of one table, and says so on the row of a callset that does not hold the allele. It may divide a callset's count by the
same callset's allele number, because both are counts of the same samples (§"What stays in the web app"), and it divides
the joint count by nothing.

Some facts are not a column as it stands. The tables hold no count of hemizygotes. What they hold is each callset's
count of the allele in males. On chromosome X outside the pseudoautosomal regions a male has one copy, so that count is
the callset's count of hemizygotes there, and the builder states it there and nowhere else.

A variant's ClinVar columns can be missing in two ways. A run of the pipeline that was given no ClinVar source leaves
the columns out, and the builder then writes no ClinVar block and a line that says so. Where the columns exist, they can
be null at a row. A null is what a variant without a ClinVar record has. It is also what a row has whose ClinVar columns
were emptied before the tables were registered, as they are at the masked positions of an evaluation session
([`family-data.md`](family-data.md) §"Files are served as they are, and masked data stays behind an rpc"). The tables
cannot tell the two apart. So the widget says "No ClinVar record in the family's tables", and never that ClinVar has no
record. The block holds ClinVar's aggregate record and none of the submissions behind it, which the tables do not hold.

The policy's predictor is shown for a missense change on that transcript. Where the policy selects AlphaMissense for the
gene, the tables can give the score, with one restriction: they hold AlphaMissense on Ensembl transcripts only, and the
transcript that the annotation shows need not be one. An Ensembl transcript has the score of its own row. The MANE
Select transcript is shown under its RefSeq accession, so the builder takes its score from the gene's canonical Ensembl
transcript, and only where that transcript states the same protein change. Any other RefSeq transcript has no score in
the tables, and the builder does not give it the score of a different transcript. In either case the builder takes a
score only where it is no isoform prediction: the tables mark a score that comes from AlphaMissense's file of isoform
predictions and not from its main file, and such a score is not the policy's and earns no points. The builder still
lists it among the variant's scores, as a kind of score of its own and marked as not selected, because a curator who
reads a diagnosis on a transcript other than the default should see the score that exists. The tables hold no score on a
transcript for any other predictor that the policy can select. Where the tables hold no score of the policy's predictor
on the transcript that the annotation shows, the missense change has no selected score, and a line on the block says
which score is missing. The builder asks no service for that score: the agent has `Vep.Annotate` as a tool of its own,
and calls it where it judges that a case needs the score.

The constraint block holds three of gnomAD's values, each where the tables state one. The genomic constraint is a
z-score of the 1 kb window around the variant, so the builder reads it from the variant's own row. The regional missense
constraint and the MPC score are stated for a transcript. The builder reads them from the row that gives the
AlphaMissense score of the annotation's transcript, so the three values that the record shows for a transcript come from
one row of the tables. A variant on a RefSeq transcript that is not MANE Select therefore has the genomic z-score alone.
The tables state no threshold for any of these values, so the block marks none as constrained, and the widget draws them
without a colour. A variant for which the tables state none of the three has no constraint block.

The gene view is a block of a gene's facts that shows where the diagnosis's variants lie on the gene. It is a transcript
map ([`transcript-map-widget.md`](transcript-map-widget.md)): the exons of one transcript, and on them a point for each
sequence variant of the diagnosis, coloured by a consequence term of the variant. A diagnosis holds the facts about its
gene, so each diagnosis has a map of its own variants.

The obvious way to place a variant on a transcript is to ask a service. The transcript map's own builder does so: it
sends each variant to the evidence service, which projects it onto the transcript and asks Ensembl's VEP for its
consequence. For this record that would be a second annotator beside the tables. Take an intronic deletion of four bases
inside a repeat, on a gene of the minus strand. The tables name it by the last copy of the repeat along the transcript,
as HGVS asks, and the variant's line shows that name. The service projects the genome's last copy, which on the minus
strand is the first along the transcript, so the map would name the same deletion three bases further upstream. Both
names are defensible and a reader cannot know that they are one variant. The service is also slow where the tables are
not: one answer of VEP can take longer than the whole time that a build gives its lookups.

So the builder takes everything about a variant from what the record and the tables state. The map is of the transcript
that the annotations of the diagnosis's sequence variants are on. Each variant is drawn at the reference bases that the
record states for it, from its position to the last base of its reference allele, under the HGVS name of its annotation.
For a deletion or an insertion those bases start one base before the change, as the row of a call file does. The builder
does not trim the allele to find the changed bases, because that would spell the variant in a way that no source states.
A point has one colour, and an annotation holds a list of consequence terms. The map draws a variant in the colour of
the list's first term, which is the one that the tables call the worst consequence. The builder copies that term and
ranks nothing, and the variant's line beside the map shows the whole list. The one lookup is the exon table of the
transcript, which the transcript service reads from the pinned reference release
([`reference-data.md`](reference-data.md)). That is an exact lookup by accession, and for one release its answer never
changes. The map therefore holds no time of retrieval, like every other block.

A map is one transcript with marks on it. The record has one only where every sequence variant of the diagnosis is
annotated on the same transcript, and where that is a RefSeq transcript whose accession starts with `NM_`, the kind that
the release holds exon tables for. The builder draws every sequence variant of the diagnosis or no map at all, because a
map with one of two variants missing would read as a diagnosis of one variant. Where it draws none, a line says why: the
variants are annotated on two transcripts or on none, the release does not hold the transcript, the tables state a
variant on another reference sequence than the one to which the release aligns the transcript, or a variant's annotation
holds no consequence term, or its first term is one that a map has no colour for. A structural variant or a uniparental
disomy is never drawn, and a line beside the map of the diagnosis's other variants says so.

Both services are called through the hatch, as the agent's code calls them, so the builder's calls belong to the
Analysis's session and a session's ClinVar mask applies to them as it does to the agent's
([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §"The ClinVar mask"). The builder sends one request for each gene,
and the request names the gene and nothing else. The service answers it from the reference tables that it holds in
memory, without a call to another service, so a gene costs one short call however many diagnoses name it. The calls of
one build share a bounded time. The gene-disease calls share one span, and the lookups of exon tables share a second
span that begins after the first, so a slow answer about a gene costs no map. Each call gets what is left of its span as
its time limit. A service that has not answered by then leaves a line in the record, and a later build asks again only
for what is missing. The line names the rpc and says that the time limit was the builder's own and how long it was.
Where the call had been retried, it also states the status with which the earlier attempt failed. A line that said only
"no answer" would leave open whether the service was slow, the limit was too tight, or an upstream had failed before the
time ran out, and those call for different actions. A service that fails for the moment leaves the same kind of line. A
service can also answer about what the record states, for example that it holds no gene under an HGNC id or that the
release holds no such transcript. The line then holds the service's own words. For an unknown gene they state the
release of the HGNC set that the service read, because an id that HGNC approved later is answered in the same way. Every
other failure is a defect: a request that the service refuses, an answer that breaks its rpc's contract, or a rule of
the record that the validator cannot evaluate. The build then raises and returns no record, because such a failure says
nothing about the family and a curator cannot act on it. The panels need no call, because the snapshot of PanelApp
Australia is reference data that every session reads as tables ([`family-data.md`](family-data.md) §"Reference data is
served to every session").

Two vocabularies of the sources are typed in the record, because the widget orders and folds rows by them and may not
rank a source's words itself (§"Where a shown value is established"). A panel holds PanelApp's confidence level as one
of its four colours. The job that writes the snapshot refuses an entry with any other level, so a snapshot holds none. A
score names what it is a score of, as one of the kinds of score that the builder writes. The modes of inheritance stay
each source's own words, because the sources do not share a vocabulary: ClinGen curates one X-linked mode where GenCC
states a dominant and a recessive one, and the widget draws each as its source wrote it.

A gene has one entry in the record for each gene entry of a panel, and PanelApp holds a few genes in two gene entries of
one panel. The builder writes two such entries once where they state the same confidence level and the same mode of
inheritance, and writes both where they differ, because it cannot decide between two statements of the source. A panel
is identified by its id in the snapshot, so two panels that have the same name are two entries. The widget's chip counts
the entries at each level and calls them gene entries, since one panel can have two.

A validity curation is what one source holds of the gene for one disease under one mode of inheritance. It holds every
statement that the source makes of it, as the service's answer gives them: each with its classification in the
statement's own word, the submitter who states it and the date that the source gives it. GenCC files a statement for
each of its submitters, and on about a third of its entries the submitters do not state the same classification
([`evidence-interfaces.md`](evidence-interfaces.md)). Take a gene and a disease that one submitter classifies as
Definitive and another as Disputed. The obvious record holds one classification for the curation, the strongest, and the
curator reads "GenCC: Definitive". Which of two statements counts is a judgement, so the record holds both and no one
word for the curation, and the builder copies them in the order of the service's answer and ranks nothing. A curation of
ClinGen's own is a statement without a submitter. ClinGen's table can carry a disease and a mode twice, where its panel
curated the pair again, and the curation then holds both statements.

Two such statements of ClinGen differ in their classification and their date alone, and the later one can be the weaker.
The date also shows a reader which of two submitters who disagree wrote later. The obvious field for it is a parsed
date, which the widget could format and sort by. But the sources do not write one form. ClinGen writes a timestamp
(`2024-04-26T18:00:00.000Z`), and GenCC's submitters write theirs in several forms (`2018-03-30 13:31:56`,
`2021-09-14`), so a parser needs a rule for each form and fails or guesses on a form that it has not met. The record
therefore holds the date as the source writes it. The builder copies the text, the widget draws it unchanged in a column
beside the classification, and a statement whose source gives no date has an empty cell there. Nothing orders a
curation's statements by their date or marks the latest: they stand in the order of the source's table, which is not an
order in time. The cost is that one column holds dates in several forms, and that a reader compares them by eye.

The service's answer also holds the free-text note on the mechanism that a GenCC submitter files with a submission. The
record does not hold it. No view of a case analysis has a place for a paragraph of a submitter's prose on each row: the
table's cells are a few words long, and the run review prints the blocks that a gene's facts hold and not their content.
The note stays in the service's answer, which the agent can ask for itself, and the record gets a field for it when a
view shows it.

The record holds no level of the SVCv4 gene-disease validity gate beside a classification. A case analysis applies no
gate. For ClinGen's classifications the level would repeat the word. For GenCC's it would be a mapping between two
scales: "Supportive" has no level of its own on the gate's scale, and shown as Limited it would tell a curator that a
long-established gene caps its variants at uncertain significance. The gene-disease service states no level either. A
variant classification, which applies the gate, has the SVCv4 library look the level up from the classification of the
curation that the agent relies on ([`evidence-interfaces.md`](evidence-interfaces.md)).

The validity block lists every curation that the sources hold for the gene, each with the disease and the disease term
that its source states. The record does not say which of them is about the diagnosis's disease, and the widget marks
none: it shows them in a table with a row for each statement, in the order of their source, their disease and their mode
of inheritance, so that no classification stands first for being the highest. It counts the curations on the diagnosis's
title line. Whether a curation supports a diagnosis is subtle, because a curation on a broader, a narrower, a renamed or
a related term may or may not support it, and no rule over an ontology settles that. So the agent judges it from the
curations in front of it and states its reading in its reasoning, under the working norm "Deterministic code where it is
always right; the agent where the question is subtle" ([`CLAUDE.md`](../../CLAUDE.md)). The cost is that a diagnosis's
title line names no classification, so a curator opens the table to see how well the gene is established for the
disease.

A rule that holds one field to another has a place in the record only for one kind of mistake, as the style guide says
of every stored record ([`general.md`](../style/general.md#make-the-invalid-state-unrepresentable)): one that a writer
makes by judgement and can still correct when told, where a reader would otherwise show something false or fail to draw.
Take a variant without a zygosity (§"The record"). Only the agent can leave the zygosity out, the widget has no word for
a variant that states none, and the refusal reaches the agent in the result of its own call. The facts that the builder
writes are no statement of the agent's. A rule on them, for example that a variant has one score of each predictor, can
fire only on a defect of the builder. It then stops the agent's call, or hides the whole widget from a curator, over a
fault that neither of them can correct. So the builder's tests check what the builder writes, and the record has a rule
between two facts in one place only: a ClinVar block that says the tables hold no record holds nothing else. The cost is
that a defect of the builder reaches a reader, as two rows for one predictor, where a rule would have stopped the build.

A typed field cannot hold a word that its vocabulary lacks. The obvious handling leaves the block out and writes a line,
as for a source that did not answer. But a new word of a source is a fault that neither the agent nor a curator can act
on, and a line would hide it from the maintainers who have to add the word. So the builder raises on a source value that
the record has no form for, as it raises on a failure of a service that says nothing about the family. For a word that a
vocabulary lacks, the error gives the source and the word. For a value that breaks another rule of a field, such as a
ClinVar record of five review stars or a panel without a name, the error gives the source, the field and the rule.

Length is no such rule. A text or a list that a source states has no upper limit in the record. An HGVS name writes out
the bases of an insertion, so it is as long as the allele, and how many conditions a ClinVar record names, how many
curations a gene has and how many members of a family were sequenced is each the source's to say. Neither the pipeline
nor a source bounds any of them, so a limit at any number would stop the build for some valid family, over a value that
neither the agent nor a curator can shorten. The builder copies each such value whole and cuts none. A limit stays where
a form is closed by construction in this repository, or by its source's definition. Each classification of a curation is
one of the words that the gene-disease service admits, and the service fails on any other. A ClinVar record has at most
four review stars. A consequence term has no limit although the pipeline holds each term to its own vocabulary: that
vocabulary is closed in the pipeline's code, so a limit in the record could only fail on a term that the pipeline adds.

The record tells a source that answered with nothing apart from a source that did not answer. An answer with nothing is
a fact, and for a rare disease often the telling one. The gene-disease service answers and has no curation for the gene,
so the validity block has its source and an empty list. The snapshot holds no gene entry for the gene, so the panels
block has its source and an empty list too. That is not the statement that no panel lists the gene: the builder reads
PanelApp's gene entries, and a panel can list a gene through an STR entry or inside a region entry alone. A source that
did not answer leaves no block, and a line beside the gap says which block is missing and why: the tables hold no row
for the variant, the tables were made without ClinVar, or a service did not answer in time. The builder prints each line
on its standard error as well, so the agent reads in the result of its call what its record lacks.

The population block shows how narrow "answered with nothing" is. A position that gnomAD did not cover and an allele
that gnomAD covered and never saw both leave the tables' count columns empty, and the tables state a callset's coverage
only for an allele that the callset holds. So the tables cannot show whether gnomAD covered a position. For an allele of
a nuclear chromosome with no joint count and no count in either callset, the builder writes the block with its source
and with no line of counts. That says what the tables hold and no more. The widget words it "No gnomAD entry", and its
help text says that the tables do not show whether gnomAD covered the position. It never says "absent from gnomAD",
which would be a finding that the tables do not support.

A mitochondrial variant is a different case and gets no population block, with a line that says why. The block holds
counts of alleles in gnomAD's nuclear callsets, and gnomAD's mitochondrial data counts samples by their level of
heteroplasmy, which those fields cannot state.

A line can also stand beside a block that is filled in part, and says what the block lacks. A missense change whose
policy score no source holds has its other scores and such a line. A variant that the tables annotate on no transcript
of the diagnosis's gene has its genomic HGVS name and such a line. Within a block, a count that the source does not
state is unset and never zero. A callset's line without an allele number shows none, where a zero would read as a
measurement.

Take the blended entry. Its deletion on chromosome 7 is a structural variant. The tables hold the members' calls for it,
without read counts, and no source of any other block covers a structural variant, so each of those blocks has a line. A
record that held "not seen in the population" in the place of that line would turn a question that nobody asked into a
finding. A uniparental disomy has no block at all, because no caller writes one. A sequence variant that no row of the
tables states as the record states it has a line on every block as well. A change of several adjacent bases that is
written as one variant, where the tables hold it as separate single-base rows, is such a variant.

Depending on the pipeline's rule has costs. Tables of a version that the builder was not written for stop it, and with
it the writing of the record, until someone has read the pipeline's contract for that version and added the version to
the builder. And the rule is another repository's promise. A pipeline that changed a column's meaning under an unchanged
version would give wrong facts that no check here finds.

A block holds what the widget draws and no more. §"Alternatives considered" weighs storing each service's whole answer.

#### Where a shown value is established

The Candidates widget shows more than a ranking and a list of counts. A variant's line says where the variant in the
affected member came from. A panel's row says how confident PanelApp is in the gene. Each of these values has to be
established somewhere.

The obvious design computes each value in the widget, when it is drawn. Nothing is then stored twice, and a value that
rests on the registry always fits the registry as it is. That design fails in what it makes the widget. Take the label
"de novo". To say it, the widget has to decide whose calls count on a son's X chromosome, what a no-call in the father
means, whether two samples of the mother that disagree still show that she carries the variant, and whether a sibling
who carries it too rules the word out. Those are decisions about a family's data, made by code that no run called. The
agent cannot see the label or correct it. A tool that reads the record does not get it. And when the registry's record
of a parent is corrected, the label changes without a commit to show that it once read otherwise.

So every value that a reader is shown as a fact about the case is in the record, and it is established when the record
is written. Who establishes it follows from what kind of value it is. The builder writes what is an exact lookup or an
exact computation from stated inputs. The agent states what takes judgement. The widget draws, and §"What stays in the
web app" lists the work that it still does itself.

| What a reader sees                                                | Who establishes it                                                    | Where it is kept                           |
| ----------------------------------------------------------------- | --------------------------------------------------------------------- | ------------------------------------------ |
| Where a variant in the affected member came from                  | The agent, as part of its claim                                       | The variant, beside its zygosity           |
| How well a diagnosis's variants go with the disease in the family | The agent, as a rating with its reason                                | The diagnosis, beside its variant evidence |
| What the tables state of each sequenced member at the variant     | The builder, from the family's tables                                 | The variant's calls                        |
| Every statement of a gene's curation                              | The builder, which copies each from the gene-disease service's answer | The gene's facts                           |
| A panel's confidence in the gene                                  | The builder, as one of PanelApp's four levels                         | The gene's facts                           |
| A variant's consequences and its place on a transcript            | The builder, from the variant's rows in the family's tables           | The variant's annotation                   |

The origin of a variant is the agent's statement because the reading takes judgement, and because the agent has already
made it. Its search goes by inheritance pattern, so it knows which candidates neither parent carries. It can also rest
the statement on more than the calls, such as a parent's reads at a position where the caller made no call. Take family
`f-7`, whose father has no sample. The child is heterozygous for a variant that the mother does not carry. The variant
came from the father or arose new, and the data cannot say which, so the agent states the origin as unknown. The calls
still hold the exact part: the child's genotype and the mother's. The widget draws the stated origin beside the stated
zygosity, and the members' genotypes one step down, so a curator reads the claim next to the facts it rests on.

The obvious alternative has the builder compute the origin from the calls and the pedigree, which would give every run
the same reading and one that does not depend on the agent. It lost because the reading is not one computation. Its
simple cases are, and they are a few lines of the agent's own code. The rest are the decisions listed above, and writing
them into the builder would fix them for every family. What the builder does is check: where a stated origin, zygosity
and phase contradict each other, it tells the agent (§"The record").

The rule does not ask the agent to type what code can look up. A value that an exact lookup gives is better looked up by
the builder, which is why a member's call, a variant's consequences and a curation's statements are copied from their
sources. Nor does the rule ask the record to store what plain arithmetic on two of its numbers gives. Such a value is
computed where it is shown.

A lookup is the builder's only where it is right in every case. Where a source states several things, picking one is a
judgement that looks like a lookup: the most severe of an annotator's consequence terms, the strongest of several
submitters' classifications, the word hemizygous from the spelling of a genotype. Each is right in the common case and
wrong in a case that a curator would be misled by, so the record holds the list, every statement and the tables' own
values, and the reading is the agent's, under the working norm "Deterministic code where it is always right; the agent
where the question is subtle" ([`CLAUDE.md`](../../CLAUDE.md)).

Establishing values when the record is written has costs. A stated origin is as old as its revision. When the registry's
record of a member's parents is corrected, the origin stays as the agent wrote it until a run writes the record again. A
zygosity behaves the same way, because it rests on the registry's record of a member's sex. A curator also has no
reading that is independent of the agent: the widget shows what the calls are and does not say what they show. And the
record's contract grows with every view that needs a value, where a widget that computed the value would need no field.

#### What stays in the web app

The web app establishes no fact about a case. What it still does is presentation of what a record or a service states,
and each kind stays for a reason of its own:

| What the widget does                                                       | Examples                                                                                                                                                                                                                                                                                                      | Why it stays in the web app                                                                                                                                                                       |
| -------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| It words a stated value in a display label                                 | "het" for a heterozygous zygosity, "AD" for an autosomal dominant mode, and "LP" for a ClinVar classification that is, as a whole, "Likely pathogenic"                                                                                                                                                        | The label is an exact lookup of the whole value and changes nothing: a classification that is not one of the listed terms in full, such as one of several terms, is drawn as the record states it |
| It resolves a stated id to its label through a service                     | A phenotype term's name, a member's external id, the member whose sample a call names                                                                                                                                                                                                                         | The registry owns the label and corrects it, and a copy in a kept revision would not follow (§"The family in a record and in the registry")                                                       |
| It orders, groups, folds and counts rows by a field that the record states | A gene's curations by their source and their disease, "PanelApp gene entries: 2 Green, 1 Amber, 2 Red", how many of the sequenced affected members' calls state that the member carries a variant (a member whose samples' calls differ is left out), the reads view's tracks with the affected members first | The rows state the field, so any reader of the record can make the same fold                                                                                                                      |
| It does arithmetic on two numbers of one statement                         | A call's allele balance, from its reads that carry the variant and its depth; a callset's frequency, from its own count and allele number                                                                                                                                                                     | A stored result could disagree with the two numbers beside it                                                                                                                                     |
| It chooses how much a view shows around what the record names              | The window of the reads view and its flank, one window or two for a structural variant, whether the clipped bases of the reads are shown                                                                                                                                                                      | None of these states anything about the case, and a curator changes each in the viewer                                                                                                            |
| It decides what depends on the viewer or the moment                        | Whether this person may open a member's reads, whether the registry is available now                                                                                                                                                                                                                          | The answer differs with the reader and the time, so no revision can hold it                                                                                                                       |

The reads view needs the most care, because two of its defaults depend on the kind of variant. A curator opens the view
on a variant to look at the aligned reads. It opens on the bases that the variant states, with a flank on either side,
and its tracks are the family's samples that have aligned reads, which the registry lists and the browser fetches for
the family that the Analysis names. So the record holds no window and no track
([`document-widgets.md`](document-widgets.md) §"Widgets over live data carry references, not bytes"). For a structural
variant the view shows the clipped bases of each read, because a breakpoint is read off the reads that are clipped
there. That is a default of the view and no statement about the case: a curator switches it in the viewer, and the
record has no field for it. And the widget offers no reads view for a uniparental disomy, although the record states a
first and a last base for one. A disomy says where a stretch came from, and no read at either end shows that. The
alternative is a field in which the agent states that there is nothing to view, and a field that only ever states an
absence was judged worse than one rule in the widget.

Anything outside these kinds that derives, ranks, matches or defaults a value of a case belongs in the record's
contract. The cost of drawing the line here is that it has to be kept: a label that is matched on a part of a source's
free text, or a count that the widget words by the mode of inheritance, crosses it without any test failing.

#### A curator's judgements

A curator who reads the two widgets leaves judgements in them. On the Case widget they tick that the agent's phenotype
summary is accurate. On an entry they set a verdict, which is one of viable, follow up and not viable. On a variant they
tick that they looked at the reads. The summary and each entry also take a note. Each of these is a guard: a field of
the record that only a user sets, and that clears when the agent changes what it judges
([`document-widgets.md`](document-widgets.md) §"A user's judgement stands only while what it judges is unchanged").

The obvious course adds each judgement when something acts on it. A field of a contract should arrive with its reader,
and nothing yet collects verdicts into a conclusion of a case. The compatibility gate rules that course out. A released
payload type cannot gain a guard, and a message that holds none cannot gain one beneath it, because a sandbox worker of
an older build would not check the new field as a guard ([`document-widgets.md`](document-widgets.md) §"A guard protects
everything beside it unless it says otherwise"). A verdict that came later would therefore need a record of its own. It
would name each entry by its variants and its disease, and it could drift from the list that it judges. So every
judgement of the first view is declared in the first commit of its record, and each has a reader from that commit on:

| Judgement                               | What it judges                                                                                                                                                   | Who reads it                                                                                                                    |
| --------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| "Accurate" on the summary, and its note | The agent's phenotype summary and the terms and features it highlights                                                                                           | A colleague who opens the Analysis, who learns that someone compared the summary with the family's phenotype record             |
| The verdict on an entry, and its note   | Everything beneath the entry: what it claims, which is its diagnoses and their variants, the ratings and the reasoning, and the facts that were fetched for them | Whoever works on the case next, who sees which entries were triaged and how                                                     |
| "Reads checked" on a variant            | The variant as the record states it: its position, its alleles and how it is carried, its origin included                                                        | Whoever weighs the variant's evidence, who learns that a person looked at the reads and did not rely on the caller's call alone |

The agent meets the judgements as well. The helper through which it rewrites a record carries each judgement across
where what it judges is unchanged, and tells the agent which ones a rewrite cleared.

What clears a verdict follows from what it judges. The ownership rule matches entries, diagnoses and variants across two
revisions by an id that each carries. The builder derives a variant's id from its position and alleles, a diagnosis's id
from its variants and its disease, and an entry's id from its diagnoses. An entry therefore keeps its id for as long as
it claims the same variants for the same diseases, wherever it ranks, and a re-ranking alone clears nothing. A changed
rating or a rewritten rationale clears the entry's verdict and its note, and the curator judges the entry again. So does
a transcript that the agent names for a variant, or changes, because the consequence that the entry claims is read on
it. The tick on that variant's reads stays. The reads show the allele whichever transcript describes it, so the tick's
guard is declared to ignore the variant's transcript.

A changed fact clears the verdict and the note on its entry, and that follows from where the facts are kept (§"Facts
with their sources"). A guard judges everything beneath its message, and what a guard can be told to ignore is a field
of its own message and nothing deeper ([`document-widgets.md`](document-widgets.md) §"A guard protects everything beside
it unless it says otherwise"). The facts lie beneath the variant and the diagnosis, two levels below the entry, so the
verdict covers them, with no way to declare otherwise.

The obvious objection is that facts change without the agent changing anything. When that happens can be said exactly. A
record is written again only when its Analysis is continued. The builder then fills the facts anew, and each block
states its source with the release or the crawl date of the datasets behind it. The gene-disease curations and the panel
snapshot are refreshed every week. So where a source was refreshed between a curator's verdict and the next
continuation, the facts about a gene carry another date than before. That clears the verdict and the note of every entry
whose facts carry such a date, which is every entry that names a gene, also where no curation, no panel entry and no
count changed. A lookup that fails in the later build has the same effect, because it leaves a line where the earlier
build wrote a block. The tick on a variant's reads is not cleared.

Take a curator who marks an entry as not viable on Monday and writes a note saying why. On Thursday a colleague
continues the Analysis with a question about another entry, and the agent writes the record again. The panel snapshot
was crawled anew on Wednesday. The gene's panel entries are what they were, but their source now states Wednesday's
crawl, so the verdict and the note are cleared, although nothing that the agent claims about the entry differs from what
the curator judged. Lists of facts outside the entries would avoid that. They lost because the widget would then join
each variant to its facts by value after the record was written, which is the work that §"Where a shown value is
established" takes out of the widget (§"Alternatives considered").

The tick on a variant's reads is kept apart from the facts. Looking at the reads judges the call, and what a database
says about the variant has no bearing on it. The variant's facts are a field of the variant itself, so the tick's guard
is declared to ignore them, as it ignores the transcript. A refreshed count then clears the entry's verdict and leaves
the tick.

The placement has costs. The first is the one above: a continuation after a refresh clears the verdict and the note of
every entry that names a gene, whether or not a fact about the gene changed. The helper tells the agent which judgements
a rewrite cleared, and the note's text stays in the earlier revision, but the curator has to give the verdict again.
Within one session a later build reuses the answers of an earlier one (§"Facts with their sources"), so the rewrites of
one continuation do not clear a verdict by a lookup that failed once.

The second cost is that a fact is as old as its fill, and the facts are the builder's to write after any change. An
agent that changes a variant's position, or a diagnosis's gene, and writes the record without filling it again leaves
the earlier facts beneath the new variant or the new gene. The record then shows facts about another variant or another
gene, and no rule can see it. The rules see stale facts in one narrower case only: an annotation on another transcript
than the variant names.

Declaring the judgements ahead of a workflow has costs. The verdict's three values are fixed before anyone has worked
with them, although further values can be added, since the schema grows by addition. A note is a guard like the verdict
beside it, so a curator's note on an entry is cleared with the verdict when the agent changes the entry. And the tick on
the summary does not see the registry. The ownership rule compares revisions of the record, and the family's phenotype
is in none of them (§"The family in a record and in the registry"), so a term that is added to the registry after the
tick leaves the tick standing.

#### The working document

The kickoff of a case analysis closes with the working document's outline, as a classification's kickoff does (§"The
kickoff text is rendered, not stored"). The outline's wording is in
[`kickoff.ts`](../../apps/web/src/server/kickoff.ts). It has these parts, in this order:

| Part                  | What it holds                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Title                 | The family's external id and the diagnosis or diagnoses of the leading entry, or "no candidate found". Then a notice that the list of candidate diagnoses is not a diagnosis, and, until the run's closing step, that the ranking is not final.                                                                                                                                                                                                                                                   |
| Case                  | The Case widget, on a line of its own with no heading.                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| Candidates            | The Candidates widget, likewise.                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| Search                | How the candidates were found: the call files and annotation tables searched, the inheritance patterns considered, and for each search the filter as it ran, the number of rows it returned and the number of those rows the run read. Then what the run could not look at, which includes any result that it did not read whole. Where several members are affected, it covers the search made on the assumption that they share a cause and the search made on the assumption that they do not. |
| Open items            | What would confirm or exclude the leading entries, such as sequencing a parent to settle whether two variants are in trans, and the calls worth a curator's judgement.                                                                                                                                                                                                                                                                                                                            |
| Feedback / reflection | What cost time or left a result uncertain. What the agent had to find out for itself about the data, the files or the services, or found stated wrongly. What it could not do or could not find out. Where there is nothing of the kind, the section says so.                                                                                                                                                                                                                                     |

Throughout the document the agent names the family and its members by their external ids, which is what its reader knows
them by (§"The clinical picture is read from the registry"). The registry's ids are keys, and the document's prose does
not use them. The records do use them, for a phenotype term and for a sample, and the widgets show the names that the
registry gives for those keys (§"The family in a record and in the registry").

"Case" and "Candidates" are one line of the document each, the line that embeds the record. Neither has a heading in the
markdown, because each widget draws its own, and the kickoff's outline says so itself. The widgets come first and stand
together because the first view is meant to be taken in at one scan: who the family is, and what the analysis found. A
paragraph between them would push the result down the page.

The outline has no section on the family, on the entries or on what was set aside, because the widgets show all three. A
prose section on the family would be a second copy of the registry's record, worded differently on every run. The
reasoning behind each entry and the candidates set aside are fields of the record (§"The reasoning of an entry",
§"Candidates set aside"). What is left for prose is what no record has a field for: how the search was made, what is
still open, and what the agent has to report about the things it worked with.

The "Feedback / reflection" section is written for the maintainers of what the agent worked with: the data, the files,
the services and the skills. It asks for what happened and for what was missing or wrong, because a maintainer can act
on each of those. A fact that the agent had to find out for itself can be stated where the next agent reads it. A
statement that the agent found wrong can be corrected, and something that it could not do can be built. Where the agent
has nothing of the kind to report, the section says so, which tells its reader that the question was answered and not
skipped.

The obvious question for such a section asks the agent what it wants: which tools are missing, and which code of its own
it would rather have found as a finished helper function. That question names an improvement directly, which is what a
maintainer is looking for. It breaks because an agent answers it whether or not anything happened. Take an agent whose
every lookup succeeded and whose document has nothing open. Asked which tools are missing, it still names some, and its
list reads the same as a list that came from a lookup that failed. A maintainer cannot tell the two lists apart, and
cannot act on a wish before finding out what was behind it.

Section 6 of [`../PRODUCT.md`](../PRODUCT.md) ties both kinds of improvement to something that was observed. A line of a
guiding prompt encodes "only what steers past failure modes we actually observe". A new tool comes from a desire path,
which that section and [`../../GLOSSARY.md`](../../GLOSSARY.md) define as a custom analysis that the agent reaches for
repeatedly. So a request for a rule or a helper matters to a maintainer as a report that something failed or was
missing, and what the maintainer acts on is the failure or the missing fact. The section asks for those directly. It
serves desire paths in that observed sense: an analysis that the agent had to write for itself is part of what cost
time, and a maintainer can check the agent's account against the trace of its work. This has two costs. An agent's idea
for a tool has no place in the document unless something that happened led to it. Code that was quick to write and easy
to get wrong unnoticed also goes unreported, because to the agent it neither cost time nor left a result uncertain.

The outline of a variant classification ends with a section of the same name, which asks the same question for the same
reason.

#### The search behind each statement

A curator relies on some of the document's statements without being able to check them from the document: a statement
that something is absent, a count, and a statement that all of something was looked at. Examples are "no candidate in
the epilepsy genes", "14 variants passed the filter" and "every de novo call was read". Each tells the curator where
they need not look again.

The obvious "Search" section summarises the filters that the agent applied, which tells a curator what kind of search
was made. It breaks because a statement is only as wide as the search behind it, and a summary does not show how wide
that search was. Take an agent that searches the family's table of variants for rare variants in a list of epilepsy
genes. Its filter also requires a genotype quality of at least 20 in the child. The search returns 340 rows, and the
agent reads the first 100, which is as many as its output showed. Suppose the document then says "no candidate in the
epilepsy genes". That sentence is true of 100 rows that passed a quality threshold, and a curator reads it as a
statement about the genes.

So the "Search" section gives, for each search, the filter as it ran, the number of rows that it returned and the number
of those rows that the agent read. A result that the agent did not read whole is listed with what the run could not look
at. Among the candidates that the record sets aside, a reason that says that something is absent names the search that
it rests on. Here is how the example reads under these rules, with invented values and column names:

```
Search
  search 3             the child's calls in 212 epilepsy genes, from the family's table of variants
    filter             af < 0.0001 AND gq >= 20 AND gene IN (the 212 genes)
    returned           340 rows
    read               100 rows, the first 100 in the order returned
  could not look at    rows 101 to 340 of search 3

Set aside, in the record
  the epilepsy genes   No candidate among the 100 rows read of search 3.
```

A curator who reads this sees that 240 rows went unread. The filter line shows them as well that a call of low quality
in one of those genes was never among the rows returned. They can ask the agent to read the rest, or to search again
without the threshold. The cost is a longer "Search" section, and an agent that has to keep each search's filter and
counts as it works.

These statements also need a second reader. The agent that wrote the document made the searches itself, so it reads "no
candidate in the epilepsy genes" with search 3 in mind and does not notice what the sentence leaves out. A reader who
did not make the searches has only the sentence and the queries, and sees where the two differ. So the agent has a
sub-agent check the working document against its queries. A sub-agent is a copy of the agent that starts with the same
skills and tools and none of the agent's context ([`agent-runtime.md`](agent-runtime.md) §"Every delegate is a copy of
the coordinator"). The check comes when every section of the document is written, and the closing step of the run
follows it (§"How a run ends"). The scenario's skill states the check. The kickoff does not mention it, because the
kickoff carries the document's outline and the skill carries the rules of the work (§"The kickoff text is rendered, not
stored").

The agent gives the sub-agent the document's path and the directory of the snippets that it ran, which hold its queries.
The sub-agent checks every statement that something is absent, every count, and every statement that all of something
was looked at. It writes nothing to the document. The working document has one writer, the agent that the request came
to, and that agent corrects what the check finds.

The check has limits. The sub-agent runs the same model as the agent, so it can miss a statement, and it can report a
difference where there is none. Its answer is therefore a claim, which the agent that the request came to checks against
its own queries before it changes the document ([`agent-runtime.md`](agent-runtime.md) §"Mapping classification roles
onto the coordinator and its copies"). The snippets hold only the queries that the agent saved as files, and no snippet
holds the number of rows that the agent read. The directory of snippets is also no part of the repository, so it lasts
only for the execution of the sandbox job that wrote it. A later run of the same Analysis usually has an execution of
its own, where the earlier run's snippets are gone, and for the statements that rest on them the check can only run
again what the document describes.

The cost is one more sub-agent's work before every closing step. Every run takes longer and uses more of the model for
it, and a run whose document has nothing to correct pays the same.

#### How a run ends

The scenario's guiding prompt is the skill
[`diagnosing-family-cases`](../../agents/skills/diagnosing-family-cases/SKILL.md), one of the skills that the agent of
every scenario carries ([`agent-runtime.md`](agent-runtime.md)). The skill has the agent write each record as soon as it
has the record's content, as the classification skill does with its record: the Case record once it has read the family
from the registry, and the candidates record as soon as it holds one candidate that a curator should look at. For the
candidates the agent passes its entries to the builder, which fills in the facts (§"Facts with their sources"). The
widget helper validates each record and writes it, to `assets/case.binpb` and to `assets/candidates.binpb`. The agent
embeds the two files under the title, runs the document linter, and commits and pushes. It rewrites the candidates
record in the same way whenever the ranking changes, and once more in the closing step, which is the last step of a run.
In the closing step the agent writes the record for the last time, which is where the record is final, and the title's
notice stops saying that the ranking is not final. The check of the document by a sub-agent comes before that step, with
every section written, so what the agent corrects after the check is in the document and in the record that the closing
step leaves (§"The search behind each statement").

Each of those commits matters because the worker's teardown publishes only committed work. When an execution of the
sandbox job ends, the worker pushes the commits that the agent left unpushed and nothing else from the workspace
([`sandbox-worker.md`](sandbox-worker.md) §"The workspace is a repository, and the agent's git is the only git in it").
A ranking that was written and never committed is gone with the sandbox. So a run that is interrupted leaves the ranking
that it last committed, and a run that ends before it had any ranking leaves no candidates record. No record is a
different result from an empty list:

```
the final revision of the run's branch holds     what the run produced
assets/candidates.binpb with two entries         a list of two alternative answers
assets/candidates.binpb with no entries          a list that says the run found no candidate
no assets/candidates.binpb                       no list: the run ended before it had a ranking
```

An empty list is a statement about a finished search, and two things keep a run that was cut off from leaving one by
accident. The skill has the agent write an empty list only once its search has ended. And the record's rules refuse an
empty list that does not state the outcome "no strong candidate" (§"Ratings and an outcome"). A record with no entries
can therefore not be a placeholder that awaits its call. Whoever reads an empty list reads the agent's statement that it
searched and found nothing.

Writing the record early has a cost. A curator who opens the document during a run sees a ranking that is not final, and
the widget draws it exactly as it draws a final one, because nothing in the record marks it as provisional. The title's
notice has to make that clear, as it has to for a classification whose record is committed before its review: until the
closing step the notice says that the ranking is not final. Early in a run the state of the document shows it too,
because the sections below the widgets are still unwritten. That sign is gone by the time of the check, when every
section is written, and from then until the closing step the notice alone marks the ranking as provisional. Writing the
record only in the closing step would avoid this. It lost because a run that is cut short would then leave its
candidates in prose only, however far its search had got.

In the run-review loop case analysis has a scenario half of its own and shares the run half with every other scenario
([`run-review-loop.md`](run-review-loop.md) §"The run half knows nothing about variants"). Its half of the harness
([`tools/run_review/case_analysis/`](../../tools/run_review/case_analysis/)) reads the candidates record at the final
revision of the run's branch, and it reports a run with no record there as a run that produced nothing to compare. The
record names no case, because the Analysis's inputs already hold the family's id.

Where the harness restates a run's list as a submission to an evaluation, it has to decide whether the run submitted
anything. A run counts as having submitted when the fields of its ranking are well-formed: the entries, their diagnoses,
and each diagnosis's variants as the agent states them, its phase, disease, ontology id and mode of inheritance. A fault
in any other part of the record, such as a reason that is too long, does not cost the run its submission. The facts
beneath a variant and a diagnosis are no part of the ranking in this sense: the harness reads the fields that state the
claim and leaves the facts out. A variant's origin is no part of it either, because the format in which the list is
restated has no place for an origin. The harness submits the ranking as it would without the fault and notes the fault
beside the submission.

#### What each contract change carries

The two records and the `case_analysis` member of `AnalysisInputs` are separate contracts, and different checks bind how
each lands.

The records' schemas land in a contract change of their own, which is reviewed as an interface
([`review-policy.md`](review-policy.md)). A proto and its generated stubs cannot land alone. For each of the two payload
types the contract change adds four registrations beside them, which make the type known to the code that reads assets
([`document-widgets.md`](document-widgets.md) §"Declaring a widget type"):

| What the contract change adds                                                                                                                    | What fails without it                                                                                                                             |
| ------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| A placeholder entry in the web client's widget registry                                                                                          | [`registry.test.ts`](../../apps/web/src/components/widgets/registry.test.ts)                                                                      |
| The payload's file in the list that the browser's worker reads assets through                                                                    | [`payloads.test.ts`](../../apps/web/src/widgets/payloads.test.ts)                                                                                 |
| A re-export of the payload's generated module in the web app's index of widget models ([`index.ts`](../../apps/web/src/models/widgets/index.ts)) | No test of its own. The registry and the list import the payload's schema through this index, so the type check fails on those two entries.       |
| An import of the payload's stub in the Python asset module                                                                                       | [`test_widget_asset.py`](../../themis/widgets/tests/test_widget_asset.py) and [`test_ownership.py`](../../themis/widgets/tests/test_ownership.py) |

The helper, the linter and the push hook all decode through the asset module. With those additions an agent can already
write the two records, the linter and the push hook check them, and the workbench shows a placeholder in the place of
each. From that change onwards the compatibility gate ([`buf_compat.py`](../../tools/schema/buf_compat.py)) holds each
schema to additions and refuses a judgement field that its first commit did not declare (§"A curator's judgements").

The component that draws a record replaces its placeholder in a later change. The widget browser's example payloads land
with the component, because the test of the examples
([`widget-examples.test.tsx`](../../apps/web/src/server/widget-examples.test.tsx)) accepts only an example that a
component draws.

The `case_analysis` member cannot go ahead of its code (§"The three scenarios"). It lands in one PR with its labels, its
kickoff template and its default scope, which is the case that [`review-policy.md`](review-policy.md) §"What an
interface or migration PR can carry alongside the contract" describes for a union member under exhaustiveness tests.

### Choosing the model and the effort

Beside its inputs, a create request can state two settings of the run. One is the model that the Analysis runs on, which
is one of the models that the deployment offers. The other is the effort level, which is how much reasoning the model
spends on a turn. A request that states neither runs on the deployment's default model at the deployment's default
level. How a choice reaches the agent, what the web tier refuses and what it records are decided in
[`agent-runtime.md`](agent-runtime.md) §"The model and effort of an Analysis". This section decides where the two
settings sit in the request and on the workbench's surfaces.

The two settings are fields of the create request beside the data scope and the ClinVar mask (§"The family and the data
scope"), and they are no part of `AnalysisInputs`. The obvious place would be the inputs, because a creator fills the
settings in together with the scenario's fields. The inputs, however, say what the Analysis is about: the kickoff is
rendered from them, and every surface that names an Analysis reads them. A model and an effort level say how the run is
carried out. They apply to every scenario alike, and the agent is told neither. Keeping them out of the inputs also
means that two runs of one case on two models have the same inputs, so both runs receive the same kickoff and the
Project page lists both under the same identifying line.

The two settings differ from the scope and the mask in one respect. The scope and the mask belong to the session's
context, which the services resolve on each of the agent's calls. The model and the effort are stored with the Analysis
and are not in that context, so no service sees them.

The create composer shows the two settings as pickers under the fields of whichever scenario the Project page's selector
has selected ([`workbench-navigation.md`](workbench-navigation.md) §"One scenario at a time"), and it keeps what was
picked when the creator selects another scenario:

```
┌─ Create composer ────────────────────────────────────────────────────────────────┐
│   the fields of the selected scenario                                            │
│                                                                                  │
│ Model [ model-a (default) ▾ ]   Effort [ Default ▾ ]    ⌘↵ to create  [ Create ] │
└──────────────────────────────────────────────────────────────────────────────────┘
```

The model picker lists the ids that the deployment offers, with the default first and marked as the default. The effort
picker lists "Default" and the provider's five levels. A picker left on its default option sends nothing, so that
setting is left to the deployment.

The list of ids reaches the browser with the Project page, which is served to members of the Project only, and no rpc
returns it. A tool has no use for the list, because it states an id and the BFF checks that id against the list.

An Analysis's row on the Project page shows the model and the effort level that the Analysis was created with. Those are
the values that the BFF stored for it (§Storage), with the deployment's defaults filled in, so a row shows them also
where the creator picked nothing. They state what the Analysis asks for. Where another model answered a reply, the
transcript says so ([`agent-runtime.md`](agent-runtime.md) §"The model that answered").

A tool that creates Analyses without the browser states the two settings in the same fields of the request, as the
composer does. The run-review harness takes them as options of the command that runs a case analysis and records them
with the attempt, so that a resumed attempt is held to the same model and level. The create reply states the model and
the level that the new Analysis asks for. A deployment that does not know the two fields drops them without an error, so
the run-review harness refuses a reply that does not state the model and the level that it asked for.

### Presence and size validation at the boundary

A naive validation rule on string inputs is `min_len = 1`. That check passes when a curator enters twenty spaces into
`clinical_context`, starting an agent session with an empty clinical picture. Conversely, omitting an upper bound allows
arbitrarily large payloads. Because the BFF writes every input field inline into the `analyses` row and interpolates it
into the session's opening prompt, an unbounded field would permit unbounded database rows and unbounded input token
counts.

[`workbench.proto`](../../schema/proto/themis/workbench/models/workbench.proto) therefore enforces both presence and
length rules via `buf.validate` on every scenario field (mirrored client-side in the create composer to disable the
submit button while inputs are incomplete or over length):

- **Non-whitespace presence:** every field must contain a non-whitespace character (`this.matches('\\S')`). The optional
  fields, `kickoff_body` and `family_external_id`, are held to this rule and to their length bounds only where a request
  sets them. `family_external_id` has the length bound of an identifier field.
- **Bounded byte/character length:** identifier fields (`transcript` and `hgvs_c`) are capped at 255 characters, and
  prose fields (`clinical_context`, `prompt`, `kickoff_body`) are capped at 10,000 characters.
- **A path-safe family id:** the `family_id` of a family scenario has the grammar of a family's id in a data scope: 1 to
  64 characters of letters, digits, `_` and `-` ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §"The data
  scope"). An id outside it could never be served, so the boundary refuses it.

These checks run at the RPC boundary without external database or network lookups. Stricter identifier syntax patterns
remain deferred (§Open questions).

### Identity is derived

Every surface that names or summarizes an Analysis—the Project page's list, the header in the app bar, or the browser
page title—calls [`scenario.ts`](../../apps/web/src/lib/scenario.ts). When a new scenario is added to the platform,
[`scenario.ts`](../../apps/web/src/lib/scenario.ts) is the presentation half of the change. The other half is the
scenario's skill, which is added to the agent that every scenario runs ([`agent-runtime.md`](agent-runtime.md)), and its
kickoff template in [`kickoff.ts`](../../apps/web/src/server/kickoff.ts). For each scenario, the module derives:

- The **identifying line** (`analysisTitle`): `transcript:hgvs_c` for variant classification, the family for a family
  scenario, or the opening line of `prompt` (trimmed to 72 characters at a word boundary) for free-form. A family is
  shown by the external id that its Analysis stores, with the registry's id beside it. An Analysis that stores no
  external id shows the registry's id, labelled as the registry's id so that nobody takes it for the family's name.
- The **scenario label** (`scenarioLabel`): `"Variant classification"`, `"Case analysis"` and `"Free-form"`. The Project
  page renders these labels in its scenario selector, and the Analysis page app bar displays the label beneath the
  identifying line.
- The **group** that the Project page lists the Analysis under: the variant for a variant classification, the family for
  a family scenario, and none for free-form. [`workbench-navigation.md`](workbench-navigation.md) §"Groups" has the
  reason for each key. The module also derives the ids that the page's search field reads, which are the ids a group is
  known by.
- The **detail** (`analysisDetail`): the prose that a row on the Project page shows beside the time and the creator, and
  that the Analysis page's chrome reveals on hover.

A group's heading is the identifying line of its Analyses, shown once, and each row beneath it shows what the group's
Analyses do not share. A variant classification's row shows its clinical context, because two runs on
`NM_001382309.1:c.332del` can state different clinical pictures. A family scenario's row has no detail, because its
clinical picture is in the registry and its inputs hold nothing else to show. A family's identifying line comes from the
stored inputs like every other: the external id that the creator stated, with the registry's id beside it, or the
registry's id alone where the inputs hold no name. No page asks the registry for a family's name, and
[`project-families.md`](project-families.md) §"A family is shown by its external id" weighs that against a lookup when
the page is drawn.

Free-form has no group. If the page forced a heading above every Analysis, a `free_form` Analysis would slice its own
opening sentence into a heading and render the remainder of the sentence beneath it. Its row shows the instruction
instead.

Every row also displays when the Analysis was created (`created_at`) and who created it (`created_by`). Curators re-run
the same variant or case to compare results across agent versions, so two runs of `NM_001382309.1:c.332del` share a
heading and often a clinical context, and the time and the creator are what distinguish their rows.

```
Variant classification
  NM_001382309.1:c.332del                                                               2 analyses
     14 minutes ago   jane.roe@example.org   Proband with global developmental delay and hypotonia; de novo.
     3 Nov            john.doe@example.org   Proband with global developmental delay and hypotonia; de novo.

Free-form
     2 hours ago      john.doe@example.org   Compare ClinGen SVI splicing guidance against SVCv4 section 4.2 for …

In every view, after its groups (a newer scenario read by an older BFF)
  Created by a newer version of Themis
     5 minutes ago    jane.roe@example.org
```

When a newer build adds a branch to `AnalysisInputs` and writes an Analysis row, an older BFF build (during a rolling
deployment or a rollback) decodes the binary protobuf with the new branch preserved as an unknown field and sees
`inputs.scenario.case` as `undefined`. If [`scenario.ts`](../../apps/web/src/lib/scenario.ts) threw an exception on an
unset `oneof`, a single row written by a newer build would crash the entire server-rendered Project page listing.
Instead, [`scenario.ts`](../../apps/web/src/lib/scenario.ts) maps an unset `oneof` to `"Unrecognised scenario"`, and the
Project page lists the Analysis in a last group that says a newer version of Themis created it. This satisfies the
forward-compatibility guarantee in [`proto.md`](proto.md) §Schema evolution ("a reader parses every artifact ever
written"). In [`sql.ts`](../../apps/web/src/server/adapters/live/sql.ts), `listAnalysesIn` also catches binary decode
errors on individual rows and substitutes an empty `AnalysisInputs` message so a corrupt row degrades its own entry
while keeping the `/` listing intact (whereas direct point access via `getAnalysis` still raises an error).

This unknown-branch degradation relies on binary protobuf's unknown-field retention, so it applies to Cloud SQL reads
and every server-rendered surface. It does not apply across the browser-to-BFF Connect RPC seam, which uses proto3-JSON:
JSON payloads are keyed by field name and reject or drop unknown `oneof` members. Only the create composer sends
`AnalysisInputs` over that seam, and if a client sends a scenario that the server predates, the BFF rejects the
`CreateAnalysis` call because the `oneof` arrives unset.

### The kickoff text is rendered, not stored

When `createAnalysis` runs in [`data-plane.ts`](../../apps/web/src/server/adapters/live/data-plane.ts), the BFF passes
`AnalysisInputs` to [`kickoffText`](../../apps/web/src/server/kickoff.ts) to render the opening user turn of the
Analysis's conversation. The Analysis row stores only `AnalysisInputs`. The rendered text is handed to the session store
as the kickoff for the agent ([`session-store.md`](session-store.md#inbound-messages)), and it becomes the first entry
of the Analysis's transcript.

The rendered kickoff text specifies the case instance to work on and, for scenarios that produce a working document,
closes with the working document's outline (the required `##` sections and a one-line summary of what each section
holds). This divides responsibility with the agent's definition ([`agent-runtime.md`](agent-runtime.md)):

- The **kickoff turn** ([`kickoff.ts`](../../apps/web/src/server/kickoff.ts)) supplies the per-run inputs (`transcript`,
  `hgvs_c`, `clinical_context`) and the working document's section list. The curator reads this turn at the top of the
  conversation stream ([`conversation-view.md`](conversation-view.md)).
- The **guiding prompt** (the skill document in the agent's definition) supplies the detailed domain rules for each
  section, such as notice wording and evidence derivation formatting.

Each structured scenario's kickoff template is tailored to the clinical task it starts:

- **Variant classification** asks the agent to classify `transcript:hgvs_c` in the stated clinical context, and asks for
  **"the disease entity or entities"** associated with the gene ([`kickoff.ts`](../../apps/web/src/server/kickoff.ts)).
  Under ClinGen SVCv4 rule SM21, a single gene can map to multiple non-mutually-exclusive monogenic disease entities;
  asking for singular "the disease entity" would presuppose that only one entity exists before the run checks the
  gene-disease record. The same kickoff template opens every run in the automated run-review loop
  ([`run-review-loop.md`](run-review-loop.md)), whose `clinical_context` names the specific disease entity the variant
  is registered against, and closes with the working document's outline.
- **Case analysis** names family `family_id` on its first line and asks the agent for the candidate diagnoses of that
  family's case. The agent reads the family's members, their affected status and their phenotypes from the registry, and
  what the family and its members are called. The kickoff asks it to consider every affected member and, where several
  are affected, to search on the assumption that they share a cause and on the assumption that they do not (§"A family
  scenario names a family"). The kickoff then says how far the search goes. The agent makes the obvious checks first and
  stops as soon as it holds a strong candidate. Until then it goes deeper: it looks at what it has not yet looked at in
  the family's data, the annotations and the literature, it works out a variant's effect itself from the sequence and
  the reads where the annotations fall short, and it forms hypotheses about the cause and tests them. It ends without a
  candidate only when nothing is left that could plausibly hold the cause, and it follows a lead only as far as the
  lead's fit to the family justifies. The kickoff adds that a gene without a known disease can hold the cause. A
  candidate in such a gene belongs on the list as a possible new disease gene and is ranked by the strength of its
  evidence, like every other candidate, and the agent does not set it aside or rank it lower because its gene has no
  known disease. The kickoff also asks for a list of at most ten entries at the end of the run, best first, where an
  entry holds the diagnoses that the agent claims together. It closes with the working document's outline (§"The working
  document"). Everything after the first line is the kickoff's body, and this body is a default. The create composer
  shows it for editing, and a request whose inputs hold a `kickoff_body` gets that text in the default's place. The BFF
  always writes the first line itself from `family_id`, whatever the body holds. An edited body is part of the inputs
  and is stored with them, and the rendered kickoff is still not stored.

Rendering the kickoff on the server ensures that every run labeled `variant_classification` received the server's
classification instruction, which is what makes two runs of the same scenario comparable. The rendered kickoff is the
first entry of the Analysis's transcript, which is where the conversation view reads it
([`conversation-view.md`](conversation-view.md)). A second copy beside the inputs would be a column that nothing reads.

Rendering the kickoff on the fly shapes how runs are compared, trusted, and validated:

- **Comparability holds within a single BFF kickoff version, and the rendered kickoff is recorded in the transcript
  rather than alongside the inputs.** Both the kickoff prose and the working document outline are versioned with the BFF
  code in [`kickoff.ts`](../../apps/web/src/server/kickoff.ts). Editing `kickoff.ts` changes what future runs are asked
  without altering what earlier runs were asked. What was sent to an earlier run is the first entry of that Analysis's
  transcript ([`agent-runtime.md`](agent-runtime.md) §"Sessions, conversations, runs and rounds"), so the inputs need no
  version field beside them.
- **This is not a security boundary.** A curator filling in a scenario is expressing intent, just as they do when
  steering a running session, and `free_form` exists so they can ask for work no template covers. Prompt injection is
  *outside* content redirecting a run away from what its user asked for; a user's own inputs are not that.
- **Incomplete client payloads fail loud at creation time.** Because the server assembles the kickoff from validated
  fields inside a required `oneof`, a client bug that drops a required field fails boundary validation on
  `CreateAnalysis` instead of quietly sending a shortened prompt to the agent.

### Storage

The `analyses` table in Cloud SQL stores `AnalysisInputs` in a single `inputs bytea NOT NULL` column
([`0008_analysis_inputs.sql`](../../themis/migrate/migrations/0008_analysis_inputs.sql)), following the inline-binary
pattern in [`proto.md`](proto.md) §"Protos in Cloud SQL columns". Inline binary columns are often chosen to preserve
unknown fields across read-modify-write updates; here `analyses.inputs` is written once in `insertAnalysis`
([`sql.ts`](../../apps/web/src/server/adapters/live/sql.ts)) and never updated, so binary storage is chosen to keep
[`workbench.proto`](../../schema/proto/themis/workbench/models/workbench.proto) as the single schema. Because no SQL
query filters or projects inside `inputs`, `jsonb` would add proto3-JSON schema drift without buying useful
queryability.

The row also holds the model and the effort level that the Analysis's session runs on, in two columns of their own
beside `inputs`, because they are no part of `AnalysisInputs` (§"Choosing the model and the effort"). The BFF writes
both in the insert that creates the row, with the values of the request and the deployment's default for whichever the
request left out ([`agent-runtime.md`](agent-runtime.md) §"The model and effort of an Analysis"). Nothing changes them
afterwards: an Analysis's model and level are fixed, and the BFF's database login can insert into `analyses` and cannot
update it. `Analysis` carries the two values to the browser. Both columns are empty in a row that is older than the
columns. They are also empty in the row that a harness driving its own agent loop writes for a run that the platform
does not hold ([`run-review-loop.md`](run-review-loop.md) §"A run is created as a curator's would be"). Nothing recorded
what those runs ran on, so no value is filled in for them, and their rows show no model.

On the Connect RPC wire ([`workbench.proto`](../../schema/proto/themis/workbench/models/workbench.proto) and
[`rpc/workbench.proto`](../../schema/proto/themis/workbench/rpc/workbench.proto)), both `Analysis` (field 6) and
`CreateAnalysisRequest` (field 3) carry `inputs` as a nested `AnalysisInputs` message rather than raw `bytes`. Sharing
the typed message gives the create composer and the BFF the same generated TypeScript types and keeps the `oneof`
structure visible on the wire.

The legacy free-text `prompt` field retired in two steps because the database column and the protobuf message fields ran
on different clocks: migration [`0008_analysis_inputs.sql`](../../themis/migrate/migrations/0008_analysis_inputs.sql)
dropped the `prompt` column from `analyses`, and once all callers stopped setting the deprecated `prompt` fields on
`Analysis` and `CreateAnalysisRequest`, those protobuf fields were removed and both the field number and the field name
were marked `reserved` (`reserved 4; reserved "prompt";` on `Analysis` and `reserved 1; reserved "prompt";` on
`CreateAnalysisRequest`, [`models/workbench.proto`](../../schema/proto/themis/workbench/models/workbench.proto)).
Because the browser seam uses proto3-JSON ([`proto.md`](proto.md)), where the field name is the wire key, reserving the
name prevents a future field from colliding on JSON keys just as reserving the number prevents binary tag collisions.

Migration [`0008_analysis_inputs.sql`](../../themis/migrate/migrations/0008_analysis_inputs.sql) is destructive and
creates a brief failing window during deployment. Both costs were accepted for dev, which held no curator data worth
preserving. [`migrations.md`](migrations.md) §"How it runs" allows no new migration of this kind; `0008` itself runs on
a fresh prod before it holds any data, where it changes nothing. Its effects on dev:

- **Rows deleted by `0008`:** `0008` deletes all rows from `session_context` first (because its foreign key to
  `analyses` has no `ON DELETE CASCADE`) and then deletes all rows from `analyses` rather than backfilling them, which
  allows it to drop `prompt` and add `inputs bytea NOT NULL` without a default value. Those rows would have backfilled
  losslessly into a `free_form` `Analysis`, the old column being non-null and non-blank at the boundary, so the deletion
  is a choice rather than a forced loss: the rows in `dev` are development test runs, and keeping them would mean
  encoding protobuf bytes inside a SQL migration, which nothing in `dev` is worth. Any working-document blobs those
  development runs wrote to GCS remain as unreferenced objects keyed by deleted analysis IDs.
- **Deployment availability window:** `pulumi up` rolls Cloud Run to the new container image before `themis.migrate`
  applies `0008`, so the new BFF code runs against the pre-`0008` table schema until the migration finishes. During that
  window, reads fail because `analyses.inputs` does not exist yet, and creates fail because the old `analyses.prompt`
  column is `NOT NULL` with no default and the new code no longer populates it. Both errors clear automatically once
  `0008` completes. A browser tab still running the pre-deployment JavaScript bundle will also fail if it submits a
  `CreateAnalysis` request containing the old `prompt` field and no `inputs`; that failure clears when the curator
  reloads the page. Retiring a browser-sent field without such a window would take two deploys—stop sending it, then
  delete it—and the expand/contract shape otherwise called for here (the create path still writing the old column, the
  read path tolerating a missing `inputs`, the drop deferred to a later migration) is a compatibility mode in every
  reader and writer of a column that exists to be read one way.

## Alternatives considered

- **Model-generated title stored at creation time (the chat-app pattern).** A small language model can summarize any
  free-form prompt into a short title for a fraction of a cent per Analysis. However, generating a title puts an extra
  LLM network round trip on `CreateAnalysis`, requires falling back to a truncated prompt excerpt whenever the call
  fails, and produces a guessed title that curators may need to edit—which in turn requires a rename RPC, a mutable
  `title` column, and rename UI. Deriving the title deterministically from typed scenario inputs avoids all of those
  failure modes and extra surfaces.
- **Removing free-form altogether.** Requiring a structured scenario for every Analysis would guarantee structured
  identifiers on every Analysis. However, structured scenarios cover one kind of work today, so removing `free_form`
  would block curators from running any other investigation until a dedicated scenario exists for it.
- **Storing `inputs` as `jsonb` instead of `bytea`.** A `jsonb` column is directly readable in `psql` and queryable in
  SQL. However, no SQL query filters or projects inside `inputs`, and `jsonb` introduces proto3-JSON field-name and
  unknown-field drift between writers and readers.
- **A single `variant` string field carrying `transcript:hgvs_c`.** Storing a single combined string in
  `VariantClassificationInputs` would match the single input box in the create composer and save one protobuf field.
  However, every downstream consumer that resolves the transcript or the coding change would then have to split the
  string itself and agree on delimiter edge cases. Splitting once in [`scenario.ts`](../../apps/web/src/lib/scenario.ts)
  gives every downstream reader pre-separated `transcript` and `hgvs_c` fields.
- **A proband in a family scenario's kickoff.** The kickoff would name the proband beside the family, or Themis would
  derive one from the pedigree where the kickoff names none. A referral is usually about one person, so a named proband
  gives the agent a starting point and the working document a centre, and it matches how curators talk about a case.
  However, a registry need not mark a proband. Each creator would then have to pick one, so two runs of one case could
  differ in their starting point. Or a rule would have to pick, and between two affected siblings with the same parents
  a rule has only the order of registration to go on. The analysis also has to consider every affected member whichever
  of them is named (§"A family scenario names a family").

### Two family scenarios

A first-pass scenario would search the family's data, rank its candidates and stop, with a small record of the entries,
their diagnoses and their variants. A second scenario, the full analysis of the case, would go on to classify the
candidates that it keeps and to write a conclusion. The split gives the first pass a narrow contract that settles early,
and it leaves the result of the full analysis open until it is designed with the people who sign a case off. Two runs of
the first pass are comparable in the plainest way, because both stop at the same step.

It lost on what the second scenario would add. Classification under the SVCv4 framework is a scenario already, with a
record and a review of its own, and its unit is one variant (§"One family scenario"). What analysts ask of the list
beyond its order is how strong each entry is, why it ranks where it does and what the evidence says. Those belong to the
list itself. A first pass without them would be a list that a curator cannot doubt without reading the prose beneath it,
and a first pass with them is most of a case analysis, which leaves the second scenario no result of its own. Two
scenarios would also ask a curator to choose between them before any data is read, and each would make the search for
candidates.

### One record for both widgets

One payload would hold the phenotype summary beside the candidates, and one component would draw both parts. That is one
file to write and to embed, its two parts cannot be out of step, and a tool reads the summary of the case and the result
in one decode.

It lost because the two parts are written at different times and can be wanted apart. The agent can write the summary as
soon as it has read the registry, before any search, so a run that ends early still leaves it, while the candidates are
rewritten whenever the ranking changes. A widget is also one file of one type
([`document-widgets.md`](document-widgets.md) §"One directive, and the file names its own type"). One record would
therefore make the two widgets one component, and a later family scenario with a different result could not show the
Case widget without the candidates. The cost of two records is that a document can hold one and lack the other.

### A snapshot of the family in the record

The record would hold the members, their phenotype terms and their samples as the agent read them, filled by code from
the answer of `DescribeFamily` so that no model types them. The widget would then draw the family that the agent
reasoned about, at every revision, without a call to the registry and whether or not the registry is available. The
agent's summary, its lists of terms and the family beside them could not disagree.

It lost because of where a record is kept. A pushed revision stays indefinitely and is readable by every later member of
the Project, while access to participant data is checked against the reader at each read
([`document-widgets.md`](document-widgets.md) §"Widgets over live data carry references, not bytes"). A snapshot would
put a family's phenotype terms and free-text notes into every revision that the agent pushed, where a correction in the
registry does not reach them. It would also be a second copy of records that the family list shows from the registry,
and the two would differ after the first correction. §"The family in a record and in the registry" states what reading
at the time of showing costs. The same section weighs the feature lists, which put a part of a note's content into a
revision in the agent's words.

### The agent codes the free text as terms

The agent would find a phenotype term for each finding of a member's notes and list term ids alone, for the terms that
the registry records and for the terms it chose itself. A record would then have one kind of list, and every phenotype
in it would have a place in the ontology.

It lost for two reasons. Choosing a term loses what the note says beyond it: no term states that a hearing loss began in
a man's twenties and that he has had poor night vision since school age. And a term that the agent chose is one that the
registry does not record for the family. The registry's answer carries labels for a family's recorded terms only, so the
widgets would draw every such term as a bare id that is marked as missing from the family's record, which is how they
draw a mistyped id. §"The family in a record and in the registry" describes the feature lists that a record has in its
place.

### The agent types the facts

The agent would write a variant's counts, scores and ClinVar record into the record itself. No builder would have to be
maintained, a record would be written without a round of lookups, and the agent could include a fact from a source that
no service covers, such as a functional study in a paper.

It lost because a reader could not tell a typed fact from a fetched one (§"Facts with their sources"). A fact that only
the agent can supply still has a place: the entry's reasoning, with a citation.

### Each service's whole answer in the record

Every fact would be asked of an evidence service, and a block would hold the service's own answer message. Nothing would
be chosen or dropped between the service and the record, the record's schema would need no blocks of its own, and an
answer that a service signs could be verified by any reader of the record (§Open questions). The builder would also read
no column of the family's tables, so Themis would not depend on the pipeline's version rule (§"Facts with their
sources").

It lost on what an answer holds and on where the facts are. An answer states when it was retrieved, so two builds from
unchanged sources would differ, and every build would push a new revision of a record in which no fact had changed. An
answer holds far more than the widget draws, such as every submission behind a ClinVar record, and a pushed revision
keeps all of it indefinitely. A payload's schema has to decode for as long as any revision holds it
([`document-widgets.md`](document-widgets.md) §"Declaring a widget type"), so embedding a service's messages would bind
that service's contract to the same rule. And the family's tables already hold most of the facts, as the values that the
agent's search read. A second lookup of each at a service costs a call for every variant, and it can return a value that
differs from the one the ranking rests on. The typed blocks hold what the widget draws, with the source and its
versions. A count that a source does not state is unset in them, and a line says what a block lacks.

### The facts in lists beside the ranking

The record would keep the facts in two lists at its root, with one entry for each variant on each gene and transcript
that a diagnosis names it with, and one entry for each gene. No guard stands above such lists, so a refilled fact would
clear no judgement: a curator's verdict and note would stand when an Analysis is continued after a source was refreshed,
and when a lookup fails for the moment. A gene that three diagnoses name would also have its facts once.

It lost on the join. A reader would find a variant's facts by the variant's position, alleles and end, the diagnosis's
gene and the transcript that the variant names. Every reader of the record, the widget first, would make that match by
value after the record was written, and code that runs afterwards is to match nothing (§"Where a shown value is
established"). The schema could also not rule out a variant without facts or facts about a variant that no diagnosis
names, so each needed a rule or was left to the builder. The lists also have a fault of their own: a verdict can stand
over evidence that changed after the curator gave it. The chosen design accepts the opposite fault, which §"A curator's
judgements" states exactly: a continuation after a refresh clears the verdict and the note of every entry that names a
gene, also where the agent claims what it claimed before and no fact about the gene changed.

### Two markers for weakness

In place of the ratings, an entry would carry a marker for a weak fit and a diagnosis a marker for thin variant
evidence, where an absent marker makes no statement. Markers ask the least of the agent. It flags what it can defend,
namely that something is thin, and it never asserts that evidence is strong. Markers need no definition of levels that
two runs have to apply alike, and no reader can mistake one for a score.

They lost because the first view has to say how good the leading entry is (§"Ratings and an outcome"). Under markers, an
entry of established strength and an entry of middling strength both show no marker, and by the marker's own definition
its absence says nothing. A marker also has no reason beside it. The ratings cost what the markers save: each level is
an assertion that needs a definition, and two runs can rate the same evidence differently.

### "Fit" and "impact" as the rated axes

The ratings of the fit and of the variant evidence could be named "fit" and "impact". Both words are short enough for a
row of the widget, and they are close to how an analyst speaks about a candidate.

"Fit" is the first axis under a shorter name. "Impact" names less than the second axis has to cover. A variant's impact
is its effect on the gene's product. Whether these variants cause this disease in this family also rests on how the
variant segregates, and for a recessive disease on whether a second variant was found. Take a clearly damaging variant
in a recessive gene with no second variant beside it: it would rate high on impact, and as a diagnosis it is weak.
"Impact: strong" also reads as a statement that a variant is pathogenic, which is a classification, and the scenario
makes none. So the axes are phenotype fit and variant evidence, each with its levels defined in the record's contract.
The cost is two longer labels on every row.

## Open questions

- **No format rule on a variant's fields.** The identifiers a curator types are still moving, so pinning a pattern now
  would refuse valid input before the shapes settle. Which of them can carry one, and what it should be, stays open. A
  family's id is not typed in this sense, and its grammar is fixed (§"Presence and size validation at the boundary").
- **Candidates that the record cannot state.** The record's vocabularies leave out several kinds of candidate, and
  whether the record should grow to state each is open. `zygosity` has no member for a mosaic variant in the nuclear
  genome, and no field holds the share of copies that carry a variant, which for mitochondrial DNA is the level of
  heteroplasmy. `inheritance` has no semidominant mode, so a diagnosis of a disease curated that way has to state the
  dominant or the recessive mode. It has no mode for a disease inherited through the Y chromosome either, although the
  record admits that chromosome and hemizygosity. A variant has no form for a repeat expansion, an insertion of unknown
  sequence or a rearrangement between chromosomes, although a family's files can hold calls of the first kind. And a
  variant on an alternate contig or an unplaced scaffold has no chromosome name that the record admits. Each of these
  can be added later, because the schema grows by addition.
- **Which members a diagnosis explains.** An entry's diagnoses are claimed together, so where two affected members have
  different causes, one entry holds a diagnosis for each. No field of the record says which diagnosis explains whom, and
  the entry's rationale does. Two affected members can also carry one variant differently, such as a hemizygous son and
  a heterozygous mother. The calls that the builder records show each sequenced member's genotype, while the one
  `zygosity` and the one `origin` that the agent states cannot state both. Whether a diagnosis should name its members,
  each with their own zygosity, is open.
- **The phenotype term ids that the agent writes.** The terms that a diagnosis explains and that an entry leaves
  unexplained are ids that the agent types. Whether the registry records an id for a member of the family is an exact
  lookup, and nothing makes it when the record is written: the widget shows such an id afterwards, as a term without a
  label. The builder could ask the registry for the family once when it fills the record and report each written id that
  no member has. Which terms an entry leaves unexplained would stay the agent's to state, because a diagnosis can
  explain a term in one affected member and not in another who has it too. A feature is unchecked as well: nothing
  compares it with the family's recorded terms or with the notes it came from, and no exact lookup could, because a
  feature is the agent's wording.
- **Where a weak candidate ranks.** The design has no rule for it (§"Ratings and an outcome"). Whether it needs one, and
  what the rule would say, waits for runs that show where agents place weak candidates of each kind.
- **A source for disease hallmarks.** The comparison with the phenotype shows the recorded terms that a diagnosis
  explains and the terms that an entry leaves open. A third part would show the findings that are typical of the disease
  and that the family's record lacks or states as absent. That needs associations between diseases and phenotype terms
  that the agent can read from a source that can be cited and reproduced. Without one, the list would rest on the
  model's memory. Which source that is, and how it is served, is open.
- **Gene-wide tracks for the gene view.** The gene view shows the diagnosis's own variants on the gene's transcript
  (§"Facts with their sources"). Tracks along the whole gene would show where a variant lies among the protein's
  domains, the pathogenic variants that ClinVar holds and the variants seen in the population. No source gives the
  coordinates of protein domains for a transcript. The family's tables hold the family's own variants, and the ClinVar
  and population services answer for one variant, one codon or one exon per call. What would serve a whole gene is open.
- **The class of a candidate.** An entry does not show the SVCv4 class that a variant classification reached for its
  variant (§"One family scenario"). Showing it needs a way to tie a candidate's variant, which the record states as a
  VCF row, to a variant-classification Analysis, which names its variant by a transcript and a coding change. Where that
  tie is kept, and who makes it, is open.
- **Which variants share a copy.** For three or more heterozygous variants that are phased by reads alone, the record
  says `trans` and not which of them share a copy (§"The record"). If curators turn out to need that on a variant's
  line, the field to add is a phase set on each variant, as a VCF has it, which can also say that reads phase two blocks
  of variants and nothing between the blocks.
- **A marker for the index case.** The registry marks no proband, so the Case widget's pedigree draws none. Whether the
  registry's description of a family should carry such a marker for display is open. It is a separate question from the
  kickoff, which names no proband whatever the registry holds (§"No proband").
