import { describe, expect, test } from "bun:test";
import { create, toJson } from "@bufbuild/protobuf";
import { createValidator } from "@bufbuild/protovalidate";
import { familyScopeRules } from "@/lib/family-scope";
import {
  type ListedFamily,
  ListedFamilySchema,
} from "@/models/sample-metadata";
import {
  AnalysisInputsSchema,
  CreateAnalysisRequestSchema,
  DataScopeSchema,
} from "@/models/workbench";
import { scenarioCases } from "@/models/workbench.test-support";
import { defaultCaseAnalysisKickoffBody } from "@/server/kickoff";
import {
  buildInputs,
  type ComposerFields,
  createRequest,
  type FamilyEntry,
  familyIdProblem,
  familySearchProblem,
  initialFields,
  kickoffBodyProblem,
  pickedScopeProblem,
  SCENARIOS,
  scopeFamiliesProblem,
  typedFamilyIds,
  withTypedFamiliesListed,
} from "./composer-inputs";

/** The body the form shows for a case analysis's kickoff before any edit. */
const SHOWN_BODY = defaultCaseAnalysisKickoffBody();

const EMPTY: ComposerFields = {
  variant: "",
  clinicalContext: "",
  pickedFamily: null,
  familySearch: "",
  typedFamilyId: "",
  kickoffBody: "",
  prompt: "",
  pickedScopeFamilies: [],
  scopeFamilySearch: "",
  typedScopeFamilyIds: "",
};

/** Fields a curator could have typed, complete for every scenario where the families are typed,
 *  as they are when the Project's listing could not be loaded. Nothing is picked. */
const FILLED: ComposerFields = {
  variant: " NM_001382309.1:c.332del ",
  clinicalContext: " de novo, developmental delay ",
  pickedFamily: null,
  familySearch: "",
  typedFamilyId: " f-7 ",
  kickoffBody: " Search the mitochondrial genome only. ",
  prompt: " Re-review the MYH7 VUS calls. ",
  pickedScopeFamilies: [],
  scopeFamilySearch: "",
  typedScopeFamilyIds: " f-9, f-10 ",
};

/** A family of a Project's listing, by the registry's id and the external id. */
function listed(familyId: string, externalId: string): ListedFamily {
  return create(ListedFamilySchema, { familyId, externalId });
}

/** `count` family ids, each different from the others. */
function distinctFamilyIds(count: number): string[] {
  return Array.from({ length: count }, (_, index) => `f-${index + 1}`);
}

// Characters no font draws, built from their code points so that none sits unseen in this file.
const ZERO_WIDTH_SPACE = String.fromCharCode(0x200b);
const BYTE_ORDER_MARK = String.fromCharCode(0xfeff);
const SOFT_HYPHEN = String.fromCharCode(0xad);
const NO_BREAK_SPACE = String.fromCharCode(0xa0);
const NUL = String.fromCharCode(0);

describe("the scenarios the composer offers", () => {
  test("are every scenario the proto declares, each once", () => {
    // A scenario the proto gains has to get a form here, or nobody can start one from the browser.
    const offered: string[] = [...SCENARIOS];
    expect(offered.sort()).toEqual(scenarioCases().sort());
  });
});

describe("the fields of a form that nobody has typed in", () => {
  test("hold the default body as a case analysis's kickoff body", () => {
    expect(initialFields(SHOWN_BODY).kickoffBody).toBe(SHOWN_BODY);
  });

  test("build, once a family id is typed, a case analysis's request that states no body", () => {
    // A form that opened with any other body would build no request, or one that states a body.
    const request = createRequest(
      "proj_a",
      "caseAnalysis",
      { ...initialFields(SHOWN_BODY), typedFamilyId: "f-7" },
      SHOWN_BODY,
      "typed",
    );
    if (request === null) throw new Error("the composer built no request");
    expect(toJson(AnalysisInputsSchema, request.inputs)).toEqual({
      caseAnalysis: { familyId: "f-7" },
    });
  });
});

