import { describe, expect, test } from "bun:test";
import { REPORTERS_AT_WORK } from "@themis/session-storage/agent-turn";
import { WorkerOutcome_Kind } from "@themis/session-storage/contract";
import {
  defineExtension,
  defineTool,
  fauxAssistantMessage,
  fauxText,
  fauxThinking,
  fauxToolCall,
} from "@themis/session-storage/testing";
import {
  AttemptEnd_Reason,
  type ConversationEvent,
  Marker_Kind,
  type PollResponse,
  SubAgentStatus,
  WorkerNotice_Kind,
} from "@/models/workbench";
import {
  context,
  conversation,
  gatedShell,
  interruptAtWork,
  KICKOFF,
  KICKOFF_TEXT,
  type Scene,
  storeReporterAtWork,
  until,
} from "./conversation.test-support";
import { DERIVER } from "./data-plane.test-support";
import {
  ROOT_CONVERSATION as ROOT,
  SessionStoreAdapter,
} from "./session-store";

// What a poll and a thread read return for a conversation that a Pi Durable harness wrote, read
// through the live data plane (docs/design/conversation-view.md).

/** Each line as its kind and what it says. */
function said(events: readonly ConversationEvent[]): [string, string][] {
  return events.map((event) => {
    const { kind } = event;
    switch (kind.case) {
      case "user":
      case "assistant":
        return [kind.case, kind.value.text];
      case "tool":
        return ["tool", kind.value.callId];
      case "attemptEnd":
        return ["attemptEnd", AttemptEnd_Reason[kind.value.reason]];
      case "marker":
        return ["marker", Marker_Kind[kind.value.kind]];
      default:
        return ["unset", ""];
    }
  });
}

const poll = (scene: Scene, cursor?: bigint): Promise<PollResponse> =>
  scene.plane.pollEvents(scene.analysis, cursor);

/** Run the kickoff to its end against `responses`. */
async function answered(
  scene: Scene,
  responses: Parameters<Scene["scripted"]["model"]["setResponses"]>[0],
): Promise<void> {
  scene.scripted.model.setResponses(responses);
  await (await scene.take(KICKOFF, KICKOFF_TEXT)).wait(context);
}

const startCall = (id: string, name: string, brief: string) =>
  fauxToolCall("subagent", { action: "start", name, brief }, { id });

describe("the lines of a conversation", () => {
  test("the kickoff is the first line, as a curator's turn with its text", async () => {
    const scene = await conversation();
    await answered(scene, [fauxAssistantMessage("Done.")]);

    const reply = await poll(scene);

    expect(said(reply.events)[0]).toEqual(["user", KICKOFF_TEXT]);
    await scene.scripted.close();
  });

  test("a model response is its text and then its tool calls in the order the model issued them, without its thinking", async () => {
    const shell = gatedShell("", "ok");
    const scene = await conversation({ extensions: [shell.extension] });
    shell.release();
    await answered(scene, [
      fauxAssistantMessage(
        [
          fauxThinking("Which first?"),
          fauxText("I'll list the files."),
          fauxToolCall("shell", { command: "ls" }, { id: "call-A" }),
          fauxToolCall("shell", { command: "pwd" }, { id: "call-B" }),
        ],
        { stopReason: "toolUse" },
      ),
      fauxAssistantMessage("Done."),
    ]);

    const reply = await poll(scene);

    expect(said(reply.events)).toEqual([
      ["user", KICKOFF_TEXT],
      ["assistant", "I'll list the files."],
      ["tool", "call-A"],
      ["tool", "call-B"],
      ["assistant", "Done."],
    ]);
    await scene.scripted.close();
  });

  test("a tool call's row has the label and the body the tool projection gives its input", async () => {
    const shell = gatedShell("", "ok");
    const scene = await conversation({ extensions: [shell.extension] });
    shell.release();
    await answered(scene, [
      fauxAssistantMessage(
        [fauxToolCall("shell", { command: "ls -la" }, { id: "call-A" })],
        { stopReason: "toolUse" },
      ),
      fauxAssistantMessage("Done."),
    ]);

    const reply = await poll(scene);

    const row = reply.events.find((event) => event.kind.case === "tool");
    expect(row?.kind.value).toMatchObject({
      name: "shell",
      command: "ls -la",
      callId: "call-A",
    });
    await scene.scripted.close();
  });

  test("a tool result draws no line and arrives as the result of its call", async () => {
    const shell = gatedShell("", "3 files");
    const scene = await conversation({ extensions: [shell.extension] });
    shell.release();
    await answered(scene, [
      fauxAssistantMessage(
        [fauxToolCall("shell", { command: "ls" }, { id: "call-A" })],
        { stopReason: "toolUse" },
      ),
      fauxAssistantMessage("Done."),
    ]);

    const reply = await poll(scene);

    expect(
      reply.toolResults.map(({ callId, result }) => [
        callId,
        result?.output,
        result?.isError,
      ]),
    ).toEqual([["call-A", "3 files", false]]);
    await scene.scripted.close();
  });

  test("a response that was interrupted is what had arrived of it and then a line that says so", async () => {
    const scene = await conversation({ slowModel: true });
    scene.scripted.model.setResponses([
      fauxAssistantMessage(
        "The frameshift lies in the last coding exon, so decay is not predicted and the strength drops.",
      ),
    ]);
    const submission = await scene.take(KICKOFF, KICKOFF_TEXT);
    await until(
      async () => (await poll(scene)).live?.streamedAnswer !== undefined,
    );
    await scene.scripted.root.abort(context);
    await submission.wait(context);

    const reply = await poll(scene);

    const [, narration, end] = said(reply.events);
    expect(narration[0]).toBe("assistant");
    expect(end).toEqual(["attemptEnd", "INTERRUPTED"]);
    await scene.scripted.close();
  });

  test.each([
    [
      "a failed request",
      fauxAssistantMessage([], {
        stopReason: "error",
        errorMessage: "529 overloaded",
      }),
      AttemptEnd_Reason.FAILED,
      "529 overloaded",
    ],
    [
      "a refusal",
      {
        ...fauxAssistantMessage([], {
          stopReason: "error",
          errorMessage: "This request was blocked under the Usage Policy.",
        }),
        rawStopReason: "refusal",
      },
      AttemptEnd_Reason.REFUSED,
      "This request was blocked under the Usage Policy.",
    ],
  ])(
    "%s is a line with the stored reason as plain text",
    async (_what, response, reason, detail) => {
      const scene = await conversation();
      await answered(scene, [response]);

      const reply = await poll(scene);

      expect(reply.events.at(-1)?.kind).toEqual({
        case: "attemptEnd",
        value: expect.objectContaining({ reason, detail }),
      });
      await scene.scripted.close();
    },
  );

  test("a response that failed with a tool call begun draws no row for the call, which never ran", async () => {
    const shell = gatedShell("", "ok");
    const scene = await conversation({ extensions: [shell.extension] });
    await answered(scene, [
      fauxAssistantMessage(
        [
          fauxText("Listing."),
          fauxToolCall("shell", { command: "ls" }, { id: "call-A" }),
        ],
        { stopReason: "error", errorMessage: "The stream broke." },
      ),
    ]);

    const reply = await poll(scene);

    expect(said(reply.events).slice(1)).toEqual([
      ["assistant", "Listing."],
      ["attemptEnd", "FAILED"],
    ]);
    await scene.scripted.close();
  });

  test("a response cut off at the output limit is its text and then a line that says so", async () => {
    const scene = await conversation();
    await answered(scene, [
      fauxAssistantMessage("The variant is", { stopReason: "length" }),
    ]);

    const reply = await poll(scene);

    expect(said(reply.events).slice(1)).toEqual([
      ["assistant", "The variant is"],
      ["attemptEnd", "OUTPUT_LIMIT"],
    ]);
    await scene.scripted.close();
  });

  test("a compaction is a marker that carries the summary", async () => {
    const scene = await conversation();
    await answered(scene, [
      fauxAssistantMessage("Done."),
      fauxAssistantMessage("The curator asked for a summary of the cohort."),
    ]);
    const compaction = await scene.scripted.root.compact(undefined, context);
    await scene.scripted.harness.waitForTask(compaction, context);
    await scene.scripted.root.waitForIdle(context);

    const reply = await poll(scene);

    expect(reply.events.at(-1)?.kind).toEqual({
      case: "marker",
      value: expect.objectContaining({
        kind: Marker_Kind.COMPACTION,
        detail: expect.stringContaining(
          "The curator asked for a summary of the cohort.",
        ),
      }),
    });
    await scene.scripted.close();
  });

  test("a reset of the model's context is a marker", async () => {
    const scene = await conversation();
    await answered(scene, [fauxAssistantMessage("Done.")]);
    await scene.scripted.root.reset(undefined, context);
    await scene.scripted.root.waitForIdle(context);

    const reply = await poll(scene);

    expect(said(reply.events).at(-1)).toEqual(["marker", "RESET"]);
    await scene.scripted.close();
  });

  test("an entry of a kind this build does not know is a marker that names the kind", async () => {
    const scene = await conversation();
    await answered(scene, [fauxAssistantMessage("Done.")]);
    await (
      await scene.scripted.root.submit(
        { type: "write", entry: { kind: "themis.future", data: {} } },
        context,
      )
    ).wait(context);

    const reply = await poll(scene);

    expect(reply.events.at(-1)?.kind).toEqual({
      case: "marker",
      value: expect.objectContaining({
        kind: Marker_Kind.UNKNOWN_ENTRY,
        detail: "themis.future",
      }),
    });
    await scene.scripted.close();
  });

  test("the prompt and tool declarations that the model was given draw no line", async () => {
    // The harness stores them as an entry once the conversation has a tool.
    const shell = gatedShell("", "ok");
    const scene = await conversation({ extensions: [shell.extension] });
    await answered(scene, [fauxAssistantMessage("Done.")]);

    const reply = await poll(scene);

    expect(said(reply.events)).toEqual([
      ["user", KICKOFF_TEXT],
      ["assistant", "Done."],
    ]);
    await scene.scripted.close();
  });
});

