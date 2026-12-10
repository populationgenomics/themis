import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  test,
} from "bun:test";
import { create, toJson } from "@bufbuild/protobuf";
import {
  choose,
  click,
  findAll,
  input,
  install,
  MiniElement,
} from "@/components/minidom.test-support";
import { CreateAnalysisRequestSchema } from "@/models/workbench";
import { installBrowserState } from "./browser-state.test-support";

// The composer's form on the Project page, mounted for a deployment that offers two models: what
// its two pickers offer, and what a create request then states of the model and the effort level.

let dom: ReturnType<typeof install>;
let React: typeof import("react");
let createRoot: typeof import("react-dom/client").createRoot;
let ProjectViewContent: typeof import("./project-view").ProjectViewContent;
const unmounts: (() => void)[] = [];

beforeAll(async () => {
  dom = install();
  React = await import("react");
  ({ createRoot } = await import("react-dom/client"));
  ({ ProjectViewContent } = await import("./project-view"));
});

afterEach(() => {
  while (unmounts.length > 0) unmounts.pop()?.();
});

afterAll(() => {
  dom.uninstall();
});

const PROMPT = "Summarise the cohort.";

/** The form of a deployment that offers `model-a`, its default, and `model-b`. No test here turns
 *  to a family field, so the form is given nothing to read families through. */
async function mount() {
  const created: unknown[] = [];
  const edits = { told: 0 };
  const browser = installBrowserState(dom.document, "/project/ds-a");
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const root = createRoot(container as unknown as Element);
  unmounts.push(() => {
    React.act(() => root.unmount());
    dom.document.body.removeChild(container);
    browser.uninstall();
  });
  await React.act(async () =>
    root.render(
      <ProjectViewContent
        projectId="ds-a"
        userEmail="john.doe@example.org"
        listed={[]}
        openedOn="variantClassification"
        openedOnMine={false}
        caseAnalysisKickoffBody="Rank the candidate diagnoses."
        models={["model-a", "model-b"]}
        creating={false}
        refusal={null}
        onCreate={(request) =>
          created.push(
            toJson(
              CreateAnalysisRequestSchema,
              create(CreateAnalysisRequestSchema, request),
            ),
          )
        }
        onEdit={() => {
          edits.told += 1;
        }}
        reads={{
          listProjectFamilies: () => {
            throw new Error("this test lists no families");
          },
        }}
      />,
    ),
  );

  const one = (
    what: string,
    matches: (element: MiniElement) => boolean,
  ): MiniElement => {
    const found = findAll(
      container,
      (node) => node instanceof MiniElement && matches(node),
    ) as MiniElement[];
    if (found.length !== 1) {
      throw new Error(`the form has ${found.length} of: ${what}`);
    }
    return found[0];
  };
  const act = async (action: () => void): Promise<void> => {
    await React.act(async () => action());
  };
  const button = (text: string): MiniElement =>
    one(
      `button "${text}"`,
      (element) => element.tagName === "BUTTON" && element.textContent === text,
    );
  /** The picker under the label that reads `label` before the picker's own options. */
  const picker = (label: string): MiniElement =>
    one(
      `picker "${label}"`,
      (element) =>
        element.tagName === "SELECT" &&
        (element.parentNode?.textContent ?? "").startsWith(label),
    );

  return {
    /** Every create request the form made, as the wire carries it. */
    created,
    /** How often the form said that it no longer holds the request a refusal was about. */
    edits,
    /** What a picker offers, each option as it reads, in the order offered. */
    offered: (label: string): string[] =>
      picker(label).options.map((option) => option.textContent),
    /** Which option a picker shows, as it reads. */
    shown: (label: string): string | undefined =>
      picker(label).options.find(
        (option) => option.value === picker(label).value,
      )?.textContent,
    /** Choose the option of a picker that reads `text`. */
    pick: async (label: string, text: string) => {
      const option = picker(label).options.find(
        (offered) => offered.textContent === text,
      );
      if (option === undefined) {
        throw new Error(`the ${label} picker offers no "${text}"`);
      }
      await act(() => choose(container, picker(label), option.value));
    },
    /** Fill the free-form scenario's prompt in, which is all that scenario needs to create. */
    writeFreeForm: async () => {
      await act(() =>
        click(
          container,
          one(
            "scenario Free-form",
            (element) =>
              element.getAttribute("aria-pressed") !== null &&
              element.textContent.startsWith("Free-form"),
          ),
        ),
      );
      await act(() =>
        input(
          container,
          one(
            "prompt",
            (element) =>
              element.getAttribute("aria-label") === "Analysis prompt",
          ),
          PROMPT,
        ),
      );
    },
    create: () => act(() => click(container, button("Create"))),
  };
}

/** The create request of a free-form Analysis that states its prompt and nothing else. */
const BARE_REQUEST = {
  projectId: "ds-a",
  inputs: { freeForm: { prompt: PROMPT } },
};

describe("the composer's pickers of the model and the effort level", () => {
  test("the model picker offers the deployment's models, the default first and marked as the default", async () => {
    const form = await mount();
    expect(form.offered("Model")).toEqual(["model-a (default)", "model-b"]);
    expect(form.shown("Model")).toBe("model-a (default)");
  });

  test("the effort picker offers the default, which names no level, and then the five levels from the lowest", async () => {
    const form = await mount();
    expect(form.offered("Effort")).toEqual([
      "Default",
      "Low",
      "Medium",
      "High",
      "Extra high",
      "Max",
    ]);
    expect(form.shown("Effort")).toBe("Default");
  });

  test("a form whose pickers nobody touched creates with neither a model nor an effort level", async () => {
    const form = await mount();
    await form.writeFreeForm();
    await form.create();
    expect(form.created).toEqual([BARE_REQUEST]);
  });

  test("a picked model is sent by its id, with no effort level", async () => {
    const form = await mount();
    await form.writeFreeForm();
    await form.pick("Model", "model-b");
    await form.create();
    expect(form.created).toEqual([{ ...BARE_REQUEST, modelId: "model-b" }]);
  });

  test("a picked effort level is sent, with no model", async () => {
    const form = await mount();
    await form.writeFreeForm();
    await form.pick("Effort", "Extra high");
    await form.create();
    expect(form.created).toEqual([{ ...BARE_REQUEST, effort: "EFFORT_XHIGH" }]);
  });

  test("pickers put back on their default options send nothing, the default model's id included", async () => {
    const form = await mount();
    await form.writeFreeForm();
    await form.pick("Model", "model-b");
    await form.pick("Effort", "Low");
    await form.pick("Model", "model-a (default)");
    await form.pick("Effort", "Default");
    await form.create();
    expect(form.created).toEqual([BARE_REQUEST]);
  });

  test("what was picked is kept, shown and sent after the scenario is switched", async () => {
    const form = await mount();
    await form.pick("Model", "model-b");
    await form.pick("Effort", "Max");
    await form.writeFreeForm();
    expect([form.shown("Model"), form.shown("Effort")]).toEqual([
      "model-b",
      "Max",
    ]);
    await form.create();
    expect(form.created).toEqual([
      { ...BARE_REQUEST, modelId: "model-b", effort: "EFFORT_MAX" },
    ]);
  });

  test.each([
    ["Model", "model-b"],
    ["Effort", "High"],
  ])(
    "moving the %s picker says that the form no longer holds the request a refusal was about",
    async (label, option) => {
      const form = await mount();
      await form.pick(label, option);
      expect(form.edits.told).toBe(1);
    },
  );
});
