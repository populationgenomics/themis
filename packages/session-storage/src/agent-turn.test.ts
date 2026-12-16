import { describe, expect, test } from "bun:test";
import { BACKGROUND_CONTEXT } from "@earendil-works/chord/context";
import {
  type DocumentId,
  type InboxState,
  type LiveState,
  ROOT_CONVERSATION_ID,
  type StorageWrite,
} from "@earendil-works/pi-durable";
import {
  type AgentTurnSnapshot,
  agentTurn,
  conversationState,
  HALT_ADDRESS,
  REPORTERS_AT_WORK,
  sessionHalted,
  stopIsDue,
  turnDocuments,
  workIsLeft,
} from "./agent-turn";
import { STORAGE_FORMAT } from "./format";
import { SessionStorage } from "./storage";
import { FakeSessionStore } from "./testing";
import { documentReads, replayTranscript, type StoredTask } from "./transcript";

// The records below are literal copies of what Pi and the harness store, cut to the fields that
// the rule reads and the ones that identify a record.

const NO_QUEUE: InboxState = { items: [] };

/** The live state of a conversation whose newest run ended with an answer. */
const ANSWERED = {} as LiveState;

const RUNNING = {
  run: { taskId: 21, inputs: [20], turns: 2 },
} as unknown as LiveState;

function failed(reason: string, detail?: string): LiveState {
  return {
    runFailure: { taskId: 21, inputs: [20], reason, detail },
  } as unknown as LiveState;
}

/** A sub-agent's report as it waits in the coordinating conversation's inbox. */
const QUEUED_REPORT = {
  items: [
    {
      id: 30,
      mode: "followUp",
      content: 'Report of the sub-agent "literature":\n\nNo further families.',
      entry: { kind: "themis.subagent-report", data: { conversationId: 16 } },
      onAbort: "keep",
    },
  ],
} as unknown as InboxState;

const QUEUED_WRITE = {
  items: [{ id: 30, mode: "write", entry: { kind: "test.note", data: {} } }],
} as unknown as InboxState;

function reporter(status: string): StoredTask {
  return {
    id: 31,
    conversationId: 1,
    kind: "themis.subagent-reporter",
    version: 1,
    input: {
      name: "literature",
      conversationId: 16,
      message: "Sweep the literature.",
      isBrief: true,
    },
    background: true,
    abortRequested: false,
    state:
      status === "terminal"
        ? { status, outcome: { status: "completed", result: null } }
        : { status, checkpoint: { phase: "report" } },
  } as unknown as StoredTask;
}

/** A session whose coordinating conversation answered its newest input, with nothing else stored. */
const QUIET: AgentTurnSnapshot = {
  coordinator: {
    live: ANSWERED,
    inbox: NO_QUEUE,
    respondedSinceFailure: false,
  },
  subagents: [],
  tasks: [],
  unread: [],
  unlistedUnread: false,
  kickoffFailure: undefined,
  startsGivenUp: false,
  halted: false,
};

const GOING = { state: "going" } as const;
const STOPPED = { state: "ended", kind: "stopped" } as const;

