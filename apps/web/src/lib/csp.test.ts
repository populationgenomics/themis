import { describe, expect, test } from "bun:test";
import { createHash } from "node:crypto";
import { getScriptNonceFromHeader } from "next/dist/server/app-render/get-script-nonce-from-header";
import * as csp from "./csp";

const nonced = (options?: Partial<csp.PolicyOptions>) =>
  csp.policy(csp.mintNonce(), { development: false, ...options });

/** The sources named in one directive of a policy. */
const directive = (policy: string, name: string): string[] => {
  const found = policy
    .split(";")
    .map((part) => part.trim())
    .find((part) => part === name || part.startsWith(`${name} `));
  if (found === undefined) throw new Error(`no ${name} in ${policy}`);
  return found.split(/\s+/).slice(1);
};

describe("the nonce", () => {
  test("is unguessable, never repeats, and survives Next's parser", () => {
    const minted = Array.from({ length: 64 }, () => csp.mintNonce());
    expect(new Set(minted).size).toBe(minted.length);
    for (const nonce of minted) {
      // A nonce the parser Next reads it with cannot accept is dropped, and the page renders with
      // no script the policy admits.
      expect(getScriptNonceFromHeader(`script-src 'nonce-${nonce}'`)).toBe(
        nonce,
      );
      // 128 bits, base64. Shorter would be worth guessing.
      expect(nonce.length).toBeGreaterThanOrEqual(22);
    }
  });
});

describe("script sources", () => {
  test("no inline script is admitted", () => {
    const sources = directive(nonced(), "script-src");
    expect(sources).not.toContain("'unsafe-inline'");
    expect(sources).not.toContain("'unsafe-eval'");
    expect(sources).toContain("'strict-dynamic'");
    expect(sources.some((source) => source.startsWith("'nonce-"))).toBe(true);
  });

  test("the dev server's concessions do not reach production", () => {
    expect(directive(nonced({ development: true }), "script-src")).toContain(
      "'unsafe-eval'",
    );
    expect(directive(nonced(), "script-src")).not.toContain("'unsafe-eval'");
  });

  test("WebAssembly may be compiled on the page, and script may still not be evaluated", () => {
    // The reads view's CRAM reader compiles its codecs from WebAssembly; without the keyword every
    // read of a CRAM fails, and with 'unsafe-eval' in its place a string could run as script.
    const sources = directive(nonced(), "script-src");
    expect(sources).toContain("'wasm-unsafe-eval'");
    expect(sources).not.toContain("'unsafe-eval'");
  });

  test("script-src is the first script-src* directive", () => {
    // Next selects the directive it takes the nonce from by prefix, so a `script-src-elem` or
    // `script-src-attr` placed ahead of `script-src` leaves every page unsigned.
    const names = nonced()
      .split(";")
      .map((part) => part.trim().split(/\s+/)[0])
      .filter((name) => name?.startsWith("script-src"));
    expect(names[0]).toBe("script-src");
  });
});

describe.each([true, false])("with development=%p", (development) => {
  test("no directive carries 'unsafe-inline' beside a nonce or a hash", () => {
    // CSP ignores 'unsafe-inline' in a directive that also names a nonce or a hash.
    const policy = nonced({ development });
    for (const name of ["script-src", "style-src", "style-src-attr"]) {
      const sources = directive(policy, name);
      if (
        sources.some(
          (source) =>
            source.startsWith("'nonce-") || source.startsWith("'sha256-"),
        )
      ) {
        expect(sources).not.toContain("'unsafe-inline'");
      }
    }
  });
});

