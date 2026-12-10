import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { inspect } from "node:util";
import { create } from "@bufbuild/protobuf";
import { pipeToNodeResponse } from "next/dist/server/pipe-readable";
import { LONGEST_PART } from "@/app/api/_lib/ranged";
import {
  GET as getReads,
  HEAD as headReads,
} from "@/app/api/analyses/[analysisId]/reads/[file]/route";
import {
  GET as getReference,
  HEAD as headReference,
} from "@/app/api/reference/broad-hg38/[file]/route";
import {
  GetAccessResponseSchema,
  ProjectGrantSchema,
  Role,
} from "@/gen/themis/rpc/auth_pb";
import { AffectedStatus, FileSetKind, Sex } from "@/models/sample-metadata";
import { createAnalysisPorts } from "@/server/adapters/fixture";
import {
  FIXTURE_PROJECT,
  SECOND_FIXTURE_PROJECT,
} from "@/server/adapters/fixture/access";
import {
  FixtureReads,
  FixtureReferenceGenome,
} from "@/server/adapters/fixture/reads";
import { FixtureProjectFamilies } from "@/server/adapters/fixture/sample-metadata";
import { LiveReferenceGenome } from "@/server/adapters/live/reads";
import {
  DESCRIBE_DEADLINE_MS,
  type ObjectStorage,
  storedFile,
} from "@/server/adapters/live/stored-file";
import {
  FakeObjectStorage,
  storageError,
} from "@/server/adapters/live/stored-file.test-support";
import { buildGate, type Gate } from "@/server/admission";
import {
  RegistryUnavailableError,
  UnauthenticatedError,
} from "@/server/errors";
import type {
  AnalysisPorts,
  ReadsPort,
  ReferenceGenomePort,
} from "@/server/ports";
import { rangedBytes } from "@/server/ranged-read";

// The reads view's two routes on the fixture backend, over a registry and files the tests seed: who
// is served which bytes of which file of which sample, and what everyone else is answered. Here
// and not beside the routes because it seeds the fixture's adapters, which nothing under `src/app`
// may import.

const CRAM = new Uint8Array([20, 21, 22, 23, 24, 25, 26, 27]);
const CRAI = new Uint8Array([30, 31, 32]);

const FAULT = "member 'p-s-faulty' of family 'f-3': a sample is listed twice";

/** A registry whose first fixture Project holds three families, each of one member whose one sample
 *  has aligned reads: `f-1` with `s-child`, `f-2` with `s-other`, and `f-3` with `s-faulty`, whose
 *  record is at fault. */
function registry(): FixtureProjectFamilies {
  const family = (familyId: string, sampleId: string) => ({
    familyId,
    externalId: `TST-${familyId}`,
    description: "",
    members: [
      {
        participantId: `p-${sampleId}`,
        externalId: `TST-${sampleId}`,
        sex: Sex.FEMALE,
        affected: AffectedStatus.AFFECTED,
        samples: [{ sampleId, sequencingType: "genome" }],
      },
    ],
    fileSets: [{ kind: FileSetKind.ALIGNED_READS, sampleIds: [sampleId] }],
  });
  return new FixtureProjectFamilies(
    new Map([
      [
        FIXTURE_PROJECT,
        [
          family("f-1", "s-child"),
          family("f-2", "s-other"),
          { ...family("f-3", "s-faulty"), fault: FAULT },
        ],
      ],
    ]),
  );
}

interface Composition {
  analysisPorts?: AnalysisPorts;
  reads?: ReadsPort;
  referenceGenome?: ReferenceGenomePort;
}

interface Globals {
  __themisGate?: Gate;
  __themisComposition?: Composition;
}

const globals = globalThis as typeof globalThis & Globals;
let savedBackend: string | undefined;
let savedGate: Gate | undefined;
let savedComposition: Composition | undefined;
let savedInfo: typeof console.info;
let ports: AnalysisPorts;

beforeEach(() => {
  savedBackend = process.env.THEMIS_BACKEND;
  savedGate = globals.__themisGate;
  savedComposition = globals.__themisComposition;
  // Every served read is logged; a test that asserts on the log captures it with `logged`.
  savedInfo = console.info;
  console.info = () => {};
  process.env.THEMIS_BACKEND = "fixture";
  globals.__themisGate = buildGate({ THEMIS_BACKEND: "fixture" });
  ports = createAnalysisPorts();
  globals.__themisComposition = {
    analysisPorts: ports,
    reads: new FixtureReads(
      registry(),
      new Map([
        ["s-child.cram", CRAM],
        ["s-child.cram.crai", CRAI],
        ["s-other.cram", CRAM],
      ]),
    ),
    referenceGenome: new FixtureReferenceGenome({}),
  };
});

afterEach(() => {
  if (savedBackend === undefined) delete process.env.THEMIS_BACKEND;
  else process.env.THEMIS_BACKEND = savedBackend;
  globals.__themisGate = savedGate;
  globals.__themisComposition = savedComposition;
  console.info = savedInfo;
});

/** An Analysis in the first fixture Project: a case analysis of `familyId`, or a free-form one for
 *  null. */
function analysisOf(familyId: string | null): string {
  if (ports.documents === null) throw new Error("the fixture seeds documents");
  return ports.documents.seedDocument(
    FIXTURE_PROJECT,
    "a seeded document",
    { "document.md": "# A document\n" },
    familyId,
  ).id;
}