describe("a poll from a cursor", () => {
  test("returns the lines of the entries after it and none before", async () => {
    const scene = await conversation();
    await answered(scene, [
      fauxAssistantMessage("First."),
      fauxAssistantMessage("Second."),
    ]);
    const first = await poll(scene);
    await (
      await scene.scripted.root.submit(
        { type: "input", content: "And then?" },
        context,
      )
    ).wait(context);

    const second = await poll(scene, first.cursor);

    expect(said(second.events)).toEqual([
      ["user", "And then?"],
      ["assistant", "Second."],
    ]);
    await scene.scripted.close();
  });

  test("returns no line and the same cursor where nothing is new", async () => {
    const scene = await conversation();
    await answered(scene, [fauxAssistantMessage("Done.")]);
    const first = await poll(scene);

    const second = await poll(scene, first.cursor);

    expect(second.events).toEqual([]);
    expect(second.cursor).toBe(first.cursor);
    await scene.scripted.close();
  });

  test("gives each line an id that no other line of the conversation has", async () => {
    const shell = gatedShell("", "ok");
    const scene = await conversation({ extensions: [shell.extension] });
    shell.release();
    await answered(scene, [
      fauxAssistantMessage(
        [
          fauxText("Listing."),
          fauxToolCall("shell", { command: "ls" }, { id: "call-A" }),
        ],
        { stopReason: "toolUse" },
      ),
      fauxAssistantMessage("Done."),
    ]);

    const reply = await poll(scene);

    const ids = reply.events.map((event) => event.id);
    expect(new Set(ids).size).toBe(ids.length);
    await scene.scripted.close();
  });

  test("covers one reply of the session store, so a longer conversation arrives over several polls with each line once and in order", async () => {
    // A reply of 300 bytes has room for one entry.
    const scene = await conversation({
      replyByteBudget: 300,
      extensions: [
        defineExtension({
          name: "test-count",
          tools: [
            defineTool({
              name: "count",
              description: "Count.",
              parameters: { type: "object", properties: {} },
              execute: async () => ({
                output: [{ type: "text", text: "6 carriers" }],
              }),
            }),
          ],
        }),
      ],
    });
    await answered(scene, [
      fauxAssistantMessage([fauxToolCall("count", {}, { id: "call-A" })], {
        stopReason: "toolUse",
      }),
      fauxAssistantMessage([fauxToolCall("count", {}, { id: "call-B" })], {
        stopReason: "toolUse",
      }),
      fauxAssistantMessage("Done."),
    ]);

    const replies = [await poll(scene)];
    while (replies[replies.length - 1].moreEntries) {
      if (replies.length > 20) throw new Error("the polls never reach the end");
      replies.push(await poll(scene, replies[replies.length - 1].cursor));
    }

    expect(replies[0].moreEntries).toBe(true);
    expect(said(replies.flatMap((reply) => reply.events))).toEqual([
      ["user", KICKOFF_TEXT],
      ["tool", "call-A"],
      ["tool", "call-B"],
      ["assistant", "Done."],
    ]);
    expect(
      replies.flatMap((reply) => reply.toolResults).map(({ callId }) => callId),
    ).toEqual(["call-A", "call-B"]);
    await scene.scripted.close();
  });

  test("says that no entries follow where one reply of the session store holds the conversation", async () => {
    const scene = await conversation();
    await answered(scene, [fauxAssistantMessage("Done.")]);

    const reply = await poll(scene);

    expect(reply.moreEntries).toBe(false);
    await scene.scripted.close();
  });

  test("has no cursor before the conversation has an entry", async () => {
    const scene = await conversation();

    const reply = await poll(scene);

    expect(reply.cursor).toBeUndefined();
    await scene.scripted.close();
  });
});

describe("what is in motion", () => {
  test("the answer being streamed is carried while it streams", async () => {
    const scene = await conversation({ slowModel: true });
    scene.scripted.model.setResponses([
      fauxAssistantMessage(
        "The frameshift lies in the last coding exon, so decay is not predicted.",
      ),
    ]);
    const submission = await scene.take(KICKOFF, KICKOFF_TEXT);

    await until(
      async () => (await poll(scene)).live?.streamedAnswer !== undefined,
    );
    const reply = await poll(scene);

    expect(
      "The frameshift lies in the last coding exon, so decay is not predicted.",
    ).toStartWith(reply.live?.streamedAnswer ?? "no streamed answer");
    await submission.wait(context);
    await scene.scripted.close();
  });

  test("the answer is a line and no longer streamed once the response is stored", async () => {
    const scene = await conversation({ slowModel: true });
    scene.scripted.model.setResponses([
      fauxAssistantMessage("The frameshift lies in the last coding exon."),
    ]);
    const submission = await scene.take(KICKOFF, KICKOFF_TEXT);
    await until(
      async () => (await poll(scene)).live?.streamedAnswer !== undefined,
    );
    const during = await poll(scene);
    await submission.wait(context);

    const after = await poll(scene, during.cursor);

    expect(after.live?.streamedAnswer).toBeUndefined();
    expect(said(after.events)).toEqual([
      ["assistant", "The frameshift lies in the last coding exon."],
    ]);
    await scene.scripted.close();
  });

  test("a running tool call is carried with what it has printed so far", async () => {
    const shell = gatedShell("family 1 of 3: 2 carriers\n", "done");
    const scene = await conversation({ extensions: [shell.extension] });
    scene.scripted.model.setResponses([
      fauxAssistantMessage(
        [fauxToolCall("shell", { command: "count" }, { id: "call-A" })],
        { stopReason: "toolUse" },
      ),
      fauxAssistantMessage("Done."),
    ]);
    const submission = await scene.take(KICKOFF, KICKOFF_TEXT);
    await shell.running;
    await until(
      async () => (await poll(scene)).live?.runningTools[0]?.output !== "",
    );

    const reply = await poll(scene);

    expect(reply.live?.runningTools).toEqual([
      expect.objectContaining({
        callId: "call-A",
        output: "family 1 of 3: 2 carriers\n",
      }),
    ]);
    expect(reply.toolResults).toEqual([]);
    shell.release();
    await submission.wait(context);
    await scene.scripted.close();
  });

  test("a call that has returned is a result and no longer running, in the round's other call's time", async () => {
    // Two calls of one round: the first returns at once and stays in the live state, with its
    // result entry named, until the second has returned.
    const shell = gatedShell("", "late");
    const scene = await conversation({ extensions: [shell.extension] });
    scene.scripted.model.setResponses([
      fauxAssistantMessage(
        [
          startCall("call-start", "reader", "Read it."),
          fauxToolCall("shell", { command: "wait" }, { id: "call-slow" }),
        ],
        { stopReason: "toolUse" },
      ),
      fauxAssistantMessage("Read."),
      fauxAssistantMessage("Done."),
      fauxAssistantMessage("Noted."),
    ]);
    const submission = await scene.take(KICKOFF, KICKOFF_TEXT);
    await shell.running;
    await until(async () => (await poll(scene)).toolResults.length === 1);

    const reply = await poll(scene);

    expect(reply.toolResults.map((result) => result.callId)).toEqual([
      "call-start",
    ]);
    expect(reply.live?.runningTools.map((tool) => tool.callId)).toEqual([
      "call-slow",
    ]);
    shell.release();
    await submission.wait(context);
    await scene.scripted.root.waitForIdle(context);
    await scene.scripted.close();
  });
});

