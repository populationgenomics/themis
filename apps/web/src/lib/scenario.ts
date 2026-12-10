import { getOption } from "@bufbuild/protobuf";
import { field as fieldRules } from "@/gen/buf/validate/validate_pb";
import {
  type Analysis,
  type AnalysisInputs,
  AnalysisInputsSchema,
  CaseAnalysisInputsSchema,
} from "@/models/workbench";

// How each scenario names and presents itself. Every surface that labels an Analysis — the Project
// page's list, the app bar, a page title — renders through here, so adding a scenario is adding its
// case, never special-casing a surface. The oneof case is the scenario
// (docs/design/analysis-scenarios.md).

/** The scenario inputs an Analysis was created from. Raises when unset: every surface renders from
 *  them, and an Analysis without them is a corrupt row rather than one to display blank. */
export function requireInputs(analysis: Analysis): AnalysisInputs {
  if (!analysis.inputs) {
    throw new Error(`analysis has no inputs: ${analysis.id}`);
  }
  return analysis.inputs;
}

// An unset oneof is a scenario written by a build newer than this one: proto keeps the member it does
// not know as an unknown field, so the case reads as absent. That is a state to render, not to raise
// on — a rollback or an overlapping deploy would otherwise make one row take down a whole listing.
const UNRECOGNISED = "Unrecognised scenario";

/** One id in an Analysis's title. `label` is the word for what the id is, where a reader would
 *  otherwise take the id for a name: a surface draws it before the id. Null where the text is the
 *  name. */
export interface TitleId {
  label: string | null;
  text: string;
}

/** An Analysis's identity in one line: what it is known by, and the id that stands beside that in
 *  second place, where the scenario has one. */
export interface AnalysisTitle {
  primary: TitleId;
  secondary: TitleId | null;
}

/** The Analysis's identity in one line: the variant it is about, the family whose case it is, the
 *  opening of the instruction that has no other name, or — for a scenario this build predates — a
 *  label saying so. */
export function analysisTitle(inputs: AnalysisInputs): AnalysisTitle {
  switch (inputs.scenario.case) {
    case "variantClassification": {
      const { transcript, hgvsC } = inputs.scenario.value;
      return named(`${transcript}:${hgvsC}`);
    }
    case "freeForm":
      return named(firstLine(inputs.scenario.value.prompt));
    case "caseAnalysis":
      return familyTitle(inputs.scenario.value);
    default:
      return named(UNRECOGNISED);
  }
}

function named(text: string): AnalysisTitle {
  return { primary: { label: null, text }, secondary: null };
}

/** How a family scenario names its family. A person knows a family by its external id, so that is
 *  the name where the inputs hold one, with the sample registry's id beside it. Inputs that hold
 *  none leave the registry's id alone, under a label that says what it is, so that nobody takes
 *  the registry's number for the family's name. */
function familyTitle(family: {
  familyId: string;
  familyExternalId?: string;
}): AnalysisTitle {
  const registryId = { label: "registry id", text: family.familyId };
  return family.familyExternalId === undefined
    ? { primary: registryId, secondary: null }
    : {
        primary: { label: null, text: family.familyExternalId },
        secondary: registryId,
      };
}

/** A scenario, by its oneof case. */
export type Scenario = NonNullable<AnalysisInputs["scenario"]["case"]>;

const LABELS: Record<Scenario, string> = {
  variantClassification: "Variant classification",
  freeForm: "Free-form",
  caseAnalysis: "Case analysis",
};

/** The scenarios the Project page offers, in its selector's order: the structured ones, then
 *  free-form. */
export const SCENARIOS: readonly Scenario[] = [
  "variantClassification",
  "caseAnalysis",
  "freeForm",
];

/** What a scenario is called where a curator picks it, before any inputs exist. */
export function scenarioName(scenario: Scenario): string {
  return LABELS[scenario];
}

const CREATE_LABELS: Record<Scenario, string> = {
  variantClassification: "New variant classification",
  freeForm: "New free-form analysis",
  caseAnalysis: "New case analysis",
};

/** What the button reads that opens the form an Analysis of the scenario is created with. */
export function scenarioCreateLabel(scenario: Scenario): string {
  return CREATE_LABELS[scenario];
}

/** A scenario as a URL names it: by the name of its field in the contract. */
export function scenarioParam(scenario: Scenario): string {
  return AnalysisInputsSchema.field[scenario].name;
}

/** The scenario a URL names with `param`, or null where it names none this build offers. */
export function scenarioOfParam(param: string): Scenario | null {
  return SCENARIOS.find((each) => scenarioParam(each) === param) ?? null;
}

/** What the scenario is called where a curator reads it. */
export function scenarioLabel(inputs: AnalysisInputs): string {
  const scenario = inputs.scenario.case;
  return scenario === undefined ? UNRECOGNISED : scenarioName(scenario);
}

