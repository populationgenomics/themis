// Whether a person lists only their own Analyses on a Project's page, kept across visits as a
// cookie (docs/design/workbench-navigation.md, "The creator of an Analysis").

/** The cookie's name. */
export const MINE_COOKIE = "themis-my-analyses";

const ON = "1";
const OFF = "0";
const YEAR_S = 365 * 24 * 60 * 60;

/** The preference a request states, given the value of its `MINE_COOKIE` cookie. A request without
 *  the cookie, or with a value this build did not write, lists everybody's Analyses. */
export function mineFromCookie(value: string | undefined): boolean {
  return value === ON;
}

/** The preference the browser holds, given its `document.cookie`. */
export function mineInCookies(cookies: string): boolean {
  const name = `${MINE_COOKIE}=`;
  const held = cookies.split("; ").find((pair) => pair.startsWith(name));
  return mineFromCookie(held?.slice(name.length));
}

/** What to assign to `document.cookie` to keep the preference. */
export function mineCookie(mine: boolean): string {
  // `Path=/`: a browser matches a cookie's path against the URL its document was loaded at, not
  // the one a navigation inside the app has since given it, so a page reached from `/` would not
  // read back a cookie of a narrower path.
  return `${MINE_COOKIE}=${mine ? ON : OFF}; Path=/; Max-Age=${YEAR_S}; SameSite=Lax`;
}