describe("what the agent loop ended outside a response", () => {
  test("a call whose task threw is not carried as running and gets no result, while the round's other call runs", async () => {
    const shell = gatedShell("", "late");
    const scene = await conversation({
      extensions: [
        shell.extension,
        defineExtension({
          name: "test-unstorable",
          tools: [
            defineTool({
              name: "measure",
              description: "Measure.",
              parameters: { type: "object", properties: {} },
              // A number that is no JSON, which the agent loop cannot store: the call's task throws.
              execute: async () => ({
                output: [{ type: "text", text: "measured" }],
                details: { seconds: Number.NaN },
              }),
            }),
          ],
        }),
      ],
    });
    scene.scripted.model.setResponses([
      fauxAssistantMessage(
        [
          fauxToolCall("measure", {}, { id: "call-thrown" }),
          fauxToolCall("shell", { command: "wait" }, { id: "call-slow" }),
        ],
        { stopReason: "toolUse" },
      ),
      fauxAssistantMessage("Done."),
    ]);
    const submission = await scene.take(KICKOFF, KICKOFF_TEXT);
    await shell.running;
    await until(
      async () => (await poll(scene)).live?.runningTools.length === 1,
    );

    const reply = await poll(scene);

    expect(said(reply.events)).toContainEqual(["tool", "call-thrown"]);
    expect(reply.live?.runningTools.map((tool) => tool.callId)).toEqual([
      "call-slow",
    ]);
    expect(reply.toolResults).toEqual([]);
    shell.release();
    await submission.wait(context);
    const after = await poll(scene);
    expect(after.toolResults.map((result) => result.callId)).toEqual([
      "call-slow",
    ]);
    await scene.scripted.close();
  });

  test("a run whose task threw is stated under the lines as faulted, with the error's text", async () => {
    const scene = await conversation();
    // An argument that is no JSON, which the agent loop cannot store: the run's task throws.
    scene.scripted.model.setResponses([
      fauxAssistantMessage(
        [fauxToolCall("shell", { command: "make", timeout_s: Number.NaN })],
        { stopReason: "toolUse" },
      ),
    ]);
    await (await scene.take(KICKOFF, KICKOFF_TEXT)).wait(context);

    const reply = await poll(scene);

    expect(reply.live?.runEnd?.reason).toBe(AttemptEnd_Reason.FAULTED);
    expect(reply.live?.runEnd?.detail).toContain("JSON");
    expect(reply.agentTurnGoing).toBe(false);
    await scene.scripted.close();
  });

  test("a run that reached the conversation's limit of tool rounds is stated under the lines, with the rounds it took", async () => {
    const shell = gatedShell("", "ok");
    const scene = await conversation({ extensions: [shell.extension] });
    shell.release();
    await scene.scripted.root.configure({ maxTurns: 1 }, context);
    await answered(scene, [
      fauxAssistantMessage(
        [fauxToolCall("shell", { command: "ls" }, { id: "call-A" })],
        { stopReason: "toolUse" },
      ),
    ]);

    const reply = await poll(scene);

    expect(reply.live?.runEnd?.reason).toBe(AttemptEnd_Reason.TURN_LIMIT);
    expect(reply.live?.runEnd?.detail).toBe("1 turn");
    expect(reply.toolResults.map((result) => result.callId)).toEqual([
      "call-A",
    ]);
    await scene.scripted.close();
  });

  test("a continue of a conversation that the model has answered is stated under the lines as a run with nothing to answer", async () => {
    const scene = await conversation();
    await answered(scene, [fauxAssistantMessage("Done.")]);
    const continued = await scene.scripted.root.submit(
      { type: "continue" },
      context,
    );
    await continued.wait(context);

    const reply = await poll(scene);

    expect(reply.live?.runEnd?.reason).toBe(
      AttemptEnd_Reason.NOTHING_TO_ANSWER,
    );
    expect(reply.live?.runEnd?.detail).toBeUndefined();
    await scene.scripted.close();
  });
});

describe("a queued turn", () => {
  test("is a steer that no worker has taken", async () => {
    const scene = await conversation();
    await answered(scene, [fauxAssistantMessage("Done.")]);

    await scene.plane.steerAnalysis(
      scene.analysis,
      "Also check splice.",
      "0c6f6a52-0d0f-4a39-9a51-3f1f3a0e7b10",
    );

    const reply = await poll(scene);
    expect(reply.queuedTurns.map((turn) => turn.text)).toEqual([
      "Also check splice.",
    ]);
    await scene.scripted.close();
  });

  test("is a steer that the agent loop holds behind a running tool call, once and not twice", async () => {
    const shell = gatedShell("", "done");
    const scene = await conversation({ extensions: [shell.extension] });
    scene.scripted.model.setResponses([
      fauxAssistantMessage(
        [fauxToolCall("shell", { command: "wait" }, { id: "call-A" })],
        { stopReason: "toolUse" },
      ),
      fauxAssistantMessage("Done."),
    ]);
    const submission = await scene.take(KICKOFF, KICKOFF_TEXT);
    await shell.running;
    const turnId = "0c6f6a52-0d0f-4a39-9a51-3f1f3a0e7b10";
    await scene.plane.steerAnalysis(
      scene.analysis,
      "Also check splice.",
      turnId,
    );
    // The harness hands the steer to Pi and has not acknowledged it yet: it is an unread message
    // and a held input at once.
    await scene.scripted.root.submit(
      {
        type: "input",
        content: "Also check splice.",
        requestId: `web:steer:${turnId}`,
        whenBusy: "steer",
      },
      context,
    );

    const reply = await poll(scene);

    expect(reply.queuedTurns.map((turn) => turn.text)).toEqual([
      "Also check splice.",
    ]);
    shell.release();
    await submission.wait(context);
    await scene.scripted.close();
  });

  test("is a line and no longer queued once the run has taken it", async () => {
    const shell = gatedShell("", "done");
    const scene = await conversation({ extensions: [shell.extension] });
    scene.scripted.model.setResponses([
      fauxAssistantMessage(
        [fauxToolCall("shell", { command: "wait" }, { id: "call-A" })],
        { stopReason: "toolUse" },
      ),
      fauxAssistantMessage("Done."),
    ]);
    const submission = await scene.take(KICKOFF, KICKOFF_TEXT);
    await shell.running;
    const turnId = "0c6f6a52-0d0f-4a39-9a51-3f1f3a0e7b10";
    await scene.plane.steerAnalysis(
      scene.analysis,
      "Also check splice.",
      turnId,
    );
    await scene.take(`web:steer:${turnId}`, "Also check splice.");
    const during = await poll(scene);
    shell.release();
    await submission.wait(context);

    const after = await poll(scene, during.cursor);

    expect(after.queuedTurns).toEqual([]);
    expect(said(after.events)).toContainEqual(["user", "Also check splice."]);
    await scene.scripted.close();
  });
});

