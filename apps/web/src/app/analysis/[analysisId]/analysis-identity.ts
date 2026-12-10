import { timestampDate } from "@bufbuild/protobuf/wkt";
import { timeAgo } from "@/lib/format";
import {
  type AnalysisTitle,
  analysisDetail,
  analysisTitle,
  requireInputs,
  type Scenario,
  scenarioLabel,
} from "@/lib/scenario";
import type { Analysis } from "@/models/workbench";

/** The Analysis as its page resolved it — identity fixed for the life of the page, so it arrives as
 *  props rather than through a query the browser repeats. */
export interface AnalysisIdentity {
  id: string;
  /** The scenario's one-line name for this Analysis: the variant, the family, or the opening of a
   *  free-form instruction (lib/scenario.ts). */
  title: AnalysisTitle;
  /** The scenario's prose, shown as the title's hover: the clinical picture, or the whole
   *  instruction a free-form title was cut from. Empty for a scenario whose inputs hold no prose,
   *  such as one that names a family, and the title then has no hover. */
  detail: string;
  scenario: string;
  /** The scenario whose list on the Project page holds this Analysis, which is where the page's
   *  back link leads. Null for a scenario this build does not know. */
  listedUnder: Scenario | null;
  /** When the Analysis was created, with the page's pinned render of it — what the markup carries
   *  until `ReaderTime` reformats it on the reader's clock. */
  created: { iso: string; pinnedLabel: string };
  projectId: string;
  /** The family of the Project's dataset whose case the Analysis is, by the registry's id: what the
   *  widgets of its working document read the family's record for. Null for an Analysis that is no
   *  case analysis. */
  familyId: string | null;
  /** The session the run's agent runs in; whether the platform holds it, and so whether the run has
   *  a conversation here, is read off it (lib/harness.ts). */
  sessionId: string;
}

/** What the Analysis page hands its workbench of the Analysis it resolved. Raises for a row with no
 *  `created_at` or no inputs: neither is an Analysis to draw blank. */
export function analysisIdentity(analysis: Analysis): AnalysisIdentity {
  if (!analysis.createdAt) {
    throw new Error(`analysis has no created_at: ${analysis.id}`);
  }
  const inputs = requireInputs(analysis);
  const iso = timestampDate(analysis.createdAt).toISOString();
  return {
    id: analysis.id,
    title: analysisTitle(inputs),
    detail: analysisDetail(inputs),
    scenario: scenarioLabel(inputs),
    listedUnder: inputs.scenario.case ?? null,
    created: { iso, pinnedLabel: timeAgo(iso) },
    projectId: analysis.projectId,
    familyId:
      inputs.scenario.case === "caseAnalysis"
        ? inputs.scenario.value.familyId
        : null,
    sessionId: analysis.sessionId,
  };
}
