import { contentDisposition } from "@/server/content-egress";
import type {
  ContentSelector,
  LiteraturePort,
  PaperContent,
} from "@/server/ports";
import { rangedBytes, requestedRange } from "@/server/ranged-read";
import { answeredRead } from "./http";
import { bytesAnswer, unservedRange } from "./ranged";
import type { ReadSubject } from "./read-log";

// How the three paper routes answer with one object of a paper: its bytes, typed and disposed as
// third-party content has to be (server/content-egress.ts), and named by a validator so a browser
// that kept them asks whether they still stand instead of reading them again.

/** `private`: a paper's full text is licensed, so no shared cache keeps it. `no-cache`: a browser
 *  may keep an answer and asks before each use of it, so admission is checked for every use, and
 *  the answer is of the rendering chosen and the PDF revision current at that time. `no-transform`:
 *  the web server compresses a body of a text type unless told not to, and the range and the
 *  validator here are of the bytes as they are stored. */
const CACHE_CONTROL = "private, no-cache, no-transform";

/** Whether an `If-None-Match` header names `etag`, by the weak comparison RFC 9110 gives the
 *  header, or names every representation with `*`. */
function namesIt(ifNoneMatch: string | null, etag: string): boolean {
  if (ifNoneMatch === null) return false;
  return ifNoneMatch
    .split(",")
    .map((tag) => tag.trim())
    .some((tag) => tag === "*" || tag === etag || tag === `W/${etag}`);
}

/** Answer `request` with the object of the paper `docId` that `selector` names, read from
 *  `literature`: 200 with the whole object, or 206 with the one range of bytes the request names,
 *  in any of HTTP's three forms; 304 with no bytes where `If-None-Match` names the object's bytes
 *  as they are now; 416 for a range no byte of the object lies in; 400 for a `Range` header of
 *  bytes that names several ranges or is malformed. A range that comes with an `If-Range` naming
 *  other bytes than these is answered with the whole object. No byte is read from where the object
 *  is stored for an answer that carries none. A read that fails is answered as `answeredRead`
 *  answers it, and its line in the log names the paper and the object. */
export function servedPaperContent(
  request: Request,
  literature: LiteraturePort,
  docId: string,
  selector: ContentSelector,
): Promise<Response> {
  const subject = {
    paperId: docId,
    content: selector.kind,
    ...(selector.kind === "file" ? { fileName: selector.name } : {}),
  };
  return answeredRead(
    subject,
    request.signal,
    () => literature.readContent(docId, selector, request.signal),
    (content) => contentAnswer(request, content, subject),
  );
}

function contentAnswer(
  request: Request,
  content: PaperContent,
  subject: ReadSubject,
): Response {
  const etag = `"${content.version}"`;
  const standing = { "cache-control": CACHE_CONTROL, etag };
  if (namesIt(request.headers.get("if-none-match"), etag)) {
    return new Response(null, { status: 304, headers: standing });
  }
  const asked = requestedRange(request.headers.get("range"));
  if (asked === "unserved") return unservedRange(standing);
  const ifRange = request.headers.get("if-range");
  // A date in `If-Range` names no bytes of these: no answer here carries `Last-Modified`.
  const range =
    asked === "none" || (ifRange !== null && ifRange.trim() !== etag)
      ? null
      : asked;
  const disposition = contentDisposition(
    content.mediaType,
    content.downloadName,
  );
  return bytesAnswer(
    // No cap on a part: the pane's viewers read a paper's object whole.
    rangedBytes(content.file, { range, longest: null }),
    range !== null,
    standing,
    {
      "content-type": content.mediaType,
      ...(disposition === undefined
        ? {}
        : { "content-disposition": disposition }),
    },
    subject,
  );
}
