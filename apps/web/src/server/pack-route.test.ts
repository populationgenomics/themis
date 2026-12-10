import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { createHash } from "node:crypto";
import { inspect } from "node:util";
import { create } from "@bufbuild/protobuf";
import {
  Code,
  ConnectError,
  createClient,
  createRouterTransport,
  type ServiceImpl,
} from "@connectrpc/connect";
import {
  GET as getPack,
  HEAD as headPack,
} from "@/app/api/workspaces/[analysisId]/packs/[packId]/route";
import {
  GetAccessResponseSchema,
  ProjectGrantSchema,
  Role,
} from "@/gen/themis/rpc/auth_pb";
import { SHEAF_DEADLINES_MS } from "@/lib/workspace-deadlines";
import { packPath } from "@/lib/workspace-packs";
import { Sheaf } from "@/models/sheaf";
import type { Analysis } from "@/models/workbench";
import { createAnalysisPorts } from "@/server/adapters/fixture";
import {
  FIXTURE_PROJECT,
  SECOND_FIXTURE_PROJECT,
} from "@/server/adapters/fixture/access";
import { LiveWorkspace } from "@/server/adapters/live/workspace";
import { buildGate, type Gate } from "@/server/admission";
import { UnauthenticatedError } from "@/server/errors";
import type { AnalysisPorts, WorkspaceRepository } from "@/server/ports";

// The pack route on the fixture backend, over repositories the tests seed: who is streamed which
// pack, with which headers, and what everyone else is answered; and over the live workspace
// adapter and a sheaf service the tests script, for what a failed relay is answered and logged
// as. Here and not beside the route because it seeds the fixture's adapters, which nothing under
// `src/app` may import.

interface Composition {
  analysisPorts?: AnalysisPorts;
}

interface Globals {
  __themisGate?: Gate;
  __themisComposition?: Composition;
}

const globals = globalThis as typeof globalThis & Globals;
let savedBackend: string | undefined;
let savedGate: Gate | undefined;
let savedComposition: Composition | undefined;
let ports: AnalysisPorts;

beforeEach(() => {
  savedBackend = process.env.THEMIS_BACKEND;
  savedGate = globals.__themisGate;
  savedComposition = globals.__themisComposition;
  process.env.THEMIS_BACKEND = "fixture";
  globals.__themisGate = buildGate({ THEMIS_BACKEND: "fixture" });
  ports = createAnalysisPorts();
  globals.__themisComposition = { analysisPorts: ports };
});

afterEach(() => {
  if (savedBackend === undefined) delete process.env.THEMIS_BACKEND;
  else process.env.THEMIS_BACKEND = savedBackend;
  globals.__themisGate = savedGate;
  globals.__themisComposition = savedComposition;
});

const NEVER = new AbortController().signal;

const NOT_FOUND = {
  error: { code: "not_found", message: "resource not found" },
};

/** An Analysis in the first fixture Project whose repository holds one document. */
function seededAnalysis(title: string): Analysis {
  if (ports.documents === null) throw new Error("the fixture seeds documents");
  return ports.documents.seedDocument(
    FIXTURE_PROJECT,
    title,
    { "document.md": `# ${title}\n` },
    null,
  );
}

/** The id of the first pack `analysis`'s repository lists. */
async function firstPack(analysis: Analysis): Promise<string> {
  const { packs } = await ports.workspace.listPacks(analysis, NEVER);
  if (packs.length === 0) throw new Error(`${analysis.id} lists no pack`);
  return packs[0].packId;
}

function pack(
  analysisId: string,
  packId: string,
  headers: Record<string, string> = {},
  signal?: AbortSignal,
): Promise<Response> {
  return getPack(
    new Request(`https://themis.example${packPath(analysisId, packId)}`, {
      headers,
      signal,
    }),
    { params: Promise.resolve({ analysisId, packId }) },
  );
}

function admitToSecondProjectOnly(): void {
  const base = buildGate({ THEMIS_BACKEND: "fixture" });
  globals.__themisGate = {
    identity: base.identity,
    access: {
      async getAccess() {
        return create(GetAccessResponseSchema, {
          projects: [
            create(ProjectGrantSchema, {
              id: SECOND_FIXTURE_PROJECT,
              roles: [Role.CURATOR],
            }),
          ],
        });
      },
    },
  };
}

