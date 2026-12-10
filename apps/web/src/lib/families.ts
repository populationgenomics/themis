import { Code, ConnectError } from "@connectrpc/connect";
import {
  AffectedStatus,
  type ListedFamily,
  type ListedMember,
  type Member,
  type PhenotypeTermLabel,
  Sex,
} from "@/models/sample-metadata";

// What the Project's family list says about a family and its members, as pure functions of the
// sample metadata service's answers (docs/design/project-families.md). A family and a person are
// shown by their external ids, the names a curator knows them by. The registry's ids are keys: the
// list's filter never matches them, and the create composer, whose request names a family by its
// key, finds a family by either id.

const byName = new Intl.Collator("en", { numeric: true, sensitivity: "base" });

/** The families in the order the list shows them: by external id, a number inside one read as a
 *  number, so that `fam-9` comes before `fam-10`. Families of one name keep a fixed order. */
export function sortFamilies(
  families: readonly ListedFamily[],
): ListedFamily[] {
  return [...families].sort(
    (a, b) =>
      byName.compare(a.externalId, b.externalId) ||
      byName.compare(a.familyId, b.familyId),
  );
}

/** The families `query` keeps: those whose own external id, or a member's, contains it, whatever
 *  the case of either. A blank query keeps every family. */
export function filterFamilies(
  families: readonly ListedFamily[],
  query: string,
): readonly ListedFamily[] {
  const wanted = query.trim().toLowerCase();
  if (wanted === "") return families;
  return families.filter(
    (family) =>
      family.externalId.toLowerCase().includes(wanted) ||
      family.members.some((member) =>
        member.externalId.toLowerCase().includes(wanted),
      ),
  );
}

const NO_MATCH = 3;

/** How closely an id answers a query: 0 for the query itself, 1 for an id that starts with it, 2
 *  for one that contains it, and `NO_MATCH`. */
function idRank(id: string, wanted: string): number {
  const held = id.toLowerCase();
  if (held === wanted) return 0;
  if (held.startsWith(wanted)) return 1;
  if (held.includes(wanted)) return 2;
  return NO_MATCH;
}

/** The families a person who holds either id of a family finds with `query`: those whose external
 *  id or registry id contains it, whatever the case of either. A family one of whose ids is the
 *  query comes first, then those with an id that starts with it, then the rest, so that a whole id
 *  typed puts its family at the top however many other ids contain it. Families that match alike
 *  keep the order of `families`. A blank query keeps every family. */
export function familiesFoundById(
  families: readonly ListedFamily[],
  query: string,
): readonly ListedFamily[] {
  const wanted = query.trim().toLowerCase();
  if (wanted === "") return families;
  const ranked: ListedFamily[][] = [[], [], []];
  for (const family of families) {
    const rank = Math.min(
      idRank(family.externalId, wanted),
      idRank(family.familyId, wanted),
    );
    if (rank !== NO_MATCH) ranked[rank].push(family);
  }
  return ranked.flat();
}

// A value this build does not know is one a newer service states. It is a state to show, since
// raising on it would take the whole list down with one row.
const UNRECOGNISED = "unrecognised";

export function sexLabel(sex: Sex): string {
  switch (sex) {
    case Sex.FEMALE:
      return "female";
    case Sex.MALE:
      return "male";
    case Sex.UNKNOWN:
      return "sex unknown";
    default:
      return UNRECOGNISED;
  }
}

export function affectedLabel(affected: AffectedStatus): string {
  switch (affected) {
    case AffectedStatus.AFFECTED:
      return "affected";
    case AffectedStatus.UNAFFECTED:
      return "unaffected";
    case AffectedStatus.UNKNOWN:
      return "status unknown";
    default:
      return UNRECOGNISED;
  }
}

/** What was sequenced of a member, or that nothing was. */
export function sequencingLabel(sequencingTypes: readonly string[]): string {
  return sequencingTypes.length === 0
    ? "not sequenced"
    : sequencingTypes.join(", ");
}

/** A member's place in the family, as the registry records their children: `mother of inst-0042`.
 *  Null for a member who is nobody's recorded parent. */
export function relationLabel(
  member: ListedMember,
  family: ListedFamily,
): string | null {
  const childrenBy = (
    parentOf: (child: ListedMember) => string | undefined,
  ): string[] =>
    family.members
      .filter((child) => parentOf(child) === member.participantId)
      .map((child) => child.externalId);
  const asMother = childrenBy((child) => child.motherParticipantId);
  const asFather = childrenBy((child) => child.fatherParticipantId);
  const relations = [
    ...(asMother.length > 0 ? [`mother of ${asMother.join(", ")}`] : []),
    ...(asFather.length > 0 ? [`father of ${asFather.join(", ")}`] : []),
  ];
  return relations.length === 0 ? null : relations.join("; ");
}

/** One phenotype term as the list shows it. */
export interface ShownTerm {
  termId: string;
  /** The term's label in the ontology's release, or null for an id the release does not know. */
  label: string | null;
  obsolete: boolean;
  /** The term the release replaces an obsolete one by, where it names one. */
  replacedBy: { termId: string; label: string } | null;
}

/** A member's recorded terms, each with what the ontology's release says of it. A term the answer
 *  carries no label entry for is shown by its id alone, as one the release does not know is. */
export function shownTerms(
  termIds: readonly string[],
  labels: readonly PhenotypeTermLabel[],
): ShownTerm[] {
  const byId = new Map(labels.map((entry) => [entry.termId, entry]));
  return termIds.map((termId) => {
    const entry = byId.get(termId);
    return {
      termId,
      label: entry?.label ? entry.label : null,
      obsolete: entry?.obsolete ?? false,
      replacedBy:
        entry?.replacedByTermId !== undefined
          ? {
              termId: entry.replacedByTermId,
              label: entry.replacedByLabel ?? "",
            }
          : null,
    };
  });
}

/** Whether the registry records anything clinical about a member. */
export function hasPhenotype(member: Member): boolean {
  return (
    member.phenotypeTermsPresent.length > 0 ||
    member.phenotypeTermsAbsent.length > 0 ||
    member.ageOfOnset !== "" ||
    member.notes !== ""
  );
}

/** Whether a listing failed because the sample registry answered that it holds no dataset for the
 *  Project. That is an answer about the Project, where every other failure is no answer at all. */
export function registryHoldsNoDataset(error: unknown): boolean {
  return error instanceof ConnectError && error.code === Code.NotFound;
}

/** What to tell a curator when the families, or one family's clinical record, did not load. The
 *  wording follows the code the Workbench contract answers with. `FailedPrecondition` carries the
 *  service's own message, which names a record at fault by the registry's id or the bound that a
 *  Project is beyond, so the words around it say neither. */
export function familyErrorText(
  error: unknown,
  what: "list" | "record",
): string {
  const code = error instanceof ConnectError ? error.code : null;
  if (code === Code.Unavailable) {
    return "The sample registry gave no answer. Try again in a moment.";
  }
  if (code === Code.FailedPrecondition) {
    const reason = (error as ConnectError).rawMessage;
    return what === "list"
      ? `This Project's families cannot be listed: ${reason}.`
      : `This family's clinical record cannot be shown: ${reason}.`;
  }
  if (code === Code.NotFound) {
    return what === "list"
      ? "The sample registry holds no dataset for this Project."
      : "The sample registry no longer holds this family.";
  }
  return what === "list"
    ? "The families could not be loaded."
    : "The clinical record could not be loaded.";
}
