import { describe, expect, test } from "bun:test";
import fs from "node:fs";
import path from "node:path";
import { SPLICE_LOOKUP_PATH, spliceLookupHref } from "@/lib/routes";

// The splice look-up page's document is served with a content security policy no other page has
// (docs/design/splice-lookup.md §"One document carries the wider policy"). A browser keeps a
// policy with its document, so the page has to be entered and left by document loads. Next.js
// stays inside a document in four cases: its link component, its form component, a call of its
// router, and a redirect. The rule these tests hold is the workbench's own half of that:
//
//   1. no module that the look-up page draws uses one of the four, or writes the browser's history
//      itself, which Next.js turns into a navigation of its own; and
//   2. no module that names the look-up page's address uses one of the four.
//
// They read the source. They do not follow a value: an address handed on as a prop or an argument
// to a module that does use one of the four passes both.

const SRC = import.meta.dir;

/** Next.js's own ways of moving between pages inside a document: the link, the form, and the two
 *  modules the router and `redirect` come from. */
const IN_DOCUMENT = [
  "next/link",
  "next/form",
  "next/navigation",
  "next/router",
];

const isSource = (file: string): boolean =>
  /\.tsx?$/.test(file) &&
  !/\.test\.tsx?$/.test(file) &&
  !/\.test-support\.tsx?$/.test(file) &&
  !file.endsWith(".d.ts");

/** Every specifier a module imports, re-exports or loads on demand. */
function specifiers(source: string): string[] {
  const found = [
    ...source.matchAll(
      /\b(?:import|export)\b[^;'"`]*?\bfrom\s*["']([^"']+)["']/g,
    ),
    ...source.matchAll(/\bimport\s*["']([^"']+)["']/g),
    ...source.matchAll(/\bimport\s*\(\s*["']([^"']+)["']\s*\)/g),
  ];
  return found.map((match) => match[1]);
}

/** The file of this app that a specifier names from `importer`, or null for a package. */
function resolved(specifier: string, importer: string): string | null {
  const base = specifier.startsWith("@/")
    ? path.join(SRC, specifier.slice(2))
    : specifier.startsWith(".")
      ? path.resolve(path.dirname(importer), specifier)
      : null;
  if (base === null) return null;
  for (const candidate of [
    base,
    `${base}.ts`,
    `${base}.tsx`,
    path.join(base, "index.ts"),
    path.join(base, "index.tsx"),
  ]) {
    if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
      return candidate;
    }
  }
  throw new Error(`${importer} imports ${specifier}, which is no file`);
}

/** Every module of this app that `roots` load, with the packages each imports. */
function graph(roots: readonly string[]): Map<string, string[]> {
  const modules = new Map<string, string[]>();
  const queue = [...roots];
  for (let file = queue.pop(); file !== undefined; file = queue.pop()) {
    if (modules.has(file) || !/\.tsx?$/.test(file)) continue;
    const packages: string[] = [];
    for (const specifier of specifiers(fs.readFileSync(file, "utf8"))) {
      const target = resolved(specifier, file);
      if (target === null) packages.push(specifier);
      else queue.push(target);
    }
    modules.set(file, packages);
  }
  return modules;
}

/** The modules of a graph that use one of Next.js's in-document navigations, each with which. */
function inDocumentUses(modules: Map<string, string[]>): string[] {
  return [...modules].flatMap(([file, packages]) =>
    packages
      .filter(
        (name) => IN_DOCUMENT.includes(name) || name.startsWith("next/dist/"),
      )
      .map((name) => `${path.relative(SRC, file)} imports ${name}`),
  );
}

const rel = (file: string): string => path.relative(SRC, file);

/** The files Next.js draws around a page or in its place. */
const AROUND_A_PAGE = [
  "layout.tsx",
  "template.tsx",
  "loading.tsx",
  "error.tsx",
  "global-error.tsx",
];

/** What the look-up page's document runs: the page, and each of those files that exists from the
 *  page's folder up to the app's root. The root's not-found page is left out: it is drawn for a
 *  path that matches no page, which is another document, and the page cannot ask for it without
 *  the module the second test refuses. */
const LOOKUP_PAGE = [
  path.join(SRC, "app/lookups/splice/page.tsx"),
  ...["app", "app/lookups", "app/lookups/splice"].flatMap((dir) =>
    AROUND_A_PAGE.map((file) => path.join(SRC, dir, file)).filter((file) =>
      fs.existsSync(file),
    ),
  ),
];

describe("the modules the splice look-up page draws", () => {
  const modules = graph(LOOKUP_PAGE);

  test("are the page's own, found by the walk", () => {
    // Rules out a walk that follows nothing, which would find no offender either.
    const walked = [...modules.keys()].map(rel);
    for (const expected of [
      "components/lookups/splice/splice-lookup.tsx",
      "components/lookups/splice/genome-view.tsx",
      "components/lookups/splice/results.tsx",
      "components/lookups/splice/broad-tables.tsx",
      "components/document-app-bar.tsx",
      "components/app-bar-frame.tsx",
      "components/widgets/reads/igv.ts",
      "app/providers.tsx",
    ]) {
      expect(walked).toContain(expected);
    }
  });

  test("use none of Next.js's navigations that stay inside a document", () => {
    expect(inDocumentUses(modules)).toEqual([]);
  });

  test("do not draw the shared app bar, whose logo is the app's client-side link", () => {
    expect([...modules.keys()].map(rel)).not.toContain(
      "components/app-bar.tsx",
    );
    expect([...modules.keys()].map(rel)).not.toContain(
      "components/back-link.tsx",
    );
  });

  test("write the browser's history nowhere, which Next.js would take as a navigation of its own", () => {
    const writers = [...modules.keys()].filter((file) =>
      /\b(?:pushState|replaceState)\b|\bnavigation\s*\.\s*navigate\b/.test(
        fs.readFileSync(file, "utf8"),
      ),
    );
    expect(writers.map(rel)).toEqual([]);
  });

  test("the same walk finds the client-side link on a page that has one", () => {
    // The landing page draws the shared app bar. A walk that finds nothing there finds nothing
    // anywhere.
    const landing = inDocumentUses(graph([path.join(SRC, "app/page.tsx")]));
    expect(landing).toContain("components/app-bar.tsx imports next/link");
  });
});

/** Every source module of the app. */
function sources(dir: string = SRC): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const at = path.join(dir, entry.name);
    if (entry.isDirectory()) return entry.name === "gen" ? [] : sources(at);
    return isSource(at) ? [at] : [];
  });
}

