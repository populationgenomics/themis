import { describe, expect, test } from "bun:test";
import { create, fromJson, type MessageInitShape } from "@bufbuild/protobuf";
import { renderToStaticMarkup } from "react-dom/server";
import { appended } from "@/lib/conversation";
import {
  AttemptEnd_Reason,
  ConversationEventSchema,
  LiveStateSchema,
  SubAgentReportSchema,
  SubAgentSchema,
  SubAgentStatus,
  SubAgentStatusSchema,
  ToolCallResultSchema,
} from "@/models/workbench";
import { SubAgentBody, SubAgentHeader } from "./sub-agent-card";

// What a card states before its body is fetched, and what the body draws of a sub-agent's own
// stream. Expanding is DOM-bound and covered by the captures; both components here are pure, so
// neither needs a query client.

const ANSWER = "Two papers report an assay; transactivation is reduced.";

function header(
  init: MessageInitShape<typeof SubAgentSchema>,
  {
    answer,
    answerCutOff = false,
    expanded = false,
  }: { answer?: string; answerCutOff?: boolean; expanded?: boolean } = {
    answer: ANSWER,
  },
): string {
  return renderToStaticMarkup(
    <SubAgentHeader
      card={create(SubAgentSchema, init)}
      report={
        answer === undefined
          ? undefined
          : create(SubAgentReportSchema, {
              threadId: init.threadId,
              answer,
              answerCutOff,
            })
      }
      expanded={expanded}
      onToggle={() => {}}
    />,
  );
}

const RETURNED = {
  threadId: "57",
  callId: "call-literature",
  status: SubAgentStatus.IDLE,
  prompt: "Search the corpus for functional evidence on this variant.",
};

describe("a collapsed sub-agent card", () => {
  test("identifies the sub-agent by what it was asked, and states what it answered", () => {
    const markup = header(RETURNED);
    expect(markup).toContain("sub-agent");
    expect(markup).toContain("Search the corpus for functional evidence");
    expect(markup).toContain("Two papers report an assay");
    expect(markup).toContain(">idle<");
  });

  test("says so where a card states no brief, rather than drawing a blank line", () => {
    const markup = header({ ...RETURNED, prompt: undefined });
    expect(markup).toContain("no brief stated");
  });

  test("draws no answer for a sub-agent that has not answered yet", () => {
    const markup = header(RETURNED, { answer: undefined });
    expect(markup).not.toMatch(/<p[\s>]/);
  });

  test("says under the answer that it was cut off at the model's output limit", () => {
    const markup = header(RETURNED, {
      answer: "Two papers report an ass",
      answerCutOff: true,
    });
    expect(markup).toContain(">cut off<");
    expect(markup).toContain(
      "The answer reached the model&#x27;s output limit.",
    );
  });

  test("says nothing of a cut-off under an answer that is complete", () => {
    const markup = header(RETURNED, { answer: ANSWER, answerCutOff: false });
    expect(markup).not.toContain("cut off");
  });

  test("keeps the answer up when expanded", () => {
    // Once the sub-agent has been sent a further message, newer lines follow its answer in
    // the body, and the header is where the newest answer stays in one place.
    expect(header(RETURNED, { answer: ANSWER, expanded: true })).toContain(
      "Two papers report an assay",
    );
  });

  test("renders the answer as markdown", () => {
    const markup = header(RETURNED, {
      answer: "the assay shows **reduced** activity",
    });
    expect(markup).toContain("<strong");
    expect(markup).not.toContain("**");
  });

  test("clamps the answer to a preview only while collapsed", () => {
    expect(header(RETURNED)).toContain("line-clamp-3");
    expect(header(RETURNED, { answer: ANSWER, expanded: true })).not.toContain(
      "line-clamp-3",
    );
  });

  test("draws every status this build knows as a named pill", () => {
    for (const { number } of SubAgentStatusSchema.values) {
      if (number === SubAgentStatus.UNSPECIFIED) continue;
      expect(header({ ...RETURNED, status: number })).not.toContain(
        ">unknown<",
      );
    }
  });

  test("draws a status this build predates neutrally rather than throwing", () => {
    // A tab polling on its old bundle through a deploy is handed whatever the deployed
    // BFF projects, so a status added upstream reaches this component before a pill for
    // it does.
    const ahead = (Math.max(
      ...SubAgentStatusSchema.values.map((value) => value.number),
    ) + 1) as SubAgentStatus;
    const markup = header({ ...RETURNED, status: ahead });
    expect(markup).toContain(">unknown<");
    expect(markup).toContain("Two papers report an assay");
  });

  test("an unknown status name on the wire decodes to zero, which draws neutrally", () => {
    // The BFF serializes a known status as its *name*, and the client parses with
    // `ignoreUnknownFields: true`, under which an unknown name decodes to 0 — not to
    // the unknown number. So a stale tab across a deploy that added a status is handed
    // zero, and zero must degrade like a status this build predates. That the
    // projection never emits zero is pinned in the live client's tests.
    const card = fromJson(
      SubAgentSchema,
      { threadId: "57", status: "SUB_AGENT_STATUS_PAUSED" },
      { ignoreUnknownFields: true },
    );
    expect(card.status).toBe(SubAgentStatus.UNSPECIFIED);
    expect(header(card)).toContain(">unknown<");
  });
});

