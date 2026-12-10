import { userContext } from "@/server/context";
import { ResourceNotFoundError } from "@/server/errors";
import { run } from "../../../../_lib/http";
import { servedRange } from "../../../../_lib/ranged";
import { logServedRead } from "../../../../_lib/read-log";

export { refusedHead as HEAD } from "../../../../_lib/ranged";

// `<sample id>.cram` or `<sample id>.cram.crai`, the sample id as `Sample.sample_id` allows it
// (schema/proto/themis/rpc/sample_metadata.proto).
const FILE = /^([A-Za-z0-9_-]{1,64})\.cram(\.crai)?$/;

/** GET /api/analyses/[analysisId]/reads/[file] — a range of the aligned reads of one sample of the
 *  family the Analysis is about, or their index, for the reads view. Membership-scoped like every
 *  point access, on every request, and the Project and the family are the Analysis's own: NOT_FOUND
 *  for an Analysis outside the caller's Projects, one whose scenario names no family, a sample that
 *  is not the family's or has no aligned reads, and a file name of another form. The bytes are
 *  streamed from the Project's dataset storage (live) or from the fixture's files, and are a
 *  participant's, so no cache keeps them. The reads are served in ranges alone, since a whole CRAM
 *  is too large to pass through the web service, and a range longer than the routes' cap is
 *  refused; the index is small, and is served whole too, where it is no longer than the cap. Each
 *  read that is served is logged: who asked, for which file of which sample of which Analysis, and
 *  which bytes. A read that the registry or storage fails is logged as one line with the same
 *  fields. */
export async function GET(
  request: Request,
  ctx: { params: Promise<{ analysisId: string; file: string }> },
): Promise<Response> {
  return run(async () => {
    const { userEmail, backend } = await userContext(request.headers);
    const { analysisId, file } = await ctx.params;
    const named = FILE.exec(file);
    if (named === null) {
      throw new ResourceNotFoundError(`no file of aligned reads is ${file}`);
    }
    const sampleId = named[1];
    const readsFile = named[2] === undefined ? "reads" : "index";
    // Where the file lies in storage is not the caller's to know, and is not logged.
    const subject = {
      caller: userEmail,
      analysisId,
      sampleId,
      file: readsFile,
    };
    return servedRange(
      request,
      {
        whole: readsFile === "index" ? "served" : "refused",
        cacheControl: "private, no-store",
      },
      subject,
      async (read) => {
        const bytes = await backend.readSampleReads(
          analysisId,
          sampleId,
          readsFile,
          read,
        );
        if (bytes.kind === "part") {
          logServedRead("served a sample's aligned reads", subject, bytes);
        }
        return bytes;
      },
    );
  });
}