describe("the agent's turn is going", () => {
  test("while the coordinating conversation has a run, whatever became of its worker: no lease is read", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      coordinator: { ...QUIET.coordinator, live: RUNNING },
    };

    expect(agentTurn(snapshot)).toEqual(GOING);
  });

  test("while the coordinating conversation is idle and a sub-agent has a run", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      subagents: [
        { live: ANSWERED, inbox: NO_QUEUE },
        { live: RUNNING, inbox: NO_QUEUE },
      ],
    };

    expect(agentTurn(snapshot)).toEqual(GOING);
  });

  test.each(["pending", "running", "waiting", "sleeping"])(
    "while a report is on its way and no conversation has a run: a %s reporter",
    (status) => {
      const snapshot: AgentTurnSnapshot = {
        ...QUIET,
        subagents: [{ live: ANSWERED, inbox: NO_QUEUE }],
        tasks: [reporter(status)],
      };

      expect(agentTurn(snapshot)).toEqual(GOING);
    },
  );

  test.each(["faulted", "orphaned"])(
    "while an input waits behind a %s run of the coordinating conversation, which the harness continues past",
    (reason) => {
      const snapshot: AgentTurnSnapshot = {
        ...QUIET,
        coordinator: {
          live: failed(reason),
          inbox: QUEUED_REPORT,
          respondedSinceFailure: false,
        },
      };

      expect(agentTurn(snapshot)).toEqual(GOING);
    },
  );

  test("while an input waits behind a faulted run of a sub-agent", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      subagents: [{ live: failed("faulted"), inbox: QUEUED_REPORT }],
    };

    expect(agentTurn(snapshot)).toEqual(GOING);
  });

  test.each(["kickoff", "steer"] as const)(
    "while a %s waits for a worker that the session store still starts",
    (kind) => {
      const snapshot: AgentTurnSnapshot = { ...QUIET, unread: [kind] };

      expect(agentTurn(snapshot)).toEqual(GOING);
    },
  );

  test("while a message waits behind a listed interrupt that the snapshot does not list", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      unread: ["interrupt"],
      unlistedUnread: true,
    };

    expect(agentTurn(snapshot)).toEqual(GOING);
  });
});

