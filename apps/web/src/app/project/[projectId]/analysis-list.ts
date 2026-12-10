import { timestampDate } from "@bufbuild/protobuf/wkt";
import { timeAgo } from "@/lib/format";
import {
  type AnalysisTitle,
  analysisDetail,
  analysisTitle,
  listing,
  requireInputs,
  SCENARIOS,
  type Scenario,
  scenarioOfParam,
} from "@/lib/scenario";
import type { Analysis, Effort } from "@/models/workbench";

// The list of a Project's Analyses as its page shows it: one scenario's Analyses at a time, grouped
// by what the scenario groups by, narrowed by a search and to one person's own
// (docs/design/workbench-navigation.md, "Project page"). Nothing here is React: the server derives
// each entry, and the page's client island narrows and groups the entries it was handed.

/** One Analysis as the Project page lists it, derived on the server from the Analysis's row. */
export interface ListedAnalysis {
  id: string;
  /** The scenario whose list holds the Analysis. Null for a scenario this build does not know. */
  scenario: Scenario | null;
  title: AnalysisTitle;
  /** What the Analysis is grouped by, and the ids a search reads (`listing` in lib/scenario.ts). */
  groupKey: string | null;
  searchIds: readonly string[];
  /** The prose of the Analysis's inputs. Empty where the inputs hold none. */
  detail: string;
  /** The email address of the account that created the Analysis. */
  createdBy: string;
  /** When the Analysis was created, with the server's pinned render of it for `ReaderTime`. */
  created: { iso: string; pinnedLabel: string };
  /** The model the Analysis ran on and the effort level it ran at, as its record states them. */
  modelId: string | undefined;
  effort: Effort;
}

/** The Analysis as the Project page lists it. Raises for a row with no `created_at`, no creator or
 *  no inputs: the list is ordered by the first and narrowed by the second, and none is an Analysis
 *  to draw blank. */
export function listedAnalysis(analysis: Analysis): ListedAnalysis {
  if (!analysis.createdAt) {
    throw new Error(`analysis has no created_at: ${analysis.id}`);
  }
  if (analysis.createdBy === "") {
    throw new Error(`analysis has no created_by: ${analysis.id}`);
  }
  const inputs = requireInputs(analysis);
  const iso = timestampDate(analysis.createdAt).toISOString();
  return {
    id: analysis.id,
    scenario: inputs.scenario.case ?? null,
    title: analysisTitle(inputs),
    ...listing(inputs),
    detail: analysisDetail(inputs),
    createdBy: analysis.createdBy,
    created: { iso, pinnedLabel: timeAgo(iso) },
    modelId: analysis.modelId,
    effort: analysis.effort,
  };
}

/** The scenario a Project's page opens on: the one that `named`, the value of its URL's scenario
 *  parameter, names. A URL that names none this build offers, which includes one a newer build
 *  wrote, opens on the scenario of the Project's newest Analysis, and on the first scenario
 *  offered for a Project with none. */
export function openingScenario(
  listed: readonly ListedAnalysis[],
  named: string | string[] | undefined,
): Scenario {
  return (
    (typeof named === "string" ? scenarioOfParam(named) : null) ??
    newestFirst(listed).find(known)?.scenario ??
    SCENARIOS[0]
  );
}

/** How many Analyses the list holds of each scenario this build knows, among those that
 *  `createdBy` created, or among everybody's for null. */
export function scenarioCounts(
  listed: readonly ListedAnalysis[],
  createdBy: string | null,
): ReadonlyMap<Scenario, number> {
  const counts = new Map<Scenario, number>();
  for (const { scenario } of createdOf(listed, createdBy).filter(known)) {
    counts.set(scenario, (counts.get(scenario) ?? 0) + 1);
  }
  return counts;
}

/** What narrows a scenario's list. */
export interface Narrowing {
  /** The text of the search field. Blank narrows nothing. */
  query: string;
  /** The account whose Analyses alone are listed, or null for everybody's. */
  createdBy: string | null;
}

/** A run of the list drawn as one block: the Analyses of one group under the group's heading, or
 *  Analyses that have no group, each on its own. Its Analyses are newest first. */
