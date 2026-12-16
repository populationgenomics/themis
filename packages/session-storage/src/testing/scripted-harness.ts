/**
 * A Pi Durable harness over the fake session store, with a scripted model: what a test of a reader
 * uses to get records and documents that Pi itself wrote, in place of hand-written ones.
 *
 * The model is pi-ai's faux provider, which answers each request with the next scripted response.
 * `subagentToolDouble` stands in for the harness's sub-agent tool. It follows the contract in
 * `../subagents.ts` and Pi's pattern of a task-owned child conversation, and it has only the two
 * actions that a reader's test needs: start a sub-agent, and stop one. A start with `unbriefed`
 * leaves what the harness leaves when a stop or an interrupt comes before the brief is handed
 * over: a sub-agent whose conversation exists and was asked nothing.
 */

import { BACKGROUND_CONTEXT } from "@earendil-works/chord/context";
import type { AssistantMessage } from "@earendil-works/pi-ai";
import { createModels } from "@earendil-works/pi-ai/models";
import { fauxProvider } from "@earendil-works/pi-ai/providers/faux";
import {
  AssistantEntry,
  type Conversation,
  type ConversationId,
  configure,
  createRegistry,
  defineDoc,
  defineExtension,
  defineTask,
  defineTool,
  type Extension,
  Harness,
  type HarnessSettings,
} from "@earendil-works/pi-durable";
import { STORAGE_FORMAT } from "../format";
import { SessionStorage } from "../storage";
import {
  initialSubagents,
  SUBAGENT_REPORT_ENTRY_KIND,
  SUBAGENT_REPORTER_TASK_KIND,
  SUBAGENTS_DOCUMENT,
  type SubagentReportData,
  type SubagentsState,
} from "../subagents";
import type { FakeSessionStore } from "./fake-session-store";

export {
  fauxAssistantMessage,
  fauxText,
  fauxThinking,
  fauxToolCall,
} from "@earendil-works/pi-ai/providers/faux";
export {
  defineDoc,
  defineExtension,
  defineTool,
} from "@earendil-works/pi-durable";
export { BACKGROUND_CONTEXT };

const context = BACKGROUND_CONTEXT;
const MEBIBYTE = 1024 * 1024;

export type ScriptedHarness = {
  readonly harness: Harness;
  /** The root conversation, created with the faux model. */
  readonly root: Conversation;
  /** The scripted model: `setResponses` and `appendResponses` queue what it answers next. */
  readonly model: ReturnType<typeof fauxProvider>;
  /** Stops the harness and closes its storage, as a worker does before it releases the lease. */
  close(): Promise<void>;
};

/**
 * Takes the writer lease on `store`'s session and opens a harness on it. The session must have a
 * row. `tokensPerSecond` slows the model's stream down, so that a test can read the session while
 * an answer is being streamed.
 */
export async function openScriptedHarness(
  store: FakeSessionStore,
  options: {
    readonly extensions?: readonly Extension[];
    readonly tokensPerSecond?: number;
    readonly settings?: HarnessSettings;
  } = {},
): Promise<ScriptedHarness> {
  const storage = await SessionStorage.open(
    store.client({ leaseEpoch: store.grantLease(STORAGE_FORMAT) }),
    { commitByteBudget: MEBIBYTE },
  );
  const model = fauxProvider(
    options.tokensPerSecond === undefined
      ? {}
      : { tokensPerSecond: options.tokensPerSecond },
  );
  const models = createModels();
  models.setProvider(model.provider);
  const registry = createRegistry();
  for (const extension of options.extensions ?? []) registry.install(extension);
  const harness = await Harness.open(
    storage,
    { models, registry, settings: options.settings },
    context,
  );
  const root = await harness.root(context, {
    agent: { model: { provider: "faux", modelId: model.getModel().id } },
  });
  return {
    harness,
    root,
    model,
    close: async () => {
      await harness.close(context);
      store.releaseLease();
    },
  };
}

const Subagents = defineDoc<SubagentsState>({
  ...SUBAGENTS_DOCUMENT,
  initial: initialSubagents,
  checkpointWhen: () => true,
});

/** Owns a sub-agent's conversation and finishes at once, so the parent's abort stops at it. */
const Anchor = defineTask<null, { phase: "done" }, null>({
  name: "test.subagent-anchor",
  version: 1,
  initial: () => ({ phase: "done" }),
  phases: {
    done: (_anchor, runtime, taskContext) =>
      runtime.commit(
        () => ({
          status: "terminal",
          outcome: { status: "completed", result: null },
        }),
        taskContext,
      ),
  },
  abort: (_anchor, runtime, taskContext) =>
    runtime.commit(
      () => ({ status: "terminal", outcome: { status: "aborted" } }),
      taskContext,
    ),
});

type ReporterInput = {
  name: string;
  conversationId: ConversationId;
  brief: string;
  /** Whether the reporter ends before it hands the brief over. */
  unbriefed: boolean;
};
type ReporterState =
  | { phase: "deliver" }
  | { phase: "report"; report?: { text: string; answer?: string } };

