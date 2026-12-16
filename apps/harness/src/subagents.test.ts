import { expect, test } from "bun:test";
import type {
  AssistantMessage,
  ToolResultMessage,
} from "@earendil-works/pi-ai";
import {
  fauxAssistantMessage,
  fauxToolCall,
} from "@earendil-works/pi-ai/providers/faux";
import {
  type ConversationId,
  type DocumentAddress,
  InboxDoc,
  LiveDoc,
  ROOT_CONVERSATION_ID,
} from "@earendil-works/pi-durable";
import {
  conversationState,
  HALT_ADDRESS,
  REPORTERS_AT_WORK,
  sessionHalted,
  turnDocuments,
} from "@themis/session-storage/agent-turn";
import {
  readSubagentReport,
  readSubagents,
  SUBAGENT_REPORT_ENTRY_KIND,
  subagentsAddress,
} from "@themis/session-storage/subagents";
import {
  BACKGROUND_CONTEXT,
  defineExtension,
  defineTool,
  FakeSessionStore,
  openScriptedHarness,
  subagentToolDouble,
} from "@themis/session-storage/testing";
import {
  documentAddressKey,
  documentReads,
  replayTranscript,
} from "@themis/session-storage/transcript";
import { DELEGATED } from "./agent/system-text";
import { IdleResponse_Answer } from "./gen/themis/harness/rpc/harness_host_pb";
import {
  MAX_SUBAGENTS_AT_WORK,
  SUBAGENT_TOOL_NAME,
  Subagents,
  SubagentsDoc,
} from "./subagents";
import { textResult } from "./testing/fake-host";
import {
  MODEL_ID,
  type ModelRequest,
  offeredTools,
  Rig,
  systemText,
} from "./testing/rig";

const BRIEF = "Sweep the literature for the variant.";
const FINDING = "Two papers report segregation.";
const KICKOFF = "Classify the variant.";

const kickoff = (text: string, effort?: string) =>
  ({ case: "kickoff", value: { text, modelId: MODEL_ID, effort } }) as const;
const INTERRUPT = { case: "interrupt", value: {} } as const;

const SUBAGENTS = subagentsAddress(ROOT_CONVERSATION_ID);

/** A reply of the coordinating agent that calls the sub-agent tool once for each of `inputs`. */
const delegate = (...inputs: Record<string, string>[]): AssistantMessage =>
  fauxAssistantMessage(
    inputs.map((input, index) =>
      fauxToolCall(SUBAGENT_TOOL_NAME, input, { id: `call-${index + 1}` }),
    ),
    { stopReason: "toolUse" },
  );
const start = (name: string, brief = BRIEF) => ({
  action: "start",
  name,
  brief,
});
const say = (text: string): AssistantMessage => fauxAssistantMessage(text);

const isSubagent = (request: ModelRequest): boolean =>
  systemText(request.context).includes(DELEGATED);
const isReport = (request: ModelRequest): boolean =>
  request.lastText.startsWith("Report of the sub-agent");

/** The results of the sub-agent tool in the request, each as whether it failed and its text. */
function toolResults(request: ModelRequest | undefined) {
  return (request?.context.messages ?? [])
    .filter(
      (message): message is ToolResultMessage => message.role === "toolResult",
    )
    .map((message) => ({
      isError: message.isError,
      text: message.content
        .flatMap((block) => (block.type === "text" ? [block.text] : []))
        .join(""),
    }));
}

/** The reports in the root conversation, each as the web tier reads its entry. */
async function reports(rig: Rig) {
  const root = await rig.transcript(ROOT_CONVERSATION_ID);
  return root.entries
    .filter((entry) => entry.kind === SUBAGENT_REPORT_ENTRY_KIND)
    .map(readSubagentReport);
}

/** The sub-agents of the root conversation, as the web tier reads their document. */
async function subagents(rig: Rig) {
  const root = await rig.transcript(ROOT_CONVERSATION_ID, [SUBAGENTS]);
  const document = root.document(SUBAGENTS);
  return document === undefined ? undefined : readSubagents(document);
}

/** Resolves once at least `count` inputs wait in the queue of the coordinating agent's conversation. */
async function inputsWait(rig: Rig, count: number): Promise<void> {
  const inbox = {
    kind: "pi.inbox",
    scope: { kind: "conversation", conversationId: ROOT_CONVERSATION_ID },
  } as const;
  for (;;) {
    // Asked for before the read, so a commit that is stored during the read is not missed.
    const stored = rig.nextCommit();
    const held = (await rig.transcript(ROOT_CONVERSATION_ID, [inbox])).document(
      inbox,
    );
    if (((held?.items as unknown[] | undefined)?.length ?? 0) >= count) return;
    await stored;
  }
}

