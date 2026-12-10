import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { Code, ConnectError } from "@connectrpc/connect";
import {
  AffectedStatus,
  type ListedFamily,
  ListedFamilySchema,
  MemberSchema,
  PhenotypeTermLabelSchema,
  Sex,
} from "@/models/sample-metadata";
import {
  affectedLabel,
  familiesFoundById,
  familyErrorText,
  filterFamilies,
  hasPhenotype,
  relationLabel,
  sequencingLabel,
  sexLabel,
  shownTerms,
  sortFamilies,
} from "./families";

function family(
  familyId: string,
  externalId: string,
  members: readonly string[] = [],
): ListedFamily {
  return create(ListedFamilySchema, {
    familyId,
    externalId,
    members: members.map((name, index) => ({
      participantId: `p-${familyId}-${index}`,
      externalId: name,
    })),
  });
}

const names = (families: readonly ListedFamily[]): string[] =>
  families.map((each) => each.externalId);

describe("the order of the list", () => {
  test("reads a number inside an external id as a number", () => {
    const sorted = sortFamilies([
      family("f-3", "fam-100"),
      family("f-1", "fam-9"),
      family("f-2", "fam-10"),
    ]);
    expect(names(sorted)).toEqual(["fam-9", "fam-10", "fam-100"]);
  });

  test("is fixed for two families of one name, whatever order they arrive in", () => {
    const a = family("f-2", "fam-1");
    const b = family("f-10", "fam-1");
    const ids = (families: readonly ListedFamily[]) =>
      families.map((each) => each.familyId);
    expect(ids(sortFamilies([a, b]))).toEqual(["f-2", "f-10"]);
    expect(ids(sortFamilies([b, a]))).toEqual(["f-2", "f-10"]);
  });

  test("leaves the listing it was given as it was", () => {
    const listing = [family("f-2", "fam-2"), family("f-1", "fam-1")];
    sortFamilies(listing);
    expect(names(listing)).toEqual(["fam-2", "fam-1"]);
  });
});

describe("the filter", () => {
  const families = [
    family("f-7", "fam-19", ["inst-0042", "inst-0043"]),
    family("f-8", "fam-20", ["inst-0051"]),
    family("f-190", "FAM-7", ["Inst-0420"]),
  ];

  test("keeps a family whose external id contains the text, whatever the case of either", () => {
    expect(names(filterFamilies(families, "fam-1"))).toEqual(["fam-19"]);
    expect(names(filterFamilies(families, "FAM-"))).toEqual([
      "fam-19",
      "fam-20",
      "FAM-7",
    ]);
  });

  test("keeps a family one of whose members' external ids contains the text", () => {
    expect(names(filterFamilies(families, "0051"))).toEqual(["fam-20"]);
    expect(names(filterFamilies(families, "inst-042"))).toEqual(["FAM-7"]);
  });

  test("never matches the registry's ids", () => {
    // `f-190` and `p-f-7-0` are keys: a curator has never seen them, and a match on one would show
    // a family for a reason they cannot see.
    expect(filterFamilies(families, "f-190")).toEqual([]);
    expect(filterFamilies(families, "p-f-7")).toEqual([]);
  });

  test("keeps every family while the text is blank", () => {
    expect(filterFamilies(families, "")).toBe(families);
    expect(filterFamilies(families, "  ")).toBe(families);
  });

  test("ignores blanks around the text and keeps none where nothing contains it", () => {
    expect(names(filterFamilies(families, " fam-20 "))).toEqual(["fam-20"]);
    expect(filterFamilies(families, "fam-21")).toEqual([]);
  });
});

describe("finding a family by either of its ids", () => {
  // The registry's ids are numbers here, as a site's may be, so that one id is a part of many.
  const families = [
    family("171", "fam-3"),
    family("17", "fam-19", ["inst-0042"]),
    family("7", "FAM-170"),
    family("70", "fam-20"),
  ];
  const ids = (found: readonly ListedFamily[]): string[] =>
    found.map((each) => each.familyId);

  test("finds a family by a part of its external id, whatever the case of either", () => {
    expect(names(familiesFoundById(families, "FAM-2"))).toEqual(["fam-20"]);
    expect(names(familiesFoundById(families, "am-17"))).toEqual(["FAM-170"]);
  });

  test("finds a family by a part of its registry id", () => {
    expect(ids(familiesFoundById(families, "71"))).toEqual(["171"]);
  });

  test("puts the family one of whose ids is the text first, then those with an id that starts with it, then the rest in the order given", () => {
    expect(ids(familiesFoundById(families, "17"))).toEqual(["17", "171", "7"]);
    expect(ids(familiesFoundById(families, "7"))).toEqual([
      "7",
      "70",
      "171",
      "17",
    ]);
  });

  test("does not find a family by a member's id", () => {
    expect(familiesFoundById(families, "inst-0042")).toEqual([]);
  });

  test("keeps every family while the text is blank, and none where no id contains it", () => {
    expect(familiesFoundById(families, " ")).toBe(families);
    expect(familiesFoundById(families, "fam-21")).toEqual([]);
  });
});

