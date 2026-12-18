# Design: access control

**Related:** [`workspace-model.md`](workspace-model.md) (Projects, and the rule that a non-member gets "not found");
[`security.md`](security.md) (the single default-on chokepoint every critical check follows);
[`rpc-authorization.md`](rpc-authorization.md) (service callers, and the session token an agent's calls carry);
[`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) (how a session carries its data scope to the services);
[`family-data.md`](family-data.md) (the sample metadata service, and how a family's files reach the agent's sandbox);
[`frontend-framework.md`](frontend-framework.md) (the web tier these checks run in);
[`infrastructure.md`](infrastructure.md) (the cloud setup around it).

## Overview

Themis holds data that only some people may see. A Project is one dataset together with the people who work on it, and a
person outside a Project must not even learn that it exists ([`workspace-model.md`](workspace-model.md)). Each person on
a Project holds one or both of two roles, manager and curator, which today decide what they may do on the Project's
curation surface. This doc decides how Themis learns who those people are and which roles they hold, how a request is
tied to one of them, and where the access decision is made.

Who may see which data is decided outside Themis, by whatever process governs data access at the site that deploys it.
At CPG, the one site that deploys Themis today, that process is project management, which records each approval as an
entry in `projects.yaml`: a set of datasets and the people approved to see them. CPG calls such an entry a project. It
is not a Themis Project: one CPG project can cover several datasets, and each of them can be a Project of its own.
Themis takes the outcome as one JSON document of access control lists, which this doc calls the ACL. It holds two lists
for each Project, its managers and its curators, and a person who holds a role on at least one Project is admitted to
the deployment. The ACL is the only thing Themis needs from the site, so a site can deploy Themis by producing that
document with whatever tooling it already has. The site also provides the place it goes: a secret that the site creates
in the deployment's own cloud project and on which it grants read to Themis's auth service. Each change at the site
becomes a new version of that secret.

Checking who someone is and deciding what they may reach are separate jobs, and the design gives them to separate
components. Google's Identity-Aware Proxy (IAP) authenticates. It stands in front of the web tier, admits any signed-in
Google account, and adds to every request it forwards a statement it has signed that names the account's email address;
the web tier verifies that signature before it believes the address. The auth service authorizes. It is the only Themis
service that reads the ACL, and it answers two questions: which Projects a person may reach (none means they are not
admitted), and which Project an agent's session token is bound to. Both answers come from the same copy of the ACL, so a
change to it reaches people and agents at the same moment.

The agent reads a family's records and files, and two Themis components fetch them for it
([`family-data.md`](family-data.md)). The sample metadata service is the only component that reads the site's sample
registry, and it tells the agent who is in a family and which files exist for it. The sandbox worker, the trusted
process that runs the agent's code in an isolated guest, reads those files from the Project's dataset storage and hands
the guest the bytes that it asks for. Which files the guest may ask for is fixed at the start of each of the worker's
executions. That flow is why a Project is one dataset. It is also why the site makes two grants for each Project: read
on the dataset's registry records to the account the sample metadata service runs as, and read on the dataset's storage
to the account the worker runs as.

A person reads the same storage in one place. A curator who doubts a candidate variant looks at the aligned reads behind
it, in the working document of a family's case analysis. The web tier serves those bytes itself: for each range that the
viewer asks for, it checks that the caller is a member of the Analysis's Project, reads the range from storage and
streams it to the browser. It reads with its own access, so the site makes a third grant for each Project: read on the
dataset's storage to the account the web tier runs as. That grant puts read access to every Project's files into the one
Themis component that the internet can reach, and the design states what that widens.

A Project can hold more data than an agent should read. A benchmark keeps many synthetic cases in one dataset, and those
cases share background genomes, so an agent that could read a neighbouring case could compare the two genomes and
recover the variant planted in its own. Every Analysis therefore has a data scope, which states which of its Project's
data the agent may read: a list of families, named by the ids the site's sample registry assigns them. The list may be
empty, and the agent of such an Analysis reads nothing from the registry. No scope stands for a whole Project, because a
scope has to mean the same for a family's records and for its files, and Themis cannot yet serve a whole Project's
files. The web tier fixes the scope when it creates the Analysis. Every service that reads the Project's data for the
agent receives the scope with the session, and checks on each call whether what is asked for belongs to it. The scope
lists families and nothing below them, so a sample that is registered for a family later is within the scope from the
moment it is registered.

IAP checks very little: anyone can create a Google account, so it keeps out nobody who sets out to get in. What it does
is keep anonymous traffic, about 40% of the requests on the development deployment, from reaching any Themis code, so a
flaw in the web framework that can be exploited before login is not open to the whole internet. That protection costs
about 280 ms on every request and ties authentication to Google's proxy, and the design accepts both.

The web tier asks the auth service at both of its checkpoints on every request and keeps no answer beyond the request.
That costs internal calls, but it leaves exactly one cache, in one service, with one rule for what happens when the ACL
cannot be read: the service serves its last good copy for a bounded time and then refuses everyone.

The figure shows the whole design as CPG runs it. CPG's tooling is cpg-infrastructure, the repository whose merges
provision CPG's cloud. On every merge it turns CPG's records (the users, the `projects.yaml` approvals, each dataset's
Themis role lists and each deployment's settings) into that deployment's ACL, which it adds as a new version of the
deployment's secret, and into read grants on each listed dataset's storage. On the right are the Themis components that
read what it writes. Names and datasets in the figure are made up, apart from CPG's file names and its naming of cloud
projects and buckets.

![How CPG writes Themis's ACL, and which Themis components read it](access-control/acl-at-cpg.svg)

## Background

### People, Projects and datasets

A dataset is a consented collection of samples and their metadata ([`../../GLOSSARY.md`](../../GLOSSARY.md)). A Project
is one dataset together with the people who work on it, and its id is the dataset's name.

Each person on a Project holds one or both of two roles. A manager runs the Project's curation: they register the
variants to be classified, assign curators to them and read the curators' compared answers. A curator works the
worksheets assigned to them ([`curation-surface.md`](curation-surface.md)). Either role makes a person a member of the
Project, and the members of a Project see its Analyses; nobody else does. Outside curation the two roles do not differ
yet.

Admission to the deployment follows from the roles: a person is admitted when they hold a role on at least one Project.
Admission is what the surfaces that belong to no Project need, such as the shared literature corpus. The deployment's
operator account is the one exception to the rule, described under §Programmatic callers. Take a small deployment:

| Person                 | Manager of | Curator of | Admitted |
| ---------------------- | ---------- | ---------- | -------- |
| `john.doe@example.org` | `ds-a`     | `ds-a`     | yes      |
| `jane.roe@example.com` | none       | `ds-b`     | yes      |
| anyone else            | none       | none       | no       |

John runs the curation of Project `ds-a`, which is the dataset `ds-a` and the people who work on it, and curates in it
too. Jane is an external curator on Project `ds-b`. Every other account is refused at the door.

### Families, participants and samples

A site keeps what it knows about a dataset in its sample registry, which at CPG is Metamist. Themis uses the same words
for a registry's records whichever registry a site runs.

A family is a group of related people that the registry records as one unit, under an id the registry assigns. The
registry also records what the submitting clinic or laboratory calls the family, its external id, and it records one for
each participant. The registry's id is the key that Themis uses everywhere. The external id is the name a curator knows
a family by, and the agent uses it when it writes about a family ([`family-data.md`](family-data.md) §"An id is a key,
and an external id is a name"). Each person in a family is a participant, and this doc also calls them a member of the
family. The registry records each member's parents, their sex, whether they are affected, and their phenotypes. A sample
is one sequencing of a participant. A participant who was sequenced as an exome and later as a genome therefore has two
samples, and a relative who was never sequenced has none. Finally, the registry records the files that were made from
samples. A CRAM is made from one sample, while a family's structural-variant calls, or a joint call across a dataset,
are made from several.

Files are where the agent meets samples, so Themis defines the word by them: a sample is what a file's sample column
names. In a CRAM that is the sample of its read groups, and in a VCF it is each sample column. In a family's annotation
tables it is each per-member column, and the tables' manifest lists the same samples. A genotype that the agent reads
from a file therefore belongs to one sequencing of one member, and the registry says which.

Here is a toy dataset as its registry holds it:

```
dataset ds-a

  family f-7
    participant p-71   child, affected      sample s-711 (exome)    a CRAM
                                            sample s-712 (genome)   a CRAM
    participant p-72   mother, unaffected   sample s-721 (genome)   a CRAM
    participant p-73   father, unaffected   never sequenced, so no sample
    structural-variant calls, made from s-712 and s-721

  family f-8
    participant p-81   child, affected      sample s-811 (genome)   a CRAM

  a joint call, made from every genome sample in the dataset
```

These records describe the rare-disease domain, and they belong to no single kind of analysis. A family is a record of
the registry, so an Analysis of any scenario can work with one. What an agent reads from the registry is bounded by the
data scope of its Analysis. The scope lists families, and the data services enforce it: the agent reads the records and
the files of those families, and of no other family. An agent therefore reads a family only if someone named that family
when the Analysis was created. Where nobody named a family, the scope is empty and the agent reads nothing from the
registry (§The data scope of an Analysis). One scenario, case analysis, also takes a family as its input, which says
what the Analysis is about and is a separate statement from what its agent may read
([`analysis-scenarios.md`](analysis-scenarios.md) §"A family scenario names a family").

### Authentication and authorization

Authentication establishes who is calling. Authorization decides what that caller may reach. The two fail in different
ways: a broken authentication lets someone act as another person, while a broken authorization lets a real person reach
something they should not.

People authenticate with a Google account, through IAP. A browser without an IAP session is sent to Google sign-in and
comes back with a cookie that IAP set for itself. To every request it then forwards, IAP adds a header carrying a JSON
Web Token it has signed, the assertion, which names the account's email address and its Google account id and says which
service the request was meant for. Curators often sign in with accounts from outside the deploying organisation, a
personal address or a partner institution's, so IAP admits any Google account, and admission alone decides who gets
further. A Google account does not need a Gmail address: a curator whose institution does not use Google creates one for
their institutional address.

### Two paths into the data

Data is reached on two paths. On the browser path, a person's request reaches the web tier, whose `AuthorizedBackend`
lets it touch only the Projects that person belongs to ([`workspace-model.md`](workspace-model.md) §Authorization).

On the agent path, the agent working in an Analysis calls backend services, and reads the files of its families, which
the sandbox worker fetches from storage for its sandbox. Its calls carry a session token that the web tier creates when
it creates the Analysis. The web tier stores only a hash of the token, together with the Analysis's Project, and the
auth service resolves the token back to that Project and Analysis when a service asks
([`rpc-authorization.md`](rpc-authorization.md)). The agent acts for the Analysis, never for the person who started it,
so two curators opening the same Analysis see the same evidence.

Both paths need the same facts: which Projects exist and who holds which role on them. This doc gives both paths one
source for those facts.

### Constraints

- A critical check is one implementation, enforced by default, applied at the perimeter and again where the data is
  read, and it fails closed when it cannot run ([`security.md`](security.md) §One default-on chokepoint).
- An ACL is personal data. This repository is mirrored publicly, so no ACL, and no identifier of a real person, is ever
  committed here.
- IAP's default sign-in admits only accounts of the organisation that owns the cloud project. Where external curators
  sign in, the site registers an OAuth client with an external audience and sets it on IAP. At CPG that client is
  created by hand in the Google Cloud console, because Google offers no API for creating one.

## Non-goals

- **Deciding who belongs on a Project, and in which role.** That is the site's governance, such as ethics approvals and
  data access agreements. Themis enforces the outcome and keeps no opinion on how it was reached.
- **A view of the data that depends on who is looking.** What an agent's call may see follows from the Analysis, never
  from the person driving it ([`rpc-authorization.md`](rpc-authorization.md) §What a call may see).

## Design

### A request, traced

Follow John from a fresh browser to an agent's data read.

```mermaid
sequenceDiagram
    participant B as Browser (John)
    participant I as IAP
    participant G as Google sign-in
    participant W as Web tier
    participant A as Auth service
    participant S as Sandbox worker
    B->>I: GET /project/ds-a (no IAP session)
    I-->>B: redirect to Google sign-in
    B->>G: John signs in
    G-->>B: redirect back to IAP
    B->>I: GET /project/ds-a
    I-->>B: set IAP's session cookie
    I->>W: GET /project/ds-a with a signed assertion: john.doe@example.org
    Note over W: verifies the assertion's signature, issuer and audience
    W->>A: GetAccess(john.doe@example.org)
    A-->>W: Projects: ds-a (manager, curator)
    W-->>B: the Project page
    Note over S: later, John's Analysis runs an agent
    S->>A: ResolveSession(token)
    A-->>S: Project ds-a, Analysis an_…
    Note over S: serves the guest files from dataset ds-a's storage, nothing else
```

The sign-in steps run once per IAP session. Every later request carries IAP's cookie, so IAP forwards it at once with a
fresh assertion. If John is removed from both of Project `ds-a`'s lists while he is signed in, and holds no role on any
other Project, the next `GetAccess` after the auth service picks up the change answers with no Projects, which means
"not admitted". The web tier then refuses him, although IAP still lets his requests through. His Analyses keep running,
because each acts for its Analysis rather than for John. If Project `ds-a` is removed instead, `ResolveSession` stops
resolving its tokens, and every agent working in it is refused at its next call.

### The ACL is the only input

The question is what Themis reads to learn who may see what. The obvious answer is the site's own directory: most sites
already keep groups of people, and Themis could ask whether a person is in a Project's group. That needs no new artefact
and is always current.

It fails on portability and on speed. A directory query ties Themis to one directory product and to the administrative
read access that product requires, which a site may not want to grant to an application. Membership in nested groups is
also slow to resolve. Asking a hosted directory whether one account is in one group took about half a second, whatever
the nesting depth (Appendix), and a page that lists a person's Projects needs one answer per Project.

So Themis reads a JSON document whose format it owns. Every site can produce one, and reading it is fast:

```json
{
  "format": 1,
  "projects": {
    "ds-a": {
      "managers": ["john.doe@example.org"],
      "curators": ["john.doe@example.org"]
    },
    "ds-b": {
      "managers": [],
      "curators": ["jane.roe@example.com"]
    }
  }
}
```

The ACL carries rules that the auth service checks before it uses a new version. A version that breaks any of them is
rejected whole, because a half-applied ACL is a wrong one.

- Each Project holds exactly two keys, `managers` and `curators`, and each is a list of email addresses. Either list may
  be empty, but not both.
- Every email address is lowercase, and no list names the same address twice.
- A Project's key is its id, which is the name of the Project's dataset. Analyses are stored under that id, so the
  writer keeps it stable for as long as the Project lives. Datasets have no display names, so a Project has none either,
  and the id is what Themis shows for it.
- The id is a lowercase slug of letters, digits and hyphens, such as `ds-a` or `epi-2024`. It ends up in URLs, in the
  database and, through the data path, in storage locations. A shape that all of them accept as it is keeps a name like
  `..` or `cohort/2024` from meaning something else in any of them.
- No Project key appears twice. A JSON parser would otherwise keep the last occurrence and drop the earlier one without
  a word, so the roles on a Project would depend on the order in which the writer emitted them.
- An unknown `format`, or a key the format does not define, at the top level or inside a Project, is rejected, so a
  writer that moves ahead of the reader fails loudly instead of being half understood.

The ACL becomes the registry of Projects as well as of people and their roles, so the tables that hold Projects,
memberships and curation roles in Themis's database retire. An Analysis keeps its Project id. When a Project leaves the
ACL, its Analyses stay stored but become unreachable, which is the fail-closed reading of "this Project no longer
exists".

The cost is that the ACL is a copy. A change at the site reaches Themis only when the site's tooling writes a new
version, so the delay between "approved" and "can get in" is the writer's delay plus the auth service's refresh.

### Two roles on a Project

The question is whether the ACL says only who is on a Project, or also what each person may do there. The obvious answer
is membership alone. On the workbench, every member of a Project sees the same Analyses and may start new ones, and no
decision there consults a role ([`workspace-model.md`](workspace-model.md) §Authorization).

The curation surface breaks that answer. Its blind pairs rest on a split between a manager, who registers a variant,
assigns two curators to it and reads their answers side by side, and the curators, who each answer alone and never see
the other's work ([`curation-surface.md`](curation-surface.md) §Blind pairs). That split needs a record of who holds
which role. A table of the curation surface's own would be a second record of who may do what, kept by different people
from the ACL, with nothing to keep the two in step. So the ACL lists each Project's managers and curators, and curation
is bound to Projects: every variant under curation belongs to one Project, and the people who may curate it are that
Project's. A person may hold both roles, as John does on `ds-a`.

The roles carry only the curation split for now. What else a manager may do on a Project that a curator may not is
decided once case reports exist, with the abilities they need. Until then, either role gives the same access to a
Project's Analyses.

No role reaches beyond a Project. Running the deployment, the work an instance administrator would do, goes through the
operator account (§Programmatic callers). Who may act as that account is a group that Themis's stack names in its config
and the site manages apart from the ACL: at CPG, the `themis-clu` group in `cpg-infrastructure-private`. If a surface
comes to need a person who acts across Projects without the operator account, the ACL gains a top-level list beside
`projects` under a new format version, which the site's writer and the auth service adopt together.

The cost is that the site's tooling keeps two lists per Project instead of one (at CPG, `themis-manager` and
`themis-curator` beside `web-access` in the dataset's `members.yaml`), and that changing who curates a Project goes
through the site's writer rather than a click on the curation surface.

### Authentication in front of the web tier

The question is where a login is checked. The obvious answer is the cloud's identity-aware proxy in front of the web
tier, which authenticates every request before any Themis code runs, and the design takes it. The rival worth weighing
is a login that the web tier runs itself, with OpenID Connect and a session cookie. That rival saves the about 280 ms
the proxy adds to every request (Appendix), and it works on any cloud.

It loses on what an unauthenticated request can reach. With the login in the web tier, every request meets Themis code
first: the framework's request parsing and routing, the perimeter in `proxy.ts`, and the login's own handlers. A flaw
anywhere in that code is open to anyone on the internet, and such flaws in web frameworks are found often and are
severe. Two have struck the framework Themis runs on: CVE-2025-29927 let a single request header skip the Next.js
middleware that `proxy.ts` is, and CVE-2025-55182 let an unauthenticated request run code through React Server
Components. Anonymous traffic is not hypothetical either. On the development deployment it was about 40% of all
requests, mostly probes for files such as `/.env` (Appendix). Behind IAP, none of those requests reaches the container,
and a caller who wants to exploit a flaw in the web tier first has to sign in with a Google account. That is no barrier
to a determined attacker, since anyone can create such an account, but it keeps out the automated scanning that finds
and exploits a newly published flaw within hours, and the code doing the keeping out is Google's.

IAP admits any Google account: `allAuthenticatedUsers` holds the right to pass it. Restricting it to a group would split
the record of who may reach Themis between the group and the ACL, with nothing to keep the two in step (§Alternatives
considered). Any Google account includes every service account in every cloud project, and the ACL refuses those like
any other address it does not list.

The web tier believes only the signed assertion. IAP also passes the email address in a plain header, but anything that
reaches the container could set that header, so the web tier ignores it. It verifies the assertion's signature against
Google's published keys, and checks that IAP issued it, that it has not expired, and that its audience is this web
service, so an assertion minted for another IAP-protected service is refused. The email address it then uses comes from
the verified claims. Cloud Run accepts requests to the web service only from the load balancer, and only IAP's own
service account may invoke it, so a request that reaches the container came through IAP. The assertion check holds even
if that configuration is wrong.

The web tier checks twice, as [`security.md`](security.md) requires. The perimeter in `proxy.ts` runs on every path and
denies by default. One path is exempt, the health check, because the platform's probe reaches the container directly and
carries no assertion. Every other path needs a valid assertion with an admitted caller behind it, or the request is
refused. On one of them the admitted caller is fixed instead of read from the ACL: the path of the scheduled ping
accepts only the service account that Cloud Scheduler sends the ping as, and it does nothing except send a health check
to the auth service ([`infrastructure.md`](infrastructure.md#a-ping-keeps-the-web-app-and-the-auth-service-in-memory)).
The data seam, `userContext`, verifies the assertion again and asks `GetAccess` again where data is read. The two checks
do not share an answer, because the data seam's check exists to hold when the perimeter has been bypassed, and so it
cannot rely on what the perimeter learned. A request therefore costs up to two `GetAccess` calls.

Themis keeps no session of its own. IAP's cookie is IAP's, and the web tier learns the caller afresh from each request's
assertion. The auth service decides on every request what that person may reach, so revoking access is an edit to the
ACL: removing a person ends their access within about a minute of the new version being written, however long their IAP
session still runs.

An alternative is to have the auth service verify the assertion too, so that a compromised web tier could not invent
identities. That buys nothing. The web tier is already trusted with more than identity: it calls backend services as
itself and derives the session tokens agents carry. An attacker who controls the web tier has those regardless.

The cost is the 280 ms on every request, and authentication that depends on Google's proxy. The assertion check is the
one piece of the web tier that knows about IAP; a site on another cloud would need an equivalent proxy in front, and a
verifier for that proxy's assertion. The framework also still has to stay current, because every Google account reaches
it.

### Programmatic callers

Some callers have no browser. An operator driving a deployment by hand, or the review loop that replays Analyses
([`run-review-loop.md`](run-review-loop.md)), acts as the deployment's operator service account, `themis-clu`, rather
than as a person. Such a caller cannot sign in through a browser, so it presents a short-lived token that the service
account signs through the cloud's IAM, whose audience is the web app's address. IAP accepts that token as it accepts a
person's sign-in, and forwards the request with the same kind of assertion, naming the account's email address. The web
tier therefore has one way to authenticate a caller, whoever it is.

From there the caller is treated like a person, with one difference in what `GetAccess` answers. For a person, the
answer comes from the ACL alone. The operator account is admitted to the deployment and holds both roles on every
Project in the ACL, whether or not the ACL lists it. The auth service recognises the account by its id, `themis-clu`,
which it completes into an email address with the cloud project it runs in, the same way the data plane completes every
first-party account ([`rpc-authorization.md`](rpc-authorization.md)).

The obvious design would list the operator account in the ACL like a person, so that the ACL stays the only source of
admission. Two facts break it. The first is that the ACL is the site's record of which people it has approved for which
data, while the operator account belongs to Themis. The site would have to learn the account's address in every
deployment and add it to every Project, although none of the site's approvals covers it. The second is that listing the
account would restrict nothing. On the data plane the same account is already admitted on every rpc, as the `CALLER_CLU`
principal ([`rpc-authorization.md`](rpc-authorization.md)), so a Project that the ACL left it off would be closed on the
web path and still open on the data plane. Where the account may act is therefore decided where its data-plane reach is
decided, by who may impersonate it. Themis's stack grants that right to one group, which it names in its config, and the
site manages the group's members apart from the ACL. At CPG it is the `themis-clu` group in
`cpg-infrastructure-private`, and it serves every deployment. The site never lists the account in the ACL.

The cost is that admission has a second source beside the ACL, fixed in the auth service rather than written by the
site. In production, whoever is granted the right to impersonate the operator account reaches every Project through the
web tier for as long as the grant lasts. That is the same reach `CALLER_CLU` already gives them on every data-plane rpc.

### Authorization in the auth service

The question is who reads the ACL. The obvious answer is the web tier for people and the auth service for sessions,
since the web tier already decides Project membership today. That gives two readers, one in TypeScript and one in
Python, each with its own parser, its own cache and its own idea of when the ACL last changed. For up to a cache
lifetime they can disagree: the web tier can admit someone to a Project whose agents the auth service already refuses.
Two implementations of one critical check is what [`security.md`](security.md) rules out.

So the auth service ([`themis/services/auth`](../../themis/services/auth)) is the only service that reads it, and it
answers through two rpcs that share one evaluator and one grant type, a Project as the ACL states it:

- **`GetAccess`** takes an email address and returns a grant for each Project on which the person holds a role, with the
  roles they hold there. The answer carries no separate admission flag: an empty list means the person is not admitted.
  The operator account gets both roles on every Project. Only the web tier may call it.
- **`ResolveSession`** takes a session token and returns the Analysis, the grant for its Project, and the data scope and
  ClinVar mask the Analysis was created with ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §"A session is
  context"). The grant carries no roles, because an agent acts for its Analysis rather than for a person. It refuses a
  token whose Project is no longer in the ACL.

One rpc taking "an email or a token" would merge two different callers. Who may call an rpc is declared per method in
the proto ([`rpc-authorization.md`](rpc-authorization.md)). `GetAccess` must admit only the web tier, because it trusts
the email it is given. `ResolveSession` admits every data-plane service and declares no caller restriction, because it
is the rpc that admission itself is derived through. Two thin methods over one evaluator keep that declaration where the
existing design puts it.

`GetAccess` looks at first like it breaks a rule in [`rpc-authorization.md`](rpc-authorization.md): a person is resolved
from a token, never asserted in plain form. That rule protects the agent path, where calls are relayed by the sandbox
worker, a process next to model-driven code that could fabricate a plaintext claim. The web tier relays nobody's claim.
It verified IAP's assertion itself, the auth service verifies the web tier's own service identity on each call, and the
sandbox worker cannot call `GetAccess` at all.

The cost is availability and latency. When the auth service is down nobody gets in, a dependency agent calls already
have. Each checkpoint adds an internal call; whether that needs a short cache in the web tier is an open question that a
measurement settles.

### The agent reads its Project's dataset as files

The permissions in this doc exist for one flow: an agent reading a family's records and files.
[`family-data.md`](family-data.md) designs that flow, and this section decides the grants it rests on.

The figure follows the flow on CPG's development deployment, where a curator starts a case analysis of a family in
Project `validation`. The web tier stores the hash of the Analysis's session token with the Project, the Analysis and
its data scope, and the agent's session carries the token, never the curator. The agent's code runs in the guest, a
sandboxed process with no credential and no network that leads anywhere, launched afresh for every tool call. Its ways
out are sockets into the sandbox worker. Through one, the hatch, the worker forwards an allowlisted set of calls.
Through another, the file channel, a second process that the worker starts for each execution answers the guest's reads
of files. That process holds the sandbox account's token and is handed neither the session token nor the worker's access
token for model requests ([`sandbox-worker.md`](sandbox-worker.md)).

![At CPG: a family's records and files reach an Analysis's sandbox](access-control/data-path-at-cpg.svg)

On this path two Themis components read the site's data, each under an account of its own. The sample metadata service
reads the sample registry. Through the hatch it answers the agent's `DescribeFamily` call with a family's members, their
samples and the family's files, and it tells the sandbox worker which files the session may read and where they lie. The
sandbox worker reads the dataset's storage, as the sandbox account. When an execution of the worker starts for an
Analysis, it writes down every file of the families in the Analysis's scope, one by one, in the session's file map. The
guest then asks the worker for a file by its name and for a range of its bytes, and the worker reads that range from
storage and hands it over. The worker reads the storage of the session's Project and of no other
([`family-data.md`](family-data.md) §"The guest reads its files through a channel that the worker serves").

The sample metadata service resolves the session through `ResolveSession` on every call, so its answer comes from the
ACL and the session as they stand at that moment: Project `validation`, which is the dataset `validation`, and the
Analysis's data scope. It answers only for a family that belongs to that dataset and lies in the scope (§The data scope
of an Analysis). The worker resolves the session as well, when an execution starts, and learns the Project and the data
scope from the auth service's answer. Before it enters a file in the map it checks that the file sits in that Project's
dataset storage, in the storage tier this deployment reads. If any file lies anywhere else, the execution does not
start. For this the sandbox account holds the right to invoke the auth service.

Each deployment reads one tier of every dataset. At CPG a tier is a dataset's namespace: `main` or `test`, each with a
bucket and a Metamist project of its own (`cpg-<dataset>-main` and `<dataset>`, or `cpg-<dataset>-test` and
`<dataset>-test`). The development deployment reads `test`, so the sample metadata service asks Metamist's
`validation-test` project, and every file that the worker serves to an Analysis of that Project has to lie in its
bucket, under `gs://cpg-validation-test/`.
    <!-- screen-ignore: public, non-sensitive CPG names, kept as the worked example -->

In the guest the files have names under `/data/<family>/`, built from the registry's ids. The agent reads them with
ordinary tools such as `samtools`, which ask the worker for the ranges of a file that they need. The files of a family's
annotation tables are the one exception to those names: each keeps its own file name inside the set's directory
([`family-data.md`](family-data.md#a-file-of-annotation-tables-keeps-its-own-name)). Throughout, only Themis's own
services and the trusted worker read the registry and the storage. The guest never holds a credential for either, and it
never learns where in storage a file lies.

The permissions follow from this flow:

- **A Project is one dataset** because a dataset is what the site's registry and storage are divided by. The sample
  metadata service's check that a family belongs to the Project needs the Project to name one set of registry records,
  and the worker's check that every file sits in the Project's storage needs it to name exactly one storage location. A
  Project over several datasets would need both checks for each.
- **The site grants read on each Project's dataset in the sample registry, in the deployment's tier, to Themis's sample
  metadata account**, the account the sample metadata service runs as. No other Themis account holds a grant on the
  registry. The registry answers the sample metadata account for every dataset it may read, which is why the sample
  metadata service checks on each call that what it was asked about lies in the session's Project. At CPG this grant
  belongs in the merge that writes a deployment's ACL: read on that ACL's Metamist projects, in the deployment's
  namespace.
- **The site grants read on each Project's dataset storage, in the deployment's tier, to Themis's sandbox account**, the
  account the sandbox job and its worker run as, because the worker is what reads the files for the guest. A separate
  account for the storage would add a credential without narrowing who reads, since the worker would still be the
  process that reads from the storage. At CPG, the merge that writes a deployment's ACL also grants the sandbox account
  read on exactly that ACL's datasets, in the deployment's namespace.
- **A deployment reads one tier of each dataset**, such as the test tier for development and the main tier for
  production. A test tier can still hold a real subset of participants, so the tier alone cannot keep participant data
  out of a deployment that must not hold it. The site's allowlist of datasets does that: a dataset left out of the
  development deployment's ACL is not a Project there, and nothing in development reads it. At CPG the allowlist is each
  deployment's `project_allowlist` of `projects.yaml` projects, and development's names only `cpg-open-datasets`, the
  project of CPG's open datasets. The same allowlist keeps the people of one deployment out of another. The demo
  deployment's names one project, `themis-demo`, which no other deployment's allowlist names. A person who is on that
  dataset's role lists and on no other dataset's is therefore let into demo and refused by every other deployment
  ([`infrastructure.md`](infrastructure.md#an-environment-for-showing-themis)).
- **Within its tier, the sandbox account reads only the dataset's primary bucket**, because that is where the sample
  registry points. Files are found only through the registry, so a bucket that the registry never names would be read
  access that nothing uses. At CPG, Metamist registers the outputs a case analysis needs in `cpg-<dataset>-<namespace>`:
  CRAMs, gVCFs, the joint call and Talos's results. The namespace's `-analysis` bucket holds human-readable summaries,
  and its `-tmp` bucket holds scratch files that expire after eight days. Data produced for Themis, such as a family's
  annotation tables, is therefore written to the primary bucket and registered in Metamist.

Both reads act for the Analysis, as the rest of the agent path does, and ignore who holds which role. The sample
metadata service resolves the session on every call, and the worker resolves it again before each guest launch of an
execution whose file map holds a family's file ([`sandbox-worker.md`](sandbox-worker.md) §"The session is resolved again
before each launch"). Removing Project `validation` from the ACL therefore stops the agent's reads of the registry and
of the files from its next call: the token no longer resolves, so the sample metadata service refuses and the worker
launches no guest. Removing the curator who started the Analysis does not, because its agent never acted for them.

### The web tier serves a family's reads to a member of the Project

The grants above keep a dataset's files on the agent path: the sandbox account reads them, for an Analysis, and no
person's request touches storage. One surface needs a person to read a file. The working document of a case analysis
lists candidate variants, and a curator who doubts one opens the aligned reads at its position, for each member of the
family who was sequenced ([`document-widgets.md`](document-widgets.md) §"Widgets over live data carry references, not
bytes"). A genome's CRAM holds many gigabytes and the viewer reads a few ranges of it.

The obvious design hands the browser a signed URL. The web tier checks the request, signs a read URL into storage that
is good for a few minutes, and redirects the browser to it, and the browser fetches the ranges from storage. No byte of
the file then passes through the web tier, a container that is sized for pages.

That design breaks on what a signed URL is when the file is a participant's genome. A signed URL is a bearer capability:
whoever holds it reads the object until the URL expires, and storage asks nothing further. The membership check would
therefore run once for each file, when the URL is signed. A curator who is removed from the Project would keep reading
the reads that an open tab had already asked for until the URLs expired, and so would anyone a URL leaked to, from a
browser's history or a proxy's log. The URL would also show the browser the name of the dataset's bucket and of the
sample's object. And a browser reads another origin's storage only where that storage carries a CORS policy admitting
the page's origin, so the site would have to set such a policy on the storage of every dataset.

So the web tier serves the bytes itself. The viewer asks the workbench's own origin for a range of a file. The web tier
checks the request as it checks every other one, reads that range from storage as its own account, and streams it to the
browser. The check runs for every range, so a removal from the ACL stops the next read. The browser holds no URL into
storage and learns no storage location, and the dataset's storage needs no CORS policy, because no browser reads it.
CPG's variant browser, seqr, serves reads to its users in the same way.

The web tier's account therefore has to be able to read the files. So the site grants read on each Project's dataset
storage, in the deployment's tier, to Themis's web account, which is the account the web tier runs as. The grant covers
the same storage as the sandbox account's grant: the dataset's primary bucket in the tier that the deployment reads. At
CPG it belongs in the merge that writes a deployment's ACL, beside the sandbox account's grant, and it is all that the
reads view needs from the site.

The web tier serves one kind of file to one kind of reader:

| Question                  | Answer                                                                                                                                                                                                                                                                                                                                                     |
| ------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| What may be read          | The aligned reads of one sample, and their index. The sample has to be a sample of the family that the Analysis names in its inputs, so only an Analysis of a family scenario has reads.                                                                                                                                                                   |
| For whom                  | A signed-in person who is a member of the Analysis's Project, in either role.                                                                                                                                                                                                                                                                              |
| How the person is checked | As on every other request: the perimeter admits them, and `AuthorizedBackend` loads the Analysis only for a member of its Project, from the auth service's answer for that request. A non-member gets "not found".                                                                                                                                         |
| How the file is checked   | The sample metadata service says where the sample's reads lie, and answers only for a sample of that family in that Project's dataset. It refuses a registered location whose object name has an empty, `.` or `..` segment. The web tier then reads only an object inside that Project's dataset storage, and makes the same check of the segments again. |
| How often                 | On every request, which is every range that the viewer reads.                                                                                                                                                                                                                                                                                              |

The request names the Analysis and the sample and nothing else. The Project and the family are read from the Analysis,
so a request cannot ask for a sample of another family by naming one. The check that the location lies in the Project's
storage is the check that the sandbox worker makes before it serves a file (§The agent reads its Project's dataset as
files), and it is there for the same reason: a fault in the registry must not turn into a read outside the Project. The
bucket is the one that the deployment's storage template gives for the Analysis's Project, so no answer of the registry
can choose it. An object name with an empty, `.` or `..` segment is refused twice, by the sample metadata service when
it resolves the sample's reads, as a fault of the registry's record, and by the web tier before it asks storage for
anything. The web tier's storage client puts the object's name into the path of a URL, and whatever resolved such a
segment there would read an object other than the one that was checked.

The data scope of the Analysis plays no part here. The scope bounds what the agent reads, and a person acts for
themselves (§Costs). A member of a Project may see every family of it, and can start a case analysis of any of them.

The viewer reads one more thing, the reference genome that the reads are aligned to. A second route serves it in the
same way, as ranges that the web tier reads and streams, so the view has one mechanism and the browser one origin to
ask. The genome is public data in the stack's own resources bucket and belongs to no Project, so that route checks
admission to the deployment and no membership, and the request names no Analysis. The web tier's account reads the
resources bucket by a grant that Themis's stack makes. That grant needs nothing from the site and reaches no participant
data.

The paper pane reads storage for a person as well, and the web tier serves a paper's markdown, PDF and files in the same
way ([`document-pane.md`](document-pane.md) §"Backend seam"). For a paper each step of the argument against a signed URL
is weaker. The corpus is shared by every Project, so the check is admission to the deployment, and a leaked URL would
hand out a publisher's licensed text and nothing of a participant. The full-text bucket is the stack's own, so its CORS
policy would be the stack's to set. A signed URL would still let a person who was removed from the ACL read on until it
expired. It would also keep a set of things in the deployment for the paper pane alone: a CORS rule on the full-text
bucket, the storage host in the content security policy of every page, and the web account's permission to sign as
itself. Without them, a page of the workbench reads what Themis stores from the workbench's origin and from nowhere
else, and the web tier's check of a request is the only way to a stored byte, for a paper as for a genome. One page asks
hosts outside Themis for anything at all. The splice look-up page fetches public splice predictions and annotation
tracks for one variant, which a curator typed or followed a link for. It reads nothing of a Project, and its policy
lists no storage of Themis ([`splice-lookup.md`](splice-lookup.md)).

The cost of this design is that the bytes of the reads pass through the web tier. What a view moves is small beside the
file. The viewer reads a CRAM's header and the blocks that the file's index places at the variant's position, each as
one range, and it reads the index whole, which is small. The web tier streams a range as it arrives from storage and
holds none of it, so a large range costs it a connection for longer and no more memory. A request for a CRAM or for the
genome's sequence that names no range is refused, so a stray request does not pull a whole genome through the service.

A range can still name the whole file. `Range: bytes=0-` is one valid range from the first byte to the last, and a
request that carried it would be streamed a CRAM of many gigabytes. So the two routes refuse a range of a CRAM or of the
genome's sequence whose bytes number more than 32 MiB, with a 400 and a sentence that states the limit. The range is
measured as it lies in the file. A range that runs past the end of the file is cut off at the end first, which HTTP
prescribes and the viewer relies on, and what is left is counted. An open-ended range and a range of the file's last
bytes are counted by the bytes that they reach. HTTP would let the web tier answer an overlong range with its first 32
MiB instead. The routes refuse it, because the viewer takes the bytes of an answer for the bytes that it asked for. A
shortened answer would reach it as a damaged file, or as a stretch of the reference of the wrong length, where a refusal
fails the load with a status. That status is 400, because the viewer takes a 416 to mean that it read past the end of
the file.

The two indexes are served whole, and the same limit holds for them. Where a CRAM's index lies is the registry's record
to say, so a faulty record could name an object of any size as an index, and without a limit a request for it would be
streamed whole. An index of more than 32 MiB is answered 400, to a request for the whole file and to a range that is
longer than the limit alike. Real indexes lie far below it, which follows from their formats. A CRAM's index holds one
line of six numbers for each slice and is compressed with gzip. A genome sequenced to 30-fold coverage with reads of 150
bases has about 600 million reads, so with 10,000 reads for each slice its index has about 60,000 lines, which is a few
megabytes before compression. The genome's index holds one line of five fields for each sequence of the reference. A
human reference has a few thousand sequences with its alternate and decoy sequences, so its index is a few hundred
kilobytes.

The limit holds for the files of the reads view alone. A paper's objects and the packs of a workspace repository are
served whole and have no limit, for the reasons that the paragraphs on papers and on packs give below.

The limit has to lie above the largest range that the viewer asks for, and neither file format bounds that range. The
viewer is the igv.js library, and its requests were read from its source at the version that the web app pins. It reads
a CRAM through a small cache, which asks for at least 10,000 bytes at a time and for 1,000 bytes more on either side.
Its largest reads are of slices. A slice is the unit in which a CRAM compresses its reads, and the file's index lists
each slice with its length in bytes. The library fetches each slice that the index places at the locus in one range of
the slice's length. How long a slice is depends on the program that wrote the file. htslib, the library behind samtools,
closes a slice after 10,000 reads or 5 million bases, whichever comes first, unless it is told otherwise
([samtools manual](https://www.htslib.org/doc/samtools.html), `seqs_per_slice`). In BAM, which does not compress a read
against the reference, a base takes four bits and its quality a byte. So 5 million bases with their qualities come to
7.5 MB before any compression, and CRAM compresses them. A slice written with htslib's defaults stays below that unless
its read names and tags outweigh its bases.

The largest range of the genome follows from the same slice. A CRAM stores its reads as differences from the reference,
so the library decodes a slice against the stretch of the reference that the slice's reads cover. It asks for that
stretch in one range, and never for less than 100,000 bases. The tracks ask for less than that themselves, because the
library draws reads only where the view spans at most 30,000 bases, and it loads three widths of the view. Take a genome
sequenced to 30-fold coverage with reads of 150 bases. A slice of 10,000 reads covers about 50,000 bases, so the range
of the genome is the minimum, about 100 KB. A slice of an exome covers far more, because an exome's reads lie in exons
that are spread along the chromosome. An exome of 50 million reads has 5,000 slices over 3.1 billion bases, which is
about 600,000 bases for each slice on average. The genome's file holds one byte for each base and a line break after
each line, so 32 MiB of it is a stretch of about 33 million bases.

So 32 MiB is about four times the largest slice that htslib's defaults write, and it covers a slice whose reads span 33
million bases of the reference. It is a chosen value, and a file can exceed it. htslib's `archive` profile raises the
default to 100,000 reads for each slice, and a slice whose reads lie on both sides of a long stretch without reads
covers that whole stretch. A read of such a slice is answered 400. The track of that sample then fails to load at that
locus, with the library's own message, which gives the status. The route's sentence, which states the limit, is in the
answer's body, and the view has no wording of its own for it. Whether a site's files reach the limit has not been
checked (§Open questions).

The limit bounds how many bytes one answer carries, and the web service's request timeout bounds how long one answer may
take. Cloud Run ends a request that has not finished after 300 seconds, and one instance of the web service holds at
most 80 requests open at once. Both values are the ones that Cloud Run gives a service which states none. The stack
states them all the same ([`web.py`](../../infra/themis_infra/web.py)), so that the two values this section rests on are
written down in the stack's code. Nothing so far argues for other values.

The limit and the timeout do not bound a reader that is slow. The web tier sends a streamed answer only as fast as the
browser takes it, so a client that takes its bytes slowly holds a request open until the timeout, however short its
range is. Both of today's stacks let the web service grow to two instances, which is 160 requests at once, and every
page of the workbench is served from the same 160. The route for the genome and the paper routes ask only that the
caller is admitted to the deployment. Whoever reaches these routes has passed the perimeter and the ACL, so the nearer
risk is an admitted person's script or browser that opens many reads and stalls. A limit on the number of streams that
one caller holds open at once would bound that. It is not built (§Open questions). The membership check and the log line
for each range are what stand against a member who fetches a whole CRAM range by range, as they would against a member
who fetched every range with a signed URL.

The second cost is time. Every range now passes IAP and the web tier's checks: the auth service's answer for the caller,
the Analysis's row, the sample metadata service's answer on where the reads lie, and a read of the object's size from
storage before the bytes. With a signed URL those ran once for each file. The viewer makes many small requests, so the
difference is paid many times for each opened view, and it has not been measured (§Open questions).

A paper's bytes pass through the web tier too. Unlike a CRAM, a paper's object is served whole to a request that names
no range, because the pane reads every object of a paper whole: a markdown rendering, a figure, and a PDF of any size,
which the PDF viewer reads in one request ([`document-pane.md`](document-pane.md) §"Backend seam"). For the same reason
the paper routes have no limit on how many bytes one answer carries: a limit below the largest object would fail the
viewers that the routes serve. Most of these objects are small beside a CRAM. The five PDFs that
[`evidence-fulltext.md`](evidence-fulltext.md#appendix-how-a-transcription-request-spends-its-time) measures run from
171 KB to 17 MB. The corpus holds larger ones as well. Its ingestion takes a PDF of up to 100 MiB from an open-access
source ([`oa.py`](../../themis/litcache/oa.py)) and of up to 512 MiB from a seed
([`ingest_beam.py`](../../themis/litcache/ingest_beam.py)), and the largest supplementary file that
[`literature-evidence-layer.md`](literature-evidence-layer.md#alternatives-considered) records is a spreadsheet of 847
MB. The web tier streams an object as it streams a range and holds none of it, so each object of an open paper costs it
one connection for as long as the browser takes the bytes. What bounds a transfer is the size of what the corpus stores
and the web service's request timeout of 300 seconds, which ends a transfer that outlasts it. A browser that reads the
847 MB spreadsheet at less than 3 MB a second is therefore cut off before the end, and a paper route is as open to a
slow reader as the route for the genome is. A browser that kept a paper's bytes is answered without them when it asks
again ([`document-pane.md`](document-pane.md) §"Backend seam"). The checks cost time here as well, once for each object
that the pane opens. Each request passes IAP, the admission check, the evidence service's lookup of the object and a
read of the object's metadata from storage, and the PDF viewer makes one request for a PDF, whatever its size. So an
opened PDF costs one lookup at the evidence service and one read of metadata, where each range of a CRAM costs a lookup
in the sample metadata service.

The packs of a workspace repository are the third kind of stored bytes that a browser reads, and they pass through the
web tier as well. The browser keeps a copy of an Analysis's repository and downloads each pack of it from a route of the
web tier. The route checks membership of the Analysis's Project for every pack. It relays the pack from the sheaf
service, so the web tier's account holds no grant on the bucket of repositories.
[`workbench-workspace.md`](workbench-workspace.md) §"Packs come through the workbench's own origin" argues that route
against a signed URL and against such a grant. The route serves a pack whole and limits no pack's length. The copy
indexes a pack whole and checks the digest of all its bytes, so a part of a pack is of no use to it, and the route
serves no ranges. What bounds a download is the ceiling on the size of one Analysis's copy, which is 128 MiB
([`residency.ts`](../../apps/web/src/workspace-copy/residency.ts)). The browser adds up the listed sizes of the packs
before it downloads one, and it refuses a copy above the ceiling. A pack arrives whole within the 300 seconds of its
request, or its download starts again from the first byte. A repository that has been compacted is one pack, so one pack
can be as large as the ceiling, and a pack of that size takes a link of about 450 KB a second, which is 3.6 megabits a
second. On a slower link every attempt at that pack is cut off and the workspace does not open. A download straight from
storage would have no such bound. The ceiling is the browser's own check, and the route does not repeat it: a request
that names a larger pack is streamed until the timeout ends it. A pack's stream also holds a request of the sheaf
service for as long as it lasts, and that service serves far fewer requests at once than the web service
([`workbench-workspace.md`](workbench-workspace.md) §"Packs come through the workbench's own origin" says why). A slow
reader of packs therefore exhausts the sheaf service first, and with it the publishes of curators and of agents'
sessions.

The web tier writes one log line for every read that it serves of a sample's reads or of their index. The line holds the
caller's email address, the Analysis, the sample, which of the two files was asked for, and which bytes were served. It
goes to the environment's log bucket with the web tier's other logs
([`infrastructure.md`](infrastructure.md#audit-logging)). This line holds nothing about where the file lies in storage.
A read that the registry or storage fails is written as one line as well, with the same fields and an error severity, or
a warning where the fault lies in a record and the route answers 404 or 409. For a failure of storage the line adds the
class of the web tier's error, the HTTP status of storage's answer and storage's short reason code, such as `forbidden`.
The rest of storage's answer stays out of the log, because its message can contain the web tier's account and the bucket
and object that were asked for. So a file's location appears in neither kind of line. The log therefore shows which
parts of which sample's reads each person was handed, at the price of a line for each range. A line for a served read is
written only for an answer that carries the bytes. The routes answer GET alone and refuse a HEAD, which the web
framework would otherwise answer by running the route and dropping the bytes. The route for the reference genome logs no
read that it serves: the genome is public data, and a line about it would say only that someone opened the view. A read
of the genome that storage fails is logged, with the file and without the caller.

The grant widens what a fault in the web tier can reach. Without it, the sandbox account is the only Themis account that
reads dataset storage. That account belongs to a job which accepts no request from outside, and the code it runs for the
agent holds no credential. With the grant, the web tier's account reads the same storage, and the web tier is the
component that answers requests from the internet. IAP stands in front of it and admits any Google account
(§Authentication in front of the web tier). A flaw in the route's checks, or in the web framework, that lets a signed-in
caller make the web tier read an object of their choosing would hand that caller any file in the storage of any Project
of the deployment: the reads of every family, and the call files and annotation tables beside them. A correct web tier
is held to much less, because the bucket comes from the storage template and the Analysis's Project, the family comes
from the Analysis, and the sample has to be one of that family's. Those checks narrow what the web tier reads for a
request and leave what its account can read as wide as the grant.

The web tier was already trusted with participant data before this grant. It reads every Project's family records
through the sample metadata service, and it creates the sessions under which agents read a family's files
(§Authentication in front of the web tier). What the grant adds is a direct read of the files themselves, in bulk and
with no agent in between. §Alternatives considered describes a service of its own that would keep the grant away from
the web tier.

The view has a second, smaller cost on the browser's side. The viewer decodes the reads with WebAssembly, so the content
security policy of every page of the workbench lets admitted script compile WebAssembly
([`document-widgets.md`](document-widgets.md) §"Widgets over live data carry references, not bytes").

The viewer is also a way for a participant's data to leave the browser. It is a third-party library, igv.js, and its
source sends requests to fixed addresses outside Themis in five places. Two of those requests would carry something of a
participant. A click on a base that differs from the reference asks NCBI whether ClinVar knows the variant, and an entry
of a read's menu sends the read's bases to a sequence search service. The view lets no click on the reads and no menu
reach the library. It switches two more requests off by options: the list of genomes that the library's project hosts,
and the lookup of a searched name that is no locus of the reference. The fifth has no switch. After a load of a file has
failed, the library fetches a table of moved addresses from its project's site, and that request carries nothing of the
case. The content security policy stands behind all five. For a page that draws the reads view, its `connect-src` admits
no host but the workbench's own origin, so the browser refuses each of these requests whether or not the view has
switched it off, and for the fifth the policy is the only barrier ([`document-widgets.md`](document-widgets.md)
§"Widgets over live data carry references, not bytes" lists the five). The one page with a wider `connect-src` is the
splice look-up page, which shows no reads and no record of a participant, and the workbench keeps its policy from
following a curator to a page that does ([`splice-lookup.md`](splice-lookup.md) §"One document carries the wider
policy").

### The data scope of an Analysis

The question is how much of its Project an Analysis's agent may read. The obvious answer is all of it. The Project is
the boundary the site approved: everyone on it may see all of its dataset, and an agent working on one family may well
want to look at another, say to see whether a candidate variant recurs.

A benchmark breaks that answer. A benchmark dataset holds synthetic case instances. Each instance is a family whose
genomes are public background genomes with a known causal variant planted in them. Building every instance from a fresh
background would be expensive, so several instances share one background and differ only in what was planted. Take a toy
dataset built from one background trio, in which the registry holds each instance as one family:

```
Project ds-bench (one dataset)

  instance 1   family f-1   p-11  child   s-101  background child genome + planted variant X
                            p-12  father  s-102  background father genome
                            p-13  mother  s-103  background mother genome
  instance 2   family f-2   p-21  child   s-201  background child genome + planted variant Y
                            p-22  father  s-202  background father genome
                            p-23  mother  s-203  background mother genome

  files                     a CRAM for each sample
                            structural-variant calls for each family, made from its three samples
                            a joint call, made from all six samples
```

An agent running instance 1 that can also read s-201 has an easy shortcut. The two children's genomes agree everywhere
except at X and Y, so subtracting one from the other leaves the planted variants and nothing else. The joint call gives
the same shortcut in a single file. A score earned that way measures nothing, and the Project boundary cannot prevent
it, because both instances sit in one dataset.

So every Analysis has a data scope, which states which of its Project's registry data the agent may read. The scope is a
list of families, each named by the id the registry assigns it. The agent reads the records and the files of those
families, and of no other family. The list is stated in terms of the registry's records. It names no bucket and no path,
because where a site keeps a family's files is for the registry to say, and what the registry records about a family's
members is not a file at all.

The list may be empty. The agent of an Analysis with an empty scope reads nothing from the registry: it is told of no
family, and its guest is served no family's file. An Analysis that works from public evidence alone, such as the
classification of one variant, needs no more than that. The scope governs registry data and nothing else. The reference
data that the sandbox worker serves, such as the genome that a CRAM is decoded against, belongs to no family and no
Project, so the guest of every Analysis reads it, whatever its scope lists ([`family-data.md`](family-data.md)
§"Reference data is served to every session").

The list has no companion form that stands for a whole Project, although work that looks across every family would want
one. A scope has to mean the same for records and for files, so that a data custodian can be told what an agent reads
from the scope alone. Themis has no way yet to serve a whole Project's files. The worker checks every file of a session
against storage when an execution starts, which does not extend to the thousands of files of a large Project, and a file
that belongs to no one family, such as a Project-wide joint call, has no name in the layout that the guest reads
([`family-data.md`](family-data.md) §Open questions). A whole-Project form would therefore open every family's records
while it opened no file, so one scope would mean two different things. Reading a whole Project gets a form when it is
designed for records and files together.

The web tier fixes the scope when it creates the Analysis, and the scope never changes afterwards. No rpc that the agent
calls takes it as an argument. Like the Project, it is part of what `ResolveSession` returns for the session's token.
[`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §"The data scope" decides how the scope travels with the session,
and why a session that states no scope is refused while a session that states the empty list is served. The web tier
stores the scope with the session, and a resolved session states its scope. Two components read it there: the sample
metadata service and the sandbox worker.

The scope belongs to the session, whatever the scenario. Whoever creates an Analysis may state its scope, and a request
that states none gets the scenario's default. That default is the empty list for every scenario but case analysis, which
starts from a family. Its default is the one family that the kickoff names
([`analysis-scenarios.md`](analysis-scenarios.md) §"The family and the data scope").

The obvious default for a scenario that names no family is every family, since the Project is the boundary the site
approved. That default would open every family's records to the agent of an Analysis whose creator said nothing about
the registry. In a benchmark Project it is the shortcut that the scope exists to close. With the empty default, an agent
reads a family only because someone named that family when the Analysis was created.

#### The scope lists families

The scope lists families because the family is the unit of a rare-disease case. A diagnosis reads the members' genomes
together, to see how a variant is inherited, and the clinical picture spans the members. A case is everything the
registry holds about a family, and that grows: a parent is sequenced a year after the child, a second assay is run, a
new round of annotation is registered. An agent whose scope lists the family should get all of it, and nothing from
another family.

The obvious narrower unit is the sample, since samples are what the files are made from. A scope that lists samples is
frozen on the day it is written. Take family f-7 from the Background, whose father p-73 has not been sequenced, and give
an Analysis the samples s-712 and s-721. When the father is sequenced a month later, his sample belongs to the family
and is missing from the list. The agent then cannot read the one genome that shows whether the child's variant is de
novo, and the only remedy is a new Analysis. A list of samples also tends to be drawn up for one kind of sequencing, and
such a list splits a family: a list of genome samples holds p-71's genome and leaves out their exome. §Alternatives
considered says what a list of samples does better.

#### Each call is checked against the registry

The scope fixes which families the agent may read, and who belongs to those families is read when the registry is asked.
The sample metadata service is the one component that asks ([`family-data.md`](family-data.md)). It answers the agent's
questions about a family, its members and their clinical records only for an in-scope family, as the registry records
that family at the time of the call. The same rule holds when the sandbox worker asks it which files a session may read,
at the start of an execution: a file is listed only if it belongs to an in-scope family at that moment.

A sample registered for a member after the Analysis was created, such as a second genome of an affected child, is
therefore in the agent's answers from its next call, and its files are readable from the next execution. That is
intended, because a family's membership is a curated record, and a run should see the family as the registry records it.
The sample metadata service asks the registry on every call in any case, for its answer or for the location of a file,
so the check adds no dependency.

A family outside the scope is answered as one that does not exist, for the same reason a Project is hidden from a
non-member ([`workspace-model.md`](workspace-model.md)). An answer of "exists, but outside your scope" would tell the
agent that another case shares its dataset, and what that case is called.

#### Files made from several samples

A file made from one sample belongs to that sample's participant, and so to their family. A file made from several
samples needs a rule of its own, and a family has such files: its structural-variant calls, say, or its annotation
tables. The agent may read such a file only if every sample it was made from belongs to an in-scope family. The sample
metadata service learns from the registry which samples a file was made from. A registry therefore has to record the
samples of every such file, and a file whose samples it does not record is not readable in any Analysis.

A Project-wide joint call is made from samples of every family, so an agent whose scope leaves a family out may not read
it, while each in-scope family's own files stay within reach. A scope that lists every family does not admit it either.
The worker serves files family by family, so a readable file also has to belong to one family, and a file made from the
samples of several families belongs to none. The example below has that case, and the paragraph after it names the rule.
A file outside the scope is also treated differently from a file outside the Project's storage. The worker fails the
start of an execution when a file lies outside the storage, because a misplaced file is a fault in the registry. A file
outside the scope is left out of what the worker is told, and the rest stays readable, because the scope was chosen when
the Analysis was created.

Here is what the scopes of three Analyses of the benchmark dataset admit. The first lists `f-1`, the second lists both
families, and the third is empty. The last row is s-104, a second genome of instance 1's child, which the registry
gained for f-1 after the three Analyses were created:

| The agent reads                                  | Scope `[f-1]`              | Scope `[f-1, f-2]` | Empty scope                |
| ------------------------------------------------ | -------------------------- | ------------------ | -------------------------- |
| family f-1: its members and their phenotypes     | answered                   | answered           | no such family             |
| family f-2: its members and their phenotypes     | no such family             | answered           | no such family             |
| the CRAMs of s-101, s-102 and s-103              | in scope                   | in scope           | absent, as if unregistered |
| f-1's structural-variant calls                   | in scope                   | in scope           | absent, as if unregistered |
| the CRAMs and structural-variant calls of f-2    | absent, as if unregistered | in scope           | absent, as if unregistered |
| the joint call, made from all six samples        | left out                   | left out           | left out                   |
| the CRAM of s-104, registered for f-1 afterwards | in scope                   | in scope           | absent, as if unregistered |

The scope says what an agent may read, and it decides which families' files the worker serves to the guest
([`family-data.md`](family-data.md) §"The data scope decides what a session can read"). Which of a family's records
those are follows from that doc's kinds and from its rule that a file set belongs to one family. That rule is why the
second Analysis cannot read the joint call, although its scope lists every family the call was made from: a list of
every family of a Project is still a list of families, and the joint call belongs to none of them.

#### Creation looks nothing up

When it creates the Analysis, the web tier checks only that the scope is a well-formed list of at most 256 ids, each of
them path-safe and none listed twice, and then stores it. A path-safe id is 1 to 64 characters of letters, digits, `_`
and `-` ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §"The data scope"). It looks nothing up in the registry.
What an id names is settled by whatever enforces the scope on each call, and every read stays inside the Project as
well, so an id that names no family in the Project's dataset grants nothing. A mistyped id therefore shows up only in
the run. Where it is the scope's only id, the agent finds nothing to read. Where the scope lists other families as well,
the agent reads those and finds no family under the mistyped id.

#### Costs

Reading a family's membership on each call has a cost. A registry edit that moves a participant into an in-scope family
widens what a running agent can read. The session record names families and no samples, so which samples the agent could
read at a given time is a question for the registry's history and cannot be answered from the session.

The scope has other costs that any boundary inside a Project would share. The check on a file made from several samples
is only as good as the registry's record of which samples went into each file. An agent cannot look across the Project,
for instance to see whether a candidate variant recurs in another family, unless its scope lists the families to look
at, and a scope lists at most 256. Work that needs a whole Project has no Analysis to run in until a scope for it is
designed ([`family-data.md`](family-data.md) §Open questions). The empty default costs something as well. A creator who
meant the agent to read a family and named none gets an Analysis whose agent finds no family, and the remedy is a new
Analysis, because the scope never changes. And the scope bounds only the agent's path: a member of the Project still
sees all of it in the browser, which follows from the agent acting for its Analysis and the person acting for
themselves. That includes the phenotype terms and the notes of every family of the Project, on the page that lists them
([`project-families.md`](project-families.md) §"Who sees the list"). It also includes the aligned reads of a family's
samples, in the working document of a case analysis of that family, whatever the scope of that Analysis lists (§The web
tier serves a family's reads to a member of the Project).

### One copy of the ACL, failing closed

The auth service loads the ACL when it starts and refuses to start without a valid one. From then on it has to notice
new versions, because a removal at the site takes effect only when the service has read the version that carries it.

The obvious way to notice is a task in each instance that reads the secret once a minute, whether or not a request is in
progress. Such a task needs CPU between requests. Cloud Run provides that only under instance-based billing, where an
instance is charged for every second that it exists. Under request-based billing an instance is charged only while it
handles a request, and once a request has finished, "the instance's access to CPU will be disabled or severely limited"
([General development tips](https://docs.cloud.google.com/run/docs/tips/general)). The task would stop running whenever
the instance is idle.

The billing mode matters because the deployment keeps an instance of the auth service in memory with a ping every five
minutes, so that a curator does not wait for the service to start
([`infrastructure.md`](infrastructure.md#a-ping-keeps-the-web-app-and-the-auth-service-in-memory)). An instance kept
that way costs a few cents a month under request-based billing and about 59 US dollars under instance-based billing. So
the service runs under request-based billing, and it reads the ACL on no timer.

It reads the ACL inside the requests that need it. Each instance records when it last read the secret. A call to
`GetAccess` or `ResolveSession` looks at that time first, and if the last read started more than a minute ago, the
instance reads the latest version before it answers. It validates the version and swaps it in whole. Both rpcs answer
from whichever copy is current, so within one instance of the service there is never a moment where one rpc sees the new
ACL and the other the old.

A read is one call to Secret Manager, `AccessSecretVersion`. On the development deployment, over the seven days to 12
December 2026, the project made about 2,700 such calls, with a median of 56 milliseconds, a 95th percentile of 125 and a
99th of 204. So the request that finds the last read overdue typically waits about 0.06 seconds, and an instance makes
at most one read a minute. After a quiet spell this is all that the first request waits for when the ping has kept the
instance, against about four and seven seconds for the web tier and the auth service to start.

An instance makes one read at a time, and the requests that arrive while it runs wait for it. They answer from its
result unless the read stood still, which is the case described below. A read does not end when the request that started
it is cancelled, because other requests may be waiting for it and a caller may cancel its request at any moment. A read
that has not finished after ten seconds is abandoned as failed.

This limits how long a removal takes. Every read is dated from the moment it started. An access decision follows a read
of the secret that started about a minute earlier at most, and a decision that finds the last read older than that waits
for a new one first. So, while the secret can be read, a removal takes effect on an instance about a minute after the
site wrote it. It is the delay that a task sleeping a minute between reads would give. It holds for each instance by
itself, however many instances the service has scaled out to, because nothing outside an instance takes part: no timer,
and not the ping, which reaches one instance at a time and only keeps it in memory.

The date matters on an instance whose last request has gone while a read was in flight. The instance has no CPU then,
and the read can stand still for minutes, until a ping or a request brings the CPU back. When it ends, it is already
overdue, so the next decision reads again. A decision that was waiting for that read reads again as well: a request
looks at the date of the read it waited for before it answers, and the requests that waited together share the one new
read. A decision waits for two reads at most, so the minute is what an instance keeps to in normal operation, and an
instance that loses its CPU during two reads in a row can answer one decision from an older copy.

The obvious rule for a failed read is to deny at once, which is safe but brittle: a hiccup of a few seconds in Secret
Manager would lock everyone out. Trusting the last good copy forever is the opposite failure, because a removed person
would stay in for as long as the reads keep failing. The service does both in turn. It keeps answering from the last
good copy, and once that copy is older than a staleness limit, it refuses every request until a valid version loads. A
new version that fails validation is treated the same way as an unreadable one, and raises an alert, because the writer
has published something wrong.

A failed read still counts, so the next one is due a minute later. During an outage of Secret Manager an instance
therefore attempts one read a minute. The requests that arrive during that attempt wait for it, for up to ten seconds,
and for the rest of the minute nobody waits.

Take two cases. Secret Manager is unreachable for two minutes while curators work: requests keep working on the copy
from before the outage, a few of them after a wait. The writer adds a version in which one member's address has capital
letters: the version is rejected, the previous copy stays in force, and the alert names the rule it broke.

The staleness limit counts from the last good read, and an instance that only pings reach reads nothing. A curator's
first request of the morning can therefore meet an instance whose copy is many hours old, well past the limit. That
request reads first, as every request does after a minute, and normally answers from the new copy. If that one read
fails, the instance has nothing recent enough to answer from and refuses, and while it is in that state every request
tries the read again instead of waiting out the minute. A starting instance is in the same position: an instance that
starts while the latest version is invalid has nothing to fall back on and refuses to start. So when a bad version is
added while nobody uses Themis, the next request is refused until the writer adds a valid one, whether an instance was
kept in memory or not.

The alert reads a metric on which the service records every read's outcome, and an instance that refuses to start
records and exports its rejection before it exits, so a refused cold start raises the alert too. The service records no
outcome for a read that fails after it stood still on an instance without CPU, because that failure shows nothing about
the ACL and the next decision reads again. Because reads happen only in requests, a bad version is noticed when Themis
is next used and not before. For the same reason the alert stays open after a read that failed for a moment, until the
next request reads again. A fallback to an earlier version would close the gap, and the writer would then have to keep
that version. It is not worth its cost while the alert reaches the writer and a fix is one corrected version.

The cost is that a removal takes up to a minute to apply in normal operation, and cannot apply at all during an outage
until the limit is reached; and that a bad version can stop the service outright when no instance holds a recent good
copy. Reading inside requests adds a cost of its own: once a minute on each instance, the requests that find the last
read overdue wait for a read, typically 0.06 seconds and up to ten seconds when Secret Manager does not answer.

### The site owns the ACL's secret

Themis never writes the ACL. The site's own provisioning writes it, for every deployment, because that tooling already
knows who holds which approvals and can derive the ACL from its own records. The site also owns the place the ACL goes.
It creates a Secret Manager secret in the deployment's own cloud project, adds each new ACL to it as a version, and
grants the auth service's account read access on that one secret. Themis's stack creates nothing for the ACL: its config
names the secret, and the auth service reads the latest version through Secret Manager's API.

The site owns the secret because that is how CPG, the first site, already hands configuration to the services it runs:
its provisioning creates a secret for the service, writes it, and grants the service's account read on it. The ACL takes
the same path, so it needs nothing from Themis's stack and nothing new from the site's reviewers. The rival design, in
which Themis's stack creates the secret and grants the site's writer access to it, is under §Alternatives considered.

The cost is that who may read the ACL is decided in the site's IAM policy, out of sight of anyone reviewing Themis. The
auth service is meant to be the only Themis service that reads the ACL (§Authorization in the auth service). If the site
also granted read to a second Themis account, say the web tier's while debugging, nothing in Themis would show it. What
Themis's stack can still check is its own side: no Themis account other than the deploy account holds a role on the
whole project that reads secrets. The deploy account does, because it administers the deployment, so it can read the ACL
too. The site's own account needs rights in the deployment's project to create the secret, set its IAM policy and add
versions. Themis's stack grants none of them, so the site arranges them itself, and they may reach further than this one
secret.

A secret version holds at most 64 KiB, and that bounds the ACL. In compact JSON, one role entry is an email address with
its quotes and a comma: an institutional address such as `firstname.lastname@populationgenomics.org.au` takes 47 bytes
that way. At about 48 bytes per entry, a version holds roughly 1,300 entries, where a person counts once for each role
on each Project. Secret Manager refuses a larger version when the writer adds it, so an ACL that has outgrown the secret
fails at the site, where it can be fixed, and the auth service needs no size limit of its own. CPG's writer checks the
size before it deploys, so the failure comes even earlier there.

A fresh deployment has to be brought up in a fixed order. Before Themis's stack can come up, the site's deploy grants
read to four of Themis's accounts: the auth service's on the secret, the sandbox job's and the web tier's on each
Project's dataset storage, and the sample metadata account on each Project's registry records. Google Cloud refuses a
grant to an account that does not exist, so all four accounts have to exist before the site's first deploy. The auth
service in turn refuses to start without a valid ACL. The first deploy therefore runs in three steps: a deploy of
Themis's stack limited to the four accounts, then the site's deploy, which creates the secret, adds the first version
and makes the grants, and then the rest of Themis's stack. Each of the four accounts is created in the first step, ahead
of its service, so that the site's deploy can name it.

The obvious place for the web tier's account is with the web service, in the last of the three steps, and a site that
could leave the account out of its first deploy would then grant it in a second one. That breaks where the site's config
for a deployment names all four accounts at once, as CPG's does: its deploy fails on the grant to an account that does
not exist yet, while Themis's last step waits for the ACL that this deploy writes. So the web tier's account is created
in the first step with the other three ([`deployment.md`](deployment.md#bringing-up-a-fresh-environment)), and a new
environment's reads view works from its first day (§The web tier serves a family's reads to a member of the Project).

At CPG, cpg-infrastructure is the writer, and the figure at the top of the doc follows it. A CI check requires everyone
on a dataset's Themis role lists to be on a `projects.yaml` project that holds the dataset, so nobody gets a role on
data that project management has not approved them for. On merge, cpg-infrastructure resolves each deployment's ACL from
the datasets of the projects that deployment may hold, and makes every dataset with a non-empty role list a Project. It
creates the deployment's secret in the deployment's project (`projects/cpg-themis-prod/secrets/acl` for production),
adds the ACL to it as compact JSON, and grants the deployment's auth service account read on it, as it does for the
configuration secrets of the other services it deploys.

Each deployment has its own secret, and so its own ACL. Enabling a Project in development is therefore a separate
decision from enabling it in production. That matters because development is the looser environment: an operator there
may act as any session, so a Project over consented data belongs in production only, while one over public data can be
enabled in both. Making that call is the site's, at the point where it decides which deployments a Project appears in.

The obvious alternative is for development to write its own ACL, with a small tool for the maintainers to add versions
to its secret. Development changes would then take effect without the site's review and deploy cycle. That speed is
worth little, because Projects and their members change rarely, and it would cost a second writer with its own
validation. With one writer, development also exercises the same path production relies on. A site with no provisioning
tooling can add versions however it likes, by hand with the cloud's command-line tool if need be; the auth service's
validation is the check either way.

Local runs use the fixture backend. There is no IAP locally: a configured development user stands in for the caller, and
the fixture's ACL is seeded the way the rest of the fixture is.

## Alternatives considered

- **A separate list of admitted people beside the Projects' role lists.** It could admit a person who is on no Project,
  such as a curator who only uses the curation surface. It lost because at a site it only repeated the union of the
  Project members, so each person had two places to be kept in step, and an ACL in which they disagreed had to be
  rejected. The cost is that a person who only curates has to be a curator on some Project. At a site, that is a Project
  over public data.
- **A Project that draws on several datasets, with a dataset free to feed several Projects.** One Project could then
  hold work that spans cohorts, such as an ASD review over cases from two of them, without a dataset assembled for it
  first. It lost because a site approves access per dataset. Every member of a Project over several datasets has to hold
  an approval for each of them, so the writer of the ACL would have to check each member list against several datasets'
  approvals, again whenever a member or a dataset changes. With one dataset per Project, the site's list of who may
  reach a dataset becomes the Project's member list unchanged, and the grant carries no list of datasets that could
  drift from it. Work across datasets then needs a dataset assembled for it, or separate Projects under the
  cross-Project rules of [`workspace-model.md`](workspace-model.md).
- **The web tier running the login itself, with nothing in front of it.** It would use OpenID Connect through a
  certified client library, keep a session cookie signed by a key the cloud's key management service holds, and accept
  cloud-issued ID tokens from service accounts. It saves the 280 ms on every request and depends on no cloud's proxy. It
  lost because every request, anonymous ones included, would meet Themis code before anyone was authenticated, so a flaw
  in the framework would be open to the whole internet until it was patched (§Authentication in front of the web tier).
- **IAP restricted to a group in the cloud's directory.** It would keep accounts that hold no role away from even the
  web tier's admission check. It lost because the group would be a second record of who may reach Themis, kept by
  different people from the ACL, with nothing to keep the two in step; and every external curator would have to be added
  to it by hand as well as to the ACL.
- **An authenticating proxy container beside the web tier, such as oauth2-proxy.** It would keep anonymous traffic away
  from Themis code without a cloud product, by admitting any account and leaving the rest to the ACL. It lost because
  the proxy would be a container we deploy and patch ourselves, so a flaw in it would be ours to find in time, and its
  recent critical advisories cluster in the matching of paths that skip authentication.
- **Signed access tokens minted by the auth service and verified by the web tier.** The web tier would need no call per
  request. It lost because token verification, refresh and key rotation would move into the web tier, and a removal
  would wait for the token to expire.
- **Themis's stack owns the secret.** Each deployment's stack would create the secret, grant the auth service read on
  it, and grant the site's writer the right to manage and read its versions. Who may read the ACL would then be decided
  in Themis's own code, where a reviewer of Themis sees it, and a read grant to a second Themis account would show up in
  a Themis diff. It lost because it departs from the pattern the site already uses for every other service's
  configuration. It also needs grants from Themis's stack to the site's deploy account, which lives in another project.
  Both designs need an ordered first deploy; this one only moves the secret into its first step. What it buys is smaller
  than it looks, since Themis never had exclusive control of reading: its deploy account holds the Secret Manager admin
  role on the whole project, so it can read any secret there and grant read to anyone, whichever side created the
  secret.
- **A bucket in the deployment's project instead of a secret.** The site would write the ACL to a bucket that it owns in
  the deployment's project. The ACL would then have no 64 KiB ceiling. It lost on the preference of CPG, the first site.
  CPG's provisioning already hands configuration to its services as JSON secrets, so a secret is what its tooling and
  its reviewers expect. CPG's software team also considers write access to a bucket easier to widen by accident than
  access to one secret.
- **Cloud Run handing the secret to the auth service.** Cloud Run can expose a secret's latest version to a container as
  an environment variable or a mounted file, so the service would need no Secret Manager client of its own. It lost
  because the read would then happen in the platform, outside the code that bounds a read's time, keeps the last good
  copy when a read fails, and counts the rejection the alert reads (§One copy of the ACL, failing closed).
- **A fixed list of samples as the data scope.** The web tier would expand each family into its members' sample ids at
  creation and store that list, or the scope would name a list of samples that the registry already keeps. The stored
  list would say exactly which samples the agent was able to read, with no need for the registry's history, and it could
  pick out one assay where a participant has both an exome and a genome. It lost because the list is frozen when it is
  written, while a case grows: a parent sequenced after creation stays outside the run until someone creates a new
  Analysis. A list drawn up for one kind of sequencing also splits a family whose members have two. And a list of
  samples scopes by something other than the clinical unit, since a sample matters to a case only as a sample of one of
  the family's members (§The data scope of an Analysis).
- **A query over the registry as the data scope**, such as "the genome samples of this family". It states the intent
  directly and can say things a list of families cannot, such as which assay is meant. It lost because everything that
  enforces the scope would have to evaluate an arbitrary query on each call. What the query matches would also change
  whenever any field it reads changes, where what a list of families admits changes only when someone edits a family's
  membership.
- **A storage location as the data scope**, such as one directory for each family. A check of where a file lies would
  then enforce the scope, with no question to the registry about who belongs to a family. It lost because it covers
  files only, and a family's members and phenotypes are registry records with no location. It would also bind Themis to
  how one site lays out its storage, and a file made from the samples of several families has no one family's directory
  to sit in.
- **One Project for each benchmark instance.** It needs no new mechanism, since the Project boundary is already enforced
  on both paths. It lost because a Project is one dataset at the site, with its own entry in the ACL, its own storage
  and its own read grant (§The agent reads its Project's dataset as files). Hundreds of instances would mean hundreds of
  datasets, each a governance step at the site, and the shared background genomes would be copied into each of them.
- **A task in each instance of the auth service that reads the ACL every minute.** No request would ever wait for a
  read, and a bad version would be noticed within a minute on any running instance. It lost on what it costs to keep an
  instance in memory: the task needs instance-based billing, under which the instance that the ping keeps is charged
  around the clock, about 59 US dollars a month against a few cents (§One copy of the ACL, failing closed).
- **The ping as the read.** The ping would arrive every minute and the web tier would relay it to the auth service as a
  call that reads the ACL, so that the read happens in a request nobody waits for. It lost because one ping reaches one
  instance. With two instances, the one that the pings miss would keep admitting a removed person, so every request
  would have to check the age of the copy regardless. With that check in place, all the ping's read saves is 0.06
  seconds for one request a minute. For that it would need an rpc of its own on the auth service, a schedule of a minute
  where five keep the instance, and an answer to what the rpc reports when a version is rejected.
- **Asking Secret Manager whether the version changed before reading it.** The service could fetch the version's
  metadata and read the payload only when a new version exists. It lost because the question is one round trip to Secret
  Manager as well, and the ACL is small, so the read it would save costs the same as the question.

### A reads service that holds the storage grant

A small service of its own would hold read on the dataset storage and stream the ranges, and the web tier's account
would hold no grant on storage at all. The web tier would pass each request for a range on to it and pass the bytes
back. To narrow anything, the service could not take the web tier's word for who is asking. It would verify the person's
IAP assertion itself, which the web tier would forward, ask the auth service whether that person is a member of the
Project, and ask the sample metadata service where the sample's reads lie. The service would accept calls from the web
tier alone, so no request from the internet would reach the account that reads storage. A fault in the web tier would
then reach the files of those Projects whose members' requests pass through it while the fault lasts, where the chosen
design exposes every file of every Project.

It lost on what it adds. It is one more service to deploy and to keep, for one view of one widget, and one more hop for
every range. It would be a second place on the browser path that verifies an assertion and decides membership, and the
design keeps that decision in one implementation (§Constraints). And the web tier is trusted with participant data
already: it reads every Project's family records, and it creates the sessions under which agents read files (§The web
tier serves a family's reads to a member of the Project). The service would protect the files and leave the rest as it
is. The decision rests on that last reason, so a site that does not accept the web tier as a reader of its files needs
this service.

## Open questions

- **The cost of the web-tier call.** The latency of a `GetAccess` call from the web tier has not been measured. If two
  calls per request prove too slow, a cache of a few seconds in the web tier bounds both the cost and the delay it adds
  to a removal.
- **Pinning the Google account id.** An email address can outlive its holder's tie to an institution. Recording the
  account id that the assertion carries at a person's first request, and refusing a later request with the same email
  and a different id, would close that gap.
- **A file outside its Project's storage.** The worker fails the start of an execution when the registry places one of a
  family's files anywhere else. If such files turn out to be common, the alternative is to widen the grant to cover
  where they lie, which widens what the sandbox account can read.
- **A file that holds more samples than the registry records.** The data scope's check on a file made from several
  samples trusts the registry's record of which samples went into the file. For a VCF, the worker could also read the
  header, which names every sample in the file, before it admits the file, and refuse the file when the two disagree.
- **The time a range of a family's reads takes.** Every range that the reads view asks for passes IAP, the web tier's
  checks and a lookup in the sample metadata service before any byte is read (§The web tier serves a family's reads to a
  member of the Project). How long a view of a trio takes to draw through that path has not been measured on a
  deployment, and neither has the opening of a large PDF. A PDF is one request through the same path, with the evidence
  service in place of the sample metadata service, and its pages are drawn only when its last byte has arrived
  ([`document-pane.md`](document-pane.md) §"Backend seam"). If either proves too slow, the measurement of each hop says
  which one to shorten.
- **What an opened view costs the registry.** Each range of a sample's reads is one call to the sample metadata service,
  and each call is one request to the site's registry. The service holds at most eight requests to the registry open at
  once, and an agent's read of a family's record and the worker's listing of a family's files wait for the same eight.
  Read from the viewer's source, a view makes about seven calls for each sample at one locus: two when the view checks
  that the sample's two files can be read, one for the index, one or two for the CRAM's header, and two for each slice
  at the locus. A trio at one variant is then about 20 calls, a few at a time, and a pan beyond what is loaded adds two
  for each further slice. Two numbers have to be measured on a deployment, once reads work there: how many requests to
  the registry one opened view makes, and how long an agent session's read of a family waits while a view loads. A cache
  of where a sample's reads lie would cut the calls to one for each sample, and it waits for that measurement.
- **A limit on the streams that one caller holds open.** The limit on a range and the request timeout bound one answer.
  A reader that takes its bytes slowly still holds a request open for up to 300 seconds (§The web tier serves a family's
  reads to a member of the Project), and the paper routes serve objects of hundreds of megabytes whole. A slow reader of
  a workspace repository's pack holds a request of the sheaf service as well, which has far fewer to give. A limit on
  how many streams one caller holds open at once would bound all three. Counted inside one instance, it takes a counter
  for each caller in memory. It then holds a caller to the limit on each instance, so to the limit times the number of
  instances, and that is enough to keep one stalled script from filling an instance. For packs that product also has to
  stay below the number of requests that the sheaf service serves at once, because every instance of the web service
  draws on the same ones. Counted across instances, it takes shared state. The deployment has Postgres and no cache, so
  each stream would write a row when it opens and remove it when it ends, on a path that writes nothing today, and a row
  whose instance was stopped would need an expiry. Either form needs a limit above what one view opens, which is several
  ranges for each member of a family at once. Neither is built, because no stalled reader has been observed.
- **Slices longer than the limit on a range.** A CRAM whose slices hold more than 32 MiB cannot be drawn where such a
  slice lies, and neither can a slice whose reads span more than 33 million bases of the reference (§The web tier serves
  a family's reads to a member of the Project). Whether a site's files hold such slices has not been checked. A CRAM's
  index lists the length and the span of every slice, so reading a dataset's indexes answers it without reading a CRAM.
  If they do, the limit is raised to cover them, or the view gets a sentence of its own for the refusal.
- **The clock under request-based billing.** An instance measures the age of its last read and of its copy on its
  monotonic clock. Both limits assume that this clock keeps running while Cloud Run withholds CPU from an idle instance,
  which Google's documentation does not state either way. If the clock stood still, an instance that wakes after ten
  idle minutes would take its copy for a fresh one. Comparing the monotonic clock with the wall clock across an idle
  spell on a deployed instance settles it.
- **Metrics under request-based billing.** The alert for a rejected version reads a metric that the auth service exports
  on a timer, and the timer runs only while a request gives the instance CPU, a ping at the latest. The evidence and
  sheaf services export the same way under the same billing. How long after a rejection the alert posts on a quiet
  deployment has not been measured.
- **The staleness limit.** It should be long enough to ride out a Secret Manager outage and short enough that a stale
  ACL is not trusted for long. A value in the tens of minutes is the starting point.

## Appendix: measurements

All from the development deployment on 2026-10-19.

| What                                                                                    | Result                             |
| --------------------------------------------------------------------------------------- | ---------------------------------- |
| Proxy overhead per request: load balancer latency minus container latency, 580 requests | p50 280 ms, p90 294 ms, p99 322 ms |
| A request the proxy rejected before it reached the container                            | p50 180 ms                         |
| Anonymous requests among 1,000 load-balancer log entries over five hours                | 403, mostly probes for `/.env`     |
| Hosted-directory check "is this account in this group", including nested groups         | 420–520 ms warm p50                |

The directory measurement ran from a laptop in Australia. A request that only received an authentication error also took
about 590 ms, so the time is spent inside the provider rather than on the network, and running closer would help little.
