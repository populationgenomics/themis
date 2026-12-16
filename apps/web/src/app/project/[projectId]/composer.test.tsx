import { afterEach, describe, expect, spyOn, test } from "bun:test";
import { create, type JsonValue } from "@bufbuild/protobuf";
import { renderToStaticMarkup } from "react-dom/server";
import { familyScopeRules } from "@/lib/family-scope";
import { workbench } from "@/lib/rpc";
import { SCENARIOS, type Scenario } from "@/lib/scenario";
import {
  type ListedFamily,
  ListedFamilySchema,
} from "@/models/sample-metadata";
import { defaultCaseAnalysisKickoffBody } from "@/server/kickoff";
import { serveRpc } from "@/server/rpc/handler";
import { listedAnalysis } from "./analysis-list";
import { ComposerForm, type FamilyListing, ScenarioFields } from "./composer";
import {
  type ComposerFields,
  createRequest,
  familyIdProblem,
  kickoffBodyProblem,
  scopeFamiliesProblem,
} from "./composer-inputs";
import { ProjectViewContent } from "./project-view";

process.env.THEMIS_BACKEND = "fixture";

/** Route the browser client's calls to the fixture-backed handler, as the `/api/rpc` route does, and
 *  keep each request body the client sent. */
function servedByFixture(): JsonValue[] {
  const sent: JsonValue[] = [];
  spyOn(globalThis, "fetch").mockImplementation((async (
    url: string,
    init: RequestInit,
  ) => {
    const path = url.replace(/^\/api\/rpc/, "");
    if (path === url) throw new Error(`not a Workbench call: ${url}`);
    sent.push(JSON.parse(new TextDecoder().decode(init.body as Uint8Array)));
    return serveRpc(new Request(`http://localhost${url}`, init), path);
  }) as unknown as typeof fetch);
  return sent;
}

afterEach(() => {
  (globalThis.fetch as unknown as { mockRestore?: () => void }).mockRestore?.();
});

function form(
  refusal: string | null = null,
  models: readonly string[] = ["model-a", "model-b"],
): string {
  return renderToStaticMarkup(
    <ComposerForm
      projectId="fixture-cohort"
      scenario="variantClassification"
      open
      familiesWanted={false}
      caseAnalysisKickoffBody={defaultCaseAnalysisKickoffBody()}
      models={models}
      creating={false}
      refusal={refusal}
      onCreate={() => {}}
      onEdit={() => {}}
    />,
  );
}

describe("the composer's form", () => {
  test("leaves Create disabled while the selected scenario's fields are empty", () => {
    expect(form()).toMatch(/<button[^>]*\sdisabled=""[^>]*>.*Create<\/button>/);
  });

  test("shows why the last create was refused, and nothing when none was", () => {
    expect(form("the family id is not one")).toContain(
      "Could not create the analysis: the family id is not one",
    );
    expect(form()).not.toContain('role="alert"');
  });

  test("fails to draw for a deployment that offers no model, which has no default to show", () => {
    expect(() => form(null, [])).toThrow("offers no model");
  });
});

/** What React wrote for `text` in static markup, read back as the text. */
function unescaped(markup: string): string {
  return markup
    .replaceAll("&lt;", "<")
    .replaceAll("&gt;", ">")
    .replaceAll("&quot;", '"')
    .replaceAll("&#x27;", "'")
    .replaceAll("&amp;", "&");
}

/** A listing that loaded, of the two families the design doc traces. */
const LISTED: FamilyListing = {
  state: "listed",
  families: [
    create(ListedFamilySchema, { familyId: "f-7", externalId: "fam-19" }),
    create(ListedFamilySchema, { familyId: "f-8", externalId: "fam-20" }),
  ],
};

const FAILURE = "The sample registry gave no answer. Try again in a moment.";

/** A listing that could not be loaded, so the family fields take typed registry ids. */
const UNLISTED: FamilyListing = {
  state: "unlisted",
  failure: FAILURE,
  onRetry: async () => false,
};

function fieldsOf(
  scenario: Scenario,
  fields: ComposerFields,
  families: FamilyListing,
): string {
  return renderToStaticMarkup(
    <ScenarioFields
      scenario={scenario}
      fields={fields}
      edit={() => {}}
      onKeyDown={() => {}}
      families={families}
      onFamiliesWanted={() => {}}
    />,
  );
}

