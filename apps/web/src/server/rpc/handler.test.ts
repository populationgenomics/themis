import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { createHash } from "node:crypto";
import { fromJson, type JsonValue } from "@bufbuild/protobuf";
import { MethodOptions_IdempotencyLevel } from "@bufbuild/protobuf/wkt";
import { Code, ConnectError } from "@connectrpc/connect";
import { createValidateInterceptor } from "@connectrpc/validate";
import { GET as getPack } from "@/app/api/workspaces/[analysisId]/packs/[packId]/route";
import { POLL_TIP_BUDGET_MS } from "@/lib/workspace-deadlines";
import { packPath } from "@/lib/workspace-packs";
import type { RefDocSnapshot } from "@/models/sheaf";
import {
  type CreateAnalysisResponse,
  CreateAnalysisResponseSchema,
  Effort,
  Workbench,
} from "@/models/workbench";
import { FIXTURE_GRANTS } from "@/server/adapters/fixture/access";
import { FixtureDataPlane } from "@/server/adapters/fixture/data-plane";
import { DEV_USER_EMAIL } from "@/server/adapters/fixture/identity";
import { DOC_XML, XML_QUOTE } from "@/server/adapters/fixture/literature";
import {
  FAULTY_FAMILY_ID,
  FIXTURE_FAMILY_COUNT,
  FIXTURE_ONTOLOGY_RELEASE,
  FixtureProjectFamilies,
} from "@/server/adapters/fixture/sample-metadata";
import { FixtureWorkspace } from "@/server/adapters/fixture/workspace";
import { creatingDataPlane } from "@/server/adapters/live/data-plane.test-support";
import type { Gate } from "@/server/admission";
import { AuthorizedBackend } from "@/server/authorized-backend";
import {
  RegistryUnavailableError,
  SpliceDeadlineError,
  SpliceUnavailableError,
  UnauthenticatedError,
  WorkspaceDamagedError,
  WorkspacePublishError,
} from "@/server/errors";
import { GrantedMembership } from "@/server/membership";
import type {
  AnalysisDataPlane,
  CreateAnalysisInput,
  CreatedAnalysis,
  SessionAttributes,
  WorkspaceRepository,
} from "@/server/ports";
import { setUserContext } from "./context";
import type { FetchRouter } from "./fetch-router";
import { createFetchRouter } from "./fetch-router";
import { serveRpc, servingRpc } from "./handler";
import { errors, INTERNAL_MESSAGE, identity } from "./interceptors";
import { READ_MAX_BYTES } from "./limits";
import { workbenchService } from "./service";

// Drives the real handler over real fetch Requests, so the adapter, the interceptor
// stack, and the service implementation are all on the path a browser call takes.
// The backend is named explicitly and `server/context.ts` memoizes whichever one the
// first request builds, so this must precede any call. The fixture's dev user belongs to
// one seeded Project.
interface Globals {
  __themisGate?: Gate;
  __themisComposition?: unknown;
}
const globals = globalThis as typeof globalThis & Globals;
/** A request id for a turn whose test does not turn on it. */
const TURN = "3c2b1a09-8f7e-4d6c-b5a4-1e2d3c4b5a69";
let savedBackend: string | undefined;
let savedGate: Gate | undefined;
let savedComposition: unknown;

beforeEach(() => {
  savedBackend = process.env.THEMIS_BACKEND;
  savedGate = globals.__themisGate;
  savedComposition = globals.__themisComposition;
  process.env.THEMIS_BACKEND = "fixture";
  globals.__themisGate = undefined;
  globals.__themisComposition = undefined;
});
afterEach(() => {
  if (savedBackend === undefined) delete process.env.THEMIS_BACKEND;
  else process.env.THEMIS_BACKEND = savedBackend;
  globals.__themisGate = savedGate;
  globals.__themisComposition = savedComposition;
});

const SERVICE = "/themis.workbench.rpc.Workbench";

interface RpcResult {
  status: number;
  /** Empty for a response the protocol rejects before producing an error message. */
  body: Record<string, unknown> | null;
  headers: Headers;
}

async function send(
  router: FetchRouter,
  method: string,
  message: unknown,
  init: RequestInit = {},
): Promise<RpcResult> {
  const path = `${SERVICE}/${method}`;
  const request = new Request(`http://localhost/api/rpc${path}`, {
    ...init,
    method: "POST",
    headers: { "content-type": "application/json", ...init.headers },
    body: JSON.stringify(message),
  });
  const response = await router(request, path);
  const text = await response.text();
  return {
    status: response.status,
    body: text === "" ? null : (JSON.parse(text) as Record<string, unknown>),
    headers: response.headers,
  };
}

const call = (method: string, message: unknown, init: RequestInit = {}) =>
  send(serveRpc, method, message, init);

/** The id of each rule a rejected request broke, read from the error's `buf.validate.Violations`
 *  detail. Empty for an error no rule raised, which carries no such detail. */
function violatedRules(body: RpcResult["body"]): string[] {
  const details = (body?.details ?? []) as {
    type: string;
    debug?: { violations: { ruleId: string }[] };
  }[];
  return details
    .filter((detail) => detail.type === "buf.validate.Violations")
    .flatMap((detail) => {
      if (!detail.debug) throw new Error("a Violations detail without debug");
      return detail.debug.violations;
    })
    .map((violation) => violation.ruleId);
}

/** The ids of a Project's Analyses. */
async function analysisIds(projectId: string): Promise<string[]> {
  const { status, body } = await call("ListAnalyses", { projectId });
  expect(status).toBe(200);
  // proto3-JSON leaves an empty repeated field out.
  const analyses = (body?.analyses ?? []) as { id: string }[];
  return analyses.map((analysis) => analysis.id);
}

/** A create's reply as a caller's generated client reads it. Parsing refuses a reply that sets two
 *  members of one oneof, so each `case` read off the result is the one member the reply states. */
async function createReply(
  message: unknown,
  router: FetchRouter = serveRpc,
): Promise<CreateAnalysisResponse> {
  const { status, body } = await send(router, "CreateAnalysis", message);
  expect(status).toBe(200);
  return fromJson(CreateAnalysisResponseSchema, body as JsonValue);
}

/** A data scope as the JSON of a create request states it. */
function scopeOf(familyIds: string[]) {
  return { familyIds };
}

/** The families of the data scope a create reply states; a reply that states no scope fails the
 *  test. */
function repliedFamilyIds(reply: CreateAnalysisResponse): string[] {
  if (reply.dataScope === undefined) {
    throw new Error("the reply states no data scope");
  }
  return reply.dataScope.familyIds;
}

/** Entries of a ClinVar mask as the JSON of a create request states them, at invented positions. */
const SMALL_ENTRY = { chromosome: "chr2", start: 5200, end: 5200 };
const SECOND_SMALL_ENTRY = { chromosome: "chr2", start: 5310, end: 5312 };
const STRUCTURAL_ENTRY = { chromosome: "chr2", start: 90000, end: 94999 };

const EMPTY_MASK = { smallVariants: [], structuralVariants: [] };
const EMPTY_MASK_SIZE = { smallVariantEntries: 0, structuralVariantEntries: 0 };

/** The size of the ClinVar mask a create reply states; a reply that states none fails the test. */
function repliedMaskSize(reply: CreateAnalysisResponse): {
  smallVariantEntries: number;
  structuralVariantEntries: number;
} {
  if (reply.clinvarMaskSize === undefined) {
    throw new Error("the reply states no ClinVar mask size");
  }
  return {
    smallVariantEntries: reply.clinvarMaskSize.smallVariantEntries,
    structuralVariantEntries: reply.clinvarMaskSize.structuralVariantEntries,
  };
}

/** A fixture data plane the test holds, to read what a create stored, and a router serving over it. */
function ownFixture(): { data: FixtureDataPlane; router: FetchRouter } {
  const workspace = new FixtureWorkspace();
  const data = new FixtureDataPlane(workspace);
  return { data, router: servingOver(data, workspace) };
}

/** The Connect `GET` form: the message rides in the query. */
function get(method: string, message: unknown): Promise<Response> {
  const path = `${SERVICE}/${method}`;
  const query = new URLSearchParams({
    connect: "v1",
    encoding: "json",
    message: JSON.stringify(message),
  });
  return serveRpc(
    new Request(`http://localhost/api/rpc${path}?${query}`),
    path,
  );
}

/** A router whose one implemented method raises, behind the full RPC boundary, for the failure
 *  paths the fixture backend cannot produce. */
function raising(error: unknown): FetchRouter {
  return servingRpc(
    createFetchRouter({
      grpc: false,
      grpcWeb: false,
      interceptors: [errors(), identity()],
      routes: (router) => {
        router.service(Workbench, {
          listProjects() {
            throw error;
          },
        });
      },
    }),
  );
}

/** A workspace repository whose every read of the ref document fails with `failure`. */
class UnreadableWorkspace extends FixtureWorkspace {
  constructor(private readonly failure: Error) {
    super();
  }
  override async readRefDoc(): Promise<RefDocSnapshot> {
    throw this.failure;
  }
}

/** A router serving the Workbench to the fixture's dev user over a data plane and a workspace
 *  repository the test holds, behind the boundary's validation and error mapping. */
function servingOver(
  dataPlane: AnalysisDataPlane,
  workspace: WorkspaceRepository,
): FetchRouter {
  const backend = new AuthorizedBackend(
    dataPlane,
    workspace,
    null,
    () => new FixtureProjectFamilies(),
    () => {
      throw new Error("this test reads no sample's reads");
    },
    new GrantedMembership(FIXTURE_GRANTS),
    DEV_USER_EMAIL,
    POLL_TIP_BUDGET_MS,
  );
  return createFetchRouter({
    grpc: false,
    grpcWeb: false,
    interceptors: [
      createValidateInterceptor(),
      errors(),
      (next) => async (req) => {
        setUserContext(req.contextValues, {
          userEmail: DEV_USER_EMAIL,
          backend,
        });
        return next(req);
      },
    ],
    routes: (router) => router.service(Workbench, workbenchService),
  });
}