describe("the inputs a scenario's fields amount to", () => {
  test.each([...SCENARIOS])(
    "%s has none while its fields are empty",
    (scenario) => {
      expect(buildInputs(scenario, EMPTY, SHOWN_BODY, "typed")).toBeNull();
    },
  );

  test.each([...SCENARIOS])(
    "%s has inputs of its own scenario that the boundary's rules accept",
    (scenario) => {
      const inputs = buildInputs(scenario, FILLED, SHOWN_BODY, "typed");
      if (inputs === null) throw new Error(`${scenario} built no inputs`);
      expect(inputs.scenario.case).toBe(scenario);
      const verdict = createValidator().validate(AnalysisInputsSchema, inputs);
      expect(verdict.kind).toBe("valid");
    },
  );

  test.each([
    ["spaces", " f-7 "],
    ["a tab and a line break", "\tf-7\n"],
    [
      "a zero-width space and a byte-order mark",
      `${ZERO_WIDTH_SPACE}f-7${BYTE_ORDER_MARK}`,
    ],
  ])(
    "a case analysis with the body left as shown holds a family id typed between %s without that padding, and nothing else",
    (_padding, typedFamilyId) => {
      const inputs = buildInputs(
        "caseAnalysis",
        { ...FILLED, typedFamilyId, kickoffBody: SHOWN_BODY },
        SHOWN_BODY,
        "typed",
      );
      if (inputs === null) throw new Error("the composer built no inputs");
      expect(toJson(AnalysisInputsSchema, inputs)).toEqual({
        caseAnalysis: { familyId: "f-7" },
      });
    },
  );

  test("a case analysis whose body differs from the one shown only in the whitespace around it holds no body", () => {
    const inputs = buildInputs(
      "caseAnalysis",
      { ...FILLED, kickoffBody: `\n${SHOWN_BODY}\n  ` },
      SHOWN_BODY,
      "typed",
    );
    if (inputs === null) throw new Error("the composer built no inputs");
    expect(toJson(AnalysisInputsSchema, inputs)).toEqual({
      caseAnalysis: { familyId: "f-7" },
    });
  });

  test("a case analysis with an edited body holds it as typed, without the whitespace around it", () => {
    const kickoffBody = `${SHOWN_BODY}\n\nSearch the mitochondrial genome as well.`;
    const inputs = buildInputs(
      "caseAnalysis",
      { ...FILLED, kickoffBody: `  ${kickoffBody}\n` },
      SHOWN_BODY,
      "typed",
    );
    if (inputs === null) throw new Error("the composer built no inputs");
    expect(toJson(AnalysisInputsSchema, inputs)).toEqual({
      caseAnalysis: { familyId: "f-7", kickoffBody },
    });
  });

  test.each([
    ["emptied", ""],
    ["of whitespace alone", " \n\t"],
  ])(
    "a case analysis with a body %s has none, so Create stays disabled",
    (_what, kickoffBody) => {
      expect(
        buildInputs(
          "caseAnalysis",
          { ...FILLED, kickoffBody },
          SHOWN_BODY,
          "typed",
        ),
      ).toBeNull();
    },
  );

  test.each([10_000, 10_001])(
    "a case analysis with a body of %d characters has inputs exactly if the boundary's rules accept that body",
    (length) => {
      const kickoffBody = "x".repeat(length);
      const accepted =
        createValidator().validate(
          AnalysisInputsSchema,
          create(AnalysisInputsSchema, {
            scenario: {
              case: "caseAnalysis",
              value: { familyId: "f-7", kickoffBody },
            },
          }),
        ).kind === "valid";
      const built = buildInputs(
        "caseAnalysis",
        { ...FILLED, kickoffBody },
        SHOWN_BODY,
        "typed",
      );
      expect(built !== null).toBe(accepted);
      expect(accepted).toBe(length === 10_000);
    },
  );

  test.each([
    ["a slash", "f/7"],
    ["a space", "f 7"],
    ["a zero-width space", `f${ZERO_WIDTH_SPACE}7`],
    ["a non-ASCII letter", "fä7"],
    ["65 characters", "f".repeat(65)],
  ])(
    "a case analysis of a family id with %s has none, so Create stays disabled",
    (_what, typedFamilyId) => {
      expect(
        buildInputs(
          "caseAnalysis",
          { ...EMPTY, typedFamilyId, kickoffBody: SHOWN_BODY },
          SHOWN_BODY,
          "typed",
        ),
      ).toBeNull();
    },
  );
});

