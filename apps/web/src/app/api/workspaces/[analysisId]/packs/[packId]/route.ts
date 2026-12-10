import { userContext } from "@/server/context";
import { answeredRead, run } from "../../../../_lib/http";
import { unsizedAnswer } from "../../../../_lib/ranged";

export { refusedHead as HEAD } from "../../../../_lib/ranged";

/** `private`: the answer depends on the caller's membership, so no shared cache keeps it.
 *  `no-store`: the browser's copy of the repository is the cache, and every download of a pack
 *  passes the membership check (docs/design/workbench-workspace.md). */
const CACHE_CONTROL = "private, no-store";

const MEDIA_TYPE = "application/x-git-packed-objects";

/** GET /api/workspaces/[analysisId]/packs/[packId] — one pack of the Analysis's workspace repository,
 *  streamed to the browser's copy of it (docs/design/workbench-workspace.md). Membership-scoped like
 *  every point access, on every request: NOT_FOUND for an Analysis outside the caller's Projects and
 *  for a pack its repository does not hold. The stream stops when the request goes. The pack is
 *  served whole, whatever its length and whatever range the request names: the copy indexes a pack
 *  whole and checks the digest of all its bytes. No answer of a route that serves stored bytes
 *  states a length, so the copy checks the bytes it reads against the size the pack listing
 *  declared. A pack that the sheaf service fails,
 *  before its first byte or after it, is logged as one line: who asked, for which pack of which
 *  Analysis. A request that its caller abandoned writes none. */
export async function GET(
  request: Request,
  ctx: { params: Promise<{ analysisId: string; packId: string }> },
): Promise<Response> {
  return run(async () => {
    const { userEmail, backend } = await userContext(request.headers);
    const { analysisId, packId } = await ctx.params;
    const subject = { caller: userEmail, analysisId, packId };
    return answeredRead(
      subject,
      request.signal,
      () => backend.readWorkspacePack(analysisId, packId, request.signal),
      (pack) =>
        unsizedAnswer(
          pack,
          { "cache-control": CACHE_CONTROL },
          { "content-type": MEDIA_TYPE },
          {
            message: "the relay of a pack broke off after the answer began",
            subject,
            signal: request.signal,
          },
        ),
    );
  });
}
