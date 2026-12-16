import { afterEach, describe, expect, test } from "bun:test";
import http2 from "node:http2";
import type { AddressInfo } from "node:net";
import {
  Code,
  ConnectError,
  createClient,
  type ServiceImpl,
} from "@connectrpc/connect";
import {
  connectNodeAdapter,
  createGrpcTransport,
} from "@connectrpc/connect-node";
import { Splice, SpliceAi2NotScored_Reason } from "@/models/splice";
import { isSpliceDeadlineError, isSpliceUnavailableError } from "../../errors";
import { loadSpliceConfig } from "./config";
import { LiveSplice, SPLICE_DEADLINE_MS } from "./splice";
import { CLAIM_METADATA } from "./workspace";

// The live splice port against a gRPC server standing in for the evidence service: what a call
// carries, and which of the service's statuses reach the port's caller as which answer or error.

const closers: (() => Promise<void>)[] = [];
afterEach(async () => {
  for (const close of closers.splice(0)) await close();
});

async function spliceOver(
  impl: Partial<ServiceImpl<typeof Splice>>,
  deadlineMs: number = SPLICE_DEADLINE_MS,
): Promise<LiveSplice> {
  const server = http2.createServer(
    connectNodeAdapter({
      grpc: true,
      connect: false,
      grpcWeb: false,
      routes: (router) => router.service(Splice, impl),
    }),
  );
  const sessions = new Set<http2.ServerHttp2Session>();
  server.on("session", (session) => sessions.add(session));
  await new Promise<void>((resolve) =>
    server.listen(0, "127.0.0.1", () => resolve()),
  );
  closers.push(
    () =>
      new Promise((resolve) => {
        for (const session of sessions) session.destroy();
        server.close(() => resolve());
      }),
  );
  const { port } = server.address() as AddressInfo;
  const transport = createGrpcTransport({
    baseUrl: `http://127.0.0.1:${port}`,
  });
  return new LiveSplice(createClient(Splice, transport), deadlineMs);
}

/** A request that never goes away: these calls are not about cancellation. */
const NEVER = new AbortController().signal;

async function thrown(promise: Promise<unknown>): Promise<unknown> {
  return promise.then(
    () => {
      throw new Error("expected a failure");
    },
    (error: unknown) => error,
  );
}

describe("what a call carries", () => {
  test("the variant as it was given, and no session", async () => {
    const seen: { variant: string; claim: boolean }[] = [];
    const splice = await spliceOver({
      predictSpliceAi2(request, context) {
        seen.push({
          variant: request.variant,
          claim: context.requestHeader.has(CLAIM_METADATA),
        });
        return { answer: { case: "computed", value: { strands: [] } } };
      },
    });
    await splice.predictSpliceAi2("1-2000-AT-A", NEVER);
    expect(seen).toEqual([{ variant: "1-2000-AT-A", claim: false }]);
  });
});

