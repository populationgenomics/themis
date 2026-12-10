import { create } from "@bufbuild/protobuf";
import { familiesFoundById } from "@/lib/families";
import { familyScopeRules } from "@/lib/family-scope";
import { isFamilyId, type Scenario, splitVariant } from "@/lib/scenario";
import type { ListedFamily } from "@/models/sample-metadata";
import {
  type AnalysisInputs,
  AnalysisInputsSchema,
  type DataScope,
  DataScopeSchema,
} from "@/models/workbench";

// What the create composer makes of what a curator typed and picked: the scenarios it offers, and
// the inputs a scenario's fields amount to. Nothing here is React, so the rules that disable Create
// are tested without a browser.

/** The scenarios the composer offers, in the picker's order: the structured ones, then free-form. */
export const SCENARIOS: readonly Scenario[] = [
  "variantClassification",
  "caseAnalysis",
  "freeForm",
];

/** Whether a scenario's form is incomplete without a family, so that choosing the scenario is
 *  reason enough to ask the sample registry for the Project's families. A form on which families
 *  are optional asks when a person turns to them. */
export function requiresFamily(scenario: Scenario): boolean {
  switch (scenario) {
    case "caseAnalysis":
      return true;
    case "variantClassification":
    case "freeForm":
      return false;
  }
}

/** How a form's families are stated, which follows where the Project's listing of them stands
 *  (docs/design/project-families.md, "Choosing a family when creating an Analysis"): `picked` from
 *  the listing once the registry has answered, `typed` as registry ids when it gave no answer, and
 *  `pending` until either, when a form can state none. */
export type FamilyEntry = "picked" | "typed" | "pending";

/** Every field the composer's forms hold. A scenario reads its own and ignores the rest, so
 *  switching scenario and back loses nothing. Each statement of families is held twice, as picked
 *  and as typed, and a request is built from the one that the `FamilyEntry` names. */
export interface ComposerFields {
  variant: string;
  clinicalContext: string;
  /** The family a case analysis is about, as picked from the Project's listing. */
  pickedFamily: ListedFamily | null;
  /** What is typed to find that family. It names none: only a pick does. */
  familySearch: string;
  /** The same family as a typed registry id. */
  typedFamilyId: string;
  kickoffBody: string;
  prompt: string;
  /** The families the agent of a free-form Analysis may read, as picked from the Project's
   *  listing, in picked order. */
  pickedScopeFamilies: readonly ListedFamily[];
  /** What is typed to find another of those families. It names none: only a pick does. */
  scopeFamilySearch: string;
  /** The same families as typed registry ids, between commas or ASCII whitespace. */
  typedScopeFamilyIds: string;
}

/** The fields of a form that nobody has filled in. Every field is empty except a case analysis's
 *  kickoff body, which holds `caseAnalysisKickoffBody`, the server's default. */
export function initialFields(caseAnalysisKickoffBody: string): ComposerFields {
  return {
    variant: "",
    clinicalContext: "",
    pickedFamily: null,
    familySearch: "",
    typedFamilyId: "",
    kickoffBody: caseAnalysisKickoffBody,
    prompt: "",
    pickedScopeFamilies: [],
    scopeFamilySearch: "",
    typedScopeFamilyIds: "",
  };
}

/** The fields once the sample registry has answered after families were typed as registry ids.
 *  The typed text goes, and nothing of it is dropped: a typed id that is a listed family's registry
 *  id becomes a pick, in typed order, and every other typed id becomes the text of the field that
 *  finds families, where it blocks creation until the person replaces or clears it. `askedWith`
 *  are the fields as they stood when the registry was asked again: text typed since then is still
 *  being typed, so it becomes no pick and stays text as a whole. */