/** A run in which the coordinating agent starts the sub-agent "literature", which answers `FINDING`. */
async function delegated(): Promise<Rig> {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) => {
    if (isSubagent(request)) return say(FINDING);
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    if (isReport(request)) return say("The literature supports PP1.");
    return say("The sweep is under way.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF, "max"));
  expect(await rig.start().ended).toBe("released");
  return rig;
}

test("a sub-agent's final answer arrives in the coordinating agent's conversation and starts its next run", async () => {
  const rig = await delegated();

  const coordinating = rig.requests.filter((request) => !isSubagent(request));
  expect(coordinating.map((request) => request.lastText)).toEqual([
    KICKOFF,
    'Started the sub-agent "literature".',
    `Report of the sub-agent "literature":\n\n${FINDING}`,
  ]);
});

test("a report is stored as an entry of its own kind that holds the sub-agent's conversation and its answer", async () => {
  const rig = await delegated();

  const root = await rig.transcript(ROOT_CONVERSATION_ID);
  const [child] = root.children;
  expect(
    root.entries
      .filter((entry) => entry.kind === "themis.subagent-report")
      .map((entry) => entry.data),
  ).toEqual([{ conversationId: child?.id as number, answer: FINDING }]);
  // The curator's turns are the entries of Pi's user kind, and the report is none of them.
  expect(root.entries.filter((entry) => entry.kind === "pi.user")).toHaveLength(
    1,
  );
});

test("a sub-agent's answer that stopped at the output limit is reported with its text and as cut off", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) => {
    if (isSubagent(request)) {
      return fauxAssistantMessage("Two papers report segre", {
        stopReason: "length",
      });
    }
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    if (isReport(request)) return say("The sweep has to be repeated.");
    return say("The sweep is under way.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));

  expect(await rig.start().ended).toBe("released");

  expect(rig.requests.find(isReport)?.lastText).toBe(
    'Report of the sub-agent "literature", whose answer was cut off at the model\'s output limit:\n\nTwo papers report segre',
  );
  expect(await reports(rig)).toMatchObject([
    { answer: "Two papers report segre", answerCutOff: true },
  ]);
});

test("the document of the sub-agents records the call that started each one, its conversation, name and brief", async () => {
  const rig = await delegated();

  const root = await rig.transcript(ROOT_CONVERSATION_ID, [SUBAGENTS]);
  const [child] = root.children;
  expect(child?.owner?.conversationId).toBe(ROOT_CONVERSATION_ID);
  expect(child).toBeDefined();
  expect(await subagents(rig)).toEqual([
    {
      name: "literature",
      callId: "call-1",
      conversationId: child?.id as ConversationId,
      brief: BRIEF,
    },
  ]);
});

test("a sub-agent starts from the brief alone, at the coordinating agent's model and effort", async () => {
  const rig = await delegated();

  const [request] = rig.requests.filter(isSubagent);
  expect(
    request?.context.messages
      .filter((message) => message.role !== "system")
      .map((message) => [message.role, message.content]),
  ).toEqual([["user", BRIEF]]);
  expect([request?.modelId, request?.reasoning]).toEqual([MODEL_ID, "max"]);
});

test("a sub-agent is offered the six tools and not the sub-agent tool", async () => {
  const rig = await delegated();

  const [subagent] = rig.requests.filter(isSubagent);
  const [coordinating] = rig.requests.filter((request) => !isSubagent(request));
  expect(offeredTools(subagent?.context ?? { messages: [] })).toEqual([
    "shell",
    "read",
    "write",
    "edit",
    "glob",
    "grep",
  ]);
  expect(offeredTools(coordinating?.context ?? { messages: [] })).toContain(
    SUBAGENT_TOOL_NAME,
  );
});

test("a further message reaches the conversation that the sub-agent kept", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) => {
    if (isSubagent(request)) {
      return say(
        request.lastText === BRIEF ? FINDING : "Yes, in two families.",
      );
    }
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    if (request.lastText.endsWith(FINDING)) {
      return delegate({
        action: "message",
        name: "literature",
        message: "Does the 2019 paper report segregation?",
      });
    }
    return say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));

  await rig.start().ended;

  const second = rig.requests.filter(isSubagent)[1];
  expect(
    second?.context.messages
      .filter((message) => message.role !== "system")
      .map((message) => message.role),
  ).toEqual(["user", "assistant", "user"]);
  expect(second?.lastText).toBe("Does the 2019 paper report segregation?");
  expect(await reports(rig)).toEqual([
    expect.objectContaining({ answer: FINDING }),
    expect.objectContaining({ answer: "Yes, in two families." }),
  ]);
});

