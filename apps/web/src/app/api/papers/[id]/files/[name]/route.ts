import { literatureContext } from "@/server/context";
import { run } from "../../../../_lib/http";
import { servedPaperContent } from "../../../../_lib/paper-content";

export { refusedHead as HEAD } from "../../../../_lib/ranged";

/** GET /api/papers/[id]/files/[name] — an associated file (a figure the markdown references, or a
 *  supplementary file), or the range of it the request names. Admission only, on every request.
 *  The bytes are streamed from the corpus bucket (live) or from the fixture's corpus. Disposition
 *  follows the media type, not the file's role: anything off the inline allowlist is a forced
 *  download, the rest render inline. NOT_FOUND for an unknown file. */
export async function GET(
  request: Request,
  ctx: { params: Promise<{ id: string; name: string }> },
): Promise<Response> {
  return run(async () => {
    const { literature } = await literatureContext(request);
    const { id, name } = await ctx.params;
    return servedPaperContent(request, literature, id, { kind: "file", name });
  });
}
