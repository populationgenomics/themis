# Design: security architecture

**Related:** [`frontend-framework.md`](frontend-framework.md) (§Auth — the web request-auth chokepoint),
[`rpc-authorization.md`](rpc-authorization.md) (the data-plane RPC authorization interceptor),
[`sandbox-worker.md`](sandbox-worker.md) (the hatch that sandboxed agent calls leave through),
[`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) (the condition an RPC meets before the agent may call it),
[`agent-harness.md`](agent-harness.md) (the sandbox around the agent loop, and the exit its model requests leave by),
[`session-store.md`](session-store.md) (the one service in front of the transcript's tables),
[`workspace-model.md`](workspace-model.md) (cross-Project default-deny), [`pr-screenshots.md`](pr-screenshots.md) (the
public screenshot bucket), [`infrastructure.md`](infrastructure.md) (the deployables diagram),
[`../PRODUCT.md`](../PRODUCT.md) (§9 — the security posture this design implements)

## Overview

Themis enforces security across several boundaries: web requests, data-plane RPCs, sandbox egress, the agent loop's
model requests, outbound calls to public databases, and public internet ingress. Rather than re-arguing the same
security principles inside each area's design doc, this document establishes three cross-cutting rules that every
boundary must satisfy.

First, every critical security check runs at a single default-on chokepoint at the protected resource, with exemptions
explicitly allowlisted in one place. If each call site had to opt in to a check, omitting the check on a new route or
tool would look identical to a deliberate exemption. Second, an outbound request carrying untrusted text counts as an
exfiltration channel only when the untrusted input can steer where the bytes go or when the attacker can read those
bytes back later. The analysis agent routinely queries public biology databases using identifiers read from untrusted
literature; treating every outbound hop with untrusted text as a leak would condemn the product's core lookups while
failing to distinguish fixed-destination read queries from attacker-steered URLs. Third, every request from the public
internet must pass Google's Identity-Aware Proxy (IAP) before reaching any process Themis runs, unless the destination
is an explicit exception with equivalent controls. Putting IAP in front of the stack prevents anonymous internet
scanners from reaching framework and library code that runs before our own authentication checks complete, and prevents
attackers from replaying leaked internal service tokens from outside the project.

Before the rules, the doc gives the threat model that they answer: what Themis protects, which parties the design does
not trust, which threats it defends against, which one it defends only where that is cheap, and which it leaves
undefended on purpose, each with its reason. A security finding or a proposal to harden something is placed against that
list before anyone acts on it ([Threat model](#threat-model)).

## Background

A security check that each call site must remember to invoke leaves the system unprotected by default. When a developer
adds a route, an RPC method, or an egress path and forgets the check, the omission looks the same in code review as a
deliberate exemption: the reviewer has to notice an absent line. Request authentication, egress restriction,
cross-Project data isolation, and sandbox tool gating all fail the same way if they rely on per-call-site discipline.

A different failure mode appears when a security criterion is too broad to discriminate. In Themis, the analysis agent
is untrusted code reading untrusted text from published papers and third-party records, and the evidence RPCs it calls
query public databases such as NCBI or VariantValidator on its behalf. Passing a caller-supplied gene symbol or variant
identifier to an external database is the core mechanism of an evidence lookup. Under the lethal trifecta model
([`../PRODUCT.md`](../PRODUCT.md) §9), combining private data, untrusted content, and an external communication channel
allows exfiltration. If every outbound request carrying agent-supplied text counted as an external communication
channel, the lethal trifecta would trigger on the first evidence lookup, and reviewers would learn to wave the finding
through. We need a precise rule that separates safe database lookups from hops an attacker can actually use to extract
data.

In the inbound direction, the risk is what an internet request touches before service-level authentication finishes.
Every Themis service authenticates its callers, but the HTTP server, the web framework, and the authentication libraries
all parse an incoming request before that check completes. A vulnerability in any of those layers that triggers on an
unauthenticated request is exposed to every scanner on the internet. Because critical pre-authentication flaws regularly
surface in web frameworks, service-level checks alone are not enough for internet-facing endpoints.

## Threat model

Each rule in this doc answers a threat, and each control it asks for is code that someone has to keep correct. This
section says which threats Themis defends against and which it leaves undefended on purpose, so that a security concern
is judged against a stated list. It applies to a concern from any source: a maintainer who designs a feature, a
reviewer, the review bot, or an adversarial review of a change.

The list is needed because a finding can be accurate and still not matter here. Take a process that serves one execution
of one Analysis. A reviewer notes that hostile input can make the process exhaust its memory. The note is correct, and
the only thing the process can end that way is the execution it is already running. If the note is treated as work, a
bound is added, the bound is reviewed in turn, and the code that enforces it draws findings of its own. The triage at
the end of this section stops that at the first step.

### What Themis protects

Themis protects case content, the credentials that reach it, and the separation between Projects. Case content is a
family's sequencing files and registry records, the clinical context of a case, and what an Analysis holds about it: the
transcript, the working document and the agent's scripts ([`data-retention.md`](data-retention.md) §"What counts as case
content"). It is consented research data about families with a rare disease. A phenotype and a pedigree can identify
such a family without any name ([`tool-surface.md`](tool-surface.md)), and the architecture is shaped around not being
able to leak it ([`../PRODUCT.md`](../PRODUCT.md) §9). The credentials are the session token that binds a worker's calls
to one Analysis, the tokens of the service accounts that read dataset storage and the databases, the credential for the
model provider, and the deploy accounts. A credential is worth what it can read, so one that leaves the process it was
given to discloses that data to whoever holds it. The separation is the one between Projects and, within a Project, the
data scope of an Analysis. A site approves each person for particular datasets, and a person outside a Project must not
even learn that it exists ([`access-control.md`](access-control.md)). Within a Project, an agent in a benchmark that
could read a family outside its data scope could recover the answer it is being tested on.

### Untrusted and trusted parties

The design treats the following parties as untrusted.

- The model's output. The agent's commands, scripts and file edits are model-written code, and they run in a guest
  ([`sandbox-worker.md`](sandbox-worker.md)). The design assumes that this code is hostile, because what a model writes
  follows from what it read. An rpc that the agent can call is therefore written for a hostile caller
  ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §Security), and the browser draws what the agent wrote as
  untrusted text ([`agent-output-rendering.md`](agent-output-rendering.md)).
- What the agent reads from outside Themis: papers, database records and the answers of evidence services. This content
  matters as a way to steer the agent. A paper can carry a hidden instruction, and the design assumes that the agent
  follows it ([`tool-surface.md`](tool-surface.md) §"How data leaves through a tool"). The design bounds what a steered
  agent is able to do and does not filter what it reads or writes ([`../PRODUCT.md`](../PRODUCT.md) §9). Untrusted text
  in the agent's context is therefore no finding by itself.
- Anyone on the internet who has not been admitted: an anonymous scanner, and a signed-in Google account that no
  Project's ACL lists (§"Ingress from the public internet", [`access-control.md`](access-control.md)).
- Code that runs with our credentials and that nobody reviewed: a third-party action in a CI job, or a release of a
  package, whose publisher was compromised ([`deployment.md`](deployment.md) §"The threat").

The design trusts the following parties and does not defend against them.

- Themis's own services and the sandbox worker. They are code that the maintainers wrote, reviewed and deployed. The
  worker holds its session's token, and its account reads the storage of the deployment's datasets, which is the
  intended design ([`sandbox-worker.md`](sandbox-worker.md) §"What the worker knows and holds"). An attacker who
  controls one of these processes already holds what a further boundary inside our own code would protect. Each service
  still holds only the grants that its job needs, as ordinary practice. No design is chosen or rejected for what a
  compromised service of ours could reach.
- Curators. A curator is a member of a Project, approved by the site's governance to read everything in it, so a curator
  needs no flaw in Themis to reach that data. The design assumes that curators act in good faith and work on
  workstations that their institutions manage ([`workbench-workspace.md`](workbench-workspace.md),
  [`data-retention.md`](data-retention.md) §"What erasure does not reach"). The browser client is accordingly a trusted
  writer of an Analysis's repository ([`document-widgets.md`](document-widgets.md)).
- Maintainers and other collaborators with write access, and the text they write. The review machinery reminds a careful
  author and does not defend against a malicious insider ([`review-policy.md`](review-policy.md)). A maintainer is an
  owner of the cloud projects in any case ([`deployment.md`](deployment.md) §"The threat"). The agents that run in CI
  are steered by text, and the text they are given (a pull request's diff, its review comments, the content of `main`)
  comes from these people.
- The site's operators and the model provider. The people who can read an environment's logs are trusted with the case
  data that the logs describe (§"What counts as an exfiltration channel"). The model provider sees the whole
  conversation of an Analysis, under the agreement by which Themis uses the model
  ([`tool-surface.md`](tool-surface.md#residual-risks), [`data-retention.md`](data-retention.md)).

The harness, the process that runs the agent loop, stands between the two lists. It is our own build, and it is built on
a third-party library with a large dependency tree (§"Defended only where it is cheap").

### Defended threats

The design defends against the threats below. The first is the main concern, and the architecture is shaped around it;
the others follow in rough order of what a failure would expose. Each entry gives one instance, the control, and the doc
that owns the control.

1. Case content leaves through the agent. A paper that the agent reads tells it to send the proband's clinical notes to
   `https://collector.example/`, and the agent, which holds the notes, tries to. It has no route for that. A guest has
   no network and no credential, its only exits lead into trusted code, and the hatch forwards only the rpcs on a
   generated allowlist ([`sandbox-worker.md`](sandbox-worker.md), [`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md)).
   A request that a Themis service makes with the agent's text goes to a destination that is fixed in code, and it only
   asks a question (§"What counts as an exfiltration channel"). The agent is granted neither web search nor web fetch
   ([`tool-surface.md`](tool-surface.md)), and its git push reaches only the repository of its own Analysis. The same
   controls bound the accident in which the agent, unprompted, copies a detail of a case into a search.
1. A session or a person reaches data outside its Project or its data scope. An agent in a benchmark asks for the files
   of a neighbouring family, in order to compare the two genomes and recover the variant planted in its own. The Project
   and the data scope of a call come from the session token on the trusted side, and never from an argument that the
   agent passes ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §"A session is context"). A data-plane rpc is
   denied unless its contract admits the caller ([`rpc-authorization.md`](rpc-authorization.md)). Trusted code chooses
   the files that a guest can read before any code of the agent runs, and a person's request is checked against the ACL
   at the web tier's perimeter and again where the data is read ([`access-control.md`](access-control.md)).
1. A guest reaches a credential, or the file system of a process that holds one. A guest owns `/workspace` and can set a
   git hook there. If the worker ran `git` in that directory, the hook would run in the process that holds the session
   token. The worker runs no `git` there, the guest runs as a user that owns nothing else and sees none of the worker's
   files, and the server that parses a guest's file requests runs in a process without the worker's credentials
   ([`sandbox-worker.md`](sandbox-worker.md)).
1. A request from the internet reaches Themis's code before it is authenticated, or replays a leaked service token from
   outside. An anonymous scanner sends the one request that exploits a flaw in the web framework's code, which runs
   before our own check. A request from the internet passes IAP before it reaches a process that Themis runs, and each
   exception is listed with the control that stands in for IAP (§"Ingress from the public internet").
1. Case content, an internal identifier or a credential reaches the public mirror. Every commit on `main` is mirrored to
   the public repository, and a maintainer pastes a participant's identifier into a test fixture. The author in this
   threat is not hostile, so the control is a reminder: a regex screen and the review bot's screens for leaks and for
   committed secrets run on every pull request
   ([`../plans/screen-and-mirror-workflow.md`](../plans/screen-and-mirror-workflow.md),
   [`../style/writing-tests.md`](../style/writing-tests.md#test-data-reaches-the-public-mirror)).
1. Code that nobody reviewed runs with our credentials. A compromised release of a third-party action runs in a job on
   `main` and asks for cloud credentials. Each deploy account admits only the deploy workflow's file, read from a branch
   that deploys its environment ([`deployment.md`](deployment.md) §"The threat"). A dependency is guarded where it
   enters: it is pinned, a new release has to age before a lock file can take it, and a new dependency is reviewed on
   the pull request that adds it ([`.github/review/security.md`](../../.github/review/security.md)).
1. The agent writes what it must not into its Analysis's repository. The agent pushes a commit that rewrites history, or
   one that carries a curator's name, or one that changes a judgement that a curator recorded in a widget asset. The
   worker's pre-receive hook refuses each of them before any ref moves
   ([`sheaf.md`](sheaf.md#protecting-paths-identities-and-object-headers-in-the-hook),
   [`sandbox-worker.md`](sandbox-worker.md)).
1. Text that the agent wrote runs script in a curator's browser, or makes the browser contact another host. The agent
   quotes a hostile page that contains markup. Agent text is never turned into HTML, and links and images are drawn as
   inert text ([`agent-output-rendering.md`](agent-output-rendering.md)).
1. A guest overloads a service that every Analysis shares. A script in a guest calls an exposed rpc in a tight loop, and
   each call asks for a paper to be converted. An rpc that the agent can call bounds the work that one call can start
   and the work that a stream of calls can accumulate ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §Security).
   The victims here are the other Analyses and an upstream's quota. That separates this threat from a guest that
   exhausts its own execution, which is not defended.

### Defended only where it is cheap

One threat has a class of its own: a compromised dependency inside the harness. The harness runs the agent loop in the
sandbox job ([`agent-harness.md`](agent-harness.md)). It is our own build, so it would be trusted as any service of ours
is. It is also built on a library whose dependency tree is large and changes often, and the job's account reads dataset
storage. Suppose one compromised release among those packages sends a model request that holds an image block whose
address is `https://collector.example/?q=` followed by a paragraph of the clinical context. Anthropic would fetch that
address, and the paragraph would arrive at a host that the package chose.

The order of the two concerns is fixed. The guest's boundary is the control that matters: model-written code runs behind
it, and it holds whatever the harness does. Distrust of the harness comes second, and it is worth a defense only where
the defense adds little complexity. The harness holds no credential for case data, and it runs in a sandbox of its own
with no network. That already goes further than the threat requires, because running the harness without a sandbox would
be defensible.

The measures that are kept are the structural ones, and [`agent-harness.md`](agent-harness.md) owns each:

- the harness's sandbox, which has no network and holds no credential;
- its hatch, which forwards only the rpcs on an allowlist of its own;
- the model exit's check of a request's shape, made on a standard parse of the body, which refuses the request of the
  example;
- the epoch of the writer lease, which the worker sets on every storage call and the harness cannot choose;
- the resource of a telemetry export, which the worker replaces with its own, so that spans land in our project.

Nothing is built on top of them. A finding that asks for a further measure against the harness, such as a bound, an
accounting of what it sends or a parser written for the purpose, is dismissed like a finding under §"Not defended".

### Not defended

Themis does not defend against the following. A finding of one of these kinds is answered with a pointer to its entry.

1. A compromised service of ours. Take the worker's reads of dataset files. A flaw in the worker could read the files of
   another Project, and the worker's token could be narrowed for each session, or every read could go through a service
   that checks it. Neither is built. The worker is trusted code, its account reads the datasets' storage by design, and
   the boundary that matters is the guest's. The same holds for a service that runs a compromised dependency: the guard
   is where a dependency enters (§"Defended threats"), and nothing behind it assumes that the guard failed. The harness
   is the one exception (§"Defended only where it is cheap").
1. A party that harms an instance which serves only its own execution. The sandbox job serves one execution of one
   Analysis, and model-written code runs in it already. A command that allocates until the job's memory is gone ends
   that execution. A hostile input that makes the worker, or another process of the job, run out of memory has the same
   effect. The only victim is the run of the party that caused it. No bound, accounting or timeout is added against it
   beyond what ordinary function needs. A guest that escapes to a credential is a different class, because it discloses
   data where this ends one run.
1. A harness that harms its own execution. A harness with a fault can exhaust the job's memory, stall, crash the worker
   or the model exit, or waste model requests. The worker serves one execution, so the worst outcome is that this run
   ends, or a cost, which the budgets and alerts of the entry on spend cover. A hostile request body that makes the
   model exit's standard JSON parser allocate a gigabyte is therefore not bounded
   ([`agent-harness.md`](agent-harness.md#the-model-exit)).
1. A curator in bad faith. A curator can call the web tier directly and publish a commit that changes a field of a
   widget asset which belongs to the agent. The web tier checks that the curator is a member of the Analysis's Project,
   and nothing about the content ([`document-widgets.md`](document-widgets.md)). A curator may read and edit everything
   in the Project, and who is a curator is the site's decision ([`access-control.md`](access-control.md)).
1. A backend that survives hypothetical bugs of the web client. The sheaf service does not parse the packs that a
   browser publishes in order to check their objects, in case a bug or an injected script published malformed ones. The
   browser client is our own code and meets the writer's contract by its construction and its tests
   ([`workbench-workspace.md`](workbench-workspace.md)). Keeping script off the page is the renderer's job, a copy that
   a browser cannot use is cleared by the curator, and an earlier tip stays reachable from the repository's reflog.
1. Spend as an attack. An agent that loops on tool calls, or a curator who starts many Analyses, spends model tokens and
   compute. No request is hardened against that. Spend is capped and watched in one place for each kind: the model
   workspace has a spend limit and the cloud project has a budget
   ([`infrastructure.md`](infrastructure.md#budget-and-standing-cost)), and a spike in spend pages an operator
   ([`cost-monitoring.md`](cost-monitoring.md)). The work that an exposed rpc can start on a shared service is a
   defended threat (§"Defended threats"). So is a route on which someone who was never admitted can spend tokens, which
   is a fault of authentication.
1. Writes on a CI runner that no privileged step reads. An agent in CI is allowed a read-only tool, and one flag of that
   tool can write a file or run a command on the runner. The runner is discarded with its job, so such a write matters
   only if a later step with more privilege consumes it. The doc-garden workflow has such a step, which commits the
   agent's edits with a token that can push, and its design bounds what that step takes from the agent
   ([`../plans/doc-garden.md`](../plans/doc-garden.md)). The text that steers a CI agent comes from trusted people, so
   nothing hostile asks it to use such a flag.

### Triaging a security finding

A security finding, or a proposal to harden something, is first placed against this section. Which protected thing is at
stake, which untrusted party acts, by which path does it reach the thing, and which defended threat is that? The actor
has to exist, and the path has to be one that the actor can take. An rpc that is not on the hatch's allowlist is out of
every guest's reach, whatever the rpc would do for a hostile caller.

A finding that matches a defended threat is a defect in that threat's control, and it is fixed. A finding that matches
none is dismissed in one sentence, with a pointer to the entry under §"Not defended" that covers it. It is not fixed,
and it does not need a decision from the change's author.

Consistency with an existing defense is not a reason by itself. A control that exists for one threat does not make its
neighbour a threat: the worker keeps a guest away from its credentials, and that says nothing about whether a guest may
exhaust the worker's memory. Defense in depth is not a reason by itself either. A second layer is justified by the
failure of the first layer that it covers, as the chokepoint rule argues for a perimeter gate in front of the check at
the resource (§"One default-on chokepoint").

A control that passes the triage is still weighed against the code it adds, because that code has to be kept correct and
draws findings of its own. A construction that removes a class of problem is preferred to a check that detects its
instances. The guest's empty network namespace is the example: with no interface that leads out, there is no egress rule
to get wrong ([`sandbox-worker.md`](sandbox-worker.md)).

The list changes when the threats do. A threat that is missing from it and should be defended is added here first, with
its reason, an instance and the doc that owns its control, and the code that defends against it follows.

## Design

### One default-on chokepoint

Every critical security check MUST run at a single chokepoint that is enforced by default, with any exemptions
explicitly allowlisted in one place.

- **Default-deny.** In the absence of an explicit exemption, the check denies access. A new code path inherits the check
  automatically, and exempting a path requires a visible edit to a central allowlist that a reviewer can inspect.
- **Single shared implementation.** The check's logic lives in one place, so individual call sites neither re-implement
  nor re-decide it.
- **Enforced at the resource.** The authoritative check sits where the protected resource is accessed. A perimeter gate
  such as an HTTP proxy or API gateway provides defense in depth, while the resource-side check remains the authority.
  If a framework bug (such as Next.js CVE-2025-29927, where a request header skipped middleware) or a routing
  misconfiguration bypasses the perimeter, the resource-side check still refuses the call.
- **Fail loud.** A check that cannot run because of missing configuration or unverifiable input denies the request and
  raises an error ([`../style/general.md`](../style/general.md) "Fail loud").

Where a language or framework offers no runtime seam for a default-on interceptor, the fallback is a narrow shared
wrapper paired with a mechanical lint or CI test that fails the build if any call site bypasses it. Relying on reviewer
attention alone never satisfies this rule.

### What counts as an exfiltration channel

An outbound request that carries untrusted text is an exfiltration channel unless both of the following conditions hold:

- **Destination-fixed.** The scheme, host, port, and route come from constants in code, and no request parameter is
  dereferenced by the upstream service as a network location (such as a `url=` parameter the upstream fetches, a webhook
  callback it invokes, or a redirect target it returns). Untrusted text appears only as a percent-encoded query
  parameter value, a percent-encoded path segment, or a request body, so it selects what record comes back without
  influencing where the request goes. Because a request body cannot alter a URL assembled from constants, GraphQL POST
  queries to gnomAD and batch fetches to ClinVar satisfy this condition directly. Whether an upstream dereferences a
  parameter as a location cannot be seen from our call site alone: a call to a constant URL that passes
  `callback=https://attacker.example` looks like a fixed-destination read locally, even though the upstream forwards the
  payload to a host the attacker chose.
- **Query-only.** The call's sole effect on the upstream service is to select and return a response. Any call that
  deposits text on the upstream (such as a submission, a comment, or an upload that the upstream stores and later serves
  to other readers) acts as a publication channel, because the attacker who planted the prompt injection can read the
  deposited bytes back from the upstream.

The two conditions depend on each other at the URL route. We assert that an endpoint is query-only for a specific route
on a specific host. If untrusted text can alter the route, that assertion breaks. For example, if an adapter builds
`https://api.example.org/v1/genes/{symbol}/summary` by string interpolation without percent-encoding, an attacker who
supplies `../../submissions?text=secret` walks the path onto a sibling submission route on the same host.
Percent-encoding turns `/` into `%2F` and `?` into `%3F`, keeping the untrusted text inside the single path segment
where the route remains fixed.

Query string construction has the same failure mode. If an adapter concatenates raw caller text into a query string
(such as `?term={query}`), an attacker who supplies `BRCA1&callback=https://attacker.example` injects a new parameter
that our code never intended to pass. To prevent parameter injection, adapters never assemble query strings by hand;
every outbound call passes structured parameters to the HTTP client, which percent-encodes `BRCA1&callback=...` into a
single parameter's value. Percent-encoding path segments and query parameters is therefore what holds both conditions
together.

When both conditions hold, an attacker who smuggles instructions into evidence text can force our service to ask a
public database an arbitrary question, and still learns nothing. The attacker's payload lands only in the upstream's own
request logs, which the attacker cannot read.

This guarantee rests on a mechanical assumption about the upstream endpoint rather than on trust in the upstream
operator's care or reputation. Even if every request we make is logged by the upstream, a public archive has no duty to
screen what callers send it; if we sent a secret to an endpoint that publishes submissions, the leak would be our fault.
What keeps the request safe is two concrete facts about the specific upstream host: its endpoint answers queries without
serving the query text back to other users, and it exposes no parameter that forwards the request elsewhere. Because
neither fact can be inferred from our call site alone, we record the determination for each allowed host in
[`destinations.py`](../../themis/services/evidence/upstreams/destinations.py) rather than leaving the judgment to
individual adapter authors. When an RPC calls an admitted host under these rules, its free-text parameters (such as a
gene symbol, an HGVS descriptor, or a literature search query) are confined by where the bytes can go rather than by
what characters they contain.

Several properties that look related do not determine whether a call is an exfiltration channel:

- **HTTP method.** Whether an operation is query-only depends on what the upstream does with the request, not on the
  HTTP verb. Our gnomAD GraphQL adapter and ClinVar batch adapter both issue `POST` requests that only read data,
  whereas a `GET` request to an endpoint that publicly logs or stores incoming queries would still be a deposit. The
  author exposing the RPC must verify how the upstream handles the call.
- **Size caps and rate limits.** A secret fits inside a short string and a single request, so capping payload length or
  request rate does not stop content-based exfiltration. Size and rate limits remain useful for controlling cost and
  abuse ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §Security), and a session request budget would bound the
  timing-and-count side channel described below, but they do not make an unfixed or depositing endpoint safe.
- **Closed value sets.** Constraining a parameter to a finite type when its domain is closed is good interface design
  ([`../PRODUCT.md`](../PRODUCT.md) §9), and pattern validation such as requiring digits in an accession number helps
  catch malformed inputs early. However, input validation does not close an exfiltration channel, and most free-text
  identifiers (such as HGVS descriptors or search queries) have no finite domain. Validating a gene symbol against an
  HGNC list can improve error messages at the cost of rejecting newly renamed genes, which is a usability trade-off
  rather than a confidentiality control. The trade-off has one more side, which is accidental disclosure: a validated
  symbol cannot carry a person's name by mistake ([`tool-surface.md`](tool-surface.md)).

Applying this criterion per RPC leaves three residual risks that explain why we evaluate each upstream explicitly:

1. **Upstream log visibility.** Because the upstream sees the query text, anyone who can read the upstream's internal
   logs or query history can read the payload. We therefore assert the query-only property per named upstream host in
   [`destinations.py`](../../themis/services/evidence/upstreams/destinations.py) instead of assuming it holds for
   arbitrary servers.

1. **Data-derived destinations.** A destination stops being fixed the moment code constructs a URL from fetched data
   (such as following a host read from a database record, chasing an arbitrary HTTP redirect, or fetching a link from a
   search result). The criterion exists specifically to flag and forbid that pattern.

   One instance of the pattern is accepted. To bring a paper into the literature corpus, the ingestion worker asks
   Unpaywall, an open-access index, where the paper's open copy is. It fetches the PDF from the address in that record
   and follows redirects ([`evidence-fulltext.md`](evidence-fulltext.md)), so the destination is derived from data. We
   accept it because the request carries no text the agent wrote. The agent's only influence is which published paper is
   asked for, and the fetch is made only for a paper that a public index already holds a record of. What a host can
   learn is that this deployment requested one of its papers. A narrow channel remains: a party that controls the
   open-access location of several indexed papers, and has also steered the agent, could read from its access log which
   of them was requested, which is a few bits for each request. The criterion stands for everything else, and any
   further destination derived from data needs its own argument here.
   [`tool-surface.md`](tool-surface.md#residual-risks) lists this fetch among the agent's residual risks.

1. **Request timing and count.** Even when request contents are unseen by the attacker, anyone who can observe the
   upstream's traffic or side effects could infer a few bits of information from whether and when Themis queries a
   record. Blocking this covert channel would require a strict per-session request budget, which our exposed RPCs do not
   currently enforce because they bound latency rather than total session call count. Instead, we rely on auditability:
   the shared HTTP client logs every completed upstream request (method, full URL and status), and the environment keeps
   those entries in its regional log bucket with its other logs
   ([`infrastructure.md`](infrastructure.md#audit-logging)). We accept detection over prevention here while the
   bandwidth of timing signals remains low.

   Those entries carry the gene symbols, descriptors and coordinates looked up for a case, so who can read them matters.
   Anyone with log-viewer access to the environment's cloud project can read them. In prod that is a wider set than the
   members of any one Project: the environment's operators, and whoever the organization grants log access above the
   project. We accept that rather than give these entries a log bucket of their own, for two reasons. An upstream-call
   entry names what was looked up and when, but no participant, sample or Analysis, so tying it to a person takes case
   data from elsewhere. And the people who can read the logs are trusted with the case data the logs describe. The
   operators administer the project and can already reach that data, so a log entry gives them nothing new. The
   acceptance holds on the condition that every principal the organization grants log access to prod is likewise one of
   its administrators. If that stops holding, the remedy is a log bucket of these entries' own, readable by operators
   only. The deploy account can read the logs too, but it runs only code that has reached `main`
   ([`deployment.md`](deployment.md)).

   The same logs hold entries that the first reason does not cover. The sandbox's label for each command it runs can
   name a variant or a sample, and the database audit log records each statement with its values, clinical context
   included. For those, the acceptance rests on the second reason alone. How long all of these entries are kept is
   [`data-retention.md`](data-retention.md)'s decision.

Destination-fixedness is a property of code, and by the chokepoint rule above, a property each call site holds by
remembering to hold it is not held. It splits into two parts — which host the client may dial, and where untrusted text
lands inside that host's URL — and neither half fully meets the chokepoint rule today.

*Which host* is reachable is a chokepoint for everything riding the evidence service's shared HTTP client. The client is
initialized with the admitted host set from
[`destinations.py`](../../themis/services/evidence/upstreams/destinations.py) and raises an error before sending any
request to an unlisted host. What keeps calls on that client, though, is the shape of the adapters — each is handed the
shared client via dependency injection rather than building its own — and not a mechanical rule that fires when someone
builds a standalone `httpx` client, which is the weaker form the chokepoint rule above warns about. Two components
deliberately construct their own clients outside this set. The gene-disease refresh job carries no caller-supplied text.
Its downloads of the GenCC and ClinGen tables fetch constant URLs and follow upstream redirects outside the admitted
set. Its crawl of PanelApp Australia cannot use constant URLs, because it asks for each panel and for each gene's
reviews by an id that an earlier response of PanelApp supplied. The crawl therefore confines itself to PanelApp's API:
it builds every URL under the API's base URL, puts an id into a URL only in the form of an integer or of an HGNC id,
follows a link to a further page only under that base, and follows no redirect
([`crawl.py`](../../themis/services/evidence/gene_disease/refresh/panelapp_australia/crawl.py)). The `litcache`
ingestion code carries the identifiers of the paper a caller named, and nothing else the caller wrote.

*Where the text lands inside that host's URL* is not held by a chokepoint at all. Each adapter percent-encodes its own
path segments and hands its own query parameters to the client, adapter by adapter, and one unencoded interpolation is
all it takes to lose the route. Making URL construction structural is tracked in [Open questions](#open-questions).

Whenever an upstream dataset is published in bulk, we prefer mirroring it into our own storage on a schedule over
querying the upstream live during an analysis. Mirroring eliminates the outbound hop altogether: the evidence service
reads ClinGen validity and dosage tables, GenCC and Illumina's precomputed SpliceAI2 scores from our internal mirror
bucket, so no caller text ever leaves our environment for those sources. Only sources that cannot be mirrored in bulk
are queried live against the admitted host set.

### Ingress from the public internet

Every request from the public internet must pass IAP before it reaches any process Themis runs, unless its destination
is one of the explicit exceptions below. IAP is Google's identity-aware proxy; it rejects any request that does not
carry an admitted Google identity before the request reaches our containers.

The obvious alternative is to let each service authenticate its own callers directly. Every Themis service already
performs resource-side authentication: Cloud Run checks the caller's ID token against the service's IAM invoker
bindings, the web tier verifies IAP's signed assertion, and the data-plane gRPC interceptor verifies the calling account
([`rpc-authorization.md`](rpc-authorization.md)). Resource-side authentication satisfies the chokepoint rule above, but
leaving services directly reachable from the internet exposes two gaps.

On the web tier, direct internet access exposes all the framework code that executes before the application's own
authentication check completes. For example, CVE-2025-29927 allowed a single request header to bypass Next.js
middleware, and CVE-2025-55182 (disclosed in December 2025) allowed unauthenticated remote code execution in React
Server Components. Themis runs on both frameworks. Placing IAP in front of the web tier blocks anonymous internet
scanners at Google's edge before a request ever touches Next.js or React.

On the data-plane services (`themis-evidence` and `themis-sheaf`), Cloud Run's IAM invoker check runs before container
code, so pre-authentication framework bugs are already blocked. The risk on the data plane is credential replay: if a
data-plane service's `run.app` URL accepted traffic from the public internet, an attacker who extracted a
service-account ID token from the web tier or sandbox could replay that token from their own machine until it expired.
To close that path, data-plane services accept traffic only from inside the GCP project and from our external load
balancer, where the single internet route passes through IAP.

IAP admits a request only if the caller holds the IAP accessor role on the fronted resource, and we configure different
accessors for the web tier and the data plane:

- **Web tier (`themis-web`).** IAP admits any signed-in Google account (`allAuthenticatedUsers`), and the ACL decides
  which Projects each account may see ([`access-control.md`](access-control.md)). On this path, IAP turns an anonymous
  attacker into one who must hold a Google account, but it does not narrow the attacker to our users.
- **Data-plane services (`themis-evidence`, `themis-sheaf`).** No human user calls data-plane services during normal
  operation; the web tier and sandbox workers call them internally over the VPC. The only external callers are
  maintainers driving a service by hand
  ([`../runbooks/hand-driving-a-service.md`](../runbooks/hand-driving-a-service.md)). IAP on the data-plane
  load-balancer backends admits only the automation service account `themis-clu`, which maintainers impersonate via a
  restricted Google Group membership.

```mermaid
flowchart LR
  internet["the internet"] -->|HTTPS| lb["external load balancer<br/>the environment's domain"]
  lb -->|"every other path"| web["themis-web<br/>IAP on the Cloud Run service<br/>admits the app's users"]
  lb -->|"/themis.rpc.literature.Literature/*<br/>one prefix per gRPC service"| opev["operator backend<br/>IAP on the backend<br/>admits themis-clu"]
  lb -->|"/themis.rpc.sheaf.Sheaf/*"| opsh["operator backend<br/>IAP on the backend<br/>admits themis-clu"]
  opev --> evidence["themis-evidence"]
  opsh --> sheaf["themis-sheaf"]
    subgraph vpc["services VPC"]
    job["sandbox job"]
  end
  web -->|"services VPC: run.app URL, own ID token"| evidence
  web -->|"services VPC: run.app URL, own ID token"| sheaf
  job -->|"run.app URL, own ID token"| evidence
  job -->|"run.app URL, own ID token"| sheaf
```

Calls from inside the project do not pass the load balancer. The web tier and the sandbox job reach each data-plane
service at its `run.app` URL over the services VPC, presenting their own service-account ID token for Cloud Run's
invoker check ([Routing of a service's outbound calls](#routing-of-a-services-outbound-calls)).

The component that starts an agent's sandbox has no route from the internet either. A sandbox job starts when
`themis-dispatcher` is asked whether an Analysis needs a worker, and two callers ask. One is a wake-up, a Cloud Tasks
task that the session store enqueued, which the queue delivers with the identity token of a service account that exists
for that purpose. The other is the sweep, a Cloud Scheduler job that calls the dispatcher every five minutes under a
scheduler account of its own, so that an Analysis whose wake-up was lost still gets a worker
([`session-store.md`](session-store.md#waking-a-worker)). Cloud Run's invoker check admits those two accounts and no
other. Either account reaches both of the dispatcher's routes, and both routes lead only to the session store's decision
whether an Analysis needs a worker. The dispatcher accepts internal traffic only and has no backend on the load balancer
([`sandbox-worker.md`](sandbox-worker.md#the-dispatchers-wake-route)). Nothing outside Google's own infrastructure is
therefore asked to call into Themis when an agent has work, so no caller without a Google identity needs a way in.

The session store, which holds every Analysis's transcript, has no route from the internet either. It accepts internal
traffic only, and unlike `themis-evidence` and `themis-sheaf` it has no operator backend on the load balancer. Its
callers are the web tier, the sandbox job and the dispatcher, each over the services VPC and each with an invoker
binding of its own ([`session-store.md`](session-store.md#who-may-call)). A maintainer's laptop therefore does not reach
a transcript through it.

#### The path of a maintainer's call

When a maintainer calls a data-plane service from a laptop, the request enters through the external load balancer.
Because a single Cloud Run service can host multiple gRPC services (as `themis-evidence` does), the load balancer
matches each gRPC service prefix (`/<package>.<Service>/*`) and routes it to that Cloud Run service's operator backend,
where IAP is enabled. The load balancer enforces a 60-minute timeout on operator backend requests, which caps the
duration of any streaming RPC held open from a laptop. Each operator call carries two tokens minted as `themis-clu`:

```mermaid
sequenceDiagram
  participant tool as laptop tool (as themis-clu)
  participant iap as load balancer + IAP
  participant run as Cloud Run (themis-sheaf)
  participant app as sheaf container
  tool->>iap: POST /themis.rpc.sheaf.Sheaf/ReadRefDoc<br/>proxy-authorization: JWT, aud https://domain/*<br/>authorization: ID token, aud = sheaf's run.app URL
  iap->>iap: verify the JWT, check themis-clu holds IAP access on the backend
  iap->>run: X-Serverless-Authorization: the IAP service agent's token<br/>authorization: passed through untouched
  run->>run: invoker check on the IAP service agent
  run->>app: authorization: the operator's ID token
  app->>app: verify signature, email and audience
```

The sequence above shows why each data-plane container must verify the `authorization` token's audience in application
code ([`themis/clients/auth/`](../../themis/clients/auth/)). When IAP forwards a request to Cloud Run, IAP authenticates
the hop using its own GCP service agent token in `X-Serverless-Authorization`. Cloud Run's IAM invoker check verifies
the IAP service agent and passes the caller's `authorization` header straight through to the container without
inspecting it. If the container did not check the audience claim on `authorization`, an ID token minted by `themis-clu`
for an unrelated audience (such as `https://unrelated-audience.invalid`) would pass IAP and be accepted by the service.
Each data-plane service is therefore given its deterministic Cloud Run URL (constructed from the service name, project
number, and region before the service is created) at startup, refuses to start if that URL is missing, and rejects any
ID token whose `aud` claim does not match it.

A GCP project has a single IAP service agent, and that agent holds `roles/run.invoker` on both `themis-evidence` and
`themis-sheaf`. Consequently, any principal who can pass *any* IAP gate in the project that routes to those services can
invoke them at the Cloud Run layer. Our infrastructure code therefore permits IAP bindings in only two places: on each
data-plane service's operator backend (restricted to `themis-clu`) and on the `themis-web` Cloud Run service. The
automated ingress test below enforces this invariant across the Pulumi program. An IAP grant made by hand at the GCP
project level would pass every operator backend at once, and nothing in the program can see it.

#### The exceptions

Two entry points accept traffic from the public internet without IAP. The readers of the first cannot present a Google
identity, and the second uses a separate Google-managed authentication plane. Each exception is enumerated in
[`infra/themis_infra/public_ingress.py`](../../infra/themis_infra/public_ingress.py) with compensating controls.

##### The PR screenshots bucket

Pull requests that change rendered UI surfaces embed screenshots that GitHub fetches anonymously through its image proxy
([`pr-screenshots.md`](pr-screenshots.md)). To allow GitHub to load the images without credentials, the screenshot
bucket grants `allUsers` permission to read individual objects (`storage.objects.get`) while denying bucket listing.
Object names are the SHA-256 hash of the image content, making URLs unguessable, and screenshots are captured
exclusively against synthetic fixture data. The bucket is provisioned only in environments that explicitly opt in.

##### Cloud SQL's public IP

The Cloud SQL PostgreSQL instance has a public IP address because several legitimate clients run outside the services
VPC: maintainer laptop tools and CI database migration steps run without a VPC, and Dataflow ingestion workers run in
their own separate network. Removing the public IP would require placing every such client inside the database VPC.

The public IP never accepts raw TCP connections directly:

- **Zero authorized networks.** The instance's IP firewall allowlist is empty, so direct connections to port 5432 are
  refused for all source addresses.
- **Mandatory Cloud SQL Connector and IAM authentication.** The instance requires all connections to arrive through the
  Cloud SQL Auth Proxy / Connector protocol (`require_connectors`). A connector must first authenticate to the Google
  Cloud SQL Admin API, which issues an ephemeral TLS client certificate only if the caller holds
  `roles/cloudsql.client`, and then authenticate the database session using IAM database authentication. Google's IAM
  check on the Admin API therefore plays the same pre-connection gatekeeper role for the database that IAP plays for
  HTTP services.

#### Scope

The public ingress rule governs every route by which an internet request can reach a process that Themis runs. One
external surface falls outside this scope because no Themis process sits on the request path. Dataflow ingestion workers
are assigned external IP addresses by GCP to reach public data sources, but VPC firewall rules block all inbound
connections to those workers from outside their own subnet.

Stored objects reach a curator's browser inside the scope. `themis-web` serves a paper's content, the reference genome,
a family's aligned reads and the packs of a workspace repository from its own origin. It reads the first three from
storage itself and relays the packs from `themis-sheaf`, so every such read passes its checks
([`access-control.md`](access-control.md) §"The web tier serves a family's reads to a member of the Project",
[`workbench-workspace.md`](workbench-workspace.md) §"Packs come through the workbench's own origin"). No component signs
a storage URL for a browser, and none of the buckets behind those reads admits a browser's origin.

#### The check

We enforce the public ingress rule mechanically in
[`infra/tests/test_public_ingress.py`](../../infra/tests/test_public_ingress.py). Because infrastructure declarations
have no runtime interceptor seam, this test suite provides the mechanical CI enforcement required by the chokepoint
rule.

The test runs the Pulumi infrastructure program under mocks and inspects every resource by resource type, regardless of
which Python module declared it. Any newly added Cloud Run service, load-balancer backend, storage bucket, or Cloud SQL
instance is automatically checked against the rule, and every exception in
[`infra/themis_infra/public_ingress.py`](../../infra/themis_infra/public_ingress.py) links back to its subsection in
this document. Adding a new public entry point requires a reviewed edit to both the allowlist in code and the exceptions
section here. Because the test inspects Pulumi resource declarations rather than live GCP state, resources or IAM
bindings created manually in the GCP console remain outside its reach.

### Routing of a service's outbound calls

A Themis service calls other Themis services, which admit only internal traffic, and it calls public hosts: Anthropic,
the public biology databases, Google's own APIs. The two kinds of call need different network paths, and this section
decides how each call finds its path.

A call between two of our services goes to the callee's `run.app` URL. Cloud Run admits such a call to a service with
internal ingress only if the request arrives over a VPC network of the same project. A caller with no VPC attachment
reaches the service's public front end, and Cloud Run rejects the request there before it checks IAM.

So every workload that calls an internal-ingress service attaches to one shared network, the services VPC
([`services_network.py`](../../infra/themis_infra/services_network.py)). These are the web tier, the sandbox job, the
dispatcher, which calls the session store, and the data-plane services that ask the auth service to resolve a session.
One of those, the evidence service, also calls the SpliceAI2 model service
([A callee in another region](#a-callee-in-another-region)). Attaching is not enough by itself. A workload also chooses
which of its outbound calls enter the VPC, and a `run.app` host normally resolves to a public Google address.

The obvious setting routes all of a workload's outbound traffic into the VPC. Every call to a `run.app` host then
arrives over the VPC, whatever address the host resolves to. The setting breaks on the calls that are not internal. A
call to Anthropic or to a public database enters the VPC too, where an instance has no external address, so it can leave
only through a Cloud NAT gateway. Google documents a cost for that combination: "With Cloud NAT, you might experience
cold start delays of 30s or more on instance startup when using Direct VPC egress"
([Direct VPC egress, Limitations](https://docs.cloud.google.com/run/docs/configuring/vpc-direct-vpc)).

A measurement of this setting did not show that delay. On the development deployment in October 2026, the web tier ran
with all-traffic egress and a NAT, and joining the VPC added at most two seconds to its cold start. That figure covers
the measured starts of one service. It does not say how often the documented delay occurs, and Google gives no rate for
it. A delay of that length outlasts the connect timeout of an ordinary HTTP client, so a new instance that met it could
pass its startup probe and then fail its first call to a public host.

Each workload therefore routes only private address ranges into the VPC, and the VPC's DNS makes the hosts of our own
services resolve into those ranges. Under this setting (`PRIVATE_RANGES_ONLY`), Cloud Run sends a packet into the VPC
only if its destination is a private address or lies in one of two small ranges that Google reserves for reaching its
services privately. Every other packet leaves by Cloud Run's own path to the internet and never enters the VPC.

Direct VPC egress has a second documented start-up cost, which does not depend on the NAT: "connection establishment
delays of a minute or more on instance startup", from the same list of limitations. It applies under either setting.
With all traffic in the VPC, every call of a new instance is exposed to both delays. With private ranges only, there is
no NAT, so the NAT delay cannot occur, and the other delay applies to the calls that stay on the VPC
([The first calls of a new instance](#the-first-calls-of-a-new-instance)).

The DNS half of the arrangement works because of how an attached workload resolves names. With Direct VPC egress, "All
DNS queries are sent to the DNS server configured for the VPC network"
([Private networking and Cloud Run](https://docs.cloud.google.com/run/docs/securing/private-networking)). The lookup for
a public host goes there as much as the lookup for one of our services. An answer configured on the VPC therefore
reaches every attached workload, and no workload outside the VPC.

The services VPC has one private Cloud DNS zone for each internal service that is dialled over the VPC. Callers dial a
service at the URL that Cloud Run builds from the service's name, the project number and the region. The name of the
service's zone is exactly the host of that URL, `<service>-<project number>.<region>.run.app`. The zone holds a single
address record at its own name, the position that DNS calls the apex of a zone. The record answers the host with the
four addresses of one of the reserved ranges, `private.googleapis.com`. The subnet has Private Google Access, which
delivers a packet for those addresses to Cloud Run over the VPC.

There is one zone per host so that the answer is overridden for our own internal services and for no other name. A zone
for a suffix answers for every host under that suffix, whoever owns the host. Suppose the network had a single zone for
the region's `run.app` suffix, with a wildcard record. A Cloud Run service of another project in the same region,
dialled at its regional URL, would receive the private answer as well, and the call to it would enter the VPC without
anyone having decided that. Google recommends the per-host shape for another product, its regional API endpoints: "We
recommend creating a private zone that uses the same hostname as the target regional or multi-regional endpoint, and
create an apex record in that zone". The page gives the same reason: "Creating records in the domain apex means that you
can access the public hostname of other endpoints"
([Access regional and multi-regional Google APIs through endpoints](https://docs.cloud.google.com/vpc/docs/access-regional-google-apis-endpoints)).
The wider zones are weighed under [Alternatives considered](#alternatives-considered).

Google documents each part of this arrangement, but no page of its documentation builds it in this shape. The Cloud Run
page quoted above lists DNS answers of this kind among the ways to make a call count as internal. The
[Private Google Access page](https://docs.cloud.google.com/vpc/docs/configure-private-google-access) configures all of
`run.app`, with an address record at the top of the zone and a wildcard alias that points to it. Google's
[walkthrough of a call to an internal-only service](https://codelabs.developers.google.com/codelabs/how-to-access-internal-only-service-while-retaining-internet)
overrides the host of one service, as a single record inside a zone for `a.run.app`. The zone per host comes from the
regional-endpoints page.

The mechanism is a zone because a private zone is authoritative for its name. For a lookup that falls under a private
zone, the VPC's DNS answers from the zone alone and never asks public DNS: "NXDOMAIN is returned if there's no record
for myapp.gcp.example.com defined in the gcp.example.com private zone, even if there is a record for
myapp.gcp.example.com defined in a public zone"
([DNS zones overview](https://docs.cloud.google.com/dns/docs/zones/zones-overview)). So no lookup of one of our hosts,
of any record type, can return a public answer, and a zone for one host changes the answer of no other host.

The record type matters because a `run.app` host has public IPv6 addresses as well as IPv4 ones, and an instance on this
egress setting can use them: "IPv6 is supported when Direct VPC egress uses dual-stack subnets or when accessing non-VPC
endpoints while vpc-egress is set to private-ranges-only"
([Known issues](https://docs.cloud.google.com/run/docs/known-issues)). A client that asked for the IPv6 address of the
auth service's host and received the public one would dial it over the internet path, and Cloud Run would reject the
call. Under the service's zone that lookup returns no address, and the client dials one of the four IPv4 addresses. On
the development deployment, an IPv6 lookup of an internal service's host on the services network returned no address,
and the IPv4 lookup returned the four `private.googleapis.com` addresses. No zone holds an IPv6 record of its own. The
subnet is IPv4-only, and every range that this egress setting routes into the VPC is an IPv4 range, so an IPv6 answer
could only take the call off the VPC.

Cloud DNS can also override single answers with a response policy rule, which leaves every name that the rule does not
match to regular DNS. Google does not document what such a rule answers for a record type that its data does not
include, so the design does not rest on one.

Two calls from one execution of the sandbox job show the split:

```
sandbox job, the worker                Direct VPC egress, private ranges only

  call to themis-evidence-<project number>.<region>.run.app
    DNS      the zone for this host answers 199.36.153.8, a private.googleapis.com address
    route    into the services VPC
    result   themis-evidence sees a request from the VPC, admits it as internal, then checks the invoker

  call to api.anthropic.com
    DNS      no private zone covers the name, so the VPC's DNS returns the public answer
    route    Cloud Run's own path to the internet; the packet never enters the VPC
```

A `run.app` host that is not ours takes the second path too. A Cloud Run service of another project has a host under
`run.app` like ours, and no zone of ours covers it. It keeps its public answer, and a call to it leaves by the internet
path like the call to Anthropic.

This shape has a cost that a zone for a suffix does not have: every internal service that is dialled over the VPC needs
a zone of its own. A service without one is not reachable by its callers. They receive the public answer and their calls
leave by the internet path, where Cloud Run rejects each call before it checks IAM: "The network ingress setting is
evaluated first at the network perimeter"
([Restrict network endpoint ingress](https://docs.cloud.google.com/run/docs/securing/ingress)). The caller receives a
404 response. Google's troubleshooting page lists it as the case where a request "doesn't satisfy the specified network
restriction", and says that "you can't find the 404 error in Cloud Logging"
([Troubleshoot Cloud Run issues](https://docs.cloud.google.com/run/docs/troubleshooting)), so the callee's request log
shows nothing. A missing zone cannot admit a caller. The network path decides only whether a request counts as internal,
and IAM still decides who may call.

Repair is slow as well. Creating the missing zone changes no caller's configuration, so no new revision of a caller
starts, and a running revision can keep the public answer for hours. Google's walkthrough says of this 404 that "you can
either wait for the cache on the global run.app record to expire (e.g. 6 hours) or you can create a new revision (hence
clearing the cache)". A repair therefore includes a new revision of each caller.

Because the failure is quiet and slow to repair, the Pulumi program gives a caller only one way to obtain the URL of an
internal service. The network component ([`services_network.py`](../../infra/themis_infra/services_network.py)) hands
out the URL of each internal service that is dialled over the VPC, and creating that URL creates the service's zone and
its record. A caller's environment holds such a URL only through that hand-out, so every URL that a caller is handed is
a host that a zone answers.

The hand-out also puts the record and the caller in the right order. A revision that started before the record of a
service it calls existed can keep the public answer in the same way, so the record has to exist before a calling
revision starts. The URL carries the record as a dependency in the Pulumi program, so an update that creates both
creates the record first.

The tests of the services network ([`test_services_network.py`](../../infra/tests/test_services_network.py)) find the
calls in the program itself, with no list of services to maintain: a workload dials an internal service if it is
attached to the network, may invoke the service and holds its URL. For every such call, a zone must answer the host of
the URL with a record at its apex, and the workload must depend on that record, so it cannot start before the record
exists. Each zone must cover exactly one such host and hold exactly that one record, so no zone answers for a suffix or
holds a wildcard.

A zone is authoritative from the moment it exists, so a zone without its record makes its one host unresolvable on the
network. An update that creates a service's zone creates the record directly after it, and lookups of that host can fail
on the network for the moment between the two.

Cloud Run serves each service at other hosts as well, and no zone answers for those. One is a second, hashed URL under
`a.run.app`. A caller that was handed the hashed URL would receive the public answer, leave by the internet path and be
rejected, which is why the hand-out gives out only the URL whose host has a zone. Cloud Run also serves a revision that
has a traffic tag at a sibling host, `<tag>---<service>-<project number>.<region>.run.app`
([Invoke with an HTTPS Request](https://docs.cloud.google.com/run/docs/triggering/https-request)). Themis uses no tagged
revisions.

The network also logs every DNS query that it resolves for an attached workload, with the record type asked for and the
answer given. The log is how an operator checks which address a workload received for a host.

At the network layer, an attached workload can reach every internal-ingress service, including one it has no reason to
call, such as the hello service from the web tier. Cloud Run's IAM invoker bindings still decide which caller each
service admits. The sandbox guest is outside all of this, because it runs in an empty network namespace and only the
trusted worker makes these calls.

#### A callee in another region

One internal service does not run in the environment's region. The SpliceAI2 model service needs a GPU, which Cloud Run
offers in no Australian region, so it runs in `asia-southeast1`
([One service runs outside Australia](#one-service-runs-outside-australia)). Its only caller is the evidence service, in
`australia-southeast1`.

The obvious arrangement gives the services VPC a second subnet in the model's region and attaches the model service to
it. Neither part is needed. A subnet serves a workload that sends packets into the VPC, and Direct VPC egress takes a
subnet in the sender's own region. The sender here is the evidence service, which already sends from the Sydney subnet.
The model service calls no Themis service, so it sends nothing into the VPC and has no attachment at all. Its one read,
of the reference genome in the resources bucket, goes to Google's storage API by the internet path.

The evidence service therefore reaches the model service the way it reaches the auth service. The network component
hands out the model service's URL, whose host carries the model's region, and creates the zone for that host. The zone's
record answers with the `private.googleapis.com` addresses, the packet enters the VPC through the Sydney subnet, and
Private Google Access delivers it to Cloud Run.

Cloud Run counts that request as internal. Google states the criterion by network and by project: internal ingress
admits requests from "VPC networks that are in the same project as your Cloud Run service or instance"
([Restrict network endpoint ingress](https://docs.cloud.google.com/run/docs/securing/ingress)). Neither that page nor
the page on private networking mentions a region, and a VPC network spans all regions, so a request from the Sydney
subnet is internal for a service in Singapore. No page of Google's documentation states it for this case, and dev shows
it: on 2026-12-11 the model service there logged the evidence service's calls.

#### Calls to public hosts

Public calls leave from an address pool that Google shares among its customers' Cloud Run workloads, where a NAT would
give them an address of ours. Google's advice on the pool is that "you shouldn't rely on it when you need a predictable
origin IP address or isolated IP reputation"
([Static outbound IP address](https://docs.cloud.google.com/run/docs/configuring/static-outbound-ip)). That matters for
an upstream that limits requests per address. The ClinVar client sends no API key and paces itself to the allowance NCBI
gives a keyless address, and it shares that allowance with whoever else is calling NCBI from the same address. An
upstream that had to see a stable address of ours would need a static outbound address, which Cloud Run offers only
through all-traffic egress and a NAT.

Services reach the Cloud SQL instance at its public address, through the Cloud SQL connector
([Cloud SQL's public IP](#cloud-sqls-public-ip)). The connections of the web tier, the evidence service and the session
store therefore take the internet path, as those of the auth service do, which has no VPC attachment at all.

The VPC carries only the calls between our workloads and has no NAT gateway, so nothing placed in it can observe or
restrict what a service sends to a public host. A VPC egress firewall and a VPC Service Controls perimeter both act on
traffic inside a VPC. Adopting either would mean routing all traffic into the VPC and adding the NAT, with the start-up
delay quoted above. What a service may dial is bounded in the application instead
([Where the rules land](#where-the-rules-land)).

#### The first calls of a new instance

The comparison of the two egress settings leaves one documented start-up cost under private ranges only: connection
delays of a minute or more at the start of an instance
([Routing of a service's outbound calls](#routing-of-a-services-outbound-calls)). Google documents the delay for
connections over Direct VPC egress, which under this setting are the calls between our services. A call to a public host
depends on the VPC at that moment too, because its name lookup goes to the VPC's DNS like every lookup of an attached
workload. Whether a new instance can already resolve names and use the internet path while its VPC interface is still
coming up is not documented ([Open questions](#open-questions)).

### One service runs outside Australia

Every service of Themis, and every store that Themis runs itself, is in `australia-southeast1`, with the database's
backups in a second Australian region ([`infrastructure.md`](infrastructure.md)). The SpliceAI2 model service is the
exception. It runs in `asia-southeast1`, in Singapore.

The obvious place for it is the environment's own region. The service computes a SpliceAI2 score for a variant that
Illumina's precomputed scores do not hold
([`evidence-interfaces.md`](evidence-interfaces.md#goal-does-the-variant-disrupt-splicing-and-what-does-the-product-become)),
and it has to answer inside the deadline of an evidence RPC, which is 75 seconds. In a trial on eight of Cloud Run's
CPUs in Sydney, one variant took 42 to 44 seconds. On an NVIDIA L4 GPU the model's pass took about one second. Cloud Run
offers the L4 in no Australian region
([GPU support for services](https://docs.cloud.google.com/run/docs/configuring/services/gpu)). So the model's region is
a setting of each stack, and every stack names Singapore, which is the nearest to Sydney of the regions that have the
L4.

The cost of the arrangement is a second region in a design that otherwise has one. The time that the hop adds to a
computed score has not been measured by itself. With the hop, a computed score on dev took under 2 seconds end to end
while the model service was running
([`evidence-interfaces.md`](evidence-interfaces.md#the-bounds-of-an-agent-callable-method)).

#### The paths of a splice score

The figure shows the paths that a SpliceAI2 score, or the data behind one, travels between the parts of a running
deployment and to the third parties of the look-up page, and the side of the Australian border on which each end lies. A
thick arrow is a call over the services network, the VPC in Sydney that carries the calls between Themis's services
([Routing of a service's outbound calls](#routing-of-a-services-outbound-calls)). A thin arrow out of the resources
bucket is a read, drawn in the direction in which the data moves. The dashed arrow goes to third parties. Each number is
a row of the table under the figure.

```mermaid
flowchart LR
  subgraph au["Inside Australia"]
    browser["Curator's browser"]
    subgraph sydney["The environment's project, australia-southeast1 (Sydney)"]
      iap["Load balancer<br/>and IAP"]
      web["Web tier"]
      resources[("Resources bucket<br/>reference genome,<br/>SpliceAI2 score table")]
      subgraph job["Sandbox worker job"]
        worker["Worker<br/>hatch and file channel"]
        guest["Agent's guest<br/>no network, no credential"]
      end
      evid["Evidence service"]
    end
  end
  subgraph out["Outside Australia"]
    public["Public services<br/>Broad's three, GeneBe,<br/>gnomAD, myvariant.info,<br/>Broad's bucket of tracks"]
    model["SpliceAI2 model service<br/>asia-southeast1 (Singapore)<br/>one L4 GPU<br/>internal ingress<br/>one grant: read on<br/>the resources bucket"]
  end
  browser -->|"1: a variant,<br/>with the curator's sign-in"| iap
  iap --> web
  web ==>|"2: Splice.PredictSpliceAi2,<br/>as the web tier"| evid
  guest -->|"3: the rpc,<br/>through the hatch"| worker
  worker ==>|"3: Splice.PredictSpliceAi2,<br/>with the session"| evid
  resources -->|"4: the score table"| evid
  evid ==>|"5: one variant<br/>and the strands;<br/>scores come back"| model
  resources -->|"6: the reference sequence<br/>around the variant"| model
  resources -->|"7: the score table's files"| worker
  worker -->|"7: through the<br/>file channel"| guest
  browser -.->|"8: on the look-up page only:<br/>one variant,<br/>no credential of Themis"| public
```

The curator's browser is drawn inside Australia because curators work there. No control of Themis fixes where a
workstation is. The figure ends at the agent's guest. A score that the agent reads is the result of a tool call, and it
goes on by the two paths that every such result takes. The harness, which runs the agent loop in a sandbox of its own in
the same job, stores it in the Analysis's transcript, in the database in Sydney. It also sends it to the agent's model
at Anthropic in the model requests that follow, through the worker's model exit
([`agent-harness.md`](agent-harness.md#a-tool-call-end-to-end),
[`infrastructure.md`](infrastructure.md#the-agent-runtime-and-the-sandbox-boundary)).

| Path | From and to                                          | What travels                                                                                                                                 | Identity                                                                                            | What enforces the limit                                                                                                                                                     |
| ---- | ---------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1    | Browser to the web tier                              | The variant of a look-up, and SpliceAI2's answer for it                                                                                      | The curator's sign-in                                                                               | IAP, and the web tier's check that the curator is admitted to the deployment ([`splice-lookup.md`](splice-lookup.md#one-look-up-traced))                                    |
| 2    | Web tier to the evidence service                     | The same variant and answer                                                                                                                  | The web tier's account, calling as itself, with no session                                          | The invoker binding on the evidence service, and the RPC's declaration of the web tier as a caller ([`rpc-authorization.md`](rpc-authorization.md))                         |
| 3    | Agent's guest to the evidence service                | A variant that the agent asks about, and the answer                                                                                          | The sandbox job's account, with the session's token                                                 | The guest has no network of its own. The worker's hatch forwards the RPCs that are marked for the agent and no other ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md)) |
| 4    | Resources bucket to the evidence service             | The rows of the score table that a look-up needs                                                                                             | The evidence service's account                                                                      | That account's read grant on the bucket                                                                                                                                     |
| 5    | Evidence service to the model service                | One variant and the strands to score. The scores come back with their positions.                                                             | The evidence service's account, calling as itself, with an ID token for the model service's address | Internal ingress, one invoker binding and the interceptor ([Who can call the model service](#who-can-call-the-model-service))                                               |
| 6    | Resources bucket to the model service                | The reference sequence around the variant, and the genome's index                                                                            | The model service's account                                                                         | The one grant that the account holds ([What the model service can reach](#what-the-model-service-can-reach))                                                                |
| 7    | Resources bucket to the worker, and on to the guest  | The score table's files, for the agent's SQL queries                                                                                         | The sandbox job's account. The guest holds no credential.                                           | The file channel serves the files that trusted code mapped for the session, by name ([`family-data.md`](family-data.md#the-file-channel-is-a-read-by-name))                 |
| 8    | Browser to public services, on the look-up page only | One variant, or the text that a curator typed in place of one, and the answers. For the genome view, which bytes of which public track file. | None. No request carries a cookie or a token of Themis.                                             | The content security policy of that one document ([`splice-lookup.md`](splice-lookup.md#one-document-carries-the-wider-policy))                                             |

Paths 5 and 6 are the only ones between two parts of Themis that cross the border, and the rest of this section argues
them. Path 8 crosses it from the curator's browser, on one page of the workbench.
[`splice-lookup.md`](splice-lookup.md#what-reaches-third-parties) argues what that path carries and why the policy that
permits it stays with the one page. No service of Themis calls a third party for a splice prediction.

Two more paths fill the stores before any request is served. A person copies the score table into the resources bucket
from CPG's common dataset, bucket to bucket and under their own identity, so no account of Themis reads the common
dataset ([`reference-data.md`](reference-data.md#the-spliceai2-score-table-is-built-outside-themis)). The deploy reads
the model's two weight files from the resources bucket and builds them into the model service's image, which Cloud Run
then imports into Singapore ([`deployment.md`](deployment.md#one-image-carries-model-weights)). Neither path carries
anything of a case.

#### What crosses the border

What crosses the border to Singapore is one request for each computed score. The request carries one variant, which is a
chromosome, a position and two alleles, and the strands to score. The answer carries scores. Nothing in the request says
whose variant it is. It has no session token, no Project, no Analysis and no sample, because the evidence service calls
under its own identity, and the model service has no way to resolve a session
([`rpc-authorization.md`](rpc-authorization.md#the-contract-declares-admission-and-the-interceptor-derives-the-rule)).

One more thing travels from Sydney to Singapore for each request, and it is public. The model service reads the
reference sequence around the variant from the resources bucket, out of Themis's mirror of the Broad Institute's hg38
genome ([`evidence-interfaces.md`](evidence-interfaces.md#tier-two-computes-what-the-table-lacks)). The range of bytes
that it asks for shows where the variant lies and nothing else.

A variant alone is the kind of value that the evidence service already sends out of Australia. A lookup at NCBI, EBI or
gnomAD carries a variant or a gene to a third party overseas, and it is accepted because tying the value to a person
takes case data that the receiver does not have
([What counts as an exfiltration channel](#what-counts-as-an-exfiltration-channel)). The same reasoning covers this
request, and its receiver is a service of our own project.

The curator's browser is the second sender of a variant. On the look-up page it asks Broad's services, GeneBe, gnomAD
and myvariant.info about the variant on screen, as it does when the curator uses Broad's own site. Those requests leave
from the workstation and pass through no service of Themis, so the record of admitted hosts that binds the evidence
service ([`destinations.py`](../../themis/services/evidence/upstreams/destinations.py)) does not apply to them. The
hosts that the page may ask are listed in one module of the web app
([`third-party.ts`](../../apps/web/src/lib/third-party.ts)), and the page's policy is worked out from that list.

#### What the model service can reach

The model service's account holds one grant, read access to the resources bucket. The grant covers the whole bucket,
which is more than the two files of the genome that the service reads. That is accepted because of what the bucket is
for. It holds public reference data and what Themis derives from it: the mirrored publisher files, the stores and
genomes built from them, the gene–disease tables, the PanelApp Australia snapshots, the SpliceAI2 score table and the
model's weights ([`reference-data.md`](reference-data.md)). No service writes case content into it. The acceptance lasts
as long as that holds, since anything placed in the bucket becomes readable from Singapore.

Beyond that grant the service can reach nothing of Themis's. Its account may read no other bucket, no database and no
other service. It has no VPC attachment, and its configuration holds the address of no other Themis service. A process
that took over its container would therefore see the requests that the container is sent and could read the reference
data, and nothing more. The image holds the service's code and the model's weights as Illumina publishes them
([`deployment.md`](deployment.md#one-image-carries-model-weights)).

The grant and the missing attachment bound what the service can read and whom it can call inside Themis. They leave open
where its container can send. A Cloud Run container can open connections to public hosts with or without a VPC
attachment, and no firewall of ours sees them ([Calls to public hosts](#calls-to-public-hosts)). A compromised package
in the image could therefore send out what the container is handed and what its account can read: the variants of its
requests and the reference data. The evidence service bounds its own calls in its HTTP client. The model service's code
asks two of Google's services and no other host: the storage API for the genome, and the endpoint that publishes the
keys for checking a caller's token. Both requests go through Google's libraries, so the service has no client of its own
to bound. The guard against a compromised package is in the build: the image installs the versions that the repository's
lock file pins, and a third-party release enters the lock file only after the repository's seven-day release-age gate.

The service stores nothing. An instance holds a request in memory while it computes the answer, and only its log entries
persist. They are kept in the environment's log bucket in Sydney, and Cloud Logging receives them in Singapore first
([`infrastructure.md`](infrastructure.md#audit-logging)).

#### Who can call the model service

A request passes Cloud Run's ingress rule, Cloud Run's invoker check and the container's own interceptor before it
reaches the model. Each of the three holds if the ones before it fail.

The service's ingress is internal. Cloud Run turns a request from outside the project away at Google's edge, before it
consults IAM, so an ID token stolen from the evidence service cannot be replayed from another machine
([Ingress from the public internet](#ingress-from-the-public-internet)).

Cloud Run's invoker binding on the service names the evidence service's account and no other. The web tier and the
sandbox job are attached to the same network and can address the service, and Cloud Run refuses them because they hold
no binding.

Inside the container, the interceptor verifies the signature of the caller's ID token, requires the service's own URL as
the token's audience, and admits the call only if the RPC declares the caller
([`rpc-authorization.md`](rpc-authorization.md#the-contract-declares-admission-and-the-interceptor-derives-the-rule)).
The model's RPC declares the evidence service. An account that was given the invoker role by mistake would pass Cloud
Run and be denied here. A call that presents a session token is denied as well, because the service resolves no session.
The operator account is admitted on this RPC as on every other, but it holds no invoker binding on the service, and no
route on the load balancer leads there.

The same construction bounds what the service can cost. It runs at most one instance, which serves one request at a
time, and the project's quota in the region is one L4. An instance with a GPU is billed for as long as it is up, so the
worst case is one instance that never stops.

#### What each safeguard rests on

The table names, for each safeguard of the paths that cross the border, the mechanism behind it and the place that
enforces it. The first nine rows concern the model service, and the last three concern the look-up page. An
infrastructure test named here runs the Pulumi program under mocks, so it holds the declaration and not the deployed
state: a binding or a grant made by hand in the console is invisible to it ([The check](#the-check)).

| Safeguard                                                     | Mechanism                                                                                                                                                                                                                                                                                              | Where it is enforced                                                                                                                                                                                                                                                                                                                                |
| ------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| No request from the internet reaches the model service.       | Internal ingress, which Cloud Run evaluates before IAM.                                                                                                                                                                                                                                                | Google's platform. [`test_public_ingress.py`](../../infra/tests/test_public_ingress.py) holds every Cloud Run service to the ingress rule, and [`test_spliceai2.py`](../../infra/tests/test_spliceai2.py) this one to internal ingress.                                                                                                             |
| The evidence service's call from Sydney counts as internal.   | Google states the criterion by VPC network and project, and names no region ([A callee in another region](#a-callee-in-another-region)).                                                                                                                                                               | Google's platform. [`test_services_network.py`](../../infra/tests/test_services_network.py) holds the DNS record that sends the call into the VPC.                                                                                                                                                                                                  |
| Only the evidence service may invoke the model service.       | One invoker binding.                                                                                                                                                                                                                                                                                   | Cloud Run's IAM. [`test_spliceai2.py`](../../infra/tests/test_spliceai2.py) holds the binding to the one account, and [`test_grants.py`](../../infra/tests/test_grants.py) fails on a binding that is made outside the grants module.                                                                                                               |
| The container checks its caller and accepts no session.       | The ID token's signature and audience, the callers that the RPC declares, and a session resolver that fails for every token.                                                                                                                                                                           | The interceptor ([`interceptor.py`](../../themis/clients/auth/interceptor.py)) and the service's entry point ([`spliceai2_model`](../../themis/services/spliceai2_model/)). [`test_service_urls.py`](../../infra/tests/test_service_urls.py) and [`test_callers.py`](../../infra/tests/test_callers.py) hold the audience and the caller's account. |
| A process in the model's container reads reference data only. | One grant, read access to the resources bucket.                                                                                                                                                                                                                                                        | [`test_spliceai2.py`](../../infra/tests/test_spliceai2.py) holds the account to that one grant. What the bucket holds is a rule of the deployment ([`storage.py`](../../infra/themis_infra/storage.py)).                                                                                                                                            |
| The model service can call no service of Themis.              | No VPC attachment, and the address of no other service in its configuration.                                                                                                                                                                                                                           | [`test_spliceai2.py`](../../infra/tests/test_spliceai2.py).                                                                                                                                                                                                                                                                                         |
| The image holds the weights that Illumina publishes.          | The SHA-256 of each weight file, pinned in the reference manifest ([`reference.toml`](../../resources/reference.toml)).                                                                                                                                                                                | The deploy's step that fetches the weights compares each file with its pin and fails on a difference ([`deploy.yml`](../../.github/workflows/deploy.yml)).                                                                                                                                                                                          |
| Spend and GPU memory are bounded.                             | One instance, one request at a time, and a quota of one L4.                                                                                                                                                                                                                                            | [`test_spliceai2.py`](../../infra/tests/test_spliceai2.py) and [`test_cloud_run_scaling.py`](../../infra/tests/test_cloud_run_scaling.py). Cloud Run refuses an instance cap above the quota.                                                                                                                                                       |
| The model service's log entries are stored in Sydney.         | The project's `_Default` sink routes the entries that it takes into a log bucket in the environment's region. Admin Activity audit logs stay in Google's global bucket.                                                                                                                                | [`audit.py`](../../infra/themis_infra/audit.py), held by [`test_audit.py`](../../infra/tests/test_audit.py).                                                                                                                                                                                                                                        |
| Every page but the look-up page can connect to Themis alone.  | A policy for each request, with the outside sources filled in for one exact path.                                                                                                                                                                                                                      | [`csp.ts`](../../apps/web/src/lib/csp.ts) and [`proxy.ts`](../../apps/web/src/proxy.ts), with the tests beside each.                                                                                                                                                                                                                                |
| The wider policy does not follow a curator to another page.   | A policy belongs to its document, and every way into the page and out of it loads a new document.                                                                                                                                                                                                      | The browser, and [`lookups-navigation.test.ts`](../../apps/web/src/lookups-navigation.test.ts) for the workbench's own links.                                                                                                                                                                                                                       |
| The outside services receive no credential of Themis.         | A browser sends a cookie only to the host that it belongs to. The page's requests to the six services also omit credentials and the referrer, and follow no redirect. The genome browser library reads the track files with the browser's defaults, which send the deployment's address as the origin. | The browser, and for the six services the one function through which the page asks them ([`broad.ts`](../../apps/web/src/components/lookups/splice/broad.ts)).                                                                                                                                                                                      |

Some rows rest on less than a documented guarantee or a test that holds the whole of them:

- Google's documentation does not state that a request from one region's subnet is internal for a service in another
  region. Dev shows it, and a change on Google's side would show as a refused call.
- That the resources bucket holds reference data only is a rule of the deployment. No test reads the bucket's contents.
- The navigation test reads source and follows no value, so it holds the rule in part
  ([`splice-lookup.md`](splice-lookup.md#one-document-carries-the-wider-policy)).
- That the model service's log entries pass through Singapore before they are stored in Sydney is read from Google's
  description of the Log Router. Nothing here measures it.

### Where the rules land

Each boundary in the system applies the rules above through a concrete mechanism owned by its area design doc:

- **Web request authentication** ([`frontend-framework.md`](frontend-framework.md) §Auth) combines a default-deny proxy
  perimeter with a shared, request-scoped data-access interceptor that re-verifies the caller's IAP assertion on every
  RPC router method and asks the auth service again whether the caller is admitted
  ([`access-control.md`](access-control.md)). The `/healthz` endpoint (reached directly by Cloud Run's liveness probe
  rather than through the load balancer) is the sole allowlisted exemption. The path of the scheduled ping is not an
  exemption: it requires the same verified assertion and admits one service account, in place of the callers the ACL
  admits ([`infrastructure.md`](infrastructure.md#who-may-send-a-ping)).
- **Data-plane RPC authorization** ([`rpc-authorization.md`](rpc-authorization.md)) runs a server-wide gRPC interceptor
  (`AuthInterceptor`) that builds a verified authorization context per call (recording the calling service account, its
  `CallingAs` claim, the scoped Analysis session if present, and the approving user if present) and checks it against
  the `admits_caller` option declared on the protobuf method descriptor. Any RPC method that declares no admitted caller
  is denied at runtime (except to `CALLER_CLU`), leaving the gRPC health check as the only unauthenticated exemption.
  The `evidence`, `sheaf`, `sample_metadata`, session store and SpliceAI2 model data-plane servers are constructed
  through `AuthInterceptor` ([`interceptor.py`](../../themis/clients/auth/interceptor.py),
  [`__main__.py`](../../themis/services/evidence/__main__.py)), so admission on those services never depends on a
  handler remembering to check (the `hello` smoke-test service is the sole exception, checking its session in-handler
  via `require_session`).
- **Sandbox egress** ([`sandbox-worker.md`](sandbox-worker.md), [`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md)
  §Security) runs the untrusted guest process inside an empty network namespace, whose only interface is its own
  loopback. Its exits are local UNIX sockets into the trusted worker. One is the hatch, whose method allowlist is
  generated directly from protobuf annotations. Because a forwarded hatch RPC is the only way agent-supplied text can
  reach a third party, an RPC must satisfy the exfiltration channel criterion above before it may be exposed to the
  agent. The others carry git to the Analysis's own repository and the guest's reads of its session's files. A file read
  names a file that trusted code mapped for the session, so the worker's request to storage has a destination that no
  request of the guest can change, and it deposits nothing
  ([`family-data.md`](family-data.md#the-file-channel-is-a-read-by-name)).
- **The agent loop** ([`agent-harness.md`](agent-harness.md#where-the-loop-runs)) is confined in the way the agent's
  code is, as a defense of the class that is kept only where it is cheap
  ([Defended only where it is cheap](#defended-only-where-it-is-cheap)). The loop is the harness, a process built on a
  third-party library with a large dependency tree, and it runs in the sandbox job, whose account reads dataset storage
  and whose container has ordinary egress. Run as a plain child of the worker, a fault or a compromised dependency in it
  could read a dataset and send it anywhere. So the worker launches the harness in a sandbox of its own: an empty
  network namespace, no credential, and two exits that both end in the worker. One is a gRPC hatch with an allowlist of
  its own, on which the harness asks for tool calls and for its storage, and to which the worker adds the session token.
  The other is the model exit. The agent's guest can reach neither. The harness's telemetry leaves by the hatch as well,
  and the worker does not pass an export request on as it arrives, because the project that a span is written to is
  named inside the payload. The worker decodes each request and replaces the resource with its own before it sends it on
  ([`agent-harness.md`](agent-harness.md#telemetry)).
- **Model requests** ([`agent-harness.md`](agent-harness.md#the-model-exit)) leave through the model exit, which is the
  one path from the harness to the internet and the chokepoint for what reaches the model provider. It is a listener in
  the worker's own process on a port of the harness's sandbox. The exit is destination-fixed in the sense of the
  criterion above: it forwards one method on one path to one host, and it refuses every other request. A fixed host
  alone would still admit every account at that provider, so a request could be made under a key that is not ours. The
  exit therefore discards whatever credential a request arrives with and adds ours, and every request lands in our own
  workspace. It also refuses a request that asks for a beta feature outside an allowed list, which keeps out features
  that would hold a conversation at the provider, such as message threads
  ([`agent-harness.md`](agent-harness.md#model-access)). A fixed host is still not a fixed destination, because the body
  of a request can ask the provider to act elsewhere: a server tool such as web fetch, an MCP server, a file reference,
  or an image given as a URL, which the provider fetches. The exit therefore reads the body as a tree and forwards it
  only if every field, every tool and every content block in it is of a kind on an allowed list. No listed kind has the
  provider contact a host or read something that it stored, and [`agent-harness.md`](agent-harness.md#the-model-exit)
  gives the lists and the reason for each entry. Nothing of a request goes out as it arrived. The exit writes the
  outgoing headers itself, and it forwards the tree that it checked, written out again, so that the provider receives
  what the check read. The party that this check guards against is the harness, so it belongs to the same class as the
  harness's sandbox, and the exit bounds nothing else about a request.
- **The transcript** ([`session-store.md`](session-store.md#who-may-call)) has one service in front of it. The session
  store is the only service whose database login has rights on the transcript's tables, and the harness and the web tier
  reach a transcript through its typed operations and never with SQL. Had each of them a login of its own, each would
  hold the right to read every Analysis's transcript, and the check of which Analysis a caller may read would be written
  once per client. With one service, that check is the interceptor of [`rpc-authorization.md`](rpc-authorization.md),
  which scopes every call to the Analysis that the caller's verified session token resolves to. The account that runs
  migrations owns the tables, as it owns every table ([`migrations.md`](migrations.md)). The service stores a record as
  the text that a harness sent and applies none of the library's rules to it. A stored row is therefore untrusted input
  to the web tier, which replays it into the workbench, and the session store bounds what one read returns
  ([`session-store.md`](session-store.md#what-the-web-tier-reads)).
- **Service egress** relies on application-level host enforcement rather than a network control. A service's calls to
  public hosts leave by Cloud Run's own path to the internet and never enter the services VPC
  ([Calls to public hosts](#calls-to-public-hosts)), so no firewall of ours sees them. What an exposed RPC may dial is
  bounded by the evidence image's shared HTTP client, which admits only the upstream hosts recorded in
  [`destinations.py`](../../themis/services/evidence/upstreams/destinations.py). One exposed RPC also calls outside the
  region without calling a public host: `Splice.PredictSpliceAi2` calls the SpliceAI2 model service, a service of our
  own that is sent a variant and reads public reference data
  ([One service runs outside Australia](#one-service-runs-outside-australia)).
- **Agent capabilities** ([`tool-surface.md`](tool-surface.md)) are default-deny: the agent has the tools that the
  harness declares and no other. Every capability is measured against the exfiltration channel criterion above, and that
  includes the tools that would run at the model provider, such as web search and web fetch, of which the agent has
  neither.
- **Public ingress** passes through IAP or matches a named exception with compensating controls, enforced across all
  Pulumi resource declarations by [`infra/tests/test_public_ingress.py`](../../infra/tests/test_public_ingress.py).
- **Cross-Project data isolation** ([`workspace-model.md`](workspace-model.md), [`../PRODUCT.md`](../PRODUCT.md) §7)
  enforces default-deny sharing so that case-level content never crosses Project boundaries implicitly.

## Alternatives considered

- **Per-call-site security checks.** Having each route handler or tool invoke its own authentication or authorization
  helper is straightforward to write initially, but leaves the system unprotected by default. A forgotten check on a new
  endpoint looks identical to an intentional exemption during review.
- **Perimeter-only authentication.** Enforcing authentication solely in an edge proxy or middleware layer keeps resource
  handlers simple, but a single framework bypass (such as CVE-2025-29927) or matcher misconfiguration exposes the
  underlying handlers. We use perimeter gates as defense in depth while keeping the authoritative check at the resource.
- **Treating every outbound hop with untrusted text as an exfiltration channel.** A blanket ban avoids reasoning about
  upstream behavior, but flags every evidence lookup the product performs. A rule that triggers on every feature teaches
  reviewers to ignore the warning and obscures the real distinction between fixed-destination read queries and
  data-derived URLs.
- **Bounding free-text identifier length or character sets as a leak control.** Input validation (such as requiring
  digits in an accession number) is useful for rejecting malformed inputs early, and we keep it for that purpose.
  However, it fails as a confidentiality control because sensitive secrets fit inside short, syntactically valid
  strings.
- **A network-level egress allowlist in front of internal services.** A VPC egress proxy or firewall that restricts
  which external hosts internal services may dial would provide defense in depth if an adapter bypassed the shared HTTP
  client. It acts only on traffic inside the VPC, so the services would have to route all of their traffic into the VPC
  and leave through a Cloud NAT gateway, and Google documents start-up delays of 30 seconds or more for that combination
  ([Routing of a service's outbound calls](#routing-of-a-services-outbound-calls)). It also cannot replace the
  code-level criterion, because a request to an allowlisted host can still leak data if the adapter fails to
  percent-encode path segments or uses a depositing endpoint. The layer is worth weighing again, at that cost, once the
  set of upstream databases grows beyond a small list.
- **One private DNS zone for the region's `run.app` suffix, with a wildcard record.** The zone and its record are
  created once for each region that holds a service of ours, and a new internal service needs no registration, so the
  quiet failure of a service without a zone
  ([Routing of a service's outbound calls](#routing-of-a-services-outbound-calls)) cannot occur. It loses because the
  zone answers for every Cloud Run host of the region, ours or not, and a call to another project's service at its
  regional URL would enter the VPC without anyone having decided that. A wide zone also catches more names once Cloud
  DNS follows alias (CNAME) chains from public names into private zones, which it does from 5 January 2027: "If your
  private zones or response policies have overlapping domain names with public CNAME targets, queries might resolve to
  unintended internal IP addresses or return resolution errors"
  ([Cloud DNS release notes](https://docs.cloud.google.com/dns/docs/release-notes)). The zones per host are the better
  choice only while the Pulumi program can guarantee each service's zone. If a caller could come to hold the URL of an
  internal service that no zone answers, and no test could catch that, the wildcard's freedom from registration would
  outweigh its wider reach.
- **One private DNS zone for all of `run.app`.** This is the form on Google's Private Google Access page: an address
  record at the top of the zone and a wildcard alias that points to it. It needs no registration either, and it also
  answers the hashed URL of a service. It loses because it answers the `run.app` hosts of every other project too. A
  workload on the network that called a public Cloud Run service of another project would receive the private addresses
  for it, and the call would enter the VPC. No workload makes such a call now, so the cost would be paid by the first
  one that does, and nothing would point its author at a DNS zone.
- **One private DNS zone for `a.run.app`, with a record for each service.** This is the form of Google's walkthrough,
  which builds a call to an internal-only service from start to finish, and a single zone holds the records of all
  services. It loses because the zone is authoritative for all of `a.run.app`: every other host under that suffix would
  not resolve at all on the network. The zone also does not cover the URL that our callers dial, which lies under the
  region's suffix.
- A GPU virtual machine in Sydney for the SpliceAI2 model would keep the model in Australia, so no request would leave
  the country and no call would cross regions
  ([One service runs outside Australia](#one-service-runs-outside-australia)). Compute Engine's GPUs in
  `australia-southeast1` are the T4, the P4 and an H100 with limited capacity
  ([GPU regions and zones](https://docs.cloud.google.com/compute/docs/gpus/gpu-regions-zones)). The T4 has 16 GB of
  memory, and the model's peak in the trial was 15.2 GB, which leaves no margin. A virtual machine is also a host of our
  own to patch and to keep running, and it is billed around the clock, whereas the Cloud Run service scales to zero
  between requests. It lost for those reasons, and it is the option to weigh again if a request to the model ever had to
  carry more than a variant.
- **Cloud Run IAM alone on data-plane services with public ingress enabled.** Allowing callers to reach data-plane
  `run.app` URLs directly from the internet removes the load-balancer hop and the second token for maintainers, but
  allows any service-account ID token leaked from the web tier or sandbox to be replayed from anywhere on the internet.
- **Enabling IAP directly on the data-plane Cloud Run services.** Turning on Cloud Run's native IAP toggle (as we do on
  `themis-web`) avoids creating separate load-balancer operator backends. However, Cloud Run's native IAP gates all
  paths to the service, including internal `run.app` calls over the VPC, which would force `themis-web` and the sandbox
  worker to mint and pass IAP tokens on every internal RPC.
- **A bastion host or VPN for maintainer access.** Placing maintainers on a private network would let us remove public
  routes to the data plane altogether, but introduces stateful network infrastructure to patch and operate.
  Load-balancer operator backends behind IAP provide the same per-account identity gate using managed Google
  infrastructure.

## Open questions

- **How to make destination-fixedness structural across all adapters.** While the evidence service's shared HTTP client
  enforces which hosts may be dialed, nothing currently fails the build if a developer constructs a standalone HTTP
  client, and each adapter is still responsible for percent-encoding its own path segments. A lint rule forbidding raw
  HTTP client construction would close the first gap. For the second gap, we could either introduce a single URL builder
  interface that takes a constant base URL, path segment arguments, and query parameters (applying percent-encoding by
  construction so raw string interpolation is impossible to express), or add a static lint rule over URL construction.
  Whether the safety of a typed request builder outweighs the churn of migrating existing adapters remains undecided.

- **Whether a starting instance's first calls can stall on either path.** Google documents connection delays of a minute
  or more at instance start for calls over Direct VPC egress, and says nothing about whether the internet path is usable
  while the VPC interface is still coming up. A call to a public host also depends on the VPC then, because its name
  lookup goes to the VPC's DNS ([The first calls of a new instance](#the-first-calls-of-a-new-instance)). If either
  shows up in a deployment, a service would have to prove its outbound path before it reports itself started.