test("stopping a sub-agent cancels its tool call, and no report follows", async () => {
  const rig = new Rig();
  const cancelled = Promise.withResolvers<void>();
  rig.host.tool("shell", async function* (_request, signal) {
    signal?.addEventListener("abort", () => cancelled.resolve());
    await new Promise(() => {});
    yield textResult("never");
  });
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const atWork = rig.host.nextCall();
  rig.model(async (request) => {
    if (isSubagent(request)) {
      return fauxAssistantMessage(
        fauxToolCall("shell", { command: "sleep 600", intent: "wait" }),
        { stopReason: "toolUse" },
      );
    }
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    if (request.lastText.startsWith("Started")) {
      await atWork;
      return delegate({ action: "stop", name: "literature" });
    }
    return say("Stopped it.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));

  const end = await rig.start().ended;
  await cancelled.promise;

  expect(end).toBe("released");
  expect(toolResults(rig.requests.at(-1)).at(-1)).toEqual({
    isError: false,
    text: 'The sub-agent "literature" was at work, and its run is aborted if it had not ended by then. An aborted run sends no report.',
  });
  expect(await reports(rig)).toEqual([]);
});

test("a stop ends where an entry write waits in the sub-agent's queue, and leaves the write there", async () => {
  // Pi itself with the sub-agent tool, so that the test can queue a write in the sub-agent's
  // conversation, as a compaction queues its summary.
  const atItsCommand = Promise.withResolvers<void>();
  const command = defineExtension({
    name: "test-shell",
    tools: [
      defineTool({
        name: "shell",
        description: "Run a command.",
        parameters: { type: "object", properties: {} },
        execute: (_args, _api, callContext) => {
          atItsCommand.resolve();
          return new Promise((_, reject) => {
            callContext.abortSignal?.addEventListener("abort", () =>
              reject(callContext.abortSignal?.reason),
            );
          });
        },
      }),
    ],
  });
  const store = new FakeSessionStore({ replyByteBudget: 1 << 20 });
  store.createSession();
  const scripted = await openScriptedHarness(store, {
    extensions: [Subagents, command],
  });
  const writeWaits = Promise.withResolvers<void>();
  scripted.model.setResponses(
    Array.from({ length: 4 }, () => async (request) => {
      const users = request.messages.filter(
        (message) => message.role === "user",
      );
      if (JSON.stringify(users[0]?.content).includes(BRIEF)) {
        return fauxAssistantMessage(fauxToolCall("shell", {}), {
          stopReason: "toolUse",
        });
      }
      const results = request.messages.filter(
        (message) => message.role === "toolResult",
      ).length;
      if (results === 0) return delegate(start("literature"));
      if (results === 1) {
        await writeWaits.promise;
        return delegate({ action: "stop", name: "literature" });
      }
      return say("Stopped it.");
    }),
  );
  const context = BACKGROUND_CONTEXT;
  const kickedOff = await scripted.root.submit(
    { type: "input", content: KICKOFF },
    context,
  );
  await atItsCommand.promise;
  const listed = await scripted.harness.snapshot(
    SubagentsDoc,
    ROOT_CONVERSATION_ID,
    context,
  );
  const childId = listed?.subagents[0]?.conversationId as ConversationId;
  const child = await scripted.harness.conversation(childId, context);
  // A write that the model reads waits for the run's next boundary.
  await child?.submit(
    {
      type: "write",
      entry: {
        kind: "test.note",
        model: [{ role: "user", content: "A note.", timestamp: 1 }],
      },
    },
    context,
  );
  writeWaits.resolve();

  const settled = await kickedOff.wait(context);

  expect(settled.status).toBe("done");
  const live = await scripted.harness.snapshot(LiveDoc, childId, context);
  const inbox = await scripted.harness.snapshot(InboxDoc, childId, context);
  expect(live?.run).toBeUndefined();
  expect(inbox?.items.map((item) => item.mode)).toEqual(["write"]);
  await scripted.close();
});

/**
 * A session in which the coordinating agent has started `count` sub-agents named s1, s2 and so on,
 * each of which answers once `release(name)` is called, and then answers `then` to what comes next.
 */
function fanOut(
  count: number,
  then: (request: ModelRequest) => AssistantMessage | Promise<AssistantMessage>,
) {
  const rig = new Rig();
  const names = Array.from({ length: count }, (_, index) => `s${index + 1}`);
  const gates = new Map<string, PromiseWithResolvers<void>>();
  const gate = (name: string): PromiseWithResolvers<void> => {
    const made = gates.get(name) ?? Promise.withResolvers<void>();
    gates.set(name, made);
    return made;
  };
  let releasedAll = false;
  rig.model(async (request) => {
    if (isSubagent(request)) {
      const name = request.lastText.replace("Brief for ", "");
      if (!releasedAll) await gate(name).promise;
      return say(`Answer of ${name}.`);
    }
    if (request.lastText === KICKOFF) {
      return delegate(...names.map((name) => start(name, `Brief for ${name}`)));
    }
    return then(request);
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));
  return {
    rig,
    release: (name: string) => gate(name).resolve(),
    releaseAll: () => {
      releasedAll = true;
      for (const made of gates.values()) made.resolve();
    },
  };
}

test("a stop of a sub-agent without a run says that none was in progress", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  let stopped = false;
  rig.model((request) => {
    if (isSubagent(request)) return say(FINDING);
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    if (isReport(request) && !stopped) {
      stopped = true;
      return delegate({ action: "stop", name: "literature" });
    }
    return say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));

  await rig.start().ended;

  expect(toolResults(rig.requests.at(-1)).at(-1)).toEqual({
    isError: false,
    text: 'The sub-agent "literature" had no run in progress.',
  });
});

/**
 * A run in which the coordinating agent starts one sub-agent, which answers at once, and takes
 * its report. `beforeCommit` sees each `Commit` request by its number, and `asked` each model
 * request.
 */
function delegation(
  beforeCommit: (number: number, rig: Rig) => Promise<void> | undefined,
  asked: (request: ModelRequest) => void = () => {},
) {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP, IdleResponse_Answer.STOP);
  rig.model((request) => {
    asked(request);
    if (isSubagent(request)) return say(FINDING);
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    return say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));
  const running = rig.start({
    beforeCommit: (number) => beforeCommit(number, rig),
  });
  return { rig, ended: running.ended };
}

// Each commit of such a run behind the kickoff's acknowledgement, by its number. The loop hands
// the kickoff over in the commits before, and reads no inbound message meanwhile.
let afterKickoff = 0;
let last = 0;
await delegation((number, rig) => {
  if (afterKickoff === 0 && rig.inbound.acknowledged.length > 0) {
    afterKickoff = number;
  }
  last = number;
  return undefined;
}).ended;
const COMMITS_OF_A_DELEGATION = Array.from(
  { length: last - afterKickoff + 1 },
  (_, index) => [afterKickoff + index],
);

test.each(COMMITS_OF_A_DELEGATION)(
  "no model request follows an interrupt that is taken up while commit %i of a delegation is on its way",
  async (held) => {
    let acknowledged = false;
    const askedAfterwards: string[] = [];
    // The interrupt arrives with the held commit, and the commit goes on once the loop has read
    // the interrupt, so the aborts meet the delegation at that step.
    const { rig, ended } = delegation(
      (number, rig) => {
        if (number !== held) return undefined;
        rig.inbound.append("r-2", INTERRUPT);
        return rig.inbound.readOf("r-2");
      },
      (request) => {
        if (acknowledged) askedAfterwards.push(request.lastText);
      },
    );
    void rig.inbound.acknowledgementOf("r-2").then(() => {
      acknowledged = true;
    });
    await ended;

    expect(rig.inbound.acknowledged.at(-1)).toEqual({
      requestId: "r-2",
      result: "delivered",
    });
    expect(askedAfterwards).toEqual([]);
  },
);

test.each(COMMITS_OF_A_DELEGATION)(
  "a sub-agent whose start an interrupt met at commit %i of a delegation is asked nothing without its brief",
  async (held) => {
    const rig = new Rig();
    // The curator goes on once the interrupt has left nothing to run.
    rig.host.answerIdle(() => {
      rig.inbound.append("r-3", {
        case: "steer",
        value: { text: "Ask the sub-agent about the segregation." },
      });
      return IdleResponse_Answer.CONTINUE;
    }, IdleResponse_Answer.STOP);
    rig.model((request) => {
      if (isSubagent(request)) return say(FINDING);
      if (request.lastText === KICKOFF) return delegate(start("literature"));
      if (request.lastText === "Ask the sub-agent about the segregation.") {
        return delegate({
          action: "message",
          name: "literature",
          message: "Is the segregation convincing?",
        });
      }
      return say("Noted.");
    });
    rig.inbound.append("r-1", kickoff(KICKOFF));

    await rig.start({
      beforeCommit: (number) => {
        if (number !== held) return undefined;
        rig.inbound.append("r-2", INTERRUPT);
        return rig.inbound.readOf("r-2");
      },
    }).ended;

    const askedWithoutTheBrief = rig.requests
      .filter(isSubagent)
      .filter(
        (request) => !JSON.stringify(request.context.messages).includes(BRIEF),
      )
      .map((request) => request.lastText);
    expect(askedWithoutTheBrief).toEqual([]);
  },
);

test("an interrupt aborts the run of a sub-agent, and no report follows", async () => {
  const rig = new Rig();
  const cancelled = Promise.withResolvers<void>();
  rig.host.tool("shell", async function* (_request, signal) {
    signal?.addEventListener("abort", () => cancelled.resolve());
    await new Promise(() => {});
    yield textResult("never");
  });
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) => {
    if (isSubagent(request)) {
      return fauxAssistantMessage(
        fauxToolCall("shell", { command: "sleep 600", intent: "wait" }),
        { stopReason: "toolUse" },
      );
    }
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    return say("The sweep is under way.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));
  const running = rig.start();

  await rig.host.nextCall();
  rig.inbound.append("r-2", INTERRUPT);
  await cancelled.promise;
  const end = await running.ended;

  expect(end).toBe("released");
  expect(rig.inbound.acknowledged.at(-1)).toEqual({
    requestId: "r-2",
    result: "delivered",
  });
  expect(await reports(rig)).toEqual([]);
});

test("an interrupt that finds only a sub-agent in a run halts the session", async () => {
  const rig = new Rig();
  rig.host.tool("shell", async function* () {
    await new Promise(() => {});
    yield textResult("never");
  });
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) => {
    if (isSubagent(request)) {
      return fauxAssistantMessage(
        fauxToolCall("shell", { command: "sleep 600", intent: "wait" }),
        { stopReason: "toolUse" },
      );
    }
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    return say("The sweep is under way.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));
  const running = rig.start();
  await rig.host.nextCall();
  const live = {
    kind: "pi.live",
    scope: { kind: "conversation", conversationId: ROOT_CONVERSATION_ID },
  } as const;
  for (;;) {
    const committed = rig.nextCommit();
    const root = await rig.transcript(ROOT_CONVERSATION_ID, [live]);
    if (root.document(live)?.run === undefined) break;
    await committed;
  }
  expect(
    JSON.stringify(
      (await rig.transcript(ROOT_CONVERSATION_ID)).entries.at(-1)?.model,
    ),
    "the coordinating agent's run has ended with its answer",
  ).toContain("The sweep is under way.");

  rig.inbound.append("r-2", INTERRUPT);
  await running.ended;

  const { documents } = await rig.transcript(ROOT_CONVERSATION_ID, [
    HALT_ADDRESS,
  ]);
  expect(sessionHalted(documents)).toBe(true);
});

/** Whether storage holds no run of any conversation and a reporter with its report still to hand over. */
async function onlyAReporterAtWork(rig: Rig): Promise<boolean> {
  const { children } = await rig.transcript(ROOT_CONVERSATION_ID);
  const conversations = [
    ROOT_CONVERSATION_ID,
    ...children.map((child) => child.id),
  ];
  const reply = await rig.store.client({}).readTranscript({
    conversationId: BigInt(ROOT_CONVERSATION_ID),
    documents: documentReads(conversations.flatMap(turnDocuments), new Map()),
    tasks: REPORTERS_AT_WORK,
  });
  const { documents, tasks } = replayTranscript(reply, new Map());
  const running = conversations.some(
    (id) => conversationState(documents, id).live?.run !== undefined,
  );
  return !running && tasks.length > 0;
}

// The number of the commit of a delegation that ends the sub-agent's run after the coordinating
// agent's own: behind it no conversation has a run, and the reporter has not handed the report over.
let leavesOnlyAReporter = 0;
await delegation(async (number, rig) => {
  if (leavesOnlyAReporter === 0 && (await onlyAReporterAtWork(rig))) {
    leavesOnlyAReporter = number - 1;
  }
}).ended;

test("an interrupt that finds only a reporter at work, and no run in any conversation, halts the session", async () => {
  expect(
    leavesOnlyAReporter,
    "a commit of a delegation leaves only a reporter at work",
  ).toBeGreaterThan(0);
  const { rig, ended } = delegation((number, rig) => {
    if (number !== leavesOnlyAReporter) return undefined;
    rig.inbound.append("r-2", INTERRUPT);
    return rig.inbound.readOf("r-2");
  });

  await ended;

  expect(
    await reports(rig),
    "the interrupt came before the reporter handed its report over",
  ).toEqual([]);
  const { documents } = await rig.transcript(ROOT_CONVERSATION_ID, [
    HALT_ADDRESS,
  ]);
  expect(sessionHalted(documents)).toBe(true);
});

const LIMIT =
  "8 sub-agents are at work, which is the most at the same time. A sub-agent stops counting when its run ends.";

test("a ninth sub-agent is refused while eight are at work", async () => {
  expect(MAX_SUBAGENTS_AT_WORK).toBe(8);
  let asked = false;
  const refusal = Promise.withResolvers<ModelRequest>();
  const { rig, releaseAll } = fanOut(8, (request) => {
    if (!asked) {
      asked = true;
      return delegate(start("s9"));
    }
    if (toolResults(request).length === 9) refusal.resolve(request);
    return say("Noted.");
  });
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const running = rig.start();

  const refused = await refusal.promise;
  releaseAll();
  await running.ended;

  expect(toolResults(refused).at(-1)).toEqual({ isError: true, text: LIMIT });
  expect((await subagents(rig))?.map((subagent) => subagent.name)).toEqual([
    "s1",
    "s2",
    "s3",
    "s4",
    "s5",
    "s6",
    "s7",
    "s8",
  ]);
});

test("of nine starts in one reply, eight sub-agents start and the ninth is refused", async () => {
  const afterStarts = Promise.withResolvers<ModelRequest>();
  const { rig, releaseAll } = fanOut(9, (request) => {
    if (toolResults(request).length === 9) afterStarts.resolve(request);
    return say("Noted.");
  });
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const running = rig.start();

  const results = toolResults(await afterStarts.promise);
  releaseAll();
  await running.ended;

  expect(results.filter((result) => !result.isError)).toHaveLength(8);
  expect(results.filter((result) => result.isError)).toEqual([
    { isError: true, text: LIMIT },
  ]);
});

test("a sub-agent whose run has ended does not count, so another can start", async () => {
  let started = false;
  const { rig, release, releaseAll } = fanOut(8, (request) => {
    if (isReport(request) && !started) {
      started = true;
      return delegate(start("s9"));
    }
    if (request.lastText.startsWith('Started the sub-agent "s9"')) releaseAll();
    return say("Noted.");
  });
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const running = rig.start();

  while (rig.requests.filter(isSubagent).length < 8) await rig.nextCommit();
  release("s3");
  await running.ended;

  expect((await subagents(rig))?.map((subagent) => subagent.name)).toEqual([
    "s1",
    "s2",
    "s3",
    "s4",
    "s5",
    "s6",
    "s7",
    "s8",
    "s9",
  ]);
});

test("at the limit, a message for a sub-agent at work is sent and one for an idle sub-agent is refused", async () => {
  // s1 has reported and is idle, and s2 to s9 are at work.
  let step = 0;
  const sent = Promise.withResolvers<ModelRequest>();
  const { rig, release, releaseAll } = fanOut(1, (request) => {
    if (isReport(request) && step === 0) {
      step = 1;
      return delegate(
        ...["s2", "s3", "s4", "s5", "s6", "s7", "s8", "s9"].map((name) =>
          start(name, `Brief for ${name}`),
        ),
      );
    }
    if (step === 1) {
      step = 2;
      return delegate(
        { action: "message", name: "s1", message: "One more question." },
        { action: "message", name: "s2", message: "One more question." },
      );
    }
    if (step === 2) {
      step = 3;
      sent.resolve(request);
    }
    return say("Noted.");
  });
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const running = rig.start();

  release("s1");
  const afterMessages = await sent.promise;
  releaseAll();
  await running.ended;

  expect(toolResults(afterMessages).slice(-2)).toEqual([
    { isError: true, text: LIMIT },
    {
      isError: false,
      text: 'Sent to the sub-agent "s2".',
    },
  ]);
});

test("status says of a sub-agent whose report waits behind the coordinating agent's run that it is idle and its report waits", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const reportWaits = Promise.withResolvers<void>();
  rig.model(async (request) => {
    if (isSubagent(request)) return say(FINDING);
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    if (request.lastText.startsWith("Started")) {
      await reportWaits.promise;
      return delegate({ action: "status" });
    }
    return say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));
  const running = rig.start();
  await inputsWait(rig, 1);

  reportWaits.resolve();
  await running.ended;

  const afterStatus = rig.requests.find(
    (request) => !isSubagent(request) && toolResults(request).length === 2,
  );
  expect(toolResults(afterStatus).at(-1)).toEqual({
    isError: false,
    text: "literature: idle; its report waits for the end of your run",
  });
});

test("status says of a sub-agent that works on a further message while its first report waits that it is at work and an earlier report waits", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const reportWaits = Promise.withResolvers<void>();
  const statusRead = Promise.withResolvers<void>();
  rig.model(async (request) => {
    if (isSubagent(request)) {
      if (request.lastText !== BRIEF) await statusRead.promise;
      return say(FINDING);
    }
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    if (request.lastText.startsWith("Started")) {
      await reportWaits.promise;
      return delegate({
        action: "message",
        name: "literature",
        message: "Is the segregation convincing?",
      });
    }
    if (request.lastText.startsWith("Sent")) {
      return delegate({ action: "status" });
    }
    statusRead.resolve();
    return say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));
  const running = rig.start();
  await inputsWait(rig, 1);

  reportWaits.resolve();
  await running.ended;

  const afterStatus = rig.requests.find(
    (request) => !isSubagent(request) && toolResults(request).length === 3,
  );
  expect(toolResults(afterStatus).at(-1)).toEqual({
    isError: false,
    text: "literature: at work; an earlier report of it waits for the end of your run",
  });
});

test("status says of a sub-agent whose report has arrived that it is idle with no report to come, and of one with a run that it is at work", async () => {
  let asked = false;
  const answered = Promise.withResolvers<ModelRequest>();
  const { rig, release, releaseAll } = fanOut(2, (request) => {
    if (isReport(request) && !asked) {
      asked = true;
      return delegate({ action: "status" });
    }
    if (toolResults(request).length === 3) answered.resolve(request);
    return say("Noted.");
  });
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const running = rig.start();

  release("s1");
  const afterStatus = await answered.promise;
  releaseAll();
  await running.ended;

  expect(toolResults(afterStatus).at(-1)).toEqual({
    isError: false,
    text: "s1: idle; no report of it is to come\ns2: at work",
  });
});

test("two messages that one run of a sub-agent answers are reported once", async () => {
  const rig = new Rig();
  const release = Promise.withResolvers<void>();
  rig.host.tool("shell", async function* () {
    await release.promise;
    yield textResult("ran");
  });
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const atWork = rig.host.nextCall();
  rig.model(async (request) => {
    if (isSubagent(request)) {
      return request.lastText === BRIEF
        ? fauxAssistantMessage(
            fauxToolCall("shell", { command: "make", intent: "build" }),
            { stopReason: "toolUse" },
          )
        : say(FINDING);
    }
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    if (request.lastText.startsWith("Started")) {
      await atWork;
      return delegate({
        action: "message",
        name: "literature",
        message: "Look at the 2019 paper too.",
      });
    }
    if (request.lastText.startsWith("Sent")) release.resolve();
    return say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));

  await rig.start().ended;

  // The message joined the run after its round of tools, so the run's one answer covers both.
  expect(rig.requests.filter(isSubagent).at(-1)?.lastText).toBe(
    "Look at the 2019 paper too.",
  );
  expect(await reports(rig)).toEqual([
    expect.objectContaining({ answer: FINDING }),
  ]);
});

test("two messages that one run of a sub-agent had taken up are reported once when the run fails", async () => {
  const rig = new Rig();
  const release = Promise.withResolvers<void>();
  rig.host.tool("shell", async function* () {
    await release.promise;
    yield textResult("ran");
  });
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const atWork = rig.host.nextCall();
  rig.model(async (request) => {
    if (isSubagent(request)) {
      return request.lastText === BRIEF
        ? fauxAssistantMessage(
            fauxToolCall("shell", { command: "make", intent: "build" }),
            { stopReason: "toolUse" },
          )
        : fauxAssistantMessage("", {
            stopReason: "error",
            errorMessage: "overloaded",
          });
    }
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    if (request.lastText.startsWith("Started")) {
      await atWork;
      return delegate({
        action: "message",
        name: "literature",
        message: "Look at the 2019 paper too.",
      });
    }
    if (request.lastText.startsWith("Sent")) release.resolve();
    return say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));

  await rig.start({ settings: { retry: { enabled: false } } }).ended;

  // The message joined the run after its round of tools, so the failed request ends a run of both.
  expect(rig.requests.filter(isSubagent).at(-1)?.lastText).toBe(
    "Look at the 2019 paper too.",
  );
  expect(await reports(rig)).toEqual([{ conversationId: expect.any(Number) }]);
});

test("a sub-agent's run that ends without an answer is reported without one, and the coordinating agent reads why", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) => {
    if (isSubagent(request)) {
      return fauxAssistantMessage("", {
        stopReason: "error",
        errorMessage: "overloaded",
      });
    }
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    return say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));

  await rig.start({ settings: { retry: { enabled: false } } }).ended;

  expect(await reports(rig)).toEqual([{ conversationId: expect.any(Number) }]);
  expect(rig.requests.at(-1)?.lastText).toBe(
    'The run of the sub-agent "literature" ended without an answer (model_error: overloaded). Its conversation is kept.',
  );
});

