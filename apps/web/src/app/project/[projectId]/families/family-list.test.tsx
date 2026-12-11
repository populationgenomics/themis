import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  test,
} from "bun:test";
import { create } from "@bufbuild/protobuf";
import { Code, ConnectError } from "@connectrpc/connect";
import {
  click,
  findAll,
  install,
  MiniElement,
} from "@/components/minidom.test-support";
import type { FamilyReads } from "@/lib/queries";
import {
  AffectedStatus,
  type DescribeProjectFamilyResponse,
  DescribeProjectFamilyResponseSchema,
  type ListProjectFamiliesResponse,
  ListProjectFamiliesResponseSchema,
  Sex,
} from "@/models/sample-metadata";

// The family page's client island, mounted over reads the test answers: what it shows and announces
// while the listing loads, fails and is asked for again, and when a row is opened.

let dom: ReturnType<typeof install>;
let React: typeof import("react");
let createRoot: typeof import("react-dom/client").createRoot;
const unmounts: (() => void)[] = [];
let FamilyList: typeof import("./family-list").FamilyList;
let withFocusedRow: typeof import("./family-list").withFocusedRow;

beforeAll(async () => {
  dom = install();
  React = await import("react");
  ({ createRoot } = await import("react-dom/client"));
  ({ FamilyList, withFocusedRow } = await import("./family-list"));
});

afterEach(() => {
  while (unmounts.length > 0) unmounts.pop()?.();
});

afterAll(() => {
  dom.uninstall();
});

const LISTING = create(ListProjectFamiliesResponseSchema, {
  families: [
    {
      familyId: "f-7",
      externalId: "fam-19",
      members: [
        {
          participantId: "p-71",
          externalId: "inst-0042",
          sex: Sex.FEMALE,
          affected: AffectedStatus.AFFECTED,
          sequencingTypes: ["genome"],
        },
      ],
    },
    { familyId: "f-8", externalId: "fam-20" },
  ],
});

const RECORD = create(DescribeProjectFamilyResponseSchema, {
  familyId: "f-7",
  externalId: "fam-19",
  description: "Developmental delay in the child.",
  members: [
    {
      participantId: "p-71",
      externalId: "inst-0042",
      phenotypeTermsPresent: ["HP:0001263"],
      phenotypeTermLabels: [
        { termId: "HP:0001263", label: "Global developmental delay" },
      ],
    },
  ],
  phenotypeOntologyRelease: "2026-09-01",
});

/** Reads that answer each call with the next of the outcomes a test queued for it: an answer, a
 *  failure, or a promise of an answer that the test settles when it chooses. */
function reads(outcomes: {
  listing?: (
    | ListProjectFamiliesResponse
    | Error
    | Promise<ListProjectFamiliesResponse>
  )[];
  record?: (DescribeProjectFamilyResponse | Error)[];
}): FamilyReads & { listed: number; described: string[] } {
  const next = async <Answer,>(
    queue: (Answer | Error | Promise<Answer>)[] | undefined,
  ): Promise<Answer> => {
    const outcome = queue?.shift();
    if (outcome === undefined) throw new Error("the test queued no answer");
    if (outcome instanceof Error) throw outcome;
    return outcome;
  };
  const calls = { listed: 0, described: [] as string[] };
  return Object.assign(calls, {
    listProjectFamilies: (async () => {
      calls.listed += 1;
      return next(outcomes.listing);
    }) as FamilyReads["listProjectFamilies"],
    describeProjectFamily: (async (request: { familyId?: string }) => {
      calls.described.push(request.familyId ?? "");
      return next(outcomes.record);
    }) as FamilyReads["describeProjectFamily"],
  });
}

/** Let the reads answer and the page draw what they answered. */
async function settle(): Promise<void> {
  for (let turn = 0; turn < 3; turn++) {
    await React.act(
      async () => new Promise<void>((done) => setTimeout(done, 0)),
    );
  }
}

async function mount(using: FamilyReads): Promise<MiniElement> {
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const root = createRoot(container as unknown as Element);
  unmounts.push(() => {
    React.act(() => root.unmount());
    dom.document.body.removeChild(container);
  });
  await React.act(async () =>
    root.render(<FamilyList projectId="ds-a" reads={using} />),
  );
  return container;
}

function withRole(root: MiniElement, role: string): MiniElement[] {
  return findAll(
    root,
    (node) => node instanceof MiniElement && node.getAttribute("role") === role,
  ) as MiniElement[];
}

function button(root: MiniElement, text: string): MiniElement {
  const [found] = findAll(
    root,
    (node) =>
      node instanceof MiniElement &&
      node.tagName === "BUTTON" &&
      node.textContent.includes(text),
  );
  if (!(found instanceof MiniElement)) throw new Error(`no button "${text}"`);
  return found;
}

/** The region that announces what stands in the list's place: the second status, after the count. */
function notice(root: MiniElement): MiniElement {
  return withRole(root, "status")[1];
}

