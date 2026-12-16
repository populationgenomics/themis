# Design: the conversation view

**Related:** [`document-pane.md`](document-pane.md) (conversation region layout and dock edges);
[`frontend-framework.md`](frontend-framework.md) (polling, Connect RPC seam, and query caching);
[`workbench-navigation.md`](workbench-navigation.md) (the Analysis page that hosts this view);
[`workspace-model.md`](workspace-model.md) (turn model and Project-scoped authorization);
[`session-store.md`](session-store.md) (session storage, inbound messages, and what the web tier reads);
[`agent-harness.md`](agent-harness.md) (the process that runs the agent loop and writes the transcript);
[`agent-runtime.md`](agent-runtime.md) (the coordinator and its sub-agents);
[`analysis-scenarios.md`](analysis-scenarios.md) (how the kickoff prompt is rendered);
[`agent-output-rendering.md`](agent-output-rendering.md) (tool rows, diffs, syntax highlighting, and forward
compatibility); [`proto.md`](proto.md) (wire format and compatibility gate).

## Overview

The conversation region on the Analysis page is where a curator watches the agent work and steers the run. The agent
loop commits every step to the Analysis's session storage in Cloud SQL before it acts on it, so that storage already is
the transcript. A second copy kept by the web tier for display would be a second transcript, and the two would drift
apart whenever the projection rules change or a write fails midway.

The web tier's backend-for-frontend (BFF) therefore stores no turns, tool calls, or tool results. On every poll it reads
the transcript through the session store and projects what it reads into the lines that the browser draws. A transcript
entry never changes once it is stored, so a poll carries the browser's cursor and returns only what the entries after it
became, and the browser appends that. Whatever is still changing comes back whole with each poll: the answer being
streamed, the output of running tools, the messages queued behind the run, and the state of each sub-agent. The BFF
reads all of it in one database snapshot, because a tool result that finishes between two reads would otherwise show
twice or disappear.

A curator acts on the run through two mutations: sending a plain-text steering turn (`Steer`) and halting the current
step (`Interrupt`). Both store a message for the agent loop and return nothing of the conversation, which leaves the
poll as the single authority on what the conversation contains. A sent turn is in storage from the moment `Steer`
returns, so the next poll shows it as queued, and the browser draws no turn that a poll did not carry.

How individual agent outputs are drawn (tool call labels, file replacements, syntax-highlighted source blocks, and
unknown enum values from newer server builds) is covered by [`agent-output-rendering.md`](agent-output-rendering.md).
This document covers what the conversation stream contains, how the BFF projects it from the transcript, and how a
curator steers or interrupts the run.

## Background