test.each([
  [
    "a start under a name that is taken",
    start("literature"),
    'A sub-agent named "literature" exists. The action "message" sends it a further message.',
  ],
  [
    "a message for a name that no sub-agent has",
    { action: "message", name: "review", message: "Check the draft." },
    'No sub-agent is named "review".',
  ],
  [
    "a stop for a name that no sub-agent has",
    { action: "stop", name: "review" },
    'No sub-agent is named "review".',
  ],
  [
    "a start without a brief",
    { action: "start", name: "review" },
    'The action "start" takes a brief.',
  ],
  [
    "a message without a name",
    { action: "message", message: "Check." },
    'The action "message" takes a name.',
  ],
  [
    "a start with a message beside its brief",
    { action: "start", name: "review", brief: "Review it.", message: "Now." },
    'The action "start" takes no message.',
  ],
] as const)(
  "%s is an error result that says why",
  async (_what, input, text) => {
    const rig = new Rig();
    rig.host.answerIdle(IdleResponse_Answer.STOP);
    let asked = false;
    const answered = Promise.withResolvers<ModelRequest>();
    rig.model((request) => {
      if (isSubagent(request)) return say(FINDING);
      if (request.lastText === KICKOFF) return delegate(start("literature"));
      if (!asked) {
        asked = true;
        return delegate(input);
      }
      if (toolResults(request).length === 2) answered.resolve(request);
      return say("Noted.");
    });
    rig.inbound.append("r-1", kickoff(KICKOFF));

    await rig.start().ended;

    expect(toolResults(await answered.promise).at(-1)).toEqual({
      isError: true,
      text,
    });
  },
);

