/**
 * The sub-agent tool: the coordinating agent starts a sub-agent, sends it a further message, stops
 * it, and asks its status (docs/design/agent-runtime.md §"A sub-agent is a persistent
 * conversation").
 *
 * A sub-agent is a child conversation that starts as a copy of the root conversation's agent
 * settings without this extension, so it has no sub-agent tool and delegation is one level deep.
 * The child is owned by an anchor, a background task that ends at once, so the root conversation's
 * run can end while the child works. Each message to a sub-agent is carried by a reporter, a
 * background task of the root conversation: it hands the message to the child, sleeps until the
 * child's run has settled the message, and hands the answer to the root conversation as an input
 * of the report's own entry kind.
 *
 * A sub-agent is at work while a reporter for it is live, which is from the tool call that sent the
 * message until the run that takes the message has ended. The limit on sub-agents at work is
 * counted from the stored tasks in the commit that would start another, so nothing else keeps a
 * count that could drift.
 *
 * A reporter ends in the commit that hands its report to the root conversation. Where the root
 * conversation has a run, the report then waits in that conversation's queue until the run ends.
 * For that time "status" says of the sub-agent that its report waits (`reportsWaiting`), so the
 * coordinating agent can tell an idle sub-agent whose report waits from one of which nothing is
 * still to come. A further message puts the sub-agent to work while the report waits.
 *
 * The web tier reads the document of the sub-agents and the entry of a report. Their kinds and
 * shapes are the storage package's (`@themis/session-storage/subagents`), which both sides import.
 */

import type { Context } from "@earendil-works/chord/context";
import type { AssistantMessage } from "@earendil-works/pi-ai";
import {
  AssistantEntry,
  type ConversationId,
  configure,
  defineDoc,
  defineExtension,
  defineTask,
  defineTool,
  type EntryId,
  type Extension,
  InboxDoc,
  type InboxState,
  LiveDoc,
  ROOT_CONVERSATION_ID,
  SubmissionSettled,
  type TaskQuery,
  type ToolExecutionApi,
  type ToolExecutionResult,
  type Tx,
} from "@earendil-works/pi-durable";
import {
  initialSubagents,
  SUBAGENT_REPORT_ENTRY_KIND,
  SUBAGENT_REPORTER_TASK_KIND,
  SUBAGENTS_DOCUMENT,
  type Subagent,
  type SubagentReportData,
  type SubagentsState,
} from "@themis/session-storage/subagents";
import type { StoredTask } from "@themis/session-storage/transcript";

export const SUBAGENT_TOOL_NAME = "subagent";

/** The most sub-agents that are at work at the same time. */
export const MAX_SUBAGENTS_AT_WORK = 8;

/** The names a sub-agent can have: short, and of characters that read unchanged in a result and a report. */
const NAME_PATTERN = "^[a-z0-9][a-z0-9-]{0,39}$";

/**
 * The document's value: the web tier's part, and beside it two things that the harness alone
 * reads.
 *
 * `briefed` holds the conversations of the sub-agents that their brief has reached. A reporter
 * that ends before it hands the brief over leaves a sub-agent that exists and knows nothing, and
 * the next message to it carries the brief.
 *
 * `stopped` holds, by a sub-agent's conversation id, the newest reporter that a stop of the
 * sub-agent found. A stop discards the messages that the sub-agent has not taken up, and a
 * reporter up to that one which has not handed its message over yet hands nothing over.
 */
type State = SubagentsState & {
  briefed?: ConversationId[];
  stopped?: { [conversationId: string]: number };
};

export const SubagentsDoc = defineDoc<State>({
  ...SUBAGENTS_DOCUMENT,
  initial: initialSubagents,
  checkpointWhen: () => false,
});

const Anchor = defineTask<null, { phase: "done" }, null>({
  name: "themis.subagent-anchor",
  version: 1,
  initial: () => ({ phase: "done" }),
  phases: {
    done: (_anchor, runtime, context) =>
      runtime.commit(
        () => ({
          status: "terminal",
          outcome: { status: "completed", result: null },
        }),
        context,
      ),
  },
  abort: (_anchor, runtime, context) =>
    runtime.commit(
      () => ({ status: "terminal", outcome: { status: "aborted" } }),
      context,
    ),
});

