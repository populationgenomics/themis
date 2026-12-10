import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { timestampFromDate } from "@bufbuild/protobuf/wkt";
import { renderToStaticMarkup } from "react-dom/server";
import { type AnalysisInputs, AnalysisSchema } from "@/models/workbench";
import { caseAnalysis, variant } from "@/models/workbench.test-support";
import { AnalysisHeading } from "./analysis-heading";
import { analysisIdentity } from "./analysis-identity";

/** What the Analysis page's app bar says of an Analysis of `inputs`, in the order it says it: the
 *  heading's markup without the tags, drawn from what the page makes of the Analysis's row. */
function heading(inputs: AnalysisInputs): string {
  const analysis = create(AnalysisSchema, {
    id: "an_1",
    sessionId: "sesn_1",
    projectId: "proj_a",
    inputs,
    createdAt: timestampFromDate(new Date("2026-08-01T00:00:00Z")),
  });
  const identity = analysisIdentity(analysis);
  return renderToStaticMarkup(
    <AnalysisHeading
      analysis={{ ...identity, created: { iso: "", pinnedLabel: "(created)" } }}
    />,
  ).replace(/<[^>]*>/g, "");
}

describe("how the Analysis page's app bar names its Analysis", () => {
  test("a case analysis that holds its family's external id is named by it, and the registry's id follows under its label", () => {
    expect(heading(caseAnalysis("f-7", { familyExternalId: "fam-19" }))).toBe(
      "Case analysis(created)fam-19 registry id f-7",
    );
  });

  test("a case analysis that holds no external id is named by the registry's id under its label", () => {
    // A bare number where a name goes would be read as the family's name.
    expect(heading(caseAnalysis("f-7"))).toBe(
      "Case analysis(created)registry id f-7",
    );
  });

  test("a classification is named by its variant, under no label", () => {
    expect(heading(variant("NM_1.1", "c.332del", "hypotonia"))).toBe(
      "Variant classification(created)NM_1.1:c.332del",
    );
  });
});

describe("what the page makes of an Analysis's row", () => {
  test("keeps the row's ids and states when it was created", () => {
    const analysis = create(AnalysisSchema, {
      id: "an_1",
      sessionId: "sesn_1",
      projectId: "proj_a",
      inputs: caseAnalysis("f-7"),
      createdAt: timestampFromDate(new Date("2026-08-01T00:00:00Z")),
    });
    expect(analysisIdentity(analysis)).toMatchObject({
      id: "an_1",
      sessionId: "sesn_1",
      projectId: "proj_a",
      created: { iso: "2026-08-01T00:00:00.000Z" },
    });
  });

  test("states the family of a case analysis, which its widgets read from the registry", () => {
    const analysis = create(AnalysisSchema, {
      id: "an_1",
      inputs: caseAnalysis("f-7", { familyExternalId: "fam-19" }),
      createdAt: timestampFromDate(new Date("2026-08-01T00:00:00Z")),
    });
    expect(analysisIdentity(analysis).familyId).toBe("f-7");
  });

  test("states no family for an Analysis that is no case analysis", () => {
    const analysis = create(AnalysisSchema, {
      id: "an_1",
      inputs: variant("NM_1.1", "c.332del", "hypotonia"),
      createdAt: timestampFromDate(new Date("2026-08-01T00:00:00Z")),
    });
    expect(analysisIdentity(analysis).familyId).toBeNull();
  });

  test("raises for a row with no created_at, rather than drawing a time it does not have", () => {
    const analysis = create(AnalysisSchema, {
      id: "an_1",
      inputs: caseAnalysis("f-7"),
    });
    expect(() => analysisIdentity(analysis)).toThrow("an_1");
  });
});
