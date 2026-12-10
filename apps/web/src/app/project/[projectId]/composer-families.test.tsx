import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  test,
} from "bun:test";
import { create, toJson } from "@bufbuild/protobuf";
import { Code, ConnectError } from "@connectrpc/connect";
import {
  click,
  findAll,
  input,
  install,
  MiniElement,
  press,
} from "@/components/minidom.test-support";
import type { Scenario } from "@/lib/scenario";
import {
  type ListProjectFamiliesResponse,
  ListProjectFamiliesResponseSchema,
} from "@/models/sample-metadata";
import { CreateAnalysisRequestSchema } from "@/models/workbench";
import { installBrowserState } from "./browser-state.test-support";
import type { ComposerReads } from "./composer";

// The composer's form on the Project page, mounted over a listing of families that the test
// answers: how a person finds and picks the families of a case analysis and of a free-form Analysis, what the request
// then names, when the sample registry is asked, and what the form does when the listing fails or
// holds no family.

let dom: ReturnType<typeof install>;
let React: typeof import("react");
let createRoot: typeof import("react-dom/client").createRoot;
let ProjectViewContent: typeof import("./project-view").ProjectViewContent;
const unmounts: (() => void)[] = [];

beforeAll(async () => {
  dom = install();
  React = await import("react");
  ({ createRoot } = await import("react-dom/client"));
  ({ ProjectViewContent } = await import("./project-view"));
});

afterEach(() => {
  while (unmounts.length > 0) unmounts.pop()?.();
});

afterAll(() => {
  dom.uninstall();
});

/** A listing in which a registry id of one family reads like a part of another's ids. */
const LISTING = create(ListProjectFamiliesResponseSchema, {
  families: [
    { familyId: "f-8", externalId: "fam-20" },
    { familyId: "f-7", externalId: "fam-19" },
    { familyId: "f-70", externalId: "fam-7" },
    { familyId: "f-9", externalId: "fam-21" },
  ],
});

const NO_ANSWER = new ConnectError("no answer", Code.Unavailable);

type Listed =
  | ListProjectFamiliesResponse
  | Error
  | Promise<ListProjectFamiliesResponse>;

/** Reads that answer each listing asked for with the next of the outcomes a test queued: an answer,
 *  a failure, or a promise of an answer that the test settles when it chooses. */
function reads(outcomes: Listed[]): ComposerReads & { listed: number } {
  const calls = { listed: 0 };
  return Object.assign(calls, {
    listProjectFamilies: (async () => {
      calls.listed += 1;
      const outcome = outcomes.shift();
      if (outcome === undefined) throw new Error("the test queued no answer");
      if (outcome instanceof Error) throw outcome;
      return outcome;
    }) as ComposerReads["listProjectFamilies"],
  });
}

/** Let the listing answer and the form draw what it answered. */
async function settle(): Promise<void> {
  for (let turn = 0; turn < 3; turn++) {
    await React.act(
      async () => new Promise<void>((done) => setTimeout(done, 0)),
    );
  }
}

