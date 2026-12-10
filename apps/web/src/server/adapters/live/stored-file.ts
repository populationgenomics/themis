import { Storage } from "@google-cloud/storage";
import {
  type StorageFault,
  StorageMissingError,
  StorageRefusedError,
  StorageUnavailableError,
} from "../../errors";
import type { StoredFile } from "../../ranged-read";

// A Cloud Storage object as a file the web service reads itself, as its own account, and hands on
// as a stream. Which bucket an object may lie in is for the adapter that names it to bound
// (`reads.ts` pins a Project's dataset storage, `literature.ts` the corpus bucket).

/** One generation of an object. */
export interface StoredObject {
  bucket: string;
  object: string;
  generation: string;
}

/** Whether an object's name is a path of plain segments: none empty, `.` or `..`. The storage
 *  client puts the name into the path of a URL, and whatever resolved `.` and `..` there would read
 *  an object other than the one that was checked, in the worst case one of another bucket. */
export function hasPlainSegments(objectName: string): boolean {
  return objectName
    .split("/")
    .every((segment) => segment !== "" && segment !== "." && segment !== "..");
}

/** The two calls a read makes of Cloud Storage. Each fails as the storage client does. */
export interface ObjectStorage {
  /** The object's size in bytes and its current generation. */
  describe(
    bucket: string,
    object: string,
  ): Promise<{ size: number; generation: string }>;

  /** The object's bytes from `start` up to, not including, `end`, as storage holds them. */
  bytes(
    of: StoredObject,
    start: number,
    end: number,
  ): AsyncIterable<Uint8Array>;
}

/** Cloud Storage through its client library, with the credentials of the account the process runs
 *  as. */
class CloudStorage implements ObjectStorage {
  private storage?: Storage;

  async describe(
    bucket: string,
    object: string,
  ): Promise<{ size: number; generation: string }> {
    const [metadata] = await this.client()
      .bucket(bucket)
      .file(object)
      .getMetadata();
    const size = Number(metadata.size);
    if (
      metadata.size === undefined ||
      !Number.isSafeInteger(size) ||
      size < 0 ||
      metadata.generation === undefined
    ) {
      throw new Error(
        "Cloud Storage described an object without a size or without a generation",
      );
    }
    return { size, generation: String(metadata.generation) };
  }

  bytes(
    of: StoredObject,
    start: number,
    end: number,
  ): AsyncIterable<Uint8Array> {
    return (
      this.client()
        .bucket(of.bucket)
        .file(of.object, { generation: of.generation })
        // `end` is the last byte's offset here. Undecompressed: a range is of the stored bytes.
        .createReadStream({ start, end: end - 1, decompress: false })
    );
  }

  private client(): Storage {
    if (!this.storage) {
      this.storage = new Storage();
    }
    return this.storage;
  }
}

export function createObjectStorage(): ObjectStorage {
  return new CloudStorage();
}

const CODE = /^[A-Za-z0-9_]{1,64}$/;

/** `value` where it is a code: one short word of letters, digits and underscores. */
function code(value: unknown): string | undefined {
  return typeof value === "string" && CODE.test(value) ? value : undefined;
}

/** What an error of ours keeps of a failure of the storage client: the HTTP status where storage
 *  answered with one, and a code for why. For an answer that is the reason of the first error
 *  storage lists in it, and for a call without an answer the system's own code. */
function faultOf(error: unknown): StorageFault {
  if (typeof error !== "object" || error === null || !("code" in error)) {
    return {};
  }
  if (typeof error.code !== "number") return { reason: code(error.code) };
  const listed =
    "errors" in error && Array.isArray(error.errors) ? error.errors : [];
  const first: unknown = listed[0];
  return {
    status: error.code,
    reason:
      typeof first === "object" && first !== null && "reason" in first
        ? code(first.reason)
        : undefined,
  };
}