export interface ListBlock {
  key: string;
  /** How the block's newest Analysis names what the group's Analyses share. Null for Analyses that
   *  have no group. */
  heading: AnalysisTitle | null;
  analyses: readonly ListedAnalysis[];
}

/** One scenario's list, narrowed. */
export interface ScenarioList {
  /** In the order of each block's newest Analysis, newest first. */
  blocks: readonly ListBlock[];
  /** How many groups the search kept, and how many the scenario holds for the creator the list is
   *  narrowed to. An Analysis without a group counts as one. */
  shown: number;
  total: number;
  /** The Analyses of scenarios this build does not know, newest first. They belong to no
   *  scenario's list, so every scenario's list carries them. The search does not read them. */
  unrecognised: readonly ListedAnalysis[];
}

/** The list of `scenario`'s Analyses among `listed`, narrowed by `narrowing`. The list is narrowed
 *  to a creator before it is grouped, so a group's size and its place in the order are those of the
 *  Analyses still listed. A search keeps a group whole where an id of any of its Analyses contains
 *  the query, whatever the case of either. */
export function scenarioList(
  listed: readonly ListedAnalysis[],
  scenario: Scenario,
  { query, createdBy }: Narrowing,
): ScenarioList {
  const theirs = newestFirst(createdOf(listed, createdBy));
  const groups = new Map<string, ListedAnalysis[]>();
  for (const analysis of theirs) {
    if (analysis.scenario !== scenario) continue;
    // An id is no group key, so the prefix keeps an Analysis without a group apart from every
    // group, whatever a scenario's keys look like.
    const key =
      analysis.groupKey === null
        ? `analysis:${analysis.id}`
        : `group:${analysis.groupKey}`;
    const group = groups.get(key);
    if (group) group.push(analysis);
    else groups.set(key, [analysis]);
  }
  const wanted = query.trim().toLowerCase();
  // `theirs` is newest first, so a map's insertion order is the order of each group's newest.
  const kept = [...groups].filter(
    ([, analyses]) =>
      wanted === "" ||
      analyses.some(({ searchIds }) =>
        searchIds.some((id) => id.toLowerCase().includes(wanted)),
      ),
  );
  return {
    blocks: blocksOf(kept),
    shown: kept.length,
    total: groups.size,
    unrecognised: theirs.filter((analysis) => analysis.scenario === null),
  };
}

/** Whether two Analyses are named alike, so that one needs no name beside the other's. */
export function sameTitle(a: AnalysisTitle, b: AnalysisTitle): boolean {
  return (
    a.primary.label === b.primary.label &&
    a.primary.text === b.primary.text &&
    a.secondary?.label === b.secondary?.label &&
    a.secondary?.text === b.secondary?.text
  );
}

/** Each group as a block of its own, and each run of Analyses without a group as one block. */
function blocksOf(
  groups: readonly (readonly [string, readonly ListedAnalysis[]])[],
): ListBlock[] {
  const blocks: ListBlock[] = [];
  for (const [key, analyses] of groups) {
    const last = blocks.at(-1);
    if (analyses[0].groupKey !== null) {
      blocks.push({ key, heading: analyses[0].title, analyses });
    } else if (last !== undefined && last.heading === null) {
      blocks[blocks.length - 1] = {
        ...last,
        analyses: [...last.analyses, ...analyses],
      };
    } else {
      blocks.push({ key, heading: null, analyses });
    }
  }
  return blocks;
}

/** The Analyses that `createdBy` created, and everybody's for null. */
function createdOf(
  listed: readonly ListedAnalysis[],
  createdBy: string | null,
): readonly ListedAnalysis[] {
  return createdBy === null
    ? listed
    : listed.filter((analysis) => analysis.createdBy === createdBy);
}

function known(
  analysis: ListedAnalysis,
): analysis is ListedAnalysis & { scenario: Scenario } {
  return analysis.scenario !== null;
}

/** By time of creation, newest first. The instants are ISO strings in UTC, which order as text. */
function newestFirst(listed: readonly ListedAnalysis[]): ListedAnalysis[] {
  return [...listed].sort((a, b) =>
    a.created.iso < b.created.iso ? 1 : a.created.iso > b.created.iso ? -1 : 0,
  );
}
