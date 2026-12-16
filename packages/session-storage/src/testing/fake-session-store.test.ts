import { expect, test } from "bun:test";
import type { MessageInitShape } from "@bufbuild/protobuf";
import { Code } from "@connectrpc/connect";
import {
  DocumentRevision_Kind,
  LeaseState,
  type RowChangeSchema,
  ScanOrder,
  WorkerOutcome_Kind,
} from "../gen/themis/rpc/session_store_pb";
import { FakeSessionStore } from "./fake-session-store";

type Change = MessageInitShape<typeof RowChangeSchema>;

const ADDRESS = {
  kind: "test.settings",
  scope: { scope: { case: "session" as const, value: {} } },
};

function revision(documentId: bigint, seq: bigint): Change {
  return {
    change: {
      case: "insertDocumentRevision",
      value: {
        documentId,
        revision: {
          seq,
          kind: DocumentRevision_Kind.BASE,
          version: 1,
          content: "{}",
        },
      },
    },
  };
}

function entry(id: bigint, commitSeq: bigint): Change {
  return {
    change: {
      case: "insertEntry",
      value: { id, conversationId: 1n, commitSeq, record: `{"id":${id}}` },
    },
  };
}

const FIRST_COMMIT = "first-commit";

/** A leased session whose first commit, with the token `FIRST_COMMIT`, stored conversation 1, entry 10 and document 20. */
async function storeWithOneCommit() {
  const store = new FakeSessionStore({ replyByteBudget: 1024 });
  store.createSession();
  const client = store.client({ leaseEpoch: store.grantLease(1) });
  await client.commit({
    expectedNextSeq: 1n,
    nextSeq: 2n,
    nextId: 21n,
    commitToken: FIRST_COMMIT,
    changes: [
      {
        change: {
          case: "insertConversation",
          value: { id: 1n, record: '{"id":1}' },
        },
      },
      entry(10n, 1n),
      {
        change: {
          case: "insertDocument",
          value: { id: 20n, address: ADDRESS, createdSeq: 1n, record: "{}" },
        },
      },
      revision(20n, 1n),
    ],
  });
  return { store, client };
}

const refusals: [string, Change[], Code][] = [
  ["an insert of a stored id", [entry(10n, 2n)], Code.AlreadyExists],
  [
    "an upsert of an id that a record of another kind holds",
    [
      {
        change: {
          case: "upsertTask",
          value: {
            id: 10n,
            conversationId: 1n,
            kind: "test.task",
            status: "pending",
            record: "{}",
          },
        },
      },
    ],
    Code.AlreadyExists,
  ],
  [
    "a document at an address whose document is not retired",
    [
      {
        change: {
          case: "insertDocument",
          value: { id: 21n, address: ADDRESS, createdSeq: 2n, record: "{}" },
        },
      },
    ],
    Code.AlreadyExists,
  ],
  [
    "a second revision of a document at one sequence number",
    [revision(20n, 2n), revision(20n, 2n)],
    Code.AlreadyExists,
  ],
  [
    "a retirement of a document that is not stored",
    [
      {
        change: {
          case: "retireDocument",
          value: { id: 99n, retiredSeq: 2n, record: "{}" },
        },
      },
    ],
    Code.NotFound,
  ],
  [
    "a revision of a document that is not stored",
    [revision(99n, 2n)],
    Code.NotFound,
  ],
  [
    "a sequence number outside the commit's range",
    [entry(11n, 7n)],
    Code.InvalidArgument,
  ],
];

const OTHER_ADDRESS = { ...ADDRESS, kind: "test.other" };

test.each([2n, 4n])(
  "Commit refuses a new document that is created at 3 and retired at %d",
  async (retiredSeq) => {
    const { client } = await storeWithOneCommit();

    const outcome = client.commit({
      expectedNextSeq: 2n,
      nextSeq: 5n,
      nextId: 22n,
      commitToken: "second-commit",
      changes: [
        {
          change: {
            case: "insertDocument",
            value: {
              id: 21n,
              address: OTHER_ADDRESS,
              createdSeq: 3n,
              retiredSeq,
              record: "{}",
            },
          },
        },
      ],
    });

    await expect(outcome).rejects.toMatchObject({ code: Code.InvalidArgument });
  },
);