describe("the request the composer sends", () => {
  test.each([
    ["a list of families", FILLED.typedScopeFamilyIds],
    ["a list that breaks the contract's rules", "f/9, f-10, f-10"],
  ])(
    "for a scenario other than free-form holds the Project and the scenario's inputs, and neither a data scope nor a ClinVar mask, whatever the free-form form holds: %s",
    (_what, typedScopeFamilyIds) => {
      const others = SCENARIOS.filter((scenario) => scenario !== "freeForm");
      // Non-empty rules out a vacuous pass.
      expect(others.length).toBeGreaterThan(0);
      for (const scenario of others) {
        const request = createRequest(
          "proj_a",
          scenario,
          { ...FILLED, typedScopeFamilyIds },
          SHOWN_BODY,
          "typed",
        );
        if (request === null) throw new Error(`${scenario} built no request`);
        expect(Object.keys(request).sort()).toEqual(["inputs", "projectId"]);
        expect(request.projectId).toBe("proj_a");
        expect(request.inputs.scenario.case).toBe(scenario);
      }
    },
  );

  test.each([...SCENARIOS])("is none while %s has no inputs", (scenario) => {
    expect(
      createRequest("proj_a", scenario, EMPTY, SHOWN_BODY, "typed"),
    ).toBeNull();
  });
});

describe("the family a case analysis names, by where the Project's listing stands", () => {
  const request = (fields: Partial<ComposerFields>, entry: FamilyEntry) =>
    createRequest(
      "proj_a",
      "caseAnalysis",
      { ...EMPTY, kickoffBody: SHOWN_BODY, ...fields },
      SHOWN_BODY,
      entry,
    );

  test("is the picked family's registry id, with the external id of its listing, once the listing has loaded, whatever was typed before", () => {
    const built = request(
      { pickedFamily: listed("f-7", "fam-19"), typedFamilyId: "f-8" },
      "picked",
    );
    if (built === null) throw new Error("the composer built no request");
    expect(toJson(AnalysisInputsSchema, built.inputs)).toEqual({
      caseAnalysis: { familyId: "f-7", familyExternalId: "fam-19" },
    });
  });

  test("is the typed registry id, with no external id, where no listing could be loaded, whatever was picked before", () => {
    // Nobody stated what the typed family is called, and an earlier pick is another family.
    const built = request(
      { pickedFamily: listed("f-7", "fam-19"), typedFamilyId: "f-8" },
      "typed",
    );
    if (built === null) throw new Error("the composer built no request");
    expect(toJson(AnalysisInputsSchema, built.inputs)).toEqual({
      caseAnalysis: { familyId: "f-8" },
    });
  });

  test("is none while no family is picked from a loaded listing, so a typed id that names no family is never sent", () => {
    expect(request({ typedFamilyId: "f-7" }, "picked")).toBeNull();
  });

  test("is none until the listing has loaded or failed", () => {
    expect(
      request(
        { pickedFamily: listed("f-7", "fam-19"), typedFamilyId: "f-7" },
        "pending",
      ),
    ).toBeNull();
  });
});

describe("the data scope a free-form request states from picked families", () => {
  const request = (fields: Partial<ComposerFields>, entry: FamilyEntry) =>
    createRequest(
      "proj_a",
      "freeForm",
      { ...EMPTY, prompt: "Compare the two families.", ...fields },
      SHOWN_BODY,
      entry,
    );

  test("lists their registry ids in picked order, whatever was typed before", () => {
    const built = request(
      {
        pickedScopeFamilies: [listed("f-9", "fam-21"), listed("f-7", "fam-19")],
        typedScopeFamilyIds: "f-1",
      },
      "picked",
    );
    if (built?.dataScope === undefined) throw new Error("no data scope");
    expect(toJson(DataScopeSchema, built.dataScope)).toEqual({
      familyIds: ["f-9", "f-7"],
    });
  });

  test.each<FamilyEntry>(["picked", "pending"])(
    "is absent with no family picked, where the families are %s",
    (entry) => {
      const built = request({ typedScopeFamilyIds: "f-1" }, entry);
      if (built === null) throw new Error("the composer built no request");
      expect(Object.keys(built).sort()).toEqual(["inputs", "projectId"]);
    },
  );

  const { maxFamilies } = familyScopeRules();

  test.each([maxFamilies, maxFamilies + 1])(
    "of %d picked families makes a request exactly if the contract admits that many, and a problem is stated exactly if it does not",
    (count) => {
      const pickedScopeFamilies = distinctFamilyIds(count).map((familyId) =>
        listed(familyId, `fam-${familyId}`),
      );
      const admitted = count === maxFamilies;
      expect(request({ pickedScopeFamilies }, "picked") !== null).toBe(
        admitted,
      );
      expect(pickedScopeProblem(pickedScopeFamilies) === null).toBe(admitted);
    },
  );
});

