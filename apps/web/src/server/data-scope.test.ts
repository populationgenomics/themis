import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { AnalysisInputsSchema, DataScopeSchema } from "@/models/workbench";
import { SAMPLES, scenarioCases } from "@/models/workbench.test-support";
import { dataScopeFor } from "./data-scope";

/** One sample of every scenario the proto declares. */
function samples() {
  return scenarioCases().map((name) => {
    const inputs = SAMPLES[name];
    if (!inputs) throw new Error(`no sample inputs for scenario ${name}`);
    return [name, inputs] as const;
  });
}

/** A data scope as a create request states it. */
function stated(familyIds: string[]) {
  return create(DataScopeSchema, { familyIds });
}

describe("the data scope a new Analysis gets", () => {
  test("every scenario the proto declares has a default", () => {
    // A scenario added to the proto without one would fail every create that states no scope.
    expect(samples().length).toBeGreaterThan(0);
    for (const [, inputs] of samples()) {
      expect(() => dataScopeFor(inputs, undefined)).not.toThrow();
    }
  });

  test.each(["variantClassification", "freeForm"])(
    "%s defaults to the empty scope",
    (name) => {
      const inputs = SAMPLES[name];
      if (!inputs) throw new Error(`no sample inputs for scenario ${name}`);
      expect(dataScopeFor(inputs, undefined)).toEqual({ familyIds: [] });
    },
  );

  test.each(["variantClassification", "freeForm"])(
    "%s takes a stated scope as stated, also where it lists no family",
    (name) => {
      const inputs = SAMPLES[name];
      if (!inputs) throw new Error(`no sample inputs for scenario ${name}`);
      expect(dataScopeFor(inputs, stated(["f-2", "f-1"]))).toEqual({
        familyIds: ["f-2", "f-1"],
      });
      expect(dataScopeFor(inputs, stated([]))).toEqual({ familyIds: [] });
    },
  );

  test("inputs carrying no scenario raise rather than getting a scope", () => {
    expect(() =>
      dataScopeFor(create(AnalysisInputsSchema, {}), undefined),
    ).toThrow(/no scenario/);
  });
});
