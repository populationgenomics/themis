# Design: data retention and erasure

**Related:** [`access-control.md`](access-control.md) (Projects, the datasets behind them, and how the agent reads a
dataset); [`sheaf.md`](sheaf.md) (how an Analysis's repository is stored); [`session-store.md`](session-store.md) (how
an Analysis's transcript is stored, and who may read it); [`agent-harness.md`](agent-harness.md) (what a model request
carries to Anthropic); [`workbench-workspace.md`](workbench-workspace.md) (the copy of a repository each browser keeps);
[`curation-surface.md`](curation-surface.md) (the lab's curation records); [`security.md`](security.md) (the log of
calls to upstream evidence services); [`infrastructure.md`](infrastructure.md) (the environments, their logs and their
backups).

## Overview

Every environment stores content about the cases its curators work on. Prod is built to hold consented research data
from CaRDinal, and a participant can withdraw consent. So this doc decides how long Themis keeps what it stores, and
what Themis does when a withdrawal reaches its operators.

An Analysis is the record of a piece of curation work. Curators come back to earlier Analyses as references when a later
case raises the same variant or the same question, so Themis keeps every Analysis indefinitely: its database rows, the
repository that holds its working document, and the transcript of its conversations. Nothing expires by age, and an
Analysis outlives the dataset it was opened on. Data leaves only through erasure, or when a whole environment is
deleted.

Erasure starts from a fact about what Themis stores: nothing in it links an Analysis to a participant. The structured
keys are the Project, which stands for a whole dataset, and the Analysis id. A participant appears only in free text,
such as the clinical context a curator typed, the agent's working document, or the output of a command in the
transcript. So an operator finds the affected Analyses by searching that text, and erases each of them whole. An erased
Analysis is removed from every store Themis controls, and all of those stores are in Australia.

Some copies sit outside what an erasure can touch, and the doc names each with how long it lasts. Database backups age
out within 30 days. Logs, which cannot be deleted entry by entry, are kept for 400 days, and they include the database
audit log, which records each statement with its values and therefore holds a copy of every transcript. Curation
submissions are the lab's record of a variant's assessment and are kept. Browser copies stay on the curator's machine.

One thing leaves Australia. The agent's model runs at Anthropic, and every model request carries the conversation so far
to it, where it is processed in the US or in Anthropic's global pool. What Anthropic keeps of a request depends on a
zero-data-retention arrangement, which is a goal of this design and is not yet in place. Anthropic offers two such
arrangements, and which of them the deployment's models come under is one of two questions that are with Anthropic. The
design sends only what an arrangement covers. Prod carries no CaRDinal data until CPG's data governance confirms that
the consent and ethics approval allow inference outside Australia under the retention that applies at the time.

## Background

### What counts as case content

