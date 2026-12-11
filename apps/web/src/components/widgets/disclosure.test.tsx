import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  test,
} from "bun:test";
import {
  click,
  findAll,
  install,
  MiniElement,
} from "@/components/minidom.test-support";

// The expand motif as a person meets it: one button that says what it opens and whether that is
// open, a row that is a larger target for it, and controls inside the row that keep their own
// meaning.

let dom: ReturnType<typeof install>;
let React: typeof import("react");
let createRoot: typeof import("react-dom/client").createRoot;
const unmounts: (() => void)[] = [];
let DisclosureRow: typeof import("./disclosure").DisclosureRow;
let DisclosurePanel: typeof import("./disclosure").DisclosurePanel;

/** What the page's selection is, as the test sets it. */
let selection: { isCollapsed: boolean; anchorNode: unknown } | null = null;

beforeAll(async () => {
  dom = install();
  (globalThis as Record<string, unknown>).getSelection = () => selection;
  React = await import("react");
  ({ createRoot } = await import("react-dom/client"));
  ({ DisclosureRow, DisclosurePanel } = await import("./disclosure"));
});

afterEach(() => {
  while (unmounts.length > 0) unmounts.pop()?.();
});

afterAll(() => {
  delete (globalThis as Record<string, unknown>).getSelection;
  dom.uninstall();
});

/** A row over a panel, with a link inside the row, and how often that link was followed. */
function Example({
  followed,
}: {
  followed: { count: number };
}): React.ReactElement {
  const [open, setOpen] = React.useState(false);
  return (
    <div>
      <DisclosureRow
        open={open}
        onToggle={() => setOpen(!open)}
        label="TST32 evidence"
        controls="panel-1"
      >
        <span data-part="text">TST32</span>
        <button
          type="button"
          data-part="inner"
          onClick={() => {
            followed.count += 1;
          }}
        >
          <span data-part="inner-text">gnomAD</span>
        </button>
      </DisclosureRow>
      {open && <DisclosurePanel id="panel-1">the evidence</DisclosurePanel>}
    </div>
  );
}

async function mount(followed = { count: 0 }): Promise<MiniElement> {
  selection = null;
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const root = createRoot(container as unknown as Element);
  unmounts.push(() => {
    React.act(() => root.unmount());
    dom.document.body.removeChild(container);
  });
  await React.act(async () => root.render(<Example followed={followed} />));
  return container;
}

function one(page: MiniElement, attribute: string, value: string): MiniElement {
  const [found] = findAll(
    page,
    (node) =>
      node instanceof MiniElement && node.getAttribute(attribute) === value,
  );
  if (!(found instanceof MiniElement)) {
    throw new Error(`nothing with ${attribute}=${value}`);
  }
  return found;
}

const chevron = (page: MiniElement): MiniElement =>
  one(page, "data-disclosure", "TST32 evidence");

describe("a disclosure row", () => {
  test("has one button, named for what it opens, that says it is closed and names no panel yet", async () => {
    const page = await mount();
    const button = chevron(page);
    expect(button.tagName).toBe("BUTTON");
    expect(button.getAttribute("aria-label")).toBe("TST32 evidence");
    expect(button.getAttribute("aria-expanded")).toBe("false");
    expect(button.hasAttribute("aria-controls")).toBe(false);
  });

  test("opens its panel from the button, which then names the panel", async () => {
    const page = await mount();
    await React.act(async () => click(page, chevron(page)));
    expect(chevron(page).getAttribute("aria-expanded")).toBe("true");
    expect(chevron(page).getAttribute("aria-controls")).toBe("panel-1");
    expect(one(page, "id", "panel-1").textContent).toBe("the evidence");
  });

  test("closes again from the button", async () => {
    const page = await mount();
    await React.act(async () => click(page, chevron(page)));
    await React.act(async () => click(page, chevron(page)));
    expect(chevron(page).getAttribute("aria-expanded")).toBe("false");
  });

  test("opens on a click anywhere on the row's own content", async () => {
    const page = await mount();
    await React.act(async () => click(page, one(page, "data-part", "text")));
    expect(chevron(page).getAttribute("aria-expanded")).toBe("true");
  });

  test("leaves a click on a control inside the row to that control", async () => {
    const followed = { count: 0 };
    const page = await mount(followed);
    await React.act(async () =>
      click(page, one(page, "data-part", "inner-text")),
    );
    expect(followed.count).toBe(1);
    expect(chevron(page).getAttribute("aria-expanded")).toBe("false");
  });

  test("stays as it is when the click ended a selection of its text", async () => {
    const page = await mount();
    const text = one(page, "data-part", "text");
    selection = { isCollapsed: false, anchorNode: text.firstChild };
    await React.act(async () => click(page, text));
    expect(chevron(page).getAttribute("aria-expanded")).toBe("false");
  });
});
