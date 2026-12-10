// A read of part of a stored file: what a request's `Range` header asks for, and what a port
// answers it with. The reads view's two routes serve a sample's aligned reads and the reference
// genome this way (docs/design/access-control.md, "The web tier serves a family's reads to a member
// of the Project").

/** One range of a file's bytes, in the three forms HTTP gives a single range (RFC 9110, 14.1.2).
 *  Offsets count from zero. */
export type ByteRange =
  /** From the byte at `first` to the one at `last`, both included, or to the file's end for null. */
  | { first: number; last: number | null }
  /** The file's last `suffix` bytes. */
  | { suffix: number };

/** As many digits as a number holds exactly. */
const INTEGER = String.raw`\d{1,15}`;
const ONE_RANGE = new RegExp(`^(?:(${INTEGER})-(${INTEGER})?|-(${INTEGER}))$`);

/** What a `Range` header asks for: one range of bytes; "none" for no header and for a unit other
 *  than bytes, which RFC 9110 has a server ignore; "unserved" for a header of bytes that names
 *  several ranges or is malformed. */
export function requestedRange(
  header: string | null,
): ByteRange | "none" | "unserved" {
  if (header === null) return "none";
  const ofBytes = /^bytes=(.*)$/i.exec(header.trim());
  if (ofBytes === null) return "none";
  const one = ONE_RANGE.exec(ofBytes[1]);
  if (one === null) return "unserved";
  const [, first, last, suffix] = one;
  if (first === undefined) return { suffix: Number(suffix) };
  if (last === undefined) return { first: Number(first), last: null };
  if (Number(last) < Number(first)) return "unserved";
  return { first: Number(first), last: Number(last) };
}

/** Where `range` lies in a file of `size` bytes, `end` not included, or null where no byte of the
 *  file lies in it. A range that runs past the file's end stops there. */
function placed(
  range: ByteRange,
  size: number,
): { start: number; end: number } | null {
  if ("suffix" in range) {
    if (range.suffix === 0 || size === 0) return null;
    return { start: Math.max(0, size - range.suffix), end: size };
  }
  if (range.first >= size) return null;
  return {
    start: range.first,
    end: range.last === null ? size : Math.min(range.last + 1, size),
  };
}

/** A browser's read of a stored file a viewer reads in parts. */
export interface RangedRead {
  /** The part asked for, or null for the whole file. */
  range: ByteRange | null;
  /** How many bytes the answered part may hold at most, the whole file's where the whole is
   *  asked for. */
  longest: number;
  /** The caller's request: a lookup behind the read stops when it goes. */
  signal: AbortSignal;
}

/** A part of a stored file. */
export interface FilePart {
  kind: "part";
  /** Where the part lies in the file, `end` not included. */
  start: number;
  end: number;
  /** How many bytes the whole file holds. */
  size: number;
  /** The part's bytes, read from where they are stored as the reader takes them. A read that fails
   *  on the way errors the stream. */
  body: ReadableStream<Uint8Array>;
}

/** What a ranged read is answered with: the part; that no byte of the file lies in the range asked
 *  for; or that the part the range names holds more bytes than the read's `longest`. */
export type RangedBytes =
  | FilePart
  | { kind: "unsatisfiable"; size: number }
  | { kind: "too_long"; longest: number };

/** The part as a `Content-Range` header names it. */
export function contentRange(part: FilePart): string {
  return part.end === part.start
    ? `bytes */${part.size}`
    : `bytes ${part.start}-${part.end - 1}/${part.size}`;
}

/** A stored file as a ranged read needs it: its size, and its bytes from anywhere in it. */
export interface StoredFile {
  readonly size: number;
  /** The bytes from `start` up to, not including, `end`, where `start` is less than `end`. Nothing
   *  is read before the stream's reader asks. */
  read(start: number, end: number): ReadableStream<Uint8Array>;
}

/** The answer to a read of `range` of `file`, or of the whole file for null. `longest` is how many
 *  bytes the answered part may hold at most, or null where a part of any length is answered. It is
 *  held against the part as it lies in the file: a range that runs past the file's end counts with
 *  the bytes the file has for it, and so do an open-ended range, a suffix and the whole file. */
export function rangedBytes(
  file: StoredFile,
  read: { range: ByteRange | null; longest: number | null },
): RangedBytes {
  const part =
    read.range === null
      ? { start: 0, end: file.size }
      : placed(read.range, file.size);
  if (part === null) return { kind: "unsatisfiable", size: file.size };
  if (read.longest !== null && part.end - part.start > read.longest) {
    return { kind: "too_long", longest: read.longest };
  }
  return {
    kind: "part",
    ...part,
    size: file.size,
    body:
      part.end === part.start
        ? new Blob([]).stream()
        : file.read(part.start, part.end),
  };
}
