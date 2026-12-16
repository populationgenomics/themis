import {
  type AgentTurn,
  type ConversationState,
  workIsLeft,
} from "@themis/session-storage/agent-turn";
import { LeaseState } from "@themis/session-storage/contract";
import type { Subagent } from "@themis/session-storage/subagents";
import { SUBAGENT_REPORT_ENTRY_KIND } from "@themis/session-storage/subagents";
import type {
  ConversationId,
  EntryRecord,
  InboxState,
  LiveState,
} from "@themis/session-storage/transcript";
import {
  interruptDue,
  type TurnRecords,
  turnOf,
} from "../../conversation/agent-turn";
import type {
  ConversationSnapshot,
  InboundTurn,
  SessionState,
  StoredInbound,
  WorkerOutcome,
} from "../../conversation/snapshot";

// An Analysis's session storage as the fixture holds it: entries, live states, an inbox and the
// sub-agent list, in the agent loop's own shapes, with the inbound messages and the worker's state
// that the session store keeps beside them. A scripted run (./timeline.ts) writes it through the
// methods below, each of which does what the agent loop does at that point of a run, and a poll
// reads a snapshot of it through the same projection as a deployment's
// (docs/design/conversation-view.md, "Offline, the same projection drives the surface").

/** The root conversation's id, as the agent loop's library fixes it. */
export const ROOT = 1 as ConversationId;

/** A tool call as a model response asks for it. */
export interface Call {
  id: string;
  name: string;
  input: Record<string, unknown>;
}

interface ToolSlot {
  callId: string;
  name: string;
  status: "running" | "done";
  output?: string;
  entry?: number;
}

interface Live {
  run?: { taskId: number; inputs: number[]; turns: number };
  generation?: { attempt: number; message: object };
  tools?: ToolSlot[];
  runFailure?: {
    taskId: number;
    inputs: number[];
    reason: string;
    detail?: string;
  };
}

interface InboxItem {
  id: number;
  mode: "steer" | "followUp";
  content: string;
  entry?: { kind: string; data: object };
}

interface Conversation {
  entries: EntryRecord[];
  /** Undefined until the conversation's first run starts. */
  live: Live | undefined;
  inbox: InboxItem[];
}

/** What a model response ended as, beside a plain answer and a request for tools. */
export type Ending =
  | { stopReason: "aborted" }
  | { stopReason: "length" }
  | { stopReason: "error"; errorMessage: string; refusal?: true };

export class FixtureSession {
  private readonly conversations = new Map<ConversationId, Conversation>();
  private readonly subagents: Subagent[] = [];
  /** The request id of every message that was ever stored, whatever became of it. */
  private readonly appended = new Set<string>();
  private unread: StoredInbound[] = [];
  private failed: (StoredInbound & { reason: string })[] = [];
  /** No scripted worker dies, so the lease never expires. */
  private lease = LeaseState.NOT_GRANTED;
  private lastOutcome: WorkerOutcome | undefined;
  private startLimitReached = false;
  /** Whether an interrupt halts the session, as the agent loop's halt document says. */
  private halted = false;
  // One id space for every record, as the library has: an entry's id says when it was stored.
  private nextId = 2;
  private clockMs: number;

  /** `startedMs` is the time of the session's first record; each later one is a second on. */
  constructor(
    private readonly modelId: string,
    startedMs: number,
  ) {
    this.clockMs = startedMs;
  }

  // What the web tier does.

  /** Store an inbound message, as `AppendInbound` does. A second call with a stored request id
   *  stores nothing. */
  appendInbound(requestId: string, turn: InboundTurn): void {
    if (this.appended.has(requestId)) return;
    this.appended.add(requestId);
    this.unread.push({ requestId, turn });
    this.startLimitReached = false;
  }

  /** Whether a message was stored under `requestId`, unread or taken, as `FindInbound` tells. */
  holdsInbound(requestId: string): boolean {
    return this.appended.has(requestId);
  }

