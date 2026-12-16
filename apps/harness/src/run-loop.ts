/**
 * The harness's loop around Pi: it opens the session storage, hands inbound messages to Pi, and
 * ends the execution when nothing is left to run (docs/design/session-store.md §"Inbound messages"
 * and §"How a worker exits").
 *
 * One pass of `serve` holds the storage open. It reads the unread inbound messages through the
 * hatch, hands each to Pi under the message's request id, and acknowledges it once Pi has stored
 * it. When Pi reports nothing runnable and no timer that is near, the pass closes the storage, and
 * `runLoop` calls `Idle` with the earliest timer. The worker answers that the lease is released,
 * and the loop ends, or that a message arrived, and the loop serves again.
 */

import { create } from "@bufbuild/protobuf";
import { timestampFromMs } from "@bufbuild/protobuf/wkt";
import { type Client, Code, ConnectError } from "@connectrpc/connect";
import type { Context } from "@earendil-works/chord/context";
import type { Models, ModelThinkingLevel } from "@earendil-works/pi-ai";
import {
  type Conversation,
  ConversationBusy,
  type ConversationId,
  defineDoc,
  Harness,
  type HarnessSettings,
  InboxDoc,
  LiveDoc,
  type RegistryReader,
  type Report,
  ROOT_CONVERSATION_ID,
  type SetTimer,
  type SubmissionDraft,
  type Tx,
} from "@earendil-works/pi-durable";
import type { TelemetryContext } from "@earendil-works/pi-telemetry";
import {
  SessionStorage,
  type SessionStoreClient,
} from "@themis/session-storage";
import {
  type ConversationState,
  HALT_DOCUMENT,
  type HaltState,
  harnessContinues,
  initialHalt,
  REPORTERS_AT_WORK,
  type WorkSnapshot,
  workIsLeft,
} from "@themis/session-storage/agent-turn";
import type {
  Inbound,
  InboundMessage_Kickoff,
  SessionStore,
} from "@themis/session-storage/contract";
import {
  authoredCode,
  isKickoffEffort,
  type KickoffEffort,
} from "@themis/session-storage/inbound";
import { HOUR_LONG_CACHE } from "./agent/cache-lifetime";
import type { HarnessHostClient } from "./agent/tools";
import {
  IdleRequestSchema,
  IdleResponse_Answer,
} from "./gen/themis/harness/rpc/harness_host_pb";
import { COMMIT_BYTE_BUDGET } from "./limits";
import { PROVIDER } from "./models";
import { type Build, recordBuild } from "./provenance";
import { reportersIn, SubagentsDoc } from "./subagents";

/** The storage rpcs that Pi's storage calls, and the two by which the harness takes up inbound messages. */
export type HatchSessionStore = SessionStoreClient &
  Pick<Client<typeof SessionStore>, "readInbound" | "ackInbound">;

/** How often the harness asks for inbound messages while it serves. */
export const POLL_INTERVAL_MS = 1_000;

/**
 * The longest sleep of a task that the harness waits out in its own process. An execution takes
 * minutes to start and to restore the workspace, so ending this one for a shorter sleep would
 * delay the task by more than the sleep. Pi's own sleeps are the pauses before a model request is
 * sent again, which last up to a minute.
 */
export const TIMER_FLOOR_MS = 5 * 60_000;

/** The effort of a conversation whose kickoff states none. */
export const DEFAULT_EFFORT: KickoffEffort = "high";

/**
 * The settings in which the harness differs from Pi's defaults.
 *
 * A run that fails starts the next run with the inputs that were queued behind it, as a run that
 * ends with an answer does. Pi's default leaves them queued until a further input arrives, which
 * would leave an acknowledged message of a curator unanswered and a message to a sub-agent
 * unsettled.
 *
 * The end of a run places every follow-up that waits, where Pi's default places the oldest. The
 * only follow-ups are the sub-agents' reports, so the reports that wait behind a run of the
 * coordinating agent reach it together in its next run. A curator's message and a message to a
 * sub-agent are steers, which this setting does not change.
 *
 * The cache markers of a model request live an hour, where pi-ai's default is five minutes. The
 * setting holds for every conversation, and a sub-agent's requests are changed back to five
 * minutes on their way out (`agent/cache-lifetime.ts`).
 */