describe("what a member's row says", () => {
  test("sex and affected status in a curator's words, a newer value as unrecognised", () => {
    expect(sexLabel(Sex.FEMALE)).toBe("female");
    expect(sexLabel(Sex.UNKNOWN)).toBe("sex unknown");
    expect(sexLabel(99 as Sex)).toBe("unrecognised");
    expect(affectedLabel(AffectedStatus.UNAFFECTED)).toBe("unaffected");
    expect(affectedLabel(AffectedStatus.UNKNOWN)).toBe("status unknown");
    expect(affectedLabel(99 as AffectedStatus)).toBe("unrecognised");
  });

  test("what was sequenced, or that nothing was", () => {
    expect(sequencingLabel(["exome", "genome"])).toBe("exome, genome");
    expect(sequencingLabel([])).toBe("not sequenced");
  });

  test("whose parent they are, by the children's external ids", () => {
    const trio = create(ListedFamilySchema, {
      familyId: "f-7",
      externalId: "fam-19",
      members: [
        {
          participantId: "p-71",
          externalId: "inst-0042",
          motherParticipantId: "p-72",
          fatherParticipantId: "p-73",
        },
        {
          participantId: "p-74",
          externalId: "inst-0045",
          motherParticipantId: "p-72",
        },
        { participantId: "p-72", externalId: "inst-0043" },
        { participantId: "p-73", externalId: "inst-0044" },
      ],
    });
    const [child, , mother, father] = trio.members;
    expect(relationLabel(mother, trio)).toBe("mother of inst-0042, inst-0045");
    expect(relationLabel(father, trio)).toBe("father of inst-0042");
    expect(relationLabel(child, trio)).toBeNull();
  });
});

describe("a member's phenotype terms", () => {
  const labels = [
    create(PhenotypeTermLabelSchema, {
      termId: "HP:0001263",
      label: "Global developmental delay",
    }),
    create(PhenotypeTermLabelSchema, {
      termId: "HP:9000001",
      label: "An obsolete term",
      obsolete: true,
      replacedByTermId: "HP:0001250",
      replacedByLabel: "Seizure",
    }),
    create(PhenotypeTermLabelSchema, { termId: "HP:9999999" }),
  ];

  test("are shown by label, in the order recorded", () => {
    expect(shownTerms(["HP:9000001", "HP:0001263"], labels)).toEqual([
      {
        termId: "HP:9000001",
        label: "An obsolete term",
        obsolete: true,
        replacedBy: { termId: "HP:0001250", label: "Seizure" },
      },
      {
        termId: "HP:0001263",
        label: "Global developmental delay",
        obsolete: false,
        replacedBy: null,
      },
    ]);
  });

  test("have no label where the release does not know the id, or the answer says nothing of it", () => {
    const unlabelled = { label: null, obsolete: false, replacedBy: null };
    expect(shownTerms(["HP:9999999", "HP:0000001"], labels)).toEqual([
      { termId: "HP:9999999", ...unlabelled },
      { termId: "HP:0000001", ...unlabelled },
    ]);
  });

  test("count as a phenotype, as an age of onset or a note does", () => {
    expect(hasPhenotype(create(MemberSchema, {}))).toBe(false);
    expect(
      hasPhenotype(
        create(MemberSchema, { phenotypeTermsAbsent: ["HP:0001250"] }),
      ),
    ).toBe(true);
    expect(
      hasPhenotype(create(MemberSchema, { ageOfOnset: "Infantile" })),
    ).toBe(true);
    expect(hasPhenotype(create(MemberSchema, { notes: "Hypotonia." }))).toBe(
      true,
    );
  });
});

describe("what a failed read tells a curator", () => {
  test("a fault in the registry's records, with the record the service names", () => {
    const fault = new ConnectError(
      "family 'f-13': the registry holds no external id for it",
      Code.FailedPrecondition,
    );
    expect(familyErrorText(fault, "list")).toContain(
      "family 'f-13': the registry holds no external id for it",
    );
    expect(familyErrorText(fault, "record")).toContain("family 'f-13'");
  });

  test("a registry that gave no answer, as something to try again", () => {
    const unavailable = new ConnectError("unavailable", Code.Unavailable);
    expect(familyErrorText(unavailable, "list")).toContain("Try again");
  });

  test("a Project with no dataset, and a family the registry no longer holds", () => {
    const notFound = new ConnectError("resource not found", Code.NotFound);
    expect(familyErrorText(notFound, "list")).toContain("no dataset");
    expect(familyErrorText(notFound, "record")).toContain("no longer holds");
  });

  test("nothing of a failure it has no reading of", () => {
    const masked = new ConnectError("internal server error", Code.Internal);
    expect(familyErrorText(masked, "list")).toBe(
      "The families could not be loaded.",
    );
    expect(familyErrorText(new TypeError("fetch failed"), "record")).toBe(
      "The clinical record could not be loaded.",
    );
  });
});
