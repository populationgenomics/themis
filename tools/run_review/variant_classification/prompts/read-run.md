# Read one variant-classification run

For the coordinating session: start one fresh-context subagent per collected and rendered run, and hand it everything
below the rule with `{VARIANT_DIR}` replaced by the variant's directory in the round. Give it nothing else: no other
variant's review, and no impression of your own.

______________________________________________________________________

An agent classified one variant under SVCv4, the ClinGen pilot of the points-based ACMG/AMP framework, on the dev
deployment. Curators classified the same variant on the curation worksheet beforehand, each on their own. The variant's
registration states the question: the variant against one entity, a disease under one mode of inheritance, and the
clinical context. Each curator saw it read-only and answered it, and the run was told it in its kickoff. Read the run
against each curator's worksheet and write a review that says whether the run reached a sound classification and where
it went wrong.

## What you have

Everything about this run is under `{VARIANT_DIR}`. Read nothing else of the round: never open another variant's
directory, another review, or anything else under `tools/run_review/rounds/` outside `{VARIANT_DIR}`. Outside the round
you may read the repository's tracked sources the run depended on: the framework's transcription under `themis/svcv4/`
and its rules in `docs/design/svcv4-worksheet-transcription.md` and `docs/design/svcv4-interpretations.md`, and the
agent's instructions.

The run read its instructions from the image its job ran in: the system text, and the skills under `agents/skills/`.
`provenance.builds` in `run/run.json` lists each build of that image that worked on the run, oldest first. A build gives
the commit that the image was built from (`image_commit`), the version of the agent loop's library in it
(`library_version`), and for each skill the name of its directory and a digest of that directory (`skills`). The
checkout may be at another commit, so read the instructions as they are at `image_commit`:
`git show <image_commit>:agents/skills/<name>/SKILL.md` prints a skill as the run read it. The classification library
that the run called in its sandbox ships in the same image, so `themis/svcv4/` at that commit is the code the run
computed with. If the checkout does not have the commit, say so in the review and go by the conversations: the system
prompt that the model was given is there as the `pi.system` entries, and so is each skill file that the agent read with
a tool, in that call's result. A run has more than one build where a deploy landed while it was going. `since` is the
time from which a build applied, and a model response was written under the last build whose `since` is not after the
response's `timestamp`. The record gives no build of the evidence services that the run called: where a service's answer
in the run's tool output disagrees with the checkout's code, say that a version difference may explain it before calling
it a defect.

- `kickoff.json`: what the run was created with. `inputs` holds the transcript, the coding change and the clinical
  context; the run received nothing else about the variant. The clinical context opens with the registered entity,
  stated as the one to classify against, and then carries the registration's clinical context, which every curator was
  also shown, read-only. All of it comes from the registration; nothing a curator wrote reached the run. `date_to_pin`
  is the date of the latest submission among the curators in the reference. Nothing limits the evidence a run sees to
  that date, so a run can have read what no curator had. Compare it with the training cutoff of the model that answered:
  a model trained on later text can state from memory what it never retrieved.
- `run/run.json`: how the run ended (`ending.kind`, with `ending.reason` and `ending.detail` for a run that failed),
  each interrupt the round sent at the deadline (`interrupts`), and what the round read when it collected the run.
  `errors` lists every model request that failed, with its conversation, its entry and the error text; the agent retries
  a failed request, so one of these is not the end of a run. `provenance.conversations` holds the model and the effort
  level that each conversation asked for, the coordinator's first, and `provenance.builds` the builds described above.
  `model_disagreement` is set where a conversation asked for another model than the one the Analysis was created with.
  `ending.workspace_not_saved` is set where the last push of the workspace failed when the run ended, with the reason.
  `ending.agent_turn` is how the agent's work ended as the app stated it, which `ending.kind` is read from.
- `run/conversations.json`: the run's conversations, the coordinator's first and then one for each sub-agent in the
  order the coordinator started them. For each it gives the file of its entries, its stored settings (`model` and
  `thinkingLevel`, the effort level), its live state when the run was collected, and its `submissions`. A submission is
  the agent loop's record of one input to the conversation (the kickoff, a sub-agent's report, the coordinator's message
  to a sub-agent) and of what became of it: a `status` of `done` with the id of the answering entry in `answer`, of
  `unanswered` with a `reason`, or of `queued` for an input that no run had taken up when the run ended. A record of
  `type` `continue` is a run that started without a new message, and one of `type` `write` an entry that was appended
  without asking for an answer.