describe("the turns that wait beyond what the session store lists", () => {
  test("are left out with the oldest kept, and the reply says that more wait", async () => {
    // A reply of 300 bytes has room for one of the two steers below.
    const scene = await conversation({ replyByteBudget: 300 });
    await answered(scene, [fauxAssistantMessage("Done.")]);
    const first = `Also check splice. ${"a".repeat(200)}`;
    const second = `Then read the literature. ${"b".repeat(200)}`;
    await scene.plane.steerAnalysis(
      scene.analysis,
      first,
      "0c6f6a52-0d0f-4a39-9a51-3f1f3a0e7b10",
    );
    await scene.plane.steerAnalysis(
      scene.analysis,
      second,
      "7d1a2c5e-4b3f-4e8a-9c21-5a6b7c8d9e0f",
    );

    const reply = await poll(scene);

    expect(reply.queuedTurns.map((turn) => turn.text)).toEqual([first]);
    expect(reply.moreQueuedTurns).toBe(true);
    await scene.scripted.close();
  });

  test("keep the agent's turn going where the only message that the reply lists is an interrupt", async () => {
    // A reply of 300 bytes has room for the interrupt and not for the steer behind it.
    const scene = await conversation({ replyByteBudget: 300 });
    await answered(scene, [fauxAssistantMessage("Done.")]);
    await scene.store.client({}).appendInbound({
      requestId: "web:interrupt:3f2b8c1e-7a4d-4e9b-9c0f-5d6e7f8a9b0c",
      message: { message: { case: "interrupt", value: {} } },
    });
    await scene.plane.steerAnalysis(
      scene.analysis,
      `Also check splice. ${"a".repeat(400)}`,
      "0c6f6a52-0d0f-4a39-9a51-3f1f3a0e7b10",
    );

    const reply = await poll(scene);

    expect(reply.queuedTurns).toEqual([]);
    expect(reply.moreQueuedTurns).toBe(true);
    expect(reply.agentTurnGoing).toBe(true);
    await scene.scripted.close();
  });

  test("are none where the reply lists every turn that waits", async () => {
    const scene = await conversation();
    await answered(scene, [fauxAssistantMessage("Done.")]);
    await scene.plane.steerAnalysis(
      scene.analysis,
      "Also check splice.",
      "0c6f6a52-0d0f-4a39-9a51-3f1f3a0e7b10",
    );

    const reply = await poll(scene);

    expect(reply.moreQueuedTurns).toBe(false);
    await scene.scripted.close();
  });
});

describe("a turn that could not be delivered", () => {
  test("is carried with the stored reason, and is not queued", async () => {
    const scene = await conversation();
    await scene.store.client({ leaseEpoch: BigInt(1) }).ackInbound({
      requestId: KICKOFF,
      result: {
        case: "failed",
        value: { reason: "The agent does not know this model." },
      },
    });

    const reply = await poll(scene);

    expect(
      reply.undeliveredTurns.map((turn) => [turn.text, turn.reason]),
    ).toEqual([[KICKOFF_TEXT, "The agent does not know this model."]]);
    expect(reply.queuedTurns).toEqual([]);
    await scene.scripted.close();
  });

  test("does not keep the agent's turn going", async () => {
    const scene = await conversation();
    await scene.store.client({ leaseEpoch: BigInt(1) }).ackInbound({
      requestId: KICKOFF,
      result: { case: "failed", value: { reason: "Unknown model." } },
    });

    const reply = await poll(scene);

    expect(reply.agentTurnGoing).toBe(false);
    await scene.scripted.close();
  });
});

describe("whether the agent's turn is going", () => {
  test("is set while the kickoff waits for a worker", async () => {
    const scene = await conversation();

    const reply = await poll(scene);

    expect(reply.agentTurnGoing).toBe(true);
    await scene.scripted.close();
  });

  test("is set while the agent works on its inputs", async () => {
    const shell = gatedShell("", "done");
    const scene = await conversation({ extensions: [shell.extension] });
    scene.scripted.model.setResponses([
      fauxAssistantMessage(
        [fauxToolCall("shell", { command: "wait" }, { id: "call-A" })],
        { stopReason: "toolUse" },
      ),
      fauxAssistantMessage("Done."),
    ]);
    const submission = await scene.take(KICKOFF, KICKOFF_TEXT);
    await shell.running;

    const reply = await poll(scene);

    expect(reply.agentTurnGoing).toBe(true);
    shell.release();
    await submission.wait(context);
    await scene.scripted.close();
  });

  test("is unset once the agent has answered and nothing waits", async () => {
    const scene = await conversation();
    await answered(scene, [fauxAssistantMessage("Done.")]);

    const reply = await poll(scene);

    expect(reply.agentTurnGoing).toBe(false);
    await scene.scripted.close();
  });

  test("is unset where starting a worker was given up, although the kickoff waits", async () => {
    const scene = await conversation();
    await scene.scripted.close();
    scene.store.setStartLimitReached(true);

    const reply = await poll(scene);

    expect(reply.agentTurnGoing).toBe(false);
    expect(reply.queuedTurns.map((turn) => turn.text)).toEqual([KICKOFF_TEXT]);
  });

  test("is set while the coordinator's conversation has no run and a sub-agent has one", async () => {
    const scene = await withSubagent(
      fauxAssistantMessage("A long answer that streams slowly. ".repeat(40)),
      { slowModel: true },
    );

    const reply = await poll(scene);

    const read = await new SessionStoreAdapter(
      scene.stores.calls,
      DERIVER,
    ).readConversation(scene.analysis, ROOT, undefined);
    expect(read.snapshot.live?.run).toBeUndefined();
    expect(read.snapshot.subagents[0]?.live?.run).toBeDefined();
    expect(reply.agentTurnGoing).toBe(true);
    await scene.scripted.root.abort(context, { background: true });
    await scene.scripted.close();
  });

  test("is set while a sub-agent's report is on its way and no conversation has a run", async () => {
    const scene = await conversation();
    await answered(scene, [fauxAssistantMessage("Done.")]);
    await scene.scripted.close();
    await storeReporterAtWork(scene);

    const reply = await poll(scene);

    expect(reply.agentTurnGoing).toBe(true);
  });

  test("is set while a sub-agent has a run, the coordinator's conversation has none and no report is on its way", async () => {
    const { scene, subagent } = await withSubagentAskedDirectly();

    const reply = await poll(scene);

    expect(await reportersAtWork(scene), "no reporter is at work").toEqual([]);
    expect(reply.live?.streamedAnswer).toBeUndefined();
    expect(reply.agentTurnGoing).toBe(true);
    await subagent.abort(context);
    await scene.scripted.close();
  });

  test("is unset once an interrupt has halted a session whose input waits behind a faulted run", async () => {
    const scene = await withInputBehindFaultedRun();
    expect(
      (await poll(scene)).agentTurnGoing,
      "the input behind the faulted run keeps the turn going",
    ).toBe(true);

    await interruptAtWork(scene);

    expect((await poll(scene)).agentTurnGoing).toBe(false);
    await scene.scripted.close();
  });

  test("is unset where starting a worker was given up, although a run is stored", async () => {
    const shell = gatedShell("", "done");
    const scene = await conversation({ extensions: [shell.extension] });
    scene.scripted.model.setResponses([
      fauxAssistantMessage(
        [fauxToolCall("shell", { command: "wait" }, { id: "call-A" })],
        { stopReason: "toolUse" },
      ),
    ]);
    await scene.take(KICKOFF, KICKOFF_TEXT);
    await shell.running;
    // The worker dies in the call, and every later start fails.
    scene.store.expireLease();
    scene.store.setStartLimitReached(true);

    const reply = await poll(scene);

    expect(reply.live?.runningTools.map((tool) => tool.callId)).toEqual([
      "call-A",
    ]);
    expect(reply.agentTurnGoing).toBe(false);
  });
});

describe("what the session store reports about the worker", () => {
  test("a failed start is a notice with its reason while another start is tried", async () => {
    const scene = await conversation();
    await scene.scripted.close();
    scene.store.recordOutcome(
      WorkerOutcome_Kind.START_FAILED,
      "The workspace could not be restored.",
    );

    const reply = await poll(scene);

    expect(reply.workerNotice).toMatchObject({
      kind: WorkerNotice_Kind.START_FAILED,
      detail: "The workspace could not be restored.",
    });
    expect(reply.agentTurnGoing).toBe(true);
  });

  test("a start that was given up is a notice with the last start's reason", async () => {
    const scene = await conversation();
    await scene.scripted.close();
    scene.store.recordOutcome(
      WorkerOutcome_Kind.START_FAILED,
      "The workspace could not be restored.",
    );
    scene.store.setStartLimitReached(true);

    const reply = await poll(scene);

    expect(reply.workerNotice).toMatchObject({
      kind: WorkerNotice_Kind.START_GIVEN_UP,
      detail: "The workspace could not be restored.",
    });
  });

  test("a failed last push is a notice that the workspace was not saved", async () => {
    const scene = await conversation();
    await answered(scene, [fauxAssistantMessage("Done.")]);
    await scene.scripted.close();
    scene.store.recordOutcome(
      WorkerOutcome_Kind.WORKSPACE_NOT_SAVED,
      "The push was refused.",
    );

    const reply = await poll(scene);

    expect(reply.workerNotice).toMatchObject({
      kind: WorkerNotice_Kind.WORKSPACE_NOT_SAVED,
      detail: "The push was refused.",
    });
  });

  test("nothing is reported while a worker holds the Analysis", async () => {
    const scene = await conversation();
    // What a worker that holds the lease records when its harness fails to start.
    scene.store.recordOutcome(
      WorkerOutcome_Kind.START_FAILED,
      "The harness did not start.",
    );

    const reply = await poll(scene);

    expect(reply.workerNotice).toBeUndefined();
    await scene.scripted.close();
  });
});

