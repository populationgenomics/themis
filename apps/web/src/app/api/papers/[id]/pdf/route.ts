import { literatureContext } from "@/server/context";
import { run } from "../../../_lib/http";
import { servedPaperContent } from "../../../_lib/paper-content";

export { refusedHead as HEAD } from "../../../_lib/ranged";

/** GET /api/papers/[id]/pdf — the PDF's current revision, or the range of it the request names.
 *  Admission only, on every request. The bytes are streamed from the corpus bucket (live) or from
 *  the fixture's corpus. NOT_FOUND when the paper has no PDF. */
export async function GET(
  request: Request,
  ctx: { params: Promise<{ id: string }> },
): Promise<Response> {
  return run(async () => {
    const { literature } = await literatureContext(request);
    const { id } = await ctx.params;
    return servedPaperContent(request, literature, id, { kind: "pdf" });
  });
}
