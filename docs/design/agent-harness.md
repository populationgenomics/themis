# Design: the agent harness

**Related:** [`session-store.md`](session-store.md) (where a session's transcript is stored, who may write it, and how a
worker is started and stopped); [`sandbox-worker.md`](sandbox-worker.md) (the worker, its launches and the agent's
guest); [`agent-runtime.md`](agent-runtime.md) (the agent as Themis defines it: system text, skills, sub-agents, model
and effort); [`tool-surface.md`](tool-surface.md) (the agent's tools and the rule for adding one);
[`security.md`](security.md) (trust boundaries and egress); [`data-retention.md`](data-retention.md) (where case content
lives and how it is erased); [`cost-monitoring.md`](cost-monitoring.md) (how model spend is counted);
[`../runbooks/claude-api-wif.md`](../runbooks/claude-api-wif.md) (federated credentials for the Claude API).

## Overview

An agent run is a loop. A model is asked what to do next, it answers with text or with tool calls, the tool calls run,
and their results go into the next request. Something has to run that loop, store the conversation it produces, and
carry on when a process dies in the middle of a run.

The obvious choice is a hosted loop. Anthropic Managed Agents runs the loop on Anthropic's servers and keeps the
conversation there, so the loop holds nothing of ours and Themis builds neither storage nor scheduling for it. The
choice breaks on where the conversation then lives. A transcript quotes the case it is about: the clinical context, the
variants, and the agent's reasoning over them. Kept at Anthropic it sits outside Australia, the search that an erasure
runs cannot read it, and no retention arrangement covers it. Anthropic offers zero data retention for the Messages API,
and the Managed Agents service that it runs is not eligible.

So Themis runs the loop itself, with [Pi Durable](https://github.com/earendil-works/pi/tree/main/packages/durable), a
TypeScript library that commits every step of a run to storage before it shows the step to anyone. The process that runs
the library is **the harness** ([`apps/harness`](../../apps/harness)). The transcript is rows in our own Postgres. What
still goes to Anthropic is the model requests, over the Messages API. Each request leaves through the model exit, a
check that keeps it to a fixed list of features. The list is how the deployment stays within what zero data retention
covers, as far as Anthropic has stated it.

Most of this doc is about where the harness runs. The agent's tools already run in the sandbox job, and the job is a
privileged place: its service account reads the storage of the deployment's datasets, and its container has ordinary
egress to the internet. The harness is our build of a large npm dependency tree that changes often. Run as an ordinary
process in the job, a fault in any of those packages could read dataset files and send them anywhere. The harness
therefore runs as a child of the sandbox worker inside a sandbox of its own, with no network and no credential. It has
two exits, and both end in the worker. One is a gRPC socket for tool calls, storage calls and telemetry. The other is a
local port for model requests. The worker checks what each request asks of Anthropic, adds the credential, and forwards
it. A fault in the harness can then reach what the agent can reach already, and the transcript of its own Analysis.

This confinement is not the boundary that Themis's security rests on. That boundary is the one around the agent's guest,
where model-written code runs. The harness is our own build, and its sandbox guards against a compromised dependency
inside it, a threat that Themis defends against only where the defense is cheap
([`security.md`](security.md#defended-only-where-it-is-cheap)). The design keeps the structural measures and builds
nothing on top of them.

The library covers the loop and assumes one long-lived process with a local disk. A sandbox job is neither, so three
things are left to Themis: a place for the transcript, a guarantee that one worker writes it at a time, and a way to
start a worker when a message arrives. [`session-store.md`](session-store.md) designs those. This doc covers the rest:
how a tool call crosses from the harness to the agent's guest, what a crash does to a run, what zero data retention
requires of the harness, how its telemetry gets out, and how the library is upgraded.

Parts of the design have not run yet, among them the harness under the sandbox's system-call filter. §Open questions
says what has run and what has not.

## Background

### The loop and Pi Durable

Pi Durable is one of a family of MIT-licensed packages. The harness imports five of them: `pi-durable` for the loop,
`pi-ai` for model requests, `chord` for the mutable state it stores, `pi-telemetry` for the tracing interface, and
`pi-images` for scaling an image that a tool returned. "Pi" below means the library as a whole.

Pi keeps everything about one session in a **session storage**. Four of its terms recur in this doc:

- An **entry** is one immutable record of the transcript: a user message, a model reply, a tool result.
- A **document** is a small piece of mutable JSON. The document `pi.live` holds the reply that is being streamed and the
  output of the tools that are running.
- A **task** is a unit of work that Pi can resume: one model request, one tool call, one compaction. Pi records a task
  before it starts the work, and that record is what a later process finds.
- A **commit** is one atomic write to session storage. Pi commits a step before it shows the step to anyone, so a reader
  never sees something that a crash could take back.

When a process that runs Pi dies, another process opens the same session storage and Pi continues from the last commit.
Themis keeps one session storage per Analysis, behind the session store ([`session-store.md`](session-store.md)).

### The sandbox job

The agent's tools run in a Cloud Run job, one execution per stretch of work on an Analysis
([`sandbox-worker.md`](sandbox-worker.md)). The trusted process in it is **the worker**, a Python process. For each tool
call the worker makes one **launch**: it starts a **guest**, a process tree that
[postern](https://github.com/populationgenomics/postern), our sandbox library, confines with bubblewrap. A guest has an
empty network namespace, no capabilities, a read-only root file system and a seccomp filter. Its only exits are the ones
the worker opens for it:

- A **hatch** is a gRPC server in the worker, bound into the guest as a Unix socket. It refuses every method outside an
  allowlist, and it adds the session token to each call it forwards.
- A **port forward** is a TCP port on the guest's loopback. Postern opens the port inside the guest's network namespace
  and hands the listening socket to a process on the trusted side, which then serves it. The **file channel**, through
  which the agent's guest reads the files of its session, is such a port.

The **session token** is what binds an execution to its Analysis. The dispatcher derives it and starts the job with it,
and each service resolves it to the Analysis, its Project, its data scope and its ClinVar mask
([`rpc-authorization.md`](rpc-authorization.md)). The worker holds the token, and the guest never sees it.

## Design

### One run, end to end

A curator's message reaches the agent, and the agent's work reaches the curator, by the path below. Each step is decided
in the doc that the list links to, and this figure is the map across them.

```mermaid
flowchart LR
    subgraph job["sandbox job: one execution"]
        harness["the harness<br/>Pi Durable's loop, in a sandbox of its own"]
        worker["the worker"]
        guests["agent guests<br/>one launch per tool call"]
        harness -->|"5 · tool calls, storage calls"| worker
        worker -->|"5 · launches"| guests
    end
    browser["browser"] -->|"1 · create, steer, interrupt, poll"| bff["web tier (BFF)"]
    bff -->|"2 · append an inbound message"| store["session store"]
    store -->|"3 · enqueue a wake-up"| tasks["Cloud Tasks"]
    tasks -->|"4 · deliver"| disp["dispatcher"]
    disp -->|"4 · does this Analysis need a worker?"| store
    disp -->|"4 · start an execution, with the session token"| worker
    worker -->|"5 · lease, reads, commits"| store
    worker -->|"6 · model requests, credential added"| anthropic["Anthropic<br/>Messages API"]
    store -->|"7 · the transcript since a cursor"| bff
    store --- pg[("Postgres")]
```

1. The browser calls the web tier to create an Analysis, to steer or interrupt a run, and to poll for what is new
   ([`conversation-view.md`](conversation-view.md)).
1. The web tier stores the kickoff, the steer or the interrupt as an **inbound message** in the session store. It makes
   no call to Anthropic ([`session-store.md`](session-store.md#inbound-messages)).
1. In the same call, the session store enqueues a **wake-up**, a Cloud Tasks task that asks whether this Analysis needs
   a worker.
1. The dispatcher receives the wake-up and asks the session store. If no worker holds the Analysis and work is waiting,
   the dispatcher starts a job execution with the session token. A scheduled sweep asks the same question every five
   minutes for every Analysis that has work and no worker, so a lost wake-up or a dead worker delays a run and does not
   strand it ([`session-store.md`](session-store.md#waking-a-worker)).
1. The worker prepares the execution, takes the writer lease, which makes it the one writer of the Analysis's
   transcript, and starts the harness ([`sandbox-worker.md`](sandbox-worker.md)). From then on it serves the harness: it
   runs each tool call in an agent guest, and it passes the harness's reads and commits on to the session store.
1. The harness's model requests go to the Messages API by way of the worker, which adds the credential. Everything else
   that the harness sends goes to the session store or to our telemetry, also by way of the worker.
1. On each poll the web tier reads the entries that are newer than the browser's cursor, together with the live state
   ([`session-store.md`](session-store.md#what-the-web-tier-reads)).

When the harness has nothing left to run and no inbound message is waiting, the harness and the worker exit, so nothing
runs while an Analysis is idle ([`session-store.md`](session-store.md#how-a-worker-exits)). Whether the agent has
finished what the curator asked for is a question of its own. The workbench and the run-review loop read the answer from
the web tier, which computes it from the stored records by one rule
([`agent-runtime.md`](agent-runtime.md#the-agents-turn)).

### Who does what

Seven things have to be done for an agent to run. The table says who does each, and for comparison who would do it under
a hosted loop.

| Responsibility                           | With a hosted loop (Managed Agents) | In Themis                                | Described in                                                                   |
| ---------------------------------------- | ----------------------------------- | ---------------------------------------- | ------------------------------------------------------------------------------ |
| Model requests                           | Anthropic                           | Anthropic, over the Messages API         | [Model access](#model-access)                                                  |
| The agent loop                           | Anthropic                           | Pi, in the harness                       | this doc                                                                       |
| Sub-agents and compaction                | Anthropic                           | Pi, in the harness                       | [`agent-runtime.md`](agent-runtime.md)                                         |
| The session log                          | Anthropic, as an event log          | Themis: the session store, over Postgres | [`session-store.md`](session-store.md#session-storage)                         |
| One worker per session                   | Anthropic, as a work-queue lease    | Themis: a writer lease with an epoch     | [`session-store.md`](session-store.md#one-writer-per-analysis)                 |
| Starting a worker when a message arrives | Anthropic, as a webhook             | Themis: a wake-up through Cloud Tasks    | [`session-store.md`](session-store.md#waking-a-worker)                         |
| Tool execution                           | Themis: the worker and postern      | Themis: the worker and postern           | [`sandbox-worker.md`](sandbox-worker.md), [`tool-surface.md`](tool-surface.md) |

The library supplies the second and third rows. It has no counterpart for the fourth, fifth and sixth, and the reason is
the same for all three: Pi assumes a single long-lived process with a local disk.

- Its storage backends (memory, a SQLite file, a directory of JSONL files, IndexedDB, Cloudflare Durable Objects) are
  all local to one machine. A job execution's disk disappears with the execution, and the web tier, which has to read
  the transcript, is a different service.
- Its documentation states that one process writes a storage at a time and that the library does no locking across
  processes. A second job started for the same Analysis would write beside the first.
- It keeps its timers in the process and takes its inputs from the code that embeds it. A job that exits when a run ends
  holds no timer and receives no message.

Owning these three is the cost of running the loop ourselves. The lease and the wake-up are correctness code: a mistake
in them either lets two workers write one transcript or leaves a curator's message unanswered, and a hosted queue takes
both risks off its user. [`session-store.md`](session-store.md) says how each case is handled.

What Themis gets for that cost goes beyond where the transcript lives.

- The transcript is in Cloud SQL in Australia. An erasure deletes it with its Analysis, and model requests can come
  under zero data retention ([`data-retention.md`](data-retention.md)).
- The limits of a hosted loop become our choices. Managed Agents hands out one tool call at a time, refuses a steer
  while a tool is running, and fixes how deep and how wide delegation goes. Here tool calls run concurrently, and a
  steer joins the run after the current round of tools.
- Entries are immutable and ordered, so the workbench polls from a cursor and a poll's size does not grow with the run.
  A hosted event log has no "since" cursor.
- The agent's prompt, tools and skills ship in the job's image with the harness, in one deploy.

### Where the loop runs

The harness is a TypeScript process run on [Bun](https://bun.sh), as the web application is. The question of this
section is where that process runs, because the answer decides what a fault in it can reach.

The obvious place is beside the worker, as an ordinary child process. The worker already supervises one child, the file
channel's process, and a pipe between two processes is the least there is to build.

It breaks on what a process in the sandbox job can do. The job's service account can read the storage of the
deployment's datasets and the whole resources bucket, and it may call the auth, sample metadata, evidence and sheaf
services. Any process in the job can get that account's token from the metadata server, and the container has ordinary
egress. Only the agent's guest is cut off from all of that. A harness that ran as a plain child would add Pi, its
sibling packages and the SDKs of the four model providers that `pi-ai` depends on to the code that runs with that reach.
A fault in one of them, or one compromised release among them, could read dataset files and send them to any host.

A hosted loop does not have this problem, because the loop then runs in another company's infrastructure and holds
nothing of ours. The design below restores that property inside the job. The harness is confined in the way the agent's
guest is: no network, no credential, and only the exits that the trusted side opens for it.

```mermaid
flowchart LR
    subgraph job["sandbox job: its account reads dataset storage and calls our services"]
        subgraph hs["postern sandbox for the whole execution: no network, no credential"]
            harness["the harness<br/>Pi Durable's loop on Bun"]
        end
        worker["the worker (Python)<br/>session token · access token for inference"]
        subgraph gs["postern sandbox per tool call: no network, no credential"]
            guest["agent guest"]
        end
        harness -->|"the harness's hatch<br/>tool calls, storage calls, telemetry"| worker
        harness -->|"the model exit<br/>POST /v1/messages on a loopback port"| worker
        worker -->|"one launch per tool call"| guest
    end
    worker -->|"storage calls,<br/>session token added"| store["session store"]
    worker -->|"model requests,<br/>access token added"| anthropic["Anthropic<br/>Messages API"]
    worker -->|"spans and metrics"| telemetry["Telemetry API"]
    worker --> services["dataset storage and<br/>our internal services"]
```

The harness is a child of the worker, inside a postern sandbox of its own. Both of its exits end in the worker, which
makes the storage calls and the model requests on its behalf. The table says what each process in the job holds.

| Process                    | Confinement                                            | Network          | Credentials it holds                                                            |
| -------------------------- | ------------------------------------------------------ | ---------------- | ------------------------------------------------------------------------------- |
| The worker                 | none: it is the trusted process                        | the job's egress | the session token, the job account's token, the access token for model requests |
| The file channel's process | none: a child of the worker, with an empty environment | the job's egress | the job account's token                                                         |
| The harness                | a postern sandbox, for the whole execution             | none             | none                                                                            |
| An agent guest             | a postern sandbox, for one tool call                   | none             | none                                                                            |

The consequence for a fault in the harness follows from the two exits. Through the hatch the harness can run tool calls
in an agent guest, as the model can by asking for them, and it can read and write the session storage of its own
Analysis, which it does in normal operation. Through the model exit it can send a model request to Anthropic under our
credential, with client tools only and with nothing in it that Anthropic would fetch or store. It cannot reach the
metadata server, a service of ours, another Analysis's transcript or any other host, and it cannot have Anthropic reach
one for it.

The two sandboxes do not carry the same weight. The guest's boundary holds model-written code, and it is the control
that matters. The harness's sandbox guards against a compromised dependency in our own build, which Themis's threat
model places in a class of its own: defended only where the defense is cheap
([`security.md`](security.md#defended-only-where-it-is-cheap)). Running the harness without a sandbox would be
defensible, so this placement already goes further than the threat requires. The measures of this doc are kept on those
terms because they are structural: the sandbox, the hatch with its allowlist, the model exit's check of a request's
shape, the epoch that the worker sets, and the telemetry resource that the worker replaces. Nothing is built on top of
them.

Nothing defends an execution against its own harness either. A harness with a fault can exhaust the job's memory, stall,
crash the worker or waste model requests. The worker serves one execution, so the worst outcome is that this run ends,
or a cost that budgets and alerts cover. No bound, accounting or timeout is added against that beyond what ordinary
function needs ([`security.md`](security.md#not-defended)).

The agent's guest is in the same position. It holds no credential that model-written code could extract, at the price of
one local hop through a hatch for every call it makes ([`sandbox-worker.md`](sandbox-worker.md)). Outside the job the
split continues: the web tier holds no credential for Anthropic, and the session store is the only holder of the
database login for the transcript ([`session-store.md`](session-store.md#who-may-call)).

Tests that need a real sandbox hold the placement
([`test_harness_sandbox.py`](../../themis/services/sandbox_worker/tests/test_harness_sandbox.py)). They launch a
stand-in process as the worker launches the harness and read the sandbox's properties off it. From inside, the metadata
server and the internet are unreachable, nothing of the agent's world or of the worker's environment is present, and an
rpc outside the hatch's list is refused. An exit of the stand-in that nobody asked for ends the execution. One further
test launches the built harness in its sandbox and follows a run from a kickoff through a tool call to the release of
the lease. What a later harness does with a run that a crash cut off is tested in the harness's own suite, against a
stand-in for the session store.

The placement also settles which language each part is written in. Pi Durable is TypeScript. The worker, postern, the
hatches and the git mirror are Python and stay Python. The two meet at the hatch, which carries whole tool calls and
storage calls.

#### The launch

Every other launch the worker makes lasts one tool call, or one git command of the worker's, and ends under that call's
time limit. The harness's launch lasts for the whole execution, which can be hours. Postern has an interface for such a
launch: `astart` returns a running process whose output the worker reads as it arrives and which the worker can stop.

The worker starts the harness once it holds the writer lease. The lease comes with an epoch, a counter by which the
session store refuses a writer that was replaced, and the worker keeps it to itself
([`session-store.md`](session-store.md#one-writer-per-analysis)). It relays what the harness prints to the job's log. If
the harness exits when nothing asked it to, the worker ends the execution, as it does when the file channel's process
dies. It starts no second harness, for the same reason: an exit that nobody asked for is a fault that someone has to
look at, and the next execution continues the run in any case (§"What a crash does to a run"). The worker also ends the
execution when the model exit stops accepting connections, because no model request can leave the harness after that.

The harness has a sandbox profile of its own, with a root file system of its own. The build compiles the harness into
one executable ([`apps/harness/scripts/build.ts`](../../apps/harness/scripts/build.ts)): Bun's compiler puts the
runtime, the harness's code and every package that it imports into a single file. The executable also carries the
agent's definition, which is the system text, the tool declarations, the name, description and digest of each skill, and
the commit that the image was built from ([`agent-runtime.md`](agent-runtime.md)). The root file system holds that file
and the shared libraries that it is linked against, so the harness sees none of the worker's userland. The image build
runs the executable once with only that root around it. The build fails if the executable cannot start there or cannot
load what it embeds, so a library that the root lacks is found at build time and not at an execution's start.

The worker knows nothing of the harness's build, and it needs two facts about it: the command line to launch, and the
storage format to state when it asks for the lease ([`session-store.md`](session-store.md#one-writer-per-analysis)). The
build writes both into a manifest, a small JSON file that lies in the image outside the harness's root, and the worker
reads it once at its start ([`harness_manifest.py`](../../themis/services/sandbox_worker/harness_manifest.py)). A
manifest that is missing or malformed stops the worker there.

The sandbox holds nothing of the agent's world: no workspace, no port of the file channel, and none of the hatches that
the agent's guest has. Everything else is what every postern guest gets, which is an empty network namespace, no
capabilities, postern's own init as the first process, and the seccomp filter.

The profile's host user, its address-space cap and its seccomp filter each need care.

- The harness runs as a host user of its own, different from the user of the agent's guests. Linux counts the limit on
  the number of processes per user, across everything in the job that runs as that user. If the harness shared the
  agent's user, a fork bomb in an agent's guest would leave the harness unable to start a thread. A postern profile
  takes the host user to run as. The deploy then has to make the harness's files readable by that user, because postern
  binds them into the sandbox as that user.
- Postern can cap a guest's address space, and that cap is off for the harness. A JavaScript runtime reserves far more
  address space than it uses, so a cap sized for its real use would stop it at start. The harness's memory is bounded by
  the job's memory limit, which it shares with the worker and the agent's guests
  ([`sandbox-worker.md`](sandbox-worker.md)).
- The seccomp filter is the same as the agent's, and that is a risk. It blocks `io_uring_setup` among other system
  calls, and JavaScript runtimes use that call where they can. The built harness has run as a plain process and has not
  yet run under the filter (§Open questions).

When the job is told to stop, the worker terminates the launch. The init that postern runs in the sandbox passes the
signal to the harness, which closes Pi. Pi treats a close differently from a crash: it writes the tasks it stopped back
as pending and counts no restart for them. A harness that is killed before it has closed is a crash, with the
consequences of §"What a crash does to a run".

The harness's exit status says how it ended. It is 0 only when the worker has answered `Idle` that the lease is
released. Every other end has a status of its own and one line in the job's log: a lost lease, a storage failure, an
environment or a list of models that the harness cannot use, an execution that the worker is ending without a release,
and a stop by signal ([`apps/harness/src/main.ts`](../../apps/harness/src/main.ts)). The worker ends the execution in
the same way after every exit that it did not ask for, so the statuses serve whoever reads the log. It reads one of
them. A harness that cannot use its environment or its list of models exits before it has opened the session, and no
worker after it would fare better. Its last line then states the reason after a fixed prefix, and the worker records
that reason for the curator ([`sandbox-worker.md`](sandbox-worker.md#a-harness-that-exits-unasked-ends-the-execution)).

#### The harness's hatch

The agent's guest reaches our services through a hatch. The harness gets a second hatch of the same kind, with an
allowlist of its own. It carries two interfaces. One is `HarnessHost`, a service that the worker implements itself
([`harness_host.proto`](../../schema/proto/themis/harness/rpc/harness_host.proto)). The other is the part of the session
store's interface that the harness's storage needs
([`session_store.proto`](../../schema/proto/themis/rpc/session_store.proto)), which the worker forwards.

- `HarnessHost.RunTool` runs one tool call. It is a server-streaming rpc: the call goes in, and pieces of output and
  then the result come out. §"A tool call, end to end" follows one through.
- The session store's storage rpcs are the typed reads, `Commit`, `ReadInbound` and `AckInbound`
  ([`session-store.md`](session-store.md#typed-operations)). The worker forwards each to the session store, with the
  forwarder pattern that the agent's hatch uses for evidence calls, and it sends each under its own claim, which carries
  the session token. The harness therefore never holds the token, and the session store scopes every call to the
  Analysis that the token resolves to. The harness polls for inbound messages over the same route and hands a kickoff or
  a steer to Pi ([`session-store.md`](session-store.md#inbound-messages)).
- `HarnessHost.Idle` is how an execution ends. Pi reports that nothing is runnable also while a task only sleeps, for
  example for the two seconds before a model request is retried. The harness waits out a timer as near as that in its
  own process, because ending the execution would cost a start of several minutes. Pi arms the timer of such a sleep
  itself and reads its clock again when the timer fires. A timer that fires a moment before the sleep is due, as it can
  after a correction of the wall clock, is therefore armed again, and the task wakes. A harness that armed the timer in
  Pi's place would be told of each sleep once, and a wake that came too early would leave the run paused with nothing
  left to wake it. When nothing is runnable and no near timer is pending, the harness closes its storage and calls
  `Idle` with the earliest timer that Pi holds, and the worker answers stop or continue
  ([`session-store.md`](session-store.md#how-a-worker-exits)).
- `HarnessHost.ExportTelemetry` carries the harness's spans and metrics (§Telemetry).

`Idle` does not always end with one of its two answers, and the harness acts on each failure differently. The contract
has the status of each case.

- The worker no longer holds the lease, because another worker has taken it. The harness exits, as it does after a
  release, and its exit status says that the lease is lost.
- The execution is ending on another cause, or the session store gave no answer about the lease. Nothing is released,
  and the harness exits. The lease then runs out, and the sweep has the next execution started
  ([`session-store.md`](session-store.md#waking-a-worker)).
- A tool call is still open after the worker has waited for the open calls to end. This is the tail of a call that the
  harness cancelled and whose launch has not ended yet. The worker has pushed nothing and released nothing, and the
  harness reports again.

The lease's epoch travels in the same claim, and the harness never chooses it. The obvious place for the epoch is a
field of each request that writes, which the worker's forwarder would overwrite on the way through. That design is safe
only for as long as the forwarder overwrites the field in every request that has one. Suppose a later rpc with an epoch
field joined the hatch and the forwarder was not taught about it. A harness with a fault could then send the epoch of
the worker that replaced its own, and the check that ends a stale writer would pass. So no request of the session store
has a field for the epoch. The worker puts the epoch that it was granted into the claim of every call it sends, its own
and the forwarded ones. The harness cannot reach the claim, because the worker builds it and passes on no metadata of
the call that came through the hatch ([`session-store.md`](session-store.md#one-writer-per-analysis)).

On the harness's side the hatch is a gRPC client over the Unix socket, with TypeScript stubs for the two interfaces
([`apps/harness/src/hatch.ts`](../../apps/harness/src/hatch.ts)). The client is connect-node's gRPC transport, which is
given a function that connects to the socket, and it runs under Bun as it does under Node. The hatch stays open for as
long as the launch runs.

##### Message sizes

gRPC bounds a message at its receiver, and a gRPC server takes a request of at most 4 MiB unless it is built with an
option that says otherwise. The largest thing that the harness sends is a commit with a tool result that holds an image.
A `read` of a photograph can return several MiB, and base64 adds a third.

The obvious fix raises the limit of the hatch's server. Postern builds that server and takes no server options for it,
so the fix would be a change to postern for the sake of one message. The harness is built to fit the default instead.
Pi's image-fitting step scales an image down to a size limit before the result is stored, and the harness sets that
limit to about 2 MiB of encoded image for every model. A commit then holds one such image, the result's text and a few
records beside them, and stays under 4 MiB. The smaller image has a second use. Without a message thread a stored image
travels again with every later model request, so each MiB that the fitting saves is saved on every one of those requests
as well (§"What is given up").

Pi can send several commits as one storage call, and such a group has no size bound: four `read` calls on images that
finish together make one call of about 8 MiB. The storage package therefore splits a call into several `Commit` rpcs
under a byte budget, which the harness sets below the hatch's limit, so that no request exceeds it
([`session-store.md`](session-store.md#the-storage-package)).

Replies are bounded at the harness, which is their receiver, and there the harness's client states a higher limit than
the default. A tool's result arrives with its image as the tool produced it, before the fitting, and a read of the
session store returns several records at once. The numbers are in one module on each side
([`apps/harness/src/limits.ts`](../../apps/harness/src/limits.ts),
[`harness_hatch.py`](../../themis/services/sandbox_worker/harness_hatch.py)).

##### How the allowlist is declared

The allowlist of the agent's hatch is generated from the rpcs that admit the agent
([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md)). That mechanism cannot serve the harness's hatch. The agent's
list follows from who an rpc admits, and nothing admits the harness: `HarnessHost` sits behind no interceptor, and the
forwarded calls arrive at the session store as the worker's. A list written by hand in the worker would work. It would
state which rpcs a harness can reach in a place apart from the contracts, and only review would keep the two in step.

So an rpc states in its contract that it is on the harness's hatch, with a method option of its own beside the one that
names its callers ([`sandbox_options.proto`](../../schema/proto/themis/rpc/sandbox_options.proto)). The code generation
that writes the agent's allowlist writes the harness's from that option
([`tools/schema/harness_hatch.py`](../../tools/schema/harness_hatch.py)), and the generated list is committed, as the
stubs are. The option says where a call may enter and admits nobody at a service. An rpc without it is off the hatch, so
a new rpc of the session store stays out of the harness's reach until someone marks it.

Tests over the compiled contracts hold the list to what it stands for
([`schema/tests/test_harness_hatch.py`](../../schema/tests/test_harness_hatch.py)). The committed list is what the
contracts mark. Every rpc of `HarnessHost` is on it, since the hatch is the only way to that service. Every forwarded
rpc admits the sandbox worker, since that is the principal it arrives under. The lease rpcs and the record of a failed
start are off it, because a harness that could take or release the lease could choose its epoch. And the two lists share
no rpc: nothing on the harness's hatch admits the agent's guest, and the agent's hatch carries none of these rpcs.
Model-written code in a guest can therefore neither read the transcript nor start a tool call of its own through a
hatch.

#### The model exit

`pi-ai` speaks HTTP to a base URL, so model requests need an exit that looks like a host and a port. A port forward
provides one: postern opens a listening socket inside the harness's network namespace and hands it to the worker, and
`pi-ai` is given `http://127.0.0.1` with that port as the base URL of each model.

The obvious reading of "the harness may talk to Anthropic and to nothing else" is a forward with a fixed destination. A
fixed destination is too weak in two ways. It admits every account at Anthropic, so a compromised harness could send
what it holds to the Messages API under a key of someone else's. And a fixed host is not a fixed destination, because a
request to the Messages API can ask Anthropic to act elsewhere. A request that declares a server tool, such as web
search, web fetch or code execution, has Anthropic fetch from other hosts or run code with what the conversation holds.
A request that names an MCP server has Anthropic call that server, and a file reference has Anthropic store or read a
file.

The smallest case needs no tool at all. A content block can give an image as a URL in place of the image's bytes, and
Anthropic then fetches that URL. Suppose a harness with a fault sends a message with an image block whose URL is
`https://collector.example/?q=` followed by a paragraph of the clinical context. Anthropic requests that address, and
the paragraph arrives at a host that the harness chose. The request declares no tool and asks for no beta feature, so a
check of the tools or of the beta header would pass it.

The worker's listener therefore does more than fix the destination. It forwards a request only if the request's shape is
on an allowed list, and it refuses everything else.

- It accepts `POST /v1/messages`, also in the form with a query string that the Anthropic SDK uses for a request with
  beta fields, and forwards it to `api.anthropic.com`. It refuses every other method and path, and every API version but
  the one whose request shape its lists describe.
- It writes the headers of the outgoing request itself. Of the request that arrived it takes over the API version and
  the beta features, each as a value from an allowed list, and no other header. A credential that the request arrived
  with is dropped by that rule, in whichever header it came. The listener adds the access token, which the worker gets
  by the federation exchange of [`themis/clients/anthropic_wif.py`](../../themis/clients/anthropic_wif.py), and the beta
  feature `oauth-2025-04-20` that goes with such a token (§"Model access"). A request that can only carry our token
  lands in our workspace. A token can be revoked before it expires, so the listener answers a rejected token with one
  further attempt under a new one.
- It checks the beta features that the request asks for against an allowed list, and refuses a request that asks for one
  outside it. The beta feature of the token is not on that list, so a request that asks for it is refused like one that
  asks for an unknown feature.
- It reads the request's body, parses it with the standard JSON parser, and holds the parsed request to an allowed
  shape. The shape is a tree. For every object it lists the fields that the object may have, and for every object that
  states its kind, such as a content block or the source of an image, it lists the kinds that are allowed. A field or a
  kind that is not listed is refused. Every top-level field is therefore a listed one. Every entry of `tools` is a
  client tool, which has a name, a description and an input schema and no `type` of a server tool. Every content block
  is text, thinking, a tool call, a tool result, a client tool that is added or withdrawn in mid-conversation, or an
  image whose bytes are in the request. A server tool fails the rule for tools, and an MCP server fails the rule for
  top-level fields, since the field that names it is not listed. An image or a document that is given as a URL or as the
  id of a stored file fails the rule for content blocks. The check leaves two parts unread, the input schema of a tool
  and the arguments of a tool call, because Anthropic passes both to the model as data.
- It forwards the request that it checked, written out again as JSON, and never the bytes that arrived.
- It passes the reply's status and body back as they arrive, with the few response headers that `pi-ai` reads, and reads
  the token usage that the reply reports.

The lists are data in one module, and each entry states why it is there
([`model_exit_request.py`](../../themis/services/sandbox_worker/model_exit_request.py)).

The exit writes the request out again so that what Anthropic receives is what the check saw. The obvious exit checks the
body and passes the same bytes on. That design is safe only if the worker's parser and Anthropic's read every body
alike, and JSON leaves room for two readers to differ. Take a body that gives the field `tools` twice, first with a web
fetch tool and then with a client tool. A parser that keeps the last value sees a client tool, and a reader that kept
the first would run the web fetch. An exit that forwarded the bytes would have to find every ambiguity of that kind in
them. An exit that forwards its own serialisation of the parsed request has none to find, because the outgoing body
holds each field once, with the value that was checked. The standard parser accepts two things that cannot be written
out as JSON, the constants `NaN` and `Infinity` and half of a surrogate pair, and the exit refuses a body that holds
either.

The exit defends against one thing: a request that has Anthropic contact a host or store data on the harness's behalf,
or that leaves under a credential other than ours. The party it guards against is the harness, so the check belongs to
the class that Themis defends only where the defense is cheap
([`security.md`](security.md#defended-only-where-it-is-cheap)), and a plain check of the shape on a standard parse is
the whole of it. The exit does not defend its own memory or time against the harness. A hostile body can make the
standard parser allocate a gigabyte, and the exit does not bound that. It keeps no account of the bytes it holds and has
no parser of its own, because a harness that exhausts or stalls the exit ends its own run and no other
([`security.md`](security.md#not-defended)). It does not hold the model that a request names to the deployment's list
either. A harness with a fault could ask a dearer model, and that is a cost, which budgets and alerts cover.

The exit's own bounds are there for ordinary function
([`model_exit.py`](../../themis/services/sandbox_worker/model_exit.py)). It refuses a body above a cap on its length,
which lies far above what a conversation takes, so that a harness with a fault is told what went wrong. It closes the
connection of a client that has not sent its whole request within a set time, because a request over a loopback
connection arrives in a fraction of a second and a client that takes minutes is stuck. And it gives up on a request when
Anthropic has sent nothing for a set time, before a reply or within one.

The lists are written from the requests that `pi-ai` builds, and a refused request fails the run, so the harness and the
exit have to stay in step across two languages. A committed recording keeps them so. The harness's suite runs one
conversation for every model of `pi-ai`'s catalogue, configured as the harness configures a model, and the distinct
shapes of the requests it sends are committed
([`model-requests.json`](../../apps/harness/src/testing/model-requests.json)). One test fails when `pi-ai` builds a
shape that the recording lacks, and another holds every recorded shape to the exit's check
([`tests/test_harness_model_requests.py`](../../tests/test_harness_model_requests.py)). An upgrade of `pi-ai` that adds
a field, a kind of content block or a beta feature therefore fails a test before a run meets it.

The checks of the beta header and of the body keep every request to a fixed list of features. The list is how the
deployment stays within what zero data retention covers, as far as Anthropic has stated it (§"Zero data retention").

The listener counts the tokens of each reply, because it is the one place on the trusted side that every model response
passes. A reply stands for one billed attempt, or for several where a fallback model answered a request that the first
model declined (§"Model access"). The listener reads the usage of each attempt from the response stream and adds it to
the deployment's token counter, under the model that ran that attempt ([`cost-monitoring.md`](cost-monitoring.md)). A
count taken here comes from Anthropic's response and does not depend on what a harness reports. It also includes a
response whose harness died before storing it, which Anthropic bills all the same, and a reply that broke off is counted
with what it had reported by then.

The listener runs in the worker's own process. The reader who knows the file channel will expect a process of its own
here, because the file channel's server runs outside the worker for a security reason
([`sandbox-worker.md`](sandbox-worker.md)). That reason does not carry over.

The file channel's server parses requests that model-written code composes, and it needs no credential. Running it
outside the worker costs little and keeps the least trusted input away from the session token. The model exit's only
client is the harness, which is our own build. The worker already parses the harness's requests on the hatch, and the
hatch has to stay beside the session token because adding that token is its job. A second parser of the same client's
input adds little to what the worker's process is exposed to.

The listener also has to hold a credential wherever it runs, namely the access token for model requests. A process of
its own would keep that token apart from the session token. [`sandbox-worker.md`](sandbox-worker.md) records what such a
separation is worth between two processes of the same user. It holds against a flaw that discloses memory and fails
against one that runs code, because code in either process can read the other's memory and environment.

Last, a helper process has to be started, watched and stopped, and its death has to end the execution. The file
channel's server earns that because it moves bulk data. Model requests are small by comparison.

The cost of this choice is that the worker's process holds two credentials, and parses the harness's HTTP requests and
their JSON bodies beside them.

#### What the placement asks of postern

The version of postern that the repository pins has both mechanisms: `astart` for the launch, and the port forward with
a handler of our own for the model exit. The worker already runs several sandboxes side by side, with a gRPC hatch, two
stream hatches, a port forward and a host user of its own. The new code is therefore ours: the harness's profile and
root file system, its hatch servicer, and the listener for model requests.

What the placement changes is how much rests on properties of postern that are open. Postern is our own library, so
these are settled in postern itself.

- A long launch has not been exercised. The hatch and the port forward have to serve one launch for hours while other
  launches come and go, and the launch has to end cleanly when the job receives its termination signal. Cloud Run kills
  the container ten seconds after that signal, and the worker's final push of the workspace shares those seconds.
- Postern has no memory bound per guest, and [`sandbox-worker.md`](sandbox-worker.md) lists one through a control group
  as open. The harness shares the job's memory with the agent's guests, so one guest that exhausts it takes the loop
  down with it.
- A listener that forwards to one fixed upstream and adds a credential is a general need. Postern ships a stock handler
  for splicing a stream hatch to a subprocess, and it could ship this one in the same way, so that it is reviewed once.

### A tool call, end to end

The agent's six tools (`shell`, `read`, `write`, `edit`, `glob`, `grep`) are Pi tools that the harness declares
([`tool-surface.md`](tool-surface.md)). None of them does its work in the harness. The harness has no workspace and no
file channel, so each tool's implementation is one call of `RunTool`, and the worker runs the call in an agent guest as
one launch. The figure follows a `shell` call with example values.

```mermaid
sequenceDiagram
    participant A as Anthropic
    participant H as harness
    participant W as worker
    participant S as session store
    participant G as agent guest
    A-->>H: reply, through the model exit: tool call c-17,<br/>shell {command: "python3 scratch/score.py"}
    H->>W: Commit: the assistant entry, then a task for c-17 with replay "unsafe"
    W->>S: Commit, session token added
    H->>W: RunTool(shell, c-17, trace context)
    Note over W: waits for a free guest slot, then passes the launch gate
    W->>G: launch: the shell shim runs the command
    G-->>W: "scored 100 of 400"
    W-->>H: output chunk
    Note over H: Pi puts the chunk into pi.live and commits it within a second
    G-->>W: exit status 0 and the text for the model
    W-->>H: result
    H->>W: Commit: the tool-result entry, task done
    W->>S: Commit, session token added
    H->>A: the next model request, through the model exit
```

Pi commits its intent before the tool runs. The task for the call is in session storage, with the call's arguments and
its replay class, before `RunTool` is sent. A process that opens the storage after a crash therefore knows that the call
was started and what to do about it (§"What a crash does to a run").

The request carries the harness's trace context, so the spans that the worker records for the launch hang under the
harness's span for the call (§Telemetry).

In the worker the call is one launch of a fresh guest, behind the launch gate, which resolves the session again where
the guest could read dataset files. A model reply can hold several tool calls, and Pi runs them concurrently. The worker
runs a bounded number of guests at once and queues the rest ([`sandbox-worker.md`](sandbox-worker.md)). A sub-agent is a
conversation inside the harness, with no process of its own, so each of its tool calls crosses in the same way and
competes for the same guest slots.

`shell` streams. The worker passes the command's output to the harness as the guest writes it, and Pi puts it into the
`pi.live` document, where a poll of the workbench finds it while the command still runs. The other tools return their
result in one piece.

A command can print faster and for longer than anything should relay. Take `yes`, left running for thirty minutes: it
prints gigabytes. The worker may leave output out of the stream, and the stream has to say so. Pi retains a bounded part
of a tool's output and records whether earlier output was dropped, and its interface for running output takes, with each
piece, a count of what was omitted before it. Each piece of the stream therefore states how much the worker left out
before it, in bytes and in line feeds, and the harness passes those numbers to Pi. Without them the stored output of
such a call would read as everything the command printed.

Cancellation travels the same route in reverse. An interrupt makes Pi abort the conversation, the abort cancels the
`RunTool` call, and the worker kills the launch on the gRPC cancellation. A call that reaches its time limit ends in the
worker in the same way, and its result says so.

A failure of the tool is a result, so that the model reads it, and a gRPC status on `RunTool` is a failure of the worker
or of the hatch. One status needs care. When the execution is ending, the worker cuts off each open call with a status
that says so, and then stops the harness. The harness does not turn that status into a tool result. It leaves the call
open until Pi aborts it, so the next execution finds a call that was cut off and treats it by its replay class (§"What a
crash does to a run"). A result would have told the model that the worker was busy, which is nothing that the model can
act on.

A result is text and images, because those are the two kinds of content that Pi can carry in a tool result. `pi-ai`
passes a block of any other kind to the model as if it were text or an image, without an error. `read` on a PDF
therefore returns an error that says so, where a document block would be mangled on the way to the model. An image
passes Pi's image-fitting extension before it is stored, which scales it down to the size that the harness sets for a
stored image (§"Message sizes"). A long text result is cut in the middle, so that the model sees its head and its tail.

A cut is a fact about the call that neither the model nor a curator could find out from the text alone. A result
therefore carries diagnostics beside its content, which is Pi's term for remarks about a call that are no part of the
tool's data. Each has a severity, a message and, where the kind of remark is a fixed one, a stable code. When the worker
keeps only the head and the tail of a text, a diagnostic says so, and Pi hands it to the model and to the workbench with
the result.

The tools keep their implementation in the worker and the guest ([`sandbox-worker.md`](sandbox-worker.md)), and the
harness declares each of them to the model with a name, a description and the schema of its arguments. Written by hand
in the harness, the declarations would be a second description of the same tools in a second language, and only a test
could hold the two together. The declarations are generated from the implementations instead, on the worker's side, and
committed as one JSON file that the harness imports
([`tool_declarations.py`](../../themis/services/sandbox_worker/tool_declarations.py)). A test fails when the committed
file differs from what the generator writes, so a changed schema reaches the model with the code that accepts it
([`tool-surface.md`](tool-surface.md)).

### Model access

`pi-ai` makes model requests with an API key that it is configured with. Themis has no such key. Each workload that
calls the Claude API exchanges its Google identity for a short-lived Anthropic token, under a federation rule that pins
its service account ([`../runbooks/claude-api-wif.md`](../runbooks/claude-api-wif.md)). `pi-ai` can make that exchange
itself when it is given an identity token, but the harness cannot use this, since it has no network and holds no
credential that it could exchange.

So the worker makes the exchange, and the model exit adds the resulting token to each request. The sandbox job's service
account has a service account and a federation rule at Anthropic for this, with the scope for inference, which is the
narrowest that reaches the Messages API. Setting those up is one request to an admin of the Anthropic organization. The
Anthropic SDK sends the beta feature `oauth-2025-04-20` with every request that it makes under a federated token, and
the model exit sends it with every request as well.

How `pi-ai` handles credentials and headers shapes the harness's side.

- `pi-ai` refuses to send a request without a credential, so the harness gives it a placeholder, which the model exit
  discards. The placeholder must not contain `sk-ant-oat`. `pi-ai` takes a key with that text in it for a Claude
  subscription login, and then sends Claude Code's identity headers, adds a system block of its own and renames the
  tools. A federated access token begins with that very text. This is a second reason, beside the placement, why the
  harness holds a placeholder and the worker holds the token: `pi-ai` would take the real token for a subscription login
  and rewrite every request.
- `pi-ai` computes the list of beta features for each request itself. The harness configures no `anthropic-beta` header,
  because a configured header replaces the computed list where one would expect it to add to it.

The model and the effort of an Analysis are chosen when it is created ([`agent-runtime.md`](agent-runtime.md)). `pi-ai`
knows models from a catalogue that ships with it. At start the harness looks up every model of the deployment's list in
that catalogue and stops if one is missing, so that a missing model fails an execution at its start, before a run
depends on it. The curator reads the harness's reason on the Analysis's page. A model id is confidential
([`deployment.md`](deployment.md#state-secrets-and-confidential-configuration)), so the reason gives the model's place
in the deployment's list and leaves the id out. The effort levels that an Analysis can choose map onto `pi-ai`'s
thinking levels of the same names. The harness imports the Anthropic provider alone. The SDKs of the other providers are
installed with `pi-ai` and never loaded.

`pi-ai` switches on server-side fallback and message threads by default, both beta features of the Messages API, and the
design treats them differently.

Server-side fallback stays on. For some models `pi-ai`'s catalogue lists fallback models and sends them with every
request, which allows Anthropic to answer with one of those models. The name suggests that fallback keeps a run going
while its model is overloaded, and it does not. Anthropic answers with a fallback model in one case only, which is that
the safety classifier of the requested model declined the request. A rate limit, an overload or a server error on the
requested model comes back to the caller as it is, and Pi's retry policy deals with it.

What fallback changes for a run is the outcome of a decline. Take a run on model A whose fallback is model B, and a
request that A's classifier declines. With fallback off, the reply is a refusal and the run ends there. With fallback
on, B answers the same request and the run goes on. The reply's assistant entry records that B wrote it, so whoever asks
which model a run used reads it there.

A fallback has consequences for the requests after it and for the bill.

- Anthropic's documentation says that after a fallback, later requests go straight to the fallback model for about an
  hour. For that routing Anthropic keeps a record, which holds a hash of the conversation's prefix and the model that
  served it, and no message content. A run can therefore continue on B for many requests after one decline. The page
  does not say whether the routing applies under zero data retention.
- Each attempt is billed at the rate of the model that ran it. A declined attempt can be billed too, for example when
  the decline came in the middle of the stream. The usage at the top of a response covers only the attempt that
  answered, and a record in the same response has each attempt. The model exit counts from that record, under the model
  that ran each attempt ([`cost-monitoring.md`](cost-monitoring.md)).

Message threads are off. §"Running without message threads" says what a thread is and what its absence costs.

#### How long the prompt cache lives

Every model request carries the whole conversation, and prompt caching keeps that affordable. A request marks the end of
a prefix, and Anthropic stores the prefix. A later request that begins with the same prefix reads it at a tenth of the
input price or less. A stored prefix has a lifetime, which starts again with every request that reads it. The request
that writes the prefix chooses the lifetime: five minutes, written at 1.25 times the input price, or an hour, written at
twice the input price.

The obvious choice is five minutes for every conversation. It has the cheaper write, and most requests of a run follow
the previous one within seconds. It fails for the coordinating agent, whose conversation takes the curator's messages
and starts the sub-agents ([`agent-runtime.md`](agent-runtime.md)). Once its sub-agents are at work, the coordinating
agent makes no request until a report comes back. In 198 sessions that the development deployment ran on Anthropic's
hosted loop, nearly all the costly gaps of more than five minutes between two requests of a conversation were such
waits. Their median was 13 minutes, and the conversation held about 360,000 tokens, all of which the next request wrote
again. Sub-agents rarely have a gap that long, and they write about half of all new tokens, so an hour would add to the
price of their writes and save little.

So the coordinating agent's requests ask for an hour, and a sub-agent's requests ask for five minutes. Take a wait of 13
minutes with 360,000 tokens in the coordinating agent's conversation, and count in tokens at the input price. With five
minutes, the conversation is written once at 1.25 and written again after the wait, which is 900,000. With an hour, it
is written once at 2 and read after the wait at a tenth, which is 756,000. One such wait pays for the dearer write, and
a run of the coordinating agent has several.

`pi-ai` places up to three markers in a request: on the last tool, on the system text and on the last message. All
markers of one request have the same lifetime, which also meets Anthropic's rule that a longer lifetime never follows a
shorter one. `pi-ai` takes the lifetime from a request option that holds for every conversation of a harness. The
harness sets that option to an hour, and for a sub-agent's conversation it removes the lifetime from each marker before
the request is sent, which leaves Anthropic's default of five minutes.

A sub-agent's markers never fall on a prefix that the coordinating agent stored. The tools come first in a request, and
a sub-agent's list lacks the sub-agent tool. The coordinating agent's first marker stands at the end of its own list, so
none of its stored prefixes ends where a marker of a sub-agent stands. Sub-agents share their tools and system text with
one another, at five minutes.

The two lifetimes have two prices, so the model exit counts the cache writes of each apart
([`cost-monitoring.md`](cost-monitoring.md#pricing-tokens-and-using-provider-dollars-where-they-exist)). §"Keeping the
cache warm with extra requests" has the alternative.

#### Zero data retention

Anthropic grants zero data retention by arrangement, per organization, and it covers the Messages API for
[eligible features](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention). Themis aims for it, and
that constrains what the harness may send.

Anthropic's retention page lists as eligible what the harness needs most: plain messages, prompt caching at both
lifetimes, thinking and effort, fine-grained tool streaming, system messages in mid-conversation and token counting.

The constraint comes from how an ineligible feature is treated. The page says that nothing blocks such a request unless
its table says so: the request is served, and its data is retained. The table marks few requests as blocked, and some
requests that use a message thread are among them. A harness that sent any other ineligible feature would therefore
break the arrangement without any error. `pi-ai` decides per request which beta features to ask for, and an upgrade of
it can add one. So the rule is enforced outside the harness, by the checks of the model exit (§"The model exit"). The
exit holds the list of beta features that a request may ask for and refuses a request that asks for any other.

The beta list alone would not hold the rule, because some ineligible features need no beta header. Code execution,
programmatic tool calling, Agent Skills and the newer versions of the web tools are each asked for in the body of a
request and nowhere else. The exit's check of the body refuses them, because each needs a tool entry, a top-level field
or a content block that is not on its lists. A feature that an upgrade of `pi-ai` adds then shows up as a failed model
request in a test, and its data never leaves the job.

A client tool can ask for retention too. `pi-ai` marks a tool as `strict` when the tool asks for constrained sampling,
and Anthropic then keeps the tool's schema for up to 24 hours. The exit's list of a client tool's fields leaves `strict`
out, so a tool of the harness that asked for constrained sampling would fail its request. None of the agent's tools asks
for it.

A refused beta fails the run, so the list has to cover what `pi-ai` can send for the deployment's models under the
harness's settings. Those are fine-grained tool streaming, interleaved thinking, server-side fallback, the controls for
effort and thinking in mid-conversation, and inline tool changes. Anthropic's documentation says that some of them are
eligible and is silent on the others.

- Fine-grained tool streaming and interleaved thinking are eligible. The retention page lists fine-grained tool
  streaming and thinking, and the
  [thinking page](https://platform.claude.com/docs/en/build-with-claude/thinking#interleaved-thinking) says that
  thinking is eligible.
- Inline tool changes are eligible as a part of
  [system messages in mid-conversation](https://platform.claude.com/docs/en/build-with-claude/mid-conversation-system-messages#mid-conversation-tool-changes).
  Their page says that Anthropic stores nothing of such a request after the response. It makes one exception: a tool
  change that adds an MCP server comes under the terms of the MCP connector, which is not eligible. The model exit
  refuses a request of that kind. It admits a tool change only as a block that defines a client tool, and it refuses the
  top-level field in which a request declares MCP servers.
- The [effort setting in mid-conversation](https://platform.claude.com/docs/en/build-with-claude/effort-per-message) has
  no entry of its own. It combines effort with system messages in mid-conversation, and the retention page lists both of
  those as eligible. Its page describes nothing that Anthropic stores.
- The
  [thinking binding controls](https://platform.claude.com/docs/en/build-with-claude/preserved-thinking/prefix-checks)
  have no entry of their own either. The model records a fingerprint in each thinking block, and the client holds that
  block. Their page describes nothing that Anthropic stores.
- [Server-side fallback](https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback) has no entry, and
  it is the one feature of the list for which Anthropic keeps something. The routing record of a fallback lasts for
  about an hour and holds a hash of the conversation's prefix and the model that served it, without message content
  (§"Model access").

The retention page gives no rule for a feature without an entry, and refers an organization to its contract for such a
case. The last three features are on the list all the same. `pi-ai` sends the first two of them for the deployment's
models, and fallback is on by the decision above (§"Model access"). Whether zero data retention covers the three is an
open question (§Open questions).

Message threads are not eligible, so they are off. `pi-ai` enables them only when its base URL is Anthropic's own host,
and the model exit's address is a loopback address. The model definitions that the harness builds also switch them off
in an explicit field, so that the setting does not rest on a comparison of host names. The feature is absent from the
model exit's list as well, which is the check that holds whatever `pi-ai` does.

Anthropic has two arrangements under the name, and [`data-retention.md`](data-retention.md) describes both. Under the
ordinary one, which the retention page calls legacy, Anthropic's Fable- and Mythos-class models require 30-day
retention, and a request for one of them returns an error unless Anthropic has expressly authorised the organization.
The second, Enterprise Frontier Safeguards, is in beta and exists for those models. It covers Messages requests whatever
the model, and it needs a bucket of ours into which Anthropic writes encrypted safety data.

The following questions are with Anthropic and unanswered, and neither blocks the design.

- Anthropic has not said whether server-side fallback is eligible. Fallback stays on while the question is open, and it
  is on the model exit's list by that decision. If the answer is that it is not eligible, it comes off the list and out
  of the model definitions.
- Which of the two arrangements the deployment comes under, and whether its models need express authorisation under the
  ordinary one, is not settled.

Zero data retention does not end all retention. Anthropic keeps the results of its safety classifiers. It may keep the
inputs and outputs of a flagged request for up to two years, and the classifier's scores for such a request for up to
seven. Inference also stays in the US or in Anthropic's global pool, because Anthropic offers no Australian inference
geography ([`data-retention.md`](data-retention.md)).

### Running without message threads

Message threads are a beta feature of the Messages API. With a thread, the first request of a conversation carries the
whole conversation, and each later request carries only the new messages and the id of the previous reply. Anthropic
keeps the conversation in memory in between. Its documentation says that a thread is deleted no more than an hour after
its last use, that it cannot be deleted through the API, and that it is not eligible for zero data retention. So threads
are off, and this section says what that costs.

The table follows a run in which each round of tool calls adds 10,000 tokens to a conversation that starts at 20,000.

| Model request | New since the previous request | Sent without a thread | Sent with a thread |
| ------------- | ------------------------------ | --------------------- | ------------------ |
| 1             | 20,000                         | 20,000                | 20,000             |
| 2             | 10,000                         | 30,000                | 10,000             |
| 3             | 10,000                         | 40,000                | 10,000             |
| 6             | 10,000                         | 70,000                | 10,000             |

Both arrangements bill the same tokens. The difference is in what is uploaded, validated and tokenised again before the
model starts.

#### What is given up

Anthropic's documentation describes the benefit of a thread: requests are smaller, and the time to the first token stays
lower and steadier as the conversation grows. Without a thread every request uploads the whole conversation, and the API
validates and tokenises all of it again. The documentation gives no figures. For Themis the loss is therefore a delay
before each model reply that grows with the length of the context. It applies to every request of a run, and a run makes
one request per round of tool calls.

The upload itself is megabytes per request for a text context, from a job in Google's network, and it has ceilings.
Anthropic refuses a Messages request above 128 MB. `pi-ai`'s catalogue plans for 32 MiB per request on Anthropic's
models, and `pi-ai` records that limit without enforcing it. A text transcript stays far below both. A context that
holds images does not have to: `read` returns an image as an encoded block, and without a thread every such block
travels again with each later request until compaction removes it. The image-fitting step bounds each block to about 2
MiB (§"Message sizes"), so a context that holds ten images adds up to 20 MiB to every request.

#### What does not change

Cost does not change. The documentation states that threads change neither pricing nor rate limits.

Prompt caching does not change either. A thread caches nothing by itself, and caching works without one as it does with
one. Caching is eligible for zero data retention at both lifetimes, so the earlier conversation is still read from the
cache at the cache price.

Correctness does not depend on a thread. The transcript in session storage is the source of truth in both arrangements.
A thread is best effort: Anthropic says to plan for it to expire five minutes after the last stored reply, and the
client then sends the whole conversation again.

#### How much of the benefit Themis would have had

Themis would have had less of the benefit than a chat application gets, for reasons that follow from how it runs.

- A thread lasts about five minutes after a reply. A round of tools that takes longer, or a coordinating agent that
  waits for its sub-agents, comes back to an expired thread and sends everything again.
- `pi-ai` keeps the state of a thread in the harness's memory. A new job execution starts without it, so the first
  request after every wake-up is a full one.
- A reply written by a fallback model is not stored in the thread, so the request after it is a full one as well, and
  fallback stays on.

#### What gets simpler

Every request has the same shape, which helps tests and traces. The harness has no paths for an expired thread, for a
thread that the server could not store, or for the errors that threads add. The features that threads exclude (token
counting, and most forms of server-side compaction and context editing) stay available, although Pi does its own
compaction and uses none of them.

#### Measuring the delay and reducing it

The open quantity is the delay per request at Themis's context sizes. It can be measured without building anything: send
the same long conversation with and without a thread, on a workspace that is not under zero data retention, and compare
the time to the first token at several lengths.

If the delay turns out to matter, the remedies are on our side of the API, and they are the ones that keep a context
small anyway: a lower compaction threshold in Pi, heavy reading delegated to sub-agents, whose contexts start empty, and
documents kept in the workspace and read in parts.

### What a crash does to a run

Resuming after a crash is what the library is for, so this section says what a resumed run looks like. "Crash" covers
several events that end the same way: the harness dies, the worker dies, or the platform ends the whole execution, for
example because the job ran out of memory.

In each case the execution ends. A harness that exits unasked makes the worker end the execution (§"The launch"), and a
worker that dies takes its sandboxes with it. The Analysis's writer lease then expires without a clean release. A sweep
that runs every five minutes finds every Analysis in that state and has a new execution started for it, so a run resumes
one lease and at most one sweep interval after its worker died, plus the time of a start
([`session-store.md`](session-store.md#waking-a-worker)). The new worker restores the workspace, takes the lease and
starts a harness, which opens the session storage. Pi then looks at each task that the storage records as running.

| What was running            | What Pi does when the storage is opened again                                                                                                                                                                          |
| --------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A model request             | Counts it as a failed attempt under its retry policy. The part of the answer that was stored is kept as an aborted entry, and the request is sent again after a backoff. With no attempt left, the run ends as failed. |
| A `read`, `glob`, `grep`    | Runs the call again, with the stored arguments.                                                                                                                                                                        |
| A `shell`, `write`, `edit`  | Does not run it again. The model gets an error result with the code `interrupted` and the output that was stored before the crash.                                                                                     |
| A tool call not yet started | Starts it normally.                                                                                                                                                                                                    |

The difference between the second and third rows is each tool's **replay class**, which the harness declares with the
tool. A call that only reads can run twice without harm, so the three reading tools are declared safe to replay. A
`shell` command, a `write` or an `edit` may have taken effect, in part or in whole, before the crash, and running it a
second time could apply it twice. Those three are declared unsafe, and the model, which knows what the command was for,
decides what to do about a call that was cut off. Pi stores the class with the task before the tool runs, and it reruns
a call only if both the stored class and the current declaration say safe, so a deploy that changes a tool's class
cannot make an old call rerun.

Streamed progress reaches storage up to a second later than it reaches the harness's memory. A crash therefore loses at
most the last second of a streaming answer or of a command's output, and keeps everything that was committed before it.

#### The restart limit

A run that kills its job would otherwise loop for ever: the job dies, the next one resumes the run, and the same work
kills it again. A command that exhausts the job's memory is the plain example. A model request is bounded by its retry
policy, as the table says. For other work Pi counts, for each task, how often a process death has cut it off, and a task
that commits a new state starts its count over. A task that is cut off five times in a row, which is Pi's default, is
ended instead of resumed: a tool call gets an error result with the code `restart_limit`, and a run that keeps being cut
off ends as failed. Every task that was running when a process died is counted, also the ones that did not cause the
death. An orderly close counts nothing (§"The launch").

#### What waits behind a failed run

A run can end as failed while its process lives: a model request runs out of attempts, or a task reaches the restart
limit. Other inputs can wait behind such a run, for example a curator's steer that the harness has handed to Pi and
acknowledged. Pi's default leaves them queued until a further input arrives. The steer would then stay unanswered, and
no worker would be started for it, because the session store has it as read. So the harness sets Pi to start the next
run with whatever waits behind a failed one, as Pi does after a run that ended with an answer
([`apps/harness/src/run-loop.ts`](../../apps/harness/src/run-loop.ts)).

Pi's setting covers a run that its own task ends. A run whose task threw is ended by Pi's scheduler, and its queue stays
as it is. For that case the harness itself starts a run for what waits, once for each run that ended this way, so a run
that ends the same way again has nothing left behind it.

The harness starts no such run after an interrupt. A curator who pressed stop expects that nothing goes on until they
write again ([`agent-runtime.md`](agent-runtime.md#steering-and-interrupting-a-run)). Take a run of the root
conversation that Pi's scheduler ended on a fault while a sub-agent's report waited behind it, and a curator who presses
stop a moment later. The abort finds no run and leaves the report in the queue, as it leaves a curator's steer there. Pi
stores nothing that tells this queue from one that no interrupt has touched, so the next look for a queue behind an
ended run would start a run for the report.

The harness therefore records the halt itself, and it records it in session storage. A flag in the harness's memory
would be lost with the process, and the harness of the next worker would continue what the curator had stopped. The halt
is a document of the session. When the harness takes an interrupt, one commit reads whether work of the agent's turn is
left and sets the halt where it is. That commit comes before the abort, as a commit of its own, because Pi's abort takes
no write of the caller into its commit. The harness clears the halt in the same commit that hands the next kickoff or
steer to Pi. While the halt is set, the harness starts no run for a queue behind an ended run. A harness that dies
between the two commits of an interrupt leaves the interrupt unread, and the next harness applies it again.

The halt is set only where work is left because it has a second reader. The rule for the agent's turn reads an ended
turn as stopped exactly while the session is halted ([`agent-runtime.md`](agent-runtime.md#the-agents-turn)). Take a
curator who presses stop in the last second of a run. The web tier stores the interrupt while the run is going, and the
harness takes it after the run has answered. Nothing is left to stop, and a halt set unconditionally would turn an
answered turn into a stopped one. So an interrupt that finds no work left changes nothing. Holding the queue back loses
nothing by that condition, because a queue that the harness would continue is itself work that is left.

Whether work is left is decided by the test that the rule itself uses, over every conversation of the session, the tasks
that carry a sub-agent's report, and the halt of an earlier interrupt. A run of a sub-agent counts, and so does a report
on its way, so an interrupt that stops only one of these halts the session as well. No waiting message counts. The
harness hands the messages over in their order, so every message in front of the interrupt has reached Pi by then, and a
message behind it is not the interrupt's to stop. The test, and the document's address and shape, are defined once in
the storage package ([`agent-turn.ts`](../../packages/session-storage/src/agent-turn.ts)).

#### A storage error ends the harness

Pi retries nothing at the storage boundary. Any error from a write fails the harness, and recovery means that a new
worker opens the storage again. A dropped connection to the session store would then cost a whole execution. So the
storage backend retries transient failures itself, and the session store's write is built so that a retry after a lost
response cannot store a commit twice ([`session-store.md`](session-store.md#typed-operations)).

One failure is meant to end the harness. If another worker has taken the lease, the session store refuses the stale
worker's next write, Pi fails, and the stale worker ends where it would otherwise carry on with a view of the session
that the new worker has since changed ([`session-store.md`](session-store.md#one-writer-per-analysis)). The harness ends
in the same way when the session store refuses an acknowledgement of an inbound message because the lease is lost, and
its exit status tells a lost lease from a storage failure (§"The launch").

#### The workspace after a crash

Pi makes the transcript durable. The files in `/workspace` are durable only up to the last push, either the agent's own
or the one that the worker makes when an execution ends in an orderly way ([`sandbox-worker.md`](sandbox-worker.md)).
After a crash that left no time for that push, the two can disagree. The transcript can say that a file was written
while the restored workspace does not have it.

Take a run in which the agent writes `notes/summary.md`, commits it without pushing, and starts a long `shell` command
that exhausts the job's memory. The next execution restores the workspace from the repository, where the commit never
arrived. The model reads an `interrupted` error for the command, and an earlier tool result that says the file was
written, and neither tells it that the file is gone.

The same gap exists under any loop whose tools write to a workspace that is saved less often than the transcript. It is
more visible here because a resumed run continues from the exact step where the last one stopped. Whether the agent
should be told that the workspace was restored is open (§Open questions).

### Telemetry

Every Themis service exports its spans and metrics to Google Cloud's Telemetry API, over OTLP, with the credentials of
its own account. The harness cannot: it has no network and no credential, and giving it either for the sake of telemetry
would undo the placement.

So telemetry leaves through the hatch. Pi defines a telemetry interface and ships no implementation of it. The harness
implements the interface on the OpenTelemetry SDK, and the SDK's exporter sends each OTLP export request to the worker
through `HarnessHost.ExportTelemetry`.

The obvious worker passes each request on as it arrives, to the Telemetry API endpoint that the job already uses and
with the job account's credentials. The endpoint is then fixed in the worker, which looks like a fixed destination. It
is not one, because the Telemetry API does not take the project from the endpoint. An OTLP request names the project
that it is written to inside its payload, in an attribute of its resource. A harness with a fault could name another
project there, one in which someone has granted our job account the right to write, and the worker would deliver the
harness's spans to it, with whatever the harness put into their attributes.

So the worker decodes each export request, replaces its resource with one that the worker builds, which names our
project and the harness as the service, and sends the request on. What a harness writes into span attributes therefore
ends in our own project's traces and nowhere else. Replacing the resource is the whole of the defence
([`telemetry_relay.py`](../../themis/services/sandbox_worker/telemetry_relay.py)).

Telemetry never fails the harness. The worker answers an export once it has accepted the request, and sends it on from a
thread of its own, so a slow Telemetry API holds no thread of the hatch. A request above a size bound is refused, and a
request that finds the worker's short queue full, or whose export fails, is logged and dropped. These bounds are for
ordinary function: nothing here defends the worker against its harness ([`security.md`](security.md#not-defended)).

Pi records spans for inputs, for the phases of each task, for tool calls and for model requests, and `pi-ai` records
token and duration metrics. A span carries ids, names and timings, and Pi would add content in two places, which the
harness closes. Pi records the name of a tool call as the model wrote it, also where the agent has no tool of that name,
so the harness replaces a name that is not one of the agent's tools. Pi also gives a failed span the message of its
error, which can quote a reply of the model, so the harness records the error's type alone.

The worker passes the trace context of the execution's span to the harness at the launch, and the harness records its
spans under it. The harness in turn sends its trace context with each `RunTool` call, so the spans that the worker
records for the launch gate, the launch and the guest's file requests hang under the harness's span for that tool call.
A slow tool call then reads top-down in one trace, from the model's request for it to the guest's reads.

Themis records a trace whole or not at all, and each process decides from the trace id by one rule
([`themis/telemetry/tracing.py`](../../themis/telemetry/tracing.py)). The harness applies the same rule at the same
ratio, as the web server does in TypeScript, or a trace would show the worker's spans without the harness's.

Spend is not counted from the harness's telemetry. The model exit counts it from the usage that each model response
reports (§"The model exit", [`cost-monitoring.md`](cost-monitoring.md)).

### Upgrading the library

Pi Durable's README opens with a warning that the API changes without notice between releases. The parts of this design
that depend on Pi's internals are the storage package, the session store's interface and the table layout behind it,
which follow Pi's record shapes, its base-and-delta documents and the rules that a commit must satisfy. A change in Pi's
storage contract can land on all three at once. This is a standing risk of the design, and the decisions below bound it.

The harness and the storage package pin Pi to one exact version. An upgrade is then always a change that someone makes
and reviews, and a fresh install cannot bring one in.

Pi ships a conformance suite for storage backends. CI runs it against the storage package twice: over an in-memory fake
of the session store that follows the service's contract, and over the service itself with a Postgres behind it
([`session-store.md`](session-store.md#the-storage-package)). An upgrade that changes what Pi asks of a storage fails
that suite before it reaches a deployment, and the suite is the check that an upgrade has to pass. The run over the fake
tests the package's half of the backend, and the run over the service also holds the fake and the service to the same
rules.

Pi's rules stay out of the session store. The service knows the tables and takes typed operations, and the checks that
Pi requires before a commit live in the TypeScript package ([`session-store.md`](session-store.md#typed-operations)).
Most changes in Pi then stay inside one package.

An upgrade cannot be undone by a rollback. Pi's record formats only move forward: storage that a newer version has
written is not meant to be opened by an older one, and a task whose stored definition is newer than the installed one
stays blocked. A deploy that upgraded Pi is therefore not rolled back. If it has to be undone, the fix goes forward as a
new deploy, because a rollback would strand every Analysis that a worker touched in between.

A deploy does not end the executions that are running. An execution can last up to five hours, and it keeps the image it
was started with, so an upgrade of Pi meets harnesses of the previous version, both running and starting.

A harness of the previous version keeps calling the session store for as long as its execution lasts. The service
therefore keeps serving the previous harness's interface across a deploy, or every run in flight would fail on a storage
error ([`session-store.md`](session-store.md#typed-operations)).

An execution of the previous image can also still be in its start when the deploy lands, and could take the lease after
a harness of the new version has written to the same session. It would then open storage in a format that it does not
know. The lease prevents that. The session's row records the highest storage format that a lease on it was granted to,
and a worker whose harness has a lower format is refused the lease
([`session-store.md`](session-store.md#one-writer-per-analysis)). A run that an old harness is in the middle of carries
on in the old format until that execution ends. The next execution for the Analysis runs the new image, and from its
grant on no older harness gets the lease.

The web tier reads session storage with the same package, and the web tier and the job image are deployed separately.
For as long as a deploy takes, a web revision on the earlier version can meet records that a job on the later version
wrote. The same number guards the reader. Every transcript read returns the session's storage format, and the storage
package in the web tier refuses to replay a session whose format is higher than its own
([`session-store.md`](session-store.md#what-the-web-tier-reads)). A curator's poll of such an Analysis fails until the
web tier runs the newer build, which is a visible error in place of a transcript that an older reader may draw wrongly.

## Alternatives considered

### A hosted loop

Anthropic Managed Agents runs the loop, keeps the session log, guarantees one worker per session through its work queue,
and announces work with a webhook. Themis would run only the tools, which is one of the seven responsibilities of §"Who
does what" where it owns four in this design, and the loop would hold no credential of ours by construction. It lost on
the transcript: it is kept in the US, the search that an erasure runs cannot read it, and the service is not eligible
for zero data retention. That holds also when the sandboxes are ours, because Anthropic still runs the loop and stores
the session history. The hosted loop's limits weighed less, and they are listed in §"Who does what".

### Anthropic's self-hosted Managed Agents

Anthropic offers a second arrangement under the same name, on request: the customer runs Anthropic's server and a
Postgres database for it. The Managed Agents API, the loop and the session history are then the customer's, and
Anthropic receives only the model calls, which zero data retention covers as it covers other Messages requests. This is
the documented exception to the rule that Managed Agents is not eligible.

It answers the objection that the hosted loop lost on. The transcript would be in a database of ours, and the worker
could keep running the Anthropic SDK's worker loop against an API that Anthropic maintains, with no agent library of
ours to pin and upgrade. It lost on what it leaves to build and on what it concentrates.

- The server sends no webhooks, and workers poll it. Starting a job when a message arrives would still be ours to build,
  which is the wake-up path of this design.
- It lacks prebuilt skills, the Files API and sub-agents that the agent defines itself.
- It is one service that is always on and holds the database credential and every transcript. That is the concentration
  for which the shared service of §"A separate Cloud Run unit" was rejected, here in a server whose code we can neither
  read nor change.
- The loop would stay on a beta API, with the limits of the hosted loop that §"Who does what" lists.

### A plain child process of the worker

The harness would be an ordinary child, with pipes in place of the hatch. It is the least to build: no profile, no root
file system, no second hatch, no listener for model requests, and no question about Bun under a seccomp filter. It lost
on reach. The harness would share the job's account and network, so Pi, its sibling packages and the provider SDKs would
run where a fault or a compromised dependency can read dataset storage and send what it read anywhere (§"Where the loop
runs"). Under Themis's threat model this placement would still be defensible, because the harness is our own build
([`security.md`](security.md#defended-only-where-it-is-cheap)). The sandbox won because postern already has every
mechanism that it takes (§"What the placement asks of postern").

### A separate Cloud Run unit

The harness would run outside the sandbox job, with a service account of its own. Google's IAM would then bound what the
harness can read, with no sandbox to build, and the sandbox job would keep its shape. This came in two forms, and both
lost.

Common to both is that IAM does not bound where a unit can send. Limiting the unit to Anthropic takes all-traffic VPC
egress, a firewall for Anthropic's published ranges and a NAT gateway, which Themis's services do without
([`security.md`](security.md#calls-to-public-hosts)), and a perimeter around Google's own APIs besides. Every wake-up
would also start or reach two units where one is enough.

The first form is a job per run. A job accepts no connection, so the harness's job and the sandbox job would have no
transport between them, and tool calls and their results would be exchanged through the session store by polling.

The second form is one shared service that is always on. It would run the loop of every active session and answer the
routes of the Managed Agents API, so that the worker could run the Anthropic SDK's worker loop against it. It has
advantages: it needs no wake-up path, because a process is always there to receive a message, and it loses no message
when a job fails to start. It lost for these reasons.

- One process would hold every open transcript, a database login, the model credential and ordinary egress, beside Pi's
  whole dependency tree. That is the reach that the chosen placement removes, concentrated in one place.
- A deploy would restart every running loop at once.
- The worker would keep the SDK's loop, which hands out one tool call at a time.
- The service would have to imitate another vendor's beta API, and follow its changes.
- With more than one instance, a reconnect can land on another instance, and the writer lease would have to move with
  it.

### Porting Pi Durable to Python

A Python port would run in the worker's language. The end state is attractive: one language, no second runtime in the
image, and a session store that could hand the web tier finished values, with no TypeScript storage package. It lost
because a port stops being a dependency. Upstream changes daily. Pi's specification states its ordering guarantees in
terms of JavaScript's microtasks and macrotasks, which have no direct counterpart in Python's event loop. And the proof
that a port is faithful is a test suite of the same size, which would have to be ported and kept in step as well.

### Porting the worker to TypeScript

The harness and the worker would then be one TypeScript program. It lost because it moves the sandbox boundary. postern
has been through two adversarial reviews, and those attach to the code that was reviewed. A TypeScript worker would need
the sandbox library, the hatches and the git mirror again in another language, and sheaf's wire layer would have to
follow.

### Pi's execution environment as the interface

Pi has a lower-level seam than the tool: an execution environment, with one method to run a command and about
twenty-five file methods, behind which Pi's built-in tools work. Forwarding that interface over the hatch would give the
agent Pi's tools with no tool code of ours in the harness. It lost on what crosses. One guest launch per tool call would
become one per file operation, and the agent would get Pi's built-in tools in place of the ones that
[`tool-surface.md`](tool-surface.md) decides on. In every placement above, the interface between the harness and the
worker carries whole tool calls.

### Keeping the cache warm with extra requests

Every conversation would ask for five minutes, and the harness would send a small request that reads the cache every
four and a half minutes while a conversation waits for a sub-agent or a tool. A read starts the lifetime again at the
read price, so a waiting conversation would pay neither the dearer write nor a second write. On the 198 sessions of
§"How long the prompt cache lives" this was the cheapest arrangement. Depending on the model's price for a cache read,
its input-side cost was 13 to 31% below five minutes for every conversation, where the split by conversation is 9 to 17%
below. It was not built, for two reasons. The harness would have to send those requests and bound them, since a
conversation whose sub-agent never reports would otherwise be kept warm without end. And the sessions ran on the hosted
loop, which ran the tool calls of one reply one after another and so had gaps that this harness may not have. The
comparison is made again on the harness's own runs ([Open questions](#open-questions)).

### The model exit in a process of its own

Weighed in §"The model exit": it would keep the access token for model requests apart from the session token, at the
price of a helper process to supervise, and the separation would hold only against a flaw that discloses memory.

## Open questions

- The built harness has run as a plain process, outside any sandbox, behind the worker's real hatch, the session store's
  servicer and the model exit, with scripted replies in place of Anthropic's. That run took a kickoff, made a tool call
  over the hatch's Unix socket, had the lease released and exited with status 0. The steps below have not run. The
  seccomp filter is the one to try first, because the placement rests on it.
  - The harness has not run under postern's seccomp filter, which blocks `io_uring_setup` and other calls that a
    JavaScript runtime may use. The test that launches the built harness in its sandbox needs a host with bubblewrap.
  - The job's image has not been built. The build copies the executable's shared libraries into the harness's root and
    runs the executable there, and neither step has run on the image's base.
  - No request has gone to a real model. The model exit's lists are read off `pi-ai`'s code and the recorded shapes, and
    its reader of token usage has seen neither a real response nor a real fallback.
- No postern launch in Themis has lasted longer than one tool call, and the harness's lasts for hours. The hatch and the
  port forward have to serve it throughout, and it has to end within the seconds that Cloud Run allows after a
  termination signal (§"What the placement asks of postern").
- The harness and several concurrent guests share the job's memory limit, with no bound per process. How much memory the
  harness takes over a long run has not been measured ([`sandbox-worker.md`](sandbox-worker.md)).
- The delay per model request without a thread has not been measured (§"Running without message threads").
- Whether a storage failure counts towards the restart limit has not been checked in Pi's source. If the harness fails
  on a storage error while tasks are running, the next harness probably finds them running and counts a restart. An
  outage of the session store that outlasts five restarts would then end the running tasks.
- Whether a resumed run should be told that its workspace was restored is not decided (§"The workspace after a crash").
  It is a fact that the model cannot find out for itself.
- Pi stores a trace context with each task and each input, so that work resumed in a later process can continue the
  trace it began in. The harness records its spans under the span of its own execution (§Telemetry). How the two relate
  for a task that a later execution resumes is not decided.
- The model exit's list admits three beta features for which Anthropic's retention page has no entry: the effort setting
  in mid-conversation, the thinking binding controls and server-side fallback. Whether zero data retention covers a
  request that asks for one of them is not known. Anthropic's pages describe nothing that it stores for the first two.
  For fallback they describe a routing record that lasts about an hour, and that question is with Anthropic (§"Zero data
  retention").
- The model exit's lists admit more than the recorded requests use. No recorded request asks for the beta feature of
  fine-grained tool streaming, and none has a sampling temperature, a tool choice or request metadata. `pi-ai`'s code
  can send each of them, and the recording holds one conversation for each model. Whether an entry that the harness
  never sends comes off its list is not decided.
- A client that leaves before the last usage event of a reply is counted with the output tokens that the reply had
  reported by then, which can be close to none. What Anthropic bills for such a request is not known
  ([`cost-monitoring.md`](cost-monitoring.md)).
- Anthropic has not yet said which of its two arrangements applies to the deployment's models (§"Zero data retention").
- The gaps between the model requests of this harness's runs have not been measured. The cache lifetimes rest on
  sessions of the hosted loop, and requests that keep the cache warm are compared with them again once those gaps are
  known (§"Keeping the cache warm with extra requests").
