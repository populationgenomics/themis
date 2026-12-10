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
import { run } from "@/app/api/_lib/http";
import { SampleMetadata } from "@/models/sample-metadata";
import {
  isRegistryUnavailableError,
  isResourceNotFoundError,
} from "../../errors";
import type { RangedBytes } from "../../ranged-read";
import { DatasetStorageTemplate } from "./config";
import { LiveReads, LiveReferenceGenome } from "./reads";
import { FakeObjectStorage } from "./stored-file.test-support";

// The live reads adapters against a gRPC server standing in for the sample metadata service, and a
// storage that holds seeded objects and lists what was asked of it: which object a read of a
// sample's file reads, and which locations it reads nothing for.

const closers: (() => Promise<void>)[] = [];
afterEach(async () => {
  for (const close of closers.splice(0)) await close();
});

const CRAM = new Uint8Array([40, 41, 42, 43, 44, 45]);
const CRAI = new Uint8Array([50, 51]);

/** The reads port of a deployment whose template is `gs://tst-{project}-main`, over a service
 *  that answers ResolveProjectSampleReads as `resolve` does and a storage that holds `objects`, by
 *  `bucket/object`. */
async function readsOver(
  resolve: ServiceImpl<typeof SampleMetadata>["resolveProjectSampleReads"],
  objects: ReadonlyMap<string, Uint8Array> = new Map([
    ["tst-ds-a-main/cram/s-712.cram", CRAM],
    ["tst-ds-a-main/cram/s-712.cram.crai", CRAI],
  ]),
): Promise<{ reads: LiveReads; storage: FakeObjectStorage }> {
  const server = http2.createServer(
    connectNodeAdapter({
      grpc: true,
      connect: false,
      grpcWeb: false,
      routes: (router) =>
        router.service(SampleMetadata, { resolveProjectSampleReads: resolve }),
    }),
  );
  const sessions = new Set<http2.ServerHttp2Session>();
  server.on("session", (session) => sessions.add(session));
  await new Promise<void>((done) =>
    server.listen(0, "127.0.0.1", () => done()),
  );
  closers.push(
    () =>
      new Promise((done) => {
        for (const session of sessions) session.destroy();
        server.close(() => done());
      }),
  );
  const { port } = server.address() as AddressInfo;
  const storage = new FakeObjectStorage(objects);
  return {
    reads: new LiveReads(
      createClient(
        SampleMetadata,
        createGrpcTransport({ baseUrl: `http://127.0.0.1:${port}` }),
      ),
      storage,
      DatasetStorageTemplate.parse("gs://tst-{project}-main"),
    ),
    storage,
  };
}

const SAMPLE = { projectId: "ds-a", familyId: "f-7", sampleId: "s-712" };

/** A read's limit that lies above every part these tests ask for. */
const LIMIT = 1024;

const read = () => ({
  range: { first: 1, last: 3 },
  longest: LIMIT,
  signal: new AbortController().signal,
});

const IN_STORAGE = {
  readsUri: "gs://tst-ds-a-main/cram/s-712.cram",
  indexUri: "gs://tst-ds-a-main/cram/s-712.cram.crai",
};

async function thrown(promise: Promise<unknown>): Promise<unknown> {
  return promise.then(
    () => {
      throw new Error("expected a failure");
    },
    (error: unknown) => error,
  );
}

/** The bytes of a read that was answered with a part of the file. */
async function bytesOf(answer: RangedBytes): Promise<number[]> {
  if (answer.kind !== "part") {
    throw new Error(`the read was answered ${answer.kind}`);
  }
  return [...new Uint8Array(await new Response(answer.body).arrayBuffer())];
}

