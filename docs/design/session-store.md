# Design: the session store

**Related:** [`agent-harness.md`](agent-harness.md) (the agent loop that writes the transcript, and the hatch its
storage calls cross); [`sandbox-worker.md`](sandbox-worker.md) (the worker that holds the lease, and the dispatcher's
wake route); [`rpc-authorization.md`](rpc-authorization.md) (the callers an rpc can admit); [`services.md`](services.md)
(the pattern every data-plane service follows); [`migrations.md`](migrations.md) (how the tables and their grants reach
the database); [`conversation-view.md`](conversation-view.md) (what the workbench draws from a transcript);
[`data-retention.md`](data-retention.md) (where case content is kept, and erasure);
[`infrastructure.md`](infrastructure.md) (the database audit log and the alert policies).

## Overview

The agent loop of an Analysis runs inside the sandbox job, on the Pi Durable library
([`agent-harness.md`](agent-harness.md#who-does-what)). The library commits every step of a run to a storage backend
before it shows the step to anyone: a model response, a tool result, a queued message. A process that dies in the middle
of a run can therefore be replaced by another one, which opens the same storage and continues from the last commit.

The library assumes one long-lived process with a local disk, and Themis has neither. An execution of the sandbox job
lasts as long as the agent has work, and its disk disappears when it ends. The web tier is a different service, and it
has to read the transcript while the run is going. Nothing runs for an Analysis that is idle. So Themis has to supply
what the library leaves to its host: a place to keep the transcript, the guarantee that only one worker writes it at a
time, and the start of a worker when a message arrives for an Analysis that nobody is running.

This doc designs all of these. The transcript is stored in Themis's Postgres database, in tables that follow the layout
of the library's own SQLite backend. The sandbox job gets no database login, because one compromised job could then read
every Analysis's transcript. The tables sit behind a data-plane service, the **session store**, which holds the only
login for them and confines every call to the Analysis that the caller's session token resolves to. The service takes
typed operations and never SQL text, because SQL that a caller wrote can undo any confinement the database applies to
it.

One worker at a time is enforced with a **writer lease** per Analysis and a counter, the **epoch**, that rises each time
a worker takes the lease. Every call that a writer makes carries its epoch, and the session store refuses a call whose
epoch is out of date. A worker that was replaced therefore fails loudly on its next write.

A message from a curator is stored as an **inbound message**. In the same call, the session store enqueues a
**wake-up**: a Cloud Tasks task, delivered to the dispatcher, that asks whether this Analysis needs a worker. The
session store answers that question from the lease and from what is stored, and the dispatcher starts an execution of
the job when the answer is yes.

A wake-up can be lost, and a worker can die in the middle of a run while no message is waiting. So a scheduled **sweep**
asks the same question every five minutes, for every Analysis that has work and no worker. The sweep is what restarts a
run whose worker died. It also measures how long an Analysis has waited, which is what the deployment's alert reads.

```mermaid
flowchart LR
    browser[Browser] --> web[Web tier]
    web -- "append a message, read the transcript" --> store[Session store]
    store --> db[("Postgres, schema session_store")]
    store -- "enqueue a wake-up" --> tasks[Cloud Tasks]
    tasks -- "deliver" --> dispatcher[Dispatcher]
    scheduler[Cloud Scheduler] -- "sweep, every five minutes" --> dispatcher
    subgraph job[Sandbox job]
        harness[Harness] -- "the harness's hatch" --> worker[Worker]
    end
    dispatcher -- "does this Analysis need a worker?" --> store
    dispatcher -- "start an execution" --> job
    worker -- "reads, commits, messages, lease" --> store
```

## Background

### What Pi Durable stores

Pi Durable is a TypeScript library, and the process that runs its loop is the **harness**
([`agent-harness.md`](agent-harness.md)). The harness talks to its storage through one interface, which the library
calls `Storage`. It has about seventeen methods: reads of a record by id, scans over a range, and a single method that
writes. The library ships a test suite, the **conformance suite**, that any implementation of the interface can run to
check itself.

One storage holds everything the library keeps for one session. The library stores five kinds of record and writes them
in commits. The rest of this doc uses the library's names for the five kinds and for a commit.

- A **conversation** is one thread of messages with the model. A session has a root conversation and one further
  conversation for each sub-agent.
- An **entry** is one transcript record of a conversation, such as a user message, a model response or a tool result. An
  entry never changes once it is written, and entry ids rise in the order of creation.
- A **task** is a unit of work in flight, such as one model request or one tool call. The library stores its state so
  that another process can resume it.
- A **submission** is an input handed to a conversation, together with the request id it came with and what became of
  it.
- A **document** is a small piece of JSON that changes over time. The library stores it as a full value, the base,
  followed by deltas. A document has an address: its kind, the session, conversation or task it belongs to, and for some
  kinds a key. Two documents matter for display. The document `pi.live` holds the answer that is being streamed and the
  output of the tools that are running. The document `pi.inbox` holds the inputs that wait behind the current run.
- A **commit** is one atomic batch of writes of these records. Every commit has a sequence number, and the numbers only
  rise.

Three properties of the library shape this design. The first is that it does no locking across processes: its
documentation says that one process writes a storage at a time. The second is that it treats any error from the storage
as fatal for the harness. It retries nothing at that boundary, and it expects the storage to retry its own transient
failures. The third is that its API is declared experimental and changes between releases, so Themis pins one exact
version ([`agent-harness.md`](agent-harness.md#upgrading-the-library)).

### What Themis has to build it from

A run executes in the sandbox job, a Cloud Run job that the dispatcher starts and that exits when the agent has no work
left. Inside it, the sandbox worker holds the Analysis's session token and does everything that needs a credential. The
harness runs beside it in a sandbox of its own, with no credential and no network
([`agent-harness.md`](agent-harness.md#where-the-loop-runs)). Its only way to reach a Themis service is a gRPC hatch
into the worker ([`agent-harness.md`](agent-harness.md#the-harnesss-hatch)).

The worker holds no database credential. It calls data-plane services, and each of those resolves the worker's session
token to an Analysis, its Project, its data scope and its ClinVar mask ([`rpc-authorization.md`](rpc-authorization.md)).
The web tier and the auth service each have a database login of their own, and every login is audited
([`infrastructure.md`](infrastructure.md#audit-logging)).

Themis runs one other Cloud Tasks lane, the queue that carries paper conversions to the convert worker
([`evidence-fulltext.md`](evidence-fulltext.md)). Starting an execution of the sandbox job is the dispatcher's task
([`sandbox-worker.md`](sandbox-worker.md)).

## Non-goals

- Several writers for one Analysis. The library allows one, and the lease exists to enforce that.
- A Postgres backend for Pi Durable that other hosts could use. The storage package and the service are shaped by
  Themis's trust boundaries, and half of the backend runs behind an rpc for that reason.
- Pushing changes to the browser. The workbench polls, and the library offers a second process no way to follow a
  session that another process writes.
- How long a transcript is kept. [`data-retention.md`](data-retention.md) decides that. This doc only makes sure that
  erasing an Analysis erases its transcript.

## Design

The flow is easiest to follow from one input. A curator sends a steer to an Analysis whose last run ended an hour ago,
so no worker is running. The session's row is at epoch 7 and sequence number 412.

```mermaid
sequenceDiagram
    participant B as Browser
    participant W as Web tier
    participant S as Session store
    participant T as Cloud Tasks
    participant D as Dispatcher
    participant J as Worker and harness
    B->>W: Steer(text, request id r-19)
    W->>S: AppendInbound(steer, r-19)
    S->>S: store the message
    S->>T: enqueue a wake-up
    S-->>W: stored
    W-->>B: accepted
    T->>D: deliver the wake-up
    D->>S: does this Analysis need a worker?
    S-->>D: start (no live lease, one unread message)
    D->>J: start an execution
    J->>S: take the lease, as execution e-52
    S-->>J: epoch 8
    J->>S: ReadInbound
    S-->>J: steer r-19
    J->>S: Commit(user entry, epoch 8, sequence 412 to 413)
    J->>S: AckInbound(r-19, epoch 8)
```

The browser's next poll returns the steer as a queued message, and a later poll returns it as an entry of the transcript
once the worker has committed it. The sections below take the pieces in the order in which the argument needs them: what
is stored, who implements the library's rules, what the service accepts and from whom, and then the lease, the messages,
the wake-up with its sweep, and the exit.

### Session storage

The obvious storage is one that the library ships. It comes with backends for memory, a SQLite database, a directory of
JSONL files and IndexedDB, and its SQLite core also runs in Cloudflare Durable Objects. A SQLite file on the job's disk
would need no code from Themis.

Every one of those backends is local to one machine. The job's disk disappears with the execution, so a file on it
cannot be the record of a run that a later execution resumes. The web tier is also a different service, which has to
read the transcript while the run is going. Cloud Storage does not help, because an object there is replaced whole: it
can hold neither a SQLite file that is written a page at a time nor a log that is appended to. The library expects a
host in this position to implement `Storage` itself.

Themis implements it over its Postgres database, the Cloud SQL instance in Australia that holds the Analysis rows, with
one **session storage** per Analysis, keyed by the Analysis id. The tables follow the library's SQLite backend, which
keeps the mapping to the library's records direct, and they live in a schema of their own, `session_store`, because they
are created, owned and granted together ([`migrations.md`](migrations.md#one-shared-migration-sequence)).

```
Analysis row                         written by the web tier
└── session row                      one per Analysis: id and sequence counters, the token of the last
    │                                commit, the lease with its holder and the epoch, the storage format,
    │                                the earliest timer, the count of starts, the outcome of the last worker
    ├── inbound messages             a kickoff, a steer or an interrupt, each with its request id and
    │                                whether it is unread, delivered or failed
    └── record ids                   the kind of record that each id belongs to
        ├── conversations
        ├── entries
        ├── tasks
        ├── submissions
        └── documents
            └── document revisions   one base or one delta for each stored version
```

The figure's nesting is the tables' references, and two properties of the design rest on them
([`0024_session_store.sql`](../../themis/migrate/migrations/0024_session_store.sql)).

The first is the library's single id space. A session's conversations, entries, tasks, submissions and documents draw
their ids from one counter, and the library relies on an id meaning one record. The storage package checks that before
it sends a commit (§"The storage package"), and the service stores what a harness sends, so a harness with a fault could
send an entry under the id of a task. The tables refuse it. Every record's row refers to a row of the record ids table
by its id and its kind together. A record therefore cannot be stored without an id row, and it cannot share an id with a
record of another kind, whatever the commit says.

The second is erasure. The session's row refers to the Analysis row, every other table hangs from the session's row
along the figure's lines, and each of those references deletes its rows with the row it refers to. Deleting the Analysis
row therefore deletes the whole transcript in the same statement, and no transcript can exist for an Analysis that does
not. The repository has no tool for an erasure. An operator does it by hand, connected with the rights of the role that
owns the tables, since no service's login may delete an Analysis row. The session's resolution record, the
`session_context` row, refers to the Analysis row without a cascade, so the operator deletes that row first and the
Analysis row second ([`data-retention.md`](data-retention.md#erasure-works-on-whole-analyses)).

A record's payload is stored as `text` that holds JSON. The obvious column type is `jsonb`, which Postgres can index and
validate. It refuses one thing that a transcript contains. A tool result is whatever a command printed, and a command
that prints a binary file prints NUL bytes. In JSON a NUL byte is written as the escape `\u0000`, and `jsonb` rejects a
value with that escape. A `text` column stores the six characters of the escape as they are. The cost is that the
database cannot look inside a payload, and nothing in this design asks it to: every read is by id or by a range of ids.

Streamed state reaches the storage later than it reaches the harness's memory. The harness updates `pi.live` many times
a second while the model streams an answer, and the library writes those updates to storage at most about once a second
in its default settings. A crash loses that last window of a partial answer. The workbench polls every few seconds, so
the delay is not visible there.

That rate is also the write load, and it has not been measured for a Themis run. While the model streams or a tool
prints, the library stores progress about once a second for each conversation that is running, and up to eight
sub-agents run beside the root conversation. Each of those writes crosses the harness's hatch, one rpc and one database
transaction, and each is copied into the audit log (§"The audit log"). The library sends the commits that queue up
behind a slow write together in one call. That bounds the number of calls and not the size of one, which the storage
package bounds itself (§"The storage package"). The library's documentation suggests longer progress intervals for a
host whose storage is remote, and that setting is the first remedy if the load turns out to matter.

### The storage package

The library's rules for a storage are more than "store these rows". Before a commit is stored, the storage has to check
it: each new id must be unused across all kinds of record, a delta must follow the document version that is stored, and
a document address may have only one live document. Ids and sequence numbers come from the storage. Reading a document
means replaying its deltas over its base. A scan of a conversation that was forked from another has to include the
entries it inherited.

These rules could live in the service or in the caller. They live in the caller: a TypeScript package,
[`packages/session-storage`](../../packages/session-storage), implements `Storage` and owns every rule of the library.
The harness and the web tier share it, because the web tier needs some of the same rules. It reads documents, and
turning a stored document into its current value means replaying the library's delta format, for which the library
publishes TypeScript code. A service that owned the rules would have to reimplement that format in Python and keep it in
step with a library that changes without notice. With the rules in one TypeScript package, a change in the library lands
in one place, and the service's interface changes only when the layout of the tables does.

Keeping the rules in the caller has a consequence for every reader. The service checks who writes and under which epoch.
It does not check what a commit contains, so it stores whatever a harness sends. A harness that a fault in one of its
dependencies has taken over could store a document whose deltas fit no version, or a base of a hundred megabytes. The
web tier reads those rows and replays them with this package, in the process that can derive the session token of every
Analysis. Stored rows are therefore untrusted input to the web tier, and the read that returns them is bounded for that
reason (§"What the web tier reads").

The package allocates ids and sequence numbers itself. The library asks its storage for a fresh id for every record it
creates, and the obvious implementation forwards that request to the service. A model response with four tool calls
creates an entry and four tasks, so that would be at least five round trips through the hatch, the worker and the
service before the commit itself. The counters live on the session's row instead. The package reads them when it opens
the storage, advances them in memory, and writes the new values back with each commit. That is safe because one process
writes a storage at a time: nobody else can advance the counters between the read and the write, and the condition on
the write (§"Typed operations") catches the case in which somebody did.

The package also bounds the size of a write. While one storage call is in flight, the library collects every commit that
it admits, and it then sends them together as one `commit()` call. Such a group has no bound on its size. Suppose a
model reply asks for four `read` calls on images. The harness scales each image down to about 2 MiB of encoded text
before it stores the result ([`agent-harness.md`](agent-harness.md#the-harnesss-hatch)). All four results are admitted
while an earlier write is on its way, so the library sends them as one call of about 8 MiB. The harness's hatch receives
a request of at most 4 MiB (§"Typed operations"), so that call would be refused if it were sent as one rpc. No retry can
help, so the harness would fail. The next harness would run the four reads again, because a read is safe to run twice,
and it would produce the same group. That would repeat until the library gave the four calls up at its restart limit
([`agent-harness.md`](agent-harness.md#what-a-crash-does-to-a-run)).

So the package splits one `commit()` call into several `Commit` rpcs by size, and each rpc is atomic by itself. The
library's storage contract allows this: a call may fail after a prefix of its commits has been stored, and a reader who
looks between two of the rpcs sees a state that the library could have reached commit by commit. When the package checks
a later part of a group, it checks it against the stored state with the earlier parts applied.

The size is a budget in bytes that the caller states when it opens the storage. The package cannot know the message
limit on its caller's path to the service, so the budget has no default. One rpc holds a whole number of the library's
commits, and a single commit above the budget is sent alone. The split therefore helps only if the largest single commit
fits the limit. The harness sees to that with the size of a stored image and with the worker's bound on the text of a
tool result, and it sets the budget between the largest single commit and the hatch's limit
([`limits.ts`](../../apps/harness/src/limits.ts)).

The package reaches the service through a port, which is the generated client of `SessionStore` cut down to the rpcs
that the package calls. The package creates no transport. The harness passes in a client over its hatch
([`agent-harness.md`](agent-harness.md#the-harnesss-hatch)), and a test passes in a fake.

The package runs the library's conformance suite in CI over an in-memory fake of the service, which the package ships
for its own tests and for the harness's and the web tier's ([`testing`](../../packages/session-storage/src/testing)).
The suite runs twice. The second run gives the fake one byte of room for a reply and the storage one byte of budget for
a commit, so the fake cuts every reply after its first item and the storage sends every commit of a group as an rpc of
its own. Each case of the suite then also passes through the paged reads and the split write. The suite is strict in a
way that matters for upgrades: it asserts exact values, such as the id that the first allocation on an empty storage
returns, and exact fragments of error messages.

A fake tests the package's half of the backend and leaves the half behind the rpc to the service's own tests (§"Typed
operations"). Those two suites share no case, so a rule on which the fake and the service disagree would pass both. A
second CI job therefore runs the conformance suite, and the package's own storage cases, against the service itself: the
servicer behind its auth interceptor, over the Cloud SQL backend on a throwaway Postgres that carries the committed
migrations. The service's test support serves it and creates a session with a held lease for each case
([`storage_package_rig.py`](../../themis/services/session_store/tests/storage_package_rig.py)), and the package reaches
it over gRPC ([`over-service.test.ts`](../../packages/session-storage/src/over-service.test.ts)). The suite runs twice
there too, the second time against a service whose replies have one byte of room. A maintainer runs the same job on a
laptop with one command ([the package's README](../../packages/session-storage/README.md#tests)).

This package is the part of the design with the most code that depends on the library's internals: the shapes of the
records, the base-and-delta document store, fork ancestry in entry scans, and the checks before a commit. The library's
documentation opens with a warning that the API changes without notice, and its own SQLite backend is on its third
schema version. A change in the storage contract can land on the package, on the service's interface and on the table
layout at once. What bounds that risk is an exact pin of the library's version, a conformance suite that fails in CI
when the package and the library disagree, and the choice to keep the library's rules out of the service, so that most
changes stay inside the package. The library's record formats also only move forward, which constrains a rollback
([`agent-harness.md`](agent-harness.md#upgrading-the-library)).

### Typed operations

The session store is a Python gRPC service of the usual kind
([`themis/services/session_store`](../../themis/services/session_store), [`services.md`](services.md)), with the
interface `SessionStore` in [`session_store.proto`](../../schema/proto/themis/rpc/session_store.proto). It is the only
holder of a database login with rights on the schema.

The service exists because of what a database login in the job could reach. The obvious way to give the harness a
Postgres storage is to give the job a login and let the storage package speak SQL. A login is not bound to one Analysis,
though. Every execution of the job runs under the same service account, so every execution would hold the same login,
and one compromised job could read the transcript of every Analysis in the deployment. What the job reads from Themis's
other services is scoped by its session token, and the transcript is held to the same rule.

The next obvious design keeps the service thin: a proxy that verifies the caller and forwards the SQL text it is given.
Postgres can confine a connection to some rows with row-level security, which filters rows by a session setting or by
the current role. Forwarded SQL can change both back, with `set_config` or `RESET ROLE`, so the confinement would depend
on the proxy parsing the SQL well enough to refuse those. The interface therefore carries operations and no SQL:

- typed reads: a record by id, a scan over a range of ids in pages, a document's base and deltas;
- a read of the stored state that a commit has to be checked against;
- one write, `Commit`, which stores a list of row changes atomically;
- the calls for inbound messages, the lease, the wake decision and the sweep, which later sections describe.

No request carries an Analysis id. The service reads the Analysis from the session that the caller's verified token
resolved to, and it puts that id into every key it touches. A caller with the token of one Analysis has no argument with
which to ask for another. The sweep's call is the one exception, because it is about no single Analysis (§"Who may
call").

The service's own rules are few: the lease, the condition on a commit, what becomes of an inbound message, the wake
decision, and what a read returns. Each is written once, as a function that runs inside one transaction of a storage
port, and the port has two backends, Cloud SQL and memory
([`themis/services/session_store`](../../themis/services/session_store), [`services.md`](services.md)). One suite of
tests runs the service over each backend, the Cloud SQL one on a Postgres that carries the committed migrations, so the
memory backend, which the service runs with in fixture mode, is held to the behaviour of the deployed one
([`themis/services/session_store/tests`](../../themis/services/session_store/tests)). The durations and bounds that the
rules run with are constants of the service, each with its reason beside it
([`settings.py`](../../themis/services/session_store/settings.py)). This doc gives their values only in examples.

A stateless service is enough, and the reason is again that one process writes. The library's SQLite backend reads the
stored state, checks the commit in memory and writes it, all inside one database transaction. Carried across a service,
that transaction would stay open over several rpcs and pin a database connection for each running job. With one writer
the reads can be ordinary separate calls, because nothing else can change the session between the reads and the write.

That argument holds only while the writer really is alone, so the write checks it. `Commit` carries the sequence number
that the writer last saw and the sequence number that this commit creates, and the claim that the worker sends the call
under carries the worker's epoch (§"One writer per Analysis"). The service applies the changes only if the session's row
still has that epoch, the lease of that epoch has not been released, and the row is at that last sequence number. It
checks all three in the same transaction as the changes.

A commit also has to be safe to send twice. The library treats every storage error as fatal, so a dropped connection to
the session store would otherwise cost a whole execution. The storage package therefore retries a transient failure
itself. A write whose response was lost may or may not have been applied, and the retry has to be answered "stored" in
the first case without being written again.

The obvious test reads that from the condition. A retry that finds the session at the very sequence number its own
commit creates, under its own epoch, would conclude that its first attempt was stored. The test breaks because two
storages can write under one epoch. A harness closes its storage before its worker asks for the release, and it opens a
new storage when the release is refused for an unread message (§"How a worker exits"). A request of the closed storage
can still arrive after that. The new storage has then read the counters as they were before that request, and its first
commit runs over the same sequence numbers with other changes. By the test, that commit would be answered "stored" and
dropped.

So the writer names each commit. Every `Commit` carries a token that the storage package chooses for it, a random value
that no other commit of the session carries, and the session's row keeps the token of the last commit that was applied.
A request under the session's epoch with that token is the retry of that commit: the service answers "stored" and writes
nothing. A request with any other token is a new commit, and the condition above decides it.

```
the session's row:      epoch 8, sequence 412

Commit(epoch 8, saw 412, creates 413, token t-41)   applied; the row is at 413 and keeps t-41. The response
                                                    is lost on the way back.
Commit(epoch 8, saw 412, creates 413, token t-41)   the retry. Its token is the row's, so the answer is
                                                    "stored" and nothing is written twice.
Commit(epoch 8, saw 412, creates 413, token t-77)   a second storage of the same worker, which read the
                                                    counters at 412. Refused: the row is at 413, and the
                                                    token is not the row's.
Commit(epoch 7, saw 409, creates 410, token t-12)   a worker that was replaced. Refused: the epoch is 8.
```

A refusal on the epoch, on a released lease or on the sequence number tells the storage package that it is no longer the
session's writer. The storage then sends no further commit, the library fails the harness, and the harness stops without
opening the session again. When the retries of a call run out instead, the package reports that the service did not
answer, with the same end: the library fails the harness, and the execution ends without releasing its lease (§"What
happens when a step fails").

The package has to tell a failure worth a retry from a verdict, and the status code alone does not say which it has. The
platform in front of the service answers under the same codes as the service. So the service marks each status that it
wrote itself, such as the refusal of a stale epoch
([`themis/common/authored_status.py`](../../themis/common/authored_status.py)). The package gives up on a marked status
and retries one without the mark. A failure of the database is answered without the mark for that reason: the service
could not run the transaction, which says nothing about the commit. One marked status asks its caller for a repeat all
the same, which is the answer of `AppendInbound` when the message is stored and its wake-up was not enqueued (§"Waking a
worker").

The service costs one more network hop on every commit, after the hop from the harness to the worker. In return the jobs
hold no database connections. The database tier admits a fixed number of connections
([`infrastructure.md`](infrastructure.md#what-differs-between-dev-and-prod)), and a connection for each running job
would grow with the number of concurrent runs. The session store's connections are bounded by its number of instances
and the pool of each, whatever the number of runs. That bound is not yet sized against the tier: the pools of the
services that hold a login add up to more connections than the tier admits (§Open questions).

The order of a deploy has a consequence for the service. A deploy rolls every service to its new revision before it runs
the migrations ([`migrations.md`](migrations.md#how-it-runs)). On the deploy that first brings the session store, the
service therefore starts before its tables exist, and its calls fail until the migration step has run. Nothing can stand
in for a missing table, so the calls fail loudly, and an Analysis cannot be created in that window.

A deploy also meets executions that are running. An execution of the job can last up to five hours, and it keeps the
image it was started with. For that long after a deploy, harnesses of the previous build call the new revision of the
service. If the new revision dropped an rpc or changed a table in a way that the previous harness cannot work with,
every such harness would fail on a storage error in the middle of its run. The service therefore keeps serving the
interface of the previous harness across a deploy. A change that would break it is split, and the old interface is
removed in a later deploy, after the last execution of the old image has ended. The opposite case, an old harness that
opens storage which a newer one has written, is refused at the lease (§"One writer per Analysis").

The size of a message has a consequence as well, and it differs by direction. gRPC bounds a message at its receiver, at
4 MiB unless the receiver says otherwise. A commit travels as a request, and the first receiver on its path is the
harness's hatch, which keeps that default. The harness is built to stay below it: it scales an image down before it
stores a tool result ([`agent-harness.md`](agent-harness.md#the-harnesss-hatch)), and the storage package splits a group
of commits (§"The storage package"). The service behind the hatch would receive a larger request
([`settings.py`](../../themis/services/session_store/settings.py)), and no writer sends one, because the hatch is the
tighter bound on the path of a commit.

Replies are larger. The service bounds a page of a scan so that it stays under 4 MiB, unless its first row alone is
larger, and a transcript reply has two such bounds, one for its paged parts and one for its inbound messages (§"What the
web tier reads"). The readers therefore raise the limit on what they receive: the harness on its hatch, and the worker
on its channel to the service, whose replies it passes on. The web tier's client sets no limit on a reply.

#### A document is read from what the reader holds

The obvious read of a document returns its newest base and every delta after it, and the reader replays the deltas over
the base. That reply is small for as long as bases are frequent, and for one document they are not. The library's
specification (`docs/spec.md` in its package) lets each kind of document decide when a change is stored as a base, and
`pi.live` takes a base only when nothing runs, which means that no model response is being generated and no tool is
running (§8.2 there). While anything runs, every change to `pi.live` is a delta. The specification also keeps a storage
from shortening the chain: a storage stores the base or the delta that it is handed and never makes a base of its own
(§3.5).

Take a `shell` call that streams its output for thirty minutes. The library stores the progress of `pi.live` about once
a second, so at the end the newest base is thirty minutes old and about 1,800 deltas follow it. Two readers meet that
chain. The workbench polls every few seconds, and each poll would receive the base and every delta again, in a reply
that grows for as long as the command runs. The other reader is the next harness. If the worker dies during the call,
the harness of the following execution reads `pi.live` to learn which tool calls were cut off. A chain too large for one
message would fail that read, and it would fail in the same way in every later execution.

So a read states what the reader already has. The reader gives the sequence number of the last revision that it
replayed, and the reply holds the deltas after that number. If a base newer than that number is stored, the reply holds
that base and the deltas after it, and the reader drops what it held. A reader that holds nothing gives no number and
gets the newest base with the deltas after it.

The service also bounds the size of one reply. A reply that stops short says so, and the reader asks again from the last
revision that it received, so a chain of any length arrives in pages. The storage package is the reader in both places,
in the harness and in the web tier (§"What the web tier reads"). The cost is that a reader which wants small replies has
to keep the replayed document between two reads. A reader that kept nothing still gets a correct answer, as the whole
chain in pages.

### Who may call

The service is built through the authorization interceptor that every data-plane service uses, so each rpc declares the
callers it admits and an rpc that declares none is denied ([`rpc-authorization.md`](rpc-authorization.md)). The table
gives each admitted caller and the rpcs its role needs.

| Caller                               | Presents                                                         | May call                                                                                                      |
| ------------------------------------ | ---------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------- |
| The sandbox worker                   | Its session token, calling as the worker in its session          | The typed reads, `Commit`, `ReadInbound`, `AckInbound`, the lease calls, and the record of why a start failed |
| The web tier                         | The Analysis's session token, in a claim that it calls as itself | `AppendInbound`, `FindInbound` and the read of a transcript                                                   |
| The dispatcher (`CALLER_DISPATCHER`) | The Analysis's session token, in a claim that it calls as itself | The wake decision                                                                                             |
| The dispatcher, on a sweep           | No session token: its verified account is the whole admission    | The list of the sessions that have work and no live lease                                                     |

The harness's storage calls arrive as the worker's. The harness holds no credential, so its calls cross its hatch, and
the worker forwards each one with the session token added ([`agent-harness.md`](agent-harness.md#the-harnesss-hatch)).

No rpc of the service admits the agent's guest. Code that the model wrote runs in the guest, and the guest reaches
Themis's services only through the agent's hatch, whose allowlist is generated from the rpcs that admit the agent
([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md)). Since no session store rpc admits it, the transcript, the lease
and the inbound messages are out of the reach of model-written code, both at the hatch and at the service.

The web tier and the dispatcher both act for an Analysis without being inside its session. Each derives the Analysis's
session token from the session id and presents it in its claim. The web tier derives the same token for its calls to the
sheaf service, and the dispatcher derives it to hand to the execution it starts. The interceptor resolves the token, and
the service scopes the call to the Analysis it resolved to, in the way the sheaf service learns which repository a call
from the web tier is for. On every rpc but one, a call from either that carries no session token is refused, because no
request field could say which Analysis it means.

The dispatcher's admission is narrow on purpose. It may ask whether an Analysis needs a worker, and it may read neither
a transcript nor a message.

The exception is the rpc that the sweep calls (§"Waking a worker"). The sweep asks which Analyses have work and no
worker, and that question is about no single Analysis, so no session token could scope it. The rpc admits the dispatcher
calling as itself. Its verified account is the whole admission, and a session token sent along changes nothing. The rpc
returns what the sweep needs and nothing more: the id of each such session, and the time since which its Analysis has
had work without a live lease, a page of sessions at a time. It returns nothing that a transcript or a message contains.
The dispatcher still asks for the decision on each listed session with that session's token, as it does for a wake-up.

The list widens the dispatcher's reach by little. The dispatcher can already derive the token of any session whose id it
has, and start an execution for it. What the list adds is the knowledge of which sessions are waiting.

As on every rpc, the operator account is admitted by the rule, and whether a person can act as that account in an
environment is decided by IAM.

### One writer per Analysis

The library's documentation says that one process writes a storage at a time and that the library does no locking across
processes. A hosted agent platform would give that guarantee with a queue that hands each piece of work to one worker.
Here it has to come from the storage itself, because the storage is the one place that every writer passes.

The session's row holds a lease and an epoch. The lease has an expiry time and names its holder, which is the execution
of the job that took it. A worker asks for the lease after it has restored the workspace, and each grant raises the
epoch by one. The worker renews the lease while it runs, and it releases the lease when it exits in an orderly way
(§"How a worker exits").

The lease and the epoch do different jobs. The lease tells the rest of the system whether a worker is alive: a lease
that is neither renewed nor released expires, and the Analysis then counts as having no worker (§"Waking a worker"). The
epoch protects the transcript from a worker that is wrongly believed dead. Suppose worker A holds the lease at epoch 8
and stalls for longer than the lease lasts, for example because the platform froze its container. The lease expires, a
new execution is started, and worker B takes the lease at epoch 9. Then A wakes up and goes on with a commit, which
arrives under epoch 8. The session store refuses it. The library treats the refusal as fatal, the harness fails, and A
ends. A never gets to continue with a view of the session that B has since changed.

#### The epoch is checked on every call of a writer

The session store checks the epoch on each commit, each acknowledgement of an inbound message, each renewal and the
release, and it refuses a call whose epoch is not the current one.

Checking the commit alone looks sufficient, because the commit is what changes the transcript. It leaves the
acknowledgement open. Suppose A, before it stalled, had read a steer with the request id r-20. After B took over, A's
commit of that steer is refused. If A's acknowledgement of r-20 were accepted all the same, the message would count as
taken although no writer had stored it, and B's harness would never read it. The curator's steer would be gone without
an error anywhere. With the epoch checked on the acknowledgement as well, r-20 stays unread, and B's harness hands it to
the library.

The epoch travels in the caller's claim, the metadata in which a caller of a data-plane service says what it calls as
and for which session ([`rpc-authorization.md`](rpc-authorization.md#the-session-store)). No request has a field for it.
The worker puts the epoch that it was granted into the claim of each call it sends, and that covers the harness's
storage calls, which reach the session store through the worker's forwarder
([`agent-harness.md`](agent-harness.md#the-harnesss-hatch)). The epoch of a call is therefore a fact about the execution
it came from, set on the trusted side. A harness with a fault cannot write under another worker's epoch, because nothing
that it sends says which epoch it means. A call of a writer that arrives with no epoch in its claim is a fault of the
worker's code, and the service answers it as one.

The epoch alone does not say that the caller still holds the lease, because a release leaves the epoch as it is. A
commit or an acknowledgement that arrives under the session's epoch after its holder released the lease is refused as
well. The worker has given the session up, and nothing is written to it until the next grant. The retry of the last
commit that was applied is the one call that is still answered, with "stored" (§"Typed operations"), because the release
changed nothing about that commit.

#### An expired lease cannot be renewed

The obvious rule lets a worker renew for as long as its epoch is the current one. Nobody has taken over, so nothing
seems lost by letting it carry on.

The rule breaks on what an expiry has already told everyone else. Once a lease has expired, the session store has told
the rest of the system that the Analysis has no worker, and the system may have acted on that. Take worker A again, with
a lease that expired at 14:02:00. At 14:02:30 the session store answers that the Analysis needs a worker, and an
execution is started, which spends the next minutes on its restore. At 14:03:00 A recovers and asks to renew. If the
renewal were granted, the lease would be live again under A. Worker B would finish its restore, find a live lease, and
exit, and which of the two serves the Analysis would depend on how long A happened to stall.

So an expiry is final. The session store refuses the renewal of a lease that has expired, also when no other worker has
taken it. A worker whose renewal is refused ends its execution, and the worker that was started for the expired lease
takes over at the next epoch. The cost is that a worker which stalled past its expiry is ended although it had
recovered, and its run waits for the start of another execution.

Between the expiry and the refused renewal, A's epoch is still the current one, so a commit that A sends in that window
is stored. That is safe. No other worker has taken the lease yet, so nothing else has written to the session, and B
later opens the storage with that commit in it.

#### The holder makes a take and a release safe to repeat

A response can be lost on the way back, and the worker then sends its call again. If the lease did not name its holder,
the session store could not tell that second call from the call of a second worker.

Consider the take first. Execution e-52 asks for it, the session store grants it at epoch 9, and the response is lost.
Without a holder on the row, the retry finds a live lease and is refused. The worker exits, and the Analysis waits a
whole lease for a worker that holds it and has gone. With the holder on the row, the session store sees that e-52
already holds the lease and answers the retry with the same lease at the same epoch.

The release has the same problem in reverse. Execution e-52 releases the lease, and the response is lost. A steer
arrives, finds no live lease, and its wake-up starts execution e-53. Then the retry of the release arrives. A release is
refused while a message is unread (§"How a worker exits"), so without a record of the holder the retry would be answered
"not released", and e-52's harness would open its storage again and carry on under a lease that it had given up. The
session's row keeps the last holder and whether it released. The session store therefore sees that e-52 released at
epoch 9 and answers "released" again, whatever has arrived since.

#### Two executions for one Analysis

Two executions can be started for one Analysis. The session store answers "start" a second time when the execution that
it started first has not reached the lease within the time allowed for a start (§"Waking a worker"). Both executions
then restore the workspace and both ask for the lease. The session store grants it to one. The other is told that the
lease is held elsewhere, and it exits before it has started a harness.

The second execution can also arrive after the first has finished. Suppose execution e-52 took the lease, answered the
curator's steer, and released the lease with nothing unread. Execution e-53, started for the same steer, then finishes
its restore and asks for the lease. No lease is live, so a rule that only looked at the lease would grant it. The grant
would raise the epoch and start a harness that has nothing to run. It would also clear what e-52 recorded about its end,
such as a final push that failed, before a curator had seen it (§"How a worker exits").

So the session store grants the lease only to a worker that has something to do. When no lease is live and the Analysis
has no work in the sense of §"Waking a worker", the answer to a take is "no work". Nothing on the session's row changes,
and the worker exits as the loser of a race does.

#### The storage format of an older harness is refused

The lease also keeps an old build of the harness away from storage that a newer one has written. The library's record
formats only move forward: storage that a newer version has written is not meant to be opened by an older one
([`agent-harness.md`](agent-harness.md#upgrading-the-library)). A deploy that upgrades the library does not end the
executions that are running, and an execution keeps the image it was started with.

Suppose a deploy brings a new version of the library while execution e-60 of the previous image is still in its start.
Execution e-61, of the new image, is started for the same Analysis a little later, restores faster, runs a round of the
agent and releases the lease. A steer arrives. Then e-60 finishes its restore and asks for the lease. No lease is live
and a message is unread, so by the rules above it would get it, and its harness would open storage in a format that it
does not know.

So the session's row records the highest storage format that a lease on it was granted to. The format is a number that
the storage package declares for the version of the library it is built against. A worker states the format of its
harness when it asks for the lease, and the session store refuses a worker whose format is lower than the recorded one.
Execution e-60 is refused and exits. The Analysis still has work, and the next execution that is started for it runs the
new image.

The format is recorded at the grant and not at the first write. The service never reads what a commit contains, so it
could not tell the format of a write, and a harness that holds the lease may write at any moment. The web tier is
guarded by the same number, which every transcript read returns (§"What the web tier reads").

#### How long a lease lasts

How long a lease lasts is a trade-off. A dead worker's run waits for the lease to expire before anything restarts it, so
a long lease means a long silence after a crash. A short lease means that a worker which is alive but slow to renew
passes its expiry and is ended. The service chooses the duration and returns the expiry with each grant and each
renewal. The duration is a constant of the service ([`settings.py`](../../themis/services/session_store/settings.py)),
and its value is a starting one (§Open questions).

### Inbound messages

A curator's message has to reach a harness that may not be running, and that the web tier could not call if it were,
because a job accepts no connection. So the message is stored where the harness will look for it. An inbound message is
a kickoff, a steer or an interrupt, kept in a table of the session storage.

The web tier calls `AppendInbound` with the message and a request id. The call is idempotent on that id: a second call
with the same id and the same message stores nothing new. A creation or a steer that is sent twice, because a response
was lost or a curator's browser retried, therefore becomes one message. A second call that reuses the id for a different
message is refused, because answering it as stored would drop the second message without an error. The kickoff is the
first message of an Analysis, and the web tier appends it when the Analysis is created
([`agent-runtime.md`](agent-runtime.md)). The first `AppendInbound` for an Analysis also creates the session's row, so
the web tier needs no right in the `session_store` schema.

The Analysis row has to exist, since the session's row refers to it. A caller's token can resolve to an Analysis whose
row is gone: the Analysis was erased a moment ago, or the web tier appended before it had committed the row. The session
store then stores nothing and answers that the Analysis was not found. Repeating the call cannot help, so the web tier
does not. For a steer or an interrupt it answers the curator as for an Analysis that does not exist, and a creation
whose kickoff meets this answer fails.

The session store records when it stored each message. A worker can pick a message up minutes later, after an execution
has started and restored the workspace, and the stored time is the one at which the curator sent it. The web tier reads
it with the message (§"What the web tier reads").

The harness polls for inbound messages through its hatch, with `ReadInbound`. It hands a kickoff or a steer to the
library as a submission with the same request id, and then acknowledges the message with `AckInbound`. An inbound
message is **unread** until it is acknowledged. The submission is stored with a commit and the acknowledgement is a
separate call, so a crash can fall between the two. If the worker dies after the submission is stored and before the
acknowledgement, the next worker reads the message again and submits it again, and the library recognises the request id
and admits nothing twice.

The library deduplicates a conversation's submissions by request id, so an id of the web tier must never meet an id that
the harness makes up for a submission of its own. Every request id of the web tier carries one prefix, and no id of the
harness does ([`inbound.ts`](../../packages/session-storage/src/inbound.ts)).

An acknowledgement under an epoch that holds no lease is refused in the way a commit is, and the harness stops as a
writer that lost its lease does. A message that was already acknowledged with the other result, delivered where this
call says failed or the reverse, gets an answer of its own. The stored acknowledgement stays, and the service answers
that one exists. The two cases need different answers because the caller still holds its lease in the second, so the
harness logs it and goes on. A repeat with the same result succeeds and keeps the first reason.

A steer that arrives during a run joins the run after the current round of tool calls. An interrupt is not handed to the
library as an input. The harness aborts the root conversation and every sub-agent that is running, and then acknowledges
it.

Some messages cannot be handed to the library at all. A kickoff carries the model that the Analysis was created with,
and the harness builds the root conversation from it. Suppose a kickoff names a model that the harness's catalogue of
models lacks. No harness of this build can start that conversation, in this execution or in a later one. If the harness
left the kickoff unread and exited, the Analysis would still have an unread message, so a new execution would be
started, and its harness would read the same kickoff and fail on it in the same way. The executions would repeat until
the session store stopped starting them (§"Waking a worker"), and each would have cost a start to find what the first
one found.

So the harness acknowledges such a message as failed and gives a reason. The message is then no longer unread, and no
later worker meets it. The session store keeps it with the reason, and the web tier shows the curator that the message
was not delivered and why (§"What the web tier reads").

A message stays in the table after its acknowledgement, and the web tier can ask for it by its request id. `FindInbound`
returns the message that the session holds under a request id, unread or acknowledged, and nothing where it holds none.
The web tier needs it for a repeated interrupt. A caller of the workbench's `Interrupt` whose reply was lost sends the
request again under the request id of its first call ([`conversation-view.md`](conversation-view.md#interrupt)). By then
a worker may have taken the interrupt and stopped the run. The transcript shows nothing to stop in that case, and it
lists the unread and the failed messages only, so the web tier would find no trace of the first interrupt and would
answer that none was stored. With the lookup it finds the message, sends its append again, which stores nothing, and
answers that the interrupt is stored. `AppendInbound` alone could not answer the repeat, although it is idempotent on
the same id: where no interrupt is stored it would store one, and the web tier stores an interrupt only when something
is running. The reply is the stored message and does not say whether it was acknowledged, because the web tier asks only
whether a message exists under the id.

### Waking a worker

Storing a message is not enough when no worker runs. Something has to start one, and the first place to look for a
trigger is the database, since the row is written there. Cloud SQL cannot provide it. Eventarc's only events for Cloud
SQL are audit-log entries, and it has none for a row. None of the extensions that Cloud SQL supports lets SQL make an
HTTP call. Both `LISTEN` and logical decoding need a process that stays connected to the database, which is a service
that runs all the time, to save a job that runs only when there is work.

The trigger does not have to come from the database, because the session store handles the call that writes the row.
Inside `AppendInbound` it commits the message and then enqueues a wake-up, a Cloud Tasks task addressed to the
dispatcher. The order matters: with the message committed first, a wake-up can never be delivered ahead of the message
it is for. If the enqueue fails, the call fails, although the message is stored. The status of that failure is the one
status of the service that asks its caller to repeat the call. A caller that tries again with the same request id finds
the message stored, and the session store enqueues again. The web tier repeats a kickoff's append once. A caller that
never tries again leaves a stored message without a wake-up, which the sweep below finds.

#### The decision

A wake-up only asks for a check. Its body gives the session's id and nothing else. The dispatcher receives it on a route
that only an invoker identity can reach ([`sandbox-worker.md`](sandbox-worker.md#the-dispatchers-wake-route)), derives
the session token from the id, and asks the session store whether the Analysis needs a worker. The session store decides
from what is stored. An Analysis **has work** when an inbound message is unread, when its lease expired without a
release, which means that a run was cut off, or when a timer of its session is due (§"How a worker exits").

| The lease | The Analysis                                                                     | The answer                                                           |
| --------- | -------------------------------------------------------------------------------- | -------------------------------------------------------------------- |
| Live      | Any                                                                              | Nothing to start. The worker that holds the lease reads the message. |
| Not live  | Has no work                                                                      | Nothing to start.                                                    |
| Not live  | Has work, and a start was answered less than a start allowance ago               | Nothing to start. An execution is on its way to the lease.           |
| Not live  | Has work, and as many starts as the limit allows have been made without progress | Nothing to start. The web tier's read reports it.                    |
| Not live  | Has work, in every other case                                                    | Start an execution.                                                  |

The decision sits in the session store because the data is there. It is made in one transaction that locks the session's
row, so two decisions for one Analysis take their turns, and the dispatcher needs neither a database login nor a copy of
the rules. It also means that a wake-up which is forged, replayed or delivered twice can cause a check and nothing more,
because the answer depends only on the stored state.

The third row exists because a worker takes the lease at the end of its start, and a start can take minutes
([`sandbox-worker.md`](sandbox-worker.md#the-lease-is-taken-after-the-restore)). For all that time the Analysis has work
and no live lease, and every check in between would start one more execution. So the session store records the time at
which it answers "start". For a **start allowance** after that time, which is set from how long a start takes, it
answers that nothing is to be started, and the allowance ends early when a worker takes the lease. The allowance is
never a multiple of the sweep's interval, and the service refuses to start with one that is. With an allowance of five
minutes under a sweep every five minutes, each sweep would arrive at the moment the allowance ends, and whether it
started an execution would depend on which of the two came a fraction of a second earlier. The fourth row is the subject
of §"Starts that keep failing" below.

The answer names which row applied, and the dispatcher starts an execution for the last row alone. An Analysis that has
no session row yet has no work.

The session store counts a start when it answers, which is before the dispatcher has asked Cloud Run for the execution.
Cloud Run can refuse that request for a moment, with 429 when a quota of its API is spent or with a 5xx on a fault of
its own. A dispatcher that gave up there would leave the Analysis waiting for the allowance to pass, with one of its few
starts spent on a fault that is over within seconds (§"Starts that keep failing"). So the dispatcher repeats a request
that was refused in this way a few times within the same delivery, after a short wait each time
([`wake.py`](../../themis/services/dispatcher/wake.py)). A request that is still refused after the last repeat fails the
delivery, and so does one that fails for a reason which no repeat cures, such as a job that does not exist.

#### The sweep

A wake-up is a hint, and it can be lost. The enqueue inside `AppendInbound` can fail and the caller may not try again.
Cloud Tasks can run out of attempts to deliver a task. The execution that a wake-up started can die before it takes the
lease. And a worker can die in the middle of a run with every message already acknowledged, in which case no wake-up was
ever due: the Analysis has a run that was cut off, and nothing is enqueued for it anywhere.

Each of these could be closed with a further wake-up of its own, and each such wake-up could be lost in the same ways
(§"A chain of re-checks per lease" under Alternatives). The design closes them together with a check that depends on no
earlier step having worked. A Cloud Scheduler job calls the dispatcher every five minutes, and this call is the
**sweep**. The dispatcher asks the session store for the sessions that have work and no live lease, and it runs the
decision above for each of them, in the way it does for a wake-up. The sweep calls the dispatcher directly and enqueues
nothing, because a failed enqueue is one of the losses it exists to cover.

A sweep ends in bounded time whatever it finds, so that the scheduler has its answer before it gives up on the call. The
dispatcher works on a few sessions at a time, and after a budget of time it begins no further session
([`sweep.py`](../../themis/services/dispatcher/sweep.py)). It cancels nothing that is under way: the session store
counts a start when it answers "start", so a start that was cut off after that answer would be counted without an
execution. A session that a sweep did not begin is in the next sweep's list.

The interval is five minutes because the sweep exists only for recovery. A message reaches its worker through the
wake-up, and the sweep acts when that path has failed or a worker has died. The work that it then recovers is
long-running, so a wait of a few more minutes matters little.

The sweep is what restarts a run whose worker died. The trace below follows a worker that is killed in the middle of a
run while no message is unread. As an example, it uses a lease of two minutes that is renewed every minute, and the
sweep runs at 14:00, at 14:05 and so on. The traces of this doc use the values that the service starts with, and the
constants' module is where they are set ([`settings.py`](../../themis/services/session_store/settings.py)).

```
13:59:00  worker A, at epoch 8, renews its lease. The lease expires at 14:01:00.
13:59:20  the platform kills A's execution, which ran out of memory. No message is unread.
14:00:00  sweep: A's lease is live, so the Analysis is not listed.
14:01:00  the lease expires. It was never released, so the Analysis has work.
14:05:00  sweep: the Analysis is listed. The decision answers "start", and the dispatcher starts
          an execution.
14:06:40  worker B has restored the workspace and takes the lease at epoch 9. The harness opens
          the storage, and the library resumes the tasks that were running.
14:10:00  sweep: B's lease is live, so the Analysis is not listed.
```

Between a worker's death and the start of its replacement lie at most one lease and one sweep interval, which is seven
minutes with these values and was five minutes and forty seconds here. The replacement's own start comes on top of that.

What a sweep costs when nothing is waiting follows from how the two services are billed. The dispatcher and the session
store each run with a minimum of zero instances and with request-based billing, under which Cloud Run allocates CPU to
an instance, and bills its time, only while the instance handles a request. A sweep that finds nothing is one short
request to the dispatcher, one to the session store and one indexed query, 288 times a day. The query returns no
session, so the dispatcher derives no token and asks for no decision. Between sweeps the platform may keep the instances
in memory, which it does not bill, and an instance that was kept spares the first wake-up after a quiet period a cold
start.

The design depends on that configuration. With CPU always allocated, or with a minimum instance count above zero, the
sweep would keep two services billed around the clock. So both services are configured with a minimum of zero instances
and request-based billing ([`infra/themis_infra/sandbox.py`](../../infra/themis_infra/sandbox.py) defines the dispatcher
and [`infra/themis_infra/session_store.py`](../../infra/themis_infra/session_store.py) the session store), and a test of
the infrastructure program holds that. The test is needed because a service can lose request-based billing in an
unrelated edit: a definition that sets resource limits for the container deploys with CPU always allocated unless it
also states the billing.

The sweep also produces the measurement that the deployment's alert reads. Once it has read the whole list, the
dispatcher records how many Analyses have work and no live lease, and how long the oldest of them has been in that state
(§"What happens when a step fails").

#### Starts that keep failing

With the sweep, a start that fails is tried again once its allowance has passed. That is right for a start that failed
on a fault of the platform, such as a service that was out of reach for ten seconds. Some starts fail every time.
Suppose the sheaf service is down for an afternoon, so that every restore fails
([`sandbox-worker.md`](sandbox-worker.md)). Without a bound, the sweep would start an execution for that Analysis after
every allowance, for as long as the deployment runs.

So the session's row counts the starts that the session store has answered since the Analysis last made progress.
Progress is a commit or an acknowledged message, and either sets the count back to zero. When the count reaches a small
limit, the session store stops answering "start" for the Analysis, and the web tier's read of the transcript reports
that the limit is reached (§"What the web tier reads"). The Analysis still has work and no live lease, so it stays in
the sweep's list, its age grows, and the alert fires.

```
the limit in this example is three starts, and the start allowance is four minutes

14:12:00  a steer arrives. Decision: start (1 of 3). The restore gets no answer, and the worker records
          the reason.
14:15:00  sweep: the start was answered three minutes ago, so nothing is started.
14:20:00  sweep, after the allowance: start (2 of 3). The restore fails in the same way.
14:25:00  sweep, five minutes later: start (3 of 3). The restore fails in the same way.
14:29:00  the allowance of the third start runs out. From this moment the web tier's read reports that
          the limit is reached, and the workbench shows the failure with the last reason.
14:30:00  sweep: the limit is reached, and nothing is started.
15:40:00  the sheaf service is back, and the curator sends a message. The count starts over.
          Decision: start (1 of 3).
```

A new inbound message sets the count back as well, so a curator who sends a message after a repair gets a fresh set of
attempts.

The library has a bound of its own, and the two cover different deaths. The library ends a task that process deaths have
cut off five times in a row ([`agent-harness.md`](agent-harness.md#what-a-crash-does-to-a-run)), so a run whose work
kills its job every time stops there. That bound counts tasks. An execution that dies before its harness has stored
anything has cut off no task, and the count of starts is what ends that loop.

#### A failed start records its reason

The count says that starts fail and not why. A worker whose start fails therefore records the reason in the session
store before it exits, in words for a curator and an operator, and the web tier shows it
([`sandbox-worker.md`](sandbox-worker.md#what-a-failure-at-the-start-leads-to)). The recorded reason is the session's
outcome until the next grant of the lease clears it, because the Analysis then has a worker again.

The call cannot require the lease, since most starts fail before the worker asks for one: the restore comes first. A
call that anyone in the session could make at any time would let a failure overwrite the state of an Analysis that is
doing well, so the session store accepts a report in two situations only.

- The caller holds the live lease. Its harness failed to start after the grant, and the report is always recorded. The
  worker then exits with the lease unreleased, the lease expires, and the expiry counts as work.
- No lease is live and the Analysis has work. A start was due, and this one failed.

A report is refused while another execution holds a live lease, and it is refused from a worker without the lease when
the Analysis has no work. Take two executions that were started for one steer, because the first start outlasted its
allowance. Execution e-71 takes the lease, answers the steer and releases. The restore of e-70 then fails. Its report is
refused, because another worker has served the Analysis, and the failure of e-70 says nothing that a curator needs to
read.

A report also says whether the failure is **final**. A worker can tell some failures from a fault that may pass: the
start ended on a verdict about the session's records or the deployment's configuration, and an execution that is started
again would meet the same verdict ([`sandbox-worker.md`](sandbox-worker.md#what-a-failure-at-the-start-leads-to) lists
them). Two more starts would add nothing but ten minutes in which the workbench shows an Analysis that is still being
tried. For a final failure the session store therefore sets the count of starts to the limit and ends the start
allowance, because the execution that the allowance was given to is over.

```
the limit in this example is three starts

14:12:00  a steer arrives. Decision: start (1 of 3). The worker finds the repository's ref document
          corrupt and reports the failure as final. The count is set to 3. From this moment the web
          tier's read reports that the limit is reached, and the workbench shows the reason.
14:15:00  sweep: the limit is reached, and nothing is started.
15:40:00  the repository is repaired, and the curator sends a message. The count starts over.
          Decision: start (1 of 3).
```

A failure that is not final leaves the count and the allowance as they are, and the sweep tries the start again.

#### The queue

Wake-up tasks have no name. Cloud Tasks can deduplicate tasks by name, and a name per Analysis looks like a way to avoid
redundant checks. Cloud Tasks keeps refusing a name for up to a day after its task ran, though, so the second message of
the day for an Analysis would enqueue nothing. An unnamed task is always accepted, and a redundant check costs one small
request.

The right to enqueue belongs to the session store alone. A wake-up comes from a message or from a timer (§"How a worker
exits"). The session store sees both, and no other service has to remember to ask for a wake-up after it stored
something.

Cloud Tasks is used because it can deliver a task at a set time, which the wake-up for a timer needs, and because it
retries a delivery that fails, with a backoff. The queue gives a task up after a few attempts, because a wake-up that
keeps failing is covered by the sweep. The queue, the invoker identity and the scheduler's job are declared together
([`infra/themis_infra/wake.py`](../../infra/themis_infra/wake.py)), and they follow the conversion lane's
([`infra/themis_infra/convert.py`](../../infra/themis_infra/convert.py)).

### How a worker exits

A worker should exit when the agent has nothing left to do, so that nothing runs for an idle Analysis. "Nothing left to
do" is harder to establish than it sounds, because a task may only be sleeping for a moment, and a message may arrive in
the moment of the exit.

#### A timer that is near is waited out

The library parks a task that sleeps until a deadline, and it then reports that nothing is active. The backoff before a
model request is retried is such a sleep. Taken at its word, that report would end the execution for every backoff.
Suppose Anthropic answers one model request with an overload error, and the library waits two seconds before it sends
the request again. An exit at that point would close the storage, push the workspace, release the lease and schedule a
wake-up for two seconds later. The retry would then wait for a new execution to start and to restore the workspace,
which takes minutes, for the sake of a two-second pause.

So the harness waits out a timer that is nearer than a floor. It keeps its storage open, sleeps in its own process, and
resumes the library when the timer is due. The floor is about the time that an execution takes to start. Only a timer
beyond the floor counts as having nothing to do, and the exit below carries that timer to the session store.

#### The release checks for a message

The remaining hazard is a message that arrives in the same moment. If the worker simply released the lease and exited, a
message stored a moment earlier could be left behind: its wake-up found a live lease and started nothing, and the worker
that held the lease never looked again. The message would wait for the next sweep and then for a whole start, although a
worker was running when it arrived.

The exit is therefore an exchange with a check inside the release. When nothing is runnable and no timer is near, the
harness closes its storage and calls `Idle` on its hatch, with the earliest timer of the session if there is one. The
worker first pushes the workspace, which publishes the commits that the agent made and left unpushed
([`sandbox-worker.md`](sandbox-worker.md)), and it holds the lease while it pushes. It then asks the session store to
release the lease. The session store does that in one transaction, which first looks for unread inbound messages.

```mermaid
sequenceDiagram
    participant H as Harness
    participant W as Worker
    participant S as Session store
    participant T as Cloud Tasks
    H->>H: nothing is runnable and no timer is near, so close the storage
    H->>W: Idle(earliest timer 14:30)
    W->>W: push the workspace
    W->>S: release the lease (epoch 8, timer 14:30, the push succeeded)
    alt an inbound message is unread
        S-->>W: not released
        W-->>H: continue
        H->>H: open the storage again, read the message
    else nothing is unread
        S->>S: release the lease, record the timer and the outcome
        S->>T: schedule a wake-up for 14:30
        S-->>W: released
        W-->>H: stop
        W->>W: exit
    end
```

The transaction and `AppendInbound` both lock the session's row, so one of them comes first. If the message is committed
first, the release sees it, the lease stays with the worker, and the harness opens its storage again and carries on. If
the release comes first, the message's wake-up finds no live lease and an unread message, and the dispatcher starts a
new execution. Both orders end with a worker that reads the message.

The harness closes its storage before it calls `Idle` so that no write of its own can follow the release. Closing also
writes back the state of anything the library had stopped, without counting a restart.

A release has to state the session's earliest timer, or state that no task sleeps. Leaving the timer out when there is
none looks sufficient, and it would make a release that says "no timer" the same request as a release from a worker that
never asked. The difference matters because of where the timer is kept. The grant of a lease clears the timer on the
session's row, so from the grant on only the harness knows which tasks sleep. Suppose a worker on a shutdown path
released the lease without an `Idle` from its harness, while a task of the session slept until 14:30. The session would
have a released lease, no recorded timer and nothing unread, which is an Analysis without work, and nothing would ever
start a worker for the sleeping task. So a release that says neither is refused as malformed, and a worker releases only
after its harness has reported with `Idle`. A worker that ends in any other way exits with its lease unreleased. The
lease then expires, the expiry counts as work, and the next harness finds what the session's tasks need.

The timer is recorded with the release, and a wake-up is scheduled for a few seconds after it. When that wake-up
arrives, the decision finds a timer that is due and starts an execution, and the harness resumes the task that slept.
The few seconds are there because two clocks are involved. Cloud Tasks delivers by its own, and the decision counts a
timer as due once the session store's clock has reached it. A wake-up scheduled for the timer itself could be delivered
a moment early by the session store's clock, be answered that nothing is to be started, and end, and the task would
sleep on until the next sweep. If a message brings a worker earlier, that worker's harness handles the timer when it
comes due, and the scheduled wake-up later finds either a live lease or nothing to do.

The wake-up for a timer is enqueued after the release has been committed, and the enqueue can fail. The lease is
released all the same, and the worker is told so. `AppendInbound` fails its call in the same situation, because its
caller can repeat it and a curator is waiting for the answer. Here the caller is a worker on its way out, the timer is
on the session's row, and a recorded timer that is due counts as work. The sweep therefore finds the Analysis once the
timer is due, at most one sweep interval late.

#### The push comes before the release

The worker pushes before the release so that no later execution can restore the workspace before the last push has
landed. An execution restores the workspace at its start, and the session store answers "start" only when no lease is
live. While the pushing worker holds the lease, no execution is started for the Analysis, and the one that is started
after the release clones a repository that has every commit of the run before it. The cost is that a message which
arrives during the push waits for it. Its wake-up finds a live lease, the release that follows the push finds the
message, and the harness opens its storage again and takes the message up in the same execution.

The push can fail, for example because the sheaf service is out of reach for longer than the worker retries. The worker
then releases the lease all the same and records that outcome with the release. The web tier reads it and tells the
curator that the last run's unpushed changes to the workspace were not saved (§"What the web tier reads"). The other
choice is to exit without a release, so that the lease expires and a new execution is started. That execution could not
push the missing commits, because they lie on the disk of the execution that has ended, and it would restore the
workspace without them. Exiting without a release would therefore lose the same work and add a restart that has nothing
to do.

### What happens when a step fails

The path from a stored message to a running worker has several steps, and each can fail. The table lists what the design
does at each one.

| Case                                                                                | What happens                                                                                                                                                                                                                                                                                                                                                                            |
| ----------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| The wake-up cannot be enqueued                                                      | `AppendInbound` fails, with the message already stored. A retry with the same request id finds the message and enqueues again. If no retry comes, the next sweep lists the Analysis.                                                                                                                                                                                                    |
| A wake-up is delivered twice                                                        | Each delivery is a check against the stored state. The second one finds a live lease, or a start that was answered a moment ago, and starts nothing.                                                                                                                                                                                                                                    |
| The dispatcher cannot be reached                                                    | Cloud Tasks gets an error or no answer, and delivers again under the queue's retry policy. If the task runs out of attempts, the next sweep lists the Analysis.                                                                                                                                                                                                                         |
| Cloud Run refuses the request for an execution                                      | For a refusal that can pass, a 429 or a 5xx, the dispatcher asks again a few times within the delivery. If the request still fails, or fails for another reason, the dispatcher answers the delivery with an error. The session store has answered "start" by then, so it answers "nothing to start" until the start allowance has passed, and a sweep after that starts the execution. |
| A wake-up arrives while a worker is running                                         | The session store answers that there is nothing to start. The running harness finds the message on its next `ReadInbound`.                                                                                                                                                                                                                                                              |
| A start takes longer than the start allowance, and a second execution is started    | Both restore the workspace and ask for the lease. One gets it. The other is told that the lease is held elsewhere, or that the Analysis has no work left, and exits.                                                                                                                                                                                                                    |
| A message arrives just as the worker exits                                          | The release and `AppendInbound` lock the same row. Either the release sees the message and the worker stays, or the message's wake-up finds the lease released and starts a new execution.                                                                                                                                                                                              |
| The worker dies without releasing the lease                                         | The lease expires. The next sweep lists the Analysis, and the decision starts an execution. The new worker takes the lease at the next epoch, and the library resumes the run.                                                                                                                                                                                                          |
| The harness hangs under a worker that keeps renewing the lease                      | The worker ends its execution once the harness has made no call on its hatch for five minutes, and does not release the lease ([`sandbox-worker.md`](sandbox-worker.md#a-harness-that-exits-unasked-ends-the-execution)). The lease expires, and the next sweep has another execution started.                                                                                          |
| A run stops advancing under a harness that still calls its hatch                    | The worker ends its execution once the run has not advanced for fifteen minutes, and does not release the lease ([`sandbox-worker.md`](sandbox-worker.md#a-harness-that-exits-unasked-ends-the-execution)). The lease expires, and the next sweep has another execution started, whose harness resumes the run.                                                                         |
| A worker stalls past its lease and then recovers                                    | Its renewal is refused, also when nobody has taken over, and it ends its execution. If another worker has taken over, the stalled worker's next call is refused on its epoch before that.                                                                                                                                                                                               |
| A lease call's response is lost                                                     | The worker repeats the call. The session store recognises the holder and gives the answer it gave before.                                                                                                                                                                                                                                                                               |
| An execution of an older image asks for the lease after a newer harness was granted | The session store refuses it on its storage format, and it exits. The next execution runs the newer image.                                                                                                                                                                                                                                                                              |
| The session store cannot be reached from a running worker                           | The storage package retries. If the retries run out, the library fails the harness and the execution ends with its lease unreleased. The sweep starts another execution once the lease has expired.                                                                                                                                                                                     |
| The worker dies between handing a message to the library and acknowledging it       | The message is still unread. The next harness reads it again and submits it with the same request id, and the library admits nothing twice.                                                                                                                                                                                                                                             |
| The harness cannot hand a message to the library                                    | The harness acknowledges the message as failed, with a reason, and the web tier shows that the message was not delivered.                                                                                                                                                                                                                                                               |
| A task inside the session sleeps                                                    | The harness waits out a timer that is nearer than the floor. It reports a later one with `Idle`, and the session store records it at the release and schedules a wake-up for a few seconds after that time.                                                                                                                                                                             |
| The wake-up for a timer cannot be enqueued at the release                           | The lease is released and the timer is recorded. The first sweep after the timer is due lists the Analysis.                                                                                                                                                                                                                                                                             |
| The final push fails                                                                | The worker releases the lease and records the outcome, and the web tier shows that the last run's unpushed changes were not saved.                                                                                                                                                                                                                                                      |
| A run kills its job every time                                                      | Every death is followed by a restart, as in the row above for a dead worker. The library ends a task that was cut off five times in a row.                                                                                                                                                                                                                                              |
| The execution fails before it takes the lease                                       | Where the worker got far enough to call the session store, it records the reason there, and the web tier reads it. The Analysis still has work, so a sweep starts another execution once the start allowance has passed.                                                                                                                                                                |
| The start ends on a verdict that another start would meet again                     | The worker records the reason as final. The session store starts no further execution for the Analysis, and the web tier's read reports that at once. A new message from the curator starts the count over.                                                                                                                                                                             |
| The execution never comes up                                                        | The worker never ran, so no reason is recorded. A sweep starts another execution once the start allowance has passed.                                                                                                                                                                                                                                                                   |
| Every start fails                                                                   | After a small number of starts without progress, the session store stops starting executions for the Analysis, and the web tier's read reports that. The alert below fires, and a new message from the curator starts the count over.                                                                                                                                                   |
| A wake-up arrives for an Analysis that was erased                                   | The dispatcher cannot tell the erased session from a refused call, so it answers with an error and Cloud Tasks delivers again until the queue gives the task up (§Open questions).                                                                                                                                                                                                      |

The lease and the wake-up are correctness code that Themis owns. A mistake in them can let two workers write one
session, and the epoch turns that into a loud failure of the stale worker. A mistake can also leave an Analysis with
work and with no worker coming for it, so that a curator's turn sits unanswered or a run that was cut off stays cut off.
That outcome is silent.

The sweep repairs most such cases without anyone having to notice them, and an alert covers the cases that the sweep
cannot repair. The alert is part of the design from its first deploy, and its condition is the sweep's own: an Analysis
that has had work and no live lease for longer than a threshold. The threshold is longer than a lease, a sweep interval
and a start taken together, so a healthy restart does not reach it. The alert then covers an Analysis whose starts keep
failing, a dispatcher that cannot start executions, and any path that the table missed.

Every alert policy of the deployment reads a metric ([`infrastructure.md`](infrastructure.md#alerting)), and the sweep
supplies this one. From the session store's list, the dispatcher records the number of Analyses that have work and no
live lease and the age of the oldest, and it writes zero for both when nothing waits. A sweep that has stopped records
nothing, and a missing measurement would read as "nothing is waiting". A policy of its own therefore fires when no
measurement has arrived for several sweep intervals. Both policies and their thresholds are in
[`infra/themis_infra/alerts.py`](../../infra/themis_infra/alerts.py).

The exit race also has tests that do not rely on timing. They put the release and the append in each order on the lock
of the session's row, and they check that a release behind an append keeps the lease and that an append behind a release
leaves a session for which a worker is started.

### What the web tier reads

The workbench shows a conversation by polling the web tier ([`conversation-view.md`](conversation-view.md)). On each
poll the web tier calls one rpc of the session store, `ReadTranscript`. The request names one conversation, which is the
root conversation or the conversation of a sub-agent, and it says what the web tier already has, so the reply holds what
is new. Entries and child conversations never change once they are stored, so for each of them the request gives a
cursor. For each document that the web tier wants, the request gives the document's address and the sequence number up
to which the web tier holds its content (§"A document is read from what the reader holds"). A request can also ask for
the conversation's submissions, which the workbench's poll leaves out, and for tasks of the session (both below).

The reply has a part for that conversation and a part for the session as a whole.

For the conversation that the call names:

- the conversation's own record, which is absent for a root conversation that no harness has created yet;
- the entries that come after the cursor, each as its record with the sequence number of the commit that stored it;
- for each address in the request that has a document, the document's record and the revisions that the web tier lacks;
- the conversations that a task of this conversation owns, which are the conversations of its sub-agents, after the
  cursor for children;
- the conversation's submission records after a cursor of their own, where the request asks for them.

For the session:

- the inbound messages that are unread, oldest first, without those that the library has already taken (below), and
  whether the reply's bound left any of them out;
- the newest inbound messages that were acknowledged as failed, each with its reason;
- the session's tasks of the kind and in the statuses that the request names, where it asks for them (below);
- the state of the session's newest lease, which is one of four: not granted yet, live, released, or expired without a
  release;
- the outcome that the last worker recorded, which is the reason of a failed start or of a final push that failed;
- whether the starts without progress have reached their limit, so that no worker is being started (§"Waking a worker");
- the session's storage format.

The cursor for entries is an entry id. Entries never change and their ids rise in creation order, so the browser only
ever appends, and the size of a poll does not grow with the length of the run. A sub-agent's own lines are read with the
same call, which then names the sub-agent's child conversation.

The request gives the documents by address because the service knows the tables and none of the library's document
kinds. Which documents a view needs is the web tier's knowledge: the conversation's `pi.live` and `pi.inbox`, the
document in which the sub-agent tool records which tool call started which sub-agent
([`agent-runtime.md`](agent-runtime.md)), the `pi.live` and the `pi.inbox` of each child conversation, and the document
in which the harness records that an interrupt halts the session
([`agent-harness.md`](agent-harness.md#what-waits-behind-a-failed-run)). The web tier learns of a child from the list of
children in one reply and names that child's documents from its next call on. A document can also be retired and another
created at the same address. The request therefore gives the id of the document that the web tier holds beside its
sequence number, and when a different document is at the address, the reply holds that one from its base.

```
Entries of the root conversation: immutable, ids in creation order

   101     102         103           104           105       ┆   106           107         108
   user    assistant   tool result   tool result   assistant ┆   tool result   assistant   user
   └──────────────── already in the browser ───────────────┘ ┆   └──── returned by this poll ────┘
                                                        cursor 105

Documents that the request names by address: the revisions after the one the web tier holds

   pi.live, held up to sequence 409    ┆   the deltas of 410, 411 and 413
   pi.inbox, held up to sequence 402   ┆   nothing: no revision is newer
   pi.live of child conversation 57    ┆   a base at 412, which replaces what was held, and the delta of 413

Child conversations: immutable, ids in creation order, after the cursor for children

The session: read on every poll

   the unread inbound messages, and whether any were left out
   the inbound messages that failed, with their reasons
   the tasks that the request asks for
   the state of the lease             the last worker's outcome
   whether the start limit is reached
   the storage format
```

Everything in one reply is read from one database snapshot. The obvious implementation makes one call for the entries
and one for each document, and that breaks at the moment a tool finishes. The tool's output then leaves `pi.live`, and
its result appears as an entry. Two reads taken at different moments around that change could show the tool's output
twice, once as running and once as an entry, or in neither place. One snapshot shows the state before a commit or the
state after it.

A reply is bounded in size (below), so one snapshot does not always fit one reply. The entries, the children and each
document can stop short, and each says so. The web tier then calls again with its cursors advanced. Once a reply stops
short in no part, everything that the web tier holds has been brought up to that reply's snapshot, and it draws from
that. Each call returns at least one entry, child, submission or revision of what is still due, so the calls end.

A request names a bounded number of documents. A conversation with more sub-agents than that has the live states of the
further ones read by calls of their own, which see a later snapshot. The card of such a sub-agent can therefore be one
poll ahead of the report that the conversation shows for it.

A snapshot does not prevent one message from being in two places, because the harness puts it there in two steps. It
hands a steer to the library, which stores a submission, and it acknowledges the inbound message afterwards (§"Inbound
messages"). Between the two steps the steer with request id r-19 is an unread inbound message and also a submission, and
a reply that returned both would make the workbench draw the curator's message twice. The read therefore leaves out an
unread inbound message whose request id already has a submission. The web tier sees r-19 once at every moment: as an
unread message before the harness has taken it, and as the library's input after.

A document travels as its base and its deltas, and the web tier replays them with the same storage package that the
harness uses (§"The storage package"). From the reply it derives what the workbench draws: the lines of the
conversation, the output of running tools, the queued messages, the messages that were not delivered, the sub-agent
cards with their status, the last worker's outcome, and whether the agent's turn is going
([`conversation-view.md`](conversation-view.md)). A card's status comes from its child conversation's `pi.live`
document, which is one reason why the web tier asks for that document of every child it knows.

The storage package refuses to replay at all when the session's storage format is higher than the one it was built for.
The web tier and the job image are deployed separately, so during a deploy a web revision of the earlier build can read
a session that a harness of the later build has written. Records of a newer format may replay without an error and mean
something else, so the older reader fails the poll, and the workbench shows an error until the web tier runs the newer
build ([`agent-harness.md`](agent-harness.md#upgrading-the-library)).

Whether the agent's turn is going is worked out from the same reply. The agent's turn is everything the agent does in
answer to the curator, in every conversation of the Analysis, and one rule in the storage package computes its state
from one snapshot of the stored records ([`agent-runtime.md`](agent-runtime.md#the-agents-turn)). The session store
supplies the records and holds none of the rule. From the session's part of the reply the rule takes the unread
messages, a kickoff that failed, and whether the start limit is reached. From the documents it takes each conversation's
`pi.live` and `pi.inbox` and the harness's halt.

One fact that the rule needs is in no document. When a sub-agent's run has ended, a task of the harness carries its
final answer to the root conversation as a report, and the report starts a run there. Until the report has arrived, no
conversation has a run and nothing is queued, so the documents read as they do for an Analysis whose agent has finished.
The task is the only stored record of the run that will follow. A worker that dies in that interval leaves the task
stored, so the turn reads as going until the next worker has delivered the report.

A request can therefore ask for tasks. It names one kind of task and the statuses to read, and the reply holds every
task of the session that matches, whichever conversation it belongs to, each as it is stored at the time of the read.
The service compares the kind and the status as text and holds no list of either, so it still knows none of the
library's vocabulary. The web tier asks for the tasks that carry a sub-agent's report and have not ended, and the
storage package states that request beside the rule
([`agent-turn.ts`](../../packages/session-storage/src/agent-turn.ts)).

The outcome needs no rule for when it is out of date. The session store clears the recorded outcome when it grants a
lease, and a later worker's record replaces an earlier one, so the web tier shows what the reply holds whenever no lease
is live. Whether the start limit is reached is not stored at all. The session store works it out for each read from the
same rule that the wake decision uses, so the two cannot disagree.

The state of the lease says more than whether a worker is there. A released lease means that a worker ended in an
orderly way: its harness had nothing left to run, and the worker pushed the workspace before the release (§"The push
comes before the release"). An expired lease means that its worker ended in some other way or stalled, and that the
session has work for the next worker. The workbench needs only whether the lease is live.

The reader that needs the rest is the run-review tool, which reads a stored conversation through the web tier
([`run-review-loop.md`](run-review-loop.md#when-a-run-has-ended)). The tool collects an Analysis once the agent has
finished and the workspace is saved. The agent's turn says the first and nothing of the second, because the worker
pushes the workspace after the turn has ended. So the web tier passes three facts of the session on with the stored
conversation, as the session store reports them. The state of the lease says whether the worker has released, which
comes after its push, or died before it could. The last worker's outcome says whether that push failed, so that the
repository lacks the commits which the agent had not pushed. Whether the start limit is reached tells two expired leases
apart. While the session store still starts workers, the next one pushes and releases, and the tool waits for it. Once
the limit is reached, no worker comes before the Analysis's next message, and the tool has nothing to wait for.

The rule for the agent's turn reads no lease, because the lease describes the worker and the turn describes the agent's
work. A lease can be released in the middle of a run: a worker whose only remaining work is a task that sleeps until a
time far off records that time with its release and exits (§"How a worker exits"). That run is still in its
conversation's `pi.live`, so the turn reads as going, and no reader of the transcript needs the recorded time. An
expired lease can belong to a worker that died in the middle of a run, or to one that died after its harness had stored
the agent's last answer.

The submissions are in a reply only on request, for that reader too. A submission's record says what became of one input
to the conversation: whether it waits, is in a run, was answered, or ended without an answer and why. The library
replaces the record until the submission settles. A reader that reads on from a cursor therefore does not learn of a
later change to a submission that it has passed, so the web tier holds no submissions between two reads and reads them
from the first each time.

The reply is bounded in size, because the rows in it were written by a harness. The service stores what a harness sends,
and the web tier replays it in the process that can derive the session token of every Analysis (§"The storage package").
A harness with a fault could store a document of a hundred megabytes, or a run of entries as large. The entries, the
children and the documents' revisions therefore share one bound on what a reply may hold, and a part that does not fit
stops short and is continued by the next call. The tasks that a request asks for are outside that bound and are returned
whole. The inbound messages have a second bound of their own, so that a long conversation cannot crowd a curator's
waiting message out of the reply. Unread messages beyond that bound are left out, oldest kept, and the reply says that
it left some out, so that the workbench can show that more messages wait than it lists. The newer ones are listed once a
harness has taken the older ones. The failed messages are limited to the newest few
([`settings.py`](../../themis/services/session_store/settings.py) has the bounds), with one exception: a kickoff that
failed is returned with every read. After a failed kickoff every later steer fails as well, so twenty failed steers
would push the kickoff out of the newest few. A reader then finds the kickoff neither waiting nor failed, which is how
an Analysis reads whose kickoff was never stored
([`conversation-view.md`](conversation-view.md#a-sent-turn-is-queued-until-the-run-takes-it)). The first entry, child or
revision of a reply is returned whatever its size, because a reply that held none could not move its reader on. A row
that does not replay fails the poll it was read for and nothing else.

Between two polls the web tier keeps what it has replayed. Each instance holds, for a session, the documents that it has
replayed and the children that it has read, and it states them in its next request. A poll during a long `shell` call
then receives the deltas since the poll before it and not the whole chain (§"A document is read from what the reader
holds"). No answer depends on what an instance happens to hold. Every request states exactly what the instance holds,
and the reply continues from that. An instance that holds nothing of a session reads each document from its newest base,
which is correct and costs the chain once. That is the case after a deploy, on the first poll that reaches another
instance, and for a session that an instance has dropped. An instance keeps the sessions that it read most recently, up
to a fixed number, and drops the one that it read longest ago
([`session-store.ts`](../../apps/web/src/server/adapters/live/session-store.ts)), so its memory does not grow with the
number of Analyses. Two polls of one session can overlap on an instance, and a finished read therefore replaces a held
document only with a state that is further on.

The web tier does not open a harness to read. The library offers a read-only harness for a second process, and that
looks like the intended way to view a session. A read-only harness follows only the commits of its own process and keeps
the documents it loaded in a cache, so in the web tier it would serve a view that goes stale while the worker writes. A
read of the storage for each poll cannot go stale in that way, because the service continues whatever the web tier holds
from the stored state.

### The audit log

Every database login in Themis is audited, and the audit log records each statement together with the values bound into
it ([`infrastructure.md`](infrastructure.md#audit-logging)). The values are what make the log useful: without them a
read is logged as a statement with a placeholder, which shows that some Analysis was read and not which one.

The session store's login is audited like every other, values included. The consequence is that transcript content is
copied into the database audit log. Every entry, every tool result and every stored piece of a streaming answer is a
value bound into a statement. The log is kept for 400 days and cannot be edited, so a transcript stays readable there
for up to 400 days after its Analysis was erased. [`data-retention.md`](data-retention.md) records the same for the case
content that other logins write, such as a clinical context.

What the decision keeps is one rule for every login and a full trail: for any Analysis, the log shows which statements
read its transcript and when. What it costs, beyond the copies, is volume. The log grows by about the size of everything
the session store writes, and the write load is unmeasured (§"Session storage").

The alternative is to exempt the session store's login from value logging. It keeps transcript content out of a log that
erasure does not reach, and it keeps the log small. It was rejected because of what it does to the trail: for the
largest body of case content, the log would say only that some session was read. The exemption also protects content
only while every statement binds its values as parameters, since a statement that writes a value inline is logged in
full, so every write would need a guard. And it is a per-role setting, made with `ALTER ROLE`, that has not been tried
on Cloud SQL.

## Alternatives considered

Alternatives that a Design section already argues are not repeated here: a storage backend that the library ships
(§"Session storage"), the library's rules inside the service (§"The storage package"), a write without a condition and a
retry that is recognised by its sequence numbers (§"Typed operations"), a lease that its worker can renew after the
expiry (§"One writer per Analysis"), named wake-up tasks and a dispatcher that decides for itself (§"Waking a worker"),
an exit without a release after a failed push (§"How a worker exits"), separate reads for a poll and a read-only harness
in the web tier (§"What the web tier reads"), and no value logging for the service's login (§"The audit log").

### A database login for the job

The storage package would speak SQL to Postgres from inside the job. This removes the service, one network hop per
commit, and the split of the backend across an rpc, and the conformance suite would test one piece. It lost because a
login cannot be bound to one Analysis: every execution would hold the same login, and a compromised job could read every
transcript. It would also put the login in reach of the harness or require the worker to proxy the database protocol,
and each running job would hold a database connection.

### Forwarded SQL with row-level security

A thin service would verify the caller, set the Analysis on the connection, and forward the caller's SQL, with row-level
security filtering every table by that setting. The service would then know nothing about the tables, and a change in
the library's storage would not touch it at all. It lost because forwarded SQL can undo the confinement it runs under,
with `set_config` or `RESET ROLE`. Refusing those means parsing SQL, and the confinement would be as good as the parser.

### A trigger from the database

A row in the inbound table would start the worker, with no call to enqueue anything. This would make "a message is
stored" and "a worker is asked for" a single fact. Cloud SQL offers no way to do it without a process that is always on:
Eventarc has no event for a row, no supported extension can call out over HTTP, and `LISTEN` and logical decoding both
need a client that stays connected.

### A chain of re-checks per lease

Recovery from a dead worker could ride on the wake-ups themselves, with no scheduled job. The session store would
schedule a check for just after a lease's expiry when it grants the lease. A check that finds the lease still live would
schedule the next one, and a check that finds it expired and unreleased would answer "start". One check would then be
outstanding for as long as a lease is live. This is attractive: a dead worker is noticed seconds after its lease
expires, nothing runs for a deployment in which nothing is running, and no rpc has to list sessions across Analyses. The
chain breaks in the following ways.

- The chain is made of the thing it guards against. Each link is a wake-up, and a wake-up can be lost: its enqueue can
  fail after the transaction that granted the lease has committed, and Cloud Tasks can run out of attempts. The
  execution that the last check started can also fail at its restore. In each case no message is unread, nothing
  retries, and an alert on old unread messages sees nothing.
- Chains accumulate. Every wake-up that finds a live lease has to schedule a check, or the message it came for could be
  stranded, so each steer during a run starts a further chain. A chain ends only at a check that finds no live lease.
  When executions for one Analysis follow each other closely, old chains stay alive across them, and each check costs a
  request to the dispatcher and a key operation to derive the token.

Each of the two has a repair of its own, such as scheduling the check before the start that it guards and carrying the
epoch in the check, so that the check of an older lease ends its chain. The sweep needs neither, because it is one query
that depends on none of the earlier steps. The same query serves two further purposes. An Analysis whose starts keep
failing stays in its list, so the count of starts ends the attempts without a link that would have to schedule the next
one (§"Starts that keep failing"). And the list is the measurement that the alert reads, which a chain does not produce
(§"What happens when a step fails"). The sweep costs a request every five minutes whether or not anything runs, and a
dead worker is noticed up to five minutes later than a check timed to the expiry would notice it.

### Pub/Sub, or a direct call to the dispatcher

Pub/Sub would deliver a wake-up and retry it, and a direct call from the session store to the dispatcher would need no
queue at all. Neither can deliver at a set time, which the wake-up for a timer needs. With either, a timer would be left
to the sweep and would fire up to five minutes late, which the design could accept. A direct call also has no retry
beyond the caller's own, and it would make a curator's request wait on the dispatcher. Pub/Sub has no such fault, and
the margin over it is small: Cloud Tasks delivers a timer's wake-up at its time, and the deployment already grants and
monitors a queue of this shape for the conversion lane.

### The web tier enqueues the wake-up

The web tier would store the message through the session store and then enqueue the task itself. The session store would
need no right on the queue and would stay a pure front for its tables. It lost because the two steps would then belong
to the caller. A caller could store a message and fail, or forget, to enqueue, and every future caller that stores a
message would have to know the rule. The wake-ups for timers do not come from the web tier at all, so a second service
would hold the right to enqueue anyway.

### A Postgres storage for the library from npm

A Postgres backend for Pi Durable is published on npm as `pi-durable-postgres`, under three scopes (`@netzlabor`,
`@ainavite`, `@gscode1`) by three community authors, with READMEs that are almost the same text. The README says that
the backend passes the library's conformance suite. The package does not fit, for the reason that the job gets no login.
Its README describes an adapter that connects to the database directly, pins one connection for each storage, and marks
the storage's owner with an advisory lock on a whole database or schema. One storage holds one session, so this is the
design of §"A database login for the job" with a schema for each Analysis. None of the three packages is published by
the library's maintainers or carries a provenance attestation, each README calls the package alpha, and the newest
release pins a version of the library that is two minor versions behind the one Themis pins.

## Open questions

- The database tier is the smallest shared-core one in both environments, and the pools of the services that hold a
  login add up to more connections than it admits ([`infra/Pulumi.dev.yaml`](../../infra/Pulumi.dev.yaml) has the tier's
  limit and the instance caps). The sum is reached only when every service is at its cap of instances with every pool
  full. Whether to lower the caps, shrink the pools or take a larger tier waits for a measurement of the connections in
  use.
- The write load of a run and the size of the audit log it produces are unmeasured. So is the way the audit log records
  a statement whose bound values run to megabytes, such as a commit with an image.
- The lease's duration, the start allowance and the limit on starts without progress have starting values that were
  chosen without a measurement ([`settings.py`](../../themis/services/session_store/settings.py)). They are to be set
  from how long a start and a restore take. The same measurements set the worker's renewal interval, the floor below
  which the harness waits a timer out, and the alert's threshold.
- A wake-up for an Analysis that was erased is delivered again and again until the queue gives the task up. An erasure
  deletes the Analysis's rows, so the session token in the dispatcher's claim resolves to nothing, and the auth gate in
  front of the session store denies the call. That denial reads the same as the denial of a caller that the rpc does not
  admit, so the dispatcher cannot know that the session is gone for good, and it answers the delivery with an error
  ([`sandbox-worker.md`](sandbox-worker.md#the-dispatchers-wake-route)). The retries are bounded by the queue's attempts
  and start nothing, and each of them counts as a server error of the dispatcher. A denial that marked "this session
  does not exist" would let the dispatcher drop the task at once.
- Whether a storage failure that fails the harness counts towards the library's restart limit has not been tested. By
  the library's stated rule it does: a harness that cannot write cannot mark its tasks as stopped, and the next open
  counts every task it finds running.