export const AGENT_SETTINGS: HarnessSettings = {
  afterFailedRun: "continue",
  followUpMode: "all",
  stream: HOUR_LONG_CACHE,
};

const UNKNOWN_MODEL =
  "This deployment's agent does not know the model that the Analysis was created with.";
const UNKNOWN_EFFORT =
  "This deployment's agent does not know the effort level that the Analysis was created with.";
const UNKNOWN_KIND =
  "This deployment's agent does not know this kind of message.";
const NO_CONVERSATION =
  "The Analysis has no conversation that this message could join: its first message did not start one.";

/** Time as the loop and Pi read it, and the timers both arm. */
export type Clock = {
  now(): number;
  setTimer: SetTimer;
};

export type RunLoopOptions = {
  readonly sessionStore: HatchSessionStore;
  readonly host: HarnessHostClient;
  readonly models: Models;
  /** The agent's extensions, installed. */
  readonly registry: RegistryReader;
  /** What this harness was built from, recorded in the session when it differs from the last record. */
  readonly build: Build;
  /** Settings over `AGENT_SETTINGS`, for a test. */
  readonly settings?: HarnessSettings;
  readonly telemetry?: TelemetryContext;
  /** Sends what the telemetry pipeline holds. Called before each `Idle`, while the hatch still serves. */
  readonly flushTelemetry?: () => Promise<void>;
  readonly clock: Clock;
  /** How often the loop asks for inbound messages while it serves (`POLL_INTERVAL_MS`). */
  readonly pollIntervalMs: number;
  /** The longest sleep of a task that the loop waits out in its own process (`TIMER_FLOOR_MS`). */
  readonly timerFloorMs: number;
  /** Aborted when the process is told to stop. The loop then closes Pi and returns. */
  readonly terminated: AbortSignal;
  readonly context: Context;
  /** A line for the job's log. */
  readonly log: (line: string) => void;
};

/** How the loop ended: the worker released the lease, or the process was told to stop. */
export type RunLoopEnd = "released" | "terminated";

/**
 * The worker no longer holds the lease: it answered `Idle` so, or the session store answered an
 * acknowledgement that the claim's epoch holds no lease on the session.
 */
export class LeaseLost extends Error {
  constructor(cause: unknown) {
    super("The worker no longer holds the writer lease", { cause });
    this.name = "LeaseLost";
  }
}

/**
 * The worker answered `Idle` that its execution is ending without a release of the lease: a cause
 * of its own is ending it, or the session store gave the release no answer.
 */
export class ExecutionEnding extends Error {
  constructor(cause: unknown) {
    super("The worker is ending the execution without a release of the lease", {
      cause,
    });
    this.name = "ExecutionEnding";
  }
}

/** Pi closed itself after an error of its storage, which is `cause`. */
export class SessionEndedByFailure extends Error {
  constructor(cause: unknown) {
    super("Pi's session failed", { cause });
    this.name = "SessionEndedByFailure";
  }
}

/** A resolver that can be replaced, for a wait that several events may end. */
class Signal {
  #resolve: (() => void) | undefined;

  next(): Promise<void> {
    return new Promise((resolve) => {
      this.#resolve = resolve;
    });
  }

  raise(): void {
    this.#resolve?.();
    this.#resolve = undefined;
  }
}

/** Whether the session store itself wrote the status, which is then its answer and no fault of the path to it. */
function isAnswer(error: unknown): boolean {
  return authoredCode(error) !== undefined;
}

function describe(error: unknown): string {
  return error instanceof Error
    ? `${error.name}: ${error.message}`
    : String(error);
}

/**
 * Whether an interrupt halts the session: set by an interrupt that finds work of the agent's turn
 * left, until a kickoff or a steer has reached Pi. While it is set, no queue behind an ended run
 * is continued, so what the interrupt left queued waits for the curator's next message. It is
 * stored, so the harness that follows a dead one continues nothing that the curator stopped, and
 * a reader of the session sees that the curator stopped the agent
 * (`@themis/session-storage/agent-turn`).
 */
