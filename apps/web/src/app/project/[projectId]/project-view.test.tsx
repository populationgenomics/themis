import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  test,
} from "bun:test";
import { create } from "@bufbuild/protobuf";
import { timestampFromDate } from "@bufbuild/protobuf/wkt";
import {
  click,
  findAll,
  input,
  install,
  MiniElement,
} from "@/components/minidom.test-support";
import { type Scenario, scenarioLabel } from "@/lib/scenario";
import {
  type AnalysisInputs,
  AnalysisInputsSchema,
  AnalysisSchema,
  Effort,
} from "@/models/workbench";
import {
  caseAnalysis,
  freeForm,
  SAMPLES,
  scenarioCases,
  variant,
} from "@/models/workbench.test-support";
import { type ListedAnalysis, listedAnalysis } from "./analysis-list";
import { installBrowserState } from "./browser-state.test-support";
import type { ComposerReads } from "./composer";

// The Project page's view, mounted over Analyses that the test states and a browser whose address
// bar and cookies the test states: which Analyses the page lists, in which groups and order, and
// how the scenario selector, the search field and "My analyses" narrow the list.

let dom: ReturnType<typeof install>;
let React: typeof import("react");
let createRoot: typeof import("react-dom/client").createRoot;
let ProjectViewContent: typeof import("./project-view").ProjectViewContent;
const unmounts: (() => void)[] = [];
/** How often a mounted view asked the sample registry for families. No test here turns to a family
 *  field, so the count stays at zero, which `afterEach` holds every test to. */
const registry = { asked: 0 };

beforeAll(async () => {
  dom = install();
  React = await import("react");
  ({ createRoot } = await import("react-dom/client"));
  ({ ProjectViewContent } = await import("./project-view"));
});

afterEach(() => {
  while (unmounts.length > 0) unmounts.pop()?.();
  const asked = registry.asked;
  registry.asked = 0;
  minted = 0;
  expect(asked).toBe(0);
});

afterAll(() => {
  dom.uninstall();
});

const JOHN = "john.doe@example.org";
const JANE = "jane.roe@example.org";

let minted = 0;

/** An Analysis as the server lists it, created `daysAgo` days before 20 August 2026, which records
 *  no model unless `stated` gives one. Each test states the inputs, the age, the creator, the id
 *  and the run settings that it asserts on. */
function listed(
  inputs: AnalysisInputs,
  stated: {
    daysAgo?: number;
    createdBy?: string;
    id?: string;
    modelId?: string;
    effort?: Effort;
  } = {},
): ListedAnalysis {
  minted += 1;
  const created = new Date("2026-08-20T00:00:00Z");
  created.setUTCDate(created.getUTCDate() - (stated.daysAgo ?? 1));
  return listedAnalysis(
    create(AnalysisSchema, {
      id: stated.id ?? `an_${minted}`,
      projectId: "ds-a",
      inputs,
      createdBy: stated.createdBy ?? JOHN,
      createdAt: timestampFromDate(created),
      modelId: stated.modelId,
      effort: stated.effort ?? Effort.UNSPECIFIED,
    }),
  );
}

const COUNTING_REGISTRY: ComposerReads = {
  listProjectFamilies: () => {
    registry.asked += 1;
    return Promise.reject(new Error("the list asked the sample registry"));
  },
};

interface ShownBlock {
  /** The block's heading, and null for a block of Analyses that have no group. */
  heading: string | null;
  /** What the heading says of the block's size, and null where it says nothing. */
  count: string | null;
  rows: ShownRow[];
}

interface ShownRow {
  href: string;
  /** The instant the row's time element states. */
  created: string;
  createdBy: string;
  /** What the row says after the creator. */
  says: string;
  /** What the row says of the model and the effort level the Analysis ran on. */
  ranOn: string;
}

/** Mount the view as the server drew it for a request: `openedOn` and `mine` are what the server
 *  read. The browser shows `url` and holds `cookies`, which by default are what that request would
 *  have carried: a URL that names no scenario, and the cookie that `mine` says. */
