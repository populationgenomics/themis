# Design: the splice look-up page

**Related:** [`workbench-navigation.md`](workbench-navigation.md) (the workbench's routes, and the landing page's entry
that leads here); [`evidence-interfaces.md`](evidence-interfaces.md) (the evidence service's splice interface, which
answers SpliceAI2); [`document-widgets.md`](document-widgets.md) (the reads view, whose genome browser and content
security policy this page builds on); [`access-control.md`](access-control.md) (who is admitted to a deployment, and why
a page of the workbench reads Themis's data from the workbench's own origin);
[`frontend-framework.md`](frontend-framework.md) (the web tier, its sign-in and its contract with the browser);
[`agent-output-rendering.md`](agent-output-rendering.md) (why a link that an agent writes cannot be followed);
[`rpc-authorization.md`](rpc-authorization.md) (how an rpc declares its callers); [`tool-surface.md`](tool-surface.md)
(what the agent can reach, which does not include this page).

## Overview

Themis has one splice predictor, SpliceAI2. An agent's working document cites SpliceAI2 scores, and so do the tables
that a case analysis reads. Curators learned to read splice predictions somewhere else: on the Broad Institute's
SpliceAI-lookup site, which shows the first SpliceAI model and a second predictor, Pangolin. A curator knows from past
cases what a SpliceAI score of 0.3 tends to mean. SpliceAI2 reports on a different scale, so the same curator has
nothing to hold a SpliceAI2 score of 0.3 against.

This doc designs a page of the workbench that shows SpliceAI2 beside the predictors that curators know, for one variant.
A curator types the variant, or follows the link that the Candidates widget of a case analysis draws beside a variant's
SpliceAI2 score. The page is laid out like Broad's, so that a curator finds each number where they expect it. It is a
tool for curators, and the agent neither sees it nor can reach it.

The numbers come from two kinds of place. SpliceAI2 comes from Themis's evidence service, through the web tier, by the
method that the agent calls, so the page shows the answer that an agent would be given for the same variant. Themis runs
neither SpliceAI 1 nor Pangolin. The curator's browser fetches those from Broad's public services, as Broad's own page
does. It fetches the other scores from the three public services that Broad's page asks for them, and it asks GeneBe's
public API to translate a variant that was written as an HGVS name. No service of Themis calls any of these hosts.

The results are one area, in the order of Broad's page, with SpliceAI2's table first. A curator reads it from top to
bottom as they read Broad's page, and finds one more predictor at the top. Every predictor table has the same columns,
so the tables stand under one another and a curator learns the layout once.

Two models with nearly the same name and different scales in one area invite a misreading, so each table says which
model it holds wherever a reader looks. The table's title line states the model and where the numbers came from. The
head of the score column states the model again. And each model's scores are shaded at that model's cut-offs, which one
line under the table prints. Two scores in the same shade are then equally strong by Illumina's own equivalence. Two
equal numbers from the two models are of different strength.

This is the one page of the workbench on which the browser talks to hosts outside Themis. What it sends them is one
variant, with no credential of Themis. A variant that came by the widget's link is a variant of a case, and it is all
that the request holds of that case. The content security policy that permits those requests is served with this one
document and with no other. A policy stays with a document for as long as the document lives, and a navigation inside
the running app would carry it to a page that it was not written for, so every way into the page and out of it is a
fresh page load. Broad's page itself is not served under Themis's address, because its scripts, some of them loaded from
further hosts, would then run with the signed-in curator's session.

## Background

A splice predictor takes a variant and estimates how it changes the places where a gene's transcript is cut and joined.
SpliceAI, which Illumina published in 2019, reports four *delta scores* between 0 and 1 for a variant. Each says how
much more or less likely a nearby position becomes to be used as a splice acceptor or as a splice donor. The four are
called acceptor gain, acceptor loss, donor gain and donor loss, and each comes with the distance of the affected
position from the variant. This doc calls that model SpliceAI 1. Pangolin is a second predictor of the same kind, which
reports a splice gain and a splice loss.

SpliceAI2 is Illumina's successor to SpliceAI 1, and it is the one splice predictor that Themis uses
([`evidence-interfaces.md`](evidence-interfaces.md)). It reports the same four effects on a scale of its own. Illumina's
README for SpliceAI2 equates the SpliceAI 1 scores 0.2, 0.5 and 0.8 with the SpliceAI2 scores 0.1, 0.25 and 0.5.

Themis answers a SpliceAI2 score from one of two places. Illumina publishes precomputed scores for single-base changes
in protein-coding genes and for a set of insertions and deletions. Themis keeps a table of them, and the table holds a
score only where it is 0.05 or more, which is the cut of Illumina's own filtered release. For a variant that the table
does not cover, a service of Themis runs the model. The evidence service's method `Splice.PredictSpliceAi2` makes the
choice, and its answer says which of the two places it came from.

