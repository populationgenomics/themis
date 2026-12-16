/**
 * How a call to the session store is retried. Pi Durable treats every error of its storage as
 * fatal, so a transient fault has to be absorbed here.
 *
 * The service marks a status that it wrote itself (`themis/common/authored_status.py`). A marked
 * status is the service's answer and is final. A failure without the mark is a fault, of what lies
 * between the caller and the service or of the service's database, and the call is sent again.
 * Every rpc of the port is safe to repeat: the reads change nothing, and the service answers the
 * retry of a commit that it stored with success and writes nothing. It recognises the retry by the
 * token of the request.
 */

import { type CallOptions, ConnectError } from "@connectrpc/connect";
import { SessionStoreUnreachable } from "./errors";

/** The trailer that marks a status as written by the service. */
export const AUTHORED_STATUS_METADATA = "x-themis-status-authored";

export type RetryPolicy = {
  /** The most attempts for one call, the first included. */
  readonly attempts: number;
  /** The deadline of one attempt. */
  readonly attemptTimeoutMs: number;
  /** The wait before the second attempt. It doubles for each later one, up to `maxDelayMs`. */
  readonly initialDelayMs: number;
  readonly maxDelayMs: number;
};

export const DEFAULT_RETRY_POLICY: RetryPolicy = {
  attempts: 6,
  attemptTimeoutMs: 30_000,
  initialDelayMs: 250,
  maxDelayMs: 4_000,
};

export type CallEnvironment = {
  readonly retry: RetryPolicy;
  sleep(ms: number): Promise<void>;
  /** A number in [0, 1), for the jitter of a wait. */
  random(): number;
};

export function isAuthored(error: ConnectError): boolean {
  return error.metadata.has(AUTHORED_STATUS_METADATA);
}

/**
 * Run one rpc until the service answers it. `attempt` sends the call once, and `rpc` is its name
 * for the error. A call that `signal` aborted is not retried. Rejects with the `ConnectError` of
 * the service's own status or of the caller's cancellation, and with `SessionStoreUnreachable`
 * when every attempt failed without an answer from the service.
 */
export async function callUntilAnswered<T>(
  rpc: string,
  attempt: (options: CallOptions) => Promise<T>,
  environment: CallEnvironment,
  signal?: AbortSignal,
): Promise<T> {
  const { retry } = environment;
  for (let made = 1; ; made++) {
    try {
      return await attempt({ timeoutMs: retry.attemptTimeoutMs, signal });
    } catch (error) {
      if (!(error instanceof ConnectError)) throw error;
      if (isAuthored(error) || signal?.aborted) throw error;
      if (made >= retry.attempts) {
        throw new SessionStoreUnreachable(rpc, made, error);
      }
      const ceiling = Math.min(
        retry.maxDelayMs,
        retry.initialDelayMs * 2 ** (made - 1),
      );
      await environment.sleep(ceiling * (0.5 + environment.random() / 2));
    }
  }
}
