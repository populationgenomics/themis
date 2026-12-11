import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  test,
} from "bun:test";
import {
  click,
  findAll,
  install,
  MiniElement,
} from "@/components/minidom.test-support";
import type {
  Igv,
  PointedLabel,
  ReadsBrowser,
  ReadsBrowserOptions,
} from "./igv";
import { ReadsView } from "./reads-view";
import type { ReadsTrack } from "./tracks";

// The open reads view over an igv.js that records what it is asked: which tracks the view hands
// it and under which names, what the view says of a track it leaves out, what it shows while the
// pointer is over a track's label, and that every browser igv.js draws is removed again. What
// igv.js itself draws is looked at in a browser.

const CHILD = {
  sampleId: "s-child",
  label: "TST-7-01 (affected female)",
  shortLabel: "TST-7-01",
};
const MOTHER = {
  sampleId: "s-mother",
  label: "TST-7-02 (unaffected female)",
  shortLabel: "TST-7-02",
};
const LOCUS = { chrom: "chr5", start: 49999950, end: 50000050 };

/** An igv.js that draws nothing. `created` lists what each browser was created with, `removed`
 *  the browsers removed, and `calls` what the view asked of a browser. A browser's creation ends
 *  when `drawn` does. `point` tells the view of the last browser created what igv.js tells it of
 *  the pointer: the label of a track it is over, or null once it left the label. */
function fakeIgv(drawn: Promise<void> = Promise.resolve()): {
  load: () => Promise<Igv>;
  created: { options: ReadsBrowserOptions; browser: ReadsBrowser }[];
  removed: ReadsBrowser[];
  calls: string[];
  point: (label: PointedLabel | null) => void;
} {
  const created: { options: ReadsBrowserOptions; browser: ReadsBrowser }[] = [];
  const removed: ReadsBrowser[] = [];
  const calls: string[] = [];
  let pointed: ((label: PointedLabel | null) => void) | null = null;
  const igv: Igv = {
    async createBrowser(_host, options, onLabel) {
      await drawn;
      const browser: ReadsBrowser = {
        on() {},
        zoomIn: () => calls.push("zoomIn"),
        zoomOut: () => calls.push("zoomOut"),
        search: (locus) => calls.push(`search ${locus}`),
      };
      created.push({ options, browser });
      pointed = onLabel;
      return browser;
    },
    removeBrowser(browser) {
      removed.push(browser);
    },
  };
  return {
    load: async () => igv,
    created,
    removed,
    calls,
    point(label) {
      if (pointed === null) throw new Error("igv.js drew no browser");
      pointed(label);
    },
  };
}

const trackNames = (options: ReadsBrowserOptions): (string | undefined)[] =>
  (options.tracks ?? []).map((track) => track.name);

