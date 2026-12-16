# Design: the transcript map widget

**Related:** [`document-widgets.md`](document-widgets.md) (what a widget is, how a payload type is declared, and the
patterns a payload follows); [`reference-data.md`](reference-data.md) (the pinned reference release, and the two RPCs
the builder reads it through); [`evidence-interfaces.md`](evidence-interfaces.md) (the evidence RPCs, VEP among them);
[`agent-output-rendering.md`](agent-output-rendering.md) (why agent text is drawn as plain text).

## Overview

An analysis often turns on where things fall on a gene. The case's variant sits in the last exon, so it escapes
nonsense-mediated decay. The variants a paper reports cluster in one domain. A family's deletion removes exons 3 to 5.
Today the agent can only say this in prose, and a reader has to picture it. A map of the transcript, with the variants
and regions drawn on it, shows the same facts at a glance.

The transcript map widget is that map. Its payload, defined in
[`transcript_map.proto`](../../schema/proto/themis/widgets/models/transcript_map.proto), holds one transcript and an
ordered list of tracks. A track is a labelled lane holding variants, stretches of the genome or stretches of the
protein. Which tracks to draw, and what goes in each, is the agent's choice. The client draws the payload with
[gene-glyph](https://github.com/populationgenomics/gene-glyph), a React library for gene and transcript diagrams.

Every number on the map is a coordinate, and a coordinate a model types from memory is wrong often enough to matter. So
the agent never writes one. A builder in the agent's library takes the transcript accession and the variants as their
sources name them, and fills in everything else from two evidence-service RPCs that read a pinned reference release: the
exon table from [`Transcript.GetStructureFromRelease`](../../schema/proto/themis/rpc/transcript.proto), and each
variant's position and consequence from [`Variant.Locate`](../../schema/proto/themis/rpc/variant.proto). A variant that
cannot be placed and given a consequence stops the build, so a map never claims to show a variant it leaves out.

The payload records what the map is about: the transcript as the release states it, and each variant where weaver and
VEP place it. Its positions are numbers, so the client reads no HGVS. Its exons are the release's exons, in one list,
each with its whole alignment to the genome, UTRs included, so the shape of today's renderer's input is not written into
documents that are kept forever. A small adapter in the web client turns the payload into gene-glyph's input.

Each variant is coloured by its consequence on the transcript as VEP states it. Every variant the map draws has one,
because the consequence vocabulary has a value for every term VEP assigns to a transcript.

The client draws the payload as it stands and asks no service about it. So the payload says where its content came from,
and the client shows that beside the figure. Every track carries an account of how its data was made, in prose, which
the client lists in the figure's key. The payload's provenance records the reference release and the VEP release that
the builder read, and the client draws both beneath the legend.

## Background

### Coordinates on a transcript

A transcript is a gene's exons, spliced together. The same base can be named in three coordinate systems, and the widget
has to keep them straight.

- A **genomic** position is a base on a chromosome of one genome build, such as position 7,675,088 of `NC_000017.11` on
  GRCh38. It is the same whatever transcript is drawn.
- A **`c.`** position counts bases of the coding sequence, from the first base of the start codon. Bases outside it are
  written relative to it: `c.-20` is in the 5' UTR, `c.*30` in the 3' UTR, and `c.673+1` is the first base of the intron
  after `c.673`. Turning a `c.` position into a genomic one needs the transcript's exon table, and every transcript
  version has its own.
- A **protein** position counts residues of the encoded protein, such as residue 175 of `NP_000537.3`.

A variant name in HGVS carries its coordinate system and the accession of the sequence it is written against, such as
`NM_000546.6:c.524G>A` or `NP_000537.3:p.Arg175His`. Converting between the systems is exon arithmetic plus a set of
rules for UTRs, introns and indels that HGVS defines in detail.
[weaver](https://github.com/populationgenomics/hgvs-weaver), the first-party HGVS engine, implements those rules, and
[`reference-data.md`](reference-data.md) describes the release it reads them against.

### What gene-glyph draws

gene-glyph draws one transcript with its introns collapsed, and stacks lanes of features above and below it: variants as
points, bands over stretches of sequence, and protein domains. It can draw the same transcript in genome, transcript or
protein coordinates, and the reader can pan, zoom and hover over a feature.

Its caller supplies everything. gene-glyph fetches no transcript structure, so each exon arrives with its coding span
and genomic span already worked out. Its input types are shaped by what it draws:

- An exon is described by its coding part. The UTR on the first and last coding exons is reduced to a count of bases,
  laid out as one ungapped run beside the coding part, and the exons wholly in a UTR are listed apart from the rest.
- A variant carries one of fourteen display categories (missense, splice, UTR and so on), which choose its colour.
- A variant's position may be genomic, `c.` or protein, and gene-glyph projects it onto whichever view is showing.

## Non-goals

- **Choosing how the map looks.** The payload carries no colour, width or layout, as for every widget
  ([`document-widgets.md`](document-widgets.md) §Non-goals). The client decides how a consequence is coloured and how
  lanes are stacked.
- **A user's judgement.** A map is a figure the agent draws to support its prose. It has no tick or note, so the payload
  has no guard fields.
- **Several transcripts in one map.** gene-glyph draws one transcript. An agent comparing two transcripts embeds two
  maps.
- **Data fetched when the map is drawn.** The client draws what the payload states and calls no service to add to it or
  to compare it with a source. gene-glyph ships a data source that queries ClinVar from the browser, and the widget does
  not use it. The web app establishes no fact about a case ([`analysis-scenarios.md`](analysis-scenarios.md) §"What
  stays in the web app"). Whether a map is right is a question about the draft that embeds it, and a copy of the
  coordinator, started as a sub-agent with a fresh context, reviews the draft against its evidence
  ([`agent-runtime.md`](agent-runtime.md) §"Mapping classification roles onto the coordinator and its copies").

## Design

### One map, end to end

Take an analysis of a TP53 missense variant. The agent wants to show where it falls relative to the variants a paper
reports, one of which the paper names only at the protein level, and a deletion seen in another family.

```mermaid
sequenceDiagram
  participant A as agent's code
  participant B as builder
  participant T as Transcript.GetStructureFromRelease
  participant V as Variant.Locate
  participant W as web client
  A->>B: NM_000546.6, tracks: "This case" [NM_000546.6:c.524G>A]<br/>(method: "the proband's exome"),<br/>"Reported in literature" [NM_000546.5:c.743G>A, NP_000537.3:p.E285D]<br/>(method: "the variants the cited papers report"),<br/>"Deleted in family 2" [exons 5–7] (method: "the paper's table 2")
  B->>T: NM_000546.6, GRCh38
  T-->>B: 11 exons, minus strand, NC_000017.11, CDS 1,182 nt
  B->>V: NM_000546.6, the three variants
  V-->>B: g.7675088 · residue 175 · missense_variant<br/>g.7674220 · residue 248 · missense_variant<br/>p.E285D: no single genomic allele, so no VEP consequence
  B-->>A: raises: p.E285D could not be placed
  A->>B: the same tracks, without p.E285D
  B->>T: (as before)
  B->>V: the two remaining variants
  B-->>A: the TranscriptMap payload
  A->>A: widgets.write → assets/tp53-map.binpb
  A->>W: ::embed[assets/tp53-map.binpb]
  W->>W: adapter → gene-glyph
```

The agent's code names the transcript and the tracks, says how it made each track, and gives each variant as its source
names it. Of the paper's two variants, one is written against a replaced transcript version and the other only at the
protein level. The builder asks for the exon table and places all three variants on the target in one call. The
deletion's genomic extent comes from the exon table, since the agent named it by exons.

`Locate` places the case's variant and the paper's first on the genome and on the protein. The paper's protein-level
variant it can place only on the protein. Codon 285 is `GAG`, and both `GAT` and `GAC` give `p.Glu285Asp`, so the
protein change names no single genomic allele. VEP states consequences for genomic alleles, so this variant has no
consequence, and `Locate` reports it as a failure for that name alone. The builder stops and names it rather than
drawing a map without it. The agent decides what to do: here it leaves the variant out, builds again, and says in its
prose that the paper's protein-level name could not be drawn. Whether a variant like this one should be drawable is an
open question (§"Open questions").

The builder returns the payload, the agent writes it as a binary asset through the widget helper and names it with
`::embed`, and the client draws it, with each track's method in a key beneath the legend. Exon 1 of this transcript lies
wholly in the 5' UTR and is drawn as UTR, at the left end. This is the component's drawing of the map, built by the
builder from the pinned release and VEP 116 exactly as above, including the refusal of `p.E285D`:

![The TP53 map: the transcript's eleven exons, a lane per track with the two missense variants and the exons 5-7 deletion, the legend and sources, and the key giving each track's method](transcript-map-widget/tp53.png)

The figure shows three details in an earlier form. The key's heading now reads "Track descriptions", the legend gives
VEP's term (`missense_variant`), and the reference release's line lists all five versions.

### The payload describes the transcript, and an adapter feeds gene-glyph

The obvious payload is gene-glyph's own input, serialised: the props the component takes, as a message. The adapter
would then be nothing, and anything gene-glyph can draw the payload could say.

That breaks on what gene-glyph's input leaves out. Its exons describe their coding parts, and a UTR on a coding exon
only as a count of bases, so where the release aligns a UTR with a gap, the payload could not say where its bases lie.
Its fourteen colour categories fold distinct consequences together, so a splice-region variant and a canonical
splice-donor variant become the same "splice". A payload is kept for as long as the document that embeds it, and every
pushed revision is kept ([`document-widgets.md`](document-widgets.md) §"Declaring a widget type"). Written in
gene-glyph's shape, a document from today would carry today's renderer's limits for good, and a better renderer could
not recover what the payload never held.

So the payload records the transcript as the release states it and the variants as VEP and weaver state them. Every exon
is there, in one list, with its span on the transcript (`n.` positions, counted from the transcript's first base), its
span on the chromosome, and its whole alignment between the two. The CDS is one number for the transcript, the `n.`
position of `c.1`, and `coding_length` bases from it. Each exon's coding part and UTRs follow from those, so no field
can disagree with another about where the CDS lies.

An exon's alignment is a list of ungapped runs, not one span. For most transcripts each exon is a single run, and its
length on the transcript equals its length on the chromosome. A few percent of RefSeq records differ from the genome
they are aligned to ([`reference-data.md`](reference-data.md)), and some of those differences are indels inside an exon,
in the CDS or in a UTR. Take an exon of 90 bases, `n.1` to `n.90`, whose mRNA holds one base the genome lacks after
`n.40`. On the chromosome it covers 89 bases: `n.1` to `n.40` on one run, then `n.42` to `n.90` on a second run that
starts where the first ends. A single span would have to misplace every base after the gap or reject the transcript.
Runs state the alignment as the release does, so a position maps exactly on either side of the gap, and a payload cannot
state a run whose two lengths disagree.

The payload's rules check what protovalidate can state: each run lies within its exon, the exons' spans on the
transcript, in the order they are listed, cover it from `n.1` without gaps, and `c.1` and the last coding base each lie
in an exon.

The rule on the exons is written as a comparison of two lists, because the two more direct forms are not available. The
rule language cannot look from one list element at the one before it. A rule that searches the whole list for each
exon's neighbour takes a number of steps that grows with the square of the number of exons, and the validator the
builder runs stops a rule at its 10,000th step, which such a rule reaches at 139 exons. The MANE Select transcript of
*TTN* has 363. So the rule builds one list of every exon's first base followed by the base after the last exon, and a
second list of `n.1` followed by the base after each exon. For exons `n.1` to `n.50` and `n.51` to `n.90`, both lists
are 1, 51, 91. The two lists are equal exactly when the first exon starts at `n.1` and each later exon starts where the
one before it ends, and building them takes two passes over the exons.

Two orders stay outside the rules, because each is an inequality between neighbours and not an equality: that the exons
lie along the chromosome in the strand's direction, and that each exon's runs are listed in transcript order. The
builder writes both, and the adapter checks them and refuses to draw a map that breaks either.

The cost is the adapter, and a second description of the same transcript to keep in step with gene-glyph's types. The
adapter parses no text. It clips each exon's runs to the CDS to give gene-glyph the coding part, and works out the UTR
beside it from where the exon ends on the chromosome. gene-glyph lays a coding exon's UTR out as one ungapped run, so
where the UTR's own alignment has a gap the drawing spans its bases on the chromosome, and a variant on a base the
transcript lacks there is drawn in the UTR rather than listed beneath the figure. The payload still states where each
UTR base lies, so a renderer that draws gapped UTRs can show it without any change to stored documents.

### The builder fills every coordinate

The obvious way for the agent to fill a payload is to set its fields itself, as it does for a checklist. For a map that
means the agent typing exon boundaries and variant positions: about seventy numbers for TP53's eleven exons, before any
variant. A model recalls exon coordinates from training, not from the release, and a recalled number that is off by one
exon draws a variant in the wrong place without any sign of error.

The next obvious way is for the agent to put HGVS names in the payload and let the client place them. That moves the
coordinate work into the browser, which would need a transcript model and an HGVS parser. It would also be a second
interpreter of variant nomenclature beside weaver, and the two would disagree exactly in the hard cases: intronic
offsets, UTR positions and shifted indels.

So a builder in the agent's library does the work, as the SVCv4 library builds its widget
([`svcv4-classification-widget.md`](svcv4-classification-widget.md) §"The library builds the payload"). The agent passes
the transcript accession, the tracks with their labels and the account of how each was made, the variants as
accession-qualified HGVS or VRS, and the regions and their citations. The builder asks
`Transcript.GetStructureFromRelease` for the exon table and `Variant.Locate` for every variant at once, and writes what
they return. Both RPCs read the same pinned release, so every position on the map is on the exon table the map draws.

A genomic region is named by a run of exons or a `c.` range, and the builder places it on the exon table itself rather
than through `Locate`. A region has no consequence, and the regions an agent most wants to draw are the ones `Locate`
cannot answer for: VEP refuses a deletion of many kilobases, and a `c.` range with no intronic offsets, such as
`c.31_201del` across exons 2 to 4, does not say which intronic bases it takes.

The builder refuses to build a map with a hole in it. If `Locate` cannot place one of forty variants, the builder raises
and names it, and writes nothing. Dropping it quietly would draw a map that looks complete and is not, and a reader
would count thirty-nine variants where the agent meant forty.

Nothing in a payload shows that the builder made it. The agent can construct the message directly, as it does a
checklist, and type coordinates into it. The skill text points the agent at the builder, and the payload's rules reject
what they can (a span that ends before it starts, a CDS that runs past the last exon), but a well-formed payload with
invented coordinates validates, and the client draws it like any other, because the client compares no payload with its
sources (§"Non-goals"). A reader and the draft's reviewer can see what a map claims to rest on: each track's method, and
the two releases in the payload's provenance.

The builder runs in the agent's sandbox, so both RPCs it calls are capabilities granted to the agent, and both join the
public evidence lookups class of [`tool-surface.md`](tool-surface.md) §"The capability classes". Neither reads
participant data. `Transcript.GetStructureFromRelease` reads the pinned release Themis holds, so its request reaches
nobody outside Themis. `Variant.Locate` sends Ensembl's VEP, a host already on the evidence services' destinations list,
each variant as a genomic HGVS allele that weaver wrote. That is a typed value, so no text of the agent's own reaches
VEP through it. Neither needs a seam of its own: each is an evidence RPC like those the agent already calls.

### Positions are numbers, in the system each was found in

A variant's position is a genomic span on the transcript's chromosome or, failing that, a residue span on its protein.
Each is a pair of integers. The client reads no HGVS, and does no coordinate arithmetic beyond passing the numbers to
gene-glyph.

The obvious single system is genomic: every position on the genome, so the client handles one kind. That is right for
every nucleotide-level name, and `Locate` gives every one of them a genomic span. It is wrong for a protein-level name
with no single genomic allele, such as `p.Glu285Asp` above. Turning it into a genomic span would mean choosing one codon
change out of several, which invents a fact the source did not state. So the payload can hold such a variant at its
residue span, and gene-glyph places it on the protein axis. The payload thereby also records that the source named it
only at the protein level. Today the builder cannot fill that case, because the variant has no consequence (§"Open
questions"). The residue form is in the schema because a variant's position is a fact about the source, and the
consequence rule is the part still open.

A variant is a span because the variant is a span: a deletion covers bases. gene-glyph draws variants as points, and the
adapter draws each at the end of its span nearest the transcript's 5' end. That is where its name starts: a residue
span's first residue is the first codon `p.` names, and a genomic span's start in `c.` order is its lowest coordinate on
the plus strand but its highest on the minus strand. Drawn at the lowest coordinate, `p.Glu20_Lys22del` on a
minus-strand transcript would sit on codon 22, and a deletion running from the last coding base into the intron would
sit in the intron rather than on the exon its name begins in. An agent that wants a large deletion's extent visible
draws it as a region in a track of its own. Regions, unlike variants, are drawn as bands over the span they cover.

### Each track says how its data came about

The obvious generic design is a list of tracks, each with a label and a kind, which the agent fills however it likes.
The payload would have no ClinVar track and no "this case" track, because each of those is a choice of which variants to
draw and what to call the lane, and a new source of variants would need no schema change. That freedom is worth keeping.
The agent can draw read depth across a family's CRAMs because it suspects a deletion, or the ClinVar records in the
domain the case's variant falls in, and nobody has to have foreseen either.

What it breaks on is the reader. A lane labelled "ClinVar pathogenic" may hold every pathogenic record on the
transcript, a selection the agent made, or variants the agent recalled, and the lane looks the same in each case. So
every track also carries a **custom spec**: an account, in prose, of how its data was made.

"ClinVar records classified pathogenic or likely pathogenic, with at least one review star, from the ClinVar RPCs" is
one such account; "read depth from the four family members' CRAMs, in 1 kb bins" is another. The client lists a track's
account in the figure's key under the lane's label. The key's heading says that the record states the account and does
not say who wrote it. In the maps that the candidate-diagnoses builder makes
([`analysis-scenarios.md`](analysis-scenarios.md)), code writes the account, so a heading that mentioned the agent would
be false there. No code compares the account with the track's data. It is required, though, so no track is drawn without
saying where it came from, and a vague account ("variants of interest") is there for the reader to see. It says how the
data was made, not why it is on the map: the why belongs in the prose beside the figure, as a caption's does.

A track's kind decides what it holds. A **variants** track holds variants. A **genomic regions** track holds labelled
stretches of the genome, such as a deleted run of exons. A **protein regions** track holds labelled stretches of the
protein, such as a mutational hotspot. The two region kinds are separate because gene-glyph draws a band track in one
coordinate system, and a payload that cannot mix the two needs no rule against mixing them.

Protein domains are protein regions. No evidence RPC returns InterPro or Pfam annotations yet, so an agent that wants
domains on a map takes their residue ranges from a source it can read and says which in the track's method, such as
"Pfam domains of P04637, from UniProt's feature table". A domain kind with its own fields, such as the database's
accession, would add nothing a reader could trust over that method, because the agent would fill those fields too.

Each track's label is required, because it is the only thing that tells a reader what the lane means. An empty track is
allowed and is drawn as an empty lane. "ClinVar pathogenic" with nothing in it says something a missing lane does not.

### Colour comes from the consequence on the transcript

The obvious vocabulary for a variant's consequence is the one the evidence interfaces already have: the `Consequence`
that `Variant.Normalize` returns and the SVCv4 widget draws. It has twelve values, missense, nonsense, frameshift,
canonical splice and so on. But it exists to choose an SVCv4 decision tree, so it has no value for a 5' UTR variant, a
splice-region variant or an upstream variant. A map of literature variants would have to draw those as "unknown", and
the colour would then say less than VEP said. Adding those values to `Consequence` would change the partition the SVCv4
decision trees are chosen by, so a figure's needs would change the classifier.

So the map uses a vocabulary of its own, `MolecularConsequence`, in the shared evidence models beside `Consequence`. It
has one value for each Sequence Ontology term VEP assigns to a transcript, named after the term. A VEP consequence
therefore maps onto exactly one value, and no variant VEP annotates on the transcript is left without one. Where VEP
states several terms, `Locate` keeps the most severe in VEP's ranking.

The adapter gives a value one of gene-glyph's categories only where the term is that category: `stop_gained` is its
nonsense, and the splice-donor and the splice-acceptor variant are its splice. A splice-region variant is no canonical
splice-site variant, and grouping the two under one mark would rank VEP's vocabulary by severity, which is a judgement
that the payload does not state. So every other term has gene-glyph's mark for a variant of none of its categories, a
grey square. The legend and the name of each mark give the term in VEP's spelling, so a reader tells two terms of one
mark apart by their words. Which mark a term has is a presentation choice, so it is made in the client and can change
without touching a document.

VEP is a live service with an annotation release of its own. A consequence is therefore pinned only by the VEP release
that the payload's provenance records, whereas a position is fixed by the pinned reference release. VEP also annotates
only the transcript versions in its own release, which is why `Locate` takes a current version as its target. The two
releases need not agree on which version is current: the reference release may hold `NM_X.5` where VEP still annotates
`NM_X.4`. A new version often changes only the UTRs. Then, between the first and the last coding base, the two versions
have the same exons, introns and coding sequence, and `.4`'s consequence for a variant there holds for `.5`. Outside
that stretch it need not: if `.5` adds five bases to the start of exon 1, a variant on one of them is a 5' UTR variant
of `.5` but an upstream variant of `.4`. So where VEP names an older version whose coding sequence lies on the same
exons as the current version's, `Locate` takes its consequences for variants within the coding stretch, and its
provenance records the version VEP annotated. "The same exons" is checked exon by exon, and at each end of the CDS: a
gap inside one exon's alignment is not an intron, and an exon edge facing an intron within three bases of c.1 or of the
termination codon makes those coding bases splice region, so it must lie in the same place in both. The termination
codon itself is left out: whether a change to it still ends translation depends on the bases after it, which are 3' UTR
and may differ between the versions. A variant outside the stretch or on the termination codon, or any variant where the
versions differ, fails, naming both versions.

The consequence comes from VEP alone. weaver predicts a protein change but does not classify it. A second classifier
written over weaver's output would sooner or later disagree with VEP about the same variant, and the map and the
classifier's evidence would then colour one variant two ways.

### Citations, labels and the transcript

A variant or a region can carry a citation, a litcache paper and an optional quote, so a reader can go from a point on
the map to the passage that reported it. The citation is a message of the payload's own, with the same fields as the
checklist's, following the pattern the widget framework chose over a shared citation type
([`document-widgets.md`](document-widgets.md) §"Patterns a payload follows"). Where the client shows it, on a click, in
the hover panel or beside the legend, is a drawing choice.

A variant's label is the name the reader sees for it, such as `p.Arg175His`. It is plain text for the reader. The client
never parses it.

The transcript carries what a reader needs to tell which map they are looking at, such as the gene, the accession and
whether it is the MANE Select. The payload also records the provenance the two RPCs returned, so a map read years later
still says which reference release and which VEP release it was drawn against. The client draws a line under the legend
for each source, with every version that the source states: the reference release answers with five, among them the
store and the genome that it read, and a reader who needs the second of them finds it on the map.

### How it is drawn

The client draws the map in transcript view, with introns collapsed, and the reader cannot switch view yet. gene-glyph
can also draw genome and protein views. Whether the reader should switch between them, or the agent should choose one
per map, is left until maps are in use: a view field added later is an additive change, and a reader-side control needs
none.

Every variant is drawn on the transcript, coloured by its consequence, so the classes `MolecularConsequence` exists for
are on the map: a UTR variant on its exon's UTR, and an intronic or splice-region variant at the nearest exon edge with
a mark showing it lies outside. Only what does not lie on the transcript at all, such as a variant on another chromosome
written by hand into a payload, is listed beneath the figure instead.

The web client takes gene-glyph as a pinned npm dependency from npmjs rather than a vendored copy that would drift from
its source. gene-glyph's release workflow publishes it through npm's trusted publishing, holding no publish token, and
runs only for commits on gene-glyph's protected main branch; each release carries a provenance attestation naming the
commit and workflow it was built from. So the web client exempts gene-glyph, by name, from its seven-day age gate on new
releases. The gate guards against a hijacked upstream release; a gene-glyph release comes only from reviewed code, and
the attestation lets a reader check that against the commit it names, though installing does not check it.

## Alternatives considered

- **Every track a request the server fills.** The payload would hold only references, such as "ClinVar pathogenic on
  this transcript", "the case's variant" or "read depth from these CRAMs", and a service would fill each one when the
  map is shown. The agent would control the view and none of the content. Every kind of request would need a resolver,
  with its own data access and its own ways to fail, and each could fail whenever a document is read. The agent could
  draw only what some resolver foresaw, which gives up what it is for: putting side by side what nobody planned. Nor
  would it stop a made-up claim, since the agent would still choose what to request and what to call it.
- **The browser fetches from the source.** gene-glyph's own ClinVar data source does this, and a map would then show the
  source's records as they are on the day it is read. It lost because every reader's browser would query the source, and
  because a revision of the document would no longer hold what its figure shows, while the agent's prose beside the
  figure is about the records the agent saw.
- **A widget-local consequence enum.** A vocabulary in the widget's own package would keep the widget self-contained. It
  lost because `Variant.Locate` has to return the consequence too, and an RPC and a widget that describe the same fact
  in two vocabularies need a mapping between them that can drift.
- **One map per gene, with every transcript.** A gene-level map would show how transcripts differ, which matters when a
  variant is exonic in one transcript and intronic in another. gene-glyph draws one transcript, and the comparison is
  available today as two maps side by side.

## Open questions

- **A consequence for a protein-level variant with no single genomic allele.** VEP annotates a genomic allele, and
  `p.Glu285Asp` has two. So `Locate` has no consequence for such a variant, and the builder refuses it. weaver's
  description of the protein change does say a missense change is a missense change. Whether a consequence read off that
  description is acceptable for these variants alone, as a stated exception to VEP being the only source, is not
  decided.
