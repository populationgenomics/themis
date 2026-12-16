# Design: frontend framework and web tier

**Related:** [`infrastructure.md`](infrastructure.md) (IAP, Cloud Run, and the environments),
[`deployment.md`](deployment.md) (secrets and confidential configuration), [`access-control.md`](access-control.md) (who
may reach the app, and what they may see), [`workspace-model.md`](workspace-model.md) (Project, Analysis, working
document, and Report entities), [`agent-runtime.md`](agent-runtime.md) (the coordinator, its sub-agents and the trace
writers), [`session-store.md`](session-store.md) (session storage and the service the web tier reads it through),
[`conversation-view.md`](conversation-view.md) (conversation thread rendering and curator turns),
[`workbench-navigation.md`](workbench-navigation.md) (routes and server-component page reads), [`proto.md`](proto.md)
(Connect RPC serialization and boundary validation), [`security.md`](security.md) (default-on request authentication).

## Overview

Themis serves a web application for variant curators on Cloud Run behind Identity-Aware Proxy (IAP). Its core surface is
small — a live conversation thread showing the coordinator and its sub-agents working, paired with a report and result
viewer — but it must grow into the full co-scientist workbench ([`PRODUCT.md`](../PRODUCT.md) §7) without a framework
rewrite. That workbench adds an editable working document, an interactive trace tree drilled in place, and margin
comments anchored to text spans and ACMG evidence cells.

Because the genomics tool tier is written in Python, the obvious choice is a Python web stack or a thin Python
backend-for-frontend (BFF). A Python full-stack framework breaks down once the UI takes on high-frequency client state;
a thin Python BFF keeps the backend in Python only by adding a cross-language boundary on the hot browser-to-BFF seam,
even though the BFF is domain-logic-light because the genomics logic lives in the tool tier and writes its outputs to
the store there. We instead place the language boundary at the agent's data plane and build the entire web tier — both
the browser UI and the BFF in [`apps/web/`](../../apps/web) — as a single full-stack TypeScript Next.js service.

The web tier runs as a stateless request/response Cloud Run service with no standing background worker and no held
streaming connections. To observe a live agent run, the browser polls the BFF every 2 to 3 seconds through the
[`Workbench`](../../schema/proto/themis/workbench/rpc/workbench.proto) Connect service. Each poll carries the browser's
cursor, and the BFF reads what the agent loop has stored since then and projects it for display. The durable record of a
run is written to Cloud SQL outside the web tier, as the run proceeds: the agent loop commits the transcript, and
internal services write structured records.

## Background

When a curator opens an Analysis in the workbench, three runtime tiers participate in the session:

1. **The sandbox job** runs the agent loop, in a program called the harness ([`agent-harness.md`](agent-harness.md)).
   The harness commits every step of the loop to the Analysis's session storage in Cloud SQL, through the session store
   service ([`session-store.md`](session-store.md)). That storage is the canonical transcript.