  /** One conversation after `cursor`, or undefined for one the session does not hold. A root
   *  conversation that no worker has created reads as empty. */
  snapshot(
    conversationId: ConversationId,
    cursor: bigint | undefined,
  ): ConversationSnapshot | undefined {
    const conversation = this.conversations.get(conversationId);
    if (conversation === undefined && conversationId !== ROOT) return undefined;
    const isParent = conversationId === ROOT;
    return {
      // A copy: the next step of the script changes what is held here.
      entries: structuredClone(
        (conversation?.entries ?? []).filter(
          (entry) => cursor === undefined || BigInt(entry.id) > cursor,
        ),
      ),
      moreEntries: false,
      live: structuredClone(conversation?.live) as LiveState | undefined,
      // A scripted run starts in a step of its own, which removes the failure of the one before.
      respondedSinceFailure: false,
      inbox:
        conversation === undefined
          ? undefined
          : (structuredClone({ items: conversation.inbox }) as InboxState),
      subagents: isParent
        ? this.subagents.map((subagent) => ({
            subagent,
            live: structuredClone(
              this.conversations.get(subagent.conversationId)?.live,
            ) as LiveState | undefined,
            respondedSinceFailure: false,
          }))
        : [],
      session: this.sessionState(),
    };
  }

  /** The state of the agent's turn, by the rule that a deployment's read applies, over what this
   *  session holds. Undefined until a worker has created the root conversation. */
  agentTurn(): AgentTurn | undefined {
    return turnOf(this.turnRecords(), this.sessionState());
  }

  /** Whether an interrupt is to be stored, by the condition that a deployment applies. */
  interruptDue(): boolean {
    return interruptDue(this.turnRecords(), this.sessionState());
  }

  private turnRecords(): TurnRecords {
    const state = (conversationId: ConversationId): ConversationState => {
      const conversation = this.conversations.get(conversationId);
      return {
        live: structuredClone(conversation?.live) as LiveState | undefined,
        inbox:
          conversation === undefined
            ? undefined
            : (structuredClone({ items: conversation.inbox }) as InboxState),
      };
    };
    return {
      // A scripted run starts in a step of its own, which removes the failure of the one before.
      coordinator: { ...state(ROOT), respondedSinceFailure: false },
      subagents: this.subagents.map((subagent) =>
        state(subagent.conversationId),
      ),
      // A scripted sub-agent's answer reaches its parent in the step that gives it (`reports`).
      tasks: [],
      halted: this.halted,
    };
  }

  private sessionState(): SessionState {
    return {
      unread: [...this.unread],
      moreUnread: false,
      failed: [...this.failed],
      leaseState: this.lease,
      lastOutcome: this.lastOutcome,
      startLimitReached: this.startLimitReached,
    };
  }

  /** The stored entries of one conversation after `cursor`, as JSON text. */
  storedEntries(
    conversationId: ConversationId,
    cursor: bigint | undefined,
  ): string[] | undefined {
    return this.snapshot(conversationId, cursor)?.entries.map((entry) =>
      JSON.stringify(entry),
    );
  }

  liveStateOf(conversationId: ConversationId): string | undefined {
    const live = this.conversations.get(conversationId)?.live;
    return live === undefined ? undefined : JSON.stringify(live);
  }

  childIds(): ConversationId[] {
    return this.subagents.map((subagent) => subagent.conversationId);
  }

  // What the session store records about workers.

  /** A worker takes the lease, which clears what the last one recorded. */
  workerStarts(): void {
    this.lease = LeaseState.LIVE;
    this.lastOutcome = undefined;
  }

  /** The worker has nothing left to run and releases the lease. */
  workerExits(outcome?: WorkerOutcome): void {
    this.lease = LeaseState.RELEASED;
    this.lastOutcome = outcome;
  }

  /** A worker ended before it took the lease, which stays as it was. */
  startFails(detail: string, limitReached: boolean): void {
    if (this.holdsLease()) {
      throw new Error("a start cannot fail while a worker holds the lease");
    }
    this.lastOutcome = { kind: "startFailed", detail };
    this.startLimitReached = limitReached;
  }