// igv.js adds two stylesheets to the document as `style` elements when its module is evaluated,
// with no nonce. The policy admits each by the hash of its text, so a version of igv.js that
// adds another text, or adds one in another way, has to fail here and not in a curator's page.
describe("the stylesheets igv.js adds to the document", () => {
  /** The text of a single-quoted string literal of igv.js's source, given what stands between
   *  its quotes. */
  function literalText(body: string): string {
    const escapes: Record<string, string> = {
      n: "\n",
      '"': '"',
      "'": "'",
      "\\": "\\",
    };
    return body.replace(/\\(.)/g, (_, escaped: string) => {
      const text = escapes[escaped];
      if (text === undefined) {
        throw new Error(`an escape this test does not read: \\${escaped}`);
      }
      return text;
    });
  }

  /** What stands between the quotes of the one string literal that `assignment` captures in
   *  `source`. */
  function assigned(source: string, assignment: RegExp): string {
    const found = [...source.matchAll(assignment)];
    if (found.length !== 1) {
      throw new Error(
        `${assignment} matches ${found.length} times: igv.js adds its stylesheets in another way, so read its source again`,
      );
    }
    return found[0][1];
  }

  const hashSource = (text: string): string =>
    `'sha256-${createHash("sha256").update(text, "utf8").digest("base64")}'`;

  test("are the only inline styles the policy admits, each by the hash of its text", async () => {
    const source = await Bun.file(
      Bun.resolveSync("igv/dist/igv.esm.js", import.meta.dir),
    ).text();
    const LITERAL = "'((?:[^'\\\\\\n]|\\\\.)*)'";
    const added = [
      // The colour picker's, set as the element's text.
      assigned(source, new RegExp(`style\\.textContent = ${LITERAL};`, "g")),
      // The circular view's, set as the element's markup, which a `style` element takes as text.
      assigned(source, new RegExp(`const css = +${LITERAL};`, "g")),
    ].map(literalText);

    // Every `style` element igv.js makes is one of the two read above.
    expect(source.match(/createElement\(['"]style['"]\)/g)).toHaveLength(
      added.length,
    );
    const hashes = directive(nonced(), "style-src").filter((source) =>
      source.startsWith("'sha256-"),
    );
    expect(hashes.sort()).toEqual(added.map(hashSource).sort());
    expect(directive(nonced(), "style-src")).not.toContain("'unsafe-inline'");
  });
});

describe("where the page loads a paper's bytes from", () => {
  test.each(["img-src", "connect-src"])(
    "%s names the app's own origin alone",
    (name) => {
      // The paper routes serve a figure and a PDF themselves. A storage host named here would let
      // script in the page read from a bucket of its own.
      expect(directive(nonced(), name)).toEqual(["'self'"]);
    },
  );
});

describe("a worker's policy", () => {
  test("a worker loads script from the app's own origin, unsigned", () => {
    // `importScripts` carries no nonce, and 'strict-dynamic' would drop 'self'.
    const sources = directive(
      csp.workerPolicy({ development: false }),
      "script-src",
    );
    expect(sources).toEqual(["'self'"]);
  });
});

// The reads view relies on this. igv.js, which draws it, can ask servers of its own and NCBI's:
// igv.org for a BLAT search that is sent a read's bases, for a table of moved URLs and for a list
// of genomes, raw.githubusercontent.com for that list where igv.org does not give it, and
// ncbi.nlm.nih.gov for a lookup. The view keeps igv.js's menus off
// (components/widgets/reads/igv.ts), and this is what refuses the request if one is made all the
// same.
describe("where the page and its workers may connect", () => {
  test.each([true, false])(
    "with development=%p, the page and a worker reach the app's own origin alone",
    (development) => {
      // A bundled worker is page code off its thread, so a narrower policy would break a fetch moved
      // there. The SharedWorker holding the workspace copies needs nothing wider: it downloads packs
      // from the app's own origin.
      const options = { development };
      expect(
        directive(csp.policy(csp.mintNonce(), options), "connect-src"),
      ).toEqual(["'self'"]);
      expect(directive(csp.workerPolicy(options), "connect-src")).toEqual([
        "'self'",
      ]);
    },
  );

  test.each([
    "igv.org",
    "raw.githubusercontent.com",
    "ncbi.nlm.nih.gov",
    // No browser reads a bucket: papers, reads and packs all come through the app's own origin.
    "storage.googleapis.com",
    "*",
  ])("no policy names %p", (host) => {
    const options = { development: false };
    expect(csp.policy(csp.mintNonce(), options)).not.toContain(host);
    expect(csp.workerPolicy(options)).not.toContain(host);
  });

  test("a request no directive names falls back to the app's own origin", () => {
    // Without it, a kind of request that `connect-src` does not govern would be unbounded.
    expect(directive(nonced(), "default-src")).toEqual(["'self'"]);
  });
});

describe("the framing refusal", () => {
  test("names no origin", () => {
    expect(directive(nonced(), "frame-ancestors")).toEqual(["'none'"]);
  });
});
