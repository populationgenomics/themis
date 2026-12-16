import type { MessageInitShape } from "@bufbuild/protobuf";
import {
  type AgentTurn,
  type AgentTurnSnapshot,
  agentTurn,
  stopIsDue,
} from "@themis/session-storage/agent-turn";
import type { AgentTurnSchema } from "@/models/workbench";
import type { SessionState } from "./snapshot";

// The state of the agent's turn as both backends state it, and whether an interrupt has work of
// the turn to stop (docs/design/agent-runtime.md, "The agent's turn"). The rule is `agentTurn` of
// the storage package, and whether a stop is to be stored is its `stopIsDue`. A backend reads the
// records that the two ask for in the read of the coordinator's conversation, and this module
// adds what the session's state says and writes the turn's state in the contract's form.

/** What a backend's read of the coordinator's conversation holds for the rule, beside the
 *  session's state. */
export type TurnRecords = Pick<
  AgentTurnSnapshot,
  "coordinator" | "subagents" | "tasks" | "halted"
>;

function turnSnapshot(
  records: TurnRecords,
  session: SessionState,
): AgentTurnSnapshot {
  return {
    ...records,
    unread: session.unread.map((inbound) => inbound.turn.kind),
    unlistedUnread: session.moreUnread,
    kickoffFailure: session.failed.find(
      (inbound) => inbound.turn.kind === "kickoff",
    )?.reason,
    startsGivenUp: session.startLimitReached,
  };
}

/** The state of the agent's turn in the session of `records` and `session`, which are of one
 *  snapshot. Undefined while the Analysis's first message is not stored. */
export function turnOf(
  records: TurnRecords,
  session: SessionState,
): AgentTurn | undefined {
  return agentTurn(turnSnapshot(records, session));
}

/** Whether an interrupt is to be stored in the session of `records` and `session`, which are of
 *  one snapshot, by the storage package's `stopIsDue`. */
export function interruptDue(
  records: TurnRecords,
  session: SessionState,
): boolean {
  return stopIsDue(turnSnapshot(records, session));
}

/** `turn` as the reply of `ReadStoredConversation` states it for the coordinator's conversation. */
export function storedAgentTurn(
  turn: AgentTurn | undefined,
): MessageInitShape<typeof AgentTurnSchema> | undefined {
  if (turn === undefined) return undefined;
  if (turn.state === "going") return { state: { case: "going", value: {} } };
  switch (turn.kind) {
    case "answered":
      return { state: { case: "answered", value: {} } };
    case "stopped":
      return { state: { case: "stopped", value: {} } };
    case "failed":
      return {
        state: {
          case: "failed",
          value: {
            cause:
              turn.cause === "run_failed"
                ? {
                    case: "runFailed",
                    value: { reason: turn.reason, detail: turn.detail },
                  }
                : { case: "startGivenUp", value: {} },
          },
        },
      };
    case "not_started":
      return {
        state: {
          case: "notStarted",
          value: {
            cause:
              turn.cause === "kickoff_failed"
                ? { case: "kickoffFailed", value: { reason: turn.reason } }
                : { case: "startGivenUp", value: {} },
          },
        },
      };
  }
}