describe("the open reads view", () => {
  let dom: ReturnType<typeof install>;
  let React: typeof import("react");
  let createRoot: typeof import("react-dom/client").createRoot;
  const unmounts: (() => void)[] = [];
  const realFetch = globalThis.fetch;

  beforeAll(async () => {
    dom = install();
    React = await import("react");
    ({ createRoot } = await import("react-dom/client"));
  });

  afterEach(() => {
    while (unmounts.length > 0) unmounts.pop()?.();
    globalThis.fetch = realFetch;
  });

  afterAll(() => {
    dom.uninstall();
  });

  async function settle(): Promise<void> {
    for (let turn = 0; turn < 4; turn++) {
      await React.act(
        async () => new Promise<void>((done) => setTimeout(done, 0)),
      );
    }
  }

  /** Wait, for two seconds at most, until `listed` lists nothing: a hover text goes a moment
   *  after the pointer left its target. */
  async function gone(listed: () => unknown[]): Promise<void> {
    const deadline = Date.now() + 2000;
    while (listed().length > 0 && Date.now() < deadline) {
      await React.act(
        async () => new Promise<void>((done) => setTimeout(done, 20)),
      );
    }
  }

  /** Answer every read of a file as `answer` says for its path, a status or a whole response. */
  function answering(answer: (path: string) => number | Response): void {
    globalThis.fetch = (async (input: string | URL | Request) => {
      const answered = answer(String(input));
      return typeof answered === "number"
        ? new Response(null, { status: answered })
        : answered;
    }) as typeof fetch;
  }

  /** The view of the reads of `tracks`, the child's and the mother's unless a test names its own,
   *  at `LOCUS` in Analysis `an_42`, over `igv`, and how to take it off the page. */
  async function mount(
    igv: ReturnType<typeof fakeIgv>,
    tracks: readonly ReadsTrack[] = [CHILD, MOTHER],
  ): Promise<{ page: MiniElement; unmount: () => Promise<void> }> {
    const page = dom.document.createElement("div");
    dom.document.body.appendChild(page);
    const root = createRoot(page as unknown as Element);
    unmounts.push(() => {
      React.act(() => root.unmount());
      dom.document.body.removeChild(page);
    });
    await React.act(async () =>
      root.render(
        <ReadsView
          id="reads-1"
          analysisId="an_42"
          loci={[LOCUS]}
          tracks={tracks}
          softClips={false}
          loadIgv={igv.load}
          onClose={() => {}}
        />,
      ),
    );
    return {
      page,
      unmount: () => React.act(async () => root.unmount()),
    };
  }

  /** The text of every hover text that is open on the page. */
  const hoverTexts = (): string[] =>
    (
      findAll(
        dom.document.body,
        (node) =>
          node instanceof MiniElement &&
          node.getAttribute("role") === "tooltip",
      ) as MiniElement[]
    ).map((panel) => panel.textContent);

  const button = (page: MiniElement, label: string): MiniElement => {
    const [found] = findAll(
      page,
      (node) =>
        node instanceof MiniElement &&
        node.tagName === "BUTTON" &&
        node.getAttribute("aria-label") === label,
    ) as MiniElement[];
    if (found === undefined) throw new Error(`no button ${label}`);
    return found;
  };

  test("names in its header the stretch it opens at and every member it was opened for", async () => {
    answering(() => 206);
    const { page } = await mount(fakeIgv());
    await settle();
    const [header] = findAll(
      page,
      (node) => node instanceof MiniElement && node.tagName === "HEADER",
    ) as MiniElement[];
    expect(header.textContent).toContain("chr5:49,999,950-50,000,050");
    expect(header.textContent).toContain(
      "TST-7-01 (affected female), TST-7-02 (unaffected female)",
    );
  });

  test("labels each track with its member's short label", async () => {
    answering(() => 206);
    const igv = fakeIgv();
    await mount(igv, [
      {
        sampleId: "s-1",
        label: "TST-9-01 (affected male)",
        shortLabel: "TST-9-01",
      },
      {
        sampleId: "s-2",
        label: "TST-9-02 (unaffected female)",
        shortLabel: "TST-9-02",
      },
    ]);
    await settle();

    expect(igv.created.map(({ options }) => trackNames(options))).toEqual([
      ["TST-9-01", "TST-9-02"],
    ]);
  });

  test("shows a member's whole label while the pointer is over the label of the member's track", async () => {
    answering(() => 206);
    const igv = fakeIgv();
    const { unmount } = await mount(igv, [
      {
        sampleId: "s-1",
        label: "TST-9-01 (affected male)",
        shortLabel: "TST-9-01",
      },
      {
        sampleId: "s-2",
        label: "TST-9-02 (unaffected female)",
        shortLabel: "TST-9-02",
      },
    ]);
    await settle();
    expect(hoverTexts()).toEqual([]);

    await React.act(async () =>
      igv.point({
        name: "TST-9-02",
        box: { left: 40, right: 110, top: 300, bottom: 318 },
      }),
    );

    expect(hoverTexts()).toEqual(["TST-9-02 (unaffected female)"]);
    await unmount();
  });

  test("takes the whole label away once the pointer has left the track's label", async () => {
    answering(() => 206);
    const igv = fakeIgv();
    const { unmount } = await mount(igv, [
      {
        sampleId: "s-1",
        label: "TST-9-01 (affected male)",
        shortLabel: "TST-9-01",
      },
      {
        sampleId: "s-2",
        label: "TST-9-02 (unaffected female)",
        shortLabel: "TST-9-02",
      },
    ]);
    await settle();
    await React.act(async () =>
      igv.point({
        name: "TST-9-01",
        box: { left: 40, right: 110, top: 300, bottom: 318 },
      }),
    );
    expect(hoverTexts()).toEqual(["TST-9-01 (affected male)"]);

    await React.act(async () => igv.point(null));
    await gone(hoverTexts);

    expect(hoverTexts()).toEqual([]);
    await unmount();
  });

  test("names in its header a member whose id holds markup characters by those characters", async () => {
    answering(() => 206);
    const { page } = await mount(fakeIgv(), [
      {
        sampleId: "s-1",
        label: 'TST<b>&"01 (affected male)',
        shortLabel: 'TST<b>&"01',
      },
    ]);
    await settle();

    const [header] = findAll(
      page,
      (node) => node instanceof MiniElement && node.tagName === "HEADER",
    ) as MiniElement[];
    expect(header.textContent).toContain('TST<b>&"01 (affected male)');
  });

  test("shows the whole label of a member whose id holds markup characters over the label igv.js drew of the id", async () => {
    answering(() => 206);
    const igv = fakeIgv();
    const { unmount } = await mount(igv, [
      {
        sampleId: "s-1",
        label: 'TST<b>&"01 (affected male)',
        shortLabel: 'TST<b>&"01',
      },
    ]);
    await settle();

    // The text of the label, which igv.js draws from the name's HTML text (igv.test.ts).
    await React.act(async () =>
      igv.point({
        name: 'TST<b>&"01',
        box: { left: 40, right: 110, top: 300, bottom: 318 },
      }),
    );

    expect(hoverTexts()).toEqual(['TST<b>&"01 (affected male)']);
    await unmount();
  });

  test("hands igv.js the members whose files can be read, and names the one whose reads cannot", async () => {
    answering((path) => (path.endsWith("/s-mother.cram") ? 404 : 206));
    const igv = fakeIgv();
    const { page } = await mount(igv);
    await settle();

    expect(igv.created.map(({ options }) => trackNames(options))).toEqual([
      ["TST-7-01"],
    ]);
    expect(page.textContent).toContain(
      "The reads of TST-7-02 (unaffected female) could not be loaded: no file was found (404).",
    );
  });

  test("leaves out a member whose reads are there and whose index is not, and says so", async () => {
    answering((path) => (path.endsWith("/s-mother.cram.crai") ? 404 : 206));
    const igv = fakeIgv();
    const { page } = await mount(igv);
    await settle();

    expect(igv.created.map(({ options }) => trackNames(options))).toEqual([
      ["TST-7-01"],
    ]);
    expect(page.textContent).toContain(
      "The index of the reads of TST-7-02 (unaffected female) could not be loaded: no file was found (404).",
    );
  });

  test("says of a fault in the registry's record of a sample that the registry has to correct it", async () => {
    answering((path) =>
      path.includes("/s-mother.")
        ? Response.json(
            {
              error: {
                code: "failed_precondition",
                message: "the sample registry's record is faulty",
              },
            },
            { status: 409 },
          )
        : 206,
    );
    const igv = fakeIgv();
    const { page } = await mount(igv);
    await settle();

    expect(page.textContent).toContain(
      "The reads of TST-7-02 (unaffected female) could not be loaded: the sample registry's record of these reads is faulty and has to be corrected in the registry (409).",
    );
  });

  test("says that the workbench did not answer where a request for any member's reads got no response", async () => {
    // What `fetch` does for a request to the workbench that gets no answer.
    globalThis.fetch = (async (input: string | URL | Request) => {
      if (String(input).includes("/reads/")) {
        throw new TypeError("Failed to fetch");
      }
      return new Response(null, { status: 206 });
    }) as typeof fetch;
    const igv = fakeIgv();
    const { page } = await mount(igv);
    await settle();

    expect(igv.created).toEqual([]);
    expect(page.textContent).toContain(
      "No member's reads could be loaded: the workbench did not answer; check the connection, then reload the page.",
    );
  });

  test("says that the registry gave no answer where it gave none for any member", async () => {
    answering((path) =>
      path.includes("/reads/")
        ? Response.json(
            { error: { code: "unavailable", message: "no usable answer" } },
            { status: 503 },
          )
        : 206,
    );
    const igv = fakeIgv();
    const { page } = await mount(igv);
    await settle();

    expect(igv.created).toEqual([]);
    expect(page.textContent).toContain(
      "No member's reads could be loaded: the sample registry gave no answer; try again later (503).",
    );
  });

  test("opens igv.js with its list of hosted genomes, its search by name and its track menus off", async () => {
    answering(() => 206);
    const igv = fakeIgv();
    await mount(igv);
    await settle();

    expect(igv.created[0].options).toMatchObject({
      loadDefaultGenomes: false,
      search: false,
      showGearColumn: false,
      showNavigation: false,
    });
  });

  test("opens igv.js without the handles a track is dragged by", async () => {
    answering(() => 206);
    const igv = fakeIgv();
    await mount(igv);
    await settle();

    expect(igv.created[0].options.showTrackDragHandles).toBe(false);
  });

  test("zooms and goes back to the variant through its own buttons", async () => {
    answering(() => 206);
    const igv = fakeIgv();
    const { page } = await mount(igv);
    await settle();

    await React.act(async () => click(page, button(page, "Zoom in")));
    await React.act(async () => click(page, button(page, "Zoom out")));
    await React.act(async () =>
      click(page, button(page, "Back to the variant")),
    );

    expect(igv.calls).toEqual([
      "zoomIn",
      "zoomOut",
      "search chr5:49999950-50000050",
    ]);
  });

  test("removes the browser when the view goes", async () => {
    answering(() => 206);
    const igv = fakeIgv();
    const { unmount } = await mount(igv);
    await settle();
    expect(igv.removed).toEqual([]);

    await unmount();

    expect(igv.removed).toEqual([igv.created[0].browser]);
  });

  test("removes a browser that igv.js finished drawing after the view went", async () => {
    answering(() => 206);
    const drawn = Promise.withResolvers<void>();
    const igv = fakeIgv(drawn.promise);
    const { unmount } = await mount(igv);
    await settle();
    await unmount();
    expect(igv.created).toEqual([]);

    drawn.resolve();
    await settle();

    expect(igv.created).toHaveLength(1);
    expect(igv.removed).toEqual([igv.created[0].browser]);
  });
});
