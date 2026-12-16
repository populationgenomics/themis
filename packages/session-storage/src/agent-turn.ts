/**
 * The agent's turn in an Analysis: whether it is going, and how it ended
 * (docs/design/agent-runtime.md, "The agent's turn").
 *
 * One message of a curator can take several runs of the coordinating conversation, because each
 * sub-agent's report starts another. Between two of these runs the coordinating conversation has
 * no run, and the agent is still at work. `agentTurn` therefore reads the session as a whole: the
 * live state and the inbox of every conversation, the tasks that carry a sub-agent's report, and
 * the messages that wait for a worker. It is a function of one snapshot of these records and
 * reads no clock and no lease. The end of the turn says nothing about the workspace, which the
 * worker pushes afterwards.
 *
 * Whether an interrupt stopped the agent is known where the harness takes the interrupt: work of
 * the turn is left at that moment (`workIsLeft`), or none is. Pi's records do not say it
 * afterwards. The harness therefore halts the session in a document of its own when an interrupt
 * finds work left, and the harness and `agentTurn` both read that document. Its address and shape
 * are defined once, here. The harness passes `HALT_DOCUMENT` to Pi's `defineDoc` with
 * `initial: initialHalt` and a `checkpointWhen` of its own choice.
 *
 * The records were written by a harness. They are read as Pi's types, and nothing here checks
 * their fields. This module loads nothing of Pi at run time.
 */

import type { MessageInitShape } from "@bufbuild/protobuf";
import type {
  ConversationId,
  DocumentAddress,
  InboxState,
  LiveState,
} from "@earendil-works/pi-durable";
import type { ReadTranscriptRequest_TaskReadSchema } from "./gen/themis/rpc/session_store_pb";
import { SUBAGENT_REPORTER_TASK_KIND } from "./subagents";
import {
  documentAddressKey,
  type HeldDocuments,
  type StoredTask,
} from "./transcript";

/** The statuses of a task that can still run. Its outcome is decided in every other status. */
const AT_WORK = ["pending", "running", "waiting", "sleeping"] as const;

/**
 * The tasks that carry a sub-agent's report and can still run: the `tasks` of a
 * `ReadTranscriptRequest` whose reply `agentTurn` is to read, and what a harness scans its stored
 * tasks for.
 */
export const REPORTERS_AT_WORK = {
  kind: SUBAGENT_REPORTER_TASK_KIND,
  statuses: [...AT_WORK],
} satisfies MessageInitShape<typeof ReadTranscriptRequest_TaskReadSchema>;

const liveAddress = (conversationId: ConversationId): DocumentAddress => ({
  kind: "pi.live",
  scope: { kind: "conversation", conversationId },
});

const inboxAddress = (conversationId: ConversationId): DocumentAddress => ({
  kind: "pi.inbox",
  scope: { kind: "conversation", conversationId },
});

/**
 * The documents of a conversation that `agentTurn` reads. A reader asks for them for the
 * coordinating conversation and for the conversation of every sub-agent.
 */
export function turnDocuments(
  conversationId: ConversationId,
): DocumentAddress[] {
  return [liveAddress(conversationId), inboxAddress(conversationId)];
}

/** One conversation as `workIsLeft` and `agentTurn` read it. */
export type ConversationState = {
  /**
   * The value of the conversation's live state document. Pi writes the document in the commit
   * that creates a conversation, so it is undefined only while the conversation does not exist.
   */
  readonly live: LiveState | undefined;
  /** The value of the conversation's inbox document. Undefined while it has none. */
  readonly inbox: InboxState | undefined;
};

/** The state of conversation `conversationId` among the documents that a reader holds. */
export function conversationState(
  documents: HeldDocuments,
  conversationId: ConversationId,
): ConversationState {
  const held = (address: DocumentAddress) =>
    documents.get(documentAddressKey(address))?.value;
  return {
    live: held(liveAddress(conversationId)) as LiveState | undefined,
    inbox: held(inboxAddress(conversationId)) as InboxState | undefined,
  };
}

/** Where the halt document is stored: one for the session, in the session's scope. */
export const HALT_DOCUMENT = {
  kind: "themis.halt",
  version: 1,
  scope: "session",
} as const;

/** The address of the session's halt document. */
export const HALT_ADDRESS: DocumentAddress = {
  kind: HALT_DOCUMENT.kind,
  scope: { kind: "session" },
};

/**
 * The document's value. `halted` says that an interrupt stopped work of the agent's turn. The
 * harness sets it where it takes an interrupt while work is left (`workIsLeft`), in a commit
 * before the one in which Pi applies the abort, and unsets it in the commit that hands a kickoff
 * or a steer to Pi. An interrupt that finds no work left changes nothing. While it is set, the
 * turn has ended as stopped, and the harness starts no run for what waits behind a run that Pi's
 * scheduler ended (`harnessContinues`), so what the interrupt left queued waits for the curator's
 * next message.
 */
export type HaltState = { halted: boolean };

