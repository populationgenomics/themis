import type { AnalysisInputs, DataScope } from "@/models/workbench";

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
 *  states the empty list has stated a scope, and gets it. Raises on inputs carrying no scenario:
 *  the boundary rejects them, so reaching here with them is a fault. */
export function dataScopeFor(
  inputs: AnalysisInputs,
  stated: DataScope | undefined,
): SessionDataScope {
  switch (inputs.scenario.case) {
    case "variantClassification":
    case "freeForm":
      return stated === undefined ? { familyIds: [] } : statedScope(stated);
    default:
      throw new Error("analysis inputs carry no scenario");
  }
}

function statedScope(stated: DataScope): SessionDataScope {
  return { familyIds: stated.familyIds };
}
