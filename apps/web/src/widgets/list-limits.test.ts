import { expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { ChecklistSchema, Svcv4ClassificationSchema } from "@/models/widgets";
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
    'no key of the shape of "z" is left',
  );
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