/** A scene whose coordinator has started the sub-agent `reader`, with the kickoff's run over. The
 *  sub-agent's own first response is `response`. */
/** A scene whose coordinator's run was ended as faulted with a curator's message queued behind it.
 *  The scripted harness starts no run for the message, so it waits. */
async function withInputBehindFaultedRun(): Promise<Scene> {
  const shell = gatedShell("", "done");
  const scene = await conversation({ extensions: [shell.extension] });
  scene.scripted.model.setResponses([
    fauxAssistantMessage(
      [fauxToolCall("shell", { command: "wait" }, { id: "call-A" })],
      { stopReason: "toolUse" },
    ),
    // An argument that is no JSON, which the agent loop cannot store: the run's task throws.
    fauxAssistantMessage(
      [fauxToolCall("shell", { command: "make", timeout_s: Number.NaN })],
      { stopReason: "toolUse" },
    ),
  ]);
  const kickoff = await scene.take(KICKOFF, KICKOFF_TEXT);
  await shell.running;
  await scene.scripted.root.submit(
    {
      type: "input",
      content: "Also list the genes.",
      whenBusy: "followUp",
      onAbort: "keep",
    },
    context,
  );
  shell.release();
  await kickoff.wait(context);
  return scene;
}

async function withSubagent(
  response: Parameters<Scene["scripted"]["model"]["setResponses"]>[0][number],
  options: {
    slowModel?: boolean;
    replyByteBudget?: number;
    /** What the coordinator says once the sub-agent is started, in place of ending its run: one
     *  step for each of its later requests, made with the scene. */
    afterStart?: ((
      scene: Scene,
    ) => Promise<ReturnType<typeof fauxAssistantMessage>>)[];
  } = {},
): Promise<Scene> {
  const scene = await conversation(options);
  const coordinator = [
    fauxAssistantMessage(
      [startCall("call-start", "reader", "Summarise the paper.")],
      { stopReason: "toolUse" },
    ),
    ...(options.afterStart?.map((step) => () => step(scene)) ?? [
      fauxAssistantMessage("Started it."),
      fauxAssistantMessage("Noted."),
    ]),
  ];
  // One scripted model serves both conversations: a request whose last message is the brief is
  // the sub-agent's.
  const route = (request: {
    messages: readonly { role: string; content: unknown }[];
  }) => {
    const last = request.messages.findLast((m) => m.role !== "system");
    if (JSON.stringify(last?.content).includes("Summarise the paper.")) {
      return typeof response === "function"
        ? fauxAssistantMessage("unreachable")
        : response;
    }
    const next = coordinator.shift();
    if (next === undefined) throw new Error("the coordinator has no response");
    return typeof next === "function" ? next() : next;
  };
  scene.scripted.model.setResponses(Array.from({ length: 6 }, () => route));
  await (await scene.take(KICKOFF, KICKOFF_TEXT)).wait(context);
  return scene;
}

/** Resolves once the sub-agent of `scene` is streaming its answer, so that it has a run. */
async function subagentStreams(scene: Scene): Promise<void> {
  await until(async () => {
    const [card] = (await poll(scene)).subAgents;
    if (card === undefined) return false;
    const thread = await scene.plane.getThread(
      scene.analysis,
      card.threadId,
      undefined,
    );
    return thread.live?.streamedAnswer !== undefined;
  });
}

const SLOW_ANSWER = fauxAssistantMessage(
  "A long answer that streams slowly. ".repeat(40),
);

/** The records of the reporters that have not handed their message over. */
async function reportersAtWork(scene: Scene): Promise<string[]> {
  const { tasks } = await scene.store.client({}).readTranscript({
    conversationId: BigInt(ROOT),
    documents: [],
    tasks: REPORTERS_AT_WORK,
  });
  return tasks;
}

/** A scene whose sub-agent has reported, whose coordinator has answered the report, and whose
 *  sub-agent then has a run for an input that no reporter carries, as the scripted harness can
 *  hand it one. */
async function withSubagentAskedDirectly() {
  const scene = await withSubagent(fauxAssistantMessage("Two findings."), {
    slowModel: true,
  });
  await scene.scripted.root.waitForIdle(context);
  // The reporter ends in a commit of its own, behind the one that hands the report over.
  await until(async () => (await reportersAtWork(scene)).length === 0);
  const [card] = (await poll(scene)).subAgents;
  const subagent = await scene.scripted.harness.conversation(
    Number(card.threadId) as Parameters<
      Scene["scripted"]["harness"]["conversation"]
    >[0],
    context,
  );
  if (subagent === undefined) {
    throw new Error("the sub-agent has no conversation");
  }
  scene.scripted.model.setResponses([SLOW_ANSWER]);
  await subagent.submit(
    { type: "input", content: "Also list the genes." },
    context,
  );
  await subagentStreams(scene);
  return { scene, subagent };
}

const storedTurn = async (scene: Scene) =>
  (
    await scene.plane.readStoredConversation(
      scene.analysis,
      undefined,
      undefined,
    )
  ).agentTurn?.state;

describe("the agent's turn in a read of the coordinator's stored conversation", () => {
  test("is going while the kickoff waits for a worker", async () => {
    const scene = await conversation();

    expect((await storedTurn(scene))?.case).toBe("going");
    await scene.scripted.close();
  });

  test("is going while the coordinator's conversation has no run and a sub-agent has one", async () => {
    const scene = await withSubagent(SLOW_ANSWER, { slowModel: true });
    await subagentStreams(scene);

    expect((await storedTurn(scene))?.case).toBe("going");
    await scene.scripted.root.abort(context, { background: true });
    await scene.scripted.close();
  });

  test("is going while a sub-agent's report is on its way and no conversation has a run", async () => {
    const scene = await conversation();
    await answered(scene, [fauxAssistantMessage("Done.")]);
    await scene.scripted.close();
    await storeReporterAtWork(scene);

    expect((await storedTurn(scene))?.case).toBe("going");
  });

  test("has ended as answered once the agent has answered and nothing waits", async () => {
    const scene = await conversation();
    await answered(scene, [fauxAssistantMessage("Done.")]);

    expect(await storedTurn(scene)).toMatchObject({
      case: "answered",
    });
    await scene.scripted.close();
  });

  test("has ended as stopped once an interrupt has found a sub-agent in a run after the coordinator had answered", async () => {
    const scene = await withSubagent(SLOW_ANSWER, { slowModel: true });
    await subagentStreams(scene);
    await interruptAtWork(scene);

    expect(await storedTurn(scene)).toMatchObject({
      case: "stopped",
    });
    await scene.scripted.close();
  });

  test("has ended as answered where the coordinator stopped its sub-agent and then answered", async () => {
    const scene = await withSubagent(SLOW_ANSWER, {
      slowModel: true,
      afterStart: [
        async (started) => {
          await subagentStreams(started);
          return fauxAssistantMessage(
            [
              fauxToolCall(
                "subagent",
                { action: "stop", name: "reader" },
                { id: "call-stop" },
              ),
            ],
            { stopReason: "toolUse" },
          );
        },
        async () => fauxAssistantMessage("Stopped it."),
      ],
    });
    await scene.scripted.root.waitForIdle(context);

    const reply = await poll(scene);
    expect(reply.subAgents.map((card) => card.status)).toEqual([
      SubAgentStatus.DONE,
    ]);
    expect(await storedTurn(scene)).toMatchObject({
      case: "answered",
    });
    await scene.scripted.close();
  });

  test("has ended as failed for the given-up starts where a run is stored", async () => {
    const shell = gatedShell("", "done");
    const scene = await conversation({ extensions: [shell.extension] });
    scene.scripted.model.setResponses([
      fauxAssistantMessage(
        [fauxToolCall("shell", { command: "wait" }, { id: "call-A" })],
        { stopReason: "toolUse" },
      ),
    ]);
    await scene.take(KICKOFF, KICKOFF_TEXT);
    await shell.running;
    // The worker dies in the call, and every later start fails.
    scene.store.expireLease();
    scene.store.setStartLimitReached(true);

    expect(await storedTurn(scene)).toMatchObject({
      case: "failed",
      value: { cause: { case: "startGivenUp" } },
    });
  });

  test("is not stated in the reply for a sub-agent's conversation", async () => {
    const scene = await withSubagent(fauxAssistantMessage("Two findings."));
    await scene.scripted.root.waitForIdle(context);
    const [card] = (await poll(scene)).subAgents;

    const stored = await scene.plane.readStoredConversation(
      scene.analysis,
      card.threadId,
      undefined,
    );

    expect(stored.entries.length).toBeGreaterThan(0);
    expect(stored.agentTurn).toBeUndefined();
    await scene.scripted.close();
  });
});

