import type { StoredFile } from "../../ranged-read";

// A file the fixture holds in memory or computes, as a route reads a stored one: in parts, chunk
// by chunk.

/** How many bytes one chunk of a streamed body holds. */
const CHUNK_BYTES = 256 * 1024;

/** A file of `size` bytes whose `bytes` are had for any stretch of it, from `start` up to, not
 *  including, `end`. A read takes them chunk by chunk as its reader asks. */
export function storedFile(
  size: number,
  bytes: (start: number, end: number) => Uint8Array,
): StoredFile {
  return {
    size,
    read(start, end) {
      let next = start;
      return new ReadableStream<Uint8Array>({
        pull(controller) {
          if (next >= end) {
            controller.close();
            return;
          }
          const until = Math.min(end, next + CHUNK_BYTES);
          controller.enqueue(bytes(next, until));
          next = until;
        },
      });
    },
  };
}
