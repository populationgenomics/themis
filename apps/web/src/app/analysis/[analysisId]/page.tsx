import { headers } from "next/headers";
import { notFound } from "next/navigation";
import { userContext } from "@/server/context";
import { isResourceNotFoundError } from "@/server/errors";
import { analysisIdentity } from "./analysis-identity";
import { Workbench } from "./workbench";

// One Analysis, and nothing that switches away from it. The Analysis resolves here rather than in the
// browser: its scenario inputs and owning Project are fixed for the life of the page, and an id the
// caller cannot reach is a 404 before render instead of a workbench polling a dead id.

export const dynamic = "force-dynamic";

export default async function AnalysisPage({
  params,
}: {
  params: Promise<{ analysisId: string }>;
}) {
  const { analysisId } = await params;
  const { userEmail, backend } = await userContext(await headers());

  const analysis = await backend.getAnalysis(analysisId).catch((e: unknown) => {
    if (isResourceNotFoundError(e)) notFound();
    throw e;
  });
  const identity = analysisIdentity(analysis);
  const listed = (await backend.listProjects()).some(
    (p) => p.id === analysis.projectId,
  );
  // The read above authorized against this membership, so a Project missing from it is inconsistent
  // state, not a caller error.
  if (!listed) {
    throw new Error(
      `analysis ${analysis.id} authorized against unlisted project ${analysis.projectId}`,
    );
  }

  return (
    // Keyed on the Analysis: the App Router reconciles this subtree by position across a param
    // change, so without it a switch would carry one Analysis's panes, tabs and channel into the
    // next, and the unmount teardown would never run.
    <Workbench key={analysis.id} userEmail={userEmail} analysis={identity} />
  );
}
