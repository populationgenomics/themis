import { cookies, headers } from "next/headers";
import Link from "next/link";
import { AppBar } from "@/components/app-bar";
import { BackLink } from "@/components/back-link";
import { Tooltip } from "@/components/ui/tooltip";
import { FrameScrollArea, ViewportFrame } from "@/components/viewport-frame";
import { curationPath, familiesPath, SCENARIO_PARAM } from "@/lib/routes";
import { userContext } from "@/server/context";
import { defaultCaseAnalysisKickoffBody } from "@/server/kickoff";
import { listedAnalysis, openingScenario } from "./analysis-list";
import { memberProject } from "./member-project";
import { MINE_COOKIE, mineFromCookie } from "./mine-preference";
import { ProjectView } from "./project-view";

// One Project: start an Analysis, or find one again. The server reads the Project's Analyses and
// derives each one's entry; the scenario each was created from says how it is named and grouped
// (docs/design/analysis-scenarios.md), and the page's client island lists them
// (docs/design/workbench-navigation.md, "Project page").

export const dynamic = "force-dynamic";

export default async function ProjectPage({
  params,
  searchParams,
}: {
  params: Promise<{ projectId: string }>;
  searchParams: Promise<{ [key: string]: string | string[] | undefined }>;
}) {
  const { projectId } = await params;
  const { userEmail, backend } = await userContext(await headers());
  // Checked against the membership up front, so a Project the caller is not on is a 404 before any
  // Analysis is listed.
  const project = await memberProject(backend, projectId);
  const listed = (await backend.listAnalyses(projectId)).map(listedAnalysis);
  const openedOn = openingScenario(
    listed,
    (await searchParams)[SCENARIO_PARAM],
  );

  return (
    <ViewportFrame className="bg-surface-warm-panel">
      <AppBar
        userEmail={userEmail}
        left={
          <>
            <BackLink href="/">Projects</BackLink>
            <span className="flex min-w-0 items-center gap-[9px]">
              <span
                className="size-[8px] shrink-0 rounded-[2px] bg-teal-project-dot"
                aria-hidden
              />
              <span className="truncate text-[13px] font-semibold text-ink-primary">
                {project.id}
              </span>
            </span>
          </>
        }
        right={
          <nav aria-label="This Project" className="flex items-center">
            <Tooltip
              placement="below"
              content="The families of this Project's dataset as the sample registry holds them: their members, what was sequenced, and each family's clinical record."
            >
              <Link href={familiesPath(projectId)} className={SIBLING}>
                Families
              </Link>
            </Tooltip>
            <Tooltip
              placement="below"
              content="SVCv4 worksheets on this Project's variants: each records one curator's judgement on one variant, unaided."
            >
              <Link href={curationPath(projectId)} className={SIBLING}>
                Curation
              </Link>
            </Tooltip>
          </nav>
        }
      />
      {/* No padding above: what sticks to the top of the list sticks to this box's padding edge. */}
      <FrameScrollArea className="px-[20px] pb-[56px] md:px-[56px]">
        <div className="mx-auto flex max-w-[1280px] flex-col gap-[14px] pt-[26px]">
          <ProjectView
            projectId={projectId}
            userEmail={userEmail}
            listed={listed}
            openedOn={openedOn}
            openedOnMine={mineFromCookie(
              (await cookies()).get(MINE_COOKIE)?.value,
            )}
            caseAnalysisKickoffBody={defaultCaseAnalysisKickoffBody()}
            models={await backend.offeredModels(projectId)}
          />
        </div>
      </FrameScrollArea>
    </ViewportFrame>
  );
}

/** A link to another page of the Project, in the app bar. */
const SIBLING =
  "flex h-[30px] items-center rounded-field px-[10px] text-[13px] font-medium text-ink-muted outline-none hover:bg-surface-idle hover:text-ink-primary focus-visible:shadow-focus-ring";
