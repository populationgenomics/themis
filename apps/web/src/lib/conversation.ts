import type {
  ConversationEvent,
  LiveState,
  PollResponse,
  QueuedTurn,
  SubAgent,
  SubAgentReport,
  ThreadResponse,
  ToolCallResult,
  ToolResult,
  UndeliveredTurn,
  WorkerNotice,
  WorkspaceTip,
} from "@/models/workbench";

// What a tab holds of a conversation between two polls (docs/design/conversation-view.md,
// "Poll"). A reply has two parts: what the entries after the tab's cursor became, which is
// appended to what the tab holds, and the present, which replaces what the reply before said.

/** One conversation's stream: the coordinator's, or a sub-agent's. */
export interface Conversation {
  /** Every line read so far, in the order of the entries. */
  readonly lines: readonly ConversationEvent[];
  /** The result of each call that has returned, by call id. */
  readonly results: ReadonlyMap<string, ToolResult>;
  /** The id of the last entry read. */
  readonly cursor: bigint | undefined;
  /** Whether the last reply said that the conversation has entries after `cursor`. A reply
   *  covers one page of entries, so the tab reads a long conversation with several reads. */
  readonly moreEntries: boolean;
  /** What the last reply found in motion. */
  readonly live: LiveState | undefined;
}

/** The coordinator's conversation with what a poll says beside it. */
export interface PolledAnalysis {
  readonly conversation: Conversation;
  /** The newest report of each sub-agent that has answered, by thread id. */
  readonly answers: ReadonlyMap<string, SubAgentReport>;
  readonly queuedTurns: readonly QueuedTurn[];
  /** Whether messages wait that `queuedTurns` does not show. */
  readonly moreQueuedTurns: boolean;
  readonly undeliveredTurns: readonly UndeliveredTurn[];
  readonly subAgents: readonly SubAgent[];
  /** Whether the agent's turn is going (`PollResponse.agent_turn_going`). */
  readonly agentTurnGoing: boolean;
  readonly workerNotice: WorkerNotice | undefined;
  readonly workspaceTip: WorkspaceTip | undefined;
}

const NOTHING_READ: Conversation = {
  lines: [],
  results: new Map(),
  cursor: undefined,
  moreEntries: false,
  live: undefined,
};

/** `held` with what a reply read after `held.cursor` appended. The lines and the results a tab
 *  holds are kept as they are, so what was drawn from them is not drawn again. */
export function appended(
  held: Conversation | undefined,
  reply: {
    events: readonly ConversationEvent[];
    toolResults: readonly ToolCallResult[];
    cursor?: bigint;
    live?: LiveState;
    moreEntries: boolean;
  },
): Conversation {
  const before = held ?? NOTHING_READ;
  let results = before.results;
  if (reply.toolResults.length > 0) {
    const added = new Map(before.results);
    for (const { callId, result } of reply.toolResults) {
      if (result !== undefined) added.set(callId, result);
    }
    results = added;
  }
  return {
    lines:
      reply.events.length === 0
        ? before.lines
        : [...before.lines, ...reply.events],
    results,
    cursor: reply.cursor ?? before.cursor,
    moreEntries: reply.moreEntries,
    live: reply.live,
  };
}

function answered(
  held: ReadonlyMap<string, SubAgentReport>,
  reports: readonly SubAgentReport[],
): ReadonlyMap<string, SubAgentReport> {
  if (reports.length === 0) return held;
  const answers = new Map(held);
  for (const report of reports) answers.set(report.threadId, report);
  return answers;
}

/** What the tab holds after `reply`, which answered a poll from `held`'s cursor. */
export function polled(
  held: PolledAnalysis | undefined,
  reply: PollResponse,
): PolledAnalysis {
  return {
    conversation: appended(held?.conversation, reply),
    answers: answered(held?.answers ?? new Map(), reply.subAgentReports),
    queuedTurns: reply.queuedTurns,
    moreQueuedTurns: reply.moreQueuedTurns,
    undeliveredTurns: reply.undeliveredTurns,
    subAgents: reply.subAgents,
    agentTurnGoing: reply.agentTurnGoing,
    workerNotice: reply.workerNotice,
    workspaceTip: reply.workspaceTip,
  };
}

/** What the tab holds of a sub-agent's conversation after `reply`, which answered a read from
 *  `held`'s cursor. */
export function threadRead(
  held: Conversation | undefined,
  reply: ThreadResponse,
): Conversation {
  return appended(held, reply);
}

/** How a tool call stands, as far as the tab has read. */
export type CallState =
  | { readonly kind: "returned"; readonly result: ToolResult }
  /** The last reply lists the call among those that have not returned, with what it has printed. */
  | { readonly kind: "running"; readonly output: string }
  /** The tab has not read the conversation to its end, and the call's result can be among the
   *  entries that follow. */
  | { readonly kind: "unread" }
  /** The call has no result and the last reply does not list it: the agent loop ended the call's
   *  task without a result, and no result will arrive. */
  | { readonly kind: "noResult" };

/** How the call `callId` stands in `conversation`. */
export function callState(
  conversation: Conversation,
  callId: string,
): CallState {
  const result = conversation.results.get(callId);
  if (result !== undefined) return { kind: "returned", result };
  const running = conversation.live?.runningTools.find(
    (tool) => tool.callId === callId,
  );
  if (running !== undefined) return { kind: "running", output: running.output };
  return conversation.moreEntries ? { kind: "unread" } : { kind: "noResult" };
}
