import { afterAll, afterEach, beforeAll, expect, test } from "bun:test";
import {
  findAll,
  install,
  MiniElement,
} from "@/components/minidom.test-support";

// The landing page's one entry for the splice look-up page.

let dom: ReturnType<typeof install>;
let React: typeof import("react");
let createRoot: typeof import("react-dom/client").createRoot;
let SpliceLookupEntry: typeof import("./splice-lookup-entry").SpliceLookupEntry;
const unmounts: (() => void)[] = [];

beforeAll(async () => {
  dom = install();
  React = await import("react");
  ({ createRoot } = await import("react-dom/client"));
  ({ SpliceLookupEntry } = await import("./splice-lookup-entry"));
});

afterEach(() => {
  while (unmounts.length > 0) unmounts.pop()?.();
});

afterAll(() => {
  dom.uninstall();
});

test("is one link to the look-up page, titled, with one line that says what the page shows and no heading", async () => {
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const root = createRoot(container as unknown as Element);
  unmounts.push(() => {
    React.act(() => root.unmount());
    dom.document.body.removeChild(container);
  });
  await React.act(async () => root.render(<SpliceLookupEntry />));
  const elements = findAll(
    container,
    (node) => node instanceof MiniElement,
  ) as MiniElement[];
  const links = elements.filter((element) => element.tagName === "A");
  expect(links.map((link) => link.getAttribute("href"))).toEqual([
    "/lookups/splice",
  ]);
  expect(links[0].textContent).toBe(
    "Splice look-upLook up SpliceAI2, SpliceAI1, Pangolin and other scores for a variant.",
  );
  expect(
    elements.filter((element) => /^H[1-6]$/.test(element.tagName)),
  ).toHaveLength(0);
});