/** A router serving the Workbench over the fixture backend, but with a workspace repository whose
 *  ref document never reads: the Poll's failure paths the fixture backend cannot produce. */
function pollingPast(failure: Error): FetchRouter {
  return servingOver(
    new FixtureDataPlane(new FixtureWorkspace()),
    new UnreadableWorkspace(failure),
  );
}

/** A fixture data plane whose every create stores the attributes in `stored` with the session,
 *  whatever it was given for them. */
class StoringSession extends FixtureDataPlane {
  constructor(private readonly stored: Partial<SessionAttributes>) {
    super(new FixtureWorkspace());
  }
  override async createAnalysis(
    input: CreateAnalysisInput,
  ): Promise<CreatedAnalysis> {
    return super.createAnalysis({
      ...input,
      session: { ...input.session, ...this.stored },
    });
  }
}

describe("the served surface", () => {
  test("a read is answered from the caller's own membership", async () => {
    const { status, body } = await call("ListProjects", {});
    expect(status).toBe(200);
    // Non-empty rules out a vacuous pass; every id is one the caller's membership grants.
    const projects = body?.projects as { id: string }[];
    expect(projects.length).toBeGreaterThan(0);
    expect(projects.every((project) => project.id !== "")).toBe(true);
  });

  test("a Project the caller does not belong to is not found", async () => {
    // Membership is what admits a read, and a non-member learns nothing about whether
    // the Project exists.
    const { status, body } = await call("ListAnalyses", {
      projectId: "proj_someone_else",
    });
    expect(status).toBe(404);
    expect(body?.code).toBe("not_found");
  });

  test("an analysis round-trips create → poll", async () => {
    const created = await call("CreateAnalysis", {
      inputs: {
        variantClassification: {
          transcript: "NM_001382309.1",
          hgvsC: "c.332del",
          clinicalContext: "de novo, developmental delay",
        },
      },
      projectId: "fixture-cohort",
    });
    expect(created.status).toBe(200);
    const id = created.body?.id as string;
    expect(id).toBeTruthy();

    expect((await call("Poll", { analysisId: id })).status).toBe(200);
  });

  test("a curator's turn is stored, and the next poll carries it as queued", async () => {
    const created = await call("CreateAnalysis", {
      inputs: { freeForm: { prompt: "classify the variant" } },
      projectId: "fixture-cohort",
    });
    const id = created.body?.id as string;
    await call("Poll", { analysisId: id });

    const steer = await call("Steer", {
      analysisId: id,
      text: "Treat the exon as clinically relevant.",
      requestId: "5b0e7c1e-3f1d-4a5b-9c7e-2d6f8a901b23",
    });
    expect(steer.status).toBe(200);

    const { body } = await call("Poll", { analysisId: id });
    const queued = body?.queuedTurns as { text: string }[];
    expect(queued.map((turn) => turn.text)).toContain(
      "Treat the exon as clinically relevant.",
    );
  });

  /** Create an Analysis and poll it until a tool call of its run is in flight. Returns its id and
   *  the call's. */
  async function midStep(): Promise<{ id: string; callId: string }> {
    const created = await call("CreateAnalysis", {
      inputs: { freeForm: { prompt: "classify the variant" } },
      projectId: "fixture-cohort",
    });
    const id = created.body?.id as string;
    for (let i = 0; i < 20; i += 1) {
      const poll = await call("Poll", { analysisId: id });
      const live = poll.body?.live as
        | { runningTools?: { callId: string }[] }
        | undefined;
      const [running] = live?.runningTools ?? [];
      if (running !== undefined) return { id, callId: running.callId };
    }
    throw new Error("the run never had a tool call in flight");
  }

  test("a turn sent while a tool call is in flight is accepted", async () => {
    const { id } = await midStep();

    const steer = await call("Steer", {
      analysisId: id,
      text: "Most",
      requestId: "0d9a4b7c-52e1-4f3a-8b6d-7c1e2f3a4b5c",
    });

    expect(steer.status).toBe(200);
  });

  test("an interrupt answers that it was stored and ends the call in flight with an error result", async () => {
    const { id, callId } = await midStep();

    const interrupt = await call("Interrupt", { analysisId: id });
    expect(interrupt.status).toBe(200);
    expect(interrupt.body?.stored).toBe(true);

    let results: { callId: string; result?: { isError?: boolean } }[] = [];
    for (let i = 0; i < 5; i += 1) {
      const { body } = await call("Poll", { analysisId: id });
      results = (body?.toolResults as typeof results | undefined) ?? [];
    }
    expect(
      results.find((result) => result.callId === callId)?.result?.isError,
    ).toBe(true);
  });

  test("an interrupt whose request id is no UUID is refused", async () => {
    const { id } = await midStep();

    const interrupt = await call("Interrupt", {
      analysisId: id,
      requestId: "the-deadline",
    });

    expect(interrupt.status).toBe(400);
  });

  test("an interrupt that states a request id is accepted", async () => {
    const { id } = await midStep();

    const interrupt = await call("Interrupt", {
      analysisId: id,
      requestId: "3f2b8c1e-7a4d-4e9b-9c0f-5d6e7f8a9b0c",
    });

    expect(interrupt.status).toBe(200);
    expect(interrupt.body?.stored).toBe(true);
  });

  test("a repeat of an interrupt under its request id, sent after the run has stopped, answers that it was stored", async () => {
    const { id } = await midStep();
    const requestId = "3f2b8c1e-7a4d-4e9b-9c0f-5d6e7f8a9b0c";
    const first = await call("Interrupt", { analysisId: id, requestId });
    let agentTurnGoing: unknown = true;
    for (let i = 0; i < 5; i += 1) {
      agentTurnGoing = (await call("Poll", { analysisId: id })).body
        ?.agentTurnGoing;
    }
    expect(agentTurnGoing ?? false).toBe(false);

    const repeat = await call("Interrupt", { analysisId: id, requestId });

    expect([first.body?.stored, repeat.body?.stored]).toEqual([true, true]);
  });

  test("an interrupt under a new request id, sent after the run has stopped, answers that it was not stored", async () => {
    const { id } = await midStep();
    await call("Interrupt", {
      analysisId: id,
      requestId: "3f2b8c1e-7a4d-4e9b-9c0f-5d6e7f8a9b0c",
    });
    for (let i = 0; i < 5; i += 1) await call("Poll", { analysisId: id });

    const later = await call("Interrupt", {
      analysisId: id,
      requestId: "9a1c5e7d-2b4f-4a6c-8e0d-1f3b5d7c9e2a",
    });

    expect(later.body?.stored ?? false).toBe(false);
  });

  test("a poll from a cursor returns none of the lines before it", async () => {
    const created = await call("CreateAnalysis", {
      inputs: { freeForm: { prompt: "classify the variant" } },
      projectId: "fixture-cohort",
    });
    const id = created.body?.id as string;
    type Lines = { id: string }[] | undefined;
    let cursor: string | undefined;
    let before: string[] = [];
    for (let i = 0; i < 6; i += 1) {
      const poll = await call("Poll", { analysisId: id });
      cursor = poll.body?.cursor as string | undefined;
      before = ((poll.body?.events as Lines) ?? []).map((line) => line.id);
    }
    expect(before.length).toBeGreaterThan(0);

    // Each poll plays one more step of the run, and some steps store a line.
    const after: string[] = [];
    for (let i = 0; i < 6; i += 1) {
      const { body } = await call("Poll", { analysisId: id, cursor });
      cursor = (body?.cursor as string | undefined) ?? cursor;
      after.push(...((body?.events as Lines) ?? []).map((line) => line.id));
    }

    expect(after.length).toBeGreaterThan(0);
    expect(after.filter((line) => before.includes(line))).toEqual([]);
  });

  test.each([
    ["a blank turn", { analysisId: "an_1", text: "   \n ", requestId: TURN }],
    [
      "a turn past its bound",
      { analysisId: "an_1", text: "x".repeat(10_001), requestId: TURN },
    ],
    [
      "a turn naming no analysis",
      { analysisId: "", text: "Most", requestId: TURN },
    ],
    ["a turn without a request id", { analysisId: "an_1", text: "Most" }],
    [
      "a turn whose request id is no UUID",
      { analysisId: "an_1", text: "Most", requestId: "turn-1" },
    ],
  ])("%s is invalid_argument, not a masked 500", async (_name, message) => {
    // Validation sits outside the error mask, so a caller's own malformed message comes
    // back describing itself rather than as a generic internal error.
    const { status, body } = await call("Steer", message);
    expect(status).toBe(400);
    expect(body?.code).toBe("invalid_argument");
  });

  test("no cache may store a reply", async () => {
    // `serveRpc` marks every reply unstorable whatever the verb: replies are per-caller, and
    // the IAP cookie that authenticates them is invisible to RFC 9111's `Authorization` rule,
    // so a cache keyed on the URL alone would cross curators.
    const { status, headers } = await call("ListProjects", {});
    expect(status).toBe(200);
    expect(headers.get("cache-control")).toBe("private, no-store");
  });

  // What puts the surface out of a browser's reach by `GET` is the route's export list
  // (`app/api/rpc/[...connect]/route.ts`), which this bypasses by calling `serveRpc` directly; the
  // level is read off the descriptor, so a method added later is covered without touching this
  // file. A method wanting the `GET` form changes both, and the runbook's `curl` with them.
  test.each(Workbench.methods.map((method) => [method.name, method] as const))(
    "%s declares no side-effect-free level, and admits no Connect GET",
    async (_name, method) => {
      expect(method.idempotency).not.toBe(
        MethodOptions_IdempotencyLevel.NO_SIDE_EFFECTS,
      );
      expect((await get(method.name, {})).status).toBe(405);
    },
  );

  test("an unknown method is not routed", async () => {
    const path = `${SERVICE}/Nonexistent`;
    const response = await serveRpc(
      new Request(`http://localhost/api/rpc${path}`, { method: "POST" }),
      path,
    );
    expect(response.status).toBe(404);
  });
});