function reads(
  analysisId: string,
  file: string,
  headers: Record<string, string> = {},
  signal?: AbortSignal,
): Promise<Response> {
  return getReads(
    new Request(
      `https://themis.example/api/analyses/${analysisId}/reads/${file}`,
      { headers, signal },
    ),
    { params: Promise.resolve({ analysisId, file }) },
  );
}

const NOT_FOUND = {
  error: { code: "not_found", message: "resource not found" },
};

const bytesOf = async (res: Response): Promise<number[]> => [
  ...new Uint8Array(await res.arrayBuffer()),
];

/** Make the caller a curator of the second fixture Project alone. */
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

function refuseEveryCredential(): void {
  const base = buildGate({ THEMIS_BACKEND: "fixture" });
  globals.__themisGate = {
    identity: {
      async authenticate() {
        throw new UnauthenticatedError("no IAP assertion");
      },
    },
    access: base.access,
  };
}

/** Swap the reads port for one that fails the request with a 500 if a sample's reads are asked
 *  of it. */
function lookUpNoSample(): void {
  globals.__themisComposition = {
    ...globals.__themisComposition,
    reads: {
      async readSampleReads() {
        throw new Error("a sample was looked up");
      },
    },
  };
}

function admitToNoProject(): void {
  const base = buildGate({ THEMIS_BACKEND: "fixture" });
  globals.__themisGate = {
    identity: base.identity,
    access: {
      async getAccess() {
        return create(GetAccessResponseSchema, { projects: [] });
      },
    },
  };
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

/** Swap the reads port for one that reads every file as the live backend reads one: through the
 *  live adapter's reader, from the object `cram/<sample id>.<file>` of the bucket
 *  `tst-fixture-main` of `storage`, which has `describeDeadlineMs` to describe it. */
function readFrom(
  storage: ObjectStorage,
  describeDeadlineMs: number = DESCRIBE_DEADLINE_MS,
): void {
  globals.__themisComposition = {
    ...globals.__themisComposition,
    reads: {
      async readSampleReads(sample, file, read) {
        const name = `${sample.sampleId}.${file}`;
        return rangedBytes(
          await storedFile(storage, "tst-fixture-main", `cram/${name}`, name, {
            signal: read.signal,
            deadlineMs: describeDeadlineMs,
          }),
          read,
        );
      },
    },
  };
}

/** A storage whose every object holds `size` bytes, for a test that takes none of them: the body
 *  of an answer is read from storage only as its reader asks. */
function holding(size: number): ObjectStorage {
  return {
    async describe() {
      return { size, generation: "1764720000000001" };
    },
    bytes() {
      throw new Error("the test reads no byte of an answer's body");
    },
  };
}

/** A storage that never answers a question about an object; `asked` runs when it is asked one. */
function neverDescribing(asked: () => void = () => {}): ObjectStorage {
  return {
    describe() {
      asked();
      return new Promise(() => {});
    },
    bytes() {
      throw new Error("no bytes are read of an object that was not described");
    },
  };
}

/** A storage that fails every question about an object with `failure`. */
function failingWith(failure: Error): ObjectStorage {
  return {
    async describe() {
      throw failure;
    },
    bytes() {
      throw new Error("no bytes are read of an object that was not described");
    },
  };
}

/** What storage answers an account that lacks the read grant: its words name the account and
 *  where the object lies. */
const REFUSAL = storageError(
  403,
  "forbidden",
  "web@tst-project.example does not have storage.objects.get access to tst-fixture-main/cram/s-child.reads",
);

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
describe("GET /api/analyses/[analysisId]/reads/[file]", () => {
  test("a member of the Analysis's Project reads a range of a sample's CRAM", async () => {
    const res = await reads(analysisOf("f-1"), "s-child.cram", {
      range: "bytes=2-5",
    });
    expect(res.status).toBe(206);
    expect(await bytesOf(res)).toEqual([22, 23, 24, 25]);
    expect(res.headers.get("content-range")).toBe("bytes 2-5/8");
    expect(res.headers.get("accept-ranges")).toBe("bytes");
    expect(res.headers.get("content-type")).toBe("application/octet-stream");
  });

  // The framework sends a route's answer in chunks and drops a stated length. Were it to pass one
  // on, an answer of 32 MiB with a stated length would meet the platform's limit on a response
  // that is not sent in chunks.
  test.each([
    ["a range of the CRAM", "s-child.cram", { range: "bytes=2-5" }, 206],
    ["the index whole", "s-child.cram.crai", {} as Record<string, string>, 200],
  ])(
    "the answer with %s states no length",
    async (_what, file, headers, status) => {
      const res = await reads(analysisOf("f-1"), file, headers);

      expect(res.status).toBe(status);
      expect(res.headers.get("content-length")).toBeNull();
    },
  );

  test.each([
    ["bytes=6-", [26, 27], "bytes 6-7/8"],
    ["bytes=-3", [25, 26, 27], "bytes 5-7/8"],
    ["bytes=0-0", [20], "bytes 0-0/8"],
    // A viewer's read of a fixed size runs past the end of the file.
    ["bytes=6-40", [26, 27], "bytes 6-7/8"],
    ["Bytes=2-3", [22, 23], "bytes 2-3/8"],
  ])(
    "the range %p is served as the part of the file it names",
    async (range, part, contentRange) => {
      const res = await reads(analysisOf("f-1"), "s-child.cram", { range });
      expect(res.status).toBe(206);
      expect(await bytesOf(res)).toEqual(part);
      expect(res.headers.get("content-range")).toBe(contentRange);
    },
  );

  test("a family's reads are kept by no cache", async () => {
    const res = await reads(analysisOf("f-1"), "s-child.cram", {
      range: "bytes=2-5",
    });
    expect(res.headers.get("cache-control")).toBe("private, no-store");
  });

  test("a request for the CRAM without a range is refused, and no sample is looked up", async () => {
    const analysisId = analysisOf("f-1");
    lookUpNoSample();
    const res = await reads(analysisId, "s-child.cram");
    expect(res.status).toBe(400);
    expect(await res.json()).toEqual({
      error: {
        code: "invalid_argument",
        message:
          "this file is served in parts only: the request has to carry a Range header",
      },
    });
  });

  test.each(["bytes=0-1,4-5", "bytes=5-2", "bytes=a-b", "bytes=-", "bytes=2"])(
    "the Range header %p is refused, and no sample is looked up",
    async (range) => {
      const analysisId = analysisOf("f-1");
      lookUpNoSample();
      const res = await reads(analysisId, "s-child.cram.crai", { range });
      expect(res.status).toBe(400);
      expect(await res.json()).toEqual({
        error: {
          code: "invalid_argument",
          message: "the Range header has to name one range of bytes",
        },
      });
    },
  );

  test("a range that starts past the end of the file answers 416 with the file's size", async () => {
    const res = await reads(analysisOf("f-1"), "s-child.cram", {
      range: "bytes=8-12",
    });
    expect(res.status).toBe(416);
    expect(res.headers.get("content-range")).toBe("bytes */8");
  });

  test("the index is the sample's `.cram.crai`, served whole to a request without a range", async () => {
    const res = await reads(analysisOf("f-1"), "s-child.cram.crai");
    expect(res.status).toBe(200);
    expect(await bytesOf(res)).toEqual([30, 31, 32]);
    expect(res.headers.get("content-range")).toBeNull();
  });

  test("a range of the index is served as a range", async () => {
    const res = await reads(analysisOf("f-1"), "s-child.cram.crai", {
      range: "bytes=1-2",
    });
    expect(res.status).toBe(206);
    expect(await bytesOf(res)).toEqual([31, 32]);
  });

  test("a Range header of a unit other than bytes is ignored", async () => {
    const res = await reads(analysisOf("f-1"), "s-child.cram.crai", {
      range: "items=0-1",
    });
    expect(res.status).toBe(200);
    expect(await bytesOf(res)).toEqual([30, 31, 32]);
  });

  test("a caller outside the Analysis's Project is answered not found, and storage is asked for nothing", async () => {
    const analysisId = analysisOf("f-1");
    const storage = new FakeObjectStorage(
      new Map([["tst-fixture-main/cram/s-child.reads", CRAM]]),
    );
    readFrom(storage);
    admitToSecondProjectOnly();
    const res = await reads(analysisId, "s-child.cram", {
      range: "bytes=2-5",
    });
    expect(res.status).toBe(404);
    expect(await res.json()).toEqual(NOT_FOUND);
    expect(storage.asked).toEqual([]);
  });

  test("an Analysis that does not exist is answered as one outside the caller's Projects is", async () => {
    const res = await reads("an_absent", "s-child.cram", {
      range: "bytes=2-5",
    });
    expect(res.status).toBe(404);
    expect(await res.json()).toEqual(NOT_FOUND);
  });

  test("an Analysis of a scenario that names no family has no reads, and no sample is looked up", async () => {
    const analysisId = analysisOf(null);
    lookUpNoSample();
    const res = await reads(analysisId, "s-child.cram", {
      range: "bytes=2-5",
    });
    expect(res.status).toBe(404);
    expect(await res.json()).toEqual(NOT_FOUND);
  });

  test("a sample of another family of the same Project is not found", async () => {
    const res = await reads(analysisOf("f-1"), "s-other.cram", {
      range: "bytes=2-5",
    });
    expect(res.status).toBe(404);
    expect(await res.json()).toEqual(NOT_FOUND);
  });

  test.each([
    "s-child.bam",
    "s-child",
    "s-child.cram.crai.gz",
    ".cram",
    "s child.cram",
    "f-2%2Fs-other.cram",
    "../s-other.cram",
  ])(
    "the file name %p is not found, and no sample is looked up",
    async (file) => {
      const analysisId = analysisOf("f-1");
      lookUpNoSample();
      const res = await reads(analysisId, file, { range: "bytes=2-5" });
      expect(res.status).toBe(404);
      expect(await res.json()).toEqual(NOT_FOUND);
    },
  );

  test("a request with no verifiable credential is refused 401", async () => {
    const analysisId = analysisOf("f-1");
    refuseEveryCredential();
    const res = await reads(analysisId, "s-child.cram", {
      range: "bytes=2-5",
    });
    expect(res.status).toBe(401);
  });

  test("a caller the deployment does not admit is refused 403", async () => {
    const analysisId = analysisOf("f-1");
    admitToNoProject();
    const res = await reads(analysisId, "s-child.cram", {
      range: "bytes=2-5",
    });
    expect(res.status).toBe(403);
  });

  test("a fault in the registry's record of the family answers 409 without the registry's words", async () => {
    const analysisId = analysisOf("f-3");
    const { res } = await logged(() =>
      reads(analysisId, "s-faulty.cram", { range: "bytes=2-5" }),
    );
    expect(res.status).toBe(409);
    expect(await res.json()).toEqual({
      error: {
        code: "failed_precondition",
        message: "the sample registry's record is faulty",
      },
    });
  });

  test("a registry that gave no answer answers 503", async () => {
    const analysisId = analysisOf("f-1");
    globals.__themisComposition = {
      ...globals.__themisComposition,
      reads: {
        async readSampleReads() {
          throw new RegistryUnavailableError("the registry timed out");
        },
      },
    };
    const { res } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );
    expect(res.status).toBe(503);
    expect(await res.json()).toEqual({
      error: {
        code: "unavailable",
        message: "the sample registry gave no usable answer",
      },
    });
  });

  test("a not-found answer is kept by no cache, as the reads are", async () => {
    const res = await reads("an_absent", "s-child.cram", {
      range: "bytes=2-5",
    });

    expect(res.status).toBe(404);
    expect(res.headers.get("cache-control")).toBe("private, no-store");
  });
});