/** The Project page's view of a Project that holds no Analysis, opened on `openedOn`. */
async function mount(
  using: ComposerReads,
  openedOn: Scenario = "variantClassification",
) {
  const created: unknown[] = [];
  const edits = { told: 0 };
  const browser = installBrowserState(dom.document, "/project/ds-a");
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const root = createRoot(container as unknown as Element);
  unmounts.push(() => {
    React.act(() => root.unmount());
    dom.document.body.removeChild(container);
    browser.uninstall();
  });
  await React.act(async () =>
    root.render(
      <ProjectViewContent
        projectId="ds-a"
        userEmail="john.doe@example.org"
        listed={[]}
        openedOn={openedOn}
        openedOnMine={false}
        caseAnalysisKickoffBody="Rank the candidate diagnoses."
        models={["model-a", "model-b"]}
        creating={false}
        refusal={null}
        onCreate={(request) =>
          created.push(
            toJson(
              CreateAnalysisRequestSchema,
              create(CreateAnalysisRequestSchema, request),
            ),
          )
        }
        onEdit={() => {
          edits.told += 1;
        }}
        reads={using}
      />,
    ),
  );

  const within = (
    root: MiniElement,
    matches: (element: MiniElement) => boolean,
  ): MiniElement[] =>
    findAll(
      root,
      (node) => node instanceof MiniElement && matches(node),
    ) as MiniElement[];
  /** The composer, apart from the page's selector above it and its list beneath. */
  const composer = (): MiniElement => {
    const found = within(
      container as unknown as MiniElement,
      (element) =>
        element.tagName === "SECTION" && element.textContent.startsWith("New "),
    );
    if (found.length !== 1) {
      throw new Error(`the page has ${found.length} composers`);
    }
    return found[0];
  };
  const all = (matches: (element: MiniElement) => boolean): MiniElement[] =>
    within(composer(), matches);
  /** The entry of the page's scenario selector that reads `scenario`. */
  const selectorEntry = (scenario: string): MiniElement => {
    const found = within(
      container as unknown as MiniElement,
      (element) =>
        element.getAttribute("aria-pressed") !== null &&
        element.textContent.startsWith(scenario),
    );
    if (found.length !== 1) {
      throw new Error(`the selector has ${found.length} of: ${scenario}`);
    }
    return found[0];
  };
  const one = (
    what: string,
    matches: (element: MiniElement) => boolean,
  ): MiniElement => {
    const found = all(matches);
    if (found.length !== 1) {
      throw new Error(`the form has ${found.length} of: ${what}`);
    }
    return found[0];
  };
  const button = (text: string): MiniElement =>
    one(
      `button "${text}"`,
      (element) =>
        element.tagName === "BUTTON" &&
        (element.textContent === text ||
          element.getAttribute("aria-label") === text),
    );
  const act = async (action: () => void): Promise<void> => {
    await React.act(async () => action());
  };
  const familyField = (): MiniElement =>
    one(
      "family field",
      (element) =>
        element.tagName === "INPUT" &&
        element.getAttribute("aria-labelledby") !== null,
    );

  const prompt = (): MiniElement =>
    one(
      "prompt",
      (element) => element.getAttribute("aria-label") === "Analysis prompt",
    );

  const form = {
    /** Every create request the form made, as the wire carries it. */
    created,
    /** How often the form said that it no longer holds the request a refusal was about. */
    edits,
    button,
    prompt,
    /** Move the focus to `element`, or away from every control. */
    focus: (element: MiniElement) => act(() => element.focus()),
    blur: (element: MiniElement) => act(() => element.blur()),
    /** What stands under the family field: its hint, or where it stands, or its problem. */
    note: (): string =>
      one("family field's note", (element) =>
        ["family-hint", "scope-families-hint"].includes(
          element.getAttribute("id") ?? "",
        ),
      ).textContent,
    /** What the form's live regions hold, which is what a screen reader has read out. */
    announced: (): string[] =>
      all(
        (element) =>
          element.getAttribute("role") === "status" ||
          element.getAttribute("aria-live") !== null,
      )
        .map((region) => region.textContent)
        .filter((text) => text !== ""),
    /** Select a scenario on the page, and let a listing it asks for arrive. */
    choose: async (scenario: string) => {
      await act(() => click(container, selectorEntry(scenario)));
      await settle();
    },
    familyField,
    /** The family field's label. */
    label: (): string =>
      one("legend", (element) => element.tagName === "LEGEND").textContent,
    open: () => act(() => click(container, familyField())),
    type: (text: string) => act(() => input(container, familyField(), text)),
    press: (key: string, modifiers?: { metaKey?: boolean }) =>
      act(() => press(container, familyField(), key, modifiers)),
    click: (element: MiniElement) => act(() => click(container, element)),
    pressOn: (
      element: MiniElement,
      key: string,
      modifiers?: { metaKey?: boolean },
    ) => act(() => press(container, element, key, modifiers)),
    typePrompt: (text: string) => act(() => input(container, prompt(), text)),
    /** The offered families, each as its option reads. */
    options: (): string[] =>
      all((element) => element.getAttribute("role") === "option").map(
        (option) => option.textContent,
      ),
    /** Pick the offered family whose option reads `text`. */
    pick: (text: string) =>
      act(() =>
        click(
          container,
          one(
            `option "${text}"`,
            (element) =>
              element.getAttribute("role") === "option" &&
              element.textContent === text,
          ),
        ),
      ),
    /** The picked families, each as it reads. */
    picked: (): string[] =>
      all((element) => element.tagName === "LI").map(
        (item) => item.textContent,
      ),
    /** What the family field's status regions and its note say, the empty ones left out. */
    says: (): string[] =>
      [
        ...all((element) => element.getAttribute("role") === "status"),
        ...all((element) =>
          (element.getAttribute("id") ?? "").endsWith("-hint"),
        ),
      ]
        .map((region) => region.textContent)
        .filter((text) => text !== ""),
    alerts: (): string[] =>
      all((element) => element.getAttribute("role") === "alert").map(
        (alert) => alert.textContent,
      ),
    create: () => act(() => click(container, button("Create"))),
  };
  return form;
}

