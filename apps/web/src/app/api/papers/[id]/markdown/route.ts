import { literatureContext } from "@/server/context";
import { run } from "../../../_lib/http";
import { servedPaperContent } from "../../../_lib/paper-content";

export { refusedHead as HEAD } from "../../../_lib/ranged";

/** GET /api/papers/[id]/markdown — the chosen markdown rendering, or the range of it the request
 *  names. Admission only, on every request. The bytes are streamed from the corpus bucket (live) or
 *  from the fixture's corpus. NOT_FOUND when the paper has no markdown rendering. Figure refs are
 *  resolved to the files route by the renderer, not rewritten here (so `locate` offsets stay stable
 *  against the served text). */
export async function GET(
  request: Request,
  ctx: { params: Promise<{ id: string }> },
): Promise<Response> {
  return run(async () => {
    const { literature } = await literatureContext(request);
    const { id } = await ctx.params;
    return servedPaperContent(request, literature, id, { kind: "markdown" });
  });
}