describe("text in a field that finds families", () => {
  const families = [listed("f-7", "fam-19"), listed("f-8", "fam-20")];
  const request = (fields: Partial<ComposerFields>, entry: FamilyEntry) =>
    createRequest(
      "proj_a",
      "freeForm",
      { ...EMPTY, prompt: "Compare the two families.", ...fields },
      SHOWN_BODY,
      entry,
    );

  test.each<FamilyEntry>(["picked", "pending"])(
    "blocks a free-form request where the families are %s, so that text which finds a family is never sent as an empty scope",
    (entry) => {
      expect(request({ scopeFamilySearch: "fam-19" }, entry)).toBeNull();
    },
  );

  test("blocks a free-form request beside picked families too", () => {
    expect(
      request(
        { pickedScopeFamilies: [families[0]], scopeFamilySearch: "fam-2" },
        "picked",
      ),
    ).toBeNull();
  });

  test.each([
    ["an empty field", ""],
    ["spaces alone", "   "],
    ["a zero-width space alone", ZERO_WIDTH_SPACE],
  ])("is none for %s, which blocks nothing", (_what, scopeFamilySearch) => {
    expect(familySearchProblem(scopeFamilySearch, families)).toBeNull();
    expect(request({ scopeFamilySearch }, "picked")).not.toBeNull();
  });

  test("that finds families is said to be no pick", () => {
    expect(familySearchProblem("fam-", families)).toBe(
      "No family is picked for this text. Pick a family from the list or clear the field.",
    );
  });

  test("names each piece that finds no family of the listing, and no piece that finds one", () => {
    expect(familySearchProblem("f-71, fam-19 f-99", families)).toBe(
      "Not in the Project's families: f-71, f-99. Pick a family from the list or clear the field.",
    );
  });

  test("is said to wait for a listing that is still loading", () => {
    expect(familySearchProblem("fam-19", null)).toBe(
      "The Project's families are still loading. Pick a family once they are listed, or clear the field.",
    );
  });
});

describe("the fields once the registry has answered after families were typed", () => {
  const families = [
    listed("f-7", "fam-19"),
    listed("f-8", "fam-20"),
    listed("f-9", "fam-21"),
  ];

  test("hold each typed id that the listing holds as a pick, once and in typed order, and no typed text", () => {
    const typed = {
      ...EMPTY,
      typedFamilyId: " f-8 ",
      typedScopeFamilyIds: "f-9, f-7, f-9",
    };
    const fields = withTypedFamiliesListed(typed, families, typed);
    expect(fields.pickedFamily?.externalId).toBe("fam-20");
    expect(fields.pickedScopeFamilies.map((each) => each.externalId)).toEqual([
      "fam-21",
      "fam-19",
    ]);
    expect(fields.typedFamilyId).toBe("");
    expect(fields.typedScopeFamilyIds).toBe("");
    expect(fields.familySearch).toBe("");
    expect(fields.scopeFamilySearch).toBe("");
  });

  test("keep each typed id that the listing does not hold, an external id included, as the text of the field that finds families", () => {
    const typed = {
      ...EMPTY,
      typedFamilyId: " fam-19 ",
      typedScopeFamilyIds: "f-70, f-8 f-71",
    };
    const fields = withTypedFamiliesListed(typed, families, typed);
    expect(fields.pickedFamily).toBeNull();
    expect(fields.familySearch).toBe("fam-19");
    expect(fields.pickedScopeFamilies.map((each) => each.familyId)).toEqual([
      "f-8",
    ]);
    expect(fields.scopeFamilySearch).toBe("f-70, f-71");
  });

  test("pick nothing for text that was typed after the registry was asked again, and keep it whole as text", () => {
    const askedWith = {
      ...EMPTY,
      typedFamilyId: "f-",
      typedScopeFamilyIds: "",
    };
    const fields = withTypedFamiliesListed(
      { ...askedWith, typedFamilyId: "f-7", typedScopeFamilyIds: "f-8, f-9" },
      families,
      askedWith,
    );
    expect(fields.pickedFamily).toBeNull();
    expect(fields.familySearch).toBe("f-7");
    expect(fields.pickedScopeFamilies).toEqual([]);
    expect(fields.scopeFamilySearch).toBe("f-8, f-9");
  });

  test("keep every typed id as text where the registry holds no dataset, so that none can be sent", () => {
    const typed = {
      ...EMPTY,
      typedFamilyId: "f-7",
      typedScopeFamilyIds: "f-8",
    };
    const fields = withTypedFamiliesListed(typed, [], typed);
    expect(fields.familySearch).toBe("f-7");
    expect(fields.scopeFamilySearch).toBe("f-8");
    expect(
      createRequest("proj_a", "freeForm", fields, SHOWN_BODY, "picked"),
    ).toBeNull();
  });
});

