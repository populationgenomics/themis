import { SessionStorage, STORAGE_FORMAT } from "@themis/session-storage";
import {
  HALT_DOCUMENT,
  type HaltState,
  initialHalt,
} from "@themis/session-storage/agent-turn";
import { SUBAGENT_REPORTER_TASK_KIND } from "@themis/session-storage/subagents";
import {
  BACKGROUND_CONTEXT,
  defineDoc,
  defineExtension,
  defineTool,
  type FakeSessionStore,
  openScriptedHarness,
  type ScriptedHarness,
  subagentToolDouble,
} from "@themis/session-storage/testing";
import { type Analysis, Effort } from "@/models/workbench";
import { freeForm } from "@/models/workbench.test-support";
import type { DataPlane } from "./data-plane";
import {
  creatingDataPlane,
  FakeSessionStores,
} from "./data-plane.test-support";

// A created Analysis whose conversation a Pi Durable harness writes with a scripted model, over
// the package's fake session store. The records and documents that a test's poll reads are
// therefore Pi's own.

export const context = BACKGROUND_CONTEXT;

/** The request id the web tier stores a kickoff under. */
export const KICKOFF = "web:kickoff";

/** The text of the kickoff that `conversation` creates its Analysis with. */
export const KICKOFF_TEXT = "Summarise the cohort.";

/** A `shell` tool whose call prints `printed`, then waits until the test releases it, and then
 *  returns `returned`. */
export function gatedShell(printed: string, returned: string) {
  let release: () => void = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  let started: () => void = () => {};
  const running = new Promise<void>((resolve) => {
    started = resolve;
  });
  return {
    extension: defineExtension({
      name: "test-shell",
      tools: [
        defineTool({
          name: "shell",
          description: "Run a command.",
          parameters: {
            type: "object",
            properties: { command: { type: "string" } },
          },
          execute: async (_args, api) => {
            api.output(printed);
            started();
            await gate;
            return { output: [{ type: "text", text: returned }] };
          },
        }),
      ],
    }),
    /** Settles once the call is running. */
    running,
    release,
  };
}

export interface Scene {
  plane: DataPlane;
  stores: FakeSessionStores;
  analysis: Analysis;
  store: FakeSessionStore;
  scripted: ScriptedHarness;
  /** Hand the unread message `requestId` to the root conversation as the harness does, and
   *  acknowledge it as delivered. Returns once Pi has admitted it. */
  take(
    requestId: string,
    text: string,
  ): Promise<Awaited<ReturnType<ScriptedHarness["root"]["submit"]>>>;
}

/** Create an Analysis through the data plane and open a scripted harness on its session. The
 *  kickoff is stored and unread. `slowModel` streams the model's answers at a pace a test can read
 *  in the middle of. */
export async function conversation(
  options: {
    extensions?: ReturnType<typeof defineExtension>[];
    slowModel?: boolean;
    retry?: boolean;
    /** Has the commit that ends a failed run start the next run from the inputs queued behind it
     *  (the agent loop's `afterFailedRun: "continue"`). */
    continueAfterFailedRun?: boolean;
    /** The scene whose data plane and session stores the new Analysis is created on. */
    beside?: Scene;
    /** The size at which the session store cuts a reply short, where a test reaches it. */
    replyByteBudget?: number;
  } = {},
): Promise<Scene> {
  const { plane, stores } =
    options.beside ??
    creatingDataPlane(
      undefined,
      new FakeSessionStores(options.replyByteBudget),
    );
  const { analysis } = await plane.createAnalysis({
    inputs: freeForm(KICKOFF_TEXT),
    projectId: "proj_a",
    userEmail: "someone@example.org",
    session: {
      dataScope: { familyIds: [] },
      clinvarMask: { smallVariants: [], structuralVariants: [] },
    },
    run: { modelId: undefined, effort: Effort.UNSPECIFIED },
  });
  const store = stores.of(analysis.sessionId);
  const scripted = await openScriptedHarness(store, {
    extensions: [subagentToolDouble, ...(options.extensions ?? [])],
    ...(options.slowModel ? { tokensPerSecond: 40 } : {}),
    settings: {
      // Streamed text and tool output reach storage at once, so a test reads what it waited for.
      progress: {
        partialIntervalMs: 1,
        outputIntervalMs: 1,
        persistWithinMs: 1,
      },
      ...(options.retry ? {} : { retry: { enabled: false } }),
      ...(options.continueAfterFailedRun ? { afterFailedRun: "continue" } : {}),
      // A compaction summarises everything but the newest entry, however short the conversation.
      compaction: {
        enabled: true,
        reserveTokens: 16384,
        keepRecentTokens: 1,
        backgroundTokens: 32768,
      },
    },
  });
  const writer = store.client({ leaseEpoch: BigInt(1) });
  return {
    plane,
    stores,
    analysis,
    store,
    scripted,
    take: async (requestId, text) => {
      const submission = await scripted.root.submit(
        { type: "input", content: text, requestId, whenBusy: "steer" },
        context,
      );
      await writer.ackInbound({
        requestId,
        result: { case: "delivered", value: {} },
      });
      return submission;
    },
  };
}

/** Store a task that carries a sub-agent's report and has not handed it over, as the harness's
 *  reporter is from the end of its sub-agent's run to the commit that admits the report. No
 *  scripted run can be held there, so the record is written as a worker writes one, cut to the
 *  fields that a reader of the tasks reads. The scene's harness is closed before. */
export async function storeReporterAtWork(scene: Scene): Promise<void> {
  const storage = await SessionStorage.open(
    scene.store.client({ leaseEpoch: scene.store.grantLease(STORAGE_FORMAT) }),
    { commitByteBudget: 1024 * 1024 },
  );
  const { nextId } = await scene.store.client({}).readCounters({});
  const reporter = {
    id: Number(nextId),
    conversationId: 1,
    kind: SUBAGENT_REPORTER_TASK_KIND,
    version: 1,
    input: {},
    background: true,
    abortRequested: false,
    state: { status: "sleeping", checkpoint: { phase: "report" } },
  };
  const stored = await storage.commit(
    [[{ type: "task", value: reporter }]] as unknown as Parameters<
      typeof storage.commit
    >[0],
    () => {},
    context,
  );
  if (stored.kind !== "stored") {
    throw new Error("the reporter's record was not stored");
  }
  scene.store.releaseLease();
}

const Halt = defineDoc<HaltState>({
  ...HALT_DOCUMENT,
  initial: initialHalt,
  checkpointWhen: () => true,
});

/** What the harness does with an interrupt that finds work of the agent's turn left: it halts the
 *  session, and then Pi aborts every run. */
export async function interruptAtWork(scene: Scene): Promise<void> {
  await scene.scripted.harness.commit(async (tx) => {
    (await tx.doc(Halt)).halted = true;
  }, context);
  await scene.scripted.root.abort(context, { background: true });
}

/** Wait until `check` holds of what storage has, for up to ten seconds. The harness stores what
 *  it streams a moment after it has it, and tells no one outside its process. */
export async function until(check: () => Promise<boolean>): Promise<void> {
  const deadline = Date.now() + 10_000;
  while (!(await check())) {
    if (Date.now() > deadline) throw new Error("the awaited state never came");
    await new Promise((resolve) => setTimeout(resolve, 5));
  }
}