test("the report of a sub-agent arrives in the harness that follows a crash", async () => {
  const rig = new Rig();
  const release = Promise.withResolvers<void>();
  let subagentAsked = 0;
  rig.model(async (request) => {
    if (isSubagent(request)) {
      // The first request is the one that the crash cuts off.
      if (++subagentAsked === 1) await release.promise;
      return say(FINDING);
    }
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    return say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));
  const crashed = rig.start();
  while (subagentAsked === 0) await rig.nextCommit();

  // The next worker takes the lease, so whatever the first harness still receives, it stores nothing.
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const following = rig.start({ settings: { retry: { baseDelayMs: 1 } } });
  crashed.terminate();
  release.resolve();
  await crashed.ended.catch(() => {});
  await following.ended;

  expect(await reports(rig)).toEqual([
    expect.objectContaining({ answer: FINDING }),
  ]);
});

test("a report that waits behind a run that is interrupted is kept, and the next run takes it up", async () => {
  const rig = new Rig();
  rig.host.tool("shell", async function* () {
    await new Promise(() => {});
    yield textResult("never");
  });
  // The curator's next message arrives once the interrupt has left nothing to run.
  rig.host.answerIdle(() => {
    rig.inbound.append("r-3", {
      case: "steer",
      value: { text: "Go on without the command." },
    });
    return IdleResponse_Answer.CONTINUE;
  }, IdleResponse_Answer.STOP);
  rig.model((request) => {
    if (isSubagent(request)) return say(FINDING);
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    if (request.lastText.startsWith("Started")) {
      return fauxAssistantMessage(
        fauxToolCall("shell", { command: "sleep 600", intent: "wait" }),
        { stopReason: "toolUse" },
      );
    }
    return say("Taken up.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));
  const running = rig.start();
  await inputsWait(rig, 1);

  rig.inbound.append("r-2", INTERRUPT);
  await running.ended;

  expect(await reports(rig)).toEqual([
    expect.objectContaining({ answer: FINDING }),
  ]);
  expect(
    rig.requests
      .at(-1)
      ?.context.messages.filter((message) => message.role === "user")
      .map((message) => message.content),
  ).toEqual([
    KICKOFF,
    `Report of the sub-agent "literature":\n\n${FINDING}`,
    "Go on without the command.",
  ]);
});

test("two reports that wait behind a run reach the coordinating agent together, in its next run", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const bothWait = Promise.withResolvers<void>();
  rig.model(async (request) => {
    if (isSubagent(request)) return say(`Finding of ${request.lastText}`);
    if (request.lastText === KICKOFF) {
      return delegate(start("first", "one"), start("second", "two"));
    }
    if (request.lastText.startsWith("Started")) await bothWait.promise;
    return say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));
  const running = rig.start();
  await inputsWait(rig, 2);

  bothWait.resolve();
  await running.ended;

  const reportsRead = rig.requests
    .filter((request) => !isSubagent(request))
    .map(
      (request) =>
        request.context.messages.filter(
          (message) =>
            message.role === "user" &&
            JSON.stringify(message.content).includes("Report of the sub-agent"),
        ).length,
    );
  expect(reportsRead).toEqual([0, 0, 2]);
});

test("a message that waits behind a sub-agent's run which fails starts a run of the sub-agent, and both runs are reported", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const messageWaits = Promise.withResolvers<void>();
  rig.model(async (request) => {
    if (isSubagent(request)) {
      if (request.lastText !== BRIEF) return say("Yes, in two families.");
      await messageWaits.promise;
      return fauxAssistantMessage("", {
        stopReason: "error",
        errorMessage: "overloaded",
      });
    }
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    if (request.lastText.startsWith("Started")) {
      return delegate({
        action: "message",
        name: "literature",
        message: "Is the segregation convincing?",
      });
    }
    return say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));
  const running = rig.start({ settings: { retry: { enabled: false } } });
  let queued = 0;
  while (queued === 0) {
    await rig.nextCommit();
    const [child] = (await rig.transcript(ROOT_CONVERSATION_ID)).children;
    if (child === undefined) continue;
    const inbox = {
      kind: "pi.inbox",
      scope: { kind: "conversation", conversationId: child.id },
    } as const;
    const held = (await rig.transcript(child.id, [inbox])).document(inbox);
    queued = (held?.items as unknown[] | undefined)?.length ?? 0;
  }

  messageWaits.resolve();
  await running.ended;

  expect(await reports(rig)).toEqual([
    { conversationId: expect.any(Number) },
    { conversationId: expect.any(Number), answer: "Yes, in two families." },
  ]);
});

test("a message that waits behind a sub-agent's run which the agent loop faults starts a run of the sub-agent, and both runs are reported", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const messageWaits = Promise.withResolvers<void>();
  rig.model(async (request) => {
    if (isSubagent(request)) {
      if (request.lastText !== BRIEF) return say("Yes, in two families.");
      await messageWaits.promise;
      // A number that is no JSON, which the agent loop cannot store: the run's task throws.
      return fauxAssistantMessage(
        fauxToolCall("shell", {
          command: "make",
          intent: "build",
          timeout_s: Number.NaN,
        }),
        { stopReason: "toolUse" },
      );
    }
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    if (request.lastText.startsWith("Started")) {
      return delegate({
        action: "message",
        name: "literature",
        message: "Is the segregation convincing?",
      });
    }
    return say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));
  const running = rig.start();
  let queued = 0;
  while (queued === 0) {
    await rig.nextCommit();
    const [child] = (await rig.transcript(ROOT_CONVERSATION_ID)).children;
    if (child === undefined) continue;
    const inbox = {
      kind: "pi.inbox",
      scope: { kind: "conversation", conversationId: child.id },
    } as const;
    const held = (await rig.transcript(child.id, [inbox])).document(inbox);
    queued = (held?.items as unknown[] | undefined)?.length ?? 0;
  }

  messageWaits.resolve();
  await running.ended;

  expect(rig.requests.filter(isSubagent).at(-1)?.lastText).toBe(
    "Is the segregation convincing?",
  );
  expect(await reports(rig)).toEqual([
    { conversationId: expect.any(Number) },
    { conversationId: expect.any(Number), answer: "Yes, in two families." },
  ]);
});