describe("GET /api/workspaces/[analysisId]/packs/[packId]", () => {
  test("a member of the Analysis's Project is streamed the pack the id names", async () => {
    const analysis = seededAnalysis("A document");
    const packId = await firstPack(analysis);
    const res = await pack(analysis.id, packId);
    expect(res.status).toBe(200);
    const bytes = new Uint8Array(await res.arrayBuffer());
    expect(createHash("sha256").update(bytes).digest("hex")).toBe(packId);
  });

  test("the answer is a pack no cache may keep, with no length stated", async () => {
    const analysis = seededAnalysis("A document");
    const res = await pack(analysis.id, await firstPack(analysis));
    expect(res.headers.get("cache-control")).toBe("private, no-store");
    expect(res.headers.get("content-type")).toBe(
      "application/x-git-packed-objects",
    );
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    expect(res.headers.get("content-length")).toBeNull();
  });

  test("a request that names a range is streamed the whole pack", async () => {
    const analysis = seededAnalysis("A document");
    const packId = await firstPack(analysis);
    const res = await pack(analysis.id, packId, { range: "bytes=0-3" });
    expect(res.status).toBe(200);
    expect(res.headers.get("content-range")).toBeNull();
    expect(res.headers.get("accept-ranges")).toBeNull();
    const bytes = new Uint8Array(await res.arrayBuffer());
    expect(createHash("sha256").update(bytes).digest("hex")).toBe(packId);
  });

  test("a HEAD is refused 405, and no pack is read", () => {
    const read: string[] = [];
    const workspace: WorkspaceRepository = Object.assign(
      Object.create(ports.workspace),
      {
        readPack: async (_analysis: Analysis, packId: string) => {
          read.push(packId);
          throw new Error("a HEAD read a pack");
        },
      },
    );
    globals.__themisComposition = { analysisPorts: { ...ports, workspace } };

    const res = headPack();

    expect(res.status).toBe(405);
    expect(res.headers.get("allow")).toBe("GET");
    expect(read).toEqual([]);
  });

  test("a caller outside the Analysis's Project is answered not found", async () => {
    const analysis = seededAnalysis("A document");
    const packId = await firstPack(analysis);
    admitToSecondProjectOnly();
    const res = await pack(analysis.id, packId);
    expect(res.status).toBe(404);
    expect(await res.json()).toEqual(NOT_FOUND);
  });

  test("an Analysis that does not exist is answered as one outside the caller's Projects is", async () => {
    const res = await pack("an_absent", "a".repeat(64));
    expect(res.status).toBe(404);
    expect(await res.json()).toEqual(NOT_FOUND);
  });

  test("a pack the Analysis's repository does not hold is not found", async () => {
    const analysis = seededAnalysis("A document");
    const res = await pack(analysis.id, "a".repeat(64));
    expect(res.status).toBe(404);
    expect(await res.json()).toEqual(NOT_FOUND);
  });

  test("a pack of another Analysis's repository is not found", async () => {
    const mine = seededAnalysis("A document");
    const theirs = seededAnalysis("Another document");
    const res = await pack(mine.id, await firstPack(theirs));
    expect(res.status).toBe(404);
    expect(await res.json()).toEqual(NOT_FOUND);
  });

  test("a request with no verifiable credential is refused 401", async () => {
    const analysis = seededAnalysis("A document");
    const packId = await firstPack(analysis);
    const base = buildGate({ THEMIS_BACKEND: "fixture" });
    globals.__themisGate = {
      identity: {
        async authenticate() {
          throw new UnauthenticatedError("no IAP assertion");
        },
      },
      access: base.access,
    };
    const res = await pack(analysis.id, packId);
    expect(res.status).toBe(401);
  });
});

/** What the console was called with while `act` ran, one string per call, and what `act`
 *  answered: `info` holds the calls of `console.info`, and `failures` those of `console.warn` and
 *  `console.error`, in the order they were made. */
async function logged(
  act: () => Promise<Response>,
): Promise<{ res: Response; info: string[]; failures: string[] }> {
  const info: string[] = [];
  const failures: string[] = [];
  const wasInfo = console.info;
  const wasWarn = console.warn;
  const wasError = console.error;
  // As a console prints an error, and to any depth: with its stack, its fields and what caused it.
  const printed = (line: unknown[]) =>
    line
      .map((part) =>
        typeof part === "string" ? part : inspect(part, { depth: null }),
      )
      .join(" ");
  console.info = (...line: unknown[]) => {
    info.push(printed(line));
  };
  console.warn = (...line: unknown[]) => {
    failures.push(printed(line));
  };
  console.error = (...line: unknown[]) => {
    failures.push(printed(line));
  };
  try {
    return { res: await act(), info, failures };
  } finally {
    console.info = wasInfo;
    console.warn = wasWarn;
    console.error = wasError;
  }
}

/** Make the caller `email`, a curator of the first fixture Project. */
function callAs(email: string): void {
  globals.__themisGate = {
    identity: {
      async authenticate() {
        return { email };
      },
    },
    access: {
      async getAccess() {
        return create(GetAccessResponseSchema, {
          projects: [
            create(ProjectGrantSchema, {
              id: FIXTURE_PROJECT,
              roles: [Role.CURATOR],
            }),
          ],
        });
      },
    },
  };
}

type FetchPack = ServiceImpl<typeof Sheaf>["fetchPack"];

/** Swap the workspace port for the live one, relaying a sheaf service whose FetchPack is
 *  `fetchPack`. */