/** Hands the brief to the sub-agent, waits for its run, and reports the outcome to the parent. */
const Reporter = defineTask<ReporterInput, ReporterState, null>({
  name: SUBAGENT_REPORTER_TASK_KIND,
  version: 1,
  initial: () => ({ phase: "deliver" }),
  phases: {
    deliver: async (reporter, runtime, taskContext) => {
      const { name, conversationId, brief, unbriefed } = reporter.input;
      if (unbriefed) {
        await runtime.commit(
          () => ({
            status: "terminal",
            outcome: { status: "completed", result: null },
          }),
          taskContext,
        );
        return;
      }
      const child = await runtime.conversation(conversationId, taskContext);
      if (child === undefined) throw new Error(`No conversation of ${name}`);
      const submission = await child.submit(
        {
          type: "input",
          content: brief,
          requestId: `subagent:${reporter.id}`,
        },
        taskContext,
      );
      const settled = await submission.wait(taskContext);
      await runtime.commit(async (tx) => {
        const next = (report?: { text: string; answer?: string }) =>
          ({
            status: "running",
            checkpoint: { phase: "report", report },
          }) as const;
        if (settled.status === "unanswered") {
          return next(
            settled.reason === "aborted"
              ? undefined
              : { text: `[sub-agent ${name} failed: ${settled.reason}]` },
          );
        }
        if (settled.type !== "input") return next();
        const message = (await tx.entry(AssistantEntry, settled.answer))
          ?.model?.[0] as AssistantMessage | undefined;
        const answer = (message?.content ?? [])
          .flatMap((block) => (block.type === "text" ? [block.text] : []))
          .join("");
        return next({ text: `[sub-agent ${name} answered] ${answer}`, answer });
      }, taskContext);
    },
    report: async (reporter, runtime, taskContext) => {
      const report = reporter.state.checkpoint.report;
      if (report !== undefined) {
        const parent = await runtime.conversation(
          runtime.conversationId,
          taskContext,
        );
        if (parent === undefined) throw new Error("No parent conversation");
        const data: SubagentReportData = {
          conversationId: reporter.input.conversationId,
          ...(report.answer === undefined ? {} : { answer: report.answer }),
        };
        await parent.submit(
          {
            type: "input",
            content: report.text,
            whenBusy: "followUp",
            requestId: `subagent-report:${reporter.id}`,
            entry: { kind: SUBAGENT_REPORT_ENTRY_KIND, data },
          },
          taskContext,
        );
      }
      await runtime.commit(
        () => ({
          status: "terminal",
          outcome: { status: "completed", result: null },
        }),
        taskContext,
      );
    },
  },
  abort: (_reporter, runtime, taskContext) =>
    runtime.commit(
      () => ({ status: "terminal", outcome: { status: "aborted" } }),
      taskContext,
    ),
});

const subagentTool = defineTool({
  name: "subagent",
  description:
    "Start a sub-agent with a brief (action start), or stop one (action stop).",
  parameters: {
    type: "object",
    properties: {
      action: { type: "string", enum: ["start", "stop"] },
      name: { type: "string" },
      brief: { type: "string" },
      unbriefed: { type: "boolean" },
    },
    required: ["action", "name"],
  },
  replay: "unsafe",
  execute: async (args, api, callContext) => {
    const { action, name, brief, unbriefed } = args as {
      action: "start" | "stop";
      name: string;
      brief?: string;
      unbriefed?: boolean;
    };
    const reply = (text: string, isError = false) => ({
      output: [{ type: "text" as const, text }],
      isError,
    });
    if (action === "stop") {
      const state = await api.snapshot(
        Subagents,
        api.conversationId,
        callContext,
      );
      const found = state?.subagents.find((each) => each.name === name);
      if (found === undefined) return reply(`No sub-agent ${name}.`, true);
      const child = await api.conversation(found.conversationId, callContext);
      await child?.abort(callContext);
      return reply(`Stopped ${name}.`);
    }
    if (brief === undefined) return reply("start needs a brief.", true);
    return api.commit(async (tx) => {
      const state = await tx.doc(Subagents, api.conversationId);
      if (state.subagents.some((each) => each.name === name)) {
        return reply(`${name} exists.`, true);
      }
      const background = {
        ownership: { kind: "conversation" },
        background: true,
      } as const;
      const anchor = await tx.createTask(Anchor, null, background);
      const child = await tx.createConversation({
        ownership: { kind: "task", taskId: anchor },
      });
      await configure(tx, child.id, {
        extensions: { remove: [subagentToolDouble] },
      });
      state.subagents.push({
        name,
        callId: api.callId,
        conversationId: child.id,
        brief,
      });
      await tx.createTask(
        Reporter,
        {
          name,
          conversationId: child.id,
          brief,
          unbriefed: unbriefed === true,
        },
        background,
      );
      return reply(`Started ${name}.`);
    }, callContext);
  },
});

/** The sub-agent tool's stand-in, with the tasks that it starts. */
export const subagentToolDouble: Extension = defineExtension({
  name: "test-subagent-tool",
  tasks: [Anchor, Reporter],
  tools: [subagentTool],
});