/** The functions and constants a module exports, each with its text up to the module's next
 *  export. A component (a name that starts with a capital and is not all capitals) is left out: one
 *  that draws a link to the page is that link, and names no address another module could reuse. */
function exportedValues(source: string): { name: string; text: string }[] {
  const starts = [
    ...source.matchAll(
      /^export\s+(?:default\s+)?(?:async\s+)?(?:function|const|let|class)\s+([A-Za-z_$][\w$]*)/gm,
    ),
  ];
  return starts
    .map((match, index) => ({
      name: match[1],
      text: source.slice(
        match.index,
        starts[index + 1]?.index ?? source.length,
      ),
    }))
    .filter(({ name }) => /^[a-z_$]/.test(name) || /^[A-Z0-9_$]+$/.test(name));
}

const names = (words: ReadonlySet<string>): RegExp =>
  new RegExp(`\\b(?:${[...words].join("|")})\\b`);

describe("the modules that name the splice look-up page's address", () => {
  const files = sources();
  const texts = new Map(
    files.map((file) => [file, fs.readFileSync(file, "utf8")]),
  );

  // What the address is called: the two exports of lib/routes.ts, and every function or constant
  // that a module exports and builds from one already on the list (the Candidates widget's
  // `spliceLookupUrl`, say).
  const called = new Set(["SPLICE_LOOKUP_PATH", "spliceLookupHref"]);
  for (let grown = true; grown; ) {
    grown = false;
    for (const text of texts.values()) {
      for (const declaration of exportedValues(text)) {
        if (
          !called.has(declaration.name) &&
          names(called).test(declaration.text)
        ) {
          called.add(declaration.name);
          grown = true;
        }
      }
    }
  }
  const LITERAL = /lookups\/splice(?!\/replay)/;
  const naming = files.filter((file) => {
    const text = texts.get(file) ?? "";
    return names(called).test(text) || LITERAL.test(text);
  });

  test("are found, the landing page's entry and the Candidates widget's link among them", () => {
    expect(SPLICE_LOOKUP_PATH).toBe("/lookups/splice");
    expect(spliceLookupHref("1-1000-A-G")).toBe(
      "/lookups/splice#variant=1-1000-A-G",
    );
    expect([...called]).toContain("spliceLookupUrl");
    const found = naming.map(rel);
    for (const expected of [
      "lib/routes.ts",
      "proxy.ts",
      "components/lookups/splice-lookup-entry.tsx",
      "components/widgets/candidate-diagnoses/model.ts",
      "components/widgets/candidate-diagnoses/variant-card.tsx",
    ]) {
      expect(found).toContain(expected);
    }
  });

  test("use none of Next.js's navigations that stay inside a document", () => {
    const offenders = naming.flatMap((file) =>
      specifiers(texts.get(file) ?? "")
        .filter((name) => IN_DOCUMENT.includes(name))
        .map((name) => `${rel(file)} imports ${name}`),
    );
    expect(offenders).toEqual([]);
  });

  test("the address is written out in one place, so a link to it is built from the names above", () => {
    const literal = files.filter((file) =>
      /["'`]\/lookups\/splice(?!\/replay)/.test(texts.get(file) ?? ""),
    );
    expect(literal.map(rel)).toEqual(["lib/routes.ts"]);
  });
});