const CASE_ANALYSIS = "Case analysis";
const FREE_FORM = "Free-form";

describe("the sample registry", () => {
  test("is asked for nothing by a form whose family fields nobody turns to, which still creates", async () => {
    const using = reads([]);
    const form = await mount(using);
    await form.choose(FREE_FORM);
    await form.typePrompt("Summarise the cohort.");
    await form.create();

    expect(using.listed).toBe(0);
    expect(form.created).toEqual([
      {
        projectId: "ds-a",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
      },
    ]);
  });

  test("is asked for nothing by a page that opens on the case analysis form", async () => {
    // Drawing the Project page asks the registry nothing, whichever scenario its URL names.
    const using = reads([]);
    await mount(using, "caseAnalysis");
    await settle();

    expect(using.listed).toBe(0);
  });

  test("is asked when the family field is opened on a page that opened on the case analysis form", async () => {
    const using = reads([LISTING]);
    const form = await mount(using, "caseAnalysis");
    await form.open();

    expect(using.listed).toBe(1);
  });

  test("is asked for nothing by a click on the scenario that the page opened on", async () => {
    const using = reads([]);
    const form = await mount(using, "caseAnalysis");
    await form.choose(CASE_ANALYSIS);

    expect(using.listed).toBe(0);
  });

  test("is asked for the Project's families when the case analysis form is chosen, and the form says that it is loading them", async () => {
    const answer = Promise.withResolvers<ListProjectFamiliesResponse>();
    const using = reads([answer.promise]);
    const form = await mount(using);
    await form.choose(CASE_ANALYSIS);

    expect(using.listed).toBe(1);
    expect(form.says()).toContain("Loading the Project's families…");
    expect(form.button("Create").disabled).toBe(true);

    answer.resolve(LISTING);
    await settle();
    expect(form.says()).not.toContain("Loading the Project's families…");
  });

  test("is asked when the Families field of the free-form form is opened, and not before", async () => {
    const answer = Promise.withResolvers<ListProjectFamiliesResponse>();
    const using = reads([answer.promise]);
    const form = await mount(using);
    await form.choose(FREE_FORM);
    expect(using.listed).toBe(0);

    await form.open();
    expect(using.listed).toBe(1);
    expect(form.says()).toContain("Loading the Project's families…");

    answer.resolve(LISTING);
    await settle();
    expect(form.options()).toHaveLength(4);
  });

  test("is asked once for both forms, however often they are turned to", async () => {
    const using = reads([LISTING]);
    const form = await mount(using);
    await form.choose(CASE_ANALYSIS);
    await form.choose(FREE_FORM);
    await form.open();
    await form.choose(CASE_ANALYSIS);
    await form.open();

    expect(using.listed).toBe(1);
    expect(form.options()).toHaveLength(4);
  });

  test("is asked when the list of the Families field is opened from the keyboard", async () => {
    const using = reads([LISTING]);
    const form = await mount(using);
    await form.choose(FREE_FORM);
    await form.press("ArrowDown");
    await settle();

    expect(using.listed).toBe(1);
    expect(form.options()).toHaveLength(4);
  });

  test("is not asked when the focus only passes through the Families field", async () => {
    const using = reads([]);
    const form = await mount(using);
    await form.choose(FREE_FORM);
    await form.focus(form.prompt());
    await form.focus(form.familyField());
    await form.focus(form.button("Create"));

    expect(using.listed).toBe(0);
  });

  test("is said once to be loading the families, while the list that waits for them is open", async () => {
    const answer = Promise.withResolvers<ListProjectFamiliesResponse>();
    const form = await mount(reads([answer.promise]));
    await form.choose(FREE_FORM);
    await form.open();

    expect(form.announced()).toEqual(["Loading the Project's families…"]);
    answer.resolve(LISTING);
    await settle();
  });
});

