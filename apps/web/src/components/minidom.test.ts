import { afterEach, describe, expect, test } from "bun:test";
import { preload } from "react-dom";
import { findAll, install, MiniElement } from "./minidom.test-support";

// The mini DOM as react-dom's client renderer holds it. `react-dom/client` keeps the document it is
// first loaded under and inserts its resource hints there, whichever document a later test has
// installed and whichever renderer asks.

let dom: ReturnType<typeof install> | undefined;
/** Elements a test put in the head itself, which outlives an install. */
const placed: MiniElement[] = [];

afterEach(() => {
  for (const element of placed.splice(0)) {
    element.parentNode?.removeChild(element);
  }
  dom?.uninstall();
  dom = undefined;
});

/** The `link` elements in `document`'s head that point at `href`. */
function linksTo(
  document: ReturnType<typeof install>["document"],
  href: string,
): MiniElement[] {
  return findAll(
    document.head,
    (node) =>
      node instanceof MiniElement &&
      node.tagName === "LINK" &&
      node.getAttribute("href") === href,
  ) as MiniElement[];
}

describe("the mini DOM's document", () => {
  test("receives a preload that react-dom's client renderer inserts, at a later install too", async () => {
    const first = install();
    await import("react-dom/client");
    first.uninstall();
    dom = install();

    preload("/minidom-later-install.png", { as: "image" });

    const links = linksTo(dom.document, "/minidom-later-install.png");
    expect(links.map((link) => link.getAttribute("rel"))).toEqual(["preload"]);
  });

  test("answers that a preload is already in its head, so react-dom inserts no second one", async () => {
    dom = install();
    await import("react-dom/client");
    const present = dom.document.createElement("link");
    present.setAttribute("rel", "preload");
    present.setAttribute("as", "image");
    present.setAttribute("href", '/minidom-"quoted".png');
    dom.document.head.appendChild(present);
    placed.push(present);

    preload('/minidom-"quoted".png', { as: "image" });

    expect(linksTo(dom.document, '/minidom-"quoted".png')).toEqual([present]);
  });

  test("fails a selector that is no resource hint's, by name", () => {
    dom = install();

    expect(() => dom?.document.querySelector("body > div")).toThrow(
      "the mini DOM cannot match body > div",
    );
  });

  test("holds nothing in its body that an earlier install left there", () => {
    const earlier = install();
    earlier.document.body.appendChild(earlier.document.createElement("div"));
    earlier.uninstall();

    dom = install();

    expect(dom.document.body.childNodes).toEqual([]);
  });

  test("has focus on nothing, whatever an earlier install focused", () => {
    const earlier = install();
    const field = earlier.document.createElement("input");
    earlier.document.body.appendChild(field);
    field.focus();
    earlier.uninstall();

    dom = install();

    expect(dom.document.activeElement).toBeNull();
  });
});

describe("a React root that is still mounted", () => {
  /** A root that draws nothing, mounted in a new child of `document`'s body: the child, and what
   *  unmounts the root, for a document that is installed. */
  async function mountNothing(
    document: ReturnType<typeof install>["document"],
  ): Promise<{ container: MiniElement; unmount: () => void }> {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const React = await import("react");
    const { createRoot } = await import("react-dom/client");
    const root = createRoot(container as unknown as Element);
    await React.act(async () => root.render(null));
    return { container, unmount: () => React.act(() => root.unmount()) };
  }

  test("fails the removal of the mini DOM", async () => {
    const earlier = install();
    const { unmount } = await mountNothing(earlier.document);

    expect(() => earlier.uninstall()).toThrow(
      "1 React root(s) were still mounted",
    );

    // A root is unmounted under a DOM.
    dom = install();
    unmount();
  });

  test("is named in that failure by the line of the test that put its container in the document", async () => {
    const earlier = install();
    const here = /minidom\.test\.ts:(\d+)/.exec(new Error().stack ?? "");
    const { unmount } = await mountNothing(earlier.document);

    // The call that mounts is on the line after the one that read the stack.
    expect(() => earlier.uninstall()).toThrow(
      `minidom.test.ts:${Number(here?.[1]) + 1}:`,
    );

    dom = install();
    unmount();
  });

  test("does not keep the mini DOM on the global object when its removal fails", async () => {
    const earlier = install();
    const { unmount } = await mountNothing(earlier.document);

    expect(() => earlier.uninstall()).toThrow();

    expect("document" in globalThis).toBe(false);
    dom = install();
    unmount();
  });

  test("keeps its container in the body until it is unmounted", async () => {
    dom = install();
    const { container, unmount } = await mountNothing(dom.document);

    expect(() => dom?.document.body.removeChild(container)).toThrow(
      "while a React root was still mounted in it",
    );

    unmount();
    dom.document.body.removeChild(container);
    expect(dom.document.body.childNodes).toEqual([]);
  });

  test("lets the mini DOM go once it is unmounted", async () => {
    const earlier = install();
    const { unmount } = await mountNothing(earlier.document);
    unmount();

    earlier.uninstall();

    expect("document" in globalThis).toBe(false);
  });
});

describe("installing the mini DOM", () => {
  test("fails while it is still installed, which is a test file that has not removed it", () => {
    dom = install();

    expect(() => install()).toThrow("the test DOM is still installed");
  });
});
