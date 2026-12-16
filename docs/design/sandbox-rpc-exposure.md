# Design: sandbox RPC exposure

**Related:** [`sandbox-worker.md`](sandbox-worker.md) (the hatch the guest reaches services through, and the worker that
forwards for it), [`services.md`](services.md) (the service pattern whose RPCs are exposed),
[`security.md`](security.md) (the trust boundary and the exfiltration criterion for outbound calls),
[`rpc-authorization.md`](rpc-authorization.md) (server-side caller and session enforcement via `admits_caller` and
`AuthInterceptor`), [`proto.md`](proto.md) (the proto-first codegen pipeline this extends),
[`literature-evidence-layer.md`](literature-evidence-layer.md) (the first service called by both the agent and the web
tier), [`access-control.md`](access-control.md) (the data scope a session carries, and why it lists families).

## Overview

The sandboxed agent has no network access and holds no credentials. Its only way to reach Themis's internal gRPC
services is the hatch, a local Unix-socket proxy served by the trusted worker process outside the sandbox. The hatch
admits a fixed allowlist of RPCs and rejects everything else. This document decides how an RPC enters that allowlist,
what security properties an exposed RPC must uphold, and what a session token means when a call reaches a data-plane
service.

An RPC becomes callable from the sandbox when its protobuf declaration carries
`option (themis.rpc.admits_caller) = CALLER_AGENT`. From that single option, `regen` derives the hatch allowlist, a
pruned copy of the `.proto` sources for the model to read, the Python stubs compiled from those pruned sources, and the
service accessors the agent imports (while `AuthInterceptor` enforces caller admission server-side; see
[`rpc-authorization.md`](rpc-authorization.md)). What cannot be generated — the worker's per-service forwarder and the
agent's prompt instructions — is held to the allowlist by automated checks. Leaving `CALLER_AGENT` off `admits_caller`
leaves the RPC unreachable from the guest, so the surface is fail-closed by default. Marking an RPC for `CALLER_AGENT`
asserts that its implementation is written for a hostile caller: no single call or stream of calls can trigger unbounded
work, and every outbound request carrying caller-supplied text goes to a fixed destination as a query-only parameter.

Every call the worker forwards from the sandbox carries the session token of the running Analysis, whereas the web
tier's backend (the BFF) calls data-plane services directly on its own service identity. Data-plane services split
session handling between per-principal **admission** and handler **use**: at the interceptor, every `CALLER_AGENT` call
requires a resolving session for admission (whereas `CALLER_WEB` and `CALLER_CLU` do not), while only RPCs whose answer
or side effects depend on the session read the resolved context for Project scope, the session's ClinVar mask, or spend
attribution. Any RPC called by both the agent and the BFF answers both callers identically.

## Background