describe("a read of a sample's aligned reads", () => {
  test("asks the service about the Project, the family and the sample it was given", async () => {
    const asked: unknown[] = [];
    const { reads } = await readsOver((request) => {
      asked.push({
        projectId: request.projectId,
        familyId: request.familyId,
        sampleId: request.sampleId,
      });
      return IN_STORAGE;
    });

    await reads.readSampleReads(SAMPLE, "reads", read());

    expect(asked).toEqual([SAMPLE]);
  });

  test("reads the range from the reads' object in the Project's dataset storage", async () => {
    const { reads, storage } = await readsOver(() => IN_STORAGE);

    const answer = await reads.readSampleReads(SAMPLE, "reads", read());

    expect(answer).toMatchObject({ kind: "part", start: 1, end: 4, size: 6 });
    expect(await bytesOf(answer)).toEqual([41, 42, 43]);
    expect(storage.asked).toEqual(["tst-ds-a-main/cram/s-712.cram"]);
  });

  test("reads the index's object for the index", async () => {
    const { reads, storage } = await readsOver(() => IN_STORAGE);

    const answer = await reads.readSampleReads(SAMPLE, "index", {
      range: null,
      longest: LIMIT,
      signal: new AbortController().signal,
    });

    expect(await bytesOf(answer)).toEqual([50, 51]);
    expect(storage.asked).toEqual(["tst-ds-a-main/cram/s-712.cram.crai"]);
  });

  // Each row: what the location is, the location, and a part of it that only the location holds.
  test.each([
    [
      "another Project's storage",
      "gs://tst-ds-b-main/cram/x-999.cram",
      "tst-ds-b-main",
    ],
    [
      "a bucket that only starts like the Project's",
      "gs://tst-ds-a-main-archive/x-999.cram",
      "archive",
    ],
    ["the bucket and no object", "gs://tst-ds-a-main/", "gs://"],
    [
      "no storage location at all",
      "https://tst-ds-a-main/cram/x-999.cram",
      "x-999",
    ],
    [
      "the Project's storage that steps out of it at once",
      "gs://tst-ds-a-main/../tst-ds-b-main/cram/x-999.cram",
      "tst-ds-b-main",
    ],
    [
      "the Project's storage that steps out of it below a directory",
      "gs://tst-ds-a-main/cram/../../tst-ds-b-main/x-999.cram",
      "tst-ds-b-main",
    ],
    [
      "the Project's storage that ends on a step up",
      "gs://tst-ds-a-main/x-999/..",
      "x-999",
    ],
    [
      "the Project's storage with a `.` segment",
      "gs://tst-ds-a-main/./cram/x-999.cram",
      "x-999",
    ],
    [
      "the Project's storage with an empty segment",
      "gs://tst-ds-a-main/cram//x-999.cram",
      "x-999",
    ],
    [
      "the Project's storage whose object name starts with a slash",
      "gs://tst-ds-a-main//x-999.cram",
      "x-999",
    ],
  ])(
    "asks storage for nothing at a location in %s, and the refusal does not repeat the location",
    async (_what, readsUri, onlyInLocation) => {
      const { reads, storage } = await readsOver(() => ({
        readsUri,
        indexUri: IN_STORAGE.indexUri,
      }));

      const raised = await thrown(
        reads.readSampleReads(SAMPLE, "reads", read()),
      );

      expect(storage.asked).toEqual([]);
      expect(raised).toBeInstanceOf(Error);
      // What is logged: the file asked for and the storage it has to lie in, which is configuration.
      const { message } = raised as Error;
      expect(message).toContain("s-712.cram");
      expect(message).toContain("tst-ds-a-main");
      expect(message).not.toContain(onlyInLocation);
    },
  );

  test("reads a location whose segments only hold dots among other characters", async () => {
    const { reads } = await readsOver(
      () => ({
        readsUri: "gs://tst-ds-a-main/cram.v2/..s-712...final.cram",
        indexUri: IN_STORAGE.indexUri,
      }),
      new Map([["tst-ds-a-main/cram.v2/..s-712...final.cram", CRAM]]),
    );

    const answer = await reads.readSampleReads(SAMPLE, "reads", read());

    expect(await bytesOf(answer)).toEqual([41, 42, 43]);
  });

  test("a refused location reaches the browser as a 500 that names no location", async () => {
    const { reads } = await readsOver(() => ({
      readsUri: "gs://tst-ds-b-main/cram/x-999.cram",
      indexUri: IN_STORAGE.indexUri,
    }));
    const wasError = console.error;
    console.error = () => {};
    let res: Response;
    try {
      res = await run(async () => {
        await reads.readSampleReads(SAMPLE, "reads", read());
        return new Response(null);
      });
    } finally {
      console.error = wasError;
    }

    expect(res.status).toBe(500);
    const body = await res.text();
    expect(body).not.toContain("tst-ds");
    expect(body).not.toContain("x-999");
  });

  test("the service's NOT_FOUND is the port's not-found, and storage is asked for nothing", async () => {
    const { reads, storage } = await readsOver(() => {
      throw new ConnectError("no aligned reads", Code.NotFound);
    });

    const raised = await thrown(reads.readSampleReads(SAMPLE, "reads", read()));

    expect(isResourceNotFoundError(raised)).toBe(true);
    expect(storage.asked).toEqual([]);
  });

  test("a registry that gave no answer is the port's unavailable", async () => {
    const { reads } = await readsOver(() => {
      throw new ConnectError("registry down", Code.Unavailable);
    });

    const raised = await thrown(reads.readSampleReads(SAMPLE, "reads", read()));

    expect(isRegistryUnavailableError(raised)).toBe(true);
  });
});

describe("a read of the reference genome", () => {
  test.each([
    ["sequence", "reference/broad/hg38_v0/genome.fa", [62, 99, 104], [62, 99]],
    [
      "index",
      "reference/broad/hg38_v0/genome.fa.fai",
      [99, 104, 114],
      [99, 104],
    ],
  ] as const)(
    "reads the %s from its object in the resources bucket",
    async (file, object, stored, firstTwo) => {
      const port = new LiveReferenceGenome(
        new FakeObjectStorage(
          new Map([[`tst-resources/${object}`, new Uint8Array(stored)]]),
        ),
        "tst-resources",
      );

      const answer = await port.readReference(file, {
        range: { first: 0, last: 1 },
        longest: LIMIT,
        signal: new AbortController().signal,
      });

      expect(await bytesOf(answer)).toEqual([...firstTwo]);
    },
  );
});