async function mount(
  analyses: readonly ListedAnalysis[],
  drawn: {
    openedOn: Scenario;
    mine?: boolean;
    userEmail?: string;
    url?: string;
    cookies?: Record<string, string>;
    /** The path the document was loaded at, where the person came to the Project page by a link
     *  on another page of the app. */
    loadedAt?: string;
  },
) {
  const mine = drawn.mine ?? false;
  const browser = installBrowserState(
    dom.document,
    drawn.url ?? "/project/ds-a",
    drawn.cookies ?? { "themis-my-analyses": mine ? "1" : "0" },
    drawn.loadedAt,
  );
  const edits = { told: 0 };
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
        userEmail={drawn.userEmail ?? JOHN}
        listed={analyses}
        openedOn={drawn.openedOn}
        openedOnMine={mine}
        caseAnalysisKickoffBody="Rank the candidate diagnoses."
        models={["model-a"]}
        creating={false}
        refusal={null}
        onCreate={() => {}}
        onEdit={() => {
          edits.told += 1;
        }}
        reads={COUNTING_REGISTRY}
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
  const oneWithin = (
    root: MiniElement,
    what: string,
    matches: (element: MiniElement) => boolean,
  ): MiniElement => {
    const found = within(root, matches);
    if (found.length !== 1) {
      throw new Error(`the page has ${found.length} of: ${what}`);
    }
    return found[0];
  };
  const one = (what: string, matches: (element: MiniElement) => boolean) =>
    oneWithin(container as unknown as MiniElement, what, matches);
  const act = async (action: () => void): Promise<void> => {
    await React.act(async () => action());
  };
  /** The list, apart from the selector and the composer above it. */
  const list = (): MiniElement =>
    one(
      "list of Analyses",
      (element) =>
        element.tagName === "SECTION" &&
        element.getAttribute("aria-label") === "Analyses",
    );
  const scenarios = (): MiniElement[] =>
    within(
      container as unknown as MiniElement,
      (element) => element.getAttribute("aria-pressed") !== null,
    );
  const scenario = (label: string): MiniElement =>
    one(`scenario "${label}"`, (element) =>
      scenarios().some(
        (each) => each === element && each.textContent.startsWith(label),
      ),
    );
  const search = (): MiniElement =>
    one("search field", (element) => element.getAttribute("type") === "search");
  const mineSwitch = (): MiniElement =>
    one(
      "My analyses",
      (element) => element.getAttribute("type") === "checkbox",
    );
  /** The two parts of an entry of the selector: its label, and what it says of its count. */
  const entryParts = (entry: MiniElement) => {
    const parts = (entry.childNodes[0] as MiniElement).childNodes;
    if (entry.childNodes.length !== 1 || parts.length !== 2) {
      throw new Error("an entry of the selector is not a label and a count");
    }
    return parts;
  };
  const labelOf = (entry: MiniElement): string =>
    entryParts(entry)[0].textContent;
  /** Whether `element` is `ancestor` or stands inside it. */
  const within_ = (element: MiniElement, ancestor: MiniElement): boolean => {
    for (
      let at: MiniElement | null = element;
      at !== null;
      at = at.parentNode as MiniElement | null
    ) {
      if (at === ancestor) return true;
    }
    return false;
  };
  const composerButton = (): MiniElement =>
    one(
      "composer button",
      (element) =>
        element.getAttribute("aria-expanded") !== null &&
        !within_(element, list()),
    );
  /** The buttons that show the rest of a long group, or hide it again, in the list's order. */
  const restButtons = (): MiniElement[] =>
    within(list(), (element) => element.tagName === "BUTTON");
  const field = (id: string): MiniElement =>
    one(`field ${id}`, (element) => element.getAttribute("id") === id);
  const rowsOf = (root: MiniElement): ShownRow[] =>
    within(root, (element) => element.tagName === "A").map((row) => {
      const parts = row.childNodes as MiniElement[];
      if (parts.length !== 4) {
        throw new Error(`a row has ${parts.length} parts`);
      }
      const [when, createdBy, rest, ranOn] = parts;
      // React writes `dateTime` in the prop's case, and the mini DOM keeps an attribute's case.
      return {
        href: row.getAttribute("href") ?? "",
        created:
          oneWithin(
            when,
            "time of creation",
            (each) => each.tagName === "TIME",
          ).getAttribute("dateTime") ?? "",
        createdBy: createdBy.textContent,
        says: rest.textContent,
        ranOn: ranOn.textContent,
      };
    });

  return {
    /** How often the view said that the composer no longer holds the request a refusal was
     *  about. */
    edits,
    /** What the browser's address bar shows, and what its cookies hold. */
    url: browser.url,
    cookies: browser.cookies,
    /** The scenarios the selector offers, each by its label, in the selector's order. */
    offered: (): string[] => scenarios().map((each) => labelOf(each)),
    /** What the selector says of how many Analyses a scenario has. */
    countOf: (label: string): string =>
      (entryParts(scenario(label))[1] as MiniElement).textContent,
    selected: (): string[] =>
      scenarios()
        .filter((each) => each.getAttribute("aria-pressed") === "true")
        .map((each) => labelOf(each)),
    select: (label: string) => act(() => click(container, scenario(label))),
    /** The list's blocks, in the order the page shows them. */
    blocks: (): ShownBlock[] =>
      within(list(), (element) => element.tagName === "ARTICLE").map(
        (block) => {
          const headers = within(block, (each) => each.tagName === "HEADER");
          if (headers.length === 0) {
            return { heading: null, count: null, rows: rowsOf(block) };
          }
          const [header] = headers;
          const heading = oneWithin(
            header,
            "heading",
            (each) => each.tagName === "H3",
          );
          const beside = (header.childNodes as MiniElement[]).filter(
            (each) => each !== heading,
          );
          return {
            heading: heading.textContent,
            count: beside.length === 0 ? null : beside[0].textContent,
            rows: rowsOf(block),
          };
        },
      ),
    /** What the list says of its size, which a screen reader is told when it changes. */
    counted: (): string =>
      oneWithin(
        list(),
        "count",
        (element) => element.getAttribute("role") === "status",
      ).textContent,
    /** What the list says in place of its blocks, where it has none. */
    emptySays: (): string =>
      oneWithin(
        list(),
        "empty notice",
        (element) =>
          element.tagName === "P" && element.getAttribute("role") === null,
      ).textContent,
    search,
    type: (text: string) => act(() => input(container, search(), text)),
    /** Whether the page shows the form with the field labelled `label`. */
    hasField: (label: string): boolean =>
      within(
        container as unknown as MiniElement,
        (element) =>
          ["LABEL", "LEGEND"].includes(element.tagName) &&
          element.textContent.startsWith(label),
      ).length > 0,
    mineIsOn: (): boolean => mineSwitch().checked,
    throwMine: () => act(() => click(container, mineSwitch())),
    /** What each group's button for the rest of its Analyses reads, and pressing the first. */
    restButtons: (): string[] => restButtons().map((each) => each.textContent),
    pressRestButton: () => act(() => click(container, restButtons()[0])),
    /** What the button reads that opens and closes the composer's form. */
    composerButton: (): string => composerButton().textContent,
    pressComposerButton: () => act(() => click(container, composerButton())),
    /** The composer's field with the id `id`, and typing into it. */
    field: (id: string): MiniElement => field(id),
    typeInto: (id: string, text: string) =>
      act(() => input(container, field(id), text)),
  };
}

