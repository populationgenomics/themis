import { describe, expect, test } from "bun:test";
import { keepStretch, type StretchBrowser } from "./keep-stretch";

// What igv.js is asked for when the width of the element it draws in changes, over a browser that
// records its searches and an element whose width the test sets. That the stretch then stands
// with the same middle is looked at in a browser, where there is a layout.

const OPENED = "chr5:49999950-50000050";

/** A browser igv.js made. `searches` lists what it was asked for, `report` says as igv.js does
 *  that it now shows `loci`, and a search ends when `searched` does. */
function fakeBrowser(searched: Promise<void> = Promise.resolve()): {
  browser: StretchBrowser;
  searches: string[];
  report: (...loci: string[]) => void;
} {
  const searches: string[] = [];
  let handler: (frames: { getLocusString(): string }[]) => void = () => {};
  return {
    browser: {
      on(_event, added) {
        handler = added;
      },
      search(loci) {
        searches.push(loci);
        return searched;
      },
    },
    searches,
    report: (...loci) =>
      handler(loci.map((locus) => ({ getLocusString: () => locus }))),
  };
}

/** An element `wide` pixels wide. `setWidth` changes its width as a layout does, and `notify`
 *  tells whoever observes it, as a resize observer does after the layout. */
function fakeHost(wide: number): {
  host: { width(): number; observe(onChange: () => void): () => void };
  setWidth: (to: number) => void;
  notify: () => void;
} {
  let width = wide;
  let observer: (() => void) | null = null;
  return {
    host: {
      width: () => width,
      observe(onChange) {
        observer = onChange;
        return () => {
          observer = null;
        };
      },
    },
    setWidth(to) {
      width = to;
    },
    notify: () => observer?.(),
  };
}

const settle = (): Promise<void> => new Promise((done) => setTimeout(done, 0));

describe("a reads view whose width changes", () => {
  test("asks igv.js for the stretch it opened at", async () => {
    const igv = fakeBrowser();
    const element = fakeHost(752);
    keepStretch(element.host, OPENED).follow(igv.browser);

    element.setWidth(524);
    element.notify();
    await settle();

    expect(igv.searches).toEqual(["chr5:49999950-50000050"]);
  });

  test("asks for the stretch a person went to since", async () => {
    const igv = fakeBrowser();
    const element = fakeHost(752);
    keepStretch(element.host, OPENED).follow(igv.browser);
    igv.report("chr5:49,999,972-50,000,072");

    element.setWidth(524);
    element.notify();
    await settle();

    expect(igv.searches).toEqual(["chr5:49,999,972-50,000,072"]);
  });

  test("asks for both stretches a person went to in a view of two", async () => {
    const igv = fakeBrowser();
    const element = fakeHost(752);
    keepStretch(
      element.host,
      "chr8:80011950-80012050 chr8:80018450-80018550",
    ).follow(igv.browser);
    igv.report("chr8:80,011,900-80,012,000", "chr8:80,018,400-80,018,500");

    element.setWidth(857);
    element.notify();
    await settle();

    expect(igv.searches).toEqual([
      "chr8:80,011,900-80,012,000 chr8:80,018,400-80,018,500",
    ]);
  });

  test("does not take for the person's stretch what igv.js lays out itself at the new width", async () => {
    const igv = fakeBrowser();
    const element = fakeHost(752);
    keepStretch(element.host, OPENED).follow(igv.browser);

    // A window's resize: igv.js keeps the first base and reports a stretch that ends earlier,
    // before the element's observer is told.
    element.setWidth(524);
    igv.report("chr5:49,999,950-50,000,016");
    element.notify();
    await settle();

    expect(igv.searches).toEqual(["chr5:49999950-50000050"]);
  });

  test("answers changes of the width during a search with one more search", async () => {
    const searched = Promise.withResolvers<void>();
    const igv = fakeBrowser(searched.promise);
    const element = fakeHost(752);
    keepStretch(element.host, OPENED).follow(igv.browser);

    element.setWidth(700);
    element.notify();
    element.setWidth(650);
    element.notify();
    element.setWidth(600);
    element.notify();
    await settle();
    expect(igv.searches).toHaveLength(1);

    searched.resolve();
    await settle();

    expect(igv.searches).toHaveLength(2);
  });

  test("asks for nothing while the width is as it was", async () => {
    const igv = fakeBrowser();
    const element = fakeHost(752);
    keepStretch(element.host, OPENED).follow(igv.browser);

    element.notify();
    await settle();

    expect(igv.searches).toEqual([]);
  });

  test("waits while the view is not displayed, until it is displayed at another width", async () => {
    const igv = fakeBrowser();
    const element = fakeHost(752);
    keepStretch(element.host, OPENED).follow(igv.browser);

    element.setWidth(0);
    element.notify();
    await settle();
    expect(igv.searches).toEqual([]);

    element.setWidth(857);
    element.notify();
    await settle();

    expect(igv.searches).toEqual(["chr5:49999950-50000050"]);
  });

  test("asks for nothing once it is stopped", async () => {
    const searched = Promise.withResolvers<void>();
    const igv = fakeBrowser(searched.promise);
    const element = fakeHost(752);
    const keeper = keepStretch(element.host, OPENED);
    keeper.follow(igv.browser);
    element.setWidth(700);
    element.notify();
    await settle();
    expect(igv.searches).toHaveLength(1);

    // The width changes during the search, which would be answered by one more.
    element.setWidth(524);
    keeper.stop();
    searched.resolve();
    element.notify();
    await settle();

    expect(igv.searches).toHaveLength(1);
  });
});

// igv.js makes its frames at the width it finds when its genome is loaded, and its tracks are
// still loading for a while after. What it shows once it is there is not asked: after a change
// it shows some other stretch than the one it was opened at.
describe("a reads view whose width changes while igv.js starts", () => {
  test("asks for the stretch it opened at once igv.js is there, at a width other than before the start", async () => {
    const igv = fakeBrowser();
    const element = fakeHost(752);
    const keeper = keepStretch(element.host, OPENED);

    element.setWidth(857);
    keeper.follow(igv.browser);
    await settle();

    expect(igv.searches).toEqual(["chr5:49999950-50000050"]);
  });

  test("asks for the stretch it opened at once igv.js is there, where the width changed and is as before again", async () => {
    const igv = fakeBrowser();
    const element = fakeHost(752);
    const keeper = keepStretch(element.host, OPENED);

    element.setWidth(524);
    element.notify();
    element.setWidth(752);
    element.notify();
    keeper.follow(igv.browser);
    await settle();

    expect(igv.searches).toEqual(["chr5:49999950-50000050"]);
  });

  test("asks for nothing once igv.js is there, where the width stayed", async () => {
    const igv = fakeBrowser();
    const element = fakeHost(752);
    const keeper = keepStretch(element.host, OPENED);

    element.notify();
    keeper.follow(igv.browser);
    await settle();

    expect(igv.searches).toEqual([]);
  });
});
