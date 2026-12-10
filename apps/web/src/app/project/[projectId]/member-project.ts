import { notFound } from "next/navigation";
import type { Project } from "@/models/workbench";

/** The Project `projectId` where the caller is a member of it, and the 404 page where they are not.
 *  A Project that does not exist and one the caller may not see end alike, so the page tells nobody
 *  which Projects there are. Awaited by a page, so that the 404 ends its render. */
export async function memberProject(
  backend: { listProjects(): Promise<Project[]> },
  projectId: string,
): Promise<Project> {
  const project = (await backend.listProjects()).find(
    (candidate) => candidate.id === projectId,
  );
  if (!project) notFound();
  return project;
}