describe("the conversation surface over a session store", () => {
  /** A router over the live data plane, whose session stores the test holds, and the id of an
   *  Analysis that was created through it. */
  async function created() {
    const { plane, stores } = creatingDataPlane();
    const router = servingOver(plane, new FixtureWorkspace());
    const reply = await createReply(
      {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
      },
      router,
    );
    return { router, stores, id: reply.id };
  }

  test.each([
    ["a poll", "Poll", {}, Code.Unavailable],
    [
      "a steer",
      "Steer",
      { text: "Check the father too.", requestId: TURN },
      Code.Unavailable,
    ],
    ["an interrupt", "Interrupt", {}, Code.Unavailable],
    ["a poll that ran to its deadline", "Poll", {}, Code.DeadlineExceeded],
  ])(
    "%s that the session store gives no answer is unavailable, and the failure's words stay server-side",
    async (_what, method, message, code) => {
      const { router, stores, id } = await created();
      stores.failure = new ConnectError(
        "connect ECONNREFUSED session-store.internal.example:443",
        code,
      );

      const { status, body } = await send(router, method, {
        analysisId: id,
        ...message,
      });

      expect(status).toBe(503);
      expect(body).toEqual({
        code: "unavailable",
        message: "the session store gave no answer",
      });
    },
  );

  test("a steer that the session store stored without a wake-up is unavailable, and its repeat is accepted", async () => {
    const { router, stores, id } = await created();
    const steer = {
      analysisId: id,
      text: "Check the father too.",
      requestId: TURN,
    };
    stores.wakeUpsFail = true;

    const first = await send(router, "Steer", steer);
    stores.wakeUpsFail = false;
    const repeat = await send(router, "Steer", steer);

    expect(first.status).toBe(503);
    expect(first.body?.code).toBe("unavailable");
    expect(repeat.status).toBe(200);
  });

  test("a steer under the request id of a stored steer with another text is the caller's fault", async () => {
    const { router, id } = await created();
    await send(router, "Steer", {
      analysisId: id,
      text: "Check the father too.",
      requestId: TURN,
    });

    const { status, body } = await send(router, "Steer", {
      analysisId: id,
      text: "Check the mother instead.",
      requestId: TURN,
    });

    expect(status).toBe(400);
    expect(body).toEqual({
      code: "invalid_argument",
      message: "the request id was already used for a different message",
    });
  });

  test("a status that the session store wrote for a read stays an internal error", async () => {
    const { router, stores, id } = await created();
    stores.failure = new ConnectError(
      "the session's storage is of a newer format",
      Code.FailedPrecondition,
      { "x-themis-status-authored": "1" },
    );

    const { status, body } = await send(router, "Poll", { analysisId: id });

    expect(status).toBe(500);
    expect(body).toEqual({ code: "internal", message: INTERNAL_MESSAGE });
  });
});

describe("the paper read surface", () => {
  test("describePaper returns a seeded paper's metadata", async () => {
    const { status, body } = await call("DescribePaper", { docId: DOC_XML });
    expect(status).toBe(200);
    expect(body?.title).toBeTruthy();
    expect(body?.hasMarkdown).toBe(true);
  });

  test("describePaper is not-found for an unknown doc_id, and never says which", async () => {
    const { status, body } = await call("DescribePaper", {
      docId: "99999999-9999-4999-8999-999999999999",
    });
    expect(status).toBe(404);
    expect(body?.code).toBe("not_found");
  });

  test("locate resolves a seeded quote to markdown offsets", async () => {
    const { status, body } = await call("Locate", {
      docId: DOC_XML,
      quote: XML_QUOTE,
      representation: "REPRESENTATION_MARKDOWN",
    });
    expect(status).toBe(200);
    const offsets = body?.offsets as { start?: number; end: number };
    expect(offsets).toBeDefined();
    expect(offsets.end).toBeGreaterThan(offsets.start ?? 0);
  });

  test("a quote absent from the paper is not-located, not not-found", async () => {
    // not-located is a first-class outcome (the pane shows a warning chip), distinct from a
    // broken-citation NOT_FOUND doc_id — so the call succeeds and carries the notLocated variant.
    const { status, body } = await call("Locate", {
      docId: DOC_XML,
      quote: "a phrase that appears nowhere in the seeded paper",
      representation: "REPRESENTATION_MARKDOWN",
    });
    expect(status).toBe(200);
    expect(body?.notLocated).toBeDefined();
  });

  test("locate without a representation is invalid_argument, not a masked 500", async () => {
    // The representation is the caller's field; an unspecified one is their contract slip, so it
    // surfaces as invalid_argument (from the ClientInputError → InvalidArgument mapping), never a
    // masked Internal that also log-spams. Omitting it sends the proto3 default (UNSPECIFIED).
    const { status, body } = await call("Locate", {
      docId: DOC_XML,
      quote: XML_QUOTE,
    });
    expect(status).toBe(400);
    expect(body?.code).toBe("invalid_argument");
  });

  test("a blank doc_id is invalid_argument", async () => {
    const { status, body } = await call("DescribePaper", { docId: "" });
    expect(status).toBe(400);
    expect(body?.code).toBe("invalid_argument");
  });
});

interface ListedFamilyJson {
  familyId: string;
  externalId: string;
  members?: { participantId: string; externalId: string }[];
}

const SEPARATORS_THE_SERVICE_READS_AS_BLANK = [
  "\u001c",
  "\u001d",
  "\u001e",
  "\u001f",
  "\u0085",
];

function codePoint(character: string): string {
  return character.charCodeAt(0).toString(16).toUpperCase().padStart(4, "0");
}

describe("the family surface", () => {
  const PROJECT = "fixture-cohort";

  test("a member is listed every family of their Project, each by both ids with its members", async () => {
    const { status, body } = await call("ListProjectFamilies", {
      projectId: PROJECT,
    });
    expect(status).toBe(200);
    const families = body?.families as ListedFamilyJson[];
    expect(families).toHaveLength(FIXTURE_FAMILY_COUNT);
    const traced = families.find((family) => family.familyId === "f-7");
    expect(traced?.externalId).toBe("fam-19");
    expect(traced?.members?.map((member) => member.externalId)).toEqual([
      "inst-0042",
      "inst-0043",
      "inst-0044",
    ]);
  });

  test("a Project whose dataset holds no family is listed empty", async () => {
    const { status, body } = await call("ListProjectFamilies", {
      projectId: "second-fixture-cohort",
    });
    expect(status).toBe(200);
    // proto3-JSON leaves an empty repeated field out.
    expect(body).toEqual({});
  });

  test("an opened family is described with its members' terms, labelled, and the release", async () => {
    const { status, body } = await call("DescribeProjectFamily", {
      projectId: PROJECT,
      familyId: "f-7",
    });
    expect(status).toBe(200);
    expect(body?.externalId).toBe("fam-19");
    expect(body?.phenotypeOntologyRelease).toBe(FIXTURE_ONTOLOGY_RELEASE);
    const members = (body?.members ?? []) as {
      phenotypeTermLabels: { termId: string; label: string }[];
    }[];
    expect(members[0].phenotypeTermLabels).toEqual([
      { termId: "HP:0001263", label: "Global developmental delay" },
      { termId: "HP:0001250", label: "Seizure" },
    ]);
  });

  test.each([
    ["ListProjectFamilies", { projectId: "someone-elses-cohort" }],
    [
      "DescribeProjectFamily",
      { projectId: "someone-elses-cohort", familyId: "f-7" },
    ],
    ["ListProjectFamilies", { projectId: "" }],
  ])(
    "%s for a Project outside the caller's membership is not-found, and never says which",
    async (method, message) => {
      const { status, body } = await call(method, message);
      expect(status).toBe(404);
      expect(body).toEqual({
        code: "not_found",
        message: "resource not found",
      });
    },
  );

  test("a family the Project's dataset does not hold is not-found", async () => {
    const { status, body } = await call("DescribeProjectFamily", {
      projectId: PROJECT,
      familyId: "f-no-such-family",
    });
    expect(status).toBe(404);
    expect(body).toEqual({ code: "not_found", message: "resource not found" });
  });

  test("a fault in the registry's record reaches the caller as failed_precondition, naming the record", async () => {
    const { status, body } = await call("DescribeProjectFamily", {
      projectId: PROJECT,
      familyId: FAULTY_FAMILY_ID,
    });
    expect(status).toBe(400);
    expect(body?.code).toBe("failed_precondition");
    expect(body?.message).toContain(`family '${FAULTY_FAMILY_ID}'`);
  });

  test("a registry that gives no answer is unavailable, and its detail stays server-side", async () => {
    const router = raising(
      new RegistryUnavailableError("registry.internal.example timed out"),
    );
    const { status, body } = await send(router, "ListProjects", {});
    expect(status).toBe(503);
    expect(body).toEqual({
      code: "unavailable",
      message: "the sample registry gave no usable answer",
    });
  });

  test.each([
    ["no family id", "DescribeProjectFamily", { familyId: "" }],
    ["a blank family id", "DescribeProjectFamily", { familyId: " " }],
    [
      "a family id of 65 characters",
      "DescribeProjectFamily",
      { familyId: "f".repeat(65) },
    ],
    [
      "a family id that ends in a line break",
      "DescribeProjectFamily",
      { familyId: "f-7\n" },
    ],
    // What `String.prototype.trim` keeps and the service's own language strips as blank: an id of
    // one of these passed a check of "non-blank" here and was refused by the service.
    ...SEPARATORS_THE_SERVICE_READS_AS_BLANK.map(
      (separator): [string, string, object] => [
        `a family id of U+${codePoint(separator)}`,
        "DescribeProjectFamily",
        { familyId: separator },
      ],
    ),
  ])(
    "%s is invalid_argument by the request's own rule, not a masked 500",
    async (_name, method, message) => {
      const { status, body } = await call(method, {
        projectId: PROJECT,
        ...message,
      });
      expect(status).toBe(400);
      expect(body?.code).toBe("invalid_argument");
    },
  );

  test("a family id of 64 path-safe characters is asked about", async () => {
    const { status } = await call("DescribeProjectFamily", {
      projectId: PROJECT,
      familyId: "f".repeat(64),
    });
    expect(status).toBe(404);
  });
});

