import { getOption } from "@bufbuild/protobuf";
import { field as fieldRules } from "@/gen/buf/validate/validate_pb";
import {
  type Analysis,
  type AnalysisInputs,
  CaseAnalysisInputsSchema,
} from "@/models/workbench";

// How each scenario names and presents itself. Every surface that labels an Analysis — a card, the
// app bar, a page title — renders through here, so adding a scenario is adding its case, never
// special-casing a card. The oneof case is the scenario (docs/design/analysis-scenarios.md).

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

/** What a scenario is called where a curator picks it, before any inputs exist. */
export function scenarioName(scenario: Scenario): string {
  return LABELS[scenario];
}

/** What the scenario is called where a curator reads it. */
export function scenarioLabel(inputs: AnalysisInputs): string {
  const scenario = inputs.scenario.case;
  return scenario === undefined ? UNRECOGNISED : scenarioName(scenario);
}

/** What a card shows for this Analysis: the identifier the scenario is known by, when it has one,
 *  and the prose beneath it, when it has any. Free-form has no identifier — its instruction IS the
 *  content, so it fills the card rather than being split into a heading and the remainder of its
 *  own sentence. A family scenario has no prose here: its card shows how the family is named and
 *  nothing else of its inputs. */
export function cardContent(inputs: AnalysisInputs): {
  identifier: AnalysisTitle | null;
  body: string | null;
} {
  switch (inputs.scenario.case) {
    case "variantClassification":
      return {
        identifier: analysisTitle(inputs),
        body: inputs.scenario.value.clinicalContext,
      };
    case "freeForm":
      return { identifier: null, body: inputs.scenario.value.prompt };
    case "caseAnalysis":
      return { identifier: analysisTitle(inputs), body: null };
    default:
      return {
        identifier: null,
        body: "This analysis was created by a newer version of Themis and cannot be shown here.",
      };
  }
}

/** The line the Analysis page's chrome hovers to expand its one-line title: the clinical picture a
 *  classification runs against, and the whole instruction a free-form title was cut from. Empty for
 *  a scenario whose card shows no prose, and the title then has no hover. */
export function analysisDetail(inputs: AnalysisInputs): string {
  return cardContent(inputs).body ?? "";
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