test("no stop is stored once an interrupt has halted a session whose input waits behind a faulted run", async () => {
  const scene = await withInputBehindFaultedRun();
  await interruptAtWork(scene);

  const stored = await scene.plane.interruptAnalysis(scene.analysis);

  expect(stored).toBe(false);
  await scene.scripted.close();
});

test("a stop is stored while a sub-agent's report is on its way and no conversation has a run", async () => {
  const scene = await conversation();
  await answered(scene, [fauxAssistantMessage("Done.")]);
  await scene.scripted.close();
  await storeReporterAtWork(scene);

  const stored = await scene.plane.interruptAnalysis(scene.analysis);

  expect(stored).toBe(true);
});

/** A scene whose coordinator started the sub-agent `reader` and has ended its run, and whose brief
 *  never reached the sub-agent, as after a stop or an interrupt that came before the hand-over. */
async function withUnbriefedSubagent(): Promise<Scene> {
  const scene = await conversation();
  await answered(scene, [
    fauxAssistantMessage(
      [
        fauxToolCall(
          "subagent",
          {
            action: "start",
            name: "reader",
            brief: "Summarise the paper.",
            unbriefed: true,
          },
          { id: "call-start" },
        ),
      ],
      { stopReason: "toolUse" },
    ),
    fauxAssistantMessage("Started it."),
  ]);
  await scene.scripted.root.waitForIdle(context);
  return scene;
}

describe("the card of a sub-agent that its brief never reached", () => {
  test("has a live state without a run, from the commit that created its conversation", async () => {
    const scene = await withUnbriefedSubagent();

    const read = await new SessionStoreAdapter(
      scene.stores.calls,
      DERIVER,
    ).readConversation(scene.analysis, ROOT, undefined);

    expect(read.snapshot.subagents.map(({ live }) => live)).toEqual([{}]);
    await scene.scripted.close();
  });

  test("is not running once the worker has released the lease", async () => {
    const scene = await withUnbriefedSubagent();
    await scene.scripted.close();

    const reply = await poll(scene);

    expect(reply.subAgents).toHaveLength(1);
    expect(reply.subAgents[0].status).not.toBe(SubAgentStatus.RUNNING);
  });

  test("gives a stop nothing to store once the worker has released the lease", async () => {
    const scene = await withUnbriefedSubagent();
    await scene.scripted.close();
    const before = scene.store.wakeUps;

    const stored = await scene.plane.interruptAnalysis(scene.analysis);

    expect(stored).toBe(false);
    expect(scene.store.wakeUps).toBe(before);
    expect((await scene.store.client({}).readInbound({})).messages).toEqual([]);
  });
});

describe("a sub-agent's card", () => {
  test("is on the call that started it, with its brief and its conversation", async () => {
    const scene = await withSubagent(fauxAssistantMessage("Two findings."));
    await scene.scripted.root.waitForIdle(context);

    const reply = await poll(scene);

    expect(reply.subAgents).toEqual([
      expect.objectContaining({
        callId: "call-start",
        prompt: "Summarise the paper.",
      }),
    ]);
    const thread = await scene.plane.getThread(
      scene.analysis,
      reply.subAgents[0].threadId,
      undefined,
    );
    expect(said(thread.events)[0]).toEqual(["user", "Summarise the paper."]);
    await scene.scripted.close();
  });

  test("is running while the sub-agent works", async () => {
    const scene = await withSubagent(
      fauxAssistantMessage("A long answer that streams slowly. ".repeat(40)),
      { slowModel: true },
    );

    const reply = await poll(scene);

    expect(reply.subAgents.map((card) => card.status)).toEqual([
      SubAgentStatus.RUNNING,
    ]);
    await scene.scripted.root.abort(context, { background: true });
    await scene.scripted.close();
  });

  test("is idle once the sub-agent has answered", async () => {
    const scene = await withSubagent(fauxAssistantMessage("Two findings."));
    await scene.scripted.root.waitForIdle(context);
    await until(async () => (await poll(scene)).subAgentReports.length === 1);

    const reply = await poll(scene);

    expect(reply.subAgents.map((card) => card.status)).toEqual([
      SubAgentStatus.IDLE,
    ]);
    await scene.scripted.close();
  });

  test("is done once the sub-agent was stopped", async () => {
    const scene = await withSubagent(
      fauxAssistantMessage("A long answer that streams slowly. ".repeat(40)),
      { slowModel: true },
    );
    const [card] = (await poll(scene)).subAgents;
    const child = await scene.scripted.harness.conversation(
      Number(card.threadId) as Parameters<
        Scene["scripted"]["harness"]["conversation"]
      >[0],
      context,
    );
    await until(
      async () =>
        (await scene.plane.getThread(scene.analysis, card.threadId, undefined))
          .live?.streamedAnswer !== undefined,
    );
    await child?.abort(context);
    await child?.waitForIdle(context);

    const reply = await poll(scene);

    expect(reply.subAgents.map((each) => each.status)).toEqual([
      SubAgentStatus.DONE,
    ]);
    await scene.scripted.close();
  });

  test("is failed once the sub-agent's run ended on a failed request", async () => {
    const scene = await withSubagent(
      fauxAssistantMessage([], {
        stopReason: "error",
        errorMessage: "529 overloaded",
      }),
    );
    await scene.scripted.root.waitForIdle(context);
    await until(
      async () =>
        (await poll(scene)).subAgents[0]?.status !== SubAgentStatus.RUNNING,
    );

    const reply = await poll(scene);

    expect(reply.subAgents.map((card) => card.status)).toEqual([
      SubAgentStatus.FAILED,
    ]);
    await scene.scripted.close();
  });
});

const FAILED_REQUEST = fauxAssistantMessage([], {
  stopReason: "error",
  errorMessage: "529 overloaded",
});

type Conversation = Scene["scripted"]["root"];

/** A scene in which a run ends on a failed request while a further input waits behind it, so the
 *  commit that ends the run starts the next one from that input. The first run calls `shell`, the
 *  input is queued while the call runs, and the request after the call fails. `next` is the model's
 *  response in the run that follows, which the model gives once `nextAfter` has settled, and
 *  `later` are its responses to what the conversation is asked after that. With `inSubagent` the
 *  two runs are those of the sub-agent `reader`, and otherwise the coordinator's.
 *
 *  Returns the conversation of the two runs, `nextAsked`, which settles once the model is asked in
 *  the second run, and `ended`, which settles once that run has ended. */