describe("the log of a failure of the sample registry behind a read", () => {
  test("a fault in the registry's record is one warning with the caller, the file and the registry's words", async () => {
    const analysisId = analysisOf("f-3");
    callAs("curator-7@example.org");

    const { info, failures } = await logged(() =>
      reads(analysisId, "s-faulty.cram", { range: "bytes=2-5" }),
    );

    expect(info).toEqual([]);
    expect(failures.map((line) => JSON.parse(line))).toEqual([
      {
        severity: "WARNING",
        message: "the sample registry's record is faulty",
        caller: "curator-7@example.org",
        analysisId,
        sampleId: "s-faulty",
        file: "reads",
        error: "RegistryFaultError",
        detail: "member 'p-s-faulty' of family 'f-3': a sample is listed twice",
      },
    ]);
  });

  test("a registry that gave no answer is one error with what the service said", async () => {
    const analysisId = analysisOf("f-1");
    globals.__themisComposition = {
      ...globals.__themisComposition,
      reads: {
        async readSampleReads() {
          throw new RegistryUnavailableError("the registry timed out", {
            cause: new Error("upstream 10.0.0.7 refused"),
          });
        },
      },
    };

    const { failures } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );

    expect(failures).toHaveLength(1);
    expect(JSON.parse(failures[0])).toMatchObject({
      severity: "ERROR",
      message: "the sample registry gave no answer",
      sampleId: "s-child",
      error: "RegistryUnavailableError",
      detail: "the registry timed out",
    });
    expect(failures[0]).not.toContain("10.0.0.7");
  });
});

