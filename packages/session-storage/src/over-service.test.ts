/**
 * The storage against the session store service itself, over a Postgres that carries the
 * committed migrations: Pi Durable's conformance suite and the storage's own cases, which the
 * other test files run over the fake.
 *
 * A rig of the service's test support serves the service and mints a session for each case
 * (`themis/services/session_store/tests/storage_package_rig.py`). `bun run test:service` starts
 * the rig and runs this file with the rig's address in `THEMIS_SESSION_STORE_RIG_URL`. Without
 * the variable the file registers one skipped test.
 */

import { afterAll, describe, expect, it, test } from "bun:test";
import { createClient, type Interceptor } from "@connectrpc/connect";
import {
  createGrpcTransport,
  Http2SessionManager,
} from "@connectrpc/connect-node";
import type { SessionStoreClient } from "./client";
import { STORAGE_FORMAT } from "./format";
import { SessionStore } from "./gen/themis/rpc/session_store_pb";
import { registerStorageCases, type SessionSource } from "./storage-cases";
import {
  registerSessionStorageConformance,
  type WriterClientProvider,
} from "./testing";

const MEBIBYTE = 1024 * 1024;

/** What the rig answers: where the service listens, and the headers of a worker's call in the session. */
type Writer = {
  readonly address: string;
  readonly session: string;
  readonly headers: Readonly<Record<string, string>>;
};

function overService(rigUrl: string): SessionSource {
  /** One connection to each address, whatever the number of sessions. */
  const connections = new Map<string, Http2SessionManager>();
  afterAll(() => {
    for (const connection of connections.values()) connection.abort();
  });

  async function ask(path: string, request: object): Promise<Writer> {
    const response = await fetch(`${rigUrl}${path}`, {
      method: "POST",
      body: JSON.stringify(request),
    });
    if (!response.ok) {
      throw new Error(`The rig answered ${path} with ${response.status}`);
    }
    return (await response.json()) as Writer;
  }

  function clientOf(writer: Writer): SessionStoreClient {
    let sessionManager = connections.get(writer.address);
    if (sessionManager === undefined) {
      sessionManager = new Http2SessionManager(writer.address);
      connections.set(writer.address, sessionManager);
    }
    // The harness sends no metadata. The worker adds these to each call that it forwards.
    const asTheWorker: Interceptor = (next) => (request) => {
      for (const [name, value] of Object.entries(writer.headers)) {
        request.header.set(name, value);
      }
      return next(request);
    };
    const transport = createGrpcTransport({
      baseUrl: writer.address,
      sessionManager,
      interceptors: [asTheWorker],
    });
    return createClient(SessionStore, transport);
  }

  return {
    async leased(replyByteBudget) {
      const writer = await ask("/sessions", {
        storage_format: STORAGE_FORMAT,
        reply_bytes: replyByteBudget,
      });
      return {
        client: clientOf(writer),
        takeOver: async () =>
          clientOf(
            await ask("/successors", {
              session: writer.session,
              storage_format: STORAGE_FORMAT,
            }),
          ),
      };
    },
    async withoutSession() {
      return clientOf(await ask("/analyses", {}));
    },
  };
}

const rigUrl = process.env.THEMIS_SESSION_STORE_RIG_URL;

if (rigUrl === undefined) {
  test.skip("the storage over the session store service needs the service's rig: bun run test:service", () => {});
} else {
  const sessions = overService(rigUrl);
  const writerOf =
    (replyByteBudget?: number): WriterClientProvider =>
    async (use) => {
      await use((await sessions.leased(replyByteBudget)).client);
    };

  // The byte budget of the harness (`COMMIT_BYTE_BUDGET` in apps/harness/src/limits.ts), and the
  // reply bound of the deployed service.
  registerSessionStorageConformance(
    { describe, expect, it },
    "SessionStorage over the session store service and Postgres",
    writerOf(),
    { commitByteBudget: 3 * MEBIBYTE },
  );

  // As over the fake: the service cuts every reply after its first item, and every commit of a
  // group goes out in an rpc of its own.
  registerSessionStorageConformance(
    { describe, expect, it },
    "SessionStorage over a service that pages every reply, with every commit split",
    writerOf(1),
    { commitByteBudget: 1 },
  );

  registerStorageCases(
    "SessionStorage over the session store service and Postgres",
    sessions,
  );
}