test("a revision of a retired document is stored", async () => {
  const { client } = await storeWithOneCommit();

  await client.commit({
    expectedNextSeq: 2n,
    nextSeq: 3n,
    nextId: 21n,
    commitToken: "second-commit",
    changes: [
      {
        change: {
          case: "retireDocument",
          value: { id: 20n, retiredSeq: 2n, record: "{}" },
        },
      },
      revision(20n, 2n),
    ],
  });

  const { document } = await client.readDocument({ id: 20n });
  expect(document?.base?.seq).toBe(2n);
});

test("a deletion of the revisions of an id that no document has deletes nothing, and the commit is stored", async () => {
  const { client } = await storeWithOneCommit();

  await client.commit({
    expectedNextSeq: 2n,
    nextSeq: 3n,
    nextId: 21n,
    commitToken: "second-commit",
    changes: [
      { change: { case: "deleteDocumentRevisions", value: 99n } },
      { change: { case: "deleteDocumentRevisions", value: 10n } },
    ],
  });

  expect((await client.readCounters({})).nextSeq).toBe(3n);
  expect((await client.readDocument({ id: 20n })).document?.base?.seq).toBe(1n);
});

test("an entry of a conversation that the session does not hold is stored as it is", async () => {
  const { client } = await storeWithOneCommit();

  await client.commit({
    expectedNextSeq: 2n,
    nextSeq: 3n,
    nextId: 22n,
    commitToken: "second-commit",
    changes: [
      {
        change: {
          case: "insertEntry",
          value: {
            id: 21n,
            conversationId: 77n,
            commitSeq: 2n,
            record: '{"id":21}',
          },
        },
      },
    ],
  });

  const { entries } = await client.scanEntries({
    conversationId: 77n,
    order: ScanOrder.ASCENDING,
    limit: 10,
  });
  expect(entries.map((found) => found.record)).toEqual(['{"id":21}']);
});

test.each(refusals)("Commit refuses %s", async (_rule, changes, code) => {
  const { client } = await storeWithOneCommit();

  const outcome = client.commit({
    expectedNextSeq: 2n,
    nextSeq: 3n,
    nextId: 22n,
    commitToken: "second-commit",
    changes,
  });

  await expect(outcome).rejects.toMatchObject({ code });
});

test("a refused commit stores none of its changes and leaves the counters", async () => {
  const { client } = await storeWithOneCommit();

  const outcome = client.commit({
    expectedNextSeq: 2n,
    nextSeq: 3n,
    nextId: 22n,
    commitToken: "second-commit",
    changes: [entry(11n, 2n), entry(10n, 2n)],
  });

  await expect(outcome).rejects.toMatchObject({ code: Code.AlreadyExists });
  const scan = await client.scanEntries({
    minId: 11n,
    maxId: 11n,
    order: ScanOrder.ASCENDING,
    limit: 1,
  });
  expect(scan.entries).toEqual([]);
  expect(await client.readCounters({})).toMatchObject({
    nextId: 21n,
    nextSeq: 2n,
  });
});

test("a commit with the token of the last one applied is answered as stored and writes nothing", async () => {
  const { client } = await storeWithOneCommit();

  await client.commit({
    expectedNextSeq: 1n,
    nextSeq: 2n,
    nextId: 21n,
    commitToken: FIRST_COMMIT,
    changes: [entry(10n, 1n)],
  });

  expect(await client.readCounters({})).toMatchObject({
    nextId: 21n,
    nextSeq: 2n,
  });
});

test("a commit with another token over the sequence numbers of the last one is refused", async () => {
  const { client } = await storeWithOneCommit();

  const outcome = client.commit({
    expectedNextSeq: 1n,
    nextSeq: 2n,
    nextId: 22n,
    commitToken: "second-commit",
    changes: [entry(11n, 1n)],
  });

  await expect(outcome).rejects.toMatchObject({
    code: Code.FailedPrecondition,
  });
  const scan = await client.scanEntries({
    minId: 11n,
    maxId: 11n,
    order: ScanOrder.ASCENDING,
    limit: 1,
  });
  expect(scan.entries).toEqual([]);
});

