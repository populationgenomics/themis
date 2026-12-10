// The browser state the Project page's view reads and writes, for a test that mounts the view in
// the mini DOM: an address bar and a cookie jar, each as much of the browser's as the view calls.

const ORIGIN = "https://themis.example";

/** Whether a document at `documentPath` is given a cookie of `cookiePath` (RFC 6265, 5.1.4). */
function pathMatches(cookiePath: string, documentPath: string): boolean {
  if (documentPath === cookiePath) return true;
  const prefix = cookiePath.endsWith("/") ? cookiePath : `${cookiePath}/`;
  return documentPath.startsWith(prefix);
}

/** Put an address bar that shows `url` and a cookie jar that holds `cookies` on the global object
 *  and on `document`. Returns what reads them back, and what takes them off again.
 *
 *  `loadedAt` is the path the document was loaded at, where a navigation inside the app has since
 *  moved the address bar to `url`. A browser goes on matching a cookie's path against the path of
 *  the load, whatever the address bar shows, and so does this jar. */
export function installBrowserState(
  document: object,
  url: string,
  cookies: Readonly<Record<string, string>> = {},
  loadedAt: string = new URL(url, ORIGIN).pathname,
): {
  /** The path and query the address bar shows. */
  url: () => string;
  /** The jar, as `document.cookie` reads. */
  cookies: () => string;
  uninstall: () => void;
} {
  const global = globalThis as Record<string, unknown>;
  let address = new URL(url, ORIGIN);
  const jar = new Map(
    Object.entries(cookies).map(([name, value]) => [
      name,
      { value, path: "/" },
    ]),
  );
  const held = (): string =>
    [...jar]
      .filter(([, cookie]) => pathMatches(cookie.path, loadedAt))
      .map(([name, cookie]) => `${name}=${cookie.value}`)
      .join("; ");

  const added: Record<string, unknown> = {
    location: {
      get pathname() {
        return address.pathname;
      },
      get search() {
        return address.search;
      },
    },
    history: {
      replaceState(_data: unknown, _unused: string, next: string): void {
        address = new URL(next, address);
      },
    },
  };
  const before = new Map(
    Object.keys(added).map((key) => [
      key,
      Object.getOwnPropertyDescriptor(global, key),
    ]),
  );
  for (const [key, value] of Object.entries(added)) {
    Object.defineProperty(global, key, {
      value,
      configurable: true,
      writable: true,
    });
  }
  Object.defineProperty(document, "cookie", {
    configurable: true,
    get: held,
    // A browser keeps the first pair and reads the rest as the cookie's attributes. A cookie that
    // states no path gets the directory of the path its document was loaded at.
    set(assigned: string) {
      const [pair, ...attributes] = assigned.split(";");
      const at = pair.indexOf("=");
      const stated = attributes
        .map((attribute) => attribute.trim())
        .find((attribute) => attribute.toLowerCase().startsWith("path="));
      const directory = loadedAt.slice(0, loadedAt.lastIndexOf("/")) || "/";
      jar.set(pair.slice(0, at).trim(), {
        value: pair.slice(at + 1).trim(),
        path: stated === undefined ? directory : stated.slice("path=".length),
      });
    },
  });

  return {
    url: () => `${address.pathname}${address.search}`,
    cookies: held,
    uninstall: () => {
      for (const [key, descriptor] of before) {
        if (descriptor === undefined) delete global[key];
        else Object.defineProperty(global, key, descriptor);
      }
      delete (document as { cookie?: string }).cookie;
    },
  };
}
