import { LeaseState } from "@themis/session-storage/contract";
import { StoredSessionState_LeaseState } from "@/models/workbench";

// What both backends state of a session in a `ReadStoredConversation` reply, from the session
// store's vocabulary.

const LEASE_STATES: Readonly<
  Record<LeaseState, StoredSessionState_LeaseState>
> = {
  [LeaseState.UNSPECIFIED]: StoredSessionState_LeaseState.UNSPECIFIED,
  [LeaseState.NOT_GRANTED]: StoredSessionState_LeaseState.NOT_GRANTED,
  [LeaseState.LIVE]: StoredSessionState_LeaseState.LIVE,
  [LeaseState.RELEASED]: StoredSessionState_LeaseState.RELEASED,
  [LeaseState.EXPIRED]: StoredSessionState_LeaseState.EXPIRED,
};

/** The lease state that a reply states for `state`, which the session store reported. A reply
 *  decodes a state that this build's contract lacks as its number, which `LEASE_STATES` has no
 *  key for, and the caller reads that one as unspecified. */
export function storedLeaseState(
  state: LeaseState,
): StoredSessionState_LeaseState {
  return LEASE_STATES[state] ?? StoredSessionState_LeaseState.UNSPECIFIED;
}