test("a commit with the token of one before the last is refused", async () => {
  const { client } = await storeWithOneCommit();
  await client.commit({
    expectedNextSeq: 2n,
    nextSeq: 3n,
    nextId: 22n,
    commitToken: "second-commit",
    changes: [entry(11n, 2n)],
  });

  const outcome = client.commit({
    expectedNextSeq: 1n,
    nextSeq: 2n,
    nextId: 21n,
    commitToken: FIRST_COMMIT,
    changes: [entry(10n, 1n)],
  });

  await expect(outcome).rejects.toMatchObject({
    code: Code.FailedPrecondition,
  });
});

test("a retry under the epoch of a writer that was replaced is refused", async () => {
  const { store, client } = await storeWithOneCommit();
  store.grantLease(1);

  const outcome = client.commit({
    expectedNextSeq: 1n,
    nextSeq: 2n,
    nextId: 21n,
    commitToken: FIRST_COMMIT,
    changes: [entry(10n, 1n)],
  });

  await expect(outcome).rejects.toMatchObject({
    code: Code.FailedPrecondition,
  });
});

test("a commit with a sequence number outside its range is invalid under the epoch of a replaced writer too", async () => {
  const { store, client } = await storeWithOneCommit();
  store.grantLease(1);

  const outcome = client.commit({
    expectedNextSeq: 2n,
    nextSeq: 3n,
    nextId: 22n,
    commitToken: "second-commit",
    changes: [entry(11n, 7n)],
  });

  await expect(outcome).rejects.toMatchObject({ code: Code.InvalidArgument });
});

test("a retry of the last commit is answered as stored after its lease was released", async () => {
  const { store, client } = await storeWithOneCommit();
  store.releaseLease();

  await client.commit({
    expectedNextSeq: 1n,
    nextSeq: 2n,
    nextId: 21n,
    commitToken: FIRST_COMMIT,
    changes: [entry(10n, 1n)],
  });

  expect((await client.readCounters({})).nextSeq).toBe(2n);
});

test("a commit with a lower next_id leaves the session's next_id", async () => {
  const { client } = await storeWithOneCommit();

  await client.commit({
    expectedNextSeq: 2n,
    nextSeq: 3n,
    nextId: 12n,
    commitToken: "second-commit",
    changes: [entry(11n, 2n)],
  });

  expect((await client.readCounters({})).nextId).toBe(21n);
});

test("a commit after the lease was released is refused", async () => {
  const { store, client } = await storeWithOneCommit();
  store.releaseLease();

  const outcome = client.commit({
    expectedNextSeq: 2n,
    nextSeq: 3n,
    nextId: 22n,
    commitToken: "second-commit",
    changes: [entry(11n, 2n)],
  });

  await expect(outcome).rejects.toMatchObject({
    code: Code.FailedPrecondition,
  });
});

test("a request that breaks a rule of the contract is refused as invalid", async () => {
  const { client } = await storeWithOneCommit();

  const outcome = client.scanEntries({
    order: ScanOrder.ASCENDING,
    limit: 1001,
  });

  await expect(outcome).rejects.toMatchObject({ code: Code.InvalidArgument });
});

test("a lease is not granted to a storage format below the session's", async () => {
  const { store } = await storeWithOneCommit();
  store.grantLease(3);

  expect(() => store.grantLease(2)).toThrow("storage format 3");
});

const readRoot = { conversationId: 1n };

test("a session without a grant reads as having no lease granted", async () => {
  const store = new FakeSessionStore({ replyByteBudget: 1024 });
  store.createSession();

  const reply = await store.client({}).readTranscript(readRoot);

  expect(reply.leaseState).toBe(LeaseState.NOT_GRANTED);
});

test("a granted lease reads as live", async () => {
  const { client } = await storeWithOneCommit();

  const reply = await client.readTranscript(readRoot);

  expect(reply.leaseState).toBe(LeaseState.LIVE);
});