Themis reads public evidence (literature, population frequencies, gene–disease curations) and case content. Case content
is anything about the case under study: the variant, the phenotype, the family structure, and in prod the sample files
the agent reads from the site's dataset
([`access-control.md`](access-control.md#the-agent-reads-its-projects-dataset-as-files)). It enters Themis in three
ways. A curator types it into a new Analysis as clinical context, or into a curation worksheet. The agent reads it from
the dataset. And the agent writes about it, in its working document, its scripts and its replies.

Once content is in an Analysis it spreads. The clinical context a curator types becomes part of the Analysis's opening
instruction, so it sits in the Analysis's database row and in its transcript. The agent quotes it in the working
document. A lookup the agent makes against an upstream evidence service names the variant in the request URL, which the
evidence service logs. And each request to the model carries the conversation so far, the clinical context included.

### What an Analysis is made of

An Analysis is a curator's working session on one question, bound to one Project
([`../../GLOSSARY.md`](../../GLOSSARY.md)). Three stores hold it, all in Australia:

- a row in Cloud SQL with its inputs (the variant, the clinical context or a free-form prompt), its Project, its creator
  and the id of its session;
- a sheaf repository in GCS, which holds the working document, the agent's scripts and intermediate files, and every
  earlier revision of each, because the repository's history is append-only ([`sheaf.md`](sheaf.md));
- a transcript, which is rows in the same Cloud SQL instance, in tables that only the session store service reads and
  writes ([`session-store.md`](session-store.md#session-storage)). It holds the opening instruction, every message a
  curator sent, every tool call with its input and result, and everything the model wrote, for the coordinating agent's
  conversation and for each sub-agent's. The conversation a curator sees is read from it
  ([`conversation-view.md`](conversation-view.md)).

The Project is the only link to a dataset, and nothing links an Analysis to a participant. One Analysis can concern
several people: a trio has three, and a free-form question may concern a whole cohort.

### What a model request carries

The agent loop runs in Themis's own sandbox job, in a process called the harness, and only the model itself runs at
Anthropic ([`agent-harness.md`](agent-harness.md)). For each step of a conversation, the harness sends one request to
Anthropic's Messages API and receives the model's reply. The request carries the whole conversation so far: the opening
instruction, every earlier reply, and every tool result that is still in the model's context. A run of 60 steps
therefore sends the clinical context 60 times, and sends what an early command printed from a family's files with every
request after it.

So over a run Anthropic receives everything the transcript holds, most of it many times. What Anthropic does not hold is
a session: no conversation is stored there for a later request to continue, and nothing at Anthropic is keyed by an
Analysis. What it keeps of each request is the subject of
[Zero data retention at Anthropic](#zero-data-retention-at-anthropic).

## Design

### What is stored where

The table lists every store that can hold case content, in every environment. "Erasure" says whether an operator erasing
an Analysis removes that store's copy.

| Store                                                        | What it holds                                                                                                                                                              | Where                        | Kept                                                                                                                                                                                                                          | Erasure                   |
| :----------------------------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | :--------------------------- | :---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | :------------------------ |
| Analysis rows ([Cloud SQL](../../infra/themis_infra/sql.py)) | Inputs, including clinical context or a prompt; Project; creator                                                                                                           | `australia-southeast1`       | Indefinitely                                                                                                                                                                                                                  | Removes them              |
| Sheaf repository ([GCS](../../infra/themis_infra/sheaf.py))  | Working document, scripts, intermediate files, every revision                                                                                                              | `australia-southeast1`       | Indefinitely                                                                                                                                                                                                                  | Removes it, every version |
| Transcript ([Cloud SQL](../../infra/themis_infra/sql.py))    | Opening instruction, a curator's messages, every tool call and result, model output, for every conversation                                                                | `australia-southeast1`       | Until its Analysis is erased                                                                                                                                                                                                  | Removes it                |
| Model requests at Anthropic                                  | The conversation so far, sent again with each request                                                                                                                      | Anthropic, outside Australia | Under a zero-data-retention arrangement: the results of the safety classifiers, and flagged content for up to two years with its scores for up to seven. Without one: also each request's input and output, for up to 30 days | Not reached               |
| Database backups                                             | Copies of every row, the transcript's rows among them                                                                                                                      | `australia-southeast2`       | 30 daily backups, and 7 days of point-in-time recovery                                                                                                                                                                        | Ages out within 30 days   |
| Curation rows ([`curation-surface.md`](curation-surface.md)) | Variant, clinical context, rationales                                                                                                                                      | `australia-southeast1`       | Indefinitely                                                                                                                                                                                                                  | Out of scope              |
| Logs                                                         | Upstream request URLs naming the variant; the sandbox's labels for its commands; each SQL statement with its values, which includes every transcript row as it was written | `australia-southeast1`       | 400 days                                                                                                                                                                                                                      | Ages out after 400 days   |
| A curator's browser                                          | A full copy of each Analysis they opened                                                                                                                                   | The curator's machine        | Until evicted for space or cleared                                                                                                                                                                                            | Not reached               |

Cloud Trace spans and request logs carry ids but no case content, so they are not listed: the sandbox job's spans record
a tool's name and outcome, never its input or result.

### Analyses are kept indefinitely

The obvious retention rule for personal research data is a fixed period: delete what has not been touched for a year, or
delete an Analysis when its dataset stops being served. Either rule bounds how much case content Themis holds, and
either can be enforced by a scheduled job with no operator in the loop.

Both rules destroy something Themis exists to keep. An Analysis is the record of how a variant was assessed: the
evidence the agent found, the reasoning in the working document, the curator's edits. When a later case brings up the
same variant, that record is what a curator reads first. A rule that deletes an Analysis because a year has passed, or
because the site has stopped serving its dataset, deletes the record at the point it becomes useful for the next case.

So every Analysis is kept until it is erased, in every store that holds it. That includes the transcript, which has no
time limit of its own: it is kept for as long as its Analysis is. The transcript is the part of the record that shows
how the agent reached what the working document says, and it is what the agent continues from when a curator sends a
further message to an old Analysis.

The cost is that the volume of case content in Themis only grows, and an erasure request is the only event that reduces
it. The transcript is the most detailed of the three stores, because it holds whatever the agent's commands printed from
a family's files. Storage cost grows with it, slowly: a transcript is mostly text, and GCS moves a repository's objects
that nobody reads to colder storage classes on its own ([`sheaf.md`](sheaf.md#compaction-and-append-only-storage)).

### Erasure works on whole Analyses

The site reports a withdrawal to Themis's operators, with the participant's sample and family identifiers as Metamist
records them. An operator then finds every Analysis that holds that participant's content and erases each one whole.

Finding them is a text search, because the participant appears only in text. The obvious search covers what a curator
sees and edits: the Analyses' inputs and their working documents. The inputs hold what the creator stated: a clinical
context, a prompt, or for an Analysis of one family the registry's id of that family and, where the creator stated it,
the family's external id, which is the name that the submitting clinic or laboratory gave the family.

That search misses content which reached only a transcript. Take an Analysis whose inputs state no family, such as a
free-form one. Its agent read a family's files, printed a few rows of a variant table, and quoted nothing from them into
the working document. The Analysis's inputs and its document never name the participant. The transcript does, in the
result of the command that printed the rows. So the search covers the transcripts as well. They are rows of text in the
same database as the inputs, and the working documents are searched in their repositories.

Erasing one Analysis removes it from all three of its stores: its rows in Cloud SQL, every object and every version
under its repository's key prefix in GCS, and its transcript. The repository has no tool that does this. An operator
erases by hand, and in the database that takes two statements, run with the rights of the role that owns the tables,
because no service's login may delete an Analysis's row. The first deletes the row that the Analysis's session token
resolves through, which refers to the Analysis's row and would otherwise hold it in place. The second deletes the
Analysis's row. The transcript needs no statement of its own: its tables hang from the Analysis's row, each through a
reference that deletes its rows with the row it refers to ([`session-store.md`](session-store.md#session-storage)), so
an erasure cannot delete the row and leave the transcript behind. Repositories share no objects
([`sheaf.md`](sheaf.md#non-goals)), so deleting one leaves nothing behind that another Analysis needs.

Take a withdrawal for the proband of family F17. The search finds two Analyses. One is a single-variant classification
whose clinical context reads "F17 proband, early-onset cardiomyopathy". The other is a trio Analysis covering the
proband and both parents. The operator erases both. For the first, that removes exactly the withdrawn content. For the
second, it also removes the parents' content. The proband's content sits in every earlier revision of the trio's working
document. It also runs through the transcript, where later replies build on the tool results that named the proband, so
there is no way to take one person out of an Analysis and keep the rest. The trio Analysis is gone, and a curator who
still needs it for the parents opens a new one.

The cost of erasing whole Analyses is that erasing one participant also erases the content of anyone who shared an
Analysis with them. A search can also miss an Analysis whose text names the participant only indirectly, and it does not
read what an image in a tool result shows, so a person checks the result of a search before anything is deleted.

#### A run that is under way when its Analysis is erased

An operator can erase an Analysis while a worker serves it. The first statement is what stops that worker. Every call
that the worker and its harness make to a Themis service carries the session token, and each service resolves the token
on every call. Once the token's row is gone, the session store refuses the harness's next commit, the worker's next
renewal of its lease and its release, and the `Sheaf` service refuses every push.

Take a run in the middle of a model request. The harness commits what it has streamed about once a second. The first
commit after the statement is refused, the harness tries it again for some seconds and then exits, and the worker ends
the execution ([`sandbox-worker.md`](sandbox-worker.md#a-harness-that-exits-unasked-ends-the-execution)). Its last push
is refused as well, so nothing of the run reaches the repository after the statement. A harness that commits nothing at
that moment, for example during a long command, goes on until its next commit, which comes when the command ends at the
latest. The model requests that the run sends in that time still reach Anthropic.

For the operator this fixes the order of the steps. The database statements come before the repository's objects are
deleted, because a worker that can still push would write objects back under the key prefix. The execution also ends as
a failed one: the worker cannot tell a token that resolves no more from a service that is out of reach, so the
failed-run alert for the sandbox job opens once for it ([`infrastructure.md`](infrastructure.md#alerting)). After the
second statement the session's rows are gone with the Analysis's row, and nothing lists the Analysis for a new start.

### What erasure does not reach

Database backups are snapshots, and a snapshot cannot be edited. Every environment keeps 30 daily backups and seven days
of point-in-time recovery. A backup copies every row of the database, the transcript's rows as well as the Analysis's
own, so a deleted Analysis is gone from every copy 30 days after the erasure.

Logs cannot be deleted one entry at a time, and three kinds of entry carry case content. The evidence service logs each
upstream request URL, which names the gene and variant a lookup was for
([`security.md`](security.md#what-counts-as-an-exfiltration-channel)). The sandbox logs a short label the model writes
for each command it runs, which can name a variant or a sample. And the database audit log records every statement with
the values bound into it ([`infrastructure.md`](infrastructure.md#audit-logging)). Every clinical context, prompt and
rationale a curator enters is therefore copied into the logs. So is every transcript. The session store writes each part
of a transcript with a statement whose bound values are that part's content: a model reply, a tool call with its input,
a tool result. The audit log holds each of them as it was written, and deleting the rows does not change the log. The
session store's database login is audited like every other login, with no exception for transcript content;
[`session-store.md`](session-store.md#the-audit-log) argues that decision.

Logs are kept for 400 days, so each of these stays readable for up to 400 days after an erasure. For the transcript that
means the whole conversation of an erased Analysis, spread over the log entries of the statements that wrote it. The
window matches the 400 days for which Google keeps the admin-activity audit logs, so that a question asked months later
about what a service sent upstream, or who read what, can still be answered from the record. A shorter window would
shorten the tail of an erasure, but 400 days is not a long operational history, and there is no reason to go shorter.

What Anthropic keeps of the Analysis's model requests is outside an erasure too. Nothing at Anthropic is keyed by an
Analysis, so Themis has nothing to delete there, and the copies age out on Anthropic's terms
([Zero data retention at Anthropic](#zero-data-retention-at-anthropic)). Themis keeps nothing else at Anthropic that
could hold case content: the agent's definition ships in the sandbox job's image, and Themis uploads no files. The
sessions that Anthropic hosts for some Analyses hold synthetic data only
([Sessions hosted at Anthropic](#sessions-hosted-at-anthropic)).

Curation submissions and assessments hold clinical context and the curators' rationales. They are the lab's record of
how a variant was assessed, and erasure leaves them in place. Unlike every other copy in this section, they have no end
date: a registration's clinical context is the referral's free text, which can name the participant, and it stays after
the withdrawal for as long as the record does.

A curator's browser keeps a full copy of every Analysis they open, including its history, and the copy survives sign-out
and removal from a Project. [`workbench-workspace.md`](workbench-workspace.md#where-things-are-stored) accepts that for
revoked access "under the curator trust model … and the assumption that curators use personal workstations". The same
holds for erasure, and curators' workstations are managed by their institutions, whose controls govern what stays on
them.

### Model requests leave Australia

Every store Themis runs itself is in Australia, and the transcript is one of them. That holds for the one service that
runs elsewhere too. The SpliceAI2 model service is in Singapore and stores nothing, and its log entries are kept in the
log bucket in Sydney after Cloud Logging has received them in Singapore
([`infrastructure.md`](infrastructure.md#audit-logging)).

A model request is not stored by Themis, and it does leave. Anthropic offers no Australian geography for inference: a
request is served in the US or from Anthropic's global pool. Prod's workspace leaves the inference geography at
Anthropic's default of `global`: "Inference may run in any available geography"
([data residency](https://platform.claude.com/docs/en/manage-claude/data-residency)). Pinning the US instead would name
the place without bringing it onshore. The model therefore reads the case content wherever Anthropic serves the request
from.

So in prod, every model request takes offshore the case content its conversation holds at that point: the clinical
context, the tool results, and whatever the agent's commands printed from the dataset's files
([What a model request carries](#what-a-model-request-carries)). Whether CaRDinal's consent and ethics approval allow
that, under the retention the next section describes, is a data-governance question rather than a design one. The design
makes it a precondition, and prod carries no CaRDinal data until CPG's data governance confirms it.

### Zero data retention at Anthropic

The question for an erasure is how long Anthropic keeps what a request carried. The answer depends on whether the
organization has a zero-data-retention arrangement with Anthropic. Anthropic offers two, and this section takes the case
without one first.

Without an arrangement, Anthropic deletes a request's input and output within 30 days. Content that its usage-policy
review flagged can be kept for up to two years, and the classifier scores of flagged content for up to seven
([data retention](https://privacy.claude.com/en/articles/7996866-how-long-do-you-store-my-organization-s-data)). For the
proband of family F17, that means the content of the erased Analyses stays at Anthropic for up to 30 days after the last
model request that carried it, and Themis can neither shorten that nor confirm its end.

The ordinary arrangement, which Anthropic's retention page calls legacy, is granted on request and for a whole
organization ([API and data retention](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention)). Under
it Anthropic does not store the input or the output of a request once the response is returned. It covers the features
of the Messages API that the page lists as eligible, and it has two limits that matter here.

The first limit is that an ineligible feature is not refused. The page says that nothing blocks such a request unless
its table of features says so: the request is served, and its data is retained. The table blocks little. The case that
concerns this design is message threads, where the API refuses some requests that use a thread under the arrangement.

The second limit is that the arrangement does not cover every model. Anthropic's Fable- and Mythos-class models require
30-day retention. Under the ordinary arrangement a request for one of them returns an error, unless Anthropic has
expressly authorized the organization to use it.

The second arrangement, Enterprise Frontier Safeguards, exists for those models and is in beta. It covers Messages
requests regardless of the model, and it is set per workspace. In return the organization provides a storage bucket of
its own, into which Anthropic writes safety data in encrypted form, which the organization's staff cannot read. For
Themis such a bucket would be one more store of case content, and the table of
[What is stored where](#what-is-stored-where) would have to list it.

Under zero data retention Anthropic still keeps the results of its safety classifiers, and it may keep flagged content
for up to two years and the scores of that content for up to seven. An arrangement also changes nothing about where a
request is processed.

Zero data retention is a goal of this design, and no arrangement is in place yet. Until one is, the 30-day case applies
in every environment. The design is built so that an arrangement, once granted, covers everything the agent sends:

- Anthropic receives Messages API requests and nothing else. No conversation is hosted there, which matters because the
  agent service that Anthropic hosts cannot come under an arrangement at all
  ([Alternatives considered](#alternatives-considered)).
- The harness sends no feature that the retention page lists as ineligible. The page lists most of what it sends as
  eligible: plain messages, prompt caching at its lifetimes of five minutes and one hour, thinking and adaptive
  thinking, effort, fine-grained tool streaming, mid-conversation system messages and token counting. Prompt caching
  holds a cached prompt in memory only, for the cache's lifetime. Interleaved thinking comes under thinking, and inline
  tool changes come under mid-conversation system messages. For three beta features that the client library asks for,
  the page has no entry: the effort setting in mid-conversation, the thinking binding controls and server-side fallback.
  [`agent-harness.md`](agent-harness.md#zero-data-retention) says what Anthropic's documentation states about each, and
  server-side fallback is the one that is asked of Anthropic (below).
- Message threads are off. A thread lets Anthropic keep a conversation between requests so that each request sends only
  what is new. Anthropic holds a thread in memory for up to an hour after its last use, it cannot be deleted through the
  API, and it is not eligible. The client library that the harness calls the model with would switch threads on by
  default, so the harness switches them off explicitly;
  [`agent-harness.md`](agent-harness.md#running-without-message-threads) says what that costs.
- Eligibility is enforced on our side, because Anthropic serves almost every ineligible request and retains its data.
  The client library switches several beta features on by default, so an upgrade of it could add one unnoticed. Some
  ineligible features need no beta header at all, such as code execution, programmatic tool calling, Agent Skills and
  the newer web search and web fetch tools, so a check of headers alone would miss them. Every model request therefore
  passes through the model exit, a local port that the sandbox worker serves and forwards to Anthropic. The model exit
  refuses a request that names a beta feature outside an allowed list. It also reads the request's body, and it forwards
  the body only if every field, every tool and every content block in it is of a kind on an allowed list. A server tool,
  an MCP server, a file reference or an image given as a URL would have Anthropic fetch or store on the request's
  behalf, and none of them passes. Neither does a tool that asks for strict sampling of its input, because Anthropic
  keeps such a tool's schema for up to 24 hours. [`agent-harness.md`](agent-harness.md#the-model-exit) gives the lists.

Two questions are with Anthropic and unanswered ([Open questions](#open-questions)). The first is whether server-side
fallback is eligible. With fallback, a request that the requested model's safety classifier declines is answered by
another model from a list the request names. The harness leaves it on
([`agent-harness.md`](agent-harness.md#model-access)), and the retention page has no entry for it. If the answer is no,
meeting the goal means switching fallback off. The second is which arrangement applies to the deployment's models:
whether Anthropic authorizes them under the ordinary arrangement, or whether the deployment needs Enterprise Frontier
Safeguards and the bucket that comes with it. Neither question blocks the design. The first changes one setting of the
harness at most, and the second adds at most a bucket.

### Sessions hosted at Anthropic

Anthropic's Managed Agents service hosts sessions for the Analyses whose agent loop ran there. Those Analyses hold
synthetic data only. Themis reads none of these sessions: such an Analysis keeps its working document and shows no
conversation. The sessions are left as they are, and erasing one of these Analyses removes its rows and its repository
and leaves its session at Anthropic. The web tier knows such an Analysis by the form of its session id
([`conversation-view.md`](conversation-view.md#an-analysis-without-session-storage)).

## Alternatives considered

- **Delete an Analysis when its dataset leaves Themis**, after a grace period. This bounds Themis's holdings by what the
  site still serves, and needs no erasure request when a dataset is retired. It lost because the Analyses on a retired
  dataset are still the record of how their variants were assessed, and later cases on other datasets read them.
- **A fixed lifetime per Analysis**, such as a year after its last activity. A scheduled job enforces it without anyone
  in the loop, and the volume of case content stays bounded. It lost for the same reason: age is no measure of whether a
  record of curation work will be needed again.
- **A time limit on transcripts alone**, keeping the rows and the repository. The transcript is the most detailed store
  of case content, so expiring it by age would bound the store that grows fastest, while the working document stays as
  the record. It lost because the conversation is part of that record, and because the agent continues an Analysis from
  its transcript: a curator who sends a message to an Analysis whose transcript had expired would get an agent that
  remembers nothing it read. A limit can still be added later without moving any data, as a scheduled deletion.
- **Keep the transcript at the model provider.** With the agent loop hosted by Anthropic's Managed Agents, the session's
  event stream is the transcript, and Themis stores and audits none of it. It lost on every point this doc cares about.
  Anthropic stores Managed Agents data in the workspace's geography, and "`us` is the only available workspace geo"
  ([data residency](https://platform.claude.com/docs/en/manage-claude/data-residency)). No arrangement covers the
  service that Anthropic runs, according to the retention page
  ([API and data retention](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention)). That includes
  its use with self-hosted sandboxes, where the customer runs the tools and Anthropic still runs the loop and stores the
  session history. And the search that an erasure runs cannot read a transcript held there. The page makes one
  exception, self-hosted Managed Agents, in which the customer runs Anthropic's server and a Postgres database itself.
  The transcript is then in the customer's database and not at the provider, so it is a different option from this one,
  and [`agent-harness.md`](agent-harness.md#alternatives-considered) weighs it.
- **Exempt the session store's login from value logging**, so that transcripts are not copied into the audit log. That
  would end the 400-day tail for the largest body of case content. [`session-store.md`](session-store.md#the-audit-log)
  owns this decision and its reasons; in short, the audit trail for transcripts would shrink to "some session was read".
- **Record which samples each Analysis read.** When the worker admits a family's files for an Analysis, Themis would
  record their samples on the Analysis, and erasure would find a participant's Analyses by a query rather than a search.
  That link fits a single-case Analysis, which reads a few known samples. It fails for anything wider, such as a cohort
  analysis, where an Analysis reads many samples without being about any one participant, and it misses content a
  curator typed in. Search is needed either way, so a link would add a second mechanism without removing the first.
- **Give logs that can carry case content their own bucket, kept for 30 days.** That would bound the log tail of an
  erasure at 30 days, matching the backups. It lost to the reason the window is 400 days, given above.
- **Reconcile browser copies when the app loads**, deleting the copies of Analyses the user may no longer read or that
  were erased, and expiring copies left unopened. That would bring browser copies inside erasure. It lost for the
  reasons given above: the curator trust model, and workstations that their institutions manage.

## Open questions

- Whether server-side fallback is eligible for zero data retention. Asked of Anthropic; the retention page has no entry
  for it.
- Which arrangement applies to the models a deployment offers: Anthropic's express authorization under the ordinary
  arrangement, or Enterprise Frontier Safeguards with a bucket of ours for encrypted safety data. Asked of Anthropic.
- When a zero-data-retention arrangement is in place. Until then Anthropic's standard retention applies to every model
  request.
