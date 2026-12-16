import type { MessageInitShape } from "@bufbuild/protobuf";
import { timestampFromDate } from "@bufbuild/protobuf/wkt";
import type { AgentTurn } from "@themis/session-storage/agent-turn";
import { LeaseState } from "@themis/session-storage/contract";
import {
  readSubagentReport,
  SUBAGENT_REPORT_ENTRY_KIND,
} from "@themis/session-storage/subagents";
import type {
  AssistantMessage,
  EntryRecord,
  LiveState,
  ToolResultMessage,
  UserMessage,
} from "@themis/session-storage/transcript";
import {
  AttemptEnd_Reason,
  type AttemptEndSchema,
  type ConversationEventSchema,
  type LiveStateSchema,
  Marker_Kind,
  type PollResponseSchema,
  type QueuedTurnSchema,
  type SubAgentReportSchema,
  type SubAgentSchema,
  SubAgentStatus,
  type ThreadResponseSchema,
  type ToolCallResultSchema,
  type UndeliveredTurnSchema,
  WorkerNotice_Kind,
  type WorkerNoticeSchema,
} from "@/models/workbench";
import { projectToolCall } from "../tool-projection";
import type { RunFailure } from "./run-failure";
import type {
  ConversationSnapshot,
  SessionState,
  StoredInbound,
  SubagentState,
} from "./snapshot";

// The projection of one conversation's snapshot to what the workbench draws
// (docs/design/conversation-view.md, "Each entry maps to lines of the stream"). An entry is
// projected from itself alone, which is what lets a reply hold the entries after a cursor without
// a read of the ones before it. Pure: the live adapter and the fixture both call it.

type EventInit = MessageInitShape<typeof ConversationEventSchema>;
type KindInit = Extract<EventInit, { $typeName?: undefined }>["kind"];
type ToolResultInit = MessageInitShape<typeof ToolCallResultSchema>;
type ReportInit = MessageInitShape<typeof SubAgentReportSchema>;

/** What the entries after a cursor became. */
interface ProjectedEntries {
  events: EventInit[];
  toolResults: ToolResultInit[];
  reports: ReportInit[];
  /** The id of the last entry, or the cursor the entries were read after where there is none. */
  cursor: bigint | undefined;
}

/** The poll reply for the coordinator's conversation, less the workspace tip, which another store
 *  holds. `cursor` is the one the snapshot's entries were read after, and `agentTurn` the state
 *  of the agent's turn in the snapshot's session (./agent-turn.ts). */
export function pollReply(
  snapshot: ConversationSnapshot,
  cursor: bigint | undefined,
  agentTurn: AgentTurn | undefined,
): MessageInitShape<typeof PollResponseSchema> {
  const entries = projectEntries(snapshot.entries, cursor);
  return {
    events: entries.events,
    toolResults: entries.toolResults,
    subAgentReports: entries.reports,
    cursor: entries.cursor,
    live: liveState(snapshot.live, snapshot.respondedSinceFailure),
    queuedTurns: queuedTurns(snapshot),
    moreQueuedTurns: snapshot.session.moreUnread,
    undeliveredTurns: undeliveredTurns(snapshot.session),
    subAgents: cards(snapshot),
    agentTurnGoing: agentTurn?.state === "going",
    workerNotice: workerNotice(snapshot.session),
    moreEntries: snapshot.moreEntries,
  };
}

/** The reply for a sub-agent's own conversation. A sub-agent's report is an entry of its parent,
 *  so a sub-agent's conversation holds none. */
export function threadReply(
  snapshot: ConversationSnapshot,
  cursor: bigint | undefined,
): MessageInitShape<typeof ThreadResponseSchema> {
  const entries = projectEntries(snapshot.entries, cursor);
  return {
    events: entries.events,
    toolResults: entries.toolResults,
    cursor: entries.cursor,
    live: liveState(snapshot.live, snapshot.respondedSinceFailure),
    moreEntries: snapshot.moreEntries,
  };
}

