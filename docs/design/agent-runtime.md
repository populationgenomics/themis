# Design: the agent runtime

**Related:** [`agent-harness.md`](agent-harness.md) (why Themis runs the agent loop itself, where the harness runs, and
how it reaches the model); [`session-store.md`](session-store.md) (where a transcript is stored, and how a worker is
started for an Analysis); [`sandbox-worker.md`](sandbox-worker.md) (the worker, its guests, and the gRPC hatch);
[`tool-surface.md`](tool-surface.md) (the tools the agent is given, and what each can reach);
[`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) (how internal RPCs are exposed to the sandbox);
[`analysis-scenarios.md`](analysis-scenarios.md) (how a scenario's kickoff and its skill fit together);
[`conversation-view.md`](conversation-view.md) (what the workbench draws from a transcript);
[`deployment.md`](deployment.md) (confidential model configuration); [`../PRODUCT.md`](../PRODUCT.md) (§4 tool layer, §6
facts and judgement, §7 workspace, §9 security, §11 evaluation).

## Overview

Classifying a `(variant, condition)` case runs several distinct kinds of work over the same evidence: deterministic and
agentic evidence gathering, aggregation into ACMG-V4 evidence codes, holistic synthesis into a working document, and
adversarial review. All of these share a curated tool surface, emit structured claims and verdicts, and record
provenance. This doc defines the agent that does that work: what it is made of, how it delegates, which model it runs
on, and what a run of it is.

The program that drives an agent is its loop. It sends the conversation to the model, runs the tools that the model asks
for, and repeats until the model answers. Themis runs that loop itself, with the library Pi Durable, in a process inside
the sandbox job. [`agent-harness.md`](agent-harness.md) argues that choice. This doc starts from it.

Because the loop is a program in Themis's own image, the agent's definition is code and files in that image: a system
text, the declarations of its tools, and its skills. One deploy ships the definition together with the sandbox that the
skills describe, so the two cannot disagree. Every scenario runs this one agent. A run that needs to split its work
delegates to sub-agents, and every sub-agent is a copy of the agent with a context of its own. Only the prose brief that
the agent writes distinguishes a literature sweep from an adversarial review.

Which model an Analysis runs on, and at what effort level, is chosen when the Analysis is created, from the models that
the deployment offers. The choice is a setting of the Analysis's conversation, and the agent's definition stays the
same. To emit structured output, the agent writes code in its sandbox against generated gRPC stubs for our internal
services, which validate the payloads against protobuf schemas, persist them, and record provenance.

## Background

### Where the agent runs

[Pi Durable](https://github.com/earendil-works/pi/tree/main/packages/durable) is a TypeScript library that runs an agent
loop inside a process of the host's. Themis calls that process the harness. The library commits every step, such as a
model response or a tool result, to a storage backend before it shows the step to anyone. A process that dies in the
middle of a run can therefore be replaced by another that opens the storage and continues from the last commit.

The harness runs in the sandbox job, beside the worker. The worker is the trusted Python process that prepares an
Analysis's sandbox and runs each tool call in a guest, which is a fresh sandboxed process tree with no network and no
credential ([`sandbox-worker.md`](sandbox-worker.md)). The harness is confined in the same way and holds no credential.
Everything it needs from outside reaches it through the worker: the worker runs its tool calls, passes its reads and
writes of the transcript on to the session store, and sends its model requests on to Anthropic's Messages API
([`agent-harness.md`](agent-harness.md#where-the-loop-runs)).

```mermaid
flowchart LR
    curator["Curator in the workbench"] --> bff["Web tier"]
    bff -->|"kickoff, steer, interrupt"| store[("Session store")]
    store -->|"transcript"| bff
    subgraph job["Sandbox job"]
        harness["Harness: the loop and the agent's definition"]
        worker["Worker"]
        guest["Guest: one launch per tool call"]
    end
    harness -->|"tool calls, storage calls, model requests"| worker
    worker -->|"runs each tool call in"| guest
    worker -->|"entries"| store
    worker -->|"model requests"| model["Anthropic Messages API"]
    guest -->|"typed calls through the hatch"| services["Internal services"]
```

The agent's tools work in code mode ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md)). The agent writes Python
scripts against generated protobuf stubs inside the guest, and a forwarder in the worker adds the per-session credential
on outbound calls to our internal gRPC services, so the guest holds no cloud credentials
([`sandbox-worker.md`](sandbox-worker.md)).

Everything the agent said and did is stored as a transcript in Cloud SQL, behind the session store
([`session-store.md`](session-store.md#session-storage)). The web tier reads it to draw the conversation, and it stores
a curator's messages there for the harness to pick up. The web tier sequences nothing itself.

### Sessions, conversations, runs and rounds

The rest of the doc needs names for the parts of an agent's work. They follow the library's model, and one of them
differs from the library's word.

An Analysis has one **session**, created with the Analysis and kept for as long as the Analysis exists. The web tier
mints the session's id, and the session token that the services resolve is derived from it
([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §"A session is context"). A session holds one or more
**conversations**. The first is the root conversation, which receives the curator's messages. Each sub-agent has a
conversation of its own.

A conversation is a sequence of **entries**. An entry is one immutable record: a user message, a model response, a tool
result, the summary that a compaction wrote, or a change of the system prompt. The **transcript** of a session is the
entries of all its conversations. There is one transcript, and the workbench draws it on demand without keeping a copy
([`conversation-view.md`](conversation-view.md)).

A message that is handed to a conversation is an input. The kickoff is an input, and so are a curator's steer and the
answer of a sub-agent. A **run** is the work the agent does on an input: the sequence of rounds from the moment the
library takes the input up until the model gives its final answer. The library records an outcome for every input.
Either the input was answered, and the outcome points to the entry that holds the answer, or it stayed unanswered, with
a reason such as an interrupt or a failure. The outcome of its inputs ends a run. A conversation has at most one run at
a time.

A **round** is one model response together with the tool calls that the response asks for. The next round starts when
every result is in. The library calls a round a turn. These docs keep "turn" for one contribution to the conversation by
the curator or the agent ([`workspace-model.md`](workspace-model.md)).

```
input: the kickoff
  round 1   model response  ─►  shell, read, read          the three calls run side by side
  round 2   model response  ─►  sub-agent (start), shell
                 ◄── a steer arrives while round 2's tools run, and joins before round 3
  round 3   model response  ─►  write
  round 4   model response, with no tool call: the final answer, entry 118
outcome: the kickoff and the steer are both answered by entry 118, and the run ends
```

A run and an execution of the sandbox job are different things. A job execution serves a session for as long as work is
in progress, which can cover several runs, and it exits when nothing is left to do
([`session-store.md`](session-store.md#how-a-worker-exits)). A run whose job execution dies continues in the next one
from the last committed entry ([`agent-harness.md`](agent-harness.md#what-a-crash-does-to-a-run)).

A conversation can also fork at any entry, which is the mechanism that the branching tree of turns in
[`workspace-model.md`](workspace-model.md) needs.

#### The agent's turn

The workbench and the run-review loop both ask whether the agent has finished what the curator asked for. The workbench
shows a working indicator for as long as it has not
([`conversation-view.md`](conversation-view.md#whether-the-agents-turn-is-going)), and the run-review loop collects an
Analysis once it has ([`run-review-loop.md`](run-review-loop.md#when-a-run-has-ended)). In the terms above, both ask
about the agent's turn, which is the agent's whole contribution in answer to the curator's.

For an agent that starts no sub-agent, the turn is usually one run, and it ends when that run ends. Sub-agents break
that. The root conversation belongs to the coordinating agent, which these docs call the coordinator. When a sub-agent's
run ends, its final answer is handed to the coordinator's conversation as a new input, the sub-agent's report, and the
report starts another run there (§"A sub-agent is a persistent conversation"). One message from the curator can
therefore take several runs of the coordinator's conversation, and each of them ends with a final answer. The figure
follows a kickoff whose coordinator starts two sub-agents:

```
the curator's turn: the kickoff
  coordinator    run 1   starts the sub-agents "literature" and "segregation"
                         final answer, entry 14: "Both sweeps are under way."           ◄── A
  literature     run     reads the papers, and ends with its final answer
  coordinator    run 2   takes up the report of "literature"
                         final answer, entry 41: "The segregation sweep is still out."
  segregation    run     ends with its final answer
                         the report is on its way to the coordinator                    ◄── B
  coordinator    run 3   takes up the report of "segregation"
                         final answer, entry 63: the classification                     ◄── C
  worker                 pushes the workspace, then releases its lease                  ◄── D
the agent's turn: the five runs from the kickoff to C
```

The turn ends at C. A reader could take each of the following moments for the end, and each is wrong in this figure:

- A run of the coordinator's conversation ends. That happens at A, while both sub-agents work, and again after run 2.
- The curator's message is settled. The library records the kickoff as answered by entry 14 at A, because the outcome of
  an input belongs to the run that took it up. The record can also contradict the turn's ending. A kickoff whose run
  failed on a model error stays recorded as unanswered after a later run, which a waiting report started, has answered.
- The worker releases its lease. The release comes at D, after the worker has pushed the workspace, so it is later than
  C by the time that the push takes. It can also come in the middle of a turn. A worker whose only remaining work is a
  task that sleeps until a time far off releases its lease and exits, and the next worker goes on with the run
  ([`session-store.md`](session-store.md#how-a-worker-exits)). A worker that dies releases nothing.

Moment B shows why the conversations alone do not answer the question either. The sub-agent's run has ended, and a task
of the harness carries its final answer to the coordinator's conversation. Until the report arrives, no conversation has
a run and nothing is queued, which is also how the conversations read at C. A run of the coordinator will still follow,
and the task is the only stored record that says so.

So the agent's turn is defined once, for the Analysis as a whole, and one rule computes its state. The rule first asks
whether work of the turn is left. Work is left while any of the following holds:

- A conversation of the Analysis has a run, the coordinator's or a sub-agent's. A run counts whether or not a worker is
  alive to continue it, because the next worker continues it
  ([`agent-harness.md`](agent-harness.md#what-a-crash-does-to-a-run)).
- A sub-agent's report is on its way to the coordinator's conversation, as at B.
- A message or a queued input waits, and a run will take it up without a new message from the curator. A kickoff or a
  steer that no worker has taken is such a message, because a worker is being started for it
  ([`session-store.md`](session-store.md#waking-a-worker)). An input that is queued behind a run which the library's
  scheduler ended on a fault is such an input, because the harness starts a run for it
  ([`agent-harness.md`](agent-harness.md#what-waits-behind-a-failed-run)). A read of the session lists the waiting
  messages up to a bound, oldest first ([`session-store.md`](session-store.md#what-the-web-tier-reads)). A message
  beyond the bound counts as a kickoff or a steer, because the read does not say which kind it is.

The turn is **going** while work is left and a worker comes for it, which is the ordinary case. With no work left the
turn has **ended**. Something that waits for the curator does not count as work. That covers an interrupt that no worker
has taken, and an input that an interrupt left queued, which waits for the curator's next message (§"Steering and
interrupting a run").

There is one state for an Analysis and none for a single message. A steer that arrives while the turn is going joins
that turn, and the turn ends when the agent has nothing more to add to either message. A message that arrives after the
end starts the next turn.

An ended turn says how it ended:

| Ending      | What happened                                                                                                                                                                                                |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Answered    | The coordinator's newest run ended with a final answer.                                                                                                                                                      |
| Stopped     | An interrupt stopped the agent: work of the turn was left when the harness took the interrupt.                                                                                                               |
| Failed      | The coordinator's newest run ended without an answer for another reason, and the ending carries the library's reason for it. Or the session store gave up starting a worker while work of the turn was left. |
| Not started | No run took up the Analysis's first message. Either the session store gave up starting a worker for it, or the harness could not accept it, and the ending carries the reason stored with it.                |

Before the first message of an Analysis is stored, the agent has no turn, and the rule returns neither state.

The rule reads answered and failed from the coordinator's conversation alone. A sub-agent whose run failed, or which the
coordinator stopped, leaves the coordinator free to go on, so a failed literature sweep under a coordinator that then
answered is a turn that was answered.

Stopped cannot be read from the conversations in that way. An interrupt aborts every run that it finds, and an aborted
run of a sub-agent is stored in the same form whether the curator's interrupt aborted it or the coordinator's own `stop`
did. An interrupt can also stop work that is no run. At B in the figure the only work left is the report on its way, and
an interrupt ends the task that carries it, which no conversation shows. An interrupt that arrives after C aborts
nothing, and the conversations read as they did before it. What tells these cases apart is whether work of the turn was
left at the moment when the harness took the interrupt, and that is known only at that moment. So the harness reads what
is left when it takes an interrupt, by the same test as the rule. Where work is left, it stores a halt in the session,
in the commit of that read and before it aborts anything
([`agent-harness.md`](agent-harness.md#what-waits-behind-a-failed-run)). An interrupt that finds nothing left changes
nothing. An ended turn reads as stopped exactly while the session is halted. The halt and the abort are two commits, so
a run can still give its final answer between them, and such a turn reads as stopped although its answer is complete.

In the figure, an interrupt just after A finds only the two sub-agents at work. The turn ends as stopped, although the
coordinator's newest run answered with entry 14. An interrupt at B ends the turn as stopped as well. An interrupt after
C finds nothing left, the harness stores nothing, and the turn stays answered. The halt lasts until the curator's next
message. The harness clears it in the commit that hands that message to the library, and the next turn is going.

Work can be left with no worker coming for it. The session store stops starting workers for an Analysis after several
starts in a row without progress ([`session-store.md`](session-store.md#starts-that-keep-failing)). By the conditions
above alone, a turn with work left would then read as going for as long as the curator stayed away, with nothing behind
it. Such a turn has ended instead. It ended as not started where the first message was never taken up, and as failed
otherwise, with the given-up starts as the cause. A new message from the curator sets the count of starts back, a worker
is started for it, and the turn is going again. A turn that had no work left keeps its ending when starts are given up
afterwards.

Two of these endings can apply to one stored state, so the rule decides them in a fixed order. A kickoff that the
harness could not accept makes the turn not started. Next, work that is left behind given-up starts makes it not started
or failed, as in the paragraph above. With no work left, a halted session makes it stopped, whatever the coordinator's
newest run came to. In every other case that run decides between answered and failed. Take a run of the coordinator that
ended on a fault while a report waited behind it, and an interrupt that arrives before the harness has started a run for
the report. The newest run failed, the interrupt found work left, and the turn reads as stopped.

That a turn has ended says that the agent is finished. It does not say that the workspace is saved. When nothing is left
to run, the worker pushes the commits that the agent left unpushed, and it releases its lease after the push
([`session-store.md`](session-store.md#the-push-comes-before-the-release)). In the figure the turn ends at C and the
workspace is saved at D. A reader that needs the saved workspace therefore reads the lease as well. The run-review loop
waits for the release before it clones an Analysis in which the agent worked
([`run-review-loop.md`](run-review-loop.md#when-a-run-has-ended)).

The rule is one function in the storage package, the TypeScript package through which the harness and the web tier read
session storage ([`agent-turn.ts`](../../packages/session-storage/src/agent-turn.ts)). It takes one snapshot of the
stored records and reads no clock and no lease, so its answer depends on what is stored and on nothing else.

The web tier and the session store are the nearer homes for it, and each has a reason against it. The web tier holds the
snapshot already, because it reads one for every poll. The harness cannot import the web tier's code, though. It asks
whether work is left each time it takes an interrupt, so it would need a second rule, and two rules over the same
records can give two answers. Between A and C, a rule that reads the coordinator's conversation alone says that the
agent is idle, and a rule that reads every conversation says that it works. The session store holds the data. It stores
the library's records without knowing their kinds ([`session-store.md`](session-store.md#what-the-web-tier-reads)), and
a rule there would be a second reader of the library's format, written in another language. The storage package already
reads those records for the transcript, and both the harness and the web tier depend on it.

The web tier calls the function on every read of the root conversation and carries the result on the workbench contract
([`workbench.proto`](../../schema/proto/themis/workbench/rpc/workbench.proto)). The reply to a poll says whether the
turn is going. The stored conversation that the run-review loop reads carries the whole state, with the ending. Neither
reader works the state out for itself. The web tier also asks whether work is left before it stores an interrupt, with
the test that the harness applies when it takes one, and it stores none where nothing is left to stop
([`conversation-view.md`](conversation-view.md#interrupt)).

A rule over stored records sees only what is stored, and two of the facts above needed a place in storage. A report on
its way is visible only as a task, so the session store's read of the transcript returns the session's tasks of a kind
and in the statuses that the request names ([`session-store.md`](session-store.md#what-the-web-tier-reads)). The halt is
the other. No record of the library says that an interrupt found work left, so the harness stores that fact as a
document of the session, and the same document keeps the harness from starting a run for what the interrupt left queued
([`agent-harness.md`](agent-harness.md#what-waits-behind-a-failed-run)).

The tests beside the function hold the definition
([`agent-turn.test.ts`](../../packages/session-storage/src/agent-turn.test.ts)). For each state described here, a test
builds the stored records of that state and fails when the rule stops reading the fact that the state turns on, such as
a report on its way while no conversation has a run. The tests of an interrupt build the session as the interrupt found
it and as the abort left it, for each kind of work that an interrupt can find and for an interrupt that finds none.
Further tests in the same file make the rule's request against a fake of the session store and check that the reply
holds the records that the rule reads. The session store's tests cover its read of tasks
([`test_transcript.py`](../../themis/services/session_store/tests/test_transcript.py)). The harness's tests cover that
an interrupt halts the session where it finds work left and stores nothing where it finds none
([`run-loop.test.ts`](../../apps/harness/src/run-loop.test.ts)), and the web tier's tests cover when an interrupt is
stored ([`agent-turn.test.ts`](../../apps/web/src/server/conversation/agent-turn.test.ts)).

## Design

### One agent, defined in the job's image

Themis has one agent, and every scenario runs it. Its definition has three parts, all of them code and files in the
image of the sandbox job:

```
in the job's image                                what the model is sent with every request
──────────────────                                ─────────────────────────────────────────
system text under agents/system/, one             system prompt:
  file for each prompt section         ──►          the system text
skills under agents/skills/, each a                 the skills section: each skill's name,
  directory with a SKILL.md            ──►            description and path
tool declarations                      ──►        the tools: shell, read, write, edit, glob,
                                                    grep and the sub-agent tool

the same skill directories             ──►        read-only files at /skills in every guest,
                                                    which the agent opens with `read`
```

The system text holds what every conversation needs whatever its scenario. It routes each scenario to its skill, because
a skill's description alone does not reliably route a request to it. It also states the facts about the sandbox that an
agent cannot find out: that `/workspace` is a clone of the Analysis's repository and what a push preserves, how the
internal services are called from Python, and how the files of a session are read. The library assembles a system prompt
from named sections. The system text is one markdown file for each section, under
[`agents/system/`](../../agents/system), and the harness's build embeds the files. The routing names skills, so the
harness refuses to start with a system text that routes a scenario to a skill which its image does not hold. The image's
build runs the built harness through the same check, so an image with that mistake fails to build.

A skill is a directory under [`agents/skills/`](../../agents/skills) with a `SKILL.md`, whose first lines give the
skill's name and a description of when it applies. Each scenario's guiding prompt is a skill
([`analysis-scenarios.md`](analysis-scenarios.md)), and further skills describe reference tables. The system prompt does
not carry the skills' bodies. A skills section lists each skill's name, description and path, and the agent reads the
body from `/skills` when a request calls for it. Every guest has that directory, read-only and outside the workspace, so
it is no part of the Analysis's repository
([`sandbox-worker.md`](sandbox-worker.md#the-guests-world-is-assembled-at-build-time)).

The library has no support for skills, so Themis has a small loader of its own
([`skills.ts`](../../apps/harness/src/agent/skills.ts)). The harness's sandbox holds no skills directory, so the loader
cannot run there. It runs when the harness is built: it reads each `SKILL.md` and computes a digest of each skill's
directory, and the built harness carries every skill's name, description and digest. From those the harness writes the
skills section.

The tool declarations give each tool's name, description and argument schema. The declarations of the six tools that
work in the sandbox are generated on the worker's side, from the code that carries a call out, and the harness imports
the generated file. The sub-agent tool is declared in the harness, where it runs. [`tool-surface.md`](tool-surface.md)
lists the tools and argues each.

Nothing about the agent is stored at the model provider. Every model request carries the system prompt and the tool
declarations in full, so the agent has no identifier at Anthropic, and a deploy has no step that publishes it.

#### A run reads the definition of the image it runs in

A reader who values reproducibility arrives with a different design: version the definition, and pin each Analysis to
the version it started with. A long-lived Analysis would then follow the same instructions on its tenth run as on its
first, and a result could always be traced to one fixed text.

That design fails because the skills describe the sandbox. The skills and the system text state which helper modules the
guest has, where the tables are, and what a tool call's limits are. Those facts belong to the guest's image, and a run
always uses the image of the current deploy, because a job execution always starts from that image. Take a deploy that
renames a helper module and updates the skill that describes it. An Analysis pinned to the earlier skill would be told
to import a module that its guest does not have. So the definition comes from the same image as the guest, and the two
always match.

The consequence is that a long-lived Analysis sees a changed skill or a changed system text on its first run after a
deploy. Suppose an Analysis is created on Monday, and a deploy on Wednesday changes one section of the system text and
the body of one skill. A steer on Thursday starts a run in the new image, with the new text.

The transcript and a record in the session keep that visible. When the system prompt of a conversation changes, the
library appends an entry to the transcript that holds the changed sections, so the transcript shows from which point the
agent read the new text. A changed skill body changes no prompt text, because the prompt lists only the skill's name,
description and path. So the session also keeps a record of the builds that have served it. When a harness opens the
session, it appends the commit that its image was built from, the library's version, a digest of each skill's directory
and the time, unless the last record already states the same build. An entry was therefore written under the newest
build that is recorded before the entry's time.

In the example, the record holds one build from Monday and gains a second on Thursday, with another commit and another
digest for the changed skill, and the transcript has a system prompt entry before Thursday's first model response. The
record is a document in session storage. The storage package defines its address and shape
([`provenance.ts`](../../packages/session-storage/src/provenance.ts)), so that the harness, which writes it, and the web
tier, which reads it, cannot disagree. The run-review loop takes a run's provenance from it
([`run-review-loop.md`](run-review-loop.md)).

The cost is that two runs of one Analysis can follow different instructions, and that nothing can replay a run under an
earlier definition except by checking out the recorded commit. A changed system prompt also costs each conversation one
request without a prompt cache hit.

### The coordinator owns scheduling

A variant classification could be wired as a fixed pipeline in application code: a gather step, an aggregation step, a
drafting step, and a review step called in sequence by our backend. That rigid pipeline breaks as soon as cases vary in
shape. A well-characterised ClinVar pathogenic variant needs almost no literature fan-out, whereas a novel missense
variant with conflicting functional assays may need several rounds of targeted paper retrieval and follow-up questions
before the evidence settles.

So the agent decides the scheduling for each case. The conversation that receives the scenario's kickoff
([`analysis-scenarios.md`](analysis-scenarios.md)) belongs to the coordinating agent, which this doc calls the
coordinator. It decides what to gather, when to start sub-agents, how to aggregate and reason over the results, and when
to commission a review. We supply only what specialises a run: the skills and the tool surface in the agent's
definition, which every scenario shares, and the working document's outline in the scenario's kickoff. This matches
[`../PRODUCT.md`](../PRODUCT.md) §4 (the orchestrator decides scheduling per case while the framework scaffolds
evidence) and §6 (model-composed workflows with just enough fixed scaffold to guarantee evidence coverage, traceability,
and evaluation).

The coordinator holds the context of the whole case and delegates sub-tasks to sub-agents. Each sub-agent has a
conversation of its own, so it shares the workspace (`/workspace`) with the coordinator and does not share the
coordinator's context window. The coordinator starts sub-agents side by side, takes in each answer as it returns, and
steers the next step from what came back. It keeps an overview of a long case without filling its own context window
with raw search results and the full text of papers.

### Every delegate is a copy of the coordinator

The obvious way to set up several agents is a definition for each role: a literature gatherer, a variant classifier, an
adversarial reviewer, each with its own prompt, its own subset of the tools, and its own model.

In practice, every delegated role in a classification run has to read primary evidence. A literature sweep fetches and
quotes papers. An adversarial reviewer reads again the database records and papers that the draft cites, to verify
whether they support its claims. Reading evidence requires the agent's full tool surface, which is the sandbox and the
internal services reachable from it, and the guiding text that explains how to use those tools and how to interpret the
ACMG-V4 rules. A definition for each role would repeat all of that, and every change to a skill or a tool would have to
be made in each. All that duplication would buy is a narrower tool surface or a cheaper model for one role.

So a sub-agent starts as a copy of the coordinator's settings: the same system text and skills, the same tools, and the
model and effort level that the coordinator runs on. Its system prompt has one section more, which tells it that its
messages come from the coordinating agent and that the final answer of each run is delivered as its report. It starts
with an empty context. The coordinator's prose brief is the only thing that makes one sub-agent a literature sweep and
another an adversarial review. Each brief states what job to do, what context the coordinator already holds, and what to
report back. A brief's template lives in the skill that guides the run and versions with it, while the coordinator fills
in its content for each delegation.

One tool is left out of the copy: the tool that starts sub-agents. Delegation is therefore one level deep.

Running copies has these consequences:

- Roles are bounded by prose and not by a subset of tools. Every sub-agent runs the coordinator's model with the agent's
  full tool surface, and what it does is bounded by its brief.
- Each delegate executes one whole job. A copy cannot start sub-agents of its own, so a job handed to it, such as
  classifying one candidate variant during a case analysis of several, runs from start to end inside its one
  conversation, including its literature sweep.
- What a sub-agent is for is stated only in its brief. The coordinator gives each sub-agent a name to address it by, and
  the workbench labels each sub-agent's card with the opening brief that the coordinator sent it
  ([`conversation-view.md`](conversation-view.md)).

The decision flips if evaluation shows that a specific role does better with a narrower tool surface or a cheaper model.
The change is then confined to the sub-agent tool, which sets a sub-agent's settings when it creates the conversation,
and the briefs stay as they are.

### A sub-agent is a persistent conversation

The coordinator manages its sub-agents through one tool, which the harness provides
([`subagents.ts`](../../apps/harness/src/subagents.ts)). The tool has four actions:

- `start` creates a sub-agent under a name that the coordinator chooses, with a brief. The call returns at once, and the
  sub-agent's first run begins in its own conversation. A name is used once in an Analysis, so a second start under the
  same name is refused.
- `message` sends a further message to a sub-agent. Its conversation is kept, so the message arrives with everything the
  sub-agent read and said still in its context. A sub-agent that has a run in progress takes the message up after its
  current round of tools, as the coordinator takes up a curator's steer.
- `stop` aborts a sub-agent's run. A message that the sub-agent had not taken up yet is discarded with it.
- `status` says whether a sub-agent is at work or idle, and whether a report of it waits for the coordinator, for one
  sub-agent or for all of them.

A sub-agent is at work from the call that sends it a message until the run that takes the message up has ended. Before
and after that it is idle, and its conversation stays as it is.

A sub-agent's answer does not come back as the result of the call that started it. When the sub-agent's run ends, its
final answer is handed to the coordinator's conversation as a new input, which is the sub-agent's report. If the
coordinator is idle, the report starts a run at once. If the coordinator has a run in progress, the report waits behind
that run. Several sub-agents can finish during one run of the coordinator, and when that run ends, all the reports that
wait start the next run together. The library's default hands over one waiting input for each run, so the coordinator
would answer the first report before it had read the second. The harness changes that setting. Take three literature
sweeps that all finish while the coordinator's run is still going: its next run starts with the three reports.

While a report waits, `status` says so of its sub-agent. That sub-agent is idle unless a further message has put it to
work again, in which case `status` says that it is at work and that an earlier report of it waits. With "idle" alone the
coordinator could not tell an idle sub-agent whose report waits from one that has nothing more to send, and it would
write its final answer before it had read the report.

A report is stored in the coordinator's conversation as an entry of a kind of its own. Stored as a user message it would
be indistinguishable from a curator's turn, and the workbench would draw it as one
([`conversation-view.md`](conversation-view.md)).

Some runs end without an answer. A run that fails, for example on an error of the model that the library's retries did
not clear, sends a report that says the run ended without an answer and gives the reason, so the coordinator does not
wait for a report that cannot come. A run that was aborted sends nothing, because the coordinator's own `stop` or a
curator's interrupt aborted it (§"Steering and interrupting a run"). In each case the sub-agent's conversation is kept,
and a later message starts a new run in it.

A run can also end with an answer that the model did not finish, because its response stopped at the model's output
limit. Pi counts such a run as answered, and the text that had arrived is the report. The harness reads how the
answering response ended. Where it stopped at the output limit, the report says so in the text that the coordinator's
model reads, and the report's entry records it beside the answer, so the cut text is not taken for a complete answer.

```mermaid
sequenceDiagram
    participant C as Coordinator's conversation
    participant T as Sub-agent tool
    participant S as Sub-agent's conversation
    C->>T: start "literature", with the brief "Sweep the literature for this variant ..."
    T->>S: create as a copy of C's settings, without the sub-agent tool
    T-->>C: result: started
    Note over C: C's run goes on with other work, or ends
    Note over S: S's run: rounds of model responses and tool calls
    S-->>C: input: the report with S's final answer
    Note over C: a run of C takes the report up
    C->>T: message to "literature": "Does the 2019 paper report segregation?"
    T->>S: input, added to the conversation S kept
    S-->>C: input: the report with the answer
```

The simpler design is a call that blocks: the coordinator asks, waits, and receives the answer as the tool's result, and
the sub-agent is gone afterwards. It keeps the answer in the round that asked for it. But a coordinator that waits
inside a tool call can do nothing else meanwhile, and a literature sweep can take many minutes. A follow-up question
would go to a new sub-agent that has to read the papers again. And the workbench shows each sub-agent as a card that is
running, idle or done, which is the life of a kept conversation ([`conversation-view.md`](conversation-view.md)).
Session storage holds a record of each sub-agent: its name, its conversation, its brief and the tool call that started
it. The cards are drawn from that record, whose shape the storage package defines for the harness and the web tier
([`subagents.ts`](../../packages/session-storage/src/subagents.ts)).

The price of the persistent design is that the coordinator's run can end while sub-agents still work. The session then
has work in progress although the root conversation has no run, and the job execution stays up until every conversation
is idle ([`session-store.md`](session-store.md#how-a-worker-exits)). The agent's turn is going for all of that time,
which is why its state is read from every conversation of the Analysis (§"The agent's turn").

The harness bounds how many sub-agents are at work at the same time. The bound is a constant of the sub-agent tool, and
the examples in this doc take it as eight. An idle sub-agent does not count, which includes one whose report the
coordinator has not read yet. A start that would put a ninth sub-agent to work gets an error result that states the
limit, and so does a message to an idle sub-agent. A message to a sub-agent that is already at work is sent whatever the
count, because it puts no further sub-agent to work. Eight sub-agents and the coordinator make nine conversations that
can ask for tool calls at once, and the worker runs fewer guests than that at a time
([`sandbox-worker.md`](sandbox-worker.md#at-most-four-guests-run-at-once)). Both the depth of one level and the bound on
sub-agents at work are Themis's to set, and both are starting points (§Open questions).

### Mapping classification roles onto the coordinator and its copies

Themis does not assign one agent per ACMG-V4 evidence code, and it does not enforce a fixed pipeline of stages. The
runtime maps the work onto the coordinator and the copies it briefs as lightly as evaluation allows:

- Deterministic gathering, such as gnomAD allele frequencies, ClinVar structured fields, and in-silico predictor scores,
  runs as baseline annotations precomputed upstream or as direct tool calls from the coordinator. It needs no sub-agent.
- Agentic gathering, such as reading ClinVar free-text summaries, searching literature, and checking gene–disease
  validity, is performed either by the coordinator itself or by a copy. The literature sweep is the standing delegation,
  because scanning candidate papers and extracting passages produces raw text that would otherwise crowd the
  coordinator's context window.
- Aggregation into ACMG-V4 evidence cells is either deterministic or agentic (see
  [`evidence-interfaces.md`](evidence-interfaces.md) and
  [`svcv4-classification-widget.md`](svcv4-classification-widget.md)). Either way, downstream reasoning operates on the
  underlying evidence claims and cell tags, and never on a rolled-up point total ([`../PRODUCT.md`](../PRODUCT.md) §6).
- Reasoning and the working document stay with the coordinator. The coordinator holds the whole case, and clinical
  judgement does not transfer from a delegate. A copy's answer is a claim that the coordinator checks against the
  gathered evidence, and never a conclusion that it adopts unchecked.
- Adversarial review runs in a copy with a fresh context, briefed once the draft exists. The copy checks the draft
  against the underlying evidence and reports where the two diverge, without redoing the classification from scratch.
  Separating the reviewer's context from the drafter's is what makes adversarial review catch errors that self-review
  misses ([`../PRODUCT.md`](../PRODUCT.md) §6, §11), and the coordinator folds the reviewer's findings back into the
  working document. A reviewer that is given the draft alone, without tools, could only critique the draft's prose. It
  could not read the cited evidence again to verify whether a paper says what the draft claims, which is why the
  reviewer is a full copy.

How far the coordinator splits work among sub-agents is the scaffold-versus-autonomy dial
([`../PRODUCT.md`](../PRODUCT.md) §11), tuned by evaluation and widened as models improve.

### Tool calls run concurrently

A model response can ask for several tool calls, and the coordinator and every sub-agent at work can ask at the same
moment. Running one call at a time is the simple answer, and it keeps every launch alone in the job. It also makes each
sub-agent wait for every other: eight literature sweeps would take turns at one guest, and the point of starting them
side by side would be lost.

So the calls of one round run concurrently, and so do the calls of different conversations. The worker runs each call in
a guest of its own, up to a fixed number at a time, and queues the rest
([`sandbox-worker.md`](sandbox-worker.md#at-most-four-guests-run-at-once)). The same doc establishes that the isolation
of a guest does not depend on its being the only one.

A response that asks for a `write` or an `edit` is the exception: its calls run one after the other, in the order in
which the model gave them. Both tools write their file whole. Suppose a response edits the first line of `notes.md` in
one call and the last line in another. Side by side, each call would read the file as it was, change its own line and
write the whole file back, so the call that wrote last would undo the other's change while both reported success. Pi
runs a round in call order as soon as one of its calls belongs to a tool that is declared sequential, and the harness
declares these two tools so. A command that follows a `write` in the same response therefore finds the written file. A
response without a `write` or an `edit` runs its calls concurrently, and the calls of other conversations run beside
either kind of round.

Concurrency has costs that the agent meets directly. All guests share one workspace, so two calls that run at the same
time and write the same file race, as two processes in one directory do. That leaves two commands of one response, and
any two calls of different conversations. The SQL engine over a family's tables admits one process at a time, and a
second process that asks for it gets an error at once ([`family-data.md`](family-data.md) §"The SQL engine is told the
job's limits"). The job's memory has to hold every guest that runs at once and the harness, which
[`sandbox-worker.md`](sandbox-worker.md#the-jobs-memory-and-cpus) budgets.

### Structured output via typed calls to internal services

The runtime needs the agent to produce structured records, such as evidence claims, information gaps, verdicts, and
updates to the working document, that satisfy strict schemas. Scraping structured records out of free-text markdown or
files after the fact is brittle, and it separates validation from the moment the agent makes the claim. A tool of the
harness for each kind of record would validate at the right moment. It would also cost a model round for every record,
and each kind of record would add a call to the harness's hatch, which otherwise carries nothing that reaches those
services ([`agent-harness.md`](agent-harness.md#the-harnesss-hatch)).

Instead, the agent emits structured output by calling our typed internal gRPC services, such as `record_claim`,
`record_gap`, `record_verdict`, or the calls that write the working document, directly from the guest in code mode. The
agent writes Python against the generated protobuf stubs ([`proto.md`](proto.md)). The call passes through the worker's
forwarder (the hatch, [`sandbox-worker.md`](sandbox-worker.md)), which attaches the per-session credential, and the
receiving internal service:

1. validates the payload against the protobuf schema ([`proto.md`](proto.md));
1. persists the record to Cloud SQL or GCS using the service's own GCP identity; and
1. writes the corresponding provenance trace record.

Putting structured output on the internal gRPC surface removes prose parsing and file scraping, and one script can emit
many records in one tool call. The working document ([`../PRODUCT.md`](../PRODUCT.md) §7) grows durably through these
typed calls.

### Defending against untrusted gathered content

ClinVar free-text submissions and full-text papers are untrusted third-party content ([`../PRODUCT.md`](../PRODUCT.md)
§9). When the coordinator or a sub-agent reads a paper or a database comment, that text can contain a prompt injection
that tries to steer the model's next tool calls or corrupt its `record_*` outputs.

The design does not put a separate classifier of instructions and data inside the runtime. It relies on two structural
boundaries that the tool surface and the sandbox already enforce:

- **Typed tool contracts.** Exposed RPCs take constrained protobuf arguments, using enums wherever the domain is finite
  ([`../PRODUCT.md`](../PRODUCT.md) §9, [`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md)). An injected instruction
  cannot widen what a read fetches or what `record_claim`, `record_gap`, or `record_verdict` persists. At most it can
  supply values that the schema already admits, which the trace still attributes to their source. Where an identifier
  has no finite domain, such as an HGVS variant descriptor or a gene symbol, the field remains a string, and safety
  rests on where the receiving service puts that string and not on syntactic filtering.