test("a lease that expired reads as expired, and it still admits a commit", async () => {
  const { store, client } = await storeWithOneCommit();
  store.expireLease();

  await client.commit({
    expectedNextSeq: 2n,
    nextSeq: 3n,
    nextId: 22n,
    commitToken: "second-commit",
    changes: [entry(11n, 2n)],
  });

  const reply = await client.readTranscript(readRoot);
  expect(reply.leaseState).toBe(LeaseState.EXPIRED);
  expect(reply.entries.map((found) => found.record)).toEqual([
    '{"id":10}',
    '{"id":11}',
  ]);
});

test("a released lease reads as released", async () => {
  const { store, client } = await storeWithOneCommit();
  store.releaseLease();

  const reply = await client.readTranscript(readRoot);

  expect(reply.leaseState).toBe(LeaseState.RELEASED);
});

function submission(
  id: bigint,
  conversationId: bigint,
  status: string,
): Change {
  return {
    change: {
      case: "upsertSubmission",
      value: {
        id,
        conversationId,
        status,
        record: `{"id":${id},"status":"${status}"}`,
      },
    },
  };
}

/** A session with the submissions 30 and 32 of conversation 1 and 31 of conversation 2, where 30 was replaced once. */
async function storeWithSubmissions(replyByteBudget = 1024) {
  const store = new FakeSessionStore({ replyByteBudget });
  store.createSession();
  const client = store.client({ leaseEpoch: store.grantLease(1) });
  await client.commit({
    expectedNextSeq: 1n,
    nextSeq: 2n,
    nextId: 33n,
    commitToken: "first-commit",
    changes: [
      submission(30n, 1n, "queued"),
      submission(31n, 2n, "done"),
      submission(32n, 1n, "placed"),
      submission(30n, 1n, "unanswered"),
    ],
  });
  return client;
}

test("a read that asks for no submissions returns none", async () => {
  const client = await storeWithSubmissions();

  const reply = await client.readTranscript(readRoot);

  expect([reply.submissions, reply.moreSubmissions]).toEqual([[], false]);
});

test("the submissions of the conversation are returned oldest first, each as it is stored now", async () => {
  const client = await storeWithSubmissions();

  const reply = await client.readTranscript({ ...readRoot, submissions: {} });

  expect(reply.submissions).toEqual([
    '{"id":30,"status":"unanswered"}',
    '{"id":32,"status":"placed"}',
  ]);
  expect(reply.moreSubmissions).toBe(false);
});

test("only the submissions behind the cursor are returned", async () => {
  const client = await storeWithSubmissions();

  const reply = await client.readTranscript({
    ...readRoot,
    submissions: { afterId: 30n },
  });

  expect(reply.submissions).toEqual(['{"id":32,"status":"placed"}']);
});

test("a reply stops short of the submissions that exceed its bound", async () => {
  // Each record is over 20 bytes, so a reply of 40 holds one.
  const client = await storeWithSubmissions(40);

  const reply = await client.readTranscript({ ...readRoot, submissions: {} });

  expect(reply.submissions).toEqual(['{"id":30,"status":"unanswered"}']);
  expect(reply.moreSubmissions).toBe(true);
});

function task(
  id: bigint,
  conversationId: bigint,
  kind: string,
  status: string,
): Change {
  return {
    change: {
      case: "upsertTask",
      value: {
        id,
        conversationId,
        kind,
        status,
        record: `{"id":${id},"status":"${status}"}`,
      },
    },
  };
}

/** A session with the reporters 40 and 43 of conversation 1 and 42 of conversation 2, and the generation 41. */
async function storeWithTasks(replyByteBudget = 1024) {
  const store = new FakeSessionStore({ replyByteBudget });
  store.createSession();
  const client = store.client({ leaseEpoch: store.grantLease(1) });
  await client.commit({
    expectedNextSeq: 1n,
    nextSeq: 2n,
    nextId: 44n,
    commitToken: "first-commit",
    changes: [
      task(40n, 1n, "reporter", "sleeping"),
      task(41n, 1n, "generation", "running"),
      task(42n, 2n, "reporter", "pending"),
      task(43n, 1n, "reporter", "terminal"),
    ],
  });
  return client;
}