function projectEntries(
  entries: readonly EntryRecord[],
  cursor: bigint | undefined,
): ProjectedEntries {
  const projected: ProjectedEntries = {
    events: [],
    toolResults: [],
    reports: [],
    cursor,
  };
  for (const entry of entries) {
    projectEntry(entry, projected);
    projected.cursor = BigInt(entry.id);
  }
  return projected;
}

function projectEntry(entry: EntryRecord, into: ProjectedEntries): void {
  let lines = 0;
  const line = (kind: KindInit, at: unknown) => {
    into.events.push({
      id: `${entry.id}.${lines}`,
      occurredAt: stamp(at),
      kind,
    });
    lines += 1;
  };
  const message = entry.model?.[0];
  switch (entry.kind) {
    case "pi.user": {
      const user = message as UserMessage | undefined;
      const text = contentText(user?.content);
      if (text !== "") {
        line({ case: "user", value: { text } }, user?.timestamp);
      }
      return;
    }
    case "pi.assistant": {
      const assistant = requireMessage<AssistantMessage>(entry);
      // The agent loop runs a response's calls only where the response stopped to call tools. A
      // response that was cut short or failed keeps the calls it had begun to write, which never
      // run and never get a result, so they draw no row.
      const callsRan = assistant.stopReason === "toolUse";
      for (const block of assistant.content) {
        if (block.type === "text" && block.text !== "") {
          line(
            { case: "assistant", value: { text: block.text } },
            assistant.timestamp,
          );
        } else if (block.type === "toolCall" && callsRan) {
          line(
            {
              case: "tool",
              value: {
                ...projectToolCall(block.name, block.arguments),
                callId: block.id,
              },
            },
            assistant.timestamp,
          );
        }
      }
      const end = attemptEnd(assistant);
      if (end !== undefined) {
        line({ case: "attemptEnd", value: end }, assistant.timestamp);
      }
      return;
    }
    case "pi.tool-result": {
      const result = requireMessage<ToolResultMessage>(entry);
      into.toolResults.push({
        callId: result.toolCallId,
        result: {
          output: resultText(result.content),
          isError: result.isError === true,
        },
      });
      return;
    }
    case "pi.system":
      return;
    case "pi.compaction": {
      const summary = message as UserMessage | undefined;
      line(
        {
          case: "marker",
          value: {
            kind: Marker_Kind.COMPACTION,
            detail: nonEmpty(contentText(summary?.content)),
          },
        },
        summary?.timestamp,
      );
      return;
    }
    case "pi.reset": {
      const handoff = message as UserMessage | undefined;
      line(
        {
          case: "marker",
          value: {
            kind: Marker_Kind.RESET,
            detail: nonEmpty(contentText(handoff?.content)),
          },
        },
        handoff?.timestamp,
      );
      return;
    }
    case SUBAGENT_REPORT_ENTRY_KIND: {
      const report = readSubagentReport(entry);
      if (report.answer !== undefined) {
        into.reports.push({
          threadId: String(report.conversationId),
          answer: report.answer,
          answerCutOff: report.answerCutOff === true,
        });
      }
      return;
    }
    default:
      line(
        {
          case: "marker",
          value: { kind: Marker_Kind.UNKNOWN_ENTRY, detail: entry.kind },
        },
        (message as { timestamp?: unknown } | undefined)?.timestamp,
      );
  }
}

/** The entry's model message, which an entry of these kinds always has. */
function requireMessage<M>(entry: EntryRecord): M {
  const message = entry.model?.[0];
  if (message === undefined) {
    throw new Error(`entry ${entry.id} of kind ${entry.kind} has no message`);
  }
  return message as M;
}

/** How a response ended, where it ended without an answer and without a tool call to wait for. */
function attemptEnd(
  message: AssistantMessage,
): { reason: AttemptEnd_Reason; detail: string | undefined } | undefined {
  const detail = nonEmpty(message.errorMessage ?? "");
  switch (message.stopReason) {
    case "stop":
    case "toolUse":
      return undefined;
    case "error":
      return {
        // The provider library stores a refusal as a failed response and keeps the provider's own
        // stop reason beside it.
        reason:
          message.rawStopReason === "refusal"
            ? AttemptEnd_Reason.REFUSED
            : AttemptEnd_Reason.FAILED,
        detail,
      };
    case "aborted":
      return { reason: AttemptEnd_Reason.INTERRUPTED, detail: undefined };
    case "length":
      return { reason: AttemptEnd_Reason.OUTPUT_LIMIT, detail: undefined };
    default:
      return { reason: AttemptEnd_Reason.UNSPECIFIED, detail };
  }
}

