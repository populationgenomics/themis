import { describe, expect, test } from "bun:test";
import type {
  ConversationId,
  EntryId,
  EntryRecord,
} from "@earendil-works/pi-durable";
import { ROOT_CONVERSATION_ID } from "@earendil-works/pi-durable";
import { MalformedReply } from "./errors";
import {
  initialSubagents,
  readSubagentReport,
  readSubagents,
  SUBAGENT_REPORT_ENTRY_KIND,
  type Subagent,
  subagentsAddress,
} from "./subagents";
import {
  BACKGROUND_CONTEXT as context,
  FakeSessionStore,
  fauxAssistantMessage,
  fauxToolCall,
  openScriptedHarness,
  subagentToolDouble,
} from "./testing";
import {
  documentAddressKey,
  documentReads,
  replayTranscript,
} from "./transcript";

const LITERATURE: Subagent = {
  name: "literature",
  callId: "call-B",
  conversationId: 16 as ConversationId,
  brief: "Sweep the literature.",
};

function report(data: unknown, kind = SUBAGENT_REPORT_ENTRY_KIND): EntryRecord {
  return {
    id: 35 as EntryId,
    conversationId: ROOT_CONVERSATION_ID,
    kind,
    data,
  } as EntryRecord;
}

describe("the sub-agents a document value lists", () => {
  test("are none for the value of a conversation that has started none", () => {
    expect(readSubagents(initialSubagents())).toEqual([]);
  });

  test("are read in the order the value has them", () => {
    const value = {
      subagents: [LITERATURE, { ...LITERATURE, name: "frequency" }],
    };

    expect(readSubagents(value).map((subagent) => subagent.name)).toEqual([
      "literature",
      "frequency",
    ]);
  });

  test("are read beside fields that a harness keeps for itself", () => {
    const value = { subagents: [LITERATURE], reporters: { "12": 40 } };

    expect(readSubagents(value)).toEqual([LITERATURE]);
  });

  test.each([
    ["no list", {}],
    ["a list that is no array", { subagents: { literature: LITERATURE } }],
    ["an entry that is no object", { subagents: ["literature"] }],
    [
      "an entry without a call id",
      { subagents: [{ ...LITERATURE, callId: "" }] },
    ],
    [
      "an entry whose conversation id is no record id",
      { subagents: [{ ...LITERATURE, conversationId: 0 }] },
    ],
    [
      "an entry whose brief is no text",
      { subagents: [{ ...LITERATURE, brief: null }] },
    ],
  ])("are refused for a value with %s", (_what, value) => {
    expect(() => readSubagents(value)).toThrow(MalformedReply);
  });
});

describe("a report entry's data", () => {
  test("gives the sub-agent's conversation and its answer", () => {
    expect(
      readSubagentReport(report({ conversationId: 16, answer: "Two papers." })),
    ).toEqual({
      conversationId: 16 as ConversationId,
      answer: "Two papers.",
    });
  });

  test("says that the answer was cut off where the entry marks it so", () => {
    expect(
      readSubagentReport(
        report({ conversationId: 16, answer: "Two pap", answerCutOff: true }),
      ),
    ).toEqual({
      conversationId: 16 as ConversationId,
      answer: "Two pap",
      answerCutOff: true,
    });
  });

  test("has no answer for a report of a run that ended without one", () => {
    expect(readSubagentReport(report({ conversationId: 16 }))).toEqual({
      conversationId: 16 as ConversationId,
    });
  });

  test.each([
    ["no data", undefined],
    ["no conversation id", { answer: "Two papers." }],
    ["an answer that is no text", { conversationId: 16, answer: 7 }],
    [
      "a cut-off mark that is not true",
      { conversationId: 16, answer: "Two pap", answerCutOff: false },
    ],
    [
      "a cut-off mark and no answer",
      { conversationId: 16, answerCutOff: true },
    ],
  ])("is refused for an entry with %s", (_what, data) => {
    expect(() => readSubagentReport(report(data))).toThrow(MalformedReply);
  });

  test("is refused for an entry of another kind", () => {
    expect(() =>
      readSubagentReport(report({ conversationId: 16 }, "pi.user")),
    ).toThrow(MalformedReply);
  });
});

describe("what a tool that follows the contract stores", () => {
  /** A session in which the coordinator has started the sub-agent `reader`, which has answered. */
  async function withAnsweredSubagent() {
    const store = new FakeSessionStore({ replyByteBudget: 1 << 20 });
    store.createSession();
    const scripted = await openScriptedHarness(store, {
      extensions: [subagentToolDouble],
    });
    const coordinator = [
      fauxAssistantMessage(
        [
          fauxToolCall(
            "subagent",
            { action: "start", name: "reader", brief: "Summarise the paper." },
            { id: "call-start" },
          ),
        ],
        { stopReason: "toolUse" },
      ),
      fauxAssistantMessage("Started."),
      fauxAssistantMessage("Noted."),
    ];
    let reportReached: () => void = () => {};
    const reportTaken = new Promise<void>((resolve) => {
      reportReached = resolve;
    });
    scripted.model.setResponses(
      Array.from({ length: 4 }, () => (request) => {
        const last = request.messages.findLast((m) => m.role !== "system");
        if (JSON.stringify(last?.content).includes("Summarise the paper.")) {
          return fauxAssistantMessage("Two findings.");
        }
        const next = coordinator.shift();
        if (next === undefined) throw new Error("no response is scripted");
        if (coordinator.length === 0) reportReached();
        return next;
      }),
    );
    const submission = await scripted.root.submit(
      { type: "input", content: "Go." },
      context,
    );
    await submission.wait(context);
    // The report starts a run of the coordinator, which asks the model for its last response.
    await reportTaken;
    await scripted.root.waitForIdle(context);
    await scripted.close();
    const address = subagentsAddress(ROOT_CONVERSATION_ID);
    const reply = await store.client({}).readTranscript({
      conversationId: BigInt(ROOT_CONVERSATION_ID),
      documents: documentReads([address], new Map()),
    });
    return { transcript: replayTranscript(reply, new Map()), address };
  }

  test("is a document at the sub-agents' address that names the start call, the conversation and the brief", async () => {
    const { transcript, address } = await withAnsweredSubagent();

    const value = transcript.documents.get(documentAddressKey(address))?.value;
    expect(readSubagents(value ?? {})).toEqual([
      {
        name: "reader",
        callId: "call-start",
        conversationId: transcript.children[0]?.id as ConversationId,
        brief: "Summarise the paper.",
      },
    ]);
  });

  test("is a report entry that Pi stores with the contract's kind and data", async () => {
    const { transcript } = await withAnsweredSubagent();

    const reports = transcript.entries.filter(
      (entry) => entry.kind === SUBAGENT_REPORT_ENTRY_KIND,
    );
    expect(reports.map(readSubagentReport)).toEqual([
      {
        conversationId: transcript.children[0]?.id as ConversationId,
        answer: "Two findings.",
      },
    ]);
  });
});