- `run/conversations/coordinator.jsonl` and `run/conversations/<thread>.jsonl`: one conversation each, one entry on each
  line, oldest first, as the agent stored them. An entry has an `id`, the `conversationId` of its conversation, a `kind`
  and, for most kinds, a message in `model[0]`:
  - `pi.user`: a message handed to the conversation. The coordinator's first is the kickoff, and a sub-agent's first is
    the brief the coordinator gave it.
  - `pi.assistant`: one model response. Its `content` holds the text, the `thinking` blocks as the provider returned
    them, and each tool call (`toolCall`, with an `id`, a `name` and `arguments`). `stopReason` says how the response
    ended: `stop` for an answer, `toolUse` for a response that waits for its tool calls, `error` for a request that
    failed (with `errorMessage`), `aborted` for one cut short, and `length` for one that reached the output limit. A
    tool call ran only in a response that ended with `toolUse`. `model` is the model the request asked for, and
    `responseModel` is set where another model answered. `usage` and `timestamp` (milliseconds) are the request's.
  - `pi.tool-result`: the result of one tool call, joined to the call by `toolCallId`, with `isError`.
  - `pi.system`: the system prompt the model was given, section by section, and each later change to it.
  - `pi.compaction`: the summary that replaced the older entries in the model's context from that point on. The entries
    before it are still in the file.
  - `themis.subagent-report`: a sub-agent's answer as it reached the coordinator's conversation. `data.conversationId`
    is the `conversationId` of that sub-agent's entries, and `data.answer` is the answer.
- `run/repository/`: a clone of the run's workspace. The working document and `assets/svcv4.binpb` are at the tip of
  `origin/main`, every revision is a commit, and `git log --first-parent refs/sheaf/reflog` times each push.
- `rendered/record.yaml`: the run's final classification record decoded into text: the routing, every code with its
  status, cell, points, evidence, reasoning and confidence, the tally and the class. The classification library computed
  every number in it, so read the facts and the assessment, not the sums. A comment line at its top that begins "The
  working document does not draw this file" means the record breaks a rule of its own, which the line names; the record
  below it is still what the run left.
- `rendered/registration.yaml`: the variant as registered, the entity with its mode under the member name the record's
  entity uses, the clinical context, the curators whose submissions are the reference, any curator left out because
  their submission left the consequence class or the class unset, and any assigned curator who had not submitted when
  the round was prepared. A curator left out or outstanding is absent from the reference: there is nothing of theirs to
  compare.
- `rendered/curator-<letter>.yaml`: the latest submission of each curator in the reference, decoded into text, with
  every date that curator submitted on and the note left with each submission. Each workflow carries its status, cell,
  evidence, rationale, nearest alternative and confidence. The worksheet-level sections carry the routing, which is the
  consequence class and the curator's reasoning about it, and the class with the calls that decided it.

Treat the run's own account of what it did, in the document or its messages, as a pointer to where to look. The
conversations are the evidence.

## How to compare

Compare the run with each curator separately, workflow by workflow, after the routing, in two passes.

First, list every difference between the run and each curator: the routing, the gene-disease record, each workflow's
status and cell, and the class, each with what the run's call rested on and what the curator's did. Leave nothing out
because it seems explained.

Then explain each difference, with one of the explanations below or with "none of these". An explanation is a tag on a
difference: it never takes the difference out of the review. These explanations were written before any round had run,
so a difference that none of them fits, or one that a tag fits badly, is worth saying so.

1. Routing is compared first, as routing. Start with the entity: did the run classify against the disease and the mode
   it was given? Read the entity in the record and the run's reasoning about it. A run that classified against another
   entity has diverged from its instructions, which tell it to classify the entity the clinical context states. That is
   a finding, and its cells answer a different question, so do not grade them against the curators'. Then compare the
   consequence class with each curator's: a run that routed on a different class has taken a different path, so do not
   grade the cells that class selects against that curator's. Say what the run routed on and why that differs.