function relaying(fetchPack: FetchPack): void {
  const transport = createRouterTransport(({ service }) => {
    service(Sheaf, { fetchPack });
  });
  const workspace = new LiveWorkspace(
    createClient(Sheaf, transport),
    { deriveBearer: async () => "a-bearer" },
    SHEAF_DEADLINES_MS,
  );
  globals.__themisComposition = { analysisPorts: { ...ports, workspace } };
}

/** A FetchPack that sends `chunks` and then fails with `failure`. */
function failingAfter(chunks: Uint8Array[], failure: ConnectError): FetchPack {
  return async function* () {
    for (const content of chunks) yield { content };
    throw failure;
  };
}

/** A FetchPack that sends `chunks`, runs `then`, and gives nothing more until its call is
 *  cancelled. */
function waitingAfter(chunks: Uint8Array[], then: () => void): FetchPack {
  return async function* (_request, context) {
    for (const content of chunks) yield { content };
    then();
    await new Promise<never>((_, reject) => {
      context.signal.addEventListener("abort", () =>
        reject(new ConnectError("the call was cancelled", Code.Canceled)),
      );
    });
  };
}

const PACK = "c".repeat(64);
const CALLER = "curator-7@example.org";
// What an answer of the sheaf service can hold, and no log line and no answer may.
const ACCOUNT = "themis-web@tst-project.example";

describe("the pack route over a sheaf service that fails", () => {
  test("a pack the service fails before its first byte is answered 503, as one error with the caller, the Analysis, the pack and the service's status code", async () => {
    const analysis = seededAnalysis("A document");
    callAs(CALLER);
    relaying(
      failingAfter(
        [],
        new ConnectError(`${ACCOUNT} got no answer`, Code.Unavailable),
      ),
    );

    const { res, info, failures } = await logged(() => pack(analysis.id, PACK));

    expect(res.status).toBe(503);
    expect(res.headers.get("cache-control")).toBe("private, no-store");
    expect(await res.json()).toEqual({
      error: {
        code: "workspace_unavailable",
        message: "the workspace repository gave no usable answer",
      },
    });
    expect(info).toEqual([]);
    expect(failures.map((line) => JSON.parse(line))).toEqual([
      {
        severity: "ERROR",
        message: "the sheaf service gave no usable answer",
        caller: CALLER,
        analysisId: analysis.id,
        packId: PACK,
        error: "WorkspaceUnavailableError",
        sheafCode: "Unavailable",
      },
    ]);
  });

  test("a relay that breaks off after the answer began is one error with the same fields, and ends the body in an abort that holds nothing of the failure", async () => {
    const analysis = seededAnalysis("A document");
    callAs(CALLER);
    relaying(
      failingAfter(
        [new Uint8Array([80, 65, 67, 75])],
        new ConnectError(`the stream of ${ACCOUNT} was reset`, Code.Internal),
      ),
    );

    let ended: unknown;
    const { res, info, failures } = await logged(async () => {
      const answered = await pack(analysis.id, PACK);
      ended = await answered.arrayBuffer().then(
        () => {
          throw new Error("the body ended without an error");
        },
        (error: unknown) => error,
      );
      return answered;
    });

    expect(res.status).toBe(200);
    expect(info).toEqual([]);
    expect(failures.map((line) => JSON.parse(line))).toEqual([
      {
        severity: "ERROR",
        message: "the relay of a pack broke off after the answer began",
        caller: CALLER,
        analysisId: analysis.id,
        packId: PACK,
        error: "WorkspaceUnavailableError",
        sheafCode: "Internal",
      },
    ]);
    // The framework logs nothing for a body that ends in an error of this name, and prints any
    // other whole.
    expect(ended).toBeInstanceOf(DOMException);
    expect((ended as DOMException).name).toBe("AbortError");
    expect(inspect(ended, { depth: null })).not.toContain(ACCOUNT);
  });

  test("a request that goes before the pack's first byte writes no line", async () => {
    const analysis = seededAnalysis("A document");
    const request = new AbortController();
    relaying(waitingAfter([], () => request.abort()));

    const { info, failures } = await logged(() =>
      pack(analysis.id, PACK, {}, request.signal),
    );

    expect(info).toEqual([]);
    expect(failures).toEqual([]);
  });

  test("a request that goes partway through the pack writes no line", async () => {
    const analysis = seededAnalysis("A document");
    const request = new AbortController();
    relaying(waitingAfter([new Uint8Array([80, 65, 67, 75])], () => {}));

    const { info, failures } = await logged(async () => {
      const answered = await pack(analysis.id, PACK, {}, request.signal);
      const reader = answered.body?.getReader();
      if (reader === undefined) throw new Error("the answer has no body");
      expect([...((await reader.read()).value ?? [])]).toEqual([
        80, 65, 67, 75,
      ]);
      request.abort();
      await expect(reader.read()).rejects.toThrow();
      return answered;
    });

    expect(info).toEqual([]);
    expect(failures).toEqual([]);
  });
});
