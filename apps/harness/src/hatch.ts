/**
 * The harness's side of its hatch: a gRPC client over the Unix socket that the worker serves
 * (docs/design/agent-harness.md §"The harness's hatch").
 *
 * The hatch carries `HarnessHost`, which the worker answers itself, and the storage rpcs of
 * `SessionStore`, which the worker forwards with the session token and the lease's epoch. The
 * harness sends no metadata of its own.
 */

import * as net from "node:net";
import { type Client, createClient, type Transport } from "@connectrpc/connect";
import { createGrpcTransport } from "@connectrpc/connect-node";
import { SessionStore } from "@themis/session-storage/contract";
import { HarnessHost } from "./gen/themis/harness/rpc/harness_host_pb";
import { HATCH_REPLY_LIMIT_BYTES, HATCH_REQUEST_LIMIT_BYTES } from "./limits";

export type Hatch = {
  readonly host: Client<typeof HarnessHost>;
  readonly sessionStore: Client<typeof SessionStore>;
};

/** gRPC over the Unix socket at `socketPath`. The base URL names no host that anything resolves. */
export function hatchTransport(socketPath: string): Transport {
  return createGrpcTransport({
    baseUrl: "http://hatch",
    nodeOptions: { createConnection: () => net.connect(socketPath) },
    readMaxBytes: HATCH_REPLY_LIMIT_BYTES,
    // The worker refuses a larger request, and this client says so before it sends one.
    writeMaxBytes: HATCH_REQUEST_LIMIT_BYTES,
  });
}

export function openHatch(socketPath: string): Hatch {
  const transport = hatchTransport(socketPath);
  return {
    host: createClient(HarnessHost, transport),
    sessionStore: createClient(SessionStore, transport),
  };
}
