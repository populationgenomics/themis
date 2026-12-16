# Design: family data

**Related:** [`access-control.md`](access-control.md) (the registry's families, participants and samples; an Analysis's
data scope; the grants this path rests on); [`analysis-scenarios.md`](analysis-scenarios.md) (the case-analysis kickoff,
which names one family); [`sandbox-worker.md`](sandbox-worker.md) (the guest, its exits, and a launch per tool call);
[`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) (what a resolved session carries, and what an rpc the agent calls
has to assert); [`rpc-authorization.md`](rpc-authorization.md) (the callers an rpc admits); [`services.md`](services.md)
(the pattern every data-plane service follows); [`tool-surface.md`](tool-surface.md) (the policy that every capability
of the agent is measured against); [`security.md`](security.md) (the test for an exfiltration channel);
[`infrastructure.md`](infrastructure.md) (the conditions under which prod holds real data).

## Overview

An agent that diagnoses a rare-disease case needs two things about the family. It needs to know who the members are,
with their relationships and phenotypes, and it needs to read the family's sequencing data. The site's sample registry
holds both. The family and its members are records in the registry, and the data is files in the dataset's storage that
the registry points to. This doc decides how both reach the agent.

The agent starts from the family, because a case is a family ([`../../GLOSSARY.md`](../../GLOSSARY.md)) and the kickoff
of a case analysis names one. It calls one rpc, `DescribeFamily`. The answer says who the members are, which samples
each has, and which files exist for the family, with the name under which the agent's sandbox reads each file.

Files are offered in units called file sets. A file set is the group of files that a pipeline registered together: a
CRAM and its index, a family's structural-variant calls, or a family's annotation tables. It has a kind from a closed
list, the registry's id for it, and the samples it was made from. A family's file sets are the ones made only from that
family's samples. A file's name in the guest has the form of a path. A family is one directory of those paths, and where
a file set sits in it follows from its kind alone.

One service, the sample metadata service, reads the registry. It answers `DescribeFamily` for the agent, and it tells
the sandbox worker which files a session may read and where they lie in storage. Both answers have to stay inside the
session's Project and its data scope, and with one reader that check exists once.

What a guest can read is a function of its session, fixed when the execution starts, and the agent never changes it. The
worker learns the session's data scope, which is a list of families, from the auth service when an execution starts. It
then writes down every file of every file set of the scope's families in a file map: the file's name in the guest, the
object that holds it in storage, and the version of that object at that moment. The map holds single files and never a
directory, because a directory in a dataset's storage can hold files that the agent must not see, and the worker checks
each file against storage first. The scope decides which families' files the map holds, and nothing else about the map.
Every session's map also holds the deployment's reference data, such as the genome that a CRAM is decoded against. That
data belongs to no family and no Project, so a session whose scope lists no family still reads it, while it reads no
family's file.

The guest has no credential and no network that leads anywhere, so it cannot fetch a file itself. The obvious way round
is to put the files into the guest's file system, from a mount of the storage. On the platform that Themis runs on, a
mount that fetches exactly what a tool asks for does so in requests of 128 kB, which makes a long forward read slow, and
the setting that would enlarge them cannot be changed there. So the files stay out of the guest's file system. The guest
reads them by HTTP range requests, the way an SQL engine and the genomics tools already read a file that lies on a
server, and the requests go to a channel that the worker serves. A request names a file of the map and a range of bytes.
The channel's server looks the name up, reads that range of the object with the sandbox account's token, and sends the
bytes back. Nothing in a request names storage, and a name outside the map does not exist. The server parses what
model-written code sends, so the worker runs it in a process of its own, which holds the map and that token and neither
the session token nor the credential that model requests carry.

`DescribeFamily` and the files are two capabilities of the agent. Every capability is measured against the tool policy
([`tool-surface.md`](tool-surface.md)), and each of these joins a class that the policy already admits: the rpc joins
participant metadata, and the files join participant files. The channel is also measured against the test for an
exfiltration channel ([`security.md`](security.md)), which it passes because a request reads a file by name and cannot
name a destination.

The design has costs. The map holds every file of the family whether or not the agent opens it, because the worker
cannot know in advance which ones the agent will need. One faulty registration stops a turn, because the worker admits
all of a session's files or none. A file set registered during a turn is described at once and readable only from the
next turn, because the map is fixed when an execution starts. A file that a pipeline replaces during an execution can
become unreadable until the execution ends. Nothing keeps a file's bytes between two commands of the agent, so a query
that is run again reads from storage again. A tool that takes a path and no address works only on a copy that the
agent's code has fetched, and a copy lies in the job's memory. Trusted code has to parse what untrusted code sends it,
and keeping that parser away from the worker's credentials costs every execution a second process. Every execution
starts that process, checks the reference data and proves the channel before it starts the agent's run, including an
execution whose agent opens no file, and a fault in the reference data stops every start. And the channel's speed has
been measured on one workload of ten commands and in one check of a forward read (§"What the channel costs"), so the
design rests on how the channel reads more than on a figure for it.

## Background

### What the registry holds

[`access-control.md`](access-control.md) §"Families, participants and samples" defines the registry's records, and this
doc uses its words. A family is a group of related participants under an id the registry assigns. Each participant is a
member of the family, with their parents, sex, affected status and phenotypes. A sample is one sequencing of a
participant, so a member can have several samples or none. It is also what the sample column of a file names.

The registry also records the files that pipelines made from samples. A pipeline registers its output as one record. The
record has an id, a type that the site chose, the samples the output was made from, and where the output lies in the
dataset's storage. A record can be replaced by a newer run of the same pipeline, so the registry marks each record as
active or not.

Here is family `f-7` of the toy dataset `ds-a`, which `access-control.md` introduces, with the records of its files.
Every id and every value is invented:

```
family f-7   description "Developmental delay in the child. Parents unaffected."
  p-71  child   affected     mother p-72, father p-73   s-711 (exome), s-712 (genome)
  p-72  mother  unaffected                              s-721 (genome)
  p-73  father  unaffected                              never sequenced, so no sample

file records, all completed and active
  id  type                      made from              where the output lies in ds-a's storage
  11  CRAM                      s-711                  exome/cram/inst-0042.cram
  12  gVCF                      s-711                  exome/gvcf/inst-0042.g.vcf.gz
  21  CRAM                      s-712                  cram/inst-0042.cram
  22  gVCF                      s-712                  gvcf/inst-0042.g.vcf.gz
  23  repeat calls              s-712                  str/inst-0042.vcf.gz
  31  CRAM                      s-721                  cram/inst-0043.cram
  32  gVCF                      s-721                  gvcf/inst-0043.g.vcf.gz
  33  repeat calls              s-721                  str/inst-0043.vcf.gz
  41  structural-variant calls  s-712, s-721           sv/fam-19.vcf.gz
  56  annotation tables         s-711                  in tables/exome/fam-19/:
                                                         manifest.json, variants.parquet, transcripts.parquet
  57  annotation tables         s-712, s-721           in tables/genome/fam-19/:
                                                         manifest.json, variants.parquet, transcripts.parquet,
                                                         sv.parquet, repeats.parquet, tables.md
  58  mitochondrial calls       s-712                  mito/inst-0042.vcf.gz
  90  joint call                every genome in ds-a   joint/ds-a.vcf.gz
```

The object names come from the pipelines that wrote the files, and here they carry `inst-0042` and `fam-19`, the study
codes that a submitting institution uses for the child and the family, which the registry records as their external ids.
The registry's own ids appear nowhere in them. This registry records a CRAM or a VCF and says nothing of its index. The
index lies beside the file under the name the format expects, such as `cram/inst-0042.cram.crai`.

The annotation tables need a word, because they are the agent's main input for a case. A standard pipeline annotates
each family's variant calls up front ([`../PRODUCT.md`](../PRODUCT.md) §1 and §6). Its result reaches the agent as a set
of Parquet tables with a manifest: the family's small variants with one genotype column per member, a flat table with
one row per variant and transcript, and optionally tables of structural variants and of repeat expansions. The agent
queries them in the sandbox with an in-process SQL engine. The manifest names its tables by relative file name, so the
files have to keep their names and stay together in one directory. The tables' contract lets the pipeline add a table
without a new version of the contract. A pipeline can also write a file beside the tables that is no table. Set `57` has
one, `tables.md`, in which the pipeline notes what a query of the tables gets wrong without an error.

At CPG the registry is Metamist. What Themis calls a sample is a sequencing group there. A file record is an analysis: a
record with a type, a status, an active flag, the sequencing groups it covers, and either one output or several outputs
under keys. An output can have secondary files, which is where a pipeline registers an index. Each tier of a dataset is
a Metamist project of its own ([`access-control.md`](access-control.md) §"The agent reads its Project's dataset as
files"). §"At a site running Metamist" gives the mapping in full.

### The guest and an execution

The agent's code runs in the guest, a sandboxed process with no credential and no network that leads anywhere
([`sandbox-worker.md`](sandbox-worker.md)). Its ways out all end in the trusted sandbox worker, and each does one thing.
Three are sockets that the worker puts into the guest. The first is the hatch, on which the worker accepts calls to an
allowlist of rpcs and forwards each to the service that serves it, adding the Analysis's session token
([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md)). The other two carry git to the Analysis's own repository. The
fourth way out is a port on the guest's loopback interface. It carries the guest's reads of files, and it is the file
channel that this doc designs. The worker serves it from a second process, the file channel's process, which it starts
for each execution. The worker can also call a service on its own behalf within the session. An rpc declares which of
the two it admits, so an rpc can serve the worker and be out of the guest's reach
([`rpc-authorization.md`](rpc-authorization.md)).

The worker launches a new guest for every tool call. Each launch is a new bubblewrap process with a file system, a
process table and a network namespace of its own, and it ends with the call. Nothing that a command leaves in memory is
there for the next one. What lasts from one launch to the next is the Analysis's repository, which is the guest's
working directory.

An execution is one run of the sandbox job. The dispatcher starts one when a message for the Analysis is waiting and no
worker is serving it, and the execution ends when the agent has nothing left to run
([`sandbox-worker.md`](sandbox-worker.md#the-start-and-the-shutdown-of-an-execution)). A message that arrives while an
execution is running is served by that execution. A message that arrives after it has ended starts a new execution, with
a new worker process.

## Non-goals

- **Producing the files.** Alignment, variant calling, annotation and registration are the site's pipelines
  ([`../PRODUCT.md`](../PRODUCT.md) §6 and §10). Themis reads what they registered.
- **The schema of the annotation tables.** Which columns a table has is the annotation pipeline's contract with whoever
  reads the tables. Themis fixes only the shape of a set, which is a manifest and the files that belong with it, and it
  does not define the tables' columns. The pipeline documents the tables as well. A table's own schema names its
  columns, and from its release 0.3.0 on the pipeline ships its notes on the tables with each set, as a file named
  `tables.md`. The example's set `57` has a file of that name, and set `56` has none. The notes say what a query of the
  tables gets wrong without an error, and the agent's skill sends the agent to them. The skill itself holds Themis's own
  facts, such as that the SQL engine is opened through the helper. How the engine behaves at the job's limits is stated
  in the helper's own documentation, which the skill points to (§"The SQL engine is told the job's limits"). The skill
  holds a fact about the tables only while the pipeline's notes lack it and a query would be wrong without it. No
  document of Themis's transcribes the columns or the notes, and Themis keeps no copy of the pipeline's column contract.
  One helper of the guest's SDK does read columns by name: the builder that fills the facts of a case analysis's
  candidates. It names the columns it reads in one place and checks them, with the tables' version, before it reads a
  value. It relies on the pipeline's own rule that under one version of the tables no column changes its name, its type
  or its meaning and none is removed ([`analysis-scenarios.md`](analysis-scenarios.md) §"Facts with their sources").
- **Keeping the rest of a dataset's storage away from the sandbox account.** The account can read the whole of each
  dataset's storage, including files that no family's record names. The file map keeps those out of the guest's reach.
  Their isolation from the account itself is not something this design provides.

## Design

Follow family `f-7` through one turn of a case analysis. The Analysis is in Project `ds-a`, and its data scope is
`[f-7]`.

```mermaid
sequenceDiagram
    participant G as guest
    participant W as sandbox worker
    participant S as sample metadata service
    participant A as auth service
    participant R as registry
    participant O as ds-a's storage
    Note over W: an execution starts for the turn
    W->>A: ResolveSession(token)
    A-->>W: Project ds-a, data scope [f-7]
    W->>S: ListFamilyFileLocations(), as the worker in its session
    S->>A: ResolveSession(token)
    A-->>S: Project ds-a, data scope [f-7]
    S->>R: f-7: its dataset, its members, their samples, the active records made from them
    R-->>S: 3 members, 3 samples, 13 records
    Note over S: f-7 lies in ds-a. 11 records have a kind<br/>and were made only from f-7's samples.
    S-->>W: 11 file sets, 27 files, each with<br/>its storage location and its guest path
    W->>O: the metadata of each of the 27 objects
    O-->>W: each exists, in the version that storage holds now
    Note over W: checks all 27 files and writes the session's file map:<br/>guest path, object, version
    Note over G,W: the agent's first tool call
    W->>A: ResolveSession(token)
    A-->>W: still resolves, so the worker launches the guest
    G->>W: DescribeFamily(f-7), through the hatch
    W->>S: forwarded with the session token
    S->>A: ResolveSession(token)
    A-->>S: Project ds-a, data scope [f-7]
    S->>R: the same reads
    R-->>S: the same records
    S-->>G: f-7, its 3 members, their samples, 11 file sets with<br/>the guest path of every file
    Note over G,O: the guest reads /data/f-7/annotation-tables-57/variants.parquet<br/>through the file channel, range by range
```

A file's guest path is its name in the guest, and it has the form of a path, such as
`/data/f-7/annotation-tables-57/variants.parquet`. No file lies at that path in the guest's file system. The guest reads
the file by asking the worker for it under that name, through the file channel (§"The guest reads its files through a
channel that the worker serves").

### The family is the entry point

The agent asks about a family and about nothing smaller. `DescribeFamily` takes a family's id and answers with the
family, its members, each member's samples, and the family's file sets. No rpc takes a sample's id.

The reason is where a case analysis starts. Its kickoff names one family and no proband
([`analysis-scenarios.md`](analysis-scenarios.md) §"A family scenario names a family"), so the family's id is the only
id the agent holds when it begins. It learns the sample ids from the answer. One answer then gives it the whole case:
that the father was never sequenced, that the child has an exome and a genome, and that the family has two sets of
annotation tables.

The cost is that the agent cannot ask a narrower question. An agent that wants one CRAM's path reads the description of
the whole family to find it. A family's description is small, so the cost is slight. Asking by sample is weighed under
§Alternatives considered.

### A file set is what a pipeline registered together

The question is in what unit files are offered to the agent. The obvious unit is the file. It is what the agent opens,
and a list of files needs no further concept.

It breaks on what a file needs around it. A CRAM is of no use to `samtools` without its index. A family's annotation
tables are several files that work only together, since the manifest names the others. And a pipeline registers its
output once, as one record with one id, however many files the output has. So the unit is the file set: every file that
one registry record stands for, which is everything a reader needs to use the record's output.

A file set is therefore the unit in which files are registered and described. The unit in which the guest reads them is
the single file (§"The map holds single objects"), and how many files a set has does not change that. A record whose
output is a directory of many part files, such as a Project-wide callset, is one file set, however many files that
directory holds.

A file set has a kind, the registry's id for the record, the list of samples it was made from, and its files. The kinds
are a closed list:

| Kind                      | Files                                  | Made from           |
| ------------------------- | -------------------------------------- | ------------------- |
| Aligned reads             | a CRAM and its `.crai` index           | one sample          |
| Genome VCF                | a compressed gVCF and its `.tbi` index | one sample          |
| Short-tandem-repeat calls | a compressed VCF and its `.tbi` index  | one sample          |
| Structural-variant calls  | a compressed VCF and its `.tbi` index  | one or more samples |
| Copy-number calls         | a compressed VCF and its `.tbi` index  | one or more samples |
| Annotation tables         | a manifest and the files it comes with | one or more samples |

An index is one more file of its set. The sample metadata service's port promises that a file set lists every file it
needs, the index included, so nothing downstream treats an index specially. How an adapter finds the index is that
adapter's business, because registries differ in whether they record one.

A set of annotation tables is a manifest and the files that belong with it, and the kind fixes that shape and no list of
files. The manifest is the file named `manifest.json`, and every set has one. Most of the other files are tables, and
some are not, as `tables.md` in set `57` is not. Themis does not sort them, because the manifest lists the tables and
whoever reads the set follows it. A file that Themis has never seen is therefore a file of the set like any other. The
tables' contract lets its producer add a table without a new version, and a new table must not stop every Analysis of
that family. A record of this kind is faulty only where it breaks a rule that the contract states for a file set or for
this kind ([`sample_metadata.proto`](../../schema/proto/themis/rpc/sample_metadata.proto)), or where a file it names
does not exist, which the worker's check finds. The rules for this kind are about the names of its files (§"A file of
annotation tables keeps its own name"), and an unfamiliar file breaks none of them.

Each site's registry adapter maps the site's own record types onto these kinds. A record whose type maps to no kind is
not offered as a file set, and its files are never served. The list is closed because three things are written against
it: the guest's layout, which places a file by its kind (§The guest layout), the tools the guest image carries, and the
instructions that tell the agent what each kind is for. A record type that appears at a site therefore reaches no agent
until someone adds a kind or a mapping for it, which is the default-deny that [`security.md`](security.md) asks of a
critical check. The cost is that a useful new type needs a change to Themis before the agent can read it.

The list has no kind for a family's jointly called VCF or for an annotated VCF. A per-family joint VCF is an
intermediate of the annotation pipeline that a site need not register, and the annotation itself reaches the agent as
tables. In the toy dataset, records `58` and `90` have types with no kind.

#### Which file sets are a family's

A family's file sets are those whose every sample belongs to that family. The sample list says what a file set was made
from, and a file set belongs to the family as a whole. The structural-variant calls `41` were made from `s-712` and
`s-721`, and they are a file set of family `f-7`, described once.

This applies the data scope's rule for a file made from several samples, under which the agent may read such a file only
if every sample belongs to an in-scope family ([`access-control.md`](access-control.md) §"Files made from several
samples"). It is narrower than that rule in one case. A file set made from the samples of two families is no family's
file set, even when the scope lists both families, because it has no one family to be described with and no one family's
directory to sit in. A Project-wide joint call such as record `90` is the common instance, and it would be no family's
file set even if its type had a kind. Where such a file set would be described, and what it would be called in the
guest, is left to the scenario that needs one.

#### The registry's active flag is the only selection

The kinds made from one sample, which are aligned reads, genome VCF and repeat calls, have at most one active file set
per sample. If the registry holds two active CRAMs for one sample, the sample metadata service has no basis for choosing
between them, and a wrong choice would silently give the agent superseded data. It treats the pair as a fault in the
registry: a call that meets it fails with a status that names the sample and the kind.

The other kinds may have several active file sets for one family, and the agent is given all of them. Family `f-7` has
two sets of annotation tables: `56` was made from the child's exome, and `57` from the two genomes. Both are current,
and which to use is the agent's judgement. A file set also stays valid for exactly the samples it lists. If the father
is sequenced next year, set `57` still lists `s-712` and `s-721`, and it is still a correct annotation of those two
genomes.

The obvious rule for such kinds is that the newest set wins. Themis has no such rule, because it cannot tell a
replacement from a companion. Set `57` is newer than set `56` and replaces nothing. When a pipeline registers a set that
does replace an older one, such as tables for the trio once the father's genome exists, whoever registers it marks the
older record inactive. The cost is that a site which forgets leaves the agent with two sets and no statement of which is
current, apart from the samples each lists.

#### At a site running Metamist

A Themis sample is a Metamist sequencing group that is not archived. Metamist uses the word "sample" for something else,
the physical specimen taken from a participant, which Themis does not model and which no file names. Metamist marks each
specimen, which it calls a sample, as active or not, and the adapter ignores an inactive one: its sequencing groups are
no samples of the family, so a record made from one of them is not the family's file set. By the site's convention, a
sequencing group's id is the sample name inside every file made from it. The Metamist adapter therefore answers with the
sequencing group's id, and that meets what the port promises of a sample's id (§"What crosses to the agent"). A Themis
file set is one analysis record that is completed and active. A participant belongs to at most one family in Metamist,
so each of their sequencing groups belongs to that family and to no other.

A family whose sequencing groups are all archived has none left that counts as a sample. The adapter describes it as a
family with members and no samples. It reaches analysis records only through sequencing groups, so such a family has no
file sets either.

A record that was made partly from an archived sequencing group is no file set of the family either, because it was not
made only from the family's samples. Take a family whose only annotation tables were made from the child's and the
mother's genomes, where the child was later sequenced again and the earlier sequencing group was archived. That family
shows no tables until the site's pipeline has run again. Themis cannot tell why a sequencing group was archived, and a
group is archived both when a person is sequenced again and when its data is withdrawn as wrong, so offering the tables
could hand the agent data that the site has withdrawn. A family that shows no tables is also a gap that a curator
notices at once, and the site closes it by running its pipeline for the family again.

A file set's files are the record's output, or its outputs under their keys where it has several, as a set of annotation
tables does. A key is how the record holds a file, and it gives the file no name in the guest (§"A file of annotation
tables keeps its own name"). Metamist can hold an index as a secondary file of the file it belongs to. Where a record
registers one, the adapter takes the index from the record. Where a record registers none, the adapter adds one for each
file whose kind has it, at the name the format's convention puts beside the file: `.crai` after a CRAM's name, `.tbi`
after a compressed VCF's. The samples a file set was made from are the record's sequencing groups. The adapter finds a
family's records by walking from the family to its participants, from them to their sequencing groups that are not
archived, and from those to the analysis records that cover them. A family's records are the analyses registered in the
family's own Metamist project, so an analysis that another project registers over one of the family's sequencing groups
is not among them.

The mapping asks something of a pipeline that registers a record. It registers each file as a file object under a key,
and never as one entry of a list. A file that has secondary files, such as a CRAM with its index, is registered under a
key as well, because an output registered as a plain location has none. And no key has a dot in it. The reasons are in
how Metamist reads a record back: it keeps only the last of several outputs that were registered as plain locations, and
it returns a key with a dot as nested objects. A record that was registered otherwise can read back without a file that
its kind needs, and the service then fails the call as a fault in the registry.

### One service reads the registry

Two things in Themis need the registry: something has to answer the agent's question about a family, and something has
to tell the worker which files a session may read. The obvious design gives each its own registry client. Each client is
small, and the worker would need no other service to serve a file.

It breaks on the checks. The registry account that Themis uses can read every dataset in the deployment's tier, so the
registry's own access control does not confine an answer to the session's Project. Each reader would have to check the
Project and the data scope itself, and the two copies of each check could drift apart. [`security.md`](security.md) asks
for one implementation of a critical check. A registry grant on the worker's account would also sit in the process that
launches model-written code. That account already has to read the datasets' storage, and the grant would add every
dataset's participant metadata to what a compromised worker could read.

So one service, the sample metadata service, holds Themis's only registry client
([`themis/services/sample_metadata/`](../../themis/services/sample_metadata/)). It holds records and references and no
genomic data, and "sample metadata" is what registries of this kind call their own domain. A name built on "samples"
alone would suggest that it serves one entity of the registry, where it serves families, participants, samples and file
records alike. The service's contract is [`sample_metadata.proto`](../../schema/proto/themis/rpc/sample_metadata.proto).
The service follows [`services.md`](services.md): one port, a fixture backend for offline runs, and a live adapter for
each registry a site runs. It is a deployment of its own, and it runs as a service account of its own, the sample
metadata account, because it holds a grant that no other service should: read access to the site's registry
([`access-control.md`](access-control.md) §"The agent reads its Project's dataset as files"). The account exists in
every environment ahead of the service, because a site can grant read only to an account that exists
([`deployment.md`](deployment.md#bringing-up-a-fresh-environment)).

It has two callers, and a third later:

- **The agent calls `DescribeFamily`** through the hatch, with a family's id. The answer is the family, its members with
  their samples, and its file sets (§"What crosses to the agent").
- **The worker calls `ListFamilyFileLocations`** as itself within its session. The rpc takes no argument. For every
  family in the session's data scope, the answer lists each file set with the storage location and the guest path of
  every file. In a session whose scope lists no family the answer is empty, as it is when the scope's families have no
  file sets. The worker does not call in such a session, because the scope has already told it that there is nothing to
  list. The rpc admits only the worker's own calls, so the guest cannot reach it and no storage location can come back
  through the hatch.
- **The web tier calls `ListProjectFamilies`, `DescribeProjectFamily` and `ResolveProjectSampleReads`.** The first two
  serve the page that lists a Project's families, and the second also serves the Case widget of a case analysis. The
  third says where one sample's aligned reads lie, for the reads view of a case analysis. The web tier names the Project
  in each request, after its own check that the signed-in person is a member of it, so these three rpcs admit the web
  tier and not the agent ([`project-families.md`](project-families.md) §"The web tier's rpcs").

For the agent's and the worker's rpcs, the service derives the Project and the data scope from the session that the call
carries, and takes neither as an argument ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §"A session is
context"). It refuses a session that states no data scope, and it serves a session that states the empty list
([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §"The data scope"). That fixes an order of rollout: the auth
service has to state the scope of every session before the sample metadata service and the worker read it. A setting of
the deployment says how a Project is named in the registry, in the tier that the deployment reads. The setting is a
template, and the service fills it in with the session's Project (§"Two templates name a Project's storage and its
registry project"). For every family it is asked about, the service reads which dataset the family belongs to, and goes
on only if that is the Project's.

A family outside the Project, or outside the data scope, is answered as one that does not exist, in the same words as an
id that names nothing. `DescribeFamily("f-8")` in the session above gets that answer, although `f-8` is a family of the
same dataset. An answer of "exists, but not for you" would tell the agent that another case shares its dataset
([`access-control.md`](access-control.md) §"Each call is checked against the registry"). In a session whose scope lists
no family, every family is outside the scope, so `DescribeFamily` gives that answer for any id and the registry is not
asked. `ListFamilyFileLocations` takes no id, so it has no such answer to give. A family that the scope lists and the
Project's dataset does not hold adds nothing to its answer, which is how a mistyped family id in a scope shows up
([`access-control.md`](access-control.md) §"Creation looks nothing up").

"No such family" is a statement about the registry, so the service makes it only when the registry answered. When the
registry gives no usable answer, `DescribeFamily` fails as unavailable, and that failure must never read as a family
that does not exist. An agent that took an outage for an absent family would report that a case has no data.

A caller has to tell these outcomes apart, and the contract gives each a status code of its own:

- **The family does not exist for the session.** It lies outside the Project or the data scope, or its id names nothing.
- **The registry's records are at fault.** This includes a family or a session beyond one of the contract's ceilings.
- **An invariant between Themis's own components is broken.** A session states no data scope, or it states a list that
  the auth service may not state, such as one that names a family twice. Neither is a state of the data.
- **The registry gave no usable answer.** It could not be reached, it failed, or it refused the sample metadata account.

`DescribeFamily` is called by untrusted code, so it has to carry the bounds that
[`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §"Security: what an exposed rpc asserts" requires. One call reads
one family. The service refuses, as a fault and without truncating, to describe a family with more members or file sets
than a ceiling that the contract fixes. Across calls, its registry client holds a fixed number of requests open, so a
loop in the guest waits behind that limit. The only outbound request goes to the registry's address from the
deployment's configuration, with the family's id as a query value.

The service applies no ClinVar mask. It answers from the registry as it stands at the call, and the registry holds
nothing of ClinVar's. What an evaluation session can learn from a family's records is therefore fixed by whoever
registers them.

The cost of one service is a dependency. Every execution whose scope lists a family needs the sample metadata service to
be up, and the registry behind it, before it can serve a tool call.

### What crosses to the agent

The obvious policy passes on what the registry holds about a family, since a site's registry is meant to hold
de-identified metadata. It fails because the registry enforces none of that. A registry such as Metamist keeps an open
dictionary of metadata on each record, to which any uploader can add keys, and its free-text fields hold whatever an
uploader wrote.

So the sample metadata service builds each answer from a chosen list of fields:

- **The family:** its id, its external id and its description.
- **Each member:** their participant id and their external id; their sex and affected status; their father and mother,
  where those are members of the family; their phenotype terms, present and absent, each with its label (§"Labels for
  phenotype terms"); their age of onset; their notes; and their samples, each with its id and what was sequenced, such
  as an exome or a genome.
- **Each file set:** its id, its kind, the samples it was made from, and the guest path of each of its files. Where the
  session can read no files, a statement of that takes the place of the paths.

Metadata dictionaries stay behind, and no answer carries a storage location. A parent who is not a member of the family
is not named, since naming them would describe someone outside it. A member with no sample, such as `p-73`, appears with
an empty list of samples. Which of a registry's fields feeds each entry of the list is the adapter's business.

A sample's id is the exception, because the definition of a sample rests on it ([`access-control.md`](access-control.md)
§"Families, participants and samples"). The port promises that a sample's id in an answer is the name of that sample
inside every file made from it: the sample of a CRAM's read groups, a VCF's sample columns, and the per-member columns
and the manifest of a set of annotation tables. The agent can then match a genotype column to a member without a further
lookup. So an adapter for a registry whose ids differ from the names inside the files has to answer with the names
inside the files. The answer uses that name wherever it names the sample, which includes a file set's list of samples
and a guest path.

Here is what `DescribeFamily("f-7")` answers, in outline:

```
family f-7, called fam-19   "Developmental delay in the child. Parents unaffected."

  member p-71, called inst-0042   female, affected; mother p-72, father p-73
                present HP:0001263 "Global developmental delay"; absent HP:0001250 "Seizure"
                onset "Infantile onset"; notes "Hypotonia from birth."
                samples s-711 (exome), s-712 (genome)
  member p-72, called inst-0043   female, unaffected
                samples s-721 (genome)
  member p-73, called inst-0044   male, unaffected
                no samples

  file set 11   aligned reads              from s-711          /data/f-7/s-711/s-711.cram
                                                               /data/f-7/s-711/s-711.cram.crai
  file set 12   genome VCF                 from s-711          /data/f-7/s-711/s-711.g.vcf.gz
                                                               /data/f-7/s-711/s-711.g.vcf.gz.tbi
  file set 21   aligned reads              from s-712          /data/f-7/s-712/s-712.cram
                                                               /data/f-7/s-712/s-712.cram.crai
  ... file sets 22 and 23 for s-712, and 31, 32 and 33 for s-721, in the same way
  file set 41   structural-variant calls   from s-712, s-721   /data/f-7/sv-41.vcf.gz
                                                               /data/f-7/sv-41.vcf.gz.tbi
  file set 56   annotation tables          from s-711          /data/f-7/annotation-tables-56/manifest.json
                                                               .../variants.parquet, .../transcripts.parquet
  file set 57   annotation tables          from s-712, s-721   /data/f-7/annotation-tables-57/manifest.json
                                                               .../variants.parquet, .../transcripts.parquet,
                                                               .../sv.parquet, .../repeats.parquet, .../tables.md
```

Records `58` and `90` are absent, and no answer carries a storage location. An answer carries one part of an object's
name, which is the file name of each file of a set of annotation tables, as the last part of its guest path (§"A file of
annotation tables keeps its own name"). The rest of an object's name, and the name of the storage, stay on the trusted
side, because nothing that the guest reads or asks for carries them (§"What the guest can ask for").

The answer reports the family's file sets of the offered kinds, and no other record. A record whose type maps to no kind
is left out, as record `58` is with its mitochondrial calls. So is a record that involves a sample outside the session's
data scope, as record `90` is, because naming it would say that other cases share the dataset. A record that lists no
samples is never found, since the service reaches records only through a family's samples. The agent therefore does not
learn from the answer that the family has data of a type with no kind.

The guest paths in the answer are the names in the session's file map, which the worker writes when an execution starts.
`DescribeFamily` reads the registry on every call, while the map is that of the execution's start, so the two can differ
for a while. A file set registered during an execution is described before it is readable, and one made inactive during
an execution is readable after it is no longer described.

The family's description, a member's notes and their age of onset are free text. They cross because they are the richest
phenotype input the agent has, and nothing in the sample metadata service can check that they name nobody. That rests on
a condition a site meets before a dataset is listed in prod: its participant metadata carries no direct identifiers,
confirmed by a scan before the first listing ([`infrastructure.md`](infrastructure.md#real-data-in-prod)). The field
list narrows what that condition has to hold for, from everything the registry stores to these three fields.

The list has a second cost. A clinical detail that an uploader put under a metadata key of their own, and not in a
phenotype field, is invisible to the agent. That is a gap in the upload, and it is fixed there.

#### An id is a key, and an external id is a name

An answer names a family and each member in two ways. The id that the registry assigned is the key. The scenario's
`family_id`, a member's participant id, the links from a member to their parents and every guest path under
`/data/<family id>/` are built from it, because it is unique in the registry and path-safe, which an external id need
not be. The external id is what the family or the person is called: the name under which the submitting clinic or
laboratory knows them, such as `fam-19` and `inst-0042` in the toy dataset. The agent writes external ids in the working
document and uses them when it talks to a curator. No path and no key is built from one.

The obvious policy keeps external ids away from the agent. An institution chose them, they are free-form strings, and
nothing in a registry stops an institution from supplying a medical record number where a study code belongs. The
registry's own ids mean nothing outside the site, so an agent that sees only those can leak no name.

It fails on who reads what the agent writes. A curator knows a family and its members by their external ids alone. The
variant-review tool that curators use shows nothing else, and the link from an external id to the registry's id is
invisible to them. A working document that named people by the registry's numbers would be unreadable to its reader. The
browser could put the names back into what it draws, and that would still leave the conversation: a curator types the
names they know, and the agent could not tell whom they mean.

So external ids cross, and that asks something of a site. A site that registers a dataset with Themis commits that the
external ids of its families and participants are study codes, and never a name, a record number or a date of birth. The
commitment is needed because these ids reach the agent, and through it the model provider, the Analysis's repository and
the logs ([`infrastructure.md`](infrastructure.md#real-data-in-prod)). An Analysis of a family also keeps the family's
external id with its inputs, in the web tier's database, as the name that the Project page and the Analysis's title show
([`analysis-scenarios.md`](analysis-scenarios.md) §"The three scenarios"). So the commitment covers those rows as well.
CPG has made the commitment for its datasets. A family or a member for whom the registry holds no external id is a fault
in the registry, and the service fails the call with a status that names the record by the registry's id.

#### Labels for phenotype terms

The registry records a member's phenotype terms as ontology ids, such as `HP:0001263`. An agent that reads a bare id has
to recall what it means, which is a place to err, and a person reads labels, such as "Global developmental delay". So
each term in an answer carries its label beside its id, and the answer states the release of the ontology that the
labels come from. The sample metadata service does the lookup, since it is what answers with a member's terms, to the
agent and to the web tier alike. The lookup is small. Counted in the `hp.obo` file of the ontology's release of
2026-09-01, there are about 20,500 terms in 11 MB, and a label is 29 bytes at the median and 123 at the longest, so a
label costs the agent's context about 30 bytes for each term.

The release is pinned the way Themis pins its other reference files. A table entry in
[`reference.toml`](../../resources/reference.toml) names the release's file with its version, its licence and its
consumer. The publisher states a SHA-256 for the file in its release listing, and the table entry pins that digest. The
mirror copies the file unchanged into the resources bucket, and it refuses bytes that do not have the pinned digest. A
new pass of the reference build derives the table that the lookup needs: each id with its label, whether the term is
obsolete, the one term that replaces it, where the release names exactly one, and the alternative ids that the ontology
has merged into it. The table lies under a prefix named for the release and a build id, as the reference stores and
genomes do ([`infrastructure.md`](infrastructure.md#data-prod-starts-with)), and the service pins the build that it
loads. The service loads that table when it starts and does not start without it. A newer release is taken by pinning
it. The alternative is to copy the file into the service's image at build. It would spare the service a read at startup,
and it would be a second way of pinning a third-party file, with its own record of the release and the digest.

A recorded term is never dropped or rewritten, whatever the release says about it:

```
the registry records      the release says                           the answer carries
HP:0001263                a current term                             HP:0001263 "Global developmental delay"
an alternative id         merged into another term                   the id as recorded, with the current term's label
an obsolete id            obsolete, replaced by exactly one other    the id as recorded, marked obsolete, with the
                          term                                       replacement's id and label beside it
an obsolete id            obsolete, with several replacements named  the id as recorded, marked obsolete, with no
                                                                     replacement
an id that is both an     an obsolete term of its own, and an        the id as recorded, with its own term's label,
alternative id and an     alternative id of the term that it was     marked obsolete, with the replacement where the
obsolete term             merged into                                release names exactly one
an id not in the release  nothing                                    the id as recorded, with no label
```

An id that is both an alternative id and an obsolete term stands for its own term, and the term that it was merged into
is never given as its replacement.

The ontology is published under its publisher's own terms ([Human Phenotype Ontology](https://hpo.jax.org/license)). Its
files are free to use on three conditions: the Human Phenotype Ontology Consortium is acknowledged and cited, a file
that is displayed publicly states its date or version, and neither the content nor the logical relationships of a file
are altered. The publisher also asks a service that uses the ontology to say so, with the version and a pointer to its
site. So the manifest records the release, the derived table takes ids and labels as the release states them, and an
answer states the release, so that whatever shows a label to a person can state it too.

### The guest layout

The question is what each file is called in the guest. The obvious answer mirrors the dataset's storage: give each
object its own name, and the agent sees what a person with access to the bucket would see.

That fails because object names differ from site to site and from pipeline to pipeline. The agent could not know what a
family's CRAM is called without being told each time, and a guiding prompt or a script written against one site's names
would break at the next. A layout built from the registry's ids is the same at every site, and it lets the agent know
where a kind of file lies before it asks.

The names have the form of paths because the tools that read these files expect that form. A tool that reads a CRAM
finds the index at the name of the CRAM with a suffix added, and a set of annotation tables names its tables relative to
its manifest. So this doc speaks of a family's directory and of a file lying in it. A directory here is a shared
beginning of names. The channel has no request for one, and it lists the session's names all together.

The layout is also all that the guest learns of where a file lies. A request names a guest path, and the worker alone
turns it into an object (§"What the guest can ask for"). So the storage's names stay on the trusted side, with one
exception.

The sample metadata service builds every guest path from the registry's ids. The exception is the name of a file inside
a set of annotation tables, which is the file's own, and which the tool policy accepts on a condition
([`tool-surface.md`](tool-surface.md#residual-risks)):

```
/data/<family id>/
  <sample id>/
    <sample id>.cram                   and .cram.crai          aligned reads
    <sample id>.g.vcf.gz               and .g.vcf.gz.tbi       genome VCF
    <sample id>.repeats.vcf.gz         and its .tbi            short-tandem-repeat calls
  sv-<file set id>.vcf.gz              and its .tbi            structural-variant calls
  cnv-<file set id>.vcf.gz             and its .tbi            copy-number calls
  annotation-tables-<file set id>/     manifest.json           the manifest
                                       <file name>             every other file of the set
```

Where a file set lies is a function of the closed list of kinds and of nothing else:

- **A family is one directory**, named by the family's id. Everything the agent may read about a case lies under it, and
  a session with two families in its scope has two directories.
- **The kinds that are per-sample by definition lie in the sample's directory and are named by the sample.** Those are
  aligned reads, genome VCF and repeat calls. `s-712.cram` needs no id, because a sample has one CRAM.
- **Every file set of the other kinds lies directly in the family's directory and is named by its kind and its id.**
  Those are structural-variant calls, copy-number calls and annotation tables. This holds also when the set was made
  from one sample: family `f-7`'s exome tables `56`, made from `s-711` alone, lie beside its genome tables `57`. A
  singleton's tables and a trio's tables are then found in the same place. Which samples a set was made from is in
  `DescribeFamily`'s answer, and the path does not say. The id in the name is the id in that answer.
- **An index is named as the format's tools expect to find it**, which is the name of its file with the index's suffix
  added. `samtools` asks for `s-712.cram.crai` when it is given `s-712.cram`, without being told.
- **A set of annotation tables is a directory**, named by its kind and its id like the other sets in the family's
  directory. Each file in it has the name that its object has in storage. §"A file of annotation tables keeps its own
  name" gives the reason and the names that the contract accepts.

For family `f-7` the names are these:

```
/data/f-7/
  s-711/
    s-711.cram  s-711.cram.crai  s-711.g.vcf.gz  s-711.g.vcf.gz.tbi
  s-712/
    s-712.cram  s-712.cram.crai  s-712.g.vcf.gz  s-712.g.vcf.gz.tbi
    s-712.repeats.vcf.gz  s-712.repeats.vcf.gz.tbi
  s-721/
    s-721.cram  s-721.cram.crai  s-721.g.vcf.gz  s-721.g.vcf.gz.tbi
    s-721.repeats.vcf.gz  s-721.repeats.vcf.gz.tbi
  sv-41.vcf.gz  sv-41.vcf.gz.tbi
  annotation-tables-56/
    manifest.json  variants.parquet  transcripts.parquet
  annotation-tables-57/
    manifest.json  variants.parquet  transcripts.parquet  sv.parquet  repeats.parquet  tables.md
```

The father `p-73` has no sample, so he has no directory. He exists for the agent only in `DescribeFamily`.

An id goes into a path only if it is path-safe, which means that it consists of characters from a class that the
contract fixes. The sample metadata service is the component that sees the registry's ids, so it makes this check. A
sample or a file set whose registry id is not path-safe is a fault in the registry, as two active CRAMs for one sample
are, and the service fails the call with a status that names the record. A family whose id is not path-safe never
reaches a path, because a data scope lists path-safe ids alone, so no session can read such a family. The page that
lists a Project's families reports it as a fault ([`project-families.md`](project-families.md)).

The sample metadata service computes the paths for both of its answers with the same code, so the path the agent is told
and the path the worker serves cannot differ. The cost of the layout is that the id of a file set is part of its path
for every kind that is named by id. When a newer set replaces `57`, the tables move to a new directory, and a script
that the agent saved in an earlier turn with the old path no longer finds them. A script that names a table through the
engine is spared this where the session has exactly one set of tables, because that set's tables then have plain names
(§"The SQL engine is told the job's limits").

#### A file of annotation tables keeps its own name

Inside a set's directory, the question is what each file is called. The rest of the layout suggests an answer, which is
to build the name from what the registry holds. A registry's record holds each file of such a set under a key, as §"At a
site running Metamist" describes for one registry. So the file under the key `manifest` would be named `manifest.json`,
and the file under any other key would be a table, named `<key>.parquet`. No name from storage would reach a path, as
none does for the other kinds.

That answer breaks on how a set is read. Whoever reads a set starts at its manifest, and the manifest names each table
by the name of its file, which is the name that the pipeline gave the object when it wrote it. A name built from a key
matches that name only where the pipeline registered the table under its file name without the extension, and nothing
holds a pipeline to that. The answer also takes every file but the manifest for a Parquet table. Here is what it would
do to three files of set `57`, had the pipeline registered them under these keys:

```
key          the object in ds-a's storage             a name built from the key   what goes wrong
variants     tables/genome/fam-19/variants.parquet    variants.parquet            nothing
structural   tables/genome/fam-19/sv.parquet          structural.parquet          the manifest names sv.parquet
notes        tables/genome/fam-19/tables.md           notes.parquet               a Markdown file is named as a table
```

So each file of a set of annotation tables keeps its own file name in the guest. The file name is the last segment of
the object's name, which is what follows the last `/` in that name. The three files above are named `variants.parquet`,
`sv.parquet` and `tables.md`, whatever their keys are. A pipeline writes a set into one directory of the storage, so the
set's directory in the guest holds the same files under the same names, and a file name in the manifest is right without
anyone arranging it. The helper that names the tables for the SQL engine reads the manifest in this way, and it fails
where the manifest names a file that is not in the directory (§"The SQL engine is told the job's limits").

This is the mirror of the storage that the layout otherwise avoids, confined to one directory. The reason for avoiding
it does not apply there, because that reason is about where a file lies. The set's directory is still named from the
registry's id, so the agent finds a family's tables in the same place at every site. The names inside the directory come
from the pipeline that wrote the tables, and the manifest states them, so an agent that has read the manifest knows them
at every site too.

The other kinds keep the names that the layout builds from ids. A CRAM, a gVCF or a file of calls is one file with its
index, and the agent finds it by the sample's id or the set's id. No file in such a set refers to another by a name that
a pipeline chose, so a name from storage would gain nothing there, and it would cost the agent the knowledge of where
the file lies.

Where a pipeline registers `manifest.json` under the key `manifest` and each table under its file name without the
`.parquet`, each file's name in the guest is its key with the extension added, as in the first row of the table above.

A file name comes from storage, where a name can be almost any string, so the contract states which names it accepts. An
acceptable name has the form that the last segment of every guest path has. It is a stem of letters, digits, `_` and
`-`, followed by one or more extensions, and each extension is a dot followed by lower-case letters or digits. The
contract also bounds its length, so that the longest path of a set stays within the bound on a guest path. The form
admits no `/`, no name that begins with a dot and no `..`, because every dot in it is followed by a letter or a digit.
An acceptable name is therefore exactly one segment of a path, and the grammar against which the worker checks each
guest path (§"The worker checks every file") is one grammar for every kind.

A record of this kind has to meet the following rules, and the sample metadata service checks them where it builds the
paths:

- **Every file's location names an object, in the form that the contract states for a storage location.** The service
  reads the object's name from the location that the registry records for the file. A location that names a storage and
  no object, such as `gs://ds-a.example.org`, would otherwise lend the storage's name to a path.
- **Every file has an acceptable name.** `Tables v2.md`, `README` and `variants.PARQUET` are not acceptable: the first
  has a space, the second has no extension, and the third has an extension in upper case. An object name that ends in
  `/` gives no name at all.
- **No two files of a set have the same name.** A record can name objects in two directories of the storage, such as
  `run-1/variants.parquet` and `run-2/variants.parquet`, and both would have one guest path. Files of two different file
  sets can meet at one path only where a sample's id has the form of a set's directory name, and the worker's check that
  no two files have the same guest path then stops the execution (§"The worker checks every file").
- **One file is named `manifest.json`.** It is the set's manifest.

A site that runs Metamist keeps one more rule, which is the registry's own: no key has a dot in it, because Metamist
reads a file registered under the key `tables.md` back as the key `tables` holding further keys, and the service's fault
then names `tables` and says that the registry holds no file there (§"At a site running Metamist").

A record that breaks a rule is a fault in the registry, like a record whose id is not path-safe. The service then fails
`DescribeFamily` for the family, and it fails `ListFamilyFileLocations` for every session whose scope lists the family.
It does not leave the file out and offer the rest, because a set that silently lacks a file reads as a set that never
had it, which is the argument of §"The worker checks every file" for a file that does not exist. The status names the
record and the rule that it breaks. It names the file by the key under which the registry holds it, where that key is
path-safe, and it never repeats the name that failed, because no status repeats a value that failed a check.

The manifest is identified by its name alone. The obvious alternative identifies it by a key that the contract fixes,
since a key is what the registry holds a file under. But whoever reads a set opens `manifest.json` in the set's
directory, so the name is the property that a reader depends on. A rule on the key would state the same fact a second
time, and it would refuse a set that every reader can use, namely one whose `manifest.json` is registered under another
key. A set that has no file of that name fails under the rule on the name, whatever its keys are.

That leaves the registry's keys without a part in the layout. No path is built from a key, and the contract states no
rule for one. The service reads a key only to name a file in a fault. A registry's adapter can still need something of
the keys to read a record back at all, as the Metamist adapter does (§"At a site running Metamist"). The bound on how
many files a file set holds counts files, and it applies to this kind as to every other.

The rule has costs. A name that the storage accepts and the contract does not has to be changed at the site, and until
then it stops every Analysis whose scope lists the family. The names inside a set come from a pipeline, so a pipeline
that renames a table's file moves it for every script that names the file by its path. A query that names the table
through the engine is spared, because the view takes its name from the manifest. These file names also appear in
`DescribeFamily`'s answer, and so they reach the model provider with everything else that the agent reads. They fall
under a condition that a dataset meets before it is listed, which is that the file names of its annotation tables carry
no direct identifiers ([`tool-surface.md`](tool-surface.md#residual-risks)).

### The data scope decides what a session can read

What a guest can read is a function of its session, and it is fixed when the execution starts. Trusted code decides what
a session can read, from the session alone, before any model-written code runs. The decision is written down as the
session's file map. For each file that the session may read, the map holds the file's guest path, the object that holds
the file in storage, and the version of that object that the worker saw when the execution started. The guest never sees
the map, and no request of the guest changes it.

The principle keeps the map out of the guest's reach. Guest code may be steered by untrusted content that it has read.
No call adds a file to the map, so that code has no request through which it can ask the trusted worker to widen what
the guest reads, and a flaw in the validation or the scope check of such a request cannot be probed from inside the
guest. The hatch stays the guest's capability boundary ([`sandbox-worker.md`](sandbox-worker.md) §"The hatch is the
capability boundary") and gains no method that changes what the sandbox can read. This is the tool-surface design that
[`../PRODUCT.md`](../PRODUCT.md) §9 asks for, and the decision of what the map holds is denied by default and has one
implementation, as [`security.md`](security.md) §"One default-on chokepoint" asks of a critical check. The principle
also keeps the environment easy to explain: a data custodian can be told what a session reads of the registry from its
scope alone. §Alternatives considered weighs a map that the agent adds to.

The session's part in this is its data scope. The scenario gives an Analysis its default data scope when the Analysis is
created ([`access-control.md`](access-control.md) §"The data scope of an Analysis"). The worker reads the scope from the
authority: when an execution starts, it calls the auth service's `ResolveSession` with its session token and gets the
session's Project and data scope. The worker and the sample metadata service know scopes and know nothing of scenarios,
so a free-form Analysis created with the scope `[f-7]` gets the same files as a case analysis of `f-7`.

Before it launches any guest for the session, the worker writes the map from every file of every file set of the scope's
families. It calls `ListFamilyFileLocations`, checks every file in the answer against storage (§"The worker checks every
file"), and enters each one in the map. Every launch of the execution can then read all of them. The agent makes no call
for this, and a script it writes can read a file of `/data/f-7/` in its first line.

A scope that lists no family gives a map without any family's file, and the worker knows that from the scope alone. It
asks neither the sample metadata service nor the dataset's storage, and no launch waits on a check of the session. Its
guest still has the file channel, because every session's map holds the reference data (§"Reference data is served to
every session"). A free-form Analysis whose request stated no scope runs this way, since its default scope is the empty
list ([`access-control.md`](access-control.md) §"The data scope of an Analysis").

The map never holds a whole Project, because no scope covers one. A scope is a list of families, and the family rule
does not extend to every family of a large Project: such a Project has thousands of files for the worker to check at
every start, and its files that belong to no family have no name in the layout (§Open questions).

For family `f-7` the answer to the worker lists 27 files. Here are three of them as the map holds them. The version
numbers are invented, like every value of the example:

```
guest path, which the guest asks for                the object in ds-a's storage             its version
/data/f-7/s-712/s-712.cram                          cram/inst-0042.cram                      1718
/data/f-7/s-712/s-712.cram.crai                     cram/inst-0042.cram.crai                 1719
/data/f-7/annotation-tables-57/variants.parquet     tables/genome/fam-19/variants.parquet    2203
... and 24 more files of the family, and the files of the reference data
```

A session's map holds at most a fixed number of files, and the contract fixes that number. The ceiling exists because a
scope may list many families, and the worker asks storage about every one of their files before it takes the session's
work. When the scope's families together have more files than the ceiling, `ListFamilyFileLocations` fails and the
execution does not start. An answer cut down to the ceiling would give the agent a part of its scope and no sign that
the rest exists.

The worker calls the auth service, and it calls the sample metadata service on its own behalf, as the caller
`CALLER_SANDBOX_WORKER` with its session token, once in each execution whose scope lists a family. Its account therefore
has to be allowed to invoke both services, and it gains read access to the datasets' storage and none to the registry.
`ResolveSession` needs no change to admit the worker. The rpc declares no caller, because it is the rpc that admission
itself is derived through, and what may reach it is the right to invoke the auth service
([`rpc-authorization.md`](rpc-authorization.md) §"Default-deny is enforced at the interceptor across the whole server").
The auth service's other rpc, `GetAccess`, stays closed to the sandbox account, because it admits the web tier alone.
From the answer the worker learns its session's Project and data scope, and with them the Analysis's id, which the same
answer carries.

A session's reads do not outlast its access. In an execution whose map holds dataset files, the worker resolves the
session again before each guest launch, and a session that no longer resolves gets no launch. Only a launched guest can
ask for a file, and a launch lasts no longer than one command may. [`sandbox-worker.md`](sandbox-worker.md) §"A
session's files are read through the file channel" owns that check, what it costs, and what each failure at the start of
an execution leads to.

#### Files are served as they are, and masked data stays behind an rpc

Data whose visibility depends only on the data scope is served as files. Data that a ClinVar mask hides stays behind an
rpc. The file channel hands out a file's bytes as storage holds them, and a mask has to be applied to what an answer
contains, differently from one session to the next ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §"What a masked
answer hides"). ClinVar's records are the example: they reach the agent only as an rpc's answer, so one path serves a
session with a mask and a session without one. The literature store is behind rpcs as well, because what an Analysis may
read of it is meant to depend on its institution's licences ([`rpc-authorization.md`](rpc-authorization.md)), and a
payload too large for one message is streamed, as the hatch already streams a paper's markdown
([`sandbox-worker.md`](sandbox-worker.md) §"The hatch is the capability boundary").

A family's annotation tables are the case this rule does not reach. They are files, some of their columns repeat
ClinVar, and the channel serves them as stored. Whoever prepares the tables for an evaluation session empties those
columns at the mask's positions before the tables are registered.

Reference data stands beside these. It is neither a family's file nor registry data, so the data scope does not govern
it, and every session reads it as files (§"Reference data is served to every session"). Nothing of a session changes
what a reference resource serves.

PanelApp Australia's gene panels are reference data. An rpc that answers for one gene cannot serve the agent's questions
about panels, because those run across genes. Listing the genes of the hereditary spastic paraplegia panel would take
one call for each of thousands of genes, and over a table of all panels it is one query. So a weekly job writes the
panels as snapshots, each under a stamp of the time it was taken, and changes none of them afterwards
([`evidence-interfaces.md`](evidence-interfaces.md#the-refresh-job-also-writes-a-snapshot-of-panelapp-australia)). The
worker serves every session the newest one ([`sandbox-worker.md`](sandbox-worker.md#reference-data)). The ClinVar mask
has nothing to hide in the panels, which are PanelApp's records about genes.

Illumina's precomputed SpliceAI2 scores are reference data for the same reason. `Splice.PredictSpliceAi2` answers for
one variant
([`evidence-interfaces.md`](evidence-interfaces.md#goal-does-the-variant-disrupt-splicing-and-what-does-the-product-become)),
and a question about the scores of many variants at once, such as every candidate of a family, is one query over a
table. So the worker serves every session the score table that the evidence service answers from. The mask has nothing
to hide there either, because a score is a prediction from sequence.

#### The worker checks every file

Before the map holds anything, the worker asks storage for the metadata of each file's object. It then checks each file
in the answer, the indexes like any other:

- **It lies in the storage of the session's Project**, in the tier this deployment reads. The Project is the one the
  auth service resolved. A record that points into another dataset's storage is a fault in the registry, and the sandbox
  account may be able to read that storage too. The worker reads no object whose location has not passed this check, so
  such a file is never served, and the check is what reports it by name.
- **Its object name is a plain path**, with no `..` and no empty segment.
- **It exists in that storage as an object.** A missing index fails here, as a missing table does.
- **Its guest path has the form that the contract fixes**, a plain path under `/data`. The worker receives finished
  paths and never sees the ids and file names they were built from, so it checks each path where it is used. Whether
  those ids are path-safe and those names acceptable is the sample metadata service's check (§The guest layout).
- **No two files have the same guest path.**

For each file that passes, the worker notes the version of the object. Storage numbers every version of an object, and
calls the number the object's generation
([object versioning](https://docs.cloud.google.com/storage/docs/object-versioning)). A read can ask for one generation
([`objects.get`](https://docs.cloud.google.com/storage/docs/json_api/v1/objects/get)), and every read of the execution
asks for the one in the map. The bytes that the agent reads from a file are therefore those of one version for the whole
execution. Without that, a file that a pipeline replaces during a turn could be read partly before the replacement and
partly after it, and a tool could decode the mixture without an error. Where the dataset's storage does not keep the
versions that a replacement supersedes, a read of the mapped version fails once the object has been replaced, and the
tool that asked gets an error. The file then stays unreadable for the rest of the execution, which the sandbox job's
task timeout bounds (§"Each execution reads the registry again"), and the next execution maps the new version.

If any check fails, the start of the execution fails, and the map stays empty. The failure names the check and the file
set's id, and never a storage location, so it can be shown to a curator as it is. Admitting the files that passed and
leaving out the one that failed would be the quieter choice. A session that silently lacks one file would lead the agent
to conclude that the family has no such data, which is a wrong answer that looks right.

The cost is that one faulty registration stops a turn. A record whose index was never written, or two active CRAMs for
one sample, stops every Analysis whose scope lists that family until someone corrects the registry or the storage.

A file set outside the session's data scope never reaches these checks, because the sample metadata service leaves it
out of its answer without a trace. What a session may read was chosen when the Analysis was created, so leaving a file
out is the scope at work. A record that points at a missing or misplaced file is a mistake, and the worker fails so that
someone hears about it.

All of these checks are made on the worker's side of the channel. If the port in the guest did not lead to the channel's
server (§"The worker serves a port of the guest's loopback"), the first sign would come in the middle of the agent's
work. So before the worker takes the Analysis's writer lease, which makes it the one worker that may write for the
Analysis ([`session-store.md`](session-store.md#one-writer-per-analysis)), and starts the agent's run, one launch of the
agent's sandbox reads the first bytes of one file of the map through the port and the server, and the worker compares
them with its own read from storage. Every execution makes this proof, because every map holds a file. The reference
genome is served to every session, so the map of a scope that lists no family still holds the genome's two files. Once
the map is written, the worker refuses one without any file as a fault, so the proof always has a file to read. A failed
proof ends the start as a fault and says how far the read got
([`sandbox-worker.md`](sandbox-worker.md#what-a-failure-at-the-start-leads-to)).

#### The map holds single objects

The obvious design admits directories. A family's files often lie together, so one entry for a directory of the storage
would carry them all, and the worker would need no list of files.

It breaks on what else a directory holds. Here are four directories of the toy dataset's storage, the last of which
holds documents that the site keeps beside its data and that no record names:

```
tables/genome/fam-19/    family f-7's genome tables
tables/genome/           every family's genome tables
cram/                    every family's CRAMs, two of them f-7's
notes/                   the site's own documents
```

An entry for `tables/genome/fam-19/` would be harmless. An entry one level up would hand the agent every other family's
tables, and nothing about a directory says which level is safe, today or after the next upload.

So each entry of the map is one object. A name that is not in the map does not exist for the guest. The channel lists
the names of the map and nothing of storage, so the guest cannot ask what lies beside one of its files either. A file
set with several files is several entries whose guest paths begin alike.

The cost is one request to storage for each file when an execution starts. For family `f-7` that is 81: the family's 27
files, the two of the reference genome, the three of a PanelApp snapshot and the 49 of the SpliceAI2 score table. How
long those take on the deployment has not been measured, and it is what the ceiling on a session's files has to be set
against.

#### Each execution reads the registry again

The worker asks the sample metadata service once per execution, and the map lives as long as that execution. An
execution serves one turn, or several where each follows the last within a minute (§Background). So the files of a turn
are the family's active file sets as the registry held them when the turn's execution started.

A file set that is registered between two turns is readable from the next turn. A file set registered during a turn is
in `DescribeFamily`'s answer at once, since that rpc reads the registry on every call, and its files can be read from
the next turn. The same holds in reverse for a record that is made inactive during a turn, and for a sample that the
registry moves out of the family: their files stay readable until the execution ends.

Turns that follow each other within a minute share an execution, so an execution can grow old. The sandbox job's task
timeout, set in [`infra/__main__.py`](../../infra/__main__.py), bounds it. No file stays readable for longer than that
after the registry stopped offering it.

#### Reference data is served to every session

Some data that the guest's tools need belongs to no family and no Project, and is not sensitive. The reference genome
that a CRAM is decoded against is one case: `samtools` cannot read a CRAM without it, and the guest has no route to a
place to fetch it from. PanelApp Australia's public gene panels are another. An agent looks genes up in them whatever it
is working on, and it reads them as two tables of a snapshot (§"Files are served as they are, and masked data stays
behind an rpc"). Illumina's precomputed SpliceAI2 scores are the third, read as tables in the same way. The reference
data is the data of this kind that the worker serves. The deployment holds it as objects in its resources bucket, and
the registry records none of it. The bucket holds more than the reference data, such as the tables and stores that other
services load, and the guest reads none of the rest.

The obvious rule serves the genome beside a family's files and in no other session, since only a family's CRAM is
decoded against it. That rule spares an execution without a family the genome's checks. It breaks on the other
resources, because nothing ties reference data to a family's files. The PanelApp snapshot is as much use to the
classification of one variant as to a case analysis, and so is the score table. Under the obvious rule, whether an agent
could read the panels would depend on a list of families that has nothing to do with them.

So the data scope does not govern reference data, and the worker enters it in every session's map. The scope decides
which families' registry data a session reads, the records and the files alike, and it decides nothing else. A data
custodian who asks what an agent reads of the registry is therefore still answered by the scope alone, and no list of
families changes what a session reads of the reference data.

The worker serves a short list of reference resources, which its code states
([`session_files.py`](../../themis/services/sandbox_worker/session_files.py)), and one module says what a resource is
([`reference_data.py`](../../themis/services/sandbox_worker/reference_data.py)). Each resource has a directory of its
own under `/reference` in the guest, outside `/data`, where every directory is a family's. It also has a directory of
its own in the resources bucket. When an execution starts, after the files of the scope's families have passed their
checks, the worker asks storage whether it can read the bucket, and then asks each resource which files it has for the
session. The worker holds each file to the resource's two directories and to a plain name, so a resource can neither
serve another object of the bucket nor take a name outside its own directory. It checks that the bucket holds each file
as an object and notes its version, as it does for a family's file. The map holds these objects and nothing else of the
bucket, and the guest reads them through the same channel as a family's files.

What a resource serves depends on nothing of the session, so it never depends on the data scope. The worker tells a
resource nothing about the session, which makes the rule hold whatever a resource does. The worker serves every session
the newest PanelApp snapshot ([`sandbox-worker.md`](sandbox-worker.md#reference-data)).

The reference genome is the same for every session and every Project. It is the Broad Institute's
`Homo_sapiens_assembly38.fasta`. Its guest path is `/reference/broad-hg38/genome.fa`, and its index has the path
`/reference/broad-hg38/genome.fa.fai`. The two objects lie in one directory of the resources bucket. A CRAM that was
written against another assembly is served all the same, and decoding it fails.

A PanelApp snapshot is three files: `panels.parquet`, `entries.parquet` and `manifest.json`. In the bucket each snapshot
has a directory that its stamp names. In the guest the three files always lie in `/reference/panelapp-australia/`,
whichever snapshot the session reads
([`panelapp_australia_snapshot.py`](../../themis/reference_data/panelapp_australia_snapshot.py)). A script that the
agent saved in one turn therefore finds the tables under the same paths in the next, and the manifest says when the
snapshot was taken.

The SpliceAI2 score table is 49 files in a session: 47 Parquet files of scores, which are one of single-base
substitutions and one of insertions and deletions for each chromosome that has such a file, a Parquet file of gene
intervals, and the manifest. In the bucket the table lies under a prefix that its release and its build name
([`reference-data.md`](reference-data.md#the-spliceai2-score-table-is-built-outside-themis)), together with a record of
where it was copied from, which no session is served. In the guest the files lie in `/reference/spliceai2-scores/`, with
the same names whichever build the deployment reads. The build is pinned once in the code, for the worker and the
evidence service alike. The agent's query and `Splice.PredictSpliceAi2` therefore read the same rows, and a score that
the agent finds in the table is the score that the rpc would answer with.

Serving reference data to every session costs every execution something at its start, including an execution whose agent
opens no file. The worker checks the reference data, starts the file channel's process, and proves the file channel with
one guest launch (§"The worker checks every file"). The checks are one request to storage that shows the resources
bucket can be read, one listing of the snapshots, and one request for each file, of which the genome has two, a snapshot
three and the score table 49. The listing is a single request as long as storage answers it in one page. The proof adds
two reads of the first bytes of one file, the guest's through the channel and the worker's own. One check session on the
development deployment gives a first reading of the process's start, at 0.33 s (§"What the channel costs"). How long the
checks and the proof's launch take there has not been measured (§Open questions).

A fault in the reference data also stops every start. The resources bucket may refuse the worker, lack a file of a
resource, or hold no complete PanelApp snapshot. A bucket without the pinned score table lacks the files of a resource,
so an environment's bucket has to hold the table before its worker runs the code that serves it. Its snapshots may also
be in a state that the worker cannot choose from, with a manifest in a directory whose name is not a stamp, or with more
snapshots than the worker lists. In each case no execution gets past its start until the deployment is repaired, and
that includes the executions of sessions that would have opened no file. The worker ends such a start as a fault and
records the reason in the session store. The session's message stays unread, and nothing starts another execution for it
until the curator's next message does ([`sandbox-worker.md`](sandbox-worker.md#what-a-failure-at-the-start-leads-to)).

The guest image carries the tools for these reads. It has `pysam`, with which the agent's code reads a CRAM or a
compressed VCF by region through its index, and it has the distribution's `samtools`, `bcftools` and `tabix` beside the
library for convenience. [`sandbox-worker.md`](sandbox-worker.md) §"The guest's world is assembled at build time"
describes the rest of the guest's fixed environment.

### The guest reads its files through a channel that the worker serves

The map says what a session may read. This section decides how a file's bytes get from storage into a process in the
guest, which has no credential and no network that leads anywhere.

The obvious answer puts the files into the guest's file system. Every tool opens a path. So the worker would mount the
storage of the session's Project and bind each file of the map into every launch at its guest path, and nothing in the
guest would need to know that the bytes come from storage. The guest would also get the kernel's page cache, which keeps
what one command read for the next.

It breaks on how a mount reads on the platform. A mount that fetches only what a tool asks for gets its reads from the
kernel in pieces of 128 kB, and the platform does not let a container raise the setting behind that size. Measured on
the development deployment, a turn's queries over a family's tables still fitted the time that one command gets, and a
forward read of a dataset's file ran at about 10 MB/s. The mount lost on those forward reads and on what it takes to run
mounts inside the job (§"A mount of the storage, with each file bound into the guest").

So the files stay out of the guest's file system, and the guest reads them by HTTP range requests. An SQL engine and the
genomics tools already read a file that lies on a server in this way: they ask for the ranges that they want, in the
sizes that they choose. The requests go to a server on the trusted side, which answers on a port of the guest's own
loopback interface. This doc calls that path the file channel. Like the guest's other exits
([`sandbox-worker.md`](sandbox-worker.md)), it ends in trusted code that holds the credential and decides what a request
can reach.

The server is the sandbox worker's, and it does not run in the worker's own process. That process holds the session
token and the credential that model requests carry, and the server parses requests that model-written code composed. So
the worker starts a second process for each execution, the file channel's process, and gives it the session's map and
none of those credentials. The process reads storage with the sandbox account's token, which it gets by itself, as any
process in the job can. [`sandbox-worker.md`](sandbox-worker.md) §"The file channel's server runs in a process of its
own" owns that decision, with what the separation does not cover, and it says how the process starts, stops and dies.
Where this doc says that the worker serves the channel, the server in that process is what answers.

Follow one read of family `f-7`'s variant table by the SQL engine:

```mermaid
sequenceDiagram
    participant E as SQL engine, in the guest
    participant W as file channel's process
    participant O as ds-a's storage
    E->>W: GET /data/f-7/annotation-tables-57/variants.parquet<br/>Range: bytes=8388608-10485759<br/>on a connection to the port on the guest's loopback
    Note over W: the path is in the session's map, for<br/>tables/genome/fam-19/variants.parquet, version 2203
    W->>O: that range of that version of the object,<br/>with the sandbox account's token
    O-->>W: 2 MiB
    W-->>E: the 2 MiB
```

The engine asked for a range of a file that it knows by its guest path. The server turned the path into an object and a
version, added the account's credential, and passed the bytes back. No process in the guest stands between the engine
and the server, and §"The worker serves a port of the guest's loopback" says how a server outside the guest comes to
answer on a port inside it.

#### What the guest can ask for

A request names a file by its guest path, and it may name one range of the file's bytes. The channel answers with those
bytes, or with the file's size where the request asks only about the file. Under one reserved name it lists the map's
guest paths, which the agent knows from the family's description. It serves nothing else. It has no request that writes
and none that asks storage what lies beside a file, and a request carries nothing besides the path and the range. The
channel's server holds every request to this form
([`file_channel.py`](../../themis/services/sandbox_worker/file_channel.py)).

Nothing in a request names storage. The guest path is a key into the session's map, and the server never makes it part
of a location: it looks the path up exactly as it was sent, and reads the object that the map holds for it. A name that
matches no key is answered as a file that does not exist. The answer is the same whether storage holds an object of that
name, a file of another family, or nothing. §"The file channel is a read by name" shows what this excludes and on which
conditions.

The server makes the read from storage itself, with the token of the account that the sandbox job runs as. A process in
the job gets that token from the platform's metadata server, which the guest has no route to, and the token never
crosses to the guest. What comes back is the file's bytes or a status, with the file's size and the object's generation
as a validator. What storage said about a failed read stays in the job's log, as the hatch keeps an upstream's own error
text from the guest ([`sandbox-worker.md`](sandbox-worker.md) §"The hatch is the capability boundary").

#### The worker serves a port of the guest's loopback

The engine and the genomics tools speak HTTP over TCP, so the channel has to appear in the guest as a TCP port. The
guest's network namespace has one interface, its loopback, which reaches only the processes of the same launch. A TCP
connection lies inside one network namespace. A server that listens in the container's own namespace, where the worker
and the file channel's process run, therefore cannot be reached from the guest, whatever address the guest dials.

The obvious answer is a process in the guest that listens on the port and copies each connection's bytes to a Unix
socket, which the worker has put into the guest as it puts the guest's other exits there. That works, and §Alternatives
considered weighs it. It also puts a copy of every byte between a tool and the server, made by a process that the
agent's code can stop.

It is unnecessary because of one property of sockets. A socket belongs to the network namespace in which it was created,
whichever process holds it afterwards. So the listening socket is created inside the guest's namespace, and the file
channel's process holds it. The sandbox library does this for every launch of a sandbox that is built with a port
forward ([postern, port forwards](https://github.com/populationgenomics/postern#port-forwards)):

```mermaid
sequenceDiagram
    participant W as sandbox worker
    participant P as sandbox library, in the worker
    participant H as port opener, on the host side
    participant G as guest
    participant F as file channel's process
    W->>P: launch this command, with this token
    P->>G: start the guest, and hold it before its first program
    P->>H: open the channel's port in this guest's network namespace
    H-->>P: the listening socket
    P->>F: the listening socket of this launch, with the token
    P->>G: run
    G->>F: connections to the port on the guest's loopback
    Note over G: the command ends
    P->>F: this launch has ended
    Note over F: closes the launch's connections and its<br/>listening socket, and records what it served
```

The library starts the launch and holds the guest before the guest's first program runs. A small program of the
library's, the port opener, then joins the guest's network namespace from the host side, opens a listening socket on the
channel's port and passes it back. The library hands the socket over at the control socket, a Unix socket on the host at
which the file channel's process listens, and only then lets the guest run. From there the channel's server takes the
guest's connections from that socket itself
([`channel_sandbox.py`](../../themis/services/sandbox_worker/channel_sandbox.py)).

No process in the guest is part of the path, and nothing in the guest listens on the port. The listening socket exists
before any code of the guest runs, so the agent's code cannot take the port first, and a second listener on the same
port is refused. The agent's code can stop nothing that the channel depends on. The bytes on a connection are still
untrusted: every connection on the socket comes from a process in the guest, and the channel's server treats each
request as written by untrusted code (§"What the channel costs").

Each launch has a network namespace of its own, so each launch has a listening socket of its own. Every connection on a
launch's socket therefore belongs to that launch, and what the server counts on the socket is what it served that
launch. When a launch ends, the library closes the connection over which it handed the socket, and the server then
closes the connections that it took from the launch's socket, the reads from storage behind them, and the socket. It
needs to be told, because a namespace that goes away does not close a socket that was created in it.

A request that the server has sent to storage can outlast its launch, because it cannot be ended before storage begins
its answer: the storage client gives no handle to a request until the answer's head has arrived. The server does not
hold the end of a launch for such a request. It counts the request as one whose reader left, and the thread that waits
for storage ends when the answer comes or the request runs out of time, which it does within the time that one command
may run.

The port is forwarded into the launches that run the agent's commands, and into no other launch. The file tools and the
worker's own git launch from sandboxes that were built without the forward, so nothing answers on the port there, and
those launches pay nothing for it.

The design depends on the platform letting a process join a guest's network namespace. The port opener runs as the user
that the guest's launcher runs as, which owns the guest's namespaces, so the worker needs no privilege for it that it
does not already use to launch a guest. At the start of every execution, once the file channel's process serves, the
worker runs the library's self-test on the sandbox that has the forward. The self-test's one launch opens the port and
hands its socket over, so a worker on a platform that refuses the join stops before it starts the agent's run
([`sandbox-worker.md`](sandbox-worker.md#the-start-and-the-shutdown-of-an-execution)).

A launch of the agent's commands pays for the forward with one more short-lived process and the wait for it, before the
guest runs. One reading shows the size of that cost. The self-test of the sandbox with the forward, which makes one
trivial launch through the forward, took 0.01 s in a check session on the development deployment (§"What the channel
costs"). What the forward adds to the start of a launch of the agent's commands has not been measured by itself (§Open
questions).

A hand-over says which launch its socket is for. The worker gives each launch a token, the library passes the token on
with the socket, and the server reads it ([`launch_token.py`](../../themis/services/sandbox_worker/launch_token.py)).
The token names the span of the session's trace under which the launch started, or says that the launch has none. The
server serves each launch on the launch's own socket, so several launches with the forward can be in progress at once.
It counts a launch's requests on that launch's socket and records the counts as a span of that launch,
`sandbox.file_requests`, under the span that the token names. A launch whose token names no span is served like any
other and leaves no span. Tool calls run side by side, with up to four guests at once, so launches with the forward
overlap as a matter of course ([`sandbox-worker.md`](sandbox-worker.md#at-most-four-guests-run-at-once)).

The token is a label and no credential. The library does not check it, and whatever can reach the control socket can
send any token, so the control socket lies in a directory that only the worker's user can enter. A token in none of the
forms that the worker writes is a defect in the worker's code. The file channel's process ends on one, and its end ends
the execution ([`sandbox-worker.md`](sandbox-worker.md#a-file-channel-process-that-dies-ends-the-execution)).

The library lets the guest run once the socket is queued at the control socket, whether or not the server takes it there
or takes connections from it. A server that took none would leave every read in the guest waiting, and no launch would
fail. The read that the worker makes through a guest before it takes the writer lease is what shows that the server
serves (§"The worker checks every file").

#### What the agent is told

The agent is told the guest path of each file, in the description of its family, and one base address. A file's address
is the base followed by its guest path. The base is the same in every launch of every session, so the agent's
instructions state it once. No family's description lists a file of the reference data. Those paths are the same in
every session, so the skill that uses a reference resource says where the agent finds it. For the reference genome that
is the genome's address. For the PanelApp snapshot it is the names of its two tables in the SQL helper and the address
of its manifest. For the SpliceAI2 score table it is the names of its three tables in the SQL helper with their columns,
the cut at 0.05, and what a missing row means for each kind of variant. The skill for the table,
`reading-spliceai2-scores`, states those facts and no way of using them.

#### How the tools read

The SQL engine reads a file at an HTTP address with its `httpfs` extension
([DuckDB 2.0, `httpfs`](https://duckdb.org/docs/2.0/core_extensions/httpfs/overview.html)). The engine's Python package
does not include the extension, and the guest has no route to a place to download one from. So the guest image carries
the extension, fetched when the image is built and pinned by checksum, and the SQL helper loads it from the image (§"The
SQL engine is told the job's limits"). To open a file the engine asks for its size. For a Parquet table it then reads
the footer and, for each group of rows, the ranges of the columns that a query names
([`parquet_reader.cpp`](https://github.com/duckdb/duckdb/blob/v2.0.0/extension/parquet/parquet_reader.cpp#L239-L243)).
It cuts a long range into blocks of at most 2 MiB
([`settings.json`](https://github.com/duckdb/duckdb/blob/v2.0.0/src/common/settings.json#L919-L923)) and fetches several
blocks at a time, on a pool of threads that it keeps for input and output
([I/O](https://duckdb.org/docs/2.0/data/io.html)). Each block is one request to the channel.

`samtools`, `bcftools`, `tabix` and `pysam` read through one library, htslib, which takes an address wherever it takes a
path. It looks for a file's index by itself, at the file's address with the index's suffix added, and the index is
served there as a file of the map. It reads the reference genome of a CRAM from an address in the same way:

```
base=http://127.0.0.1:<port>
samtools view -T $base/reference/broad-hg38/genome.fa $base/data/f-7/s-712/s-712.cram chr2:166000000-166005000
```

To move to another place in a file, htslib ends its request and opens a new one that starts at the new place and has no
end. Only where the new place lies less than 1 MB ahead does it read on to it
([`hfile_libcurl.c`](https://github.com/samtools/htslib/blob/1.24/hfile_libcurl.c#L915-L929)). So a read of many
scattered regions costs one request for each, and the server regularly sees a client leave in the middle of an answer.

A tool that takes a path and no address cannot read through the channel. The pipeline's notes in set `57`, `tables.md`,
are a case: a pager or a text search opens a path. For such a tool, the agent's code asks the channel for the file, or
for the part of it that the tool needs, with `curl`, which the guest image carries for this, or with an ordinary HTTP
request from Python. It writes the bytes into the guest's own space and runs the tool on that copy. The guest's own
space is its temporary directory and the workspace, and both are held in the job's memory, which is 8 GiB for everything
in the job. A file that is larger than what the job can spare, as a genome's CRAM is, cannot be copied. It can be read
only by a tool that reads through the channel, region by region.

#### What the channel costs

Nothing keeps a file's bytes from one command to the next. Every command of the agent is a new process in a new guest,
and the server holds no copy of what it has passed on, so a query that repeats an earlier one fetches the same ranges
from storage again. Within one process the engine keeps the blocks that it has read. Its source allocates them under the
engine's own memory limit
([`external_file_cache.cpp`](https://github.com/duckdb/duckdb/blob/v2.0.0/src/storage/external_file_cache/external_file_cache.cpp#L339-L343)),
and it keeps them only where the channel's answers allow a client to keep them. They do, because the bytes of a mapped
version never change. What a repeated query costs a turn is one of the open questions. If it proves too much, the remedy
is a cache in the file channel's process, in front of storage, with its memory taken out of the job's allowance (§"The
SQL engine is told the job's limits"). No cache is built ahead of that measurement, because a cache of a guessed size
takes memory from the engine for a need that nobody has seen.

The guest can read its files as often as it likes. An rpc that the agent may call needs a cap on what one call can start
and pacing across calls ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §Security), and the channel is held to the
same rule. One request reads at most one file, and the server holds none of it. The server serves a fixed number of
connections at once, over all the launches in progress, so a loop in the guest waits behind that number. The server's
request to storage is bounded as a whole until its answer begins, retries included, below the time that one command may
run. A reader that pauses during a response is waited for until its launch ends, when the server closes every connection
of the launch. The genomics tools pause whenever their buffer is full, so a shorter limit would cut them off. The values
are in the worker's `file_channel.py` and `object_storage.py`. Within those bounds a loop can still make the server read
from the site's storage for as long as a launch lasts, at whatever the storage's owner pays for reads.

Trusted code parses requests that untrusted code wrote, and the design bounds what a request can do there. The form of a
request is small: a read or a question about a file, one path, at most one range. The path is only compared with the
keys of the map and never interpreted. And the server reads the head of a request up to a fixed size and for a fixed
time in total. It refuses a larger head, and it closes a connection whose head does not arrive in that time. A flaw in
that parsing would still be worth more to an attacker than a flaw anywhere in the guest, because the code runs on the
trusted side. The design limits what lies beside the parser there. The server runs in the file channel's process, which
holds the session's map and the sandbox account's token, and holds neither the session token nor the credential that
model requests carry ([`sandbox-worker.md`](sandbox-worker.md#the-file-channels-server-runs-in-a-process-of-its-own)).
That process runs as the worker's user, so the separation covers a flaw that discloses the process's memory and does not
cover a flaw that runs code in it. The guest's other exits are placed differently. The hatch's rpc server reads bytes
from the guest inside the worker's own process, and the two git services read them in processes with a scrubbed
environment.

Every byte that a tool reads crosses one more process than a read from a file system would, which is the file channel's
process. That process shares the job's CPUs with the tool that decodes what arrives, which is the SQL engine with its
four threads or a reader built on htslib. That sharing is why one CPU is too few for a guest's reads. On a job of 1 CPU,
a tool that read through the channel waited for the CPU about half the time. This was measured on the development
deployment with a fixed workload of ten commands, sent twice to a job of 1 CPU and twice to a job of 2 CPUs, each with 4
GiB. The tool's own CPU seconds, its requests and its bytes were the same on both jobs, so the tool did the same work
and only its wall time differed. The table gives the mean wall time of eight of the ten commands, and of all ten
together.

| Command                                        | 1 CPU  | 2 CPUs |
| ---------------------------------------------- | ------ | ------ |
| A filter that returns rows with nested columns | 9.6 s  | 5.0 s  |
| A scan that decodes a list column              | 4.9 s  | 2.8 s  |
| A join                                         | 11.6 s | 7.6 s  |
| A group-by                                     | 2.1 s  | 1.5 s  |
| A count over a region of a CRAM                | 1.24 s | 0.84 s |
| A decode of a region of a CRAM                 | 8.5 s  | 6.0 s  |
| One forward read of 1 GiB                      | 4.6 s  | 4.9 s  |
| A fetch of a small region                      | 0.21 s | 0.21 s |
| All ten commands                               | 47.8 s | 33.0 s |

The four queries gained, and so did both commands on a CRAM region. The forward read of 1 GiB and the fetch of a small
region did not gain. In the same time, parallel reads of regions of a genome VCF carried about twice as many bytes
through the channel on 2 CPUs as on 1. Two further pairs of measurements, each over a longer piece of the agent's work
on a job of each size, gave 57 to 63 ms per request to the channel on 1 CPU and 32 to 35 ms on 2. What the second CPU
adds to the price of an execution has not been measured.

All of these figures come from a heavier path than the design's. When they were taken, a process in the guest carried
every byte between the tool and the server, as in the alternative of a relay inside the guest (§Alternatives
considered), and the server ran inside the worker's own process. Each byte crossed three processes where the design has
two. So the figures bound the design's cost from above, and they do not show how much of the second CPU's gain remains
without the relay. The same workload on the design's own path is among the open questions.

The design's own path has one reading so far. It was taken on the development deployment on 18 November 2026, in one
check session, which read a range of 256 MiB of the reference genome through the channel three times. The three reads
ran at 81 to 84 MB/s, and about 2% of the time that their requests took went to the server's writes to the guest's
connection. The same check with the server in the worker's own process read at 81 to 86 MB/s, so the second process did
not change the rate of a forward read. The rate is lower than that of the table's forward read, which covered 1 GiB in
4.9 s in another workload. The two were taken under different conditions, and no measurement here explains the
difference.

The same session gives the first figures for what the second process costs. The worker's start of the file channel's
process took 0.33 s, from the spawn until the process said that it served. The self-test of the sandbox with the forward
took 0.01 s. The process states the peak of its resident memory when it exits, and it stated 82 MiB. The job in that
session had 4 GiB, and its memory read 3.66%, against 2.35% with the server in the worker's own process, which puts the
second process at roughly 50 MiB of the job's memory in that comparison. Each figure is from one session, so it shows
the size of an effect and says nothing of its spread. Three range reads are also a light load for the process's memory.
The SQL engine keeps up to 20 requests open at once (§"The SQL engine is told the job's limits"), and what the process
holds then has not been measured.

DuckDB 2.0.0 also reads a nested column wastefully. It leaves a field of a struct column, or a list column, out of the
ranges that it plans for a group of rows, and the first access to such a column then makes one read of 1,000,000 bytes
in each group ([duckdb/duckdb#27680](https://github.com/duckdb/duckdb/issues/27680)). Counted on a laptop over a local
copy of one family's variant table, a filter that reads 12 columns, one of them a field of a struct column, asked for
about 200 MB. Of that, 90 MB came from this fallback, where the field takes about 11 kB in each of the table's 90
groups. Over the channel each of those reads is a request. What these costs come to beyond the workload above is among
the open questions.

#### What the channel gains

With the channel, the guest's network leads nowhere and the guest holds no credential, as with a mount. The worker makes
no mount inside its container, a practice that the platform's contract names as unsupported
([container contract](https://docs.cloud.google.com/run/docs/container-contract#limited_file_system_mounts_from_inside_containers)).
The storage's names stay on the trusted side, where a file bound from a mount shows the name of its object and of its
storage in the guest's mount table. A file is read in one version for a whole execution. And a tool's requests reach
storage in the sizes that the tool chose.

The channel does not spare the worker a process to supervise. A mount has its file system process, and the channel has
the file channel's process, and either can die under a launch. What the worker does when the file channel's process dies
is decided in [`sandbox-worker.md`](sandbox-worker.md#a-file-channel-process-that-dies-ends-the-execution).

#### Two templates name a Project's storage and its registry project

Two components have to turn a Project into a name at the site. The worker needs the storage of the Project's dataset, to
read from it. The sample metadata service needs the Project's name in the registry, to ask about it (§"One service reads
the registry"). Each reads one setting of the deployment. A setting is a template with one placeholder, and the
placeholder stands for the Project's id, which is its dataset's name ([`access-control.md`](access-control.md)). One
template gives the storage of a Project's dataset, and the other gives the Project's name in the registry.

Take a site that keeps the test tier of dataset `ds-a` in the storage `gs://site-ds-a-test` and under the registry
project `ds-a-test`. A deployment that reads the test tier has these two settings, written here with `<project>` for the
placeholder:

```
the storage of a Project's dataset       gs://site-<project>-test
a Project's name in the registry         <project>-test

Project ds-a                             gs://site-ds-a-test     registry project ds-a-test
Project ds-c, added to the ACL later     gs://site-ds-c-test     registry project ds-c-test
```

The obvious form has a third setting for the tier, and a second placeholder for it in each template. A site could then
move a deployment to another tier by changing one value. That form assumes that a site's names treat its tiers alike,
and they need not. Suppose the same site keeps the main tier of `ds-a` in `gs://site-ds-a-main` and under the registry
project `ds-a`, with no suffix. No registry template with a tier placeholder yields both `ds-a-test` and `ds-a`. CPG's
names are of this kind ([`access-control.md`](access-control.md) §"The agent reads its Project's dataset as files"). So
the tier is part of each template, spelled as the site spells it for the tier that the deployment reads, and it is not a
setting of its own. The configuration carries the site's rule as it reads for that one tier, and no list of datasets.

The sandbox worker reads the storage template. It checks that every file location lies inside the storage that the
template yields for the session's Project, and it reads a family's files from that storage and from no other (§"The
worker checks every file"). The sample metadata service reads the registry template. The web tier reads the storage
template too, on the browser's path: it reads a sample's aligned reads for a browser only where they lie inside the
storage that the template yields for the Analysis's Project ([`access-control.md`](access-control.md) §"The web tier
serves a family's reads to a member of the Project"). The worker and the service each fail at startup when their setting
is absent or lacks the placeholder, and the web tier fails the first request for a sample's reads, because a template
without the placeholder would give every Project the same name. A Project that the site adds to the ACL therefore needs
no deploy of Themis: the next session's Project fills in the same two templates.

Both settings are plain stack configuration, and each reaches its service as an environment variable. Neither is a
credential, so neither needs encrypting. A tracked stack file is mirrored publicly, and a stack's configuration names no
dataset ([`deployment.md`](deployment.md) §"State, secrets and confidential configuration"). A template names no dataset
either. It does show the mirror's readers the site's rule for naming a dataset's storage and its registry project, and
that is accepted.

The cost is that a dataset whose names break the site's rule cannot be a Project. §Alternatives considered weighs the
form that could hold one.

### The SQL engine is told the job's limits

The agent queries a family's tables with an in-process SQL engine, and that engine sizes itself for the machine it sees.
The sandbox job has 4 CPUs and 8 GiB of memory, which the worker, the harness that runs the agent loop
([`agent-harness.md`](agent-harness.md)), the file channel's process and up to four guests share. Both figures are
starting points that have not been measured ([`sandbox-worker.md`](sandbox-worker.md#the-jobs-memory-and-cpus)). A
process in the job does not see that machine. Measured on a job of 1 CPU and 2 GiB, a process saw 5 CPUs and 4 GB of
memory. On a job of 1 CPU and 4 GiB the guest reported 5 CPUs and a `MemTotal` of 4,009,944 kB. On a job of 2 CPUs and 4
GiB the guest reported 5 CPUs as well, and it found no CPU limit in its control group at either CPU count. So what a
process saw followed neither the job's memory nor its CPUs on any of the three jobs. What a guest sees on a job of 4
CPUs and 8 GiB has not been read, and the design does not depend on it. Whatever memory a process sees, a guest has only
a share of the job's. Left to its defaults on the job of 2 GiB, the engine in the guest ran 5 threads, set its memory
limit to 3.0 GiB, which was more than that whole job had, and put its spill directory inside its working directory. In
the guest that directory is the Analysis's repository.

So the guest gives the engine its settings explicitly. A helper in the guest's SDK, `themis.agent.sql.connect()`, opens
the connection ([`sandbox-worker.md`](sandbox-worker.md) §"The guest's world is assembled at build time"). It sets 4
threads, a memory limit of 2 GB, a spill directory under the guest's temporary directory, and a cap of 1 GB on what the
engine spills. It loads the extension with which the engine reads over HTTP from its place in the guest image (§"How the
tools read"). It also turns on the engine's cache of Parquet footers, and then it locks the configuration. Before the
lock it sets `lambda_syntax` as well, because the engine refuses a lambda written with an arrow (`x -> x + 1`) unless
that setting allows it, and the engine's error suggests a `SET` that the lock would refuse.

The cap is there because the guest's temporary directory is held in memory. What the engine spills therefore counts
against the job's memory, together with what the engine holds, the harness and everything else in the job. Everything
else is the interpreter and the other processes of each guest that is running, the worker, the file channel's process
with what it holds while it passes bytes on, the workspace, other files in the guests' temporary directories, and the
memory that the engine uses outside its memory limit, such as its cache of Parquet footers. A copy of a file that the
agent's code fetches for a tool lies in the temporary directory or the workspace, so it belongs to the rest as well. The
blocks of a remote file that the engine keeps do not, because the engine holds them under its memory limit (§"What the
channel costs").

The job's memory is therefore spent by a budget of four lines: the engine's memory limit, the cap on its spill, an
allowance for the harness, and an allowance for the rest.

```
the job's memory: 8 GiB, which is 8.6 GB

┌───────────────────────┬────────────┬─────────────┬─────────────────┬───────────────┐
│ engine's memory limit │ its spill  │ the harness │ everything else │    no line    │
│         2 GB          │    1 GB    │    2 GB     │      1 GB       │    2.6 GB     │
└───────────────────────┴────────────┴─────────────┴─────────────────┴───────────────┘
  one engine at a time    in a guest's  an allowance  an allowance:     room for what
  in the whole sandbox    /tmp, so in                 the worker, the   four guests
                          memory                      file channel's    write to /tmp
                                                      process, up to
                                                      four guests,
                                                      the workspace
```

The engine's two lines take 3 GB and the two allowances another 3 GB, which leaves 2.6 GB of the job's memory without a
line. Nothing enforces an allowance, so the two are estimates until a run with the harness and four guests has been
measured ([`sandbox-worker.md`](sandbox-worker.md#the-jobs-memory-and-cpus)). The lines are constants in code, and a
test of the deployment program holds their sum to the job's memory
([`test_sandbox_job.py`](../../infra/tests/test_sandbox_job.py)), so a larger limit, a larger line or a smaller job
fails the build. Beyond the cap one statement fails with the engine's own error, where an uncapped spill would get the
whole execution killed. A larger cap would only move the failure to the job's limit.

The budget counts the engine once, although up to four guests run at the same time
([`sandbox-worker.md`](sandbox-worker.md#at-most-four-guests-run-at-once)). That holds only because one process in the
whole sandbox has the engine at a time (§"One process holds the engine at a time").

The allowance is an estimate, and nothing holds the rest to it: the workspace, for one, has no ceiling on its size
([`sheaf.md`](sheaf.md) §"Bounding resident memory before hydration"). Each guest that runs beside the one with the
engine adds its interpreter and its temporary files. The file channel adds to the rest in proportion to the requests
that are open. The engine fetches on a pool whose documented default is four threads for each CPU that it sees. The
guest reports 5 CPUs, which makes 20 threads, so up to that many requests are open at once, and each has bytes in flight
in the file channel's process. The process passes on what it reads and keeps no copy. Its one reading is a peak of 82
MiB resident in a session of three range reads (§"What the channel costs"). How much the rest holds while a query runs
through the channel has not been measured, and neither have the worker's own memory and the size of a workspace (§Open
questions).

The engine at its memory limit with its spill at the cap was measured on the development deployment, on a job of 1 CPU
and 4 GiB with the limits above and DuckDB 2.0.0. The tables were read from a file system in those runs and not through
the channel, so the readings show how the engine behaves at its limits and say nothing of the channel's share. A sort of
a whole table into a temporary table filled the spill cap and ended in the engine's out-of-memory error, with the
guest's process at 2.19 GB resident, which is 0.19 GB above the engine's memory limit. During a lookup that also filled
the spill cap, Cloud Monitoring's sample of the job's memory, which it takes once a minute, read 2.82 GiB, and 0.89 GiB
of that was the spill directory. The job ended normally in both cases. None of these readings is the job's peak, which
is still not measured. The sort fell between two of Cloud Monitoring's samples, so it has a figure for the process and
none for the job, and the lookup has one sample of a run that lasted 11 to 15 s.

With the files read through the channel, Cloud Monitoring's samples of the job's memory peaked at about 2.2 GiB across
the measurements of §"What the channel costs". Those samples are a minute apart, like the ones above, so they can miss a
peak. They were taken on a job of 4 GiB that ran one guest at a time and no harness, so they say what the engine and one
guest take and nothing about the rest of the budget. A query that needs more working room than the engine's limits give
needs larger limits, and the job's memory has to grow with them.

The engine is DuckDB 2.0.0. From that version on, the engine issues the reads of a Parquet scan asynchronously, with
several in flight ([release announcement](https://duckdb.org/2026/10/21/announcing-duckdb-200)), which is what lets one
query keep many requests to the channel open. The 1.5 line, which is still supported, makes its reads synchronously.

The number of threads is four. The job has four CPUs, and the engine shares them with whatever else is running, which
can be three other guests. Over HTTP the engine's requests run on its pool for input and output and not on these threads
([I/O](https://duckdb.org/docs/2.0/data/io.html)). So the setting decides how many threads decode and how the memory
limit is shared among them, and the number of requests in flight follows the pool. Whether four threads serve a query
through the channel better than one has not been measured (§Open questions). Four threads share the memory limit, which
comes to 0.5 GB for each. The engine's documentation gives 125 MB for each thread as a minimum, and it recommends 1 to 4
GB, with the upper end of that for work that is mostly joins
([environment](https://duckdb.org/docs/2.0/guides/performance/environment.html)). So 0.5 GB for each thread is above the
minimum and below the recommendation. A statement that joins two large tables therefore has less memory than the
recommendation asks for. What it cannot hold it spills, and it fails if its spill reaches the cap.

The configuration is locked because the engine's own out-of-memory message suggests raising the limit that stopped the
statement. Past its limits the job runs out of memory, and the platform then ends the whole execution, where the engine
would have failed one statement. Once the configuration is locked, code that uses the connection can change none of
these settings. That is also why the helper turns the cache of footers on itself. The tables do not change during an
execution, so with the cache a later query of a file does not read its footer again. The cache holds the footer of every
file that a process opens, for the life of that process, and this memory is outside the engine's memory limit.

The limits belong to a database, so all of this bounds the engine only while the sandbox has one database. The helper
sees to that as well (§"One process holds the engine at a time").

The helper is the one place that holds these settings, and it ships in the guest image with the engine. An agent that
opens a connection of its own gets the engine's defaults, so the skill that guides the agent through a case names the
helper ([`analysis-scenarios.md`](analysis-scenarios.md)). The skill says why the helper has to be used and points to
the helper's module docstring for the rest, which the agent prints in the guest
([`sql.py`](../../themis/services/sandbox_worker/guest/sql.py)). The docstring states the limits, which statements end
in the engine's out-of-memory error or run slowly on a large table, and how the tables are named. A fact about the
engine's behaviour therefore has one copy, beside the code that it describes.

The helper also gives a family's tables their names. An agent's first statement names a table, as `DESCRIBE variants`
does. On a connection that knows no table, that statement fails, and the agent then writes the address of a file into
every query. So before the helper hands out a connection, it makes each table of each of the session's sets a view over
the address of the table's file, under the name that the set's manifest gives the table. A query through a view reads
the same row groups and columns as the same query by the file's address. A family can have several sets, as `f-7` has
`56` and `57`, so each set's views lie in a schema that is named from the family's id and the set's id. The plain name
`variants` exists only where the session has exactly one set. With several sets, a plain name would have to pick one of
them, so the engine reports that no such table exists and lists the schemas that hold one.

The helper has to learn which sets the session has. It asks the channel for the names of the session's map (§"What the
guest can ask for"), finds the sets of annotation tables among those paths, and reads each set's manifest through the
channel. The list comes from the map and not from `DescribeFamily`, because the description follows the registry from
call to call, and the helper must name exactly what the execution can read (§"What crosses to the agent").

The helper names every table of every one of those sets, or it fails and opens no database. A set with some of its
tables named would read as the whole set, so a manifest that the helper cannot follow is a fault that the agent has to
see. An agent that is left without a connection would open one of its own, and that connection has the engine's defaults
in place of the job's limits. So the helper's error names a second way to call it, which opens the same database with
the same limits and names no table, and the agent then reads a file by its address.

The helper names the two tables of the PanelApp snapshot as well, where the names of the session's map hold the
snapshot's files (§"Reference data is served to every session"). The two views lie in a schema of the snapshot's own,
whose name no set's schema can have. A query therefore reads `panelapp_australia.entries` under the same name whether
the session has no set of annotation tables, one set or several. In a session that reads no snapshot the helper does not
make that schema, so a query of the panels fails in the engine and the agent's code can tell that the session has none.
If the engine cannot make one of the two views, the helper fails with an error of its own and opens no database, as it
does for a set, and that error names the same second way to call it
([`sql.py`](../../themis/services/sandbox_worker/guest/sql.py)).

The helper names the tables of the SpliceAI2 score table in the same way, as three views in a schema of the table's own:
the substitutions, the insertions and deletions, and the gene intervals. The first two each span one file per
chromosome, so a query that covers several chromosomes still reads one view. Such a view would be costly if every query
opened every file. So a view takes its chromosome column from the name of the file a row comes from, which is the
chromosome of every row in that file. The engine can drop a file by its name before it opens it, so a query that
compares the chromosome with constants reads the files of those chromosomes alone. A query without such a condition
reads all of them. The gene intervals are a view because the other two cannot be read without them. For a substitution,
a missing row means a score below 0.05 only inside one of those intervals
([`reference-data.md`](reference-data.md#rows-empty-effects-and-missing-rows)).

Naming the tables has a cost. Making a view reads the footer of its file, so every process that opens the database asks
the channel for the size and the footer of every table of the session, whether or not a query of that table follows.
What that takes through the channel has not been measured. Measured on a laptop, the footers of a synthetic set of five
tables added 16 MB to the process's memory. One of those tables had 100 columns in 90 row groups, and another had 1,000
row groups. The score table adds three footers to that, of the gene intervals' file and of the first file of each score
view, which the engine reads for the columns. It reads the footer of another score file when a query scans that file.
The files have small row groups so that a lookup at one position reads little, and what a lookup costs through the
channel has not been measured either.

#### One process holds the engine at a time

The limits belong to a database, so they keep the engine inside its two lines of the budget only while the sandbox has
one database. Where a second one could come from depends on what a tool call, a launch and a process are:

- A tool call is one request of the model: one `shell` command or one file operation.
- A launch is what the worker does with a tool call. It starts a fresh guest, with a process tree and a temporary
  directory of its own, and everything in the guest is gone when the call ends. Every tool call is one launch.
- A process is what runs inside a launch, and a launch has several: the sandbox library's init, the shim that runs the
  command, the shell, and whatever the command starts, such as the Python script that calls `sql.connect()`.

A sub-agent is none of these. It is a conversation inside the agent's harness, and each of its tool calls becomes a
launch, as each of the coordinating agent's does ([`agent-runtime.md`](agent-runtime.md)). Launches share two things:
the workspace directory, which every launch binds, and the file channel.

Within one process the helper has an easy job. Every call of `connect` in a process hands out a connection to the same
database, so all of them share one set of limits. A forked child inherits its parent's database and cannot use it, so
the helper refuses a forked child.

A second process is the case that needs a decision. It would open a database with limits of its own, and two engines at
their limits take 6 GB where the budget gives the engine 3. The second process can be in the same launch, when one
command starts two scripts. It can also be in another launch, because up to four guests run at once
([`sandbox-worker.md`](sandbox-worker.md#at-most-four-guests-run-at-once)): the coordinating agent and a sub-agent can
each have a query under way at the same moment.

The obvious guard is a lock that the worker hands out, since the worker sees every launch. That would take a new call
from the guest into the worker, for a helper that is otherwise a Python module in the guest's image and nothing more: it
runs inside the process that imports it, and no part of it runs outside the launch. The kernel already has a lock that
every launch can see, so the helper takes that one:

- `connect` opens the directory `/workspace` and asks the kernel for an exclusive lock on it (`flock`), in the form that
  returns at once when the lock is taken.
- The kernel keeps that lock with the directory itself. Every launch of an execution binds the same host directory as
  its `/workspace`, so every launch asks about the same lock, whichever guest it runs in. A guest's separate process and
  mount namespaces do not give it file locks of its own.
- The kernel releases the lock when the process that holds it ends, however it ends. Nothing has to clean up after a
  call that was killed.

The process that calls `connect` holds the lock until it exits, which in practice is until its tool call ends. A
`connect` in any other process fails at once, with an error that says that another process holds the engine and that the
query can be run again once that process has exited. The spill directory lies in the guest's temporary directory, which
is new at every launch, so the spill directory and its cap are one launch's.

Such a lock is advisory, which means that it binds only code that asks for it. A script that calls the engine's own
`connect` gets the engine's defaults and no lock, which is why the skill tells the agent to use the helper. The lock and
the limits keep callers that cooperate inside the job's memory. They are no boundary against the agent, and they do not
have to be one, because the guest's isolation does not rest on them ([`sandbox-worker.md`](sandbox-worker.md)).

Guests that run side by side decide how often the lock is met. If tool calls ran one at a time, a launch would always
find the lock free, and only a command that started two scripts could meet it. With up to four launches at once, a
sub-agent's query can arrive while another query holds the engine:

```
sub-agent A's call       ├────── holds the engine ──────┤
sub-agent B's call              ├ error ┤
sub-agent B's next call                                    ├────── holds the engine ──────┤

                         ──────────────────────────────────────────────────────────────────▶ time
```

Each bar is one tool call, which is one launch. B's first call asks for the engine while A's call holds it, and the
error is the result of B's tool call. B's model reads the error and has to make a new tool call later, and nothing tells
it when A's call has ended.

The decision is to keep the lock as it is: one process holds the engine at a time, and a second `connect` fails at once.
Two sub-agents rarely need the tables at the same moment, so running their queries side by side would gain little. One
engine with one budget is also a model that a maintainer can hold in mind, and the budget above can be checked by a test
because it has one engine in it. The cost is a failed tool call whenever two queries do collide, and an agent that has
to wait and try again in a loop of its own, without knowing how long. §Alternatives considered weighs waiting inside the
helper, a budget for each launch, one engine for the whole session, and a memory bound from the kernel.

### The design under the tool policy

[`tool-surface.md`](tool-surface.md) is the policy for everything the agent is given the means to do. It sorts the
agent's capabilities into classes, and it asks two questions of each one
([`tool-surface.md`](tool-surface.md#two-questions-for-every-capability)). The first is what participant data the
capability reads, and how that read is confined to the Analysis's Project. The second is who outside Themis sees what
the agent sends through it. This design adds two capabilities, and each joins a class that the policy already admits
([`tool-surface.md`](tool-surface.md#the-capability-classes)), so the policy itself does not change.

`DescribeFamily` joins the participant-metadata class. It reads the registry's records of one family, and its answer
carries the fields that §"What crosses to the agent" lists and no others. The read is confined by the Project and the
data scope, and both come from the session, so the agent passes neither (§"One service reads the registry"). The agent
sends one thing through the rpc, a family's id. The service passes that id to the site's registry as a query value, and
no party outside the site sees it.

The files join the participant-files class. They are the files of the file sets of the families in the session's data
scope, read through the file channel. Trusted code decides which files the map holds, from the session alone, before any
model-written code runs (§"The data scope decides what a session can read"). What the agent sends through the channel is
a guest path and a range of bytes. Both go to the channel's server and no further, because the server's own request to
storage is built from the map. The guest's network leads nowhere, so nobody outside Themis and the site's own storage
sees what the agent reads. The storage's names stay on the trusted side. The one part of them that reaches the agent is
the file name of each file of a set of annotation tables, which the policy lists among its residual risks. A reader also
learns the generation of each object that it reads, a number that pins the bytes to one version and names neither the
object nor its storage.

#### The file channel is a read by name

The channel is an HTTP server that the guest sends requests to, so it has to be measured against the rules for a guest's
exit as well. The sandbox's own design admits no exit shaped like `fetch(url)`, since a general method would move the
decision of what may be reached into the sandbox ([`sandbox-worker.md`](sandbox-worker.md) §Non-goals). And an outbound
request that carries untrusted text is an exfiltration channel unless its destination is fixed by trusted code and it
only asks ([`security.md`](security.md#what-counts-as-an-exfiltration-channel)).

A fetch names a location, and whoever serves it goes where the name leads. A request to the file channel names a key of
a map that trusted code wrote before the guest existed. Here is what the channel's server does with six requests in the
session of family `f-7`:

```
the guest sends                                        the channel's server
GET /data/f-7/s-712/s-712.cram, bytes 0-65535          reads that range of cram/inst-0042.cram, version 1718
GET /data/f-8/s-811/s-811.cram                         answers that no such file exists: the path is not in the map
GET /data/f-7/../f-8/s-811/s-811.cram                  gives the same answer: the path is compared as it was sent
GET /data/f-7/s-712/s-712.cram?alt=media               gives the same answer
GET http://collector.example/                          gives the same answer
PUT /data/f-7/s-712/s-712.cram                         refuses: the channel has no request that writes
```

Measured against the test, the server's request to storage is the outbound one. Its destination is fixed by trusted
code: the storage, the object and the version come from the map, and the map comes from the registry's records for the
session's scope, each checked to lie in the storage of the session's Project. The guest's text chooses among the map's
entries and adds nothing to a location. The range is two numbers, which the server parses and sends on as numbers. The
request only asks, because it reads an object, and the guest has no request through which it could leave bytes in
storage for someone else to fetch.

The argument holds on three conditions, and a change to the channel has to keep each. A request's path is looked up
exactly as it was sent, which works because no path in the map needs decoding: a family's paths have passed the
contract's grammar (§"The worker checks every file"), every reference file's path has passed the grammar that the
channel requires of a name, and all of them consist of letters, digits, `_`, `-`, dots and `/`. The map is written by
trusted code from the session, and never from a request. And every answer comes from the map, the list of names
included: the channel has no request, such as a listing of a directory, that storage's own namespace would answer.

## Alternatives considered

- **Files asked for by sample.** The agent would name a sample and get that sample's files under `/data/<sample id>/`. A
  sample is what a file is made from, sample ids are what genomic tools print, and an agent that needs one CRAM would
  ask for one sample. It lost because nothing in a case analysis starts from a sample: the kickoff names a family, so
  the agent would need a first call about the family anyway. A file made from several samples also has no one sample to
  sit under. Offered by sample, a trio's structural-variant calls would appear at three paths, and the agent would have
  to work out that they are one file.

- **A file map that the agent adds to during the turn.** The agent would discover file sets through `DescribeFamily` and
  ask the worker to admit some of them by id, each granted only if every sample it was made from lies within the data
  scope. It is one mechanism for every scope, it admits only what the agent asks for, and its calls are a record of what
  was made readable to the Analysis. It lost to the principle that no request of the guest changes what the guest can
  read (§"The data scope decides what a session can read"). A requested entry becomes state. It has to be stored, and
  restored whenever the sandbox starts again, which here is every execution. A stored list can then disagree with the
  session's own history, and rebuilding the list from the session's events would make every start depend on reading
  them. An environment that the agent can change is also harder to reason about, and harder to explain to a data
  custodian, than one that follows from the session. It stays possible beside this design, because the worker consults
  the map at every request, but nothing foreseeable needs it: a map that is fixed at the start could also serve a scope
  that covers a whole Project, if one is designed (§Open questions).

- **The worker reads the registry itself.** Weighed in §"One service reads the registry". It saves a service and a call.
  It lost because the Project and scope checks would exist twice, and a registry grant would sit on the account of the
  process that launches model-written code.

- **A directory of the storage as one entry of the map.** Weighed in §"The map holds single objects". It needs one entry
  per family where the files lie together, and no request to storage for each file at the start. It lost because nothing
  about a directory says what else it holds, now or after the next upload.

- **A service that answers queries over the annotation tables**, with the tables staying outside the sandbox. The agent
  would call an rpc such as "the rare variants of this family in this gene", no table would reach the sandbox, and the
  service could log exactly what each Analysis read. It lost because an rpc fixes the questions in advance, and the
  agent is meant to run its own analyses over the data in the sandbox ([`../PRODUCT.md`](../PRODUCT.md) §6). A question
  that no rpc anticipated, such as a join across the small-variant and structural-variant tables with a filter the agent
  thought of, would wait for a new rpc.

- **Finding a family's tables by a metadata key on the record.** A site's pipeline can write the family's id into the
  record's metadata, and one lookup by that key then finds the tables without walking from the family to its members,
  their samples and the records made from them. It lost because the key is one pipeline's convention at one site. It
  would work for one kind at one site, and it would trust a free-form value for a decision about scope, where the
  record's sample list is what the registry itself maintains.

- **A description that says a superseded record exists.** A record made partly from an archived sequencing group is left
  out of a family's description (§"At a site running Metamist"). The description could say that such a record exists,
  and the agent could then report the true situation, where it now reports on the case as if the family had no tables.
  It lost because it would put a statement into the description for this one case, and the description reports a
  family's file sets and nothing about records that are not among them (§"What crosses to the agent").

- **A storage token in the guest, with a route from the guest to storage.** The engine and the genomics tools can read
  Cloud Storage themselves, given a token and a network path. That needs no mount and no channel, and each tool would
  read over its own connections to storage. It lost on the test for an exfiltration channel
  ([`security.md`](security.md#what-counts-as-an-exfiltration-channel)). Storage's interface accepts uploads as well as
  reads, into any bucket that the presented credential may write. Code in the guest that untrusted content has steered
  could therefore copy a family's data to a bucket of the attacker's, with a credential that the attacker supplied in
  that content. A route to storage is a route to a place where bytes can be left for someone else, whatever the guest's
  own token allows. The token would also be a credential inside the guest, good for everything that its account can
  read, unless it were narrowed for each session.

- **A proxy that intercepts the guest's requests to storage.** The guest would have a route to one proxy on the trusted
  side. The proxy would end the guest's encrypted connection with a certificate authority of its own, let through the
  reads of the session's objects, and attach the token. The tools would use storage's own addresses. It lost because it
  needs a route out of the guest's network namespace, where the channel needs none. It also has to filter someone else's
  whole interface: every method and parameter of storage's API, as it is and as it changes, has to be sorted into a read
  of the session's objects or something else. The channel's request form is Themis's own, and it has one read in it.

- **A relay inside the guest.** The channel's server would listen on a Unix socket, and the worker would put that socket
  into each launch, as it does for the guest's other exits. The SQL engine and htslib cannot use a Unix socket, so each
  launch would start a relay before the agent's command: a process in the guest that listens on the channel's port and
  copies the bytes of each connection to the socket and back. Nothing would have to join a guest's network namespace, so
  the design would not depend on the platform allowing that, and a launch would start without being held and without the
  port opener. The relay would be trusted with nothing, because it decides nothing and holds no secret, and the server
  would treat every byte on the socket as written by untrusted code. It lost on what it adds to the path. It copies
  every byte once more, in a process that shares the job's CPUs with the tool: on a development machine the channel
  carried about 1,025 MB/s alone and about 950 MB/s through a relay, and the relay took about 0.78 CPU-seconds per GiB.
  It runs as the guest's user, so a command of the agent's can stop it, and the tools of that launch then find nothing
  on the port, with no sign outside the guest of why. Each of its connections takes threads from the limit on the
  guest's processes. And every launch would reach the server over the same socket, so the server could tell one launch's
  requests from another's only by when they arrived.

- **One network namespace that every launch of an execution joins.** The worker would prepare the namespace once, the
  channel's server would listen in it, and no launch would need a port opened for it. It lost because those launches
  could then reach each other over loopback, where each launch has a namespace of its own.

- **The storage and the registry project in each ACL entry.** A Project's entry in the ACL would state where its
  dataset's storage is and what the registry calls it. That holds a dataset whose names break the site's rule, which a
  template cannot. It lost on what it changes: a new format for the ACL, a new field in the grant that the auth service
  answers with, and a rollout that coordinates the ACL's writer with its reader. It would also put the locations of
  research data inside the access record.

- **Waiting for the engine inside the helper.** A `connect` that found the engine taken would wait for the lock and not
  fail, so no agent would ever see the error (§"One process holds the engine at a time"). It lost because the wait would
  be hidden inside a tool call and would count against that call's time limit. An agent that sees the error can decide
  what to do with the time, and a command that waited silently could be killed at its limit without having run its
  query.

- **A budget for each launch, handed out by the worker.** Each guest that queries would get an engine with limits of its
  own, so two sub-agents' queries would run side by side. It lost because the job would need memory for as many engines
  as guests may run at once, or each engine would get less. A smaller limit would also apply when only one guest is
  querying, which is the usual case.

- **One engine for the whole session, in a guest that stays up.** The engine would run in one long-lived guest, and
  every query would go to it. That gives one budget, concurrency inside the engine, and table footers that are read once
  where every call reads them again. It lost because that guest would outlive tool calls, which the worker's design
  avoids ([`sandbox-worker.md`](sandbox-worker.md#every-tool-that-touches-the-workspace-runs-in-the-guest)). The check
  before each launch could then not end a revoked session's access at the next call, because the guest with the open
  files would already be running. The agent would also reach the engine through a client of ours, in place of the
  engine's own interface, which the model knows.

- **A memory bound for each guest from the kernel.** With each guest in a control group of its own, a guest that
  exceeded its bound would die alone and leave the rest of the execution running. Whether Cloud Run lets a job delegate
  control groups is open ([`sandbox-worker.md`](sandbox-worker.md) §Open questions). The bound would complement the lock
  and not replace it, because two engines inside their bounds would still need twice the engine's memory.

### A mount of the storage, with each file bound into the guest

The worker would mount the storage of the session's Project with Cloud Storage FUSE and bind every file of the map,
read-only, into each launch at its guest path. It does several things better than the channel. Every tool reads a path,
so no tool needs an address or a copy. The kernel's page cache keeps what one command read for the next: with one engine
thread, a filter over a family's variant table took 1.1 to 1.2 s from the cache and 13.4 s cold. And trusted code parses
nothing that the guest wrote.

It lost on how a mount reads on this platform. The mount tool has two readers. Its default reader holds one long request
open for a file that is read forward from its start, and 256 MiB of the reference genome came through it at about 130
MB/s. It treats a file that is not read in order as randomly read. It then answers each new offset with a request to
storage of at least 1 MiB, most of which it drops
([gcsfuse 3.13.0, `range_reader.go`](https://github.com/GoogleCloudPlatform/gcsfuse/blob/v3.13.0/internal/gcsx/client_readers/range_reader.go#L298-L336)),
and it serves one request at a time for an open file. In one cold run of the filter the engine asked for 207 MB in 527
reads. The default reader fetched 2,059 MB for them and took 65.2 s of the 110 s that one command had in that
measurement.

The tool's other reader, which it calls the kernel reader, turns each operation of the kernel into one request for
exactly its bytes, with several in flight
([`kernel_range_reader.go`](https://github.com/GoogleCloudPlatform/gcsfuse/blob/v3.13.0/internal/gcsx/kernel_readers/kernel_range_reader.go#L31-L58)).
The cold filter then took 13.4 s with one engine thread, in a run in which the engine asked for 223 MB and the mount
made 2,267 requests. A whole cold turn of six statements took 25.9 s with four engine threads. A mount with this reader
therefore serves a turn's queries well inside the command limit.

Its weakness is the size of those requests. The kernel hands a mount its reads in operations of at most 128 kB while its
read-ahead for the mount stays at the default. The tool's documentation says that this reader needs settings of the
machine changed, the read-ahead among them
([Cloud Storage FUSE performance](https://docs.cloud.google.com/storage/docs/cloud-storage-fuse/performance#rapid-bucket)).
Cloud Run gives a container no write access to most of `/sys`
([container contract](https://docs.cloud.google.com/run/docs/container-contract#reduced_privileges)), and on the job the
write was refused even to root. So every read stays in pieces of 128 kB, and a forward read is slow. Under the kernel
reader, 256 MiB of the reference genome ran at 9.6 and 9.7 MB/s, and `samtools faidx` of one chromosome took 24.2 s,
against 2.1 s under the default reader. A forward read of a dataset's file ran at about 10 MB/s.

Each reader thus suits one way of reading, and a mount has one reader. The reference genome can have a mount of its own
with the default reader. A dataset's files are read both ways, tables in scattered ranges and CRAMs forward, and their
mount has to take the kernel reader for the queries. Every figure here is from the development deployment, with gcsfuse
3.13.0 and DuckDB 2.0.0 on a job of 1 CPU, where the sandbox job has 4. Each cold figure is one execution, so it shows
the size of an effect and says nothing of its spread.

The mount did not lose a comparison of two figures. It lost because its forward reads cannot be made faster on the
platform, where the channel passes on requests of the size that a tool chose, and because of what a mount costs to run:
a mount made as root inside the container, and storage's names in the guest's mount table (§"What the channel gains"). A
mount's file system process would have to be supervised as well. The channel does not save that, because the worker
supervises the file channel's process.

A storage volume declared on the sandbox job is the supported way to mount, and it lost for reasons of its own. A job's
volumes are fixed when the job is deployed, while Projects follow the ACL. The options that the platform documents for a
volume also include no kernel reader
([volume mounts for jobs](https://docs.cloud.google.com/run/docs/configuring/jobs/cloud-storage-volume-mounts)), and a
cold turn of six statements on a job volume was stopped at the command limit.

## Open questions

- **A scope that covers a whole Project.** No such scope exists. A scope is a list of at most 256 families, and the map
  holds the files of those families (§"The data scope decides what a session can read"). Work that looks across a whole
  Project, such as asking whether a candidate variant recurs in any other family, therefore has no Analysis to run in. A
  design for it has to say what the scope means for the registry's records and for the files together, because a scope
  means one thing for both ([`access-control.md`](access-control.md) §"The data scope of an Analysis"). For the files
  there are two candidates, and neither is chosen.

  - The family rule, extended: every file of every file set of every family of the Project. The layout and the checks
    stay as they are. The worker's check of each file at the start does not extend that far: it costs a request to
    storage for each file at every start, which is thousands for a large Project, and a higher ceiling on a session's
    files. It also leaves out what such a scope is wanted for, which is data that belongs to the Project and to no one
    family, such as a Project-wide joint call. Data that belongs to no Project has its answer: it is reference data,
    with names under `/reference`, and every session reads it (§"Reference data is served to every session"). A
    Project's own file cannot take that answer, because a scope has to decide which sessions read it. It has no name in
    the layout, and it needs a kind, a place in the layout and a description of its own.
  - Directories of the storage, admitted whole. That fits a record whose output is a directory of many part files, which
    the first candidate would have to enter part by part. It brings back the question of what else a directory holds
    (§"The map holds single objects"), and it puts the storage's names in front of the agent, where a list of families
    shows the registry's ids. It would also make a part of a request's path a part of an object's name, which the
    channel's argument excludes (§"The file channel is a read by name"). The directories would come from the registry's
    records or from a list that the site keeps for the Project.

  Under either, the map is written when the execution starts, which is why a map that the agent adds to is not among the
  candidates (§Alternatives considered).

- **A record of which file sets a turn read.** A family can change during the life of an Analysis: a parent is
  sequenced, and a newer set of tables replaces an older one. A later reader of the Analysis may then need to know which
  tables a conclusion was drawn from. The ids are in each `DescribeFamily` answer and in the paths of file sets that are
  named by id, so they appear in the session's transcript wherever the agent printed them. Nothing stores them as a
  record of the Analysis. Whether Themis should, and where, is undecided. The file channel's process sees every read
  that passes through the channel, so a record could be built there. [`data-retention.md`](data-retention.md) weighed a
  record of the samples an Analysis read for a different purpose, finding the Analyses to erase, and rejected it there.

- **What the first deployment of the channel has to show.** Each of these can be settled only on the platform:

  - Whether the worker's own launches get their port on the platform. The sandbox library's port forward has run there
    in the deployed shape, a worker that runs as root and guests that run as another user
    ([postern#29](https://github.com/populationgenomics/postern/pull/29)). The self-test of the sandbox with the forward
    and the proof, both at the start of every execution, report it where it fails (§"The worker checks every file").
  - What the forward adds to the start of a launch: the hold of the guest, the port opener's process and the
    handing-over of the socket. The one reading is of the self-test's trivial launch (§"The worker serves a port of the
    guest's loopback"). Unmeasured too is how long a launch waits to start while another launch of the same execution is
    starting.
  - What the channel carries on the job's CPUs. A turn's first queries over a family's tables should finish within the
    120 seconds that a command gets unless the agent asks for more
    ([`sandbox-worker.md`](sandbox-worker.md#a-shell-call-has-a-time-limit-and-streams-its-output)), with every byte
    passing through the file channel's process beside the engine that decodes it. The same holds for region reads of a
    CRAM with its reference, and for a forward read of a whole file. The workload of §"What the channel costs" is a
    first reading, taken on a heavier path than the design's: on 2 CPUs its slowest command, a join, took 7.6 s, and its
    forward read covered 1 GiB. The design's own path has one check of a forward read and nothing else. The same
    workload on the design's path would show what the channel costs there, and what a guest's reads gain from each CPU
    when other guests run beside it.
  - What a repeated query costs, given that nothing keeps a file's bytes between two commands, and whether that cost
    calls for a cache in the file channel's process (§"What the channel costs").
  - Which version of htslib each genomics tool in the guest image runs. The distribution's `samtools`, `bcftools` and
    `tabix` use its copy, `pysam` carries its own, and how they seek is read here from the sources of 1.24.
  - What a tool reports when an answer ends early, because storage failed after the server had begun to pass bytes on.
  - How long the worker's requests to storage take at the start of an execution, for a family's files and at the ceiling
    on a session's files, and what the reference checks and the proof add to the start of an execution whose scope lists
    no family.
  - Whether four engine threads serve a query better than one, given that the requests do not run on those threads
    (§"The SQL engine is told the job's limits").

- **The job's memory with the channel.** The budget of §"The SQL engine is told the job's limits" has one reading with
  the files read through the channel: samples of the job's memory a minute apart, which peaked at about 2.2 GiB. That
  reading includes a relay process in the guest, which the design does not have (§"What the channel costs"). On the
  design's own path the file channel's process has one reading, a peak of 82 MiB in a session of three range reads.
  Unmeasured are what that process holds while the engine keeps its pool of requests open, what the engine's cache of
  remote blocks does to a statement that is already at the memory limit, and the job's peak. Family `f-7` has two sets
  of tables, and whether a turn that queries both stays inside the job's memory has not been measured either. If it does
  not, the levers are the job's memory and the engine's memory limit. Every reading here is of a job that ran one guest
  at a time and no harness. What the harness and four guests take is unmeasured as well
  ([`sandbox-worker.md`](sandbox-worker.md#the-jobs-memory-and-cpus)).

- **Larger row groups in the tables.** Over HTTP, each range that the engine plans for a group of rows is at least one
  request. One family's variant table has 90 row groups of 100,000 rows. In a rewrite with a million rows to a group,
  counted over local files, the engine's reads for a filter fell from 543 to 63. The layout of the tables belongs to the
  pipeline that writes them (§Non-goals), and whether to ask that pipeline for larger row groups is open.
