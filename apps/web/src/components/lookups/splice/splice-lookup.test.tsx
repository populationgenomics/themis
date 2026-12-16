import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  test,
} from "bun:test";
import fs from "node:fs";
import path from "node:path";
import { create, type MessageInitShape } from "@bufbuild/protobuf";
import { Code, ConnectError } from "@connectrpc/connect";
import {
  click,
  findAll,
  input,
  install,
  MiniElement,
} from "@/components/minidom.test-support";
import type {
  Igv,
  ReadsBrowser,
  ReadsBrowserOptions,
} from "@/components/widgets/reads/igv";
import type { SpliceLookupEndpoints } from "@/lib/third-party";
import {
  SpliceAi2NotScored_Reason,
  type SpliceAi2Outcome,
  SpliceAi2OutcomeSchema,
} from "@/models/splice";
import type { Address, LookupServices } from "./splice-lookup";

// The look-up page's client island, mounted over services and an address the test holds: what each
// table of the results draws of an answer, that the tables load and fail apart, what the page asks
// of which service and how often, and how the look-up and the address follow each other. The
// outside services' answers are the recorded ones (fixtures/splice-lookup); SpliceAI2's are stated
// here.

const ENDPOINTS: SpliceLookupEndpoints = {
  spliceai: "https://spliceai.test/spliceai/",
  pangolin: "https://pangolin.test/pangolin/",
  scoreLookup: "https://scores.test/",
  genebe: "https://genebe.test/variant-relaxed",
  gnomad: "https://gnomad.test/api",
  myvariant: "https://myvariant.test/v1/variant/",
  tracks: null,
};

const recorded = (name: string): unknown =>
  JSON.parse(
    fs.readFileSync(
      path.join(import.meta.dir, "../../../../fixtures/splice-lookup", name),
      "utf8",
    ),
  );

type OutcomeInit = MessageInitShape<typeof SpliceAi2OutcomeSchema>;

const site = (
  deltaScore: number,
  distance: number,
  referenceScore: number,
  alternateScore: number,
) => ({ deltaScore, distance, referenceScore, alternateScore });
/** A precomputed effect with one site at or above the cutoff. */
const scored = (...numbers: Parameters<typeof site>) => [site(...numbers)];
/** A precomputed effect with every site below the cutoff. */
const BELOW: ReturnType<typeof site>[] = [];
/** A computed effect's three sites: the one given, and two that the variant does not change. */
const effect = (...numbers: Parameters<typeof site>) => [
  site(...numbers),
  site(0, 0, 0, 0),
  site(0, -1, 0, 0),
];

/** A precomputed answer: one strand, a gene, three numbers at each shade and one effect below the
 *  cutoff. */
const PRECOMPUTED: OutcomeInit = {
  outcome: {
    case: "scores",
    value: {
      answer: {
        case: "precomputed",
        value: {
          scoreCutoff: 0.05,
          strands: [
            {
              strand: -1,
              genes: [
                {
                  symbol: "GENE1",
                  hgncId: "HGNC:99000001",
                  ensemblGeneId: "ENSG09999990001",
                },
              ],
              acceptorLoss: scored(0.5, -2, 0.71, 0.21),
              donorLoss: scored(0.25, -147, 0.88, 0.63),
              acceptorGain: BELOW,
              donorGain: scored(0.1, 66, 0.01, 0.11),
            },
          ],
        },
      },
      spliceai2Release: "8.7",
      provenance: [
        {
          source: "A precomputed table",
          datasetVersions: ["SpliceAI2 9.9", "copies/prefix-1"],
          query: "8-140300616-T-G",
        },
      ],
    },
  },
};

/** A precomputed answer with effects of three, two, no and one site. */
const SEVERAL_SITES: OutcomeInit = {
  outcome: {
    case: "scores",
    value: {
      answer: {
        case: "precomputed",
        value: {
          scoreCutoff: 0.05,
          strands: [
            {
              strand: -1,
              genes: [{ symbol: "GENE1" }],
              acceptorLoss: [
                site(0.5, -2, 0.71, 0.21),
                site(0.31, 318, 0.44, 0.13),
                site(0.06, -90, 0.2, 0.14),
              ],
              donorLoss: [
                site(0.25, -147, 0.88, 0.63),
                site(0.25, -161, 0.35, 0.1),
              ],
              acceptorGain: BELOW,
              donorGain: scored(0.1, 66, 0.01, 0.11),
            },
          ],
        },
      },
      spliceai2Release: "8.7",
    },
  },
};

/** A computed answer whose donor loss has a second site that shows as 0.01 or more and a third
 *  that shows as 0.00. */
const COMPUTED_SEVERAL_SITES: OutcomeInit = {
  outcome: {
    case: "scores",
    value: {
      answer: {
        case: "computed",
        value: {
          strands: [
            {
              strand: 1,
              acceptorLoss: effect(0, 14, 0, 0),
              donorLoss: [
                site(0.52, 3, 0.94, 0.42),
                site(0.01, -212, 0.31, 0.3),
                site(0, 40, 0, 0),
              ],
              acceptorGain: effect(0.02, -117, 0.01, 0.03),
              donorGain: effect(0.09, -41, 0.03, 0.12),
            },
          ],
        },
      },
      spliceai2Release: "8.7",
    },
  },
};

/** A computed answer on both strands of a position with no gene. */
const COMPUTED: OutcomeInit = {
  outcome: {
    case: "scores",
    value: {
      answer: {
        case: "computed",
        value: {
          strands: [1, -1].map((strand) => ({
            strand,
            acceptorLoss: effect(0, 14, 0, 0),
            donorLoss: effect(0.52, 3, 0.94, 0.42),
            acceptorGain: effect(0.02, -117, 0.01, 0.03),
            donorGain: effect(0.09, -41, 0.03, 0.12),
          })),
        },
      },
      spliceai2Release: "8.7",
      provenance: [
        {
          source: "A model service",
          datasetVersions: ["SpliceAI2 9.9", "checkpoint sha256:abc123"],
        },
        { source: "A transcript store", datasetVersions: ["store 1.2.3"] },
      ],
    },
  },
};

const NOT_SCORED: OutcomeInit = {
  outcome: {
    case: "notScored",
    value: {
      reason: SpliceAi2NotScored_Reason.POSITION_NOT_SERVED,
      detail: "Y-20000-A-G lies in a region whose sequence is chrX's: X-20000",
    },
  },
};

type Answer<T> = T | Error | Promise<T>;

/** Services that answer as a test says and count what they were asked. `broad` answers a request
 *  by the endpoint it goes to; the recorded answers where a test says nothing. */
function services(
  answers: {
    spliceai2?: Answer<OutcomeInit>;
    spliceai?: Answer<{ status: number; body: unknown }>;
    pangolin?: Answer<{ status: number; body: unknown }>;
    scoreLookup?: Answer<{ status: number; body: unknown }>;
    genebe?: Answer<{ status: number; body: unknown }>;
    gnomad?: Answer<{ status: number; body: unknown }>;
    myvariant?: Answer<{ status: number; body: unknown }>;
  } = {},
): LookupServices & { asked: string[] } {
  const asked: string[] = [];
  const settle = async <T,>(answer: Answer<T>): Promise<T> => {
    const settled = await answer;
    if (settled instanceof Error) throw settled;
    return settled;
  };
  return {
    asked,
    async predictSpliceAi2(variant): Promise<SpliceAi2Outcome> {
      asked.push(`spliceai2 ${variant}`);
      return create(
        SpliceAi2OutcomeSchema,
        await settle(answers.spliceai2 ?? PRECOMPUTED),
      );
    },
    async fetchJson(url, _signal, post) {
      const { pathname, search } = new URL(url);
      if (url.startsWith(ENDPOINTS.gnomad)) {
        const sent = JSON.parse(post?.body ?? "{}") as {
          variables?: { variantId?: string };
        };
        asked.push(`gnomad ${sent.variables?.variantId}`);
        return settle(
          answers.gnomad ?? { status: 200, body: recorded("gnomad.json") },
        );
      }
      if (url.startsWith(ENDPOINTS.myvariant)) {
        asked.push(`myvariant ${decodeURIComponent(pathname)}${search}`);
        return settle(
          answers.myvariant ?? {
            status: 200,
            body: recorded("myvariant.json"),
          },
        );
      }
      // A prediction service answers a position with no alleles in another form than a variant.
      const position =
        new URLSearchParams(search).get("variant")?.split("-").length === 2;
      if (url.startsWith(ENDPOINTS.spliceai)) {
        asked.push(`spliceai ${search}`);
        return settle(
          answers.spliceai ?? {
            status: 200,
            body: recorded(
              position ? "spliceai-position.json" : "spliceai.json",
            ),
          },
        );
      }
      if (url.startsWith(ENDPOINTS.pangolin)) {
        asked.push(`pangolin ${search}`);
        return settle(
          answers.pangolin ?? {
            status: 200,
            body: recorded(
              position ? "pangolin-position.json" : "pangolin.json",
            ),
          },
        );
      }
      if (url.startsWith(ENDPOINTS.genebe)) {
        asked.push(`genebe ${search}`);
        return settle(
          answers.genebe ?? { status: 200, body: recorded("genebe.json") },
        );
      }
      if (url.startsWith(ENDPOINTS.scoreLookup)) {
        asked.push(`scores ${search}`);
        return settle(
          answers.scoreLookup ?? {
            status: 200,
            body: recorded("score-lookup.json"),
          },
        );
      }
      throw new Error(`a request to ${url}, which no endpoint of the page is`);
    },
  };
}

/** An address the test holds, which tells of a change as a browser does: after the write that
 *  made it, and not at all where the fragment stays what it was. `writes` lists what the page
 *  wrote, and `go` moves the address as the back button or a followed link would. */
