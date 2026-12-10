import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { inspect } from "node:util";
import { create } from "@bufbuild/protobuf";
import {
  Code,
  ConnectError,
  createClient,
  createRouterTransport,
  type ServiceImpl,
} from "@connectrpc/connect";
import { LONGEST_PART } from "@/app/api/_lib/ranged";
import {
  GET as getFile,
  HEAD as headFile,
} from "@/app/api/papers/[id]/files/[name]/route";
import {
  GET as getMarkdown,
  HEAD as headMarkdown,
} from "@/app/api/papers/[id]/markdown/route";
import {
  GET as getPdf,
  HEAD as headPdf,
} from "@/app/api/papers/[id]/pdf/route";
import {
  GetAccessResponseSchema,
  ProjectGrantSchema,
  Role,
} from "@/gen/themis/rpc/auth_pb";
import { ContentLocationSchema, Literature } from "@/models/literature";
import { SECOND_FIXTURE_PROJECT } from "@/server/adapters/fixture/access";
import {
  LiveLiterature,
  RESOLVE_CONTENT_DEADLINE_MS,
} from "@/server/adapters/live/literature";
import {
  DESCRIBE_DEADLINE_MS,
  type ObjectStorage,
} from "@/server/adapters/live/stored-file";
import {
  FakeObjectStorage,
  storageError,
} from "@/server/adapters/live/stored-file.test-support";
import { buildGate, type Gate } from "@/server/admission";
import { UnauthenticatedError } from "@/server/errors";
import type { LiteraturePort } from "@/server/ports";

// The three paper routes over the live literature adapter, an evidence service the tests script
// and a storage that holds seeded objects: which bytes of a paper a caller is answered with and
// under which headers, and what a caller is answered where the paper, the caller or storage does
// not allow the read. Here and not beside the routes because it builds an adapter, which nothing
// under `src/app` may import.

const CORPUS = "tst-corpus";
const DOC = "33333333-3333-4333-8333-333333333333";

/** Where the corpus places one object of the paper, and what it says the object is. */
interface Placed {
  gcsUri: string;
  mediaType: string;
}

/** The objects of the one paper the scripted evidence service knows, `DOC`. */
interface Paper {
  markdown?: Placed;
  pdf?: Placed;
  files?: Readonly<Record<string, Placed>>;
}

const PDF = new Uint8Array([60, 61, 62, 63, 64, 65, 66, 67, 68, 69]);
const PDF_OBJECT = "papers/p-1/sources/s-1/rev-1.pdf";
const PDF_AT: Placed = {
  gcsUri: `gs://${CORPUS}/${PDF_OBJECT}`,
  mediaType: "application/pdf",
};

const MARKDOWN = "# An invented paper\n";
const MARKDOWN_OBJECT = "papers/p-1/renderings/r-1.md";
const MARKDOWN_AT: Placed = {
  gcsUri: `gs://${CORPUS}/${MARKDOWN_OBJECT}`,
  mediaType: "text/markdown",
};

const FILE = new Uint8Array([80, 81, 82]);
const FILE_OBJECT = "papers/p-1/supplementary/a-1";

/** A file of the paper that the corpus says is of `mediaType`. */
const fileOf = (mediaType: string): Placed => ({
  gcsUri: `gs://${CORPUS}/${FILE_OBJECT}`,
  mediaType,
});

/** A storage that holds the paper's PDF, its markdown rendering and one associated file. */
function corpusStorage(): FakeObjectStorage {
  return new FakeObjectStorage(
    new Map([
      [`${CORPUS}/${PDF_OBJECT}`, PDF],
      [`${CORPUS}/${MARKDOWN_OBJECT}`, new TextEncoder().encode(MARKDOWN)],
      [`${CORPUS}/${FILE_OBJECT}`, FILE],
    ]),
  );
}

interface Globals {
  __themisGate?: Gate;
  __themisComposition?: { literature?: LiteraturePort };
}

const globals = globalThis as typeof globalThis & Globals;
let savedBackend: string | undefined;
let savedGate: Gate | undefined;
let savedComposition: Globals["__themisComposition"];