The agent loop runs inside the sandbox job. A process called the harness runs the Pi Durable library there, beside the
sandbox worker that starts it ([`agent-harness.md`](agent-harness.md)). Pi stores every step of the loop before anyone
sees it, in the Analysis's **session storage**: tables in Cloud SQL that only the session store service can reach
([`session-store.md`](session-store.md#session-storage)). The BFF reads them through that service and has no other way
to them.

Session storage holds one **conversation** per agent. The coordinator has the root conversation, and each sub-agent it
starts has a child conversation with its own history and tool calls ([`agent-runtime.md`](agent-runtime.md)). A
conversation's transcript is a sequence of **entries**. An entry is one immutable record: a user message, a model
response with the tool calls it asked for, a tool result, or one of a few bookkeeping kinds described under
[the projection](#each-entry-maps-to-lines-of-the-stream). Pi numbers entries with ids that rise in the order it stores
them, so "everything after entry 105" is a well-defined read. A **run** is the agent working on its inputs until it
answers or is stopped, and a **turn** is one contribution to the conversation from the curator or the agent
([`workspace-model.md`](workspace-model.md)).

Beside the entries, Pi keeps a few **documents** per conversation, which are small JSON values that it overwrites as the
run proceeds. Two of them matter here. The live state (the document Pi calls `pi.live`) holds the answer that the model
is streaming, the output of each tool call that is still running, and the fact that a run is going. The inbox
(`pi.inbox`) holds the inputs that are queued behind the current run. Themis adds two things of its own to session
storage. An **inbound message** is a kickoff, a steer or an interrupt that the web tier has stored for the harness to
pick up ([`session-store.md`](session-store.md#inbound-messages)). A sub-agent document records, for each sub-agent, the
tool call that started it and the child conversation it runs in.

The web tier holds no open connection for the duration of a run ([`frontend-framework.md`](frontend-framework.md)
§Session observation). While an Analysis page is open, the browser polls the **BFF** (the Next.js server layer that
authorizes every browser request) on a fixed interval. On each poll the BFF computes a **projection**
([`apps/web/src/server/`](../../apps/web/src/server/)): it turns the entries it read into the display lines that the
browser draws, and it turns the documents into the state that belongs to those lines. No poll depends on what an earlier
poll left in the BFF. The cursor that says how far a tab has read is the tab's own, so any instance of the web tier
answers any tab's poll, and two curators with the same Analysis open are served by the same read. An instance does keep,
in memory, the documents that it has replayed for the sessions it read most recently. That is a cache which makes the
next read smaller and which can be dropped at any moment
([`session-store.md`](session-store.md#a-document-is-read-from-what-the-reader-holds)).

## Non-goals

- **Direct document editing in the conversation view.** A curator contributes by sending turns; the working document has
  one writer, the agent ([`workspace-model.md`](workspace-model.md)).
- **Client-settled turns.** The browser never puts a sent turn into the conversation stream on its own. A turn is drawn
  only when a poll carries it, first as queued and then as a line of the transcript.
- **Structured steering payloads.** A steering turn carries plain prose (§[`Steer`](#steer)); the agent extracts any
  clinical or classification decisions from that prose and records them in the working document.
- **Steering or interrupting a sub-agent directly.** As in Claude Desktop, the curator talks only to the coordinator.
  Sub-agents are delegations that the coordinator manages; if a curator wants a sub-agent redirected, they ask the
  coordinator, which can send the sub-agent a further message.

## Design

### The surface

The conversation region ([`apps/web/src/components/workbench/`](../../apps/web/src/components/workbench/)) renders a
vertical stream above a pinned message composer, docked to one of the main window's four edges beside the tab area
([`document-pane.md`](document-pane.md)). The stream has the transcript's lines first, in the order of their entries,
and then what is still in motion: the answer being streamed and the turns that are queued.

```
┌─ conversation region ───────────────────────────────────────────┐
│                       ┌───────────────────────────────────────┐ │
│                       │ Classify NM_001382309.1:c.332del …    │ │ ← curator turn: right-aligned bubble
│                       └───────────────────────────────────────┘ │   (the kickoff is the first one)
│  I'll start from the ClinVar record, then the frequencies.      │ ← narration: agent prose, markdown
│  ▸  read the ClinVar submissions for NM_001382309.1:c.332del    │ ← tool row, collapsed: the label only
│                                                                 │
│  ▾  classify the frameshift against SVCv4                       │ ← tool row, expanded
│     ┌──────────────────────────────────────────────────────┐    │
│     │ from themis import svcv4                             │    │ ← the body: the call's own text, highlighted
│     │ svcv4.evaluate(transcript, hgvs_c)                   │    │
│     └──────────────────────────────────────────────────────┘    │
│     ┌──────────────────────────────────────────────────────┐    │
│     │ PVS1 met (LOF, NMD-predicted)                        │    │ ← the result: never highlighted
│     └──────────────────────────────────────────────────────┘    │
│                                                                 │
│  ▾  revise the PVS1 paragraph of the working document           │ ← tool row whose body is a replacement
│     ┌──────────────────────────────────────────────────────┐    │
│     │   PVS1 applies at Very Strong.                       │    │ ← a diff, drawn from kinded lines:
│     │ - The transcript is MANE Select.                     │    │   no signs on the wire, never highlighted
│     │ + The transcript is MANE Select (NM_001382309.1).    │    │
│     └──────────────────────────────────────────────────────┘    │
│                                                                 │
│  ▸  SUB-AGENT  draft the frequency paragraph     ( running )    │ ← sub-agent card, collapsed: badge,
│                                                                 │   what it was asked, where it stands
│  ▾  SUB-AGENT  check gene–disease validity       (  idle   )    │ ← sub-agent card, expanded
│     │  Read ClinGen's validity classification for this gene.    │ ← the child conversation's own stream,
│     │  ▸  fetch the ClinGen gene–disease record                 │   read on expand: its instruction, its
│     │  Definitive, last evaluated 2023-06.                      │   narration, its tool rows
│                                                                 │
│  ── earlier conversation summarised for the model ───────────   │ ← marker: a compaction
│                                                                 │
│  ┌───────────────────────────────────────────────────────────┐  │
│  │ REFUSED                                                   │  │ ← an attempt that did not finish:
│  │ This request triggered restrictions on violative cyber …  │  │   how it ended, and the stored reason
│  └───────────────────────────────────────────────────────────┘  │
│                                                                 │
│  ▾  count the carriers per family                               │ ← tool row of a call that is running
│     ┌──────────────────────────────────────────────────────┐    │
│     │ family 1 of 3: 2 carriers                            │    │ ← its output so far, replaced each poll
│     └──────────────────────────────────────────────────────┘    │
│  The frameshift lies in the last coding exon, so …              │ ← the answer being streamed
│                       ┌───────────────────────────────────────┐ │
│                       ┊ Also check the splice predictions.    ┊ │ ← a queued turn: stored, and waiting
│                       └───────────────────────────────────────┘ │   for the run to take it
├─────────────────────────────────────────────────────────────────┤
│  [ Write a message…                             ]  [ ■ ]  [ ↑ ] │ ← composer, inside the region
└─────────────────────────────────────────────────────────────────┘
```

Alignment and styling distinguish the two speakers without avatars or per-turn speaker labels: agent narration renders
left-aligned without a frame, and curator turns render in right-aligned cream bubbles. The kickoff prompt that starts a
run ([`analysis-scenarios.md`](analysis-scenarios.md)) reaches the agent as an ordinary user message, so it appears at
the top of the stream as the first curator bubble.

How tool rows and file replacements are projected and drawn (their intent labels, expandable bodies, syntax
highlighting, and diff line markers) is specified in [`agent-output-rendering.md`](agent-output-rendering.md).

### What is stored where

| Store                         | What this surface keeps there                                                                                                                                                                                                                                                                                                                                                                                    |
| ----------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Cloud SQL, session storage    | The conversation itself: every curator turn, agent narration, tool call, tool result, and sub-agent conversation, with the live state, the queued inputs and the inbound messages. That storage is the transcript; the BFF reads it through the session store and projects it on demand. It keeps no copy of an entry.                                                                                           |
| Cloud SQL, the `analysis` row | The session ID, which the web tier mints at create, the Project ID that gates access, the scenario inputs, and the model and effort the Analysis runs at. Written once when the Analysis is created. Every RPC here reads the row to check Project membership, but none of these methods reads the scenario inputs: those are read at create (to render the kickoff) and by the surfaces that name the Analysis. |
| GCS                           | Nothing for the conversation stream. The working document lives in the Analysis repository in sheaf's bucket, and each poll response carries that repository's branch tip, which the document pane uses to sync its local copy.                                                                                                                                                                                  |

Keeping one transcript, written by the agent loop and read by everyone else, has three consequences. First, the
conversation is covered by whatever covers the Analysis: it sits in the same database and region, and erasing the
Analysis erases its transcript ([`data-retention.md`](data-retention.md)). Second, the kickoff needs no record of its
own, because the text the agent received is the first entry ([`analysis-scenarios.md`](analysis-scenarios.md) §"The
kickoff text is rendered, not stored"). Third, because the BFF stores no projected lines, the database can never hold a
display copy that disagrees with the transcript. A change to how the projection labels or folds entries applies to every
past and current Analysis the next time a tab loads it. A tab that is already open keeps the lines it was sent until it
reloads, which is the price of appending.

### The four methods

Four RPC methods on the `Workbench` service
([`workbench.proto`](../../schema/proto/themis/workbench/rpc/workbench.proto)) drive this surface. Every method is an
HTTP `POST` carrying its protobuf request message as proto3-JSON ([`proto.md`](proto.md), bucket 2), and every method
passes through the point-access authorization check in [`workspace-model.md`](workspace-model.md) §Authorization. For
each of them the BFF then calls the session store as the web tier, presenting the Analysis's session token, and the
session store confines the call to the session storage of the Analysis that the token resolves to
([`session-store.md`](session-store.md#who-may-call)).

A fifth method, `ReadStoredConversation`, makes the same read and returns the stored records unprojected. No page calls
it. It serves the tool that collects a run for review ([`run-review-loop.md`](run-review-loop.md)).

#### `Poll`

While the Analysis page is open and visible, the browser calls `Poll` on a fixed interval. The request carries the tab's
cursor: the id of the last entry that the tab has read, or nothing on the tab's first poll.

In response, the BFF loads the `Analysis` row from Postgres, verifies that the caller belongs to the Analysis's Project,
and runs two reads in parallel. One asks the session store for the root conversation as it stands after the cursor. The
other reads the workspace repository's ref document from sheaf to report `workspace_tip`. Neither store is written, with
one exception: the first poll of an Analysis whose create failed stores its kickoff
(§[A sent turn is queued until the run takes it](#a-sent-turn-is-queued-until-the-run-takes-it)).

```mermaid
sequenceDiagram
    participant B as Browser
    participant BFF
    participant PG as Postgres
    participant SS as Session store
    B->>BFF: Poll(analysis_id, cursor 105)
    BFF->>PG: read the Analysis row
    PG-->>BFF: project_id, session_id
    Note over BFF: not-found unless caller is<br/>a member of project_id
    BFF->>SS: read root conversation after entry 105 (session token)
    SS-->>BFF: entries 106 to 108, live state, queued inputs, inbound messages<br/>that are unread or failed, sub-agent state, reports on their way (one snapshot)
    Note over BFF: project entries to lines,<br/>documents to the state beside them
    BFF-->>B: lines of 106 to 108, cursor 108, streamed answer, running output,<br/>queued turns, cards, whether the agent's turn is going, workspace_tip
```

The reply has two parts that the browser treats differently. The first part is what the entries after the cursor became:
their lines, the results of tool calls, and the reports of sub-agents. The browser appends each of the three to what the
tab already holds, and the tab keeps the returned cursor for its next poll. The cursor is the id of the last entry that
the reply covers, whether or not that entry drew a line. Everything else in the reply describes the present and replaces
what the previous poll said: the answer being streamed, the output of each running tool call, how the newest run ended
where no line says so, the queued turns, the turns that could not be delivered, the sub-agent cards, whether the agent's
turn is going, and what the session store reports about the Analysis's workers. A hidden tab stops polling and catches
up from its cursor when it is shown again.

A reply covers at most one page of entries. The session store bounds the size of a reply, and one tool result can be
several hundred kilobytes, so the entries of a run of several hours do not fit one response. The BFF returns the entries
that one reply of the session store holds and sets `more_entries` where the conversation has entries after the returned
cursor. The browser then polls again at once from that cursor, without waiting for its interval, until a reply says that
nothing follows. A tab that opens a long conversation therefore reads it in several polls, one directly after the other,
and each appends to what the one before left. The part of a reply that describes the present is whole in every one of
them. `GetThread` pages a sub-agent's conversation in the same way.

A browser tab that still runs the page from before the deployment of the cursor sends no cursor and takes each reply for
the whole conversation. That tab shows the first page of the conversation and nothing after it until the curator reloads
it. The contract takes this meaning of `events` in a single step, which [`proto.md`](proto.md) §"Schema evolution"
allows where the design doc states what breaks and until when.

Appending is safe only if each reply is applied once. A caller that has sent two polls with the same cursor applies one
of the replies and drops the other, because both carry the same entries.

Authorization uses the point-access check in [`workspace-model.md`](workspace-model.md) §Authorization: if the Analysis
does not exist or the caller is not a member of its Project, the BFF returns not-found so a non-member cannot tell
whether the Analysis exists. The session is read from the authorized database row and is never named by the client.

Because a poll returns only what is new, its size follows the pace of the run and not its length. The exception is a
tab's first poll, which carries no cursor and returns the conversation from its first entry, with every tool call's body
untruncated ([`agent-output-rendering.md`](agent-output-rendering.md) §"The projection decides how a tool call looks").

#### `GetThread`

When a curator expands a sub-agent card, the browser calls `GetThread` with `analysis_id`, the id of the card's child
conversation, and a cursor of its own for that conversation.

In response, the BFF authorizes access to `analysis_id` through the same point-access check and makes the read that
`Poll` makes, for the child conversation. A sub-agent's thread id is the id of its conversation in session storage. The
session store looks the conversation up inside the session storage that the Analysis's token resolves to. A caller who
supplies an id guessed from another Analysis therefore names nothing in this one, and the BFF answers not-found. It
answers the same for the root conversation's id, which is no thread. The BFF projects the child's entries with the same
projection as the root's, so tool rows render identically, the coordinator's instruction is the `user` turn at the top
of the body, and each further message it sends the sub-agent is a `user` turn where it arrived. The reply carries the
child's own streamed answer and running tool output, so an expanded card shows a working sub-agent as live as the root
stream.

A reply covers at most one page of entries, as a poll's reply does, and for the same reason: a sub-agent's tool results
are as large as the coordinator's. The reply sets `more_entries` where the child conversation has entries after the
returned cursor, and the expanded card then reads again at once from that cursor until a reply says that nothing
follows.

While the expanded card's status is `RUNNING`, the browser repeats `GetThread` on the poll interval and appends, as it
does for the root. In any other status the repeating stops. When a poll changes the card's status or its newest answer,
the browser reads the child once more, which brings the body up to date after a run, including a run that began and
ended between two polls. Because `GetThread` reuses the message type of a line, the wire schema permits a sub-agent card
inside a child's stream, even though a sub-agent cannot start sub-agents of its own
([`agent-runtime.md`](agent-runtime.md)). If a child's stream ever contains a card, the client throws an error instead
of rendering a nested card and reading recursively.

#### `Steer`

When a curator types a message in the composer and submits it, the browser calls `Steer` with `analysis_id`, the text,
and a request id, which is a UUID that the browser generates for this message.

In response, the BFF authorizes `analysis_id`, verifies that the text is non-blank, and asks the session store to append
an inbound message under a request id that it forms from the browser's. The session store stores the message and, in the
same call, enqueues the wake-up that makes sure a worker is running to receive it
([`session-store.md`](session-store.md#waking-a-worker)). The BFF writes nothing itself and returns an empty
`SteerResponse`.

```mermaid
sequenceDiagram
    participant B as Browser
    participant BFF
    participant PG as Postgres
    participant SS as Session store
    B->>BFF: Steer(analysis_id, text, request id r7)
    BFF->>PG: read the Analysis row
    PG-->>BFF: project_id, session_id
    Note over BFF: not-found unless caller is<br/>a member of project_id
    BFF->>SS: append inbound message (steer, text, r7)
    Note over SS: store the message,<br/>enqueue the wake-up
    SS-->>BFF: stored
    BFF-->>B: SteerResponse()
    B->>BFF: Poll(analysis_id, cursor 108)
    BFF-->>B: no new lines, one queued turn
    Note over B: draw the turn as queued
```

The empty response is deliberate: if `Steer` returned the stored message, the client would have a second path for
putting turns into the stream beside `Poll`. Returning nothing leaves the browser to poll at once, and that poll already
carries the turn (§[A sent turn is queued until the run takes it](#a-sent-turn-is-queued-until-the-run-takes-it)).

`Steer` is accepted whatever the agent is doing. An Analysis with no worker gets one through the wake-up. A run that is
in the middle of a tool call keeps going, and the turn waits in the queue until the run takes it. The request id makes
the call safe to repeat: the session store stores one message per request id, so a browser that retries after a lost
reply does not send the turn twice. A repeat that carries the same id with another text stores nothing and fails as an
invalid request, since the fault is the caller's.

The request id is required. A browser tab that still runs the page from before the deployment of the request id sends a
`Steer` without a request id, so the tab cannot steer: each of its calls fails as an invalid request until the curator
reloads the tab. The contract requires the id in the same single step as the cursor of `Poll` ([`proto.md`](proto.md)
§"Schema evolution").

The request id travels further than the session store. The harness hands a turn to Pi under the request id of its
inbound message, and Pi keeps one input per request id in a conversation. The harness and the sub-agent tool also hand
Pi inputs of their own, such as a sub-agent's report. So the web tier's ids carry a prefix that no other writer uses,
with the kind of message after it: the kickoff has one fixed id, since an Analysis has one kickoff, and a steer or an
interrupt has an id that ends in a UUID ([`inbound.ts`](../../packages/session-storage/src/inbound.ts)).

A steering request carries plain prose and no structured fields such as a pathogenicity tier or ACMG evidence code. If
`SteerRequest` carried structured fields alongside the text, those fields would create a second home for decisions that
belong in the working document, and the working document would stop being the one artifact. Keeping `Steer` prose-only
means the agent must read the curator's instruction and commit the resulting change to the workspace repository itself.

#### `Interrupt`

When a curator clicks the stop button in the composer, the browser calls `Interrupt` with `analysis_id`.

In response, the BFF authorizes `analysis_id` and asks the session store to append an interrupt as an inbound message,
as it does for a steer. When the harness reads it, it aborts the run of the root conversation and of every sub-agent
that is running. A tool call caught in flight ends with an error result, and the part of an answer that had been
streamed is kept as an entry (§[An attempt that did not finish](#an-attempt-that-did-not-finish-is-a-line-of-its-own)).

An interrupt has something to stop only while work of the agent's turn is left. The BFF reads the Analysis's state
before it appends, and it asks whether work is left with the test that the rule for the agent's turn uses
([`agent-runtime.md`](agent-runtime.md#the-agents-turn)). Work is left while a conversation of the Analysis has a run,
the coordinator's or a sub-agent's, while a sub-agent's report is on its way to the coordinator, and while a turn waits
that a run will take up without a new message. Where no work is left, the BFF stores nothing and returns, because
starting a worker only to find that out would cost a job start. It also stores nothing where the newest message that
waits for a worker is an interrupt, since that one will stop whatever is left. The harness takes the waiting messages in
their order, so an interrupt that waits in front of a steer stops nothing of the run that the steer starts. A curator
who presses stop, sends a steer and presses stop again gets a second interrupt stored, which stops the steer's run. The
stop button therefore needs no client-side gating and can safely race a step that is just finishing. The reply says in
`stored` whether an interrupt is stored for the request. The browser does not read it. Run-review does, because it
records whether a round cut a run short
([`run-review-loop.md`](run-review-loop.md#a-run-still-going-at-the-deadline-is-interrupted)).

The harness asks the same question again when it takes the interrupt, because the answer can have changed in between. A
run that was going when the curator pressed stop can have answered by then. The harness records that an interrupt
stopped the agent only where it finds work left, so an interrupt that comes too late leaves the turn as it ended
([`agent-harness.md`](agent-harness.md#what-waits-behind-a-failed-run)).

A caller that acts on `stored` has a problem when the reply is lost: it cannot tell whether its interrupt was stored. If
it sent a second interrupt, the rule above would answer that nothing was stored, because the first is still unread or
has already stopped the work. So a request can carry a request id, a UUID that the caller makes up, and the BFF stores
the interrupt under it. A caller without a reply sends the same request again. Before the BFF looks for something to
stop, it asks the session store whether a message is stored under that id
([`session-store.md`](session-store.md#inbound-messages)). If one is, the BFF skips the look for something to stop and
sends the append again. The append is idempotent on the id, so it stores nothing, and the BFF answers that the interrupt
is stored, whether a worker has taken it or not:

```
run-review                      BFF                              session store            worker
  Interrupt, id 7c1e ─────────▶ no message under 7c1e,
                                work is left: append ──────────▶ interrupt 7c1e, unread
        ✕ the reply is lost                                      interrupt 7c1e ────────▶ aborts the run
  Interrupt, id 7c1e ─────────▶ is a message under 7c1e? ──────▶ yes
                                append again ──────────────────▶ nothing new stored
  stored: true ◀──────────────
```

The lookup is by id because the state that a poll reads cannot answer the question. It lists the messages that are
unread and those that failed, and an interrupt that a worker has acted on is in neither list. If no message is stored
under the id, the rule above decides, as for a first call. `stored` is therefore true where this call stored an
interrupt and where an earlier call with the same request id did. The repeated append also covers a first call that
failed because the session store had stored the interrupt and could not enqueue its wake-up: the repeat enqueues one. A
request without an id is an interrupt of its own each time, which is what the stop button sends.

Work that is left is there to stop whether or not a worker is coming for it. Take a run that a dead worker left behind,
in an Analysis for which the session store has given up starting workers. The agent's turn reads as ended in that state,
because no worker is coming for the run (§[Whether the agent's turn is going](#whether-the-agents-turn-is-going)), and
the run is still stored. The BFF's question is whether work is left, which the stored run answers, so it stores the
interrupt. The interrupt is a new message, so it has a worker started, and that worker aborts the run.

The abort leaves the turns that Pi holds behind the run where they are. A curator saw each of them accepted and cannot
take one back, so the harness hands a steer to Pi with the request to keep it across an abort
([`agent-runtime.md`](agent-runtime.md#steering-and-interrupting-a-run)). A turn that was queued when the curator
pressed stop stays in the queue, with no run going, and the run that the curator's next message starts takes it up
before that message. A turn that the harness takes after the abort has finished starts that run. Where the interrupt
found work left, the harness records in session storage that the interrupt halts the session. Nothing that the interrupt
left queued then starts a run before the curator's next message, also under a worker that takes over from one that died,
and the agent's turn reads as stopped until that message
([`agent-harness.md`](agent-harness.md#what-waits-behind-a-failed-run)).

On success, the browser polls at once so the halted step appears without waiting out the poll interval. The client
tracks `Interrupt` errors separately from `Steer` errors so a failed stop never masquerades as a failure to send the
curator's draft turn.

### A poll reads one snapshot

A poll needs the new entries and the documents beside them. The obvious way to get them is two reads, one of the entries
after the cursor and one of the documents. That breaks at the moment a step finishes, because finishing moves content
from a document into an entry.

```
session storage, root conversation

  entries: immutable, appended                      documents: small, overwritten as the run proceeds
    … 103   104   105 │ 106   107   108               live state   the answer being streamed,
    already in        │ returned by                                the output of running tool calls
    the browser       │ this poll                     inbox        inputs queued behind the run
                 cursor 105                           sub-agents   which call started which child
```

Take a `shell` call that is printing its progress. While it runs, its output so far is in the live state. When it
returns, Pi stores the result as entry 109 and, once the round of tool calls is over, drops the call from the live
state. Suppose the BFF read the entries just before the result was stored and the live state just after the round ended.
The entries would lack the result and the live state would lack the output, so the row would lose its output for one
poll and then regain it as a result. Read in the other order, the BFF would get the running output and the result
together and would draw the same text twice. The streamed answer and its entry have the same problem, and so does a
queued turn and the entry it becomes.

The session store therefore answers a poll from one database snapshot. The entries after the cursor, the live state, the
inbox, the inbound messages that are unread or failed, the sub-agent document, the live state and the inbox of each
child conversation, the tasks that carry a sub-agent's report, the harness's record of a halt, and what the session
records about its worker all describe the same instant ([`session-store.md`](session-store.md#what-the-web-tier-reads)).
Within that instant each piece of content is in one place, with one overlap that the BFF resolves itself. A call that
has returned stays in the live state until its round ends and names its result entry there, so the BFF sends running
output only for calls that have no result entry yet.

One snapshot does not always fit one reply. The session store bounds the size of a reply, and it sends a document as the
changes since the revision that the reader holds, so a long run of entries or a long chain of changes arrives over
several calls. The BFF calls again until a reply has left no document and no sub-agent out, and what it has read of them
by then describes one instant again ([`session-store.md`](session-store.md#what-the-web-tier-reads)). The entries it
does not read to their end for a `Poll`: it returns those it has and says that more follow (§[`Poll`](#poll)). An entry
never changes once it is stored, so the entries that a later poll reads fit behind them. During those polls the state
beside the lines is ahead of the lines, and the result of a call whose row is drawn can be among the entries still to
come. The browser draws such a call as running until the last page has arrived.

What the BFF reads outside that instant can only be newer than it. A request names a bounded number of documents, so for
a conversation with more sub-agents than that, the BFF reads the documents of the further ones in calls of their own,
and such a sub-agent's card can be one poll ahead of its report. The read that decides whether a failed run was followed
by one that answered is later than the snapshot as well (§[A sub-agent is one card](#a-sub-agent-is-one-card)).

The workspace tip is outside the snapshot, since it is read from a different store. It does not need to be inside: the
document pane follows the tip on its own, and no line of the stream is derived from it.

### What a failure means

The four RPCs touch session storage in two ways: `Poll` and `GetThread` are the **read leg**, while `Steer` and
`Interrupt` are the **send leg**. The same answer from the session store means different things on the two legs.

On the read leg, a child conversation that the Analysis's session storage does not hold is a missing resource, and the
BFF answers not-found. A read to which the session store gave no answer, because it could not be reached or did not
answer in time, is answered as unavailable, which tells a caller that asking again may succeed. A read that fails for
any other reason is masked as an internal error. In each case the browser keeps the stream it has, says that the
conversation could not be re-read, and retries on the next interval. Its cursor has not moved, so the retry asks for the
same entries and nothing is lost or repeated.

On the send leg, the BFF has already loaded the `Analysis` row from Postgres and verified the caller's Project
membership, and the adapter methods take that resolved row and not an ID, so the authorization gate and the send cannot
be reordered or separated. If the session store then refuses the call because the Analysis's session token resolves to
nothing, the database row names a session that the rest of the platform does not know about, which is an internal
inconsistency. The RPC error interceptor does not log not-found responses, so mapping that answer to not-found would
discard the curator's turn without leaving a server log entry. The send leg lets the error propagate as an unhandled
fault, which the interceptor logs and masks as an internal error.

One answer of the session store is a missing resource on the send leg too. The session store answers not-found, as its
own verdict, when the token resolved and the Analysis has no row: the Analysis was erased between the BFF's read of the
row and the append ([`session-store.md`](session-store.md#inbound-messages)). Nothing is stored, and the BFF answers
`Steer` or `Interrupt` as it answers for an Analysis that does not exist.

A send can also fail after the message was stored. The session store commits the message first and then enqueues the
wake-up, and it fails the call when the enqueue fails ([`session-store.md`](session-store.md#waking-a-worker)). A reply
can be lost on the way back as well. In both cases `Steer` fails as unavailable while the turn is in storage, and a poll
may show it as queued. A send that the session store never received fails the same way, so the caller cannot tell the
three apart and does not need to: the repeat is right for each. The composer keeps the text and the request id, and
sending again repeats the same call, which stores nothing new and enqueues the wake-up. A curator who edits the text
before sending again sends a second message under a new request id, and the first one is still delivered when a worker
next starts.

In these two cases a curator who does not send again loses nothing. The message is stored, so the Analysis has work, and
the session store's sweep finds an Analysis that has work and no worker on its next pass, whether or not a wake-up was
ever enqueued for it ([`session-store.md`](session-store.md#waking-a-worker)). The error beside the composer says only
that the send was not confirmed, and the next poll shows whether the turn is queued.

No send is refused because the agent is busy.

### Each entry maps to lines of the stream

The projection reads one entry at a time and needs nothing but that entry to decide what to draw. That is what lets a
poll project the entries after a cursor without reading the ones before it. Agent narration, sub-agent answers, and
curator turns all render through the shared markdown component, which strips raw HTML and keeps external links inert
([`agent-output-rendering.md`](agent-output-rendering.md) §"Agent text never becomes markup or a request").

Pi writes six kinds of entry, and the sub-agent tool adds one. Here is a short stretch of a root conversation with what
each entry becomes:

```
entry  kind              what it holds                                    what the stream shows
11     user              the kickoff text                                 curator bubble
12     system            the prompt sections and tool declarations        nothing
13     assistant         text "I'll start from the ClinVar record";       narration,
                         call A: shell, call B: start a sub-agent;        tool row A, tool row B
                         stopped to call tools
14     tool result       call A: "3 submissions, 2 with criteria"         the result inside row A
15     tool result       call B: "started"                                the result of row B, drawn as a card
16     sub-agent report  the sub-agent's answer, handed to the parent     no line: the answer on its card
17     assistant         text "PVS1 applies at Very Strong …"; finished   narration
18     user              "Also check the splice predictions."             curator bubble
19     assistant         text "The splice score is"; aborted              narration, then a line: interrupted
20     compaction        a summary of entries 11 to 17                    marker
```

A **user** entry is a message a person sent: the kickoff, or a steer. It becomes a curator bubble with its text.

An **assistant** entry is one model response. Its text becomes a narration, and a response that only calls tools has no
text and so no narration. Each tool call in it becomes a tool row
([`agent-output-rendering.md`](agent-output-rendering.md) §"The projection decides how a tool call looks"), in the order
the model issued them. The model's thinking is not drawn. The entry also records how the response ended. A response that
finished, or that stopped in order to call tools, adds nothing more. Any other ending adds a line that says so
(§[An attempt that did not finish](#an-attempt-that-did-not-finish-is-a-line-of-its-own)). Entry 19 is such a case: the
curator pressed stop while the model was answering, Pi kept the part that had arrived, and the stream shows that part
followed by the line that says the response was interrupted.

The tool calls of a response become rows only where the response stopped in order to call tools. A response that was cut
short or that failed keeps the calls it had begun to write. Pi runs none of them, so none gets a result, and a row for
one would show a call as running for ever. The projection draws no row for them.

A **tool result** entry is the result of one call and names the call it answers. It adds no line. The browser already
holds the row from the poll that carried the assistant entry, and attaches the result to it by the call's id. The same
join places the running output from the live state, so a row shows its output so far while the call runs and its result
once it has one.

A row is drawn as running only while the live state lists its call among those that have not returned. One kind of call
is in neither place. Pi ends a tool task that threw, or that no task definition can take, without a result entry, and it
gives the model a result that it makes up for the missing one. The row of such a call has no result and is not running,
and it says that the call ended without a result.

A **system** entry records the prompt sections and tool declarations that the model was given from that point on. It
draws nothing. A marker for "the instructions changed" would be tempting, since a deploy that changes a skill's
description produces such an entry in a long-lived Analysis. But Pi also writes a system entry that restates the whole
prompt after every compaction, so the presence of one does not mean that anything changed.

A **compaction** entry is written when a conversation has grown too long for the model's context. It holds a summary,
and from there on the model is sent the summary in place of the entries before it. Those entries stay in storage and in
the stream. The projection draws a marker at that point, with the summary behind it, because it changes what the agent
remembers: a curator who sees the agent re-read a file it read an hour earlier can see why.

A **reset** entry starts the model's context over without a summary. The harness never resets a conversation and no tool
asks for one, so the entry is not expected. The projection draws it as a marker of the same kind, so that a reset that
does happen is visible.

A **sub-agent report** is how a sub-agent's answer reaches the coordinator: the sub-agent tool hands it to the parent
conversation as an input. Stored as a user entry it would be indistinguishable from a curator's turn, so the tool stores
it as an entry of a kind of its own, which Pi permits for any input. The entry says which sub-agent it comes from. It
adds no line to the stream, and the browser shows its text as the answer on that sub-agent's card
(§[A sub-agent is one card](#a-sub-agent-is-one-card)). A report of a run that ended without an answer holds none. The
projection sends nothing for it, so the card keeps the answer it had and its status says what happened.

An entry of a kind that the BFF's build does not know draws as a marker that says so. This can happen for the minutes of
a deploy in which the job already runs a newer harness than the web tier. The reasoning is the one behind unknown enum
values ([`agent-output-rendering.md`](agent-output-rendering.md) §"A value the tab's build does not know draws as
unknown"): a stream with one unlabelled line serves a curator better than a stream that failed to draw.

The lines of a conversation are ordered by their entries, which is the order in which the agent loop stored them, and
the lines of one entry keep the order they have inside it. Each line also carries the time its entry records. Nothing is
sorted by that time, so two entries stamped in the same millisecond cannot change places.

### A sub-agent is one card

When the coordinator starts a sub-agent, the sub-agent works in a child conversation of its own. The parent's stream
could show the child's lines inline, between its own. That fails once two sub-agents run side by side, because their
lines would interleave with each other and with the parent's, and a reader could not tell whose tool call belongs to
which task. The parent's stream therefore shows each sub-agent as a single card, at the tool call that started it, and
the child's lines are read only when a curator expands the card.

The card is drawn in two steps, because the stream is append-only and a sub-agent does not exist yet when its start call
is stored. The start call is part of an assistant entry, and the projection sends it as a tool row like any other. Once
the tool has run, the sub-agent document records which call started which child conversation. Every poll carries the
state of each sub-agent together with the id of the call that started it, and the browser draws the row of that call as
the card. A start call that failed, for instance because eight sub-agents were already running, never gets a child
conversation and stays a tool row with its error result. The calls by which the coordinator later sends a sub-agent a
further message, stops it, or asks where it stands are ordinary tool rows too.

A card shows three things about its sub-agent. Each comes from what a poll of the root conversation reads, so drawing
the cards reads no entry of a child conversation, except for a child whose live state keeps the record of a failed run,
as described below the table:

1. **The instruction** is the brief in the tool call that started the sub-agent, which is what the coordinator asked it
   to do. The card is drawn on that call's row, so the browser holds the brief already.
1. **The answer** is the text of the sub-agent's latest report. A report is an entry of the root conversation, and the
   browser attaches it to the card of the sub-agent it comes from, as it attaches a tool result to its row. The answer
   is absent until the sub-agent has answered once.
1. **The status** says where the child conversation stands. The BFF reads it from the child's live state, which every
   poll returns for each child conversation. Pi records there whether a run is going and, until the next run starts, why
   the last run ended without an answer.

| Child conversation                                                           | Card status | Meaning for the curator                                                                                                   |
| ---------------------------------------------------------------------------- | ----------- | ------------------------------------------------------------------------------------------------------------------------- |
| A run is going                                                               | `RUNNING`   | The sub-agent is working.                                                                                                 |
| No run is going, and the last run ended with an answer, or there was no run  | `IDLE`      | The sub-agent has reported to the coordinator and is waiting for another instruction, or it has not been asked yet.       |
| No run is going, and the last run was aborted                                | `DONE`      | The coordinator stopped the sub-agent, or the curator's interrupt did.                                                    |
| No run is going, and the last run ended without an answer for another reason | `FAILED`    | The model refused, the model request kept failing, or Pi ended the run at one of its limits. The child's stream says why. |

A child conversation has a live state from the commit that creates it, because Pi writes an empty one there. An empty
live state reads `IDLE`. That is the state of a sub-agent for the moment between its start and the hand-over of its
brief, and it stays the state of a sub-agent that a stop or an interrupt reached before the hand-over. Such a sub-agent
has been asked nothing, a stop finds nothing to store for it, and the coordinator's next message to it carries the brief
([`agent-runtime.md`](agent-runtime.md#a-sub-agent-is-a-persistent-conversation)). If a child conversation is ever
listed without a live state, its card reads `RUNNING` only while a worker holds the lease, and `DONE` otherwise, so that
no card stays running when no worker is left to end it.

A refused sub-agent reads `FAILED`. Pi records a refusal on the child's assistant entry, and the live state gives a
refused response the same reason as any other failed request. The card's status is read from the live state alone, so it
cannot tell the two apart, and the refusal is the last line of the child's stream
(§[below](#an-attempt-that-did-not-finish-is-a-line-of-its-own)). The contract has a `REFUSED` status for a live state
that does record the difference, and the projection does not send it.

In one state the live state does not say how the last run ended. Suppose a sub-agent's model request fails for good
while a further message from the coordinator waits behind the run. If the harness has Pi continue with queued inputs
after a failed run, the commit that ends the failed run also starts the next run from that message, and Pi removes the
record of a failure only when a later commit starts a run. The record therefore stays, also after the second run has
answered, and the live state then reads the same as after a failed run that nothing followed. A queued reset of the
context that cuts a run short leaves the same state. The entries tell the two apart. The record gives the task that
ended the failed run, the tasks that write a later run's responses have higher ids, and a response that a run's task
stored records that task. For a child whose live state keeps such a record, the BFF reads the child's entries after that
task, which are the end of the failed run and whatever later runs stored. If a later run stored a response and no run is
going, that run has answered, because a run that ends without an answer replaces the record with its own, and the card
says `IDLE`. The result cannot change once no run is going, so from then on an instance keeps it with the documents that
it holds between polls. The BFF does the same for the conversation that a poll or `GetThread` reads. There the result
decides whether the reason of a run that left no entry is still shown below the last line.

A child conversation never terminates. It keeps its history, and the coordinator can message it again from any of the
last three states, which puts the card back to `RUNNING`. `DONE` therefore says that the sub-agent was stopped, and a
stopped sub-agent can still be given more work. The failed state is on the card so that a curator sees which delegation
did not deliver without opening every card.

If a stale browser tab receives a status added in a newer deploy, proto3-JSON decodes the unrecognized enum name to `0`,
which the card renders as a neutral `unknown` badge ([`agent-output-rendering.md`](agent-output-rendering.md) §"A value
the tab's build does not know draws as unknown").

Collapsed, the card shows the instruction on one line, the status, and the answer clamped to three lines. Expanded, it
adds the child's stream (§[`GetThread`](#getthread)), which opens with the instruction in full as a `user` bubble, and
the header shows the answer unclamped. The answer is also in the child's stream, as the narration that ended a run. Once
the sub-agent has been sent a further message, newer lines follow that narration in the stream, so the header keeps the
latest answer in one fixed place.

A sub-agent's answer can stop at the model's output limit. The harness then reports the text that had arrived and marks
the report as cut off, and the poll carries the mark with the answer. The card says "cut off" under the answer,
collapsed and expanded, so that a curator does not read a truncated answer as a complete one.

When the coordinator starts several sub-agents in one response, their cards are adjacent, and the conversation pane
groups adjacent cards with tighter vertical spacing so a parallel fan-out reads as a single step.

### An attempt that did not finish is a line of its own

Every model response becomes an assistant entry, whatever became of it. When a response ends without an answer, the
narration before it looks like any normal pause, and nothing in the stream says that more than a pause happened. The
projection therefore adds a line directly under such a response that says how it ended:

| The response ended because                             | The line says                 | What the curator can do                                                                   |
| ------------------------------------------------------ | ----------------------------- | ----------------------------------------------------------------------------------------- |
| the model refused under Anthropic's Usage Policy       | refused, with the explanation | Rephrase the request, or handle that part of the analysis outside the agent.              |
| the model request failed                               | failed, with the error text   | Usually nothing: Pi retries a failed request, and the stream continues below the line.    |
| the response was cut short, by an interrupt or a crash | interrupted                   | After an interrupt, send the next turn. The text that had arrived is the narration above. |
| the response reached the model's output limit          | cut off at the output limit   | Ask the agent to continue, where it has not done so by itself.                            |

A refusal gets the most room because retrying will not clear it. The provider reports it as a stop reason with an
explanation, and the provider library that the harness uses keeps both in the stored response, which is how the
projection tells a refusal from a failed request. The library does not keep the policy category, so the line has none.
The explanation renders as plain text, where narration renders as markdown, because the markdown renderer strips
clickable links and the provider's explanation includes a documentation URL that the curator may need to read. Where the
provider sends no explanation, the stored response holds the library's standard sentence, and the line shows that.

A failed request is drawn even when a retry succeeds a few seconds later, because the line is projected from its entry
alone and the entry cannot say what follows it. The cost is a line that records a transient fault for good. In return
the stream explains a pause that would otherwise look like the agent thinking, and a run that ends on its last failed
retry ends on a line that says why.

In a sub-agent's conversation the same line appears in the child's own stream, and the card's status says the same in
one word (§[A sub-agent is one card](#a-sub-agent-is-one-card)).

### A run that was given up has no entry

Some endings leave no assistant entry to hang a line on. The first is a run that Pi gives up when the process that ran
it has died at the same step several times in a row ([`agent-harness.md`](agent-harness.md#what-a-crash-does-to-a-run)).
The response that those processes were writing was never stored, so the transcript ends on the last thing that worked,
and the turns of that run stay without an answer. Pi records the reason in the live state, where it stands until the
next run starts.

The poll therefore carries that reason beside the streamed answer, as part of the present, and the browser draws it
under the last line in the form of the lines above:

```
  ▸  count the carriers per family                                 ← the last entry of the run
  ┌───────────────────────────────────────────────────────────┐
  │ RUN ENDED                                                 │    ← from the live state, replaced each poll
  │ The agent was restarted several times in a row at the     │
  │ same step, so the run was given up.                       │
  └───────────────────────────────────────────────────────────┘
```

Nothing follows it until a new message starts a run. Once Pi has started a later run, the reason is gone from the live
state and the row with it, so the row marks only the end of the newest run. The rule for a failed run that a later run
answered (§[A sub-agent is one card](#a-sub-agent-is-one-card)) applies here as well: the BFF sends no row for a failure
that a later response has followed. An expanded sub-agent card shows the same row under the child's stream.

Pi records one of ten reasons for a run that ended without an answer, and the projection maps each of them, in a table
that fails to compile when a version of Pi adds one. Three need no row, because the stream already shows the end.

| Pi's reason for the end of the run                                  | What the conversation shows                                         |
| ------------------------------------------------------------------- | ------------------------------------------------------------------- |
| The model request kept failing                                      | The failed response's own line                                      |
| The model's context was reset                                       | The reset's marker                                                  |
| The run was aborted                                                 | No row, because the curator or the coordinator stopped it           |
| The process died at the same step too often                         | The row above                                                       |
| The worker stopped during a response more often than Pi retries     | A row that says the response was interrupted, with what was cut off |
| The run's task threw, or session storage rejected its commit        | A row "run failed", with the error's text                           |
| No task definition of the harness's build could take the run's task | A row "run ended", with Pi's term for why                           |
| No model is configured, or the configured one is not available      | A row "no model", with Pi's sentence, which gives the model         |
| The run reached its limit of tool rounds                            | A row "turn limit", with the number of rounds                       |
| The conversation had nothing for the model to answer                | A row "nothing to answer"                                           |

`AttemptEnd` has a reason for each of the seven endings that draw a row, and the projection passes Pi's detail on
unchanged. For two of them the detail is a term and no sentence, `missing_task` for a task that no definition could take
and `40 turns` for the limit of tool rounds, so the browser puts it into the row's own sentence. An ending that a newer
Pi stores, and that the BFF's build does not know, is sent with the unspecified reason and Pi's name for it in front of
Pi's detail, and the browser draws it as a neutral row.

### A sent turn is queued until the run takes it

Up to one poll interval can pass between `Steer` and the next scheduled poll, and far longer can pass before the agent
reads the turn: a worker may have to start first, or the run may be in the middle of a long tool call. The obvious way
to bridge that gap is for the browser to draw the turn itself the moment it is sent and to retire that drawing when the
transcript catches up. That needs the browser to recognise its own turn in the transcript, and it shows the turn only in
the tab that sent it.

Neither is needed, because a sent turn is in storage from the moment `Steer` returns. Until it is a transcript entry it
is in one of two places, and the poll reads both:

```
1. The curator sends "Also check the splice predictions." while a shell call is running.
2. Steer returns. The turn is an unread inbound message.           poll: queued turn, no new lines
3. The harness reads it and hands it to Pi, which queues it in
   the inbox behind the running round of tool calls.               poll: queued turn, no new lines
4. The shell call returns as entry 109. Pi stores the turn as
   user entry 110, and the next model request includes it.         poll: lines of 109 and 110, no queued turn
```

The poll returns the curator inputs in the inbox and the unread steers and kickoffs as one list of queued turns. The
turns that Pi already holds come first, because the harness took them first, so the list is in the order the turns were
sent. The browser draws them under the stream with a dashed border and muted opacity. They are marked for assistive
technology as well (`aria-busy`), so neither a greyscale display nor a screen reader mistakes a queued turn for one the
agent has read. Every member of the Project who has the Analysis open sees the same queue, because it comes from storage
and not from the sender's tab.

Under each queued turn the browser says what it waits for. While the agent's turn is going, that is the run. Where the
turn has ended, as after an interrupt (§[`Interrupt`](#interrupt)) or when the session store has given up starting a
worker (§[Whether the agent's turn is going](#whether-the-agents-turn-is-going)), it is the next run, which the
curator's next message starts.

The session store bounds how many unread messages one reply lists, and it lists the oldest
([`session-store.md`](session-store.md#what-the-web-tier-reads)). When it left some out, the poll says so without a
count, and the browser draws a note below the queue that more messages are waiting. The newer turns appear once a worker
has taken the older ones.

An unread interrupt is in the same storage and is no turn, so it is not in the queue.

Between steps 2 and 3 there is an instant in which the harness has handed the turn to Pi and has not yet acknowledged
the inbound message. A snapshot taken in that instant holds the turn twice, as an unread message and as a queued input
or an entry. The BFF never sees both. Pi records each input that it admits as a **submission**, with the request id the
input came with, and the harness hands a turn to Pi under the request id of its inbound message. The session store's
read leaves out an unread inbound message whose request id already has a submission
([`session-store.md`](session-store.md#what-the-web-tier-reads)). In that instant the poll therefore carries the turn
once, from the inbox or as an entry.

The kickoff takes the same path. `CreateAnalysis` stores it as the Analysis's first inbound message, so the first poll
of a new Analysis shows the kickoff as a queued turn while the worker is still starting, and it becomes the first bubble
of the stream when the harness has created the root conversation.

`CreateAnalysis` writes the Analysis's rows first and appends the kickoff second, because the session store refuses a
message for an Analysis that has no row. The append can fail after the rows are written. Unless the failure is the
session store's own verdict on the request, the BFF repeats the append once, since a lost reply may belong to a kickoff
that was stored. If the repeat fails too, the create fails and the rows stay, so the Project's list shows an Analysis
whose kickoff was never stored. Such an Analysis is recognisable: its session has no root conversation and no kickoff
that waits or failed. The session store returns a failed kickoff with every read, however many failed steers have
followed it, so an Analysis whose kickoff failed never reads as this state
([`session-store.md`](session-store.md#what-the-web-tier-reads)). The first poll that finds it in that state stores the
kickoff and reads again, and so does the first read of its stored records. The kickoff is rendered from the Analysis's
row and has one fixed request id, so storing it a second time stores nothing, and the Analysis starts when a curator
first opens it.

A turn that arrives while the root conversation has a run joins that run after the current round of tool calls, as in
step 4. It does not wait for the agent's final answer, and it does not cut a tool call short. A curator who wants the
running call stopped uses the stop button. A turn that arrives while only sub-agents are at work starts a run of the
root conversation at once.

Between the key press and `Steer` returning, the composer keeps the text and shows it as being sent. When `Steer`
succeeds, the composer clears and the browser polls at once. When it fails, the text is where it was, with the error
beside it (§[What a failure means](#what-a-failure-means)). The cost is that the curator cannot type a second message
during that round trip. The draft lives alongside the poll state and not inside the composer component, so docking the
conversation region to a different window edge remounts the composer without losing a half-written message. Inside the
composer, `Enter` (or `⌘↵`) sends the turn and `Shift+Enter` inserts a newline.

### A turn that could not be delivered

The harness can read a message that it cannot hand to Pi. A kickoff states the model of its Analysis, and the harness
knows models from the catalogue that ships with its model client. Suppose the kickoff names a model that the catalogue
of the deployed harness lacks. Every worker that reads that kickoff will fail on it in the same way. Left unread, the
message would keep the working indicator on and would bring one worker after another to the same failure.

The harness therefore acknowledges such a message as failed and stores the reason with it
([`session-store.md`](session-store.md#inbound-messages)). A failed message is no longer unread, so it starts no worker
and is not a queued turn. Each poll carries the Analysis's failed kickoff and its newest failed steers with their
reasons, and the browser draws each one as the curator's own turn, marked as not delivered. A failed interrupt is no
turn and is not drawn.

```
                       ┌───────────────────────────────────────┐
                       │ Classify NM_001382309.1:c.332del …    │ ← the turn as the curator sent it
                       │ ───────────────────────────────────── │
                       │ Not delivered: this deployment's      │ ← the mark and the stored reason
                       │ agent does not know the model that    │
                       │ the Analysis was created with.        │
                       └───────────────────────────────────────┘
```

The turn is drawn under the stream's lines, where it stood while it was queued, because it never became an entry and so
has no place among them. The mark is written out, so it does not rest on colour alone. The harness writes the reason for
a curator to read, and the BFF passes it on as plain text.

### Whether the agent's turn is going

Each poll says whether the agent's turn is going, and the workbench shows it as a working indicator under the stream.
The agent's turn is everything that the agent does in answer to the curator, its sub-agents' work included, and
[`agent-runtime.md`](agent-runtime.md#the-agents-turn) defines when it is going and how it can end.

The obvious source for the indicator is the live state of the root conversation, which records a run for as long as the
coordinator is working on its inputs. On its own that reads "idle" at the moments when a curator most wants to know that
something is happening. Some of them come before a worker has started: just after creating an Analysis, and just after
sending a turn to an Analysis that no worker is serving. In both, the message is stored and a worker is on its way, and
the live state has no run yet. For a new Analysis there is no conversation at all until the harness creates one. Another
such moment is a delegation. The coordinator starts a literature sweep and answers that the sweep is under way. From
then on the root conversation has no run, until the sub-agent's report starts the next one. A sweep can take many
minutes, and an indicator that followed the root conversation would be off for all of them.

The BFF therefore computes the state of the agent's turn from the poll's snapshot, with the one rule that the storage
package holds for every reader, and the reply carries whether the turn is going. It is going while a conversation of the
Analysis has a run, a sub-agent's report is on its way, or a message waits that a run will take up without a new message
from the curator. For the indicator that has these consequences:

- A kickoff or a steer that no worker has taken keeps the indicator on. An unread interrupt alone does not keep it on,
  because it is no work that a curator waits for. A message that the harness acknowledged as failed is not unread, so it
  does not keep the indicator on either (§[A turn that could not be delivered](#a-turn-that-could-not-be-delivered)).
- A sub-agent at work keeps the indicator on after the coordinator has answered, and the sub-agent's card shows
  `RUNNING` beside it. The indicator also stays on between the end of the sub-agent's run and the run of the root
  conversation that its report starts.
- A worker that dies in the middle of a run leaves the run in the live state. The indicator stays on while the session
  store's sweep starts another worker, and that worker continues the run
  ([`session-store.md`](session-store.md#waking-a-worker)).
- After an interrupt the indicator is off, also where a turn or a sub-agent's report is still queued, because what the
  interrupt left queued waits for the curator's next message (§[`Interrupt`](#interrupt)).

The indicator goes off when the turn has ended. The worker pushes any commit that the agent left unpushed after that,
and the document pane follows the workspace tip on its own, so such a commit can appear a moment after the indicator
went off.

The poll carries whether the turn is going and no ending. How a turn ended is on the screen by other means. A run that
ended without an answer has its line
(§[An attempt that did not finish is a line of its own](#an-attempt-that-did-not-finish-is-a-line-of-its-own)) or its
row (§[A run that was given up has no entry](#a-run-that-was-given-up-has-no-entry)), a turn that could not be delivered
is drawn as one, and starts that were given up are in the notice below. The whole state, with its ending, travels with
the stored conversation that the run-review loop reads
([`run-review-loop.md`](run-review-loop.md#when-a-run-has-ended)).

A worker that cannot start has no run to show and no entry to write. A session that does not resolve, or a workspace
that cannot be restored, would leave the turn queued and the indicator on with nothing behind them. So each poll also
carries what the session store knows about the Analysis's workers: whether a worker holds the lease, the outcome that
the last worker recorded, and whether the session store has given up starting one
([`session-store.md`](session-store.md#what-the-web-tier-reads)). The region shows these above the composer, as plain
text, and only while no worker holds the lease. It can show one of the following.

- A start failed. The worker recorded the reason before it exited. The session store's sweep has a failed start tried
  again, a few minutes later and up to a small number of times, so the indicator stays on and the reason stands beside
  it. A start that fails on a short outage is followed by one that works, and the reason is cleared when that worker
  takes the lease ([`sandbox-worker.md`](sandbox-worker.md)).
- Starting was given up. After several starts in a row without progress, the session store stops asking for one and says
  so in its reply to a poll. The agent's turn has then ended although work is left, because no worker is coming for it.
  The indicator is off, and the region shows the failure with the last start's reason in its place. The turn stays
  queued. The curator's next message starts the count again, the agent's turn is going again, and the message is taken
  up together with the turns that waited.
- The last worker's final push failed. The agent's work is in the transcript, and the commits that it had not pushed
  when the worker ended were not saved. The region says so, and the document pane shows the working document as it was
  last pushed. The notice stays until a worker next takes the lease.

### An Analysis without session storage

A deployment can hold Analyses that have no session storage. One kind has its conversation at Anthropic, as a session of
the Managed Agents service. The other kind was driven by a tool outside the workbench
([`tools/pi_analysis.py`](../../tools/pi_analysis.py)). Both have a workspace repository like any other Analysis, so
both have a working document with its full history.

The workbench shows such an Analysis with its working document and without a conversation. `Poll` answers with no lines
and with the workspace tip, because the document pane has no other source for the tip. The conversation region shows a
notice in place of the stream and the composer, and `GetThread`, `Steer` and `Interrupt` answer failed-precondition with
a message for the curator, as does `ReadStoredConversation`. The BFF reads no conversation from anywhere else for these
Analyses, so the web tier needs no client and no credential for another transcript store.

Which kind an Analysis is, is read from the form of its session id
([`apps/web/src/lib/harness.ts`](../../apps/web/src/lib/harness.ts)). The web tier mints the id of an Analysis whose
agent loop runs on the platform: `ths_` followed by the 32 hexadecimal digits of a random UUID. The form is one
component of a git ref name, because the worker keeps the refs of the workspace repository under the id, and the
Analysis's session storage is kept under it as well. The two kinds above have ids of other forms. An id that Anthropic's
service assigned begins with `sesn_`, and the id of a tool-driven run begins with `pi_`. An id of a form the web tier
does not recognise is treated as one that has session storage, so a surprise surfaces as a failed read and not as an
Analysis with nothing to say.

### Streamed state trails the harness by about a second

The harness holds the answer being streamed and the output of running tools in memory first. Committing every token to
storage would cost a database write per token, so Pi batches these updates and guarantees only that storage is at most
about a second behind. The curator therefore sees streamed text up to a second plus one poll interval after the model
produced it. At a poll interval of two to three seconds the extra second is not noticeable, and entries are not
affected: an entry is in storage before the agent loop acts on it.

If the job dies, the text of that last second is lost with it. Nothing depends on it. When a worker takes the Analysis
up again, Pi turns the stored part of the answer into an assistant entry that is marked as aborted, and the stream shows
it with the line that says the response was interrupted.

### Offline, the same projection drives the surface

When the web app runs offline against the fixture backend
([`apps/web/src/server/adapters/fixture/`](../../apps/web/src/server/adapters/fixture/)), the scripted run is written as
what the session store would return: entries, a live state, queued inputs, and sub-agent state. The fixture passes them
through the same projection and diff functions as the live adapter and returns no hand-constructed lines. Offline
screenshots and local development therefore exercise the real projection code, including the cursor.

When a curator sends a steering turn against the fixture backend, the adapter stores it as an unread inbound message, as
a deployment does, and the scripted run takes it up at the step it has reached. Queued turns and their move into the
transcript can therefore be tested offline. The fixture also scripts the states that are hard to reach against a real
run: a start that failed, a start that was given up, and a kickoff that could not be delivered.

## Alternatives considered

- **Leaving the transcript with a hosted agent service.** Anthropic's Managed Agents runs the loop and keeps each
  session's event log, which the BFF could page and project on every poll. Nothing would have to be stored or operated
  here, and the service folds sub-agent threads by itself. It lost on what a reader of that log cannot have: the log
  offers no cursor, so every poll re-reads the whole run; a turn sent while a tool is running is refused, and the
  refusal is recognisable only by the wording of an error; and the transcript sits outside Australia in a store that an
  erasure does not reach. Where the loop runs is argued in
  [`agent-harness.md`](agent-harness.md#alternatives-considered).
- **A read-only Pi harness inside the BFF.** Pi can open session storage as a viewer and hand a host a ready-made view
  of a conversation, which would save writing the read. A viewer is told of a commit only when its own process made it,
  and it caches the documents it has loaded for minutes, so a viewer in the web tier would show stale state while the
  job writes. The BFF would also have to keep one open per Analysis between polls, on every instance that serves the
  Analysis. The documents that an instance does keep between polls are a cache that it may lose
  ([`frontend-framework.md`](frontend-framework.md)).
- **Returning the whole projected stream on every poll.** The browser would replace its list by line id and hold no
  cursor, and a change to the projection would reach every open tab on the next poll. It lost because the response grows
  with the length of the run, and a case analysis runs for hours.
- **Drawing each sub-agent's lines inline in the parent's stream.** One stream would need no cards and no second read.
  With several sub-agents working at once their lines interleave, and every line would need a label naming its sub-agent
  for the reader to regroup by eye what the card groups for them.
- **A separate protobuf message type for `GetThread` lines** (omitting the sub-agent card). A child's own stream still
  needs the user turn for each instruction, the narration, the tool rows, and the line for an attempt that did not
  finish. Defining a second almost-identical union would duplicate every future stream change; throwing on the client if
  a card ever appears inside a child's stream enforces the single-level delegation rule without duplicating the schema.
- **Echoing a sent turn in the browser until a poll carries it.** The turn would appear the instant the curator presses
  `Enter`, and the composer would be free for a second message during the send. The browser would then hold a turn that
  no poll carried, would have to retire it when its stored twin arrives, and would have to take it back when the send
  fails. With the turn readable from storage as soon as `Steer` returns, the echo would cover only the round trip of one
  call.
- **Refusing a steer while a tool call is running.** The composer would tell the curator to wait or to stop the run
  first. Pi queues an input behind the current round of tool calls, so there is nothing to refuse, and a curator who has
  thought of a correction can send it when they think of it.
- **Structured fields on `SteerRequest`** (such as a pathogenicity tier or ACMG code alongside the prose). Beyond
  creating a second, divergent home for values that belong in the working document, a tag vocabulary is its own drift
  surface, and a parser's failure mode is a silent misparse rather than a refusal.

## Open questions

- **Opening a long sub-agent conversation in a pane instead of inline.** Expanding a sub-agent card renders its
  `GetThread` stream inline inside the coordinator's stream, which keeps the sub-agent's work next to the delegation
  that started it without introducing another tab type. If sub-agent transcripts grow too long for inline reading,
  opening the conversation as a tab in the document pane area ([`document-pane.md`](document-pane.md)) can reuse the
  same `GetThread` RPC without a wire change.
- **How long a turn that was not delivered stays under the stream.** It has no entry, so it has no place among the
  lines, and it stays beneath them as the conversation goes on
  (§[A turn that could not be delivered](#a-turn-that-could-not-be-delivered)). Whether it leaves the view once a later
  turn was delivered, or when the curator dismisses it, is not decided.
- **Rendering agent thinking blocks.** The projection drops the model's thinking, showing only prose narration and tool
  calls. An assistant entry holds its thinking blocks, so drawing them is an additive change to the stream if curators
  need to inspect the model's intermediate reasoning.