- **No attacker-chosen destination.** The guest holds no GCP identity and has no direct network egress, so every
  outbound request is made by one of our internal services on the agent's behalf. A steered call therefore reaches
  neither private data nor a destination of the attacker's choosing: every exposed RPC dials only fixed upstream
  destinations hardcoded in the service implementation ([`security.md`](security.md) §"What counts as an exfiltration
  channel"). The agent has no tool that fetches from the web ([`tool-surface.md`](tool-surface.md)).

The reviewer with a fresh context provides a partial backstop on the output side, because it can reject a verdict that
the cited evidence does not support, though it cannot prevent an injected tool call in the middle of gathering.
Hardening the injection leg beyond this belongs to the tool-surface design
([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) and [`evidence-interfaces.md`](evidence-interfaces.md)).

### Two-feeder trace integration

A complete audit trail of a classification run needs both what the external data sources returned and what the model
reasoned and decided. The harness sees every model response and every tool call, and it sees none of the lookups that a
script in the guest makes. The internal services see each lookup and nothing of the model's reasoning. Neither side sees
the whole picture alone.

The trace therefore combines two feeders:

- Internal services record evidentiary provenance. Because our services execute the actual upstream lookups and
  structured writes, they are the only place that sees the exact wire call. As each RPC runs, the service writes a
  provenance record that captures the upstream URL, the request arguments, a hash of the response, and the version or
  snapshot of the source database.
- The transcript records agent activity. Its entries are the only record of what the model did: its thinking, the tool
  calls it chose, the sub-agents it started, and the token usage of each model response. The trace's records of agent
  activity are derived from those entries, the root conversation's and each sub-agent's. Each model response's entry
  carries its own usage, so usage can be summed for one conversation and so for one sub-agent
  ([`cost-monitoring.md`](cost-monitoring.md) decides what is counted as spend).

Together, the two feeders map into the trace schema:

| Feeder                        | What the feeder carries                        | Trace record                                 |
| ----------------------------- | ---------------------------------------------- | -------------------------------------------- |
| Transcript                    | A session and each sub-agent's conversation    | `AgentRun`                                   |
| Transcript, internal services | A tool invocation                              | `ToolCall`, paired with its `ToolCallIntent` |
| Internal services             | The agent's typed emits into internal services | `EvidenceClaim`, `InformationGap`, `Verdict` |

The harness also emits timing spans, which join the worker's spans for the same tool call in one operational trace
([`agent-harness.md`](agent-harness.md#telemetry)).

### Confidential model selection

Under our confidential configuration policy ([`deployment.md`](deployment.md) §"State, secrets and confidential
configuration"), our general family and tier of model is public, but the exact identifier of a model that the agent runs
is secret-class configuration, so no tracked file states one. The agent's definition is tracked, so it states no model.

The model ids live in each stack's `gcpkms`-encrypted Pulumi config, as the list of the models that the deployment
offers. The web tier and the sandbox job read the list at run time. The first entry is the deployment's default, which
every Analysis runs on unless its creator chose another. Every entry of the list, the first included, can be chosen for
an Analysis (§"The model and effort of an Analysis").

The encrypted list protects the exact ids. They are kept from readers of the repository and of its public mirror, and a
deployment's users may see them. A signed-in member of a Project sees the offered ids when creating an Analysis, and
sees on each Analysis the id of the model it was created with. A deployment's own monitoring may hold them as well.

### The model and effort of an Analysis

A deployment can offer more than one model. A newer model can then be tried on a few cases before it becomes the
default, and a case that needs less can run on a cheaper one. Effort is the provider's setting for how much reasoning a
model spends on a response, and it trades depth against time and cost in a similar way. So whoever creates an Analysis
may choose a model from the deployment's list, an effort level, or both. A request that chooses neither runs on the
default model at the deployment's default level.

Neither setting is part of the agent's definition. The library keeps a model and a thinking level as settings of each
conversation, so one agent serves every model on the list, and the choice travels with the Analysis:

1. The web tier checks a stated model against the deployment's list and fills in the default for whichever setting the
   request left out. It stores both on the Analysis row ([`analysis-scenarios.md`](analysis-scenarios.md) §Storage).
1. The kickoff that the web tier stores for the harness carries both settings beside the kickoff's text
   ([`session-store.md`](session-store.md#inbound-messages)).
1. The harness sets them on the root conversation when it creates it.
1. A sub-agent starts as a copy of the coordinator's settings (§"Every delegate is a copy of the coordinator"), so it
   asks for the same model at the same level.

Themis sets the two when the root conversation is created and never changes them, so every run of an Analysis asks for
one model at one level. Take a deployment that offers `model-a` and `model-b`, in that order, with the default level
`high`:

| The create request states | What the web tier stores and sends | What the Analysis's conversations ask for |
| :------------------------ | :--------------------------------- | :---------------------------------------- |
| neither setting           | `model-a` at `high`                | `model-a` at `high`                       |
| the model `model-b`       | `model-b` at `high`                | `model-b` at `high`                       |
| the effort `max`          | `model-a` at `max`                 | `model-a` at `max`                        |
| the model `model-c`       | nothing: the request is refused    | nothing                                   |

The second and third rows show that the stored pair always states both the model and the level. The web tier fills in
the half that the request left out, so that a conversation's level never falls to whatever the provider assumes for a
model sent alone. The default model is the first entry of the deployment's list. The default level is a plain setting in
the web tier's tracked code, because an effort level is not confidential.

The provider has five levels (`low`, `medium`, `high`, `xhigh` and `max`), and the library has thinking levels of the
same names, which the harness maps one to one. A model need not accept every level. Themis keeps no table of which model
takes which, because such a table would copy rules that the provider owns and changes with each new model. The create
therefore accepts any of the five levels, and a pair that the provider does not accept shows itself only at the run's
first model request (§Open questions).

The web tier and the harness each check a model id. The web tier refuses a stated id that is not on the deployment's
list, before it creates anything. Its refusal does not repeat the list, because an error message is copied into logs and
into the records that tools keep, and nothing there holds it to the list's confidentiality. The opposite fault is an id
on the list that the library does not know. The library's model client ships a catalogue of models with each model's
context size, prices and capabilities, and a model that is newer than the pinned library version can be missing from it.
When the harness starts, it looks up every id of the deployment's list in the catalogue and stops if one is absent. It
checks the whole list and not only the Analysis's model, so that a mistake in the list fails the first run after the
deploy and does not wait for the day someone chooses that model. The reason for a start that failed is recorded where
the web tier reads it ([`session-store.md`](session-store.md#what-the-web-tier-reads)).

The harness also checks the kickoff that it is handed. The deployment's list can change between the create and the
harness's start, for example when a deploy removes a model while an Analysis that chose it waits for its first worker. A
kickoff whose model is not on the harness's list, or whose effort level the harness does not know, is not handed to the
library. The harness marks the kickoff as failed with the reason, which the web tier shows
([`session-store.md`](session-store.md#inbound-messages)), and no later worker meets the same kickoff again.

Themis tells the agent neither setting. The kickoff's text does not state them, and they are no part of the session
context that a service resolves for the agent's calls ([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §"A session
is context"), because no service's answer depends on them.

How the spend of each model is counted is decided in [`cost-monitoring.md`](cost-monitoring.md). Where the two settings
sit in the create request and in the create composer is decided in [`analysis-scenarios.md`](analysis-scenarios.md)
§"Choosing the model and the effort".

#### The model that answered

The model that an Analysis asks for is not always the model that answers. Each of Anthropic's models has a safety
classifier that can decline a request, and a decline would end the run that sent the request. A request can name
fallback models, and Anthropic then has one of them answer a request that the first model's classifier declined. The
library's model client names fallbacks for the models whose catalogue entry lists them, and Themis leaves that on, so
that a decline moves a run to another model where it would otherwise end it
([`agent-harness.md`](agent-harness.md#model-access)). Fallback does nothing for availability. A rate limit, an overload
or a server error of the requested model comes back as it is.

The cost is that the Analysis row alone does not say which model produced a run. The row states the model that was asked
for. Each model response's entry in the transcript states the model that was asked for and, where another model
answered, the model that answered. One decline can move more than one response, because after a fallback Anthropic sends
later requests straight to the fallback model for about an hour. Take a run of 40 model responses on `model-a` in which
the classifier declines request 17. `model-b` answers it, and it also answers requests 18 to 29, which fall into that
hour. The row says `model-a`, 27 entries carry no answering model, and 13 carry `model-b`.

So a check of which model a run rode has to read the transcript. A run rode the model it asked for only if no entry of
the run carries another answering model, and the run-review loop's check reads the entries for that
([`run-review-loop.md`](run-review-loop.md)). The library's own usage totals are no basis for that check, because they
are kept under the requested model. Spend is counted apart from the transcript, per attempt and under the model that ran
the attempt ([`cost-monitoring.md`](cost-monitoring.md)). Whether a request that allows fallback is eligible for zero
data retention is one of the questions that are with Anthropic ([`agent-harness.md`](agent-harness.md#model-access)).

### What a model request carries

Every model request carries the whole conversation as the model is to see it. Message threads, a provider feature that
keeps the conversation at Anthropic between requests, are switched off
([`agent-harness.md`](agent-harness.md#running-without-message-threads) has the reason and the cost).

A conversation that grows towards its model's context window is compacted, and the compaction is the library's, at the
library's default settings. The library has the model summarise the older part of the conversation and appends the
summary as an entry. Later requests carry the summary and the entries after it. Nothing is removed from the transcript,
which keeps every entry, so the workbench and the trace still show what the model's context has dropped. Each
conversation is compacted separately, which is one more reason to delegate heavy reading: a sub-agent's context starts
empty and fills with its own job alone.

The defaults stay until a measurement gives a reason to change them. A lower threshold is one of the remedies if the
upload of long conversations turns out to delay replies
([`agent-harness.md`](agent-harness.md#running-without-message-threads)).

### Steering and interrupting a run

A curator can send a message while a run is in progress. The obvious handling is to refuse it until the agent is idle,
which is simple and leaves the curator watching an agent go the wrong way with no means to correct it. Aborting the run
to deliver the message would throw away the round in flight.

So a steer during a run is accepted and queued. The web tier stores it for the harness
([`session-store.md`](session-store.md#inbound-messages)), and it joins the run after the current round of tools: the
next model request carries the steer after that round's results. The figure in §"Sessions, conversations, runs and
rounds" shows one. The run then answers the steer together with the input it started from. A steer that arrives while no
run is in progress starts one.

A run can end in a failure before it has taken a queued steer up, for example on an error of the model that the
library's retries did not clear. The steer then starts the next run, as it would behind a run that answered. The
library's default leaves such a message queued until a further input arrives, and the curator, who saw the message
accepted, would get no answer to it. The harness changes that setting for every conversation, so a message to a
sub-agent is carried over a failed run in the same way.

An interrupt aborts the run of the root conversation and the run of every sub-agent that has one. Tool calls in flight
are cancelled, and the worker ends their guests ([`tool-surface.md`](tool-surface.md)). The inputs of an aborted run are
recorded as unanswered, with the abort as the reason, and what the model had written of its answer is kept as an entry
that is marked as aborted. The conversations remain, so a later message starts a new run with everything before the
interrupt still in context.

A steer that was still queued behind the run is not one of the run's inputs, and the interrupt leaves it queued. The
curator saw it accepted and has no way to take it back, so dropping it would lose a message without telling anyone. It
starts no run of its own. The curator's next message starts one, and that run takes the queued steer up before the new
message.

An interrupt treats a sub-agent's report by where the report is at that moment. A report that already waits behind the
coordinator's run is kept, and it reaches the coordinator together with the curator's next message. An answer that was
still on its way from a sub-agent is not reported, and neither is a run that the interrupt aborted. A message that the
coordinator had sent and that its sub-agent had not taken up is discarded. So after an interrupt nothing starts a run
except a new message from the curator. Where the interrupt found work of the agent's turn left, the harness stores a
halt in the session, so a worker that follows a dead one does not continue work that the curator stopped
([`agent-harness.md`](agent-harness.md#what-waits-behind-a-failed-run)). The same halt ends the agent's turn as stopped,
and an interrupt that finds no work left changes nothing (§"The agent's turn").

### Results from another loop are a rough reference

The model is one input to an agent's behaviour, and the loop supplies most of the others: how the system prompt is
assembled, how tools are declared to the model, when and how context is compacted, and how a sub-agent is briefed and
reports back. Any of these can move benchmark results in either direction.

The run-review loop holds results that were produced on a loop hosted by the provider (§Alternatives considered), with
the same models and skills. They serve as a rough reference for runs on the harness. A one-to-one comparison with them
is not required, and nothing in this design is held to what the hosted loop did: tools, limits and skill text are set to
what serves the agent on this loop. The shell's time limit and the concurrency of tool calls are two instances
([`tool-surface.md`](tool-surface.md)).

The risk that the agent does worse on this loop is accepted, and it is watched by running both scenarios of the
run-review loop on the harness and reading the runs for behaviour that got worse (§Open questions).

## Alternatives considered

### An agent declared at the provider

Anthropic's Managed Agents service holds an agent as a versioned resource with its system prompt, its skills and its
tools, runs the loop, and pins each session to the agent's version. Themis would then own no loop, no transcript
storage, and no start of a worker when a message arrives, and every session would name the exact definition it ran. The
reasons it loses concern the loop more than the definition. The transcript is kept at the provider, where the service
that Anthropic runs is not eligible for zero data retention, and the service's limits on delegation and on concurrent
tool calls are not Themis's to set. [`agent-harness.md`](agent-harness.md#alternatives-considered) weighs it. For the
definition, it would also bring back a deploy step that publishes the agent and its skills apart from the image that the
skills describe.

### Skills pinned to the Analysis

Argued in §"A run reads the definition of the image it runs in". A copy of the skills kept with each Analysis would give
a long-lived Analysis stable instructions. It loses because the guest's image is always the current deploy's, and a
pinned skill would describe helpers and paths that the image does not have.

### The library's own skill loader

The library's sibling package for coding agents has a loader for skill directories and a formatter for the prompt
section, in the same format that Themis's skills use. Using it would save writing a loader. It loses because the package
exports the loader only together with a terminal interface, a tool protocol client, a script engine and their
dependencies, all of which would be installed into the harness's sandbox to read a few lines of YAML. Themis's loader
needs a YAML parser and nothing else, and the runtime that builds the harness has one built in.

### A skill for PDFs from the provider

Anthropic publishes a skill for working with PDFs through its skill service. The agent carries no skill from that
service, because no scenario uses the PDF skill, and without it nothing of the agent depends on the service. A paper
reaches the agent as text that Themis's corpus holds ([`evidence-fulltext.md`](evidence-fulltext.md)).

### Sub-agents with their own definitions

Argued in §"Every delegate is a copy of the coordinator". It stays open as a question for evaluation.

### One tool call at a time

Argued in §"Tool calls run concurrently". Sequential calls would remove the races in the workspace and the error from a
busy SQL engine, and they would let the job's memory be budgeted for one guest. They lose because sub-agents would then
take turns, which removes most of what delegation buys in elapsed time.

### Server-side fallback switched off

With fallback off, every reply of an Analysis comes from the model it asked for, and the Analysis row alone says which
model a run rode. No request is billed twice either, which can happen with fallback when a declined attempt is billed
beside the one that answered. And the question of whether fallback is eligible for zero data retention would not arise.
It loses because one decline by the requested model's safety classifier would then end a run, with the work of the run
up to that request left for a curator to restart. The transcript also records the answering model of each reply, so the
property can still be checked for any run that needs it. Fallback is switched off all the same if Anthropic answers that
it is not eligible ([`agent-harness.md`](agent-harness.md#model-access)).

## Open questions

- Whether any delegated role warrants settings of its own, such as a narrower tool surface or a smaller model, judged by
  each sub-agent's token usage and by evaluation quality.
- What mix of deterministic library arithmetic and agentic interpretation belongs in the aggregation step across all
  ACMG-V4 evidence families (see [`evidence-interfaces.md`](evidence-interfaces.md) and
  [`svcv4-classification-widget.md`](svcv4-classification-widget.md)).
- How far the coordinator should split work among sub-agents along the scaffold-versus-autonomy dial
  ([`../PRODUCT.md`](../PRODUCT.md) §11), and whether one level of delegation and eight concurrent sub-agents are the
  right limits. Both are starting points, to be set by evaluation.
- How the agent behaves on this loop. The harness has run against scripted model responses only, and no scenario has
  been run on it with a model. Both scenarios of the run-review loop are to be run on it early, and the runs read for
  behaviour that got worse (§"Results from another loop are a rough reference").
- What a run does when its model does not accept the chosen effort level. It has not been tried whether the library's
  catalogue maps such a level to one the model takes, or the provider refuses the first model request. In the second
  case the run fails with the provider's reason in the transcript. The create cannot learn of it, because it sends
  nothing to the provider.
- Whether the library's default compaction settings suit Themis's conversations, which hold long tool results and page
  images. Nothing has been measured.
- Which parts of a request (tool declarations, the system prompt, the conversation so far) stay warm in the provider's
  prompt cache across the rounds of a run and across a pause between runs.
