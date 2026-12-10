import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { createValidator } from "@bufbuild/protovalidate";
import {
  AnalysisInputsSchema,
  AnalysisSchema,
  CaseAnalysisInputsSchema,
} from "@/models/workbench";
import {
  caseAnalysis,
  freeForm,
  SAMPLES,
  scenarioCases,
  variant,
} from "@/models/workbench.test-support";
import {
  analysisDetail,
  analysisTitle,
  isFamilyId,
  requireInputs,
  SCENARIOS,
  scenarioLabel,
  scenarioOfParam,
  scenarioParam,
  splitVariant,
} from "./scenario";

describe("whether a typed value is a family id", () => {
  // Read off the descriptor in one line of pattern matching, where the boundary runs the contract's
  // rules in full: the two have to give one answer, or a form admits what the server then refuses.
  const validator = createValidator();
  const accepted = (familyId: string) =>
    validator.validate(
      CaseAnalysisInputsSchema,
      create(CaseAnalysisInputsSchema, { familyId }),
    ).kind === "valid";

  const ids = [
    "7",
    "f-7",
    "F_7",
    "-",
    "_",
    "f".repeat(64),
    "",
    " ",
    "f 7",
    "f-7 ",
    "f-7\n",
    "f\u00007",
    "f/7",
    "..",
    "f.7",
    "fä7",
    "f".repeat(65),
  ];

  test.each(ids)("%p is judged as the contract's rules judge it", (id) => {
    expect(isFamilyId(id)).toBe(accepted(id));
  });

  test("the ids tried include some the rules accept and some they refuse", () => {
    const verdicts = new Set(ids.map(accepted));
    expect(verdicts).toEqual(new Set([true, false]));
  });
});

describe("how a scenario names its Analysis", () => {
  test("a classification is named by the variant it is about, with no label and nothing beside it", () => {
    expect(analysisTitle(variant("NM_001382309.1", "c.332del"))).toEqual({
      primary: { label: null, text: "NM_001382309.1:c.332del" },
      secondary: null,
    });
  });

  test("a free-form Analysis is named by the opening of its instruction, with no label and nothing beside it", () => {
    expect(analysisTitle(freeForm("Re-review the MYH7 VUS calls."))).toEqual({
      primary: { label: null, text: "Re-review the MYH7 VUS calls." },
      secondary: null,
    });
  });

  test("a case analysis is labelled as one", () => {
    expect(scenarioLabel(caseAnalysis("f-7"))).toBe("Case analysis");
  });

  test("a case analysis whose inputs hold the family's external id is named by it, with the registry's id beside it under its label", () => {
    expect(
      analysisTitle(caseAnalysis("f-7", { familyExternalId: "fam-19" })),
    ).toEqual({
      primary: { label: null, text: "fam-19" },
      secondary: { label: "registry id", text: "f-7" },
    });
  });

  test("a case analysis whose inputs hold no external id is named by the registry's id, labelled as that", () => {
    // A bare number in the name's place would be read as the family's name.
    expect(analysisTitle(caseAnalysis("f-7"))).toEqual({
      primary: { label: "registry id", text: "f-7" },
      secondary: null,
    });
  });

  test("a long free-form instruction is cut at a word boundary, never mid-word", () => {
    const prompt =
      "Summarise gnomAD v4 constraint for SCN2A and flag which missense regions are depleted relative to expectation";
    const title = analysisTitle(freeForm(prompt)).primary.text;
    expect(title.endsWith("…")).toBe(true);
    const kept = title.slice(0, -1);
    // Every word the title shows appears whole in the instruction: it is a prefix, and what follows
    // it there is a space rather than the rest of a word it cut through.
    expect(prompt.startsWith(kept)).toBe(true);
    expect(prompt[kept.length]).toBe(" ");
  });

  test("every scenario the proto declares is named, labelled, and rendered", () => {
    // Read off the oneof descriptor, so a scenario added to the proto fails here until it has a
    // rendering — a hand-written list would only fail when someone remembered to extend it.
    const cases = scenarioCases();
    expect(cases.length).toBeGreaterThan(1);
    // What an unset oneof renders — a scenario this build predates. Compared against rather than
    // checked for length: every fallback is a non-empty string, so a length assertion passes on a
    // scenario that has a sample and no rendering, which is the case this test exists to catch.
    const unrecognised = create(AnalysisInputsSchema, {});
    for (const name of cases) {
      const inputs = SAMPLES[name];
      if (!inputs) throw new Error(`no sample inputs for scenario ${name}`);
      expect(analysisTitle(inputs)).not.toEqual(analysisTitle(unrecognised));
      expect(scenarioLabel(inputs)).not.toBe(scenarioLabel(unrecognised));
      expect(analysisDetail(inputs)).not.toBe(analysisDetail(unrecognised));
    }
  });
});