/** The text of a user message's content, which is a string or a list of text and image blocks. */
function contentText(content: UserMessage["content"] | undefined): string {
  if (content === undefined) return "";
  if (typeof content === "string") return content;
  return content
    .flatMap((block) => (block.type === "text" ? [block.text] : []))
    .join("");
}

/** A tool result's text. An image has no text, so a line stands for it. */
function resultText(content: ToolResultMessage["content"]): string {
  return content
    .map((block) =>
      block.type === "text" ? block.text : `[image: ${block.mimeType}]`,
    )
    .join("");
}

function nonEmpty(text: string): string | undefined {
  return text === "" ? undefined : text;
}

/** The time a message records, in milliseconds since the epoch, where it records a usable one. */
function stamp(at: unknown) {
  return typeof at === "number" && Number.isFinite(at)
    ? timestampFromDate(new Date(at))
    : undefined;
}

function liveState(
  live: LiveState | undefined,
  respondedSinceFailure: boolean,
): MessageInitShape<typeof LiveStateSchema> {
  const streamed = (live?.generation?.message?.content ?? [])
    .flatMap((block) => (block.type === "text" ? [block.text] : []))
    .join("");
  return {
    streamedAnswer: nonEmpty(streamed),
    // A call that has returned stays in the live state until its round ends, and names its result
    // entry there.
    runningTools: (live?.tools ?? [])
      .filter((slot) => slot.entry === undefined && slot.status !== "done")
      .map((slot) => ({ callId: slot.callId, output: slot.output ?? "" })),
    runEnd: respondedSinceFailure ? undefined : runEnd(live),
  };
}

/** What the projection states under the lines for each reason with which the agent loop ends a
 *  run without an answer. Undefined where the stream itself shows the end: a failed request is a
 *  line, a reset is a marker, and an abort is the curator's or the coordinator's own stop. */
const RUN_END_REASONS: Readonly<
  Record<RunFailure["reason"], AttemptEnd_Reason | undefined>
> = {
  model_error: undefined,
  reset: undefined,
  aborted: undefined,
  restart_limit: AttemptEnd_Reason.RESTART_LIMIT,
  interrupted: AttemptEnd_Reason.INTERRUPTED,
  no_model: AttemptEnd_Reason.NO_MODEL,
  faulted: AttemptEnd_Reason.FAULTED,
  orphaned: AttemptEnd_Reason.ORPHANED,
  turn_limit: AttemptEnd_Reason.TURN_LIMIT,
  nothing_to_answer: AttemptEnd_Reason.NOTHING_TO_ANSWER,
};

/** How the run of the live state's failure ended, where no line of the stream says why. The agent
 *  loop records such an end in the live state alone: a run that it gave up at its restart limit
 *  stored no response, and a run whose task threw, or which no task definition or no model could
 *  take, ended outside a response. The caller leaves it out once a later run has stored a
 *  response, because it is drawn below the last line. */
function runEnd(
  live: LiveState | undefined,
): MessageInitShape<typeof AttemptEndSchema> | undefined {
  const failure = live?.runFailure;
  if (failure === undefined) return undefined;
  const detail = nonEmpty(failure.detail ?? "");
  // A newer agent loop can store a reason that this build's table lacks. It is stated by its
  // stored name, in front of its detail.
  if (!Object.hasOwn(RUN_END_REASONS, failure.reason)) {
    return {
      reason: AttemptEnd_Reason.UNSPECIFIED,
      detail:
        detail === undefined ? failure.reason : `${failure.reason}: ${detail}`,
    };
  }
  const reason = RUN_END_REASONS[failure.reason];
  return reason === undefined ? undefined : { reason, detail };
}