type ReporterInput = {
  /** The sub-agent's name. */
  name: string;
  conversationId: ConversationId;
  /** The brief, or the further message. */
  message: string;
  /** Whether `message` is the brief. */
  isBrief: boolean;
};
type ReporterState = { phase: "deliver" } | { phase: "report" };

/** The signal key under which a reporter is told that the child settled its message. */
const SETTLED = "settled";

const Reporter = defineTask<ReporterInput, ReporterState, null>({
  name: SUBAGENT_REPORTER_TASK_KIND,
  version: 1,
  initial: () => ({ phase: "deliver" }),
  phases: {
    deliver: async (reporter, runtime, context) => {
      const { conversationId, message, isBrief } = reporter.input;
      const child = await runtime.conversation(conversationId, context);
      if (child === undefined) {
        throw new Error(
          `The sub-agent's conversation ${conversationId} is gone`,
        );
      }
      // The message is admitted in the commit that puts the reporter to sleep, and Pi refuses that
      // commit to a reporter that was aborted. No message therefore reaches a sub-agent after an
      // interrupt has aborted its reporter. A stop aborts no reporter and marks those it found, in
      // a commit before this one or after it.
      await runtime.commit(async (tx) => {
        const state = await tx.doc(SubagentsDoc, ROOT_CONVERSATION_ID);
        if ((state.stopped?.[String(conversationId)] ?? 0) >= reporter.id) {
          return {
            status: "terminal",
            outcome: { status: "completed", result: null },
          };
        }
        const briefed = state.briefed?.includes(conversationId) ?? false;
        if (!briefed) {
          state.briefed = [...(state.briefed ?? []), conversationId];
        }
        // A further message to a sub-agent that its brief never reached carries the brief in front.
        const brief = state.subagents.find(
          (subagent) => subagent.conversationId === conversationId,
        )?.brief;
        const content =
          briefed || isBrief || brief === undefined
            ? message
            : `${brief}\n\n${message}`;
        // A message for a sub-agent at work joins its run after the current round of tools, as a
        // curator's message joins the root's.
        await child.admit(tx, {
          type: "input",
          content,
          whenBusy: "steer",
          requestId: `subagent:${reporter.id}`,
          notify: { taskId: reporter.id, key: SETTLED },
        });
        return {
          status: "sleeping",
          signals: [SubmissionSettled.key(SETTLED)],
          checkpoint: { phase: "report" },
        };
      }, context);
    },
    report: async (reporter, runtime, context) => {
      const { name, conversationId } = reporter.input;
      const settled = await runtime.readSignal(
        SubmissionSettled,
        SETTLED,
        context,
      );
      if (settled?.kind !== "value") {
        throw new Error(
          `The reporter ${reporter.id} woke without the settlement of its message`,
        );
      }
      const submission = settled.value;
      const root = await runtime.conversation(runtime.conversationId, context);
      if (root === undefined) throw new Error("The root conversation is gone");
      // The report is admitted in the commit that ends the reporter, and Pi refuses that commit to
      // a reporter that was aborted. No report therefore starts a run of the coordinating agent
      // after an interrupt has aborted its reporter.
      await runtime.commit(async (tx) => {
        let report: Report | undefined;
        if (submission.status === "done" && submission.type === "input") {
          const answer = await answerOf(tx, submission.answer);
          report = {
            // Two messages that one run answered settle with the same answer, which is reported once.
            requestId: `subagent-report:${conversationId}:answer:${submission.answer}`,
            forTheModel: answer.cutOff
              ? `Report of the sub-agent "${name}", whose answer was cut off at the model's output limit:\n\n${answer.text}`
              : `Report of the sub-agent "${name}":\n\n${answer.text}`,
            data: {
              conversationId,
              answer: answer.text,
              ...(answer.cutOff ? { answerCutOff: true } : {}),
            },
          };
        } else if (
          submission.status === "unanswered" &&
          submission.reason !== "aborted"
        ) {
          // An aborted run was stopped by the coordinating agent or by a curator's interrupt, and
          // has nothing to report.
          const why = failureText(submission.reason, submission.detail);
          // Two messages that one run had taken up settle with that run's failure, which is
          // reported once. The live state names the run and its messages until a later commit
          // starts the sub-agent's next run, and a message that is reported after that is
          // reported by itself.
          const failure = (await tx.doc(LiveDoc, conversationId)).runFailure;
          const failed = failure?.inputs.includes(submission.id)
            ? `run:${failure.taskId}`
            : `message:${reporter.id}`;
          report = {
            requestId: `subagent-report:${conversationId}:${failed}`,
            forTheModel: `The run of the sub-agent "${name}" ended without an answer (${why}). Its conversation is kept.`,
            data: { conversationId },
          };
        }
        if (report !== undefined) {
          await root.admit(tx, {
            type: "input",
            content: report.forTheModel,
            // A report that arrives during a run of the coordinating agent starts the next run.
            whenBusy: "followUp",
            // An interrupt of the coordinating agent does not take a finished report back.
            onAbort: "keep",
            requestId: report.requestId,
            entry: { kind: SUBAGENT_REPORT_ENTRY_KIND, data: report.data },
          });
        }
        return {
          status: "terminal",
          outcome: { status: "completed", result: null },
        };
      }, context);
    },
  },
  abort: (_reporter, runtime, context) =>
    runtime.commit(
      () => ({ status: "terminal", outcome: { status: "aborted" } }),
      context,
    ),
});