describe("what the service's answer becomes", () => {
  test("scores are the answer's scores, whole", async () => {
    const splice = await spliceOver({
      predictSpliceAi2() {
        return {
          answer: {
            case: "precomputed",
            value: {
              scoreCutoff: 0.05,
              strands: [
                {
                  strand: -1,
                  genes: [{ symbol: "FIXTURE1" }],
                  donorLoss: [
                    {
                      deltaScore: 0.31,
                      distance: 2,
                      referenceScore: 0.88,
                      alternateScore: 0.57,
                    },
                    {
                      deltaScore: 0.07,
                      distance: -140,
                      referenceScore: 0.2,
                      alternateScore: 0.13,
                    },
                  ],
                  donorGain: [],
                },
              ],
            },
          },
          provenance: [{ source: "test release", datasetVersions: ["9.9"] }],
        };
      },
    });
    const { outcome } = await splice.predictSpliceAi2("1-1000-A-G", NEVER);
    if (outcome.case !== "scores") throw new Error("expected scores");
    const { answer, provenance } = outcome.value;
    if (answer.case !== "precomputed") throw new Error("expected precomputed");
    expect(answer.value.scoreCutoff).toBe(0.05);
    expect(
      answer.value.strands[0].donorLoss.map((site) => [
        site.deltaScore,
        site.distance,
      ]),
    ).toEqual([
      [0.31, 2],
      [0.07, -140],
    ]);
    expect(answer.value.strands[0].donorGain).toEqual([]);
    expect(provenance.map((one) => one.source)).toEqual(["test release"]);
  });

  test.each([
    [
      "INVALID_ARGUMENT",
      Code.InvalidArgument,
      SpliceAi2NotScored_Reason.VARIANT_INVALID,
    ],
    [
      "FAILED_PRECONDITION",
      Code.FailedPrecondition,
      SpliceAi2NotScored_Reason.POSITION_NOT_SERVED,
    ],
    [
      "NOT_FOUND",
      Code.NotFound,
      SpliceAi2NotScored_Reason.POSITION_NOT_SCORABLE,
    ],
  ])(
    "%s is the answer's reason, with the service's message as its detail",
    async (_, code, reason) => {
      // The message holds words of the other statuses, which a mapping by text would trip over.
      const message =
        "not found: the invalid position is unavailable past its deadline";
      const splice = await spliceOver({
        predictSpliceAi2() {
          throw new ConnectError(message, code);
        },
      });
      const { outcome } = await splice.predictSpliceAi2("Y-20000-A-G", NEVER);
      expect(outcome).toMatchObject({
        case: "notScored",
        value: { reason, detail: message },
      });
    },
  );

  test("UNAVAILABLE is a service that cannot answer now, to be asked again", async () => {
    const splice = await spliceOver({
      predictSpliceAi2() {
        throw new ConnectError("not found in time: invalid", Code.Unavailable);
      },
    });
    const error = await thrown(splice.predictSpliceAi2("1-2000-AT-A", NEVER));
    expect(isSpliceUnavailableError(error)).toBe(true);
  });

  test("the service's own DEADLINE_EXCEEDED is a call that ended at its deadline", async () => {
    const splice = await spliceOver({
      predictSpliceAi2() {
        throw new ConnectError("gave up after 75s", Code.DeadlineExceeded);
      },
    });
    const error = await thrown(splice.predictSpliceAi2("1-2000-AT-A", NEVER));
    expect(isSpliceDeadlineError(error)).toBe(true);
  });

  test("a service that does not answer within the port's deadline is a call that ended at its deadline", async () => {
    const splice = await spliceOver(
      { predictSpliceAi2: () => new Promise<never>(() => {}) },
      50,
    );
    const error = await thrown(splice.predictSpliceAi2("1-2000-AT-A", NEVER));
    expect(isSpliceDeadlineError(error)).toBe(true);
  });

  test.each([
    ["PERMISSION_DENIED", Code.PermissionDenied],
    ["UNIMPLEMENTED", Code.Unimplemented],
    ["INTERNAL", Code.Internal],
    ["RESOURCE_EXHAUSTED", Code.ResourceExhausted],
  ])(
    "%s, which the contract does not give this rpc, is raised as it came",
    async (_, code) => {
      const splice = await spliceOver({
        predictSpliceAi2() {
          throw new ConnectError("the service's own words", code);
        },
      });
      const error = await thrown(splice.predictSpliceAi2("1-2000-AT-A", NEVER));
      expect(error).toBeInstanceOf(ConnectError);
      expect((error as ConnectError).code).toBe(code);
    },
  );

  test("a refusal with no message is a fault, since the page would have nothing to show", async () => {
    const splice = await spliceOver({
      predictSpliceAi2() {
        throw new ConnectError("", Code.NotFound);
      },
    });
    const error = await thrown(splice.predictSpliceAi2("1-50000-G-C", NEVER));
    expect(error).not.toBeInstanceOf(ConnectError);
    expect((error as Error).message).toContain("no message");
  });

  test("a call its caller abandoned is raised as it came, and is no reason", async () => {
    const controller = new AbortController();
    const splice = await spliceOver({
      predictSpliceAi2() {
        controller.abort();
        return new Promise<never>(() => {});
      },
    });
    const error = await thrown(
      splice.predictSpliceAi2("1-2000-AT-A", controller.signal),
    );
    expect(error).toBeInstanceOf(ConnectError);
    expect((error as ConnectError).code).toBe(Code.Canceled);
  });
});

describe("the splice look-up's config", () => {
  test("needs the evidence service's address and nothing else", () => {
    expect(
      loadSpliceConfig({ THEMIS_EVIDENCE_URL: "https://evidence.example" }),
    ).toEqual({ evidenceUrl: "https://evidence.example" });
  });

  test.each([
    ["unset", {}],
    ["blank", { THEMIS_EVIDENCE_URL: " " }],
    ["no https URL", { THEMIS_EVIDENCE_URL: "http://evidence.example" }],
  ])("an address that is %s is refused", (_, env) => {
    expect(() => loadSpliceConfig(env)).toThrow("THEMIS_EVIDENCE_URL");
  });
});