// The fixture's first seed is a finished run in the dev user's Project, so its agent left a
// repository; a freshly created Analysis has published nothing.
const SEEDED = "an_1";
const MAIN = "refs/heads/main";
const REFLOG = "refs/sheaf/reflog";

interface RefDocJson {
  document?: {
    refs: Record<string, { oid?: string }>;
    packs: string[];
  };
  generation?: string;
}

const sha256 = (bytes: Uint8Array) =>
  createHash("sha256").update(bytes).digest("hex");

/** A PublishWorkspace message moving `main` on from what `snapshot` holds, as a browser sends it. */
function publishOn(
  analysisId: string,
  snapshot: RefDocJson,
  next: string,
  pack: Uint8Array,
): unknown {
  const holds = (ref: string) => snapshot.document?.refs[ref]?.oid;
  return {
    analysisId,
    intent: {
      baseGeneration: snapshot.generation ?? "0",
      refUpdates: {
        [MAIN]: { old: holds(MAIN), new: next },
        [REFLOG]: { old: holds(REFLOG), new: "f".repeat(40) },
      },
      packs: [{ size: String(pack.length), packId: sha256(pack) }],
    },
    packBytes: [Buffer.from(pack).toString("base64")],
  };
}

async function created(): Promise<string> {
  const { body } = await call("CreateAnalysis", {
    inputs: { freeForm: { prompt: "classify the variant" } },
    projectId: "fixture-cohort",
  });
  return body?.id as string;
}

describe("the splice look-up surface", () => {
  test("a variant's SpliceAI2 scores reach the caller whole, with their source", async () => {
    const { status, body } = await call("PredictSpliceAi2", {
      variant: "8-140300616-T-G",
    });
    expect(status).toBe(200);
    const scores = body?.scores as {
      precomputed: {
        scoreCutoff: number;
        strands: {
          strand: number;
          acceptorGain?: object[];
          donorLoss: object[];
        }[];
      };
      provenance: { source: string }[];
    };
    expect(scores.precomputed.scoreCutoff).toBe(0.05);
    expect(scores.precomputed.strands[0].strand).toBe(-1);
    // An effect with no site at or above the cutoff is an empty list, which JSON leaves out.
    expect(scores.precomputed.strands[0].acceptorGain).toBeUndefined();
    expect(scores.precomputed.strands[0].donorLoss).toEqual([
      {
        deltaScore: 0.69,
        distance: -147,
        referenceScore: 0.88,
        alternateScore: 0.19,
      },
      {
        deltaScore: 0.09,
        distance: -161,
        referenceScore: 0.35,
        alternateScore: 0.26,
      },
      {
        deltaScore: 0.06,
        distance: 404,
        referenceScore: 0.2,
        alternateScore: 0.14,
      },
    ]);
    expect(scores.provenance[0].source).toContain("fixture");
  });

  test("a variant the service gives no score is answered with the reason, and is no error", async () => {
    const { status, body } = await call("PredictSpliceAi2", {
      variant: "Y-20000-A-G",
    });
    expect(status).toBe(200);
    expect(body).toEqual({
      notScored: {
        reason: "REASON_POSITION_NOT_SERVED",
        detail:
          "Y-20000-A-G is in a pseudoautosomal region of chrY. The sequence of this region is the same as on chrX, where the same base is X-20000 (fixture).",
      },
    });
  });

  test("an unavailable SpliceAI2 reaches the caller as unavailable, and the service's words stay server-side", async () => {
    const router = raising(
      new SpliceUnavailableError(
        "spliceai2-model.internal.example: queue full",
      ),
    );
    const { status, body } = await send(router, "ListProjects", {});
    expect(status).toBe(503);
    expect(body).toEqual({
      code: "unavailable",
      message:
        "SpliceAI2 is unavailable: its model was busy, or its service could not answer",
    });
  });

  test("a call that ended at the service's deadline reaches the caller as deadline_exceeded", async () => {
    const router = raising(
      new SpliceDeadlineError("PredictSpliceAi2 gave up after 75s"),
    );
    const { status, body } = await send(router, "ListProjects", {});
    expect(status).toBe(504);
    expect(body).toEqual({
      code: "deadline_exceeded",
      message: "SpliceAI2 gave no answer in time",
    });
  });
});

describe("the workspace repository surface", () => {
  test("the poll carries the commit the ref document names as the tip", async () => {
    const read = await call("ReadWorkspaceRefDoc", { analysisId: SEEDED });
    expect(read.status).toBe(200);
    const tip = (read.body as RefDocJson).document?.refs[MAIN]?.oid;
    expect(tip).toMatch(/^[0-9a-f]{40}$/);
    const poll = await call("Poll", { analysisId: SEEDED });
    expect(poll.body?.workspaceTip).toEqual({ commit: tip });
  });

  test("a repository nothing was published to has no document, and the poll no commit", async () => {
    const id = await created();
    const read = await call("ReadWorkspaceRefDoc", { analysisId: id });
    expect(read.status).toBe(200);
    expect(read.body?.document).toBeUndefined();
    const poll = await call("Poll", { analysisId: id });
    expect(poll.status).toBe(200);
    expect(poll.body?.workspaceTip).toEqual({ noCommit: {} });
  });

  test.each([
    [
      "an unreachable service",
      new Error("sheaf unavailable"),
      { unavailable: {} },
    ],
    [
      "a damaged ref document",
      new WorkspaceDamagedError("refs.pb: truncated"),
      { damaged: {} },
    ],
  ] as const)(
    "the poll over %s answers its tip as %o, with the events",
    async (_name, failure, tip) => {
      const logged: unknown[] = [];
      const wasError = console.error;
      console.error = (...args: unknown[]) => {
        logged.push(args);
      };
      let poll: RpcResult;
      try {
        poll = await send(pollingPast(failure), "Poll", { analysisId: SEEDED });
      } finally {
        console.error = wasError;
      }
      expect(poll.status).toBe(200);
      expect(poll.body?.workspaceTip).toEqual(tip);
      // Non-empty rules out a vacuous pass: the seeded Analysis has a conversation.
      expect(poll.body?.events).toEqual(
        expect.arrayContaining([expect.anything()]),
      );
      expect(logged).toHaveLength(1);
    },
  );

  test("every pack the document lists is listed with its size, and the pack route serves the bytes its id hashes", async () => {
    const read = await call("ReadWorkspaceRefDoc", { analysisId: SEEDED });
    const packIds = (read.body as RefDocJson).document?.packs ?? [];
    expect(packIds.length).toBeGreaterThan(0);
    const listed = await call("ListWorkspacePacks", { analysisId: SEEDED });
    expect(listed.status).toBe(200);
    const packs = listed.body?.packs as { packId: string; size: string }[];
    expect(packs.map((pack) => pack.packId)).toEqual(packIds);
    for (const pack of packs) {
      const response = await getPack(
        new Request(`http://localhost${packPath(SEEDED, pack.packId)}`),
        {
          params: Promise.resolve({ analysisId: SEEDED, packId: pack.packId }),
        },
      );
      expect(response.status).toBe(200);
      const bytes = new Uint8Array(await response.arrayBuffer());
      expect(sha256(bytes)).toBe(pack.packId);
      expect(String(bytes.length)).toBe(pack.size);
    }
  });

  test("a curator's publish lands, and a publish built on the tip it replaced is failed_precondition", async () => {
    const id = await created();
    const empty = (await call("ReadWorkspaceRefDoc", { analysisId: id }))
      .body as RefDocJson;
    const pack = new Uint8Array([80, 65, 67, 75, 0, 1]);
    const landed = await call(
      "PublishWorkspace",
      publishOn(id, empty, "9".repeat(40), pack),
    );
    expect(landed.status).toBe(200);
    expect((await call("Poll", { analysisId: id })).body?.workspaceTip).toEqual(
      { commit: "9".repeat(40) },
    );
    const stale = await call(
      "PublishWorkspace",
      publishOn(id, empty, "8".repeat(40), pack),
    );
    expect(stale.status).toBe(400);
    expect(stale.body?.code).toBe("failed_precondition");
    // Never read as the agent being busy: the code is the same, the method is not.
  });

  test.each(["ReadWorkspaceRefDoc", "ListWorkspacePacks", "PublishWorkspace"])(
    "%s on an analysis the caller cannot reach is not-found",
    async (method) => {
      const message = {
        ReadWorkspaceRefDoc: { analysisId: "an_never_existed" },
        ListWorkspacePacks: { analysisId: "an_never_existed" },
        PublishWorkspace: publishOn(
          "an_never_existed",
          {},
          "9".repeat(40),
          new Uint8Array([1]),
        ),
      }[method];
      const { status, body } = await call(method, message);
      expect(status).toBe(404);
      expect(body?.code).toBe("not_found");
    },
  );

  test("a publish over the body cap is resource_exhausted, before any handler", async () => {
    // Base64 inflates the pack by a third, so this pack's message is over the cap.
    const pack = new Uint8Array(Math.ceil((READ_MAX_BYTES * 3) / 4) + 1);
    const { body } = await call(
      "PublishWorkspace",
      publishOn(SEEDED, {}, "9".repeat(40), pack),
    );
    expect(body?.code).toBe("resource_exhausted");
  });
});

