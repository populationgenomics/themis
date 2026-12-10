import type { AnalysisInputs, DataScope } from "@/models/workbench";
import { ClientInputError } from "./errors";

// An Analysis's data scope: which families of its Project's registry data the agent may read. Fixed
// when the Analysis is created and stored with its session (docs/design/access-control.md, "The
// data scope of an Analysis").

/** A data scope as a session carries it: the families the agent may read, by the registry's ids.
 *  The empty list is a scope too, under which the agent reads nothing from the registry. */
export interface SessionDataScope {
  readonly familyIds: readonly string[];
}

/** The data scope a new Analysis gets: the one its create request states, else its scenario's
 *  default, which is the empty scope for a scenario that starts from no family. A request that
 *  states the empty list has stated a scope, and gets it. Raises `ClientInputError` for a stated
 *  scope its scenario does not admit. Raises a plain error on inputs carrying no scenario: the
 *  boundary rejects them, so reaching here with them is a fault. */
export function dataScopeFor(
  inputs: AnalysisInputs,
  stated: DataScope | undefined,
): SessionDataScope {
  switch (inputs.scenario.case) {
    case "variantClassification":
    case "freeForm":
      return stated === undefined ? { familyIds: [] } : statedScope(stated);
    case "caseAnalysis":
      return familyScenarioScope(inputs.scenario.value.familyId, stated);
    default:
      throw new Error("analysis inputs carry no scenario");
  }
}

/** The data scope of a scenario that works on the case of one family: that family alone, or a
 *  stated list of families that includes it. Raises `ClientInputError` for a list that leaves the
 *  family out, the empty list among them, since the agent could not read the case it is asked to
 *  work on (docs/design/analysis-scenarios.md, "The family and the data scope"). */
function familyScenarioScope(
  familyId: string,
  stated: DataScope | undefined,
): SessionDataScope {
  if (stated === undefined) return { familyIds: [familyId] };
  const scope = statedScope(stated);
  if (!scope.familyIds.includes(familyId)) {
    throw new ClientInputError(
      `the data scope has to include family ${familyId}, which the Analysis is about`,
    );
  }
  return scope;
}

function statedScope(stated: DataScope): SessionDataScope {
  return { familyIds: stated.familyIds };
}
