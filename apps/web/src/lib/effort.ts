import { Effort } from "@/models/workbench";

// The one mapping between the contract's `Effort`, the provider's word for the level and the label
// a person reads (docs/design/agent-runtime.md, "The model and effort of an Analysis"). The kickoff
// carries the word to the agent loop, the SQL adapter stores it, and the composer and an Analysis's
// run settings show the label.

/** The provider's word for an effort level. */
export type EffortLevel = "low" | "medium" | "high" | "xhigh" | "max";

export interface NamedEffort {
  effort: Effort;
  level: EffortLevel;
  label: string;
}

/** Every level a request can state, lowest first: the order a picker offers them in. */
export const EFFORT_LEVELS: readonly NamedEffort[] = [
  { effort: Effort.LOW, level: "low", label: "Low" },
  { effort: Effort.MEDIUM, level: "medium", label: "Medium" },
  { effort: Effort.HIGH, level: "high", label: "High" },
  { effort: Effort.XHIGH, level: "xhigh", label: "Extra high" },
  { effort: Effort.MAX, level: "max", label: "Max" },
];

/** The level an Analysis runs at where its create request states none
 *  (docs/design/agent-runtime.md, "The model and effort of an Analysis"). */
export const DEFAULT_EFFORT: NamedEffort = EFFORT_LEVELS[2];

/** The level as it is named, or undefined for `EFFORT_UNSPECIFIED`, which is no level. Raises on a
 *  value that is neither: a member of the enum this mapping lacks, or a number that is no member. */
export function namedEffort(effort: Effort): NamedEffort | undefined {
  if (effort === Effort.UNSPECIFIED) return undefined;
  const named = EFFORT_LEVELS.find((entry) => entry.effort === effort);
  if (named === undefined) {
    throw new Error(`effort ${effort} has no level`);
  }
  return named;
}

/** The effort that the provider's word names, or undefined for a word this contract does not name. */
export function effortOfLevel(level: string): Effort | undefined {
  return EFFORT_LEVELS.find((entry) => entry.level === level)?.effort;
}