describe("the family list", () => {
  test("announces that it is loading in a region that is there before the listing arrives, and empties it after", async () => {
    const answer = Promise.withResolvers<ListProjectFamiliesResponse>();
    const page = await mount(reads({ listing: [answer.promise] }));
    const region = notice(page);
    expect(region.textContent).toBe("Loading the Project's families…");

    answer.resolve(LISTING);
    await settle();
    // The same region, so a screen reader hears its text change.
    expect(notice(page)).toBe(region);
    expect(region.textContent).toBe("");
    expect(withRole(page, "status")[0].textContent).toBe("2 families");
  });

  test("draws the families as a list whose rows say where they stand in it", async () => {
    const page = await mount(reads({ listing: [LISTING] }));
    await settle();
    const [list] = withRole(page, "list");
    expect(list.tagName).toBe("UL");
    expect(list.getAttribute("aria-label")).toBe("Families");
    const rows = findAll(
      list,
      (node) =>
        node instanceof MiniElement && node.hasAttribute("aria-posinset"),
    ) as MiniElement[];
    expect(
      rows.map((row) => [
        row.getAttribute("aria-posinset"),
        row.getAttribute("aria-setsize"),
      ]),
    ).toEqual([
      ["1", "2"],
      ["2", "2"],
    ]);
  });

  test("announces a Project whose dataset holds no family", async () => {
    const empty = create(ListProjectFamiliesResponseSchema, {});
    const page = await mount(reads({ listing: [empty] }));
    await settle();
    expect(notice(page).textContent).toBe(
      "The sample registry holds no family for this Project.",
    );
    expect(withRole(page, "list")).toEqual([]);
  });

  test("says why the listing failed, and asks the registry again only when told to", async () => {
    const second = Promise.withResolvers<ListProjectFamiliesResponse>();
    const using = reads({
      listing: [
        new ConnectError("no answer", Code.Unavailable),
        second.promise,
      ],
    });
    const page = await mount(using);
    await settle();
    const [alert] = withRole(page, "alert");
    expect(alert.textContent).toContain(
      "The sample registry gave no answer. Try again in a moment.",
    );
    expect(notice(page).textContent).toBe("");
    expect(using.listed).toBe(1);

    await React.act(async () => click(page, button(page, "Try again")));
    await settle();
    expect(notice(page).textContent).toBe("Loading the Project's families…");
    expect(withRole(page, "alert")).toEqual([]);
    second.resolve(LISTING);
    await settle();
    expect(using.listed).toBe(2);
    expect(withRole(page, "alert")).toEqual([]);
    expect(page.textContent).toContain("fam-19");
  });

  test("words a Project beyond a bound as the service does, and blames no record", async () => {
    const beyond = new ConnectError(
      "the Project has 10001 families; a listing holds at most 10000",
      Code.FailedPrecondition,
    );
    const page = await mount(reads({ listing: [beyond] }));
    await settle();
    expect(withRole(page, "alert")[0].textContent).toContain(
      "This Project's families cannot be listed: the Project has 10001 families; a listing holds at most 10000.",
    );
    expect(page.textContent).not.toContain("at fault");
  });

  test("reads a family's clinical record when its row is opened, and names the ontology while it shows", async () => {
    const using = reads({ listing: [LISTING], record: [RECORD] });
    const page = await mount(using);
    await settle();
    expect(using.described).toEqual([]);
    expect(page.textContent).not.toContain("Human Phenotype Ontology");

    await React.act(async () => click(page, button(page, "fam-19")));
    await settle();
    expect(using.described).toEqual(["f-7"]);
    expect(page.textContent).toContain("Global developmental delay");
    expect(page.textContent).toContain(
      "This page uses the Human Phenotype Ontology, release 2026-09-01.",
    );

    await React.act(async () => click(page, button(page, "fam-19")));
    expect(page.textContent).not.toContain("Global developmental delay");
    expect(page.textContent).not.toContain("Human Phenotype Ontology");
  });

  test("says why an opened row's record cannot be shown, beside a row that stays listed", async () => {
    const fault = new ConnectError(
      "member 'p-71' of family 'f-7': the registry holds no external id for them",
      Code.FailedPrecondition,
    );
    const using = reads({ listing: [LISTING], record: [fault, RECORD] });
    const page = await mount(using);
    await settle();
    await React.act(async () => click(page, button(page, "fam-19")));
    await settle();
    const [alert] = withRole(page, "alert");
    expect(alert.textContent).toContain(
      "This family's clinical record cannot be shown: member 'p-71' of family 'f-7': the registry holds no external id for them.",
    );
    expect(page.textContent).toContain("fam-20");
    expect(page.textContent).not.toContain("Human Phenotype Ontology");

    await React.act(async () => click(page, button(page, "Try again")));
    await settle();
    expect(using.described).toEqual(["f-7", "f-7"]);
    expect(page.textContent).toContain("Global developmental delay");
  });
});

describe("withFocusedRow", () => {
  const range = { startIndex: 40, endIndex: 50, overscan: 2, count: 1204 };

  test("keeps the focused row drawn when it has scrolled out of the range", () => {
    const drawn = withFocusedRow(range, 3);
    expect(drawn[0]).toBe(3);
    expect(drawn.slice(1)).toEqual(withFocusedRow(range, null));
    expect(withFocusedRow(range, 900).at(-1)).toBe(900);
  });

  test("draws the range alone when no row has the focus, or the focused one is in it or is gone", () => {
    const alone = withFocusedRow(range, null);
    expect(alone).toEqual([
      38, 39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52,
    ]);
    expect(withFocusedRow(range, 45)).toEqual(alone);
    expect(withFocusedRow(range, 1204)).toEqual(alone);
  });
});