  holdsLease(): boolean {
    return this.lease === LeaseState.LIVE;
  }

  // What the agent loop does.

  /** The oldest unread message, for the loop to take. */
  nextUnread(): StoredInbound | undefined {
    return this.unread[0];
  }

  /** Acknowledge a message as failed: it is no longer unread, and the reason is kept. */
  failInbound(requestId: string, reason: string): void {
    const inbound = this.take(requestId);
    this.failed.push({ ...inbound, reason });
  }

  /** Hand an unread kickoff or steer to the conversation and acknowledge it, which ends the halt
   *  of an earlier interrupt. An idle conversation places it as a user entry and starts a run,
   *  behind the inputs that an aborted run left held. A busy one holds it in the inbox behind the
   *  current round, from which `placeHeld` places it. Returns the texts of the curator's turns
   *  that were placed. */
  deliver(requestId: string): string[] {
    const inbound = this.take(requestId);
    if (inbound.turn.kind === "interrupt") {
      throw new Error(
        `${requestId} is an interrupt, which \`interrupts\` takes`,
      );
    }
    this.halted = false;
    const root = this.conversation(ROOT);
    if (root.live?.run !== undefined) {
      root.inbox.push({
        id: this.mint(),
        mode: "steer",
        content: inbound.turn.text,
      });
      return [];
    }
    const held = this.placeHeld(ROOT);
    this.user(ROOT, inbound.turn.text);
    return [...held, inbound.turn.text];
  }

  /** Whether the conversation holds an input that the end of its round or of its run places. An
   *  input behind a run that was aborted waits for the message that starts the next run. */
  holdsInputToPlace(conversationId: ConversationId): boolean {
    const conversation = this.conversation(conversationId);
    return (
      conversation.inbox.length > 0 &&
      conversation.live?.runFailure?.reason !== "aborted"
    );
  }

  /** Place every input that the conversation holds: a curator's as a user entry, a sub-agent's
   *  report as a report entry. Returns the texts of the curator's turns among them. */
  placeHeld(conversationId: ConversationId): string[] {
    const conversation = this.conversation(conversationId);
    const turns: string[] = [];
    for (const item of conversation.inbox) {
      if (item.entry === undefined) {
        this.user(conversationId, item.content);
        turns.push(item.content);
      } else {
        this.entry(
          conversationId,
          item.entry.kind,
          this.userMessage(item.content),
          item.entry.data,
        );
        this.beginRun(conversationId);
      }
    }
    conversation.inbox = [];
    return turns;
  }

  /** A message a person sent, placed as an entry. It starts a run of an idle conversation. */
  user(conversationId: ConversationId, text: string): void {
    this.entry(conversationId, "pi.user", this.userMessage(text));
    this.beginRun(conversationId);
  }

  /** The answer the model is streaming, as far as it has come. */
  streams(conversationId: ConversationId, text: string): void {
    const live = this.beginRun(conversationId);
    live.generation = {
      attempt: 1,
      message: this.assistantMessage([{ type: "text", text }], "pending"),
    };
  }

  /** A model response that asks for tools: its text, then the calls, which start running. */
  calls(
    conversationId: ConversationId,
    text: string | undefined,
    calls: readonly Call[],
  ): void {
    const live = this.beginRun(conversationId);
    delete live.generation;
    this.entry(
      conversationId,
      "pi.assistant",
      this.assistantMessage(
        [
          ...(text === undefined ? [] : [{ type: "text", text }]),
          ...calls.map((call) => ({
            type: "toolCall",
            id: call.id,
            name: call.name,
            arguments: call.input,
          })),
        ],
        "toolUse",
      ),
    );
    live.tools = calls.map((call) => ({
      callId: call.id,
      name: call.name,
      status: "running",
    }));
    if (live.run !== undefined) live.run.turns += 1;
  }

  /** What a running call has printed so far. */
  prints(conversationId: ConversationId, callId: string, output: string): void {
    this.slot(conversationId, callId).output = output;
  }

