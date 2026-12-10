import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { timestampFromDate } from "@bufbuild/protobuf/wkt";
import { renderToStaticMarkup } from "react-dom/server";
import {
  type Analysis,
  type AnalysisInputs,
  AnalysisSchema,
} from "@/models/workbench";
import {
  caseAnalysis,
  freeForm,
  variant,
} from "@/models/workbench.test-support";
import { AnalysisCard } from "./analysis-card";

function analysis(inputs: AnalysisInputs): Analysis {
  return create(AnalysisSchema, {
    id: "an_1",
    projectId: "proj_a",
    inputs,
    createdAt: timestampFromDate(new Date("2026-08-01T00:00:00Z")),
  });
}

function card(inputs: AnalysisInputs): string {
  return renderToStaticMarkup(<AnalysisCard analysis={analysis(inputs)} />);
}

/** The card's paragraphs, which is where a scenario's prose goes. */
function paragraphs(html: string): string[] {
  return [...html.matchAll(/<p\b[^>]*>([^<]*)<\/p>/g)].map((match) => match[1]);
}

/** What the card says, in the order it says it: its markup without the tags. */
function text(html: string): string {
  return html.replace(/<[^>]*>/g, "");
}

describe("an Analysis's card on its Project's page", () => {
  test("a classification shows its variant, its clinical context and its scenario", () => {
    const html = card(variant("NM_1.1", "c.1A>T", "hypotonia, de novo"));
    expect(html).toContain("NM_1.1:c.1A&gt;T");
    expect(paragraphs(html)).toEqual(["hypotonia, de novo"]);
    expect(html).toContain("Variant classification");
  });

  test("a free-form Analysis shows its instruction and its scenario", () => {
    const html = card(freeForm("Re-review the MYH7 VUS calls."));
    expect(paragraphs(html)).toEqual(["Re-review the MYH7 VUS calls."]);
    expect(html).toContain("Free-form");
  });

  test("a case analysis shows its family and its scenario, and no paragraph for prose it lacks", () => {
    const html = card(caseAnalysis("f-7"));
    expect(html).toContain("f-7");
    expect(html).toContain("Case analysis");
    // An empty paragraph would still take its gap in the card.
    expect(paragraphs(html)).toEqual([]);
  });

  test("a case analysis that holds its family's external id leads with it, and the registry's id follows under its label", () => {
    const html = card(caseAnalysis("f-7", { familyExternalId: "fam-19" }));
    expect(text(html)).toStartWith("fam-19 registry id f-7");
  });

  test("a case analysis that holds no external id leads with the registry's id under its label", () => {
    // A bare number where a name goes would be read as the family's name.
    const html = card(caseAnalysis("f-7"));
    expect(text(html)).toStartWith("registry id f-7");
  });

  test("links to the Analysis", () => {
    expect(card(caseAnalysis("f-7"))).toContain('href="/analysis/an_1"');
  });
});
