import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  test,
} from "bun:test";
import { create, type MessageInitShape } from "@bufbuild/protobuf";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, createElement, useEffect } from "react";
import { install } from "@/components/minidom.test-support";
import type { Conversation, PolledAnalysis } from "@/lib/conversation";
import { workbench } from "@/lib/rpc";
import {
  PollResponseSchema,
  SubAgentStatus,
  ThreadResponseSchema,
} from "@/models/workbench";
import { workspaceCopy } from "@/workspace-copy/client";
import { WORKSPACE_DAMAGED } from "@/workspace-copy/protocol";
import { DownloadDeniedError } from "@/workspace-copy/remote";
import {
  type DocumentRead,
  resetWorkspaceReads,
  threadReadInterval,
  usePoll,
  useThread,
  useWorkspaceDocument,
  useWorkspaceFile,
  useWorkspaceHistory,
} from "./queries";

// Workspace-copy reads driven through the exported hooks under `QueryClientProvider`: retryable
// transport/worker failures retry up to three times, definitive repository damage stops immediately,
// and `resetWorkspaceReads` drops every workspace query hook's cache entry for the named Analysis
// without touching another Analysis's.

const COMMIT = "9e27".padEnd(40, "0");
const realSync = workspaceCopy.sync;
const realReadDocument = workspaceCopy.readDocument;
const realHistory = workspaceCopy.history;
const realReadFile = workspaceCopy.readFile;
let dom: ReturnType<typeof install>;
let createRoot: typeof import("react-dom/client").createRoot;

beforeAll(async () => {
  dom = install();
  ({ createRoot } = await import("react-dom/client"));
});

afterEach(() => {
  workspaceCopy.sync = realSync;
  workspaceCopy.readDocument = realReadDocument;
  workspaceCopy.history = realHistory;
  workspaceCopy.readFile = realReadFile;
});

afterAll(async () => {
  // TanStack Query hands React a query's change on a zero timer, which an unmount does not cancel.
  await new Promise((resolve) => setTimeout(resolve, 0));
  dom.uninstall();
});

const named = (name: string) => Object.assign(new Error(name), { name });

interface DocumentProbeProps {
  docKey: {
    analysisId: string;
    tip: string;
    commit: string;
    pinned: boolean;
  };
  onSettle: (
    outcome: { ok: true; data: DocumentRead } | { ok: false; error: unknown },
  ) => void;
}

function DocumentProbe({ docKey, onSettle }: DocumentProbeProps) {
  const query = useWorkspaceDocument(docKey);
  useEffect(() => {
    if (query.isSuccess) {
      onSettle({ ok: true, data: query.data });
    } else if (query.isError) {
      onSettle({ ok: false, error: query.error });
    }
  }, [query.isSuccess, query.isError, query.data, query.error, onSettle]);
  return null;
}

async function readWorkspaceDocument(docKey: {
  analysisId: string;
  tip: string;
  commit: string;
  pinned: boolean;
}): Promise<DocumentRead> {
  const client = new QueryClient({
    defaultOptions: { queries: { retryDelay: 0 } },
  });
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const root = createRoot(container as unknown as Element);

  try {
    return await new Promise<DocumentRead>((resolve, reject) => {
      let settled = false;
      const onSettle: DocumentProbeProps["onSettle"] = (outcome) => {
        if (settled) return;
        settled = true;
        if (outcome.ok) resolve(outcome.data);
        else reject(outcome.error);
      };
      root.render(
        createElement(
          QueryClientProvider,
          { client },
          createElement(DocumentProbe, { docKey, onSettle }),
        ),
      );
    });
  } finally {
    await act(async () => {
      root.unmount();
    });
    client.clear();
  }
}

function AllWorkspaceReadsProbe({
  analysisId,
  onReady,
}: {
  analysisId: string;
  onReady: () => void;
}) {
  const doc = useWorkspaceDocument({
    analysisId,
    tip: COMMIT,
    commit: COMMIT,
    pinned: false,
  });
  const history = useWorkspaceHistory({ analysisId, tip: COMMIT });
  const file = useWorkspaceFile({
    analysisId,
    tip: COMMIT,
    commit: COMMIT,
    path: "assets/c.binpb",
  });
  useEffect(() => {
    if (doc.isSuccess && history.isSuccess && file.isSuccess) {
      onReady();
    }
  }, [doc.isSuccess, history.isSuccess, file.isSuccess, onReady]);
  return null;
}