const UNRECOGNISED_DETAIL =
  "This analysis was created by a newer version of Themis and cannot be shown here.";

/** The prose of an Analysis's inputs: the clinical picture a classification runs against, and the
 *  whole instruction of a free-form Analysis. The Project page shows it in the Analysis's row, and
 *  the Analysis page's chrome on hover of the one-line title. Empty for a family scenario, whose
 *  inputs hold the family and no prose. */
export function analysisDetail(inputs: AnalysisInputs): string {
  switch (inputs.scenario.case) {
    case "variantClassification":
      return inputs.scenario.value.clinicalContext;
    case "freeForm":
      return inputs.scenario.value.prompt;
    case "caseAnalysis":
      return "";
    default:
      return UNRECOGNISED_DETAIL;
  }
}

/** Where an Analysis stands in the list of its scenario's Analyses on the Project page
 *  (docs/design/workbench-navigation.md, "Groups"). */
export interface Listing {
  /** What the Analysis is grouped by: the Analyses of a scenario that share a key are listed under
   *  one heading. Null for a scenario that does not group. */
  groupKey: string | null;
  /** The ids a search of the list reads, which are the ids the Analysis's group is known by. */
  searchIds: readonly string[];
}

/** How the Project page lists this Analysis. A classification is grouped by its variant as its
 *  inputs spell it, and a family scenario by the registry's id of the family, the one id that every
 *  Analysis of a family holds. A free-form Analysis has no key that a second one could share. */
export function listing(inputs: AnalysisInputs): Listing {
  switch (inputs.scenario.case) {
    case "variantClassification": {
      const { transcript, hgvsC } = inputs.scenario.value;
      const variant = `${transcript}:${hgvsC}`;
      return { groupKey: variant, searchIds: [variant] };
    }
    case "freeForm":
      return { groupKey: null, searchIds: [inputs.scenario.value.prompt] };
    case "caseAnalysis": {
      const { familyId, familyExternalId } = inputs.scenario.value;
      return {
        groupKey: familyId,
        searchIds:
          familyExternalId === undefined
            ? [familyId]
            : [familyExternalId, familyId],
      };
    }
    default:
      return { groupKey: null, searchIds: [] };
  }
}

/** The words of a scenario's list on the Project page. */
export interface ListWords {
  /** What the search field is called, which says what it reads. */
  search: string;
  /** What the list counts, as one of them and as several: a scenario's groups, or its Analyses
   *  where it does not group. */
  unit: readonly [singular: string, plural: string];
}

const LIST_WORDS: Record<Scenario, ListWords> = {
  variantClassification: {
    search: "Search by variant",
    unit: ["variant", "variants"],
  },
  freeForm: { search: "Search instructions", unit: ["analysis", "analyses"] },
  caseAnalysis: {
    search: "Search by family id",
    unit: ["family", "families"],
  },
};

export function listWords(scenario: Scenario): ListWords {
  return LIST_WORDS[scenario];
}

/** The opening of a free-form instruction, cut at a word boundary so a title never ends mid-word. */
function firstLine(prompt: string, limit = 72): string {
  const line = prompt.trim().split("\n", 1)[0].trim();
  if (line.length <= limit) return line;
  const cut = line.slice(0, limit);
  const lastSpace = cut.lastIndexOf(" ");
  return `${(lastSpace > limit / 2 ? cut.slice(0, lastSpace) : cut).trimEnd()}…`;
}

/** Split a pasted `NM_001382309.1:c.332del` into its transcript and coding change. Curators copy the
 *  identifier as one unit, so one field takes it; the model stores the pair, because what resolves
 *  them takes them apart. Everything before the first colon is the transcript; without a colon
 *  neither half is known, and both come back empty rather than guessed at. */
export function splitVariant(value: string): {
  transcript: string;
  hgvsC: string;
} {
  const trimmed = value.trim();
  const colon = trimmed.indexOf(":");
  if (colon === -1) return { transcript: "", hgvsC: "" };
  return {
    transcript: trimmed.slice(0, colon).trim(),
    hgvsC: trimmed.slice(colon + 1).trim(),
  };
}

/** Whether `value` is a family id that a family scenario's inputs may hold. The pattern is read off
 *  the contract's generated descriptor, so a form that checks with this and the boundary that
 *  validates the request hold an id to one rule. Raises when the field's rule is not a pattern. */
export function isFamilyId(value: string): boolean {
  const rules = getOption(CaseAnalysisInputsSchema.field.familyId, fieldRules);
  if (rules.type.case !== "string" || rules.type.value.pattern === "") {
    throw new Error("the contract holds a family id to no pattern");
  }
  return new RegExp(rules.type.value.pattern).test(value);
}
