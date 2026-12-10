import { ApiError } from "@google-cloud/storage";
import type { ObjectStorage, StoredObject } from "./stored-file";

/** The storage client's own error for an answer of the HTTP status `code` whose body lists one
 *  error, of `reason` and `message`. Shaped as the client builds it from storage's response: the
 *  error holds the listed errors and the whole response, with its headers and its body. */
export function storageError(
  code: number,
  reason: string,
  message: string,
): ApiError {
  const errors = [{ message, domain: "global", reason }];
  return Object.assign(new ApiError(message), {
    code,
    errors,
    response: {
      statusCode: code,
      headers: {
        "content-type": "application/json; charset=UTF-8",
        "x-guploader-uploadid": "tst-upload-0417",
      },
      body: JSON.stringify({ error: { code, message, errors } }),
    },
  });
}

/** Storage that holds one generation of each of `objects`, by `bucket/object`, and answers for any
 *  other object, and for any other generation, as Cloud Storage's client does: with its error for
 *  a 404. */
export class FakeObjectStorage implements ObjectStorage {
  /** Every object that was asked about, as `bucket/object`, in the order of asking. */
  readonly asked: string[] = [];

  constructor(
    private readonly objects: ReadonlyMap<string, Uint8Array>,
    private readonly generation: string = "1764720000000001",
  ) {}

  async describe(
    bucket: string,
    object: string,
  ): Promise<{ size: number; generation: string }> {
    this.asked.push(`${bucket}/${object}`);
    return {
      size: this.held(bucket, object).length,
      generation: this.generation,
    };
  }

  async *bytes(
    of: StoredObject,
    start: number,
    end: number,
  ): AsyncGenerator<Uint8Array> {
    if (of.generation !== this.generation) {
      throw storageError(404, "notFound", "No such object");
    }
    yield this.held(of.bucket, of.object).subarray(start, end);
  }

  private held(bucket: string, object: string): Uint8Array {
    const bytes = this.objects.get(`${bucket}/${object}`);
    if (bytes === undefined) {
      throw storageError(
        404,
        "notFound",
        `No such object: ${bucket}/${object}`,
      );
    }
    return bytes;
  }
}