export function withTypedFamiliesListed(
  fields: ComposerFields,
  families: readonly ListedFamily[],
  askedWith: Pick<ComposerFields, "typedFamilyId" | "typedScopeFamilyIds">,
): ComposerFields {
  const listed = new Map(families.map((family) => [family.familyId, family]));
  const typedFamilyId = withoutPadding(fields.typedFamilyId);
  const pickedFamily =
    fields.typedFamilyId === askedWith.typedFamilyId
      ? (listed.get(typedFamilyId) ?? null)
      : null;
  const typedScope =
    fields.typedScopeFamilyIds === askedWith.typedScopeFamilyIds
      ? [...new Set(typedFamilyIds(fields.typedScopeFamilyIds))]
      : null;
  return {
    ...fields,
    pickedFamily,
    familySearch: pickedFamily === null ? typedFamilyId : "",
    typedFamilyId: "",
    pickedScopeFamilies:
      typedScope?.flatMap((familyId) => listed.get(familyId) ?? []) ?? [],
    scopeFamilySearch:
      typedScope?.filter((familyId) => !listed.has(familyId)).join(", ") ??
      withoutPadding(fields.typedScopeFamilyIds),
    typedScopeFamilyIds: "",
  };
}

// The boundary's own bounds (workbench.proto). Mirrored so an over-long field disables Create
// rather than being sent and refused.
const MAX_PROSE = 10000;
const MAX_IDENTIFIER = 255;

/** The scenario's inputs, or null while they are incomplete, over-long or malformed — which is
 *  what disables Create, so a request the boundary would reject is never sent.
 *  `caseAnalysisKickoffBody` is the body the form showed for a case analysis's kickoff before any
 *  edit, which is the server's default. A case analysis names the registry's id of its family: the
 *  picked family's, so that only a family of the Project's listing is named, or the typed one
 *  where `familyEntry` says that no listing could be loaded. With a picked family's id goes its
 *  external id as the listing gave it, which is what the Analysis is then shown by. A typed id
 *  goes alone, because nobody stated what its family is called. */
export function buildInputs(
  scenario: Scenario,
  fields: ComposerFields,
  caseAnalysisKickoffBody: string,
  familyEntry: FamilyEntry,
): AnalysisInputs | null {
  switch (scenario) {
    case "variantClassification": {
      const { transcript, hgvsC } = splitVariant(fields.variant);
      const clinicalContext = fields.clinicalContext.trim();
      if (!transcript || !hgvsC || clinicalContext.length === 0) return null;
      if (
        transcript.length > MAX_IDENTIFIER ||
        hgvsC.length > MAX_IDENTIFIER ||
        clinicalContext.length > MAX_PROSE
      ) {
        return null;
      }
      return create(AnalysisInputsSchema, {
        scenario: {
          case: "variantClassification",
          value: { transcript, hgvsC, clinicalContext },
        },
      });
    }
    case "caseAnalysis": {
      const family = caseFamily(fields, familyEntry);
      if (family === null || kickoffBodyProblem(fields.kickoffBody) !== null) {
        return null;
      }
      const kickoffBody = fields.kickoffBody.trim();
      return create(AnalysisInputsSchema, {
        scenario: {
          case: "caseAnalysis",
          // A body left as the form showed it is not sent, so the server writes its own default.
          value:
            kickoffBody === caseAnalysisKickoffBody.trim()
              ? family
              : { ...family, kickoffBody },
        },
      });
    }
    case "freeForm": {
      const prompt = fields.prompt.trim();
      return prompt.length === 0 || prompt.length > MAX_PROSE
        ? null
        : create(AnalysisInputsSchema, {
            scenario: { case: "freeForm", value: { prompt } },
          });
    }
  }
}

/** What the composer sends to create an Analysis: the Project, the scenario's inputs and, for a
 *  free-form Analysis that states families, the data scope that lists their registry ids in the
 *  order they were picked or typed. A request without it states no data scope, so the scenario's
 *  default scope applies. No request states a ClinVar mask. Null while the inputs are null, while
 *  the stated families break a rule of the contract, and while the field that finds families
 *  holds text that no family was picked for. */