describe("the log of the reads served of a sample", () => {
  test("a served range is logged with its caller, Analysis, sample, file and bytes, and without where the file lies", async () => {
    const analysisId = analysisOf("f-1");
    callAs("curator-7@example.org");
    readFrom(
      new FakeObjectStorage(
        new Map([["tst-fixture-main/cram/s-child.reads", CRAM]]),
      ),
    );

    const { res, info } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );

    expect(res.status).toBe(206);
    expect(info.map((line) => JSON.parse(line))).toEqual([
      {
        severity: "INFO",
        message: "served a sample's aligned reads",
        caller: "curator-7@example.org",
        analysisId,
        sampleId: "s-child",
        file: "reads",
        range: "bytes 2-5/8",
      },
    ]);
  });

  test("an index served whole is logged with all of its bytes", async () => {
    const analysisId = analysisOf("f-1");

    const { info } = await logged(() => reads(analysisId, "s-child.cram.crai"));

    expect(info.map((line) => JSON.parse(line).range)).toEqual(["bytes 0-2/3"]);
  });

  test("a read that is refused logs no served read", async () => {
    const analysisId = analysisOf("f-1");
    admitToSecondProjectOnly();

    const { res, info } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );

    expect(res.status).toBe(404);
    expect(info).toEqual([]);
  });

  test("a range past the end of the file logs no served read", async () => {
    const analysisId = analysisOf("f-1");

    const { res, info } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=8-12" }),
    );

    expect(res.status).toBe(416);
    expect(info).toEqual([]);
  });
});

/** What a range is answered with whose part is longer than the routes serve. */
const TOO_LONG = {
  error: {
    code: "invalid_argument",
    message: `this file is served in parts of at most ${LONGEST_PART} bytes: the range asked for is longer`,
  },
};

/** What a request without a range is answered with for a file that is served whole and is longer
 *  than the routes serve. */
const WHOLE_TOO_LONG = {
  error: {
    code: "invalid_argument",
    message: `this file is served in parts of at most ${LONGEST_PART} bytes: the whole file is longer`,
  },
};