describe("the family of a case analysis", () => {
  test("is found by its external id, and offered by both of its ids", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.type("fam-19");

    expect(form.options()).toEqual(["fam-19registry id f-7"]);
  });

  test("is found by its registry id, ahead of the families whose ids only contain that id", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.type("F-7");

    expect(form.options()).toEqual([
      "fam-19registry id f-7",
      "fam-7registry id f-70",
    ]);
  });

  test.each([
    ["its external id", "fam-19"],
    ["its registry id", "f-7"],
  ])(
    "is named in the request by its registry id and its external id, when %s found it",
    async (_which, typed) => {
      const form = await mount(reads([LISTING]));
      await form.choose(CASE_ANALYSIS);
      await form.type(typed);
      await form.pick("fam-19registry id f-7");
      await form.create();

      expect(form.picked()).toEqual(["fam-19registry id f-7"]);
      expect(form.created).toEqual([
        {
          projectId: "ds-a",
          inputs: {
            caseAnalysis: {
              familyId: "f-7",
              familyExternalId: "fam-19",
            },
          },
        },
      ]);
    },
  );

  test("cannot be an id that is only typed: Create stays disabled until a listed family is picked", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.type("fam-19");
    expect(form.button("Create").disabled).toBe(true);
    await form.press("Enter", { metaKey: true });
    expect(form.created).toEqual([]);

    await form.pick("fam-19registry id f-7");
    expect(form.button("Create").disabled).toBe(false);
  });

  test("cannot be an id that the listing does not hold: nothing is offered for it, and the form says so", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.type("f-71");

    expect(form.options()).toEqual([]);
    expect(form.says()).toContain(
      "Not in the Project's families: f-71. Pick a family from the list or clear the field.",
    );
    expect(form.button("Create").disabled).toBe(true);
  });

  test("is picked from the keyboard: the arrows move through the offered families and Enter picks", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.type("fam-2");
    expect(form.options()).toEqual([
      "fam-20registry id f-8",
      "fam-21registry id f-9",
    ]);
    await form.press("ArrowDown");
    await form.press("Enter");

    expect(form.picked()).toEqual(["fam-21registry id f-9"]);
    expect(form.created).toEqual([]);
  });

  test("is one family: once it is picked, the field to find another goes, and the focus is on the button that removes it", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.type("fam-19");
    await form.pick("fam-19registry id f-7");

    expect(() => form.familyField()).toThrow("0 of: family field");
    expect(dom.document.activeElement).toBe(
      form.button("Remove fam-19, registry id f-7"),
    );
  });

  test("can be taken back: removing it brings the field back with the focus, and disables Create", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.type("fam-19");
    await form.pick("fam-19registry id f-7");
    await form.click(form.button("Remove fam-19, registry id f-7"));

    expect(form.picked()).toEqual([]);
    expect(dom.document.activeElement).toBe(form.familyField());
    expect(form.button("Create").disabled).toBe(true);
  });

  test("is offered when its field is opened with nothing typed, and no longer once Escape closes the list", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.open();
    // In the order of the family page: by external id, a number read as a number.
    expect(form.options()).toEqual([
      "fam-7registry id f-70",
      "fam-19registry id f-7",
      "fam-20registry id f-8",
      "fam-21registry id f-9",
    ]);

    await form.press("Escape");
    expect(form.options()).toEqual([]);
  });

  test("is no longer offered once the focus leaves its field", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.focus(form.familyField());
    await form.open();
    expect(form.options()).toHaveLength(4);

    await form.blur(form.familyField());
    expect(form.options()).toEqual([]);
  });

  test("is not picked by ⌘↵, which is the form's key to create and not the list's to pick", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.type("fam-19");
    expect(form.options()).toEqual(["fam-19registry id f-7"]);
    await form.press("Enter", { metaKey: true });

    expect(form.picked()).toEqual([]);
    expect(form.familyField().value).toBe("fam-19");
  });

  test("has a remove button from which ⌘↵ creates, as it does from a field", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.type("fam-20");
    await form.pick("fam-20registry id f-8");
    await form.pressOn(form.button("Remove fam-20, registry id f-8"), "Enter", {
      metaKey: true,
    });

    expect(form.created).toEqual([
      {
        projectId: "ds-a",
        inputs: {
          caseAnalysis: { familyId: "f-8", familyExternalId: "fam-20" },
        },
      },
    ]);
  });
});

