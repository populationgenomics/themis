import { describe, expect, test } from "bun:test";
import { Effort, EffortSchema } from "@/models/workbench";
import { EFFORT_LEVELS, effortOfLevel, namedEffort } from "./effort";

/** The levels the contract declares: every member of the enum but the one that is no level. */
function declaredLevels(): Effort[] {
  const levels = EffortSchema.values
    .map((value) => value.number as Effort)
    .filter((effort) => effort !== Effort.UNSPECIFIED);
  if (levels.length === 0) throw new Error("the Effort enum declares no level");
  return levels;
}

describe("the mapping of effort levels", () => {
  test.each(declaredLevels())(
    "names member %p of the contract's enum by a word of the provider's that reads back as that member, and by a label",
    (effort) => {
      const named = namedEffort(effort);
      expect(named?.level).toMatch(/\S/);
      expect(named?.label).toMatch(/\S/);
      expect(effortOfLevel(named?.level ?? "")).toBe(effort);
    },
  );

  test("offers a picker every level the contract declares, each once", () => {
    expect(EFFORT_LEVELS.map((entry) => entry.effort).sort()).toEqual(
      declaredLevels().sort(),
    );
  });

  test("names no level for EFFORT_UNSPECIFIED", () => {
    expect(namedEffort(Effort.UNSPECIFIED)).toBeUndefined();
  });

  test("fails on a number that is no member of the enum", () => {
    expect(() => namedEffort(17 as Effort)).toThrow("has no level");
  });

  test("reads a word the contract does not name as no effort", () => {
    expect(effortOfLevel("ultra")).toBeUndefined();
  });
});
