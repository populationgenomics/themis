// Where an Analysis's conversation is kept, read off the form of the session id its row carries
// (docs/design/conversation-view.md, "An Analysis without session storage"). The web tier mints
// the id of an Analysis whose agent loop runs on the platform, and the conversation of such an
// Analysis is in session storage, which the workbench reads and steers. An Analysis with an id of
// one of the two other known forms has a working document and no conversation here.

/** The prefix of a session id that the web tier mints. */
const MINTED_PREFIX = "ths_";

/** The prefix of a session id that Anthropic's Managed Agents service assigned. */
const HOSTED_SESSION_PREFIX = "sesn_";

/** The prefix of a session id whose run a tool drove outside the workbench (tools/pi_analysis.py). */
export const UNMANAGED_SESSION_PREFIX = "pi_";

const MINTED = /^ths_[0-9a-f]{32}$/;

/** The session id for a new Analysis, from a UUID. One component of a git ref name, as the worker
 *  keeps refs under it. */
export function mintedSessionId(uuid: string): string {
  const id = `${MINTED_PREFIX}${uuid.replaceAll("-", "")}`;
  if (!MINTED.test(id)) throw new Error(`not a UUID: ${JSON.stringify(uuid)}`);
  return id;
}

/** Whether the web tier minted this session id. */
export function isMintedSessionId(sessionId: string): boolean {
  return MINTED.test(sessionId);
}

/** Whether the Analysis's conversation is in session storage. An id of a form that is not
 *  recognised reads as one that is, so a surprise surfaces as a failed read and not as an Analysis
 *  with nothing to say. */
export function hasSessionStorage(sessionId: string): boolean {
  return (
    !sessionId.startsWith(HOSTED_SESSION_PREFIX) &&
    !sessionId.startsWith(UNMANAGED_SESSION_PREFIX)
  );
}
