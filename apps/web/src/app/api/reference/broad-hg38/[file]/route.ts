import { referenceGenomeContext } from "@/server/context";
import { ResourceNotFoundError } from "@/server/errors";
import type { ReferenceFile } from "@/server/ports";
import { run } from "../../../_lib/http";
import { servedRange } from "../../../_lib/ranged";

export { refusedHead as HEAD } from "../../../_lib/ranged";

const FILES: Readonly<Record<string, ReferenceFile>> = {
  "genome.fa": "sequence",
  "genome.fa.fai": "index",
};

/** GET /api/reference/broad-hg38/[file] — a range of the reference genome the deployment's reads
 *  are aligned to, `genome.fa` or `genome.fa.fai`, for the reads view. Admission only: the genome is
 *  public data. The bytes are streamed from the resources bucket (live) or computed by the fixture.
 *  The sequence is served in ranges alone, since the whole genome is too large to pass through the
 *  web service, and a range longer than the routes' cap is refused; its index is small, and is
 *  served whole too, where it is no longer than the cap. NOT_FOUND for any other file name. A read
 *  that is served is not logged; one that storage fails is, as one line that names the file. */
export async function GET(
  request: Request,
  ctx: { params: Promise<{ file: string }> },
): Promise<Response> {
  return run(async () => {
    const { referenceGenome } = await referenceGenomeContext(request);
    const { file } = await ctx.params;
    if (!Object.hasOwn(FILES, file)) {
      throw new ResourceNotFoundError(`the reference genome has no ${file}`);
    }
    const referenceFile = FILES[file];
    return servedRange(
      request,
      {
        whole: referenceFile === "index" ? "served" : "refused",
        // Public data, so a browser may keep an answer; it asks again before it uses one.
        cacheControl: "private, no-cache",
      },
      { reference: "broad-hg38", file: referenceFile },
      (read) => referenceGenome.readReference(referenceFile, read),
    );
  });
}
