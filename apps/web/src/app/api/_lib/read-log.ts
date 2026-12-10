import {
  isLiteratureUnavailableError,
  isRegistryFaultError,
  isRegistryUnavailableError,
  isStorageMissingError,
  isStorageRefusedError,
  isStorageUnavailableError,
  isWorkspaceUnavailableError,
} from "@/server/errors";
import { contentRange, type FilePart } from "@/server/ranged-read";

// What the routes that serve a stored file write to the log: one line for a read that was served,
// and one for a read that failed. A line is one JSON object, which the deployment's log takes as
// one entry with the object's `severity` and `message`.

/** What a line names of the request it is about: the same fields on the line of a read that was
 *  served and on the line of one that failed. Where the file lies in storage is no field of it. */
export type ReadSubject = Readonly<Record<string, string>>;

/** How a failed read counts. "ERROR": the web service, storage or a service behind the read
 *  failed, and the route answers 5xx. "WARNING": a record names what is not there or breaks a
 *  rule, and the route answers 4xx. */
export type FailureSeverity = "WARNING" | "ERROR";

type Severity = "INFO" | FailureSeverity;

const WRITERS: Readonly<Record<Severity, (line: string) => void>> = {
  INFO: (line) => console.info(line),
  WARNING: (line) => console.warn(line),
  ERROR: (line) => console.error(line),
};

function write(
  severity: Severity,
  message: string,
  subject: ReadSubject,
  part: FilePart | null,
  told: Readonly<Record<string, string | number | undefined>>,
): void {
  WRITERS[severity](
    JSON.stringify({
      severity,
      message,
      ...subject,
      ...(part === null ? {} : { range: contentRange(part) }),
      ...told,
    }),
  );
}

/** What a line tells of `error`. Of a failure of storage: the class of the error, the status
 *  storage answered with, the code for why, and the deadline that ran out. The storage client's
 *  own error is not held by an error of ours, so nothing of it can be told. Of a failure of the
 *  registry or of the evidence service: the class and the message, which is the answering
 *  service's own. Of a failure of the sheaf service: the class and the status code of its answer.
 *  Of any other error, which no route expects: the class, the message and the stack, as text. */
function toldOf(
  error: unknown,
): Readonly<Record<string, string | number | undefined>> {
  if (
    isStorageMissingError(error) ||
    isStorageRefusedError(error) ||
    isStorageUnavailableError(error)
  ) {
    return {
      error: error.name,
      storageStatus: error.fault.status,
      storageReason: error.fault.reason,
      deadlineMs: error.fault.deadlineMs,
    };
  }
  if (
    isRegistryFaultError(error) ||
    isRegistryUnavailableError(error) ||
    isLiteratureUnavailableError(error)
  ) {
    return { error: error.name, detail: error.message };
  }
  if (isWorkspaceUnavailableError(error)) {
    return { error: error.name, sheafCode: error.code };
  }
  if (error instanceof Error) {
    return { error: error.name, detail: error.message, stack: error.stack };
  }
  return { error: typeof error, detail: String(error) };
}

/** Write the line of a read that was served: `message`, the subject and the bytes of `part`. */
export function logServedRead(
  message: string,
  subject: ReadSubject,
  part: FilePart,
): void {
  write("INFO", message, subject, part, {});
}

/** Write the line of a read that failed: `message`, the subject, the bytes of `part` where the
 *  answer had begun with one, and what `toldOf` tells of `error`. One line, whatever `error`
 *  holds. */
export function logFailedRead(
  severity: FailureSeverity,
  message: string,
  subject: ReadSubject,
  error: unknown,
  part: FilePart | null,
): void {
  write(severity, message, subject, part, toldOf(error));
}
