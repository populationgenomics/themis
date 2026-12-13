// The Content Security Policy the request perimeter declares on each response it returns, and the
// per-request nonce it is built around. Defense in depth behind the render path's own sanitization:
// a curator's session is ambient, so script the render path admits acts as them.
//
// Scripts are admitted by nonce plus 'strict-dynamic' and by nothing else: Next stamps the nonce on
// the framework bootstrap, and every chunk that bootstrap goes on to load — including a client
// navigation's, whose payload carries some other request's nonce — is admitted by 'strict-dynamic'.
// The nonce exists only during a request, which is what src/app/layout.tsx forces.

/** The policy's inputs beyond the nonce. */
export interface PolicyOptions {
  /** A `next dev` server, which needs two concessions production does not: React `eval`s to rebuild
   *  server error stacks in the browser, and Fast Refresh injects stylesheets it cannot nonce. */
  development: boolean;
  /** What the document's script may send requests to beside the app's own origin, as `connect-src`
   *  sources. Empty for every document but the splice look-up page's, which the proxy alone fills
   *  (docs/design/splice-lookup.md). */
  extraConnectSources: readonly string[];
}

/** A worker's policy has no page's sources: a worker runs under the policy served with its own
 *  script, whichever document started it. */
export type WorkerPolicyOptions = Pick<PolicyOptions, "development">;

/** An `https` host, or one with a path. Nothing a policy would read as a second source, a keyword,
 *  a wildcard or the end of the directive. */
const CONNECT_SOURCE = /^https:\/\/[a-z0-9.-]+(\/[A-Za-z0-9._~/-]*)?$/;

/** `sources` as they stand in `connect-src`, after the app's own origin. */
function connectSrc(sources: readonly string[]): string {
  for (const source of sources) {
    if (!CONNECT_SOURCE.test(source)) {
      throw new Error(
        `not an https source a policy may name: ${JSON.stringify(source)}`,
      );
    }
  }
  return ["connect-src 'self'", ...sources].join(" ");
}

/**
 * The two stylesheets that igv.js, which draws the reads view, adds to a document as `style`
 * elements when its module is evaluated: its colour picker's and its circular view's. It gives
 * them no nonce and has no option that leaves both out, so each is admitted by the hash of its
 * text, which admits that text and no other. csp.test.ts works the hashes out again from the
 * installed package.
 */
export const IGV_STYLE_HASHES: readonly string[] = [
  "'sha256-ITHmamcImsZ/Je1xrdtDLZVvRSpj1Zokb6uHXORB824='",
  "'sha256-NTwDUA6nIvRRpI2lIBtHJqkV0TlTj4HVmI6vI81fIfM='",
];

/** 16 bytes from the CSPRNG, base64. */
export function mintNonce(): string {
  return btoa(
    String.fromCharCode(...crypto.getRandomValues(new Uint8Array(16))),
  );
}

/** The policy for one request, as a header value. */
export function policy(nonce: string, options: PolicyOptions): string {
  return [
    "default-src 'self'",
    // First of the `script-src*` directives: Next picks the one it reads the nonce from by prefix,
    // so a `script-src-elem` or `script-src-attr` ahead of this would leave every page unsigned.
    // 'wasm-unsafe-eval': the reads view's CRAM reader (igv.js) compiles its codecs from WebAssembly
    // it carries; the keyword admits compiling WebAssembly and no `eval` of script.
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic' 'wasm-unsafe-eval'${options.development ? " 'unsafe-eval'" : ""}`,
    // The hashes stay out of the development policy: a browser ignores 'unsafe-inline' in a
    // directive that names a hash.
    options.development
      ? "style-src 'self' 'unsafe-inline'"
      : `style-src 'self' 'nonce-${nonce}' ${IGV_STYLE_HASHES.join(" ")}`,
    // Server-rendered `style` attributes, which `style-src` does not govern and no nonce applies to
    // (next/font emits `style="color:transparent"`). React's client writes styles through CSSOM,
    // which CSP does not govern at all.
    "style-src-attr 'unsafe-inline'",
    "img-src 'self'",
    connectSrc(options.extraConnectSources),
    "font-src 'self'",
    // pdf.js parses off the main thread; the bundler emits its worker same-origin, so the blob-URL
    // fallback it keeps for a cross-origin worker is never taken.
    "worker-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    "upgrade-insecure-requests",
  ].join("; ");
}

/**
 * The policy a worker runs under: every bundled worker, which starts from a script chunk, and
 * pdf.js's, which is an emitted asset (proxy.ts serves it on both). A worker created from a URL takes
 * the policy delivered with that script's own response, not its creator's, so a document's
 * `connect-src` does not bound what a worker fetches; this does. A worker runs the page's code off
 * its thread, so it reaches what the page reaches and nothing more: the SharedWorker holding the
 * workspace copies downloads packs from the app's own origin. No nonce: a worker loads its chunks
 * with `importScripts`, which a nonce cannot sign, from the app's own origin. No eval: pdf.js's
 * worker would compile a PDF's PostScript functions with it, and the pane tells it not to
 * (paper-pdf-view.tsx).
 */
export function workerPolicy(options: WorkerPolicyOptions): string {
  return [
    "default-src 'self'",
    `script-src 'self'${options.development ? " 'unsafe-eval'" : ""}`,
    "connect-src 'self'",
    "object-src 'none'",
  ].join("; ");
}