  /** A call returns: its result is an entry, and the call stays in the live state, with that entry
   *  named, until the round ends. */
  returns(
    conversationId: ConversationId,
    callId: string,
    output: string,
    isError = false,
  ): void {
    const slot = this.slot(conversationId, callId);
    const entry = this.entry(conversationId, "pi.tool-result", {
      role: "toolResult",
      toolCallId: callId,
      toolName: slot.name,
      content: [{ type: "text", text: output }],
      isError,
      timestamp: this.clockMs,
    });
    slot.status = "done";
    slot.entry = entry.id;
    delete slot.output;
    const live = this.conversation(conversationId).live;
    if (live?.tools?.every((each) => each.status === "done")) {
      delete live.tools;
    }
  }

  /** The model's final answer: the run ends, unless the conversation holds an input, which the
   *  next run takes. */
  answers(conversationId: ConversationId, text: string): void {
    this.entry(
      conversationId,
      "pi.assistant",
      this.assistantMessage([{ type: "text", text }], "stop"),
    );
    this.conversation(conversationId).live = {};
  }

  /** A model response of text alone that the run goes on after. */
  says(conversationId: ConversationId, text: string): void {
    delete this.beginRun(conversationId).generation;
    this.entry(
      conversationId,
      "pi.assistant",
      this.assistantMessage([{ type: "text", text }], "stop"),
    );
  }

  /** Whether calls of the conversation's current round are still running. */
  inRound(conversationId: ConversationId): boolean {
    return this.conversation(conversationId).live?.tools !== undefined;
  }

  /** A model response that ended without an answer, with what had arrived of it. A failed or a
   *  refused response ends the run when `endsRun` says so, and is retried otherwise. */
  ends(
    conversationId: ConversationId,
    text: string | undefined,
    ending: Ending,
    endsRun: boolean,
  ): void {
    const conversation = this.conversation(conversationId);
    const run = conversation.live?.run;
    this.entry(conversationId, "pi.assistant", {
      ...this.assistantMessage(
        text === undefined ? [] : [{ type: "text", text }],
        ending.stopReason,
      ),
      ...(ending.stopReason === "error"
        ? {
            errorMessage: ending.errorMessage,
            ...(ending.refusal ? { rawStopReason: "refusal" } : {}),
          }
        : {}),
    });
    if (!endsRun) {
      delete conversation.live?.generation;
      return;
    }
    conversation.live = {
      runFailure: {
        taskId: run?.taskId ?? this.mint(),
        inputs: run?.inputs ?? [],
        reason: ending.stopReason === "aborted" ? "aborted" : "model_error",
        ...(ending.stopReason === "error"
          ? { detail: ending.errorMessage }
          : {}),
      },
    };
  }

  /** Take an unread interrupt and acknowledge it, as the agent loop does: it halts the session
   *  where work of the agent's turn is left, and aborts every run. No message counts as unread
   *  for it: those in front of the interrupt were taken before it, and one behind it is not the
   *  interrupt's to stop. */
  interrupts(requestId: string): void {
    const inbound = this.take(requestId);
    if (inbound.turn.kind !== "interrupt") {
      throw new Error(`${requestId} is no interrupt`);
    }
    if (
      workIsLeft({ ...this.turnRecords(), unread: [], unlistedUnread: false })
    )
      this.halted = true;
    for (const conversationId of this.running()) this.aborts(conversationId);
  }

  /** Abort the conversation's run, as an interrupt or the coordinator's stop of a sub-agent does:
   *  what was streamed of an answer is kept as an aborted response, each running call ends with an
   *  error result, and the inputs held behind the run stay held. Nothing happens to a conversation
   *  without a run. */
  aborts(conversationId: ConversationId): void {
    const conversation = this.conversations.get(conversationId);
    const live = conversation?.live;
    if (conversation === undefined || live?.run === undefined) return;
    for (const slot of live.tools ?? []) {
      if (slot.status === "running") {
        this.returns(
          conversationId,
          slot.callId,
          "The call was interrupted before it returned.",
          true,
        );
      }
    }
    const streamed = (
      live.generation?.message as { content?: { text?: string }[] } | undefined
    )?.content?.[0]?.text;
    this.ends(conversationId, streamed, { stopReason: "aborted" }, true);
  }

