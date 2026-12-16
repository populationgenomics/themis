import { expect, test } from "bun:test";
import type { LeaseState } from "@themis/session-storage/contract";
import { StoredSessionState_LeaseState } from "@/models/workbench";
import { storedLeaseState } from "./stored";

test("a lease state that this build's contract lacks is stated as unspecified", () => {
  // The number of a state that a session store of a later build reports.
  const later = 99 as LeaseState;

  expect(storedLeaseState(later)).toBe(
    StoredSessionState_LeaseState.UNSPECIFIED,
  );
});