/** The rows of every block, in the order the page shows them. */
function rows(blocks: ShownBlock[]): ShownRow[] {
  return blocks.flatMap((block) => block.rows);
}

describe("the scenario selector", () => {
  test("offers every scenario the proto declares, by the label its Analyses are read by", async () => {
    const page = await mount([], { openedOn: "freeForm" });

    const labels = scenarioCases().map((name) => {
      const inputs = SAMPLES[name];
      if (!inputs) throw new Error(`no sample inputs for scenario ${name}`);
      return scenarioLabel(inputs);
    });
    expect(page.offered().sort()).toEqual(labels.sort());
  });

  test("says of a scenario how many Analyses the Project holds of it", async () => {
    const page = await mount(
      [
        listed(caseAnalysis("f-7")),
        listed(caseAnalysis("f-8")),
        listed(freeForm("Summarise the cohort.")),
      ],
      { openedOn: "freeForm" },
    );

    expect(page.countOf("Case analysis")).toBe(", analyses: 2");
  });

  test("counts only the signed-in person's Analyses while the list is narrowed to them", async () => {
    const page = await mount(
      [
        listed(caseAnalysis("f-7"), { createdBy: JOHN }),
        listed(caseAnalysis("f-8"), { createdBy: JANE }),
        listed(caseAnalysis("f-9"), { createdBy: JANE }),
      ],
      { openedOn: "freeForm", mine: true, userEmail: JOHN },
    );

    expect(page.countOf("Case analysis")).toBe(", analyses: 1");
  });

  test("has the scenario selected that the server drew the page for, where the URL names none", async () => {
    const page = await mount([], {
      openedOn: "caseAnalysis",
      url: "/project/ds-a",
    });

    expect(page.selected()).toEqual(["Case analysis"]);
  });

  test("shows the selected scenario's form and no other", async () => {
    const page = await mount([], { openedOn: "caseAnalysis" });

    expect(page.hasField("Family")).toBe(true);
    expect(page.hasField("Variant")).toBe(false);
  });

  test("has the scenario selected that the URL names, on a page the browser restored from a payload drawn for another", async () => {
    // Back from an Analysis restores the page as the server first drew it, under the URL that the
    // selection has since rewritten.
    const page = await mount([], {
      openedOn: "variantClassification",
      url: "/project/ds-a?scenario=case_analysis",
    });

    expect(page.selected()).toEqual(["Case analysis"]);
  });
});