async function runAfterFailedRun(
  next: ReturnType<typeof fauxAssistantMessage>,
  options: {
    inSubagent: boolean;
    replyByteBudget?: number;
    nextAfter?: Promise<void>;
    later?: ReturnType<typeof fauxAssistantMessage>[];
  },
): Promise<{
  scene: Scene;
  working: Conversation;
  nextAsked: Promise<void>;
  ended: Promise<void>;
}> {
  const shell = gatedShell("", "listed");
  const scene = await conversation({
    extensions: [shell.extension],
    continueAfterFailedRun: true,
    replyByteBudget: options.replyByteBudget,
  });
  const runs = [
    fauxAssistantMessage([fauxToolCall("shell", {}, { id: "call-shell" })], {
      stopReason: "toolUse",
    }),
    FAILED_REQUEST,
    next,
    ...(options.later ?? []),
  ];
  const nextAsked = Promise.withResolvers<void>();
  const coordinator = options.inSubagent
    ? [
        fauxAssistantMessage(
          [startCall("call-start", "reader", "Summarise the paper.")],
          { stopReason: "toolUse" },
        ),
        fauxAssistantMessage("Started it."),
        fauxAssistantMessage("Noted."),
      ]
    : runs;
  // One scripted model serves both conversations: a request whose first user message is the
  // brief is the sub-agent's.
  const route = async (request: {
    messages: readonly { role: string; content: unknown }[];
  }) => {
    const first = request.messages.find((m) => m.role === "user");
    const ofReader = JSON.stringify(first?.content).includes(
      "Summarise the paper.",
    );
    const response = (ofReader ? runs : coordinator).shift();
    if (response === undefined) throw new Error("the model has no response");
    if (response === next) {
      nextAsked.resolve();
      await options.nextAfter;
    }
    return response;
  };
  scene.scripted.model.setResponses(Array.from({ length: 8 }, () => route));
  const kickoff = await scene.take(KICKOFF, KICKOFF_TEXT);
  await shell.running;
  let working = scene.scripted.root;
  if (options.inSubagent) {
    await kickoff.wait(context);
    const [card] = (await poll(scene)).subAgents;
    const child = await scene.scripted.harness.conversation(
      Number(card.threadId) as Parameters<
        Scene["scripted"]["harness"]["conversation"]
      >[0],
      context,
    );
    if (child === undefined)
      throw new Error("the sub-agent has no conversation");
    working = child;
  }
  const queued = await working.submit(
    { type: "input", content: "Also list the genes.", whenBusy: "followUp" },
    context,
  );
  shell.release();
  const ended = queued
    .wait(context)
    .then(() => scene.scripted.root.waitForIdle(context));
  return { scene, working, nextAsked: nextAsked.promise, ended };
}

/** The scene of `runAfterFailedRun` once the second run has ended. */
async function withRunAfterFailedRun(
  next: ReturnType<typeof fauxAssistantMessage>,
  options: { inSubagent: boolean; replyByteBudget?: number },
): Promise<Scene> {
  const { scene, ended } = await runAfterFailedRun(next, options);
  await ended;
  return scene;
}

describe("a sub-agent's card after a run that followed a failed run", () => {
  test("is idle once that run has answered", async () => {
    const scene = await withRunAfterFailedRun(
      fauxAssistantMessage("Two genes."),
      { inSubagent: true },
    );

    const reply = await poll(scene);

    expect(reply.subAgents.map((card) => card.status)).toEqual([
      SubAgentStatus.IDLE,
    ]);
    await scene.scripted.close();
  });

  test("is failed where that run ended on a failed request too", async () => {
    const scene = await withRunAfterFailedRun(FAILED_REQUEST, {
      inSubagent: true,
    });

    const reply = await poll(scene);

    expect(reply.subAgents.map((card) => card.status)).toEqual([
      SubAgentStatus.FAILED,
    ]);
    await scene.scripted.close();
  });

  test("is idle where one reply of the session store does not hold the entries up to that run's answer", async () => {
    // A reply of 300 bytes has room for one entry.
    const scene = await withRunAfterFailedRun(
      fauxAssistantMessage("Two genes."),
      { inSubagent: true, replyByteBudget: 300 },
    );

    const reply = await poll(scene);

    expect(reply.subAgents.map((card) => card.status)).toEqual([
      SubAgentStatus.IDLE,
    ]);
    await scene.scripted.close();
  });

  test("is read from the sub-agent's entries by one poll, which makes a second read, and held for the polls after it", async () => {
    const scene = await withRunAfterFailedRun(
      fauxAssistantMessage("Two genes."),
      { inSubagent: true },
    );
    const before = scene.stores.made.length;
    await poll(scene);
    const afterFirst = scene.stores.made.length;

    await poll(scene);

    expect([
      afterFirst - before,
      scene.stores.made.length - afterFirst,
    ]).toEqual([2, 1]);
    await scene.scripted.close();
  });

  test("is idle once that run has answered, also for an instance that polled while the run had stored no response", async () => {
    const answer = Promise.withResolvers<void>();
    const { scene, nextAsked, ended } = await runAfterFailedRun(
      fauxAssistantMessage("Two genes."),
      { inSubagent: true, nextAfter: answer.promise },
    );
    await nextAsked;
    const during = await poll(scene);
    answer.resolve();
    await ended;

    const reply = await poll(scene);

    expect(during.subAgents.map((card) => card.status)).toEqual([
      SubAgentStatus.RUNNING,
    ]);
    expect(reply.subAgents.map((card) => card.status)).toEqual([
      SubAgentStatus.IDLE,
    ]);
    await scene.scripted.close();
  });

  test("is failed once a run after it has failed, for an instance that polled before", async () => {
    const { scene, working, ended } = await runAfterFailedRun(
      fauxAssistantMessage("Two genes."),
      { inSubagent: true, later: [FAILED_REQUEST] },
    );
    await ended;
    const before = await poll(scene);
    const third = await working.submit(
      { type: "input", content: "And the exons." },
      context,
    );
    await third.wait(context);

    const reply = await poll(scene);

    expect(before.subAgents.map((card) => card.status)).toEqual([
      SubAgentStatus.IDLE,
    ]);
    expect(reply.subAgents.map((card) => card.status)).toEqual([
      SubAgentStatus.FAILED,
    ]);
    await scene.scripted.close();
  });
});

describe("whether a later run has stored a response since a conversation's failed run", () => {
  const read = async (scene: Scene) =>
    (
      await new SessionStoreAdapter(
        scene.stores.calls,
        DERIVER,
      ).readConversation(scene.analysis, ROOT, undefined)
    ).snapshot.respondedSinceFailure;

  test("is so for the coordinator's conversation once the run that followed has answered", async () => {
    const scene = await withRunAfterFailedRun(
      fauxAssistantMessage("Two genes."),
      { inSubagent: false },
    );

    expect(await read(scene)).toBe(true);
    await scene.scripted.close();
  });

  test("is not so where the run that followed failed too", async () => {
    const scene = await withRunAfterFailedRun(FAILED_REQUEST, {
      inSubagent: false,
    });

    expect(await read(scene)).toBe(false);
    await scene.scripted.close();
  });
});

describe("a sub-agent's report", () => {
  test("draws no line and arrives as the answer of its sub-agent", async () => {
    const scene = await withSubagent(fauxAssistantMessage("Two findings."));
    await until(async () => (await poll(scene)).subAgentReports.length === 1);
    await scene.scripted.root.waitForIdle(context);

    const reply = await poll(scene);

    expect(reply.subAgentReports).toEqual([
      expect.objectContaining({
        threadId: reply.subAgents[0].threadId,
        answer: "Two findings.",
      }),
    ]);
    expect(said(reply.events).filter(([kind]) => kind === "user")).toEqual([
      ["user", KICKOFF_TEXT],
    ]);
    await scene.scripted.close();
  });
});

