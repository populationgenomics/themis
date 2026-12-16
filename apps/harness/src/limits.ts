/**
 * The sizes that keep every message of the harness within the limits of its hatch.
 *
 * The worker's hatch receives a request of at most 4 MiB, gRPC's default, and the harness is built
 * to need no more. The largest thing it stores is an image that a tool returned, so three numbers
 * follow from that limit: how large a stored image may be, how much one `Commit` request carries,
 * and how large a reply the harness accepts.
 */

const MEBIBYTE = 1024 * 1024;

/** The largest request that the worker's hatch receives. */
export const HATCH_REQUEST_LIMIT_BYTES = 4 * MEBIBYTE;

/**
 * The most base64 text of one image in a stored tool result. The image-fitting step scales an
 * image down to it before the result is committed. A commit holds the result's entry once, with
 * its text of up to 100,000 characters (`tool_calls.RESULT_TEXT_LIMIT` in the worker), so half of
 * the hatch's limit leaves the other half for that text and for the records beside the entry.
 */
export const STORED_IMAGE_BASE64_LIMIT_BYTES = 2 * MEBIBYTE;

/**
 * The most bytes of row changes in one `Commit` request. The storage package sends a group of
 * commits above it as several requests, and a single commit above it alone. A request adds its
 * token and its counters to the row changes, so the budget stays a mebibyte under the hatch's
 * limit, and it is above the largest single commit, which is a result with one fitted image.
 */
export const COMMIT_BYTE_BUDGET = 3 * MEBIBYTE;

/**
 * The largest reply that the harness accepts on its hatch, which is its own client's setting: gRPC
 * bounds a reply at its receiver. It is the size that the worker states for this client
 * (`harness_hatch.MAX_MESSAGE_BYTES`), which is also the largest reply that the worker takes from
 * the session store and passes on. The largest replies are a tool's result, which the worker
 * bounds at 4 MiB of image bytes and 100,000 characters of text
 * (`tool_calls.RESULT_IMAGE_LIMIT_BYTES`, `RESULT_TEXT_LIMIT`), and a page of the session store.
 */
export const HATCH_REPLY_LIMIT_BYTES = 16 * MEBIBYTE;

/**
 * The bound of the text of one tool result, as the worker sends it: 100,000 characters
 * (`tool_calls.RESULT_TEXT_LIMIT`), which are at most four bytes each in UTF-8 and at most as many
 * lines. The worker keeps the head and the tail of a longer text. Pi cuts a result's text to its
 * tool's output limits, so each tool's limits are set to this bound and Pi cuts nothing further.
 */
export const TOOL_RESULT_TEXT_LIMIT = {
  maxBytes: 4 * 100_000,
  maxLines: 100_000,
} as const;