describe("the longest part of a sample's CRAM that one answer carries", () => {
  // A CRAM that holds 100 bytes more than the longest part: bytes 0 to LAST.
  const SIZE = LONGEST_PART + 100;
  const LAST = SIZE - 1;

  test.each([
    [
      "of exactly the longest part",
      `bytes=0-${LONGEST_PART - 1}`,
      `bytes 0-${LONGEST_PART - 1}/${SIZE}`,
    ],
    [
      "that is open-ended and reaches exactly the longest part",
      "bytes=100-",
      `bytes 100-${LAST}/${SIZE}`,
    ],
    [
      "that is a suffix of exactly the longest part",
      `bytes=-${LONGEST_PART}`,
      `bytes 100-${LAST}/${SIZE}`,
    ],
    // A viewer's read of a fixed size runs past the end of the file.
    [
      "that names more, and that the file's end cuts to the longest part",
      `bytes=100-${SIZE + 5000}`,
      `bytes 100-${LAST}/${SIZE}`,
    ],
  ])("a range %s is served", async (_what, range, contentRange) => {
    const analysisId = analysisOf("f-1");
    readFrom(holding(SIZE));

    const res = await reads(analysisId, "s-child.cram", { range });

    expect(res.status).toBe(206);
    expect(res.headers.get("content-range")).toBe(contentRange);
  });

  test.each([
    ["one byte longer than the longest part", `bytes=0-${LONGEST_PART}`],
    ["that is open-ended from the first byte", "bytes=0-"],
    ["that is a suffix longer than the file", "bytes=-999999999999999"],
  ])("a range %s is refused, and logs no served read", async (_what, range) => {
    const analysisId = analysisOf("f-1");
    readFrom(holding(SIZE));

    const { res, info } = await logged(() =>
      reads(analysisId, "s-child.cram", { range }),
    );

    expect(res.status).toBe(400);
    expect(await res.json()).toEqual(TOO_LONG);
    expect(info).toEqual([]);
  });
});

describe("the longest index of a sample's CRAM that one answer carries", () => {
  // The registry's record says where an index lies, so a faulty record can name an object of
  // any size as one.
  test("an index of exactly the longest part is served whole", async () => {
    const analysisId = analysisOf("f-1");
    readFrom(holding(LONGEST_PART));

    const res = await reads(analysisId, "s-child.cram.crai");

    expect(res.status).toBe(200);
  });

  test("an index one byte longer is refused whole, and logs no served read", async () => {
    const analysisId = analysisOf("f-1");
    readFrom(holding(LONGEST_PART + 1));

    const { res, info } = await logged(() =>
      reads(analysisId, "s-child.cram.crai"),
    );

    expect(res.status).toBe(400);
    expect(await res.json()).toEqual(WHOLE_TOO_LONG);
    expect(info).toEqual([]);
  });

  test("a range of an index that is longer than the longest part is refused", async () => {
    const analysisId = analysisOf("f-1");
    readFrom(holding(LONGEST_PART + 1));

    const res = await reads(analysisId, "s-child.cram.crai", {
      range: "bytes=0-",
    });

    expect(res.status).toBe(400);
    expect(await res.json()).toEqual(TOO_LONG);
  });

  test("a range of the longest part of a longer index is served", async () => {
    const analysisId = analysisOf("f-1");
    readFrom(holding(LONGEST_PART + 1));

    const res = await reads(analysisId, "s-child.cram.crai", {
      range: `bytes=1-${LONGEST_PART}`,
    });

    expect(res.status).toBe(206);
    expect(res.headers.get("content-range")).toBe(
      `bytes 1-${LONGEST_PART}/${LONGEST_PART + 1}`,
    );
  });
});

describe("a HEAD of a route of the reads view", () => {
  test.each([
    ["a sample's reads", headReads],
    ["the reference genome", headReference],
  ])(
    "a HEAD of %s is refused 405 and logs no served read",
    async (_of, head) => {
      const { res, info } = await logged(async () => head());

      expect(res.status).toBe(405);
      expect(res.headers.get("allow")).toBe("GET");
      expect(info).toEqual([]);
    },
  );
});

describe("a read of a sample's file that storage does not serve", () => {
  test("an object that storage does not hold is answered not found", async () => {
    const analysisId = analysisOf("f-1");
    readFrom(new FakeObjectStorage(new Map()));

    const { res } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );

    expect(res.status).toBe(404);
    expect(await res.json()).toEqual(NOT_FOUND);
  });

  test("a refusal of the web service's account answers 502 and names the missing grant", async () => {
    const analysisId = analysisOf("f-1");
    readFrom(failingWith(REFUSAL));

    const { res } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );

    expect(res.status).toBe(502);
    expect(await res.json()).toEqual({
      error: {
        code: "storage_refused",
        message:
          "storage refused the web service's read: its account most likely lacks the read grant on this storage",
      },
    });
  });

  test("the answer to a read that storage fails is kept by no cache, as the reads are", async () => {
    const analysisId = analysisOf("f-1");
    readFrom(failingWith(REFUSAL));

    const { res } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );

    expect(res.status).toBe(502);
    expect(res.headers.get("cache-control")).toBe("private, no-store");
  });

  test.each([
    ["answered 503", storageError(503, "backendError", "Backend Error")],
    [
      "could not be reached",
      Object.assign(new Error("getaddrinfo ENOTFOUND storage.tst.example"), {
        code: "ENOTFOUND",
      }),
    ],
  ])("a storage that %s answers 503", async (_how, failure) => {
    const analysisId = analysisOf("f-1");
    readFrom(failingWith(failure));

    const { res } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );

    expect(res.status).toBe(503);
    expect(await res.json()).toEqual({
      error: {
        code: "storage_unavailable",
        message: "storage gave no usable answer",
      },
    });
  });

  test("a storage that does not describe the file within its deadline answers 503", async () => {
    const analysisId = analysisOf("f-1");
    readFrom(neverDescribing(), 5);

    const { res } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );

    expect(res.status).toBe(503);
    expect(await res.json()).toEqual({
      error: {
        code: "storage_unavailable",
        message: "storage gave no usable answer",
      },
    });
  });

  test("a request that goes while storage describes the file is answered then, long before the deadline", async () => {
    const analysisId = analysisOf("f-1");
    const request = new AbortController();
    readFrom(
      neverDescribing(() => request.abort()),
      DESCRIBE_DEADLINE_MS,
    );

    const { res } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }, request.signal),
    );

    // What an abandoned call is answered with, which nobody reads.
    expect(res.status).toBe(500);
  });

  test("a read that breaks off on the way ends the response after the bytes that arrived", async () => {
    const analysisId = analysisOf("f-1");
    readFrom({
      async describe() {
        return { size: 8, generation: "1764720000000001" };
      },
      async *bytes() {
        yield new Uint8Array([22, 23]);
        throw new Error("socket hang up");
      },
    });

    const { res } = await logged(async () => {
      const answered = await reads(analysisId, "s-child.cram", {
        range: "bytes=2-5",
      });
      const reader = answered.body?.getReader();
      if (reader === undefined) throw new Error("the answer has no body");
      expect([...((await reader.read()).value ?? [])]).toEqual([22, 23]);
      await expect(reader.read()).rejects.toThrow();
      return answered;
    });

    expect(res.status).toBe(206);
    expect(res.headers.get("content-range")).toBe("bytes 2-5/8");
  });
});