async function hydrateAllReads(
  client: QueryClient,
  analysisId: string,
): Promise<void> {
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const root = createRoot(container as unknown as Element);
  try {
    await new Promise<void>((resolve) => {
      let done = false;
      root.render(
        createElement(
          QueryClientProvider,
          { client },
          createElement(AllWorkspaceReadsProbe, {
            analysisId,
            onReady: () => {
              if (!done) {
                done = true;
                resolve();
              }
            },
          }),
        ),
      );
    });
  } finally {
    await act(async () => {
      root.unmount();
    });
  }
}

describe("useWorkspaceDocument", () => {
  test("retries after a transient relay failure and resolves when the next read succeeds", async () => {
    let attempts = 0;
    workspaceCopy.sync = async () => {
      attempts += 1;
      if (attempts === 1) throw named("ConnectError");
    };
    workspaceCopy.readDocument = async () => "# Findings\n";

    const read = await readWorkspaceDocument({
      analysisId: "an_1",
      tip: COMMIT,
      commit: COMMIT,
      pinned: false,
    });

    expect(attempts).toBe(2);
    expect(read).toEqual({
      commit: COMMIT,
      value: "# Findings\n",
      pinned: false,
    });
  });

  test("stops retrying a transient failure after three retries", async () => {
    let attempts = 0;
    workspaceCopy.sync = async () => {
      attempts += 1;
      throw named("ConnectError");
    };

    await expect(
      readWorkspaceDocument({
        analysisId: "an_1",
        tip: COMMIT,
        commit: COMMIT,
        pinned: false,
      }),
    ).rejects.toThrow("ConnectError");
    expect(attempts).toBe(4);
  });

  test("never retries a damaged repository", async () => {
    let attempts = 0;
    workspaceCopy.sync = async () => {
      attempts += 1;
      throw named(WORKSPACE_DAMAGED);
    };

    await expect(
      readWorkspaceDocument({
        analysisId: "an_1",
        tip: COMMIT,
        commit: COMMIT,
        pinned: false,
      }),
    ).rejects.toThrow(WORKSPACE_DAMAGED);
    expect(attempts).toBe(1);
  });

  test("never retries a download the pack route denied", async () => {
    let attempts = 0;
    workspaceCopy.sync = async () => {
      attempts += 1;
      // As the worker's failure reaches a window: an error carrying the name of the one raised.
      throw named(new DownloadDeniedError("denied with 403").name);
    };

    await expect(
      readWorkspaceDocument({
        analysisId: "an_1",
        tip: COMMIT,
        commit: COMMIT,
        pinned: false,
      }),
    ).rejects.toThrow("DownloadDeniedError");
    expect(attempts).toBe(1);
  });
});

describe("resetWorkspaceReads", () => {
  test("clears every workspace query hook's cached data for the named Analysis only", async () => {
    workspaceCopy.sync = async () => {};
    workspaceCopy.readDocument = async () => "# Doc\n";
    workspaceCopy.history = async () => [];
    workspaceCopy.readFile = async () => null;

    const client = new QueryClient();
    await hydrateAllReads(client, "an_1");
    await hydrateAllReads(client, "an_2");

    await resetWorkspaceReads(client, "an_1");

    const queriesFor = (analysisId: string) =>
      client
        .getQueryCache()
        .getAll()
        .filter((query) => query.queryKey[1] === analysisId);

    expect(queriesFor("an_1")).toHaveLength(3);
    expect(
      queriesFor("an_1").every((query) => query.state.data === undefined),
    ).toBe(true);
    expect(queriesFor("an_2")).toHaveLength(3);
    expect(
      queriesFor("an_2").every((query) => query.state.data !== undefined),
    ).toBe(true);
  });
});

function PollProbe() {
  usePoll("an_1");
  return null;
}

/** Mount `usePoll` for `an_1` over a poll rpc that answers each tick with the next of `answers`,
 *  an error among them failing that tick. `requests` is the cursor each tick sent, and `held` what
 *  the hook holds now. `tick` runs one more tick. */