/** A failure of the storage client to read `what`, as the error a port raises for it. */
function typed(error: unknown, what: string): Error {
  const fault = faultOf(error);
  if (fault.status === 404) {
    return new StorageMissingError(`storage holds no ${what}`, fault);
  }
  if (fault.status === 401 || fault.status === 403) {
    return new StorageRefusedError(
      `storage refused the read of ${what}`,
      fault,
    );
  }
  return new StorageUnavailableError(
    `storage gave no usable answer about ${what}`,
    fault,
  );
}

/** `chunks` as a stream that asks for them as its reader takes them, and for none before. A read
 *  that fails errors the stream with the error `storedFile` raises for the same failure. */
function streamed(
  open: () => AsyncIterable<Uint8Array>,
  what: string,
): ReadableStream<Uint8Array> {
  let chunks: AsyncIterator<Uint8Array> | undefined;
  return new ReadableStream<Uint8Array>(
    {
      async pull(controller) {
        let next: IteratorResult<Uint8Array>;
        try {
          chunks ??= open()[Symbol.asyncIterator]();
          next = await chunks.next();
        } catch (error) {
          throw typed(error, what);
        }
        if (next.done) controller.close();
        else controller.enqueue(next.value);
      },
      async cancel() {
        await chunks?.return?.();
      },
    },
    // Without a queue of its own, the stream opens no read of storage until a reader asks.
    { highWaterMark: 0 },
  );
}

/** A stored file that is one generation of an object. */
export interface StoredGeneration extends StoredFile {
  /** The generation every read of the file is of. An object's bytes never change under one. */
  readonly generation: string;
}

/** How long storage may take to describe an object: as long as the check of the caller may take
 *  (`GET_ACCESS_DEADLINE_MS`), which is the shortest deadline a served read already waits under. */
export const DESCRIBE_DEADLINE_MS = 30_000;

/** How long a read waits for storage to describe an object. */
export interface DescribeWait {
  /** The caller's request: the wait ends when it goes. */
  signal: AbortSignal;
  /** How long storage may take, in milliseconds. */
  deadlineMs: number;
}

/** `answer`, or a rejection with the signal's reason once `signal` aborts. */
function unlessAborted<T>(answer: Promise<T>, signal: AbortSignal): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const abandon = () => reject(signal.reason);
    if (signal.aborted) {
      abandon();
      return;
    }
    signal.addEventListener("abort", abandon, { once: true });
    answer
      .then(resolve, reject)
      .finally(() => signal.removeEventListener("abort", abandon));
  });
}

/** The object as a file to read parts of, at the generation storage holds now, so the size and
 *  every part are of one state of it. `what` names the file in an error's message, in the caller's
 *  own terms.
 *
 *  Raises `StorageMissingError` where storage holds no such object, `StorageRefusedError` where it
 *  refuses the account, and `StorageUnavailableError` for every other failure to describe it,
 *  among them no answer within `wait.deadlineMs`. A wait that the caller's request ends raises the
 *  signal's reason. Nothing is logged here: the route that serves the file knows whose read
 *  failed, and writes the line. */
export async function storedFile(
  storage: ObjectStorage,
  bucket: string,
  object: string,
  what: string,
  wait: DescribeWait,
): Promise<StoredGeneration> {
  const deadline = AbortSignal.timeout(wait.deadlineMs);
  let described: { size: number; generation: string };
  try {
    // The storage client's description takes no signal, so the wait ends here and the call behind
    // it ends in the client's own time.
    described = await unlessAborted(
      storage.describe(bucket, object),
      AbortSignal.any([wait.signal, deadline]),
    );
  } catch (error) {
    if (wait.signal.aborted) throw error;
    if (deadline.aborted) {
      throw new StorageUnavailableError(
        `storage did not describe ${what} within ${wait.deadlineMs} ms`,
        { deadlineMs: wait.deadlineMs },
      );
    }
    throw typed(error, what);
  }
  const of = { bucket, object, generation: described.generation };
  return {
    size: described.size,
    generation: described.generation,
    read: (start, end) => streamed(() => storage.bytes(of, start, end), what),
  };
}