/** The line under a field's input that has the id `id`, and the line that is announced with it. */
function noteUnder(
  html: string,
  id: string,
): { shown: string; announced: string } {
  const note = html.match(
    new RegExp(
      `<p id="${id}"[^>]*>([^<]*)</p><p aria-live="polite"[^>]*>([^<]*)</p>`,
    ),
  );
  if (note === null) throw new Error(`the form has no note ${id}`);
  return { shown: unescaped(note[1]), announced: unescaped(note[2]) };
}

const INSTRUCTIONS_HINT =
  "Sent to the agent after a first line that names the family.";

describe("the form of a case analysis", () => {
  test("shows the kickoff body it is given in a field of its own, for editing, with the hint that describes it", () => {
    const html = fieldsOf(
      "caseAnalysis",
      caseAnalysisFields("", defaultCaseAnalysisKickoffBody()),
      LISTED,
    );
    const field = html.match(
      /<textarea[^>]*\sid="kickoff-body"[^>]*>([\s\S]*?)<\/textarea>/,
    );
    if (field === null) throw new Error("the form has no kickoff body field");
    expect(field[0]).not.toMatch(/\s(readonly|disabled)=/);
    expect(unescaped(field[1])).toBe(defaultCaseAnalysisKickoffBody());
    expect(html).toContain('for="kickoff-body"');
    expect(field[0]).toContain('aria-invalid="false"');
    expect(field[0]).toContain('aria-describedby="kickoff-body-hint"');
    expect(noteUnder(html, "kickoff-body-hint")).toEqual({
      shown: INSTRUCTIONS_HINT,
      announced: "",
    });
  });

  test.each([
    ["emptied", ""],
    ["past the contract's bound", "x".repeat(10_001)],
  ])(
    "states what is wrong with a kickoff body %s where the hint was, announces it, and marks the field",
    (_what, kickoffBody) => {
      const problem = kickoffBodyProblem(kickoffBody);
      if (problem === null) throw new Error("the body has no problem");
      const html = fieldsOf(
        "caseAnalysis",
        caseAnalysisFields("f-7", kickoffBody),
        UNLISTED,
      );
      expect(html).toMatch(
        /<textarea[^>]*\sid="kickoff-body"[^>]*\saria-invalid="true"[^>]*>/,
      );
      expect(noteUnder(html, "kickoff-body-hint")).toEqual({
        shown: problem,
        announced: problem,
      });
    },
  );
});

describe("the family field of a case analysis", () => {
  test("is a field to find the one family in, labelled Family, with the hint that says by which ids", () => {
    const html = fieldsOf("caseAnalysis", BLANK, LISTED);
    expect(html).toContain(">Family<");
    const field = familyInput(html);
    expect(field).toContain('role="combobox"');
    expect(field).toContain('aria-labelledby="family-label"');
    expect(noteUnder(html, "family-hint")).toEqual({
      shown:
        "Find the family by its external id or by its id in the sample registry, and pick it.",
      announced: "",
    });
  });

  test("shows the picked family by both of its ids, no field to find another, and how to pick another", () => {
    const html = fieldsOf(
      "caseAnalysis",
      { ...BLANK, pickedFamily: LISTED.families[1] },
      LISTED,
    );
    expect(html).toContain(">fam-20<");
    expect(html).toMatch(/registry id <span[^>]*>f-8</);
    expect(html).not.toContain("<input");
    expect(noteUnder(html, "family-hint").shown).toBe(
      "The family this case analysis is about. Remove it to pick another.",
    );
  });

  test("says that a Project's registry lists no family, and that no case analysis can be started", () => {
    const html = fieldsOf("caseAnalysis", BLANK, {
      state: "listed",
      families: [],
    });
    const says =
      "The sample registry holds no family for this Project, so no case analysis can be started.";
    expect(noteUnder(html, "family-hint")).toEqual({
      shown: says,
      announced: says,
    });
  });

  test("says that the listing failed and takes a typed registry id under a label that says so", () => {
    const html = fieldsOf(
      "caseAnalysis",
      caseAnalysisFields("f-7", ""),
      UNLISTED,
    );
    expect(alertIn(html)).toBe(
      `${FAILURE} Until the families can be listed, name the family by its registry id.`,
    );
    expect(html).toContain(">Family&#x27;s registry id<");
    expect(html).not.toContain(">Family<");
    const field = familyInput(html);
    expect(field).not.toContain("combobox");
    expect(field).toContain('value="f-7"');
    expect(field).toContain('aria-invalid="false"');
    expect(noteUnder(html, "family-hint").shown).toBe(
      "The family's id in the sample registry, not its external id. No id can be checked while the families cannot be listed.",
    );
  });

  test("states what is wrong with a typed registry id where the hint was, announces it, and marks the field", () => {
    const problem = familyIdProblem("fam 19");
    if (problem === null) throw new Error("the id has no problem");
    const html = fieldsOf(
      "caseAnalysis",
      caseAnalysisFields("fam 19", ""),
      UNLISTED,
    );
    expect(familyInput(html)).toContain('aria-invalid="true"');
    expect(noteUnder(html, "family-hint")).toEqual({
      shown: problem,
      announced: problem,
    });
  });
});

