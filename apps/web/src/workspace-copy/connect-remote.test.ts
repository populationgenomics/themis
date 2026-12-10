import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import path from "node:path";
import { create } from "@bufbuild/protobuf";
import {
  Code,
  ConnectError,
  createClient,
  createRouterTransport,
} from "@connectrpc/connect";
import { createConnectTransport } from "@connectrpc/connect-web";
import { PublishIntentSchema } from "@/models/sheaf";
import { Workbench } from "@/models/workbench";
import { connectRemote, DEADLINES } from "./connect-remote";
import { COLLABORATIVE_BRANCH } from "./copy";
import { FixtureWorkspace, fixtureRemote } from "./fixture-remote.test-support";
import { directoryStorage, scratchDir } from "./git.test-support";
import { HydrationError } from "./hydrate";
import { memoryLocks } from "./locks.test-support";
import {
  DownloadDeniedError,
  DownloadError,
  PublishFaultError,
  PublishRefusedError,
  type Remote,
  StalePackListError,
  WorkspaceDamagedError,
} from "./remote";
import type { CopyRecord } from "./residency";
import { CopyService } from "./service";

// The relay passes four refusals through as the sheaf service's own codes; the browser has to tell
// them from a fault, after which the identical publish may be sent again, and from anything else.

function remotePublishing(publishWorkspace: () => never): Remote {
  const transport = createRouterTransport(({ service }) => {
    service(Workbench, { publishWorkspace });
  });
  return connectRemote(
    createClient(Workbench, transport),
    "an_7f3c",
    "http://localhost",
    DEADLINES,
  );
}

describe("a failed publish", () => {
  const publish = (remote: Remote) =>
    remote.publish(create(PublishIntentSchema, {}), new Uint8Array());

  test.each([
    [Code.Aborted, "raceLost"],
    [Code.FailedPrecondition, "branchMoved"],
    [Code.ResourceExhausted, "overCeiling"],
    [Code.InvalidArgument, "malformed"],
  ] as const)("code %s is the refusal %s", async (code, refusal) => {
    const error = await publish(
      remotePublishing(() => {
        throw new ConnectError("refused", code);
      }),
    ).catch((thrown: unknown) => thrown);
    expect(error).toBeInstanceOf(PublishRefusedError);
    expect((error as PublishRefusedError).refusal).toBe(refusal);
  });

  test.each([
    Code.Unknown,
    Code.Internal,
    Code.Unavailable,
    Code.DeadlineExceeded,
  ])("code %s leaves the outcome unknown", async (code) => {
    await expect(
      publish(
        remotePublishing(() => {
          throw new ConnectError("lost", code);
        }),
      ),
    ).rejects.toBeInstanceOf(PublishFaultError);
  });

  test("a network failure leaves the outcome unknown", async () => {
    const transport = createConnectTransport({
      baseUrl: "http://localhost/api/rpc",
      fetch: (async () => {
        throw new TypeError("Failed to fetch");
      }) as unknown as typeof globalThis.fetch,
    });
    const remote = connectRemote(
      createClient(Workbench, transport),
      "an_7f3c",
      "http://localhost",
      DEADLINES,
    );
    await expect(publish(remote)).rejects.toBeInstanceOf(PublishFaultError);
  });

  test.each([Code.NotFound, Code.Unauthenticated, Code.PermissionDenied])(
    "code %s is neither",
    async (code) => {
      const error = await publish(
        remotePublishing(() => {
          throw new ConnectError("no", code);
        }),
      ).catch((thrown: unknown) => thrown);
      expect(error).toBeInstanceOf(ConnectError);
      expect((error as ConnectError).code).toBe(code);
      expect(error).not.toBeInstanceOf(PublishRefusedError);
      expect(error).not.toBeInstanceOf(PublishFaultError);
      expect(error).not.toBeInstanceOf(WorkspaceDamagedError);
    },
  );
});

describe("a DATA_LOSS answer", () => {
  // Every relayed call answers the repository's damage the same way.
  const damaged = async (): Promise<never> => {
    throw new ConnectError("the stored document does not parse", Code.DataLoss);
  };
  const transport = createRouterTransport(({ service }) => {
    service(Workbench, {
      readWorkspaceRefDoc: damaged,
      listWorkspacePacks: damaged,
      publishWorkspace: damaged,
    });
  });
  const remote = connectRemote(
    createClient(Workbench, transport),
    "an_7f3c",
    "http://localhost",
    DEADLINES,
  );

  test.each([
    ["reading the document", () => remote.readRefDoc()],
    ["listing the packs", () => remote.listPacks()],
    [
      "publishing",
      () => remote.publish(create(PublishIntentSchema, {}), new Uint8Array()),
    ],
  ] as const)("to %s is a damaged repository", async (_call, call) => {
    await expect(call()).rejects.toBeInstanceOf(WorkspaceDamagedError);
  });
});

