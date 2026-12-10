import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { timestampFromDate } from "@bufbuild/protobuf/wkt";
import {
  type AnalysisInputs,
  AnalysisInputsSchema,
  AnalysisSchema,
} from "@/models/workbench";
import {
  caseAnalysis,
  freeForm,
  variant,
} from "@/models/workbench.test-support";
import { listedAnalysis, openingScenario } from "./analysis-list";

// What the server makes of a Project's Analyses before the page's view lists them. How the view
// groups and narrows them is tested through the view (project-view.test.tsx).

function listed(inputs: AnalysisInputs, createdAt: string) {
  return listedAnalysis(
    create(AnalysisSchema, {
      id: "an_1",
      projectId: "ds-a",
      inputs,
      createdBy: "john.doe@example.org",
      createdAt: timestampFromDate(new Date(createdAt)),
    }),
  );
}

describe("an Analysis as the Project page lists it", () => {
  test("is not made of a row that states no creator", () => {
    // The list is narrowed by the creator, so a blank one would be an Analysis that nobody finds
    // under their own.
    const row = create(AnalysisSchema, {
      id: "an_7",
      projectId: "ds-a",
      inputs: caseAnalysis("f-7"),
      createdAt: timestampFromDate(new Date("2026-08-01T00:00:00Z")),
    });

    expect(() => listedAnalysis(row)).toThrow("an_7");
  });

  test("is not made of a row that states no time of creation", () => {
    const row = create(AnalysisSchema, {
      id: "an_7",
      projectId: "ds-a",
      inputs: caseAnalysis("f-7"),
      createdBy: "john.doe@example.org",
    });

    expect(() => listedAnalysis(row)).toThrow("an_7");
  });
});

describe("the scenario a Project's page opens on", () => {
  const caseAnalysisLast = [
    listed(variant("NM_1.1", "c.5del"), "2026-08-01T00:00:00Z"),
    listed(caseAnalysis("f-7"), "2026-08-03T00:00:00Z"),
    listed(freeForm("Summarise the cohort."), "2026-08-02T00:00:00Z"),
  ];

  test("is the one its URL names, whatever the Project holds", () => {
    expect(openingScenario(caseAnalysisLast, "free_form")).toBe("freeForm");
  });

  test("is that of the Project's newest Analysis for a URL that names none", () => {
    expect(openingScenario(caseAnalysisLast, undefined)).toBe("caseAnalysis");
  });

  test.each([
    ["a name no scenario has", "case_analysis_2"],
    ["a parameter given twice", ["free_form", "variant_classification"]],
  ])(
    "is that of the newest Analysis for a URL that names no one scenario: %s",
    (_what, named) => {
      expect(openingScenario(caseAnalysisLast, named)).toBe("caseAnalysis");
    },
  );

  test("passes over a newest Analysis whose scenario this build does not know", () => {
    const newerBuildLast = [
      listed(freeForm("Summarise the cohort."), "2026-08-02T00:00:00Z"),
      listed(create(AnalysisInputsSchema, {}), "2026-08-09T00:00:00Z"),
    ];

    expect(openingScenario(newerBuildLast, undefined)).toBe("freeForm");
  });

  test("is the first scenario offered for a Project that holds no Analysis", () => {
    expect(openingScenario([], undefined)).toBe("variantClassification");
  });
});
