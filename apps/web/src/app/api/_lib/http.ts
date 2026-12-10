import { NextResponse } from "next/server";
import {
  isLiteratureUnavailableError,
  isNotAdmittedError,
  isRegistryFaultError,
  isRegistryUnavailableError,
  isResourceNotFoundError,
  isStorageMissingError,
  isStorageRefusedError,
  isStorageUnavailableError,
  isUnauthenticatedError,
  isWorkspaceUnavailableError,
} from "@/server/errors";
import { logFailedRead, type ReadSubject } from "./read-log";

// The error boundary shared by the routes that serve a stored object: a paper's content, a
// sample's reads, the reference genome, a workspace repository's pack. `run` wraps a route body
// and `answeredRead` the read inside it; `failureAnswer` maps a thrown value to a compact
// `{error:{code,message}}` with the right status, and writes the failure's one line to the log.
// Internal detail never reaches the client. Backend-agnostic: resolving and reading the object is
// a port's job, so this only shapes what a route body *throws*. The routes catch every thrown
// value here, so none reaches the framework, which would log it whole.

/** An error response. No cache keeps one: it is about the caller and the moment, and the good
 *  answer of a route here is a participant's data or licensed text. */
function answer(status: number, code: string, message: string): NextResponse {
  return NextResponse.json(
    { error: { code, message } },
    { status, headers: { "cache-control": "private, no-store" } },
  );
}

function internal(): NextResponse {
  return answer(500, "internal", "internal server error");
}

/** Map a thrown value to a compact JSON error response. `ResourceNotFoundError` and
 *  `StorageMissingError` → 404, `UnauthenticatedError` → 401, `NotAdmittedError` → 403,
 *  `RegistryFaultError` → 409, `RegistryUnavailableError` → 503, `StorageRefusedError` → 502,
 *  `StorageUnavailableError`, `LiteratureUnavailableError` and `WorkspaceUnavailableError` → 503,
 *  then a generic 500. Every message is a fixed sentence for its failure. A failure of the
 *  registry, of the evidence service, of the sheaf service or of storage, and the 500, are written
 *  to the log as one line about `subject`: what the request reads, as far as the route knew when
 *  the value was thrown. */
function failureAnswer(error: unknown, subject: ReadSubject): NextResponse {
  if (isResourceNotFoundError(error)) {
    return answer(404, "not_found", "resource not found");
  }
  if (isUnauthenticatedError(error)) {
    return answer(401, "unauthenticated", "unauthenticated");
  }
  if (isNotAdmittedError(error)) {
    return answer(403, "permission_denied", "not admitted");
  }
  if (isStorageMissingError(error)) {
    // Answered as a file that does not exist; the line tells whoever keeps the record.
    logFailedRead(
      "WARNING",
      "storage holds no object where the file is placed",
      subject,
      error,
      null,
    );
    return answer(404, "not_found", "resource not found");
  }
  if (isRegistryFaultError(error)) {
    // 409: the registry's state stands in the way, and asking again does not change it. The thrown
    // message is the sample metadata service's own text and goes to the log alone.
    logFailedRead(
      "WARNING",
      "the sample registry's record is faulty",
      subject,
      error,
      null,
    );
    return answer(
      409,
      "failed_precondition",
      "the sample registry's record is faulty",
    );
  }
  if (isRegistryUnavailableError(error)) {
    logFailedRead(
      "ERROR",
      "the sample registry gave no answer",
      subject,
      error,
      null,
    );
    return answer(
      503,
      "unavailable",
      "the sample registry gave no usable answer",
    );
  }
  if (isStorageRefusedError(error)) {
    // 502: the web service asked storage as its own account and was refused, which no caller can
    // change. The sentence names the likely cause for whoever operates the deployment.
    logFailedRead(
      "ERROR",
      "storage refused the web service's read",
      subject,
      error,
      null,
    );
    return answer(
      502,
      "storage_refused",
      "storage refused the web service's read: its account most likely lacks the read grant on this storage",
    );
  }
  if (isStorageUnavailableError(error)) {
    logFailedRead(
      "ERROR",
      "storage gave no usable answer",
      subject,
      error,
      null,
    );
    return answer(503, "storage_unavailable", "storage gave no usable answer");
  }
  if (isWorkspaceUnavailableError(error)) {
    logFailedRead(
      "ERROR",
      "the sheaf service gave no usable answer",
      subject,
      error,
      null,
    );
    return answer(
      503,
      "workspace_unavailable",
      "the workspace repository gave no usable answer",
    );
  }
  if (isLiteratureUnavailableError(error)) {
    logFailedRead(
      "ERROR",
      "the evidence service gave no answer",
      subject,
      error,
      null,
    );
    return answer(
      503,
      "evidence_unavailable",
      "the evidence service gave no usable answer",
    );
  }
  logFailedRead("ERROR", "unhandled route error", subject, error, null);
  return internal();
}

/** Run a route body, converting any thrown value into an error response. Keeps each handler to its
 *  happy path. A failure it logs names no subject: a route that reads a stored file makes the read
 *  through `answeredRead`, which names one. */
export async function run(fn: () => Promise<Response>): Promise<Response> {
  try {
    return await fn();
  } catch (error) {
    return failureAnswer(error, {});
  }
}

/** The answer `composed` makes of what `read` gives, or the error response for a `read` that
 *  fails, whose line in the log is about `subject`. A `read` that fails after `signal` aborted is
 *  answered and not logged: the caller went away, and nobody reads the answer. */
export async function answeredRead<T>(
  subject: ReadSubject,
  signal: AbortSignal,
  read: () => Promise<T>,
  composed: (value: T) => Response,
): Promise<Response> {
  let value: T;
  try {
    value = await read();
  } catch (error) {
    if (signal.aborted) return internal();
    return failureAnswer(error, subject);
  }
  return composed(value);
}