/**
 * The assistant entry `answer`, which is the final answer of a sub-agent's run: its text, and
 * whether the reply stopped at the model's output limit. Pi settles a run with such a reply as
 * answered, as it settles a run whose reply the model ended.
 */
async function answerOf(
  tx: Tx,
  answer: EntryId,
): Promise<{ readonly text: string; readonly cutOff: boolean }> {
  const entry = await tx.entry(AssistantEntry, answer);
  const message = entry?.model?.[0] as AssistantMessage | undefined;
  if (message === undefined) {
    throw new Error(
      `The answer ${answer} of a sub-agent's run is no stored reply`,
    );
  }
  return {
    text: message.content
      .flatMap((block) => (block.type === "text" ? [block.text] : []))
      .join(""),
    cutOff: message.stopReason === "length",
  };
}

function failureText(reason: string, detail: unknown): string {
  return typeof detail === "string" && detail !== ""
    ? `${reason}: ${detail}`
    : reason;
}

/**
 * A report to the coordinating agent: the text that its model reads, the entry's data, which the
 * web tier reads, and the request id under which a rerun of the reporter finds the same report.
 */
type Report = {
  readonly requestId: string;
  readonly forTheModel: string;
  readonly data: SubagentReportData;
};

/** Every state of a task that has not ended. */
const LIVE_STATUSES = [
  "pending",
  "running",
  "waiting",
  "sleeping",
  "completing",
] as const;

/**
 * The reporters whose status is one of `statuses`. It reads the tasks, so a commit calls it
 * before its first write of a task or a conversation.
 */
export async function reportersIn(
  tx: Tx,
  statuses: readonly NonNullable<TaskQuery["status"]>[],
): Promise<StoredTask[]> {
  const reporters: StoredTask[] = [];
  for (const status of statuses) {
    let cursor: Awaited<ReturnType<Tx["scanTasks"]>>["next"];
    do {
      const page = await tx.scanTasks(
        {
          conversationId: ROOT_CONVERSATION_ID,
          kind: Reporter.definition.name,
          status,
        },
        100,
        cursor,
      );
      reporters.push(...page.items);
      cursor = page.next;
    } while (cursor !== undefined);
  }
  return reporters;
}