function fakeAddress(fragment = ""): Address & {
  writes: [string, string][];
  go(fragment: string): void;
} {
  let current = fragment;
  const listeners = new Set<() => void>();
  const writes: [string, string][] = [];
  const move = (next: string): void => {
    if (next === current) return;
    current = next;
    setTimeout(() => {
      for (const listener of [...listeners]) listener();
    }, 0);
  };
  return {
    writes,
    read: () => current,
    write(next, how) {
      writes.push([how, next]);
      move(next);
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    go: move,
  };
}

/** An igv.js that draws nothing and lists what each browser was created with. */
function fakeIgv(): {
  load: () => Promise<Igv>;
  created: ReadsBrowserOptions[];
} {
  const created: ReadsBrowserOptions[] = [];
  const igv: Igv = {
    async createBrowser(_host, options) {
      created.push(options);
      const browser: ReadsBrowser = {
        on() {},
        zoomIn() {},
        zoomOut() {},
        search() {},
      };
      return browser;
    },
    removeBrowser() {},
  };
  return { load: async () => igv, created };
}

const EXAMPLE = "#variant=chr8-140300616-T-G";
const VARIANT_QUERY = "variant=8-140300616-T-G";

describe("the splice look-up page", () => {
  let dom: ReturnType<typeof install>;
  let React: typeof import("react");
  let createRoot: typeof import("react-dom/client").createRoot;
  let SpliceLookup: typeof import("./splice-lookup").SpliceLookup;
  const realFetch = globalThis.fetch;
  const global = globalThis as { getComputedStyle?: unknown };
  const realComputedStyle = global.getComputedStyle;
  const unmounts: (() => void)[] = [];

  beforeAll(async () => {
    dom = install();
    React = await import("react");
    ({ createRoot } = await import("react-dom/client"));
    ({ SpliceLookup } = await import("./splice-lookup"));
    // The genome view takes the page's font for its canvas; the test DOM lays nothing out.
    global.getComputedStyle = () => ({ fontFamily: "sans-serif" });
  });

  afterEach(() => {
    while (unmounts.length > 0) unmounts.pop()?.();
    globalThis.fetch = realFetch;
  });

  afterAll(() => {
    if (realComputedStyle === undefined) delete global.getComputedStyle;
    else global.getComputedStyle = realComputedStyle;
    dom.uninstall();
  });

  async function settle(): Promise<void> {
    for (let turn = 0; turn < 4; turn++) {
      await React.act(
        async () => new Promise<void>((done) => setTimeout(done, 0)),
      );
    }
  }

  async function mount(
    using: LookupServices,
    address: Address,
    igv = fakeIgv(),
  ): Promise<MiniElement> {
    const container = dom.document.createElement("div");
    dom.document.body.appendChild(container);
    const root = createRoot(container as unknown as Element);
    unmounts.push(() => {
      React.act(() => root.unmount());
      dom.document.body.removeChild(container);
    });
    await React.act(async () =>
      root.render(
        <SpliceLookup
          endpoints={ENDPOINTS}
          examples={["chr8-140300616-T-G"]}
          services={using}
          address={address}
          loadIgv={igv.load}
        />,
      ),
    );
    await settle();
    return container;
  }

  const all = (
    root: MiniElement,
    matches: (element: MiniElement) => boolean,
  ): MiniElement[] =>
    findAll(
      root,
      (node) => node instanceof MiniElement && matches(node),
    ) as MiniElement[];

  const part = (
    root: MiniElement,
    attribute: string,
    value: string,
  ): MiniElement => {
    const [found] = all(
      root,
      (element) => element.getAttribute(attribute) === value,
    );
    if (found === undefined) throw new Error(`no ${attribute}=${value}`);
    return found;
  };
  const section = (page: MiniElement, name: string): MiniElement =>
    part(page, "data-section", name);

  /** What an element shows a reader: its text without the copy of a hint that a screen reader is
   *  given beside the hinted text, and without the words meant for a screen reader alone. */
  const shown = (element: MiniElement): string =>
    element.childNodes
      .map((child) => {
        if (!(child instanceof MiniElement)) return child.textContent;
        return child.hasAttribute("data-tooltip-text") ||
          child.getAttribute("class")?.split(" ").includes("sr-only")
          ? ""
          : shown(child);
      })
      .join("");

  /** The cells of each body row of the tables under `root`, as shown, without the cell that
   *  repeats the variant at the head of a table's first group of rows. */
  const rows = (root: MiniElement): string[][] =>
    all(root, (element) => element.tagName === "TR")
      .filter(
        (row) =>
          row.parentNode instanceof MiniElement &&
          row.parentNode.tagName === "TBODY",
      )
      .map((row) =>
        all(
          row,
          (element) =>
            element.tagName === "TD" &&
            element.getAttribute("data-cell") !== "variant",
        ).map(shown),
      );

  /** The column heads of the table under `root`, as shown. */
  const heads = (root: MiniElement): string[] =>
    all(
      root,
      (element) =>
        element.tagName === "TH" && element.getAttribute("scope") === "col",
    ).map(shown);

  // React sets a control's name as a property, which the test DOM keeps as one.
  const named = (root: MiniElement, tag: string, name: string): MiniElement => {
    const [found] = all(
      root,
      (element) =>
        element.tagName === tag &&
        (element as unknown as { name?: string }).name === name,
    );
    if (found === undefined) throw new Error(`no ${tag} named ${name}`);
    return found;
  };
  const button = (root: MiniElement, text: string): MiniElement => {
    const [found] = all(
      root,
      (element) => element.tagName === "BUTTON" && element.textContent === text,
    );
    if (found === undefined) throw new Error(`no button ${text}`);
    return found;
  };

  /** Submit the look-up's form, as the Look up button and the Enter key do. */
  async function submit(page: MiniElement): Promise<void> {
    const form = section(page, "lookup-form");
    const event = {
      type: "submit",
      target: form,
      bubbles: true,
      cancelable: true,
      timeStamp: 0,
      defaultPrevented: false,
      preventDefault() {
        this.defaultPrevented = true;
      },
      stopPropagation() {},
      composedPath: () => [],
    };
    await React.act(async () => {
      for (const listener of page.listeners.submit ?? []) listener(event);
    });
    await settle();
  }

  async function lookUp(page: MiniElement, variant: string): Promise<void> {
    await React.act(async () =>
      input(page, named(page, "INPUT", "variant"), variant),
    );
    await submit(page);
  }

  describe("SpliceAI2's table", () => {
    test("draws a precomputed answer: its source in the title line, the gene and strand, and a number at each shade", async () => {
      const page = await mount(services(), fakeAddress(EXAMPLE));
      const spliceai2 = part(page, "data-part", "spliceai2");
      expect(part(spliceai2, "data-part", "source").textContent).toBe(
        "Illumina's precomputed scores, release 8.7",
      );
      expect(shown(part(spliceai2, "data-gene", "GENE1"))).toStartWith(
        "GENE1HGNC:99000001 / ENSG09999990001",
      );
      expect(part(spliceai2, "data-part", "strand").textContent).toBe(
        "Minus strand",
      );
      expect(rows(spliceai2)).toEqual([
        ["Acceptor loss", "0.50", "-2 bp"],
        ["Donor loss", "0.25", "-147 bp"],
        ["Acceptor gain", "< 0.05", ""],
        ["Donor gain", "0.10", "66 bp"],
      ]);
      const shades = all(spliceai2, (element) => element.tagName === "TD")
        .map((cell) => cell.getAttribute("data-shade"))
        .filter((shade) => shade !== null);
      expect(shades).toEqual(["3", "2", "0", "1"]);
    });

    test("draws an effect's second and third sites as lines under its strongest, in the same cells, and shades the cell by the strongest", async () => {
      const page = await mount(
        services({ spliceai2: SEVERAL_SITES }),
        fakeAddress(`${EXAMPLE}&ra=1`),
      );
      const spliceai2 = part(page, "data-part", "spliceai2");
      /** The lines of the weaker sites in each cell of an effect's row. */
      const weaker = (effect: string): string[][] =>
        all(
          part(spliceai2, "data-effect", effect),
          (element) =>
            element.tagName === "TD" &&
            element.getAttribute("data-cell") !== "variant",
        ).map((cell) =>
          all(
            cell,
            (element) => element.getAttribute("data-line") !== null,
          ).map(
            (line) => `${line.getAttribute("data-line")}: ${line.textContent}`,
          ),
        );
      expect(rows(spliceai2)).toEqual([
        [
          "Acceptor loss",
          "0.500.310.06",
          "-2 bp318 bp-90 bp",
          "0.710.440.20",
          "0.210.130.14",
        ],
        ["Donor loss", "0.250.25", "-147 bp-161 bp", "0.880.35", "0.630.10"],
        ["Acceptor gain", "< 0.05", "", "", ""],
        ["Donor gain", "0.10", "66 bp", "0.01", "0.11"],
      ]);
      expect(weaker("acceptorLoss")).toEqual([
        [],
        ["1: 0.31", "2: 0.06"],
        ["1: 318 bp", "2: -90 bp"],
        ["1: 0.44", "2: 0.20"],
        ["1: 0.13", "2: 0.14"],
      ]);
      expect(weaker("donorGain")).toEqual([[], [], [], [], []]);
      const shades = all(spliceai2, (element) => element.tagName === "TD")
        .map((cell) => cell.getAttribute("data-shade"))
        .filter((shade) => shade !== null);
      expect(shades).toEqual(["3", "2", "0", "1"]);
    });

    test("draws a second or third site of a computed answer only where its score shows as 0.01 or more", async () => {
      const page = await mount(
        services({ spliceai2: COMPUTED_SEVERAL_SITES }),
        fakeAddress("#variant=1-2000-AT-A"),
      );
      expect(rows(part(page, "data-part", "spliceai2"))).toEqual([
        ["Acceptor loss", "0.00computed", "14 bp"],
        ["Donor loss", "0.52computed0.01", "3 bp-212 bp"],
        ["Acceptor gain", "0.02computed", "-117 bp"],
        ["Donor gain", "0.09computed", "-41 bp"],
      ]);
    });

    test("prints its own cut-offs in one line under the table, with the SpliceAI1 cut-offs that Illumina equates them with", async () => {
      const page = await mount(services(), fakeAddress(EXAMPLE));
      const legend = part(
        part(page, "data-part", "spliceai2"),
        "data-part",
        "legend",
      );
      expect(shown(legend)).toBe(
        "Shaded from0.100.250.50Illumina equates these SpliceAI2 cut-offs with the SpliceAI1 cut-offs 0.20, 0.50, 0.80.",
      );
    });

    test("says on an effect below the cutoff that a score may be above 0", async () => {
      const page = await mount(services(), fakeAddress(EXAMPLE));
      const [below] = all(
        part(page, "data-part", "spliceai2"),
        (element) => element.getAttribute("data-form") === "belowCutoff",
      );
      expect(below.textContent).toContain("so a score may be above 0");
    });

    test("marks every number of a computed answer as computed, on each strand, and a low one stays a number", async () => {
      const page = await mount(
        services({ spliceai2: COMPUTED }),
        fakeAddress("#variant=1-2000-AT-A"),
      );
      const spliceai2 = part(page, "data-part", "spliceai2");
      expect(part(spliceai2, "data-part", "source").textContent).toBe(
        "Computed by Themis for this look-up, model release 8.7",
      );
      expect(
        all(spliceai2, (element) => element.tagName === "TBODY").map((body) =>
          body.getAttribute("data-strand"),
        ),
      ).toEqual(["+", "-"]);
      expect(rows(spliceai2).slice(0, 4)).toEqual([
        ["Acceptor loss", "0.00computed", "14 bp"],
        ["Donor loss", "0.52computed", "3 bp"],
        ["Acceptor gain", "0.02computed", "-117 bp"],
        ["Donor gain", "0.09computed", "-41 bp"],
      ]);
      expect(shown(spliceai2)).toContain("No gene at this position");
      expect(
        all(
          spliceai2,
          (element) => element.getAttribute("data-mark") === "computed",
        ),
      ).toHaveLength(8);
      // 0.09 is under SpliceAI2's first cut-off of 0.10, and 0.52 over its third.
      const shades = all(spliceai2, (element) => element.tagName === "TD")
        .map((cell) => cell.getAttribute("data-shade"))
        .filter((shade) => shade !== null);
      expect(shades.slice(0, 4)).toEqual(["0", "3", "0", "0"]);
    });

    test.each([
      [
        "a precomputed",
        PRECOMPUTED,
        ["A precomputed table", "9.9", "copies/prefix-1"],
      ],
      [
        "a computed",
        COMPUTED,
        [
          "A model service",
          "9.9",
          "sha256",
          "A transcript store",
          "store 1.2.3",
        ],
      ],
    ])(
      "prints nothing of %s answer's provenance, where the release has another number than in the answer's field",
      async (_, outcome, unprinted) => {
        const page = await mount(
          services({ spliceai2: outcome }),
          fakeAddress(EXAMPLE),
        );
        for (const text of unprinted) {
          expect(page.textContent).not.toContain(text);
        }
      },
    );

    test("shows the REF and ALT scores once they are chosen, like the tables under it", async () => {
      const page = await mount(services(), fakeAddress(`${EXAMPLE}&ra=1`));
      const spliceai2 = part(page, "data-part", "spliceai2");
      expect(heads(spliceai2)).toEqual([
        "Variant",
        "Strand and genes",
        "Δ type",
        "SpliceAI2 Δ score",
        "Position",
        "REF score",
        "ALT score",
      ]);
      expect(rows(spliceai2)).toEqual([
        ["Acceptor loss", "0.50", "-2 bp", "0.71", "0.21"],
        ["Donor loss", "0.25", "-147 bp", "0.88", "0.63"],
        ["Acceptor gain", "< 0.05", "", "", ""],
        ["Donor gain", "0.10", "66 bp", "0.01", "0.11"],
      ]);
    });

    test("shows the service's reason in the table's place for a variant it gives no score", async () => {
      const page = await mount(
        services({ spliceai2: NOT_SCORED }),
        fakeAddress("#variant=Y-20000-A-G"),
      );
      const spliceai2 = part(page, "data-part", "spliceai2");
      expect(
        all(spliceai2, (element) => element.tagName === "TABLE"),
      ).toHaveLength(0);
      const notice = part(spliceai2, "data-notice", "caution");
      expect(notice.textContent).toBe(
        "SpliceAI2 scores are not available at this positionY-20000-A-G lies in a region whose sequence is chrX's: X-20000",
      );
    });

    test.each([
      [
        "an unavailable SpliceAI2",
        Code.Unavailable,
        "The SpliceAI2 model is busy with other variants, or the SpliceAI2 service could not answer just now. Ask again in a moment.",
      ],
      [
        "a call that ended at its deadline",
        Code.DeadlineExceeded,
        "SpliceAI2 did not answer in time",
      ],
      [
        "any other failure",
        Code.Internal,
        "Themis could not get SpliceAI2 scores",
      ],
    ])(
      "says of %s what happened, and asks again when told to",
      async (_, code, text) => {
        const using = services({ spliceai2: new ConnectError("masked", code) });
        const page = await mount(using, fakeAddress(EXAMPLE));
        const spliceai2 = part(page, "data-part", "spliceai2");
        expect(part(spliceai2, "data-notice", "problem").textContent).toContain(
          text,
        );

        await React.act(async () =>
          click(page, button(spliceai2, "Ask again")),
        );
        await settle();

        expect(
          using.asked.filter((one) => one.startsWith("spliceai2")),
        ).toEqual(["spliceai2 8-140300616-T-G", "spliceai2 8-140300616-T-G"]);
      },
    );
  });

  describe("the page's scroll area", () => {
    test("holds every text that is for a screen reader alone, which would otherwise lie in the document and make it taller than the window", async () => {
      const page = await mount(services(), fakeAddress(EXAMPLE));
      const classes = (element: MiniElement): string[] =>
        (element.getAttribute("class") ?? "").split(" ");
      const [scrolled] = all(page, (element) => element.tagName === "MAIN");
      const POSITIONED = ["relative", "absolute", "fixed", "sticky"];
      /** Whether an ancestor of `element`, up to the scroll area, is positioned. */
      const held = (element: MiniElement): boolean => {
        for (
          let ancestor = element.parentElement;
          ancestor !== null;
          ancestor = ancestor.parentElement
        ) {
          if (classes(ancestor).some((name) => POSITIONED.includes(name)))
            return true;
          if (ancestor === scrolled) return false;
        }
        return false;
      };
      const forScreenReaders = all(scrolled, (element) =>
        classes(element).includes("sr-only"),
      );
      expect(forScreenReaders.length).toBeGreaterThan(0);
      expect(
        forScreenReaders
          .filter((element) => !held(element))
          .map((element) => element.textContent),
      ).toEqual([]);
    });
  });

  describe("the results area", () => {
    test("is one area with the tables in the order of the Broad Institute's page, SpliceAI2's first and the genome view last", async () => {
      const page = await mount(services(), fakeAddress(EXAMPLE));
      const results = section(page, "results");
      expect(
        all(results, (element) => element.tagName === "H2").map(
          (heading) => heading.textContent,
        ),
      ).toEqual([
        "SpliceAI2 scores",
        "SpliceAI1 scores",
        "Pangolin scores",
        "Predicted splicing consequences",
        "Other scores",
        "Visualizations",
      ]);
    });

    test("is not drawn before a variant is looked up", async () => {
      const page = await mount(services(), fakeAddress());
      expect(
        all(
          page,
          (element) => element.getAttribute("data-section") === "results",
        ),
      ).toHaveLength(0);
    });

    test("names each model in its table's title line and score column, with the options the Broad Institute's services were asked with", async () => {
      const page = await mount(
        services(),
        fakeAddress(`${EXAMPLE}&distance=50&mask=1`),
      );
      expect(
        part(part(page, "data-part", "spliceai"), "data-part", "source")
          .textContent,
      ).toBe(
        "Computed by the Broad Institute's service with the first SpliceAI model (max distance 50, masked)",
      );
      expect(
        part(part(page, "data-part", "pangolin"), "data-part", "source")
          .textContent,
      ).toBe(
        "Computed by the Broad Institute's service (max distance 50, masked)",
      );
      expect(
        ["spliceai2", "spliceai", "pangolin"].map(
          (name) => heads(part(page, "data-part", name))[3],
        ),
      ).toEqual(["SpliceAI2 Δ score", "SpliceAI1 Δ score", "Pangolin Δ score"]);
    });

    test("gives the three predictor tables the same columns", async () => {
      const page = await mount(services(), fakeAddress(EXAMPLE));
      const columns = (name: string): string[] =>
        heads(part(page, "data-part", name)).map((head) =>
          head.replace(/^(SpliceAI2|SpliceAI1|Pangolin) /, ""),
        );
      const broad = [
        "Variant",
        "TranscriptMANE Select transcriptnon-coding transcript",
        "Δ type",
        "Δ score",
        "Position",
      ];
      expect(columns("spliceai")).toEqual(broad);
      expect(columns("pangolin")).toEqual(broad);
      expect(columns("spliceai2")).toEqual([
        "Variant",
        "Strand and genes",
        "Δ type",
        "Δ score",
        "Position",
      ]);
    });

    test("prints SpliceAI1's and Pangolin's cut-offs in one line under each of their tables", async () => {
      const page = await mount(services(), fakeAddress(EXAMPLE));
      expect(
        ["spliceai", "pangolin"].map((name) =>
          shown(part(part(page, "data-part", name), "data-part", "legend")),
        ),
      ).toEqual([
        "Shaded from0.200.500.80A score that shows as 0.00 is grey.",
        "Shaded from0.200.500.80A score that shows as 0.00 is grey.",
      ]);
    });

    test("says in one line that this browser fetched every table but SpliceAI2's from public services, and names them", async () => {
      const page = await mount(services(), fakeAddress(EXAMPLE));
      const line = part(page, "data-part", "public-services").textContent;
      expect(line).toContain("The SpliceAI2 scores come from Themis");
      expect(line).toContain(
        "This browser fetched every other table, and the consequence under each transcript, from public services",
      );
      for (const party of [
        "the Broad Institute's SpliceAI-lookup services",
        "gnomAD",
        "myvariant.info",
        "GeneBe",
      ]) {
        expect(line).toContain(party);
      }
    });

    test.each([
      ["could not be reached", new TypeError("Failed to fetch")],
      [
        "answered in a form the page does not read",
        { status: 200, body: { message: "busy" } },
      ],
    ])(
      "says in that line that the transcripts show no consequence where GeneBe %s",
      async (_, genebe) => {
        const page = await mount(services({ genebe }), fakeAddress(EXAMPLE));
        expect(
          part(page, "data-part", "no-consequences").textContent,
        ).toContain(
          "This page did not get a readable answer from GeneBe, so the transcripts show no consequence.",
        );
      },
    );

    test("does not say so where GeneBe answers that it knows no such variant", async () => {
      const page = await mount(
        services({ genebe: { status: 200, body: { variants: [] } } }),
        fakeAddress(EXAMPLE),
      );
      expect(
        all(
          page,
          (element) => element.getAttribute("data-part") === "no-consequences",
        ),
      ).toHaveLength(0);
    });
  });

  describe("the Broad Institute's tables", () => {
    test("draw the MANE Select transcript's four SpliceAI1 effects and two Pangolin effects, as the recorded answers hold them", async () => {
      const page = await mount(services(), fakeAddress(EXAMPLE));
      expect(rows(part(page, "data-part", "spliceai"))).toEqual([
        ["Acceptor loss", "0.83", "-2 bp"],
        ["Donor loss", "0.62", "-147 bp"],
        ["Acceptor gain", "0.04", "-32 bp"],
        ["Donor gain", "0.00", ""],
      ]);
      expect(rows(part(page, "data-part", "pangolin"))).toEqual([
        ["Splice loss", "0.85", "-2 bp"],
        ["Splice gain", "0.29", "34 bp"],
      ]);
      const shades = all(part(page, "data-part", "spliceai"), (element) =>
        element.hasAttribute("data-shade"),
      ).map((cell) => cell.getAttribute("data-shade"));
      expect(shades).toEqual(["3", "2", "0", "0"]);
    });

    test("head a table's rows with the variant and links to other sites' pages on it, which open in a new tab", async () => {
      const page = await mount(services(), fakeAddress(EXAMPLE));
      const [variant] = all(
        part(page, "data-part", "spliceai"),
        (element) => element.getAttribute("data-cell") === "variant",
      );
      expect(shown(variant)).toBe(
        "chr8:140300616 T>GUCSC, gnomAD, GeneBe, AlphaGenome",
      );
      const links = all(variant, (element) => element.tagName === "A");
      expect(links.map((link) => link.getAttribute("href"))).toEqual([
        "https://genome.ucsc.edu/cgi-bin/hgTracks?db=hg38&position=chr8%3A140300616",
        "https://gnomad.broadinstitute.org/variant/8-140300616-T-G?dataset=gnomad_r4",
        "https://genebe.net/variant/hg38/8-140300616-T-G",
        "https://deepmind.google.com/science/alphagenome/atlas?q=chr8%3A140300616%3AT%3EG&m=variant&i=chr8%3A140300516-140300716&lItems=avi%2Csection%3ARNA_SEQ%2Csection%3ADNASE%2Csection%3ADNASE%3AREF_SCORES&md=SPLICE_SITE_USAGE",
      ]);
      expect(
        links.map((link) => [
          link.getAttribute("target"),
          link.getAttribute("rel"),
        ]),
      ).toEqual(Array(4).fill(["_blank", "noopener noreferrer"]));
    });

    test("describe a transcript as the Broad Institute's page does: ids, kind, strand, GeneBe's consequence, and the gene's pages elsewhere", async () => {
      const page = await mount(services(), fakeAddress(EXAMPLE));
      const [transcript] = all(
        part(page, "data-part", "spliceai"),
        (element) =>
          element.tagName === "TH" &&
          element.getAttribute("scope") === "rowgroup",
      );
      expect(shown(transcript)).toBe(
        "TRAPPC9ENSG00000167632.20 / ENST00000438773.4 / NM_001160372.4protein coding, MANE Select transcript, minus strandsplice acceptor variantOMIM, GTEx, gnomAD, ClinGen, Ensembl, Decipher, GeneCards",
      );
    });

    test("state the spelling a service scored the variant under where it is not the one asked", async () => {
      const spliceai = recorded("spliceai.json") as object;
      const page = await mount(
        services({
          spliceai: {
            status: 200,
            body: { ...spliceai, pos: 140300617, ref: "A", alt: "C" },
          },
        }),
        fakeAddress(EXAMPLE),
      );
      expect(
        shown(
          part(part(page, "data-part", "spliceai"), "data-part", "scored-as"),
        ),
      ).toBe("⇒ chr8:140300617 A>C");
    });

    test("draw the consequence the SAI-10k calculator predicts, in the wording of the Broad Institute's page", async () => {
      const page = await mount(services(), fakeAddress(EXAMPLE));
      const predicted = part(page, "data-part", "predicted-consequences");
      expect(heads(predicted)).toEqual(["Transcript", "Method", "Output"]);
      expect(shown(part(predicted, "data-part", "output"))).toBe(
        "Exon 11 skipping (146bp coding seq.) - frameshift protein sequence",
      );
    });

    test("say 'No prediction' where the calculator predicts no consequence", async () => {
      const spliceai = recorded("spliceai.json") as {
        sai10kPredictions: object;
      };
      const page = await mount(
        services({
          spliceai: {
            status: 200,
            body: {
              ...spliceai,
              sai10kPredictions: {
                ...spliceai.sai10kPredictions,
                aberrations: [],
              },
            },
          },
        }),
        fakeAddress(EXAMPLE),
      );
      expect(
        shown(
          part(
            part(page, "data-part", "predicted-consequences"),
            "data-part",
            "output",
          ),
        ),
      ).toBe("No prediction");
    });

    test("say that the calculator's part is in a form the page does not read, where it is, and not 'No prediction'", async () => {
      const spliceai = recorded("spliceai.json") as object;
      const page = await mount(
        services({
          spliceai: {
            status: 200,
            body: { ...spliceai, sai10kPredictions: { aberrations: "none" } },
          },
        }),
        fakeAddress(EXAMPLE),
      );
      const predicted = part(page, "data-part", "predicted-consequences");
      expect(part(predicted, "data-notice", "problem").textContent).toContain(
        "This page could not read the SAI-10k-calc predictions",
      );
      expect(predicted.textContent).not.toContain("No prediction");
      expect(rows(part(page, "data-part", "spliceai"))).toHaveLength(4);
    });

    test("give the service's account where it says the calculator failed", async () => {
      const spliceai = recorded("spliceai.json") as object;
      const page = await mount(
        services({
          spliceai: {
            status: 200,
            body: {
              ...spliceai,
              sai10kPredictions: null,
              sai10kPredictionsError: "the transcript has no exon table",
            },
          },
        }),
        fakeAddress(EXAMPLE),
      );
      expect(
        part(
          part(page, "data-part", "predicted-consequences"),
          "data-part",
          "detail",
        ).textContent,
      ).toBe("the transcript has no exon table");
    });

    test("list several predicted consequences, each with what follows from its reading frame", async () => {
      const spliceai = recorded("spliceai.json") as {
        sai10kPredictions: object;
      };
      const description = (
        label: string,
        status: string,
        clauses: {
          introduces_stop_codon?: boolean;
          extends_past_native_stop?: boolean;
        },
      ) => ({
        label,
        size_bp: 12,
        size_is_coding: true,
        consequence: null,
        status,
        introduces_stop_codon: false,
        extends_past_native_stop: false,
        ...clauses,
      });
      const page = await mount(
        services({
          spliceai: {
            status: 200,
            body: {
              ...spliceai,
              sai10kPredictions: {
                ...spliceai.sai10kPredictions,
                aberrations: [
                  {
                    description: description("Exon 11 skipping", "frameshift", {
                      introduces_stop_codon: true,
                    }),
                    frameshift: true,
                  },
                  {
                    description: description(
                      "Partial intron 10 retention",
                      "in-frame",
                      { introduces_stop_codon: true },
                    ),
                    frameshift: false,
                  },
                  {
                    description: description(
                      "Partial exon 23 deletion",
                      "stop codon lost",
                      { extends_past_native_stop: true },
                    ),
                    frameshift: false,
                  },
                ],
              },
            },
          },
        }),
        fakeAddress(EXAMPLE),
      );
      expect(
        all(
          part(page, "data-part", "predicted-consequences"),
          (element) => element.tagName === "LI",
        ).map(shown),
      ).toEqual([
        // A frameshift implies the stop codon, so the clause is left out.
        "Exon 11 skipping (12bp coding seq.) - frameshift",
        "Partial intron 10 retention (12bp coding seq.) - in-frame but introduces a stop codon",
        "Partial exon 23 deletion (12bp coding seq.) - stop codon lost and extends past the native stop",
      ]);
    });

    test("show every transcript once all transcripts are chosen, and ask nothing for it", async () => {
      const using = services();
      const page = await mount(using, fakeAddress(EXAMPLE));
      const spliceai = part(page, "data-part", "spliceai");
      const groups = (): number =>
        all(spliceai, (element) => element.tagName === "TBODY").length;
      expect(groups()).toBe(1);
      const before = using.asked.length;

      await React.act(async () =>
        click(page, button(page, "All 6 transcripts")),
      );

      expect(groups()).toBe(6);
      expect(using.asked).toHaveLength(before);
    });

    test("add the REF and ALT columns when they are chosen, keep the choice in the address, and ask nothing for it", async () => {
      const using = services();
      const address = fakeAddress(EXAMPLE);
      const page = await mount(using, address);
      const before = using.asked.length;

      await React.act(async () =>
        click(page, named(page, "INPUT", "show-ref-alt")),
      );
      await settle();

      expect(rows(part(page, "data-part", "pangolin"))).toEqual([
        ["Splice loss", "0.85", "-2 bp", "0.90", "0.05"],
        ["Splice gain", "0.29", "34 bp", "0.06", "0.35"],
      ]);
      expect(rows(part(page, "data-part", "spliceai2"))[0]).toEqual([
        "Acceptor loss",
        "0.50",
        "-2 bp",
        "0.71",
        "0.21",
      ]);
      expect(using.asked).toHaveLength(before);
      expect(address.writes).toEqual([
        [
          "replace",
          "#variant=chr8-140300616-T-G&hg=38&bc=basic&distance=500&mask=0&ra=1",
        ],
      ]);
    });

    test("show an error that arrives inside a 200 in the service's own words, and still draw the other service's table", async () => {
      const page = await mount(
        services({
          spliceai: {
            status: 200,
            body: {
              variant: "8-140300616-T-G",
              source: "spliceai",
              error:
                "The SpliceAI model did not return any scores for 8-140300616-T-G.",
            },
          },
        }),
        fakeAddress(EXAMPLE),
      );
      const spliceai = part(page, "data-part", "spliceai");
      expect(
        all(spliceai, (element) => element.tagName === "TABLE"),
      ).toHaveLength(0);
      expect(part(spliceai, "data-part", "detail").textContent).toBe(
        "The SpliceAI model did not return any scores for 8-140300616-T-G.",
      );
      expect(rows(part(page, "data-part", "pangolin"))).toHaveLength(2);
    });

    test("draw no part of an answer that does not have the expected form", async () => {
      const broken = recorded("spliceai.json") as { scores: object[] };
      const page = await mount(
        services({
          spliceai: {
            status: 200,
            body: {
              ...broken,
              scores: [{ ...broken.scores[0], DS_AL: "<b>0.9</b>" }],
            },
          },
        }),
        fakeAddress(EXAMPLE),
      );
      const spliceai = part(page, "data-part", "spliceai");
      expect(
        all(spliceai, (element) => element.tagName === "TABLE"),
      ).toHaveLength(0);
      expect(spliceai.textContent).toContain(
        "sent an answer that this page could not read",
      );
    });

    test("say of a table whose service scored no main transcript that all transcripts show what it scored", async () => {
      const pangolin = recorded("pangolin.json") as { scores: object[] };
      const page = await mount(
        services({
          pangolin: {
            status: 200,
            body: {
              ...pangolin,
              scores: [{ ...pangolin.scores[0], t_priority: "N" }],
            },
          },
        }),
        fakeAddress(EXAMPLE),
      );
      expect(
        part(
          part(page, "data-part", "pangolin"),
          "data-part",
          "no-main-transcript",
        ).textContent,
      ).toBe(
        "Pangolin did not score any transcript that the tables show by default. Choose all transcripts to see the 1 transcript that Pangolin scored.",
      );
    });

    test("draw no part of an answer about another chromosome than the one asked about", async () => {
      const spliceai = recorded("spliceai.json") as object;
      const page = await mount(
        services({
          spliceai: { status: 200, body: { ...spliceai, chrom: "9" } },
        }),
        fakeAddress(EXAMPLE),
      );
      const table = part(page, "data-part", "spliceai");
      expect(all(table, (element) => element.tagName === "TABLE")).toHaveLength(
        0,
      );
      expect(table.textContent).toContain("could not read");
    });
  });

  describe("the other scores", () => {
    test("are a table with a row for each method that has a score and its source, as the recorded answers hold them", async () => {
      const page = await mount(services(), fakeAddress(EXAMPLE));
      const other = part(page, "data-part", "other-scores");
      expect(heads(other)).toEqual(["Variant", "Method", "Score", "Source"]);
      expect(
        all(other, (element) => element.hasAttribute("data-method")).map(
          (row) => [
            ...all(row, (cell) => cell.tagName === "TH").map(shown),
            ...rows(row)[0],
          ],
        ),
      ).toEqual([
        [
          "AlphaGenome Variant Impact (AVI)",
          "30.48 (top 0.1% of all SNVs)",
          "Broad Institute score look-up",
        ],
        ["CADD", "27.3", "myvariant.info (dbNSFP)"],
      ]);
    });

    test("name the methods without a score in the table's closing row, in the words of the Broad Institute's page", async () => {
      const page = await mount(services(), fakeAddress(EXAMPLE));
      expect(
        shown(
          part(part(page, "data-part", "other-scores"), "data-row", "missing"),
        ),
      ).toBe(
        "AlphaMissense, PhyloP, PolyPhen (max), PrimateAI-3D, PromoterAI, REVEL, and SIFT (max) scores are not available for this variant",
      );
    });

    test("draw no ACMG points and no shade on a score but PromoterAI's", async () => {
      const page = await mount(
        services({
          scoreLookup: {
            status: 200,
            body: {
              scores: {
                alphamissense: { score: 0.9954 },
                promoterai: { score: -0.52 },
              },
              errors: [],
            },
          },
        }),
        fakeAddress(EXAMPLE),
      );
      const other = part(page, "data-part", "other-scores");
      expect(other.textContent).not.toContain("Points");
      expect(
        all(other, (element) => element.hasAttribute("data-method")).map(
          (row) => [
            row.getAttribute("data-method"),
            ...all(row, (cell) => cell.hasAttribute("data-shade")).map(
              (cell) =>
                `${shown(cell)} shade ${cell.getAttribute("data-shade")}`,
            ),
          ],
        ),
      ).toEqual([
        ["alphaMissense", "0.9954 shade 0"],
        ["cadd", "27.3 shade 0"],
        ["promoterAi", "-0.52 shade 2"],
      ]);
    });

    test("say in the table which source gave no answer and which scores would have come from it, and ask it again when told to", async () => {
      const using = services({ myvariant: new TypeError("Failed to fetch") });
      const page = await mount(using, fakeAddress(EXAMPLE));
      const other = part(page, "data-part", "other-scores");
      expect(shown(part(other, "data-row", "unanswered"))).toBe(
        "No scores from myvariant.info. This browser could not reach myvariant.info. AlphaMissense, CADD, REVEL, and SIFT (max) scores would have come from this source.Ask again",
      );
      expect(shown(part(other, "data-row", "missing"))).toBe(
        "PhyloP, PolyPhen (max), PrimateAI-3D, and PromoterAI scores are not available for this variant",
      );

      await React.act(async () => click(page, button(other, "Ask again")));
      await settle();

      expect(
        using.asked.filter((one) => one.startsWith("myvariant")),
      ).toHaveLength(2);
    });

    test("give a source's own account of why it has no scores", async () => {
      const page = await mount(
        services({
          scoreLookup: {
            status: 400,
            body: { error: "chrom has to be one of chr1 to chrY" },
          },
        }),
        fakeAddress(EXAMPLE),
      );
      const row = part(
        part(page, "data-part", "other-scores"),
        "data-row",
        "unanswered",
      );
      expect(part(row, "data-part", "detail").textContent).toBe(
        "The Broad Institute's score look-up service says: chrom has to be one of chr1 to chrY",
      );
    });

    test("say which table the score look-up could not query, and do not call its methods unavailable", async () => {
      const page = await mount(
        services({
          scoreLookup: {
            status: 200,
            body: {
              scores: {
                alphagenome_avi: { rawScore: 1.59, phredScore: 30.48 },
              },
              errors: [
                { table: "PrimateAI-3D and PromoterAI", message: "timed out" },
              ],
            },
          },
        }),
        fakeAddress(EXAMPLE),
      );
      const other = part(page, "data-part", "other-scores");
      expect(shown(part(other, "data-row", "failed-table"))).toBe(
        "The Broad Institute's look-up of its PrimateAI-3D and PromoterAI table failed: timed out PrimateAI-3D and PromoterAI scores would have come from this table.",
      );
      expect(shown(part(other, "data-row", "missing"))).toBe(
        "AlphaMissense, PhyloP, PolyPhen (max), REVEL, and SIFT (max) scores are not available for this variant",
      );
    });
  });

  describe("the tables", () => {
    test("fail apart: with every outside service unreachable, SpliceAI2's table stands", async () => {
      const unreachable = new TypeError("Failed to fetch");
      const page = await mount(
        services({
          spliceai: unreachable,
          pangolin: unreachable,
          scoreLookup: unreachable,
          gnomad: unreachable,
          myvariant: unreachable,
          genebe: unreachable,
        }),
        fakeAddress(EXAMPLE),
      );
      expect(rows(part(page, "data-part", "spliceai2"))).toHaveLength(4);
      expect(
        ["spliceai", "pangolin"].map(
          (name) =>
            part(part(page, "data-part", name), "data-notice", "problem")
              .textContent,
        ),
      ).toEqual([
        expect.stringContaining(
          "could not reach the Broad Institute's SpliceAI1 service",
        ),
        expect.stringContaining(
          "could not reach the Broad Institute's Pangolin service",
        ),
      ]);
      expect(
        all(
          part(page, "data-part", "other-scores"),
          (element) => element.getAttribute("data-row") === "unanswered",
        ).map((row) => row.getAttribute("data-source")),
      ).toEqual(["scoreLookup", "gnomad", "myvariant"]);
    });

    test("fail apart: with SpliceAI2 failing, the Broad Institute's tables stand", async () => {
      const page = await mount(
        services({ spliceai2: new ConnectError("masked", Code.Internal) }),
        fakeAddress(EXAMPLE),
      );
      expect(
        all(
          part(page, "data-part", "spliceai2"),
          (element) => element.tagName === "TABLE",
        ),
      ).toHaveLength(0);
      expect(rows(part(page, "data-part", "spliceai"))).toHaveLength(4);
      expect(rows(part(page, "data-part", "pangolin"))).toHaveLength(2);
    });

    test("stand without a consequence where GeneBe gives none", async () => {
      const page = await mount(
        services({ genebe: new TypeError("Failed to fetch") }),
        fakeAddress(EXAMPLE),
      );
      const spliceai = part(page, "data-part", "spliceai");
      expect(rows(spliceai)).toHaveLength(4);
      expect(
        all(
          spliceai,
          (element) => element.getAttribute("data-part") === "consequence",
        ),
      ).toHaveLength(0);
    });

    test("load apart: the Broad Institute's tables are drawn while SpliceAI2 is still computing", async () => {
      let answer: (outcome: OutcomeInit) => void = () => {};
      const page = await mount(
        services({
          spliceai2: new Promise<OutcomeInit>((resolve) => {
            answer = resolve;
          }),
        }),
        fakeAddress(EXAMPLE),
      );
      expect(
        part(part(page, "data-part", "spliceai2"), "data-notice", "wait")
          .textContent,
      ).toContain("Asking Themis for SpliceAI2 scores");
      expect(rows(part(page, "data-part", "spliceai"))).toHaveLength(4);

      answer(COMPUTED);
      await settle();

      expect(rows(part(page, "data-part", "spliceai2"))).toHaveLength(8);
    });

    test("load apart: the other scores that have arrived are drawn while a source is still asked", async () => {
      const page = await mount(
        services({ gnomad: new Promise(() => {}) }),
        fakeAddress(EXAMPLE),
      );
      const other = part(page, "data-part", "other-scores");
      expect(
        all(other, (element) => element.hasAttribute("data-method")).map(
          (row) => row.getAttribute("data-method"),
        ),
      ).toEqual(["alphaGenomeAvi"]);
      expect(shown(part(other, "data-row", "waiting"))).toBe(
        "Asking for CADD, PhyloP, PolyPhen (max), REVEL, and SIFT (max) scores…",
      );
    });
  });

  describe("what the page asks", () => {
    test("each service once for a submitted variant, GeneBe among them for what the variant does to each transcript", async () => {
      const using = services();
      const page = await mount(using, fakeAddress());
      expect(using.asked).toEqual([]);

      await lookUp(page, "chr8:140300616 T>G");

      expect([...using.asked].sort()).toEqual([
        "genebe ?variant=chr8-140300616-T-G&genome=hg38",
        "gnomad 8-140300616-T-G",
        "myvariant /v1/variant/chr8:g.140300616T>G?fields=dbnsfp&size=10&assembly=hg38",
        `pangolin ?hg=38&bc=basic&distance=500&mask=0&${VARIANT_QUERY}`,
        "scores ?hg=38&chrom=chr8&pos=140300616&ref=T&alt=G",
        `spliceai ?hg=38&bc=basic&distance=500&mask=0&${VARIANT_QUERY}`,
        "spliceai2 8-140300616-T-G",
      ]);
    });

    test("GeneBe once for a name, as typed, for the coordinates and the consequences alike, and then each service for the coordinates GeneBe gave", async () => {
      const using = services();
      const page = await mount(using, fakeAddress());

      await lookUp(page, "NM_001160372.4:c.1623-2A>C");

      expect(using.asked[0]).toBe(
        "genebe ?variant=NM_001160372.4%3Ac.1623-2A%3EC&genome=hg38",
      );
      expect(
        using.asked.filter((one) => one.startsWith("genebe")),
      ).toHaveLength(1);
      expect(using.asked).toContain("spliceai2 8-140300616-T-G");
      expect(part(page, "data-part", "resolution").textContent).toBe(
        "GeneBe translated the name to chr8:140300616 T>G.",
      );
      expect(
        part(part(page, "data-part", "spliceai"), "data-part", "consequence")
          .textContent,
      ).toStartWith("splice acceptor variant");
    });

    test("nothing of any service for a name GeneBe does not know", async () => {
      const using = services({
        genebe: { status: 200, body: { variants: [] } },
      });
      const page = await mount(using, fakeAddress());

      await lookUp(page, "NM_000000.0:c.1A>G");

      expect(using.asked).toEqual([
        "genebe ?variant=NM_000000.0%3Ac.1A%3EG&genome=hg38",
      ]);
      expect(part(page, "data-part", "resolution").textContent).toContain(
        "GeneBe found no variant for",
      );
    });

    test("nothing at all for a paragraph that is no variant, which is not sent to GeneBe", async () => {
      const using = services();
      const page = await mount(using, fakeAddress());

      await lookUp(page, `the proband has ${"x".repeat(200)}`);

      expect(using.asked).toEqual([]);
      expect(part(page, "data-part", "input-problem").textContent).toContain(
        "The page did not send it to GeneBe",
      );
    });

    test("SpliceAI1 and Pangolin again, and nothing else, when the look-up is submitted with other options of theirs", async () => {
      const using = services();
      const address = fakeAddress(EXAMPLE);
      const page = await mount(using, address);
      using.asked.length = 0;

      await React.act(async () => click(page, named(page, "INPUT", "mask")));
      await React.act(async () =>
        input(page, named(page, "INPUT", "distance"), "50"),
      );
      expect(using.asked).toEqual([]);
      await submit(page);

      expect([...using.asked].sort()).toEqual([
        `pangolin ?hg=38&bc=basic&distance=50&mask=1&${VARIANT_QUERY}`,
        `spliceai ?hg=38&bc=basic&distance=50&mask=1&${VARIANT_QUERY}`,
      ]);
      expect(address.writes).toEqual([
        [
          "push",
          "#variant=chr8-140300616-T-G&hg=38&bc=basic&distance=50&mask=1&ra=0",
        ],
      ]);
    });

    test("SpliceAI2 not again when other options are submitted after an answer that took a second ask", async () => {
      const outcomes: (OutcomeInit | Error)[] = [
        new ConnectError("masked", Code.DeadlineExceeded),
        PRECOMPUTED,
      ];
      const using = services();
      const inner = using.predictSpliceAi2;
      using.predictSpliceAi2 = async (variant, signal) => {
        await inner(variant, signal);
        const next = outcomes.shift();
        if (next === undefined) {
          throw new Error("SpliceAI2 was asked a third time");
        }
        if (next instanceof Error) throw next;
        return create(SpliceAi2OutcomeSchema, next);
      };
      const page = await mount(using, fakeAddress(EXAMPLE));
      await submit(page);
      expect(rows(part(page, "data-part", "spliceai2"))).toHaveLength(4);

      await React.act(async () => click(page, named(page, "INPUT", "mask")));
      await submit(page);

      expect(rows(part(page, "data-part", "spliceai2"))).toHaveLength(4);
      expect(
        using.asked.filter((one) => one.startsWith("spliceai2")),
      ).toHaveLength(2);
    });

    test("every service again when the look-up on screen is submitted again", async () => {
      const using = services();
      const page = await mount(using, fakeAddress(EXAMPLE));
      expect(using.asked).toHaveLength(7);

      await submit(page);

      expect(using.asked).toHaveLength(14);
    });

    test("every service again, once, when a name on screen is submitted again, and the new answers are the ones drawn", async () => {
      // The second answer of GeneBe and of SpliceAI2 each wait until the test lets them go, GeneBe's
      // first: a second ask of SpliceAI2 that began before GeneBe had answered would be dropped,
      // and the first answer would stay.
      let release: () => void = () => {};
      const held = new Promise<void>((resolve) => {
        release = resolve;
      });
      let releaseSpliceai2: () => void = () => {};
      const heldSpliceai2 = new Promise<void>((resolve) => {
        releaseSpliceai2 = resolve;
      });
      const outcomes: OutcomeInit[] = [PRECOMPUTED, COMPUTED];
      const using = services();
      const inner = using.predictSpliceAi2;
      using.predictSpliceAi2 = async (variant, signal) => {
        await inner(variant, signal);
        const next = outcomes.shift();
        if (next === undefined) {
          throw new Error("SpliceAI2 was asked a third time");
        }
        if (next === COMPUTED) await heldSpliceai2;
        return create(SpliceAi2OutcomeSchema, next);
      };
      const fetchJson = using.fetchJson;
      let translations = 0;
      using.fetchJson = async (url, signal, post) => {
        const answer = await fetchJson(url, signal, post);
        if (url.startsWith(ENDPOINTS.genebe) && ++translations === 2) {
          await held;
        }
        return answer;
      };
      const page = await mount(using, fakeAddress());
      await lookUp(page, "NM_001160372.4:c.1623-2A>C");
      expect(rows(part(page, "data-part", "spliceai2"))).toHaveLength(4);

      await submit(page);

      // While GeneBe is asked again, no answer of the first translation stays on screen.
      expect(
        all(
          page,
          (element) => element.getAttribute("data-section") === "results",
        ),
      ).toHaveLength(0);

      release();
      await settle();
      releaseSpliceai2();
      await settle();

      expect(rows(part(page, "data-part", "spliceai2"))).toHaveLength(8);
      const times = (service: string): number =>
        using.asked.filter((one) => one.startsWith(`${service} `)).length;
      expect(
        [
          "genebe",
          "spliceai2",
          "spliceai",
          "pangolin",
          "scores",
          "gnomad",
          "myvariant",
        ].map((service) => [service, times(service)]),
      ).toEqual([
        ["genebe", 2],
        ["spliceai2", 2],
        ["spliceai", 2],
        ["pangolin", 2],
        ["scores", 2],
        ["gnomad", 2],
        ["myvariant", 2],
      ]);
    });

    test("no results of an earlier translation stay on screen when GeneBe cannot be reached for the name a second time", async () => {
      const using = services();
      const fetchJson = using.fetchJson;
      let translations = 0;
      using.fetchJson = async (url, signal, post) => {
        const answer = await fetchJson(url, signal, post);
        if (url.startsWith(ENDPOINTS.genebe) && ++translations === 2) {
          throw new TypeError("Failed to fetch");
        }
        return answer;
      };
      const page = await mount(using, fakeAddress());
      await lookUp(page, "NM_001160372.4:c.1623-2A>C");
      expect(rows(part(page, "data-part", "spliceai2"))).toHaveLength(4);

      await submit(page);

      expect(part(page, "data-part", "resolution").textContent).toContain(
        "could not reach GeneBe",
      );
      expect(
        all(
          page,
          (element) => element.getAttribute("data-section") === "results",
        ),
      ).toHaveLength(0);
    });

    test("nothing for a max distance that is none, and says what one is", async () => {
      const using = services();
      const page = await mount(using, fakeAddress());
      await React.act(async () =>
        input(page, named(page, "INPUT", "distance"), "far"),
      );

      await lookUp(page, "chr8-140300616-T-G");

      expect(using.asked).toEqual([]);
      expect(part(page, "data-part", "input-problem").textContent).toBe(
        "Max distance has to be a whole number from 1 to 10,000.",
      );
    });
  });

  describe("the look-up and the address", () => {
    test("a link's look-up is taken on load: the form is filled in and the services are asked with its options", async () => {
      const using = services();
      const page = await mount(
        using,
        fakeAddress(
          "#variant=chr8-140300616-T-G&hg=38&distance=50&mask=1&ra=1",
        ),
      );
      expect(named(page, "INPUT", "variant").value).toBe("chr8-140300616-T-G");
      expect(named(page, "INPUT", "distance").value).toBe("50");
      expect(using.asked).toContain(
        `spliceai ?hg=38&bc=basic&distance=50&mask=1&${VARIANT_QUERY}`,
      );
      // The link asks for the REF and ALT columns.
      expect(rows(part(page, "data-part", "pangolin"))[0]).toHaveLength(5);
    });

    test("a submitted look-up is written into the address in the form of the Broad Institute's page", async () => {
      const address = fakeAddress();
      const page = await mount(services({ spliceai2: COMPUTED }), address);

      await lookUp(page, "1-2000-AT-A");

      expect(address.writes).toEqual([
        [
          "push",
          "#variant=1-2000-AT-A&hg=38&bc=basic&distance=500&mask=0&ra=0",
        ],
      ]);
      expect(part(page, "data-part", "resolution").textContent).toBe(
        "The page read the input as chr1:2000 AT>A.",
      );
    });

    test("going back to an earlier look-up shows it again without asking any service again", async () => {
      const using = services();
      const address = fakeAddress(EXAMPLE);
      const page = await mount(using, address);
      await lookUp(page, "NM_001160372.4:c.1623-2A>C");
      const asked = using.asked.length;

      await React.act(async () => address.go(EXAMPLE));
      await settle();

      expect(named(page, "INPUT", "variant").value).toBe("chr8-140300616-T-G");
      expect(part(page, "data-part", "resolution").textContent).toBe(
        "The page read the input as chr8:140300616 T>G.",
      );
      expect(using.asked).toHaveLength(asked);
    });

    test("an address with no look-up shows none and asks nothing", async () => {
      const using = services();
      const address = fakeAddress(EXAMPLE);
      const page = await mount(using, address);
      using.asked.length = 0;

      await React.act(async () => address.go(""));
      await settle();

      expect(all(page, (element) => element.tagName === "TABLE")).toHaveLength(
        0,
      );
      expect(using.asked).toEqual([]);
    });

    test("a link for another genome build is not looked up, and the page says why", async () => {
      const using = services();
      const page = await mount(
        using,
        fakeAddress("#variant=chr8-141310715-T-G&hg=37"),
      );
      expect(using.asked).toEqual([]);
      expect(section(page, "lookup-form").textContent).toContain(
        "This page reads all coordinates as GRCh38, where the same numbers are a different position, so the page did not look up the variant",
      );
    });

    test("the examples are links to a fragment of the page's own document", async () => {
      const page = await mount(services(), fakeAddress());
      const links = all(
        part(page, "data-part", "examples"),
        (element) => element.tagName === "A",
      );
      expect(links.map((link) => link.getAttribute("href"))).toEqual([
        "#variant=chr8-140300616-T-G&hg=38&bc=basic&distance=500&mask=0&ra=0",
      ]);
    });
  });

  describe("a position with no alleles", () => {
    const POSITION = "#variant=chr8:140300616";
    const POSITION_QUERY = "hg=38&bc=basic&distance=500&variant=8-140300616";

    test("is asked of SpliceAI1 and Pangolin alone, with no masking", async () => {
      const using = services();
      const page = await mount(using, fakeAddress());

      await lookUp(page, "chr8:140300616");

      expect([...using.asked].sort()).toEqual([
        `pangolin ?${POSITION_QUERY}`,
        `spliceai ?${POSITION_QUERY}`,
      ]);
      expect(part(page, "data-part", "resolution").textContent).toBe(
        "The page read the input as the position chr8:140300616 without alleles, so SpliceAI1 and Pangolin score the reference sequence around this position.",
      );
    });

    test("draws each model's strongest sites with the reference sequence, as the recorded answers hold them", async () => {
      const page = await mount(services(), fakeAddress(POSITION));
      const spliceai = part(page, "data-part", "spliceai");
      expect(heads(spliceai)).toEqual([
        "Position",
        "TranscriptMANE Select transcriptnon-coding transcript",
        "Site type",
        "SpliceAI1 REF score",
        "Position",
      ]);
      expect(rows(spliceai)).toEqual([
        ["Acceptor", "0.83", "-2 bp"],
        ["Donor", "0.92", "-147 bp"],
      ]);
      expect(rows(part(page, "data-part", "pangolin"))).toEqual([
        ["Splice site", "0.92", "-147 bp"],
      ]);
      expect(
        all(spliceai, (element) => element.hasAttribute("data-shade")).map(
          (cell) => cell.getAttribute("data-shade"),
        ),
      ).toEqual(["3", "3"]);
      expect(part(spliceai, "data-part", "source").textContent).toBe(
        "Computed by the Broad Institute's service with the first SpliceAI model (max distance 500, reference sequence only)",
      );
    });

    test("heads a table's rows with the position and the one link that needs no allele", async () => {
      const page = await mount(services(), fakeAddress(POSITION));
      const [cell] = all(
        part(page, "data-part", "pangolin"),
        (element) => element.getAttribute("data-cell") === "variant",
      );
      expect(shown(cell)).toBe("chr8:140300616UCSC");
      expect(
        all(cell, (element) => element.tagName === "A").map((link) =>
          link.getAttribute("href"),
        ),
      ).toEqual([
        "https://genome.ucsc.edu/cgi-bin/hgTracks?db=hg38&position=chr8%3A140300616",
      ]);
    });

    test("has no SpliceAI2 score, no predicted consequence and no other score, and says so in the results", async () => {
      const page = await mount(services(), fakeAddress(POSITION));
      const results = section(page, "results");
      expect(
        all(results, (element) => element.tagName === "H2").map(
          (heading) => heading.textContent,
        ),
      ).toEqual([
        "SpliceAI2 scores",
        "SpliceAI1 scores",
        "Pangolin scores",
        "Visualizations",
      ]);
      const spliceai2 = part(page, "data-part", "spliceai2");
      expect(
        all(spliceai2, (element) => element.tagName === "TABLE"),
      ).toHaveLength(0);
      expect(part(spliceai2, "data-part", "no-score").textContent).toBe(
        "SpliceAI2 scores the change that a variant causes. A position without alleles has no change to score, so the page did not ask Themis.",
      );
      expect(part(page, "data-part", "public-services").textContent).toBe(
        "This browser fetched the two tables from the Broad Institute's public SpliceAI-lookup services. A position without alleles has no predicted consequences and no other scores, so the page did not ask any other service.",
      );
    });

    test("shows every transcript once all transcripts are chosen", async () => {
      const page = await mount(services(), fakeAddress(POSITION));
      const groups = (): number =>
        all(
          part(page, "data-part", "spliceai"),
          (element) => element.tagName === "TBODY",
        ).length;
      expect(groups()).toBe(1);

      await React.act(async () =>
        click(page, button(page, "All 6 transcripts")),
      );

      expect(groups()).toBe(6);
    });

    test("leaves one model's table standing where the other's service fails", async () => {
      const page = await mount(
        services({ spliceai: new TypeError("Failed to fetch") }),
        fakeAddress(POSITION),
      );
      expect(
        part(part(page, "data-part", "spliceai"), "data-notice", "problem")
          .textContent,
      ).toContain("could not reach the Broad Institute's SpliceAI1 service");
      expect(rows(part(page, "data-part", "pangolin"))).toHaveLength(1);
    });

    test("draws no part of a variant's answer that a service gives for it", async () => {
      const page = await mount(
        services({
          pangolin: { status: 200, body: recorded("pangolin.json") },
        }),
        fakeAddress(POSITION),
      );
      const pangolin = part(page, "data-part", "pangolin");
      expect(
        all(pangolin, (element) => element.tagName === "TABLE"),
      ).toHaveLength(0);
      expect(pangolin.textContent).toContain("could not read");
    });

    test("leaves the two options of a variant's change on while the box holds a position, as every variant does while it is typed", async () => {
      const page = await mount(services(), fakeAddress());

      await React.act(async () =>
        input(page, named(page, "INPUT", "variant"), "chr8:140300616"),
      );

      expect(
        ["mask", "show-ref-alt"].map(
          (name) => named(page, "INPUT", name).disabled,
        ),
      ).toEqual([false, false]);
    });

    test("says in a table's place that the model did not score the position on any transcript", async () => {
      const pangolin = recorded("pangolin-position.json") as object;
      const page = await mount(
        services({
          pangolin: { status: 200, body: { ...pangolin, scores: [] } },
        }),
        fakeAddress(POSITION),
      );
      expect(
        part(part(page, "data-part", "pangolin"), "data-notice", "caution")
          .textContent,
      ).toBe("Pangolin did not score the position on any transcript.");
    });

    test("is drawn in the genome view as the position's mark and SpliceAI1's reference panel", async () => {
      globalThis.fetch = (async () =>
        new Response("A", { status: 206 })) as unknown as typeof fetch;
      const igv = fakeIgv();
      const page = await mount(services(), fakeAddress(POSITION), igv);
      const view = section(page, "genome-view");
      expect(
        [
          "igv-spliceai2-ref-alt",
          "igv-spliceai2",
          "igv-spliceai-delta-scores",
          "igv-pangolin-delta-scores",
        ].map((name) => named(view, "INPUT", name).disabled),
      ).toEqual([true, true, true, true]);

      await React.act(async () =>
        click(page, button(page, "Show the genome view")),
      );
      await settle();

      expect(igv.created[0].tracks?.map((track) => track.name)).toEqual([
        "Ref. position",
        "SpliceAI1 REF",
      ]);
      expect(igv.created[0].locus).toBe("chr8:140300419-140300977");
      expect(part(view, "data-legend", "spliceai-ref").textContent).toContain(
        "SpliceAI1 scored transcript ENST00000438773.4 (minus strand)",
      );
    });
  });

  describe("the genome view", () => {
    /** The page of the example variant with the genome view shown, after the boxes named in
     *  `flipped` were clicked. */
    async function shownView(
      using: LookupServices,
      flipped: string[] = [],
    ): Promise<{ view: MiniElement; igv: ReturnType<typeof fakeIgv> }> {
      globalThis.fetch = (async () =>
        new Response("A", { status: 206 })) as unknown as typeof fetch;
      const igv = fakeIgv();
      const page = await mount(using, fakeAddress(EXAMPLE), igv);
      for (const name of flipped) {
        await React.act(async () => click(page, named(page, "INPUT", name)));
      }
      await React.act(async () =>
        click(page, button(page, "Show the genome view")),
      );
      await settle();
      return { view: section(page, "genome-view"), igv };
    }

    const legends = (view: MiniElement): (string | null)[] =>
      all(view, (element) => element.hasAttribute("data-legend")).map(
        (element) => element.getAttribute("data-legend"),
      );

    /** A precomputed answer with one site beyond the max distance of 500 and one within it. */
    const FAR_SITE: OutcomeInit = {
      outcome: {
        case: "scores",
        value: {
          answer: {
            case: "precomputed",
            value: {
              scoreCutoff: 0.05,
              strands: [
                {
                  strand: -1,
                  acceptorLoss: scored(0.5, -2, 0.71, 0.21),
                  donorLoss: BELOW,
                  acceptorGain: BELOW,
                  donorGain: scored(0.1, 20_000, 0.01, 0.11),
                },
              ],
            },
          },
          spliceai2Release: "8.7",
        },
      },
    };

    /** A precomputed answer with every effect below the cutoff, so no site has a position. */
    const NO_SITE: OutcomeInit = {
      outcome: {
        case: "scores",
        value: {
          answer: {
            case: "precomputed",
            value: {
              scoreCutoff: 0.05,
              strands: [
                {
                  strand: -1,
                  acceptorLoss: BELOW,
                  donorLoss: BELOW,
                  acceptorGain: BELOW,
                  donorGain: BELOW,
                },
              ],
            },
          },
          spliceai2Release: "8.7",
        },
      },
    };

    test("is not created until it is asked for, and then has a panel for each model and SpliceAI2's first", async () => {
      globalThis.fetch = (async () =>
        new Response("A", { status: 206 })) as unknown as typeof fetch;
      const igv = fakeIgv();
      const page = await mount(services(), fakeAddress(EXAMPLE), igv);
      expect(igv.created).toEqual([]);

      await React.act(async () =>
        click(page, button(page, "Show the genome view")),
      );
      await settle();

      expect(igv.created).toHaveLength(1);
      expect(igv.created[0].tracks?.map((track) => track.name)).toEqual([
        "Variant",
        "SpliceAI2 REF/ALT, strongest sites, minus strand",
        "SpliceAI2 Δ, strongest sites, minus strand",
        "SpliceAI1 REF/ALT",
        "SpliceAI1 Δ",
        "Pangolin Δ",
      ]);
      expect(igv.created[0].locus).toBe("chr8:140300419-140300977");
    });

    test("is created without SpliceAI2's REF/ALT panel where that panel's box is unticked", async () => {
      globalThis.fetch = (async () =>
        new Response("A", { status: 206 })) as unknown as typeof fetch;
      const igv = fakeIgv();
      const page = await mount(services(), fakeAddress(EXAMPLE), igv);

      await React.act(async () =>
        click(page, named(page, "INPUT", "igv-spliceai2-ref-alt")),
      );
      await React.act(async () =>
        click(page, button(page, "Show the genome view")),
      );
      await settle();

      expect(igv.created[0].tracks?.map((track) => track.name)).toEqual([
        "Variant",
        "SpliceAI2 Δ, strongest sites, minus strand",
        "SpliceAI1 REF/ALT",
        "SpliceAI1 Δ",
        "Pangolin Δ",
      ]);
    });

    test("says beside the view that SpliceAI2's REF/ALT panel shows each site's two scores, an acceptor's or a donor's", async () => {
      const { view } = await shownView(services());
      expect(
        part(view, "data-legend", "spliceai2-ref-alt").textContent,
      ).toContain(
        "This panel shows each site's score with either allele. A site of an acceptor effect is marked A and shows the acceptor scores. A site of a donor effect is marked D and shows the donor scores. A dark blue letter is drawn at the height of the score with the reference allele",
      );
    });

    test("says nothing of SpliceAI2's REF/ALT panel where that panel's box is unticked", async () => {
      const { view } = await shownView(services(), ["igv-spliceai2-ref-alt"]);
      expect(legends(view)).toEqual([
        "spliceai2-sites",
        "spliceai2",
        "spliceai-ref-alt",
        "spliceai-delta",
        "pangolin-delta",
      ]);
    });

    test("says of SpliceAI1's REF/ALT panel which positions it marks, what its letters and its number mean, and which transcript it is of", async () => {
      const { view } = await shownView(services());
      expect(part(view, "data-legend", "spliceai-ref-alt").textContent).toBe(
        "The letters A (acceptor) and D (donor) mark each position that SpliceAI1 scores at 0.01 or more with either allele. A dark blue letter is drawn at the height of the score with the reference allele, and a cyan letter is drawn at the height of the score with the alternate allele. Where the two scores are the same, the dark blue letter covers the cyan letter. Where the alternate score is lower than the reference score, an A is upside down and the round side of a D points down. Otherwise an A is upright and the round side of a D points up. The dark blue number is the reference score. SpliceAI1 scored transcript ENST00000438773.4 (minus strand) within 500 bases of the variant.",
      );
    });

    test.each(["spliceai2-ref-alt", "spliceai-ref-alt"])(
      "says of the panel %s how each letter is turned by a fall and by a rise of its score",
      async (legend) => {
        const { view } = await shownView(services());
        expect(part(view, "data-legend", legend).textContent).toContain(
          "Where the alternate score is lower than the reference score, an A is upside down and the round side of a D points down. Otherwise an A is upright and the round side of a D points up.",
        );
      },
    );

    test.each([
      ["both of SpliceAI2's panels are shown", []],
      ["SpliceAI2's Δ panel is unticked", ["igv-spliceai2"]],
      ["SpliceAI2's REF/ALT panel is unticked", ["igv-spliceai2-ref-alt"]],
    ])(
      "lists once the SpliceAI2 sites outside the opening view where %s",
      async (_, flipped) => {
        const { view } = await shownView(
          services({ spliceai2: FAR_SITE }),
          flipped,
        );
        expect(
          all(
            view,
            (element) => element.getAttribute("data-part") === "outside",
          ).map((element) => element.textContent),
        ).toEqual([
          "These sites are outside the opening view: Donor gain 0.10 at chr8:140,320,616 (20000 bp, minus strand).",
        ]);
      },
    );

    test("says nothing of SpliceAI2's sites where both of its panels are unticked", async () => {
      const { view } = await shownView(services({ spliceai2: FAR_SITE }), [
        "igv-spliceai2-ref-alt",
        "igv-spliceai2",
      ]);
      expect(legends(view)).toEqual([
        "spliceai-ref-alt",
        "spliceai-delta",
        "pangolin-delta",
      ]);
    });

    test("says which sites SpliceAI2's panels draw where the Δ panel is unticked", async () => {
      const { view } = await shownView(services(), ["igv-spliceai2"]);
      const legend = part(view, "data-legend", "spliceai2-sites").textContent;
      expect(legend).toContain(
        "A SpliceAI2 panel shows up to three sites per effect on a strand, the strongest ones, so a panel has at most twelve sites.",
      );
      expect(legend).toContain(
        "A site below the cut-off of the precomputed scores has no position, so the site has no marker. A panel does not draw a site whose change shows as 0.00.",
      );
    });

    test("says that the sites of each strand are in panels of their own where SpliceAI2 answers for two strands", async () => {
      const { view } = await shownView(services({ spliceai2: COMPUTED }));
      expect(
        part(view, "data-legend", "spliceai2-sites").textContent,
      ).toContain(
        "so a panel has at most twelve sites, and the sites of each strand are in panels of their own.",
      );
    });

    test("says beside the view that SpliceAI2's REF/ALT panel is not drawn where the answer has no site to draw", async () => {
      const { view, igv } = await shownView(services({ spliceai2: NO_SITE }));
      expect(igv.created[0].tracks?.map((track) => track.name)).toEqual([
        "Variant",
        "No SpliceAI2 site to draw, minus strand",
        "SpliceAI1 REF/ALT",
        "SpliceAI1 Δ",
        "Pangolin Δ",
      ]);
      expect(part(view, "data-legend", "spliceai2-ref-alt").textContent).toBe(
        "SpliceAI2's answer has no site to draw, so the view does not draw this panel.",
      );
    });

    test("says of SpliceAI2's Δ panel that it is a strip where the answer has no site to draw, and nothing of bars", async () => {
      const { view } = await shownView(services({ spliceai2: NO_SITE }));
      expect(part(view, "data-legend", "spliceai2").textContent).toBe(
        "SpliceAI2's answer has no site to draw, so this panel is a short strip without bars.",
      );
    });

    test("says of no SpliceAI2 panel which sites it draws where none is in the view: the Δ panel unticked and no site for the REF/ALT panel", async () => {
      const { view, igv } = await shownView(services({ spliceai2: NO_SITE }), [
        "igv-spliceai2",
      ]);
      expect(igv.created[0].tracks?.map((track) => track.name)).toEqual([
        "Variant",
        "SpliceAI1 REF/ALT",
        "SpliceAI1 Δ",
        "Pangolin Δ",
      ]);
      expect(legends(view)).toEqual([
        "spliceai2-ref-alt",
        "spliceai-ref-alt",
        "spliceai-delta",
        "pangolin-delta",
      ]);
      expect(part(view, "data-legend", "spliceai2-ref-alt").textContent).toBe(
        "SpliceAI2's answer has no site to draw, so the view does not draw this panel.",
      );
    });

    test("says nothing of a cut-off for a computed answer, which has none", async () => {
      const { view } = await shownView(services({ spliceai2: COMPUTED }));
      expect(part(view, "data-legend", "spliceai2-sites").textContent).toBe(
        "A SpliceAI2 panel shows up to three sites per effect on a strand, the strongest ones, so a panel has at most twelve sites, and the sites of each strand are in panels of their own. SpliceAI2's answer has no scores for the other positions, so a panel is not a profile along the sequence. A panel does not draw a site whose change shows as 0.00.",
      );
    });

    test("says beside the view that a SpliceAI2 panel shows up to three sites per effect and no profile", async () => {
      const { view } = await shownView(services());
      const legend = part(view, "data-legend", "spliceai2-sites");
      expect(legend.textContent).toContain(
        "A SpliceAI2 panel shows up to three sites per effect on a strand, the strongest ones, so a panel has at most twelve sites.",
      );
      expect(legend.textContent).toContain(
        "so a panel is not a profile along the sequence",
      );
    });

    test("offers no track of the Broad Institute's bucket where the page has no address for one", async () => {
      const page = await mount(services(), fakeAddress(EXAMPLE));
      const view = section(page, "genome-view");
      expect(named(view, "INPUT", "igv-mane-genes").disabled).toBe(true);
      expect(named(view, "INPUT", "igv-gtex-muscle").disabled).toBe(true);
      expect(part(view, "data-part", "track-source").textContent).toContain(
        "This offline deployment cannot reach the bucket",
      );
    });
  });
});