describe("the data scope a free-form request states from typed families", () => {
  const request = (typedScopeFamilyIds: string) =>
    createRequest(
      "proj_a",
      "freeForm",
      { ...FILLED, typedScopeFamilyIds },
      SHOWN_BODY,
      "typed",
    );

  /** Whether the boundary's rules accept a free-form create that states these families. */
  const accepted = (familyIds: string[]) =>
    createValidator().validate(
      CreateAnalysisRequestSchema,
      create(CreateAnalysisRequestSchema, {
        projectId: "proj_a",
        inputs: { scenario: { case: "freeForm", value: { prompt: "p" } } },
        dataScope: { familyIds },
      }),
    ).kind === "valid";

  test("lists the typed families, in typed order", () => {
    const built = request("f-9, f-10, f-1");
    if (built === null) throw new Error("the composer built no request");
    expect(Object.keys(built).sort()).toEqual([
      "dataScope",
      "inputs",
      "projectId",
    ]);
    if (built.dataScope === undefined) throw new Error("no data scope");
    expect(toJson(DataScopeSchema, built.dataScope)).toEqual({
      familyIds: ["f-9", "f-10", "f-1"],
    });
    expect(built.inputs.scenario.case).toBe("freeForm");
  });

  test.each([
    ["an empty field", ""],
    ["spaces alone", "   "],
    ["commas and line breaks alone", " ,\n, "],
    ["a zero-width space alone", ZERO_WIDTH_SPACE],
  ])(
    "is absent from the request for %s, which holds the Project and the inputs alone",
    (_what, scopeFamilyIds) => {
      const built = request(scopeFamilyIds);
      if (built === null) throw new Error("the composer built no request");
      expect("dataScope" in built).toBe(false);
      expect(Object.keys(built).sort()).toEqual(["inputs", "projectId"]);
    },
  );

  test.each([
    ["commas", "f-9,f-10,f-1"],
    ["commas and spaces", " f-9, f-10 , f-1 "],
    ["spaces", "f-9 f-10  f-1"],
    ["tabs and line breaks", "f-9\tf-10\r\nf-1\n"],
    ["commas with nothing between them", ",f-9,,f-10, ,f-1,"],
    [
      "commas, each id between zero-width spaces",
      ["f-9", "f-10", "f-1"]
        .map((id) => `${ZERO_WIDTH_SPACE}${id}${ZERO_WIDTH_SPACE}`)
        .join(","),
    ],
  ])(
    "holds the ids typed between %s without what is around them",
    (_what, scopeFamilyIds) => {
      expect(typedFamilyIds(scopeFamilyIds)).toEqual(["f-9", "f-10", "f-1"]);
      const built = request(scopeFamilyIds);
      if (built?.dataScope === undefined) throw new Error("no data scope");
      expect(toJson(DataScopeSchema, built.dataScope)).toEqual({
        familyIds: ["f-9", "f-10", "f-1"],
      });
    },
  );

  // The next two tables hold typed text beside the ids that a reader sees in it. The ids are written
  // out by hand, so the split of the text is part of what is tested.
  test.each<[string, string, string[]]>([
    [
      "ids that differ in case alone, between a comma, a tab and spaces",
      " Fam_A,fam_a\tF-7 ",
      ["Fam_A", "fam_a", "F-7"],
    ],
    ["ids on three lines", "f-9\r\nf-10\nf-1", ["f-9", "f-10", "f-1"]],
  ])(
    "typed as %s, reaches the request exactly as typed, and the boundary's rules accept that request",
    (_what, typed, familyIds) => {
      const built = request(typed);
      if (built?.dataScope === undefined) throw new Error("no data scope");
      expect(toJson(DataScopeSchema, built.dataScope)).toEqual({ familyIds });
      const verdict = createValidator().validate(
        CreateAnalysisRequestSchema,
        create(CreateAnalysisRequestSchema, built),
      );
      expect(verdict.kind).toBe("valid");
      expect(scopeFamiliesProblem(typed)).toBeNull();
    },
  );

  test.each<[string, string, string[]]>([
    [
      "an id with a byte-order mark inside",
      `f-9, f${BYTE_ORDER_MARK}10`,
      ["f-9", `f${BYTE_ORDER_MARK}10`],
    ],
    [
      "two ids with a non-breaking space between them",
      `f-9${NO_BREAK_SPACE}f-10`,
      [`f-9${NO_BREAK_SPACE}f-10`],
    ],
    ["an id listed twice", "f-9 F-9\nf-9", ["f-9", "F-9", "f-9"]],
  ])(
    "typed as %s, makes no request and has a problem stated, and the boundary's rules refuse the ids that a reader sees",
    (_what, typed, familyIds) => {
      expect(accepted(familyIds)).toBe(false);
      expect(request(typed)).toBeNull();
      expect(scopeFamiliesProblem(typed)).not.toBeNull();
    },
  );

  test.each([
    ["a byte-order mark", BYTE_ORDER_MARK],
    ["a non-breaking space", NO_BREAK_SPACE],
  ])(
    "is not stated for two ids with only %s between them, which is one piece and no family id",
    (_what, between) => {
      const typed = `f-9${between}f-10`;
      expect(typedFamilyIds(typed)).toEqual([typed]);
      expect(request(typed)).toBeNull();
    },
  );

  const { maxFamilies } = familyScopeRules();
  const lists: [string, string][] = [
    ["one family", "f-9"],
    ["several families", "f-9, f-10, f-1"],
    ["an id of 64 characters", `f-9, ${"f".repeat(64)}`],
    [
      "as many families as the contract admits",
      distinctFamilyIds(maxFamilies).join(", "),
    ],
    [
      "one family more than the contract admits",
      distinctFamilyIds(maxFamilies + 1).join(", "),
    ],
    ["an id with a slash", "f-9, f/10"],
    ["an id with a non-ASCII letter", "fä9"],
    ["an id with a zero-width space inside", `f-9, f${ZERO_WIDTH_SPACE}10`],
    ["an id of 65 characters", `${"f".repeat(65)}, f-9`],
    ["an id listed twice", "f-9, f-10, f-9"],
    ["an id listed twice in a row", "f-9 f-9"],
  ];

  test.each(lists)(
    "a list of %s makes a request exactly if the boundary's rules accept the scope, and a problem is stated exactly if they do not",
    (_what, scopeFamilyIds) => {
      const verdict = accepted(typedFamilyIds(scopeFamilyIds));
      expect(request(scopeFamilyIds) !== null).toBe(verdict);
      expect(scopeFamiliesProblem(scopeFamilyIds) === null).toBe(verdict);
    },
  );

  test("the lists tried include some the rules accept and some they refuse", () => {
    const verdicts = new Set(
      lists.map(([, typed]) => accepted(typedFamilyIds(typed))),
    );
    expect(verdicts).toEqual(new Set([true, false]));
  });
});

