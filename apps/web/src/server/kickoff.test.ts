import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { createValidator } from "@bufbuild/protovalidate";
import { AnalysisInputsSchema } from "@/models/workbench";
import {
  caseAnalysis,
  freeForm,
  SAMPLES,
  scenarioCases,
  variant,
} from "@/models/workbench.test-support";
import {
  defaultCaseAnalysisKickoffBody,
  kickoffText,
  OUTLINES,
} from "./kickoff";

// The second and third paragraph of a case analysis's default body, as they are sent.
const HOW_FAR_THE_SEARCH_GOES =
  "Make the obvious checks first. Stop as soon as you hold a strong candidate. Until then, keep going deeper. Look at what you have not yet looked at in the family's data, the annotations and the literature. Do not take a variant's annotations as all that can be known about it: where they fall short, work out its effect yourself, from the sequence and the reads, with code that you write. Form hypotheses about the cause and test them against the data and the literature. End without a candidate only when nothing is left that could plausibly hold the cause. Follow a lead as far as its fit to the family justifies, and no further.";
const GENES_WITHOUT_A_KNOWN_DISEASE =
  "A gene without a known disease can hold the cause. A candidate in such a gene belongs on the list as a possible new disease gene and is ranked by the strength of its evidence, like every other candidate. Do not set a candidate aside or rank it lower because its gene has no known disease.";

/** The outline registered for a scenario, by its oneof case: none for a scenario with no entry. */
function registeredOutline(name: string): ReadonlyArray<{ heading: string }> {
  const outlines: Record<
    string,
    ReadonlyArray<{ heading: string }> | undefined
  > = OUTLINES;
  return outlines[name] ?? [];
}

/** The lines of a kickoff that have the shape of an outline's section: numbered, heading in bold. */
function sectionLines(text: string): string[] {
  return text.split("\n").filter((line) => /^\d+\. \*\*.+?\*\* /.test(line));
}

