import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { LeaseState } from "@themis/session-storage/contract";
import type {
  EntryRecord,
  InboxState,
  LiveState,
} from "@themis/session-storage/transcript";
import {
  AttemptEnd_Reason,
  PollResponseSchema,
  SubAgentStatus,
  WorkerNotice_Kind,
} from "@/models/workbench";
import { pollReply, threadReply } from "./projection";
import type { ConversationSnapshot, SessionState } from "./snapshot";

// The cases of the projection that a scripted Pi Durable run does not reach: states that only a
// newer harness, a failure of the platform or an unusual interleaving stores. The records here
// have the shapes that the runs of ../adapters/live/conversation.test.ts store. What a poll
// returns for those runs is tested there.

const QUIET: SessionState = {
  unread: [],
  moreUnread: false,
  failed: [],
  leaseState: LeaseState.LIVE,
  lastOutcome: undefined,
  startLimitReached: false,
};

function snapshot(parts: Partial<ConversationSnapshot>): ConversationSnapshot {
  return {
    entries: [],
    moreEntries: false,
    live: {},
    respondedSinceFailure: false,
    inbox: { items: [] },
    subagents: [],
    session: QUIET,
    ...parts,
  };
}

const ANSWERED = { state: "ended", kind: "answered" } as const;

const projected = (parts: Partial<ConversationSnapshot>) =>
  create(PollResponseSchema, pollReply(snapshot(parts), undefined, ANSWERED));

const RUNNING = { run: { taskId: 9, inputs: [8], turns: 0 } } as LiveState;

/** A sub-agent whose conversation's live state is `live`. */
const subagent = (live: LiveState | undefined) => ({
  subagent: {
    name: "reader",
    callId: "call-start",
    conversationId: 16 as never,
    brief: "Summarise the paper.",
  },
  live,
  respondedSinceFailure: false,
});

const endedFor = (reason: string): LiveState =>
  ({ runFailure: { taskId: 25, inputs: [24], reason } }) as LiveState;

describe("a sub-agent's status", () => {
  test("is running before its conversation has a live state, while a worker holds the lease", () => {
    const reply = projected({
      subagents: [subagent(undefined)],
      session: { ...QUIET, leaseState: LeaseState.LIVE },
    });

    expect(reply.subAgents[0].status).toBe(SubAgentStatus.RUNNING);
  });

  test("is done where its conversation has no live state and no worker holds the lease", () => {
    const reply = projected({
      subagents: [subagent(undefined)],
      session: { ...QUIET, leaseState: LeaseState.RELEASED },
    });

    expect(reply.subAgents[0].status).toBe(SubAgentStatus.DONE);
  });

  test.each([
    "model_error",
    "no_model",
    "restart_limit",
    "turn_limit",
    "faulted",
  ])(
    "is failed where its last run ended without an answer for the reason %s",
    (reason) => {
      const reply = projected({ subagents: [subagent(endedFor(reason))] });

      expect(reply.subAgents[0].status).toBe(SubAgentStatus.FAILED);
    },
  );
});

describe("the turns that wait", () => {
  test("do not include a sub-agent's report that the agent loop holds behind its run", () => {
    const inbox = {
      items: [
        {
          id: 29,
          mode: "followUp",
          content: "[sub-agent reader answered] Two findings.",
          entry: {
            kind: "themis.subagent-report",
            data: { conversationId: 16, answer: "Two findings." },
          },
        },
      ],
    } as unknown as InboxState;

    const reply = projected({ live: RUNNING, inbox });

    expect(reply.queuedTurns).toEqual([]);
  });

  test("do not include an interrupt that no worker has taken", () => {
    const reply = projected({
      session: {
        ...QUIET,
        unread: [{ requestId: "web:interrupt:1", turn: { kind: "interrupt" } }],
      },
    });

    expect(reply.queuedTurns).toEqual([]);
  });

  test("list the turns the agent loop holds before those no worker has taken", () => {
    const inbox = {
      items: [{ id: 30, mode: "steer", content: "Sent first." }],
    } as unknown as InboxState;

    const reply = projected({
      live: RUNNING,
      inbox,
      session: {
        ...QUIET,
        unread: [
          {
            requestId: "web:steer:2",
            turn: { kind: "steer", text: "Sent second." },
          },
        ],
      },
    });

    expect(reply.queuedTurns.map((turn) => turn.text)).toEqual([
      "Sent first.",
      "Sent second.",
    ]);
  });
});