describe("what the composer says about a typed family id", () => {
  test.each([
    ["an empty field", ""],
    ["spaces alone", "   "],
    ["a zero-width space alone", ZERO_WIDTH_SPACE],
    ["an id", "f-7"],
    ["an id between spaces", " f-7 "],
    [
      "an id between zero-width spaces",
      `${ZERO_WIDTH_SPACE}f-7${ZERO_WIDTH_SPACE}`,
    ],
    ["an id of both cases and an underscore", "F_7"],
    ["an id of 64 characters", "f".repeat(64)],
  ])("nothing about %s", (_what, typed) => {
    expect(familyIdProblem(typed)).toBeNull();
  });

  test.each([
    ["a slash", "f/7"],
    ["a space", "f 7"],
    ["a non-ASCII letter", "fä7"],
    ["dots", ".."],
    ["65 characters", "f".repeat(65)],
  ])("what a family id is made of, about an id with %s", (_what, typed) => {
    // "letters" alone would be wrong for the non-ASCII letter.
    expect(familyIdProblem(typed)).toContain("ASCII letters");
  });

  test.each([
    ["a zero-width space", `f${ZERO_WIDTH_SPACE}7`],
    ["a soft hyphen", `f${SOFT_HYPHEN}7`],
    ["a NUL", `f${NUL}7`],
  ])(
    "that a character does not show, about an id with %s inside",
    (_what, typed) => {
      expect(familyIdProblem(typed)).toContain("does not show");
    },
  );
});