/** A sub-agent's stream as a tab holds it after one read. */
function read(reply: Omit<Parameters<typeof appended>[1], "moreEntries">) {
  return appended(undefined, { ...reply, moreEntries: false });
}

const line = (id: string, kind: "user" | "assistant", text: string) =>
  create(ConversationEventSchema, {
    id,
    kind: { case: kind, value: { text } },
  });

const call = (id: string, callId: string, intent: string) =>
  create(ConversationEventSchema, {
    id,
    kind: { case: "tool", value: { name: "grep", intent, callId } },
  });

describe("a sub-agent's body", () => {
  test("renders the sub-agent's own stream, opening on the brief", () => {
    const markup = renderToStaticMarkup(
      <SubAgentBody
        conversation={read({
          events: [
            line("24.0", "user", "gather the evidence"),
            call("28.0", "call-grep", "the corpus"),
          ],
          toolResults: [],
        })}
      />,
    );
    expect(markup.indexOf("gather the evidence")).toBeLessThan(
      markup.indexOf("the corpus"),
    );
  });

  test("stands in for a sub-agent that has not started", () => {
    expect(
      renderToStaticMarkup(
        <SubAgentBody conversation={read({ events: [], toolResults: [] })} />,
      ),
    ).toContain("the sub-agent has not started");
  });

  test("draws a call that the thread's live state lists as running so", () => {
    const markup = renderToStaticMarkup(
      <SubAgentBody
        conversation={read({
          events: [call("28.0", "call-grep", "the corpus")],
          toolResults: [],
          live: create(LiveStateSchema, {
            runningTools: [{ callId: "call-grep", output: "" }],
          }),
        })}
      />,
    );
    expect(markup).toContain('aria-busy="true"');
  });

  test("draws a call whose result has arrived as returned", () => {
    const markup = renderToStaticMarkup(
      <SubAgentBody
        conversation={read({
          events: [call("28.0", "call-grep", "the corpus")],
          toolResults: [
            create(ToolCallResultSchema, {
              callId: "call-grep",
              result: { output: "2 files" },
            }),
          ],
        })}
      />,
    );
    expect(markup).toContain('aria-busy="false"');
  });

  test("draws the answer being streamed under the lines", () => {
    const markup = renderToStaticMarkup(
      <SubAgentBody
        conversation={read({
          events: [line("24.0", "user", "gather the evidence")],
          toolResults: [],
          live: create(LiveStateSchema, {
            streamedAnswer: "Two papers so far",
          }),
        })}
      />,
    );
    expect(markup.indexOf("Two papers so far")).toBeGreaterThan(
      markup.indexOf("gather the evidence"),
    );
  });

  test("draws a run that was given up at the restart limit under the lines", () => {
    const markup = renderToStaticMarkup(
      <SubAgentBody
        conversation={read({
          events: [line("24.0", "user", "gather the evidence")],
          toolResults: [],
          live: create(LiveStateSchema, {
            runEnd: {
              reason: AttemptEnd_Reason.RESTART_LIMIT,
              detail: "The generation was interrupted 5 times in a row",
            },
          }),
        })}
      />,
    );
    expect(
      markup.indexOf("The generation was interrupted 5 times in a row"),
    ).toBeGreaterThan(markup.indexOf("gather the evidence"));
  });
});