describe("the request boundary", () => {
  test("a scenario missing a field is rejected by its protovalidate rule", async () => {
    const { status, body } = await call("CreateAnalysis", {
      inputs: {
        variantClassification: {
          transcript: "NM_001382309.1",
          hgvsC: "c.332del",
          clinicalContext: "   ",
        },
      },
      projectId: "fixture-cohort",
    });
    expect(status).toBe(400);
    expect(body?.code).toBe("invalid_argument");
    // Validation is the one layer outside the mask, so the rejection reaches the caller as
    // raised — the violations name which field of their own message failed which rule.
    expect(body?.details).toEqual(expect.arrayContaining([expect.anything()]));
  });

  test("inputs naming no scenario are rejected, not stored as an unreadable Analysis", async () => {
    // The oneof's `required` rule is what stops an Analysis existing that no surface can name.
    const { status, body } = await call("CreateAnalysis", {
      projectId: "fixture-cohort",
      inputs: {},
    });
    expect(status).toBe(400);
    expect(body?.code).toBe("invalid_argument");
  });

  test.each([
    [
      "a small-variant entry",
      { smallVariants: [SMALL_ENTRY] },
      { smallVariants: [SMALL_ENTRY], structuralVariants: [] },
      { smallVariantEntries: 1, structuralVariantEntries: 0 },
    ],
    [
      "a structural-variant entry",
      { structuralVariants: [STRUCTURAL_ENTRY] },
      { smallVariants: [], structuralVariants: [STRUCTURAL_ENTRY] },
      { smallVariantEntries: 0, structuralVariantEntries: 1 },
    ],
    [
      "entries in both lists, in the order stated",
      {
        smallVariants: [SECOND_SMALL_ENTRY, SMALL_ENTRY],
        structuralVariants: [STRUCTURAL_ENTRY],
      },
      {
        smallVariants: [SECOND_SMALL_ENTRY, SMALL_ENTRY],
        structuralVariants: [STRUCTURAL_ENTRY],
      },
      { smallVariantEntries: 2, structuralVariantEntries: 1 },
    ],
    [
      "one entry stated twice",
      { smallVariants: [SMALL_ENTRY, SMALL_ENTRY] },
      { smallVariants: [SMALL_ENTRY, SMALL_ENTRY], structuralVariants: [] },
      { smallVariantEntries: 2, structuralVariantEntries: 0 },
    ],
  ])(
    "a create that states a ClinVar mask with %s is stored with the mask as stated, and the reply states its size",
    async (_what, clinvarMask, stored, size) => {
      const { data, router } = ownFixture();
      const reply = await createReply(
        {
          projectId: "fixture-cohort",
          inputs: { freeForm: { prompt: "Summarise the cohort." } },
          clinvarMask,
        },
        router,
      );
      expect(data.sessionOf(reply.id).clinvarMask).toEqual(stored);
      expect(repliedMaskSize(reply)).toEqual(size);
    },
  );

  test("a create that states a ClinVar mask and a data scope is stored with both", async () => {
    const { data, router } = ownFixture();
    const reply = await createReply(
      {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
        clinvarMask: { smallVariants: [SMALL_ENTRY] },
        dataScope: scopeOf(["f-1"]),
      },
      router,
    );
    expect(data.sessionOf(reply.id)).toEqual({
      dataScope: { familyIds: ["f-1"] },
      clinvarMask: { smallVariants: [SMALL_ENTRY], structuralVariants: [] },
    });
  });

  test("the create reply states none of the mask's entries", async () => {
    // The reply goes to whoever created the Analysis, and its size is all a tool compares.
    const { body } = await call("CreateAnalysis", {
      projectId: "fixture-cohort",
      inputs: { freeForm: { prompt: "Summarise the cohort." } },
      clinvarMask: {
        smallVariants: [SMALL_ENTRY],
        structuralVariants: [STRUCTURAL_ENTRY],
      },
    });
    expect(Object.keys(body ?? {}).sort()).toEqual([
      "clinvarMaskSize",
      "dataScope",
      "effort",
      "id",
      "modelId",
    ]);
    expect(body?.clinvarMaskSize).toEqual({
      smallVariantEntries: 1,
      structuralVariantEntries: 1,
    });
  });

  test("a ClinVar mask as large as the rules admit passes the served boundary", async () => {
    const entries = Array.from({ length: 256 }, (_, index) => ({
      chromosome: "chr2",
      start: index + 1,
      end: index + 1,
    }));
    const { data, router } = ownFixture();
    const reply = await createReply(
      {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
        clinvarMask: { smallVariants: entries, structuralVariants: entries },
      },
      router,
    );
    expect(data.sessionOf(reply.id).clinvarMask).toEqual({
      smallVariants: entries,
      structuralVariants: entries,
    });
    expect(repliedMaskSize(reply)).toEqual({
      smallVariantEntries: 256,
      structuralVariantEntries: 256,
    });
  });

  test.each([
    [
      "a variant classification",
      {
        variantClassification: {
          transcript: "NM_001382309.1",
          hgvsC: "c.332del",
          clinicalContext: "de novo, developmental delay",
        },
      },
    ],
    ["a free-form Analysis", { freeForm: { prompt: "Summarise the cohort." } }],
  ])(
    "%s whose create states neither a data scope nor a ClinVar mask is stored with the empty scope and the empty mask, and the reply states both",
    async (_what, inputs) => {
      const { data, router } = ownFixture();
      const reply = await createReply(
        { projectId: "fixture-cohort", inputs },
        router,
      );
      expect(data.sessionOf(reply.id)).toEqual({
        dataScope: { familyIds: [] },
        clinvarMask: EMPTY_MASK,
      });
      // Stated, and empty: a reply that left its scope or its mask's size unset would fail here.
      expect(repliedFamilyIds(reply)).toEqual([]);
      expect(repliedMaskSize(reply)).toEqual(EMPTY_MASK_SIZE);
    },
  );

  test("a create that states a ClinVar mask with no entry is stored with the empty mask, and the reply states its size", async () => {
    const { data, router } = ownFixture();
    const reply = await createReply(
      {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
        clinvarMask: {},
      },
      router,
    );
    expect(data.sessionOf(reply.id).clinvarMask).toEqual(EMPTY_MASK);
    expect(repliedMaskSize(reply)).toEqual(EMPTY_MASK_SIZE);
  });

  test("the reply states the size of the mask the create stored, where that is not the mask the request stated", async () => {
    // A tool compares the reply with its request, so the reply has to come from the store.
    const data = new StoringSession({
      clinvarMask: {
        smallVariants: [
          SMALL_ENTRY,
          { ...SMALL_ENTRY, start: 5310, end: 5312 },
        ],
        structuralVariants: [STRUCTURAL_ENTRY],
      },
    });
    const reply = await createReply(
      {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
      },
      servingOver(data, new FixtureWorkspace()),
    );
    expect(repliedMaskSize(reply)).toEqual({
      smallVariantEntries: 2,
      structuralVariantEntries: 1,
    });
  });

  test.each<[string, string[]]>([
    ["no family", []],
    ["one family", ["f-1"]],
    ["several families, in the order stated", ["f-2", "f-10", "f-1"]],
  ])(
    "a create that states a data scope of %s is stored with those families, and the reply states them",
    async (_what, familyIds) => {
      const { data, router } = ownFixture();
      const reply = await createReply(
        {
          projectId: "fixture-cohort",
          inputs: { freeForm: { prompt: "Summarise the cohort." } },
          dataScope: scopeOf(familyIds),
        },
        router,
      );
      expect(data.sessionOf(reply.id)).toEqual({
        dataScope: { familyIds },
        clinvarMask: EMPTY_MASK,
      });
      expect(repliedFamilyIds(reply)).toEqual(familyIds);
      expect(repliedMaskSize(reply)).toEqual(EMPTY_MASK_SIZE);
    },
  );

  test("the reply states the scope the create stored, where that is not the scope the request stated", async () => {
    // A harness compares the reply with its request, so the reply has to come from the store.
    const data = new StoringSession({ dataScope: { familyIds: ["f-9"] } });
    const reply = await createReply(
      {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
        dataScope: scopeOf(["f-1"]),
      },
      servingOver(data, new FixtureWorkspace()),
    );
    expect(repliedFamilyIds(reply)).toEqual(["f-9"]);
  });

  test("a data scope as large as the rules admit passes the served boundary", async () => {
    const familyIds = Array.from({ length: 256 }, (_, index) =>
      `${index}`.padStart(64, "f"),
    );
    const reply = await createReply({
      projectId: "fixture-cohort",
      inputs: { freeForm: { prompt: "Summarise the cohort." } },
      dataScope: scopeOf(familyIds),
    });
    expect(repliedFamilyIds(reply)).toEqual(familyIds);
    expect(await analysisIds("fixture-cohort")).toContain(reply.id);
  });

  test.each([
    ["an id with a NUL byte", ["f\u00007"], "string.pattern"],
    ["an id with a space", ["f 7"], "string.pattern"],
    ["an id with a slash", ["f/7"], "string.pattern"],
    ["an id with a non-ASCII letter", ["fä7"], "string.pattern"],
    ["an id of 65 characters", ["f".repeat(65)], "string.pattern"],
    ["an id listed twice", ["f-1", "f-1"], "repeated.unique"],
  ])(
    "a data scope with %s is refused by its rule before a session is started or a row written",
    async (_what, familyIds, rule) => {
      const { plane, sessions, rows } = creatingDataPlane();
      const { status, body } = await send(
        servingOver(plane, new FixtureWorkspace()),
        "CreateAnalysis",
        {
          projectId: "fixture-cohort",
          inputs: { freeForm: { prompt: "Summarise the cohort." } },
          dataScope: scopeOf(familyIds),
        },
      );
      expect(status).toBe(400);
      expect(body?.code).toBe("invalid_argument");
      expect(violatedRules(body)).toEqual([rule]);
      expect(sessions).toEqual([]);
      expect(rows).toEqual([]);
    },
  );

  test("a create that passes the boundary starts one session and writes its scope in one row", async () => {
    // What the refusals above are measured against.
    const { plane, sessions, rows } = creatingDataPlane();
    const reply = await createReply(
      {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
        dataScope: scopeOf(["f-7"]),
      },
      servingOver(plane, new FixtureWorkspace()),
    );
    expect(sessions).toEqual(["Summarise the cohort."]);
    expect(rows.map((row) => [row.id, row.session.dataScope])).toEqual([
      [reply.id, { familyIds: ["f-7"] }],
    ]);
  });

  test("a free-form create that states no data scope writes the empty scope in its session's row", async () => {
    const { plane, rows } = creatingDataPlane();
    const reply = await createReply(
      {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
      },
      servingOver(plane, new FixtureWorkspace()),
    );
    expect(rows.map((row) => [row.id, row.session.dataScope])).toEqual([
      [reply.id, { familyIds: [] }],
    ]);
  });

  test("a create that states a ClinVar mask writes the mask in its session's row", async () => {
    const { plane, rows } = creatingDataPlane();
    const reply = await createReply(
      {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
        clinvarMask: {
          smallVariants: [SMALL_ENTRY],
          structuralVariants: [STRUCTURAL_ENTRY],
        },
      },
      servingOver(plane, new FixtureWorkspace()),
    );
    expect(rows.map((row) => [row.id, row.session.clinvarMask])).toEqual([
      [
        reply.id,
        {
          smallVariants: [SMALL_ENTRY],
          structuralVariants: [STRUCTURAL_ENTRY],
        },
      ],
    ]);
  });

  test("a create whose ClinVar mask breaks a rule is refused before a session is started or a row written", async () => {
    const { plane, sessions, rows } = creatingDataPlane();
    const { status, body } = await send(
      servingOver(plane, new FixtureWorkspace()),
      "CreateAnalysis",
      {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
        clinvarMask: {
          smallVariants: [SMALL_ENTRY, { ...SMALL_ENTRY, start: 5201 }],
        },
      },
    );
    expect(status).toBe(400);
    expect(violatedRules(body)).toEqual([
      "clinvar_mask.interval.start_not_after_end",
    ]);
    expect(sessions).toEqual([]);
    expect(rows).toEqual([]);
  });

  test.each<[string, object, string, Effort]>([
    ["states neither a model nor a level", {}, "fixture-model-a", Effort.HIGH],
    [
      "names a model",
      { modelId: "fixture-model-b" },
      "fixture-model-b",
      Effort.HIGH,
    ],
    [
      "states an effort level",
      { effort: "EFFORT_MAX" },
      "fixture-model-a",
      Effort.MAX,
    ],
    [
      "names a model and states an effort level",
      { modelId: "fixture-model-b", effort: "EFFORT_LOW" },
      "fixture-model-b",
      Effort.LOW,
    ],
  ])(
    "a create that %s is answered with the model and the level its Analysis records",
    async (_what, choice, modelId, effort) => {
      const { data, router } = ownFixture();
      const reply = await createReply(
        {
          projectId: "fixture-cohort",
          inputs: { freeForm: { prompt: "Summarise the cohort." } },
          ...choice,
        },
        router,
      );
      expect([reply.modelId, reply.effort]).toEqual([modelId, effort]);
      const recorded = await data.getAnalysis(reply.id);
      expect([recorded.modelId, recorded.effort]).toEqual([modelId, effort]);
    },
  );

  test("a create that names a model the deployment does not offer is refused before a session is started or a row written", async () => {
    // This data plane offers `model-a` and `model-b`.
    const { plane, sessions, rows } = creatingDataPlane();
    const { status, body } = await send(
      servingOver(plane, new FixtureWorkspace()),
      "CreateAnalysis",
      {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
        modelId: "model-c",
      },
    );
    expect(status).toBe(400);
    expect(body?.code).toBe("invalid_argument");
    // No rule is violated, so it is the method that refused the request.
    expect(violatedRules(body)).toEqual([]);
    expect(sessions).toEqual([]);
    expect(rows).toEqual([]);
  });

  test("a create outside the caller's membership that names a model the deployment does not offer is not-found, as any create there is", async () => {
    // Answered as invalid input, it would tell a non-member that the Project exists.
    const { plane, sessions } = creatingDataPlane();
    const { status, body } = await send(
      servingOver(plane, new FixtureWorkspace()),
      "CreateAnalysis",
      {
        projectId: "someone-elses-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
        modelId: "model-c",
      },
    );
    expect(status).toBe(404);
    expect(body).toEqual({ code: "not_found", message: "resource not found" });
    expect(sessions).toEqual([]);
  });

  test.each([
    ["a non-ASCII id that is not path-safe", "Model A/β"],
    // 255 characters and 510 UTF-16 code units: the bound counts characters.
    ["a 255-character id of an astral character", "\u{10348}".repeat(255)],
  ])(
    "a create that names a model by %s breaks no rule",
    async (_what, modelId) => {
      const { body } = await call("CreateAnalysis", {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
        modelId,
      });
      expect(violatedRules(body)).toEqual([]);
    },
  );

  test.each<[string, object, string]>([
    ...["", "  ", "\n\t"].map((blank): [string, object, string] => [
      `the blank model id ${JSON.stringify(blank)}`,
      { modelId: blank },
      "model_id.non_blank",
    ]),
    [
      "a model id past its bound",
      { modelId: "m".repeat(256) },
      "string.max_len",
    ],
    [
      "an effort level the contract does not define",
      { effort: 6 },
      "enum.defined_only",
    ],
  ])(
    "a create that states %s is rejected by its rule",
    async (_what, choice, rule) => {
      const { status, body } = await call("CreateAnalysis", {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
        ...choice,
      });
      expect(status).toBe(400);
      expect(violatedRules(body)).toEqual([rule]);
    },
  );

  test.each<[string, object, string[]]>([
    ["states no data scope", {}, ["f-7"]],
    [
      "states a data scope that includes its family",
      { dataScope: scopeOf(["f-8", "f-7"]) },
      ["f-8", "f-7"],
    ],
  ])(
    "a case analysis whose create %s is stored with its families, and the reply states them",
    async (_what, attributes, familyIds) => {
      const { data, router } = ownFixture();
      const reply = await createReply(
        {
          projectId: "fixture-cohort",
          inputs: { caseAnalysis: { familyId: "f-7" } },
          ...attributes,
        },
        router,
      );
      expect(data.sessionOf(reply.id)).toEqual({
        dataScope: { familyIds },
        clinvarMask: EMPTY_MASK,
      });
      expect(repliedFamilyIds(reply)).toEqual(familyIds);
    },
  );

  test("a case analysis starts one session whose kickoff opens with the family, with its scope in the session's row", async () => {
    const { plane, sessions, rows } = creatingDataPlane();
    const reply = await createReply(
      {
        projectId: "fixture-cohort",
        inputs: { caseAnalysis: { familyId: "f-7" } },
      },
      servingOver(plane, new FixtureWorkspace()),
    );
    expect(sessions).toHaveLength(1);
    expect(sessions[0]?.split("\n")[0]).toContain("f-7");
    expect(rows.map((row) => [row.id, row.session.dataScope])).toEqual([
      [reply.id, { familyIds: ["f-7"] }],
    ]);
  });

  test("a case analysis with a kickoff body at its bound starts a session whose kickoff names the family and then holds that body, and is stored with it", async () => {
    const { plane, sessions, rows } = creatingDataPlane();
    const kickoffBody = "x".repeat(10_000);
    const reply = await createReply(
      {
        projectId: "fixture-cohort",
        inputs: { caseAnalysis: { familyId: "f-7", kickoffBody } },
      },
      servingOver(plane, new FixtureWorkspace()),
    );
    expect(sessions).toHaveLength(1);
    const [opening, ...rest] = sessions[0]?.split("\n\n") ?? [];
    expect(opening).toContain("f-7");
    expect(rest).toEqual([kickoffBody]);
    expect(rows.map((row) => [row.id, row.inputs.scenario.value])).toEqual([
      [reply.id, expect.objectContaining({ familyId: "f-7", kickoffBody })],
    ]);
  });

  test("a case analysis that states its family's external id, at the bound and not path-safe, is stored with it as stated", async () => {
    const { plane, rows } = creatingDataPlane();
    // 255 characters, none of them one a family's id may hold.
    const familyExternalId = `Fam 19/β ${"é".repeat(246)}`;
    expect([...familyExternalId]).toHaveLength(255);
    const reply = await createReply(
      {
        projectId: "fixture-cohort",
        inputs: {
          caseAnalysis: { familyId: "f-7", familyExternalId },
        },
      },
      servingOver(plane, new FixtureWorkspace()),
    );
    expect(rows.map((row) => [row.id, row.inputs.scenario.value])).toEqual([
      [
        reply.id,
        expect.objectContaining({ familyId: "f-7", familyExternalId }),
      ],
    ]);
  });

  test("a case analysis that states its family's external id starts the session and gets the scope of one that states none", async () => {
    // The external id is a label for people: the kickoff and the scope come from the family's id.
    const named = creatingDataPlane();
    await createReply(
      {
        projectId: "fixture-cohort",
        inputs: {
          caseAnalysis: { familyId: "f-7", familyExternalId: "fam-19" },
        },
      },
      servingOver(named.plane, new FixtureWorkspace()),
    );
    const unnamed = creatingDataPlane();
    await createReply(
      {
        projectId: "fixture-cohort",
        inputs: { caseAnalysis: { familyId: "f-7" } },
      },
      servingOver(unnamed.plane, new FixtureWorkspace()),
    );
    expect(named.sessions).toHaveLength(1);
    expect(named.sessions).toEqual(unnamed.sessions);
    expect(named.sessions[0]).not.toContain("fam-19");
    expect(named.rows.map((row) => row.session.dataScope)).toEqual([
      { familyIds: ["f-7"] },
    ]);
  });

  test.each<[string, object, string[]]>([
    [
      "states a data scope that leaves its family out",
      {
        inputs: { caseAnalysis: { familyId: "f-7" } },
        dataScope: scopeOf(["f-8", "f-70"]),
      },
      [],
    ],
    [
      "states the empty data scope",
      {
        inputs: { caseAnalysis: { familyId: "f-7" } },
        dataScope: scopeOf([]),
      },
      [],
    ],
    [
      "names a family by an id that is not path-safe",
      { inputs: { caseAnalysis: { familyId: "f/7" } } },
      ["string.pattern"],
    ],
    ["names no family", { inputs: { caseAnalysis: {} } }, ["string.pattern"]],
    ...["", "  ", "\n\t"].map((blank): [string, object, string[]] => [
      `gives the blank kickoff body ${JSON.stringify(blank)}`,
      {
        inputs: {
          caseAnalysis: { familyId: "f-7", kickoffBody: blank },
        },
      },
      ["kickoff_body.non_blank"],
    ]),
    [
      "gives a kickoff body past its bound",
      {
        inputs: {
          caseAnalysis: {
            familyId: "f-7",
            kickoffBody: "x".repeat(10_001),
          },
        },
      },
      ["string.max_len"],
    ],
    ...["", "  ", "\n\t"].map((blank): [string, object, string[]] => [
      `gives the blank external id ${JSON.stringify(blank)}`,
      {
        inputs: {
          caseAnalysis: { familyId: "f-7", familyExternalId: blank },
        },
      },
      ["family_external_id.non_blank"],
    ]),
    [
      "gives an external id past its bound",
      {
        inputs: {
          caseAnalysis: {
            familyId: "f-7",
            familyExternalId: "x".repeat(256),
          },
        },
      },
      ["string.max_len"],
    ],
  ])(
    "a case analysis whose create %s is refused before a session is started or a row written",
    async (_what, message, rules) => {
      const { plane, sessions, rows } = creatingDataPlane();
      const { status, body } = await send(
        servingOver(plane, new FixtureWorkspace()),
        "CreateAnalysis",
        { projectId: "fixture-cohort", ...message },
      );
      expect(status).toBe(400);
      expect(body?.code).toBe("invalid_argument");
      // No rule violated means it is the method that refused the request.
      expect(violatedRules(body)).toEqual(rules);
      expect(sessions).toEqual([]);
      expect(rows).toEqual([]);
    },
  );

  test.each(
    (["smallVariants", "structuralVariants"] as const).flatMap((list) =>
      (
        [
          [
            "a chromosome without the chr prefix",
            { chromosome: "2", start: 5200, end: 5200 },
            "string.pattern",
          ],
          [
            "a chromosome the reference genome lacks",
            { chromosome: "chr23", start: 5200, end: 5200 },
            "string.pattern",
          ],
          [
            "a chromosome name with a trailing newline",
            { chromosome: "chr2\n", start: 5200, end: 5200 },
            "string.pattern",
          ],
          [
            "a start of 0",
            { chromosome: "chr2", start: 0, end: 5200 },
            "uint32.gte",
          ],
          [
            "a start after its end",
            { chromosome: "chr2", start: 5201, end: 5200 },
            "clinvar_mask.interval.start_not_after_end",
          ],
        ] as const
      ).map(([what, entry, rule]) => [list, what, entry, rule] as const),
    ),
  )(
    "a ClinVar mask whose %s entry has %s is rejected by its rule",
    async (list, _what, entry, rule) => {
      const { status, body } = await call("CreateAnalysis", {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
        clinvarMask: { [list]: [entry] },
      });
      expect(status).toBe(400);
      expect(violatedRules(body)).toEqual([rule]);
    },
  );

  test.each(["smallVariants", "structuralVariants"])(
    "a ClinVar mask with 257 %s entries is rejected by the list's bound",
    async (list) => {
      const { status, body } = await call("CreateAnalysis", {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
        clinvarMask: {
          [list]: Array.from({ length: 257 }, (_, index) => ({
            chromosome: "chr2",
            start: index + 1,
            end: index + 1,
          })),
        },
      });
      expect(status).toBe(400);
      expect(violatedRules(body)).toEqual(["repeated.max_items"]);
    },
  );

  test.each([
    ["one base", { chromosome: "chr2", start: 5200, end: 5200 }],
    ["chrM", { chromosome: "chrM", start: 1, end: 1 }],
    [
      "an end beyond every chromosome",
      { chromosome: "chrX", start: 1, end: 4294967295 },
    ],
  ])("a ClinVar mask entry of %s breaks no rule", async (_what, entry) => {
    const { body } = await call("CreateAnalysis", {
      projectId: "fixture-cohort",
      inputs: { freeForm: { prompt: "Summarise the cohort." } },
      clinvarMask: { smallVariants: [entry], structuralVariants: [entry] },
    });
    expect(violatedRules(body)).toEqual([]);
  });

  test.each([
    [
      "257 ids",
      Array.from({ length: 257 }, (_, index) => `f-${index}`),
      "repeated.max_items",
    ],
    ["an id listed twice", ["f-1", "f-1"], "repeated.unique"],
    ["a blank id", ["  "], "string.pattern"],
    ["an id with a slash", ["f/7"], "string.pattern"],
    ["an id of 65 characters", ["f".repeat(65)], "string.pattern"],
  ])(
    "a data scope of %s is rejected by its rule",
    async (_what, familyIds, rule) => {
      const { status, body } = await call("CreateAnalysis", {
        projectId: "fixture-cohort",
        inputs: { freeForm: { prompt: "Summarise the cohort." } },
        dataScope: scopeOf(familyIds),
      });
      expect(status).toBe(400);
      expect(violatedRules(body)).toEqual([rule]);
    },
  );

  test("a create with no inputs at all is rejected", async () => {
    // `service.ts` guards this too; the guard is a fault path, and this is the rule that makes it
    // unreachable. Without the field rule the guard would surface as a masked 500, not a 400.
    const { status, body } = await call("CreateAnalysis", {
      projectId: "fixture-cohort",
    });
    expect(status).toBe(400);
    expect(body?.code).toBe("invalid_argument");
  });

  test("a prose field past its bound is rejected", async () => {
    // The inputs are stored inline in the analyses row and rendered into the agent's opening
    // instruction, so the bound is what keeps both finite.
    const { status, body } = await call("CreateAnalysis", {
      projectId: "fixture-cohort",
      inputs: {
        variantClassification: {
          transcript: "NM_001382309.1",
          hgvsC: "c.332del",
          clinicalContext: "x".repeat(10_001),
        },
      },
    });
    expect(status).toBe(400);
    expect(body?.code).toBe("invalid_argument");
  });

  test("a field the schema does not declare is rejected", async () => {
    // connect-es ignores unknown JSON fields by default; this request would then reach the
    // method, which answers an unknown analysis as not-found.
    const { status, body } = await call("GetThread", {
      analysisId: "an_1",
      threadId: "sthr_1",
      bogus: 1,
    });
    expect(status).toBe(400);
    expect(body?.code).toBe("invalid_argument");
  });

  test("a value below its declared bound is rejected", async () => {
    const { status, body } = await call("GetThread", {
      analysisId: "an_1",
      threadId: "",
    });
    expect(status).toBe(400);
    expect(body?.code).toBe("invalid_argument");
  });

  // The content types a cross-site form can send without a preflight. None may reach a
  // method, so the IAP cookie a curator's browser carries cannot be spent by one.
  test.each([
    "application/x-www-form-urlencoded",
    "multipart/form-data",
    "text/plain",
  ])("a %s body is refused, not parsed", async (contentType) => {
    const { status } = await call(
      "ListProjects",
      {},
      { headers: { "content-type": contentType } },
    );
    expect(status).toBe(415);
  });
});