const HaltDoc = defineDoc<HaltState>({
  ...HALT_DOCUMENT,
  initial: initialHalt,
  // The value is one flag, so a base is no larger than a delta.
  checkpointWhen: () => true,
});

type Served =
  /** Nothing is runnable. `timerAt` is the earliest sleep that is not near, if a task sleeps. */
  | { readonly kind: "idle"; readonly timerAt: number | undefined }
  | { readonly kind: "terminated" };

/** One open of the session storage: Pi over it, served until nothing is left to run. */
async function serve(options: RunLoopOptions): Promise<Served> {
  const { sessionStore, clock, context, log, terminated } = options;
  const woken = new Signal();
  const storage = await SessionStorage.open(sessionStore, {
    commitByteBudget: COMMIT_BYTE_BUDGET,
  });
  const opened = await Harness.open(
    storage,
    {
      models: options.models,
      registry: options.registry,
      settings: { ...AGENT_SETTINGS, ...options.settings },
      telemetry: options.telemetry,
      now: clock.now,
      // No `onWake`: Pi then arms the timer of a sleeping task itself, on `setTimer`, and reads its
      // clock again when the timer fires.
      setTimer: clock.setTimer,
      onReport: (report) => log(reported(report)),
    },
    context,
  );
  // Set when Pi closed itself after an error of its storage.
  const ended: { failure?: { readonly error: unknown } } = {};
  void opened.closed.then((end) => {
    if (end.kind === "failed") ended.failure = { error: end.error };
    woken.raise();
  });
  const stop = () => woken.raise();
  terminated.addEventListener("abort", stop, { once: true });

  // A close stores what Pi still holds, and writes the tasks it stops back as pending. Where that
  // write fails, the session is not in the state that an `Idle` or a clean exit would claim.
  const close = async (): Promise<void> => {
    await opened.close(context);
    const end = await opened.closed;
    if (end.kind === "failed") throw new SessionEndedByFailure(end.error);
  };

  try {
    await recordBuild(opened, options.build, clock.now(), context);
    opened.resume();
    for (;;) {
      if (ended.failure !== undefined) {
        throw new SessionEndedByFailure(ended.failure.error);
      }
      if (terminated.aborted) {
        await close();
        return { kind: "terminated" };
      }
      const waiting = woken.next();
      const taken = await takeInbound(opened, options);
      if (taken === "delivered") continue;
      const wake = opened.wake();
      const near =
        wake.at !== undefined && wake.at - clock.now() <= options.timerFloorMs;
      if (taken === "none" && !wake.active && !near) {
        if (await continueBehindEndedRuns(opened, context)) continue;
        await close();
        return { kind: "idle", timerAt: wake.at };
      }
      let cancelPoll: (() => void) | undefined;
      const polled = new Promise<void>((resolve) => {
        cancelPoll = clock.setTimer(resolve, options.pollIntervalMs, {
          background: false,
        });
      });
      await Promise.race([waiting, polled]);
      cancelPoll?.();
    }
  } catch (error) {
    // A close writes the tasks it stops back as pending, so that the next harness counts no
    // restart for them. After a failure of Pi's own, the close finds Pi closed and does nothing.
    await opened.close(context).catch(() => {});
    throw error;
  } finally {
    terminated.removeEventListener("abort", stop);
  }
}

/**
 * Start a run for the messages that wait behind a run which Pi's scheduler ended, in the root
 * conversation and in each sub-agent's, unless an interrupt halts the session. Returns whether a
 * conversation was continued.
 *
 * `afterFailedRun` covers a run that its own task ends. A run whose task threw, or which no
 * definition can take, is ended by the scheduler, and its queue stays as it is. Nothing would
 * then take the queue up: a curator's message stays unanswered, and a message to a sub-agent is
 * never settled, so the sub-agent counts as at work and reports nothing. A continue places what
 * waits and starts a run. The start removes the record of the ended run, so one ended run is
 * continued once, and a run that ends the same way again has nothing left behind it.
 */