describe("a sub-agent's own conversation", () => {
  test("carries the answer it is streaming", async () => {
    const scene = await withSubagent(
      fauxAssistantMessage("A long answer that streams slowly. ".repeat(40)),
      { slowModel: true },
    );
    const [card] = (await poll(scene)).subAgents;

    await until(
      async () =>
        (await scene.plane.getThread(scene.analysis, card.threadId, undefined))
          .live?.streamedAnswer !== undefined,
    );
    const thread = await scene.plane.getThread(
      scene.analysis,
      card.threadId,
      undefined,
    );

    expect("A long answer that streams slowly. ".repeat(40)).toStartWith(
      thread.live?.streamedAnswer ?? "no streamed answer",
    );
    await scene.scripted.root.abort(context, { background: true });
    await scene.scripted.close();
  });

  test("is read from its own cursor", async () => {
    const scene = await withSubagent(fauxAssistantMessage("Two findings."));
    await scene.scripted.root.waitForIdle(context);
    const [card] = (await poll(scene)).subAgents;
    const first = await scene.plane.getThread(
      scene.analysis,
      card.threadId,
      undefined,
    );

    const second = await scene.plane.getThread(
      scene.analysis,
      card.threadId,
      first.cursor,
    );

    expect(second.events).toEqual([]);
    expect(second.cursor).toBe(first.cursor);
    await scene.scripted.close();
  });

  test("covers one reply of the session store, so a read from each reply's cursor brings the rest with each line once and in order", async () => {
    // A reply of 300 bytes has room for one entry.
    const scene = await withSubagent(fauxAssistantMessage("Two findings."), {
      replyByteBudget: 300,
    });
    await scene.scripted.root.waitForIdle(context);
    const [card] = (await poll(scene)).subAgents;
    const read = (cursor?: bigint) =>
      scene.plane.getThread(scene.analysis, card.threadId, cursor);

    const replies = [await read()];
    while (replies[replies.length - 1].moreEntries) {
      if (replies.length > 20) throw new Error("the reads never reach the end");
      replies.push(await read(replies[replies.length - 1].cursor));
    }

    expect(replies[0].moreEntries).toBe(true);
    expect(said(replies.flatMap((reply) => reply.events))).toEqual([
      ["user", "Summarise the paper."],
      ["assistant", "Two findings."],
    ]);
    await scene.scripted.close();
  });

  test("says that no entries follow where one reply of the session store holds it", async () => {
    const scene = await withSubagent(fauxAssistantMessage("Two findings."));
    await scene.scripted.root.waitForIdle(context);
    const [card] = (await poll(scene)).subAgents;

    const thread = await scene.plane.getThread(
      scene.analysis,
      card.threadId,
      undefined,
    );

    expect(thread.moreEntries).toBe(false);
    await scene.scripted.close();
  });
});

describe("the documents an instance keeps between polls", () => {
  test("are brought up to date by a later poll, which shows the streamed answer as far as it has come", async () => {
    const answer =
      "The frameshift lies in the last coding exon, so decay is not predicted and the strength drops to moderate.";
    const scene = await conversation({ slowModel: true });
    scene.scripted.model.setResponses([fauxAssistantMessage(answer)]);
    const submission = await scene.take(KICKOFF, KICKOFF_TEXT);
    await until(
      async () => (await poll(scene)).live?.streamedAnswer !== undefined,
    );
    const earlier = (await poll(scene)).live?.streamedAnswer ?? "";

    await until(
      async () =>
        ((await poll(scene)).live?.streamedAnswer ?? earlier).length >
        earlier.length,
    );
    const later = (await poll(scene)).live?.streamedAnswer ?? "";

    expect(later).toStartWith(earlier);
    expect(answer).toStartWith(later);
    await submission.wait(context);
    await scene.scripted.close();
  });

  test("are not needed by an instance that has read nothing: it reads the same state", async () => {
    const scene = await withSubagent(fauxAssistantMessage("Two findings."));
    await scene.scripted.root.waitForIdle(context);
    await until(async () => (await poll(scene)).subAgentReports.length === 1);
    const warm = await poll(scene);
    const cold = new SessionStoreAdapter(scene.stores.calls, DERIVER);

    const read = await cold.readConversation(scene.analysis, ROOT, undefined);

    expect(read.snapshot.subagents.map(({ live }) => live)).toEqual([{}]);
    expect(warm.subAgents.map((card) => card.status)).toEqual([
      SubAgentStatus.IDLE,
    ]);
  });

  test("of one Analysis are not served for another", async () => {
    // Two sessions whose live state is the same document by id, at the same point of the same
    // script, with different content.
    const running = async (printed: string, beside?: Scene) => {
      const shell = gatedShell(printed, "done");
      const scene = await conversation({
        extensions: [shell.extension],
        beside,
      });
      scene.scripted.model.setResponses([
        fauxAssistantMessage(
          [fauxToolCall("shell", { command: "wait" }, { id: "call-A" })],
          { stopReason: "toolUse" },
        ),
        fauxAssistantMessage("Done."),
      ]);
      const submission = await scene.take(KICKOFF, KICKOFF_TEXT);
      await shell.running;
      await until(
        async () => (await poll(scene)).live?.runningTools[0]?.output !== "",
      );
      return { scene, shell, submission };
    };
    const first = await running("printed by the first\n");
    const second = await running("printed by the second\n", first.scene);
    await poll(first.scene);

    const reply = await poll(second.scene);

    expect(reply.live?.runningTools.map((tool) => tool.output)).toEqual([
      "printed by the second\n",
    ]);
    for (const { scene, shell, submission } of [first, second]) {
      shell.release();
      await submission.wait(context);
      await scene.scripted.close();
    }
  });

  test("are stated in the next read of the same session", async () => {
    const scene = await conversation();
    await answered(scene, [fauxAssistantMessage("Done.")]);
    const adapter = new SessionStoreAdapter(scene.stores.calls, DERIVER);
    await adapter.readConversation(scene.analysis, ROOT, undefined);

    await adapter.readConversation(scene.analysis, ROOT, undefined);

    expect(scene.stores.made.at(-1)?.held).toBeGreaterThan(0);
    await scene.scripted.close();
  });

  test("are dropped for the session read longest ago once the instance holds its bound of sessions", async () => {
    const scene = await conversation();
    await answered(scene, [fauxAssistantMessage("Done.")]);
    const other = await conversation({ beside: scene });
    await answered(other, [fauxAssistantMessage("Done.")]);
    const small = new SessionStoreAdapter(scene.stores.calls, DERIVER, {
      heldSessions: 1,
    });
    await small.readConversation(scene.analysis, ROOT, undefined);
    await small.readConversation(other.analysis, ROOT, undefined);

    await small.readConversation(scene.analysis, ROOT, undefined);

    expect(scene.stores.made.at(-1)?.held).toBe(0);
    await scene.scripted.close();
    await other.scripted.close();
  });

  test("are read from their base again after the instance dropped them", async () => {
    const scene = await withSubagent(fauxAssistantMessage("Two findings."));
    await scene.scripted.root.waitForIdle(context);
    await until(async () => (await poll(scene)).subAgentReports.length === 1);
    const small = new SessionStoreAdapter(scene.stores.calls, DERIVER, {
      heldSessions: 1,
    });
    await small.readConversation(scene.analysis, ROOT, undefined);
    const other = await conversation({ beside: scene });
    await small.readConversation(other.analysis, ROOT, undefined);

    const again = await small.readConversation(scene.analysis, ROOT, undefined);

    expect(again.snapshot.subagents.map(({ live }) => live)).toEqual([{}]);
    await scene.scripted.close();
    await other.scripted.close();
  });

  test("cover every sub-agent's live state where one request cannot name them all", async () => {
    const scene = await conversation();
    const names = ["a", "b", "c"];
    const coordinator = [
      fauxAssistantMessage(
        names.map((name) => startCall(`call-${name}`, name, `Brief ${name}.`)),
        { stopReason: "toolUse" },
      ),
      fauxAssistantMessage("Started them."),
      fauxAssistantMessage("Noted."),
      fauxAssistantMessage("Noted."),
      fauxAssistantMessage("Noted."),
    ];
    const route = (request: {
      messages: readonly { role: string; content: unknown }[];
    }) => {
      const last = request.messages.findLast((m) => m.role !== "system");
      if (JSON.stringify(last?.content).includes('"Brief ')) {
        return fauxAssistantMessage("Answer.");
      }
      const next = coordinator.shift();
      if (next === undefined)
        throw new Error("the coordinator has no response");
      return next;
    };
    scene.scripted.model.setResponses(Array.from({ length: 12 }, () => route));
    await (await scene.take(KICKOFF, KICKOFF_TEXT)).wait(context);
    await scene.scripted.root.waitForIdle(context);
    await until(async () => (await poll(scene)).subAgentReports.length === 3);
    // Four documents a request, which the conversation's own fill, so every sub-agent's are read
    // by calls of their own.
    const narrow = new SessionStoreAdapter(scene.stores.calls, DERIVER, {
      documentsPerRead: 4,
    });

    const read = await narrow.readConversation(scene.analysis, ROOT, undefined);

    expect(read.snapshot.subagents.map(({ live }) => live)).toEqual([
      {},
      {},
      {},
    ]);
    await scene.scripted.close();
  });
});