/** The value of a session in which no interrupt has stopped work. */
export const initialHalt = (): HaltState => ({ halted: false });

/**
 * Whether an interrupt halts the session, among the documents that a reader holds. A session
 * without the document has its initial value.
 */
export function sessionHalted(documents: HeldDocuments): boolean {
  const held = documents.get(documentAddressKey(HALT_ADDRESS));
  const state = held === undefined ? initialHalt() : (held.value as HaltState);
  return state.halted;
}

/** The kind of an inbound message that the web tier stored for the harness. */
export type InboundKind = "kickoff" | "steer" | "interrupt";

/** What `workIsLeft` reads, all of one snapshot of the session's storage. */
export type WorkSnapshot = {
  /** The coordinating conversation, which is the session's root conversation. */
  readonly coordinator: ConversationState;
  /** The conversation of every sub-agent that the coordinating conversation has started. */
  readonly subagents: readonly ConversationState[];
  /** The tasks that a read with `REPORTERS_AT_WORK` returned. */
  readonly tasks: readonly StoredTask[];
  /** The kinds of the inbound messages that no worker has taken, oldest first. */
  readonly unread: readonly InboundKind[];
  /**
   * Whether a message waits that `unread` does not list, because the read that filled the
   * snapshot left it out. Such a message is newer than every listed one, and its kind is not
   * known. It counts as work, since it may be a kickoff or a steer.
   */
  readonly unlistedUnread: boolean;
  /** Whether an interrupt halts the session (`sessionHalted`). */
  readonly halted: boolean;
};

/** What `agentTurn` reads, all of one snapshot of the session's storage. */
export type AgentTurnSnapshot = WorkSnapshot & {
  readonly coordinator: {
    /**
     * Whether a run after the one of the live state's `runFailure` has stored a model response. Pi keeps the
     * failure of a run in the live state where that run's own commit started the next run from
     * the inputs queued behind it, also after the next run has answered. The live state then
     * reads the same as after a failed run that nothing followed, and the entries tell the two
     * apart. False where the live state keeps no failure.
     */
    readonly respondedSinceFailure: boolean;
  };
  /** The reason with which the harness acknowledged the Analysis's kickoff as failed. Undefined where it did not. */
  readonly kickoffFailure: string | undefined;
  /**
   * Whether the session store has stopped starting workers for the session
   * (`ReadTranscriptResponse.startLimitReached`). A new inbound message has it start one again,
   * and a reply read after that message was stored no longer says so.
   */
  readonly startsGivenUp: boolean;
};

/** How the agent's turn ended. */
export type AgentTurnEnd =
  /** The coordinating conversation's newest run ended with an answer. */
  | { readonly kind: "answered" }
  /**
   * An interrupt stopped the agent: work of the turn was left when the harness took it, and it
   * halts the session. What is queued waits for the curator's next message.
   */
  | { readonly kind: "stopped" }
  /**
   * The turn ended without an answer, and no interrupt stopped it: the coordinating conversation's
   * newest run ended so, and no work of the turn is left. `reason` and `detail` are those of the
   * run's failure in the live state, in Pi's vocabulary (`RunFailureReason`).
   */
  | {
      readonly kind: "failed";
      readonly cause: "run_failed";
      readonly reason: string;
      readonly detail?: string;
    }
  /**
   * The turn ended without an answer, and no interrupt stopped it: the session store has stopped
   * starting workers while work of the turn was left, after a run had taken the Analysis's first
   * message up.
   */
  | { readonly kind: "failed"; readonly cause: "start_given_up" }
  /**
   * No run took the Analysis's first message up, because the session store has stopped starting
   * workers while the message waits.
   */
  | { readonly kind: "not_started"; readonly cause: "start_given_up" }
  /**
   * No run took the Analysis's first message up, because the harness acknowledged the message as
   * failed, for `reason`.
   */
  | {
      readonly kind: "not_started";
      readonly cause: "kickoff_failed";
      readonly reason: string;
    };

export type AgentTurn =
  | { readonly state: "going" }
  | ({ readonly state: "ended" } & AgentTurnEnd);

/**
 * The reasons with which Pi's scheduler ends a run whose task threw, or which no definition can
 * take. Pi leaves the queue behind such a run as it is, and the harness starts a run for it.
 */
const ENDED_BY_THE_SCHEDULER: ReadonlySet<string> = new Set([
  "faulted",
  "orphaned",
]);

/**
 * Whether the harness starts a run for what waits in the conversation's inbox, without a new
 * input, in a session that no interrupt halts: the conversation has no run, its newest run was
 * ended by Pi's scheduler, and an input is queued behind it. A queued write is no input and
 * starts no run.
 *
 * A run that fails in another way starts its successor in its own commit, so it leaves no queue
 * without a run. A run that was aborted keeps the inputs that an abort does not withdraw, and
 * they wait for the next input to the conversation.
 */