async function continueBehindEndedRuns(
  harness: Harness,
  context: Context,
): Promise<boolean> {
  const halt = (await harness.snapshot(HaltDoc, context)) ?? initialHalt();
  if (halt.halted) return false;
  const listed = await harness.snapshot(
    SubagentsDoc,
    ROOT_CONVERSATION_ID,
    context,
  );
  const conversations = [
    ROOT_CONVERSATION_ID,
    ...(listed?.subagents ?? []).map((subagent) => subagent.conversationId),
  ];
  let continued = false;
  for (const id of conversations) {
    const live = await harness.snapshot(LiveDoc, id, context);
    const inbox = await harness.snapshot(InboxDoc, id, context);
    if (!harnessContinues({ live, inbox })) continue;
    const conversation = await harness.conversation(id, context);
    if (conversation === undefined) {
      throw new Error(`The conversation ${id} has a queue and is gone`);
    }
    try {
      await conversation.submit({ type: "continue" }, context);
    } catch (error) {
      // An input that arrived meanwhile has started the run, with what waited.
      if (!(error instanceof ConversationBusy)) throw error;
    }
    continued = true;
  }
  return continued;
}

function reported(report: Report): string {
  return `Pi reported ${report.kind}: ${describe(report.error).slice(0, 500)}`;
}

/**
 * The unread inbound messages, oldest first, or nothing when the session store gave no answer. A
 * read that fails on the way is tried again at the next poll. A status that the session store
 * wrote is its answer, and it is thrown.
 */
async function unreadInbound(
  sessionStore: HatchSessionStore,
  log: (line: string) => void,
): Promise<Inbound[] | undefined> {
  try {
    return (await sessionStore.readInbound({})).messages;
  } catch (error) {
    if (isAnswer(error) || !(error instanceof ConnectError)) throw error;
    log(`The inbound messages could not be read: ${describe(error)}`);
    return undefined;
  }
}

/**
 * What one read of the inbound messages came to.
 *
 * - `none`: the session store answered that no message waits.
 * - `delivered`: every message of the read was handed to Pi, and none of them is unread any more.
 * - `unsettled`: the read or an acknowledgement got no answer, so a message may wait.
 */
type Taken = "none" | "delivered" | "unsettled";

/**
 * Read the unread inbound messages and hand each to Pi, oldest first.
 *
 * The messages after one whose acknowledgement got no answer are left for the next read, which
 * returns that message again in front of them. An interrupt is therefore never applied after a
 * message that was sent behind it.
 */
async function takeInbound(
  harness: Harness,
  options: RunLoopOptions,
): Promise<Taken> {
  const unread = await unreadInbound(options.sessionStore, options.log);
  if (unread === undefined) return "unsettled";
  for (const inbound of unread) {
    if (!(await deliver(harness, inbound, options))) return "unsettled";
  }
  return unread.length === 0 ? "none" : "delivered";
}

/**
 * Acknowledge an inbound message as delivered, or as failed for the reason `failedBecause`.
 * Returns whether the message is acknowledged in the session store, and false when the call got
 * no answer.
 *
 * Throws `LeaseLost` when the session store answers that the claim's epoch holds no lease on the
 * session. Any other status that the session store wrote is thrown as it is. One of them is that
 * the session has no message with the request id: a read returned the message, so the stored rows
 * are at fault, and the loop does not go on over them.
 */
async function acknowledge(
  sessionStore: HatchSessionStore,
  requestId: string,
  failedBecause: string | undefined,
  log: (line: string) => void,
): Promise<boolean> {
  try {
    await sessionStore.ackInbound({
      requestId,
      result:
        failedBecause === undefined
          ? { case: "delivered", value: {} }
          : { case: "failed", value: { reason: failedBecause } },
    });
    return true;
  } catch (error) {
    const answer = authoredCode(error);
    if (answer === Code.FailedPrecondition) throw new LeaseLost(error);
    if (answer === Code.AlreadyExists) {
      // The stored acknowledgement stays, and no read returns the message again.
      const result = failedBecause === undefined ? "delivered" : "failed";
      log(
        `The inbound message ${requestId} is already acknowledged with another result than ${result}: ${describe(error)}`,
      );
      return true;
    }
    if (answer !== undefined || !(error instanceof ConnectError)) throw error;
    // The message stays unread. The next poll reads it again and hands it over under the same
    // request id, which Pi recognises, and acknowledges it then.
    log(`An inbound message could not be acknowledged: ${describe(error)}`);
    return false;
  }
}