1. **The agent-facing tool tier** runs Python services that mediate access to genomics data stores and execute code
   inside the self-hosted sandbox ([`agent-runtime.md`](agent-runtime.md),
   [`infrastructure.md`](infrastructure.md#the-agent-runtime-and-the-sandbox-boundary)). Only the sandbox reaches these
   Python services; the browser never calls them directly.
1. **The web tier** ([`apps/web/`](../../apps/web)) serves the curator UI and its BFF behind Google Cloud IAP. The BFF
   verifies the curator's IAP assertion, asks the auth service which Projects the curator may reach, reads and writes
   stored entities, reads the conversation from the session store, and stores the curator's messages there as inbound
   messages for the agent loop to pick up.

```
                        IAP JWT cookie / assertion
  Curator Browser  ────────────────────────────────────►  Web Tier (Next.js BFF, Cloud Run)
                   ◄────────────────────────────────────    - verifies IAP at perimeter + data seam
                     HTML (Server Components) +             - serves Workbench Connect RPCs (POST)
                     Workbench Connect RPCs                 - no held connections, no model credential
                                                            │                  │
                                     reads/writes           │                  │ reads the transcript,
                                     typed rows             ▼                  ▼ appends inbound messages
                                                       Cloud SQL  ◄────  Session store service
                                                            ▲                  ▲
                                     record_claim /         │                  │ commits each step
                                     gap / verdict          │                  │ of the agent loop
                                     during run             │                  │ during the run
                                                Internal Python Services   Sandbox job
```

## Non-goals

- **Visual design polish, copywriting, and mobile layouts.** The workbench targets a desktop curator workflow.
- **Working-document editor internals and span-anchor rebasing across document edits.** Those mechanics belong to the
  working-document and trace-schema designs.
- **Infrastructure, runtime, and trace schemas owned by sibling docs.** IAP provisioning lives in
  [`infrastructure.md`](infrastructure.md#topology), coordinator execution lives in
  [`agent-runtime.md`](agent-runtime.md), and conversation turn rendering lives in
  [`conversation-view.md`](conversation-view.md).

## Design

### Language boundary and component primitives

Because the genomics data services are written in Python, a natural starting point is to build the web app in a Python
full-stack framework (such as FastHTML, Reflex, NiceGUI, or HTMX) so the whole repository shares one language. That
works while the UI only renders static markdown with display-only links. It breaks as soon as the UI grows into the
co-scientist workbench: an editable working document, margin comments anchored to character spans, and a virtualized
live-appending trace tree require high-frequency client state and React-first libraries (ProseMirror or Lexical,
TanStack Virtual, and custom annotation layers). Wrapping those libraries inside a Python UI framework forces the team
to maintain hand-rolled JavaScript bridges, turning the growth into the workbench into a rewrite.

We place the language boundary at the agent's data plane rather than at the browser. Python stays confined to the
internal agent-facing services, whose implementation language is invisible to the web app. The web tier in
[`apps/web/`](../../apps/web) uses Next.js in full-stack TypeScript for both the React UI and the BFF. Because the BFF
contains no genomics domain logic — it only authorizes requests, reads and writes typed database rows, and projects the
transcript — nothing pulls it toward Python, and keeping the browser-to-BFF seam in one language speeds up iteration
during curator dog-fooding.

For UI primitives, the web tier uses `shadcn/ui` ([`apps/web/src/components/ui/`](../../apps/web/src/components/ui),
Radix primitives styled with Tailwind and copied into the repository so we own the component source) rather than a
pre-packaged widget suite like Mantine or Chakra. Curator-facing surfaces such as the evidence hierarchy and trace tree
are custom assemblies built on top of focus, dialog, and popover primitives; copying the primitive wrappers into the
codebase costs a small amount of maintenance in exchange for direct control over markup and styling.

### Single request/response service

A web application that observes long-running agent sessions and records session telemetry typically deploys a web server
alongside a background worker process or a streaming relay. Operating a second always-on service adds deployment
coordination and idle compute cost.

Instead, the web tier deploys as a single Cloud Run service built with Next.js `standalone` output
([`apps/web/next.config.ts`](../../apps/web/next.config.ts)) configured to scale to zero, with no standing background
worker. Between visits, a scheduled ping keeps an instance in memory most of the time
([`infrastructure.md`](infrastructure.md#a-ping-keeps-the-web-app-and-the-auth-service-in-memory)). When Cloud Run has
stopped the instance anyway, the first curator request waits for a cold start — about 5 to 7 seconds end to end on the
development deployment in October 2026 — and once a curator opens an active session, periodic browser polling keeps the
Cloud Run instance warm for the duration of their work. The cold start stays that short only while the startup probe
checks every second and the server loads its cloud SDKs once per process rather than once per route.

### Session observation

When an agent run takes minutes or hours, the standard way to show live progress is to hold an HTTP streaming (SSE) or
WebSocket connection open between the browser, the BFF, and the agent runtime. Held connections complicate Cloud Run
scaling, require connection-lifecycle recovery across proxy timeouts, and couple the web tier to the duration of the
agent run.

The web tier has nothing to hold a connection to. The agent loop runs in the sandbox job and commits every step to
session storage before it acts on it ([`session-store.md`](session-store.md)). The library that runs the loop notifies
only its own process of those commits, so a second process learns what happened by reading storage. Everything the web
tier does for a run is therefore an ordinary request and response:

- **Kickoff:** `CreateAnalysis` mints the Analysis's session id, writes the Analysis's rows and stores the rendered
  kickoff as the Analysis's first inbound message, through the session store. The session store enqueues the wake-up
  that starts a worker ([`session-store.md`](session-store.md#waking-a-worker)). The BFF does not wait for the worker.
- **Live conversation thread:** While an Analysis page is open, the browser polls the BFF every 2 to 3 seconds via the
  `Poll` RPC, sending the cursor of the last transcript entry it holds. The BFF checks the caller that IAP asserted
  against Project membership, reads the entries after the cursor and the run's live state through the session store,
  projects them into the workbench display model, and returns them. Transcript entries are immutable, so the browser
  appends what it receives, and the size of a poll does not grow with the length of the run. The BFF is the
  authorization and projection boundary: the browser never contacts the session store, and no poll depends on what an
  earlier poll left in the BFF.
- **Steering and interruption:** When a curator interjects during a run, the browser calls `Steer`, which stores the
  curator's message as an inbound message for the agent loop, while `Poll` remains the single authority on the
  conversation state ([`conversation-view.md`](conversation-view.md)). Calling `Interrupt` stores an interrupt the same
  way, and the harness aborts the root conversation and every running sub-agent when it reads it.

The web tier holds no client for Anthropic and no model credential. Model requests leave from the sandbox job alone
([`agent-harness.md`](agent-harness.md#model-access)), and the conversation is read from our own database.

Session storage is written in the library's formats, and one of them needs code to read: a document such as the run's
live state is stored as a base value plus deltas. The BFF turns it into a value with the TypeScript storage package it
shares with the harness ([`session-store.md`](session-store.md#the-storage-package)), so those rules exist once. This is
a second place where a single language across the web tier and its neighbour pays off.

The deltas are also the one thing that an instance of the web tier keeps between two polls. During a long tool call the
live state's newest base can be half an hour old with a delta for every second since, and a BFF that held nothing would
fetch and replay that whole chain on every poll. So each instance keeps, in memory, the documents it has replayed, and
its next read asks the session store only for the revisions after them
([`session-store.md`](session-store.md#a-document-is-read-from-what-the-reader-holds)). What an instance keeps is a
cache and no state of the service. It holds the sessions that were read most recently, up to a fixed number, and drops
the one read longest ago ([`session-store.ts`](../../apps/web/src/server/adapters/live/session-store.ts)). A poll that
reaches an instance which holds nothing of the session, because the instance is new, the session was dropped or the last
poll went to another instance, reads each document from its newest base and gets the same answer in a larger reply. The
service therefore still scales to zero and needs no session affinity. No entry of the transcript is kept, since the
browser's cursor already makes those reads small.

Polling every 2 to 3 seconds trades sub-second token streaming for a completely stateless request/response web tier. A
poll carries the answer as far as the model has streamed it and the output of the tools that are running, so a curator
sees both grow in steps of a few seconds. That fits the progressive-disclosure workflow ([`PRODUCT.md`](../PRODUCT.md)
§7).

### Durable trace

A trace of a run has to outlive the run and has to be ours to query. Three requirements follow:

1. **Retention independence:** Curation traces must remain reproducible for as long as the Analysis exists, whatever any
   provider's API retains.
1. **Cross-session SQL analytics:** Cross-case gap or verdict queries require aggregation across Analyses. The spend
   dashboard does not, because it reads metrics ([`cost-monitoring.md`](cost-monitoring.md)).
1. **Entity joins:** Trace items must join directly against our own Cloud SQL tables, linking claims to tool calls,
   database versions, comment anchors, and deep links.

Two writers record the trace in Cloud SQL while the run proceeds, and the web tier is in neither path:

- **Internal services during the run:** As the agent invokes `record_claim`, `record_gap`, and `record_verdict`, the
  internal Python services write claims, gaps, verdicts, and tool-call provenance directly to Cloud SQL
  ([`agent-runtime.md`](agent-runtime.md)).
- **The agent loop itself:** Everything else a trace needs is in the transcript that the harness commits to session
  storage: each model response with its token and cache usage and the model that answered, the thinking blocks, each
  tool call with its result, and one conversation per sub-agent. It is stored when it happens, and it is kept until the
  Analysis is erased ([`data-retention.md`](data-retention.md)).

The transcript satisfies the first requirement as it stands. For the other two it is in the right database but in the
wrong shape: session storage keeps each record as a JSON payload, and only the session store service can read its
tables. Which component turns those records into rows that a query across Analyses or a join can use is an open question
below.

In the UI, the trace renders as a virtualized, live-appending tree and timeline (coordinator → sub-agents → tool calls →
emitted claims and gaps), with claims and verdicts cross-linked to the working document and ACMG grid cells.
[`trace-dag`](https://github.com/populationgenomics/trace-dag) — the React and SVG layered-DAG viewer extracted from
`pubmedifier` — is a candidate renderer, with the final viewer choice deferred to `trace-schema.md`.

### Auth

[`access-control.md`](access-control.md) decides the access model. Google Cloud IAP fronts the Cloud Run service
([`infrastructure.md`](infrastructure.md#topology)) and authenticates the caller, admitting any signed-in Google
account. The auth service then decides what that caller may reach, from the deployment's ACL. Every request IAP forwards
carries its signed assertion of the caller's email, whether the caller is a person signed in through a browser or a
programmatic caller with a token signed by a service account.

Relying on perimeter network configuration alone would leave the application vulnerable if a route were misconfigured or
called without a verified identity. Following the repository's single-chokepoint rule ([`security.md`](security.md)),
the web tier verifies IAP's signed `X-Goog-IAP-JWT-Assertion` header, and asks the auth service's `GetAccess` whether
the caller is admitted, on every request at two layers:

1. **Request perimeter ([`apps/web/src/proxy.ts`](../../apps/web/src/proxy.ts)):** A default-deny proxy intercepts every
   incoming request, verifies the IAP JWT and checks that the auth service admits the caller before routing. If
   verification fails, the proxy returns a Connect-formatted `unauthenticated` JSON body with HTTP 401 so generated
   Connect clients parse a structured error code rather than failing on an empty response body.
1. **Data seam ([`apps/web/src/server/context.ts`](../../apps/web/src/server/context.ts) and
   [`authorized-backend.ts`](../../apps/web/src/server/authorized-backend.ts)):** Server components and RPC handlers
   obtain their [`AuthorizedBackend`](../../apps/web/src/server/authorized-backend.ts) handle through
   `userContext(headers)`, a shared request-scoped accessor that re-verifies the request assertion, asks `GetAccess`
   again, and scopes analysis-plane access to the Projects in that answer. The two layers do not share an answer,
   because the data seam's check exists to hold when the perimeter has been bypassed. Literature reads go through
   `literatureContext` in the same module, which checks admission only (not Project-scoped) because a paper is a
   shared-corpus resource.

The proxy allowlists only the container liveness probe route (`/api/healthz` in
[`apps/web/src/app/api/healthz/`](../../apps/web/src/app/api/healthz)). Cloud Run's startup probe connects directly to
the container, bypassing the load balancer and IAP, so it carries no JWT assertion. Allowlisting `/api/healthz` in the
proxy does not expose it to the internet: Cloud Run ingress is locked to the load balancer, and only the IAP service
agent holds `roles/run.invoker`. The web tier has no unauthenticated public surface.

One route is admitted by a fixed identity where every other route asks `GetAccess`. Cloud Scheduler sends a ping to
`/api/ping` every five minutes, and the route relays it to the auth service as a gRPC health check
([`infrastructure.md`](infrastructure.md#the-path-of-a-ping)). Both layers verify the IAP assertion on that route as on
any other, and each requires that it names the ping's service account. Nobody else is admitted to it, a person on the
ACL included.

Once authenticated, the verified email from the IAP JWT identifies the curator for comment attribution and audit logs.
Project membership and the roles a curator holds on each Project come from the auth service's answer, and the BFF
enforces them. Because the browser automatically sends IAP's session cookie on same-origin requests, both page
navigations and Connect RPC calls carry the curator's identity.

### Data fetching

To move typed state between the browser and the BFF, the web tier uses the
[`Workbench`](../../schema/proto/themis/workbench/rpc/workbench.proto) Connect service generated by
`@bufbuild/protoc-gen-es` ([`proto.md`](proto.md)), paired with TanStack Query on the client
([`apps/web/src/lib/rpc.ts`](../../apps/web/src/lib/rpc.ts) and
[`apps/web/src/lib/queries.ts`](../../apps/web/src/lib/queries.ts)):

- **Client-fetched state and liveness:** Every client-fetched read and mutation — including live session polling and
  steering, literature lookups, and working-document workspace reads and publishes
  ([`workbench-workspace.md`](workbench-workspace.md)) — goes through the single
  [`Workbench`](../../schema/proto/themis/workbench/rpc/workbench.proto) Connect service via generated clients wrapped
  in TanStack Query hooks ([`apps/web/src/lib/`](../../apps/web/src/lib)). Every method on the `Workbench` surface —
  including read-only `Poll` ticks — uses HTTP `POST` ([`proto.md`](proto.md)). React hooks call the generated Connect
  client; application code never calls raw `fetch`.
- **Page-lifetime state:** State that is fixed for the lifetime of a page is read directly by the page's React Server
  Component from the authorized backend (`userContext(headers)`) before rendering
  ([`workbench-navigation.md`](workbench-navigation.md)). If a curator requests an entity ID that does not exist or
  belongs to a Project they cannot access, the server component returns an HTTP 404 before any client shell renders.
- **Single RPC mount:** One App Router catch-all route under `/api/rpc/` serves the entire `Workbench` service through a
  thin Fetch API adapter in [`apps/web/src/server/rpc/`](../../apps/web/src/server/rpc) around `@connectrpc/connect`'s
  universal handler.

#### Error masking and validation layering

If an RPC handler throws an unhandled database error or a downstream internal service returns a diagnostic message,
letting Connect serialize that error directly to the browser leaks internal table names, stack traces, or service
topology. Conversely, if a single blanket catch masks every error as `internal`, a client that sends a malformed request
loses the field-level `protovalidate` violations explaining what was wrong with its own input.

The RPC pipeline in [`apps/web/src/server/rpc/`](../../apps/web/src/server/rpc) solves this by layering `protovalidate`
outside the error-masking interceptor and wrapping the outer HTTP mount a second time:

```
  Incoming POST /api/rpc/themis.workbench.rpc.Workbench/<Method>
    │
    ▼
  ┌─ Outer mount mask (maskInternal in handler.ts) ───────────────────────────┐
  │  Connect interceptors wrap only the method call, so wire-level failures   │
  │  (request decoding, reply serialization, timeout header parsing) settle   │
  │  outside the chain. Inspects outgoing 500 responses (non-500 client wire  │
  │  errors pass through with their Connect status), lets data_loss pass,     │
  │  logs any other unmasked 500 server-side, and rewrites the body to        │
  │  {"code":"internal","message":"internal server error"}                    │
  │                                                                           │
  │  ┌─ 1. Request validation interceptor (@connectrpc/validate) ──────────┐  │
  │  │  Validates caller's request message against proto rules.            │  │
  │  │  Invalid caller input ──► returns invalid_argument + field details  │  │
  │  │                                                                     │  │
  │  │  ┌─ 2. Error-masking interceptor ────────────────────────────────┐  │  │
  │  │  │  Maps domain errors to Connect codes (e.g. not_found with     │  │  │
  │  │  │  generic message that never names the resource).              │  │  │
  │  │  │  Everything else — including an InvalidArgument returned by   │  │  │
  │  │  │  a downstream service the BFF called — is logged server-side  │  │  │
  │  │  │  and masked to internal.                                      │  │  │
  │  │  │                                                               │  │  │
  │  │  │  ┌─ 3. Identity interceptor + service method ──────────────┐  │  │  │
  │  │  │  │  Verifies IAP identity at data seam and executes RPC    │  │  │  │
  │  │  │  └─────────────────────────────────────────────────────────┘  │  │  │
  │  │  └───────────────────────────────────────────────────────────────┘  │  │
  │  └─────────────────────────────────────────────────────────────────────┘  │
  └───────────────────────────────────────────────────────────────────────────┘
```

For example, suppose a curator's browser sends an empty `analysis_id` on `Steer`. The validation interceptor rejects the
request at layer 1 before the error mask runs, so the browser receives `invalid_argument` with the field violation on
`analysis_id`. By contrast, suppose the caller's request is valid, the BFF calls an internal service, and that internal
service rejects the BFF's outbound request with `InvalidArgument` because of a bug in how the BFF constructed it.
Because that error is raised inside layer 2, the error-masking interceptor logs it server-side and returns `internal` to
the browser. Furthermore, because Connect interceptors wrap only the parsed method invocation, wire-level failures
(request decoding, reply serialization, or timeout header parsing) settle inside the HTTP handler outside the
interceptor chain. Non-`500` client wire errors (such as malformed JSON, unknown compression, or an invalid timeout
header) return their Connect status directly; the outer mount mask (`maskInternal` in `handler.ts`) inspects outgoing
`500` responses, lets `data_loss` pass through, logs any other unmasked `500` server-side, and rewrites the body to
`{"code":"internal","message":"internal server error"}`.

#### Caching posture

Because the browser authenticates with an IAP cookie rather than an HTTP `Authorization` header, standard HTTP caches
(RFC 9111) do not automatically treat responses as private. If a CDN or forward proxy cached a response keyed only by
URL, one curator could receive another curator's response.

To prevent cross-curator cache hits:

- App Router route handlers never opt into `GET` caching, and the RPC mount in
  [`apps/web/src/server/rpc/`](../../apps/web/src/server/rpc) attaches `Cache-Control: private, no-store` to every RPC
  reply.
- Every page whose server component reads per-caller state opts into dynamic rendering (`force-dynamic`). Without
  dynamic rendering, Next.js would attempt to prerender the route at build time (where no request or IAP assertion
  exists) or serve one caller's rendered HTML to another from the Full Route Cache.

### Comments

Curators leave margin comments (similar to pull-request review annotations) anchored to spans of a working-document
markdown file: `(doc_id, start, end)`.

An obvious representation is to store `start` and `end` as string indices from the browser's JavaScript selection.
However, JavaScript strings index by UTF-16 code units, whereas Python `str` objects in the tool tier index by Unicode
code points. Any character outside the Basic Multilingual Plane (above `U+FFFF`, such as a mathematical symbol like `𝕏`
or an emoji) occupies one Unicode code point in Python (`len("𝕏") == 1`) but a two-unit surrogate pair in JavaScript
(`"𝕏".length === 2`). If a document contains ten such characters before a comment span, a JavaScript UTF-16 offset
drifts by 10 characters from the Python tool tier's view of the same markdown file.

To keep the Python tool tier and the browser aligned on a single coordinate system, stored comment anchors
`(doc_id, start, end)` always use **Unicode code-point offsets** (Python `str` indices), and the browser converts
code-point offsets to and from UTF-16 indices at render time. This matches the anchoring convention used in
[`populationgenomics/flowa`](https://github.com/populationgenomics/flowa). Comment records in Cloud SQL have the shape
`{doc_id, start, end, author, body, thread}`, where `author` is the curator's verified email; whether prose comments
stay in Cloud SQL or live in the workspace Git repository is an open question in
[`workbench-workspace.md`](workbench-workspace.md).

## Alternatives considered

- **Python full-stack frameworks (FastHTML, Reflex, NiceGUI, HTMX):** Rejected because the editable working document,
  anchored margin comments, and virtualized live-appending trace tree require high-frequency client state and
  React-first libraries that these frameworks force into hand-wrapped JavaScript bridges.
- **SvelteKit:** Provides the same full-stack TypeScript boundary as Next.js, but has a thinner library ecosystem for
  rich-text editors, virtualization, and text-annotation layers, which are predominantly React-first.
- **Standalone React SPA plus a separate API service:** Because the BFF is thin and shares its TypeScript types with the
  UI, Next.js's integrated UI and route-handler model is simpler to deploy and maintain than two separate services.
- **GraphQL for the BFF:** A single first-party client does not need caller-driven field selection; `protobuf-es`
  Connect RPCs give end-to-end generated types and validation with less ceremony ([`proto.md`](proto.md)).
- **Off-the-shelf widget libraries (Mantine, Chakra):** Heavier and more opinionated than `shadcn/ui` (Radix +
  Tailwind), whereas our core curation surfaces require custom composition over unstyled accessible primitives.
- **Force-directed graph for the trace viewer:** Over-built for inspecting agent runs; a virtualized layered tree and
  timeline matches the hierarchical structure of coordinator, sub-agent, and tool-call execution.

## Open questions

- **Live-narration latency:** Whether 2 to 3 second stateless polling (`Poll`) remains sufficient once curators use the
  workbench daily, or whether we should add an SSE pass-through (sub-second latency over a held connection subject to
  Cloud Run's 60-minute request cap with `EventSource` auto-reconnect, hosted on Cloud Run or GCE/GKE).
- **Working-document editor choice:** Whether to build the editable working document on ProseMirror, Lexical, or Tiptap.
- **Trace projection:** Which component projects the transcript in session storage into relational rows for
  cross-session analytics and entity joins, and when. The trace tree of one Analysis could instead read session storage
  through the session store on demand, as the conversation view does, and need no projection.