describe("the composer", () => {
  test("is closed on a Project that holds an Analysis, so that the list starts near the top", async () => {
    const page = await mount([listed(caseAnalysis("f-7"))], {
      openedOn: "caseAnalysis",
    });

    expect(page.hasField("Family")).toBe(false);
  });

  test.each<[Scenario, string]>([
    ["variantClassification", "New variant classification"],
    ["caseAnalysis", "New case analysis"],
    ["freeForm", "New free-form analysis"],
  ])(
    "offers, while closed, a button that says what it starts: %s",
    async (openedOn, says) => {
      const page = await mount([listed(caseAnalysis("f-7"))], { openedOn });

      expect(page.composerButton()).toBe(says);
    },
  );

  test("shows the selected scenario's form once its button is pressed", async () => {
    const page = await mount([listed(caseAnalysis("f-7"))], {
      openedOn: "caseAnalysis",
    });
    await page.pressComposerButton();

    expect(page.hasField("Family")).toBe(true);
  });

  test("is open on a Project that holds no Analysis, where there is nothing to find", async () => {
    const page = await mount([], { openedOn: "caseAnalysis" });

    expect(page.hasField("Family")).toBe(true);
  });

  test("hides the form again when its button is pressed a second time", async () => {
    const page = await mount([listed(caseAnalysis("f-7"))], {
      openedOn: "variantClassification",
    });
    await page.pressComposerButton();
    await page.pressComposerButton();

    expect(page.hasField("Variant")).toBe(false);
  });

  test("keeps what was entered while it is closed", async () => {
    const page = await mount([listed(caseAnalysis("f-7"))], {
      openedOn: "variantClassification",
    });
    await page.pressComposerButton();
    await page.typeInto("variant", "NM_1.1:c.5del");
    await page.pressComposerButton();
    await page.pressComposerButton();

    expect(page.field("variant").value).toBe("NM_1.1:c.5del");
  });
});

describe("selecting a scenario", () => {
  test("lists that scenario's Analyses in place of the other's", async () => {
    const page = await mount(
      [
        listed(caseAnalysis("f-7"), { id: "an_case_analysis" }),
        listed(variant("NM_1.1", "c.5del"), { id: "an_variant" }),
      ],
      { openedOn: "caseAnalysis" },
    );
    await page.select("Variant classification");

    expect(rows(page.blocks()).map((row) => row.href)).toEqual([
      "/analysis/an_variant",
    ]);
  });

  test("shows that scenario's form in place of the other's", async () => {
    const page = await mount([], { openedOn: "caseAnalysis" });
    await page.select("Variant classification");

    expect(page.hasField("Variant")).toBe(true);
    expect(page.hasField("Family")).toBe(false);
  });

  test("puts the scenario into the page's URL", async () => {
    const page = await mount([], {
      openedOn: "caseAnalysis",
      url: "/project/ds-a",
    });
    await page.select("Free-form");

    expect(page.url()).toBe("/project/ds-a?scenario=free_form");
  });

  test("says that the composer no longer holds a request that was refused", async () => {
    const page = await mount([], { openedOn: "caseAnalysis" });
    await page.select("Free-form");

    expect(page.edits.told).toBe(1);
  });

  test("empties the search field, since what found a family finds no variant", async () => {
    const page = await mount([listed(variant("NM_1.1", "c.5del"))], {
      openedOn: "caseAnalysis",
    });
    await page.type("fam-19");
    await page.select("Variant classification");

    expect(page.search().value).toBe("");
  });

  test("changes nothing where the scenario is the one already selected", async () => {
    const page = await mount([listed(caseAnalysis("f-7"))], {
      openedOn: "caseAnalysis",
    });
    await page.type("f-7");
    await page.select("Case analysis");

    expect(page.search().value).toBe("f-7");
    expect(page.edits.told).toBe(0);
  });
});

