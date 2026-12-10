import { describe, expect, test } from "bun:test";
import { mineCookie, mineFromCookie, mineInCookies } from "./mine-preference";

describe("the preference for one's own Analyses, as a request states it", () => {
  test.each<[string, string | undefined, boolean]>([
    ["the value that says so", "1", true],
    ["the value that says not", "0", false],
    ["no cookie", undefined, false],
    ["a value this build did not write", "yes", false],
  ])("for %s", (_what, value, mine) => {
    expect(mineFromCookie(value)).toBe(mine);
  });
});

describe("the preference for one's own Analyses, as the browser holds it", () => {
  test.each<[string, string, boolean]>([
    ["among other cookies", "theme=dark; themis-my-analyses=1; a=b", true],
    ["set to not", "themis-my-analyses=0", false],
    ["with no cookie at all", "", false],
    // A cookie whose name only ends in the preference's is another cookie.
    ["beside a cookie of a longer name", "x-themis-my-analyses=1", false],
  ])("is read %s", (_what, cookies, mine) => {
    expect(mineInCookies(cookies)).toBe(mine);
  });
});

describe("the cookie that keeps the preference", () => {
  test.each([
    [true, "themis-my-analyses=1"],
    [false, "themis-my-analyses=0"],
  ])("states %s as the pair a request then carries", (mine, pair) => {
    expect(mineCookie(mine).split("; ")[0]).toBe(pair);
  });

  test("outlives the browser session, since the preference is kept across visits", () => {
    expect(mineCookie(true)).toMatch(/; Max-Age=[1-9]\d*(;|$)/);
  });
});
