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
