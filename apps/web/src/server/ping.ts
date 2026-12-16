import { pingAccount } from "./adapters";
import { getGate } from "./admission";
import { NotAdmittedError } from "./errors";
import type { UserIdentity } from "./identity";
import type { AuthHealthPort } from "./ports";

// The scheduled ping (docs/design/infrastructure.md, "A ping keeps the web app and the auth service
// in memory"). Cloud Scheduler calls `PING_PATH` every five minutes through the load balancer and
// IAP, as a service account that exists for nothing else. Serving the request keeps this instance
// in memory, and the health check it sends the auth service keeps one there. The path admits that
// one account: the ACL lists no service account, so the access answer that admits every other path
// would refuse it, and anyone the ACL does list has no business here.

/** The path the ping is served at; infra/themis_infra/ping.py schedules the request to it. */
export const PING_PATH = "/api/ping";

/** What the ping's path consults and calls. */
export interface PingGate {
  readonly identity: UserIdentity;
  /** The email of the account the ping is sent as, lowercase. */
  readonly account: string;
  readonly auth: AuthHealthPort;
}

/** Authenticate the request and require its caller to be the ping account. Raises
 *  `UnauthenticatedError` for a request with no verifiable credential and `NotAdmittedError` for
 *  any other caller, a person the ACL admits included. */
export async function admitPing(
  headers: Headers,
  gate: PingGate,
): Promise<void> {
  const caller = await gate.identity.authenticate(headers);
  if (caller.email !== gate.account) {
    throw new NotAdmittedError("the caller is not the ping account");
  }
}

/** Serve one ping: admit its caller, then send the auth service a health check. A check the auth
 *  service fails or does not answer propagates, so the schedule records the ping as failed. */
export async function servePing(
  headers: Headers,
  gate: PingGate,
): Promise<void> {
  await admitPing(headers, gate);
  await gate.auth.checkHealth();
}

type EnvLike = Record<string, string | undefined>;

/** The ping's gate, taken from the process-wide admission gate: the two verify callers against one
 *  set of IAP's keys, and the ping's health check keeps the connection and the ID token that a
 *  person's request to the auth service then finds ready. Raises when the deployment states no ping
 *  account. */
export function getPingGate(env: EnvLike = process.env): PingGate {
  const gate = getGate(env);
  return {
    identity: gate.identity,
    account: pingAccount(env),
    auth: gate.access,
  };
}
