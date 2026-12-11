import { headers } from "next/headers";
import { AppBar } from "@/components/app-bar";
import { BackLink } from "@/components/back-link";
import { ViewportFrame } from "@/components/viewport-frame";
import { projectPath } from "@/lib/routes";
import { userContext } from "@/server/context";
import { memberProject } from "../member-project";
import { FamilyList } from "./family-list";

// A Project's families (docs/design/project-families.md). The server draws the page's frame and no
// part of the list: the list comes from the site's sample registry, which the browser asks for, so a
// slow registry holds up the list and never the page.

export const dynamic = "force-dynamic";

export default async function FamiliesPage({
  params,
}: {
  params: Promise<{ projectId: string }>;
}) {
  const { projectId } = await params;
  const { userEmail, backend } = await userContext(await headers());
  // Checked against the membership up front, so a Project the caller is not on is a 404 before the
  // browser asks for anything.
  const project = await memberProject(backend, projectId);

  return (
    <ViewportFrame className="bg-surface-warm-panel">
      <AppBar
        userEmail={userEmail}
        left={
          <>
            <BackLink href={projectPath(project.id)}>{project.id}</BackLink>
            <h1 className="truncate text-[13px] font-semibold text-ink-primary">
              Families
            </h1>
          </>
        }
      />
      <FamilyList projectId={project.id} />
    </ViewportFrame>
  );
}
