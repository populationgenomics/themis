import type { LeaseState } from "@themis/session-storage/contract";
import type { Subagent } from "@themis/session-storage/subagents";
import type {
  EntryRecord,
  InboxState,
  LiveState,
} from "@themis/session-storage/transcript";

// One conversation of an Analysis as one snapshot of its session storage has it: what the
// projection (./projection.ts) reads. The live adapter fills it from the session store's
// `ReadTranscript`, and the fixture from its scripted run, so both draw through one projection
// (docs/design/conversation-view.md, "A poll reads one snapshot").
//
// The records are the agent loop's own, in the form of its library. They were written by a harness,
// and nothing here has checked their fields.

/** A kickoff, a steer or an interrupt as the web tier stored it. */
export type InboundTurn =
  | { readonly kind: "kickoff" | "steer"; readonly text: string }
  | { readonly kind: "interrupt" };

/** A stored inbound message. */
export interface StoredInbound {
  readonly requestId: string;
  readonly turn: InboundTurn;
}

/** What the last worker recorded about how it ended. */
export interface WorkerOutcome {
  readonly kind: "startFailed" | "workspaceNotSaved" | "unknown";
  readonly detail: string;
}

/** The state of the Analysis's session, which is the same whichever conversation was read. */
export interface SessionState {
  /** The messages that no worker has taken, oldest first. */
  readonly unread: readonly StoredInbound[];
  /** Whether the read left unread messages out of `unread`, which then holds the oldest. */
  readonly moreUnread: boolean;
  /** The newest messages that the agent loop acknowledged as failed, oldest first. */
  readonly failed: readonly (StoredInbound & { readonly reason: string })[];
  /** The state of the session's newest lease, in the session store's vocabulary. */
  readonly leaseState: LeaseState;
  readonly lastOutcome: WorkerOutcome | undefined;
  /** Whether the session store has stopped starting workers for the Analysis. */
  readonly startLimitReached: boolean;
}

/** A sub-agent of the conversation with the live state of its own conversation. */
export interface SubagentState {
  readonly subagent: Subagent;
  /** Undefined where the sub-agent's conversation has no live state document. Pi writes an empty
   *  one in the commit that creates a conversation. */
  readonly live: LiveState | undefined;
  /** As `ConversationSnapshot.respondedSinceFailure`, for the sub-agent's conversation. */
  readonly respondedSinceFailure: boolean;
}

export interface ConversationSnapshot {
  /** The entries after the reader's cursor, oldest first. */
  readonly entries: readonly EntryRecord[];
  /** Whether the conversation has entries after the last of `entries`: the read stopped at one
   *  page of them. */
  readonly moreEntries: boolean;
  /** Undefined while the conversation has no live state document. */
  readonly live: LiveState | undefined;
  /** Whether a run after the one that `live.runFailure` is about has stored a response
   *  (./run-failure.ts). False where the live state keeps no failure. */
  readonly respondedSinceFailure: boolean;
  /** Undefined while the conversation has no inbox document. */
  readonly inbox: InboxState | undefined;
  /** In the order they were started. */
  readonly subagents: readonly SubagentState[];
  readonly session: SessionState;
}
