# Design: reference data

**Related:** [`evidence-interfaces.md`](evidence-interfaces.md) (the variant and transcript interfaces this data serves,
and the VariantValidator route they take today); [`sandbox-worker.md`](sandbox-worker.md) (what the agent's guest can
and cannot reach); [`variant-extraction.md`](variant-extraction.md) (the literature pipeline's checks, the first
reader); [`transcript-map-widget.md`](transcript-map-widget.md) (the widget the evidence service's reader first serves);
[hgvs-weaver-data's design docs](https://github.com/populationgenomics/weaver-data-provider/tree/main/docs/design) (the
store's format, its builder and its reader); [`../PRODUCT.md`](../PRODUCT.md) (§6 composable deterministic tools, §9 the
execution boundary); terms in [`../../GLOSSARY.md`](../../GLOSSARY.md).

## Overview

A variant reaches Themis as a name — `NM_000059.4:c.7397T>C`, a gene symbol and a bare `c.` change, a protein change, a
chromosome position. Turning a name into one allele means validating it against the sequence it names, placing it on the
genome, and predicting what it does to the protein. In the evidence interfaces every such name is still a request to
VariantValidator, a public web service. That costs a service hop and an upstream request per name, the wrong shape for a
literature sweep that yields thousands of names a run. And its answers move with VariantValidator's deploys, so a
resolution Themis cites cannot be reproduced from data Themis can name. This doc decides how Themis resolves names
against reference data it holds instead.

The engine is weaver, Themis's own HGVS library, and an engine is exactly as correct as what it is told about each
transcript. So the data it reads is the publisher's own transcript records and alignments rather than anything derived
from the genome. The package that builds and reads that data,
[hgvs-weaver-data](https://github.com/populationgenomics/weaver-data-provider), is published beside weaver rather than
kept in Themis, so weaver's other users read the same data through the same provider. What is left to Themis is which
pinned publisher files a build reads, where its outputs land, and how readers reach them.

Readers open the data in their own process, so resolving a name touches no service. The analysis agent cannot: its
sandbox reaches no bucket. It asks the evidence service instead, which holds the data open and answers two RPCs,
`Variant.Locate` ([`variant.proto`](../../schema/proto/themis/rpc/variant.proto)) and
`Transcript.GetStructureFromRelease` ([`transcript.proto`](../../schema/proto/themis/rpc/transcript.proto)); one
`Locate` call places many names. The RPCs that call VariantValidator today keep calling it. Moving them onto the release
waits for a replay showing the move changes nothing the classifier relies on.

The same bucket carries two reference sets that have nothing to do with names. Illumina's precomputed SpliceAI2 scores
are cut into a table that the evidence service and every session read, and the SpliceAI2 model's weights go into the
model service's image. Neither can come through the mirror, because the mirror cannot read where they are published. The
table is cut beside the raw files, outside Themis, and a person copies the result in. The weights are placed by a person
as well. This doc decides what Themis checks and records in each case, so that the result can be trusted as a mirrored
object can.

## Background

### Why the data has to be local

The evidence interfaces resolve a variant by sending its HGVS to VariantValidator, a public web service
([`evidence-interfaces.md`](evidence-interfaces.md) §"Goal: place the variant"). The agent reaches it too: code in the
sandbox calls `Variant.Normalize` through the hatch, and the evidence service asks VariantValidator. So nothing is
unreachable today. What is wrong is the cost per name and what the answer rests on.

- **Every name is a hatch call, a service hop and an upstream request.** A literature sweep yields thousands of
  candidate names per run, each needing validation and a key to look up in gnomAD. A service answering one variant per
  request is the wrong shape for that volume.
- **The answer moves with someone else's deploys.** A resolution Themis cites as evidence should be reproducible from
  data Themis can name; one fetched from a live service is not.

With the data local, weaver resolves inside any process that opens a store, with no upstream request per name. The
agent's code reaches it through the evidence service (§"Who reads it"), where one call places many names, so it pays one
hatch call for a figure's worth of variants rather than one per name.

### What the data has to be

weaver (`hgvs-weaver`) parses a name, checks the reference base it states, projects between `c.`, `g.` and `p.`, and
normalises. It knows nothing about transcripts itself. It asks a data provider for each transcript's model, for slices
of sequence, and for the crosswalk between gene symbols and accessions, so everything weaver concludes follows from what
the provider says.

The obvious provider splices the genome at the annotation's exons. But a transcript record is a sequence the publisher
maintains in its own right, under a versioned accession such as RefSeq's `NM_000546.6` or Ensembl's `ENST00000269305.9`,
and an annotation release places it on a genome assembly such as GRCh38. Its version moves whenever its sequence
changes, and a paper cites whichever version was current when it was written. The record and the spliced genome differ
for 2.7% of RefSeq records, fifteen MANE Selects among them (MANE is NCBI's and EMBL-EBI's choice of one representative
transcript per gene). Names in the literature also ask more of the data than a single transcript lookup: half of them
name no transcript at all and need a gene's whole inventory, one in five cites a transcript version the current release
has replaced, and over half state no genome build. hgvs-weaver-data's docs make that case from measurements and decide
the layout that follows from it: the publisher's sequences and placements rather than derived ones, the gene as the unit
of storage, files whose indexes are read into memory once, releases stacked as shards, a store on one assembly only
([`store.md`](https://github.com/populationgenomics/weaver-data-provider/blob/main/docs/design/store.md),
[`placements.md`](https://github.com/populationgenomics/weaver-data-provider/blob/main/docs/design/placements.md)). The
package supplies a store of gene bundles per assembly, a genome of that assembly's sequences, and the provider over
both.

## Non-goals

- **A reference-data format of Themis's own.** The format serves weaver's protocols and is versioned with the package.
  Themis consumes it; a change to it is a change to the package.
- **Aligning anything, or choosing HGVS semantics.** Placements are the publisher's, and how a variant normalises or
  what a projection states is weaver's decision. This doc decides what weaver is given.
- **Patient data.** Everything here is public reference data.
- **Resolving identifiers that name no sequence.** An rsID names a variant somebody observed, and resolving one means
  carrying dbSNP — about 15 GB even stripped to an identifier-to-allele table — for 0.5% of the names a sweep produces.
  A caller holding an rsID is asked for HGVS instead. If that becomes untenable, the cheap subset is the rsIDs attached
  to ClinVar records, which ride in a file the evidence interfaces already read.

## Design

```mermaid
flowchart LR
  subgraph pub ["Publishers"]
    up["RefSeq, Ensembl,<br/>HGNC, MANE"]
  end
  subgraph mir ["The mirror — pinned, byte-for-byte"]
    obj[("reference/…")]
  end
  subgraph drv ["Build pass"]
    bld["weaver-data-build<br/>(hgvs-weaver-data)"]
  end
  subgraph art ["Artefacts, per assembly"]
    st[("store")]
    gn[("genome")]
  end
  subgraph rd ["Readers, in process"]
    prov["weaver provider"]
    tx["transcript interface adapter"]
  end
  up --> obj --> bld
  bld --> st
  bld --> gn
  st --> prov
  gn --> prov
  st --> tx
```

### Resolution runs on hgvs-weaver-data

The store, its builder and its reader live in hgvs-weaver-data, beside weaver, rather than in Themis. Almost everything
about the format follows from what weaver needs: the store exists to back weaver's `DataProvider`, `TranscriptSearch`
and `Refget` protocols, and its field shapes follow weaver's transcript model. The argument for the record over the
spliced genome is about what any HGVS engine needs, not about Themis. Keeping it there means weaver's other users get a
provider that follows the published alignment instead of the match-only one weaver shipped with, there is one provider
rather than two that drift, and the replay and benchmarks that validate the data run next to the engine.

What that leaves Themis is narrow, and is the rest of this doc: which inputs a build reads, where its outputs live, how
readers reach them, and the adapters that put weaver behind Themis's interfaces.

### A store is built from the mirror

The mirror is Themis's copy of the upstream reference objects: each one a raw publisher file pinned in
[`resources/reference.toml`](../../resources/reference.toml), copied unchanged, with its digest recorded beside it. The
build pass reads nothing else. It runs the package's builder over a local copy of those files: one shard per annotation
release, an index over the shards, and a genome per assembly
([`tools/resources/build.py`](../../tools/resources/build.py)). The package reads only the files it is given, so what a
store was built from is what the mirror pins, and the store's own manifest records each input's digest beside the shard
it produced.

One input is not a file a publisher publishes. A replaced or suppressed RefSeq version's status, and what replaced it,
is stated only by Entrez, which the package's builder asks version by version. Entrez is a live answer, so it cannot be
pinned by URL. Instead it is fetched once per historical release, over the mirrored records, and kept as a dated object
with a digest beside the mirror ([`tools/resources/status.py`](../../tools/resources/status.py)). From then on a build
reads that object, so a store names in its provenance exactly the table it was built with.

Two reference sets in the bucket do not come this way. The SpliceAI2 score table is built outside Themis, from files
that the mirror does not hold, and copied in ([below](#the-spliceai2-score-table-is-built-outside-themis)). The
SpliceAI2 model's weights are pinned in the manifest, and the mirror verifies them without fetching them
([below](#the-models-weights-are-placed-by-hand)).

What the builders read, per publisher and assembly:

- **RefSeq**: the genome, the annotation, the transcript and protein sets, the curated and model alignment BAMs, the
  transcripts' GenBank records (for the CDS each record states), and the historical set of replaced and suppressed
  versions.
- **Ensembl**: the whole-assembly annotation and its GTF (for which CDS ends Ensembl marks incomplete), the transcript
  and protein sets, and NCBI's alignments for the MANE partners.
- **Both**: HGNC's complete set of gene symbols, withdrawn and alias ones included, and the MANE summary, and the NCBI
  genome, whose sequences both publishers' placements are stored against.

Ensembl needs both of its annotations. The primary-assembly annotation, which the variant annotation pipeline reads,
leaves out the patches and alternate loci a store places transcripts on, so the store is built from the whole-assembly
one.

### Where artefacts live

The outputs sit in the resources bucket beside the mirror. Each is named for the mirror entry it is built from — the
entry's `<source>/<version>`, one publisher's release on one assembly — and then a build id: the digest of every input
the build read.

- **A store holds one publisher on one assembly**, and takes the prefix of the entry its current release comes from. A
  RefSeq store and an Ensembl store on GRCh38 are two stores, so each publisher's answers stay separable and a reader
  opens only the one it needs. Shards stacked under the current release — NCBI's historical set under a RefSeq release —
  are inputs of that build and live in its prefix; the store's manifest names each with its release.
- **A genome is one per assembly**, cut from the NCBI entry's genome, because both publishers' placements are stored
  against NCBI's sequence accessions. A reader pairs either publisher's store with it; Ensembl has no genome prefix of
  its own.

[`tools/resources/build.py`](../../tools/resources/build.py) builds each prefix, and its module docstring gives the
layout. A reader pins the builds that it opens, as the literature pipeline does in
[`themis/litcache/variant_reference.py`](../../themis/litcache/variant_reference.py).

Keying the prefix on its inputs makes a bump additive: change any input, a crosswalk table included, and the new
artefact lands beside the one it supersedes. A reader pinned to a prefix keeps reading exactly what it was pinned to,
and no build deletes anything. Completion needs no marker of Themis's: a store's manifest and a genome's catalogue are
each written last, and a reader refuses a prefix without one.

### The SpliceAI2 score table is built outside Themis

Illumina publishes precomputed SpliceAI2 scores for GRCh38 as text files: one file of single-base substitutions for each
of 24 chromosomes, one file of insertions and deletions for each of 23, and a table of the 20,083 gene intervals that
the substitutions were scored in. Together they are 348 GB. The evidence service answers `Splice.PredictSpliceAi2` from
them where it can
([`evidence-interfaces.md`](evidence-interfaces.md#goal-does-the-variant-disrupt-splicing-and-what-does-the-product-become)),
and every session's agent queries them as tables
([`family-data.md`](family-data.md#reference-data-is-served-to-every-session)).

The obvious route is the one every other artefact takes: pin the files in the manifest, let the mirror copy them, and
let the build pass cut a table from the copy. It breaks on where the files are and on their size. A site keeps such
files with its other shared reference data. CPG holds them in the bucket of its common dataset, outside Themis's
projects, and the build job's account cannot read that bucket. The design adds no permission across projects for a build
that runs once per release of the scores. And the mirror would copy 348 GB into every environment so that its readers
could use a small part: both readers want the strongest sites of a variant's effects, and fewer than two in a hundred
substitution rows have an effect of 0.05 or more.

So the table is cut where the files are, and Themis copies the result. The recipe that filters the raw files is not
Themis's code. At CPG it is a script in the shared `references` repository, started with CPG's analysis runner. It runs
beside the raw files, under an identity that may read them, and it writes the table and a manifest of it into the common
dataset's bucket. It is there because the compute then runs next to 348 GB of input, and no copy of that input has to
travel to a laptop or into Themis. The filtered table is also useful to other projects at CPG, which can read it from
the common dataset without knowing Themis.

Themis's part is a small tool that a person runs with their own credentials, once for each environment. It checks the
finished table in the common dataset's bucket, a few gigabytes, and then copies it into the environment's resources
bucket. The raw files never enter Themis, and the build job still reads nothing outside its own project.

```
reference-spliceai2-scores/illumina/<release>_<assembly>/<build id>/
  provenance.json       written first: the folder the table was copied from, and its manifest as it was then
  snv/chr1.parquet …    substitutions of one base, a file per chromosome, sorted by position
  indel/chr1.parquet …  insertions and deletions, a file per chromosome that has any
  genes.parquet         Illumina's gene intervals, each with the gene's HGNC symbol and id
  manifest.json         written last: what the table holds and what it was made from
```

The table and its manifest are a contract between the recipe and Themis's readers, and one module of Themis states it:
the files, the columns and their types, what a row means, and the fields of the manifest. The manifest is the recipe's
account of the table. It states the release, the assembly, the cut and the gene set, each of Illumina's files that the
table was made from, the number of the recipe that made it, and for each file of the table its rows, its size and its
checksum. The recipe also joins each interval's Ensembl gene id to an HGNC file, so that a reader can name a gene by
symbol and HGNC id without a second lookup, and the manifest names that file and its release.

The arrangement has costs that no other artefact has. The mirror does not hold the input bytes, so nobody can rebuild
the table from Themis's own storage. And the recipe is not under Themis's tests, so a fault in it would not fail
Themis's CI. The copy makes up for the missing tests as far as a copy can. It downloads every file once and holds the
table to the contract:

- the manifest is one of this release, assembly, cut and gene set, and each file has the size, the checksum and the row
  count that the manifest states for it;
- each file has the contract's columns and types;
- the rows of a score file are in the order of position, no variant is on a strand twice, and each group of rows states
  the range of positions it holds, which is how both readers find a variant;
- the rows follow the cut: no site carries a delta score below 0.05, a site's four fields are empty together, and no
  substitution row has all four effects empty;
- an effect's sites are in order: its delta scores do not increase from the first site to the third, and an empty site
  is followed only by empty ones;
- the gene interval table has its rows, each interval once, and as many genes without an HGNC name as the manifest
  states;
- no file carries a bloom filter.

The last check guards the session's reads. A Parquet writer can add a bloom filter to a column, which is a block of data
for each group of rows that says whether a value can occur there. An engine that filters on the alleles would fetch that
block from every group of rows of a file before it reads any row, where the range of positions alone picks out one
group. Through the file channel that is one request for each group. So the recipe writes the files without bloom
filters, and the copy tool does not take a table that has them.

Every check runs before anything is written, so a table that fails one leaves nothing in Themis. What the copy cannot
check is a row that is absent. Whether a substitution that has no row really scored below 0.05 can only be decided
against the raw files, which Themis does not read. That part rests on the recipe and on its review in the repository
that holds it.

The copy states its source, and its prefix follows from its content. The tool records the folder it copied from and that
folder's manifest as storage identified it then, and writes that record first, so a copy that stops halfway still says
what it was a copy of. The build id at the end of the prefix is the first 16 hexadecimal digits of the SHA-256 of the
manifest's bytes. The manifest states the checksum of every file, so the id stands for the whole table. A copy of the
same table into dev and into prod therefore lands under the same prefix, and one pinned build id in the code serves both
environments. A new release of the scores, or a change to the recipe, produces another manifest and so another prefix
beside the old one.

The prefix has the shape of the other artefacts' prefixes: a source, a version that names the release and the assembly,
and a build id, although no mirror entry stands behind the first two. The rest follows the rules of
[Where artefacts live](#where-artefacts-live). Every object is written on the condition that its name is free, and an
object that is already there is kept only if it holds the bytes that were checked. A copy that stopped is therefore
continued by running the tool again, and a reader does not open a prefix that lacks its manifest. The files are Parquet
sorted by position because both readers look a variant up by its position. The evidence service reads the one small
group of rows that can hold the position, and a session's DuckDB does the same through the file channel.

#### Rows, empty effects and missing rows

For each of the four effects, Illumina's file ranks the positions by how far the variant moves their score and keeps the
three strongest, which this doc calls the effect's sites. A row of the table keeps all three, in Illumina's columns
under Illumina's names: twelve columns for an effect, which are the delta score, the reference score, the alternate
score and the distance of each site. Why three sites are enough is argued with the answer's shape
([`evidence-interfaces.md`](evidence-interfaces.md#up-to-three-sites-for-an-effect)).

The cut is Illumina's own rule for its filtered release: a site whose delta score is below 0.05 is dropped, together
with its distance and its reference and alternate scores. An effect's sites are ranked by their delta scores, so a site
that the cut empties is followed only by empty ones. A reader that looks a variant up then finds one of the following.

| What the table holds for a variant                | What it means                                                                                                |
| ------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| A row, with one to three sites for an effect      | Illumina's delta score for each site, 0.05 or more, with its distance and its reference and alternate scores |
| A row, with the effect empty                      | Illumina scored the variant, and every site of this effect is below 0.05                                     |
| No row, for a substitution inside a gene interval | Illumina scored the variant, and all four effects are below 0.05                                             |
| No row, for any other variant                     | Illumina did not score the variant                                                                           |

The two kinds of file are cut differently because of the last two lines. Illumina's substitutions are complete: inside
each gene interval, every position has a row for each of the three other bases, on the gene's strand. A missing
substitution there can only be one that the cut removed, so the table keeps a substitution's row only if at least one of
its effects reaches 0.05. Illumina's insertions and deletions are a chosen set, those observed in human populations, and
not every possible one. A missing row would be ambiguous there, so the table keeps every insertion and deletion row,
including the rows whose four effects are all empty.

```
genes.parquet        chr7  4,990,000 to 5,060,000  +  (one interval)        invented values throughout

                                              donor loss, delta score of site      acceptor gain
snv/chr7.parquet     pos      ref alt strand  first   second  third                first    …
                     5000100  G   A   +       0.62    0.07    (empty)              (empty)
                     no row for 5000100 G>C   → scored, all four effects below 0.05

indel/chr7.parquet   5000100  GTT G   +       (empty) (empty) (empty)              (empty)  → scored, all four below 0.05
                     no row for 5000100 GTTA>G                                              → not scored by Illumina
```

The third line of the table is why the gene intervals ship beside the scores. Without them, a reader that finds no row
for a substitution could not tell a score below 0.05 from a position that Illumina never scored. The table stores no
summary score, because it is the largest delta score of the four effects' first sites.

The cost of the cut is everything under it. A reader cannot get a delta score of 0.03 for a substitution from the table,
nor a fourth site of an effect. Neither is available elsewhere in Themis, because `Splice.PredictSpliceAi2` computes a
score only for a variant that the table lacks.

An environment's bucket has to hold the table before the code that reads it runs there. The evidence service does not
start without it, and neither does any session's execution ([`sandbox-worker.md`](sandbox-worker.md#reference-data)).

### The model's weights are placed by hand

The SpliceAI2 model service's image carries the model's two checkpoint files
([`deployment.md`](deployment.md#one-image-carries-model-weights)). Illumina publishes them in a repository that hands a
file only to a signed-in account, and the mirror has no such account, so it cannot fetch them.

A person can download them and put them in the bucket. Left at that, nothing would say which bytes the bucket holds, and
the image would be built from files that no manifest names. So the manifest has an entry kind for an object that a
person places. Such an entry is a set of files of one release. It states no address to fetch from. It states the
publisher's repository and the revision of it, and for each file its path there and the SHA-256 that the publisher lists
for it, which say what to place and what the bytes have to be. For an entry of this kind the mirror does the part of its
work that needs no fetch. It checks that the object is in the bucket, computes its digest, compares the digest with the
pin, and writes the provenance record beside the object. A missing object fails the run, and so does an object with
other bytes, exactly as for an entry that the mirror fetched.

The deploy reads the same pin when it copies the two files into the image build, so the weights in a running image are
the bytes that the manifest names. The cost is a manual step for each environment and for each new release of the model.

### Who reads it

**The HGVS engine, in process.** A reader opens one assembly's store and genome and hands weaver the package's provider.
Every answer comes from in-memory tables plus at most one bundle read or one genome read, so resolving a name touches no
service. A reader serving both builds, or both publishers, holds one provider per store, and carrying an allele between
builds is a deliberate liftover, never something the data does.

The literature pipeline's variant steps were the first reader. They check every variant name an extraction produces
against all three stores: RefSeq and Ensembl on GRCh38, and RefSeq on GRCh37
([`variant-extraction.md`](variant-extraction.md) §"What the checks read").

**The evidence service, for the agent.** The analysis agent's code runs in a sandbox whose guest has no network and
holds no credential, and the worker holds no bucket credential ([`sandbox-worker.md`](sandbox-worker.md)). So a reader
inside the guest cannot open a bucket prefix. Getting the files onto the guest's filesystem would mean either building
about a gigabyte per assembly into every image, or keeping a host-side copy current beside every worker for a read-only
bind. Neither is needed for what the agent asks of the data, which is a handful of transcripts and variants per
analysis. The evidence service already reads the resources bucket, so it holds the RefSeq store and the genome for
GRCh38 open and answers two RPCs from them. It checks at its start that both are whole in the bucket, and it opens the
store, which loads the store's tables, on the first call that reads the store
([`evidence-interfaces.md`](evidence-interfaces.md#reference-data-is-checked-at-start-and-loaded-by-the-first-call-that-needs-it)).

- **`Transcript.GetStructureFromRelease`** answers the question `Transcript.GetStructure` answers, the exon table in
  genomic, `n.` and `c.` coordinates, in the same response shape, but reads it from the release. Its answer for a given
  release never changes, and it also answers transcript versions the release has replaced, which a paper often cites.
- **`Variant.Locate`** places many variant names on one target transcript at once. Each name arrives as HGVS carrying
  its own reference accession, or as a GA4GH VRS allele. weaver parses it, checks the reference bases it states, and
  projects it onto the target through the genome. Ensembl VEP then states its consequence on the target. VEP is a live
  service with its own release and annotates only current transcript versions, so the target must be current, and the
  reply's provenance names the VEP release beside the reference release. Where VEP's release still annotates an older
  version of the target whose coding sequence and its placement are the same, `Locate` takes that version's consequences
  for variants between the first and last coding base, and names it
  ([`transcript-map-widget.md`](transcript-map-widget.md) §"Colour comes from the consequence on the transcript"). The
  reply gives each name numeric coordinates (a genomic span and, inside the CDS, a residue span) or the reason it could
  not be placed.

Take a paper that cites `NM_000546.5:c.524G>A`, on a TP53 version the current release has replaced, and a figure drawn
on the MANE Select `NM_000546.6`. The agent asks `Locate` to place that name on `NM_000546.6`. weaver finds the old
version in the historical shard, projects the change to the genome and back onto the target, and the reply carries the
genomic position, residue 175, the description on the target, and VEP's `missense_variant`. The positions are on the
exon table `GetStructureFromRelease` returns for the same target, because both RPCs read the same store.

`Locate` returns numbers so that its callers never read a position back out of HGVS text. Variant nomenclature is
weaver's to interpret. Code of Themis's own that takes a description apart, even to pick out one number, is a second
parser, and it would be wrong exactly where weaver has done the work: intronic offsets, UTR positions and normalised
indels. Nor does `Locate` guess which sequence a bare description such as `c.524G>A` or `R175H` was written against.
That is a reading of the source, and the caller states it.

**Two structure RPCs, until the switch.** `GetStructure` keeps calling VariantValidator. It also feeds
`AssessExonRelevance`, the ClinVar coding-span search and the splice-outcome prediction, all through one shared fetch,
so moving it moves all four. Their answers reach the live classifier, so a move has to be shown to change nothing the
classifier relies on before it happens. Until then the agent sees two RPCs for the exon table. Their descriptions state
what each rests on, a live VariantValidator call or a pinned release, and leave the choice to the agent. The cost is
that two answers about one transcript can disagree. A caller that pairs an exon table with positions takes both from the
release.

### Moving the VariantValidator calls onto the release

The switch covers only what VariantValidator answers today. The ClinGen Allele Registry, which supplies the canonical
allele and its crosswalk, and VEP, which supplies consequence, stay as they are. What VariantValidator answers falls in
two groups.

- **The exon table**, for the four RPCs above: exon numbers, `n.` and genomic spans, alignment cigars, the CDS bounds,
  the MANE flags, the strand and the chromosome. A bundle holds each of these. The `c.` spans, the per-exon skip frame
  and the located position are already computed by Themis from those fields, so they move unchanged.
- **The transcript projections in `Variant.Normalize`**: the `c.` and `p.` descriptions on each MANE transcript, and the
  VCF locus on each build, which `Normalize` falls back to for the gnomAD identifiers when the Allele Registry has none.
  weaver projects and predicts both, and states a VCF locus through SPDI. Serving GRCh37 needs the GRCh37 store opened
  beside the GRCh38 one.

weaver and VariantValidator are known to differ in one place. VariantValidator shifts an indel 3' across an exon/intron
border when HGVS's 3' rule says it should, and weaver does not yet
([hgvs-weaver#87](https://github.com/populationgenomics/hgvs-weaver/issues/87)). A deletion at the last base of an exon
can therefore be described as exonic by one and intronic by the other. weaver also lacks 5' UTR protein predictions
(`p.(Met1extN)`, [#88](https://github.com/populationgenomics/hgvs-weaver/issues/88)) and alleles in cis
([#127](https://github.com/populationgenomics/hgvs-weaver/issues/127)).

The switch is decided by a replay. Every transcript and variant the four structure RPCs and `Normalize` answered in past
runs is asked of both sources, and each difference is explained and classified: a known difference between a RefSeq
record and the genome, a known weaver gap, a VariantValidator error, or a change of release. The switch happens when no
difference is left unexplained. That is a higher bar than an agreement rate, which could hide a whole class of
difference behind a good percentage, and a lower one than zero differences, which the record-versus-genome cases alone
rule out. After the switch one adapter answers each question, and the release-backed RPC and its VariantValidator twin
are merged, retiring one name.

## Alternatives considered

- **Keep the store, builder and reader in Themis.** Themis was the first consumer, and holding the format here would let
  it change with Themis's needs alone. Rejected: the format's shape is weaver's transcript model, its correctness
  argument applies to any HGVS engine, and a Themis-only provider would leave weaver's own users on the match-only
  provider it shipped with — two providers that drift. A format change now crosses a package release, which Themis takes
  like any other dependency bump.
- **Build from the publishers directly** rather than from the mirror. Simpler by one step. Rejected because the mirror
  is what pins bytes: a build read from a publisher's moving directory could not say what it was made from, and could
  not be repeated.
- Mirror Illumina's score files as they are, and read them through an index. Nothing would be transformed, and every
  score would stay available, including those under 0.05. It lost on what it stores and on who can read it: 348 GB in
  every environment against a table of a few gigabytes, a source bucket that the mirror's account cannot read, and text
  files that a session cannot query as tables.
- Grant the build job read access to the shared bucket that holds Illumina's files. The table would then be built like
  every other artefact, by Themis's own tested code and with no person in the path. It lost because the grant would tie
  each environment's project to a bucket of another project for a build that runs once per release of the scores, and
  the job would still pull 348 GB across projects.
- Run the filter as a tool of Themis's on a person's machine, streaming the raw files from the shared bucket. The recipe
  would be under Themis's tests, and the table's provenance would name the raw files directly. It lost because 348 GB
  would travel to a laptop over hours for each run, where a job beside the data reads them in place, and because the
  table would then exist only in Themis, although other projects at CPG can use it.
- **Keep VariantValidator as the engine.** The status quo, and kept as one adapter for comparison. Rejected as the
  design for the reasons in Background: a hatch call, a hop and an upstream request per name, and answers that move with
  someone else's deploys.

## Open questions

- Where in the common dataset's bucket the recipe writes the SpliceAI2 score table is not settled. The copy tool takes
  the location as an input, and nothing else in this design depends on it.

- **What resolution policy weaver runs under when a name leaves something unstated.** The package returns every
  transcript of a gene and every record holding a key. `Locate` sidesteps the question by requiring each name to carry
  its accession and the caller to name a target. A reader resolving names as the literature prints them still has to
  decide which build to try when a name states none (over half of them), which transcript to try first for a bare `c.`
  change, and whether to fall back from a cited version the store lacks to one it holds.

- **What the release-backed RPCs answer under an evaluation's data cutoff.** An evaluation session will carry a date
  that every evidence RPC applies, computational tools included ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md)
  §"Masking is the first use"); no service applies it yet. Both RPCs answer from one pinned release, RS_2025_08, which
  postdates most cutoffs. A store is keyed by its inputs, so a store of an earlier release can be built and opened
  beside it, and the RPCs would answer from the newest one at or before the cutoff; a transcript version released later
  would then be absent. `Locate`'s consequences are harder: Ensembl's public VEP serves its current release only, so
  they cannot honour a cutoff until VEP runs at a pinned release of Themis's own.
