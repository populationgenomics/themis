import { afterAll, beforeAll, expect, test } from "bun:test";
import type { Browser, CreateOpt } from "igv";
import { install } from "@/components/minidom.test-support";
import { type IgvModule, type ReadsBrowserOptions, readsIgv } from "./igv";

// What igv.js is created with. igv.js sets a track's name as markup, so the name has to reach it
// as HTML text. igv.js itself needs a browser's canvas, and the test DOM parses no markup: the
// module here records what it is created with and draws nothing, and what igv.js draws of a name
// is looked at in a browser.

let dom: ReturnType<typeof install>;
const global = globalThis as { CSSStyleSheet?: unknown };
const realStyleSheet = global.CSSStyleSheet;

beforeAll(() => {
  dom = install();
  // The stylesheet the view puts in igv.js's shadow root, which here styles nothing.
  global.CSSStyleSheet = class {
    replaceSync(): void {}
  };
});

afterAll(() => {
  if (realStyleSheet === undefined) delete global.CSSStyleSheet;
  else global.CSSStyleSheet = realStyleSheet;
  dom.uninstall();
});

/** The options of a view at one locus with one track, which is called `name`. */
function optionsWithTrack(name: string): ReadsBrowserOptions {
  return {
    loadDefaultGenomes: false,
    search: false,
    reference: {
      id: "broad-hg38",
      name: "GRCh38",
      fastaURL: "/api/reference/broad-hg38/genome.fa",
      indexURL: "/api/reference/broad-hg38/genome.fa.fai",
    },
    locus: "chr5:49999950-50000050",
    showIdeogram: false,
    showControls: false,
    showRuler: true,
    showCenterGuide: true,
    showCursorTrackingGuide: false,
    showSVGButton: false,
    showCircularView: false,
    showGearColumn: false,
    showTrackDragHandles: false,
    tracks: [
      {
        type: "alignment",
        format: "cram",
        name,
        url: "/api/analyses/an_42/reads/s-1.cram",
        indexURL: "/api/analyses/an_42/reads/s-1.cram.crai",
      },
    ],
  };
}

/** An igv.js module that draws nothing: `given` lists the options of each browser it was asked to
 *  create. */
function recordingIgv(): { igv: IgvModule; given: CreateOpt[] } {
  const given: CreateOpt[] = [];
  return {
    given,
    igv: {
      async createBrowser(_host, options) {
        given.push(options);
        return { on() {}, search: async () => {} } as unknown as Browser;
      },
      removeBrowser() {},
    },
  };
}

/** An element as igv.js leaves the one it drew in: with a shadow root. */
function hostWithShadowRoot(): HTMLElement {
  return {
    clientWidth: 600,
    shadowRoot: {
      adoptedStyleSheets: [],
      addEventListener() {},
      removeEventListener() {},
    },
  } as unknown as HTMLElement;
}

/** The name of the one track igv.js is created with when the view creates a browser with
 *  `options`. */
async function nameGivenToIgv(options: ReadsBrowserOptions): Promise<string> {
  const { igv, given } = recordingIgv();
  await readsIgv(igv).createBrowser(hostWithShadowRoot(), options, () => {});
  const [track] = given[0]?.tracks ?? [];
  if (track?.name === undefined) throw new Error("no track with a name");
  return track.name;
}

/** The tags of the elements an HTML parser makes of `markup` as the content of a `div`. */
async function elementsOf(markup: string): Promise<string[]> {
  const tags: string[] = [];
  const rewriter = new HTMLRewriter().on("div *", {
    element(element) {
      tags.push(element.tagName);
    },
  });
  await rewriter.transform(new Response(`<div>${markup}</div>`)).text();
  return tags;
}

test.each([
  ['TST<b>&"01', "TST&lt;b&gt;&amp;&quot;01"],
  ["TST'02", "TST&#39;02"],
  ["TST-7-01", "TST-7-01"],
])(
  "a track called %p reaches igv.js as the HTML text %p",
  async (name, markup) => {
    expect(await nameGivenToIgv(optionsWithTrack(name))).toBe(markup);
  },
);

test("an HTML parser makes no element of a track's name that holds a tag, as igv.js is given it", async () => {
  expect(await elementsOf('TST<b>&"01')).toEqual(["b"]);

  const given = await nameGivenToIgv(optionsWithTrack('TST<b>&"01'));

  expect(await elementsOf(given)).toEqual([]);
});