test("a read that asks for no tasks returns none", async () => {
  const client = await storeWithTasks();

  const reply = await client.readTranscript(readRoot);

  expect(reply.tasks).toEqual([]);
});

test("the tasks of the kind in one of the statuses are returned oldest first, of every conversation", async () => {
  const client = await storeWithTasks();

  const reply = await client.readTranscript({
    ...readRoot,
    tasks: { kind: "reporter", statuses: ["pending", "sleeping"] },
  });

  expect(reply.tasks).toEqual([
    '{"id":40,"status":"sleeping"}',
    '{"id":42,"status":"pending"}',
  ]);
});

test("the tasks are returned whole where they exceed the bound of a reply", async () => {
  // Each record is over 20 bytes, so a reply of 40 holds one of what it bounds.
  const client = await storeWithTasks(40);

  const reply = await client.readTranscript({
    ...readRoot,
    tasks: { kind: "reporter", statuses: ["pending", "sleeping"] },
  });

  expect(reply.tasks).toHaveLength(2);
});

const STEER = {
  message: { case: "steer" as const, value: { text: "Also check splice." } },
};

/** A store whose session has the unread steer `r-1` and a held lease. */
async function storeWithOneSteer() {
  const store = new FakeSessionStore({
    replyByteBudget: 1024,
    now: () => new Date("2026-08-01T00:00:00Z"),
  });
  const web = store.client({});
  await web.appendInbound({ requestId: "r-1", message: STEER });
  const writer = store.client({ leaseEpoch: store.grantLease(1) });
  return { store, web, writer };
}

const read = (web: ReturnType<FakeSessionStore["client"]>) =>
  web.readTranscript({ conversationId: 1n, documents: [] });

test("AppendInbound: the first message of an Analysis creates the session's row", async () => {
  const store = new FakeSessionStore({ replyByteBudget: 1024 });

  await store.client({}).appendInbound({ requestId: "r-1", message: STEER });

  expect(store.grantLease(1)).toBe(1n);
});

test("AppendInbound: a stored message is unread, with the time it was appended", async () => {
  const { web } = await storeWithOneSteer();

  const { unreadInbound } = await read(web);

  expect(unreadInbound.map((inbound) => inbound.requestId)).toEqual(["r-1"]);
  expect(unreadInbound[0]?.appendedAt?.seconds).toBe(
    BigInt(Date.parse("2026-08-01T00:00:00Z") / 1000),
  );
});

test("ReadTranscript: unread messages beyond the reply's bound are left out, oldest kept, and the reply says so", async () => {
  const store = new FakeSessionStore({ replyByteBudget: 64 });
  const web = store.client({});
  const steer = (text: string) => ({
    message: { case: "steer" as const, value: { text } },
  });
  await web.appendInbound({ requestId: "r-1", message: steer("a".repeat(40)) });
  await web.appendInbound({ requestId: "r-2", message: steer("b".repeat(40)) });

  const reply = await read(web);

  expect(reply.unreadInbound.map((inbound) => inbound.requestId)).toEqual([
    "r-1",
  ]);
  expect(reply.moreUnreadInbound).toBe(true);
});

test("AppendInbound: a second call with the same request id and message stores nothing and enqueues again", async () => {
  const { store, web } = await storeWithOneSteer();

  await web.appendInbound({ requestId: "r-1", message: STEER });

  expect((await read(web)).unreadInbound).toHaveLength(1);
  expect(store.wakeUps).toBe(2);
});

test("AppendInbound: a request id stored with a different message is ALREADY_EXISTS", async () => {
  const { web } = await storeWithOneSteer();

  const again = web.appendInbound({
    requestId: "r-1",
    message: { message: { case: "steer", value: { text: "Other text." } } },
  });

  await expect(again).rejects.toMatchObject({ code: Code.AlreadyExists });
});