describe("the list of a scenario's Analyses", () => {
  test("shows a family's case analyses under the family's name once, and says how many they are", async () => {
    const family = { familyExternalId: "fam-19" };
    const page = await mount(
      [
        listed(caseAnalysis("f-7", family), { daysAgo: 9 }),
        listed(caseAnalysis("f-7", family), { daysAgo: 2 }),
      ],
      { openedOn: "caseAnalysis" },
    );

    expect(
      page.blocks().map(({ heading, count }) => ({ heading, count })),
    ).toEqual([{ heading: "fam-19 registry id f-7", count: "2 analyses" }]);
  });

  test("shows each Analysis of a group with its time of creation, its creator and a link to it", async () => {
    const page = await mount(
      [
        listed(caseAnalysis("f-7"), {
          id: "an_theirs",
          daysAgo: 9,
          createdBy: JANE,
        }),
      ],
      { openedOn: "caseAnalysis", mine: false, userEmail: JOHN },
    );

    expect(rows(page.blocks())).toMatchObject([
      {
        href: "/analysis/an_theirs",
        created: "2026-08-11T00:00:00.000Z",
        createdBy: JANE,
      },
    ]);
  });

  test("shows the model and the effort level that an Analysis records, and nothing for one that records no model", async () => {
    const page = await mount(
      [
        listed(caseAnalysis("f-7"), {
          daysAgo: 1,
          modelId: "model-b",
          effort: Effort.HIGH,
        }),
        listed(caseAnalysis("f-7"), { daysAgo: 2 }),
      ],
      { openedOn: "caseAnalysis" },
    );

    expect(rows(page.blocks()).map((row) => row.ranOn)).toEqual([
      "model-b · High effort",
      "",
    ]);
  });

  test("lists a group's Analyses newest first", async () => {
    const page = await mount(
      [
        listed(caseAnalysis("f-7"), { id: "an_older", daysAgo: 9 }),
        listed(caseAnalysis("f-7"), { id: "an_newest", daysAgo: 2 }),
        listed(caseAnalysis("f-7"), { id: "an_oldest", daysAgo: 30 }),
      ],
      { openedOn: "caseAnalysis" },
    );

    expect(rows(page.blocks()).map((row) => row.href)).toEqual([
      "/analysis/an_newest",
      "/analysis/an_older",
      "/analysis/an_oldest",
    ]);
  });

  test("orders the groups by the newest Analysis of each", async () => {
    const page = await mount(
      [
        // The family whose first run is the oldest of all comes second, by its run of two days ago.
        listed(caseAnalysis("f-7"), { daysAgo: 30 }),
        listed(caseAnalysis("f-8"), { daysAgo: 5 }),
        listed(caseAnalysis("f-9"), { daysAgo: 1 }),
        listed(caseAnalysis("f-7"), { daysAgo: 2 }),
      ],
      { openedOn: "caseAnalysis" },
    );

    expect(page.blocks().map((block) => block.heading)).toEqual([
      "registry id f-9",
      "registry id f-7",
      "registry id f-8",
    ]);
  });

  test("groups a case analysis that stores no name for its family with those of the family that store one", async () => {
    const page = await mount(
      [
        listed(caseAnalysis("f-7", { familyExternalId: "fam-19" })),
        listed(caseAnalysis("f-7")),
      ],
      { openedOn: "caseAnalysis" },
    );

    expect(page.blocks().map((block) => block.rows.length)).toEqual([2]);
  });

  test("heads a family's group with the name its newest Analysis stores", async () => {
    const page = await mount(
      [
        listed(caseAnalysis("f-7", { familyExternalId: "fam-19" }), {
          daysAgo: 40,
        }),
        listed(caseAnalysis("f-7", { familyExternalId: "fam-019" }), {
          daysAgo: 1,
        }),
      ],
      { openedOn: "caseAnalysis" },
    );

    expect(page.blocks().map((block) => block.heading)).toEqual([
      "fam-019 registry id f-7",
    ]);
  });

  test("names a row whose Analysis stores another name for the family than the heading shows", async () => {
    const page = await mount(
      [
        listed(caseAnalysis("f-7", { familyExternalId: "fam-19" }), {
          daysAgo: 40,
        }),
        listed(caseAnalysis("f-7", { familyExternalId: "fam-019" }), {
          daysAgo: 1,
        }),
      ],
      { openedOn: "caseAnalysis" },
    );

    expect(rows(page.blocks()).map((row) => row.says)).toEqual([
      "",
      "fam-19 registry id f-7",
    ]);
  });

  test("says nothing of the size of a group of one Analysis", async () => {
    const page = await mount([listed(caseAnalysis("f-7"))], {
      openedOn: "caseAnalysis",
    });

    expect(page.blocks().map((block) => block.count)).toEqual([null]);
  });

  test("shows a variant's classifications under the variant, each with its own clinical context", async () => {
    const page = await mount(
      [
        listed(variant("NM_1.1", "c.5del", "hypotonia, de novo"), {
          daysAgo: 1,
        }),
        listed(variant("NM_1.1", "c.5del", "seizures, inherited"), {
          daysAgo: 3,
        }),
      ],
      { openedOn: "variantClassification" },
    );

    expect(
      page.blocks().map(({ heading, rows }) => ({
        heading,
        says: rows.map((row) => row.says),
      })),
    ).toEqual([
      {
        heading: "NM_1.1:c.5del",
        says: ["hypotonia, de novo", "seizures, inherited"],
      },
    ]);
  });

  test("keeps a variant written against another version of its transcript in a group of its own", async () => {
    // The page compares the names as written and asks no service whether two mean one variant.
    const page = await mount(
      [
        listed(variant("NM_1.1", "c.5del"), { daysAgo: 1 }),
        listed(variant("NM_1.2", "c.5del"), { daysAgo: 2 }),
      ],
      { openedOn: "variantClassification" },
    );

    expect(page.blocks().map((block) => block.heading)).toEqual([
      "NM_1.1:c.5del",
      "NM_1.2:c.5del",
    ]);
  });

  test("lists free-form Analyses in one block with no heading, newest first, each with its instruction", async () => {
    const page = await mount(
      [
        listed(freeForm("Summarise the cohort."), { daysAgo: 6 }),
        listed(freeForm("Re-review the MYH7 calls."), { daysAgo: 2 }),
      ],
      { openedOn: "freeForm" },
    );

    expect(
      page.blocks().map(({ heading, rows }) => ({
        heading,
        says: rows.map((row) => row.says),
      })),
    ).toEqual([
      {
        heading: null,
        says: ["Re-review the MYH7 calls.", "Summarise the cohort."],
      },
    ]);
  });

  test.each<[string, Scenario, AnalysisInputs[]]>([
    [
      "2 families",
      "caseAnalysis",
      [caseAnalysis("f-7"), caseAnalysis("f-8"), caseAnalysis("f-8")],
    ],
    [
      "2 variants",
      "variantClassification",
      [variant("NM_1.1", "c.5del"), variant("NM_1.1", "c.6del")],
    ],
    [
      "2 analyses",
      "freeForm",
      [freeForm("Summarise the cohort."), freeForm("Summarise the cohort.")],
    ],
  ])(
    "counts what its scenario groups by: %s",
    async (counted, openedOn, inputs) => {
      const page = await mount(
        inputs.map((each) => listed(each)),
        { openedOn },
      );

      expect(page.counted()).toBe(counted);
    },
  );

  test("counts one group in the singular", async () => {
    const page = await mount(
      [listed(caseAnalysis("f-7")), listed(caseAnalysis("f-7"))],
      { openedOn: "caseAnalysis" },
    );

    expect(page.counted()).toBe("1 family");
  });

  test("says that the Project holds no Analysis of the scenario, where it holds only others", async () => {
    const page = await mount([listed(caseAnalysis("f-7"))], {
      openedOn: "freeForm",
    });

    expect(page.emptySays()).toBe(
      "No analysis of this scenario has been created in this Project yet.",
    );
  });

  test.each<Scenario>(["caseAnalysis", "freeForm"])(
    "lists an Analysis of a scenario this build does not know last, under a heading that says so, whichever scenario is selected: %s",
    async (openedOn) => {
      const unknown = create(AnalysisInputsSchema, {});
      const page = await mount(
        [
          listed(unknown, { id: "an_newer_build" }),
          listed(caseAnalysis("f-7")),
          listed(freeForm("Summarise the cohort.")),
        ],
        { openedOn },
      );

      const last = page.blocks().at(-1);
      expect(last?.heading).toBe("Created by a newer version of Themis");
      expect(last?.rows.map((row) => row.href)).toEqual([
        "/analysis/an_newer_build",
      ]);
    },
  );

  test("lists the Analyses of scenarios this build does not know newest first", async () => {
    const unknown = create(AnalysisInputsSchema, {});
    const page = await mount(
      [
        listed(unknown, { id: "an_older", daysAgo: 8 }),
        listed(unknown, { id: "an_newer", daysAgo: 3 }),
      ],
      { openedOn: "freeForm" },
    );

    expect(rows(page.blocks()).map((row) => row.href)).toEqual([
      "/analysis/an_newer",
      "/analysis/an_older",
    ]);
  });
});