describe("the log of a read of a sample's file that storage fails", () => {
  test("a refusal is one error with the caller, the file, storage's status and its reason, and nothing else of storage's answer", async () => {
    const analysisId = analysisOf("f-1");
    callAs("curator-7@example.org");
    readFrom(
      failingWith(
        storageError(
          403,
          "forbidden",
          "web@tst-project.example does not have storage.objects.get access to tst-fixture-main/cram/s-child.reads",
        ),
      ),
    );

    const { info, failures } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );

    expect(info).toEqual([]);
    expect(failures.map((line) => JSON.parse(line))).toEqual([
      {
        severity: "ERROR",
        message: "storage refused the web service's read",
        caller: "curator-7@example.org",
        analysisId,
        sampleId: "s-child",
        file: "reads",
        error: "StorageRefusedError",
        storageStatus: 403,
        storageReason: "forbidden",
      },
    ]);
  });

  test.each([
    ["the account storage names", "web@tst-project.example"],
    ["where storage says the object lies", "tst-fixture-main/cram"],
    ["the permission storage names", "storage.objects.get"],
    ["a header of storage's response", "x-guploader-uploadid"],
    ["the body of storage's response", "domain"],
    ["a frame of a stack", ".ts:"],
  ])("the line of a refusal does not hold %s", async (_what, text) => {
    const analysisId = analysisOf("f-1");
    readFrom(
      failingWith(
        storageError(
          403,
          "forbidden",
          "web@tst-project.example does not have storage.objects.get access to tst-fixture-main/cram/s-child.reads",
        ),
      ),
    );

    const { failures } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );

    expect(failures).toHaveLength(1);
    expect(failures[0]).not.toContain(text);
  });

  test("an object that storage does not hold is one warning, without where the object was looked for", async () => {
    const analysisId = analysisOf("f-1");
    readFrom(new FakeObjectStorage(new Map()));

    const { failures } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );

    expect(failures).toHaveLength(1);
    expect(JSON.parse(failures[0])).toMatchObject({
      severity: "WARNING",
      message: "storage holds no object where the file is placed",
      sampleId: "s-child",
      file: "reads",
      error: "StorageMissingError",
      storageStatus: 404,
      storageReason: "notFound",
    });
    expect(failures[0]).not.toContain("tst-fixture-main");
  });

  test("a storage that answered 503 is one error with that status and storage's reason", async () => {
    const analysisId = analysisOf("f-1");
    readFrom(
      failingWith(
        storageError(503, "backendError", "Backend Error at tst-zone-b"),
      ),
    );

    const { failures } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );

    expect(failures).toHaveLength(1);
    expect(JSON.parse(failures[0])).toMatchObject({
      severity: "ERROR",
      message: "storage gave no usable answer",
      error: "StorageUnavailableError",
      storageStatus: 503,
      storageReason: "backendError",
    });
    expect(failures[0]).not.toContain("tst-zone-b");
  });

  test("a storage that could not be reached is one error with the system's code and no status", async () => {
    const analysisId = analysisOf("f-1");
    readFrom(
      failingWith(
        Object.assign(new Error("getaddrinfo ENOTFOUND storage.tst.example"), {
          code: "ENOTFOUND",
        }),
      ),
    );

    const { failures } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );

    expect(failures).toHaveLength(1);
    const line = JSON.parse(failures[0]);
    expect(line).toMatchObject({
      severity: "ERROR",
      message: "storage gave no usable answer",
      error: "StorageUnavailableError",
      storageReason: "ENOTFOUND",
    });
    expect(line.storageStatus).toBeUndefined();
    expect(failures[0]).not.toContain("storage.tst.example");
  });

  test("a code of storage's that is no plain word is left out of the line", async () => {
    const analysisId = analysisOf("f-1");
    readFrom(
      failingWith(
        storageError(403, "see gs://tst-fixture-main/cram", "Forbidden"),
      ),
    );

    const { failures } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );

    expect(failures).toHaveLength(1);
    const line = JSON.parse(failures[0]);
    expect(line.storageStatus).toBe(403);
    expect(line.storageReason).toBeUndefined();
  });

  test("a storage that does not describe the file within its deadline is one error with the deadline", async () => {
    const analysisId = analysisOf("f-1");
    readFrom(neverDescribing(), 5);

    const { failures } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }),
    );

    expect(failures).toHaveLength(1);
    const line = JSON.parse(failures[0]);
    expect(line).toMatchObject({
      severity: "ERROR",
      message: "storage gave no usable answer",
      error: "StorageUnavailableError",
      deadlineMs: 5,
    });
    expect(line.storageStatus).toBeUndefined();
  });

  test("a request that goes while storage describes the file writes no line", async () => {
    const analysisId = analysisOf("f-1");
    const request = new AbortController();
    readFrom(
      neverDescribing(() => request.abort()),
      DESCRIBE_DEADLINE_MS,
    );

    const { info, failures } = await logged(() =>
      reads(analysisId, "s-child.cram", { range: "bytes=2-5" }, request.signal),
    );

    expect(info).toEqual([]);
    expect(failures).toEqual([]);
  });

  test("a read that breaks off after the answer began is one error with the bytes the answer named, and nothing of what broke it", async () => {
    const analysisId = analysisOf("f-1");
    callAs("curator-7@example.org");
    readFrom({
      async describe() {
        return { size: 8, generation: "1764720000000001" };
      },
      async *bytes() {
        yield new Uint8Array([22, 23]);
        throw Object.assign(
          new Error(
            "socket hang up on gs://tst-fixture-main/cram/s-child.reads",
          ),
          { code: "ECONNRESET" },
        );
      },
    });

    const { failures } = await logged(async () => {
      const answered = await reads(analysisId, "s-child.cram", {
        range: "bytes=2-5",
      });
      await answered.arrayBuffer().catch(() => {});
      return answered;
    });

    expect(failures.map((line) => JSON.parse(line))).toEqual([
      {
        severity: "ERROR",
        message: "the read from storage broke off after the answer began",
        caller: "curator-7@example.org",
        analysisId,
        sampleId: "s-child",
        file: "reads",
        range: "bytes 2-5/8",
        error: "StorageUnavailableError",
        storageReason: "ECONNRESET",
      },
    ]);
  });

  test("a read whose bytes storage refuses after it described the file is one error with storage's status, and nothing of its words", async () => {
    const analysisId = analysisOf("f-1");
    readFrom({
      async describe() {
        return { size: 8, generation: "1764720000000001" };
      },
      bytes() {
        throw storageError(
          403,
          "forbidden",
          "web@tst-project.example does not have storage.objects.get access",
        );
      },
    });

    const { failures } = await logged(async () => {
      const answered = await reads(analysisId, "s-child.cram", {
        range: "bytes=2-5",
      });
      await answered.arrayBuffer().catch(() => {});
      return answered;
    });

    expect(failures).toHaveLength(1);
    expect(JSON.parse(failures[0])).toMatchObject({
      severity: "ERROR",
      message: "the read from storage broke off after the answer began",
      range: "bytes 2-5/8",
      error: "StorageRefusedError",
      storageStatus: 403,
      storageReason: "forbidden",
    });
    expect(failures[0]).not.toContain("web@tst-project.example");
  });

  test("a read that breaks off ends the body in an error that holds nothing of what broke it", async () => {
    const analysisId = analysisOf("f-1");
    readFrom({
      async describe() {
        return { size: 8, generation: "1764720000000001" };
      },
      bytes() {
        throw storageError(
          403,
          "forbidden",
          "web@tst-project.example does not have storage.objects.get access",
        );
      },
    });

    let ended: unknown;
    await logged(async () => {
      const answered = await reads(analysisId, "s-child.cram", {
        range: "bytes=2-5",
      });
      ended = await answered.arrayBuffer().then(
        () => {
          throw new Error("the body ended without an error");
        },
        (error: unknown) => error,
      );
      return answered;
    });

    // The framework prints what a body ends with, and what caused that.
    expect(inspect(ended)).not.toContain("web@tst-project.example");
    expect(inspect(ended)).not.toContain("x-guploader-uploadid");
  });

  test("the framework's own pipe cuts the response of a read that breaks off, and raises nothing for the framework to log", async () => {
    const analysisId = analysisOf("f-1");
    readFrom({
      async describe() {
        return { size: 8, generation: "1764720000000001" };
      },
      async *bytes() {
        yield new Uint8Array([22, 23]);
        throw new Error("socket hang up");
      },
    });
    let piped: Promise<unknown> | undefined;
    const server = http.createServer((_request, response) => {
      piped = logged(async () => {
        const answered = await reads(analysisId, "s-child.cram", {
          range: "bytes=2-5",
        });
        if (answered.body === null) throw new Error("the answer has no body");
        response.statusCode = answered.status;
        await pipeToNodeResponse(answered.body, response);
        return answered;
      });
    });
    await new Promise<void>((done) =>
      server.listen(0, "127.0.0.1", () => done()),
    );
    const { port } = server.address() as AddressInfo;

    try {
      const received = await fetch(`http://127.0.0.1:${port}/`)
        .then((res) => res.arrayBuffer())
        .then(
          () => "the whole body",
          () => "a response that was cut",
        );

      expect(received).toBe("a response that was cut");
      // The framework logs, whole, what its pipe raises.
      await expect(piped).resolves.toBeDefined();
    } finally {
      await new Promise((done) => server.close(done));
    }
  });
});

