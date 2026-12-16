# Themis glossary

Shared definitions so we use terms consistently (and so tooling has one source of truth). Product framing:
[`docs/PRODUCT.md`](docs/PRODUCT.md). Workspace model:
[`docs/design/workspace-model.md`](docs/design/workspace-model.md).

## Workspace

- **Project** — the access/data boundary: one dataset and the users who work on it; its id is the dataset's name (≈ a
  Claude.ai project).
- **Analysis** — a collaborative working session bound to a Project (≈ a Claude.ai "Chat", with subagents), with
  Claude.ai-style branching. Its conversations are stored as its transcript.
- **Working document** — the Analysis's evolving artifact (≈ a Claude.ai artifact: written, rewritten, versioned as the
  history of the workspace repository); the "opinion formed". *Not* the same as a Report.
- **Report** — the validated, approved form of a working document, linked to the Project's entities; Project-private;
  one accepted per entity, versioned. Promoted by a human **accept-to-publish** step, which records the workspace
  revision it approves.
- **Widget** — a typed block embedded in a working document — a classification's point tally, say — drawn by the client
  from an asset rather than written out as prose.
- **Asset** — the typed file a widget is drawn from; its type selects the widget that draws it.
- **Dataset** — a consented collection of samples + metadata (e.g. pedigrees); each Project is one dataset. **Cohort** —
  a collection of patients/cases, which may span several datasets (e.g. CaRDinal).
- **Data scope** — which of its Project's data an Analysis's agent may read, fixed when the Analysis is created: a list
  of families, which may be empty.
- **ClinVar mask** — the genome positions at which the evidence services hide what ClinVar records from an Analysis's
  agent, fixed when the Analysis is created: two lists that may be empty.

## Programme & organisations

- **AASGARD** — Australian Alliance for Secure Genomics and AI in Rare Disease; the MRFF-funded programme Themis is
  built under.
- **CPG** — Centre for Population Genomics.
- **MCRI** — Murdoch Children's Research Institute (an AASGARD partner).
- **VCGS** — Victorian Clinical Genetics Services: a clinical genetic-testing lab within MCRI (Victoria).
- **SA Pathology** — South Australia's clinical pathology service (a separate state lab, unrelated to VCGS).
- **CaRDinal** — CPG's managed, consented research rare-disease cohort; Themis's founding dataset.

## Ecosystem

- **Talos** — CPG's older, in-production heuristic reanalysis tool (no AI).
- **PanelApp** — gene-curation platform (Australian instance forked from Genomics England) that feeds Talos.
- **seqr / Metamist / Analysis Runner** — existing CPG infrastructure (case review / sample metadata / controlled
  analysis execution).

## Domain

- **ACMG (V4)** — the structured, points-based ACMG/AMP variant-classification criteria Themis adopts. **ACMG cell** — a
  single evidence criterion within it (e.g. PVS1, PM2).
- **Family** — a group of related participants that a site's sample registry records as one unit, under an id the
  registry assigns; each member's samples, and the files made from them, belong to it.
- **External id** — what the submitting clinic or laboratory calls a family or a participant, as the site's sample
  registry records it beside the id that the registry assigns. Curators know a family by it, and the agent uses it when
  it writes about one. A site commits that it is a study code. The registry's id stays the key.
- **Case** — everything a site's sample registry holds about one family: its members, their clinical records, their
  samples and the files made from them. It grows as the registry does, for instance when a parent is sequenced later.
- **Sample** — one sequencing of a participant, under an id the site's sample registry assigns. It is what a file's
  sample column names: a CRAM's read-group sample, a VCF's sample columns. A participant sequenced as an exome and later
  as a genome has two samples, and a relative who was never sequenced has none.
- **File set** — the files that a pipeline registered together in a site's sample registry, offered to the agent as one
  unit: a CRAM and its index, say, or a family's annotation tables. It has a kind, the registry's id, and the samples it
  was made from. A family's file sets are those made only from that family's samples.
- **Case analysis** — the scenario that analyses one family's case and ends in a ranked list of candidate diagnoses. Its
  working document opens with two widgets, Case and Candidates. It classifies no variant: that is a variant
  classification, a separate Analysis.
- **Candidate diagnosis** — one claim about a family: this disease, under this mode of inheritance, caused by these
  variants as the affected member carries them.
- **Entry** — one answer on the list of a case analysis: one to three candidate diagnoses that are claimed together,
  usually one. Two entries are alternatives. The list holds at most ten, best first, weak candidates included.
- **Phenotype fit** — the rating on an entry of how well its diagnoses, taken together, explain the family's recorded
  phenotype: strong, moderate or weak, with a reason.
- **Feature** — in a record of a case analysis, one finding of an affected member's phenotype that the registry holds in
  free text and that no recorded phenotype term states, in a few words that the agent writes. A record lists features
  beside phenotype terms: those a diagnosis explains, those an entry leaves unexplained, and those the Case record
  highlights.
