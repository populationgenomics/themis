# Design: the Project's family list

**Related:** [`workbench-navigation.md`](workbench-navigation.md) (the routes and pages this adds one to);
[`family-data.md`](family-data.md) (the sample metadata service, and the description of a family that the agent reads);
[`access-control.md`](access-control.md) (who is a member of a Project, and the two paths into its data);
[`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) (what an rpc that an agent can reach has to assert);
[`rpc-authorization.md`](rpc-authorization.md) (how an rpc declares its callers);
[`analysis-scenarios.md`](analysis-scenarios.md) (the family scenarios, the create composer, and how an Analysis is
titled); [`tool-surface.md`](tool-surface.md) (which participant data reaches the agent).

## Overview

A curator who wants to work on a family has to find it first, and the workbench has no place to look. A create request
names a family by the id that the site's sample registry assigned, which no curator knows a family by. A curator knows a
family by the name that the clinic or the laboratory gave it, its external id. This doc designs the page that lists a
Project's families under those names, with their members, their sequencing, their clinical record, and the Analyses that
already exist for them. The create composer offers the same families, so a curator chooses a family there by its
external id and the composer sends the registry's id.

The page reads the registry through the sample metadata service, whose other callers are the agent and the sandbox
worker. A person in a browser is a third kind of caller, and one of the service's rules does not fit it: a call's
Project comes from its session. A browser's call has no session, so here the web tier names the Project, after its own
check that the signed-in person is a member of it. The service therefore has rpcs that only the web tier can call. Two
of them serve this page, and what they answer is close to what the agent reads about a family, external ids included. A
call from the web tier covers a whole Project and carries no session. The agent's call covers one family inside its
session's scope, and its answer also lists the family's files. A third rpc of the same kind tells the web tier where a
sample's aligned reads lie, for the reads view in the working document of a case analysis.

An Analysis of a family keeps the registry's id as its key, and it stores the family's external id beside the key, as
its creator stated it. The Project page and a title show the stored name, so the pages that show Analyses are drawn
without a call to the registry. The cost is that a name which is corrected in the registry afterwards stays as it was on
the Analyses that already exist.

A Project can hold thousands of families, and a clinical record is heavy. So the page loads one compact listing of every
family, which is small enough to send whole and lets a curator filter by external id without a further request. It
fetches a family's clinical record only when the curator opens that family's row.

## Background

A site's sample registry records two ids for a family, and two for each participant
([`access-control.md`](access-control.md) §"Families, participants and samples"). One is the id that the registry
assigns, such as `f-7` in this repository's toy dataset. At CPG it is a number. The other is the **external id**, the
name under which the submitting clinic or laboratory knows the family or the person, such as `fam-19` and `inst-0042` in
the examples below. A curator has only ever seen the external id. It is on the referral, in the laboratory's report and
in seqr, the variant-review tool that curators at CPG already use, whose list of a project's families this page follows.

The two ids have different jobs everywhere in Themis ([`family-data.md`](family-data.md) §"An id is a key, and an
external id is a name"). The registry's id is the key, from which a scenario's input, a member's parent links and the
paths of a family's files are built. The external id is what a family or a person is called. The agent's description of
a family carries both, and the agent writes the external ids in the working document and uses them when it talks to a
curator. A site that registers a dataset commits that its external ids are study codes
([`infrastructure.md`](infrastructure.md#real-data-in-prod)).

Data is reached on two paths ([`access-control.md`](access-control.md) §"Two paths into the data"). On the browser path
a person's request reaches the web tier, which lets it touch only the Projects that the person is a member of. On the
agent path a call carries a session token, and the service resolves the token to the Analysis's Project and data scope.
The sample metadata service's other callers are both on the agent path: the agent, which asks for a family's
description, and the sandbox worker, which asks which files a session may read ([`family-data.md`](family-data.md) §"One
service reads the registry").

## Non-goals

- **Changing what the registry holds.** The page reads. A wrong phenotype or a missing member is corrected in the
  registry, by the site's own tools.
- **Searching across families by phenotype.** The filter matches external ids (§"One compact listing, and a clinical
  record on demand"). A question such as "which families have seizures" needs a search in the registry, which is a
  design of its own.
- **A pedigree drawing.** A row lists a family's members (§"The page"). A drawn pedigree belongs to a later page for one
  family.
- **Families across Projects.** The Project is the access boundary, so the list is one Project's, as every Analysis
  listing is ([`workbench-navigation.md`](workbench-navigation.md) §Non-goals).

## Design

### One visit, traced

John is a member of Project `ds-a`. Its dataset holds family `f-7`, which its clinic calls `fam-19`, with the child
`p-71` (`inst-0042`), the mother `p-72` (`inst-0043`) and the father `p-73` (`inst-0044`). Every id and every name here
is invented.

```mermaid
sequenceDiagram
    participant B as Browser (John)
    participant W as Web tier
    participant A as Auth service
    participant S as Sample metadata service
    participant R as Sample registry
    B->>W: ListProjectFamilies(ds-a)
    W->>A: GetAccess(john.doe@example.org)
    A-->>W: Projects: ds-a
    Note over W: John is a member of ds-a, so the call goes on.<br/>For any other Project it ends here as not found.
    W->>S: ListProjectFamilies(project ds-a), as the web tier, with no session
    S->>R: the families, members and samples of ds-a
    R-->>S: 1,204 families
    S-->>W: 1,204 rows, such as f-7 "fam-19" with p-71 "inst-0042", p-72 "inst-0043", p-73 "inst-0044"
    W-->>B: the rows
    Note over B: draws the list, filters it locally,<br/>and joins the Project's Analyses by family id
    B->>W: DescribeProjectFamily(ds-a, f-7), when John opens the row of fam-19
    Note over W: the same membership check
    W->>S: DescribeProjectFamily(project ds-a, family f-7)
    S->>R: family f-7 and its members' clinical records
    R-->>S: the records
    S-->>W: the description, and each member's phenotype terms, age of onset and notes
    W-->>B: the clinical record of fam-19
```

John then starts a case analysis from the row. Here is what names the family from then on:

```
stored with the Analysis      inputs: caseAnalysis { family_id: "f-7", family_external_id: "fam-19" }
                              data scope: families [f-7]
the kickoff                   names family f-7 on its first line
the agent's DescribeFamily    family f-7, called "fam-19"; members p-71 "inst-0042", p-72 "inst-0043", p-73 "inst-0044"
the working document          writes of fam-19 and inst-0042, as John would
the Project page              the group "fam-19  registry id f-7", with the name from the stored inputs
```

### The page

The list is a page of its own, at `/project/[projectId]/families`, and the Project page links to it as it links to
curation. The Project page keeps its composer and its Analyses. A list of thousands of families would bury them.

```
/project/ds-a/families

 ← ds-a   Families                                                        john.doe@example.org
 ───────────────────────────────────────────────────────────────────────────────────────────────
  Filter by family or member id  [ inst-004      ]                         2 of 1,204 families

  ▾ fam-19    inst-0042   female   affected     exome, genome
              inst-0043   female   unaffected   genome            mother of inst-0042
              inst-0044   male     unaffected   not sequenced     father of inst-0042
              Analyses    Case analysis · 2 days ago                    [ New case analysis ]

              Family      "Developmental delay in the child. Parents unaffected."
              inst-0042   present  Global developmental delay (HP:0001263)
                          absent   Seizure (HP:0001250)
                          onset "Infantile onset" · notes "Hypotonia from birth."
              inst-0043   no phenotype recorded
              inst-0044   no phenotype recorded

  ▸ fam-20    inst-0048   male     affected     genome
              Analyses    none                                          [ New case analysis ]

  This page uses the Human Phenotype Ontology, release 2026-09-01. human-phenotype-ontology.org
```

A closed row shows what a curator needs to recognise a family and to decide whether to open it:

- **The family's external id.**
- **Its members**, each with their external id, their sex, whether they are affected, their place in the family where
  the registry records their parents, and what was sequenced. A member with no sample, such as the father here, reads
  "not sequenced".
- **Its Analyses**, as the scenario's label and the time of creation, each a link to the Analysis. These are the web
  tier's own rows. The browser joins them to the families by the registry's family id, from the listing of the Project's
  Analyses that the Project page already uses.
- **A button that starts a case analysis** for the family. It sends the create request that the composer would send,
  with the registry's id of the family and its external id, and goes to the new Analysis.

An open row adds the family's clinical record: the registry's description of the family as a whole, and each member's
phenotype terms present and absent, their age of onset and their notes. These are the fields that the agent's
description of a family carries for a member, under the same bounds (§"The web tier's rpcs"). The page and the agent
therefore read the same clinical content, under the same names.

The members are shown as a list. The obvious alternative is a drawn pedigree, as the Case widget of a case analysis
draws a small one for its family from the same registry records ([`analysis-scenarios.md`](analysis-scenarios.md) §"The
family in a record and in the registry"). A widget itself cannot be used here, because a widget is drawn from an asset
file at a commit of an Analysis's workspace repository, and this page has no repository and no commit. A drawing also
needs more room than this page gives. A page of many families gives each about three lines, and a member list is
readable at that height.

A phenotype term is shown by its label with its id beside it. The registry records ids, and the service adds the labels
from a pinned release of the phenotype ontology, for the page as for the agent ([`family-data.md`](family-data.md)
§"Labels for phenotype terms"). A term that the release does not know is shown by its id alone, and an obsolete term is
marked as such, with its replacement beside it.

The ontology's publisher asks a service that uses it to say so, with the release. The last line of the page does, once a
clinical record is shown. The release that the line names comes with a record's answer, and the compact listing carries
no term, so a list with no row opened shows no notice.

### A family is shown by its external id

The page shows families and members by their external ids, as the tool that curators know does, and so does everything
else in Themis that a person reads, the agent's documents included. A curator who goes from the list to a working
document, and from there to a conversation with the agent, meets one name for a family throughout.

An Analysis is keyed by the registry's id of the family, in its inputs and in its data scope
([`analysis-scenarios.md`](analysis-scenarios.md) §"A family scenario names a family"). A family's group on the Project
page, the Analysis page's app bar and the page's title show an Analysis to a person, so they need the family's external
id from somewhere.

The obvious source is the registry, since that is where the name is kept. A page would be drawn first, from the web
tier's own rows, with the registry's id. The browser would then ask `ListProjectFamilies` for the Project's families,
and the external ids would replace the registry's ids when the answer arrived. A name that is looked up is always the
registry's current one. Nobody has to state it, so nothing unverified is stored, and an Analysis that a tool created is
named like any other.

The lookup breaks on what a page then waits for. The Project page and the Analysis page are drawn on the server from the
web tier's own rows, and they wait only for the auth service and the web tier's database. The listing is the only answer
that the rpc gives, so a lookup costs the registry a listing of the Project's families on every visit of either page
(§"What a listing costs the registry"), and the browser receives every family to name the few on the page. That is the
cost which keeps the family list itself off the Project page (§"Alternatives considered"), and here it would buy only
the name of a group or of a title. While the registry is slow or unavailable, every such page shows registry ids. When
the registry answers promptly, a title still changes a moment after its page appears.

The lookup also gives a title that can disagree with the document beneath it. An Analysis is the record of one run. Its
working document holds the family's name as the registry gave it to the agent during that run
([`analysis-scenarios.md`](analysis-scenarios.md) §"The working document"). Suppose a clinic renames `fam-19` to
`fam-019` a month after the run. A looked-up title would read `fam-019` above a document that writes of `fam-19`
throughout.

So an Analysis stores the name. The inputs of a case analysis hold the family's external id beside the registry's id, as
the creator stated it when the Analysis was created ([`analysis-scenarios.md`](analysis-scenarios.md) §"The three
scenarios"). When a person picks a family, the composer has the Project's listing at hand, and it sends that family's
external id with the registry's id (§"Choosing a family when creating an Analysis"). The web tier stores the name as the
request states it and checks nothing against the registry, so creation still looks nothing up. The Project page, the app
bar and the page's title show the stored name with the registry's id beside it, and no page asks the sample metadata
service in order to name an Analysis. These pages are therefore drawn whole whatever the registry does.

The stored name is a label for people, and the registry's id stays the key. The data scope, the kickoff and every path
are built from the registry's id, and nothing is built from the name or looked up by it.

The run-review harness ([`tools/run_review`](../../tools/run_review)) is a tool that creates Analyses from the
registry's id. It reads the family's name from the Project's listing before it creates one (§"Choosing a family when
creating an Analysis"), so an Analysis that the harness created shows the family's name, as one from the composer does.

Other creators have no name to send. A tool that holds no listing sends the registry's id alone, because the name is
optional, and the composer's typed field is what a curator falls back to when the listing cannot be loaded. An Analysis
without a stored name shows the registry's id, labelled as the registry's id so that nobody takes it for a family's
name.

```
Two case analyses of family f-7, as the Project page, the app bar and the page's title show them

with a stored name, created from the composer's list     fam-19  registry id f-7 · Case analysis
without one, created by a tool from the registry's id    registry id f-7 · Case analysis
```

Storing the name has costs. A name that is corrected in the registry is not corrected on the Analyses that already
exist. After the renaming above, the family list and every new Analysis show `fam-019`, and the older Analyses still
show `fam-19`. The registry's id beside the name is what tells a curator that the two are one family. A curator who
continues the conversation of an older Analysis also meets both names, because the agent reads the registry again and
writes `fam-019` under a title that still says `fam-19`.

The stored name is also unverified, because it is whatever the creator's request stated. The composer sends the name
from the listing, but a member of the Project could send a hand-made request that stores a wrong label for a family.
Such a label misleads only the Project's own members, since nobody else is shown its Analyses. It does not reach the
run. The agent works on the registry's id and writes the registry's name into the working document, so a wrong label
shows up as a title that disagrees with its document.

The last cost falls on the Analyses that are created without a name. Such an Analysis shows the registry's id for as
long as it exists, because an Analysis's inputs are written once and nothing adds a name to them afterwards.

### The web tier names the Project

Every other rpc of the sample metadata service takes its Project from the session that the call carries
([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §"A session is context"). A browser's call has no session. A
session belongs to an Analysis, and a curator who opens the family list has not chosen one.

So the request names the Project, and the web tier is the one that puts it there. The web tier's `AuthorizedBackend`
checks on every request that the signed-in person is a member of the Project they ask about, from the auth service's
answer for that person ([`access-control.md`](access-control.md) §"Authorization in the auth service"). That check is
the one place on the browser path that decides membership. The methods behind the family list pass it like every other
method that names a Project, and only then does the web tier call the service. The sample metadata service trusts the
web tier's Project, as the auth service's `GetAccess` trusts the email address that the web tier gives it.

The same holds for the service's third rpc for the web tier, `ResolveProjectSampleReads`, which says where a sample's
aligned reads lie (§"The web tier's rpcs"). Its request names a Project too. The web tier takes that Project from an
Analysis, which it loads only for a member of the Analysis's Project, so the trust is the same and so is the check
behind it ([`document-widgets.md`](document-widgets.md) §"Widgets over live data carry references, not bytes").

The rule that a Project is never chosen by the caller exists because the caller on the agent path is model-written code.
It stays intact for every rpc that an agent can reach. These three rpcs are outside it because of who can call them.
Each rpc declares its callers ([`rpc-authorization.md`](rpc-authorization.md)), and these declare the web tier and not
the agent, so the sandbox worker's forwarding refuses them and no guest can reach them. A method that the web tier may
call and the agent may not is what per-rpc caller kinds are for. The two rpcs behind the family list are closed to the
agent for this reason alone, since their answers hold no id that the agent's own description of a family withholds. The
third has a second reason. It answers with a file's place in storage, which the agent never learns
([`access-control.md`](access-control.md) §"The agent reads its Project's dataset as files"). The other rpcs of this
kind are `GetAccess`, and the literature service's `DescribePaper`, `ResolveContent` and `Locate`, which the web tier
calls with no session.

The obvious addition is a second check inside the service: the web tier would pass the person's identity along, and the
service would ask the auth service whether that person is a member. It would add nothing to trust in. The service would
learn the identity from the same caller that names the Project, so a caller able to forge the one could forge the other.
What it would add is a second place that decides membership on the browser path, and two implementations of one critical
check is what [`security.md`](security.md) rules out.

This has a cost at the operator account. That account is admitted on every rpc that a contract declares
([`rpc-authorization.md`](rpc-authorization.md)). The service's other rpcs refuse a call that names no session, so the
operator reaches a family through them only by naming a session. These three take none, so whoever may act as the
operator can read the participant records of any Project with one call, and can learn where a sample's reads lie. The
account is granted just-in-time where a deployment holds real data, and that grant is what bounds this.

### One compact listing, and a clinical record on demand

A Project can hold thousands of families, and the page has to show their clinical records. The question is how much the
page loads, and when.

The sizes below are estimates from the bounds and the typical lengths of the fields. None is a measurement.

| What                                                                                       | Estimated size |
| ------------------------------------------------------------------------------------------ | -------------- |
| One member in a compact row: two ids, sex, affected, parents, what was sequenced           | 70 bytes       |
| One family in a compact row, without its members                                           | 30 bytes       |
| A compact row for a family of three                                                        | 240 bytes      |
| The compact listing of 5,000 families of three                                             | 1.2 MB         |
| The same listing as the browser receives it, as JSON before compression                    | 3 MB           |
| One member's clinical record, typical: 15 terms with labels, an age of onset, a short note | 1 kB           |
| One family's clinical record, typical: three members and a description                     | 3 kB           |
| The clinical records of 5,000 families, typical                                            | 15 MB          |

The designs that were weighed differ in what one request returns.

**Pages of a fixed size, with everything in each row.** The page shows 25 or 50 families at a time, each with its
clinical record, as seqr's list does. Each request is small for the registry: one query for some 75 to 150 members with
their phenotype fields, in the order of 100 kB. It breaks on finding a family. A curator arrives with an external id, or
a part of one, and the family may be on any of 100 to 200 pages. The filter then has to run where the whole list is,
which is the registry: every search becomes a request, the registry has to match a part of an external id, and the
service has to page through a registry in a stable order. The join to the Project's Analyses and the composer's choice
of a family (§"Choosing a family when creating an Analysis") need every family's id as well, so the full list of ids
would be fetched in any case.

**A compact listing of every family, and a family's clinical record when its row is opened.** One request returns every
family with its ids and its members, each with sex, affected status, parents and sequencing. The filter runs in the
browser over the whole list, and the text a curator types is never sent anywhere. A family stays in the list when the
typed text occurs anywhere in its external id or in a member's, whatever the case of either, so `INST-004` finds
`fam-19` through its member `inst-0042`. The filter never matches the registry's ids, which a curator does not know. A
family's clinical record is fetched when the curator opens its row. The cost to the registry is one listing for each
visit of the page and one small query for each opened row (§"What a listing costs the registry"). The cost to the
curator is that the list cannot be searched by phenotype, and that an opened row fills in a moment later.

**One listing with the clinical records in it.** It needs one request and no second step. At an estimated 15 MB for
5,000 families it is too heavy to send for a page on which a curator opens a handful of rows, and it sends every
family's notes to every browser that opens the list.

The design takes the second. It is the only one of the three in which finding a family needs no request, and it keeps a
clinical record out of the browser until someone asks for that family. The web tier draws no part of the list on the
server. The browser fetches the listing, keeps it in the page's memory, and draws only the rows in view.

The listing is sent whole, so it needs a ceiling, and the service's answers are never cut down to fit: a listing that
left families out would show a curator a Project without them. `ListProjectFamilies` answers with at most 10,000
families and 30,000 members, in at most 4 MiB, and fails for a Project beyond any of the three, as a fault that names
the bound. At both counts the answer is an estimated 2.4 MB with ids of typical length. The ceiling in bytes is there
because ids at their longest would make the same counts several times larger. A Project that outgrows the ceiling needs
a listing in several messages, and that is the point at which paging the rpc is worth its cost.

Nothing is cached. Every visit of the page asks the registry again, so the list is as current as the registry.

#### What a listing costs the registry

At CPG the registry is Metamist, whose server is open source. The registry that is live at CPG runs the Postgres server
of the public repository, its branch `pg-main`, which declares version 8.0.0. The facts below are read from that
branch's query code in November 2026. They are not measurements.

A listing of one project's families, with their members and their sequencing, costs the registry six SQL statements, the
access check included, whatever the number of families. The server runs one statement for each level of the query and
batches it by the ids of the level above, so no statement is issued for a single row. The fields come from three places
in one request. The project's families give the ids and the description. The project's pedigree gives each member's
family, parents, sex and affected status, since parents and affected status are exposed there and not on a family's list
of members. The project's participants give the samples with their sequencing groups, and archived groups are left out
by default. The schema requires no paging on these fields and sets no limit on the number of results. Its one limit is
on the depth of a query, and this query stays well inside it.

A family's clinical record is a second request, sent when its row is opened. It is the request that the agent's
description of a family sends, so it reads more than the page shows: the family, its pedigree rows, each member's
phenotype entries, and the members' samples with the file records made from them. It selects more levels than the
listing, so by the rule of one statement for each level it costs the registry more statements than a listing does. Each
of them is confined to the one family. A member's phenotype terms, age of onset and notes are stored as entries on the
participant, and the family's relation to a member carries notes too.

What the source cannot say is how long the server works on each row. It builds an object for every participant, sample
and sequencing group, and it parses their metadata whether or not the query asks for it. For 5,000 families of three,
the registry's response is estimated at 4.6 MB of JSON before compression. The reports of timeouts in the registry's
tracker concern project-wide queries that also read assays or analyses, which this listing does not.

The same source shows what the adapter has to allow for. The server sits behind an identity-aware proxy and accepts no
call that does not come through it, so the sample metadata service calls it through that proxy, as its own account. The
server's request timeout is 300 seconds, which is the longest a listing can take before the registry gives up. And the
server does not compress its responses, so the estimated 4.6 MB arrive at that size.

So the design is sound by the registry's query plan, and one number is left to measure: the server's time for the
largest dataset that a deployment serves. The registry states its processing time in a header of each response, and the
live adapter reads it from its first run. If that time is too long for a page, the fallback is a listing that the
service keeps for a short time, or pages with a search in the registry.

### Who sees the list

Every member of a Project sees its family list, with either role. The workbench consults no role for anything it shows,
and until case reports exist either role gives the same access to a Project ([`access-control.md`](access-control.md)
§"Two roles on a Project"). The same doc states that a member of a Project sees all of it in the browser, since the data
scope bounds the agent's path only. That covers what this page adds: the external ids, the phenotype terms and the
free-text notes of the Project's families.

The notes are free text that an institution wrote, and an external id is a name that an institution chose. Both are
shown on the conditions under which the agent reads them: before a dataset is listed in prod, the site confirms that its
participant metadata carries no direct identifiers, and it commits that its external ids are study codes
([`infrastructure.md`](infrastructure.md#real-data-in-prod)). The page renders every such string as plain text.

The web tier keeps nothing of the list beyond the request that asked for it. It caches no answer, and it writes no
request or response body to its logs or its traces. One name does stay in its database: an Analysis of a family stores
the family's external id with its inputs (§"A family is shown by its external id"). The site's commitment that external
ids are study codes therefore covers that database as well. What the web tier records about a request bounds the design:

- **The platform's request log holds the URL of every request.** So a URL carries the Project's id and nothing about a
  family's record. A family is named in a request's body, by the registry's id, and the filter runs in the browser.
- **A trace span holds an rpc's service, method and status code, and for a failed call the error's message.** An error
  that the web tier does not expect is also written to its log. So the two rpcs' failures name a record by the
  registry's id, and no status repeats a clinical value.
- **The browser keeps the listing and the clinical records in the page's memory.** It writes neither to the browser's
  storage, which holds the curator's layout and nothing about what they were working on
  ([`workbench-navigation.md`](workbench-navigation.md) §"Persisting layout arrangement, not open papers"). A page's
  title is kept in the browser's history, as every page's is, and for an Analysis of a family it holds the family's
  external id.

### Choosing a family when creating an Analysis

The composer offers the Project's families, which it reads from the compact listing that the family page reads (§"One
compact listing, and a clinical record on demand"). The form of a case analysis has a field, Family, for its one family.
The form of the free-form scenario, which names no family in its inputs, has a field, Families, for the families that
its agent may read, and the composer sends them as the request's data scope
([`analysis-scenarios.md`](analysis-scenarios.md) §"The three scenarios").

In both fields a curator finds a family by its external id or by the registry's id, and each option shows the two ids
together. Only a family of the listing can be submitted. A case analysis takes exactly one, and Families takes any
number, which includes none. The composer sends the registry's id of each chosen family, which is how a create request
names a family. For a case analysis it also sends the chosen family's external id, from the listing, and the Analysis
stores it as the name that the Project page and its title show (§"A family is shown by its external id").

The run-review harness creates Analyses through the same rpc, without the composer, and its caller gives it a family by
the registry's id. Before it creates an Analysis, the harness asks the web tier for the Project's families, which is the
listing that the composer reads, and it sends the external id of the family that has that registry id. A person then
recognises the harness's Analysis by the family's name, as they recognise one from the composer. The name comes from the
listing because the web tier checks a stated name against nothing, so a name that the harness's caller mistyped would be
stored as typed. The harness stops before it creates anything when it cannot get the listing, or when the listing does
not hold the family exactly once. When it resumes a run, it sends the name that it recorded at creation and does not ask
again. A tool other than the harness may send the registry's id alone, since the name is optional.

Creation looks nothing up in the registry. The web tier stores the id it is given, for a family scenario as for every
other ([`access-control.md`](access-control.md) §"Creation looks nothing up"), and it stores a stated name without
asking whether the registry holds that name for the family. The obvious design, with a list at hand, checks the id at
creation and refuses one that names no family in the Project. It would catch a mistyped id before a run starts. It lost
because the people it would protect do not send an id that they typed: the composer submits only families that the
registry listed a moment ago. The run-review harness is covered in the same way, since it creates nothing for a family
that the listing does not hold. That leaves a tool that sends the registry's id alone through the same rpc, and a check
would give every one of its creations a new way to fail whenever the registry is slow. And a wrong id is cheap. Where it
is the scope's only family, the agent's first call finds no family, and the run ends there. Where the scope lists other
families as well, the agent cannot read that one family, and the run carries on with the others.

When the listing cannot be loaded, the composer says so and falls back to a typed field for the registry's id, labelled
as such. A curator who has the registry's id from elsewhere can still start an Analysis. An Analysis that is created
from the typed field has no name to store, so the Project page and its title show the registry's id. The alternative is
to refuse creation while the registry is unavailable. It would stop a tool that needs no list, and it would spare nobody
a failed run that the registry's state does not already cause.

The harness has no such fallback, which is what its lookup costs. It needs the listing in order to create an Analysis,
so its creation fails while the registry is unavailable. Without the lookup the creation would succeed, and the run
would fail a moment later, when the sandbox worker asks the sample metadata service for the family's files
([`family-data.md`](family-data.md) §"Each execution reads the registry again"). One record without an external id fails
the listing of its whole Project (§"The web tier's rpcs"), and it then stops the harness for every family of that
Project.

### The web tier's rpcs

The sample metadata service has three rpcs for the web tier, beside the agent's `DescribeFamily` and the worker's
`ListFamilyFileLocations`. Two of them serve the family list, and the third serves the reads view of a case analysis.
The web tier reaches the service through a port of its own, with a fixture and a live adapter, as it reaches the
literature service. For the family list, the browser calls two methods of the same names on the web tier's own contract
with the browser, which is where the membership check runs. Both contracts are changes of their own, and this section
fixes what the service's has to say.

**`ListProjectFamilies`** answers with the compact listing.

- The request names the Project by its id, and the answer lists every family of the Project's dataset.
- A row carries the family's registry id and its external id, and for each member their participant id, their external
  id, their sex, whether they are affected, their father and mother where those are members of the family, and what was
  sequenced, as the distinct sequencing types of their samples. An external id is never empty, as in the agent's
  description of a family, and a record without one is a fault in the registry. One such record fails the listing of its
  whole Project, with a status that names the record, as one faulty registration stops a turn
  ([`family-data.md`](family-data.md)).
- The bounds are the ceilings of the listing, 10,000 families, 30,000 members and 4 MiB, and the existing bound of 64
  members in a family. An external id has the bound that it has in the agent's description of a family.

**`DescribeProjectFamily`** answers with one family's clinical record.

- The request names the Project and the family, by the registry's ids.
- The answer carries the family's two ids and the registry's description of it. It carries each member as the agent's
  description of a family carries one, in the same message and under the same bounds, external id included. Reusing the
  message is what keeps the two answers from drifting apart, and it brings the labels of the phenotype terms with it.
  Like the agent's description, the answer states the release of the ontology that the labels come from. A family at
  every bound of the member's message comes to an estimated 3 MB.
- The answer lists the family's file sets by their kind and the samples that each was made from. It carries no file of a
  set and no storage location, since a browser is told which data exists and never where it lies. The family list does
  not show the file sets. They are there for the Case widget of a case analysis, which reads the family of its Analysis
  through this rpc and says which data exists for whom, and for the reads view, which draws a track for each sample that
  has aligned reads ([`analysis-scenarios.md`](analysis-scenarios.md) §"The family in a record and in the registry").

**`ResolveProjectSampleReads`** answers with the place of one sample's aligned reads.

- The request names the Project, a family and a sample, by the registry's ids.
- The answer carries two storage locations, of the sample's aligned reads and of their index. It carries nothing else of
  the file set and nothing of the family.
- It answers `NOT_FOUND`, in one wording, where the dataset holds no such family, where the sample is not a sample of
  that family, and where the sample has no file set of aligned reads.

The web tier calls it from the route that serves the reads view, with the Project and the family of the Analysis that
the view belongs to, and it reads only an object at a location inside that Project's dataset storage
([`document-widgets.md`](document-widgets.md) §"Widgets over live data carry references, not bytes"). No method of the
browser's contract corresponds to it, because the browser never sees a storage location. It receives the bytes.

All three rpcs admit the web tier and not the agent. None takes a session, and none applies a data scope, because a
scope belongs to an Analysis and bounds its agent. The agent's `DescribeFamily` differs in both: it answers for one
family inside its session's Project and scope, and its file sets also name their files. Their statuses follow the
service's existing ones:

| Status                | When                                                                                               |
| --------------------- | -------------------------------------------------------------------------------------------------- |
| `INVALID_ARGUMENT`    | The request is malformed: no Project, or a blank or over-long id.                                  |
| `NOT_FOUND`           | The registry holds no dataset for the Project, or the dataset holds no such family.                |
| `FAILED_PRECONDITION` | A fault in the registry's records, or a Project beyond a ceiling. No answer is cut down to fit.    |
| `INTERNAL`            | The service's registry adapter answered a family, a member or a sample twice.                      |
| `UNAVAILABLE`         | The registry gave no usable answer: it could not be reached, it failed, or it refused the account. |

A status names a record by the registry's id and repeats no clinical value (§"Who sees the list"). For the two rpcs of
the browser's contract, the web tier passes the message of a `FAILED_PRECONDITION` on to the page, which shows it: a
member of the Project may read the id of a family's record, and whoever keeps the registry needs it to correct the
record. The route that calls `ResolveProjectSampleReads` does not pass the message on. Its fault is in a record of
storage locations, and a browser is never told where data lies, so that route answers with a fixed sentence and writes
the service's message to the web tier's log ([`document-widgets.md`](document-widgets.md) §"Widgets over live data carry
references, not bytes").

The adapters change with the rpcs. The fixture's seeded families and members carry external ids, invented like the rest
of the seed, as the agent's description needs them too. The live adapter reads a whole dataset's families in one request
to the registry (§"What a listing costs the registry"). Where a registry records several external ids for one record,
which of them is shown is the adapter's business, as the choice of a registry's fields is for every other entry.

## Alternatives considered

- **The list on the Project page itself.** One page would hold the composer, the Analyses and the families, and a
  curator would see everything about a Project at once. It lost because the Project page is drawn on the server from the
  web tier's own rows, and waits only for the auth service and the web tier's database. With the list on it, every visit
  of a Project would ask the registry for a listing, and a slow registry would hold up the page that leads to every
  Analysis.
- **A family's clinical record fetched as its row scrolls into view.** The records of the rows on screen would be there
  without a click, which is closer to the list that curators know. It lost because a curator who scrolls through a
  thousand families would fetch a thousand clinical records to look at none of them, at one registry query each.
- **A link to one family's row.** A URL that names a family could be shared and bookmarked. It would name the family by
  the registry's id, which is unique and safe in a URL, and it waits for the page of one family.

## Open questions

- **The registry's time for the largest listing.** By its query plan a listing costs the registry a fixed number of
  statements (§"What a listing costs the registry"). The server's own time for each row is not known. The live adapter
  reads it from the registry's response when it first runs against the largest dataset, and the fallback applies if it
  is too long.
- **Opening a list that holds clinical records is not recorded.** The web tier records which rpc was called and not for
  whom or for which family. Whether a site needs a record of who opened which family's clinical record is a question for
  the first site that holds real data.
