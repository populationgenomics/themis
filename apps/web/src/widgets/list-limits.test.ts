import { expect, test } from "bun:test";
import { create, isMessage } from "@bufbuild/protobuf";
import {
  CandidateDiagnoses_CandidateDiagnosisSchema,
  CandidateDiagnosesSchema,
  CaseOverviewSchema,
  ChecklistSchema,
  Svcv4ClassificationSchema,
} from "@/models/widgets";
import { atListLimits } from "./list-limits.test-support";

test("a list holding an element is filled to its limit", () => {
  const oneItem = create(ChecklistSchema, {
    items: [{ id: "ps3", label: "x" }],
  });
  expect(atListLimits(ChecklistSchema, oneItem).items.length).toBe(100);
});

test("the copies of a keyed element get keys of their own, in the first one's shape", () => {
  const twoItems = create(ChecklistSchema, {
    items: [
      { id: "ps-8", label: "x" },
      { id: "ps-9", label: "y" },
    ],
  });
  const ids = atListLimits(ChecklistSchema, twoItems).items.map(
    (item) => item.id,
  );
  expect(ids.slice(0, 5)).toEqual(["ps-8", "ps-9", "pt-0", "pt-1", "pt-2"]);
  expect(new Set(ids).size).toBe(100);
});

test("a keyed list longer than the keys of its shape is refused", () => {
  const oneItem = create(ChecklistSchema, { items: [{ id: "a", label: "x" }] });
  expect(() => atListLimits(ChecklistSchema, oneItem)).toThrow(
    'no value of the shape of "z" is left',
  );
});

test("the copies in a list of distinct values are values of their own, in the first one's shape", () => {
  const oneTerm = create(CaseOverviewSchema, {
    phenotypeSummary: "x",
    highlightedTermIds: ["HP:0000098"],
  });
  expect(atListLimits(CaseOverviewSchema, oneTerm).highlightedTermIds).toEqual([
    "HP:0000098",
    "HP:0000099",
    "HP:0000100",
    "HP:0000101",
    "HP:0000102",
    "HP:0000103",
    "HP:0000104",
    "HP:0000105",
  ]);
});

test("the copies in a list that a rule in CEL holds to distinct elements differ as the caller says", () => {
  const oneDiagnosis = create(CandidateDiagnosesSchema, {
    ranked: [
      {
        id: "e1",
        diagnoses: [{ id: "d1", variants: [{ id: "v1", pos: 100 }] }],
      },
    ],
  });
  const filled = atListLimits(CandidateDiagnosesSchema, oneDiagnosis, {
    "themis.widgets.models.CandidateDiagnoses.Entry.diagnoses": (
      copy,
      number,
    ) => {
      if (!isMessage(copy, CandidateDiagnoses_CandidateDiagnosisSchema)) {
        throw new Error("no diagnosis");
      }
      for (const variant of copy.variants) variant.pos += number;
    },
  });
  expect(
    filled.ranked[0].diagnoses.map((diagnosis) => diagnosis.variants[0].pos),
  ).toEqual([100, 101, 102]);
});

test("a list beneath a repeated element is filled to its limit", () => {
  const oneCell = create(Svcv4ClassificationSchema, {
    codes: [
      { code: "CLN_DNV", cells: [{ cellId: "CLN_DNV.specific.confirmed" }] },
    ],
  });
  const filled = atListLimits(Svcv4ClassificationSchema, oneCell);
  expect([filled.codes.length, filled.codes[63].cells.length]).toEqual([
    64, 64,
  ]);
});

test("an empty list stays empty", () => {
  const noCells = create(Svcv4ClassificationSchema, {
    codes: [{ code: "CLN_DNV" }],
  });
  expect(
    atListLimits(Svcv4ClassificationSchema, noCells).codes[0].cells.length,
  ).toBe(0);
});