describe("a group of many Analyses", () => {
  /** `count` case analyses of one family, the first created a day ago and each next a day earlier. */
  const runs = (count: number, createdBy: (index: number) => string) =>
    Array.from({ length: count }, (_, index) =>
      listed(caseAnalysis("f-7"), {
        id: `an_${index + 1}`,
        daysAgo: index + 1,
        createdBy: createdBy(index),
      }),
    );

  test("shows its newest five Analyses and offers the rest", async () => {
    const page = await mount(
      runs(8, () => JANE),
      {
        openedOn: "caseAnalysis",
        userEmail: JOHN,
      },
    );

    expect(rows(page.blocks()).map((row) => row.href)).toEqual([
      "/analysis/an_1",
      "/analysis/an_2",
      "/analysis/an_3",
      "/analysis/an_4",
      "/analysis/an_5",
    ]);
    expect(page.restButtons()).toEqual(["Show all 8 analyses"]);
  });

  test("shows every Analysis once the rest is asked for", async () => {
    const page = await mount(
      runs(8, () => JANE),
      {
        openedOn: "caseAnalysis",
        userEmail: JOHN,
      },
    );
    await page.pressRestButton();

    expect(rows(page.blocks())).toHaveLength(8);
  });

  test("shows its newest five again when its button is pressed a second time", async () => {
    const page = await mount(
      runs(8, () => JANE),
      {
        openedOn: "caseAnalysis",
        userEmail: JOHN,
      },
    );
    await page.pressRestButton();
    await page.pressRestButton();

    expect(rows(page.blocks())).toHaveLength(5);
  });

  test("still says how many Analyses it holds in all", async () => {
    const page = await mount(
      runs(8, () => JANE),
      {
        openedOn: "caseAnalysis",
        userEmail: JOHN,
      },
    );

    expect(page.blocks().map((block) => block.count)).toEqual(["8 analyses"]);
  });

  test("says how many of the Analyses it hides are the signed-in person's own", async () => {
    // The newest is the reader's and shows; the two oldest are the reader's too, and hidden.
    const page = await mount(
      runs(8, (index) => (index === 0 || index >= 6 ? JOHN : JANE)),
      { openedOn: "caseAnalysis", userEmail: JOHN },
    );

    expect(page.restButtons()).toEqual([
      "Show all 8 analyses, including 2 more of yours",
    ]);
  });

  test("is shown whole where cutting it would hide a single Analysis", async () => {
    const page = await mount(
      runs(6, () => JANE),
      {
        openedOn: "caseAnalysis",
        userEmail: JOHN,
      },
    );

    expect(rows(page.blocks())).toHaveLength(6);
    expect(page.restButtons()).toEqual([]);
  });

  test("is not cut where the scenario does not group, since the list is then all there is", async () => {
    const page = await mount(
      Array.from({ length: 8 }, (_, index) =>
        listed(freeForm("Summarise the cohort."), { daysAgo: index + 1 }),
      ),
      { openedOn: "freeForm" },
    );

    expect(rows(page.blocks())).toHaveLength(8);
  });
});