test.each([
  ["the stop first", 0],
  ["the message first", 1],
])(
  "a sub-agent that one reply stops and sends a message, %s, is idle once nothing is left to run",
  async (_order, stopAt) => {
    const rig = new Rig();
    rig.host.tool("shell", async function* () {
      await new Promise(() => {});
      yield textResult("never");
    });
    // The curator asks once the stop and the message have left nothing to run.
    rig.host.answerIdle(() => {
      rig.inbound.append("r-2", {
        case: "steer",
        value: { text: "Which sub-agents are at work?" },
      });
      return IdleResponse_Answer.CONTINUE;
    }, IdleResponse_Answer.STOP);
    const atItsCommand = rig.host.nextCall();
    rig.model(async (request) => {
      if (isSubagent(request)) {
        return request.lastText === BRIEF
          ? fauxAssistantMessage(
              fauxToolCall("shell", { command: "sleep 600", intent: "wait" }),
              { stopReason: "toolUse" },
            )
          : say("Yes, in two families.");
      }
      if (request.lastText === KICKOFF) return delegate(start("literature"));
      if (request.lastText.startsWith("Started")) {
        await atItsCommand;
        const both: Record<string, string>[] = [
          {
            action: "message",
            name: "literature",
            message: "Is the segregation convincing?",
          },
        ];
        both.splice(stopAt, 0, { action: "stop", name: "literature" });
        return delegate(...both);
      }
      if (request.lastText === "Which sub-agents are at work?") {
        return delegate({ action: "status" });
      }
      return say("Noted.");
    });
    rig.inbound.append("r-1", kickoff(KICKOFF));

    await rig.start().ended;

    const asked = rig.requests.findLast(
      (request) => !isSubagent(request) && toolResults(request).length > 0,
    );
    expect(toolResults(asked).at(-1)).toEqual({
      isError: false,
      text: "literature: idle; no report of it is to come",
    });
  },
);

