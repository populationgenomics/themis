/**
 * The storage format: the version of what this package writes into a session and can read back.
 *
 * A worker states it when it takes the writer lease (`TakeLeaseRequest.storage_format`), and the
 * service then refuses the lease to a worker with a lower one. A reader refuses a session whose
 * format is higher than its own (`transcript.ts`).
 *
 * The format rises whenever a session written by this build could not be read by the build before
 * it. That can come from this package's mapping, and from the library, whose record and document
 * shapes are stored as they are. An upgrade of the library therefore has to decide whether the
 * format rises, and the test beside this module fails until `PI_DURABLE_VERSION` names the
 * installed version.
 */
export const STORAGE_FORMAT = 2;

/** The version of `@earendil-works/pi-durable` whose records `STORAGE_FORMAT` stands for. */
export const PI_DURABLE_VERSION = "1.11.0";