describe("the families of a free-form Analysis", () => {
  const prompt = "Compare the families.";

  test("are any number: each pick is added, in picked order, and the request's data scope lists their registry ids in that order", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(FREE_FORM);
    await form.typePrompt(prompt);
    await form.type("fam-20");
    await settle();
    await form.pick("fam-20registry id f-8");
    await form.type("f-7");
    await form.pick("fam-19registry id f-7");
    await form.create();

    expect(form.picked()).toEqual([
      "fam-20registry id f-8",
      "fam-19registry id f-7",
    ]);
    expect(form.created).toEqual([
      {
        projectId: "ds-a",
        inputs: { freeForm: { prompt } },
        dataScope: { familyIds: ["f-8", "f-7"] },
      },
    ]);
  });

  test("may be none: with the field opened and no family picked, the request states no data scope", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(FREE_FORM);
    await form.typePrompt(prompt);
    await form.open();
    await settle();
    await form.create();

    expect(form.created).toEqual([
      { projectId: "ds-a", inputs: { freeForm: { prompt } } },
    ]);
  });

  test("are not what is typed: text that finds a family and is no pick blocks creation, and the field says what to do", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(FREE_FORM);
    await form.typePrompt(prompt);
    await form.type("fam-19");
    await settle();
    expect(form.options()).toEqual(["fam-19registry id f-7"]);
    await form.press("Enter", { metaKey: true });
    await form.create();

    expect(form.created).toEqual([]);
    expect(form.button("Create").disabled).toBe(true);
    expect(form.note()).toBe(
      "No family is picked for this text. Pick a family from the list or clear the field.",
    );
  });

  test("are none again once the text that was no pick is cleared, and the request then states no data scope", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(FREE_FORM);
    await form.typePrompt(prompt);
    await form.type("fam-19");
    await settle();
    await form.type("");
    await form.create();

    expect(form.created).toEqual([
      { projectId: "ds-a", inputs: { freeForm: { prompt } } },
    ]);
  });

  test("cannot be stated while the listing still loads: text typed meanwhile blocks creation, and the field says that the families are loading", async () => {
    const answer = Promise.withResolvers<ListProjectFamiliesResponse>();
    const form = await mount(reads([answer.promise]));
    await form.choose(FREE_FORM);
    await form.typePrompt(prompt);
    await form.type("fam-19");
    await form.press("Enter", { metaKey: true });
    await form.create();

    expect(form.created).toEqual([]);
    expect(form.note()).toBe(
      "The Project's families are still loading. Pick a family once they are listed, or clear the field.",
    );
    answer.resolve(LISTING);
    await settle();
  });

  test("are those still picked: a family that was removed is not in the request's data scope", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(FREE_FORM);
    await form.typePrompt(prompt);
    await form.open();
    await settle();
    await form.pick("fam-20registry id f-8");
    await form.open();
    await form.pick("fam-19registry id f-7");
    await form.click(form.button("Remove fam-20, registry id f-8"));
    await form.create();

    expect(form.created).toEqual([
      {
        projectId: "ds-a",
        inputs: { freeForm: { prompt } },
        dataScope: { familyIds: ["f-7"] },
      },
    ]);
  });

  test("are each picked once: a picked family is no longer offered, and the field stays to find the next", async () => {
    const form = await mount(reads([LISTING]));
    await form.choose(FREE_FORM);
    await form.open();
    await settle();
    await form.pick("fam-20registry id f-8");
    expect(dom.document.activeElement).toBe(form.familyField());

    await form.open();
    expect(form.options()).toEqual([
      "fam-7registry id f-70",
      "fam-19registry id f-7",
      "fam-21registry id f-9",
    ]);
  });
});

describe("a listing of more families than the list draws", () => {
  // Family n has the registry id f-n and the external id fam-n, for n from 1 to 60.
  const many = create(ListProjectFamiliesResponseSchema, {
    families: Array.from({ length: 60 }, (_, index) => ({
      familyId: `f-${index + 1}`,
      externalId: `fam-${index + 1}`,
    })),
  });

  test("is offered in part, with how many families there are and what narrows the list", async () => {
    const form = await mount(reads([many]));
    await form.choose(CASE_ANALYSIS);
    await form.open();

    expect(form.options()).toHaveLength(50);
    expect(form.says()).toContain(
      "The first 50 of 60 families. Type more of an id to narrow the list.",
    );
  });

  test("still offers a family beyond the part drawn, first, once its whole id is typed", async () => {
    const form = await mount(reads([many]));
    await form.choose(CASE_ANALYSIS);
    await form.open();
    expect(form.options()).not.toContain("fam-60registry id f-60");

    await form.type("f-6");
    expect(form.options()).toEqual([
      "fam-6registry id f-6",
      "fam-60registry id f-60",
    ]);
  });
});