test("a stop discards a message of the same reply that had not reached an idle sub-agent, and a later message arrives", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  let replied = 0;
  rig.model((request) => {
    if (isSubagent(request)) {
      return request.lastText === BRIEF ? say(FINDING) : say("Later answer.");
    }
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    if (isReport(request) && replied === 0) {
      replied = 1;
      return delegate(
        { action: "message", name: "literature", message: "Second." },
        { action: "stop", name: "literature" },
      );
    }
    if (replied === 1 && toolResults(request).length === 3) {
      replied = 2;
      return delegate({
        action: "message",
        name: "literature",
        message: "Third.",
      });
    }
    return say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));

  await rig.start().ended;

  expect(
    rig.requests.filter(isSubagent).map((request) => request.lastText),
  ).toEqual([BRIEF, "Third."]);
  expect((await reports(rig)).map((report) => report.answer)).toEqual([
    FINDING,
    "Later answer.",
  ]);
});

test("a stop beside the start of its sub-agent leaves a sub-agent that is asked nothing, and its next message carries the brief", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  let messaged = false;
  rig.model((request) => {
    if (isSubagent(request)) return say(FINDING);
    if (request.lastText === KICKOFF) {
      return delegate(start("literature"), {
        action: "stop",
        name: "literature",
      });
    }
    if (!messaged) {
      messaged = true;
      return delegate({
        action: "message",
        name: "literature",
        message: "Is the segregation convincing?",
      });
    }
    return say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));

  await rig.start().ended;

  expect(
    rig.requests.filter(isSubagent).map((request) => request.lastText),
  ).toEqual([`${BRIEF}\n\nIs the segregation convincing?`]);
});

test.each([
  ["__proto__"],
  ["Has Space"],
  ["-leading-hyphen"],
  ["a".repeat(41)],
])(
  "a start under the name %p is refused, and no sub-agent is started",
  async (name) => {
    const rig = new Rig();
    rig.host.answerIdle(IdleResponse_Answer.STOP);
    rig.model((request) =>
      request.lastText === KICKOFF ? delegate(start(name)) : say("Noted."),
    );
    rig.inbound.append("r-1", kickoff(KICKOFF));

    await rig.start().ended;

    expect(toolResults(rig.requests.at(-1))).toEqual([
      { isError: true, text: expect.stringContaining("name") },
    ]);
    const root = await rig.transcript(ROOT_CONVERSATION_ID, [SUBAGENTS]);
    expect(root.children).toEqual([]);
    expect(root.document(SUBAGENTS)).toBeUndefined();
  },
);