describe("failures reaching the client", () => {
  test("an unknown analysis is not-found, and never says which", async () => {
    const absent = await call("Poll", { analysisId: "an_never_existed" });
    expect(absent.status).toBe(404);
    expect(absent.body?.code).toBe("not_found");
    // Byte-identical to a foreign one: a caller must not be able to tell "outside my
    // Projects" from "does not exist" by any part of the reply.
    const foreign = await call("Poll", { analysisId: "an_someone_elses" });
    expect(foreign.status).toBe(absent.status);
    expect(foreign.body).toEqual(absent.body);
  });

  test("a turn sent to an analysis the caller cannot reach is not-found, and never says which", async () => {
    // A write into someone else's session must refuse on the same terms a read does:
    // learning that an analysis exists is the thing the refusal hides.
    const absent = await call("Steer", {
      analysisId: "an_never_existed",
      text: "Most",
      requestId: TURN,
    });
    expect(absent.status).toBe(404);
    expect(absent.body?.code).toBe("not_found");
    const foreign = await call("Steer", {
      analysisId: "an_someone_elses",
      text: "Most",
      requestId: TURN,
    });
    expect(foreign.status).toBe(absent.status);
    expect(foreign.body).toEqual(absent.body);
  });

  test("an interrupt on an analysis the caller cannot reach is not-found, and never says which", async () => {
    const absent = await call("Interrupt", { analysisId: "an_never_existed" });
    expect(absent.status).toBe(404);
    expect(absent.body?.code).toBe("not_found");
    const foreign = await call("Interrupt", {
      analysisId: "an_someone_elses",
    });
    expect(foreign.status).toBe(absent.status);
    expect(foreign.body).toEqual(absent.body);
  });

  test("a reply the protocol cannot serialize is masked, and logged", async () => {
    // Serialization runs outside the interceptor chain, so `errors` never sees it: an
    // out-of-range Timestamp — what a garbage `created_at` derives to — would otherwise
    // answer with the encoder's own text and no server-side signal at all.
    const router = createFetchRouter({
      grpc: false,
      grpcWeb: false,
      interceptors: [errors(), identity()],
      routes: (route) => {
        route.service(Workbench, {
          listAnalyses() {
            return {
              analyses: [
                { id: "an_1", createdAt: { seconds: BigInt(2 ** 50) } },
              ],
            };
          },
        });
      },
    });

    const logged: unknown[] = [];
    const wasError = console.error;
    console.error = (...args: unknown[]) => {
      logged.push(args);
    };
    let result: RpcResult;
    try {
      result = await send(servingRpc(router), "ListAnalyses", {
        projectId: "fixture-cohort",
      });
    } finally {
      console.error = wasError;
    }

    expect(result.status).toBe(500);
    expect(result.body).toEqual({
      code: "internal",
      message: INTERNAL_MESSAGE,
    });
    expect(JSON.stringify(result.body)).not.toContain("Timestamp");
    expect(logged.length).toBe(1);
  });

  test("a foreign invalid-argument is masked, not relayed", async () => {
    // What a service this BFF calls answers when the BFF built its request wrong: the
    // caller's own message was fine, so the fault is internal and its text is not theirs
    // to read. Only the validation layer, which sits outside the mask, speaks for them.
    const router = raising(
      new ConnectError(
        "row_key: value must match /^an_[0-9a-f]{32}$/",
        Code.InvalidArgument,
      ),
    );
    const { status, body } = await send(router, "ListProjects", {});
    expect(status).toBe(500);
    expect(body?.code).toBe("internal");
    expect(JSON.stringify(body)).not.toContain("row_key");
  });

  test("an unrecognized failure is masked", async () => {
    const router = raising(
      new Error("connect ECONNREFUSED 10.1.2.3:5432 dsn=hunter2"),
    );
    const { status, body } = await send(router, "ListProjects", {});
    expect(status).toBe(500);
    expect(body).toEqual({ code: "internal", message: INTERNAL_MESSAGE });
    const wire = JSON.stringify(body);
    expect(wire).not.toContain("hunter2");
    expect(wire).not.toContain("ECONNREFUSED");
  });

  test("a call whose request went is cancelled, and not logged as a fault", async () => {
    // A browser leaving mid-Poll is ordinary; the sheaf call it cancels fails as Canceled.
    let entered: () => void = () => {};
    const inside = new Promise<void>((resolve) => {
      entered = resolve;
    });
    const router = createFetchRouter({
      grpc: false,
      grpcWeb: false,
      interceptors: [errors()],
      routes: (route) => {
        route.service(Workbench, {
          async listProjects(_request, ctx) {
            entered();
            await new Promise((resolve) =>
              ctx.signal.addEventListener("abort", resolve),
            );
            throw new ConnectError("sheaf call cancelled", Code.Canceled);
          },
        });
      },
    });
    const logged: unknown[] = [];
    const wasError = console.error;
    console.error = (...args: unknown[]) => {
      logged.push(args);
    };
    const browser = new AbortController();
    const path = `${SERVICE}/ListProjects`;
    try {
      const answered = router(
        new Request(`http://localhost/api/rpc${path}`, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: "{}",
          signal: browser.signal,
        }),
        path,
      );
      await inside;
      browser.abort();
      const response = await answered;
      const body = (await response.json()) as { code?: string };
      expect(body.code).toBe("canceled");
    } finally {
      console.error = wasError;
    }
    expect(logged).toEqual([]);
  });

  test("an unverifiable caller is unauthenticated, not internal", async () => {
    const router = raising(
      new UnauthenticatedError("no IAP assertion on the request"),
    );
    const { status, body } = await send(router, "ListProjects", {});
    expect(status).toBe(401);
    expect(body?.code).toBe("unauthenticated");
    expect(JSON.stringify(body)).not.toContain("IAP assertion");
  });

  test.each([
    [
      "a damaged workspace",
      new WorkspaceDamagedError("refs.pb: truncated"),
      500,
      "data_loss",
    ],
    [
      "a lost race",
      new WorkspacePublishError("raceLost", "generation 9904"),
      409,
      "aborted",
    ],
    [
      "a moved branch",
      new WorkspacePublishError("branchMoved", "refs/heads/main moved"),
      400,
      "failed_precondition",
    ],
    [
      "a publish over a ceiling",
      new WorkspacePublishError("overCeiling", "313 MiB"),
      429,
      "resource_exhausted",
    ],
    [
      "a malformed publish",
      new WorkspacePublishError("malformed", "pack 0 hashes to 3be0…"),
      400,
      "invalid_argument",
    ],
  ] as const)(
    "%s reaches the browser as the sheaf service's own code",
    async (_name, error, wantStatus, wantCode) => {
      const { status, body } = await send(raising(error), "ListProjects", {});
      expect(status).toBe(wantStatus);
      expect(body?.code).toBe(wantCode);
    },
  );

  test("behind the boundary, a damaged workspace still reaches the caller as data_loss", async () => {
    // Connect answers data_loss with a 500, the status the boundary masks.
    const { status, body, headers } = await send(
      raising(new WorkspaceDamagedError("refs.pb: truncated")),
      "ListProjects",
      {},
    );
    expect(status).toBe(500);
    expect(body?.code).toBe("data_loss");
    expect(JSON.stringify(body)).not.toContain("refs.pb");
    expect(headers.get("cache-control")).toBe("private, no-store");
  });

  test("a malformed publish keeps the service's reason; the others a fixed phrase", async () => {
    // The reason describes the caller's own intent and pack; the rest carry nothing they act on.
    const malformed = await send(
      raising(new WorkspacePublishError("malformed", "pack 0 hashes to 3be0")),
      "ListProjects",
      {},
    );
    expect(malformed.body?.message).toBe("pack 0 hashes to 3be0");
    const damaged = await send(
      raising(new WorkspaceDamagedError("refs.pb: truncated at 4 bytes")),
      "ListProjects",
      {},
    );
    expect(JSON.stringify(damaged.body)).not.toContain("refs.pb");
  });

  test.each([
    Code.DataLoss,
    Code.Aborted,
    Code.FailedPrecondition,
    Code.Unavailable,
  ])("an upstream code %s the adapter did not type is masked", async (code) => {
    // Only the adapter's typed errors pass; the sheaf service's own ConnectError never does.
    const { status, body } = await send(
      raising(new ConnectError("sheaf detail", code)),
      "ListProjects",
      {},
    );
    expect(status).toBe(500);
    expect(body).toEqual({ code: "internal", message: INTERNAL_MESSAGE });
  });

  test.each([
    ["ResourceNotFoundError", 404, "not_found"],
    ["UnauthenticatedError", 401, "unauthenticated"],
    ["NoSessionStorageError", 400, "failed_precondition"],
    ["ClientInputError", 400, "invalid_argument"],
    ["WorkspaceDamagedError", 500, "data_loss"],
  ] as const)(
    "a %s minted by another module graph still maps by name",
    async (name, wantStatus, wantCode) => {
      // The backend is memoized on `globalThis` and its instances cross Next's
      // page/route module graphs, so a thrown error can reach the interceptor
      // carrying the right name on a foreign class object — `instanceof` is false
      // there, and the mapping must not fall back to the internal mask.
      const foreign = Object.assign(new Error("thrown across the graph seam"), {
        name,
      });
      const { status, body } = await send(raising(foreign), "ListProjects", {});
      expect(status).toBe(wantStatus);
      expect(body?.code).toBe(wantCode);
    },
  );

  test("a router without the identity layer serves nothing", async () => {
    // The chokepoint is wiring, so assert the failure mode when it is absent: handlers
    // fail closed rather than reaching the data plane with no caller.
    const unwired = createFetchRouter({
      grpc: false,
      grpcWeb: false,
      interceptors: [errors()],
      routes: (router) => {
        router.service(Workbench, workbenchService);
      },
    });
    const { status, body } = await send(unwired, "ListProjects", {});
    expect(status).toBe(500);
    expect(body?.code).toBe("internal");
  });
});
