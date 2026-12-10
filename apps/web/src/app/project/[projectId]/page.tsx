import { headers } from "next/headers";
import Link from "next/link";
import { AppBar } from "@/components/app-bar";
import { BackLink } from "@/components/back-link";
import { Eyebrow } from "@/components/eyebrow";
import { curationPath, familiesPath } from "@/lib/routes";
import { userContext } from "@/server/context";
import { defaultCaseAnalysisKickoffBody } from "@/server/kickoff";
import { AnalysisCard } from "./analysis-card";
import { Composer } from "./composer";
import { memberProject } from "./member-project";

// One Project: start an Analysis, or open one already run. The scenario an Analysis was created from
// renders its card (docs/design/analysis-scenarios.md); this page places them.

export const dynamic = "force-dynamic";

export default async function ProjectPage({
  params,
}: {
  params: Promise<{ projectId: string }>;
}) {
  const { projectId } = await params;
  const { userEmail, backend } = await userContext(await headers());
  // Checked against the membership up front, so a Project the caller is not on is a 404 before any
  // Analysis is listed.
  const project = await memberProject(backend, projectId);
  const analyses = await backend.listAnalyses(projectId);

  return (
    <div className="flex h-svh flex-col overflow-hidden bg-surface-warm-panel">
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
      />
      <main className="tscroll flex-1 overflow-auto px-[56px] py-[40px]">
        <div className="mx-auto flex max-w-[1100px] flex-col gap-[32px]">
          <Composer
            projectId={projectId}
            caseAnalysisKickoffBody={defaultCaseAnalysisKickoffBody()}
          />

          <section className="flex flex-col gap-[14px]">
            <div className="flex items-baseline gap-[8px]">
              <Eyebrow className="text-[10px]">Recent analyses</Eyebrow>
              <span className="font-mono text-[11px] text-ink-faintest">
                {analyses.length}
              </span>
            </div>
            {analyses.length === 0 ? (
              <p className="rounded-card border border-dashed border-line-dashed bg-white px-[20px] py-[28px] text-[13px] text-ink-faintest">
                No analysis has been run in this Project yet.
              </p>
            ) : (
              <ul className="grid grid-cols-[repeat(auto-fill,minmax(340px,1fr))] gap-[14px]">
                {analyses.map((analysis) => (
                  <li key={analysis.id}>
                    <AnalysisCard analysis={analysis} />
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="flex flex-col gap-[6px] border-t border-line-soft pt-[24px]">
            <h2 className="text-[15px] font-semibold tracking-[-0.01em] text-ink-primary">
              Families
            </h2>
            <p className="text-[13px] text-ink-muted">
              The families of this Project's dataset as the sample registry
              holds them: their members, what was sequenced, and each family's
              clinical record.
            </p>
            <Link
              href={familiesPath(projectId)}
              className="mt-[6px] w-fit rounded-card border border-line-primary bg-white px-[18px] py-[12px] text-[13px] text-ink-body hover:border-line-input"
            >
              Open families
            </Link>
          </section>

          <section className="flex flex-col gap-[6px] border-t border-line-soft pt-[24px]">
            <h2 className="text-[15px] font-semibold tracking-[-0.01em] text-ink-primary">
              Curation
            </h2>
            <p className="text-[13px] text-ink-muted">
              SVCv4 worksheets on this Project's variants: each records one
              curator's judgement on one variant, unaided.
            </p>
            <Link
              href={curationPath(projectId)}
              className="mt-[6px] w-fit rounded-card border border-line-primary bg-white px-[18px] py-[12px] text-[13px] text-ink-body hover:border-line-input"
            >
              Open curation
            </Link>
          </section>
        </div>
      </main>
    </div>
  );
}
