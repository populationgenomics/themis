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
import { SampleMetadata } from "@/models/sample-metadata";
import {
  isRegistryFaultError,
  isRegistryUnavailableError,
  isResourceNotFoundError,
} from "../../errors";
import { loadSampleMetadataConfig } from "./config";
import {
  LiveProjectFamilies,
  SAMPLE_METADATA_DEADLINE_MS,
} from "./sample-metadata";
import { CLAIM_METADATA } from "./workspace";

// The live family port against a gRPC server standing in for the sample metadata service: what each
// call carries, and which of the service's codes reach the port's caller as which error.

const closers: (() => Promise<void>)[] = [];
afterEach(async () => {
  for (const close of closers.splice(0)) await close();
});

async function familiesOver(
  impl: Partial<ServiceImpl<typeof SampleMetadata>>,
  deadlineMs: number = SAMPLE_METADATA_DEADLINE_MS,
): Promise<LiveProjectFamilies> {
  const server = http2.createServer(
    connectNodeAdapter({
      grpc: true,
      connect: false,
      grpcWeb: false,
      routes: (router) => router.service(SampleMetadata, impl),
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
  return new LiveProjectFamilies(
    createClient(SampleMetadata, transport),
    deadlineMs,
  );
}

/** A request that never goes away: these calls are not about cancellation. */
const NEVER = new AbortController().signal;

/** A handler that never answers, as a stalled service does. */
const stall = () => new Promise<never>(() => {});

async function thrown(promise: Promise<unknown>): Promise<unknown> {
  return promise.then(
    () => {
      throw new Error("expected a failure");
    },
    (error: unknown) => error,
  );
}

describe("what a call carries", () => {
  test("a listing names the Project, and no session", async () => {
    const seen: { projectId: string; claim: boolean }[] = [];
    const families = await familiesOver({
      listProjectFamilies(request, context) {
        seen.push({
          projectId: request.projectId,
          claim: context.requestHeader.has(CLAIM_METADATA),
        });
        return { families: [{ familyId: "f-7", externalId: "fam-19" }] };
      },
    });
    const answer = await families.listProjectFamilies("ds-a", NEVER);
    expect(seen).toEqual([{ projectId: "ds-a", claim: false }]);
    expect(answer.families.map((family) => family.externalId)).toEqual([
      "fam-19",
    ]);
  });

  test("a description names the Project and the family, and no session", async () => {
    const seen: { projectId: string; familyId: string; claim: boolean }[] = [];
    const families = await familiesOver({
      describeProjectFamily(request, context) {
        seen.push({
          projectId: request.projectId,
          familyId: request.familyId,
          claim: context.requestHeader.has(CLAIM_METADATA),
        });
        return { familyId: "f-7", phenotypeOntologyRelease: "2026-09-01" };
      },
    });
    const answer = await families.describeProjectFamily("ds-a", "f-7", NEVER);
    expect(seen).toEqual([
      { projectId: "ds-a", familyId: "f-7", claim: false },
    ]);
    expect(answer.phenotypeOntologyRelease).toBe("2026-09-01");
  });
});

describe("the service's codes", () => {
  const calls: ReadonlyArray<
    [string, (families: LiveProjectFamilies) => Promise<unknown>]
  > = [
    ["a listing", (families) => families.listProjectFamilies("ds-a", NEVER)],
    [
      "a description",
      (families) => families.describeProjectFamily("ds-a", "f-7", NEVER),
    ],
  ];

  /** A service whose two web rpcs both answer with `error`. */
  const answering = (error: ConnectError) =>
    familiesOver({
      listProjectFamilies() {
        throw error;
      },
      describeProjectFamily() {
        throw error;
      },
    });

  test.each(calls)(
    "NOT_FOUND on %s is the port's not-found",
    async (_, call) => {
      const families = await answering(
        new ConnectError("no dataset", Code.NotFound),
      );
      expect(isResourceNotFoundError(await thrown(call(families)))).toBe(true);
    },
  );

  test.each(calls)(
    "FAILED_PRECONDITION on %s is a fault in the registry, with the service's message",
    async (_, call) => {
      const families = await answering(
        new ConnectError(
          "family 'f-7': the registry holds no external id for it",
          Code.FailedPrecondition,
        ),
      );
      const error = await thrown(call(families));
      expect(isRegistryFaultError(error)).toBe(true);
      expect((error as Error).message).toBe(
        "family 'f-7': the registry holds no external id for it",
      );
    },
  );

  test.each(calls)(
    "UNAVAILABLE on %s is no answer to be had",
    async (_, call) => {
      const families = await answering(
        new ConnectError(
          "the sample registry gave no usable answer",
          Code.Unavailable,
        ),
      );
      expect(isRegistryUnavailableError(await thrown(call(families)))).toBe(
        true,
      );
    },
  );

  test.each(calls)(
    "%s the service does not answer in time is no answer to be had",
    async (_, call) => {
      const families = await familiesOver(
        { listProjectFamilies: stall, describeProjectFamily: stall },
        50,
      );
      expect(isRegistryUnavailableError(await thrown(call(families)))).toBe(
        true,
      );
    },
  );

  test.each([Code.InvalidArgument, Code.PermissionDenied, Code.Internal])(
    "a code the contract gives the caller no reading of (%d) propagates as raised",
    async (code) => {
      const families = await answering(new ConnectError("as raised", code));
      const error = await thrown(families.listProjectFamilies("ds-a", NEVER));
      expect(error).toBeInstanceOf(ConnectError);
      expect((error as ConnectError).code).toBe(code);
    },
  );

  test("a call its caller abandoned ends as cancelled, not as an unavailable registry", async () => {
    const families = await familiesOver({ listProjectFamilies: stall });
    const abandoned = new AbortController();
    const pending = thrown(
      families.listProjectFamilies("ds-a", abandoned.signal),
    );
    abandoned.abort();
    const error = await pending;
    expect(isRegistryUnavailableError(error)).toBe(false);
    expect(ConnectError.from(error).code).toBe(Code.Canceled);
  });
});

describe("loadSampleMetadataConfig", () => {
  test("reads the service's URL", () => {
    expect(
      loadSampleMetadataConfig({
        THEMIS_SAMPLE_METADATA_URL: "https://sample-metadata.example",
      }),
    ).toEqual({ sampleMetadataUrl: "https://sample-metadata.example" });
  });

  test.each([
    ["unset", {}],
    ["empty", { THEMIS_SAMPLE_METADATA_URL: "" }],
    ["not https", { THEMIS_SAMPLE_METADATA_URL: "http://sample-metadata" }],
  ])("fails loud on a URL that is %s", (_name, env) => {
    expect(() => loadSampleMetadataConfig(env)).toThrow(
      "THEMIS_SAMPLE_METADATA_URL",
    );
  });
});