- **Variant evidence** — the rating on a candidate diagnosis of how strong the evidence is that its variants cause the
  disease: strong, moderate or weak, with a reason. It is no classification of a variant.
- **Outcome** — the agent's call on the list of a case analysis as a whole: a strong candidate, a possible candidate, or
  no strong candidate.
- **Set aside** — said of a candidate that a case analysis considered and left off its list, either because something
  excludes it or because ten entries rank above it. The record lists each with the reason.
- **VUS** — variant of uncertain significance. **HPO** — Human Phenotype Ontology (phenotype terms). **Proband** — the
  index patient of a case. **Segregation** — how a variant tracks with disease through a pedigree. **Matchmaking** —
  connecting patients who share a candidate variant/phenotype across datasets (with consent).
- **gnomAD / ClinVar / UCSC** — public variant-frequency / clinical-significance / genome reference resources.
- **MDE** — Monogenic disease entity: a gene, a disease and a mode of inheritance, together the unit an ACMG V4
  classification is made against. One gene can carry several, differing in disease or mode; an allelic disorder that
  arises by a different mechanism is a different disease (SM21). Its mode is one of the framework's five: autosomal
  dominant or recessive, semidominant, X-linked dominant or recessive.
- **Clinical context** — the patient's clinical facts a classification or diagnosis starts from: the presentation, the
  testing done, the family, other variants found. For a variant classification it is prose drawn from the referral,
  written by whoever asks the question (the user starting an Analysis, or the person registering a variant for
  curation). For a scenario that starts from a family (a case analysis) the agent reads it from the family's records in
  the site's sample registry. Either way it is part of the question rather than of any answer to it.

## Method & infrastructure

- **Guiding prompt** — the scenario's "how to approach this analysis" instruction (kept minimal). **Working-document
  outline** — the scenario's starting structure for the working document (≈ the co-mathematician's initial paper).
- **Desire paths** — recurring custom analyses the agent reaches for, which graduate into new deterministic
  tools/annotations.
- **Lethal trifecta** — the exfiltration risk when private data × untrusted content × an external channel coincide.
- **Reference data** — files no family or Project owns: the reference genome and a dated snapshot of PanelApp
  Australia's gene panels. The data scope does not govern them, so every Analysis's agent reads them.
- **Self-hosted sandbox** — the job in our own network that runs an Analysis's agent: the agent loop and every tool call
  execute there, and only its model requests go to Anthropic. **Code mode** — the agent reaches our internal services by
  writing code against their generated stubs, rather than through chains of discrete tool calls.
- **Sandbox worker** — the trusted process in the self-hosted sandbox. It holds the session token, runs each of the
  agent's tool calls in a confined guest, and makes the harness's storage calls and model requests on its behalf, so
  that neither the harness nor a guest holds a credential.
- **Harness** — the process that runs the agent loop for one Analysis: it calls the model, decides when a tool runs,
  schedules sub-agents and compacts a context that has grown too long. It runs in the self-hosted sandbox, confined to a
  sandbox of its own with no network and no credential.
- **Transcript** — the stored record of an Analysis's conversations, its sub-agents' included: every message, model
  reply and tool call with its result, as records that never change once written. The conversation a curator sees is
  read from it.
- **Session store** — the data-plane service that keeps each Analysis's transcript, with the state a run resumes from,
  in the database. It scopes every call to one Analysis, and it is where a curator's message waits until the sandbox
  picks it up.
- **Inbound message** — a curator's kickoff, steer or interrupt for an Analysis, which the web tier stores in the
  session store and which waits there until the Analysis's harness takes it.
- **Agent's turn** — everything the agent does in answer to a curator's message, its sub-agents' work included, until it
  has nothing left to do without hearing from the curator again. A turn can outlast the agent's first answer, because a
  sub-agent that is still at work reports later and the agent then goes on. A turn is going or has ended, and an ended
  turn was answered, stopped by an interrupt, failed, or never started. The sandbox worker saves the workspace after the
  turn has ended, so an ended turn does not yet mean a saved workspace
  ([`docs/design/agent-runtime.md`](docs/design/agent-runtime.md#the-agents-turn)).

## Testing

- **Test double** — anything standing in for a production dependency in a test. The kinds below differ in fidelity and
  in what a test can do with them
  ([`docs/style/writing-tests.md`](docs/style/writing-tests.md#test-doubles-in-order-of-fidelity)).
- **Fake** — a working, lightweight implementation of an interface (such as an in-memory store or local-directory
  backend), unsuitable for production and held to the real implementation's contract suite. A service's **fixture
  backend** is a fake.
- **Stub** — returns canned values to put the code under test in a state; makes no claim about being called.
- **Mock** — carries expectations about how it is called and fails the test when they are not met; the only double a
  test verifies interactions on.
- **Change detector** — a test that pins the code's current shape rather than an invariant, so it fails on every
  legitimate change and catches no defect.
- **Flaky test** — one that passes and fails on the same code; a defect to root-cause, never a reason to rerun.
