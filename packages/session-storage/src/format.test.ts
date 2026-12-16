import { expect, test } from "bun:test";
import piDurable from "@earendil-works/pi-durable/package.json";
import { PI_DURABLE_VERSION } from "./format";

test("the storage format stands for the installed version of Pi Durable", () => {
  expect(piDurable.version).toBe(PI_DURABLE_VERSION);
});
