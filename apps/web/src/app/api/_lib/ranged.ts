import { NextResponse } from "next/server";
import {
  contentRange,
  type FilePart,
  type RangedBytes,
  type RangedRead,
  requestedRange,
} from "@/server/ranged-read";
import { answeredRead } from "./http";
import { logFailedRead, type ReadSubject } from "./read-log";

// How a route answers a read of a stored file with the file's bytes: a sample's aligned reads, the
// reference genome. The route streams the bytes itself, so the browser reads from the app's own
// origin and from nowhere else.

/** Bytes a viewer reads in parts and never renders. */
const MEDIA_TYPE = "application/octet-stream";

/** How many bytes one answer of `servedRange` carries at most, a part or a whole file: 32 MiB. A
 *  viewer's largest read is one slice of a CRAM, or the stretch of the genome one slice is aligned
 *  to, and neither file format bounds it. An index, which a viewer reads whole, is far smaller.
 *  docs/design/access-control.md derives the value. */
export const LONGEST_PART = 32 * 1024 * 1024;

/** How one file is served. */
export interface RangedFile {
  /** What a request without a range is answered with. "refused" is for a file too large to pass
   *  through the web service whole: only parts of it are served. "served" is for an index, whose
   *  whole is an answer like a part, and no longer than `LONGEST_PART` either. */
  whole: "served" | "refused";
  /** The `Cache-Control` of every answer this module composes. */
  cacheControl: string;
}

type HeaderValues = Readonly<Record<string, string>>;

function refusal(
  status: number,
  code: string,
  message: string,
  headers: HeaderValues,
): NextResponse {
  return NextResponse.json({ error: { code, message } }, { status, headers });
}

/** The part's bytes as an answer's body, read from the part as the body's reader asks and never
 *  before. A read that fails on the way is written to the log as one line about `subject`, and
 *  ends the body in an error that holds nothing of the failure. */
function bodyOf(
  part: FilePart,
  subject: ReadSubject,
): ReadableStream<Uint8Array> {
  const reader = part.body.getReader();
  return new ReadableStream<Uint8Array>(
    {
      async pull(controller) {
        const next = await reader.read().catch((error: unknown) => {
          logFailedRead(
            "ERROR",
            "the read from storage broke off after the answer began",
            subject,
            error,
            part,
          );
          // The framework ends a response whose body errors with an error of this name and logs
          // nothing; an error of any other name it logs whole, with what caused it.
          throw new DOMException(
            "the read from storage broke off",
            "AbortError",
          );
        });
        if (next.done) controller.close();
        else controller.enqueue(next.value);
      },
      cancel: (reason) => reader.cancel(reason),
    },
    // Without a queue of its own, the body asks the part for nothing until a reader asks.
    { highWaterMark: 0 },
  );
}

/** Answer `request` with what `read` gives for the range it asks for: 206 with the part and its
 *  `Content-Range` for one range of bytes, in any of HTTP's three forms; 200 with the whole file for
 *  a request without one, where the file is served whole; 416 with the file's size for a range no
 *  byte of the file lies in. A `Range` header of bytes that names several ranges or is malformed is
 *  answered 400, as RFC 9110 lets a server reject it, and so is a request without a range for a file
 *  that is not served whole; `read` is not called for either. A range whose part is longer than
 *  `LONGEST_PART` is answered 400 too, and so is a request without a range for a file that is served
 *  whole and holds more than that: where a file lies is a record's to say, and a faulty record can
 *  name any object. An answer with bytes states no length. Its body is read from the part's stream
 *  as it is taken: nothing of it is held here, and a read that fails on the way ends the response
 *  where it stands, with one line about `subject` in the log. A `read` that fails is answered as
 *  `answeredRead` answers it, and its line in the log is about `subject`. */
export async function servedRange(
  request: Request,
  file: RangedFile,
  subject: ReadSubject,
  read: (read: RangedRead) => Promise<RangedBytes>,
): Promise<Response> {
  const cache = { "cache-control": file.cacheControl };
  const asked = requestedRange(request.headers.get("range"));
  if (asked === "unserved") {
    return refusal(
      400,
      "invalid_argument",
      "the Range header has to name one range of bytes",
      cache,
    );
  }
  if (asked === "none" && file.whole === "refused") {
    return refusal(
      400,
      "invalid_argument",
      "this file is served in parts only: the request has to carry a Range header",
      cache,
    );
  }
  return answeredRead(
    subject,
    request.signal,
    () =>
      read({
        range: asked === "none" ? null : asked,
        longest: LONGEST_PART,
        signal: request.signal,
      }),
    (bytes) => {
      if (bytes.kind === "unsatisfiable") {
        return refusal(
          416,
          "out_of_range",
          "the range lies past the end of the file",
          {
            ...cache,
            "accept-ranges": "bytes",
            "content-range": `bytes */${bytes.size}`,
          },
        );
      }
      if (bytes.kind === "too_long") {
        // 400 and not 416: a viewer takes a 416 to mean that it read past the file's end.
        return refusal(
          400,
          "invalid_argument",
          `this file is served in parts of at most ${bytes.longest} bytes: ${asked === "none" ? "the whole file" : "the range asked for"} is longer`,
          cache,
        );
      }
      // No `Content-Length`: the framework sends a route handler's answer in chunks and drops a
      // stated length, so none would reach the browser.
      return new Response(bodyOf(bytes, subject), {
        status: asked === "none" ? 200 : 206,
        headers: {
          ...cache,
          "content-type": MEDIA_TYPE,
          "x-content-type-options": "nosniff",
          "accept-ranges": "bytes",
          ...(asked === "none" ? {} : { "content-range": contentRange(bytes) }),
        },
      });
    },
  );
}

/** The answer to a HEAD of a route that serves a stored file: 405. The framework answers a HEAD
 *  with the route's GET where the route has no HEAD of its own, which would look the file up and
 *  log a read of bytes that are never sent. No viewer these routes serve sends one. */
export function refusedHead(): Response {
  return new Response(null, { status: 405, headers: { allow: "GET" } });
}
