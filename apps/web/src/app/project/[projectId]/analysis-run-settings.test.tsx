import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { renderToStaticMarkup } from "react-dom/server";
import { AnalysisSchema, Effort } from "@/models/workbench";
import { AnalysisRunSettings } from "./analysis-run-settings";

/** What the element draws for an Analysis that records `run`. */
function drawn(run: { modelId?: string; effort?: Effort }): string {
  return renderToStaticMarkup(
    <AnalysisRunSettings
      analysis={create(AnalysisSchema, { id: "an_1", ...run })}
    />,
  );
}

/** What the markup says: itself without the tags. */
function text(html: string): string {
  return html.replace(/<[^>]*>/g, "");
}

describe("the model and effort level of an Analysis, as text", () => {
  test("names the model by its id and the level by its label", () => {
    const html = drawn({ modelId: "model-b", effort: Effort.XHIGH });
    expect(text(html)).toBe("model-b · Extra high effort");
  });

  test("names the model alone for an Analysis that records no level", () => {
    expect(text(drawn({ modelId: "model-b" }))).toBe("model-b");
  });

  test("draws nothing, no empty element either, for an Analysis that records no model", () => {
    expect(drawn({})).toBe("");
  });
});
