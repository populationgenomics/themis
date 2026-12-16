import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  test,
} from "bun:test";
import { Code, ConnectError } from "@connectrpc/connect";
import { workbench } from "@/lib/rpc";
import {
  click,
  findAll,
  input,
  install,
  MiniElement,
} from "../minidom.test-support";

let dom: ReturnType<typeof install>;
let React: typeof import("react");
let createRoot: typeof import("react-dom/client").createRoot;
let QueryClient: typeof import("@tanstack/react-query").QueryClient;
let QueryClientProvider: typeof import("@tanstack/react-query").QueryClientProvider;
let SteerComposer: typeof import("./steer-composer").SteerComposer;
let useSteering: typeof import("./use-steering").useSteering;
const realSteer = workbench.steer;
const realInterrupt = workbench.interrupt;
const unmounts: (() => void)[] = [];

beforeAll(async () => {
  dom = install();
  React = await import("react");
  ({ createRoot } = await import("react-dom/client"));
  ({ QueryClient, QueryClientProvider } = await import(
    "@tanstack/react-query"
  ));
  ({ SteerComposer } = await import("./steer-composer"));
  ({ useSteering } = await import("./use-steering"));
});

afterEach(() => {
  workbench.steer = realSteer;
  workbench.interrupt = realInterrupt;
  while (unmounts.length > 0) unmounts.pop()?.();
});

afterAll(() => {
  dom.uninstall();
});

/** What each call of the steer rpc was sent. */
type Sent = { text: string; requestId: string };

/** Replace the steer rpc by one that records each request and answers as `answer` does. */
function steerAnswering(answer: (call: number) => Promise<void>): Sent[] {
  const sent: Sent[] = [];
  workbench.steer = (async (request: Sent) => {
    sent.push({ text: request.text, requestId: request.requestId });
    await answer(sent.length);
    return {};
  }) as unknown as typeof workbench.steer;
  return sent;
}

function SteerSurface({ ready }: { ready: boolean }) {
  const steering = useSteering("an_1", ready);
  return <SteerComposer steering={steering} />;
}

async function mountComposer(ready: boolean) {
  const client = new QueryClient();
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const root = createRoot(container as unknown as Element);
  unmounts.push(() => {
    React.act(() => root.unmount());
    dom.document.body.removeChild(container);
  });
  await React.act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <SteerSurface ready={ready} />
      </QueryClientProvider>,
    );
  });

  const byLabel = (ariaLabel: string): MiniElement => {
    const [found] = findAll(
      container,
      (node) =>
        node instanceof MiniElement &&
        node.getAttribute("aria-label") === ariaLabel,
    );
    if (!(found instanceof MiniElement)) {
      throw new Error(`no element labelled "${ariaLabel}"`);
    }
    return found;
  };

  const surface = {
    container,
    textarea: () => byLabel("Steer this analysis"),
    sendButton: () => byLabel("Send this turn"),
    stopButton: () => byLabel("Stop what the agent is doing"),
    alertText: () => {
      const [alert] = findAll(
        container,
        (node) =>
          node instanceof MiniElement && node.getAttribute("role") === "alert",
      );
      return alert?.textContent ?? null;
    },
    type: async (value: string) => {
      await React.act(async () =>
        input(container, byLabel("Steer this analysis"), value),
      );
    },
    send: async () => {
      await React.act(async () => click(container, surface.sendButton()));
    },
  };
  return surface;
}