const BLANK: ComposerFields = {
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

function caseAnalysisFields(
  typedFamilyId: string,
  kickoffBody: string,
): ComposerFields {
  return { ...BLANK, typedFamilyId, kickoffBody };
}

function freeFormFields(
  prompt: string,
  typedScopeFamilyIds: string,
): ComposerFields {
  return { ...BLANK, prompt, typedScopeFamilyIds };
}

/** What the one alert in `html` says. */
function alertIn(html: string): string {
  const alerts = [...html.matchAll(/<p role="alert"[^>]*>([^<]*)<\/p>/g)];
  if (alerts.length !== 1) {
    throw new Error(`the form has ${alerts.length} alerts`);
  }
  return unescaped(alerts[0][1]);
}

/** The text field of the family field in `html`. */
function familyInput(html: string): string {
  const field = html.match(/<fieldset[\s\S]*?(<input[^>]*>)/);
  if (field === null) throw new Error("the form has no family field");
  return field[1];
}

// What a create reply states of the mask where the request stated none.
const EMPTY_MASK_SIZE = { smallVariantEntries: 0, structuralVariantEntries: 0 };

const FAMILIES_HINT =
  "The families the agent may read. Find each by its external id or by its id in the sample registry, and pick it. With no family picked, the agent reads nothing from the sample registry.";

const TYPED_FAMILIES_HINT =
  "The ids of the families the agent may read, as the sample registry names them and not their external ids, separated by commas or spaces. No id can be checked while the families cannot be listed. With no family, the agent reads nothing from the sample registry.";

describe("the form of a free-form Analysis", () => {
  test.each([...SCENARIOS])(
    "is the only one with a field for the families the agent may read: %s",
    (scenario) => {
      const html = fieldsOf(scenario, BLANK, LISTED);
      const shown = scenario === "freeForm";
      expect(html.includes('id="scope-families-label"')).toBe(shown);
      expect(html.includes(">Families<")).toBe(shown);
      expect(unescaped(html).includes(FAMILIES_HINT)).toBe(shown);
    },
  );

  test("shows the families field under the prompt, as a field to find families in, with the hint that describes it", () => {
    const html = fieldsOf("freeForm", BLANK, LISTED);
    const field = familyInput(html);
    expect(field).toContain('role="combobox"');
    expect(field).toContain('aria-labelledby="scope-families-label"');
    expect(field).toContain('aria-describedby="scope-families-hint"');
    expect(noteUnder(html, "scope-families-hint")).toEqual({
      shown: FAMILIES_HINT,
      announced: "",
    });
    expect(html.indexOf("<textarea")).toBeLessThan(html.indexOf(field));
  });

  test("shows the picked families by both of their ids, each with a button that removes it", () => {
    const html = fieldsOf(
      "freeForm",
      { ...BLANK, pickedScopeFamilies: [...LISTED.families] },
      LISTED,
    );
    const picked = [...html.matchAll(/<li[^>]*>([\s\S]*?)<\/li>/g)].map(
      (item) => item[1],
    );
    expect(picked).toHaveLength(2);
    expect(picked[0]).toContain(">fam-19<");
    expect(picked[0]).toMatch(/registry id <span[^>]*>f-7</);
    expect(picked[0]).toContain('aria-label="Remove fam-19, registry id f-7"');
    expect(picked[1]).toContain('aria-label="Remove fam-20, registry id f-8"');
  });

  test("says where the listing stands in the hint's place, and announces it, while the listing loads", () => {
    const html = fieldsOf("freeForm", BLANK, { state: "loading" });
    expect(noteUnder(html, "scope-families-hint")).toEqual({
      shown: "Loading the Project's families…",
      announced: "Loading the Project's families…",
    });
  });

  test("says that the listing failed and takes typed registry ids under a label that says so, with what was typed and the hint that describes it", () => {
    const html = fieldsOf(
      "freeForm",
      freeFormFields("", "f-9, f-10"),
      UNLISTED,
    );
    expect(alertIn(html)).toBe(
      `${FAILURE} Until the families can be listed, name the families by their registry ids.`,
    );
    expect(html).toContain(">Families&#x27; registry ids<");
    expect(html).not.toContain(">Families<");
    const field = familyInput(html);
    expect(field).not.toContain("combobox");
    expect(field).toContain('value="f-9, f-10"');
    expect(field).toContain('aria-invalid="false"');
    expect(field).toContain('aria-describedby="scope-families-hint"');
    expect(noteUnder(html, "scope-families-hint").shown).toBe(
      TYPED_FAMILIES_HINT,
    );
  });

  test("states what is wrong with the typed families where the hint was, announces it, and marks the field", () => {
    const typed = "f-9, f-10, f-9";
    const problem = scopeFamiliesProblem(typed);
    if (problem === null) throw new Error("the list has no problem");
    const html = fieldsOf("freeForm", freeFormFields("", typed), UNLISTED);
    expect(familyInput(html)).toContain('aria-invalid="true"');
    expect(noteUnder(html, "scope-families-hint")).toEqual({
      shown: problem,
      announced: problem,
    });
    expect(unescaped(html)).not.toContain(TYPED_FAMILIES_HINT);
  });

  test("says that no more families can be listed once as many are picked as the contract admits, and offers no field to find another", () => {
    const { maxFamilies } = familyScopeRules();
    const pickedScopeFamilies = Array.from(
      { length: maxFamilies },
      (_, index) =>
        create(ListedFamilySchema, {
          familyId: `f-${index + 1}`,
          externalId: `fam-${index + 13}`,
        }),
    );
    const html = fieldsOf(
      "freeForm",
      { ...BLANK, pickedScopeFamilies },
      { state: "listed", families: pickedScopeFamilies },
    );
    expect(html).not.toContain("<input");
    expect(noteUnder(html, "scope-families-hint").shown).toBe(
      `At most ${maxFamilies} families can be listed.`,
    );
  });

  test("states that more families are picked than the contract admits where the hint was, and announces it", () => {
    const { maxFamilies } = familyScopeRules();
    const pickedScopeFamilies = Array.from(
      { length: maxFamilies + 1 },
      (_, index) =>
        create(ListedFamilySchema, {
          familyId: `f-${index + 1}`,
          externalId: `fam-${index + 13}`,
        }),
    );
    const problem = `At most ${maxFamilies} families can be listed. This list has ${maxFamilies + 1}.`;
    const html = fieldsOf(
      "freeForm",
      { ...BLANK, pickedScopeFamilies },
      { state: "listed", families: pickedScopeFamilies },
    );
    expect(noteUnder(html, "scope-families-hint")).toEqual({
      shown: problem,
      announced: problem,
    });
  });

  test("states that text in the field is no pick where the hint was, announces it, and marks the field", () => {
    const html = fieldsOf(
      "freeForm",
      { ...BLANK, scopeFamilySearch: "fam-" },
      LISTED,
    );
    const problem =
      "No family is picked for this text. Pick a family from the list or clear the field.";
    expect(familyInput(html)).toContain('value="fam-"');
    expect(familyInput(html)).toContain('aria-invalid="true"');
    expect(noteUnder(html, "scope-families-hint")).toEqual({
      shown: problem,
      announced: problem,
    });
  });

  test("names an id that the listing does not hold as the field's problem, beside the families picked for the ids that it holds", () => {
    const html = fieldsOf(
      "freeForm",
      {
        ...BLANK,
        pickedScopeFamilies: [LISTED.families[0]],
        scopeFamilySearch: "f-71",
      },
      LISTED,
    );
    expect(html).toContain(">fam-19<");
    expect(familyInput(html)).toContain('value="f-71"');
    expect(noteUnder(html, "scope-families-hint").shown).toBe(
      "Not in the Project's families: f-71. Pick a family from the list or clear the field.",
    );
  });
});

describe("a Project that the registry holds no dataset for", () => {
  const NO_DATASET: FamilyListing = { state: "noDataset" };

  test.each<[Scenario, string, string]>([
    [
      "caseAnalysis",
      "family-hint",
      "The sample registry holds no dataset for this Project, so no case analysis can be started.",
    ],
    [
      "freeForm",
      "scope-families-hint",
      "The sample registry holds no dataset for this Project, so the agent reads nothing from it.",
    ],
  ])(
    "is said to have none on the form of %s, which offers no typed field and no retry",
    (scenario, noteId, says) => {
      // A typed id from before the answer stays out of sight and out of the request.
      const html = fieldsOf(
        scenario,
        { ...BLANK, typedFamilyId: "f-7", typedScopeFamilyIds: "f-8" },
        NO_DATASET,
      );
      expect(noteUnder(html, noteId)).toEqual({ shown: says, announced: says });
      expect(familyInput(html)).toContain('role="combobox"');
      expect(familyInput(html)).toContain('value=""');
      expect(html).not.toContain("registry id<");
      expect(html).not.toContain("Try again");
      expect(html).not.toContain('role="alert"');
    },
  );
});

/** The family `familyId` as the fixture registry lists it for the fixture Project, which is what
 *  the composer's field holds for a family once it is picked. */
async function listedByFixture(familyId: string): Promise<ListedFamily> {
  const { families } = await workbench.listProjectFamilies({
    projectId: "fixture-cohort",
  });
  const family = families.find((listed) => listed.familyId === familyId);
  if (family === undefined) {
    throw new Error(`the fixture registry lists no family ${familyId}`);
  }
  return family;
}

describe("a free-form Analysis created from the composer", () => {
  const prompt = "Summarise the cohort.";
  const built = (pickedScopeFamilies: readonly ListedFamily[]) => {
    const request = createRequest(
      "fixture-cohort",
      "freeForm",
      { ...BLANK, prompt: ` ${prompt} `, pickedScopeFamilies },
      defaultCaseAnalysisKickoffBody(),
      "picked",
    );
    if (request === null) throw new Error("the composer built no request");
    return request;
  };

  test("with no family picked is sent with its prompt and nothing else, no data scope and no ClinVar mask, and gets the empty scope that the hint states", async () => {
    const sent = servedByFixture();

    const reply = await workbench.createAnalysis(built([]));

    expect(sent).toEqual([
      { projectId: "fixture-cohort", inputs: { freeForm: { prompt } } },
    ]);
    expect(reply.dataScope?.familyIds).toEqual([]);
  });

  test("with families picked is sent with the data scope that lists their registry ids, in picked order, and the reply states that scope", async () => {
    const sent = servedByFixture();
    const picked = [
      await listedByFixture("f-12"),
      await listedByFixture("f-3"),
      await listedByFixture("f-7"),
    ];
    sent.length = 0;

    const reply = await workbench.createAnalysis(built(picked));

    const familyIds = ["f-12", "f-3", "f-7"];
    expect(sent).toEqual([
      {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt } },
        dataScope: { familyIds },
      },
    ]);
    expect(reply.dataScope?.familyIds).toEqual(familyIds);
    expect(reply.clinvarMaskSize).toMatchObject(EMPTY_MASK_SIZE);
  });
});