describe("a snapshot whose read stopped at one page of entries", () => {
  test("is a poll reply that says entries follow", () => {
    expect(projected({ moreEntries: true }).moreEntries).toBe(true);
  });

  test("is a thread's reply that says entries follow", () => {
    expect(
      threadReply(snapshot({ moreEntries: true }), undefined).moreEntries,
    ).toBe(true);
  });
});

describe("a run that the agent loop gave up at its restart limit", () => {
  const CUT_OFF =
    "The generation was interrupted 5 times in a row in its request phase";

  test("is stated beside the lines with what was cut off, since it left no entry", () => {
    const reply = projected({
      live: {
        runFailure: {
          taskId: 25,
          inputs: [24],
          reason: "restart_limit",
          detail: CUT_OFF,
        },
      } as LiveState,
    });

    expect(reply.live?.runEnd).toMatchObject({
      reason: AttemptEnd_Reason.RESTART_LIMIT,
      detail: CUT_OFF,
    });
  });

  test("is stated without a detail where the agent loop stored none", () => {
    const reply = projected({ live: endedFor("restart_limit") });

    expect(reply.live?.runEnd?.reason).toBe(AttemptEnd_Reason.RESTART_LIMIT);
    expect(reply.live?.runEnd?.detail).toBeUndefined();
  });

  test("is not stated once a later run has stored a response, which is drawn below it", () => {
    const reply = projected({
      live: endedFor("restart_limit"),
      respondedSinceFailure: true,
    });

    expect(reply.live?.runEnd).toBeUndefined();
  });
});

describe("a run that ended without an answer and outside a response", () => {
  const endedWith = (reason: string, detail?: string): LiveState =>
    ({ runFailure: { taskId: 25, inputs: [24], reason, detail } }) as LiveState;

  // A failed request has a line of its own, a reset has a marker, and an abort is the curator's
  // own stop.
  test.each(["model_error", "reset", "aborted"])(
    "is not stated beside the lines where it ended for the reason %s",
    (reason) => {
      const reply = projected({ live: endedFor(reason) });

      expect(reply.live?.runEnd).toBeUndefined();
    },
  );

  test("is stated as interrupted, with what was cut off, where the worker stopped during a response more often than the agent loop retries", () => {
    const reply = projected({
      live: endedWith(
        "interrupted",
        "The host stopped while the model was answering, on attempt 4",
      ),
    });

    expect(reply.live?.runEnd).toMatchObject({
      reason: AttemptEnd_Reason.INTERRUPTED,
      detail: "The host stopped while the model was answering, on attempt 4",
    });
  });

  test.each([
    [
      "faulted",
      "Cannot store a number that is no JSON",
      AttemptEnd_Reason.FAULTED,
    ],
    ["orphaned", "missing_task", AttemptEnd_Reason.ORPHANED],
    [
      "no_model",
      "Model example/model-c is not available",
      AttemptEnd_Reason.NO_MODEL,
    ],
    ["turn_limit", "40 turns", AttemptEnd_Reason.TURN_LIMIT],
    ["nothing_to_answer", undefined, AttemptEnd_Reason.NOTHING_TO_ANSWER],
  ])(
    "is stated with the contract's reason and the stored detail where it ended for the reason %s",
    (stored, detail, reason) => {
      const reply = projected({ live: endedWith(stored, detail) });

      expect(reply.live?.runEnd?.reason).toBe(reason);
      expect(reply.live?.runEnd?.detail).toBe(detail);
    },
  );

  test("is stated by its stored name and detail where a newer agent loop ended it for a reason this build does not know", () => {
    const reply = projected({
      live: endedWith("budget_spent", "after 3 requests"),
    });

    expect(reply.live?.runEnd).toMatchObject({
      reason: AttemptEnd_Reason.UNSPECIFIED,
      detail: "budget_spent: after 3 requests",
    });
  });

  test("is not stated once a later run has stored a response", () => {
    const reply = projected({
      live: endedWith("faulted", "Cannot store a number that is no JSON"),
      respondedSinceFailure: true,
    });

    expect(reply.live?.runEnd).toBeUndefined();
  });
});

