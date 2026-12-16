/**
 * The port through which this package reaches the session store: one method for each rpc it calls.
 *
 * The package creates no transport. A caller builds a Connect client of `SessionStore` over its own
 * channel (`createClient(SessionStore, transport)`) and passes it in. A failed call rejects with a
 * `ConnectError`, of which the package reads the code and, in the metadata, the mark that the
 * service puts on a status of its own (`calls.ts`).
 */

import type { Client } from "@connectrpc/connect";
import type { SessionStore } from "./gen/themis/rpc/session_store_pb";

export type SessionStoreClient = Pick<
  Client<typeof SessionStore>,
  | "readCounters"
  | "readRecord"
  | "scanConversations"
  | "scanEntries"
  | "scanTasks"
  | "scanSubmissions"
  | "findDocument"
  | "readDocument"
  | "scanDocuments"
  | "readCommitState"
  | "commit"
>;