describe("the search field", () => {
  const families = () => [
    listed(caseAnalysis("f-7", { familyExternalId: "fam-19" }), { daysAgo: 1 }),
    listed(caseAnalysis("f-70", { familyExternalId: "kindred-3" }), {
      daysAgo: 2,
    }),
    listed(caseAnalysis("f-9", { familyExternalId: "fam-21" }), { daysAgo: 3 }),
  ];

  test.each<[Scenario, string]>([
    ["caseAnalysis", "Search by family id"],
    ["variantClassification", "Search by variant"],
    ["freeForm", "Search instructions"],
  ])("says what it reads for %s", async (openedOn, says) => {
    const page = await mount([], { openedOn });

    expect(page.search().getAttribute("placeholder")).toBe(says);
  });

  test.each([
    ["an external id", "fam-19", ["fam-19 registry id f-7"]],
    [
      "a part of external ids, in another case",
      "FAM-",
      ["fam-19 registry id f-7", "fam-21 registry id f-9"],
    ],
    [
      "a registry id that is a part of another",
      "f-7",
      ["fam-19 registry id f-7", "kindred-3 registry id f-70"],
    ],
    ["an id with spaces around it", " fam-19 ", ["fam-19 registry id f-7"]],
  ])(
    "keeps the families one of whose ids contains what is typed: %s",
    async (_what, typed, kept) => {
      const page = await mount(families(), { openedOn: "caseAnalysis" });
      await page.type(typed);

      expect(page.blocks().map((block) => block.heading)).toEqual(kept);
    },
  );

  test("keeps a family whole that is found by a name only an older Analysis of it stores", async () => {
    const page = await mount(
      [
        listed(caseAnalysis("f-7", { familyExternalId: "fam-19" }), {
          id: "an_old_name",
          daysAgo: 40,
        }),
        listed(caseAnalysis("f-7", { familyExternalId: "fam-019" }), {
          id: "an_new_name",
          daysAgo: 1,
        }),
      ],
      { openedOn: "caseAnalysis" },
    );
    await page.type("fam-19");

    expect(rows(page.blocks()).map((row) => row.href)).toEqual([
      "/analysis/an_new_name",
      "/analysis/an_old_name",
    ]);
  });

  test("says how many of the scenario's groups it kept", async () => {
    const page = await mount(families(), { openedOn: "caseAnalysis" });
    await page.type("fam-19");

    expect(page.counted()).toBe("1 of 3 families");
  });

  test("says that nothing matches what is typed, where no id contains it", async () => {
    const page = await mount(families(), { openedOn: "caseAnalysis" });
    await page.type(" fam-99 ");

    expect(page.emptySays()).toBe("Nothing here matches “fam-99”.");
  });

  test("reads a classification's variant", async () => {
    const page = await mount(
      [
        listed(variant("NM_1.1", "c.5del")),
        listed(variant("NM_2.1", "c.77A>G")),
      ],
      { openedOn: "variantClassification" },
    );
    await page.type("c.77a");

    expect(page.blocks().map((block) => block.heading)).toEqual([
      "NM_2.1:c.77A>G",
    ]);
  });

  test("reads a free-form Analysis's instruction", async () => {
    const page = await mount(
      [
        listed(freeForm("Summarise the cohort.")),
        listed(freeForm("Re-review the MYH7 calls.")),
      ],
      { openedOn: "freeForm" },
    );
    await page.type("myh7");

    expect(rows(page.blocks()).map((row) => row.says)).toEqual([
      "Re-review the MYH7 calls.",
    ]);
  });
});