Curators look splice predictions up on Broad's
[SpliceAI-lookup site](https://github.com/broadinstitute/SpliceAI-lookup). Its page takes a variant as coordinates or as
an HGVS name. It shows SpliceAI 1 and Pangolin scores for each transcript, and shades a score at 0.2, 0.5 and 0.8. Under
those tables it shows the splicing consequence that a calculator called SAI-10k predicts from the SpliceAI 1 scores,
then a table of other scores of the variant, such as CADD and REVEL, and last a genome browser view with the predictions
drawn along the sequence. A position typed without alleles gets the scores of the reference sequence around it.

The page itself is a static file, and every number on it comes from a public service that answers a request from a page
of any site. Broad runs one service for each predictor and one that looks up four of the other scores. The remaining
other scores come from the public API of gnomAD, a database of population variation, and from myvariant.info, a public
variant annotation service. GeneBe, a second such service, translates an HGVS name into coordinates and states what the
variant does to each transcript. Broad asks that its services be used interactively, at no more than several requests
per user per minute. The site's repository is public under the MIT licence, and Broad publishes the container images of
the two prediction services.

A page of the workbench runs with the curator's sign-in. The browser attaches the sign-in to every request that the page
makes to the workbench's own address, so script that runs in a page can read whatever that curator may read
([`frontend-framework.md`](frontend-framework.md#auth)). The workbench therefore serves each page with a *content
security policy*, a response header that tells the browser what the page may load and where its script may send
requests. The directive for requests is `connect-src`. On every page but this one it lists the workbench's own address
alone ([`csp.ts`](../../apps/web/src/lib/csp.ts)). Suppose a rendering fault let script from an agent's output or from a
paper run in a page. That script could read what the curator may read, and the browser would refuse to send any of it to
another host. The same directive refuses the requests that the genome browser library of the reads view would make to
its own project's servers ([`document-widgets.md`](document-widgets.md) §"Widgets over live data carry references, not
bytes").

## Non-goals

- A surface for the agent. The agent calls the evidence service's method itself, and no capability of the agent opens a
  page of the workbench ([`tool-surface.md`](tool-surface.md)).
- A verdict on a variant. The page shows scores and shades them. It applies no threshold of the classification framework
  and says nothing about what a score means for a classification.
- GRCh37. Broad's page offers both genome builds. Themis's reference, its table of precomputed scores and its model
  service are GRCh38, so the page reads every coordinate as GRCh38, and the line under the box says so. A curator who
  types a GRCh37 coordinate gets answers for another position. The evidence service refuses a variant whose reference
  allele differs from the genome, which catches many such inputs and cannot catch one whose base happens to agree. A
  link that asks for another build is not looked up at all (§"The page").
- More than one variant at a time (§"Broad's request for interactive use").
- A complete copy of Broad's page (§"What the page leaves out of Broad's").
- A record of look-ups. The page belongs to no Project, reads nothing of one and writes nothing.

## Design

### One look-up, traced

John is admitted to a Themis deployment. He opens the look-up page and types the HGVS name `NM_000000.0:c.100A>G`. The
name, the gene and every number below are invented.

```mermaid
sequenceDiagram
    participant B as Browser (John)
    participant G as GeneBe
    participant W as Web tier
    participant E as Evidence service
    participant R as Broad's three services
    participant O as gnomAD and myvariant.info
    B->>G: the name as John typed it, with no credential
    G-->>B: chr1, position 1000, A to G, on GRCh38, and what it does to each transcript
    par SpliceAI2, inside Themis
        B->>W: Workbench.PredictSpliceAi2 for 1-1000-A-G, with John's sign-in
        Note over W: John is admitted to the deployment, so the call goes on
        W->>E: Splice.PredictSpliceAi2 for 1-1000-A-G, as the web tier, with no session
        E-->>W: from the table of precomputed scores, plus strand, GENE1, donor loss 0.31, two effects below 0.05
        W-->>B: the same answer
    and SpliceAI 1, Pangolin and four other scores, outside Themis
        B->>R: the variant, once to each service, with no credential
        R-->>B: SpliceAI 1 and Pangolin scores for each transcript, the predicted consequence, four other scores
    and the remaining other scores, outside Themis
        B->>O: the variant, once to each service, with no credential
        O-->>B: CADD, REVEL and the other scores that each of them holds
    end
    Note over B: draws one results area, each table as its answer arrives
```

No answer waits for another. Each table of the results shows its own progress and its own failure in its own place, so
an outage at Broad leaves the SpliceAI2 table complete, and a slow SpliceAI2 answer does not hold back Broad's tables.
The second case is common. The evidence service and the model service both stop when nobody calls them, so the first
look-up after a pause waits several seconds for a service to start while Broad's tables are already on screen.

The web tier relays the SpliceAI2 call as it relays a paper's description ([`document-pane.md`](document-pane.md)
§"Backend seam: structured over Connect, bytes over the web tier's own routes"). The browser calls
`Workbench.PredictSpliceAi2`, a method of the web tier's own contract with the browser
([`workbench.proto`](../../schema/proto/themis/workbench/rpc/workbench.proto)). The web tier checks that the caller is
admitted to the deployment and calls the evidence service as itself, with no session, on a method that declares the web
tier as a caller ([`rpc-authorization.md`](rpc-authorization.md)). A deployment admits a person who holds a role on at
least one Project ([`access-control.md`](access-control.md)). The page asks for nothing beyond that, and in particular
not for a Project, because a variant belongs to none.

### The page

The page is at `/lookups/splice`. A curator reaches it from the landing page's entry
([`workbench-navigation.md`](workbench-navigation.md) §"Tools that belong to no Project"), or from the link "Splice
look-up" that the Candidates widget of a case analysis draws beside a variant's SpliceAI2 score. The widget's link opens
the page in a new tab, with the variant already in the address. The widget draws no such link for a structural variant
or for a variant on the mitochondrial genome, which none of the page's predictors scores.

```
/lookups/splice#variant=NM_000000.0%3Ac.100A%3EG&hg=38&bc=basic&distance=500&mask=0&ra=0

 Themis │ Splice look-up                                                       john.doe@example.org
 ──────────────────────────────────────────────────────────────────────────────────────────────────
 ┌────────────────────────────────────────────────────────────────────────────────────────────────┐
 │ Variant  [ NM_000000.0:c.100A>G                                              ]  [ Look up ]    │
 │          SpliceAI1 and Pangolin                    SpliceAI2, SpliceAI1 and Pangolin           │
 │          Max distance [ 500 ]  [ ] Masked scores   [ ] REF & ALT scores                        │
 │          Enter a variant as GRCh38 coordinates, an HGVS name, an rs id or a protein change.    │
 │          If the text is not coordinates, the page sends it as typed to GeneBe, ...             │
 │          Examples   chr8-140300616-T-G   NM_001089.3(ABCA3):c.875A>T (p.Glu292Val)             │
 │          GeneBe translated the name to chr1:1000 A>G.                                          │
 └────────────────────────────────────────────────────────────────────────────────────────────────┘
 ┌────────────────────────────────────────────────────────────────────────────────────────────────┐
 │ SpliceAI2 scores   Illumina's precomputed scores, release 2.0                                  │
 │  Variant            Strand and genes        Δ type          SpliceAI2 Δ score   Position       │
 │  chr1:1000 A>G      Plus strand             Acceptor loss   < 0.05                             │
 │  UCSC, gnomAD, ...  GENE1                   Donor loss      0.31                2 bp           │
 │                     OMIM, GTEx, ...         Acceptor gain   < 0.05                             │
 │                                             Donor gain      0.12                -38 bp         │
 │  Shaded from 0.10  0.25  0.50   Illumina equates these SpliceAI2 cut-offs with the             │
 │  SpliceAI1 cut-offs 0.20, 0.50, 0.80.                                                          │
 │                                                                                                │
 │ SpliceAI1 scores    Computed by the Broad Institute's service with the first SpliceAI model    │
 │                     (max distance 500, not masked)                                             │
 │  Variant            Transcript              Δ type          SpliceAI1 Δ score   Position       │
 │  chr1:1000 A>G      GENE1                   Acceptor loss   0.00                               │
 │  UCSC, gnomAD, ...  ENSG… / ENST… / NM_…    Donor loss      0.58                2 bp           │
 │                     protein coding, MANE    Acceptor gain   0.00                               │
 │                     Select, plus strand     Donor gain      0.03                -38 bp         │
 │                     missense variant                                                           │
 │                     OMIM, GTEx, ...                                                            │
 │  Shaded from 0.20  0.50  0.80   A score that shows as 0.00 is grey.                            │
 │                                                                                                │
 │  ( MANE Select transcript │ All 6 transcripts )                                                │
 │                                                                                                │
 │ Pangolin scores   Computed by the Broad Institute's service (max distance 500, not masked)     │
 │  Variant            Transcript              Δ type          Pangolin Δ score    Position       │
 │  chr1:1000 A>G      GENE1 ...               Splice loss     0.44                2 bp           │
 │                                             Splice gain     0.00                               │
 │  Shaded from 0.20  0.50  0.80   A score that shows as 0.00 is grey.                            │
 │                                                                                                │
 │ Predicted splicing consequences   Predicted from SpliceAI1 scores by the Broad Institute's     │
 │                                   service                                                      │
 │  Transcript                     Method         Output                                          │
 │  GENE1 ...                      SAI-10k-calc   Exon 4 skipping (120bp coding seq.) - in-frame  │
 │                                                                                                │
 │ Other scores                                                                                   │
 │  Variant            Method                              Score         Source                   │
 │  chr1:1000 A>G      AlphaGenome Variant Impact (AVI)    21.40 (...)   Broad Institute score    │
 │  UCSC, gnomAD, ...                                                    look-up                  │
 │                     CADD                                24.1          gnomAD                   │
 │                     REVEL                               0.412         gnomAD                   │
 │                     AlphaMissense, PhyloP, ... scores are not available for this variant       │
 │                                                                                                │
 │  The SpliceAI2 scores come from Themis. This browser fetched every other table, and the        │
 │  consequence under each transcript, from public services: ...                                  │
 │ ────────────────────────────────────────────────────────────────────────────────────────────── │
 │ Visualizations                                                                                 │
 │  Score panels                  GTEx RNA, by tissue   SpliceAI1: precomputed    Reference       │
 │  [x] Variant                   [ ] blood  ...        [ ] gain ≥ 0.5  ...       [x] MANE genes  │
 │  [x] SpliceAI2 REF & ALT, strongest sites                                      [ ] Gencode ... │
 │  [x] SpliceAI2 Δ, strongest sites                                                              │
 │  [x] SpliceAI1 REF & ALT scores                                                                │
 │  [x] SpliceAI1 Δ scores                                                                        │
 │  [x] Pangolin Δ scores                                                                         │
 │  [ Show the genome view ]                                                                      │
 └────────────────────────────────────────────────────────────────────────────────────────────────┘
```

The page is a form and, once a variant is looked up, one results area. The area follows Broad's page from top to bottom:
the predictor tables, the predicted splicing consequences, the other scores, the genome view. A curator who has used
Broad's page recognises the columns, the effect names, the order of the rows, the links and the options. The styling is
the workbench's: the form and the results are each one ordinary card. Inside the results a title starts each table, and
one rule sets the genome view off from the tables.

The options stand with the form, as on Broad's page, and each group is headed by the tables that it applies to. The
maximum distance and the masked scores are options of Broad's two prediction services, so they take effect with the next
look-up and leave SpliceAI2 as it is. Whether the tables show the scores with each allele only changes what is drawn of
the answers that the page already holds. That choice applies to all three predictor tables and takes effect at once.

Nothing of the results is drawn before a look-up. A page with an empty box shows the form alone, as Broad's page does.

The address holds the look-up in its fragment, in the form that Broad's page uses, so a link to one page can be
rewritten into a link to the other. The look-up on screen is always the one that the address states. Submitting the form
writes the fragment, and a page that is loaded with a variant in its fragment looks that variant up at once. That is
what lets a look-up be bookmarked, sent to a colleague and linked from the Candidates widget. It also means that the
outside services are asked when such a link is opened, without a further click (§"What reaches third parties").

A fragment is not part of a request. The platform's request log holds the URL of every request, and a variant in the
path or in a query parameter would be written there ([`project-families.md`](project-families.md#who-sees-the-list)
keeps family ids out of URLs for the same reason).

A link from Broad's site can ask for things that this page does not offer. A fragment that states another genome build
is not looked up, and the page says why: on GRCh38 the same numbers are another position. A fragment that asks for the
comprehensive Gencode gene set is looked up with the basic set, and the page says so.

### What the tables take from Broad's page

A curator uses more of Broad's tables than the scores, so the page draws the cells around the scores as Broad's page
does.

The first cell of each table is the variant, with links to other sites' pages on it: the UCSC genome browser, gnomAD,
GeneBe and the AlphaGenome atlas. Broad's two prediction services shorten a variant that was written with bases that
both alleles share, and they count every position from the shortened spelling. Where a service did that, the cell also
shows the spelling that the service scored.

A transcript's cell holds the gene, the Ensembl and RefSeq ids with links to their pages, the kind of transcript, its
strand, and links to the gene's pages at OMIM, GTEx, gnomAD, ClinGen, Ensembl, Decipher and GeneCards. Under them stands
what the variant does to that transcript, for example "missense variant". That line comes from GeneBe, which states a
consequence for each transcript in the same answer that translates a name. For a variant typed as coordinates the page
asks GeneBe for it. The tables do not wait for that answer, and where GeneBe gives none they are drawn without the line.
Where GeneBe could not be reached, or answered in a form that the page does not read, the line under the tables about
the public services says that the transcripts show no consequence for that reason.

A transcript's rows are tinted where it is the one that the tables show first, which is the MANE Select transcript where
a gene has one, and tinted differently where the transcript codes for no protein. One choice between the two tables
switches both between that transcript and all transcripts.

The table of predicted splicing consequences shows what the SAI-10k calculator makes of SpliceAI 1's scores: the kind of
aberration, its size and its effect on the reading frame, in the wording of Broad's page. The prediction is part of the
SpliceAI service's answer, so the table costs no further request. Where the calculator predicts nothing, the table says
"No prediction".

A link in any of these cells opens another site's page in a new tab. The page itself sends those sites nothing (§"What
reaches third parties").

### Two models kept apart

The obvious layout adds SpliceAI2 to Broad's table as one more predictor: a row for each effect and a column for each
model. A curator would then read the three models' numbers for donor loss in one line, which is the comparison that they
came for.

That layout breaks on what the numbers are. Suppose the line for donor loss read 0.30 under SpliceAI 1 and 0.30 under
SpliceAI2. Adjacent and equal, the two cells say that the models agree. By Illumina's equivalence they disagree, because
a SpliceAI2 score of 0.25 already corresponds to a SpliceAI 1 score of 0.5. The rows also do not line up. Broad's
services score a variant for each transcript, and SpliceAI2 scores it once for each strand, whatever genes lie on that
strand. A shared table would have to repeat one SpliceAI2 value on every transcript's row, as if it were that
transcript's.

The opposite layout gives SpliceAI2 a framed section of its own, apart from a second frame around everything that Broad
supplies. It keeps the models apart, and it splits the page into two tools. A curator who came for one comparison would
read two headings, two sets of controls and two layouts, and the part that looks like Broad's page would start halfway
down.

So SpliceAI2 has a table of its own in the same area and in the same design as Broad's two. It is the first table,
because it is the predictor that Themis's own records cite. The three tables have the same columns in the same widths:
the variant, what was scored, the effect, its Δ score, its position, and on request the scores with each allele. They
differ in the second column, which holds a strand with its genes for SpliceAI2 and a transcript for the other two.

Each table says in its own text which model it holds, and uses neither a colour nor a frame to do so:

- The title line. It reads "SpliceAI2 scores", "SpliceAI1 scores" or "Pangolin scores", followed by a few words on where
  the numbers came from (§"The forms of a SpliceAI2 value" has SpliceAI2's). For Broad's two tables those words state
  that Broad's service computed the scores, and with which maximum distance and masking.
- The head of the score column, which states the model again: "SpliceAI2 Δ score", "SpliceAI1 Δ score".
- One line under the table with the scores that the table's three shades start from. Under SpliceAI2's table the line
  adds one sentence: Illumina equates these cut-offs with the SpliceAI 1 cut-offs 0.20, 0.50 and 0.80.

| Shade  | SpliceAI 1 and Pangolin, from | SpliceAI2, from |
| ------ | ----------------------------- | --------------- |
| First  | 0.2                           | 0.1             |
| Second | 0.5                           | 0.25            |
| Third  | 0.8                           | 0.5             |

A shade therefore carries Illumina's equivalence. A SpliceAI2 score of 0.30 is in the second shade and a SpliceAI 1
score of 0.30 is in the first, so a curator who compares shades across the tables compares like with like.

A table has that one line under it and no further explanation. What a column means, what a masked score is and what
`< 0.05` stands for are said in hover text on the column's head, the option or the cell, which is also where Broad's
page keeps its explanations.

The cost is that the comparison takes two looks, and that the two names differ by one character in a title. The
equivalence is also Illumina's statement about its own two models. Themis has not calibrated it, and the legend gives
the cut-offs so that a curator can judge the number for themselves.

### The forms of a SpliceAI2 value

A cell of Broad's tables always holds a number. A cell of the SpliceAI2 table holds a number, the text `< 0.05`, or a
number that is marked as computed. The evidence service's answer distinguishes the three, and a table that showed all of
them as plain numbers would mislead a curator.

```
  from the table of precomputed scores               computed by the model

  Δ type          Δ score   Position                 Δ type          Δ score          Position
  Donor loss      0.31      2 bp                     Donor loss      0.31  computed   2 bp
                  0.09      -161 bp                                  0.08             -212 bp
                  0.06      404 bp
  Acceptor gain   < 0.05                             Acceptor gain   0.02  computed   -117 bp
```

An answer lists up to three sites for an effect
([`evidence-interfaces.md`](evidence-interfaces.md#up-to-three-sites-for-an-effect)). The table keeps one row for an
effect, as Broad's tables have one, and the row's first line is the strongest site. The effect's second and third sites
stand under it in the same cells, in small print, so that each site reads across the row and the strongest stays the
row's first and largest line. A row for each site was the alternative. It would have given a strand up to twelve rows
where Broad's tables have four for a transcript, and the secondary sites the same weight as the strongest. The cell is
shaded by its strongest site alone.

- A number from the table. Illumina published this score, and it is 0.05 or more. Its row also shows how far the
  affected position is from the variant and, where the curator asked for them, that position's score with the reference
  allele and with the alternate allele.
- `< 0.05`, from the table. Illumina scored the variant, and this effect fell below the cut, so the table does not hold
  the number. The row has no position and no scores, because the table keeps none for such an effect. It is not a zero,
  and it does not mean that the variant is unknown. The cell's hover text says so.
- A number marked as computed. The table does not cover the variant, so Themis ran the model. A computed number is
  whatever the model returned, and it can be below 0.05. The model always returns three sites for an effect, so the row
  leaves out a second or third site whose score shows as 0.00, which is a position that the variant does not change.

The mark matters when a curator compares two variants. Without it, `0.02` for one variant and `< 0.05` for another look
like two strengths. They are two origins: the first variant went to the model, and the second was in Illumina's set. The
evidence service's answer is one or the other for a whole variant, so a table never mixes the two columns above.

The table has a group of four rows for each strand of the answer, with the genes on that strand beside it. A position
with a gene on each strand has two groups. A computed answer for a position with no gene has one group for each strand
and says that no gene lies there.

The table's title line says where the answer came from in a few words that a curator can use: "Illumina's precomputed
scores, release 2.0" for an answer from the table, and "Computed by Themis for this look-up, model release 2.0" for a
run of the model. The title already names the model, so the line gives the release alone. The release is the answer's
`spliceai2_release` field, which the page prints as it is. The evidence service's answer also carries provenance: the
prefix of Themis's copy of the scores, the digest of each checkpoint file of the model, the reference genome's file.
Those entries exist for a reader who has to reproduce an answer, such as an agent's record. A curator who compares two
predictors cannot use them, and a line of digests under the title would bury the one fact that they need. So the page
prints the release and nothing of an answer's provenance, in the table and in its hover text alike. The rest stays in
the answer of the rpc.

Some variants get no SpliceAI2 score at all, and the evidence service says why. It takes no variant whose reference
allele differs from the genome or whose allele is too long. It does not answer for a position in the pseudoautosomal
regions of chromosome Y, and its message gives the same base's position on chromosome X. It has no score for a variant
so close to an end of a chromosome that the model cannot read its surroundings. The table's place then holds a notice
with the service's own message, and the other tables are drawn as usual. The reason reaches the page as a field of the
answer. The web tier masks the errors of a service that it calls, so that no internal detail reaches a browser
([`frontend-framework.md`](frontend-framework.md#error-masking-and-validation-layering)), and a refusal sent as an error
would arrive without its reason.

A call can also fail without saying anything about the variant, and the table's place then offers to ask again:

| What happened                                                    | What the table's place says                                      |
| ---------------------------------------------------------------- | ---------------------------------------------------------------- |
| The model was busy with other variants for too long              | The model is busy, or its service could not answer just now      |
| The evidence service could not load the data behind the answer   | The same, because the three arrive under one status              |
| A service behind the answer could not be reached                 | The same                                                         |
| The evidence service gave up at its deadline, as on a slow start | No answer in time, which happens while the model starts          |
| Anything else                                                    | Themis could not get the answer, and the operator's logs say why |

The model service scores one variant at a time, for agents and curators alike, which is where the first row comes from.
The second row is the evidence service's reference data, which it loads on the first call that needs it
([`evidence-interfaces.md`](evidence-interfaces.md#a-load-that-fails-is-a-fault-and-the-next-call-tries-again)). A busy
model, data that did not load and an unreachable service share a status on the way to the browser, so the page cannot
tell them apart and does not claim to.

### The other scores

Under the predictors, Broad's page lists what other methods say about the variant, and curators read that table for the
score of the method that their own practice uses. The page draws the table as Broad's page does: one row for each method
that has a score, in Broad's order and with Broad's labels, and a closing row that lists the methods without one, in
Broad's words.

```
  Variant              Method                              Score                           Source
  chr1:1000 A>G        AlphaGenome Variant Impact (AVI)    21.40 (top 0.7% of all SNVs)    Broad Institute score look-up
  UCSC, gnomAD, ...    CADD                                24.1                            gnomAD
                       REVEL                               0.412                           gnomAD
                       AlphaMissense, PhyloP, PolyPhen (max), PrimateAI-3D, PromoterAI, and SIFT (max) scores
                       are not available for this variant
```

The scores come from three public services, the ones that Broad's page asks. Broad's score look-up service reads public
tables of precomputed scores for AlphaGenome Variant Impact, AlphaMissense, PrimateAI-3D and PromoterAI. gnomAD's API
holds CADD, PhyloP, PolyPhen, REVEL and SIFT for a variant that gnomAD has seen. myvariant.info serves the dbNSFP
collection of scores, from which the page reads CADD, REVEL, SIFT and AlphaMissense. Where two services can hold a
method's score, a fixed order in the page's code decides whose score is shown, and the last column of the table says
which service gave it. Broad's page does not show that, and a curator who sees a CADD score cannot tell there whose it
is.

The three services answer apart from each other. A row appears when its service has answered, and a row at the foot of
the table lists the methods that a slower service may still hold. A service that gave no answer gets a row too, with its
reason, the methods that it could have held and a button to ask it again. Those methods are then left out of the closing
row, because "not available for this variant" would claim more than the page knows.

Broad's page does two more things with this table, and the page does neither. It shades most of these scores by the
points that the score would count for in a classification, and shows the points for a missense variant. And it shades
PrimateAI-3D's score where it passes the threshold that the method's authors give for the gene, which Broad's page reads
as likely deleterious. Both are a verdict on the variant, which this page does not give (§Non-goals). One shade stays:
PromoterAI's score is shaded from 0.1 and from 0.5 in either direction. Those are the cut-offs that PromoterAI's authors
give for high sensitivity and for high precision, so the shade says how strong the score is, as the shades of the splice
scores do.

### A position without alleles

Broad's page takes a position with no alleles, such as `chr8:140300616`, and shows how strongly the reference sequence
around it scores as a splice site. A curator uses it to see which sites a gene has before asking what a variant does to
them. The page takes the same input.

For a position, the page asks Broad's two prediction services alone. Each answers with the strongest score of the
reference sequence within the maximum distance, for each transcript, and the two tables show the kind of site, that
score and its position, shaded at the same cut-offs as a Δ score. SpliceAI2 scores the change that a variant causes, so
a position has no SpliceAI2 score. Themis is not asked, and the place of the SpliceAI2 table says so in one sentence.
The predicted consequences and the other scores also need a variant, so the area has neither table, and GeneBe, gnomAD,
myvariant.info and the score look-up are not asked. Masking and the scores with each allele do not apply to a position,
and the form shows both options as unavailable while the box holds one.

### The genome view

Broad's page draws the predictions along the sequence in a genome browser, with one panel for each predictor above the
gene models and the splice junctions that GTEx observed. A curator sees at a glance whether a predicted new donor lies
inside an exon or next to a junction that is used in tissue. The page keeps that view as the last part of the results,
under the heading "Visualizations", which is Broad's word for it.

The view is closed until the curator asks for it with a button. A look-up by itself therefore loads no browser library
and reads no file of tracks.

Broad's page draws its score panels with a track type that exists only in Broad's own fork of igv.js, the browser
library that the reads view also uses. The obvious way to get the panels is to ship Broad's build of the library. That
would put a second copy of the library into the workbench. The requests that the library can make to outside hosts were
found by reading the source at the version that the workbench pins ([`document-widgets.md`](document-widgets.md)
§"Widgets over live data carry references, not bytes"), and a fork would have to be read again and kept in step.

So the track type is ported. The fork's source is public under the MIT licence
([`bw2/igv.js`](https://github.com/bw2/igv.js), branch `splice_prediction_track`). The port is one track class in the
workbench's own code, registered with the pinned library, and its file carries the fork's licence notice. The view is
created through the wrapper that the reads view uses ([`igv.ts`](../../apps/web/src/components/widgets/reads/igv.ts)),
with the same things off: the library's menus, its pop-ups and its look-ups at its project's servers. The legends are
drawn by the page beneath the view, as text. Broad's page lets the library draw them from markup that is built out of
the services' answers, and the workbench sets nothing from a third party as markup.

The panels for SpliceAI 1 and Pangolin draw what Broad's page draws. Each has a bar at every position whose score the
variant changes by 0.01 or more, shaded at Broad's cut-offs, and a third panel shows SpliceAI 1's scores with each
allele. A service states these positions for one transcript, and the legend says which. The panels are fed with the
answers that the browser already holds for the tables.

SpliceAI2's panels draw less, because the answer holds less. An answer lists up to three sites for each effect, so at
most twelve on a strand, and it carries no score for the positions around them. The view therefore cannot draw a profile
along the sequence. It draws the sites of the answer, in two panels for each strand that has a site to draw, in the
order of SpliceAI 1's two: the scores with each allele above, and the change below. An answer with two strands gets up
to four panels. Each of the two kinds has its own entry in the view's list of score panels, so a curator can keep one
and switch the other off.

SpliceAI2's delta panel has a marker at every site of its strand, shaded at SpliceAI2's cut-offs. An effect that is
`< 0.05` has no position and so no marker, and like the other panels this one draws no change that shows as 0.00.

The change alone does not say how strong a site was before the variant. A donor loss of 0.3 at a site that scored 0.95
with the reference allele leaves a site that still scores 0.65. The same loss at a site that scored 0.35 leaves 0.05. So
the panel above the delta panel draws, at the sites that the delta panel marks, each site's score with the reference
allele and its score with the alternate allele. These are the scores that the SpliceAI2 table shows on request, as the
evidence service's answer states them. A site of an acceptor effect shows its acceptor scores and is marked A, and a
site of a donor effect shows its donor scores and is marked D. The drawing is that of SpliceAI 1's panel: a dark blue
letter at the reference score, labelled with that score, and a cyan letter at the alternate score. The guide lines of
SpliceAI2's panel are at SpliceAI2's cut-offs, where the shades of the delta panel start.

SpliceAI2's panel of the scores with each allele is drawn like SpliceAI 1's, and it shows fewer positions. SpliceAI 1's
panel has a letter at every position that Broad's service scores at 0.01 or more with either allele, so it also shows
the splice sites that the variant leaves alone. SpliceAI2's panel shows the sites of the answer and no others. Those are
the strongest, up to three for an effect, and in an answer from the table of precomputed scores only the ones whose
change is 0.05 or more. A curator therefore finds no untouched neighbouring site in it to hold a changed site against.
The names of both SpliceAI2 panels say that they show the strongest sites, so that nobody reads their marks as the whole
prediction. The legend has one entry on SpliceAI2's sites, which is shown with either panel. It says what holds for
both: a panel has up to three sites for an effect, and it is not a profile along the sequence.

A strand of the answer that has no site to draw gets the delta panel alone, which is then a short strip whose name says
that there is no site.

SpliceAI2 also looks much further from the variant than Broad's services are asked to. The view opens on the stretch
that Broad's panels mark, and a SpliceAI2 site beyond the maximum distance does not widen it. The legend's entry on
SpliceAI2's sites lists such a site with its position instead, so it is not lost and the other panels stay readable.

For a position without alleles the view draws the position and one panel, SpliceAI 1's scores of the reference sequence,
as Broad's page does.

The port draws a panel differently from Broad's track in the following places, each where Broad's page hides or blurs
something.

- Every track keeps a strip at its top for its name and draws under the strip. The library writes a track's name over
  the track's top left corner, where a site can lie, and on Broad's page the name then covers the site.
- A bar is as long as the room that its letter and its number leave in the panel, so no number is cut off. The delta
  panels are as tall as Broad's, and a panel of the scores with each allele is as tall as Broad's under its strip.
- In a panel of the scores with each allele, both letters of a site stand at the site's own position, the reference
  letter over the alternate one. Broad's track moves the reference letter two pixels to the right where the two would
  lie on each other, and one site then reads as two sites side by side. Where the two scores are equal, the reference
  letter covers the alternate one, and the legend says so.
- A panel of the scores with each allele has one scale for everything that it draws, and so has SpliceAI 1's panel for a
  position without alleles. The scores from 0 to 1 are spread evenly over the panel's area less half a letter at the top
  and at the bottom, and the letters, the guide lines, the lines of 0 and 1 and the axis all lie by that scale. Broad's
  track draws its lines over the whole area and moves a letter that would leave the area back into it, so every score
  below about 0.07 or above about 0.93 is drawn at one height. A site that scores 0 with the reference allele and 0.06
  with the alternate allele then has its two letters on one spot, which reads as no change. By Illumina's equivalence a
  SpliceAI2 score is about half the SpliceAI 1 score of the same strength, so more of the scores that a curator looks
  for lie in that range. The cost is that the guide lines stand a little closer together than on Broad's page.
- The number of the reference score stands beside the reference letter on the side of the panel's middle, as on Broad's
  page, unless it would lie on the alternate letter there. In that case it stands on the other side of the reference
  letter, or beyond the alternate letter where the other side is outside the area. Broad's track writes the number over
  the alternate letter of an ordinary gained site, one that scores 0 with the reference allele and 0.3 with the
  alternate allele. A dashed line joins a site's two letters, and it ends at the number where the number stands between
  them.
- A delta panel that has no site to draw is a strip whose name says so. At its full height it would be an empty band in
  the middle of the view.

The Variant track is as tall as its one row, so the variant's label is drawn whole. It marks the bases of the reference
allele as the variant is written, from the variant's position over the length of that allele, and its label is the
variant as written. Broad's page marks a deletion without the base before the deleted ones. That takes the first base of
the reference allele for an anchor, and a deletion-insertion that is written without a shared first base would be marked
one base short. The web app does not interpret a variant's alleles, so the track draws what was written.

Beneath the score panels the view offers the tracks that put a prediction into context, in the groups of Broad's page.
All of them are public files that Broad's page reads from a public storage bucket of Broad's, and this page reads them
from the same place. The MANE gene models are shown from the start. The others are there to switch on: the Gencode gene
models, the GTEx tracks for five tissues as junctions with coverage, the mappability of the sequence, segmental
duplications, and Illumina's precomputed SpliceAI 1 scores as arrows from a variant to the site that it affects, with
the gene models that those scores were computed on. The junctions and the arrows use a track type of the standard
library. The reference sequence comes from the workbench's own route, as in the reads view.

### What the page leaves out of Broad's

A curator who knows Broad's page will look for things that are not here. This section lists them, each with the reason
that keeps it out.

Some would need a host that the page's policy does not list (§"One document carries the wider policy"):

- GRCh37, and the comprehensive Gencode gene set. Broad serves each from further hosts of its own. Themis's SpliceAI2 is
  GRCh38 (§Non-goals), and the page asks Broad's services for GRCh38 and the basic set.
- A second and a third translator for an HGVS name. Broad's page also asks Ensembl and VariantValidator. Here a name
  that GeneBe cannot translate is not tried anywhere else, and the page asks for coordinates.
- The RefSeq gene track, which Broad's page reads from UCSC. The MANE and Gencode gene models stand in for it.

Some would need the page to rewrite an allele. Themis rewrites a variant where a caller asks for it, through the
evidence service's `Variant.Normalize` ([`evidence-interfaces.md`](evidence-interfaces.md)). A routine in the browser
that trims or shifts alleles on its own would be a second normaliser, which could disagree with the first, and a curator
would see scores for a spelling that they did not type without being told. So the page sends every service the alleles
as it holds them, and Broad's page does four things that this page does not:

- Broad's page trims the bases that the two alleles share before it asks for the other scores. Here each of the three
  services is asked with the variant as written, so a variant written with shared bases can find no score where Broad's
  page finds one.
- For an insertion or a deletion, Broad's page waits for GeneBe's answer and asks for the other scores with GeneBe's
  left-aligned spelling. It also points its gnomAD and GeneBe links at that spelling. Here the links and the requests
  carry the variant as written.
- Broad's page refines the position of an effect that lies inside inserted bases and offers a table of the scores of
  those bases. Here the position is the one that the service states.
- The two prediction services trim a variant themselves. That is the service's doing, and the page shows the spelling
  that the service scored (§"What the tables take from Broad's page").

Some are a verdict, which the page does not give (§Non-goals): the points that Broad's page counts for each other score,
and the two shades that follow from a verdict (§"The other scores").

One would have the page show numbers that no service answered. Broad's page offers, for each transcript, a table of the
scores at every position in the window, with a download. A service answers that request with the scores for each allele.
Broad's page then works out the change at each position in the browser, and where masked scores are chosen it applies
each model's masking rule to that change itself. This page draws a service's numbers as the service states them, so it
has no such table. The positions that a service states for one transcript are drawn in the genome view.

The rest is left out because the page has another way to the same thing, or no use for it:

- The link "visualize" beside a predicted consequence. It scrolls Broad's page to the genome view, which here is the
  next part of the same area.
- The genome browser's own pop-ups and track menus, which are off in every view of the workbench (§"The genome view").
- Broad's call that logs each opening of the genome view, its analytics script and its list of changes to the site.

### What reaches third parties

The page asks an outside service only for the look-up that its address states. These are all the moments at which it
does:

- The curator submits the form, or follows one of the example links on the page.
- The page is loaded with a variant in its fragment: from the Candidates widget's link, from a bookmark or a link that a
  colleague sent, or by a reload.
- The curator submits the look-up that is already on screen, which asks every service again.
- The curator submits the same variant with another maximum distance or with masking changed, which asks SpliceAI 1 and
  Pangolin.
- The curator presses "Ask again" where a service gave no answer, which asks that one service.

Nothing else asks. The page repeats no request by itself, neither after a failure nor when the window gets the focus
back. It keeps every answer for as long as it is open, so going back to an earlier look-up of the same visit asks only a
service that could not be reached the first time. Choosing other columns or transcripts only redraws.

| Receiver                        | When                                                        | What the request carries                                                                                     |
| ------------------------------- | ----------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| GeneBe's public API             | Each look-up of a variant                                   | The text as written, if it is no coordinates and one line of at most 200 characters; else the coordinates    |
| Broad's SpliceAI service        | Each look-up, and a change of the two options               | The variant or the position, the maximum distance, and for a variant whether scores are masked               |
| Broad's Pangolin service        | The same                                                    | The same                                                                                                     |
| Broad's score look-up service   | Each look-up of a variant                                   | The variant                                                                                                  |
| gnomAD's public API             | Each look-up of a variant                                   | The variant's id, as the variable of a query for gnomAD's v4 dataset, in the body of a POST                  |
| myvariant.info                  | Each look-up of a variant                                   | The variant as a genomic HGVS name in the request's path, and that its dbNSFP scores are wanted              |
| Broad's public bucket of tracks | The curator opens the genome view, moves it or adds a track | Which public annotation file, and which bytes of it. The byte ranges show roughly which region is on screen. |

A look-up of a position without alleles reaches Broad's two prediction services and no other party (§"A position without
alleles").

These requests are the one path on which a browser sends a variant to a host outside Themis.
[`security.md`](security.md#the-paths-of-a-splice-score) draws it beside the paths that a SpliceAI2 score travels inside
Themis, and lists what each safeguard of this page rests on ([`security.md`](security.md#what-each-safeguard-rests-on)).

GeneBe is in the first row for two reasons. It translates text that is not written as coordinates, and it states what
the variant does to each transcript (§"What the tables take from Broad's page"). One answer serves both, so a name costs
one request. For a variant typed as coordinates the page asks GeneBe for the second alone and sends it the coordinates.

The page makes its requests to the six services without a cookie and without a referrer, and it follows no redirect, so
a request ends at the address that the policy admitted. Each receiver still sees what any site sees of a visitor's
browser: the curator's network address, and the address of the Themis deployment as the origin of the request. None of
them receives the sign-in, a token of Themis or the curator's email address. The browser holds the sign-in for the
workbench's address and attaches it to no other.

The page itself knows no Project, no family and no Analysis, so none of those can be in a request. What leaves is one
variant. [`../PRODUCT.md`](../PRODUCT.md) §9 rates the look-up of an individual variant at a public database as
low-risk, and a curator who uses Broad's own site sends the same variant to the same six services.

A variant that arrives by the Candidates widget's link is a variant of a case. A click on that link opens the page, and
the page then sends that one variant to the six services from the curator's browser. The request holds nothing else of
the case: no Project, no family, no Analysis, and no referrer that could carry the Analysis's address. None of the six
can tell such a request from one for a variant that somebody typed.

The agent chooses which variants the Candidates widget shows, and so which links exist. That gives it no way to send
anything out. A link sends nothing until a person clicks it. What a link carries is a chromosome, a position and two
alleles, each of which the widget's record admits by a pattern, so no free text rides in it. And the widget's link is
the only link to this page that an agent's output can lead to, because a link in the agent's own text is drawn as inert
text ([`agent-output-rendering.md`](agent-output-rendering.md)).

GeneBe is the one receiver of free text. What a curator puts into the box that is neither coordinates nor a position
goes to GeneBe as written, and the line under the box says so. The page does not send text of more than 200 characters
or of more than one line. An HGVS name with its gene and its protein change is well under that, and a paragraph pasted
by mistake is over it. A short line pasted by mistake is still sent.

The cells of the tables also hold links to other sites: to pages on the variant at UCSC, gnomAD, GeneBe and the
AlphaGenome atlas, to pages on a gene or a transcript at Ensembl, NCBI, OMIM, GTEx, gnomAD, ClinGen, Decipher and
GeneCards, and to the pages that explain a term at Gencode, NCBI and Ensembl. The page sends these sites nothing. A site
receives a request when a curator clicks its link, which opens in a new tab. The link is marked so that the browser
tells the site neither which page it was followed from nor gives it a handle on that page. A link to a page on the
variant carries the variant in its address, as the same link on Broad's page does.

The answers are a second concern. They are a third party's data, drawn on a page that runs with the curator's sign-in.
The page reads every value of an answer as a number or as text, and it draws a service's own message as text. An answer
that does not have the expected form is reported as unreadable for that service and is not drawn in part. The same holds
for an answer about another chromosome than the one that was asked about.

### Broad's request for interactive use

Broad asks that its services be used interactively, at no more than several requests per user per minute. On this page
every request to an outside service follows one act of a person: a submit, a click on a link, a reload, or "Ask again".
One such act causes at most one request to each service. A person who looks variants up one at a time stays within
Broad's limit, so the page only has to add no requests of its own, and it adds none: it has no batch mode, it takes no
list and no file, and it repeats nothing by itself (§"What reaches third parties").

A page that looks a variant up when it is loaded could be turned into a batch by whatever opens it many times. Inside
Themis nothing does. The Candidates widget draws a link for each variant and fetches nothing for it, so a case with
twenty candidate variants causes no request until a curator clicks, and then one look-up for each click.

The requests come from the curator's own browser, so Broad sees each curator as the one user that they are. A relay
through a service of Themis would present every curator of a deployment as a single caller (§"Alternatives considered").

### One document carries the wider policy

The page needs a `connect-src` that lists seven sources outside Themis: Broad's three services, GeneBe's API, gnomAD's
API, myvariant.info, and Broad's bucket of tracks. The six services are listed by host. Each of Broad's three is listed
by its exact host, because the suffix that those hosts share belongs to every Cloud Run service of every Google
customer. The bucket is listed with its path on Google's storage host, because the bare host would admit every bucket
that anyone creates. One module of the web app holds the seven addresses. The page is handed its addresses from that
module, and the policy's sources are worked out from the same addresses, so a request that the page makes is a request
that the policy admits and the two cannot drift apart.

The obvious place for the seven sources is the one policy that every page is served with. It is one line. It would also
put seven outside sources into the policy of the Analysis page, where a participant's reads and clinical record are on
screen, and where `connect-src` exists to make sure that script has nowhere to send them (§Background). So the web tier
fills in the seven sources for a request to the look-up page's exact path and for no other request
([`proxy.ts`](../../apps/web/src/proxy.ts)). Only `connect-src` differs. A worker takes the policy that was delivered
with its own script, which stays the narrow one, and nothing on this page asks an outside host from a worker.

A policy for a path is not yet a policy for a page, because the browser attaches a policy to a *document*: one load of a
page. It reads the policy from the response that delivered the document and applies it until the document is unloaded.
The workbench is a Next.js app, and a click on one of its ordinary links does not load a document. The app's router
fetches the next page's content and swaps it in, the address changes, and the document stays, with the policy that it
was loaded with ([`workbench-navigation.md`](workbench-navigation.md)). Such a navigation goes wrong in both directions:

```
Into the look-up page, inside the app              Out of the look-up page, inside the app

1. John loads /                                    1. John loads /lookups/splice
   document A, connect-src: the workbench             document B, connect-src: the workbench
                                                      and the seven outside sources
2. he follows a link that the router handles       2. he follows a link that the router handles
   the address becomes /lookups/splice                the address becomes /analysis/a-1
   document A stays, and so does its policy           document B stays, and so does its policy
3. the page asks Broad's SpliceAI service          3. the reads view opens on a participant's genome
   the browser refuses the request                    under a policy that admits seven outside sources
   the page shows SpliceAI2 and, for every            nothing on the screen shows it
   outside service, a failure
```

The first direction fails where a curator sees it, and no data is at risk. The second is the dangerous one. Nothing
breaks, and the page that most needs the narrow policy runs without it until the tab is reloaded.

So every navigation into the page and out of it is a document load. That rests on the browser, on the framework and on a
rule in the workbench's own code, and each of the three is enforced in a different place.

The browser handles the back and forward buttons. A history entry belongs to the document that created it. The look-up
page was entered by a document load, so its entries belong to one document and every other page's entries to another.
When John goes back or forward from one to the other, the browser loads the target again, or restores it together with
the policy that it was delivered with. The app's router takes no part, because the browser tells a document only about
steps between that document's own entries. The look-ups of one visit are such steps. Each is a change of the fragment,
which stays in the document and on the page.

The framework decides which clicks stay inside a document. Next.js starts a navigation inside a document in two cases:
on a click on its own link component or a submit of its own form component, and when code calls its router or raises a
redirect. It listens for no other click, so the browser handles a plain anchor and loads a new document. This was read
in the source of the version that the workbench pins, so a change of that version means reading it again.

What remains is a rule that the workbench's own code has to keep, and neither the browser nor the framework keeps it.
The modules that the look-up page draws use none of the four: the framework's link component, its form component, its
router, a redirect. And no other module passes the look-up page's address to one of them. The page has two ways in and
one way out, and all three are plain anchors: the landing page's entry, the Candidates widget's link, which opens a new
tab, and the logo of the page's own app bar. The logo is why the page does not draw the app bar that every other page
shares, whose logo is the framework's link.

A test holds as much of that rule as source text can show:

- It walks the modules that the look-up page loads, with the layouts and the other files that the framework draws around
  a page. It fails if one of them imports the framework's link, form or navigation modules, writes the browser's history
  itself, or is the shared app bar.
- It finds every module that states the look-up page's address, by the names under which the address is exported and by
  the path written out, and fails if one of them imports the framework's link, form or navigation modules.

The test reads source and follows no value, so it does not prove the rule. It passes when a module hands the address as
a property to a component that wraps the framework's link. It also passes for a wrapper of the router that lives in a
package, for a call of the router through the global that the framework sets on the window, and for a redirect in the
framework's configuration. A change that adds a way to the page or away from it still needs a reader who knows the rule.
The tests of the policy check a different thing: which sources the header lists, and that only a request for the exact
path is served with them. They say nothing about the policy that a document on screen runs under.

The costs are a slower step into and out of the page, since each is a full page load, and a rule that a test holds in
part where a different structure would hold it by construction (§"Alternatives considered").

On the look-up page itself the wider policy is an accepted cost. If script that should not run did run on this page, it
could read what the curator may read and send it to one of the seven sources, where it would land in a third party's
request log. The page's defences are the ones that every page has: scripts are admitted by the per-request nonce alone,
which the wider policy does not change, and no third party's answer is set as markup (§"What reaches third parties").

One way to the wider policy remains for script on another page. Script that runs in any signed-in Themis page can open
the look-up page in a new window, after a click of the user's, and call `fetch` through that window. The two documents
have the same origin, so the browser allows the call and checks the request against the look-up document's policy. Such
a script can already read the data of the page that it runs in. What the look-up document adds is that the script could
send that data to the seven sources, none of which an attacker controls or can read. A separate origin for the look-up
page, or a document that is sandboxed into an origin of its own, would take that way away. Neither was chosen, because
the page calls Themis from its own origin for the SpliceAI2 scores, with the session of the signed-in user.

### Offline

The web app runs offline against its fixture backend, and this page does too. SpliceAI2 comes from a fixture adapter of
the web tier. It answers a handful of variants, which between them cover the three forms of a value, an answer for two
strands, a position with no gene and the reasons for no score. The values are invented, because the repository holds no
row of Illumina's scores.

The six outside services are replaced by routes of the web app itself, which exist only when the backend is the fixture
one. They replay recordings of the real services' answers for the example that Broad's own page offers, as a variant and
as a position. Each recording is the answer to one request, and a list beside the recordings states that request and the
date on which it was made. A route answers a request that one of its recordings answers, and no other. Recordings are
used because an answer written by hand would test the page against its author's idea of a service's format
([`../style/writing-tests.md`](../style/writing-tests.md)). The page is handed the replay routes as its addresses, and
the policy is worked out from them as always, so offline it lists no outside host and the browser asks none.

The score panels of the genome view need no file, since their data is the answers that the page already holds. Every
other track is a file in Broad's bucket, which an offline page does not reach. The view says that those tracks are
unavailable offline and offers the score panels alone.

### When an outside service changes or disappears

The page depends on services that Themis does not run, and nothing obliges Broad, GeneBe, gnomAD or myvariant.info to
keep them as they are. What each loss costs is bounded by the page's layout:

- If one of Broad's prediction services stops answering, its table's place says so and offers to ask again, and the rest
  of the area is drawn. SpliceAI2 does not depend on any outside host.
- If a source of the other scores stops answering, the table of other scores shows what the remaining sources hold and
  says which source gave no answer and which methods it could have held.
- If a service changes the form of its answers, the page reports that service's answer as unreadable until the page is
  changed. It does not draw the part that it could still read.
- If GeneBe stops answering, a variant written as coordinates still works. An HGVS name can no longer be translated, and
  the transcripts are drawn without the line that says what the variant does to them.
- If Broad's bucket of tracks goes away, the genome view can still draw its score panels, which need no file, and none
  of the other tracks.

No agent run is affected by any of these, because no service of Themis calls an outside host for a splice prediction.

A deployment that needs SpliceAI 1 and Pangolin to outlive Broad's hosting can run them itself. Broad publishes the two
prediction services as container images and the score look-up service's source in the site's repository, and a copy
answers the same requests as Broad's. Hosting one changes an address in the module that holds the seven, and the design
of this page stays as it is.

## Alternatives considered

### Broad's page served under Themis's address

Broad's page is one static file. Copying it into the workbench, or running a fork of the site behind the workbench's
address, would give curators the page they know with no porting, and SpliceAI2 could be added to it.

It lost on what else the file does. Broad's page loads script from hosts other than its own, such as its analytics
script, and it brings its own build of the genome browser library. Served from Themis's address, every one of those
scripts runs as a page of Themis, and the policy of that page has to admit each script host and each host that the page
fetches from. Suppose one of the script hosts is compromised one day. Its script now runs in a document at the
workbench's address, where the browser attaches John's sign-in to every request. It can ask the web tier for the
families of each of John's Projects and for their clinical records, as the family page does, and pass the answers on in
a request to any host that the policy admits. The port takes from Broad's page its layout, its requests and one track
class, all of which are read and written as the workbench's own code.

### Broad's page in a frame

A frame keeps Broad's page on Broad's address, so the browser's separation of origins keeps its scripts away from the
curator's sign-in, and nothing is ported.

It lost because the page exists to show SpliceAI2 beside the other predictors. A frame cannot share one genome view with
a SpliceAI2 panel, and the curator would see Themis's styling around a page in Broad's. The framed page would also make
every request that Broad's page makes, to Ensembl, VariantValidator, UCSC and its analytics among others, from the
curator's browser, where the port asks seven sources.

### A relay through the web tier

The web tier could fetch the outside services' answers and hand them to the browser, as it does for everything else that
a page shows. No page would then need a wider policy, the rule about navigation would disappear, and no third party
would see a curator's network address.

It lost on Broad's terms and on where the dependency would sit. Broad states its limit for each user, and a relay turns
every curator of a deployment into one caller, for whom Themis would then have to pace requests to a service that it
does not run. And the relay would put the dependency on Broad back into a service of Themis. With the browser fetching,
Themis's services have no outbound call for a splice prediction, and the web tier, which holds grants on participant
data, gains no outside destination.

### A root layout of its own for the look-up pages

Next.js loads a new document whenever a navigation crosses from one root layout to another. If the look-up pages had a
root layout of their own, the framework itself would turn every step into and out of them into a document load,
whichever component made the link. The rule that the workbench's own code has to keep (§"One document carries the wider
policy") would then hold by construction, and its test would not be needed.

It lost on what it asks of every other page. An app has several root layouts only when it has no layout above them, so
every existing page would move under a second root layout that repeats the first: the document's frame, the fonts and
the providers. The policy would still be filled in for a path by the web tier, so the split would add a second place
that has to agree with the first about which pages are look-up pages.

### A look-up only on a click on the page

The page could fill the box from a link's fragment and wait for the curator to press "Look up". Opening a link would
then send nothing to a third party, and every request would follow a click on the page itself.

It lost because the address would stop stating what is on screen. A bookmark, a reload and a colleague's link would each
open an empty page with a filled box, and the Candidates widget's link, whose whole purpose is the comparison for that
variant, would need a second click to show it. The click on the link is already a person's act, and what it sends is the
one variant that the link was drawn for.