test("AppendInbound: a wake-up that cannot be enqueued is UNAVAILABLE with the message stored", async () => {
  const { store, web } = await storeWithOneSteer();
  store.failWakeUps(true);

  const append = web.appendInbound({
    requestId: "r-2",
    message: { message: { case: "interrupt", value: {} } },
  });

  await expect(append).rejects.toMatchObject({ code: Code.Unavailable });
  expect(
    (await read(web)).unreadInbound.map((inbound) => inbound.requestId),
  ).toEqual(["r-1", "r-2"]);
});

test("AppendInbound: a new message resets the count of starts without progress", async () => {
  const { store, web } = await storeWithOneSteer();
  store.setStartLimitReached(true);

  await web.appendInbound({
    requestId: "r-2",
    message: { message: { case: "interrupt", value: {} } },
  });

  expect((await read(web)).startLimitReached).toBe(false);
});

test("FindInbound: an unread message is found by its request id, with the time it was appended", async () => {
  const { web } = await storeWithOneSteer();

  const { inbound } = await web.findInbound({ requestId: "r-1" });

  expect(inbound?.message?.message).toEqual({
    case: "steer",
    value: expect.objectContaining({ text: "Also check splice." }),
  });
  expect(inbound?.appendedAt?.seconds).toBe(
    BigInt(Date.parse("2026-08-01T00:00:00Z") / 1000),
  );
});

test("FindInbound: a message that was acknowledged as delivered is still found", async () => {
  const { web, writer } = await storeWithOneSteer();
  await writer.ackInbound({
    requestId: "r-1",
    result: { case: "delivered", value: {} },
  });

  const { inbound } = await web.findInbound({ requestId: "r-1" });

  expect(inbound?.requestId).toBe("r-1");
});

test("FindInbound: a request id that the session does not hold finds no message", async () => {
  const { web } = await storeWithOneSteer();

  const { inbound } = await web.findInbound({ requestId: "r-2" });

  expect(inbound).toBeUndefined();
});

test("FindInbound: an Analysis without a session row has no message", async () => {
  const store = new FakeSessionStore({ replyByteBudget: 1024 });

  const { inbound } = await store.client({}).findInbound({ requestId: "r-1" });

  expect(inbound).toBeUndefined();
});

test("AckInbound: a message acknowledged as delivered is no longer unread", async () => {
  const { web, writer } = await storeWithOneSteer();

  await writer.ackInbound({
    requestId: "r-1",
    result: { case: "delivered", value: {} },
  });

  expect((await read(web)).unreadInbound).toEqual([]);
});

test("AckInbound: a message acknowledged as failed is listed with its reason and is no longer unread", async () => {
  const { web, writer } = await storeWithOneSteer();

  await writer.ackInbound({
    requestId: "r-1",
    result: { case: "failed", value: { reason: "Unknown model." } },
  });

  const reply = await read(web);
  expect(reply.unreadInbound).toEqual([]);
  expect(
    reply.failedInbound.map((failed) => [
      failed.inbound?.requestId,
      failed.reason,
    ]),
  ).toEqual([["r-1", "Unknown model."]]);
});

test("ReadTranscript: a failed kickoff is listed in front of the newest failed messages, also where they fill the bound", async () => {
  const store = new FakeSessionStore({ replyByteBudget: 1 << 20 });
  const web = store.client({});
  await web.appendInbound({
    requestId: "web:kickoff",
    message: {
      message: {
        case: "kickoff",
        value: { text: "Assess the variant.", modelId: "model-a" },
      },
    },
  });
  const writer = store.client({ leaseEpoch: store.grantLease(1) });
  const failed = { case: "failed", value: { reason: "no" } } as const;
  await writer.ackInbound({ requestId: "web:kickoff", result: failed });
  const steers = Array.from({ length: 21 }, (_, index) => `r-${index + 1}`);
  for (const requestId of steers) {
    await web.appendInbound({ requestId, message: STEER });
    await writer.ackInbound({ requestId, result: failed });
  }

  const listed = (await read(web)).failedInbound.map(
    (each) => each.inbound?.requestId,
  );

  // The oldest steer is left out by the bound of 20, and the kickoff is not.
  expect(listed).toEqual(["web:kickoff", ...steers.slice(1)]);
});

