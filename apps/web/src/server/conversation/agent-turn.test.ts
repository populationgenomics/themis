import { describe, expect, test } from "bun:test";
import { LeaseState } from "@themis/session-storage/contract";
import type { LiveState } from "@themis/session-storage/transcript";
import { interruptDue, type TurnRecords } from "./agent-turn";
import type { SessionState } from "./snapshot";

// What this module adds to the storage package's `stopIsDue`: the session's state as the
// predicate reads it. The predicate's own cases are tested in the package, and what a
// deployment's read gives it in ../adapters/live.

const QUIET: SessionState = {
  unread: [],
  moreUnread: false,
  failed: [],
  leaseState: LeaseState.LIVE,
  lastOutcome: undefined,
  startLimitReached: false,
};

/** A session whose coordinator answered its newest input, with nothing else stored. */
const IDLE: TurnRecords = {
  coordinator: { live: {}, inbox: { items: [] }, respondedSinceFailure: false },
  subagents: [],
  tasks: [],
  halted: false,
};

const RUNNING = { run: { taskId: 9, inputs: [8], turns: 0 } } as LiveState;

const INTERRUPT = {
  requestId: "web:interrupt:1",
  turn: { kind: "interrupt" },
} as const;

describe("whether an interrupt has anything to stop", () => {
  test("is not so while an interrupt waits, although a run is there to stop", () => {
    const records: TurnRecords = {
      ...IDLE,
      coordinator: { ...IDLE.coordinator, live: RUNNING },
    };

    expect(interruptDue(records, { ...QUIET, unread: [INTERRUPT] })).toBe(
      false,
    );
  });

  test("is not so where only an interrupt waits", () => {
    const session = {
      ...QUIET,
      leaseState: LeaseState.RELEASED,
      unread: [INTERRUPT],
    };

    expect(interruptDue(IDLE, session)).toBe(false);
  });

  test("is so for a run that a dead worker left, although starting was given up", () => {
    const records: TurnRecords = {
      ...IDLE,
      coordinator: { ...IDLE.coordinator, live: RUNNING },
    };
    const session = {
      ...QUIET,
      leaseState: LeaseState.RELEASED,
      startLimitReached: true,
    };

    expect(interruptDue(records, session)).toBe(true);
  });

  test.each(["kickoff", "steer"] as const)(
    "is so where a %s waits for a worker, although starting was given up",
    (kind) => {
      const session: SessionState = {
        ...QUIET,
        leaseState: LeaseState.RELEASED,
        startLimitReached: true,
        unread: [{ requestId: "web:turn:1", turn: { kind, text: "Go." } }],
      };

      expect(interruptDue(IDLE, session)).toBe(true);
    },
  );

  test("is not so where the turn has ended and nothing waits", () => {
    expect(interruptDue(IDLE, QUIET)).toBe(false);
  });
});