describe("the scenarios the Project page offers", () => {
  test("are every scenario the proto declares, each once", () => {
    // A scenario the proto gains has to be offered, or nobody can start one from the browser or
    // find one that a tool started.
    const offered: string[] = [...SCENARIOS];
    expect(offered.sort()).toEqual(scenarioCases().sort());
  });

  test("are each named in a URL by the name of its field in the contract", () => {
    expect(scenarioParam("caseAnalysis")).toBe("case_analysis");
  });

  test.each([...SCENARIOS])(
    "are each found again by the name a URL gives it: %s",
    (scenario) => {
      expect(scenarioOfParam(scenarioParam(scenario))).toBe(scenario);
    },
  );

  test("include none for a name that no scenario has", () => {
    expect(scenarioOfParam("case_analysis_2")).toBeNull();
  });
});

describe("the prose of an Analysis's inputs", () => {
  test("is a classification's clinical context", () => {
    expect(
      analysisDetail(variant("NM_1.1", "c.1A>T", "hypotonia, de novo")),
    ).toBe("hypotonia, de novo");
  });

  test("is a free-form Analysis's whole instruction", () => {
    const prompt = "Re-review the MYH7 VUS calls against the current criteria.";
    expect(analysisDetail(freeForm(prompt))).toBe(prompt);
  });

  test("is empty for a case analysis, whose inputs hold the family and no prose", () => {
    // The clinical picture is the registry's.
    expect(
      analysisDetail(caseAnalysis("f-7", { familyExternalId: "fam-19" })),
    ).toBe("");
  });
});

describe("inputs are required to render an Analysis at all", () => {
  test("an Analysis with no inputs raises rather than rendering blank", () => {
    const analysis = create(AnalysisSchema, { id: "an_1" });
    expect(() => requireInputs(analysis)).toThrow("an_1");
  });

  test("a scenario this build predates renders as one, rather than failing the page", () => {
    // An older build reads a newer build's row as an unset oneof (the member it does not know stays
    // an unknown field). Raising here would cost the whole Project listing, which parses every row
    // server-side, for one Analysis it cannot name.
    const unknown = create(AnalysisInputsSchema, {});
    expect(analysisTitle(unknown).primary.text).toBe("Unrecognised scenario");
    expect(scenarioLabel(unknown)).toBe("Unrecognised scenario");
    expect(analysisDetail(unknown)).toBe(
      "This analysis was created by a newer version of Themis and cannot be shown here.",
    );
  });
});

describe("splitting a pasted variant", () => {
  test("a full HGVS string splits into transcript and coding change", () => {
    expect(splitVariant("NM_001382309.1:c.332del")).toEqual({
      transcript: "NM_001382309.1",
      hgvsC: "c.332del",
    });
  });

  test("surrounding whitespace from a paste is dropped", () => {
    expect(splitVariant("  NM_000059.4 : c.7007G>A  ")).toEqual({
      transcript: "NM_000059.4",
      hgvsC: "c.7007G>A",
    });
  });

  test("without a colon neither half is known, so neither is guessed", () => {
    // Create stays disabled on this rather than storing the whole string as a transcript.
    expect(splitVariant("c.332del")).toEqual({ transcript: "", hgvsC: "" });
  });

  test("a protein-level colon in the change stays with the change", () => {
    expect(splitVariant("NM_1.1:c.332del:p.(Asn111ThrfsTer16)")).toEqual({
      transcript: "NM_1.1",
      hgvsC: "c.332del:p.(Asn111ThrfsTer16)",
    });
  });
});
