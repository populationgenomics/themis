/**
 * Pi Durable's storage conformance suite against `SessionStorage` over any session store.
 *
 * The suite is the library's own (`@earendil-works/pi-durable/testing`). What varies between runs
 * is the session store behind the port, which is the in-memory fake in this package's tests. A run
 * supplies one function, `withWriterClient`.
 */

import {
  registerStorageConformance,
  type StorageConformanceRunner,
} from "@earendil-works/pi-durable/testing";
import type { SessionStoreClient } from "../client";
import { SessionStorage, type SessionStorageOptions } from "../storage";

/**
 * Calls `use` once with a client of a session that no case has used: the session has its row and
 * no record, and the client's calls carry the epoch of a lease that is held on it.
 */
export type WriterClientProvider = (
  use: (client: SessionStoreClient) => Promise<void>,
) => Promise<void>;

type Expect = StorageConformanceRunner["expect"];
type RejectionMatchers = {
  readonly rejects: { toThrow(expected: unknown): Promise<void> };
};

/**
 * `expect` that shows the runner a promise only once the promise has settled. The suite asserts
 * a rejection with `expect(promise).rejects`. Under Bun 1.4.2 a call through connect-node's HTTP/2
 * client does not complete while that matcher waits for it, so the case would hang over a served
 * store.
 */
function settledFirst(expect: Expect): Expect {
  return (actual, message) => {
    if (!(actual instanceof Promise)) return expect(actual, message);
    const matchers: RejectionMatchers = {
      rejects: {
        toThrow: async (expected) => {
          await actual.catch(() => {});
          await (expect(actual, message) as RejectionMatchers).rejects.toThrow(
            expected,
          );
        },
      },
    };
    return matchers;
  };
}

export function registerSessionStorageConformance(
  runner: StorageConformanceRunner,
  name: string,
  withWriterClient: WriterClientProvider,
  options: SessionStorageOptions,
): void {
  registerStorageConformance(
    { ...runner, expect: settledFirst(runner.expect) },
    name,
    (use) =>
      withWriterClient(async (client) => {
        await use(await SessionStorage.open(client, options));
      }),
  );
}