export function createRequest(
  projectId: string,
  scenario: Scenario,
  fields: ComposerFields,
  caseAnalysisKickoffBody: string,
  familyEntry: FamilyEntry,
): { projectId: string; inputs: AnalysisInputs; dataScope?: DataScope } | null {
  const inputs = buildInputs(
    scenario,
    fields,
    caseAnalysisKickoffBody,
    familyEntry,
  );
  if (inputs === null) return null;
  switch (scenario) {
    case "variantClassification":
    case "caseAnalysis":
      return { projectId, inputs };
    case "freeForm": {
      const familyIds = scopeFamilyIds(fields, familyEntry);
      if (familyIds === null) return null;
      if (familyIds.length === 0) return { projectId, inputs };
      return {
        projectId,
        inputs,
        dataScope: create(DataScopeSchema, { familyIds }),
      };
    }
  }
}

/** The family that a case analysis's form states, as the inputs name one, or null while it states
 *  none that can be sent: a picked family by the registry's id and the external id of its listing,
 *  and a typed registry id by itself. */
function caseFamily(
  fields: ComposerFields,
  familyEntry: FamilyEntry,
): { familyId: string; familyExternalId?: string } | null {
  switch (familyEntry) {
    case "picked":
      return fields.pickedFamily === null
        ? null
        : {
            familyId: fields.pickedFamily.familyId,
            familyExternalId: fields.pickedFamily.externalId,
          };
    case "typed": {
      const familyId = withoutPadding(fields.typedFamilyId);
      return isFamilyId(familyId) ? { familyId } : null;
    }
    case "pending":
      return null;
  }
}

/** The registry's ids of the families that a free-form form states as its data scope, which may
 *  be none, or null while what it states cannot be sent: a list that breaks a rule of the
 *  contract, or text in the field that finds families, which would otherwise be left out of the
 *  scope without a word. */
function scopeFamilyIds(
  fields: ComposerFields,
  familyEntry: FamilyEntry,
): string[] | null {
  switch (familyEntry) {
    case "picked":
      return pickedScopeProblem(fields.pickedScopeFamilies) === null &&
        isBlank(fields.scopeFamilySearch)
        ? fields.pickedScopeFamilies.map((family) => family.familyId)
        : null;
    case "typed":
      return scopeFamiliesProblem(fields.typedScopeFamilyIds) === null
        ? typedFamilyIds(fields.typedScopeFamilyIds)
        : null;
    case "pending":
      return isBlank(fields.scopeFamilySearch) ? [] : null;
  }
}

function isBlank(text: string): boolean {
  return withoutPadding(text) === "";
}

const PICK_OR_CLEAR = "Pick a family from the list or clear the field.";

/** What is wrong with text in a field that finds families, in words for the person who typed it,
 *  or null for a field that holds none. Text names no family, so it blocks creation until a family
 *  is picked for it or it is cleared. `families` is the Project's listing, or null while it loads.
 *  A piece of the text that finds no family of the listing is named, so that an id which the
 *  Project does not hold is never dropped without a word. */
export function familySearchProblem(
  search: string,
  families: readonly ListedFamily[] | null,
): string | null {
  if (isBlank(search)) return null;
  if (families === null) {
    return "The Project's families are still loading. Pick a family once they are listed, or clear the field.";
  }
  const unlisted = typedFamilyIds(search).filter(
    (piece) => familiesFoundById(families, piece).length === 0,
  );
  return unlisted.length > 0
    ? `Not in the Project's families: ${unlisted.join(", ")}. ${PICK_OR_CLEAR}`
    : `No family is picked for this text. ${PICK_OR_CLEAR}`;
}

const FAMILY_ID_SHAPE =
  "A family id has 1 to 64 characters: ASCII letters, digits, _ and -.";

/** What is wrong with a typed family id, in words for the person typing it, or null for an id the
 *  boundary would accept and for a field still empty. */
export function familyIdProblem(typed: string): string | null {
  const familyId = withoutPadding(typed);
  if (familyId === "" || isFamilyId(familyId)) return null;
  // The id would look right and still be refused.
  if (UNSEEN.test(familyId)) {
    return "This id holds a character that does not show. Type it again.";
  }
  return FAMILY_ID_SHAPE;
}