describe("a Project whose registry lists no family", () => {
  const none = create(ListProjectFamiliesResponseSchema, {});

  test("is said to have none on the case analysis form, where nothing can be created", async () => {
    const form = await mount(reads([none]));
    await form.choose(CASE_ANALYSIS);

    expect(form.says()).toContain(
      "The sample registry holds no family for this Project, so no case analysis can be started.",
    );
    expect(form.button("Create").disabled).toBe(true);
  });

  test("is said to have none on the free-form form, which creates with no data scope", async () => {
    const form = await mount(reads([none]));
    await form.choose(FREE_FORM);
    await form.typePrompt("Summarise the cohort.");
    await form.open();
    await settle();
    await form.create();

    expect(form.says()).toContain(
      "The sample registry holds no family for this Project, so the agent reads nothing from it.",
    );
    expect(form.options()).toEqual([]);
    expect(form.created).toEqual([
      {
        projectId: "ds-a",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
      },
    ]);
  });
});

describe("a listing that cannot be loaded", () => {
  test("is not asked for again when a person leaves the case analysis form and comes back to it", async () => {
    // Only the retry button asks the registry again.
    const using = reads([NO_ANSWER]);
    const form = await mount(using);
    await form.choose(CASE_ANALYSIS);
    await form.choose(FREE_FORM);
    await form.choose(CASE_ANALYSIS);

    expect(using.listed).toBe(1);
  });

  test("keeps the registry id typed into the case analysis form while a person looks at another scenario", async () => {
    const form = await mount(reads([NO_ANSWER]));
    await form.choose(CASE_ANALYSIS);
    await form.type("f-7");
    await form.choose(FREE_FORM);
    await form.choose(CASE_ANALYSIS);

    expect(form.familyField().value).toBe("f-7");
  });

  test("is said to have failed, and the case analysis form takes a typed registry id under a label that says so", async () => {
    const form = await mount(reads([NO_ANSWER]));
    await form.choose(CASE_ANALYSIS);

    expect(form.alerts()).toEqual([
      "The sample registry gave no answer. Try again in a moment. Until the families can be listed, name the family by its registry id.",
    ]);
    expect(form.label()).toBe("Family's registry id");
    expect(form.familyField().getAttribute("role")).toBeNull();
  });

  test("leaves a case analysis creatable from a typed registry id, which the request names as typed and with no external id", async () => {
    const form = await mount(reads([NO_ANSWER]));
    await form.choose(CASE_ANALYSIS);
    expect(form.button("Create").disabled).toBe(true);
    await form.type(" f-7 ");
    await form.create();

    expect(form.created).toEqual([
      {
        projectId: "ds-a",
        inputs: { caseAnalysis: { familyId: "f-7" } },
      },
    ]);
  });

  test("leaves a free-form Analysis creatable with typed registry ids as its data scope, under a label that says what they are", async () => {
    const form = await mount(reads([NO_ANSWER]));
    await form.choose(FREE_FORM);
    await form.typePrompt("Compare the families.");
    await form.open();
    await settle();
    expect(form.label()).toBe("Families' registry ids");
    await form.type("f-8, f-7");
    await form.create();

    expect(form.created).toEqual([
      {
        projectId: "ds-a",
        inputs: { freeForm: { prompt: "Compare the families." } },
        dataScope: { familyIds: ["f-8", "f-7"] },
      },
    ]);
  });

  test("keeps the field a person was in: the field that opened the listing is the one that takes the typed ids", async () => {
    const form = await mount(reads([NO_ANSWER]));
    await form.choose(FREE_FORM);
    const field = form.familyField();
    await form.open();
    await settle();

    expect(form.alerts()).toHaveLength(1);
    expect(form.familyField()).toBe(field);
  });

  test("is asked for again only when told to, and the typed ids stay what a request is built from until the registry answers", async () => {
    const second = Promise.withResolvers<ListProjectFamiliesResponse>();
    const using = reads([NO_ANSWER, second.promise]);
    const form = await mount(using);
    await form.choose(CASE_ANALYSIS);
    await form.type("f-8");
    expect(using.listed).toBe(1);

    await form.click(form.button("Try again"));
    expect(using.listed).toBe(2);
    expect(form.alerts()).toEqual([]);
    expect(form.says()).toContain("Asking the sample registry again…");
    expect(form.familyField().value).toBe("f-8");
    expect(form.button("Create").disabled).toBe(false);
    second.resolve(LISTING);
    await settle();
  });

  test("once it loads after all, turns the typed registry ids that it holds into picked families, which a request names with their external ids", async () => {
    const form = await mount(reads([NO_ANSWER, LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.type("f-8");
    await form.click(form.button("Try again"));
    await settle();

    expect(form.label()).toBe("Family");
    expect(form.picked()).toEqual(["fam-20registry id f-8"]);
    await form.create();
    expect(form.created).toEqual([
      {
        projectId: "ds-a",
        inputs: {
          caseAnalysis: { familyId: "f-8", familyExternalId: "fam-20" },
        },
      },
    ]);
  });

  test("once it loads after all, picks nothing for a typed external id, which stays in the field as text to pick a family for", async () => {
    const form = await mount(reads([NO_ANSWER, LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.type("fam-20");
    expect(form.button("Create").disabled).toBe(false);
    await form.click(form.button("Try again"));
    await settle();

    expect(form.picked()).toEqual([]);
    expect(form.familyField().value).toBe("fam-20");
    expect(form.note()).toBe(
      "No family is picked for this text. Pick a family from the list or clear the field.",
    );
    expect(form.button("Create").disabled).toBe(true);
  });

  test("once it loads after all, keeps a typed id of a case analysis that it does not hold in the field, and says that the Project has no such family", async () => {
    const form = await mount(reads([NO_ANSWER, LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.type("f-71");
    await form.click(form.button("Try again"));
    await settle();

    expect(form.familyField().value).toBe("f-71");
    expect(form.note()).toBe(
      "Not in the Project's families: f-71. Pick a family from the list or clear the field.",
    );
    expect(form.button("Create").disabled).toBe(true);
  });

  test("once it loads after all, picks the typed ids of a free-form scope that it holds, and keeps the others in the field, where they block creation until they are cleared", async () => {
    const prompt = "Compare the families.";
    const form = await mount(reads([NO_ANSWER, LISTING]));
    await form.choose(FREE_FORM);
    await form.typePrompt(prompt);
    await form.open();
    await settle();
    await form.type("f-7, f-71 f-99");
    await form.click(form.button("Try again"));
    await settle();

    expect(form.picked()).toEqual(["fam-19registry id f-7"]);
    expect(form.familyField().value).toBe("f-71, f-99");
    expect(form.note()).toBe(
      "Not in the Project's families: f-71, f-99. Pick a family from the list or clear the field.",
    );
    await form.create();
    expect(form.created).toEqual([]);

    await form.type("");
    await form.create();
    expect(form.created).toEqual([
      {
        projectId: "ds-a",
        inputs: { freeForm: { prompt } },
        dataScope: { familyIds: ["f-7"] },
      },
    ]);
  });

  test("once it loads after all, leaves an id that was still being typed as text in the field, with the families it finds to pick from", async () => {
    const second = Promise.withResolvers<ListProjectFamiliesResponse>();
    const form = await mount(reads([NO_ANSWER, second.promise]));
    await form.choose(CASE_ANALYSIS);
    await form.type("f-");
    await form.click(form.button("Try again"));
    await form.type("f-7");
    second.resolve(LISTING);
    await settle();

    expect(form.picked()).toEqual([]);
    expect(form.familyField().value).toBe("f-7");
    await form.open();
    expect(form.options()).toEqual([
      "fam-19registry id f-7",
      "fam-7registry id f-70",
    ]);
  });

  test("once it loads after all, keeps what was typed elsewhere in the form while the registry was asked again", async () => {
    const second = Promise.withResolvers<ListProjectFamiliesResponse>();
    const form = await mount(reads([NO_ANSWER, second.promise]));
    await form.choose(FREE_FORM);
    await form.open();
    await settle();
    await form.click(form.button("Try again"));
    await form.typePrompt("Summarise the cohort.");
    second.resolve(LISTING);
    await settle();
    await form.create();

    expect(form.created).toEqual([
      {
        projectId: "ds-a",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
      },
    ]);
  });

  test("takes one press of the button for each time the registry is asked again: a second press before the answer leaves the family that the typed id becomes picked", async () => {
    const second = Promise.withResolvers<ListProjectFamiliesResponse>();
    const using = reads([NO_ANSWER, second.promise]);
    const form = await mount(using);
    await form.choose(CASE_ANALYSIS);
    await form.type("f-8");
    await form.click(form.button("Try again"));
    await form.click(form.button("Try again"));
    second.resolve(LISTING);
    await settle();

    expect(using.listed).toBe(2);
    expect(form.picked()).toEqual(["fam-20registry id f-8"]);
  });

  test("once it loads after all, tells the composer that the form no longer holds the request of a refusal", async () => {
    const form = await mount(reads([NO_ANSWER, LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.type("f-8");
    const told = form.edits.told;
    await form.click(form.button("Try again"));
    await settle();

    expect(form.picked()).toEqual(["fam-20registry id f-8"]);
    expect(form.edits.told).toBe(told + 1);
  });

  test("once it loads after all, moves the focus from the button that asked to the field that finds families", async () => {
    const form = await mount(reads([NO_ANSWER, LISTING]));
    await form.choose(FREE_FORM);
    await form.open();
    await settle();
    await form.focus(form.button("Try again"));
    await form.click(form.button("Try again"));
    await settle();

    expect(dom.document.activeElement).toBe(form.familyField());
  });

  test("once it loads after all, leaves shut the list that was open when it failed, which would lie over the field's note", async () => {
    const form = await mount(reads([NO_ANSWER, LISTING]));
    await form.choose(FREE_FORM);
    await form.open();
    await settle();
    await form.click(form.button("Try again"));
    await settle();

    expect(form.label()).toBe("Families");
    expect(form.options()).toEqual([]);
  });

  test("once it loads after all, moves the focus to the button of the family that a case analysis's typed id became", async () => {
    const form = await mount(reads([NO_ANSWER, LISTING]));
    await form.choose(CASE_ANALYSIS);
    await form.type("f-8");
    await form.focus(form.button("Try again"));
    await form.click(form.button("Try again"));
    await settle();

    expect(dom.document.activeElement).toBe(
      form.button("Remove fam-20, registry id f-8"),
    );
  });

  test("once it loads after all, leaves the focus where a person has put it in the meantime", async () => {
    const second = Promise.withResolvers<ListProjectFamiliesResponse>();
    const form = await mount(reads([NO_ANSWER, second.promise]));
    await form.choose(FREE_FORM);
    await form.open();
    await settle();
    await form.focus(form.button("Try again"));
    await form.click(form.button("Try again"));
    await form.focus(form.prompt());
    second.resolve(LISTING);
    await settle();

    expect(dom.document.activeElement).toBe(form.prompt());
  });
});

describe("a Project that the registry holds no dataset for", () => {
  const NO_DATASET = new ConnectError(
    "the registry holds no dataset for ds-a",
    Code.NotFound,
  );

  test("is said to have none on the case analysis form, which offers no typed field and creates nothing", async () => {
    const form = await mount(reads([NO_DATASET]));
    await form.choose(CASE_ANALYSIS);

    expect(form.note()).toBe(
      "The sample registry holds no dataset for this Project, so no case analysis can be started.",
    );
    expect(form.label()).toBe("Family");
    expect(form.alerts()).toEqual([]);
    expect(form.button("Create").disabled).toBe(true);
  });

  test("still starts a free-form Analysis, with no data scope", async () => {
    const form = await mount(reads([NO_DATASET]));
    await form.choose(FREE_FORM);
    await form.typePrompt("Summarise the cohort.");
    await form.open();
    await settle();
    await form.create();

    expect(form.note()).toBe(
      "The sample registry holds no dataset for this Project, so the agent reads nothing from it.",
    );
    expect(form.created).toEqual([
      {
        projectId: "ds-a",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
      },
    ]);
  });

  test("takes the typed field away when the registry answers so after giving no answer, and a typed id then creates nothing", async () => {
    const form = await mount(reads([NO_ANSWER, NO_DATASET]));
    await form.choose(CASE_ANALYSIS);
    await form.type("f-7");
    expect(form.button("Create").disabled).toBe(false);
    await form.click(form.button("Try again"));
    await settle();

    expect(form.label()).toBe("Family");
    expect(form.alerts()).toEqual([]);
    expect(form.familyField().value).toBe("f-7");
    expect(form.button("Create").disabled).toBe(true);
    await form.press("Enter", { metaKey: true });
    expect(form.created).toEqual([]);
  });
});
