/** A PNG for the tests of images, built here so that no image file is committed. */

import { crc32, deflateSync } from "node:zlib";

function chunk(type: string, data: Uint8Array): Uint8Array {
  const body = new Uint8Array(4 + data.length);
  body.set(new TextEncoder().encode(type));
  body.set(data, 4);
  const framed = new Uint8Array(8 + data.length + 4);
  const view = new DataView(framed.buffer);
  view.setUint32(0, data.length);
  framed.set(body, 4);
  view.setUint32(8 + data.length, crc32(body));
  return framed;
}

/**
 * An 8-bit RGB image of `width` by `height` pixels of noise, stored without compression, so the
 * file is a little over three bytes for each pixel and no encoder makes it much smaller. The noise
 * is the same on every run.
 */
export function noisePng(width: number, height: number): Uint8Array {
  const row = 1 + 3 * width;
  const raw = new Uint8Array(height * row);
  let state = 0x2545f491;
  for (let index = 0; index < raw.length; index++) {
    // A filter byte of 0 opens each row.
    if (index % row === 0) continue;
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    raw[index] = state >>> 24;
  }
  const header = new Uint8Array(13);
  const view = new DataView(header.buffer);
  view.setUint32(0, width);
  view.setUint32(4, height);
  header.set([8, 2, 0, 0, 0], 8);
  const parts = [
    Uint8Array.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", header),
    chunk("IDAT", deflateSync(raw, { level: 0 })),
    chunk("IEND", new Uint8Array()),
  ];
  const png = new Uint8Array(
    parts.reduce((length, part) => length + part.length, 0),
  );
  let offset = 0;
  for (const part of parts) {
    png.set(part, offset);
    offset += part.length;
  }
  return png;
}
