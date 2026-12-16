import { describe, expect, test } from "bun:test";
import { create, type MessageInitShape } from "@bufbuild/protobuf";
import { PollResponseSchema, SubAgentStatus } from "@/models/workbench";
import { callState, polled } from "./conversation";

// What a tab holds of a conversation across polls: the lines, results and answers of a reply are
// appended to those it holds, and everything else is what the last reply said.

const reply = (init: MessageInitShape<typeof PollResponseSchema>) =>
  create(PollResponseSchema, init);

const narration = (id: string, text: string) => ({
  id,
  kind: { case: "assistant" as const, value: { text } },
});

describe("what a tab holds after a poll", () => {
  test("is the lines of the reply, on a tab's first poll", () => {
    const held = polled(
      undefined,
      reply({ events: [narration("11.0", "Starting.")], cursor: BigInt(11) }),
    );

    expect(held.conversation.lines.map((line) => line.id)).toEqual(["11.0"]);
  });

  test("is the lines it held with the reply's lines after them", () => {
    const first = polled(
      undefined,
      reply({ events: [narration("11.0", "Starting.")], cursor: BigInt(11) }),
    );

    const second = polled(
      first,
      reply({ events: [narration("14.0", "Done.")], cursor: BigInt(14) }),
    );

    expect(second.conversation.lines.map((line) => line.id)).toEqual([
      "11.0",
      "14.0",
    ]);
  });

  test("keeps the cursor of the newest reply", () => {
    const first = polled(undefined, reply({ cursor: BigInt(11) }));

    const second = polled(first, reply({ cursor: BigInt(14) }));

    expect(second.conversation.cursor).toBe(BigInt(14));
  });

  test("keeps its cursor after a reply of a conversation with no entry", () => {
    const first = polled(undefined, reply({ cursor: BigInt(11) }));

    const second = polled(first, reply({}));

    expect(second.conversation.cursor).toBe(BigInt(11));
  });

  test("keeps the result of a call across a reply that carries none", () => {
    const first = polled(
      undefined,
      reply({
        toolResults: [{ callId: "call-A", result: { output: "3 files" } }],
      }),
    );

    const second = polled(first, reply({}));

    expect(second.conversation.results.get("call-A")?.output).toBe("3 files");
  });

  test("replaces the streamed answer by the newest reply's", () => {
    const first = polled(
      undefined,
      reply({ live: { streamedAnswer: "The frameshift" } }),
    );

    const second = polled(first, reply({ live: {} }));

    expect(second.conversation.live?.streamedAnswer).toBeUndefined();
  });

  test("replaces the queued turns by the newest reply's", () => {
    const first = polled(
      undefined,
      reply({ queuedTurns: [{ id: "unread-r1", text: "Also check splice." }] }),
    );

    const second = polled(first, reply({}));

    expect(second.queuedTurns).toEqual([]);
  });

  test("replaces the sub-agents' cards by the newest reply's", () => {
    const card = (status: SubAgentStatus) => ({
      threadId: "16",
      callId: "call-start",
      prompt: "Summarise.",
      status,
    });
    const first = polled(
      undefined,
      reply({ subAgents: [card(SubAgentStatus.RUNNING)] }),
    );

    const second = polled(
      first,
      reply({ subAgents: [card(SubAgentStatus.IDLE)] }),
    );

    expect(second.subAgents.map((each) => each.status)).toEqual([
      SubAgentStatus.IDLE,
    ]);
  });

  test("keeps a sub-agent's answer across a reply that carries no report", () => {
    const first = polled(
      undefined,
      reply({ subAgentReports: [{ threadId: "16", answer: "Two findings." }] }),
    );

    const second = polled(first, reply({}));

    expect(second.answers.get("16")?.answer).toBe("Two findings.");
  });

  test("takes a sub-agent's newer report in place of its earlier one", () => {
    const first = polled(
      undefined,
      reply({ subAgentReports: [{ threadId: "16", answer: "Two findings." }] }),
    );

    const second = polled(
      first,
      reply({
        subAgentReports: [{ threadId: "16", answer: "Three, in fact." }],
      }),
    );

    expect(second.answers.get("16")?.answer).toBe("Three, in fact.");
  });

  test("keeps whether a sub-agent's newest answer was cut off, and drops the mark with a newer answer that was not", () => {
    const first = polled(
      undefined,
      reply({
        subAgentReports: [
          { threadId: "16", answer: "Two findi", answerCutOff: true },
        ],
      }),
    );

    const second = polled(
      first,
      reply({ subAgentReports: [{ threadId: "16", answer: "Two findings." }] }),
    );

    expect([
      first.answers.get("16")?.answerCutOff,
      second.answers.get("16")?.answerCutOff,
    ]).toEqual([true, false]);
  });

  test("does not change what an earlier poll left a component holding", () => {
    const first = polled(
      undefined,
      reply({ events: [narration("11.0", "Starting.")] }),
    );
    const lines = first.conversation.lines;

    polled(first, reply({ events: [narration("14.0", "Done.")] }));

    expect(lines.map((line) => line.id)).toEqual(["11.0"]);
  });
});

describe("how a tool call stands", () => {
  const CALL = { callId: "call-A", name: "shell", intent: "count" };

  test("is running, with what it has printed, while the newest reply lists it so", () => {
    const held = polled(
      undefined,
      reply({
        live: {
          runningTools: [{ callId: "call-A", output: "family 1 of 3" }],
        },
      }),
    );

    expect(callState(held.conversation, "call-A")).toEqual({
      kind: "running",
      output: "family 1 of 3",
    });
  });

  test("is returned once a reply has carried its result, whatever a later reply lists", () => {
    const first = polled(
      undefined,
      reply({
        toolResults: [{ callId: "call-A", result: { output: "6 carriers" } }],
      }),
    );
    const held = polled(first, reply({ live: {} }));

    expect(callState(held.conversation, "call-A")).toMatchObject({
      kind: "returned",
      result: { output: "6 carriers" },
    });
  });

  test("is unread where the newest reply says that entries follow, among which its result can be", () => {
    const held = polled(
      undefined,
      reply({
        events: [{ id: "11.0", kind: { case: "tool", value: CALL } }],
        cursor: BigInt(11),
        live: {},
        moreEntries: true,
      }),
    );

    expect(callState(held.conversation, "call-A")).toEqual({ kind: "unread" });
  });

  test("is without a result where no reply carried one and the newest reply does not list the call as running", () => {
    const first = polled(
      undefined,
      reply({
        events: [{ id: "11.0", kind: { case: "tool", value: CALL } }],
        live: { runningTools: [{ callId: "call-A", output: "" }] },
      }),
    );
    const held = polled(first, reply({ live: {} }));

    expect(callState(held.conversation, "call-A")).toEqual({
      kind: "noResult",
    });
  });
});
