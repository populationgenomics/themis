import type { ConversationId } from "@themis/session-storage/transcript";
import { hasSessionStorage } from "@/lib/harness";
import type { Analysis } from "@/models/workbench";
import { NoSessionStorageError, ResourceNotFoundError } from "../errors";

// What both backends hold a caller to before they read or write a conversation: the Analysis has
// session storage, and a thread id is of the form that names a conversation in it.

/** A sub-agent's thread id is the id of its conversation in session storage, in decimal. */
const THREAD_ID = /^[1-9][0-9]{0,15}$/;

/** The root conversation's id, which the agent loop's library fixes. It is the coordinator's, and
 *  no sub-agent's. */
const ROOT_THREAD_ID = "1";

/** What each call says of an Analysis that has no session storage. The curator reads it. */
export const NO_CONVERSATION = {
  thread:
    "this Analysis's conversation is not kept in the workbench, so it has no sub-agent conversations here",
  steer:
    "this Analysis's conversation is not kept in the workbench, so it takes no messages from here",
  interrupt:
    "this Analysis's conversation is not kept in the workbench, so it cannot be stopped from here",
  stored:
    "this Analysis's conversation is not kept in the workbench, so it has no stored records here",
} as const;

/** Refuse a call that needs the conversation of an Analysis which has no session storage. */
export function requireSessionStorage(
  analysis: Analysis,
  message: string,
): void {
  if (!hasSessionStorage(analysis.sessionId)) {
    throw new NoSessionStorageError(message);
  }
}

/** The conversation that a thread id names. Raises `ResourceNotFoundError` for an id of another
 *  form, which names no conversation of any Analysis, and for the coordinator's own conversation,
 *  which is no thread. */
export function threadConversation(threadId: string): ConversationId {
  const id = Number(threadId);
  // A record id is at most the largest integer that a JavaScript number holds exactly.
  if (
    !THREAD_ID.test(threadId) ||
    threadId === ROOT_THREAD_ID ||
    !Number.isSafeInteger(id)
  ) {
    throw new ResourceNotFoundError(`not a thread id: ${threadId}`);
  }
  return id as ConversationId;
}