describe("the list narrowed to the signed-in person's Analyses", () => {
  const ofTwoPeople = () => [
    // Newest overall, and another person's: it neither counts nor puts its family first.
    listed(caseAnalysis("f-7"), {
      id: "an_theirs",
      daysAgo: 1,
      createdBy: JANE,
    }),
    listed(caseAnalysis("f-7"), {
      id: "an_mine_old",
      daysAgo: 20,
      createdBy: JOHN,
    }),
    listed(caseAnalysis("f-8"), {
      id: "an_mine_new",
      daysAgo: 5,
      createdBy: JOHN,
    }),
    listed(caseAnalysis("f-9"), {
      id: "an_theirs_alone",
      daysAgo: 2,
      createdBy: JANE,
    }),
  ];

  test("holds that person's Analyses and nobody else's", async () => {
    const page = await mount(ofTwoPeople(), {
      openedOn: "caseAnalysis",
      mine: true,
      userEmail: JOHN,
    });

    expect(rows(page.blocks()).map((row) => row.createdBy)).toEqual([
      JOHN,
      JOHN,
    ]);
  });

  test("orders the groups by that person's newest Analysis of each", async () => {
    const page = await mount(ofTwoPeople(), {
      openedOn: "caseAnalysis",
      mine: true,
      userEmail: JOHN,
    });

    expect(page.blocks().map((block) => block.heading)).toEqual([
      "registry id f-8",
      "registry id f-7",
    ]);
  });

  test("counts the groups that hold an Analysis of that person", async () => {
    const page = await mount(ofTwoPeople(), {
      openedOn: "caseAnalysis",
      mine: true,
      userEmail: JOHN,
    });

    expect(page.counted()).toBe("2 families");
  });

  test("holds that person's Analyses of scenarios this build does not know, and nobody else's", async () => {
    const unknown = create(AnalysisInputsSchema, {});
    const page = await mount(
      [
        listed(unknown, { id: "an_mine", createdBy: JOHN }),
        listed(unknown, { id: "an_theirs", createdBy: JANE }),
      ],
      { openedOn: "freeForm", mine: true, userEmail: JOHN },
    );

    expect(rows(page.blocks()).map((row) => row.href)).toEqual([
      "/analysis/an_mine",
    ]);
  });

  test("says that the person has created no Analysis of the scenario, where only others have", async () => {
    const page = await mount(
      [listed(caseAnalysis("f-7"), { createdBy: JANE })],
      {
        openedOn: "caseAnalysis",
        mine: true,
        userEmail: JOHN,
      },
    );

    expect(page.emptySays()).toBe(
      "You have created no analysis of this scenario in this Project.",
    );
  });
});

describe("the My analyses switch", () => {
  const ofTwoPeople = () => [
    listed(freeForm("Summarise the cohort."), {
      id: "an_mine",
      daysAgo: 1,
      createdBy: JOHN,
    }),
    listed(freeForm("Re-review the MYH7 calls."), {
      id: "an_theirs",
      daysAgo: 2,
      createdBy: JANE,
    }),
  ];

  test("narrows the list to the signed-in person's Analyses when it is thrown", async () => {
    const page = await mount(ofTwoPeople(), {
      openedOn: "freeForm",
      mine: false,
      userEmail: JOHN,
    });
    await page.throwMine();

    expect(rows(page.blocks()).map((row) => row.href)).toEqual([
      "/analysis/an_mine",
    ]);
  });

  test("keeps the preference in the cookie that the server reads on the next visit", async () => {
    const page = await mount(ofTwoPeople(), {
      openedOn: "freeForm",
      mine: false,
      userEmail: JOHN,
    });
    await page.throwMine();

    expect(page.cookies()).toBe("themis-my-analyses=1");
  });

  test("narrows the list on a page that was reached by a link from the Projects page", async () => {
    // The browser matches a cookie's path against the path the document was loaded at, which is
    // `/` here, so a cookie of the Project page's own path would be written and never read back.
    const page = await mount(ofTwoPeople(), {
      openedOn: "freeForm",
      mine: false,
      userEmail: JOHN,
      url: "/project/ds-a",
      loadedAt: "/",
    });
    await page.throwMine();

    expect(page.mineIsOn()).toBe(true);
    expect(rows(page.blocks()).map((row) => row.href)).toEqual([
      "/analysis/an_mine",
    ]);
  });

  test("lists everybody's Analyses again when it is thrown back", async () => {
    const page = await mount(ofTwoPeople(), {
      openedOn: "freeForm",
      mine: true,
      userEmail: JOHN,
    });
    await page.throwMine();

    expect(rows(page.blocks()).map((row) => row.href)).toEqual([
      "/analysis/an_mine",
      "/analysis/an_theirs",
    ]);
  });

  test("is on, and the list narrowed, where the cookie says so on a page the browser restored from a payload drawn without it", async () => {
    // Back from an Analysis restores the page as the server first drew it, before the switch was
    // thrown.
    const page = await mount(ofTwoPeople(), {
      openedOn: "freeForm",
      mine: false,
      userEmail: JOHN,
      cookies: { "themis-my-analyses": "1" },
    });

    expect(page.mineIsOn()).toBe(true);
    expect(rows(page.blocks()).map((row) => row.href)).toEqual([
      "/analysis/an_mine",
    ]);
  });
});