/** The text of a stored kickoff or steer, and nothing for an interrupt, which is no turn. */
function turnText(inbound: StoredInbound): string | undefined {
  return inbound.turn.kind === "interrupt" ? undefined : inbound.turn.text;
}

/** The turns that wait: those the agent loop holds behind its current round, which it took first,
 *  and then those no worker has taken. An input that is placed as an entry of another kind than a
 *  user's is no curator's turn. */
function queuedTurns(
  snapshot: ConversationSnapshot,
): MessageInitShape<typeof QueuedTurnSchema>[] {
  const held = (snapshot.inbox?.items ?? []).flatMap((item) =>
    item.mode !== "write" && item.entry === undefined
      ? [{ id: `held-${item.id}`, text: contentText(item.content) }]
      : [],
  );
  const unread = snapshot.session.unread.flatMap((inbound) => {
    const text = turnText(inbound);
    return text === undefined
      ? []
      : [{ id: `unread-${inbound.requestId}`, text }];
  });
  return [...held, ...unread];
}

function undeliveredTurns(
  session: SessionState,
): MessageInitShape<typeof UndeliveredTurnSchema>[] {
  return session.failed.flatMap((inbound) => {
    const text = turnText(inbound);
    return text === undefined
      ? []
      : [{ id: inbound.requestId, text, reason: inbound.reason }];
  });
}

/** Where a sub-agent's conversation stands. With no run going, a later run that has stored a
 *  response has also ended, and it answered: a run that ends without an answer puts its own failure
 *  in the live state.
 *
 *  Pi writes an empty live state in the commit that creates a conversation, so a sub-agent that
 *  was asked nothing has one and reads as idle. A conversation that is listed without one counts
 *  as about to start only while a worker holds the lease, since nothing else would start it. */
function cardStatus(
  { live, respondedSinceFailure }: SubagentState,
  session: SessionState,
): SubAgentStatus {
  if (live === undefined) {
    return leaseLive(session) ? SubAgentStatus.RUNNING : SubAgentStatus.DONE;
  }
  if (live.run !== undefined) {
    return SubAgentStatus.RUNNING;
  }
  if (live.runFailure === undefined || respondedSinceFailure) {
    return SubAgentStatus.IDLE;
  }
  // The live state gives a refused response and any other failed request the same reason, so a
  // refused sub-agent reads as failed.
  return live.runFailure.reason === "aborted"
    ? SubAgentStatus.DONE
    : SubAgentStatus.FAILED;
}

function cards(
  snapshot: ConversationSnapshot,
): MessageInitShape<typeof SubAgentSchema>[] {
  return snapshot.subagents.map((state) => ({
    threadId: String(state.subagent.conversationId),
    callId: state.subagent.callId,
    prompt: state.subagent.brief,
    status: cardStatus(state, snapshot.session),
  }));
}

/** Whether a worker holds an unexpired lease on the session. */
function leaseLive(session: SessionState): boolean {
  return session.leaseState === LeaseState.LIVE;
}

/** Whether no worker is coming although the session has work. */
function startGivenUp(session: SessionState): boolean {
  return session.startLimitReached && !leaseLive(session);
}

function workerNotice(
  session: SessionState,
): MessageInitShape<typeof WorkerNoticeSchema> | undefined {
  if (leaseLive(session)) return undefined;
  const outcome = session.lastOutcome;
  if (startGivenUp(session)) {
    return {
      kind: WorkerNotice_Kind.START_GIVEN_UP,
      detail: outcome?.kind === "startFailed" ? outcome.detail : undefined,
    };
  }
  if (outcome === undefined) return undefined;
  switch (outcome.kind) {
    case "startFailed":
      return { kind: WorkerNotice_Kind.START_FAILED, detail: outcome.detail };
    case "workspaceNotSaved":
      return {
        kind: WorkerNotice_Kind.WORKSPACE_NOT_SAVED,
        detail: outcome.detail,
      };
    case "unknown":
      return { kind: WorkerNotice_Kind.UNSPECIFIED, detail: outcome.detail };
  }
}