describe("the log of a read of the reference genome that storage fails", () => {
  test("a refusal is one error that names the genome and the file, and no caller", async () => {
    globals.__themisComposition = {
      ...globals.__themisComposition,
      referenceGenome: new LiveReferenceGenome(
        failingWith(
          storageError(
            403,
            "forbidden",
            "web@tst-project.example does not have storage.objects.get access to tst-resources/reference",
          ),
        ),
        "tst-resources",
      ),
    };

    const { res, info, failures } = await logged(() =>
      getReference(
        new Request(
          "https://themis.example/api/reference/broad-hg38/genome.fa",
          { headers: { range: "bytes=0-5" } },
        ),
        { params: Promise.resolve({ file: "genome.fa" }) },
      ),
    );

    expect(res.status).toBe(502);
    expect(info).toEqual([]);
    expect(failures.map((line) => JSON.parse(line))).toEqual([
      {
        severity: "ERROR",
        message: "storage refused the web service's read",
        reference: "broad-hg38",
        file: "sequence",
        error: "StorageRefusedError",
        storageStatus: 403,
        storageReason: "forbidden",
      },
    ]);
  });
});

describe("GET /api/reference/broad-hg38/[file]", () => {
  function reference(
    file: string,
    headers: Record<string, string> = {},
  ): Promise<Response> {
    return getReference(
      new Request(`https://themis.example/api/reference/broad-hg38/${file}`, {
        headers,
      }),
      { params: Promise.resolve({ file }) },
    );
  }

  test("serves a range of the genome's sequence", async () => {
    const res = await reference("genome.fa", { range: "bytes=0-5" });
    expect(res.status).toBe(206);
    expect(await res.text()).toBe(">chr1\n");
    expect(res.headers.get("content-type")).toBe("application/octet-stream");
  });

  test("refuses a request for the sequence without a range", async () => {
    const res = await reference("genome.fa");
    expect(res.status).toBe(400);
    expect(await res.json()).toEqual({
      error: {
        code: "invalid_argument",
        message:
          "this file is served in parts only: the request has to carry a Range header",
      },
    });
  });

  test("serves a range of the sequence of exactly the longest part", async () => {
    const res = await reference("genome.fa", {
      range: `bytes=0-${LONGEST_PART - 1}`,
    });
    expect(res.status).toBe(206);
  });

  test.each([
    ["one byte longer than the longest part", `bytes=0-${LONGEST_PART}`],
    ["that is open-ended from the first byte", "bytes=0-"],
    ["that is a suffix longer than the file", "bytes=-999999999999999"],
  ])("refuses a range of the sequence %s", async (_what, range) => {
    const res = await reference("genome.fa", { range });
    expect(res.status).toBe(400);
    expect(await res.json()).toEqual(TOO_LONG);
  });

  test("serves the sequence's index whole", async () => {
    const res = await reference("genome.fa.fai");
    expect(res.status).toBe(200);
    expect((await res.text()).split("\n")[0]).toBe(
      "chr1\t248956422\t6\t60\t61",
    );
  });

  test.each([
    ["a range of the sequence", "genome.fa", { range: "bytes=0-5" }, 206],
    ["the index whole", "genome.fa.fai", {} as Record<string, string>, 200],
  ])(
    "the answer with %s states no length",
    async (_what, file, headers, status) => {
      const res = await reference(file, headers);

      expect(res.status).toBe(status);
      expect(res.headers.get("content-length")).toBeNull();
    },
  );

  test("has a browser ask again before it uses an answer it kept", async () => {
    const res = await reference("genome.fa", { range: "bytes=0-5" });
    expect(res.headers.get("cache-control")).toBe("private, no-cache");
  });

  test("serves a caller admitted through any Project", async () => {
    admitToSecondProjectOnly();
    const res = await reference("genome.fa", { range: "bytes=0-5" });
    expect(res.status).toBe(206);
  });

  test("logs nothing of a read it served", async () => {
    const { res, info } = await logged(() =>
      reference("genome.fa", { range: "bytes=0-5" }),
    );
    expect(res.status).toBe(206);
    expect(info).toEqual([]);
  });

  test.each(["genome.2bit", "genome.fa.gz", "toString", ""])(
    "the file name %p is not found",
    async (file) => {
      const res = await reference(file, { range: "bytes=0-5" });
      expect(res.status).toBe(404);
      expect(await res.json()).toEqual(NOT_FOUND);
    },
  );

  test("a request with no verifiable credential is refused 401", async () => {
    refuseEveryCredential();
    const res = await reference("genome.fa", { range: "bytes=0-5" });
    expect(res.status).toBe(401);
  });

  test("a caller the deployment does not admit is refused 403", async () => {
    admitToNoProject();
    const res = await reference("genome.fa", { range: "bytes=0-5" });
    expect(res.status).toBe(403);
  });
});