The agent's code runs inside the *guest*, an isolated container process with no credentials and no network interface but
its own loopback ([`sandbox-worker.md`](sandbox-worker.md#the-hatch-is-the-capability-boundary)). Its one exit to
Themis's services is the *hatch*, a Unix-socket gRPC server on the host run by the trusted *worker* process in
[`themis/services/sandbox_worker/`](../../themis/services/sandbox_worker/) that checks each incoming method path against
a generated allowlist and returns `PERMISSION_DENIED` otherwise. For allowlisted methods, the worker's per-service
*forwarder* relays admitted calls to internal services over an ID-token-authenticated channel with the session
credential attached as request metadata. Because the guest has no network, a tool that queries an external system is
exfiltration-safe only when its destination is fixed by code constants and agent-supplied text travels only as an
encoded parameter that selects a response without naming a host, a route, or content the upstream stores
([`security.md`](security.md#what-counts-as-an-exfiltration-channel)).

The worker serves a second hatch, for the harness that runs the agent loop
([`agent-harness.md`](agent-harness.md#the-harnesss-hatch)). That hatch has an allowlist of its own, and `regen` derives
nothing of it from `CALLER_AGENT`. It holds the harness's calls to the worker, among them the one that asks for a tool
call and the ones that reach its storage, and no launch of the agent's guest binds its socket. Marking an RPC for
`CALLER_AGENT` therefore never widens what the harness can call, and nothing on the harness's allowlist is callable from
the guest. Wherever this document says "the hatch" or "the allowlist", it means the agent's.

Two callers reach Themis's data-plane services, and they sit on opposite sides of the trust boundary:

```
  Sandboxed guest (untrusted model code)
        |
        |  1. gRPC call over Unix socket (/package.Service/Method)
        v
  Worker hatch (checks generated allowlist; injects session token + worker IAM identity)
        |
        |  2. Forwarded gRPC call
        v
  Data-plane service  <---  Direct gRPC call (BFF IAM identity; session token only when needed)
                                  |
                            Web tier BFF (trusted first-party service)
```

The first caller is the agent, reaching the service through the hatch; its code is written by the model and shaped by
untrusted content it has read (papers, database records, and case files), so the service must treat its requests as
potentially hostile. The second caller is the BFF, a trusted first-party service that calls data-plane services directly
using its own IAM identity to serve the browser. Reaching a service at all requires a Cloud Run IAM grant, which both
the worker's identity and the BFF's identity hold.

When an Analysis ([`GLOSSARY.md`](../../GLOSSARY.md)) is created, the auth service mints a session token that resolves
back to the Project and Analysis it belongs to through the servicer-side client in
[`themis/clients/auth/`](../../themis/clients/auth/). Only trusted processes ever hold a session token: the worker holds
the token for the single session it runs, and the BFF can derive the token for any Analysis it serves. The guest never
sees a token, so it cannot forge, replay, or choose one.

Inside the guest, the agent calls services through generated Python gRPC stubs. Standard `protoc` code generation emits
a stub for an entire `service` block and cannot emit a subset of a service's methods. Because `protoc` emits exactly
what its input `.proto` files declare, giving the guest a callable stub that is narrower than a full service requires
pruning the `.proto` source before `protoc` compiles it.

## Non-goals

- **Filtering responses by caller.** An RPC answers the agent and the BFF identically. If the agent requires a narrower
  view of data that a trusted caller reads in full, that view is exposed as a separate RPC. Putting per-caller filtering
  between the guest and the service would push policy into the worker's forwarder, which is pass-through boilerplate
  where domain policy does not belong.
- **Enforcing user-level paper licensing.** Whether a curator may open a licensed paper's full text depends on their
  institutional subscriptions, which are bound to the individual user rather than to the Project or the session
  ([`PRODUCT.md`](../PRODUCT.md) §7). Only the BFF knows the user, so enforcing institutional licensing belongs on the
  BFF's path to the literature service and is left to the literature layer's design.

## Design

### The rpc is the unit of exposure

The obvious way to expose a backend service to the sandbox is to mark its `.proto` file or `service` block as exposed
and copy the generated stub into the guest rootfs. That breaks as soon as one service has methods for both the agent and
the browser. The `Literature` service ([`literature.proto`](../../schema/proto/themis/rpc/literature.proto)) covers one
domain — papers, their renderings, and quoted citations — across eleven RPCs. Eight of those RPCs serve the agent
(searching indexes, ingesting papers, polling full-text readiness, reading markdown, and validating a quote), while
three serve only the browser's document pane: `DescribePaper` lists a paper's renderings and supplementary files,
`ResolveContent` returns the Cloud Storage URI of a rendering for the BFF to read, and `Locate` returns the bounding
offsets or PDF coordinates of a quote for the browser highlighter. Marking the whole file or service would expose all
eleven methods, offering the agent a storage URI it cannot follow and has no reason to see; avoiding that under a
file-level mark would force splitting one coherent service into two files solely by who calls it.

Exposure is therefore declared on each RPC using the `admits_caller` repeated method option defined in
[`sandbox_options.proto`](../../schema/proto/themis/rpc/sandbox_options.proto), which every service proto imports:

```proto
import "themis/rpc/sandbox_options.proto";

service Literature {
  // Whether a quote locates in the paper, for the agent to check while authoring.
  rpc Validate(ValidateRequest) returns (ValidateResponse) {
    option (themis.rpc.admits_caller) = CALLER_AGENT;
  }
  // The storage object a rendering lives in, for the BFF to serve. Not exposed to the guest:
  // nothing in the guest can follow a location.
  rpc ResolveContent(ResolveContentRequest) returns (ContentLocation) {
    option (themis.rpc.admits_caller) = CALLER_WEB;
  }
}
```

Putting the mark on the RPC matches where the security argument lives. An RPC's cost bounds and outbound destinations
belong to that method's implementation, so the change that adds `CALLER_AGENT` to `admits_caller` argues those
properties for that specific RPC.

Because the option is compiled into the protobuf descriptor set, `regen` ([`tools/schema/`](../../tools/schema/)) reads
it at build time. Omitting `CALLER_AGENT` leaves a method out of the agent's callable surface. From the RPCs that admit
`CALLER_AGENT`, `regen` derives four committed artifacts that CI holds fresh:

| Artifact            | What `regen` derives                                                                                                                                            |
| ------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Hatch allowlist     | The `/package.Service/Method` path of every marked RPC.                                                                                                         |
| Guest contract tree | A pruned copy of the `.proto` sources containing only marked RPCs, the message and enum types they reach, and the imports those types still need.               |
| Guest stubs         | `protoc`'s Python output compiled from the guest contract tree, so each service stub offers only the marked RPCs.                                               |
| Guest accessors     | One function per service with a marked RPC (imported in the guest as `themis.agent.services`), returning that service's stub bound to the shared hatch channel. |

Two pieces remain hand-written by design and are verified against the allowlist by tests rather than generated: the
worker's per-service forwarder (which provides the deliberate second edit described below), and the agent's prompt
instructions, whose every named RPC is checked against the allowlist so the model is never told about a method the hatch
will refuse.

#### Cutting the guest contract tree

Rather than generating stubs over the full contract and wrapping them in a filtered facade, `regen` first derives the
contract as the guest should see it and runs `protoc` over that pruned tree:

```
  schema/proto/*.proto (full contract: 11 Literature RPCs, all types, sandbox_options import)
        |
        |  regen cuts unmarked RPCs, unreachable types, and option marks using descriptor spans
        v
  guest_contract/proto/*.proto  --->  Copied to guest rootfs (read by the model for comments)
        |
        |  protoc compiles pruned sources (verified against full contract's declarations & comments)
        v
  guest_contract/python/*_pb2*.py ->  Copied to guest site-packages (imported by agent code)
```

`regen` makes its cuts in the `.proto` source text using the line and column spans that `protoc` records in the
descriptor's `SourceCodeInfo` — each declaration's span, its leading and trailing comments, and each option's span —
rather than parsing the protobuf grammar itself. Beyond deleting RPCs that do not admit `CALLER_AGENT`, unreachable
types, unused imports, and the `admits_caller` option lines, the only text transformation collapses an RPC body `{}`
that removing the option left empty; copies of upstream record schemas from third-party wheels stay intact. `regen` then
recompiles the cut sources with `protoc` and checks that every kept declaration and its attached comments match the full
contract, failing the build if a cut dropped a needed type or left an orphaned comment beside the wrong declaration.

The resulting guest contract tree gives the sandbox one consistent surface with two readers: the model reads the pruned
`.proto` files at a fixed path in the guest rootfs to see method and field comments, and the Python code the model
writes imports the stubs compiled from those exact files. Inside the sandbox, no trace of the `admits_caller` option or
`sandbox_options.proto` remains. Because unreachable types are removed, a file imported only for its messages ships only
the messages a kept RPC reaches, and no internal-only service stub ever enters the rootfs. Every message type that a
kept RPC *does* reach ships with all of its fields intact — cuts remove whole declarations, never fields inside a
message — so wire responses from the full server parse without change. The guest contract tree provides accurate
discoverability for the model, while the hatch allowlist remains the enforcement boundary: if guest code hand-crafts a
gRPC call to an unlisted method path, the hatch rejects it with `PERMISSION_DENIED`.

#### Keeping the option from becoming a rubber-stamp

Four rules ensure that marking an RPC is a deliberate security review rather than an accidental one-line schema edit:

- **Fail-closed default.** Omitting `CALLER_AGENT` from `admits_caller` leaves the RPC off the allowlist and out of the
  guest contract tree.
- **Two-edit ceremony across schema and service.** A schema-only edit cannot land an exposure: CI holds the hatch
  allowlist equal to the services that have forwarders and guest accessors, and the guest rootfs equal to the guest
  contract tree ([`themis/services/sandbox_worker/tests/`](../../themis/services/sandbox_worker/tests/)). On the
  backend, handler admission is governed by `CALLER_AGENT` in `admits_caller`
  ([`rpc-authorization.md`](rpc-authorization.md)), and the intended servicer counterpart is a co-signature mark on the
  hand-written handler method that implements the RPC's hardening, cross-checked against the proto descriptor in CI so
  the security assertion sits directly on the code that upholds it.
- **Visible allowlist diff.** Because the generated allowlist is committed to the repository, widening the sandbox's
  reach always appears in code review as an explicit diff of `/package.Service/Method` strings.
- **Marked failure text.** When an exposed RPC fails, the hatch forwarder passes the upstream error message to the guest
  only if the servicer explicitly marked the status as authored, and its text is held to what
  [`sandbox-worker.md`](sandbox-worker.md#the-hatch-is-the-capability-boundary) says it may carry; a servicer that
  aborts without the mark (or any unmarked channel, routing, or authentication diagnostic generated by gRPC or Cloud
  Run) leaves the agent a bare status code so internal infrastructure details never leak into the sandbox.

### Security: what an exposed rpc asserts

Because the untrusted agent invokes exposed RPCs using arguments shaped by unvetted external content — papers, database
records, and case files ([`PRODUCT.md`](../PRODUCT.md) §9) — every marked RPC must be written for a hostile caller.
Marking an RPC asserts that **nothing it does on the caller's behalf has unbounded cost, and every outbound request it
makes carrying caller-supplied text is destination-fixed and query-only.**

Bounding cost requires two controls, and a marked RPC must have both:

1. **Per-call cap.** The RPC implementation bounds the work a single call can start, such as a maximum batch size, a
   result-count ceiling, or a byte read limit.
1. **Cross-call pacing.** The deployment behind the RPC bounds what a stream of calls can accumulate, such as a queue's
   concurrency limit or an upstream client's rate limit.

Every change that marks an RPC must name both bounds. A per-call cap without pacing leaves a tight loop in the sandbox
free to hammer an upstream or enqueue unbounded work, while pacing without a per-call cap leaves the first oversized
request free to exhaust memory or upstream quota.

`Splice.PredictSpliceAi2` shows the two controls on an RPC whose cost is compute of our own and no upstream's quota.
Most of its answers are a read of a mirrored table. For a variant that the table lacks it calls a model on a GPU
instance, which is billed for as long as it is up
([`evidence-interfaces.md`](evidence-interfaces.md#the-bounds-of-an-agent-callable-method)). Its per-call cap is one
variant per request, with a maximum allele length, under the handler's deadline. Its pacing is the model service's limit
of one instance, which serves one request at a time, together with the evidence service's rule that each of its
instances lets one computed call through and makes the others wait. A loop in the sandbox can therefore keep one GPU
instance busy and cannot start a second. The agent can also read the mirrored table itself, as files that every session
is given ([`family-data.md`](family-data.md#reference-data-is-served-to-every-session)). Such a read is no RPC, and its
bounds are the file channel's.

The outbound destination clause governs the agent's one path to third-party networks. It sits on the RPC implementation
rather than on the hatch forwarder because the forwarder only sees gRPC messages and cannot inspect how the servicer
constructs an outbound HTTP request. Whether an outbound URL is built from constants in code or from data fetched during
the call is a property of the servicer's code. Any RPC that builds a URL from fetched data — reading a host out of a
database record, following a link from a search result, or chasing an HTTP redirect — fails the exfiltration criterion
in [`security.md`](security.md) and cannot admit `CALLER_AGENT`.

Two internal services fail these conditions outright and never admit `CALLER_AGENT`: `auth` and `sheaf` are
infrastructure services that are not written for a hostile caller.

### A session is context

Making a session check a blanket property of an RPC forces every caller of that RPC — including the web tier's BFF
(`CALLER_WEB`) and developer tooling (`CALLER_CLU`) — to mint and carry a session token even when reading a shared
corpus. Instead, data-plane services separate **admission** (which is per principal) from **use** (which depends on what
the RPC does):

- **Admission is per principal.** Each RPC declares its admitted principals in `.proto` via `admits_caller`
  ([`rpc-authorization.md`](rpc-authorization.md)). Because the sandbox-job service account has no self-calling
  principal, every `CALLER_AGENT` call requires a session token that resolves through the auth service (at
  `AuthInterceptor` on `evidence` and `sheaf`, and via `require_session` on the `Hello` smoke-test service) before the
  RPC runs. By contrast, `CALLER_WEB` and `CALLER_CLU` are admitted on their service-account identity without requiring
  a session for admission.
- **Use is per RPC.** Once a call is admitted, only RPCs whose answer or side effects depend on the session read the
  resolved session context, and they fail loudly if no session is present. An RPC's behaviour can depend on a session in
  three ways:
  - **Scope.** When reading Project-bound data — case genomes, patient phenotypes, or anything inside a Project's access
    boundary ([`PRODUCT.md`](../PRODUCT.md) §7) — an RPC that an agent can reach derives the Project scope from the
    resolved session token server-side, never from a Project identifier chosen by the caller, because that caller is
    model-written code. An RPC that admits the web tier and not the agent may take the Project from the request: the web
    tier names it after its own check that the signed-in person is a member of it, and no guest can call the RPC
    ([`project-families.md`](project-families.md) §"The web tier names the Project"). `GetAccess` and the three
    document-pane reads are the existing RPCs that the web tier calls with no session. The session's data scope then
    says which of that Project's families the call may read (§"The data scope").
  - **Mask.** When an RPC returns what ClinVar records about single variants, it hides the records at the positions of
    the session's ClinVar mask, described below.
  - **Attribution.** When starting paid work — such as a full-text PDF conversion or a fan-out to a metered upstream —
    the RPC records which Analysis initiated the work so spend can be attributed per Analysis.

Failing loudly when a required session is missing is load-bearing. An answer that should have been scoped to a Project,
masked, or attributed to an Analysis — and instead ran unscoped or unmasked — is a wrong answer that looks right
([`docs/style/general.md`](../style/general.md)). Accordingly, any RPC whose behaviour depends on session context aborts
a call that carries no session token with an error status rather than falling back to a default. The ClinVar mask is the
one use with a caller that has no session: an RPC that applies it answers the developer identity unmasked, because no
Analysis is behind that call (§"What a masked answer hides"). In `Literature`, the eight RPCs the agent calls admit
`CALLER_AGENT` (requiring a resolved session at the interceptor), while the three browser-only RPCs admit `CALLER_WEB`
without requiring a session.

#### The ClinVar mask

Some Analyses are run to see how the agent assesses a variant when ClinVar does not yet say what the variant is. Such an
evaluation session shows something only if the agent reaches its conclusion without reading the ClinVar record that
already holds one. Take a variant that ClinVar classifies as pathogenic. An agent asked to assess it looks the variant
up, finds the record and repeats it, and the run shows that the lookup works.

So a session can carry a **ClinVar mask**: a list of positions on the GRCh38 reference genome at which the evidence
services hide what ClinVar records. The mask is about ClinVar and about no other source. It applies wherever a Themis
evidence service returns ClinVar's content: in the ClinVar service's own answers, and in the answers of other services
that repeat ClinVar, as the normalisation and the VEP answers do. A service that is asked about a masked position
answers as it would if ClinVar held no record there. The mask restricts one Analysis, and every other Analysis reads the
same services in full.

The obvious thing to list is the record itself, by its accession. That hides one record and leaves its neighbours: the
same change submitted a second time under another accession, and the record of a different change at the same base,
which often says as much about the base as the hidden one did. A position covers all of them, and whoever writes the
list does not have to know which records exist. So the mask lists positions, and a listed position hides the listed
variant and every other allele that ClinVar records at it. It hides nothing further. A change at the next base stays
visible, also where it alters the same codon.

The mask has two lists. An entry in either is a chromosome, a start and an end, counted from 1 with both ends included,
on GRCh38. A small-variant entry is one allele as a VCF file writes it. Its start is the allele's position and its end
is the last base of its reference allele, so a substitution of one base is that base, and an insertion is the one base
before the inserted sequence. A deletion or an insertion inside repeated sequence can be written at several places, and
a VCF file writes it at the left-most one. A structural-variant entry is an interval of any length. Each list holds at
most 256 entries, and either may be empty. A mask can list more positions than the Analysis is about, so that an agent
that noticed one gap could not tell which entry mattered.

```
A tool that creates Analyses
  CreateAnalysis {
    project_id: "ds-a", inputs: …,
    clinvar_mask: { small_variants:      [chr2 5200–5200, chr2 5310–5312]
                    structural_variants: [chr2 90000–94999] }
  }
        │
        ▼
Web tier        checks the shape, stores the mask with the session record,
                replies "2 small-variant entries, 1 structural-variant entry"

  … later, on every evidence call of the run …

Guest ──hatch──▶ worker ──session token──▶ evidence service ──ResolveSession──▶ auth service
                                                             ◀── SessionContext { Project, Analysis,
                                                                  data scope, ClinVar mask }
                                           hides what the mask covers, then answers the guest
```

The mask is stated when the Analysis is created and never changes. It is a field of the web tier's create request
([`workbench.proto`](../../schema/proto/themis/workbench/models/workbench.proto)), beside the data scope and outside the
scenario's inputs. Whoever may create an Analysis in the Project may state one, and a request that states none gets the
empty mask. The create composer offers no field for it, because a curator has no use for one; a tool that creates
Analyses sends it. The web tier checks only the shape: the bound on each list, a chromosome name that the reference
genome has (`chr1` to `chr22`, `chrX`, `chrY`, `chrM`), and a start that is at least 1 and no greater than the end. It
looks nothing up. An entry that lies beyond the end of its chromosome hides nothing and fails nothing.

The web tier writes the mask once into the session record, and `ResolveSession` returns it in `SessionContext`
([`auth.proto`](../../schema/proto/themis/rpc/auth.proto)) with the Project and the Analysis. An evidence service
resolves the session on every call, so it gets the mask in the answer that admits the call. The mask is never an
argument of an rpc the agent calls, because an agent under evaluation has every incentive to shorten it. The worker does
not send it as a metadata header either: a value read from the auth service's session record is pinned and auditable,
and a header is whatever the sender sent.

The agent has no way to read the mask back. No rpc that admits the agent returns session context, and the auth service
admits no agent at all. The mask is no part of the Analysis's inputs, so it is absent from the kickoff, from the stored
inputs and from everything drawn from them. The worker forwards the session token and hands the guest nothing of what
the session resolves to. The reply to the create request goes to the creator, and it gives the number of entries in each
list and none of the entries.

No page of the web app shows the mask or that one exists, as no page shows the data scope. A person who opens a masked
Analysis therefore cannot tell from its page that a sentence such as "ClinVar holds no record of this variant" in the
working document was produced under a mask. Only whoever created the Analysis knows.

A session always states its mask, and the mask it states may be empty. An empty list and a missing list are the same
bytes on the wire, so a mask written straight into `SessionContext` could not be told from one that an older auth
service never sent. For the mask that confusion fails in the costly direction. During a rollback to a build without
masks, an Analysis created with two entries would run with none, and its agent would read the hidden records with no
error anywhere. So the mask is a message of its own, and `SessionContext` either carries it or does not. A session that
carries it with no entry has the empty mask. A session that does not carry it says nothing about the Analysis, and a
service that applies the mask refuses the call. A stored mask that the auth service cannot read fails `ResolveSession`
and is never answered as the empty mask.

A tool has to know that the Analysis it created has the data scope (§"The data scope") and the mask it asked for. It
sends the create request in binary, and a web tier built before the request had these fields skips them as unknown and
creates the Analysis without an error. The reply therefore states what the web tier stored: the data scope, and the size
of the mask. A reply that lacks either statement comes from a web tier that did not store it, and the tool refuses the
run.

#### What a masked answer hides

The session is read in one place and the mask is applied in two. The servicer of each affected rpc reads the mask from
the call's resolved session, through one module of the evidence package that also holds the overlap test. The servicers
of `Variant.Normalize` and `Vep.Annotate` apply the mask themselves, after the backend has answered. The ClinVar
service's backend is handed the mask and applies it to all three of its answers, the lookup by accession included, where
each record's placement is at hand. For the two answers that list ClinVar records, the servicer hands the mask to the
ClinVar backend with the request. A listed record's position is in the summary that the backend's adapter fetches and is
no part of the answer, so the backend is the last place where a record and its position are together. The backend drops
the hidden records before it builds the answer and its counts. The hiding therefore sits in two layers, the servicer and
the ClinVar backend, and a reader of either has to know of the other. Two places stay free of it. The worker's forwarder
is pass-through (§Non-goals). The upstream adapter takes the request alone: it returns each record with the position
ClinVar states for it and knows nothing of sessions or masks.

A call that carries no session is answered without a mask. Only the developer identity can reach these rpcs that way,
and it acts for no Analysis. Every call from the sandbox carries a session, because the interceptor admits no agent
without one.

Two intervals overlap when they lie on the same chromosome and share at least one base. A source that writes an
insertion between two bases is read as covering both of them.

ClinVar says of each record which kind of allele it holds, and the mask uses that statement. For an allele whose exact
sequence change is known, ClinVar gives the change in a normalised form, the canonical SPDI. Such an allele is a
**sequence allele** here. An allele without one is **structural**: a copy-number loss, or a deletion known only by the
exons it removes. No length threshold is involved. In the two summaries probed for this design (82 allele entries),
every allele with a canonical SPDI was shorter than 50 bases. Of the alleles without one that had a GRCh38 span, all but
one were 50 bases or longer.

- A small-variant entry hides sequence alleles and no structural record. A long deletion that spans a masked base is a
  record about a different event, and hiding every record that spans the base would thin the list noticeably: in one
  probed span, 16 of 48 records overlapped a single position, and 10 of those were 50 bases or longer.
- A structural-variant entry hides structural records and no sequence allele. Such an entry can cover thousands of
  bases, and emptying that stretch of every small record would remove unrelated evidence and leave a visible hole.
- A record that states no GRCh38 position stays. Only a stated position can be compared, and placing a GRCh37 record
  would take a conversion between assemblies that the services do not have.
- A record with several alleles, such as a haplotype, is hidden when any one of its alleles is.

The two directions of error are not equally costly. A mask that hides too much removes evidence the agent should have
had, which shows in the run and can be corrected in the list. A mask that hides too little reveals the record, and the
run cannot be repaired. The rules above still lean towards hiding less in three places (long records, unplaced records,
shifted placements), because each wider rule would hide unrelated records in every masked session. §"What the mask does
not cover" lists what that leaves open.

An answer about one allele is decided once, in the servicer, from the position that the answer itself states for the
allele. Then the ClinVar-derived parts of the whole answer are cleared. Deciding once avoids comparing the placements
inside the payloads, which several upstreams write shifted to the right. An answer that states no GRCh38 position for
its allele cannot be compared. Under a mask with a small-variant entry its ClinVar-derived parts are cleared all the
same, because leaving them would show a record whenever an upstream failed to place the allele.

| Answer                                      | Position it is decided from                                                                                                                                                                                                                             | When that overlaps a small-variant entry                                                                                                                                                                                                                                                                                                                                                                             |
| ------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Variant.Normalize`                         | The allele's GRCh38 identifier, which is in VCF form: its position to the last base of its reference allele.                                                                                                                                            | The ClinVar variations and ClinVar alleles of the registry's crosswalk are removed, from the typed fields and from the raw registry payload. The registry's title for the allele goes with them, because it follows ClinVar's name. The block of colocated variants is removed from the raw VEP payload. The answer reads as that of an allele ClinVar has not recorded, which is the ordinary case for a novel one. |
| `Vep.Annotate`                              | VEP's own start and end for the input. VEP gives no left-aligned form.                                                                                                                                                                                  | The block of colocated variants is removed. A VEP answer without that block is ordinary.                                                                                                                                                                                                                                                                                                                             |
| `ClinVar.DescribeVariant` with an accession | The start and stop that the record's archive states for each allele on GRCh38, which is how a list answer places the same record. For a structural allele, the widest GRCh38 interval the archive states, compared with the structural-variant entries. | The call fails with the status and the text it gives for an accession that ClinVar never issued. Nothing of the record is returned, and neither is the gene's pool, as for that failure.                                                                                                                                                                                                                             |

The block of colocated variants goes whole, although it also holds identifiers that are not ClinVar's. Removing chosen
keys from a third party's payload would miss the key that the upstream adds next year. The registry's dbSNP entry in the
`Variant.Normalize` answer stays at a masked position. An rs identifier is not ClinVar's, and a family's annotation
tables keep theirs, so an answer without one would disagree with the tables.

The functional-score lookup, `MaveDb.DescribeVariant`, states no position for its allele, so there is nothing to decide
from. Its upstream record repeats ClinVar's data in three places (the annotations, the mapping to a ClinVar variation,
and the calibration's control variants), and the service leaves all three out of every answer, with a mask or without
one. A ClinVar classification is read from the ClinVar service, where the mask applies.

An answer that lists records is filtered record by record, in the ClinVar backend. The gene's pool in
`ClinVar.DescribeVariant` and the records of `ClinVar.SearchCodingSpan` are such lists. For each record the adapter
returns the GRCh38 start and stop of each allele and whether the allele has a canonical SPDI, all from the summary it
already fetches. The backend drops a record when an allele of it overlaps an entry of its own kind. It lowers the two
counts of the answer, the number of records the search matched and the number fetched, by the number of records it
dropped. The list of records without a parsed coding span gives returned records only. The search term and the
provenance entries stay as they are, because the service sent the same requests.

Suppose a session with the mask of the figure above, and a gene's pool that the service fetched whole, ten records of
ten:

| Record, as ClinVar states it                                                        | Kind                  | Outcome                                                                                                                 |
| ----------------------------------------------------------------------------------- | --------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| A substitution at chr2:5200                                                         | sequence              | Dropped. It is at the base of the first entry, whatever it changes the base to.                                         |
| A substitution at chr2:5201                                                         | sequence              | Stays. The next base is not masked.                                                                                     |
| A deletion of chr2:5311–5312, the second entry's own allele                         | sequence              | Dropped. It shares two bases with the entry.                                                                            |
| An insertion between chr2:5312 and chr2:5313                                        | sequence              | Dropped. It counts as both bases, and 5312 is masked.                                                                   |
| A haplotype of a substitution at chr2:5200 and one at chr2:7000                     | sequence, two alleles | Dropped. One of its alleles is hidden.                                                                                  |
| A deletion of an exon, chr2:5100–5899, with no canonical SPDI                       | structural            | Stays. A small-variant entry hides no structural record.                                                                |
| A copy-number loss with the outer bounds chr2:88000–91000                           | structural            | Dropped. It overlaps the structural-variant entry.                                                                      |
| A substitution at chr2:90500                                                        | sequence              | Stays. A structural-variant entry hides no sequence allele.                                                             |
| A copy-number loss placed on GRCh37 only                                            | structural            | Stays. It states no GRCh38 position.                                                                                    |
| The same deletion under a second accession, written by its record at chr2:5315–5316 | sequence              | Stays. The bases repeat in pairs here, and this record writes the deletion two pairs to the right, where no entry lies. |

The answer holds five records and reports five matched and five fetched. An agent that asks for one of the five dropped
records by its accession gets the failure for an accession that was never issued. The lookup of a hidden record by its
accession fails where the lookup of an accession that was never issued fails: after the record's archive has been asked
for and before the gene's pool is. The two failures take the same upstream calls and carry the same text.

A pool that was cut off at its bound is filtered in the same way. The records beyond the bound were never fetched and
cannot be placed, so they stay in the matched count, and the pool comes back shorter than the bound it reached.

The fixture backend answers from seeded answers, and a seeded record states no position. Handed a non-empty mask for a
list answer, it fails the call. It could not tell which of its records to drop, and an unfiltered answer would pass for
a masked one. Handed the empty mask, it answers as seeded. The answers about one allele need nothing from it: the
servicer decides those from the seeded answer, as from a live one.

An rpc can be added without anyone asking whether it returns ClinVar's content. To make that visible, the mask's module
lists every rpc of the evidence image that admits the agent under one of two headings: it applies the mask, or it does
not. A test compares the two lists with the contracts and fails for an rpc that is on neither. The cost is one line for
each new rpc. The test checks that the question was answered and cannot check the answer, so each rpc that applies the
mask has behaviour tests of its own.

#### What the mask does not cover

The mask hides what ClinVar records at a listed position, on the direct routes to it. It is not a guarantee that the
agent learns nothing about the position, and these routes stay open.

- A deletion or an insertion inside repeated sequence has several equivalent placements, and an entry covers the
  left-most one. A list answer places a record by the start and stop its summary states, and `Vep.Annotate` decides from
  VEP's placement. Where either is written further right, the record or the colocated block stays visible. In the two
  genes probed, both on the minus strand, ClinVar's summaries wrote the left-most placement; how it writes one on a
  plus-strand gene is not known. Closing this would take the reference sequence, and nothing in the design reads it. No
  tolerance of a base or two is added: a repeat can shift an allele by any distance, and a fixed margin would hide the
  neighbouring bases of every entry.
- A structural record that spans a masked base stays, as does a sequence allele inside a structural-variant entry and
  every record without a GRCh38 position.
- A record that stays can mention a hidden one. A submitter's comment or a cross-reference can give the hidden record's
  accession, and the accession then leads to the "never issued" failure, which an attentive agent can read as a sign.
- Counts can show a gap to someone who holds an unmasked answer beside the masked one. A truncated pool that is shorter
  than its bound shows one without that. The gene-wide count of pathogenic ClinVar records in
  `Transcript.AssessExonRelevance` is not lowered.
- The literature is outside the mask. A search of Europe PMC, LitVar's list of papers for an rs identifier or a protein
  change, a paper's full text and its reference list all answer as they do for any Analysis, and a paper can report what
  ClinVar records.
- Sources about genes are outside it as well: the curation specifications, the gene–disease records, and the PanelApp
  Australia snapshot with its reviewers' comments. None of them is the record of one variant, and each can still discuss
  one in free text.
- The family's own files are served as storage holds them ([`family-data.md`](family-data.md) §"Files are served as they
  are, and masked data stays behind an rpc"). Columns of them that repeat ClinVar are emptied by whoever prepares the
  files.
- The model remembers what it was trained on. No service can hide a record the model already knows.
- An evidence source that Themis adds later hides nothing until its rpcs are listed as applying the mask. The test above
  makes the choice explicit; it does not make it for anyone.

#### The data scope

A session carries one more attribute that a service reads the way it reads the Project: the Analysis's data scope. The
scope states which of the Project's registry data the agent may read. It is a list of families, each named by the id the
site's sample registry assigns it, and the list may be empty. What the scope restricts, why it lists families and why no
scope stands for a whole Project is decided in [`access-control.md`](access-control.md) §"The data scope of an
Analysis". A benchmark needs it because its synthetic cases share background genomes within one dataset, so an agent
able to read a neighbouring case could compare the two and recover the planted variant.

The scope is handled the way the ClinVar mask is, and for the same reasons. The web tier writes it once into the session
record, when it creates the Analysis. It is never an argument of an rpc the agent calls, because an agent under
evaluation has every incentive to widen it, and a value read from the session record is pinned and auditable.
`ResolveSession` returns it in `SessionContext` beside the Project and the Analysis, so a service that reads
Project-bound data gets the scope in the same answer that gives it the Project. What the session pins is the list of
family ids. The service reads from the registry, on each call, which members and samples belong to those families, so
data registered for a family after the Analysis was created is within the scope.

A data scope counts as applied when it is stored with the Analysis's session. Storing it is enough, because every
data-plane service that hands an agent a Project's data resolves the session and confines its answer to the scope that
the session states. The reply to a create request therefore states the scope that was stored. A deployment whose web
tier cannot store a scope refuses a request that states one.

A family's id in a scope is path-safe: 1 to 64 characters of letters, digits, `_` and `-`. A family's files reach the
agent under a directory named by the family's id, so an id outside that grammar could never be served. The web tier
refuses it when the Analysis is created, as the client's error, where it would otherwise fail later in the database or
be refused as blank by a service.

The web tier stores the scope that a create request states, or the default of the request's scenario, in the session
record's column ([`access-control.md`](access-control.md) §"The data scope of an Analysis"). The column holds a list in
every row, which may be empty, and the auth service's answer states the list the column holds.

A session always states its scope, and the scope it states may be the empty list. A service has to tell an empty scope
from a missing one. "The scope is empty" is a property of the Analysis: its agent reads nothing from the registry, and
the service answers accordingly. "The session states no scope" is what an auth service built before scopes existed would
send, and it says nothing about the Analysis.

The obvious encoding puts the list of ids straight into `SessionContext`. A list written that way cannot be told from a
missing one, because an empty list and an absent list are the same bytes. A service would then read a missing scope as
the empty one. No family's data would leak that way, but the fault would be hidden. During a rollback to a build without
scopes, an Analysis created with the scope `[f-7]` would run with no family and no error, and its agent would report
that the case has no data. So the scope is a message of its own that holds the list, and `SessionContext` either carries
that message or does not. A session that carries it with no id states the empty scope, and a service serves it. A
session that does not carry it states no scope, and a service that applies the scope refuses the call. The ClinVar mask
is a message of its own for the same reason.

A stored record that the auth service cannot read gets the same treatment one step earlier. `ResolveSession` fails for a
session whose stored scope or mask is malformed, such as a record without a scope, a scope with a family id that is not
path-safe, or a mask with an entry whose start lies after its end. It never answers the empty list or the empty mask in
place of a value it could not read. A database that lacks the scope's or the mask's column is treated the same way: the
auth service's query lists both columns and has no fallback, so every resolve against such a database fails.

A session record that was written before the scope and the mask were stored has both as well. The migrations that add
the two columns ([`0021_session_scope.sql`](../../themis/migrate/migrations/0021_session_scope.sql) and
[`0022_session_clinvar_mask.sql`](../../themis/migrate/migrations/0022_session_clinvar_mask.sql)) give every existing
row the empty list and the empty mask. An Analysis created before them therefore resolves with the empty scope and the
empty mask, which is what its agent could read when it was created: nothing from the registry, and ClinVar with no
position hidden. Neither column has a default. A web tier built before the columns existed states neither, so the
database rejects its row, and a rollback of the web tier adds no record without a scope.

### Callers

The worker injects the session token into every call forwarded from the guest, and the guest has no other path out of
the sandbox. `AuthInterceptor` resolves that token on every `CALLER_AGENT` call for admission, and whether the handler
subsequently reads the resolved `SessionContext` depends on whether the RPC uses session context under the rule above;
the guest's code sees no difference either way.

The BFF presents a session token only when calling an RPC that uses session context, deriving the token for the Analysis
the work belongs to. When calling an RPC that takes no session context, the BFF presents only its own IAM service
identity. The browser's document-pane reads (`DescribePaper`, `ResolveContent`, and `Locate`) take no session context:
the literature corpus is shared across Projects, and reading an existing rendering starts no paid work. Consequently,
the browser-to-BFF API for those reads names no Analysis, and the BFF derives no session token for them.

Any RPC reachable by both callers answers both identically. An RPC that applies the ClinVar mask applies it to every
call that carries a session, whoever sends it, so a session's evidence is the same on every path. That rule lets each
domain service remain a single service: the difference between the agent and the BFF is which RPCs each caller invokes
and what credentials each carries, never how an RPC computes its answer. In the `Literature` service, the two callers'
RPC sets are disjoint: the eight RPCs the agent calls are admitted with a session, and the three RPCs the browser calls
take none. `Splice.PredictSpliceAi2` is an RPC that both call. The agent calls it with its session, which the RPC uses
for admission only, and the BFF calls it under its own identity for the curators' splice look-up page
([`splice-lookup.md`](splice-lookup.md)). The RPC takes no session context, so both get the same answer for a variant.

### The literature service as a worked instance

The `Literature` service ([`literature.proto`](../../schema/proto/themis/rpc/literature.proto)) illustrates how per-RPC
exposure, guest contract pruning, and session context fit together across one service's eleven RPCs:

| RPC group                  | Methods                                                                                                                     | `admits_caller` | In guest contract tree? | Session context used for     |
| -------------------------- | --------------------------------------------------------------------------------------------------------------------------- | --------------- | ----------------------- | ---------------------------- |
| Agent discovery and store  | `SearchEuropePmc`, `FetchPubmedArticles`, `SearchLitVar`, `ListLitVarEntities`, `PollFullTexts`, `ReadMarkdown`, `Validate` | `CALLER_AGENT`  | Yes                     | Admission only               |
| Agent ingestion            | `MaybeIngestPapers`                                                                                                         | `CALLER_AGENT`  | Yes                     | Attribution *(intended)*     |
| Browser document pane only | `DescribePaper`, `ResolveContent`, `Locate`                                                                                 | `CALLER_WEB`    | Cut (with their types)  | None (BFF IAM identity only) |

Each of the eight agent-callable RPCs carries `option (themis.rpc.admits_caller) = CALLER_AGENT`, and the change that
marks them states the per-call cap, cross-call pacing, and fixed outbound destination for each. Because `DescribePaper`,
`ResolveContent`, and `Locate` admit only `CALLER_WEB`, the guest's `.proto` catalog and generated stubs never list
them, and the message types used only by their replies — such as `PaperInfo`, `ContentLocation`, `LocateResponse`,
`TextOffsets`, and `PdfRegion` — are cut from the guest contract tree.

On the session side, `MaybeIngestPapers` starts paid full-text production and passes `AuthContext` into
`LiteratureBackend.view_for` as the seam to attribute conversion and ingestion spend to the Analysis that requested it
*(intended; recording and charging are not yet wired)*. None of the eight RPCs returns ClinVar's content, so none
applies the ClinVar mask (§"What the mask does not cover"). Meanwhile, the three document-pane reads made by the BFF
carry no session token at all.

## Alternatives considered

- **A file-level exposure option.** Marking whole `.proto` files guarantees that `protoc`'s generated stub matches the
  exposed surface without source pruning. It was rejected because callers cross-cut a single domain service: three of
  `Literature`'s eleven RPCs belong to the browser alone, so a file-level option would either expose storage URIs to the
  agent or force splitting one coherent service file by caller. Generating the pruned guest contract tree preserves
  exact stubs while keeping the service in one file.
- **A service-level exposure option.** Marking a `service` block is simpler than marking each method, but fails for the
  same reason as a file-level option whenever one service serves both the agent and the BFF.
- **A generated facade wrapping `protoc`'s full-service stub.** Generating a wrapper class that exposes only the marked
  methods avoids pruning `.proto` files before running `protoc`. It was rejected because it introduces a second client
  abstraction to explain to the model, strips the RPC docstrings from the callable methods, and still ships all
  unexposed message types, comments, and `sandbox_options.proto` imports inside the guest rootfs beneath the wrapper.
  Cutting the contract before `protoc` runs gives the model one artifact that matches its callable surface at every
  layer.
- **Pruning the compiled `FileDescriptorProto` and feeding it back to `protoc`.** Filtering the descriptor tree in
  memory avoids slicing source text. It was rejected because `SourceCodeInfo` addresses comments by numeric path index
  into the descriptor's repeated fields; dropping an RPC or message shifts indices and attaches the dropped
  declaration's comments onto its neighbour unless every path index is remapped, and a binary descriptor still cannot
  directly produce the `.proto` text files the model reads. The same `SourceCodeInfo` spans that a descriptor remap
  would need are enough to cut the `.proto` text directly.
- **A session gate as a property of the RPC rather than of the caller principal.** Requiring a session token on every
  call to an RPC regardless of which principal invokes it is uniform across callers. It was rejected because session
  requirements belong to the session-bound principals (`CALLER_AGENT` and `CALLER_SANDBOX_WORKER`, whose service account
  has no self-calling principal; see [`rpc-authorization.md`](rpc-authorization.md)): making the session gate a property
  of the RPC itself would force `CALLER_WEB` and `CALLER_CLU` to mint and carry a session token on every agent-callable
  or shared method even when reading a shared corpus.
- **No session tokens at the data plane at all.** Relying solely on Cloud Run IAM and the hatch allowlist eliminates
  session resolution in data-plane services. It was rejected because Project scoping, the ClinVar mask, and spend
  attribution all require knowing which Analysis a call belongs to, and resolving the session where the answer depends
  on it admits those cases without imposing a blanket check.
- **Injecting the ClinVar mask as request metadata from the worker.** Having the worker send the mask in a header on
  forwarded calls avoids looking it up through the auth service. It was rejected because request metadata is an
  unverified claim from the sender, whereas an attribute on the auth service's session record is immutable and
  auditable, and because the worker would then hold and forward a list that it has no other use for.
- **A date instead of positions.** A session could carry a date, and every evidence source could answer as of it. One
  value would then cover every source, the literature included, and it would need no list from whoever creates the
  Analysis. It was rejected because no upstream answers as of a date. ClinVar's search and its summaries describe a
  record as it stands today, so each source would need a rule for what "existed on that day" means, the annotation tools
  would have to be pinned to old releases, and every mirrored source would need its history kept. A list of positions
  asks one question of a ClinVar record, where it lies, and the records already state that.
- **Declaring exposure with `.proto` comments or magic tags instead of a method option.** Magic comments require no
  `sandbox_options.proto` import. They were rejected because comments are stripped from the compiled descriptor,
  invisible to `buf lint` and `buf breaking`, require source scraping, and cannot express a fail-closed default — a
  missing comment is indistinguishable from a forgotten one.
- **A generic byte-forwarding proxy in the hatch.** A single generic handler could route every allowlisted method path
  without hand-written per-service forwarder classes. It was rejected because `postern`'s hatch API supports only
  concrete servicer registration, and even with an upstream API change a generic proxy would still need descriptor
  lookup for unary versus streaming cardinality plus custom method-to-channel routing. Subclassing the generated
  servicer base per service uses the existing API and inherits static typing and streaming support.
- **A hand-authored allowlist verified against the proto in CI.** Maintaining the allowlist by hand makes every newly
  exposed RPC an explicit code edit. It was rejected because deriving the allowlist from the proto is correct by
  construction, while the committed allowlist diff and the servicer co-signature decorator provide the same deliberate
  review friction.
- **Using the worker's runtime forwarder registry as the single source of truth.** Deriving the allowlist from the
  forwarders registered in Python avoids a custom proto option. It was rejected because the guest rootfs is built at
  image build time before any worker process exists and cannot import the worker's runtime modules, whereas the `.proto`
  contract is readable statically at build time.
- **Explicitly marking every guest-visible `.proto` file, including message-only files.** Requiring an option on every
  shipped file avoids computing a transitive type closure. It was rejected because the set of messages a marked RPC
  needs is already determined by its request and response types, so marking message files by hand is redundant and can
  fail by omitting a transitive dependency.
- **Enforcing the guest shipping closure as a `buf lint` rule.** Running the check inside `buf lint` keeps all schema
  checks in one tool. It was rejected because built-in `buf` rules cannot express a cross-file reachability closure, and
  a custom lint plugin would require building and pinning a separate binary, whereas `regen` already walks the compiled
  descriptor set and is gated by CI freshness checks.

## Open questions

- **User entitlement on the browser leg.** How the BFF and the literature service check a curator's institutional
  licensing before opening a subscription paper in the browser is outside this document's scope and remains to be
  designed in the literature layer.
- **Servicer co-signature mark wiring.** Which module defines the `CALLER_AGENT` co-signature mark placed on
  hand-written servicer methods, and how the CI check imports the servicer implementations to cross-check them against
  the proto descriptors, remains undecided.