/**
 * The sub-agents that are at work, each by its conversation with the newest of its live reporters.
 * A sub-agent is at work while it has a live reporter. It reads the tasks, so a commit calls it
 * before its first write of a task or a conversation.
 */
async function conversationsAtWork(
  tx: Tx,
): Promise<Map<ConversationId, number>> {
  const atWork = new Map<ConversationId, number>();
  for (const task of await reportersIn(tx, LIVE_STATUSES)) {
    const { conversationId } = task.input as ReporterInput;
    atWork.set(
      conversationId,
      Math.max(atWork.get(conversationId) ?? 0, task.id),
    );
  }
  return atWork;
}

/**
 * The conversations of the sub-agents of which a report waits in the queue of the root
 * conversation. A report is queued as an input that is placed as an entry of the report's kind,
 * with the sub-agent's conversation in the entry's data.
 */
function reportsWaiting(inbox: Readonly<InboxState>): Set<ConversationId> {
  const waiting = new Set<ConversationId>();
  for (const item of inbox.items) {
    if (item.mode === "write") continue;
    if (item.entry?.kind !== SUBAGENT_REPORT_ENTRY_KIND) continue;
    const { conversationId } = item.entry.data as SubagentReportData;
    waiting.add(conversationId);
  }
  return waiting;
}

/**
 * Where a sub-agent stands, as "status" words it for the coordinating agent's model. The report
 * of a sub-agent at work is still to be written or to be handed over. A report that waits is
 * delivered when the coordinating agent's run ends. Of an idle sub-agent without one, every report
 * has arrived, or its run was aborted and sends none.
 */
function standing(atWork: boolean, reportWaits: boolean): string {
  if (atWork) {
    return reportWaits
      ? "at work; an earlier report of it waits for the end of your run"
      : "at work";
  }
  return reportWaits
    ? "idle; its report waits for the end of your run"
    : "idle; no report of it is to come";
}

const BACKGROUND = {
  ownership: { kind: "conversation" },
  background: true,
} as const;

const said = (text: string): ToolExecutionResult => ({
  output: [{ type: "text", text }],
});
const refused = (text: string): ToolExecutionResult => ({
  output: [{ type: "text", text }],
  isError: true,
});

const LIMIT_REACHED = `${MAX_SUBAGENTS_AT_WORK} sub-agents are at work, which is the most at the same time. A sub-agent stops counting when its run ends.`;

type SubagentArguments = {
  action: "start" | "message" | "stop" | "status";
  name?: string;
  brief?: string;
  message?: string;
};

function find(state: Readonly<State>, name: string): Subagent | undefined {
  return state.subagents.find((subagent) => subagent.name === name);
}

async function start(
  name: string,
  brief: string,
  api: ToolExecutionApi,
  context: Context,
): Promise<ToolExecutionResult> {
  return api.commit(async (tx) => {
    const atWork = await conversationsAtWork(tx);
    const state = await tx.doc(SubagentsDoc, ROOT_CONVERSATION_ID);
    if (find(state, name) !== undefined) {
      return refused(
        `A sub-agent named "${name}" exists. The action "message" sends it a further message.`,
      );
    }
    if (atWork.size >= MAX_SUBAGENTS_AT_WORK) return refused(LIMIT_REACHED);
    const anchor = await tx.createTask(Anchor, null, BACKGROUND);
    // A conversation that a task owns starts as a copy of the agent settings of that task's
    // conversation, which is the root: the same model, effort and tools.
    const child = await tx.createConversation({
      ownership: { kind: "task", taskId: anchor },
    });
    await configure(tx, child.id, { extensions: { remove: [Subagents] } });
    state.subagents.push({
      name,
      conversationId: child.id,
      callId: api.callId,
      brief,
    });
    await tx.createTask(
      Reporter,
      { name, conversationId: child.id, message: brief, isBrief: true },
      BACKGROUND,
    );
    return said(`Started the sub-agent "${name}".`);
  }, context);
}

