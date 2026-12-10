import { describe, expect, test } from "bun:test";
import { create, type MessageInitShape } from "@bufbuild/protobuf";
import {
  AffectedStatus,
  type DescribeProjectFamilyResponse,
  DescribeProjectFamilyResponseSchema,
  FileSetKind,
} from "@/models/sample-metadata";
import {
  dataLines,
  highlightedTerms,
  kindWords,
  memberKinds,
  membersWithRecord,
  recordContents,
  termCounts,
} from "./model";

// What the Case widget works out from a family's record before it draws anything.

function family(
  init: MessageInitShape<typeof DescribeProjectFamilyResponseSchema>,
): DescribeProjectFamilyResponse {
  return create(DescribeProjectFamilyResponseSchema, init);
}

describe("a highlighted term", () => {
  const siblings = family({
    members: [
      {
        participantId: "brother",
        phenotypeTermsPresent: ["HP:0001250", "HP:9000001"],
        phenotypeTermsAbsent: ["HP:0000407"],
        phenotypeTermLabels: [
          { termId: "HP:0001250", label: "Seizure" },
          { termId: "HP:9000001", label: "A retired term", obsolete: true },
          { termId: "HP:0000407", label: "Sensorineural hearing impairment" },
        ],
      },
      {
        participantId: "sister",
        phenotypeTermsAbsent: ["HP:0001250", "HP:0000407"],
        phenotypeTermLabels: [
          { termId: "HP:0001250", label: "Seizure" },
          { termId: "HP:0000407", label: "Sensorineural hearing impairment" },
        ],
      },
    ],
  });
  const of = (termId: string) => highlightedTerms(siblings, [termId])[0];

  test("says who has it and who was found not to have it, and is of no one state for the family", () => {
    const term = of("HP:0001250");
    expect(term.label).toBe("Seizure");
    expect(term.presentIn.map((member) => member.participantId)).toEqual([
      "brother",
    ]);
    expect(term.absentIn.map((member) => member.participantId)).toEqual([
      "sister",
    ]);
  });

  test("is still listed, with nobody who has it or lacks it, where the record holds it for nobody", () => {
    expect(of("HP:0000252")).toMatchObject({
      id: "HP:0000252",
      label: "",
      presentIn: [],
      absentIn: [],
    });
  });

  test("says that the release marks it obsolete", () => {
    expect(of("HP:9000001").obsolete).toBe(true);
  });

  test("keeps the order the agent gave", () => {
    expect(
      highlightedTerms(siblings, ["HP:0000407", "HP:0001250"]).map(
        (term) => term.id,
      ),
    ).toEqual(["HP:0000407", "HP:0001250"]);
  });

  test("counts as one term however many members it is recorded for, and as a present and an absent one where the members differ", () => {
    expect(termCounts(siblings)).toEqual({ present: 2, absent: 2 });
  });
});

describe("the data a family has", () => {
  const trio = family({
    members: [
      {
        participantId: "child",
        samples: [
          { sampleId: "c-exome", sequencingType: "exome" },
          { sampleId: "c-genome", sequencingType: "genome" },
        ],
      },
      {
        participantId: "mother",
        samples: [{ sampleId: "m-genome", sequencingType: "genome" }],
      },
      { participantId: "father" },
    ],
    fileSets: [
      { kind: FileSetKind.ANNOTATION_TABLES, sampleIds: ["c-genome"] },
      { kind: FileSetKind.ALIGNED_READS, sampleIds: ["c-genome"] },
      { kind: FileSetKind.ALIGNED_READS, sampleIds: ["m-genome"] },
      { kind: 99 as FileSetKind, sampleIds: ["m-genome"] },
    ],
  });

  test("is one line for each sequencing type, with how many members have it and each kind of file set", () => {
    expect(dataLines(trio)).toEqual([
      { sequencingType: "exome", members: 1, kinds: [] },
      {
        sequencingType: "genome",
        members: 2,
        kinds: [
          { kind: FileSetKind.ALIGNED_READS, members: 2 },
          { kind: FileSetKind.ANNOTATION_TABLES, members: 1 },
          { kind: 99 as FileSetKind, members: 1 },
        ],
      },
    ]);
  });

  test("is none for a family nobody of which was sequenced", () => {
    expect(dataLines(family({ members: [{ participantId: "a" }] }))).toEqual(
      [],
    );
  });

  test("of a member is the kinds made from their samples of one type", () => {
    expect(memberKinds(trio, trio.members[0], "genome")).toEqual([
      FileSetKind.ALIGNED_READS,
      FileSetKind.ANNOTATION_TABLES,
    ]);
  });

  test("of a member is no kind where nothing was made from their sample", () => {
    expect(memberKinds(trio, trio.members[0], "exome")).toEqual([]);
  });

  test("of a member is null for a sequencing type they have no sample of", () => {
    expect(memberKinds(trio, trio.members[1], "exome")).toBeNull();
  });
});

describe("a kind of file set", () => {
  test("is named in short and in full", () => {
    expect(kindWords(FileSetKind.GENOME_VCF)).toEqual({
      short: "SNV/indel",
      full: "Small-variant calls",
    });
  });

  test("that this build does not know is named by its number", () => {
    expect(kindWords(99 as FileSetKind)).toEqual({
      short: "Kind 99",
      full: "File sets of kind 99",
    });
  });
});

describe("what lies behind the disclosure", () => {
  test("names members, terms, the description and the clinical records", () => {
    expect(
      recordContents(
        family({
          description: "Seizures in the child.",
          members: [
            {
              participantId: "a",
              phenotypeTermsPresent: ["HP:0001250", "HP:0001263"],
              phenotypeTermsAbsent: ["HP:0000407"],
            },
            { participantId: "b", notes: "Not examined." },
            { participantId: "c" },
          ],
        }),
      ),
    ).toBe(
      "3 members, 2 present and 1 absent term, the registry's description, the clinical records of 2 members",
    );
  });

  test("leaves out what the registry does not record", () => {
    expect(recordContents(family({ members: [{ participantId: "a" }] }))).toBe(
      "1 member, no phenotype terms",
    );
  });

  test("names present terms alone where none is absent", () => {
    expect(
      recordContents(
        family({
          members: [
            { participantId: "a", phenotypeTermsPresent: ["HP:0001250"] },
          ],
        }),
      ),
    ).toBe("1 member, 1 present term, the clinical record of 1 member");
  });
});

test("the members whose clinical record is spelt out are those with one, the affected first", () => {
  expect(
    membersWithRecord(
      family({
        members: [
          {
            participantId: "mother",
            affected: AffectedStatus.UNKNOWN,
            notes: "Not examined.",
          },
          { participantId: "father", affected: AffectedStatus.UNAFFECTED },
          {
            participantId: "child",
            affected: AffectedStatus.AFFECTED,
            ageOfOnset: "Infantile",
          },
        ],
      }),
    ).map((member) => member.participantId),
  ).toEqual(["child", "mother"]);
});