test("a sub-agent that calls the sub-agent tool is told that it has no such tool, and nothing is started", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const refused = Promise.withResolvers<ModelRequest>();
  rig.model((request) => {
    if (isSubagent(request)) {
      if (request.lastText === BRIEF) return delegate(start("nested"));
      refused.resolve(request);
      return say(FINDING);
    }
    if (request.lastText === KICKOFF) return delegate(start("literature"));
    return say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));

  await rig.start().ended;

  expect(toolResults(await refused.promise)).toEqual([
    { isError: true, text: expect.stringContaining("not available") },
  ]);
  expect((await subagents(rig))?.map((subagent) => subagent.name)).toEqual([
    "literature",
  ]);
});

/** What a reader of the root conversation finds of its sub-agents, with each conversation as its place among the children. */
function readByTheWebTier(
  transcript: ReturnType<typeof replayTranscript>,
): unknown {
  const child = (conversationId: number) =>
    transcript.children.findIndex((each) => each.id === conversationId);
  const document = transcript.documents.get(
    documentAddressKey(SUBAGENTS),
  )?.value;
  return {
    subagents: readSubagents(document ?? {}).map((subagent) => ({
      ...subagent,
      conversationId: child(subagent.conversationId),
    })),
    reports: transcript.entries
      .filter((entry) => entry.kind === SUBAGENT_REPORT_ENTRY_KIND)
      .map((entry) => readSubagentReport(entry))
      .map((report) => ({
        ...report,
        conversationId: child(report.conversationId),
      })),
  };
}

test("the web tier reads a delegation of this harness as it reads one of the storage package's stand-in for a harness", async () => {
  const startCall = fauxAssistantMessage(
    [fauxToolCall(SUBAGENT_TOOL_NAME, start("reader"), { id: "call-start" })],
    { stopReason: "toolUse" },
  );
  const reads = { documents: documentReads([SUBAGENTS], new Map()) };

  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) => {
    if (isSubagent(request)) return say(FINDING);
    return request.lastText === KICKOFF ? startCall : say("Noted.");
  });
  rig.inbound.append("r-1", kickoff(KICKOFF));
  await rig.start().ended;
  const ofTheHarness = replayTranscript(
    await rig.store.client({}).readTranscript({
      conversationId: BigInt(ROOT_CONVERSATION_ID),
      ...reads,
    }),
    new Map(),
  );

  const store = new FakeSessionStore({ replyByteBudget: 1 << 20 });
  store.createSession();
  const scripted = await openScriptedHarness(store, {
    extensions: [subagentToolDouble],
  });
  const reported = Promise.withResolvers<void>();
  scripted.model.setResponses(
    Array.from({ length: 4 }, () => (request) => {
      const last = JSON.stringify(
        request.messages.findLast((message) => message.role !== "system")
          ?.content,
      );
      if (last.includes(BRIEF)) return say(FINDING);
      if (last.includes(KICKOFF)) return startCall;
      if (last.includes(FINDING)) reported.resolve();
      return say("Noted.");
    }),
  );
  await scripted.root.submit(
    { type: "input", content: KICKOFF },
    BACKGROUND_CONTEXT,
  );
  await reported.promise;
  await scripted.root.waitForIdle(BACKGROUND_CONTEXT);
  await scripted.close();
  const ofTheStandIn = replayTranscript(
    await store.client({}).readTranscript({
      conversationId: BigInt(ROOT_CONVERSATION_ID),
      ...reads,
    }),
    new Map(),
  );

  const read = {
    subagents: [
      { name: "reader", callId: "call-start", conversationId: 0, brief: BRIEF },
    ],
    reports: [{ conversationId: 0, answer: FINDING }],
  };
  expect(readByTheWebTier(ofTheHarness)).toEqual(read);
  expect(readByTheWebTier(ofTheStandIn)).toEqual(read);
});

test("the web tier reads a sub-agent that was asked nothing, of this harness as of the storage package's stand-in: a conversation with an empty live state and no entry", async () => {
  // What the web tier asks of a sub-agent's conversation for its card.
  const askedNothing = async (store: FakeSessionStore) => {
    const read = async (conversationId: number, address: DocumentAddress) => {
      const transcript = replayTranscript(
        await store.client({}).readTranscript({
          conversationId: BigInt(conversationId),
          documents: documentReads([address], new Map()),
        }),
        new Map(),
      );
      return {
        entries: transcript.entries.length,
        document: transcript.documents.get(documentAddressKey(address))?.value,
      };
    };
    const root = await read(ROOT_CONVERSATION_ID, SUBAGENTS);
    const [subagent] = readSubagents(root.document ?? {});
    if (subagent === undefined) throw new Error("No sub-agent is recorded");
    const child = await read(subagent.conversationId, {
      kind: "pi.live",
      scope: { kind: "conversation", conversationId: subagent.conversationId },
    });
    return { live: child.document, entries: child.entries };
  };

  // In this harness, a stop beside the start keeps the brief from being handed over.
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) =>
    request.lastText === KICKOFF
      ? delegate(start("reader"), { action: "stop", name: "reader" })
      : say("Noted."),
  );
  rig.inbound.append("r-1", kickoff(KICKOFF));
  await rig.start().ended;

  const store = new FakeSessionStore({ replyByteBudget: 1 << 20 });
  store.createSession();
  const scripted = await openScriptedHarness(store, {
    extensions: [subagentToolDouble],
  });
  scripted.model.setResponses([
    fauxAssistantMessage(
      [
        fauxToolCall(
          SUBAGENT_TOOL_NAME,
          { ...start("reader"), unbriefed: true },
          { id: "call-start" },
        ),
      ],
      { stopReason: "toolUse" },
    ),
    say("Noted."),
  ]);
  await (
    await scripted.root.submit(
      { type: "input", content: KICKOFF },
      BACKGROUND_CONTEXT,
    )
  ).wait(BACKGROUND_CONTEXT);
  await scripted.root.waitForIdle(BACKGROUND_CONTEXT);
  await scripted.close();

  expect(await askedNothing(rig.store)).toEqual({ live: {}, entries: 0 });
  expect(await askedNothing(store)).toEqual({ live: {}, entries: 0 });
});