/**
 * Hand one inbound message to Pi, and acknowledge it once Pi has stored what came of it. Returns
 * whether the message is acknowledged, and false when the acknowledgement got no answer.
 */
async function deliver(
  harness: Harness,
  inbound: Inbound,
  options: RunLoopOptions,
): Promise<boolean> {
  const { context, sessionStore, log } = options;
  const message = inbound.message?.message;
  let failedBecause: string | undefined;
  switch (message?.case) {
    case "kickoff":
      failedBecause = await kickOff(
        harness,
        inbound.requestId,
        message.value,
        options,
      );
      break;
    case "steer":
      failedBecause = await steer(
        harness,
        inbound.requestId,
        message.value.text,
        context,
      );
      break;
    case "interrupt":
      await interrupt(harness, context);
      break;
    default:
      // A kind that a newer web tier writes. Left unread, it would stop every later execution too.
      log("An inbound message is of a kind that this harness does not know");
      failedBecause = UNKNOWN_KIND;
  }
  return acknowledge(sessionStore, inbound.requestId, failedBecause, log);
}

/**
 * Hand a curator's message to the root conversation, and end the halt of an earlier interrupt in
 * the same commit: the session is halted exactly until a kickoff or a steer has reached Pi.
 */
async function submitToRoot(
  harness: Harness,
  root: Conversation,
  message: SubmissionDraft,
  context: Context,
): Promise<void> {
  await harness.commit(async (tx) => {
    await root.admit(tx, message);
    (await tx.doc(HaltDoc)).halted = false;
  }, context);
}

/** Returns why the kickoff cannot be handed over, or nothing once Pi has admitted it. */
async function kickOff(
  harness: Harness,
  requestId: string,
  kickoff: InboundMessage_Kickoff,
  options: RunLoopOptions,
): Promise<string | undefined> {
  if (options.models.getModel(PROVIDER, kickoff.modelId) === undefined) {
    return UNKNOWN_MODEL;
  }
  // A kickoff's effort level is the provider's word, and Pi has a thinking level of each name.
  const effort: ModelThinkingLevel | undefined =
    kickoff.effort === undefined
      ? DEFAULT_EFFORT
      : isKickoffEffort(kickoff.effort)
        ? kickoff.effort
        : undefined;
  if (effort === undefined) return UNKNOWN_EFFORT;
  const root = await harness.root(options.context, {
    agent: {
      model: { provider: PROVIDER, modelId: kickoff.modelId },
      thinkingLevel: effort,
    },
  });
  await submitToRoot(
    harness,
    root,
    { type: "input", content: kickoff.text, requestId, whenBusy: "steer" },
    options.context,
  );
  return undefined;
}

/** Returns why the steer cannot be handed over, or nothing once Pi has admitted it. */
async function steer(
  harness: Harness,
  requestId: string,
  text: string,
  context: Context,
): Promise<string | undefined> {
  const root = await harness.conversation(ROOT_CONVERSATION_ID, context);
  if (root === undefined) return NO_CONVERSATION;
  // During a run the message joins after the current round of tools. Without one it starts a run.
  // An interrupt that finds the message still queued leaves it there, and the run of the curator's
  // next message answers both: the curator cannot take a sent message back.
  await submitToRoot(
    harness,
    root,
    {
      type: "input",
      content: text,
      requestId,
      whenBusy: "steer",
      onAbort: "keep",
    },
    context,
  );
  return undefined;
}

/**
 * What the session's storage holds of the agent's work, as the commit of `tx` reads it where the
 * harness takes an interrupt: every conversation, the reporters at work, and the halt of an
 * earlier interrupt.
 *
 * No inbound message counts as unread. Every message in front of the interrupt has reached Pi,
 * since the harness hands the messages over in their order, and a message behind the interrupt
 * is not the interrupt's to stop.
 */