beforeEach(() => {
  savedBackend = process.env.THEMIS_BACKEND;
  savedGate = globals.__themisGate;
  savedComposition = globals.__themisComposition;
  process.env.THEMIS_BACKEND = "fixture";
  globals.__themisGate = buildGate({ THEMIS_BACKEND: "fixture" });
});

afterEach(() => {
  if (savedBackend === undefined) delete process.env.THEMIS_BACKEND;
  else process.env.THEMIS_BACKEND = savedBackend;
  globals.__themisGate = savedGate;
  globals.__themisComposition = savedComposition;
});

/** How the scripted evidence service answers ResolveContent. */
type ResolveContent = ServiceImpl<typeof Literature>["resolveContent"];

/** Make the literature port the live adapter of a deployment whose corpus bucket is `CORPUS`, over
 *  an evidence service that answers ResolveContent as `resolveContent` does and has
 *  `resolveDeadlineMs` to do so, and over `storage`, which has `describeDeadlineMs` to describe an
 *  object. */
function serveOver(
  resolveContent: ResolveContent,
  storage: ObjectStorage,
  describeDeadlineMs: number,
  resolveDeadlineMs: number,
): void {
  const transport = createRouterTransport(({ service }) => {
    service(Literature, { resolveContent });
  });
  globals.__themisComposition = {
    ...globals.__themisComposition,
    literature: new LiveLiterature(
      createClient(Literature, transport),
      storage,
      CORPUS,
      describeDeadlineMs,
      resolveDeadlineMs,
    ),
  };
}

/** Make the literature port the live adapter over an evidence service that knows the one paper
 *  `DOC` with the objects `paper` places, and over `storage`, which has `describeDeadlineMs` to
 *  describe an object. */
function serveFrom(
  paper: Paper,
  storage: ObjectStorage,
  describeDeadlineMs: number = DESCRIBE_DEADLINE_MS,
): void {
  serveOver(
    (request) => {
      if (request.docId !== DOC) {
        throw new ConnectError("unknown paper", Code.NotFound);
      }
      const placed =
        request.selector.case === "markdown"
          ? paper.markdown
          : request.selector.case === "pdf"
            ? paper.pdf
            : request.selector.case === "file"
              ? paper.files?.[request.selector.value.name]
              : undefined;
      if (placed === undefined) {
        throw new ConnectError("no such content", Code.NotFound);
      }
      return create(ContentLocationSchema, placed);
    },
    storage,
    describeDeadlineMs,
    RESOLVE_CONTENT_DEADLINE_MS,
  );
}

function pdf(
  headers: Record<string, string> = {},
  signal?: AbortSignal,
): Promise<Response> {
  return getPdf(
    new Request(`https://themis.example/api/papers/${DOC}/pdf`, {
      headers,
      signal,
    }),
    { params: Promise.resolve({ id: DOC }) },
  );
}

function markdown(headers: Record<string, string> = {}): Promise<Response> {
  return getMarkdown(
    new Request(`https://themis.example/api/papers/${DOC}/markdown`, {
      headers,
    }),
    { params: Promise.resolve({ id: DOC }) },
  );
}

function file(name: string): Promise<Response> {
  return getFile(
    new Request(
      `https://themis.example/api/papers/${DOC}/files/${encodeURIComponent(name)}`,
    ),
    { params: Promise.resolve({ id: DOC, name }) },
  );
}

const bytesOf = async (res: Response): Promise<number[]> => [
  ...new Uint8Array(await res.arrayBuffer()),
];

const NOT_FOUND = {
  error: { code: "not_found", message: "resource not found" },
};