describe("the agent's turn has ended", () => {
  test("as answered once the coordinating conversation's newest run has answered", () => {
    expect(agentTurn(QUIET)).toEqual({ state: "ended", kind: "answered" });
  });

  test("as answered where the live state keeps the failure of a run that a later run answered", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      coordinator: {
        live: failed("model_error", "overloaded"),
        inbox: NO_QUEUE,
        respondedSinceFailure: true,
      },
    };

    expect(agentTurn(snapshot)).toEqual({ state: "ended", kind: "answered" });
  });

  test("as answered where a sub-agent's run failed by itself after the coordinating conversation's newest run had answered", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      subagents: [
        { live: failed("model_error", "overloaded"), inbox: NO_QUEUE },
      ],
    };

    expect(agentTurn(snapshot)).toEqual({ state: "ended", kind: "answered" });
  });

  test("as answered where an input waits behind a sub-agent's run that was aborted, which the harness does not continue past", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      subagents: [{ live: failed("aborted"), inbox: QUEUED_REPORT }],
    };

    expect(agentTurn(snapshot)).toEqual({ state: "ended", kind: "answered" });
  });

  test("as failed with Pi's reason and detail where the newest run failed and nothing is queued", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      coordinator: {
        live: failed("restart_limit", "generation, 3 times"),
        inbox: NO_QUEUE,
        respondedSinceFailure: false,
      },
    };

    expect(agentTurn(snapshot)).toEqual({
      state: "ended",
      kind: "failed",
      cause: "run_failed",
      reason: "restart_limit",
      detail: "generation, 3 times",
    });
  });

  test("as failed where only a write waits behind a faulted run, which starts no run", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      coordinator: {
        live: failed("faulted", "The tool threw."),
        inbox: QUEUED_WRITE,
        respondedSinceFailure: false,
      },
    };

    expect(agentTurn(snapshot)).toEqual({
      state: "ended",
      kind: "failed",
      cause: "run_failed",
      reason: "faulted",
      detail: "The tool threw.",
    });
  });

  test("as not started where the kickoff waits and starts are given up", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      coordinator: {
        live: undefined,
        inbox: undefined,
        respondedSinceFailure: false,
      },
      unread: ["kickoff"],
      startsGivenUp: true,
    };

    expect(agentTurn(snapshot)).toEqual({
      state: "ended",
      kind: "not_started",
      cause: "start_given_up",
    });
  });

  test("as failed for the given-up starts where a steer waits after an answered run", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      unread: ["steer"],
      startsGivenUp: true,
    };

    expect(agentTurn(snapshot)).toEqual({
      state: "ended",
      kind: "failed",
      cause: "start_given_up",
    });
  });

  test("as failed for the given-up starts where a run is stored", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      coordinator: { ...QUIET.coordinator, live: RUNNING },
      startsGivenUp: true,
    };

    expect(agentTurn(snapshot)).toEqual({
      state: "ended",
      kind: "failed",
      cause: "start_given_up",
    });
  });

  test("as failed for the given-up starts where a reporter is at work", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      subagents: [{ live: ANSWERED, inbox: NO_QUEUE }],
      tasks: [reporter("sleeping")],
      startsGivenUp: true,
    };

    expect(agentTurn(snapshot)).toEqual({
      state: "ended",
      kind: "failed",
      cause: "start_given_up",
    });
  });

  test("as failed for the given-up starts, not for Pi's reason, where a report waits behind a faulted run", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      coordinator: {
        live: failed("faulted", "The tool threw."),
        inbox: QUEUED_REPORT,
        respondedSinceFailure: false,
      },
      startsGivenUp: true,
    };

    expect(agentTurn(snapshot)).toEqual({
      state: "ended",
      kind: "failed",
      cause: "start_given_up",
    });
  });

  test("as answered where starts are given up after the newest run answered and only an interrupt waits", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      unread: ["interrupt"],
      startsGivenUp: true,
    };

    expect(agentTurn(snapshot)).toEqual({ state: "ended", kind: "answered" });
  });

  test("as not started, with the stored reason, where the kickoff was acknowledged as failed", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      coordinator: {
        live: undefined,
        inbox: undefined,
        respondedSinceFailure: false,
      },
      kickoffFailure: "This deployment's agent does not know the model.",
    };

    expect(agentTurn(snapshot)).toEqual({
      state: "ended",
      kind: "not_started",
      cause: "kickoff_failed",
      reason: "This deployment's agent does not know the model.",
    });
  });

  test("where an interrupt alone waits for a worker, which is no work of the agent", () => {
    const snapshot: AgentTurnSnapshot = { ...QUIET, unread: ["interrupt"] };

    expect(agentTurn(snapshot)).toEqual({ state: "ended", kind: "answered" });
  });

  test("where the only reporter has handed its report over", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      tasks: [reporter("terminal")],
    };

    expect(agentTurn(snapshot)).toEqual({ state: "ended", kind: "answered" });
  });

  test("where the only task at work is of another kind than a reporter", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      tasks: [{ ...reporter("sleeping"), kind: "pi.compaction" }],
    };

    expect(agentTurn(snapshot)).toEqual({ state: "ended", kind: "answered" });
  });
});

