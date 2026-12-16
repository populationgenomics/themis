/**
 * The image processor behind Pi's image-fitting step: `@earendil-works/pi-images`, a WebAssembly
 * library, compiled from the copy of its module that the build embeds. A single executable has no
 * installed package to read the module from.
 */

import { createPiImages } from "@earendil-works/pi-durable/images/pi-images";
import type { ImageProcessor } from "@earendil-works/pi-durable/tools";
import modulePath from "@earendil-works/pi-images/pi-images.wasm" with {
  type: "file",
};

export async function imageProcessor(): Promise<ImageProcessor> {
  const bytes = await Bun.file(modulePath).arrayBuffer();
  return createPiImages(await WebAssembly.compile(bytes));
}