describe("the instruction a session opens with", () => {
  test("a classification carries every input the scenario collects", () => {
    // Each field is collected because the agent needs it; one dropped from the template reaches the
    // agent nowhere else, and the run proceeds without it.
    const text = kickoffText(
      variant(
        "NM_000059.4",
        "c.7007G>A",
        "predictive testing, no tumour tissue",
      ),
    );
    expect(text).toContain("NM_000059.4");
    expect(text).toContain("c.7007G>A");
    expect(text).toContain("predictive testing, no tumour tissue");
  });

  test("every scenario's kickoff ends with the outline registered for it, and holds no other section line", () => {
    // Walks every scenario the proto declares, so a kickoff that closes with an outline no entry
    // registers fails here, as does one built from another scenario's outline. The sections are the
    // kickoff's last lines, one per line in the outline's order: a section dropped, reordered, or
    // followed by anything else fails too.
    const outlined = [];
    for (const name of scenarioCases()) {
      const inputs = SAMPLES[name];
      if (!inputs) throw new Error(`no sample inputs for scenario ${name}`);
      const sections = registeredOutline(name);
      const lines = kickoffText(inputs).split("\n");
      const found = sectionLines(lines.join("\n"));
      expect(found).toHaveLength(sections.length);
      expect(lines.slice(lines.length - sections.length)).toEqual(found);
      sections.forEach((section, i) => {
        expect(found[i]).toStartWith(`${i + 1}. **${section.heading}** `);
      });
      if (sections.length > 0) outlined.push(name);
    }
    expect(outlined.length).toBeGreaterThan(1);
    expect(outlined.length).toBe(Object.keys(OUTLINES).length);
  });

  test("a case analysis opens with the request the agent's declaration routes to the family skill, naming the family by the id its inputs hold", () => {
    // The routing sentence in agents/analysis.agent.yaml names this request by its verb phrase.
    const [opening] = kickoffText(caseAnalysis("f-7")).split("\n");
    expect(opening).toBe("Analyse the case of family f-7.");
  });

  test("a case analysis's document holds the two widgets directly after its title, Case and then Candidates, before Search", () => {
    // The two widgets are the document's first view, so no part stands between the title and them.
    const headings = OUTLINES.caseAnalysis.map((section) => section.heading);
    expect(headings.slice(0, 3)).toEqual(["Title", "Case", "Candidates"]);
    expect(headings.indexOf("Search")).toBeGreaterThan(2);
  });

  test("a case analysis names no proband and states no clinical context", () => {
    // Who is affected, and with what, is the registry's to say: the kickoff sends the agent there.
    const text = kickoffText(caseAnalysis("f-7")).toLowerCase();
    expect(text).not.toContain("proband");
    expect(text).not.toContain("clinical context");
    expect(text).toContain("registry");
    expect(text).toContain("every affected member");
  });

  test("a case analysis asks for the two assumptions only where several members are affected", () => {
    // A family with one affected member has no shared cause to assume. Both the instruction and
    // the outline name the assumptions, so every clause that does has to carry the condition.
    const clauses = kickoffText(caseAnalysis("f-7"))
      .split(/[.;\n]/)
      .filter((clause) => clause.includes("share a cause"));
    expect(clauses.length).toBeGreaterThan(1);
    for (const clause of clauses) {
      expect(clause.trim().toLowerCase()).toStartWith("where several");
    }
  });

  test("a case analysis's default body says how far the search goes and then that a gene without a known disease can hold the cause, word for word, between the paragraph on the family and the one on the list", () => {
    // Runs of the scenario are compared on this text, so a reworded sentence is another kickoff.
    const paragraphs = defaultCaseAnalysisKickoffBody().split("\n\n");
    expect(paragraphs[0]).toEndWith("on the assumption that they do not.");
    expect(paragraphs.slice(1, 3)).toEqual([
      HOW_FAR_THE_SEARCH_GOES,
      GENES_WITHOUT_A_KNOWN_DISEASE,
    ]);
    expect(paragraphs[3]).toStartWith("End with a list of at most ten entries");
  });

  test("no other scenario's kickoff holds either of those two paragraphs", () => {
    const others = scenarioCases().filter((name) => name !== "caseAnalysis");
    expect(others.length).toBeGreaterThan(1);
    for (const name of others) {
      const inputs = SAMPLES[name];
      if (!inputs) throw new Error(`no sample inputs for scenario ${name}`);
      const text = kickoffText(inputs);
      expect(text).not.toContain(HOW_FAR_THE_SEARCH_GOES);
      expect(text).not.toContain(GENES_WITHOUT_A_KNOWN_DISEASE);
    }
  });

  test("a case analysis that states no body gets the first line, a blank line and the default body", () => {
    const text = kickoffText(caseAnalysis("f-7"));
    const [opening] = text.split("\n");
    expect(text).toBe(`${opening}\n\n${defaultCaseAnalysisKickoffBody()}`);
  });

  test("a case analysis whose body is the default gets the kickoff of one that states none", () => {
    expect(
      kickoffText(
        caseAnalysis("f-7", { kickoffBody: defaultCaseAnalysisKickoffBody() }),
      ),
    ).toBe(kickoffText(caseAnalysis("f-7")));
  });

  test("a case analysis's kickoff is the same with the family's external id in its inputs as without, and never holds it", () => {
    // The external id is a label for people. The agent is told the family by the registry's id,
    // and reads what the family is called from the registry.
    const named = kickoffText(
      caseAnalysis("f-7", { familyExternalId: "fam-19" }),
    );
    expect(named).toBe(kickoffText(caseAnalysis("f-7")));
    expect(named).not.toContain("fam-19");
  });

  test("a case analysis's stated body replaces the default as given, with the whitespace around it, after the same first line", () => {
    const body =
      "\n  Search the mitochondrial genome only.\n\nWrite one paragraph.\n";
    const [opening] = kickoffText(caseAnalysis("f-7")).split("\n");
    expect(kickoffText(caseAnalysis("f-7", { kickoffBody: body }))).toBe(
      `${opening}\n\n${body}`,
    );
  });

  test("a case analysis's body that opens with another family's first line follows the first line of its own family", () => {
    // The family comes from the inputs' id alone, which is also what the data scope is made from.
    const [own] = kickoffText(caseAnalysis("f-7")).split("\n");
    const [other] = kickoffText(caseAnalysis("f-8")).split("\n");
    expect(other).not.toBe(own);
    expect(
      kickoffText(
        caseAnalysis("f-7", { kickoffBody: `${other}\n\nDo the rest.` }),
      ),
    ).toBe(`${own}\n\n${other}\n\nDo the rest.`);
  });

  test("the default body of a case analysis is one the contract accepts as a stated body", () => {
    // The create form shows the default for editing and sends an edited one as a stated body, so
    // the default has to pass the rules that a stated body is held to.
    const verdict = createValidator().validate(
      AnalysisInputsSchema,
      caseAnalysis("f-7", { kickoffBody: defaultCaseAnalysisKickoffBody() }),
    );
    expect(verdict.kind).toBe("valid");
  });

  test("a free-form instruction reaches the agent as written", () => {
    const prompt = "Re-review the MYH7 VUS calls against the current criteria.";
    expect(kickoffText(freeForm(prompt))).toBe(prompt);
  });

  test("inputs carrying no scenario raise rather than opening an empty run", () => {
    // The boundary rejects these, so reaching here without a case is a fault. Unlike the display
    // path (`lib/scenario.ts`), which renders an unrecognised scenario: nothing is asked of the
    // agent on its behalf, so there is nothing to degrade to.
    expect(() => kickoffText(create(AnalysisInputsSchema, {}))).toThrow(
      /no scenario/,
    );
  });

  test("every scenario the proto declares has a kickoff", () => {
    // Read off the oneof descriptor, so a scenario added to the proto fails here until it has one —
    // otherwise the first Analysis created from it raises at create time instead.
    const cases = scenarioCases();
    expect(cases.length).toBeGreaterThan(1);
    for (const name of cases) {
      const inputs = SAMPLES[name];
      if (!inputs) throw new Error(`no sample inputs for scenario ${name}`);
      expect(kickoffText(inputs).length).toBeGreaterThan(0);
    }
  });
});