describe("what the composer says about a case analysis's kickoff body", () => {
  test.each([
    ["the body the form shows before any edit", SHOWN_BODY],
    ["an edited body between whitespace", FILLED.kickoffBody],
    ["a body of 10,000 characters", "x".repeat(10_000)],
    [
      "a body of 10,000 characters between whitespace",
      ` ${"x".repeat(10_000)}\n`,
    ],
  ])("nothing about %s", (_what, typed) => {
    expect(kickoffBodyProblem(typed)).toBeNull();
  });

  test.each([
    ["an emptied field", ""],
    ["whitespace alone", " \n\t"],
  ])("that the instructions are empty, about %s", (_what, typed) => {
    expect(kickoffBodyProblem(typed)).toContain("are empty");
  });

  test("the most characters a body may have and how many it has, about a body one over", () => {
    const problem = kickoffBodyProblem("x".repeat(10_001));
    expect(problem).toContain("At most 10,000 characters");
    expect(problem).toContain("10,001");
  });
});

describe("what the composer says about the families typed as a data scope", () => {
  const { maxFamilies } = familyScopeRules();

  test.each([
    ["an empty field", ""],
    ["separators alone", " , \n"],
    ["one id", "f-9"],
    ["several ids", "f-9, f-10 f-1"],
    [
      "as many ids as the contract admits",
      distinctFamilyIds(maxFamilies).join(" "),
    ],
  ])("nothing about %s", (_what, typed) => {
    expect(scopeFamiliesProblem(typed)).toBeNull();
  });

  test.each([
    ["a slash", "f/10"],
    ["a non-ASCII letter", "fä10"],
    ["a semicolon, where two ids were meant", "f-10;f-11"],
    ["65 characters", "f".repeat(65)],
  ])(
    "which id is not one and what a family id is made of, about an id with %s",
    (_what, id) => {
      const problem = scopeFamiliesProblem(`f-9, ${id}, f-1`);
      expect(problem).toContain("The 2nd id is not a family id");
      expect(problem).toContain("ASCII letters");
    },
  );

  test.each([
    ["a zero-width space", `f${ZERO_WIDTH_SPACE}10`],
    ["a byte-order mark", `f${BYTE_ORDER_MARK}10`],
    ["a soft hyphen", `f${SOFT_HYPHEN}10`],
    ["a NUL", `f${NUL}10`],
  ])(
    "which id holds a character that does not show, about an id with %s inside",
    (_what, id) => {
      const problem = scopeFamiliesProblem(`f-9, f-1, ${id}`);
      expect(problem).toContain("The 3rd id");
      expect(problem).toContain("does not show");
    },
  );

  test.each([
    [1, "1st"],
    [2, "2nd"],
    [3, "3rd"],
    [4, "4th"],
    [11, "11th"],
    [12, "12th"],
    [13, "13th"],
    [21, "21st"],
    [102, "102nd"],
    [113, "113th"],
  ])(
    "an id that is not one by its place in the list: %d as %s",
    (place, named) => {
      const typed = [...distinctFamilyIds(place - 1), "f/0", "f-0"].join(", ");
      expect(scopeFamiliesProblem(typed)).toContain(`The ${named} id `);
    },
  );

  test("the first of several ids that are not one", () => {
    expect(scopeFamiliesProblem("f-9, f/10, f/11")).toContain("The 2nd id ");
  });

  test.each([
    ["twice", "f-9, f-10, f-9"],
    ["three times", "f-9 f-9 f-10 f-9"],
  ])("which id is listed again, about an id listed %s", (_what, typed) => {
    const problem = scopeFamiliesProblem(typed);
    expect(problem).toContain("f-9 is listed more than once");
    expect(problem).not.toContain("f-10");
  });

  test("the most families a list may hold and how many it holds, about a list one over", () => {
    const problem = scopeFamiliesProblem(
      distinctFamilyIds(maxFamilies + 1).join(", "),
    );
    expect(problem).toContain(`At most ${maxFamilies} families`);
    expect(problem).toContain(`${maxFamilies + 1}`);
  });
});