  /** The conversations that have a run. */
  running(): ConversationId[] {
    return [...this.conversations]
      .filter(([, conversation]) => conversation.live?.run !== undefined)
      .map(([id]) => id);
  }

  /** Start a sub-agent from the tool call `callId` of the root conversation: its conversation is
   *  created with the brief as its first message, and its first run begins. */
  startsSubagent(callId: string, name: string, brief: string): ConversationId {
    const conversationId = this.mint() as ConversationId;
    this.subagents.push({ name, callId, conversationId, brief });
    this.returns(ROOT, callId, `Started ${name}.`);
    this.user(conversationId, brief);
    return conversationId;
  }

  /** A sub-agent's answer reaches its parent: held behind the parent's run where it has one, and
   *  placed at once where it is idle. */
  reports(conversationId: ConversationId, answer: string): void {
    const name = this.subagents.find(
      (subagent) => subagent.conversationId === conversationId,
    )?.name;
    const root = this.conversation(ROOT);
    root.inbox.push({
      id: this.mint(),
      mode: "followUp",
      content: `[sub-agent ${name} answered] ${answer}`,
      entry: {
        kind: SUBAGENT_REPORT_ENTRY_KIND,
        data: { conversationId, answer },
      },
    });
    if (root.live?.run === undefined) this.placeHeld(ROOT);
  }

  /** A compaction of the conversation, with the summary the model is sent from here on. */
  compacts(conversationId: ConversationId, summary: string): void {
    this.entry(conversationId, "pi.compaction", this.userMessage(summary), {
      reason: "threshold",
    });
  }

  private take(requestId: string): StoredInbound {
    const inbound = this.unread.find((each) => each.requestId === requestId);
    if (inbound === undefined) {
      throw new Error(`no unread message ${requestId}`);
    }
    this.unread = this.unread.filter((each) => each !== inbound);
    return inbound;
  }

  private conversation(conversationId: ConversationId): Conversation {
    let conversation = this.conversations.get(conversationId);
    if (conversation === undefined) {
      conversation = {
        entries: [],
        live: undefined,
        inbox: [],
      };
      this.conversations.set(conversationId, conversation);
    }
    return conversation;
  }

  private beginRun(conversationId: ConversationId): Live {
    const conversation = this.conversation(conversationId);
    if (conversation.live?.run === undefined) {
      conversation.live = {
        run: { taskId: this.mint(), inputs: [this.mint()], turns: 0 },
      };
    }
    return conversation.live;
  }

  private slot(conversationId: ConversationId, callId: string): ToolSlot {
    const slot = this.conversation(conversationId).live?.tools?.find(
      (each) => each.callId === callId,
    );
    if (slot === undefined) {
      throw new Error(`call ${callId} is not in the current round`);
    }
    return slot;
  }

  private mint(): number {
    this.nextId += 1;
    return this.nextId;
  }

  private entry(
    conversationId: ConversationId,
    kind: string,
    message: object,
    data?: object,
  ): EntryRecord {
    this.clockMs += 1000;
    const entry = {
      id: this.mint(),
      conversationId,
      kind,
      model: [{ ...message, timestamp: this.clockMs }],
      ...(data === undefined ? {} : { data }),
    } as unknown as EntryRecord;
    this.conversation(conversationId).entries.push(entry);
    return entry;
  }

  private userMessage(text: string): object {
    return { role: "user", content: text };
  }

  private assistantMessage(content: object[], stopReason: string): object {
    return {
      role: "assistant",
      content,
      api: "fixture",
      provider: "fixture",
      model: this.modelId,
      usage: {
        input: 0,
        output: 0,
        cacheRead: 0,
        cacheWrite: 0,
        totalTokens: 0,
        cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 },
      },
      stopReason,
      timestamp: this.clockMs,
    };
  }
}