async function polling(answers: (PollInit | Error)[]) {
  const requests: (bigint | undefined)[] = [];
  workbench.poll = (async (request: { cursor?: bigint }) => {
    requests.push(request.cursor);
    const answer = answers[requests.length - 1];
    if (answer === undefined)
      throw new Error("no answer scripted for the tick");
    if (answer instanceof Error) throw answer;
    return create(PollResponseSchema, answer);
  }) as unknown as typeof workbench.poll;
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const root = createRoot(container as unknown as Element);
  await act(async () => {
    root.render(
      createElement(QueryClientProvider, { client }, createElement(PollProbe)),
    );
  });
  return {
    requests,
    held: () => client.getQueryData<PolledAnalysis>(["poll", "an_1"]),
    tick: () =>
      act(async () => {
        await client.refetchQueries({ queryKey: ["poll", "an_1"] });
      }),
    unmount: async () => {
      await act(async () => root.unmount());
      client.clear();
    },
  };
}

/** Wait until `reached` holds, for up to five seconds. */
async function until(reached: () => boolean): Promise<void> {
  const deadline = Date.now() + 5_000;
  while (!reached()) {
    if (Date.now() > deadline) throw new Error("the awaited state never came");
    await new Promise((resolve) => setTimeout(resolve, 1));
  }
}

type PollInit = MessageInitShape<typeof PollResponseSchema>;

const narrated = (id: string, text: string) => ({
  id,
  kind: { case: "assistant" as const, value: { text } },
});

describe("usePoll", () => {
  const realPoll = workbench.poll;
  afterEach(() => {
    workbench.poll = realPoll;
  });

  test("sends no cursor on a tab's first tick, and then the cursor of the reply before", async () => {
    const poll = await polling([
      { events: [narrated("11.0", "Starting.")], cursor: BigInt(11) },
      { cursor: BigInt(11) },
    ]);

    await poll.tick();

    expect(poll.requests).toEqual([undefined, BigInt(11)]);
    await poll.unmount();
  });

  test("appends a tick's lines to those of the ticks before", async () => {
    const poll = await polling([
      { events: [narrated("11.0", "Starting.")], cursor: BigInt(11) },
      { events: [narrated("14.0", "Done.")], cursor: BigInt(14) },
    ]);

    await poll.tick();

    expect(poll.held()?.conversation.lines.map((line) => line.id)).toEqual([
      "11.0",
      "14.0",
    ]);
    await poll.unmount();
  });

  test("reads on at once, from each reply's cursor, while a reply says that entries follow", async () => {
    const poll = await polling([
      {
        events: [narrated("11.0", "Starting.")],
        cursor: BigInt(11),
        moreEntries: true,
      },
      {
        events: [narrated("14.0", "Reading.")],
        cursor: BigInt(14),
        moreEntries: true,
      },
      { events: [narrated("17.0", "Done.")], cursor: BigInt(17) },
    ]);

    // No tick is asked for: each page starts the next read.
    await act(async () => {
      await until(() => poll.requests.length === 3);
    });
    await act(async () => {
      await until(() => poll.held()?.conversation.moreEntries === false);
    });

    expect(poll.requests).toEqual([undefined, BigInt(11), BigInt(14)]);
    expect(poll.held()?.conversation.lines.map((line) => line.id)).toEqual([
      "11.0",
      "14.0",
      "17.0",
    ]);
    await poll.unmount();
  });

  test("keeps its lines after a tick that failed", async () => {
    const poll = await polling([
      { events: [narrated("11.0", "Starting.")], cursor: BigInt(11) },
      new Error("Failed to fetch"),
    ]);

    await poll.tick();

    expect(poll.held()?.conversation.lines.map((line) => line.id)).toEqual([
      "11.0",
    ]);
    await poll.unmount();
  });

  test("asks again from the same cursor after a tick that failed", async () => {
    const poll = await polling([
      { events: [narrated("11.0", "Starting.")], cursor: BigInt(11) },
      new Error("Failed to fetch"),
      { events: [narrated("14.0", "Done.")], cursor: BigInt(14) },
    ]);
    await poll.tick();

    await poll.tick();

    expect(poll.requests).toEqual([undefined, BigInt(11), BigInt(11)]);
    await poll.unmount();
  });
});

function ThreadProbe({ answer }: { answer: string | undefined }) {
  useThread("an_1", "16", SubAgentStatus.IDLE, answer, true);
  return null;
}