const COUNT = new Intl.NumberFormat("en");

/** What is wrong with the body typed for a case analysis's kickoff, in words for the person typing
 *  it, or null for a body the boundary would accept. The whitespace around the body does not
 *  count, because the form does not send it. */
export function kickoffBodyProblem(typed: string): string | null {
  const { length } = typed.trim();
  if (length === 0) {
    return "The instructions are empty. Type what the agent should do.";
  }
  if (length > MAX_PROSE) {
    return `At most ${COUNT.format(MAX_PROSE)} characters can be sent. These instructions have ${COUNT.format(length)}.`;
  }
  return null;
}

// Not `\s`, which also matches the byte-order mark and the non-ASCII spaces.
const SEPARATORS = /[ \t\n\r\f\v,]+/;

/** The family ids in a typed list, in typed order: the pieces between commas and ASCII whitespace,
 *  each without its padding. Any other character stays inside its piece, where the rules of a
 *  family id meet it. */
export function typedFamilyIds(typed: string): string[] {
  return typed
    .split(SEPARATORS)
    .map(withoutPadding)
    .filter((familyId) => familyId !== "");
}

/** What is wrong with the families typed as a data scope, in words for the person typing them, or
 *  null for a list the boundary would accept and for a field still empty. Of several faults it
 *  states one: the first id that is not a family id, else the first id listed again, else the
 *  list's size. */
export function scopeFamiliesProblem(typed: string): string | null {
  const familyIds = typedFamilyIds(typed);
  const { idPattern, maxFamilies } = familyScopeRules();
  const malformed = familyIds.findIndex((id) => !idPattern.test(id));
  if (malformed !== -1) {
    const which = `The ${ordinal(malformed + 1)} id`;
    return UNSEEN.test(familyIds[malformed])
      ? `${which} holds a character that does not show. Type it again.`
      : `${which} is not a family id. ${FAMILY_ID_SHAPE}`;
  }
  const seen = new Set<string>();
  for (const familyId of familyIds) {
    if (seen.has(familyId)) {
      return `${familyId} is listed more than once. List each family once.`;
    }
    seen.add(familyId);
  }
  return tooManyFamilies(familyIds.length, maxFamilies);
}

/** What is wrong with the families picked as a data scope, in words for the person who picked
 *  them, or null for a list the boundary would accept. A pick is a family of the listing and is
 *  made once, so the list's size is the one rule it can break. */
export function pickedScopeProblem(
  picked: readonly ListedFamily[],
): string | null {
  return tooManyFamilies(picked.length, familyScopeRules().maxFamilies);
}

function tooManyFamilies(count: number, maxFamilies: number): string | null {
  return count > maxFamilies
    ? `At most ${maxFamilies} families can be listed. This list has ${count}.`
    : null;
}

const ORDINAL_FORMS = new Intl.PluralRules("en", { type: "ordinal" });
const ORDINAL_ENDINGS: Record<Intl.LDMLPluralRule, string> = {
  zero: "th",
  one: "st",
  two: "nd",
  few: "rd",
  many: "th",
  other: "th",
};

/** `position` as an English ordinal: 1st, 2nd, 3rd, 11th. */
function ordinal(position: number): string {
  return `${position}${ORDINAL_ENDINGS[ORDINAL_FORMS.select(position)]}`;
}

// Format characters a paste can carry and no font draws: the soft hyphen, the zero-width space and
// joiners, the direction marks, the word joiner and the byte-order mark.
const FORMAT = "\\u00AD\\u200B-\\u200F\\u202A-\\u202E\\u2060-\\u2064\\uFEFF";
const PADDING = new RegExp(`^[\\s${FORMAT}]+|[\\s${FORMAT}]+$`, "g");
/** A format or control character anywhere in a value. */
const UNSEEN = new RegExp(`[\\u0000-\\u001F\\u007F-\\u009F${FORMAT}]`);

/** `typed` without what a paste carries at either end and nobody sees: whitespace and format
 *  characters. */
function withoutPadding(typed: string): string {
  return typed.replace(PADDING, "");
}