describe("a line for how a response ended", () => {
  test("has no named reason for a stored ending this build does not know", () => {
    const entry = {
      id: 40,
      conversationId: 1,
      kind: "pi.assistant",
      model: [
        {
          role: "assistant",
          content: [],
          stopReason: "paused",
          timestamp: 1_796_993_041_894,
        },
      ],
    } as unknown as EntryRecord;

    const reply = projected({ entries: [entry] });

    expect(reply.events[0].kind).toEqual({
      case: "attemptEnd",
      value: expect.objectContaining({
        reason: AttemptEnd_Reason.UNSPECIFIED,
      }),
    });
  });
});

describe("a sub-agent's report", () => {
  /** The entry that the harness stores for a report, with `data` as the report's data. */
  const reportEntry = (data: Record<string, unknown>) =>
    ({
      id: 33,
      conversationId: 1,
      kind: "themis.subagent-report",
      data,
      model: [{ role: "user", content: "Report of the sub-agent." }],
    }) as unknown as EntryRecord;

  test("says that the answer was cut off where the entry marks it so", () => {
    const reply = projected({
      entries: [
        reportEntry({
          conversationId: 16,
          answer: "Two papers report segre",
          answerCutOff: true,
        }),
      ],
    });

    expect(
      reply.subAgentReports.map((report) => [
        report.threadId,
        report.answer,
        report.answerCutOff,
      ]),
    ).toEqual([["16", "Two papers report segre", true]]);
  });

  test("states no cut-off for an entry without the mark", () => {
    const reply = projected({
      entries: [
        reportEntry({ conversationId: 16, answer: "Two papers report it." }),
      ],
    });

    expect(reply.subAgentReports.map((report) => report.answerCutOff)).toEqual([
      false,
    ]);
  });
});

describe("a tool result", () => {
  test("stands a line in for an image, which has no text", () => {
    const entry = {
      id: 41,
      conversationId: 1,
      kind: "pi.tool-result",
      model: [
        {
          role: "toolResult",
          toolCallId: "call-A",
          toolName: "read",
          content: [
            { type: "text", text: "Figure 2:\n" },
            { type: "image", data: "aGVsbG8=", mimeType: "image/png" },
          ],
          isError: false,
          timestamp: 1_796_993_041_894,
        },
      ],
    } as unknown as EntryRecord;

    const reply = projected({ entries: [entry] });

    expect(reply.toolResults[0].result?.output).toBe(
      "Figure 2:\n[image: image/png]",
    );
  });
});

describe("the notice about the worker", () => {
  test("of an outcome this build does not know carries the recorded reason", () => {
    const reply = projected({
      session: {
        ...QUIET,
        leaseState: LeaseState.RELEASED,
        lastOutcome: { kind: "unknown", detail: "The worker was preempted." },
      },
    });

    expect(reply.workerNotice).toMatchObject({
      kind: WorkerNotice_Kind.UNSPECIFIED,
      detail: "The worker was preempted.",
    });
  });

  test("of a given-up start has no reason where the last outcome is not a failed start", () => {
    const reply = projected({
      session: {
        ...QUIET,
        leaseState: LeaseState.RELEASED,
        startLimitReached: true,
        lastOutcome: { kind: "workspaceNotSaved", detail: "The push failed." },
      },
    });

    expect(reply.workerNotice?.kind).toBe(WorkerNotice_Kind.START_GIVEN_UP);
    expect(reply.workerNotice?.detail).toBeUndefined();
  });
});

describe("whether the agent's turn is going", () => {
  test.each([
    [{ state: "going" }, true],
    [{ state: "ended", kind: "answered" }, false],
    [{ state: "ended", kind: "failed", cause: "start_given_up" }, false],
    [undefined, false],
  ] as const)(
    "is stated in the reply as the rule gave it: %j",
    (turn, going) => {
      const reply = create(
        PollResponseSchema,
        pollReply(snapshot({}), undefined, turn),
      );

      expect(reply.agentTurnGoing).toBe(going);
    },
  );
});