/** `storage`, with the objects whose bytes were read from it, in the order of reading. */
function recordingReads(storage: ObjectStorage): {
  storage: ObjectStorage;
  read: string[];
} {
  const read: string[] = [];
  return {
    read,
    storage: {
      describe: (bucket, object) => storage.describe(bucket, object),
      bytes(of, start, end) {
        read.push(`${of.bucket}/${of.object}`);
        return storage.bytes(of, start, end);
      },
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

/** What `console.warn` and `console.error` were called with while `act` ran, one string per call
 *  in the order they were made, as a console prints an error, and to any depth: with its stack,
 *  its fields and what caused it. And what `act` answered. */
async function logged(
  act: () => Promise<Response>,
): Promise<{ res: Response; failures: string[] }> {
  const failures: string[] = [];
  const wasWarn = console.warn;
  const wasError = console.error;
  const print = (...line: unknown[]) => {
    failures.push(
      line
        .map((part) =>
          typeof part === "string" ? part : inspect(part, { depth: null }),
        )
        .join(" "),
    );
  };
  console.warn = print;
  console.error = print;
  try {
    return { res: await act(), failures };
  } finally {
    console.warn = wasWarn;
    console.error = wasError;
  }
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

/** Make the caller a person with a role in the given Projects and no other. */
function admitTo(projectIds: readonly string[]): void {
  const base = buildGate({ THEMIS_BACKEND: "fixture" });
  globals.__themisGate = {
    identity: base.identity,
    access: {
      async getAccess() {
        return create(GetAccessResponseSchema, {
          projects: projectIds.map((id) =>
            create(ProjectGrantSchema, { id, roles: [Role.CURATOR] }),
          ),
        });
      },
    },
  };
}

describe("GET /api/papers/[id]/pdf", () => {
  test("a request without a range is answered with the whole PDF from the corpus bucket", async () => {
    const storage = corpusStorage();
    serveFrom({ pdf: PDF_AT }, storage);

    const res = await pdf();

    expect(res.status).toBe(200);
    expect(await bytesOf(res)).toEqual([
      60, 61, 62, 63, 64, 65, 66, 67, 68, 69,
    ]);
    expect(res.headers.get("content-range")).toBeNull();
    expect(storage.asked).toEqual([`${CORPUS}/${PDF_OBJECT}`]);
  });

  test("the answer says that ranges of bytes are accepted, and is not compressed", async () => {
    serveFrom({ pdf: PDF_AT }, corpusStorage());

    const res = await pdf();

    expect(res.headers.get("accept-ranges")).toBe("bytes");
    expect(res.headers.get("content-encoding")).toBeNull();
  });

  // The framework sends a route's answer in chunks and drops a stated length. Were it to pass one
  // on, an answer of 32 MiB or more with a stated length would meet the platform's limit on a
  // response that is not sent in chunks.
  test.each([
    ["a request without a range", {} as Record<string, string>, 200],
    ["a request for a range", { range: "bytes=2-5" }, 206],
  ])("the answer to %s states no length", async (_what, headers, status) => {
    serveFrom({ pdf: PDF_AT }, corpusStorage());

    const res = await pdf(headers);

    expect(res.status).toBe(status);
    expect(res.headers.get("content-length")).toBeNull();
  });

  test("a PDF is typed as one, rendered inline and not sniffed", async () => {
    serveFrom({ pdf: PDF_AT }, corpusStorage());

    const res = await pdf();

    expect(res.headers.get("content-type")).toBe("application/pdf");
    expect(res.headers.get("content-disposition")).toBeNull();
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
  });

  test.each([
    ["bytes=2-5", [62, 63, 64, 65], "bytes 2-5/10"],
    ["bytes=-3", [67, 68, 69], "bytes 7-9/10"],
    // A range that runs past the end of the file stops there.
    ["bytes=8-40", [68, 69], "bytes 8-9/10"],
  ])(
    "the range %p is answered with the part of the PDF it names",
    async (range, part, contentRange) => {
      serveFrom({ pdf: PDF_AT }, corpusStorage());

      const res = await pdf({ range });

      expect(res.status).toBe(206);
      expect(await bytesOf(res)).toEqual(part);
      expect(res.headers.get("content-range")).toBe(contentRange);
      expect(res.headers.get("content-type")).toBe("application/pdf");
    },
  );

  test("a range that starts past the end of the PDF answers 416 with the PDF's size", async () => {
    serveFrom({ pdf: PDF_AT }, corpusStorage());

    const res = await pdf({ range: "bytes=10-12" });

    expect(res.status).toBe(416);
    expect(res.headers.get("content-range")).toBe("bytes */10");
  });

  test("a Range header of several ranges is refused", async () => {
    serveFrom({ pdf: PDF_AT }, corpusStorage());

    const res = await pdf({ range: "bytes=0-1,4-5" });

    expect(res.status).toBe(400);
    expect(await res.json()).toEqual({
      error: {
        code: "invalid_argument",
        message: "the Range header has to name one range of bytes",
      },
    });
  });

  test("a paper's bytes are kept by the caller's browser alone, which asks before each use, and are sent as stored", async () => {
    serveFrom({ pdf: PDF_AT }, corpusStorage());

    const res = await pdf();

    expect(res.headers.get("cache-control")).toBe(
      "private, no-cache, no-transform",
    );
  });
});

describe("a browser that kept a paper's PDF asks whether it still stands", () => {
  /** The validator a first read of the PDF is answered with. */
  async function validator(): Promise<string> {
    const etag = (await pdf()).headers.get("etag");
    if (etag === null) throw new Error("the answer carries no ETag");
    return etag;
  }

  test("the validator is a quoted token that says nothing of where the PDF lies", async () => {
    serveFrom({ pdf: PDF_AT }, corpusStorage());

    const etag = await validator();

    expect(etag).toMatch(/^"[A-Za-z0-9_-]+"$/);
    expect(etag).not.toContain("rev-1");
  });

  test.each([
    ["the validator", (etag: string) => etag],
    ["the validator as a weak one", (etag: string) => `W/${etag}`],
    ["a list that holds the validator", (etag: string) => `"other", ${etag}`],
    ["any bytes", () => "*"],
  ])(
    "If-None-Match of %s answers 304 with no bytes, and none are read from storage",
    async (_what, ifNoneMatch) => {
      const { storage, read } = recordingReads(corpusStorage());
      serveFrom({ pdf: PDF_AT }, storage);
      const etag = await validator();

      const res = await pdf({ "if-none-match": ifNoneMatch(etag) });

      expect(res.status).toBe(304);
      expect(await bytesOf(res)).toEqual([]);
      expect(res.headers.get("etag")).toBe(etag);
      expect(res.headers.get("cache-control")).toBe(
        "private, no-cache, no-transform",
      );
      expect(read).toEqual([]);
    },
  );

  test("If-None-Match of another validator answers with the PDF", async () => {
    serveFrom({ pdf: PDF_AT }, corpusStorage());

    const res = await pdf({ "if-none-match": '"another"' });

    expect(res.status).toBe(200);
    expect(await bytesOf(res)).toEqual([
      60, 61, 62, 63, 64, 65, 66, 67, 68, 69,
    ]);
  });

  test("a PDF whose current revision moved to another object is answered anew to the old validator", async () => {
    const NEWER = new Uint8Array([70, 71, 72]);
    const storage = new FakeObjectStorage(
      new Map([
        [`${CORPUS}/${PDF_OBJECT}`, PDF],
        [`${CORPUS}/papers/p-1/sources/s-1/rev-2.pdf`, NEWER],
      ]),
    );
    serveFrom({ pdf: PDF_AT }, storage);
    const old = await validator();
    serveFrom(
      {
        pdf: {
          gcsUri: `gs://${CORPUS}/papers/p-1/sources/s-1/rev-2.pdf`,
          mediaType: "application/pdf",
        },
      },
      storage,
    );

    const res = await pdf({ "if-none-match": old });

    expect(res.status).toBe(200);
    expect(await bytesOf(res)).toEqual([70, 71, 72]);
    expect(res.headers.get("etag")).not.toBe(old);
  });

  test("a range with an If-Range of the validator is answered with the part", async () => {
    serveFrom({ pdf: PDF_AT }, corpusStorage());
    const etag = await validator();

    const res = await pdf({ range: "bytes=2-5", "if-range": etag });

    expect(res.status).toBe(206);
    expect(await bytesOf(res)).toEqual([62, 63, 64, 65]);
  });

  test.each(['"another"', "Wed, 02 Dec 2026 10:00:00 GMT"])(
    "a range with the If-Range %p, which names other bytes, is answered with the whole PDF",
    async (ifRange) => {
      serveFrom({ pdf: PDF_AT }, corpusStorage());

      const res = await pdf({ range: "bytes=2-5", "if-range": ifRange });

      expect(res.status).toBe(200);
      expect(await bytesOf(res)).toEqual([
        60, 61, 62, 63, 64, 65, 66, 67, 68, 69,
      ]);
      expect(res.headers.get("content-range")).toBeNull();
    },
  );
});

describe("GET /api/papers/[id]/markdown", () => {
  test("serves the chosen rendering as markdown", async () => {
    serveFrom({ markdown: MARKDOWN_AT }, corpusStorage());

    const res = await markdown();

    expect(res.status).toBe(200);
    expect(await res.text()).toBe("# An invented paper\n");
    expect(res.headers.get("content-type")).toBe("text/markdown");
    expect(res.headers.get("content-disposition")).toBeNull();
    expect(res.headers.get("x-content-type-options")).toBe("nosniff");
  });

  test("a paper with no markdown rendering is not found, and storage is asked for nothing", async () => {
    const storage = corpusStorage();
    serveFrom({ pdf: PDF_AT }, storage);

    const res = await markdown();

    expect(res.status).toBe(404);
    expect(await res.json()).toEqual(NOT_FOUND);
    expect(storage.asked).toEqual([]);
  });
});

describe("GET /api/papers/[id]/files/[name]", () => {
  test.each(["image/png", "image/jpeg", "application/pdf", "text/markdown"])(
    "a file of the type %s renders inline",
    async (mediaType) => {
      serveFrom({ files: { "figure-1": fileOf(mediaType) } }, corpusStorage());

      const res = await file("figure-1");

      expect(res.status).toBe(200);
      expect(await bytesOf(res)).toEqual([80, 81, 82]);
      expect(res.headers.get("content-type")).toBe(mediaType);
      expect(res.headers.get("content-disposition")).toBeNull();
      expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    },
  );

  test.each(["image/svg+xml", "text/html", "application/octet-stream"])(
    "a file of the type %s, which a browser could run as a document, is a download under its own name",
    async (mediaType) => {
      serveFrom({ files: { "figure-2": fileOf(mediaType) } }, corpusStorage());

      const res = await file("figure-2");

      expect(res.status).toBe(200);
      expect(await bytesOf(res)).toEqual([80, 81, 82]);
      expect(res.headers.get("content-type")).toBe(mediaType);
      expect(res.headers.get("content-disposition")).toBe(
        "attachment; filename*=UTF-8''figure-2",
      );
      expect(res.headers.get("x-content-type-options")).toBe("nosniff");
    },
  );

  test("a download's name is escaped, so no character of it ends the header", async () => {
    serveFrom(
      { files: { 'sup "1".csv': fileOf("text/csv") } },
      corpusStorage(),
    );

    const res = await file('sup "1".csv');

    expect(res.headers.get("content-disposition")).toBe(
      "attachment; filename*=UTF-8''sup%20%221%22.csv",
    );
  });

  test("a file the paper does not have is not found", async () => {
    serveFrom({ files: { "figure-1": fileOf("image/png") } }, corpusStorage());

    const res = await file("figure-9");

    expect(res.status).toBe(404);
    expect(await res.json()).toEqual(NOT_FOUND);
  });
});

describe("a PDF longer than the longest part that the reads view's routes serve", () => {
  // A PDF of 100 bytes more than that part. The tests take none of its bytes, and the body of an
  // answer is read from storage only as its reader asks.
  const SIZE = LONGEST_PART + 100;
  const longPdf: ObjectStorage = {
    async describe() {
      return { size: SIZE, generation: "1764720000000001" };
    },
    bytes() {
      throw new Error("the test reads no byte of an answer's body");
    },
  };

  test("is served whole to a request without a range", async () => {
    serveFrom({ pdf: PDF_AT }, longPdf);

    const res = await pdf();

    expect(res.status).toBe(200);
  });

  test("is served in one range from its first byte to its last", async () => {
    serveFrom({ pdf: PDF_AT }, longPdf);

    const res = await pdf({ range: "bytes=0-" });

    expect(res.status).toBe(206);
    expect(res.headers.get("content-range")).toBe(
      `bytes 0-${SIZE - 1}/${SIZE}`,
    );
  });
});

describe("a HEAD of a paper route", () => {
  test.each([
    ["the PDF", headPdf],
    ["the markdown rendering", headMarkdown],
    ["an associated file", headFile],
  ])(
    "a HEAD of %s is refused 405, and storage is asked for nothing",
    (_of, head) => {
      const storage = corpusStorage();
      serveFrom({ pdf: PDF_AT, markdown: MARKDOWN_AT }, storage);

      const res = head();

      expect(res.status).toBe(405);
      expect(res.headers.get("allow")).toBe("GET");
      expect(storage.asked).toEqual([]);
    },
  );
});

describe("who is served a paper", () => {
  test("a caller admitted through any Project reads the paper", async () => {
    serveFrom({ pdf: PDF_AT }, corpusStorage());
    admitTo([SECOND_FIXTURE_PROJECT]);

    const res = await pdf();

    expect(res.status).toBe(200);
  });

  test("a request with no verifiable credential is refused 401, and storage is asked for nothing", async () => {
    const storage = corpusStorage();
    serveFrom({ pdf: PDF_AT }, storage);
    refuseEveryCredential();

    const res = await pdf({ range: "bytes=2-5" });

    expect(res.status).toBe(401);
    expect(storage.asked).toEqual([]);
  });

  test("a caller the deployment does not admit is refused 403, and storage is asked for nothing", async () => {
    const storage = corpusStorage();
    serveFrom({ pdf: PDF_AT }, storage);
    admitTo([]);

    const res = await pdf({ range: "bytes=2-5" });

    expect(res.status).toBe(403);
    expect(await res.json()).toEqual({
      error: { code: "permission_denied", message: "not admitted" },
    });
    expect(storage.asked).toEqual([]);
  });

  test("a caller who was admitted for one range is refused the next once the deployment no longer admits them", async () => {
    serveFrom({ pdf: PDF_AT }, corpusStorage());
    expect((await pdf({ range: "bytes=0-1" })).status).toBe(206);
    admitTo([]);

    const res = await pdf({ range: "bytes=2-5" });

    expect(res.status).toBe(403);
  });
});

describe("a location the evidence service names that the web service does not read", () => {
  test.each([
    ["in another bucket", "gs://tst-ds-a-main/cram/s-712.cram"],
    [
      "that steps out of the corpus bucket",
      `gs://${CORPUS}/../tst-ds-a-main/cram/s-712.cram`,
    ],
    ["that is no storage location", "https://tst.example/paper.pdf"],
  ])(
    "an object %s answers 500 without the location, and storage is asked for nothing",
    async (_what, gcsUri) => {
      const storage = corpusStorage();
      serveFrom({ pdf: { gcsUri, mediaType: "application/pdf" } }, storage);

      const { res } = await logged(() => pdf());

      expect(res.status).toBe(500);
      expect(await res.json()).toEqual({
        error: { code: "internal", message: "internal server error" },
      });
      expect(storage.asked).toEqual([]);
    },
  );
});

describe("a read of a paper's object that storage does not serve", () => {
  test("an object that storage does not hold is answered not found", async () => {
    serveFrom({ pdf: PDF_AT }, new FakeObjectStorage(new Map()));

    const { res } = await logged(() => pdf());

    expect(res.status).toBe(404);
    expect(await res.json()).toEqual(NOT_FOUND);
  });

  test("a refusal of the web service's account answers 502 and names the missing grant", async () => {
    serveFrom(
      { pdf: PDF_AT },
      failingWith(
        storageError(
          403,
          "forbidden",
          "web@tst-project.example does not have storage.objects.get access to tst-corpus/papers/p-1/sources/s-1/rev-1.pdf",
        ),
      ),
    );

    const { res } = await logged(() => pdf());

    expect(res.status).toBe(502);
    expect(await res.json()).toEqual({
      error: {
        code: "storage_refused",
        message:
          "storage refused the web service's read: its account most likely lacks the read grant on this storage",
      },
    });
  });

  test("the answer to a read that storage fails is kept by no cache", async () => {
    serveFrom({ pdf: PDF_AT }, new FakeObjectStorage(new Map()));

    const { res } = await logged(() => pdf());

    expect(res.status).toBe(404);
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
    serveFrom({ pdf: PDF_AT }, failingWith(failure));

    const { res } = await logged(() => pdf());

    expect(res.status).toBe(503);
    expect(await res.json()).toEqual({
      error: {
        code: "storage_unavailable",
        message: "storage gave no usable answer",
      },
    });
  });

  test("a storage that does not describe the object within its deadline answers 503", async () => {
    serveFrom({ pdf: PDF_AT }, neverDescribing(), 5);

    const { res } = await logged(() => pdf());

    expect(res.status).toBe(503);
    expect(await res.json()).toEqual({
      error: {
        code: "storage_unavailable",
        message: "storage gave no usable answer",
      },
    });
  });

  test("a request that goes while storage describes the object is answered then, long before the deadline", async () => {
    const request = new AbortController();
    serveFrom(
      { pdf: PDF_AT },
      neverDescribing(() => request.abort()),
      DESCRIBE_DEADLINE_MS,
    );

    const { res } = await logged(() => pdf({}, request.signal));

    // What an abandoned call is answered with, which nobody reads.
    expect(res.status).toBe(500);
  });

  test("a read that breaks off on the way ends the response after the bytes that arrived", async () => {
    serveFrom(
      { pdf: PDF_AT },
      {
        async describe() {
          return { size: 10, generation: "1764720000000001" };
        },
        async *bytes() {
          yield new Uint8Array([60, 61]);
          throw new Error("socket hang up");
        },
      },
    );

    const { res } = await logged(async () => {
      const answered = await pdf();
      const reader = answered.body?.getReader();
      if (reader === undefined) throw new Error("the answer has no body");
      expect([...((await reader.read()).value ?? [])]).toEqual([60, 61]);
      await expect(reader.read()).rejects.toThrow();
      return answered;
    });

    expect(res.status).toBe(200);
  });
});

describe("the log of a read of a paper's object that storage fails", () => {
  test("a refusal is one error with the paper, the object, storage's status and its reason, and nothing else of storage's answer", async () => {
    serveFrom(
      { pdf: PDF_AT },
      failingWith(
        storageError(
          403,
          "forbidden",
          "web@tst-project.example does not have storage.objects.get access to tst-corpus/papers/p-1/sources/s-1/rev-1.pdf",
        ),
      ),
    );

    const { failures } = await logged(() => pdf());

    expect(failures.map((line) => JSON.parse(line))).toEqual([
      {
        severity: "ERROR",
        message: "storage refused the web service's read",
        paperId: "33333333-3333-4333-8333-333333333333",
        content: "pdf",
        error: "StorageRefusedError",
        storageStatus: 403,
        storageReason: "forbidden",
      },
    ]);
  });

  test.each([
    ["the account storage names", "web@tst-project.example"],
    ["where storage says the object lies", "papers/p-1"],
    ["a header of storage's response", "x-guploader-uploadid"],
    ["a frame of a stack", ".ts:"],
  ])("the line of a refusal does not hold %s", async (_what, text) => {
    serveFrom(
      { pdf: PDF_AT },
      failingWith(
        storageError(
          403,
          "forbidden",
          "web@tst-project.example does not have storage.objects.get access to tst-corpus/papers/p-1/sources/s-1/rev-1.pdf",
        ),
      ),
    );

    const { failures } = await logged(() => pdf());

    expect(failures).toHaveLength(1);
    expect(failures[0]).not.toContain(text);
  });

  test("a file that storage does not hold is one warning that names the file, without where it was looked for", async () => {
    serveFrom(
      { files: { "figure-1": fileOf("image/png") } },
      new FakeObjectStorage(new Map()),
    );

    const { failures } = await logged(() => file("figure-1"));

    expect(failures.map((line) => JSON.parse(line))).toEqual([
      {
        severity: "WARNING",
        message: "storage holds no object where the file is placed",
        paperId: "33333333-3333-4333-8333-333333333333",
        content: "file",
        fileName: "figure-1",
        error: "StorageMissingError",
        storageStatus: 404,
        storageReason: "notFound",
      },
    ]);
    expect(failures[0]).not.toContain("supplementary/a-1");
  });

  test("a storage that answered 503 is one error with that status", async () => {
    serveFrom(
      { pdf: PDF_AT },
      failingWith(storageError(503, "backendError", "Backend Error")),
    );

    const { failures } = await logged(() => pdf());

    expect(failures).toHaveLength(1);
    expect(JSON.parse(failures[0])).toMatchObject({
      severity: "ERROR",
      message: "storage gave no usable answer",
      error: "StorageUnavailableError",
      storageStatus: 503,
    });
  });

  test("a read that breaks off after the answer began is one error with the bytes the answer named, and nothing of what broke it", async () => {
    serveFrom(
      { pdf: PDF_AT },
      {
        async describe() {
          return { size: 10, generation: "1764720000000001" };
        },
        async *bytes() {
          yield new Uint8Array([60, 61]);
          throw Object.assign(
            new Error("socket hang up on gs://tst-corpus/papers/p-1"),
            { code: "ECONNRESET" },
          );
        },
      },
    );

    const { failures } = await logged(async () => {
      const answered = await pdf({ range: "bytes=0-3" });
      await answered.arrayBuffer().catch(() => {});
      return answered;
    });

    expect(failures.map((line) => JSON.parse(line))).toEqual([
      {
        severity: "ERROR",
        message: "the read from storage broke off after the answer began",
        paperId: "33333333-3333-4333-8333-333333333333",
        content: "pdf",
        range: "bytes 0-3/10",
        error: "StorageUnavailableError",
        storageReason: "ECONNRESET",
      },
    ]);
  });

  test("a request that goes while storage describes the object writes no line", async () => {
    const request = new AbortController();
    serveFrom(
      { pdf: PDF_AT },
      neverDescribing(() => request.abort()),
      DESCRIBE_DEADLINE_MS,
    );

    const { failures } = await logged(() => pdf({}, request.signal));

    expect(failures).toEqual([]);
  });
});

describe("an evidence service that does not say where a paper's object lies", () => {
  test("a lookup that does not answer within its deadline answers 503 with the evidence service's own code, and storage is asked for nothing", async () => {
    const storage = corpusStorage();
    serveOver(() => new Promise(() => {}), storage, DESCRIBE_DEADLINE_MS, 5);

    const { res } = await logged(() => pdf());

    expect(res.status).toBe(503);
    expect(await res.json()).toEqual({
      error: {
        code: "evidence_unavailable",
        message: "the evidence service gave no usable answer",
      },
    });
    expect(res.headers.get("cache-control")).toBe("private, no-store");
    expect(storage.asked).toEqual([]);
  });

  test("a lookup that does not answer within its deadline is one error that names the evidence service", async () => {
    serveOver(
      () => new Promise(() => {}),
      corpusStorage(),
      DESCRIBE_DEADLINE_MS,
      5,
    );

    const { failures } = await logged(() => pdf());

    expect(failures).toHaveLength(1);
    expect(JSON.parse(failures[0])).toMatchObject({
      severity: "ERROR",
      message: "the evidence service gave no answer",
      paperId: "33333333-3333-4333-8333-333333333333",
      content: "pdf",
      error: "LiteratureUnavailableError",
    });
  });

  test("an evidence service that is unavailable answers 503", async () => {
    serveOver(
      () => {
        throw new ConnectError("the corpus database is down", Code.Unavailable);
      },
      corpusStorage(),
      DESCRIBE_DEADLINE_MS,
      RESOLVE_CONTENT_DEADLINE_MS,
    );

    const { res, failures } = await logged(() => pdf());

    expect(res.status).toBe(503);
    expect((await res.json()).error.code).toBe("evidence_unavailable");
    expect(failures).toHaveLength(1);
    expect(JSON.parse(failures[0])).toMatchObject({
      error: "LiteratureUnavailableError",
      detail: "the corpus database is down",
    });
  });

  test("a request that goes during the lookup ends the lookup, and writes no line", async () => {
    const request = new AbortController();
    let ended = false;
    serveOver(
      (_request, context) => {
        context.signal.addEventListener("abort", () => {
          ended = true;
        });
        request.abort();
        return new Promise(() => {});
      },
      corpusStorage(),
      DESCRIBE_DEADLINE_MS,
      RESOLVE_CONTENT_DEADLINE_MS,
    );

    const { res, failures } = await logged(() => pdf({}, request.signal));

    // What an abandoned call is answered with, which nobody reads.
    expect(res.status).toBe(500);
    expect(ended).toBe(true);
    expect(failures).toEqual([]);
  });
});