async function message(
  name: string,
  text: string,
  api: ToolExecutionApi,
  context: Context,
): Promise<ToolExecutionResult> {
  return api.commit(async (tx) => {
    const atWork = await conversationsAtWork(tx);
    const subagent = find(
      await tx.doc(SubagentsDoc, ROOT_CONVERSATION_ID),
      name,
    );
    if (subagent === undefined)
      return refused(`No sub-agent is named "${name}".`);
    const conversationId = subagent.conversationId;
    if (!atWork.has(conversationId) && atWork.size >= MAX_SUBAGENTS_AT_WORK) {
      return refused(LIMIT_REACHED);
    }
    await tx.createTask(
      Reporter,
      { name, conversationId, message: text, isBrief: false },
      BACKGROUND,
    );
    return said(`Sent to the sub-agent "${name}".`);
  }, context);
}

async function stop(
  name: string,
  api: ToolExecutionApi,
  context: Context,
): Promise<ToolExecutionResult> {
  const found = await api.commit(async (tx) => {
    const atWork = await conversationsAtWork(tx);
    const state = await tx.doc(SubagentsDoc, ROOT_CONVERSATION_ID);
    const subagent = find(state, name);
    if (subagent === undefined) return undefined;
    const newest = atWork.get(subagent.conversationId);
    if (newest !== undefined) {
      state.stopped = {
        ...state.stopped,
        [String(subagent.conversationId)]: newest,
      };
    }
    return {
      conversationId: subagent.conversationId,
      atWork: newest !== undefined,
    };
  }, context);
  if (found === undefined) return refused(`No sub-agent is named "${name}".`);
  const child = await api.conversation(found.conversationId, context);
  if (child === undefined) {
    throw new Error(`The conversation of the sub-agent "${name}" is gone`);
  }
  // The abort also withdraws a message that the run had not taken up. A message that is admitted
  // while the aborted run is ending is queued behind it, and Pi starts no run for it, so a further
  // abort withdraws it. A message whose reporter had not handed it over is left with that reporter,
  // which the commit above has marked.
  if (!found.atWork) {
    return said(`The sub-agent "${name}" had no run in progress.`);
  }
  do {
    await child.abort(context);
  } while (await holdsAMessageWithoutARun(found.conversationId, api, context));
  return said(
    `The sub-agent "${name}" was at work, and its run is aborted if it had not ended by then. An aborted run sends no report.`,
  );
}

/**
 * Whether a message that an abort withdraws waits in the conversation's queue while the
 * conversation has no run to take it up. An entry write in the queue, such as the summary of a
 * compaction, is no message, and an abort leaves it there.
 */
function holdsAMessageWithoutARun(
  conversationId: ConversationId,
  api: ToolExecutionApi,
  context: Context,
): Promise<boolean> {
  return api.commit(async (tx) => {
    const live = await tx.doc(LiveDoc, conversationId);
    const inbox = await tx.doc(InboxDoc, conversationId);
    return (
      live.run === undefined &&
      inbox.items.some(
        (item) => item.mode !== "write" && item.onAbort !== "keep",
      )
    );
  }, context);
}

async function status(
  name: string | undefined,
  api: ToolExecutionApi,
  context: Context,
): Promise<ToolExecutionResult> {
  return api.commit(async (tx) => {
    const atWork = await conversationsAtWork(tx);
    const state = await tx.doc(SubagentsDoc, ROOT_CONVERSATION_ID);
    const asked =
      name === undefined
        ? state.subagents
        : state.subagents.filter((subagent) => subagent.name === name);
    if (name !== undefined && asked.length === 0) {
      return refused(`No sub-agent is named "${name}".`);
    }
    if (asked.length === 0) return said("No sub-agent has been started.");
    const waiting = reportsWaiting(
      await tx.doc(InboxDoc, ROOT_CONVERSATION_ID),
    );
    return said(
      asked
        .map(
          ({ name: subagent, conversationId }) =>
            `${subagent}: ${standing(atWork.has(conversationId), waiting.has(conversationId))}`,
        )
        .join("\n"),
    );
  }, context);
}