describe("SteerComposer", () => {
  test("disables sending and stopping until the first poll resolves", async () => {
    const surface = await mountComposer(false);
    expect(surface.textarea().getAttribute("placeholder")).toBe(
      "Loading the conversation…",
    );
    expect(surface.sendButton().disabled).toBe(true);
    expect(surface.stopButton().disabled).toBe(true);
  });

  test("keeps Send disabled until the draft holds non-whitespace text", async () => {
    const surface = await mountComposer(true);
    await surface.type("   ");
    expect(surface.sendButton().disabled).toBe(true);

    await surface.type("Check PM2");
    expect(surface.sendButton().disabled).toBe(false);
  });

  test("sends the draft under a request id that is a UUID", async () => {
    const sent = steerAnswering(async () => {});
    const surface = await mountComposer(true);
    await surface.type("Check PM2");

    await surface.send();

    expect(sent.map((turn) => turn.text)).toEqual(["Check PM2"]);
    expect(sent[0].requestId).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/,
    );
  });

  test("clears the field once the send has returned", async () => {
    steerAnswering(async () => {});
    const surface = await mountComposer(true);
    await surface.type("Check PM2");

    await surface.send();

    expect(surface.textarea().value).toBe("");
  });

  test("keeps the text and takes no second send while a send is under way", async () => {
    let finish: () => void = () => {};
    const sent = steerAnswering(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    const surface = await mountComposer(true);
    await surface.type("Check PM2");

    await surface.send();
    await surface.send();

    expect(surface.textarea().value).toBe("Check PM2");
    expect(sent).toHaveLength(1);
    await React.act(async () => finish());
  });

  test.each([
    ["a ConnectError", new ConnectError("masked", Code.Internal), "masked"],
    ["a transport Error", new Error("Failed to fetch"), "Failed to fetch"],
  ])(
    "after a send that failed with %s, keeps the text and says the send was not confirmed",
    async (_label, failure, cause) => {
      steerAnswering(async () => {
        throw failure;
      });
      const surface = await mountComposer(true);
      await surface.type("Check PM2");

      await surface.send();

      expect(surface.textarea().value).toBe("Check PM2");
      expect(surface.alertText()).toContain(
        `The send was not confirmed (${cause}).`,
      );
    },
  );

  test("sends an unchanged text again under the same request id", async () => {
    const sent = steerAnswering(async (call) => {
      if (call === 1) throw new Error("Failed to fetch");
    });
    const surface = await mountComposer(true);
    await surface.type("Check PM2");
    await surface.send();

    await surface.send();

    expect(sent.map((turn) => turn.requestId)).toEqual([
      sent[0].requestId,
      sent[0].requestId,
    ]);
  });

  test("sends an edited text under a request id of its own", async () => {
    const sent = steerAnswering(async (call) => {
      if (call === 1) throw new Error("Failed to fetch");
    });
    const surface = await mountComposer(true);
    await surface.type("Check PM2");
    await surface.send();
    await surface.type("Check PM2 and BA1");

    await surface.send();

    expect(sent[1].requestId).not.toBe(sent[0].requestId);
  });

  test("sends a text that was typed over and restored under the same request id", async () => {
    const sent = steerAnswering(async (call) => {
      if (call === 1) throw new Error("Failed to fetch");
    });
    const surface = await mountComposer(true);
    await surface.type("Check PM2");
    await surface.send();
    await surface.type("Check PM2x");
    await surface.type("Check PM2");

    await surface.send();

    expect(sent[1].requestId).toBe(sent[0].requestId);
  });

  test("sends the same words under a new request id once the field was cleared in between", async () => {
    const sent = steerAnswering(async (call) => {
      if (call === 1) throw new Error("Failed to fetch");
    });
    const surface = await mountComposer(true);
    await surface.type("Continue.");
    await surface.send();
    await surface.type("");
    await surface.type("Continue.");

    await surface.send();

    expect(sent[1].requestId).not.toBe(sent[0].requestId);
  });

  test("reports a failed stop as one, and not as a failed send", async () => {
    workbench.interrupt = (async () => {
      throw new ConnectError("no route", Code.Unavailable);
    }) as typeof workbench.interrupt;
    const surface = await mountComposer(true);

    await React.act(async () => click(surface.container, surface.stopButton()));

    expect(surface.alertText()).toBe("Could not stop the agent: no route");
  });
});
