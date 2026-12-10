import { describe, expect, mock, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { timestampFromDate } from "@bufbuild/protobuf/wkt";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import {
  type AnalysisInputs,
  AnalysisInputsSchema,
  AnalysisSchema,
} from "@/models/workbench";
import { caseAnalysis } from "@/models/workbench.test-support";
import { analysisIdentity } from "./analysis-identity";

// Next's bundler resolves a static image import to its source and dimensions, which the app bar's
// logo needs. Bun resolves it to a path, so the import is given the bundler's shape here.
mock.module("../../../../public/themis-logo.svg", () => ({
  default: { src: "/themis-logo.svg", width: 120, height: 120 },
}));

/** The app bar of the Analysis page for an Analysis of `inputs`, as markup: the page's workbench
 *  drawn from what the page makes of the Analysis's row, as `page.tsx` draws it, and its `header`. */
async function appBarMarkup(inputs: AnalysisInputs): Promise<string> {
  const { Workbench } = await import("./workbench");
  const analysis = create(AnalysisSchema, {
    id: "an_1",
    sessionId: "sesn_1",
    projectId: "proj_a",
    inputs,
    createdAt: timestampFromDate(new Date("2026-08-01T00:00:00Z")),
  });
  const html = renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <Workbench
        userEmail="user@localhost"
        analysis={analysisIdentity(analysis)}
      />
    </QueryClientProvider>,
  );
  const header = html.match(/<header\b[\s\S]*?<\/header>/);
  if (header === null) throw new Error("the page drew no app bar");
  return header[0];
}

/** What the app bar says, in the order it says it. */
async function appBar(inputs: AnalysisInputs): Promise<string> {
  return (await appBarMarkup(inputs)).replace(/<[^>]*>/g, "");
}

/** Where the app bar's link back to the Project leads. */
async function backLink(inputs: AnalysisInputs): Promise<string> {
  const link = (await appBarMarkup(inputs)).match(/href="(\/project\/[^"]*)"/);
  if (link === null) throw new Error("the app bar has no link to the Project");
  return link[1].replaceAll("&amp;", "&");
}

describe("the Analysis page's link back to its Project", () => {
  test("leads to the Project page's list of the Analysis's scenario", async () => {
    expect(await backLink(caseAnalysis("f-7"))).toBe(
      "/project/proj_a?scenario=case_analysis",
    );
  });

  test("leads to the Project page, naming no scenario, for a scenario this build does not know", async () => {
    expect(await backLink(create(AnalysisInputsSchema, {}))).toBe(
      "/project/proj_a",
    );
  });
});

describe("the Analysis page's app bar", () => {
  test("names a case analysis by its family's external id, with the registry's id after it under its label", async () => {
    expect(
      await appBar(caseAnalysis("f-7", { familyExternalId: "fam-19" })),
    ).toContain("fam-19 registry id f-7");
  });

  test("names a case analysis that holds no external id by the registry's id under its label, and by no bare id", async () => {
    const bar = await appBar(caseAnalysis("f-7"));
    expect(bar).toContain("registry id f-7");
    expect(bar.split("f-7")).toHaveLength(2);
  });
});
