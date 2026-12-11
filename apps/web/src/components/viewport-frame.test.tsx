import { describe, expect, test } from "bun:test";
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import { FrameScrollArea, ViewportFrame } from "./viewport-frame";

// Static markup has no layout, so these read the classes that position a box and cut off or
// scroll what overflows it.

const SRC = join(import.meta.dir, "..");
const FRAME = join(SRC, "components", "viewport-frame.tsx");

const POSITIONED = ["relative", "absolute", "fixed", "sticky"];
const NOT_POSITIONED = ["static"];
/** Cut off what overflows, with no scroll range. */
const CLIPPED = ["overflow-clip"];
const SCROLLED = ["overflow-auto", "overflow-scroll"];
const OVERFLOW = [
  ...CLIPPED,
  ...SCROLLED,
  "overflow-hidden",
  "overflow-visible",
];

/** The classes of the first `tag` element in `html` that are among `known`. */
function classesOf(html: string, tag: string, known: string[]): string[] {
  const found = html.match(new RegExp(`<${tag} class="([^"]*)"`));
  if (found === null) throw new Error(`no <${tag}> with classes in: ${html}`);
  return found[1].split(" ").filter((name) => known.includes(name));
}

/** Every source file under `dir`, tests and generated code aside. */
function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return entry.name === "gen" ? [] : sources(path);
    return /\.tsx?$/.test(entry.name) && !entry.name.includes(".test")
      ? [path]
      : [];
  });
}

/** A class that makes a box exactly as tall as the window, in any of the viewport's units. */
const WINDOW_TALL = /(?<![\w-])h-(?:screen|[sdl]vh|\[100[sdl]?vh\])(?![\w-])/;

describe("the frame of a page as tall as the window", () => {
  test("is positioned and cuts off what overflows it with no scroll range, so what no box inside it holds can neither make the document taller nor be scrolled to", () => {
    const html = renderToStaticMarkup(<ViewportFrame>content</ViewportFrame>);
    expect(classesOf(html, "div", [...POSITIONED, ...NOT_POSITIONED])).toEqual([
      "relative",
    ]);
    expect(classesOf(html, "div", OVERFLOW)).toEqual(CLIPPED);
  });

  test("keeps its position, its height and its clipping whatever classes a page gives it", () => {
    const html = renderToStaticMarkup(
      <ViewportFrame className="static h-auto overflow-visible bg-surface-warm-panel">
        content
      </ViewportFrame>,
    );
    expect(classesOf(html, "div", ["bg-surface-warm-panel"])).toEqual([
      "bg-surface-warm-panel",
    ]);
    expect(classesOf(html, "div", [...POSITIONED, ...NOT_POSITIONED])).toEqual([
      "relative",
    ]);
    expect(classesOf(html, "div", ["h-svh", "h-auto"])).toEqual(["h-svh"]);
    expect(classesOf(html, "div", OVERFLOW)).toEqual(CLIPPED);
  });

  test("has a scroll area that is positioned, so what is absolutely positioned in the content is laid out in it and scrolls with it", () => {
    const html = renderToStaticMarkup(
      <FrameScrollArea className="static overflow-visible px-[56px]">
        content
      </FrameScrollArea>,
    );
    expect(classesOf(html, "main", ["px-[56px]"])).toEqual(["px-[56px]"]);
    expect(classesOf(html, "main", [...POSITIONED, ...NOT_POSITIONED])).toEqual(
      ["relative"],
    );
    expect(classesOf(html, "main", OVERFLOW)).toEqual(["overflow-auto"]);
  });

  test("is the only box as tall as the window: a page takes its frame from here and draws none of its own", () => {
    const framed = sources(SRC).filter((path) =>
      WINDOW_TALL.test(readFileSync(path, "utf8")),
    );
    expect(
      framed.map((path) => relative(SRC, path)),
      "a file names a class that makes a box as tall as the window: a page's frame is `ViewportFrame`",
    ).toEqual([relative(SRC, FRAME)]);
  });
});

describe("the class that marks a box as tall as the window", () => {
  test.each([
    "h-svh",
    "h-dvh",
    "h-lvh",
    "h-screen",
    "h-[100vh]",
    "h-[100dvh]",
    "md:h-svh",
  ])("is found in %p", (name) => {
    expect(WINDOW_TALL.test(`<div className="flex ${name} flex-col">`)).toBe(
      true,
    );
  });

  test.each(["min-h-svh", "max-h-screen", "h-[54px]", "md:min-h-dvh"])(
    "is not found in %p, which lets the document grow or is no window's height",
    (name) => {
      expect(WINDOW_TALL.test(`<div className="flex ${name} flex-col">`)).toBe(
        false,
      );
    },
  );
});
