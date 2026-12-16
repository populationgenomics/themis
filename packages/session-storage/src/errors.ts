/** The errors of this package's own. A status that the service wrote reaches the caller as the `ConnectError` it is. */

/**
 * The service refused a commit because the caller's lease epoch or sequence number is not the
 * session's: another writer has written to the session. That writer is another worker, or a storage
 * of this worker that was closed while a commit of its own was still on the way. Nothing of the
 * refused rpc was stored. The storage accepts no further commit, and its process has to stop
 * without reopening the session.
 */
export class WriterReplaced extends Error {
  constructor(cause: unknown) {
    super(
      "The session store refused the commit: another writer holds the session",
      { cause },
    );
    this.name = "WriterReplaced";
  }
}

/**
 * A call kept failing without an answer from the service until the retries ran out. For a commit
 * the outcome is unknown: the last attempt may have been stored, and it may still arrive. A storage
 * that is opened on the session afterwards sends its commits under tokens of their own, so the
 * service takes none of them for a retry of that attempt.
 */
export class SessionStoreUnreachable extends Error {
  constructor(rpc: string, attempts: number, cause: unknown) {
    super(`The session store did not answer ${rpc} in ${attempts} attempts`, {
      cause,
    });
    this.name = "SessionStoreUnreachable";
  }
}

/**
 * A reply that cannot be read: one that the service's contract does not allow, such as a page that
 * announces more and holds nothing, or a stored row that no harness of this format writes.
 */
export class MalformedReply extends Error {
  constructor(message: string) {
    super(message);
    this.name = "MalformedReply";
  }
}

/** The session was written by a harness whose storage format is newer than this package's. */
export class StorageFormatTooNew extends Error {
  readonly stored: number;
  readonly supported: number;

  constructor(stored: number, supported: number) {
    super(
      `The session has storage format ${stored}; this build reads up to format ${supported}`,
    );
    this.name = "StorageFormatTooNew";
    this.stored = stored;
    this.supported = supported;
  }
}
