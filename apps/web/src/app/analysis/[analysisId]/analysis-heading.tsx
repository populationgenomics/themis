"use client";

import { AnalysisTitleLine } from "@/components/analysis-title";
import { ReaderTime } from "@/components/reader-time";
import { Tooltip } from "@/components/ui/tooltip";
import type { AnalysisIdentity } from "./analysis-identity";

/** What the Analysis page's app bar says of its Analysis: the scenario and when the Analysis was
 *  created, and under them its title, which hovers to the scenario's prose where it has any. */
export function AnalysisHeading({
  analysis,
}: {
  analysis: Pick<AnalysisIdentity, "title" | "detail" | "scenario" | "created">;
}) {
  return (
    <span className="flex min-w-0 max-w-[560px] flex-col leading-[1.25]">
      <span className="flex items-center gap-[7px] text-[10.5px] text-ink-faintest">
        <span>{analysis.scenario}</span>
        <span
          className="size-[3px] rounded-full bg-separator-dot"
          aria-hidden
        />
        <ReaderTime
          className="font-mono"
          iso={analysis.created.iso}
          pinnedLabel={analysis.created.pinnedLabel}
        />
      </span>
      <Tooltip content={analysis.detail}>
        <AnalysisTitleLine title={analysis.title} />
      </Tooltip>
    </span>
  );
}
