import { namedEffort } from "@/lib/effort";
import type { Analysis } from "@/models/workbench";

/** The model an Analysis ran on and the effort level it ran at, as one run of text that takes its
 *  size and colour from where it is placed (docs/design/analysis-scenarios.md, "Choosing the model
 *  and the effort"). Renders nothing for an Analysis that records no model, and the model alone for
 *  one that records no level. */
export function AnalysisRunSettings({
  analysis,
}: {
  analysis: Pick<Analysis, "modelId" | "effort">;
}) {
  if (analysis.modelId === undefined) return null;
  const effort = namedEffort(analysis.effort);
  return (
    <span>
      <span className="font-mono">{analysis.modelId}</span>
      {effort !== undefined && ` · ${effort.label} effort`}
    </span>
  );
}