/** Deadlines a test can wait out. */
const QUICK = {
  rpcMs: {
    readRefDoc: 1_000,
    listPacks: 1_000,
    publish: 1_000,
  },
  stallMs: 50,
};

const PACK = "e".repeat(64);

/** A fetch whose body delivers `head` and then nothing, until the request is aborted. */
function stalling(head: Uint8Array): typeof fetch {
  return (async (_url: unknown, init?: RequestInit) =>
    new Response(
      new ReadableStream({
        start(controller) {
          controller.enqueue(head);
          init?.signal?.addEventListener("abort", () =>
            controller.error(new DOMException("aborted", "AbortError")),
          );
        },
      }),
    )) as unknown as typeof fetch;
}

describe("a pack download", () => {
  const client = {} as Parameters<typeof connectRemote>[0];
  const realFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = realFetch;
  });

  function answering(response: () => Response): void {
    globalThis.fetch = (async () => response()) as unknown as typeof fetch;
  }

  test("is asked of the workbench's pack route, by its Analysis and its id, with no redirect followed", async () => {
    const asked: { url: string; init: RequestInit | undefined }[] = [];
    globalThis.fetch = (async (url: URL | string, init?: RequestInit) => {
      asked.push({ url: String(url), init });
      return new Response(new Uint8Array([1, 2, 3]));
    }) as unknown as typeof fetch;
    const remote = connectRemote(
      client,
      "an_1",
      "https://themis.example",
      QUICK,
    );
    await remote.downloadPack(PACK, 3);
    expect(asked.map((request) => request.url)).toEqual([
      `https://themis.example/api/workspaces/an_1/packs/${PACK}`,
    ]);
    expect(asked[0].init?.redirect).toBe("error");
  });

  test("cut short partway through its body is a failed download", async () => {
    answering(
      () =>
        new Response(
          new ReadableStream({
            start(controller) {
              controller.enqueue(new Uint8Array([80, 65, 67, 75]));
              controller.error(new TypeError("network error"));
            },
          }),
        ),
    );
    const remote = connectRemote(client, "an_1", "http://localhost", QUICK);
    await expect(remote.downloadPack(PACK, 4)).rejects.toBeInstanceOf(
      DownloadError,
    );
  });

  test.each([500, 502, 503])(
    "answered %i is a failed download",
    async (status) => {
      answering(() => new Response("failed", { status }));
      const remote = connectRemote(client, "an_1", "http://localhost", QUICK);
      await expect(remote.downloadPack(PACK, 4)).rejects.toBeInstanceOf(
        DownloadError,
      );
    },
  );

  test("answered 404 is a pack that is not there to fetch", async () => {
    answering(() => new Response("not found", { status: 404 }));
    const remote = connectRemote(client, "an_1", "http://localhost", QUICK);
    await expect(remote.downloadPack(PACK, 4)).rejects.toBeInstanceOf(
      StalePackListError,
    );
  });

  test.each([401, 403])("answered %i is a denied download", async (status) => {
    answering(() => new Response("denied", { status }));
    const remote = connectRemote(client, "an_1", "http://localhost", QUICK);
    await expect(remote.downloadPack(PACK, 4)).rejects.toBeInstanceOf(
      DownloadDeniedError,
    );
  });

  test.each([401, 404, 500])(
    "answered %i has its unread body cancelled",
    async (status) => {
      let cancelled = false;
      answering(
        () =>
          new Response(
            new ReadableStream({
              start(controller) {
                controller.enqueue(new Uint8Array([123, 125]));
              },
              cancel() {
                cancelled = true;
              },
            }),
            { status },
          ),
      );
      const remote = connectRemote(client, "an_1", "http://localhost", QUICK);
      await expect(remote.downloadPack(PACK, 4)).rejects.toBeInstanceOf(Error);
      expect(cancelled).toBe(true);
    },
  );

  test("that never connects is a failed download", async () => {
    globalThis.fetch = (async () => {
      throw new TypeError("Failed to fetch");
    }) as unknown as typeof fetch;
    const remote = connectRemote(client, "an_1", "http://localhost", QUICK);
    await expect(remote.downloadPack(PACK, 4)).rejects.toBeInstanceOf(
      DownloadError,
    );
  });

  test("delivered whole is its bytes", async () => {
    answering(() => new Response(new Uint8Array([1, 2, 3])));
    const remote = connectRemote(client, "an_1", "http://localhost", QUICK);
    expect(await remote.downloadPack(PACK, 3)).toEqual(
      new Uint8Array([1, 2, 3]),
    );
  });

  test.each([
    ["longer", 2],
    ["shorter", 5],
  ])(
    "whose body is %s than its listing declared is a failed download",
    async (_case, size) => {
      answering(() => new Response(new Uint8Array([1, 2, 3])));
      const remote = connectRemote(client, "an_1", "http://localhost", QUICK);
      await expect(remote.downloadPack(PACK, size)).rejects.toThrow(/declared/);
    },
  );

  test("that stalls partway is a failed download once the watchdog fires", async () => {
    globalThis.fetch = stalling(new Uint8Array([80, 65, 67, 75]));
    const remote = connectRemote(client, "an_1", "http://localhost", QUICK);
    const started = Date.now();
    await expect(remote.downloadPack(PACK, 8)).rejects.toThrow(/stalled/);
    expect(Date.now() - started).toBeLessThan(2_000);
  });
});