// The harness halts the session where it takes an interrupt while work is left, and Pi then
// aborts every run and every reporter. Each test states the session as the interrupt `found` it
// and as the abort `left` it.
describe("an interrupt", () => {
  test("that finds the coordinating conversation in a run ends the turn as stopped", () => {
    const found: AgentTurnSnapshot = {
      ...QUIET,
      coordinator: { ...QUIET.coordinator, live: RUNNING },
    };
    const left: AgentTurnSnapshot = {
      ...found,
      coordinator: {
        live: failed("aborted"),
        inbox: QUEUED_REPORT,
        respondedSinceFailure: false,
      },
      halted: workIsLeft(found),
    };

    expect(agentTurn(left)).toEqual(STOPPED);
  });

  test("that finds only a sub-agent in a run ends the turn as stopped, although the coordinating conversation's newest run had answered", () => {
    const found: AgentTurnSnapshot = {
      ...QUIET,
      subagents: [{ live: RUNNING, inbox: NO_QUEUE }],
    };
    const left: AgentTurnSnapshot = {
      ...found,
      subagents: [{ live: failed("aborted"), inbox: NO_QUEUE }],
      halted: workIsLeft(found),
    };

    expect(agentTurn(left)).toEqual(STOPPED);
  });

  test("that finds only a report on its way ends the turn as stopped", () => {
    const found: AgentTurnSnapshot = {
      ...QUIET,
      subagents: [{ live: ANSWERED, inbox: NO_QUEUE }],
      tasks: [reporter("sleeping")],
    };
    const left: AgentTurnSnapshot = {
      ...found,
      tasks: [],
      halted: workIsLeft(found),
    };

    expect(agentTurn(left)).toEqual(STOPPED);
  });

  test("that finds a report queued behind a faulted run ends the turn as stopped", () => {
    const found: AgentTurnSnapshot = {
      ...QUIET,
      coordinator: {
        live: failed("faulted", "The tool threw."),
        inbox: QUEUED_REPORT,
        respondedSinceFailure: false,
      },
    };
    const left: AgentTurnSnapshot = { ...found, halted: workIsLeft(found) };

    expect(agentTurn(left)).toEqual(STOPPED);
  });

  test("that finds the turn answered and nothing left leaves it answered, also where the coordinating agent had stopped a sub-agent", () => {
    const found: AgentTurnSnapshot = {
      ...QUIET,
      subagents: [{ live: failed("aborted"), inbox: NO_QUEUE }],
      tasks: [reporter("terminal")],
    };
    const left: AgentTurnSnapshot = { ...found, halted: workIsLeft(found) };

    expect(agentTurn(left)).toEqual({ state: "ended", kind: "answered" });
  });

  test("that finds the turn failed and nothing left leaves it failed, with its reason", () => {
    const found: AgentTurnSnapshot = {
      ...QUIET,
      coordinator: {
        live: failed("model_error", "overloaded"),
        inbox: NO_QUEUE,
        respondedSinceFailure: false,
      },
    };
    const left: AgentTurnSnapshot = { ...found, halted: workIsLeft(found) };

    expect(agentTurn(left)).toEqual({
      state: "ended",
      kind: "failed",
      cause: "run_failed",
      reason: "model_error",
      detail: "overloaded",
    });
  });

  test("that halted the session with a report behind a faulted run is followed by a steer, with which the turn is going", () => {
    const found: AgentTurnSnapshot = {
      ...QUIET,
      coordinator: {
        live: failed("faulted", "The tool threw."),
        inbox: QUEUED_REPORT,
        respondedSinceFailure: false,
      },
    };
    const steered: AgentTurnSnapshot = {
      ...found,
      halted: workIsLeft(found),
      unread: ["steer"],
    };

    expect(agentTurn(steered)).toEqual(GOING);
  });
});

// The harness takes the waiting messages oldest first, so an interrupt that waits stops the work of
// the messages in front of it and nothing of a run that a message behind it starts.
describe("a stop is due", () => {
  test("where a steer waits behind an interrupt, which stops nothing of the run that the steer starts", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      unread: ["interrupt", "steer"],
    };

    expect(stopIsDue(snapshot)).toBe(true);
  });

  test("where the snapshot leaves a waiting message out, although the newest one that it lists is an interrupt", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      unread: ["steer", "interrupt"],
      unlistedUnread: true,
    };

    expect(stopIsDue(snapshot)).toBe(true);
  });
});

describe("no stop is due", () => {
  test("where an interrupt waits behind a steer, whose run it stops", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      unread: ["steer", "interrupt"],
    };

    expect(stopIsDue(snapshot)).toBe(false);
  });

  test("where an interrupt alone waits and a run is stored, which it stops", () => {
    const snapshot: AgentTurnSnapshot = {
      ...QUIET,
      coordinator: { ...QUIET.coordinator, live: RUNNING },
      unread: ["interrupt"],
    };

    expect(stopIsDue(snapshot)).toBe(false);
  });

  test("where the turn has ended and nothing waits", () => {
    expect(stopIsDue(QUIET)).toBe(false);
  });
});