/** The list that the fixture Project's page would draw of the Analysis `analysisId` alone, as the
 *  markup of the list's blocks. */
async function listedAlone(analysisId: string): Promise<string> {
  const { analyses } = await workbench.listAnalyses({
    projectId: "fixture-cohort",
  });
  const mine = analyses.filter((analysis) => analysis.id === analysisId);
  if (mine.length !== 1) {
    throw new Error(`the Project lists ${mine.length} Analyses ${analysisId}`);
  }
  const html = renderToStaticMarkup(
    <ProjectViewContent
      projectId="fixture-cohort"
      userEmail="user@localhost"
      listed={mine.map(listedAnalysis)}
      openedOn="caseAnalysis"
      openedOnMine={false}
      caseAnalysisKickoffBody={defaultCaseAnalysisKickoffBody()}
      models={["model-a"]}
      creating={false}
      refusal={null}
      onCreate={() => {}}
      onEdit={() => {}}
    />,
  );
  const blocks = html.match(/<ul\b[\s\S]*<\/ul>/);
  if (blocks === null) throw new Error("the page lists no Analysis");
  return blocks[0];
}

describe("a case analysis created from the composer", () => {
  test("with the body left as shown is sent with its picked family's registry id and external id, no body, no data scope and no ClinVar mask, gets the family scope of its family, and is listed under the external id", async () => {
    const sent = servedByFixture();
    const pickedFamily = await listedByFixture("f-12");
    expect(pickedFamily.externalId).toBe("fam-24");
    sent.length = 0;
    const request = createRequest(
      "fixture-cohort",
      "caseAnalysis",
      { ...BLANK, pickedFamily, kickoffBody: defaultCaseAnalysisKickoffBody() },
      defaultCaseAnalysisKickoffBody(),
      "picked",
    );
    if (request === null) throw new Error("the composer built no request");

    // The call the composer's mutation makes.
    const reply = await workbench.createAnalysis(request);

    expect(sent).toEqual([
      {
        projectId: "fixture-cohort",
        inputs: {
          caseAnalysis: { familyId: "f-12", familyExternalId: "fam-24" },
        },
      },
    ]);
    expect(reply.dataScope?.familyIds).toEqual(["f-12"]);
    expect(reply.clinvarMaskSize).toMatchObject(EMPTY_MASK_SIZE);

    const list = await listedAlone(reply.id);
    expect(list.replace(/<[^>]*>/g, "")).toStartWith("fam-24 registry id f-12");
    expect(list).toContain(`href="/analysis/${reply.id}"`);
  });

  test("with its family typed as a registry id, where no listing could be loaded, is sent with that id and no external id, and is listed under the id with its label", async () => {
    const sent = servedByFixture();
    const request = createRequest(
      "fixture-cohort",
      "caseAnalysis",
      {
        ...BLANK,
        typedFamilyId: "f-12",
        kickoffBody: defaultCaseAnalysisKickoffBody(),
      },
      defaultCaseAnalysisKickoffBody(),
      "typed",
    );
    if (request === null) throw new Error("the composer built no request");

    const reply = await workbench.createAnalysis(request);

    expect(sent).toEqual([
      {
        projectId: "fixture-cohort",
        inputs: { caseAnalysis: { familyId: "f-12" } },
      },
    ]);
    const list = await listedAlone(reply.id);
    expect(list.replace(/<[^>]*>/g, "")).toStartWith("registry id f-12");
  });

  test("with an edited body is sent with that body, and its kickoff is the family's first line and then the body", async () => {
    const sent = servedByFixture();
    const kickoffBody = "Search the mitochondrial genome only.";
    const pickedFamily = await listedByFixture("f-12");
    sent.length = 0;
    const request = createRequest(
      "fixture-cohort",
      "caseAnalysis",
      { ...BLANK, pickedFamily, kickoffBody: ` ${kickoffBody}\n` },
      defaultCaseAnalysisKickoffBody(),
      "picked",
    );
    if (request === null) throw new Error("the composer built no request");

    const reply = await workbench.createAnalysis(request);

    expect(sent).toEqual([
      {
        projectId: "fixture-cohort",
        inputs: {
          caseAnalysis: {
            familyId: "f-12",
            familyExternalId: "fam-24",
            kickoffBody,
          },
        },
      },
    ]);
    // The kickoff is stored when the create returns, and waits for a worker.
    const { queuedTurns } = await workbench.poll({ analysisId: reply.id });
    const [kickoff] = queuedTurns;
    if (kickoff === undefined) {
      throw new Error("the create stored no kickoff");
    }
    const [opening, ...rest] = kickoff.text.split("\n\n");
    expect(opening).toContain("f-12");
    expect(opening).not.toContain("fam-24");
    expect(rest).toEqual([kickoffBody]);
  });
});