test("AckInbound: a claim without the lease's epoch is FAILED_PRECONDITION", async () => {
  const { store } = await storeWithOneSteer();

  const ack = store.client({ leaseEpoch: 7n }).ackInbound({
    requestId: "r-1",
    result: { case: "delivered", value: {} },
  });

  await expect(ack).rejects.toMatchObject({ code: Code.FailedPrecondition });
});

test("AckInbound: a second acknowledgement with the other result is ALREADY_EXISTS, and the first one stays", async () => {
  const { web, writer } = await storeWithOneSteer();
  await writer.ackInbound({
    requestId: "r-1",
    result: { case: "delivered", value: {} },
  });

  const other = writer.ackInbound({
    requestId: "r-1",
    result: { case: "failed", value: { reason: "Unknown model." } },
  });

  await expect(other).rejects.toMatchObject({ code: Code.AlreadyExists });
  expect((await read(web)).failedInbound).toEqual([]);
});

test("AckInbound: a repeat as failed with another reason succeeds and keeps the first reason", async () => {
  const { web, writer } = await storeWithOneSteer();
  await writer.ackInbound({
    requestId: "r-1",
    result: { case: "failed", value: { reason: "Unknown model." } },
  });

  await writer.ackInbound({
    requestId: "r-1",
    result: { case: "failed", value: { reason: "Another reason." } },
  });

  const failed = (await read(web)).failedInbound;
  expect(failed.map(({ reason }) => reason)).toEqual(["Unknown model."]);
});

test("AckInbound: under a released lease the other result is FAILED_PRECONDITION, as any acknowledgement is", async () => {
  const { store, writer } = await storeWithOneSteer();
  await writer.ackInbound({
    requestId: "r-1",
    result: { case: "delivered", value: {} },
  });
  store.releaseLease();

  const other = writer.ackInbound({
    requestId: "r-1",
    result: { case: "failed", value: { reason: "Unknown model." } },
  });

  await expect(other).rejects.toMatchObject({ code: Code.FailedPrecondition });
});

test("AckInbound: an Analysis without a session row is FAILED_PRECONDITION", async () => {
  const store = new FakeSessionStore({ replyByteBudget: 1024 });

  const ack = store.client({ leaseEpoch: 1n }).ackInbound({
    requestId: "r-1",
    result: { case: "delivered", value: {} },
  });

  await expect(ack).rejects.toMatchObject({ code: Code.FailedPrecondition });
});

test("AckInbound: an unknown request id is NOT_FOUND", async () => {
  const { writer } = await storeWithOneSteer();

  const ack = writer.ackInbound({
    requestId: "r-9",
    result: { case: "delivered", value: {} },
  });

  await expect(ack).rejects.toMatchObject({ code: Code.NotFound });
});

test("ReadTranscript: an unread message whose request id a submission has is left out", async () => {
  const { web, writer } = await storeWithOneSteer();
  await writer.commit({
    expectedNextSeq: 1n,
    nextSeq: 2n,
    nextId: 31n,
    commitToken: "admit-r-1",
    changes: [
      {
        change: {
          case: "upsertSubmission",
          value: {
            id: 30n,
            conversationId: 1n,
            requestId: "r-1",
            status: "queued",
            record: '{"id":30}',
          },
        },
      },
    ],
  });

  expect((await read(web)).unreadInbound).toEqual([]);
});

test("ReadTranscript: a recorded outcome is returned until a lease is granted", async () => {
  const store = new FakeSessionStore({ replyByteBudget: 1024 });
  store.createSession();
  store.recordOutcome(
    WorkerOutcome_Kind.START_FAILED,
    "The workspace could not be restored.",
  );
  const before = await read(store.client({}));

  store.grantLease(1);

  expect(before.lastOutcome?.detail).toBe(
    "The workspace could not be restored.",
  );
  expect((await read(store.client({}))).lastOutcome).toBeUndefined();
});