test("an Analysis whose first message is not stored has no turn of the agent", () => {
  const snapshot: AgentTurnSnapshot = {
    ...QUIET,
    coordinator: {
      live: undefined,
      inbox: undefined,
      respondedSinceFailure: false,
    },
  };

  expect(agentTurn(snapshot)).toBeUndefined();
});

const MEBIBYTE = 1024 * 1024;

function document(id: number, kind: string, value: object): StorageWrite {
  return {
    type: "document.create",
    record: {
      id: id as DocumentId,
      kind,
      scope: { kind: "conversation", conversationId: ROOT_CONVERSATION_ID },
      history: "latest",
      fork: "initial",
    },
    content: { kind: "base", version: 1, value },
  } as StorageWrite;
}

function sessionDocument(
  id: number,
  kind: string,
  value: object,
): StorageWrite {
  return {
    type: "document.create",
    record: { id: id as DocumentId, kind, scope: { kind: "session" } },
    content: { kind: "base", version: 1, value },
  } as StorageWrite;
}

/** What a reader of the session store gets with the rule's request, after a harness has stored `writes`. */
async function readAfter(writes: readonly StorageWrite[]) {
  const store = new FakeSessionStore({ replyByteBudget: MEBIBYTE });
  store.createSession();
  const storage = await SessionStorage.open(
    store.client({ leaseEpoch: store.grantLease(STORAGE_FORMAT) }),
    { commitByteBudget: MEBIBYTE },
  );
  const stored = await storage.commit(
    [
      [
        { type: "conversation", value: { id: ROOT_CONVERSATION_ID } },
        ...writes,
      ],
    ],
    () => {},
    BACKGROUND_CONTEXT,
  );
  expect(stored).toEqual({ kind: "stored", stored: 1 });
  const held = new Map();
  return replayTranscript(
    await store.client({}).readTranscript({
      conversationId: BigInt(ROOT_CONVERSATION_ID),
      documents: documentReads(
        [...turnDocuments(ROOT_CONVERSATION_ID), HALT_ADDRESS],
        held,
      ),
      tasks: REPORTERS_AT_WORK,
    }),
    held,
  );
}

describe("a read of the session store with the rule's request", () => {
  test("returns the reporters at work and none that has ended", async () => {
    const transcript = await readAfter([
      { type: "task", value: { ...reporter("sleeping"), id: 31 } },
      { type: "task", value: { ...reporter("terminal"), id: 32 } },
      { type: "task", value: { ...reporter("pending"), id: 33 } },
    ] as StorageWrite[]);

    expect(
      transcript.tasks.map((task) => [Number(task.id), task.state.status]),
    ).toEqual([
      [31, "sleeping"],
      [33, "pending"],
    ]);
  });

  test("returns the live state and the inbox of the conversation", async () => {
    const transcript = await readAfter([
      document(2, "pi.live", failed("orphaned", "missing_task")),
      document(3, "pi.inbox", QUEUED_REPORT),
    ]);

    const state = conversationState(transcript.documents, ROOT_CONVERSATION_ID);
    expect(state.live).toEqual(failed("orphaned", "missing_task"));
    expect(state.inbox).toEqual(QUEUED_REPORT);
  });

  test("says that an interrupt halts the session whose halt document says so", async () => {
    const transcript = await readAfter([
      sessionDocument(2, "themis.halt", { halted: true }),
    ]);

    expect(sessionHalted(transcript.documents)).toBe(true);
  });

  test("says that no interrupt halts a session without a halt document", async () => {
    const transcript = await readAfter([]);

    expect(sessionHalted(transcript.documents)).toBe(false);
  });

  test("returns neither where the conversation has no such documents", async () => {
    const transcript = await readAfter([]);

    expect(
      conversationState(transcript.documents, ROOT_CONVERSATION_ID),
    ).toEqual({ live: undefined, inbox: undefined });
  });
});