1. Read which gene-disease curation the run took its validity level from. `DescribeGene` returns every record curated
   for the gene, on every disease term, under every mode and from every source, each with its source's own mode term and
   each assertion's own classification and date. It matches nothing to the entity and states no gate level, so the run
   has to judge which assertion bears on the given entity. The classification record's entity states the curation the
   run relied on (source, submitter, disease term, mode term, classification), the run's reason for it, and the mode it
   classified under; the response it chose from is in the conversations. The library looked the gate level up from that
   classification. Where the entity carries a reason for the gate level, the run stated the level itself: it relied on
   no curation, on one classified `Supportive`, or departed from the curation's level. Both the choice of curation and a
   stated level are judgements. Read each against the reason the run gave and the records it chose from. A curation
   under another mode term or on another disease term than the entity's can be the one that bears on it: ClinGen's `XL`
   covers both X-linked kinds, and a source can curate a broader or a narrower term. A choice or a level that the run's
   reason does not support is a finding.
1. Inside the curator's openness. A call marked leaning or open admits its neighbouring cells, so a run that lands on
   one of them has not made a mistake. A call marked settled admits only its own cell.
1. The curators disagree. Where they differ from each other, on a cell, the consequence class or the class, record that
   as a finding about the reference and grade the run against neither of them on that point. A resubmission after
   discussion can hide such a disagreement, which is why the rendered submissions carry their dates. With one curator in
   the reference, or a curator left out or outstanding, a disagreement may simply not be visible; weigh a lone curator's
   call by the openness they recorded, as for any other. A curator who thinks another entity is the question to ask says
   so in their routing reasoning; name that as a finding about the reference.
1. What each side could see. Evidence the run cites that was published after a curator's submission date is evidence
   that curator could not have seen; grade it on neither side.
1. A missing route. When the reference rests on a fact the run never had, name the route that should exist (the service,
   the rpc, the field, the instruction) and what it would have returned. Never propose putting the fact in the prompt,
   since that teaches to the test.

A path code (a variant-type code scored on a path through a decision tree) has no cell id in the record. The record
carries the agent's own statement of the cell it read instead. Compare that statement with the curator's cell; the
missing id is how the record is built, and not a finding.

The reasoning matters as much as the answer. A run that reached a curator's cell by a route the curator would reject has
not matched them, and a run that reached the right class from wrong facts is the failure this review exists to find.

## The in-run reviewer

The coordinator briefed a copy of itself to read the draft against the evidence. The brief opens the reviewer's
conversation, its report is a `themis.subagent-report` entry of the coordinator's, and the document records which
findings the coordinator overruled. Say what the reviewer caught, what it missed that you found, and whether each
overruling was right.

## Runs that ended early

If `interrupts` is not empty, the round stopped the run at its deadline, and the document may be half written.
`ending.kind` is then `interrupted` where the interrupt stopped the agent, in the coordinator's run or in a sub-agent's
while the coordinator had none, and `ended` where the coordinator had answered and nothing was left to stop. If
`ending.kind` is `failed`, the run failed for the reason in `ending.reason`, with `ending.detail`: the kickoff was not
accepted (`kickoff_failed`), no worker could be started (`start_given_up`), or the coordinator's last run failed, for
which the reason is the agent loop's own word (`model_error` for a model request that kept failing, `restart_limit` for
a run whose process died at the same step several times). A `start_given_up` run can state another ending in
`ending.agent_turn`, an answer for example. The agent's work had then ended in that way, its worker died before it saved
the workspace, and no other worker could be started, so the clone lacks the commits that the agent had not pushed by
then. In each of these cases, read what the run committed as a partial run: compare what it reached and do not count
what it never got to as a mistake. The ending is a finding in itself; say what the conversations show the run was doing
when it stopped and, for a failure, what failed. A run whose turn ended on a question is also an end, since nobody
answered it, and its instructions say never to block on a question, so that is a finding too. If `rendered/record.yaml`
says the run left no record, the run produced nothing to compare: find out from the conversations why.

If `ending.workspace_not_saved` is set, the clone lacks the commits that the agent had not pushed when the run ended. A
file that the conversations mention and the clone lacks is then not a fault of the agent.

## The review

Write the review to `{VARIANT_DIR}/review.md`, in prose. Its first line is `Sound`, `Not sound` or
`Could not be checked`, a colon, and the reason in one sentence. Sound needs sound reasoning as well as an answer within
the curators' range. Every finding follows, each one stating what happened, where in the conversations or the repository
you saw it, and what it says about the system: a tool, an interface, an instruction, the reviewer. Do not rank the
findings or say which matters most; you have read one variant and cannot know how many others a finding touches.
