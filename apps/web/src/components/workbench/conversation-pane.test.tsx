import { describe, expect, test } from "bun:test";
import { create, type MessageInitShape } from "@bufbuild/protobuf";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import { polled } from "@/lib/conversation";
import {
  AttemptEnd_Reason,
  type ConversationEventSchema,
  PollResponseSchema,
  SubAgentStatus,
  WorkerNotice_Kind,
} from "@/models/workbench";
import { ConversationPane } from "./conversation-pane";

// Clicks, scrolling and the composer's own keyboard handling are DOM-bound and covered
// by the captures; here the structural contract is tested: what the pane draws of one
// poll's reply, where each part sits, and how a turn that is not in the transcript is
// told from one that is.

type EventInit = MessageInitShape<typeof ConversationEventSchema>;

const turn = (id: string, text: string): EventInit => ({
  id,
  kind: { case: "user", value: { text } },
});

const call = (id: string, callId: string, intent: string): EventInit => ({
  id,
  kind: { case: "tool", value: { name: "shell", intent, callId } },
});

/** The pane over what a tab holds after one poll answered `reply`. */
function render(
  reply: MessageInitShape<typeof PollResponseSchema>,
  { stale = false }: { stale?: boolean } = {},
): string {
  // A card reads its body through a query, and the pane is where one is mounted; it is
  // never fetched here, since no card starts expanded.
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <ConversationPane
        analysisId="an_1"
        polled={polled(undefined, create(PollResponseSchema, reply))}
        stale={stale}
        onCitation={() => {}}
        composer={<div data-testid="composer" />}
      />
    </QueryClientProvider>,
  );
}

/** The gap the stream lays its items out with, and the gap a fan-out's siblings sit at
 *  — null when nothing was grouped. The fan-out group is found by its `data-fanout`
 *  marker, so the assertion does not pin the group's whole class string. */