export function harnessContinues({ live, inbox }: ConversationState): boolean {
  const failure = live?.runFailure;
  return (
    live?.run === undefined &&
    failure !== undefined &&
    ENDED_BY_THE_SCHEDULER.has(failure.reason) &&
    (inbox?.items.some((item) => item.mode !== "write") ?? false)
  );
}

/** Whether the task carries a sub-agent's report that it has not handed over. */
function carriesReport(task: StoredTask): boolean {
  return (
    task.kind === SUBAGENT_REPORTER_TASK_KIND &&
    (AT_WORK as readonly string[]).includes(task.state.status)
  );
}

/**
 * Whether work of the agent's turn is left in the session of `snapshot`. One of these holds:
 *
 * - A conversation has a run. No lease is read, so a run that a dead worker left counts.
 * - A sub-agent's report is on its way: the report starts a run of the coordinating conversation.
 * - An input waits behind a run that the harness continues past (`harnessContinues`), and no
 *   interrupt halts the session.
 * - A kickoff or a steer waits for a worker. An interrupt that waits is no work of the agent. A
 *   message that the snapshot does not list (`unlistedUnread`) may be a kickoff or a steer, so it
 *   counts as one.
 *
 * It says nothing about whether a worker comes for the work (`AgentTurnSnapshot.startsGivenUp`).
 * Work that is left is what an interrupt stops: the harness halts the session where an interrupt
 * finds work left, and the web tier has an interrupt stored only while work is left (`stopIsDue`).
 */
export function workIsLeft(snapshot: WorkSnapshot): boolean {
  const conversations = [snapshot.coordinator, ...snapshot.subagents];
  return (
    conversations.some(({ live }) => live?.run !== undefined) ||
    snapshot.tasks.some(carriesReport) ||
    (!snapshot.halted && conversations.some(harnessContinues)) ||
    snapshot.unread.some((kind) => kind !== "interrupt") ||
    snapshot.unlistedUnread
  );
}

/**
 * Whether a stop that a curator asks for is to be stored as an interrupt in the session of
 * `snapshot`: work of the agent's turn is left (`workIsLeft`), and the newest message that waits
 * is no interrupt.
 *
 * The harness takes the waiting messages in their order. An interrupt that waits therefore stops
 * the work of every message in front of it, and nothing of the run that a kickoff or a steer
 * behind it starts. Where the newest waiting message is an interrupt, it stops all that is left,
 * and another one would start a worker for nothing. A message that the snapshot does not list
 * (`unlistedUnread`) is newer than every listed one and counts as a kickoff or a steer, as in
 * `workIsLeft`.
 *
 * Work that is left counts also where the session store has given the starts up and the turn has
 * ended with that: the interrupt is a new message, which has a worker started, and that worker
 * stops the work.
 */
export function stopIsDue(snapshot: WorkSnapshot): boolean {
  const interruptWaitsLast =
    !snapshot.unlistedUnread && snapshot.unread.at(-1) === "interrupt";
  return workIsLeft(snapshot) && !interruptWaitsLast;
}

/**
 * The state of the agent's turn in the session of `snapshot`.
 *
 * The turn is going while work is left (`workIsLeft`) and the session store still starts a worker
 * for it. Where the session store has given the starts up, no worker comes before the curator's
 * next message, so the work that is left ends the turn, with the given-up starts as the cause.
 *
 * With no work left the turn has ended, as `AgentTurnEnd` says, and a start that the session
 * store gave up afterwards changes nothing of that. It has ended as stopped exactly where an
 * interrupt halts the session, whatever the coordinating conversation's newest run had come to.
 * Otherwise the ending is what that run came to, also where an interrupt arrived afterwards and
 * found no work left. Undefined while the agent has no turn: the Analysis's first message is not
 * stored, so the coordinating conversation does not exist and nothing waits.
 */
export function agentTurn(snapshot: AgentTurnSnapshot): AgentTurn | undefined {
  const { coordinator } = snapshot;
  const workLeft = workIsLeft(snapshot);
  if (workLeft && !snapshot.startsGivenUp) return { state: "going" };
  if (snapshot.kickoffFailure !== undefined) {
    return {
      state: "ended",
      kind: "not_started",
      cause: "kickoff_failed",
      reason: snapshot.kickoffFailure,
    };
  }
  if (workLeft) {
    const kickoffTakenUp = !snapshot.unread.includes("kickoff");
    return {
      state: "ended",
      kind: kickoffTakenUp ? "failed" : "not_started",
      cause: "start_given_up",
    };
  }
  if (coordinator.live === undefined) return undefined;
  if (snapshot.halted) return { state: "ended", kind: "stopped" };
  const failure = coordinator.live.runFailure;
  if (failure === undefined || coordinator.respondedSinceFailure) {
    return { state: "ended", kind: "answered" };
  }
  return {
    state: "ended",
    kind: "failed",
    cause: "run_failed",
    reason: failure.reason,
    ...(failure.detail === undefined ? {} : { detail: failure.detail }),
  };
}
