import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { createValidator } from "@bufbuild/protovalidate";
import { DataScopeSchema } from "@/models/workbench";
import { familyScopeRules } from "./family-scope";

describe("the rules read off the contract for the families of a data scope", () => {
  // Read off the descriptor, where the boundary runs the contract's rules in full: the two have to
  // give one answer, or a form admits what the server then refuses.
  const validator = createValidator();
  const accepted = (familyIds: string[]) =>
    validator.validate(DataScopeSchema, create(DataScopeSchema, { familyIds }))
      .kind === "valid";
  const { idPattern, maxFamilies } = familyScopeRules();

  const ids = [
    "7",
    "f-7",
    "F_7",
    "-",
    "f".repeat(64),
    "",
    " ",
    "f 7",
    "f/7",
    "fä7",
    "f-7\n",
    "f".repeat(65),
  ];

  test.each(ids)(
    "the id %p is judged as the contract's rules judge it",
    (id) => {
      expect(idPattern.test(id)).toBe(accepted([id]));
    },
  );

  test("the ids tried include some the rules accept and some they refuse", () => {
    const verdicts = new Set(ids.map((id) => accepted([id])));
    expect(verdicts).toEqual(new Set([true, false]));
  });

  test("the most families is the largest scope the contract's rules accept", () => {
    const distinct = (count: number) =>
      Array.from({ length: count }, (_, index) => `f-${index}`);
    expect(accepted(distinct(maxFamilies))).toBe(true);
    expect(accepted(distinct(maxFamilies + 1))).toBe(false);
  });
});