function spacing(markup: string): { stream: number; siblings: number | null } {
  const stream = /tscroll[^"]*gap-\[(\d+)px\]/.exec(markup);
  if (!stream) throw new Error("the stream draws no gap");
  const siblings = /data-fanout[^>]*gap-\[(\d+)px\]/.exec(markup);
  return {
    stream: Number(stream[1]),
    siblings: siblings ? Number(siblings[1]) : null,
  };
}

describe("the conversation pane", () => {
  test("a stream whose re-read failed stays on screen behind a notice", () => {
    const markup = render(
      { events: [turn("7.0", "the kickoff")] },
      { stale: true },
    );
    expect(markup).toContain("the kickoff");
    expect(markup).toContain("could not be re-read");
  });

  test("a stream that reads cleanly carries no notice", () => {
    const markup = render({ events: [turn("7.0", "the kickoff")] });
    expect(markup).not.toContain("<output");
  });

  test("the composer sits below the stream", () => {
    const markup = render({ events: [turn("7.0", "the kickoff")] });
    expect(markup.indexOf("composer")).toBeGreaterThan(
      markup.indexOf("the kickoff"),
    );
  });

  test("a queued turn is drawn after every line of the transcript", () => {
    const markup = render({
      events: [turn("7.0", "the kickoff")],
      queuedTurns: [{ id: "unread-r1", text: "the curator's answer" }],
    });
    expect(markup.indexOf("the curator&#x27;s answer")).toBeGreaterThan(
      markup.indexOf("the kickoff"),
    );
  });

  test("a queued turn is marked as waiting, and a turn of the transcript is not", () => {
    const markup = render({
      events: [turn("7.0", "taken")],
      queuedTurns: [{ id: "unread-r1", text: "waiting" }],
      agentTurnGoing: true,
    });
    // One busy region, around the queued turn only.
    expect(markup.match(/aria-busy="true"/g)).toHaveLength(1);
    expect(markup).toContain("Waiting for the run");
  });

  test("a queued turn is said to wait for the next run once the agent's turn has ended", () => {
    const markup = render({
      queuedTurns: [{ id: "held-30", text: "waiting" }],
      agentTurnGoing: false,
    });
    expect(markup).toContain("Waiting for the next run");
  });

  test("a queue that the poll lists in part ends on a line that says more messages are waiting", () => {
    const markup = render({
      queuedTurns: [{ id: "unread-r1", text: "the oldest waiting turn" }],
      moreQueuedTurns: true,
    });
    expect(markup.indexOf("More messages are waiting")).toBeGreaterThan(
      markup.indexOf("the oldest waiting turn"),
    );
  });

  test("a queue that the poll lists whole has no line about further messages", () => {
    const markup = render({
      queuedTurns: [{ id: "unread-r1", text: "the only waiting turn" }],
      moreQueuedTurns: false,
    });
    expect(markup).not.toContain("More messages are waiting");
  });

  test("a run that was given up at the restart limit is said to have ended, under the lines, with what was cut off", () => {
    const markup = render({
      events: [turn("7.0", "the kickoff")],
      live: {
        runEnd: {
          reason: AttemptEnd_Reason.RESTART_LIMIT,
          detail: "The generation was interrupted 5 times in a row",
        },
      },
    });
    expect(markup).toContain(">run ended<");
    expect(
      markup.indexOf("The generation was interrupted 5 times in a row"),
    ).toBeGreaterThan(markup.indexOf("the kickoff"));
  });

  test("a turn that was not delivered is drawn with the mark written out and its reason", () => {
    const markup = render({
      undeliveredTurns: [
        {
          id: "r1",
          text: "Classify the variant.",
          reason: "The agent does not know this model.",
        },
      ],
    });
    expect(markup).toContain("Classify the variant.");
    expect(markup).toContain(
      "Not delivered: The agent does not know this model.",
    );
  });

  test("a turn that was not delivered is not marked as waiting", () => {
    const markup = render({
      undeliveredTurns: [{ id: "r1", text: "Classify.", reason: "No model." }],
    });
    expect(markup).not.toContain('aria-busy="true"');
    expect(markup).not.toContain("Waiting for the run");
  });

  test("the answer being streamed is drawn under the lines of the transcript", () => {
    const markup = render({
      events: [turn("7.0", "the kickoff")],
      live: { streamedAnswer: "The frameshift lies in" },
    });
    expect(markup.indexOf("The frameshift lies in")).toBeGreaterThan(
      markup.indexOf("the kickoff"),
    );
  });

  test("a tool call is drawn as running while the poll lists it so, and not once it has a result", () => {
    const running = render({
      events: [call("11.0", "call-A", "list")],
      live: { runningTools: [{ callId: "call-A", output: "" }] },
    });
    const returned = render({
      events: [call("11.0", "call-A", "list")],
      toolResults: [{ callId: "call-A", result: { output: "3 files" } }],
    });
    expect(running).toContain("awaiting result");
    expect(returned).not.toContain("awaiting result");
  });

  test("a tool call without a result that the poll does not list as running is drawn as ended without one", () => {
    const markup = render({
      events: [call("11.0", "call-A", "list")],
      live: { runningTools: [] },
    });
    expect(markup).toContain(">no result<");
    expect(markup).not.toContain("awaiting result");
  });

  test("a tool call that started a sub-agent is drawn as that sub-agent's card", () => {
    const markup = render({
      events: [call("11.0", "call-start", "start the reader")],
      subAgents: [
        {
          threadId: "16",
          callId: "call-start",
          prompt: "Summarise the paper.",
          status: SubAgentStatus.RUNNING,
        },
      ],
    });
    expect(markup).toContain("sub-agent");
    expect(markup).toContain("Summarise the paper.");
    expect(markup).toContain(">running<");
    expect(markup).not.toContain("start the reader");
  });

  test("a sub-agent's newest report is the answer on its card", () => {
    const markup = render({
      events: [call("11.0", "call-start", "start the reader")],
      subAgents: [
        {
          threadId: "16",
          callId: "call-start",
          prompt: "Summarise the paper.",
          status: SubAgentStatus.IDLE,
        },
      ],
      subAgentReports: [
        { threadId: "16", answer: "An early finding." },
        { threadId: "16", answer: "Two findings in the end." },
      ],
    });
    expect(markup).toContain("Two findings in the end.");
    expect(markup).not.toContain("An early finding.");
  });

  test("cards of one fan-out sit tighter than unrelated neighbours", () => {
    // A coordinator that delegated to several sub-agents at once did one thing, and the
    // siblings have to read as that rather than as several unrelated steps.
    const card = (threadId: string, callId: string) => ({
      threadId,
      callId,
      prompt: `brief ${threadId}`,
      status: SubAgentStatus.RUNNING,
    });
    const fanOut = spacing(
      render({
        events: [
          turn("7.0", "the kickoff"),
          call("11.0", "call-a", "start a"),
          call("11.1", "call-b", "start b"),
        ],
        subAgents: [card("16", "call-a"), card("17", "call-b")],
      }),
    );
    expect(fanOut.siblings).not.toBeNull();
    expect(fanOut.siblings ?? 0).toBeLessThan(fanOut.stream);
  });

  test("a card with no sibling keeps the stream's own spacing", () => {
    const alone = spacing(
      render({
        events: [turn("7.0", "x"), call("11.0", "call-a", "start a")],
        subAgents: [
          {
            threadId: "16",
            callId: "call-a",
            prompt: "brief",
            status: SubAgentStatus.RUNNING,
          },
        ],
      }),
    );
    expect(alone.siblings).toBeNull();
  });

  test("the agent is said to be working while its turn is going", () => {
    expect(render({ agentTurnGoing: true })).toContain("The agent is working");
  });

  test("no working indicator shows once the agent's turn has ended", () => {
    expect(render({ agentTurnGoing: false })).not.toContain(
      "The agent is working",
    );
  });

  test.each([
    [
      WorkerNotice_Kind.START_FAILED,
      "could not start. Another start is being tried.",
    ],
    [WorkerNotice_Kind.START_GIVEN_UP, "no further start is being tried"],
    [WorkerNotice_Kind.WORKSPACE_NOT_SAVED, "could not save its workspace"],
  ])(
    "a worker notice of kind %d says what happened, with the recorded reason",
    (kind, wording) => {
      const markup = render({
        workerNotice: { kind, detail: "The sheaf service did not answer." },
      });
      expect(markup).toContain(wording);
      expect(markup).toContain("Reason: The sheaf service did not answer.");
    },
  );

  test("a worker notice of a kind this build predates shows its reason alone", () => {
    const markup = render({
      workerNotice: {
        kind: WorkerNotice_Kind.UNSPECIFIED,
        detail: "The worker was preempted.",
      },
    });
    expect(markup).toContain("Reason: The worker was preempted.");
  });
});