describe("a sync whose pack download fails", () => {
  const realFetch = globalThis.fetch;
  let scratch: ReturnType<typeof scratchDir>;

  beforeEach(() => {
    scratch = scratchDir("failing-download");
  });

  afterEach(() => {
    globalThis.fetch = realFetch;
    scratch.remove();
  });

  /** A copy service over the Connect remote, whose rpcs the fixture store answers and whose pack
   *  downloads go to `globalThis.fetch`; and the tip of the one-pack repository it syncs to. */
  async function oneDocument() {
    const store = new FixtureWorkspace();
    store.seedAgentHistory("an_1", ["# v1\n"], new Date(1_727_163_000_000));
    const fixture = fixtureRemote(store, "an_1");
    const client = {
      readWorkspaceRefDoc: () => fixture.readRefDoc(),
      listWorkspacePacks: async () => ({ packs: await fixture.listPacks() }),
    } as unknown as Parameters<typeof connectRemote>[0];
    const records = new Map<string, CopyRecord>();
    const copies = new CopyService({
      checkEdit: () => {},
      storage: {
        open: async (id) => directoryStorage(path.join(scratch.dir, id)),
        remove: async () => {},
        list: async () => [],
      },
      remote: (id) => connectRemote(client, id, "http://localhost", QUICK),
      ledger: {
        list: async () => [...records.values()],
        get: async (id) => records.get(id),
        put: async (record) => {
          records.set(record.analysisId, record);
        },
        remove: async (id) => {
          records.delete(id);
        },
      },
      locks: memoryLocks(),
    });
    const snapshot = await fixture.readRefDoc();
    const target = snapshot.document?.refs[COLLABORATIVE_BRANCH]?.target;
    if (target?.case !== "oid") throw new Error("no tip");
    fixture.calls.readRefDoc = 0;
    return { copies, fixture, tip: target.value };
  }

  /** A fetch that answers every request with `status`, and how many requests it has answered. */
  function answeringEvery(status: number): { asked: number } {
    const answered = { asked: 0 };
    globalThis.fetch = (async () => {
      answered.asked += 1;
      return new Response("no pack", { status });
    }) as unknown as typeof fetch;
    return answered;
  }

  test("a stall fails the sync and releases the copy's lock, so the next sync runs", async () => {
    const { copies, fixture, tip } = await oneDocument();

    globalThis.fetch = stalling(new Uint8Array([80]));
    await expect(copies.sync("an_1", tip)).rejects.toThrow(HydrationError);

    globalThis.fetch = (async (url: URL | string) =>
      new Response(
        await fixture.store.readPack(
          fixture.analysis,
          String(url).split("/").at(-1) ?? "",
          new AbortController().signal,
        ),
      )) as unknown as typeof fetch;
    await copies.sync("an_1", tip);
    expect(await copies.readDocument("an_1", tip)).toBe("# v1\n");
  });

  test.each([401, 403])(
    "a pack answered %i is asked for once, and the document is read once",
    async (status) => {
      const { copies, fixture, tip } = await oneDocument();
      const answered = answeringEvery(status);

      await expect(copies.sync("an_1", tip)).rejects.toBeInstanceOf(
        DownloadDeniedError,
      );

      expect(answered.asked).toBe(1);
      expect(fixture.calls.readRefDoc).toBe(1);
    },
  );

  test("a pack answered 404 is asked for once for each read of the document", async () => {
    const { copies, fixture, tip } = await oneDocument();
    const answered = answeringEvery(404);

    await expect(copies.sync("an_1", tip)).rejects.toThrow(HydrationError);

    expect(fixture.calls.readRefDoc).toBeGreaterThan(1);
    expect(answered.asked).toBe(fixture.calls.readRefDoc);
  });
});
