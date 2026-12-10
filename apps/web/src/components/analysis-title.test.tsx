import { describe, expect, test } from "bun:test";
import { renderToStaticMarkup } from "react-dom/server";
import { analysisTitle } from "@/lib/scenario";
import { caseAnalysis, variant } from "@/models/workbench.test-support";
import { AnalysisTitleLine } from "./analysis-title";

/** The title line of a case analysis of family `f-7`, called `familyExternalId` where one is
 *  given, taken apart: the element that holds the name, the element that holds the registry's id,
 *  and what the line reads after the name. */
function line(familyExternalId?: string) {
  const html = renderToStaticMarkup(
    <AnalysisTitleLine
      title={analysisTitle(caseAnalysis("f-7", { familyExternalId }))}
    />,
  );
  const name = html.match(/<bdi class="([^"]*)">([^<]*)<\/bdi>/);
  const id = html.match(/<span dir="ltr" class="([^"]*)">(.*?)<\/span>$/);
  if (id === null) throw new Error(`the line draws no id: ${html}`);
  return {
    name: name && { classes: name[1].split(" "), text: name[2] },
    id: { classes: id[1].split(" "), text: id[2].replace(/<[^>]*>/g, "") },
    afterName:
      name &&
      html.slice((name.index ?? 0) + name[0].length).replace(/<[^>]*>/g, ""),
  };
}

describe("the title line of an Analysis of a family", () => {
  test("holds the name in an element that isolates its direction, and the registry's id after it under its label", () => {
    const drawn = line("fam-19");
    expect(drawn.name?.text).toBe("fam-19");
    expect(drawn.afterName).toBe(" registry id f-7");
    expect(drawn.id.text).toBe("registry id f-7");
  });

  test("holds a name at its bound that opens with a right-to-left override whole in that element, and the id after it, left to right", () => {
    // A name is stated by a client. Outside an isolating element its override would run on into
    // the id and draw it reversed.
    const name = `‮${"x".repeat(254)}`;
    const drawn = line(name);
    expect(drawn.name?.text).toBe(name);
    expect(drawn.afterName).toBe(" registry id f-7");
  });

  test("lets the name be cut where the line ends and never the id", () => {
    // Static markup has no layout, so this reads the two classes that decide which part gives
    // way: with one line for both, a long name pushed the id out of sight.
    const drawn = line("fam-19");
    expect(drawn.name?.classes).toContain("min-w-0");
    expect(drawn.name?.classes).toContain("truncate");
    expect(drawn.id.classes).toContain("shrink-0");
    expect(drawn.id.classes).not.toContain("min-w-0");
  });

  test("holds the registry's id alone, under its label, where the inputs hold no name", () => {
    const drawn = line();
    expect(drawn.name).toBeNull();
    expect(drawn.id.text).toBe("registry id f-7");
    expect(drawn.id.classes).toContain("shrink-0");
  });
});

test("the title line of a classification holds the variant as a name, and no id", () => {
  const html = renderToStaticMarkup(
    <AnalysisTitleLine title={analysisTitle(variant("NM_1.1", "c.332del"))} />,
  );
  expect(html.replace(/<[^>]*>/g, "")).toBe("NM_1.1:c.332del");
  expect(html).toContain("<bdi");
  expect(html).not.toContain('dir="ltr"');
});