/** What each action takes beside the action itself: the arguments it needs, and the ones it may have. */
const ARGUMENTS: Readonly<
  Record<
    SubagentArguments["action"],
    { readonly needs: readonly Argument[]; readonly takes: readonly Argument[] }
  >
> = {
  start: { needs: ["name", "brief"], takes: ["name", "brief"] },
  message: { needs: ["name", "message"], takes: ["name", "message"] },
  stop: { needs: ["name"], takes: ["name"] },
  status: { needs: [], takes: ["name"] },
};

type Argument = "name" | "brief" | "message";

/** Why `args` are not what their action takes, or nothing where they are. */
function misuse(args: SubagentArguments): string | undefined {
  const { needs, takes } = ARGUMENTS[args.action];
  for (const argument of needs) {
    if (args[argument] === undefined) {
      return `The action "${args.action}" takes a ${argument}.`;
    }
  }
  for (const argument of ["name", "brief", "message"] as const) {
    if (args[argument] !== undefined && !takes.includes(argument)) {
      return `The action "${args.action}" takes no ${argument}.`;
    }
  }
  return undefined;
}

const subagentTool = defineTool({
  name: SUBAGENT_TOOL_NAME,
  description: [
    "Start and manage sub-agents. A sub-agent is a copy of you with a conversation of its own: the same system text, skills and tools, without this tool, and with an empty context, so the brief is all it knows of your work. It works in the same /workspace.",
    'The action "start" takes a name and a brief, and returns at once while the sub-agent works. "message" takes a name and a message for that sub-agent, whose conversation is kept; a sub-agent at work takes the message up after its current round of tool calls. "stop" takes a name and aborts that sub-agent\'s run. "status" says of one sub-agent, or of all without a name, whether it is at work, and whether a report of it waits.',
    "A sub-agent's final answer does not come back as this tool's result. It arrives by itself as a message of this conversation, marked as that sub-agent's report, and a report that arrives while you have no run starts your next run. While your run goes on, reports wait. When your run has ended, the reports that wait are delivered together and start your next run. After a curator's interrupt they wait for the curator's next message and arrive with it, and an answer that was on its way to you at the interrupt is not reported. A run of a sub-agent that fails sends a message that says so. A run that \"stop\" or a curator's interrupt aborted sends nothing, and a message that it had not yet taken up is discarded. The conversation is kept in each case.",
    `At most ${MAX_SUBAGENTS_AT_WORK} sub-agents are at work at the same time, and a start or a message that would put another to work fails.`,
  ].join("\n\n"),
  parameters: {
    type: "object",
    properties: {
      action: {
        type: "string",
        enum: ["start", "message", "stop", "status"],
      },
      name: {
        type: "string",
        pattern: NAME_PATTERN,
        description:
          'The sub-agent\'s name, which you choose at "start" and which no other sub-agent of this Analysis has had: 1 to 40 lower-case letters, digits and hyphens, the first of them no hyphen.',
      },
      brief: {
        type: "string",
        minLength: 1,
        description: 'For "start": the sub-agent\'s first message.',
      },
      message: {
        type: "string",
        minLength: 1,
        description: 'For "message": the further message.',
      },
    },
    required: ["action"],
    additionalProperties: false,
  },
  // A call that a crash cut off is not run again: a second "stop" could stop newer work, and a
  // second "message" would send its text twice.
  replay: "unsafe",
  execute: async (args, api, context) => {
    const given = args as SubagentArguments;
    const misused = misuse(given);
    if (misused !== undefined) return refused(misused);
    const { action, name, brief, message: text } = given;
    switch (action) {
      case "start":
        return start(name as string, brief as string, api, context);
      case "message":
        return message(name as string, text as string, api, context);
      case "stop":
        return stop(name as string, api, context);
      case "status":
        return status(name, api, context);
    }
  },
});

/** The sub-agent tool and the tasks behind it. A sub-agent's conversation does not select it. */
export const Subagents: Extension = defineExtension({
  name: "themis.subagents",
  tools: [subagentTool],
  tasks: [Anchor, Reporter],
});
