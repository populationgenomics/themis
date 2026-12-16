/**
 * The inbound messages that the web tier stores and the harness takes, as far as
 * `session_store.proto` leaves them to the two (docs/design/session-store.md, "Inbound
 * messages"): the words of an effort level, and the request ids that the web tier appends under.
 *
 * The text of a kickoff or a steer is the user turn as the harness hands it to Pi, unchanged.
 * A kickoff's model id is an id of the deployment's list of models, which both sides read.
 */

import type { MessageInitShape } from "@bufbuild/protobuf";
import { Code, type ConnectError } from "@connectrpc/connect";
import { AUTHORED_STATUS_METADATA } from "./calls";
import type { InboundMessageSchema } from "./gen/themis/rpc/session_store_pb";

/**
 * The effort levels that a kickoff can state, in the provider's words, lowest first. Pi has a
 * thinking level of each name, and the harness maps them one to one.
 */
export const KICKOFF_EFFORT_LEVELS = [
  "low",
  "medium",
  "high",
  "xhigh",
  "max",
] as const;

export type KickoffEffort = (typeof KICKOFF_EFFORT_LEVELS)[number];

export function isKickoffEffort(level: string): level is KickoffEffort {
  return (KICKOFF_EFFORT_LEVELS as readonly string[]).includes(level);
}

type InboundMessageInit = MessageInitShape<typeof InboundMessageSchema>;

/**
 * An Analysis's first message. The web tier states both settings in every kickoff, so no
 * conversation's level is left to what the provider assumes for a model sent alone.
 */
export function kickoffMessage(kickoff: {
  readonly text: string;
  readonly modelId: string;
  readonly effort: KickoffEffort;
}): InboundMessageInit {
  return { message: { case: "kickoff", value: kickoff } };
}

export function steerMessage(text: string): InboundMessageInit {
  return { message: { case: "steer", value: { text } } };
}

export function interruptMessage(): InboundMessageInit {
  return { message: { case: "interrupt", value: {} } };
}

/**
 * The request ids of the web tier's messages. The harness hands a kickoff or a steer to Pi as a
 * submission of the root conversation under the message's request id, and Pi deduplicates a
 * conversation's submissions by request id. Every id below therefore starts with `web:`, and a
 * request id that the harness or a tool makes up for a submission of its own must not.
 */
const WEB_PREFIX = "web:";

/** An Analysis has one kickoff, so appending it again stores nothing. */
export const KICKOFF_REQUEST_ID = `${WEB_PREFIX}kickoff`;

/** The request id of the steer that a browser sent under `turnId`, a UUID of its own making. */
export const steerRequestId = (turnId: string): string =>
  `${WEB_PREFIX}steer:${turnId}`;

/** The request id of one interrupt, from an id that the web tier makes up for it. */
export const interruptRequestId = (interruptId: string): string =>
  `${WEB_PREFIX}interrupt:${interruptId}`;

/**
 * The status code of a failed call where the service wrote the status itself, and undefined for a
 * fault of the path to it. Only a status with the service's mark is its verdict on the request.
 */
export function authoredCode(error: unknown): Code | undefined {
  // By name: a caller's bundler can load a second copy of the Connect runtime, whose errors are
  // no instances of this module's class.
  if (!(error instanceof Error) || error.name !== "ConnectError") {
    return undefined;
  }
  const answer = error as ConnectError;
  return answer.metadata.has(AUTHORED_STATUS_METADATA)
    ? answer.code
    : undefined;
}

/**
 * Whether `AppendInbound` failed with the one status that says the message is stored: the
 * service's own UNAVAILABLE, which it answers when it could not enqueue the wake-up. A repeat of
 * the call with the same request id enqueues again. Without a repeat the session store's sweep
 * starts a worker for the message.
 */
export function storedWithoutWakeUp(error: unknown): boolean {
  return authoredCode(error) === Code.Unavailable;
}