describe("useThread", () => {
  const realGetThread = workbench.getThread;
  afterEach(() => {
    workbench.getThread = realGetThread;
  });

  test("reads an expanded idle sub-agent's stream again, from its cursor, when its answer changes", async () => {
    const requests: (bigint | undefined)[] = [];
    workbench.getThread = (async (request: { cursor?: bigint }) => {
      requests.push(request.cursor);
      return create(ThreadResponseSchema, { cursor: BigInt(28), live: {} });
    }) as unknown as typeof workbench.getThread;
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const container = dom.document.createElement("div");
    dom.document.body.appendChild(container);
    const root = createRoot(container as unknown as Element);
    const render = (answer: string | undefined) =>
      act(async () => {
        root.render(
          createElement(
            QueryClientProvider,
            { client },
            createElement(ThreadProbe, { answer }),
          ),
        );
      });
    await render("Two findings.");

    await render("Three, in fact.");

    expect(requests).toEqual([undefined, BigInt(28)]);
    await act(async () => root.unmount());
    client.clear();
  });

  test("reads on at once, from each reply's cursor, while a reply says that entries follow", async () => {
    const requests: (bigint | undefined)[] = [];
    const replies = [
      {
        events: [narrated("21.0", "Reading.")],
        cursor: BigInt(21),
        moreEntries: true,
      },
      { events: [narrated("24.0", "Two findings.")], cursor: BigInt(24) },
    ];
    workbench.getThread = (async (request: { cursor?: bigint }) => {
      requests.push(request.cursor);
      const reply = replies[requests.length - 1];
      if (reply === undefined)
        throw new Error("no reply scripted for the read");
      return create(ThreadResponseSchema, { ...reply, live: {} });
    }) as unknown as typeof workbench.getThread;
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const container = dom.document.createElement("div");
    dom.document.body.appendChild(container);
    const root = createRoot(container as unknown as Element);
    await act(async () => {
      root.render(
        createElement(
          QueryClientProvider,
          { client },
          createElement(ThreadProbe, { answer: "Two findings." }),
        ),
      );
    });
    const held = () =>
      client.getQueryData<Conversation>(["thread", "an_1", "16"]);

    // The card does not change: the first page starts the second read.
    await act(async () => {
      await until(() => held()?.moreEntries === false);
    });

    expect(requests).toEqual([undefined, BigInt(21)]);
    expect(held()?.lines.map((line) => line.id)).toEqual(["21.0", "24.0"]);
    await act(async () => root.unmount());
    client.clear();
  });

  // The query library runs no interval outside a browser, so the interval's rule is tested by
  // itself: it is what brings the entries that follow after a read of them failed.
  test.each([
    [SubAgentStatus.RUNNING, false, 2500],
    [SubAgentStatus.IDLE, true, 2500],
    [SubAgentStatus.IDLE, false, false],
    [SubAgentStatus.IDLE, undefined, false],
  ] as const)(
    "a card of status %d whose held conversation says %p of further entries is read again every %p ms",
    (status, moreEntries, interval) => {
      expect(threadReadInterval(status, moreEntries)).toBe(interval);
    },
  );

  test("reads again after a read that was under way when the sub-agent's answer changed", async () => {
    // The first read is held open: it began before the change, so it can lack the end of the run.
    let answerFirst: () => void = () => {};
    let secondAsked: () => void = () => {};
    const second = new Promise<void>((resolve) => {
      secondAsked = resolve;
    });
    let asked = 0;
    workbench.getThread = (async () => {
      asked += 1;
      if (asked === 1) {
        await new Promise<void>((resolve) => {
          answerFirst = resolve;
        });
      } else {
        secondAsked();
      }
      return create(ThreadResponseSchema, { cursor: BigInt(28), live: {} });
    }) as unknown as typeof workbench.getThread;
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const container = dom.document.createElement("div");
    dom.document.body.appendChild(container);
    const root = createRoot(container as unknown as Element);
    const render = (answer: string | undefined) =>
      act(async () => {
        root.render(
          createElement(
            QueryClientProvider,
            { client },
            createElement(ThreadProbe, { answer }),
          ),
        );
      });
    await render(undefined);
    await render("Two findings.");

    await act(async () => answerFirst());
    await second;

    expect(asked).toBe(2);
    await act(async () => root.unmount());
    client.clear();
  });
});
