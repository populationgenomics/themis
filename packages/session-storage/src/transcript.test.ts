import { expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { BACKGROUND_CONTEXT } from "@earendil-works/chord/context";
import type { Op } from "@earendil-works/chord/delta";
import type { JsonValue } from "@earendil-works/chord/json";
import {
  type ConversationId,
  type DocumentAddress,
  type DocumentId,
  type EntryId,
  type JsonObject,
  ROOT_CONVERSATION_ID,
  type Seq,
  type StorageWrite,
  type SubmissionId,
  type TaskId,
} from "@earendil-works/pi-durable";
import { MalformedReply } from "./errors";
import { STORAGE_FORMAT } from "./format";
import {
  DocumentRevision_Kind,
  ReadTranscriptResponseSchema,
} from "./gen/themis/rpc/session_store_pb";
import { SessionStorage } from "./storage";
import { FakeSessionStore } from "./testing";
import {
  documentAddressKey,
  documentReads,
  type HeldDocuments,
  replayTranscript,
  StorageFormatTooNew,
} from "./transcript";

const MEBIBYTE = 1024 * 1024;
const NOTHING_HELD: HeldDocuments = new Map();

const LIVE: DocumentAddress = {
  kind: "test.live",
  scope: { kind: "conversation", conversationId: ROOT_CONVERSATION_ID },
};

const LIVE_RECORD = {
  kind: "test.live",
  scope: { kind: "conversation", conversationId: ROOT_CONVERSATION_ID },
  history: "latest",
  fork: "initial",
} as const;

/** A session whose root conversation exists, with the writer's storage and the web tier's client. */
async function session(replyByteBudget = MEBIBYTE) {
  const store = new FakeSessionStore({ replyByteBudget });
  store.createSession();
  const writer = store.client({ leaseEpoch: store.grantLease(STORAGE_FORMAT) });
  const storage = await SessionStorage.open(writer, {
    commitByteBudget: MEBIBYTE,
  });
  await write(storage, [
    { type: "conversation", value: { id: ROOT_CONVERSATION_ID } },
  ]);
  return { store, writer, storage, web: store.client({}) };
}

async function write(
  storage: SessionStorage,
  writes: readonly StorageWrite[],
): Promise<void> {
  const result = await storage.commit([writes], () => {}, BACKGROUND_CONTEXT);
  expect(result).toEqual({ kind: "stored", stored: 1 });
}

function note(id: number, text: string): StorageWrite {
  return {
    type: "entry",
    value: {
      id: id as EntryId,
      conversationId: ROOT_CONVERSATION_ID,
      kind: "test.note",
      data: { text },
    },
  };
}

function createLive(id: number, value: JsonObject): StorageWrite {
  return {
    type: "document.create",
    record: { id: id as DocumentId, ...LIVE_RECORD },
    content: { kind: "base", version: 1, value },
  };
}

function changeLive(id: number, ops: Op[]): StorageWrite {
  return {
    type: "document.change",
    id: id as DocumentId,
    content: { kind: "delta", version: 1, ops },
  };
}

test("a first read returns the entries and each document's current value", async () => {
  const { storage, web } = await session();
  await write(storage, [note(10, "first"), createLive(20, { output: "a" })]);
  await write(storage, [
    note(11, "second"),
    changeLive(20, [["a", ["output"], "b"]]),
  ]);

  const reply = await web.readTranscript({
    conversationId: BigInt(ROOT_CONVERSATION_ID),
    documents: documentReads([LIVE], NOTHING_HELD),
  });
  const transcript = replayTranscript(reply, NOTHING_HELD);

  expect(transcript.entries.map((entry) => entry.data)).toEqual([
    { text: "first" },
    { text: "second" },
  ]);
  expect(transcript.documents.get(documentAddressKey(LIVE))?.value).toEqual({
    output: "ab",
  });
  expect(transcript.more).toBe(false);
});

test("a read with a held document replays the deltas that came after it", async () => {
  const { storage, web } = await session();
  await write(storage, [createLive(20, { output: "a" })]);
  const first = replayTranscript(
    await web.readTranscript({
      conversationId: BigInt(ROOT_CONVERSATION_ID),
      documents: documentReads([LIVE], NOTHING_HELD),
    }),
    NOTHING_HELD,
  );
  await write(storage, [changeLive(20, [["a", ["output"], "b"]])]);

  const reply = await web.readTranscript({
    conversationId: BigInt(ROOT_CONVERSATION_ID),
    documents: documentReads([LIVE], first.documents),
  });
  const second = replayTranscript(reply, first.documents);

  expect(reply.documents[0]?.base, "the reply holds no base").toBeUndefined();
  expect(second.documents.get(documentAddressKey(LIVE))?.value).toEqual({
    output: "ab",
  });
  expect(first.documents.get(documentAddressKey(LIVE))?.value).toEqual({
    output: "a",
  });
});

test("a document first read as a base with deltas continues behind its last delta", async () => {
  const { storage, web } = await session();
  await write(storage, [createLive(20, { output: "a" })]);
  await write(storage, [changeLive(20, [["a", ["output"], "b"]])]);
  const first = replayTranscript(
    await web.readTranscript({
      conversationId: BigInt(ROOT_CONVERSATION_ID),
      documents: documentReads([LIVE], NOTHING_HELD),
    }),
    NOTHING_HELD,
  );
  await write(storage, [changeLive(20, [["a", ["output"], "c"]])]);

  const second = replayTranscript(
    await web.readTranscript({
      conversationId: BigInt(ROOT_CONVERSATION_ID),
      documents: documentReads([LIVE], first.documents),
    }),
    first.documents,
  );

  expect(second.documents.get(documentAddressKey(LIVE))?.value).toEqual({
    output: "abc",
  });
});

test("a reply is refused over held content that is newer than its request stated", async () => {
  const { storage, web } = await session();
  await write(storage, [createLive(20, { output: "a" })]);
  const first = replayTranscript(
    await web.readTranscript({
      conversationId: BigInt(ROOT_CONVERSATION_ID),
      documents: documentReads([LIVE], NOTHING_HELD),
    }),
    NOTHING_HELD,
  );
  await write(storage, [changeLive(20, [["a", ["output"], "b"]])]);
  const request = {
    conversationId: BigInt(ROOT_CONVERSATION_ID),
    documents: documentReads([LIVE], first.documents),
  };
  const earlierReply = await web.readTranscript(request);
  const second = replayTranscript(
    await web.readTranscript(request),
    first.documents,
  );

  expect(() => replayTranscript(earlierReply, second.documents)).toThrow(
    MalformedReply,
  );
});

test("an address that is asked for twice is read once", () => {
  const reads = documentReads([LIVE, { ...LIVE }], NOTHING_HELD);

  expect(reads).toHaveLength(1);
});

test("a document that took over the address of a held one is read from its base", async () => {
  const { storage, web } = await session();
  await write(storage, [createLive(20, { output: "old" })]);
  const first = replayTranscript(
    await web.readTranscript({
      conversationId: BigInt(ROOT_CONVERSATION_ID),
      documents: documentReads([LIVE], NOTHING_HELD),
    }),
    NOTHING_HELD,
  );
  await write(storage, [
    { type: "document.retire", id: 20 as DocumentId },
    createLive(21, { output: "new" }),
  ]);

  const second = replayTranscript(
    await web.readTranscript({
      conversationId: BigInt(ROOT_CONVERSATION_ID),
      documents: documentReads([LIVE], first.documents),
    }),
    first.documents,
  );

  const held = second.documents.get(documentAddressKey(LIVE));
  expect(held?.record.id).toBe(21 as DocumentId);
  expect(held?.value).toEqual({ output: "new" });
});

test("a held document that was retired is no longer among the documents", async () => {
  const { storage, web } = await session();
  await write(storage, [createLive(20, { output: "gone" })]);
  const first = replayTranscript(
    await web.readTranscript({
      conversationId: BigInt(ROOT_CONVERSATION_ID),
      documents: documentReads([LIVE], NOTHING_HELD),
    }),
    NOTHING_HELD,
  );
  await write(storage, [{ type: "document.retire", id: 20 as DocumentId }]);

  const second = replayTranscript(
    await web.readTranscript({
      conversationId: BigInt(ROOT_CONVERSATION_ID),
      documents: documentReads([LIVE], first.documents),
    }),
    first.documents,
  );

  expect([...second.documents.keys()]).toEqual([]);
});

test("a reply that stops short is completed by reading again from the cursors", async () => {
  const { storage, web } = await session(300);
  await write(storage, [
    {
      type: "task",
      value: {
        id: 30 as TaskId<JsonValue>,
        conversationId: ROOT_CONVERSATION_ID,
        kind: "test.anchor",
        version: 1,
        input: null,
        background: true,
        abortRequested: false,
        state: { status: "pending", checkpoint: null },
      },
    },
    createLive(20, { output: "" }),
  ]);
  for (let step = 0; step < 6; step++) {
    await write(storage, [
      note(100 + step, `line ${step} ${"x".repeat(120)}`),
      changeLive(20, [["a", ["output"], `${step}`.repeat(80)]]),
      {
        type: "conversation",
        value: {
          id: (200 + step) as ConversationId,
          owner: { conversationId: ROOT_CONVERSATION_ID, taskId: 30 as TaskId },
        },
      },
    ]);
  }

  const entryIds: number[] = [];
  const childIds: number[] = [];
  let held = NOTHING_HELD;
  let calls = 0;
  let more = true;
  while (more) {
    const reply = await web.readTranscript({
      conversationId: BigInt(ROOT_CONVERSATION_ID),
      afterEntryId:
        entryIds.length > 0 ? BigInt(entryIds.at(-1) ?? 0) : undefined,
      afterChildId:
        childIds.length > 0 ? BigInt(childIds.at(-1) ?? 0) : undefined,
      documents: documentReads([LIVE], held),
    });
    const transcript = replayTranscript(reply, held);
    entryIds.push(...transcript.entries.map((entry) => entry.id));
    childIds.push(...transcript.children.map((child) => child.id));
    held = transcript.documents;
    more = transcript.more;
    calls++;
  }

  expect(calls, "one reply did not hold the session").toBeGreaterThan(1);
  expect(entryIds).toEqual([100, 101, 102, 103, 104, 105]);
  expect(childIds).toEqual([200, 201, 202, 203, 204, 205]);
  expect(held.get(documentAddressKey(LIVE))?.value).toEqual({
    output: [0, 1, 2, 3, 4, 5].map((step) => `${step}`.repeat(80)).join(""),
  });
});

test("the submissions that a read asks for are returned as records, and a reply that stops short of them says so", async () => {
  // Each submission record is 63 bytes, so a reply of 150 holds two.
  const { storage, web } = await session(150);
  const submissions = [30, 31, 32].map(
    (id): StorageWrite => ({
      type: "submission",
      value: {
        id: id as SubmissionId,
        conversationId: ROOT_CONVERSATION_ID,
        type: "continue",
        status: "placed",
      },
    }),
  );
  await write(storage, submissions);

  const first = replayTranscript(
    await web.readTranscript({
      conversationId: BigInt(ROOT_CONVERSATION_ID),
      submissions: {},
    }),
    NOTHING_HELD,
  );
  const second = replayTranscript(
    await web.readTranscript({
      conversationId: BigInt(ROOT_CONVERSATION_ID),
      submissions: { afterId: 31n },
    }),
    NOTHING_HELD,
  );

  expect([first.submissions.map(({ id }) => Number(id)), first.more]).toEqual([
    [30, 31],
    true,
  ]);
  expect([second.submissions.map(({ id }) => Number(id)), second.more]).toEqual(
    [[32], false],
  );
});

test("a session in a newer storage format is refused", async () => {
  const { store, web } = await session();
  store.grantLease(STORAGE_FORMAT + 1);

  const reply = await web.readTranscript({
    conversationId: BigInt(ROOT_CONVERSATION_ID),
  });

  expect(() => replayTranscript(reply, NOTHING_HELD)).toThrow(
    StorageFormatTooNew,
  );
});

test("deltas without a base are refused when the caller holds nothing", () => {
  const reply = create(ReadTranscriptResponseSchema, {
    storageFormat: STORAGE_FORMAT,
    documents: [
      {
        record: JSON.stringify({ id: 20, ...LIVE_RECORD, createdAt: 2 }),
        deltas: [
          {
            seq: 3n,
            kind: DocumentRevision_Kind.DELTA,
            version: 1,
            content: JSON.stringify([["s", ["output"], "x"]]),
          },
        ],
      },
    ],
  });

  expect(() => replayTranscript(reply, NOTHING_HELD)).toThrow(MalformedReply);
});

test("a document of which nothing is held and nothing was sent is asked for again", () => {
  const held: HeldDocuments = new Map([
    [
      documentAddressKey(LIVE),
      {
        record: { id: 20 as DocumentId, ...LIVE_RECORD, createdAt: 2 as Seq },
        version: 1,
        seq: 2 as Seq,
        value: { output: "old" },
      },
    ],
  ]);
  const reply = create(ReadTranscriptResponseSchema, {
    storageFormat: STORAGE_FORMAT,
    documents: [
      {
        record: JSON.stringify({ id: 21, ...LIVE_RECORD, createdAt: 5 }),
        more: true,
      },
    ],
  });

  const transcript = replayTranscript(reply, held);

  expect([...transcript.documents.keys()]).toEqual([]);
  expect(transcript.more).toBe(true);
});

test.each([
  ["a record without an id", { ...LIVE_RECORD, createdAt: 2 }, "{}"],
  [
    "a base that is not an object",
    { id: 20, ...LIVE_RECORD, createdAt: 2 },
    "[1]",
  ],
])("a stored document with %s is refused", (_fault, record, base) => {
  const reply = create(ReadTranscriptResponseSchema, {
    storageFormat: STORAGE_FORMAT,
    documents: [
      {
        record: JSON.stringify(record),
        base: {
          seq: 2n,
          kind: DocumentRevision_Kind.BASE,
          version: 1,
          content: base,
        },
      },
    ],
  });

  expect(() => replayTranscript(reply, NOTHING_HELD)).toThrow(MalformedReply);
});

test("a stored operation that reaches into an object's prototype is refused", async () => {
  const { storage, writer, web } = await session();
  await write(storage, [createLive(20, { output: "a" })]);
  await writer.commit({
    expectedNextSeq: 3n,
    nextSeq: 4n,
    nextId: 21n,
    commitToken: "written-past-the-storage",
    changes: [
      {
        change: {
          case: "insertDocumentRevision",
          value: {
            documentId: 20n,
            revision: {
              seq: 3n,
              kind: DocumentRevision_Kind.DELTA,
              version: 1,
              content: JSON.stringify([["s", ["__proto__", "polluted"], true]]),
            },
          },
        },
      },
    ],
  });

  const reply = await web.readTranscript({
    conversationId: BigInt(ROOT_CONVERSATION_ID),
    documents: documentReads([LIVE], NOTHING_HELD),
  });

  expect(() => replayTranscript(reply, NOTHING_HELD)).toThrow(
    "unsafe path segment",
  );
  expect(({} as { polluted?: boolean }).polluted).toBeUndefined();
});