async function workStored(tx: Tx): Promise<WorkSnapshot> {
  const tasks = await reportersIn(tx, REPORTERS_AT_WORK.statuses);
  const conversation = async (
    id: ConversationId,
  ): Promise<ConversationState> => ({
    live: await tx.doc(LiveDoc, id),
    inbox: await tx.doc(InboxDoc, id),
  });
  const listed = await tx.doc(SubagentsDoc, ROOT_CONVERSATION_ID);
  const subagents: ConversationState[] = [];
  for (const subagent of listed.subagents) {
    subagents.push(await conversation(subagent.conversationId));
  }
  return {
    coordinator: await conversation(ROOT_CONVERSATION_ID),
    subagents,
    tasks,
    unread: [],
    unlistedUnread: false,
    halted: (await tx.doc(HaltDoc)).halted,
  };
}

/**
 * Abort the run of the root conversation and of every sub-agent, and wait until nothing of them
 * runs.
 *
 * The abort crosses the background tasks of the root conversation, which one commit marks with
 * everything below them. That reaches each sub-agent's conversation, and the tasks that carry a
 * message to a sub-agent or its answer back, so none of them can start a run once the abort is
 * stored. An answer that such a task was carrying at that moment is not reported. A report and a
 * curator's steer that had reached the root conversation's queue stay there.
 *
 * Where work of the agent's turn is left, the session is halted first. One commit reads what is
 * left and stores the halt, so the halt says what the interrupt found. It is a commit of its own,
 * since Pi's abort takes no write of the caller into its commit. Storage therefore never holds an
 * applied interrupt that stopped work without the halt. A harness that dies between the two
 * leaves the interrupt unread, and the next one applies it again. An interrupt that finds no work
 * left halts nothing, and a session without a conversation has no work.
 */
async function interrupt(harness: Harness, context: Context): Promise<void> {
  const root = await harness.conversation(ROOT_CONVERSATION_ID, context);
  if (root === undefined) return;
  await harness.commit(async (tx) => {
    if (workIsLeft(await workStored(tx))) (await tx.doc(HaltDoc)).halted = true;
  }, context);
  await root.abort(context, { background: true });
}

/**
 * Serve the session until the worker has released the lease or the process is told to stop.
 *
 * Throws `SessionEndedByFailure` when Pi's storage failed, which includes a write that the session
 * store refused because another worker holds the lease, `LeaseLost` when the worker answers `Idle`
 * that it no longer holds the lease or the session store answers an acknowledgement that the
 * claim's epoch holds none, and `ExecutionEnding` when the worker answers `Idle` that its execution
 * is ending without a release.
 */
export async function runLoop(options: RunLoopOptions): Promise<RunLoopEnd> {
  for (;;) {
    const served = await serve(options);
    if (served.kind === "terminated") return "terminated";
    // Telemetry that cannot be sent is lost, and the run ends as it would have.
    await options.flushTelemetry?.().catch((error: unknown) => {
      options.log(`The telemetry could not be sent: ${describe(error)}`);
    });
    const request = create(IdleRequestSchema, {
      earliestTimerAt:
        served.timerAt === undefined
          ? undefined
          : timestampFromMs(served.timerAt),
    });
    try {
      const { answer } = await options.host.idle(request);
      if (answer === IdleResponse_Answer.STOP) return "released";
      if (answer !== IdleResponse_Answer.CONTINUE) {
        throw new Error(`The worker answered Idle with ${answer}`);
      }
    } catch (error) {
      if (!(error instanceof ConnectError)) throw error;
      if (error.code === Code.FailedPrecondition) throw new LeaseLost(error);
      if (error.code === Code.Unavailable) throw new ExecutionEnding(error);
      // The worker found a tool call still open, which is the end of a call that was cancelled.
      // The run is over all the same, so the loop serves again and reports once more.
      if (error.code !== Code.Aborted) throw error;
      options.log(`The worker did not end the run: ${describe(error)}`);
    }
    if (options.terminated.aborted) return "terminated";
  }
}
