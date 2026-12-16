# Design: the run-review loop

**Related:** [`curation-surface.md`](curation-surface.md) (the worksheet a run is read against);
[`svcv4-classification-widget.md`](svcv4-classification-widget.md) (the typed record a classification run produces);
[`analysis-scenarios.md`](analysis-scenarios.md) (the scenario and kickoff a run is created from);
[`sandbox-worker.md`](sandbox-worker.md) (the worker whose last push collection waits for);
[`session-store.md`](session-store.md) (the session storage a run's transcript and state are read from);
[`workbench-workspace.md`](workbench-workspace.md) (the workspace repository collection clones);
[`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) (what a session carries beside its Project: the data scope and the
ClinVar mask); [`agent-runtime.md`](agent-runtime.md) (the coordinator and the reviewer copy it briefs);
[`../runbooks/hand-driving-a-service.md`](../runbooks/hand-driving-a-service.md) (the `themis-clu` account the loop acts
as).

## Overview

The agent gets better when someone finds where it goes wrong and fixes the cause. The run-review loop
([`tools/run_review/`](../../tools/run_review/)) does that on variants whose answer is already known because curators
have classified them on the curation worksheet. A round, coordinated from a Claude Code session, runs the agent once on
every such variant, collects what each run produced, and hands each run to a fresh-context Claude Code subagent that
reads it against the curators' worksheets. The coordinating session then summarises the findings for the operator, and
the two decide in conversation what to fix. They try each fix on dev before merging it.

The loop runs against the dev deployment only, acting as the programmatic account `themis-clu`. Curators record their
worksheets in dev, and collecting a run requires a key-signing grant that only the dev stack gives that account. This
doc calls the loop's code the harness, which is a different program from the agent harness that runs the agent loop
([`agent-harness.md`](agent-harness.md)). The harness creates runs through the web app's own create path, the one a
curator's browser uses, so a round measures what a curator gets.

Creating a run, waiting for it to end, and collecting it take a scenario's inputs and know nothing about variants. Only
the reference and the reader's instructions are specific to a scenario, so another scenario can reuse the run half
unchanged. Variant classification is the one scenario built today. The harness collects a run once the agent's turn has
ended and the worker has released the Analysis, which the worker does after it has pushed the workspace. A run for which
no release can come, such as one that never started, is collected without one. The web app computes the state of the
agent's turn, by the rule that also drives the workbench's working indicator, and the harness reads it with the
Analysis's stored state. When a run is still going at the round's deadline, the harness interrupts it and still collects
its pushed work because the worker pushes the workspace git repository on the way out.

Since a model reads every run anyway, code does only what a model is bad at. Code decodes the binary classification
record and the stored worksheet rows into readable text, and it fails loudly on a reference it cannot use. The reader
subagent does all of the comparing, cell by cell.

A registration states the question: one variant against one entity (a disease under one mode of inheritance) and the
clinical context of the patient in whom the variant was found. Its curators answer that question. The round states the
same entity and clinical context in the run's first message and includes nothing from any submission, so the run answers
the same question. A variant enters a round as soon as one assigned curator has submitted a complete worksheet, and its
reference is the latest submission of each curator who has. Where curators disagree, the reader records that split as a
finding about the reference and never grades the run on it. The platform does not yet hide evidence newer than the
reference, so the round records the date it would pin and the reader accounts for later evidence by hand.

## Background

### What a run is

A run is one Analysis created from the variant-classification scenario: a transcript, a coding change written in HGVS
notation (`c.100A>G`), and the clinical context in prose. The web app's backend-for-frontend (the BFF) renders those
three fields into the agent's first message, the **kickoff**, which also carries the working document's outline
([`analysis-scenarios.md`](analysis-scenarios.md)). The BFF stores the kickoff for the agent loop, and a sandbox job is
started for the Analysis.

The agent loop runs in that job ([`agent-harness.md`](agent-harness.md)). The agent is a coordinator that delegates to
copies of itself, each a sub-agent with a conversation of its own. One of those copies is a reviewer: once the draft
exists, the coordinator briefs a copy with fresh context to read the draft against the evidence and report where they
diverge ([`agent-runtime.md`](agent-runtime.md)). The agent's shell commands run in sandboxed guests of the same job,
which the sandbox worker launches ([`sandbox-worker.md`](sandbox-worker.md)).

The agent writes into the Analysis's workspace, a git repository that it commits to and pushes from inside the sandbox
([`workbench-workspace.md`](workbench-workspace.md)). Every revision of the working document is a commit. The
classification itself is a typed record, a serialized protobuf message committed beside the document as
`assets/svcv4.binpb`, which the workbench draws as the SVCv4 classification widget
([`svcv4-classification-widget.md`](svcv4-classification-widget.md)). For every code the framework admits on the
variant's paths, the record carries a status (scored, not applicable, or no data), the decision-tree cell, the evidence,
the reasoning, and how open the agent considers the call. It also carries the routing and the class. Every point, total,
and class in the record was computed by the classification library ([`themis/svcv4/`](../../themis/svcv4/)), not typed
by the model.

Everything the agent did is in the Analysis's **transcript**, which the agent loop commits to session storage in Cloud
SQL as it works ([`session-store.md`](session-store.md)). The transcript has one conversation for the coordinator and
one for each sub-agent, and a conversation is a sequence of entries: each user message, each model response with its
tool calls, and each tool result. The workbench shows a curator a projection of the transcript built by the BFF for
display ([`conversation-view.md`](conversation-view.md)).

### What a run is read against

SVCv4, the ClinGen pilot of the points-based ACMG/AMP framework, splits a classification into three layers
([`curation-surface.md`](curation-surface.md) §"Separating assessment from fact recovery and arithmetic"). Fact recovery
finds what is known about the variant. Assessment turns each fact into a code at a strength by choosing a decision-tree
cell. Tally sums the codes to a class. Retrieval is the evidence services' job and the tally is the library's, so the
layer that needs a human reference is assessment.

The framework classifies a variant against a Monogenic disease entity (MDE): a gene, a disease, and a mode of
inheritance, where an allelic disorder that arises by a different mechanism is a different disease. A gene curated for
one disease as both dominant and recessive carries two entities, and the population and clinical workflows score the
same facts differently under each.

The curation worksheet records the assessment layer. A manager registers a variant against a disease (named by its MONDO
term) and one of the framework's five modes of inheritance, and writes the referral's clinical facts in prose as the
clinical context. The gene, the disease, and the mode together fix the entity, so a disease the gene causes under two
modes is two registrations ([`curation-surface.md`](curation-surface.md) §"Variant registration fixes the disease entity
and clinical context"). The manager then assigns curators. Each curator sees the registered entity and clinical context
read-only and answers alone, blind to the others. Per workflow (the calculator's question block for one code), the
curator records the status, the cell, the evidence apart from the rationale, the nearest cell they did not choose and
why, and how open the call is (`settled`, `leaning`, or `open`). Per worksheet, the curator records the routing (the
consequence class and the reasoning behind it) and the class with the calls that decided it. Submitting a worksheet
commits it and records the submission date. The worksheet and the run's record use the same status, confidence, and mode
vocabularies, and the same cell ids for the codes priced per observation.

A curator is not ground truth. In the SVCv4 pilot, analysts classifying the same ten variants agreed 84% of the time at
seven class levels ([`curation-surface.md`](curation-surface.md) §"Measuring the human concordance floor"). A run that
differs from a curator inside the range the curator said was open has not made a mistake, and two curators who differ
have found something about the variant or the framework.

### Why a human authors the reference

The reader that judges a run is a Claude model, and so is the agent. If a model also wrote the reference, a misreading
the two share would read as agreement. A curator's worksheet is the one input to the loop that no model touched, which
is why the worksheet is unassisted ([`curation-surface.md`](curation-surface.md) §"Why assistance corrupts the
reference").

## Non-goals

- A single accuracy number. The loop exists to find defects worth fixing. A score rolled up over a few dozen variants,
  against curators who agree 84% of the time with each other, would move with the noise and hide which layer failed.
  Estimating accuracy is the benchmarking question [`../PRODUCT.md`](../PRODUCT.md) §11 leaves open.
- Checking the library's arithmetic. The library's own suites and the calculator oracle test the tally outside the loop
  ([`evidence-interfaces.md`](evidence-interfaces.md) §"Eval: the contract, runs read against curations, then the
  calculator oracle"). Every number in a run's record came from the library, so the reader examines the facts and the
  assessment.
- A second turn. A round never answers the questions a run ends with. Any answer would come from the reference, which
  would make the reference an input to the run it is meant to judge.
- Deploying. A round measures what dev runs at the time and records it.

## Design

### One round, traced through one variant

Take `NM_000000.1:c.100A>G` in a gene called `GENE1` here, registered against disease X under autosomal dominant
inheritance, with curators A, B, and C assigned. Curators A and B have submitted and C has not. The variant, the gene,
the disease, and every value below are placeholders: an example naming a real variant beside a defect a run showed would
be a public record pairing the two (§"Round output stays untracked").

```mermaid
sequenceDiagram
    participant C as coordinating session
    participant DB as dev database
    participant BFF as web app (BFF)
    participant SS as session storage
    participant W as sandbox worker
    participant R as reader subagent
    C->>DB: read latest submissions: A 2026-08-20, B 2026-08-22, C none
    Note over C: reference A and B, C outstanding<br/>date to pin 2026-08-22 (recorded, not applied)<br/>clinical context: the entity, then the registered clinical context
    C->>BFF: CreateAnalysis(NM_000000.1, c.100A>G, entity and registered clinical context)
    BFF->>SS: store the kickoff, which has a worker started
    W->>SS: the agent loop commits each step
    W-->>W: nothing is left to run (00:41 after kickoff), push the workspace
    W->>SS: release the Analysis
    C->>BFF: read the run's state until the agent's turn has ended<br/>and the worker has released the Analysis
    C->>BFF: clone repository, read the transcript
    C->>R: rendered record, registration and both worksheets, transcript, repository
    R-->>C: review: given entity classified, consequence class matches,<br/>CLN_AFF split between A and B, LOC_PHE no data where both scored it
    Note over C: across the round: 5 of 12 runs lacked a diagnostic yield<br/>summarised for the operator, fix agreed<br/>fix branch on dev, the 5 re-run, merged
```

The coordinating session reads the submissions from the dev database. Curators A and B have submitted, so the variant
enters the round with their latest submissions as its reference, and the round records C as outstanding. Both
submissions decode and both state a routing and a class, so the variant can run. Curator B submitted last, so the
round's date is 2026-08-22. The kickoff's clinical context states the registered entity — disease X (MONDO:9999900)
under autosomal dominant inheritance — and then the clinical context registered with the variant. The session creates
the Analysis through the BFF as `themis-clu` in the Project the round runs in.

While the agent works, the coordinator's own conversation can fall quiet while the reviewer is still reading; that does
not end the run. Forty-one minutes after the kickoff, the agent's turn ends: the coordinator has answered, and every
sub-agent (the reviewer included) has stopped. The worker finds nothing left to run, pushes the workspace and then
releases the Analysis. The coordinating session reads from the run's state that the turn has ended and that the worker
has released the Analysis. It then clones the repository and reads the transcript of every conversation.

Code renders the run's final record, the registration, and each curator's submission into text, and the reader subagent
receives them with the transcript and the repository. Its review finds that the run classified against the entity it was
given. Of the gene's curated records for disease X, the run took the one curated under autosomal dominant inheritance,
and it routed on missense as both curators did. On `CLN_AFF`, the run chose the specific-phenotype row. Curator A chose
the highly-specific row and marked the call `leaning`, so the run sits inside A's openness, while B chose as the run
did. The split between A and B is a finding about the reference. On `LOC_PHE`, the run recorded no data, where both
curators scored it from a published diagnostic yield. The transcript shows the agent searching for a yield figure and
finding none that the literature tools serve, so the finding is that the agent had no route to that figure. The in-run
reviewer had checked the absence against what the services returned and agreed with it, which was right given what it
could reach.

Across the round's twelve variants, the coordinating session sees the missing diagnostic yield in five reviews and puts
that to the operator with the five reviews' passages on it. They agree the agent needs a route to published yields. They
try the change on dev before merging it: the operator deploys the fix's branch, the coordinating session runs the five
variants again, and their new reviews no longer report the gap.

### Dev only, as `themis-clu`

The loop is a development tool and runs exclusively against the dev deployment.

First, the reference lives in dev. Curators record their worksheets on the curation surface of the dev deployment, and
the round reads the submissions from that database as `themis-clu`, whose login can read it. Dev holds no real case
data, so the clinical contexts registered there are practice or synthetic material, and dev's grants stay sized for that
([`deployment.md`](deployment.md)).

Second, collecting a run requires the run's session token. The token is a keyed hash of the session id, and deriving it
takes a KMS signing grant on the session-token key. `themis-clu` holds that grant only where the stack opts in. Dev opts
in, whereas production must not because whoever holds the grant can act as any live session, and a production session
may carry real case data ([`deployment.md`](deployment.md)).

Third, the runs themselves are evaluation work. They spend tokens, occupy workers, and create Analyses, and none of that
activity belongs in a deployment curators use for real cases.

`themis-clu` is the account a person impersonates to drive a deployed service by hand
([`../runbooks/hand-driving-a-service.md`](../runbooks/hand-driving-a-service.md)). It reaches the web app through IAP
with a short-lived token that it signs through IAM. The auth service admits it to every Project of the deployment with
both roles, whether or not the ACL lists it ([`access-control.md`](access-control.md) §Programmatic callers). The round
can therefore run in any Project, and the account needs no entry in the ACL. The round reads a run's transcript through
the web app as the same account (§"What is collected"), so it holds no credential for the model provider and none for
the database.

Consequently, a round measures dev as it stood that day. A fix the round motivates ships through the ordinary deploy,
and the next round measures it there.

### A run is created as a curator's would be

The round creates every run with the BFF's `CreateAnalysis` RPC
([`workbench.proto`](../../schema/proto/themis/workbench/rpc/workbench.proto)), the call the create form makes. The BFF
renders the kickoff from the scenario's inputs, writes the Analysis's rows under a session id that it mints, derives the
session token, and stores the kickoff as the Analysis's first message for the agent loop. Storing it enqueues the
wake-up on which the dispatcher starts a worker ([`session-store.md`](session-store.md#waking-a-worker)). Each of those
steps is part of what a curator gets, so each is under test. As a useful side effect, a round's Analyses appear in the
Project's list in the workbench, so anyone can open a run and see what a curator would have seen.

The repository has a second way to create an Analysis, [`tools/pi_analysis.py`](../../tools/pi_analysis.py). That script
writes the Analysis row directly and stores no kickoff, for a harness that drives its own agent loop outside the
platform. Writing the row directly fits that harness because there is no run for the platform to start. For this loop,
doing so would skip the kickoff, the wake-up, and the worker, which are the parts being measured.

### The run half knows nothing about variants

The loop has two halves with a clean line between them. The run half
([`tools/run_review/run/`](../../tools/run_review/run/)) takes a Project and a scenario's inputs — the exact message
`CreateAnalysis` takes — and returns a collected run: the repository, the transcript, the provenance, and how the run
ended. A scenario half can also state the settings that a create request takes beside its inputs, among them a model and
an effort level ([`analysis-scenarios.md`](analysis-scenarios.md) §"Choosing the model and the effort"), and the run
half passes them on as stated. A collected run also holds what the create reply says the deployment applied to it, which
is its data scope, the size of its ClinVar mask, and the model and effort level that it runs at, and a scenario may
refuse that reply. Nothing in the run half mentions a variant, a code, or a curator.

The scenario half ([`tools/run_review/variant_classification/`](../../tools/run_review/variant_classification/)) owns
everything else: where the reference comes from, how the inputs are built from it, how the reference is rendered for the
reader, and the reader's instructions
([`tools/run_review/variant_classification/prompts/`](../../tools/run_review/variant_classification/prompts/)). For
variant classification, the reference is the curation worksheet. A scenario whose reference is a case record rather than
a worksheet can supply its own inputs, reference, and reader's instructions while reusing the run half as it is.

The cost of the seam is that the run half cannot know what a scenario's run is supposed to produce, so it cannot check
that the classification record exists. That check belongs to the scenario half, which reports a run with no record as a
run that produced nothing to compare.

### When a run has ended

A round has to know when to collect a run, and how the run ended. Collecting needs an agent that has finished and a
worker that has pushed the workspace, and the round reads the two from different parts of the Analysis's stored state.

Whether the agent has finished is the state of the agent's turn. The agent's turn is everything that the agent does in
answer to the kickoff, in the coordinator's conversation and in every sub-agent's, and
[`agent-runtime.md`](agent-runtime.md#the-agents-turn) defines when it is going and how it can end. The shortcut is to
watch the coordinator's conversation alone and to collect when it has no run. In a classification run the coordinator
briefs the reviewer and may give its answer while the reviewer reads. The coordinator's conversation then has no run for
minutes, and the reviewer's report starts a new run of the coordinator, which revises the draft. A round that collected
at the first moment without a run would clone a draft that the review had not touched.

The harness does not work the state out itself. The web app computes it, with the rule that also drives the workbench's
working indicator, and states it on the reply for the coordinator's stored conversation, in the read that the harness
also collects with (§"What is collected"). The harness derives nothing from a conversation's runs or inputs, from the
messages that wait for a worker, or from a timer. A second rule in the harness over the same records could come to
differ from the web app's, and a round is meant to measure what a curator gets.

That the turn has ended does not say that the workspace is saved. Once nothing is left to run, the worker pushes what
the agent left unpushed, and it releases the Analysis's writer lease after the push
([`session-store.md`](session-store.md#how-a-worker-exits)). One worker at a time can hold the lease
([`session-store.md`](session-store.md#one-writer-per-analysis)), and the read says which of four states it is in: no
worker has taken it yet, a worker holds it, the worker released it, or it expired because the worker died or stalled.
The harness therefore reads the turn first and the lease second, and it takes the first row that applies
([`state.py`](../../tools/run_review/run/state.py)):

```
the agent's turn                      the lease                 meaning for the run
going                                 not read                  not an end
ended, not started                    not read                  failed before a run existed, with the ending's reason
ended, failed: starts were given up   not read                  failed: starts were given up
ended in any other way:               a worker holds it         not an end: the worker has not released yet
  answered, stopped, or failed        expired, and a worker     not an end: that worker pushes and releases
  with the library's reason             is being started
                                      expired, and starts       failed: starts were given up
                                        were given up
                                      released                  answered: ended, the agent waits for the curator
                                                                stopped: ended by an interrupt
                                                                failed: failed, with the ending's reason and detail
```

A run in which the agent worked is collected once the worker has released the lease. With the release the harness reads
the outcome that the last worker recorded, which says whether its last push failed (§"What is collected").

The rows that read no lease are the ones for which no release can come. No worker is started for such an Analysis before
its next message, and a round sends none. A turn that never started had no agent at work, so it left nothing to save. A
turn that failed because starts were given up while work was left can have left commits on the disk of a worker that
died, and the clone lacks them.

An expired lease under an ended turn belongs to a worker that died between the agent's last step and its release. The
session store counts an expired lease as work and has another worker started
([`session-store.md`](session-store.md#waking-a-worker)). That worker finds nothing to run, pushes and releases, so the
harness waits for it. Where the session store has given up starting workers, no release comes, and waiting would hold
the run until its deadline for nothing. The harness collects such a run at once as failed, with the given-up starts as
the reason, and the run's record keeps the turn's own ending beside that. Take a coordinator that gave its final answer
forty-one minutes after the kickoff, a worker that was killed during its push, and a sheaf outage that fails every start
after it. The turn reads as answered, the lease as expired and the start limit as reached, so the run is collected as
failed although the agent answered. Under an expired lease the clone lacks the commits that the dead worker had not
pushed, whichever of the two rows applies, because they were on that worker's disk. The record of a run that the next
worker released does not say so, since that worker's own push succeeded.

A turn that ended with an answer means the agent is waiting for a human, and in a round no human answers, so the run has
ended. The classification instructions tell the agent to finish the work, list the calls worth a curator's judgement,
and end its turn. A turn that ends early with a question also ends the run because nobody will reply, and the reader
treats it as a finding because the instructions say never to block on a question. A new Analysis is not mistaken for a
finished one. From the moment `CreateAnalysis` returns, the kickoff is stored and waits for a worker, and a message that
waits for a worker keeps the turn going.

A failed model request does not decide the run on its own. It is an entry in the conversation where it happened, and the
agent loop retries it. One in a sub-agent's conversation, such as a reviewer copy whose request failed, leaves the
coordinator free to carry on and finish the run. A run of the coordinator that fails does not decide it either while an
input waits behind it. Take a coordinator whose run on the kickoff ends on a model error while the reviewer's report
waits in its queue. The agent loop goes on with a queued input after a failed run, that run answers, and the turn has
ended as answered. The harness reports the failed requests it finds in the transcript, and the turn's ending says what
the run came to.

When a run fails, the harness records the failure with the reason that the ending carries, and the round goes on with
the other variants. One failed start is not such a failure. The session store has a failed start tried again a few
minutes later, so a start that met a short outage is followed by one that works, and the turn is going in between
because the kickoff still waits. A start that keeps failing is tried a small number of times, and then the session store
gives up ([`session-store.md`](session-store.md#what-happens-when-a-step-fails)). Only a new message would set the count
back, and a round sends none, so the turn has ended as not started and the run has failed. The other failure before a
run exists is a kickoff that the agent loop could not accept, for example because it names a model that the deployed
loop does not know. The loop acknowledges such a kickoff as failed with a reason, and no worker is started for it again
([`session-store.md`](session-store.md#inbound-messages)). That turn has also ended as not started, with the reason
stored with the message.

A value that the harness's build does not know is a sign that its own model of a run is wrong. An ending, a lease state
or a worker's outcome that a newer build of the contract added is such a value. Waiting does not help, because every
later read by the same build meets the same value. The harness therefore fails the run's pass at once, with an error
that gives the value and the Analysis. It does not interrupt the run and records no end for it, so a pass of a newer
build takes the run up where it stands, and the round goes on with the other variants. The harness treats two replies
that contradict themselves in the same way. One states no turn, although the kickoff is stored before the first read is
answered. The other states a turn that ended after the agent worked, with a lease that no worker was ever granted. A
test binds the contract to the harness here: it goes through every state of the turn that the contract has and fails for
one that the harness has no reading of.

A state that can pass is waited on instead. One is a released lease whose last recorded outcome is a failed start. A
message arrived after the release, the session store is starting a worker for it, and a start that failed has replaced
what the release recorded of its push. The next worker that takes the lease clears that outcome. The other is a stored
record or document that the harness cannot read. For these the harness stops deciding, reports the state, and leaves the
run uncollected. The deadline below still applies to such a run, because walking away would leave it going with nobody
to stop it.

### A run still going at the deadline is interrupted

Every run has a deadline, set per round well above the longest ordinary run and recorded with the round. Nothing in the
platform ends a run that keeps working. An execution of the sandbox job that reaches its task timeout, or dies, is
followed by another that continues the run from its last stored step
([`agent-harness.md`](agent-harness.md#what-a-crash-does-to-a-run)), so an agent that goes round in circles would go on
for as long as nobody stopped it.

One answer is to record the timeout and leave the run alone, on the grounds that an interrupted run has nothing to read.
That premise does not hold. The agent commits and pushes as it works, and before the worker releases the Analysis it
pushes any commit the agent left unpushed. An interrupted run's repository holds everything it committed.

At the deadline, the round therefore interrupts the run through the BFF's `Interrupt` RPC, just as a curator's stop
button does. An interrupt stops whatever work of the agent's turn is left. It aborts the coordinator's run and the run
of every sub-agent, it ends a report that is on its way, and the agent's turn ends as stopped. A sub-agent's report that
the interrupt left in the coordinator's queue waits for the next message, which a round does not send, and it keeps no
turn going. The stored state shows that the agent was stopped and cannot show who asked, so the harness records each
interrupt of its own and then collects the run as for any other end. It records an interrupt only where the BFF's reply
says that one was stored. The BFF stores none where no work of the turn is left, for example for a run whose turn ended
between the harness's last read and its call ([`conversation-view.md`](conversation-view.md#interrupt)). An interrupt
that is stored and reaches the agent loop after the turn has ended changes nothing either. In both cases a run that
ended by itself is collected as it ended, and its turn does not read as stopped.

The reply to an interrupt can be lost after the BFF has stored it. A harness that then sent a second interrupt would be
told that nothing was stored, because the first still waits, and the run would be collected as one that the round did
not interrupt. So the harness gives each interrupt a request id and writes it to `run.json` before it sends it. A call
without an answer leaves the entry there, and the next poll or the next pass sends the same interrupt again under the
same id. The BFF answers the repeat that one is stored, whether the first still waits for a worker or a worker has taken
it, because it asks the session store for the message under that id before it looks for something to stop. A run that
has ended with such an entry open has the interrupt sent again before it is collected, so its record has the interrupt
that stopped it.

If the run has not ended within a grace period after an interrupt, the harness sends the interrupt again a bounded
number of times, after which it reports the run and leaves it uncollected. Interrupting stops the spending, frees the
worker, and makes the repository final before the round reads it, whereas a run left going could push afterwards. The
cost is that the reader receives a run cut off partway whose document may be half written. The reader reads it as a
partial run, and the timeout is a finding in itself.

### What is collected

The round clones a run in which the agent worked once it reads both that the agent's turn has ended and that the worker
has released the Analysis (§"When a run has ended"). The worker pushes what the agent left unpushed before it releases
the lease ([`sandbox-worker.md`](sandbox-worker.md#the-end-of-an-execution)), so the release normally says that the last
commits are published. Where the worker's last push failed, the worker releases the lease all the same and records the
failed push with the release. The harness reads that record with the run's state and reports it with the run, so a
reader knows that the clone lacks the commits which the agent had not pushed, and does not take a file that the
transcript mentions and the clone lacks for a fault of the agent.

The harness clones the whole repository with [`tools/clone_analysis.py`](../../tools/clone_analysis.py), which derives
the session token and serves the clone through the sheaf service. The clone holds every revision of the document and of
the record, each as a commit, along with the reflog that times each publish. A reader can therefore see how the
classification changed over the run, including what the reviewer's findings changed.

The harness reads the transcript through the web app: the entries of the coordinator's conversation and of each
sub-agent's, as they are stored, with each conversation's stored settings, live state and submission records, the state
of the Analysis's session, and the state of the agent's turn. This is a read of its own on the workbench's service,
`ReadStoredConversation`, under the same check of Project membership as every other. The workbench's `Poll` does not
serve, because it returns lines projected for display. The stored entries carry what that projection drops: how each
model response ended, the error text of a failed request, each request's timing and token usage, the model that
answered, the system prompt the model was given and each change to it, the summary a compaction wrote, and the model's
thinking as the provider returned it.

The clone has to be of the end that the harness read. The harness reads the end from the reply for the coordinator's
conversation, then reads where each sub-agent's conversation stops, and clones after that. A run can have gone on in
between, for example because someone opened it in the workbench and sent a message. A clone taken then could lack what
the later run pushed. After the clone, the harness therefore reads every conversation whole and keeps the collection
only if each conversation stops at the entry where it stopped when the end was read, and the state is still the one read
then. Otherwise it removes the clone and watches the run again.

A collected run is a directory of raw artifacts beside the round's record of the run
([`runner.py`](../../tools/run_review/run/runner.py) has the fields):

```
<variant>/run/
    run.json                 what the round did and saw: the inputs, what the create reply applied, each interrupt
                             of its own that was stored, how the run ended, the state of the agent's turn at that
                             end, the failed model requests, the provenance
    conversations.json       for each conversation its settings, live state and submission records, and the
                             state of the session
    conversations/
        coordinator.jsonl    the coordinator's entries, one stored record per line
        <thread id>.jsonl    the entries of one sub-agent
    repository/              the clone
```

The read returns each record and each document value as JSON text in the form of the agent loop's library, and the
workbench's contract defines none of that text's fields. The harness keeps every record whole and reads only a few
fields of it, such as how a model response ended and a conversation's model. It reads them as the library version in the
job's image writes them, so an upgrade of the library can change what it finds
([`agent-harness.md`](agent-harness.md#upgrading-the-library)). A record in a form that the harness does not know stops
the reading with an error that says which record it is.

The read goes through the web app, although the session store admits the operator account on every rpc, as each service
does. Some of what a run recorded is in documents, such as a conversation's settings, and a document is stored as a base
value and a series of deltas. Turning those into a value takes the TypeScript package that the web tier shares with the
agent loop ([`session-store.md`](session-store.md#the-storage-package)). A Python reader of the tables would be a second
implementation of those rules, kept in step with the library by hand. The cost is one rpc on the workbench's service
that no page calls.

The provenance of a run is what the agent was made of when it ran. The agent's definition is not stored at the model
provider and has no version number: the system text, the tool declarations and the skills are files in the job's image
([`agent-runtime.md`](agent-runtime.md) §"A run reads the definition of the image it runs in"). The agent loop keeps a
provenance document in the Analysis's session ([`provenance.ts`](../../packages/session-storage/src/provenance.ts)).
When it opens the session, it appends the build of its image to that document, unless the last build listed there is the
same one. A build is the commit that the image was built from, the version of the agent loop's library, and a digest of
each skill's directory, with the time from which it applied. The web app returns the builds with the session's state,
and the harness stores them with the run, so a finding can be traced to the instructions the run read. A run that one
deploy served has one build. A run that began before a deploy and went on after it has two, and an entry was written
under the last build whose time is not after the entry's. The commit of a build also fixes the build of the worker and
of the classification library in the guest, since both ship in that image. It does not say which build of the evidence
services the run called.

The model and the effort level are part of the provenance because the image does not fix them. They are chosen per
Analysis and set on the coordinator's conversation when it is created, and a sub-agent's conversation starts as a copy
of those settings ([`agent-runtime.md`](agent-runtime.md) §"The model and effort of an Analysis"). The harness reads
both from the conversation's stored settings. After collection it checks that the stored model is the model that the
create reply stated, so a run whose conversation and Analysis disagree is reported.

The stored model is the model the run asked for, which is not always the model that answered. Requests allow the
provider to answer with a fallback model when a safety classifier of the requested model declines the request, and the
entry of such a response states the model that answered ([`agent-runtime.md`](agent-runtime.md) §"The model that
answered"). A scenario that compares models has to know which model a run rode. The case analysis scenario
([`tools/run_review/case_analysis/`](../../tools/run_review/case_analysis/)) therefore reads every model response in the
transcript, in the coordinator's conversation and in each sub-agent's. It does not read a run in which a fallback model
answered a single response, whether or not the scenario stated a model, because such a run did not ride one model
throughout. It also does not read a run in which a request asked for another model than the one the scenario stated, or
than the create reply stated where the scenario stated none.

That check needs the deployment's list of models to hold exact model ids. The provider also accepts an alias, a name
that stands for whichever exact model is current, and its response then states the exact id. The library records the
model of a response as the answering model whenever it differs from the name that the request used. With an alias on the
list, every response of a run would therefore read as a fallback answer, and the check would refuse every run.

A round whose runs came from different builds, because a deploy landed mid-round, is not one round, and the coordinating
session reruns the stragglers and does not decide across both. The round's status compares the builds of its runs,
skills' digests and library version included, and it reports a run that itself has more than one build. It compares the
model and the effort level that each coordinator's conversation asks for separately from the builds. A classification
round states neither, so each of its runs has the deployment's default model at its default level, and a difference
there means that the default changed between two runs. The builds are compared on their own because a run that failed
before the agent loop created a conversation has a build and no settings. A rerun moves the straggler's old run aside
and creates a new one, since resuming the old run would only collect the same build again. The kickoff text needs no
separate record because it is the first entry of the coordinator's conversation.

Collection keeps the raw artifacts and renders nothing. Rendering is a separate step so that a fix to the rendering
never needs the runs again.

### A variant enters a round with its first complete submission

The obvious rule waits for every curator assigned to a variant, the state the curation surface calls complete. Waiting
keeps each variant's reference whole: every curator's answer is there, so a split between them always shows. However, it
also lets one curator who has not got to a variant hold it out of every round, no matter how many colleagues have
answered it. A single curator's worksheet is a usable reference on its own because the reader compares a run with each
curator separately anyway. Measuring how far two curators spread is the curation surface's job, and this loop does not
need both answers to do its own work.

A variant therefore enters a round when at least one assigned curator has submitted a complete worksheet. The reference
is the latest submission of each curator who has submitted, frozen when the round is prepared. A curator who has not
submitted is absent from that round's reference, and the round records who is outstanding so the reader knows the
reference is partial. In the trace above, C submitting on 2026-08-25, after the round was prepared, changes nothing in
that round; C's answer joins the reference in the next round that variant enters. The cost is that a variant with one
submission has no second curator to show a disagreement, so a call on which the curators would have split reads as a
run's divergence from one curator. The reader weighs that call by the openness that curator recorded, as it does for any
other call.

A submitted worksheet need not be finished. The curation surface accepts a submission that answers anything at all, so a
curator can submit without choosing a consequence class or a class, leaving the reader nothing to compare the run's
routing or class with. The round holds such a submission out of the reference just as it holds out an unsubmitted
worksheet, while keeping the other curators' submissions in. It records the curator as left out, with what they left
unset, so the reader knows why the reference is partial. A variant whose every submission is incomplete waits, like one
nobody has submitted, until a complete submission arrives. Failing the variant instead would let one unfinished
worksheet hold out its colleagues' answers.

The reference takes each curator's latest submission. A curator may submit again after a discussion with a colleague, so
that later answer is no longer blind. Blindness is what the curation surface's concordance measurement requires, whereas
a run in this loop should be read against what the curator now stands behind. The cost is that a resubmission after
discussion can bring two curators closer and hide a disagreement the loop would otherwise report about the reference, so
the rendered reference says how many submissions each curator made and when.

Code fails a variant loudly and names the reason when its reference cannot be used. A stored row may fail to decode, may
hold a different section from the one its row id names, or may carry a field the schema no longer declares (such as a
routing row written before the routing's entity fields were retired). A registration may name its disease by a MONDO
term with no label, which the kickoff could not state as an entity. One curator's own two submissions may tie for the
latest, leaving no single latest submission. And the clinical context the round composes (next section) may be longer
than the create request allows, so that `CreateAnalysis` would refuse the kickoff; the round never truncates it.
Everything else a submission may leave blank (such as a nearest alternative or a confidence note) is the curator's
answer, and the reader weighs it.

### What the kickoff carries

The kickoff carries what the create form carries: the transcript and the coding change from the registration, and the
clinical context in prose. The round composes the clinical context from the registration alone. It opens with the
registered entity (the disease by its label and MONDO term and the mode of inheritance), stated as the entity to
classify against. The registration's clinical context follows: the referral's clinical facts, which the manager wrote
when registering the variant and every curator was shown read-only ([`curation-surface.md`](curation-surface.md)
§"Variant registration fixes the disease entity and clinical context"). For the trace above:

```
Entity to classify against: disease X (MONDO:9999900), autosomal dominant.

Proband 1: an adult with the disease's typical presentation; a multi-gene panel for the disease, no other variant of
interest found.
```

The kickoff states the entity because it is part of the question. SVCv4 classifies a variant against an entity, mode
included, and the registration says which entity the curators classified against. Take a gene curated for one disease
under both dominant and recessive inheritance. The same variant against each of the two entities is a separate question
with its own answer, and under the recessive entity every affected proband is scored from the biallelic table. A run
given only the variant would have to choose the question itself, and one that chose the recessive entity where the
curators answered the dominant one would differ from them in every clinical workflow, so its review would say nothing
about assessment. Whether the run then classified against the stated entity is still read (§"Reading a run"), because
the classification instructions tell the agent to classify the entity a clinical context states, and a run that drifts
to another one has not followed them.

Nothing from any submission reaches the kickoff. A submission is the answer the run is read against, including anything
a curator writes about the case: such a note can carry the referral alongside a value the curator worked out or looked
up, and nothing in the note marks which is which. The registration's clinical context is written from the referral
alone, so the run and every curator receive the same facts, and a difference between them in a case code is a difference
in reasoning about those facts. A variant registered with no patient behind it, as some of the pilot's practice variants
are, says so in its clinical context, so the run is told there is no proband rather than left to read meaning into
silence.

Everything a worksheet holds is withheld from the run: the gene, the consequence class, the codes, the evidence, and the
class. When the reference relies on a fact the run never received, the finding is that the agent had no route to the
fact. The response is to build the route, because putting the fact in the prompt would teach to the test. Knowing the
entity still leaves the run a judgement to make around it. The gene-disease service returns every curated record of the
gene, on every disease term, under every mode and from every source, each with its source's own mode term and each
assertion's own classification and date
([`evidence-interfaces.md`](evidence-interfaces.md#goal-is-the-gene-disease-relationship-valid-and-by-what-mechanism)).
The run has to judge which assertion bears on the given entity, and the level the library looks up from that assertion's
classification gates the class. The classification record states the curation it relied on and its reason, and both are
part of what the reader judges.

### The date a run may see up to

A run that classifies with evidence published after the curator submitted has not out-reasoned the curator. The curated
variants were classified over months while the literature and databases kept growing, so left alone the comparison
drifts. Nothing in the platform holds a run to a date. A session carries none, and the one restriction of evidence that
a session can carry, the ClinVar mask, hides ClinVar's records by where they lie in the genome and knows nothing of time
([`sandbox-rpc-exposure.md`](sandbox-rpc-exposure.md) §"The ClinVar mask"). The date is the reader's bookkeeping.

The round chooses, per variant, the date of the latest submission among the curators in the reference. Take A submitting
on 2026-08-20 and B on 2026-08-22. Pinning the earlier date keeps every curator ahead of the run, but a paper published
on 2026-08-21 that B used would then be invisible to the run. The reader would report that the agent had no route to it,
and the loop would set out to build a route to something the platform already serves. Pinning the later date lets the
run see that paper, which A could not have seen. That case is visible, though: the reader sees the paper's date beside
A's submission date. Because one choice produces false findings that cost work and the other produces visible
differences that cost a sentence in a review, the round pins the later date.

The round records the date with the run, and the reader does the accounting by hand. Cited evidence dated after a
curator's submission is evidence that curator could not have seen, and the reader marks it as such and grades it on
neither side. That accounting has a limit: newer evidence that steered the run without being cited leaves no mark the
reader can find.

Because the date comes from the curators' submissions, the round records it for the reader and sends it nowhere: a run
is given the registration and nothing from a submission (§"What the kickoff carries").

### Code renders, and the reader compares

A model reads every run, so code does only what a model is bad at. Both the run's record and the curators' answers are
stored protobuf messages that a model cannot read directly. Code decodes both and writes them out as YAML through
protobuf's canonical JSON mapping, so every field the message sets appears under its proto name, an enum as its member's
name, and a timestamp as an RFC 3339 instant. Because that mapping silently drops any field the schema does not name,
code checks for unknown fields or enum values first and stops the rendering if it finds one. That check covers every
field of the record
([`svcv4_classification.proto`](../../schema/proto/themis/widgets/models/svcv4_classification.proto)) and of each
submission ([`curation.proto`](../../schema/proto/themis/curation/models/curation.proto)). Code renders the registration
too: the entity (with its mode written as the same `ModeOfInheritance` member name the record uses) and which curators
are in the reference, which were left out, and which are outstanding, so the reader sees what both sides were given.
Code also fails loudly on a reference it cannot use, as above, while leaving all comparison to the reader.

The obvious alternative is a code-level diff. Since the two sides share their vocabularies and the per-observation cell
ids, code could join them and list every cell where the run and a curator differ. That diff would be cheap and
repeatable, but it breaks on the judgements the loop exists to make. In the trace above, a diff marks the run's
`CLN_AFF` as different from A's. Whether that matters depends on A having marked the call `leaning`, on B agreeing with
the run, and on which case facts the run was given, and none of that is a property of the two cells. A diff would also
mark a run that reached A's cell by a route A would reject as a match. Furthermore, a path code (one of the variant-type
codes scored on a path through a decision tree) has no cell id at all; the record carries the agent's own statement of
the cell it read ([`svcv4-classification-widget.md`](svcv4-classification-widget.md) §"The library's vocabulary").
Finally, a run classified against another entity makes every cell comparison beneath it meaningless. The reader would
have to read every cell anyway, and a diff placed in front of it is a conclusion it would be tempted to grade instead of
the reasoning.

### Reading a run

Each run is read by one Claude Code subagent with fresh context. It receives the reader's instructions, the collected
run (the transcript, the repository, and the rendered record), the rendered registration, each curator's rendered
submission in the reference, and what the round recorded: how the run ended, whether the round interrupted it, and the
date with the fact that no service applied it. It receives nothing else: no other variant's review, and no impression
from the coordinating session. It treats the run's own account of what it did as a pointer to where to look, and the
transcript as the evidence.

The reader compares the run with each curator separately, workflow by workflow. It first lists every difference it
finds, with what each side's call rested on. Only then does it explain each difference using the explanations below, or
state that none of them applies. An explanation is a tag on a difference and never removes one from the review, so a
difference that no explanation fits stays visible. The explanations were written before any round had run, so they are a
starting set: the coordinating session adds, drops, or rewrites them from what rounds show, as it does with any other
prompt.

- Routing is compared first, as routing. The run was told the entity, so the first question is whether it classified
  against that disease under that mode. A run that classified against another entity has diverged from its instructions,
  which is a finding, and its cells are not graded against the curators' because they answer a different question. A run
  whose consequence class differs from a curator's has taken a different path, and the cells that class selects are not
  graded against that curator's.
- The curation the run took its validity level from is read as a judgement, against the reason the run gave for it and
  the records the service returned. The classification record states the curation's source, disease term, mode term and
  classification beside that reason. A curation under another mode term or on another disease term is not a finding by
  its kind: ClinGen's one X-linked mode covers both X-linked kinds, and a source can curate a broader term than the
  entity's. The finding is a choice that the run's reason does not support. A level the run stated itself is read the
  same way, against the reason it gave.
- A difference inside the openness the curator recorded is not a defect. A call marked `leaning` or `open` admits its
  neighbouring cells, whereas a `settled` call admits only its own cell.
- Where the curators disagree with each other on a cell, the consequence class, or the class, the reader records a
  finding about the reference and grades the run against neither. A curator who has not submitted or was left out is
  absent, and a reference of one curator shows no such disagreement.
- Evidence dated after a curator's submission is a difference in what each side could see, and it is graded on neither
  side.
- A fact the reference used and the run never had is a missing route, stated with the route that should exist.

The in-run reviewer is part of the system under review, and the reader is outside it. The transcript holds the brief the
coordinator gave the reviewer, which opens the reviewer's conversation, and the report it returned, and the document
records which findings the coordinator overruled. The reader can therefore say what the reviewer caught, what it missed,
and whether the coordinator was right to overrule it. Those observations bear directly on the bet that a fresh-context
reviewer beats self-review ([`../PRODUCT.md`](../PRODUCT.md) §11).

A review is prose. It opens with one line saying whether the run reached a sound classification, which needs sound
reasoning as well as a matching answer, or could not be checked at all. Every finding follows. The instructions forbid
ranking findings, because a reader that has seen one variant cannot know how many others a finding touches.

### Deciding what to fix

The loop finds and explains failures, while the decision about what to fix stays with the operator in conversation with
the coordinating session. Once the readers are done, the session summarises the round for the operator with pointers
into the reviews. It says which differences look like defects in the agent or its services, which are about the
reference (curators who disagree, a worksheet's own data, or how a registration was written), and which turn on a
reading of the framework where the instructions and the curators' practice part. The operator settles the last kind,
because changing the agent to match the curators there would teach it specific answers instead of the framework. The
operator and coordinating session then decide in conversation what to fix and what to leave.

A loop over a fixed set of variants drifts towards fitting them: the cheapest change that makes a finding go away is
usually narrower than the principle behind it, and on the variants that motivated it a special case reads as well as a
principle. Before writing an instruction change that might be shaped that way, the coordinating session can have it
checked for generality. A subagent that has seen none of the variants, nor the material they were curated from, reads
the proposed change against the framework's text and asks which codes and cells it governs, where it would be wrong, and
whether it can be stated without naming a variant.

The operator and coordinating session also try a fix on dev before merging it. They state what will count as fixed
before the re-run, the operator deploys the fix's branch to dev, and the coordinating session runs and reads the
variants that showed the finding again. One run per variant makes that a coarse test: it shows a fix that leaves the
finding in place or breaks something new, without measuring a rate, which suits a loop whose work for now is finding
what is broken. Deploying an unmerged branch is acceptable because dev is the only deployment the loop touches.

### Round output stays untracked

Every tracked file is mirrored to a public repository. Because the reviews, transcripts, and rendered worksheets quote
curators' rationales, which must not appear in the public mirror, a round's output stays in a gitignored directory on
the operator's machine. The fixes are tracked, and they name prompts, services, and framework clauses without ever
naming a curator, a variant, or anything a curator wrote. Excluding the variant is necessary too. The agent has no web
search to find such a page with, but a public record pairing a variant with a known defect can still reach a later run
through the training data of the model behind it.

## Alternatives considered

- A procedure for deciding what to fix: rank findings by how many of the round's variants each touches, draw one line
  per round between the fixed and the declined, keep a tracked record of every declined finding, and hold a random share
  of variants out to test each fix against. Rounds would be comparable, and a round whose findings were all fixed or
  declined would mark a stopping point. It lost because the loop is a convenience layer for a conversation between the
  operator and the coordinating session. In a round of a few variants the counts barely separate one finding from
  another, and a codified line would take a decision that belongs to the operator.
- Run each variant several times per deployed commit. Each finding would then have a rate, and a consistent failure
  would stand apart from a one-off. It lost because the loop's work for now is finding what is broken, which shows in a
  single run, and rounds repeat, so a real failure keeps coming back. Several runs of one variant would also have the
  reader compare runs with each other as well as with the curators.
- Reuse a run in a later round when its provenance still matches. A round would pay only for the variants whose
  provenance changed, and an earlier run could be read again once more curators had submitted. It lost because a run is
  one draw from a non-deterministic agent: reused as the commit's answer, it would hide the variation a fresh run shows.
- Render the record and the rows in protobuf's text format. It is as standard as the JSON mapping and needs as little
  code. It lost on timestamps, which the text format writes as epoch seconds, while the reader compares evidence dates
  with curators' submission dates throughout a review.
- Score each run's class against the curators' classes. A single number per round would make progress easy to chart. It
  lost because an exact class match is not meaningful inside the curators' own disagreement, and because a run that
  reaches the right class from wrong facts is the failure the loop most needs to see.
- Collect through the BFF's workspace relay instead of a derived token. The BFF already relays the repository's ref
  document and serves its packs to the curator's browser, checking only Project membership. A harness using it would
  need no grant that can act as any session, which would remove one of the reasons the loop is bound to dev. It lost
  because rebuilding a repository from those packs is a second implementation of what
  [`tools/clone_analysis.py`](../../tools/clone_analysis.py) and the sheaf service already do, and the loop is bound to
  dev by its reference in any case. If the loop ever has to run elsewhere, this is the route to take.
- Take a run's end from the BFF's `Poll`, whose reply says whether the agent's turn is going. The harness would then
  need nothing beyond the curator's own contract to know when the agent has finished. It lost because that reply does
  not say how the turn ended, and it does not say whether the worker has released the Analysis (§"When a run has
  ended"). Adding those would put fields in the curator's contract that only the harness reads, and a field the
  curator's contract carries for a harness's sake is a field the contract has to keep.
- Read a run's transcript from the session store directly, as the operator account with the Analysis's session token.
  The round already derives that token to clone the repository, and the read would need no rpc on the workbench's
  service. It lost because reading a stored document means replaying the library's deltas, and that code exists once, in
  TypeScript, in the web tier (§"What is collected").
- State the entity in fields of its own on the create request: a MONDO term and a mode beside the transcript and the
  coding change. The run would read its entity from typed values rather than from prose, and the request's validation
  could check them. It lost for the reason the `Poll` field lost: the create request is the curator's contract, and the
  harness alone would need the fields. The classification instructions already take the entity from the clinical context
  wherever it is stated, which is also where a curator who knows the entity writes it.
