import { describe, expect, test } from "bun:test";
import {
  hasSessionStorage,
  isMintedSessionId,
  mintedSessionId,
} from "./harness";

const UUID = "3f2a1b0c-9d8e-4f7a-b6c5-d4e3f2a1b0c9";

describe("a session id the web tier mints", () => {
  test("is one component of a git ref name", () => {
    expect(mintedSessionId(UUID)).toMatch(/^[A-Za-z0-9_-]+$/);
  });

  test("is recognised as minted", () => {
    expect(isMintedSessionId(mintedSessionId(UUID))).toBe(true);
  });

  test("names an Analysis whose conversation is in session storage", () => {
    expect(hasSessionStorage(mintedSessionId(UUID))).toBe(true);
  });

  test("is not made from a value that is no UUID", () => {
    expect(() => mintedSessionId("../refs/heads/main")).toThrow("not a UUID");
  });
});

describe("a session id of another form", () => {
  test.each([
    ["one that Anthropic's hosted service assigned", "sesn_01AbCdEf"],
    ["one of a run driven outside the workbench", "pi_7"],
  ])("%s names an Analysis without session storage", (_what, sessionId) => {
    expect(hasSessionStorage(sessionId)).toBe(false);
  });

  test("that is not recognised reads as one with session storage, so that a surprise fails a read", () => {
    expect(hasSessionStorage("unknown_123")).toBe(true);
  });

  test.each(["sesn_01AbCdEf", "pi_7", "unknown_123", "ths_short"])(
    "%s is not taken for one the web tier minted",
    (sessionId) => {
      expect(isMintedSessionId(sessionId)).toBe(false);
    },
  );
});
