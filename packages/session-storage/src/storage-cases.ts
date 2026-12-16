/**
 * The storage's own cases, which Pi Durable's conformance suite does not cover: what `SessionStorage`
 * does with a group of commits, a lost answer, a replaced writer and a paged read. They run over
 * any session store, which a test file supplies as a `SessionSource`.
 */

import { describe, expect, test } from "bun:test";
import { Code, ConnectError } from "@connectrpc/connect";
import {
  BACKGROUND_CONTEXT,
  withAbortSignal,
} from "@earendil-works/chord/context";
import type { JsonValue } from "@earendil-works/chord/json";
import {
  type ConversationId,
  type DocumentId,
  type EntryId,
  ROOT_CONVERSATION_ID,
  type StorageWrite,
  type SubmissionId,
  type SubmissionRecord,
  type TaskId,
  type TaskRecord,
} from "@earendil-works/pi-durable";
import type { SessionStoreClient } from "./client";
import { SessionStoreUnreachable, WriterReplaced } from "./errors";
import type { CommitRequest } from "./gen/themis/rpc/session_store_pb";
import { SessionStorage, type SessionStorageOptions } from "./storage";

/** A session with its row, no record and a held lease. */
export type LeasedSession = {
  /** A client whose calls carry the epoch of the lease. */
  readonly client: SessionStoreClient;
  /**
   * Has another worker take the lease, as after the expiry of the one that `client` holds.
   * Returns a client whose calls carry the new epoch.
   */
  takeOver(): Promise<SessionStoreClient>;
};

/** The session store that the cases run over. Each call gives a session that no case has used. */
export type SessionSource = {
  /** `replyByteBudget` is the size at which the store cuts a reply short. The default leaves a reply whole. */
  leased(replyByteBudget?: number): Promise<LeasedSession>;
  /** A client of an Analysis that has no session row. Its calls carry no lease epoch. */
  withoutSession(): Promise<SessionStoreClient>;
};

const context = BACKGROUND_CONTEXT;
const MEBIBYTE = 1024 * 1024;

const WITHOUT_WAITS = {
  sleep: async () => {},
  random: () => 0,
} satisfies Partial<SessionStorageOptions>;

function open(
  client: SessionStoreClient,
  options: Partial<SessionStorageOptions> = {},
): Promise<SessionStorage> {
  return SessionStorage.open(client, {
    commitByteBudget: MEBIBYTE,
    ...WITHOUT_WAITS,
    ...options,
  });
}

const rootWrite: StorageWrite = {
  type: "conversation",
  value: { id: ROOT_CONVERSATION_ID },
};

function noteWrite(id: number, text: string): StorageWrite {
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

/** Commits `batches` and returns the result with the receipts as `[index, seq]` pairs. */
async function commit(
  storage: SessionStorage,
  batches: readonly (readonly StorageWrite[])[],
) {
  const receipts: [number, number][] = [];
  const result = await storage.commit(
    batches,
    (index, seq) => receipts.push([index, seq]),
    context,
  );
  return { result, receipts };
}

/**
 * The error that `outcome` rejects with. A case awaits a rejection here and never under
 * `expect(promise).rejects`: under Bun 1.4.2 a call through connect-node's HTTP/2 client does not
 * complete while that matcher waits for it, so the case would hang over a served store.
 */
async function rejectionOf(outcome: Promise<unknown>): Promise<unknown> {
  let value: unknown;
  try {
    value = await outcome;
  } catch (error) {
    return error;
  }
  throw new Error(`Expected a rejection, got ${Bun.inspect(value)}`);
}

const connectionLost = () =>
  new ConnectError("connection lost", Code.Unavailable);

/** `client` with every Commit request that passes through it kept in `sent`. */
function recordingCommits(client: SessionStoreClient) {
  const sent: CommitRequest[] = [];
  const recording: SessionStoreClient = {
    ...client,
    commit: (request, options) => {
      sent.push(request as CommitRequest);
      return client.commit(request, options);
    },
  };
  return { recording, sent };
}

/** Each request's `[expected_next_seq, next_seq]`. */
const sequenceRanges = (sent: readonly CommitRequest[]) =>
  sent.map((request) => [
    Number(request.expectedNextSeq),
    Number(request.nextSeq),
  ]);

export function registerStorageCases(
  name: string,
  sessions: SessionSource,
): void {
  describe(name, () => {
    describe("a group of commits and the byte budget", () => {
      test("a group above the budget is stored by several Commit rpcs", async () => {
        const { client } = await sessions.leased();
        const { recording, sent } = recordingCommits(client);
        const storage = await open(recording, { commitByteBudget: 1500 });
        await commit(storage, [[rootWrite]]);
        sent.length = 0;

        const { result, receipts } = await commit(storage, [
          [noteWrite(10, "a".repeat(600))],
          [noteWrite(11, "b".repeat(600))],
          [noteWrite(12, "c".repeat(600))],
        ]);

        expect(result).toEqual({ kind: "stored", stored: 3 });
        expect(receipts).toEqual([
          [0, 2],
          [1, 3],
          [2, 4],
        ]);
        expect(sequenceRanges(sent)).toEqual([
          [2, 4],
          [4, 5],
        ]);
      });

      test("a single commit above the budget is sent in an rpc of its own", async () => {
        const { client } = await sessions.leased();
        const { recording, sent } = recordingCommits(client);
        const storage = await open(recording, { commitByteBudget: 100 });

        const { result } = await commit(storage, [
          [rootWrite],
          [noteWrite(10, "a".repeat(600))],
          [noteWrite(11, "b")],
        ]);

        expect(result).toEqual({ kind: "stored", stored: 3 });
        expect(sequenceRanges(sent)).toEqual([
          [1, 2],
          [2, 3],
          [3, 4],
        ]);
      });

      test("the commits of the rpcs before a failed one keep their receipts", async () => {
        const { client } = await sessions.leased();
        let calls = 0;
        const failingSecond: SessionStoreClient = {
          ...client,
          commit: (request, options) => {
            calls++;
            if (calls === 2) {
              throw new ConnectError("the rows disagree", Code.AlreadyExists, {
                "x-themis-status-authored": "1",
              });
            }
            return client.commit(request, options);
          },
        };
        const storage = await open(failingSecond, { commitByteBudget: 100 });
        const receipts: number[] = [];

        const outcome = storage.commit(
          [[rootWrite], [noteWrite(10, "a".repeat(600))]],
          (index) => receipts.push(index),
          context,
        );

        expect(await rejectionOf(outcome)).toHaveProperty(
          "message",
          expect.stringContaining("the rows disagree"),
        );
        expect(receipts).toEqual([0]);
        const reopened = await open(client);
        expect(
          await reopened.conversation(ROOT_CONVERSATION_ID, context),
        ).toEqual({
          id: ROOT_CONVERSATION_ID,
        });
        expect(await reopened.entry(10 as EntryId, context)).toBeUndefined();
      });
    });

    describe("a Commit rpc without an answer", () => {
      test("a commit whose response is lost is stored once", async () => {
        const { client } = await sessions.leased();
        let lost = false;
        const losingResponse: SessionStoreClient = {
          ...client,
          commit: async (request, options) => {
            const response = await client.commit(request, options);
            if (!lost) {
              lost = true;
              throw connectionLost();
            }
            return response;
          },
        };
        const storage = await open(losingResponse);

        const { result, receipts } = await commit(storage, [
          [rootWrite, noteWrite(10, "once")],
        ]);

        expect(lost, "the first response was dropped").toBe(true);
        expect(result).toEqual({ kind: "stored", stored: 1 });
        expect(receipts).toEqual([[0, 1]]);
        expect((await client.readCounters({})).nextSeq).toBe(2n);
        const next = await commit(storage, [[noteWrite(11, "next")]]);
        expect(next.receipts).toEqual([[0, 2]]);
      });

      test("a retry carries the token of the request that it repeats", async () => {
        const { client } = await sessions.leased();
        const { recording, sent } = recordingCommits(client);
        let lost = false;
        const losingResponse: SessionStoreClient = {
          ...recording,
          commit: async (request, options) => {
            const response = await recording.commit(request, options);
            if (!lost) {
              lost = true;
              throw connectionLost();
            }
            return response;
          },
        };
        const storage = await open(losingResponse);

        await commit(storage, [[rootWrite]]);

        expect(sent).toHaveLength(2);
        expect(sent[1]?.commitToken).toBe(sent[0]?.commitToken as string);
      });

      test("each Commit rpc of a storage carries a token of its own", async () => {
        const { client } = await sessions.leased();
        const { recording, sent } = recordingCommits(client);
        const storage = await open(recording, { commitByteBudget: 1500 });

        await commit(storage, [[rootWrite]]);
        await commit(storage, [
          [noteWrite(10, "a".repeat(1000))],
          [noteWrite(11, "b".repeat(1000))],
        ]);

        expect(sent).toHaveLength(3);
        expect(new Set(sent.map((request) => request.commitToken)).size).toBe(
          3,
        );
      });

      test("a commit whose request is lost is stored by the retry", async () => {
        const { client } = await sessions.leased();
        let lost = false;
        const losingRequest: SessionStoreClient = {
          ...client,
          commit: (request, options) => {
            if (!lost) {
              lost = true;
              throw connectionLost();
            }
            return client.commit(request, options);
          },
        };
        const storage = await open(losingRequest);

        const { result } = await commit(storage, [
          [rootWrite, noteWrite(10, "late")],
        ]);

        expect(result).toEqual({ kind: "stored", stored: 1 });
        expect(
          (await storage.entry(10 as EntryId, context))?.entry.data,
        ).toEqual({
          text: "late",
        });
      });

      test("a commit that is never answered rejects as unreachable after the policy's attempts", async () => {
        const { client } = await sessions.leased();
        let attempts = 0;
        const silent: SessionStoreClient = {
          ...client,
          commit: () => {
            attempts++;
            throw connectionLost();
          },
        };
        const storage = await open(silent, {
          retry: {
            attempts: 3,
            attemptTimeoutMs: 1000,
            initialDelayMs: 1,
            maxDelayMs: 1,
          },
        });

        const outcome = commit(storage, [[rootWrite]]);

        expect(await rejectionOf(outcome)).toBeInstanceOf(
          SessionStoreUnreachable,
        );
        expect(attempts).toBe(3);
      });

      test("a storage whose commit was never answered sends no further commit", async () => {
        const { client } = await sessions.leased();
        let attempts = 0;
        const silent: SessionStoreClient = {
          ...client,
          commit: () => {
            attempts++;
            throw connectionLost();
          },
        };
        const storage = await open(silent, {
          retry: {
            attempts: 2,
            attemptTimeoutMs: 1000,
            initialDelayMs: 1,
            maxDelayMs: 1,
          },
        });
        expect(
          await rejectionOf(commit(storage, [[rootWrite]])),
        ).toBeInstanceOf(SessionStoreUnreachable);
        expect(attempts).toBe(2);

        const later = commit(storage, [[rootWrite]]);

        expect(await rejectionOf(later)).toBeInstanceOf(
          SessionStoreUnreachable,
        );
        expect(attempts).toBe(2);
      });
    });

    describe("the session's counters", () => {
      test("a storage opened on a written session continues behind the stored ids and sequence numbers", async () => {
        const { client } = await sessions.leased();
        const first = await open(client);
        await commit(first, [[rootWrite], [noteWrite(100, "explicit id")]]);

        const second = await open(client);
        const minted = await second.mintId<EntryId>();
        const { receipts } = await commit(second, [
          [noteWrite(minted, "next")],
        ]);

        expect(minted).toBe(101 as EntryId);
        expect(receipts).toEqual([[0, 3]]);
      });

      test("an id that was minted and never stored is not minted again after a later commit", async () => {
        const { client } = await sessions.leased();
        const first = await open(client);
        const unused = await first.mintId<EntryId>();
        await commit(first, [[rootWrite]]);

        const second = await open(client);
        const minted = await second.mintId<EntryId>();

        expect(unused).toBe(2 as EntryId);
        expect(minted).toBe(3 as EntryId);
      });

      test("a second commit while one is in flight is refused", async () => {
        const { client } = await sessions.leased();
        const held = Promise.withResolvers<void>();
        const reached = Promise.withResolvers<void>();
        let calls = 0;
        const holdingTheFirst: SessionStoreClient = {
          ...client,
          commit: async (request, options) => {
            calls++;
            if (calls === 1) {
              reached.resolve();
              await held.promise;
            }
            return client.commit(request, options);
          },
        };
        const storage = await open(holdingTheFirst);
        const first = commit(storage, [[rootWrite]]);
        await reached.promise;

        const second = commit(storage, [[noteWrite(10, "overlapping")]]);

        expect(await rejectionOf(second)).toHaveProperty(
          "message",
          expect.stringContaining("while a commit is in flight"),
        );
        held.resolve();
        expect((await first).result).toEqual({ kind: "stored", stored: 1 });
      });
    });

    describe("a document's life across a group of commits", () => {
      const settings = {
        kind: "test.settings",
        scope: { kind: "session" },
      } as const;

      function createSettings(id: number, value: { n: number }): StorageWrite {
        return {
          type: "document.create",
          record: { id: id as DocumentId, ...settings },
          content: { kind: "base", version: 1, value },
        };
      }

      test("a document is created at the address of one that an earlier commit of the group retired", async () => {
        const { client } = await sessions.leased();
        const storage = await open(client);
        await commit(storage, [[createSettings(20, { n: 1 })]]);

        const { result } = await commit(storage, [
          [{ type: "document.retire", id: 20 as DocumentId }],
          [createSettings(21, { n: 2 })],
        ]);

        expect(result).toEqual({ kind: "stored", stored: 2 });
        expect(
          (await storage.findDocument(settings, "current", context))?.id,
        ).toBe(21 as DocumentId);
      });

      test("a new base of a document without history removes the revisions before it", async () => {
        const { client } = await sessions.leased();
        const storage = await open(client);
        await commit(storage, [[createSettings(20, { n: 1 })]]);

        await commit(storage, [
          [
            {
              type: "document.change",
              id: 20 as DocumentId,
              content: { kind: "base", version: 1, value: { n: 2 } },
            },
          ],
        ]);

        const asOfCreation = await client.readDocument({ id: 20n, atSeq: 1n });
        expect(asOfCreation.document?.base).toBeUndefined();
        expect(
          (await storage.document(20 as DocumentId, "current", context))?.value,
        ).toEqual({ n: 2 });
      });

      test("the retirement of a document without history removes its revisions", async () => {
        const { client } = await sessions.leased();
        const storage = await open(client);
        await commit(storage, [[createSettings(20, { n: 1 })]]);

        await commit(storage, [
          [
            { type: "document.retire", id: 20 as DocumentId },
            {
              type: "document.change",
              id: 20 as DocumentId,
              content: { kind: "delta", version: 1, ops: [["s", ["n"], 2]] },
            },
          ],
        ]);

        const stored = await client.readDocument({ id: 20n });
        expect(stored.document?.record).toBeDefined();
        expect(stored.document?.base).toBeUndefined();
        expect(stored.document?.deltas).toEqual([]);
      });
    });

    describe("a storage opened again under the lease of the one before it", () => {
      test("a commit over the sequence numbers of a late commit of the first storage rejects as WriterReplaced", async () => {
        // The first storage's request is held on the way, and its storage gives up on it. The request
        // arrives after the second storage has read the stored state for a commit of its own, and
        // before that commit does.
        const { client } = await sessions.leased();
        const onTheWay: CommitRequest[] = [];
        const delaying: SessionStoreClient = {
          ...client,
          commit: (request) => {
            onTheWay.push(request as CommitRequest);
            throw connectionLost();
          },
        };
        const first = await open(delaying, {
          retry: {
            attempts: 1,
            attemptTimeoutMs: 1000,
            initialDelayMs: 1,
            maxDelayMs: 1,
          },
        });
        expect(
          await rejectionOf(
            commit(first, [[rootWrite, noteWrite(10, "of the first storage")]]),
          ),
        ).toBeInstanceOf(SessionStoreUnreachable);
        const behindTheLateRequest: SessionStoreClient = {
          ...client,
          commit: async (request, options) => {
            await client.commit(onTheWay[0] as CommitRequest);
            return client.commit(request, options);
          },
        };
        const second = await open(behindTheLateRequest);

        const outcome = commit(second, [
          [rootWrite, noteWrite(10, "of the second storage")],
        ]);

        expect(await rejectionOf(outcome)).toBeInstanceOf(WriterReplaced);
        const reader = await open(client);
        expect(
          (await reader.entry(10 as EntryId, context))?.entry.data,
        ).toEqual({
          text: "of the first storage",
        });
      });
    });

    describe("a session that another writer has taken", () => {
      test("a commit under a stale lease epoch rejects as WriterReplaced and stores nothing", async () => {
        const { client, takeOver } = await sessions.leased();
        const storage = await open(client);
        await commit(storage, [[rootWrite]]);
        const successor = await takeOver();

        const outcome = commit(storage, [[noteWrite(10, "stale")]]);

        expect(await rejectionOf(outcome)).toBeInstanceOf(WriterReplaced);
        const reopened = await open(successor);
        expect(await reopened.entry(10 as EntryId, context)).toBeUndefined();
      });

      test("a commit from a sequence number that the session has passed rejects as WriterReplaced", async () => {
        const { client } = await sessions.leased();
        const first = await open(client);
        const second = await open(client);
        await commit(first, [[rootWrite]]);
        await commit(first, [[noteWrite(40, "ahead")]]);

        const outcome = commit(second, [[noteWrite(50, "behind")]]);

        expect(await rejectionOf(outcome)).toBeInstanceOf(WriterReplaced);
      });

      test("a storage that was replaced sends no further commit", async () => {
        const { client, takeOver } = await sessions.leased();
        let sent = 0;
        const counting: SessionStoreClient = {
          ...client,
          commit: (request, options) => {
            sent++;
            return client.commit(request, options);
          },
        };
        const storage = await open(counting);
        await takeOver();
        expect(
          await rejectionOf(commit(storage, [[rootWrite]])),
        ).toBeInstanceOf(WriterReplaced);
        expect(sent).toBe(1);

        const later = commit(storage, [[rootWrite]]);

        expect(await rejectionOf(later)).toBeInstanceOf(WriterReplaced);
        expect(sent).toBe(1);
      });
    });

    describe("a read that fails", () => {
      test("a read is repeated after a failure without an answer", async () => {
        const { client } = await sessions.leased();
        let failed = false;
        const flaky: SessionStoreClient = {
          ...client,
          readRecord: (request, options) => {
            if (!failed) {
              failed = true;
              throw connectionLost();
            }
            return client.readRecord(request, options);
          },
        };
        const storage = await open(flaky);
        await commit(storage, [[rootWrite]]);

        const conversation = await storage.conversation(
          ROOT_CONVERSATION_ID,
          context,
        );

        expect(failed, "the first read failed").toBe(true);
        expect(conversation).toEqual({ id: ROOT_CONVERSATION_ID });
      });

      test("a status that the service wrote is returned without a retry", async () => {
        const client = await sessions.withoutSession();
        let calls = 0;
        const counting: SessionStoreClient = {
          ...client,
          readCounters: (request, options) => {
            calls++;
            return client.readCounters(request, options);
          },
        };

        const outcome = open(counting);

        expect(await rejectionOf(outcome)).toMatchObject({
          code: Code.NotFound,
        });
        expect(calls).toBe(1);
      });

      test("a read whose context was aborted is not repeated", async () => {
        const { client } = await sessions.leased();
        let calls = 0;
        const honouringAbort: SessionStoreClient = {
          ...client,
          readRecord: (request, options) => {
            calls++;
            if (options?.signal?.aborted) {
              throw new ConnectError("canceled", Code.Canceled);
            }
            return client.readRecord(request, options);
          },
        };
        const storage = await open(honouringAbort);
        const aborted = withAbortSignal(AbortSignal.abort(), context);

        const outcome = storage.conversation(ROOT_CONVERSATION_ID, aborted);

        expect(await rejectionOf(outcome)).toMatchObject({
          code: Code.Canceled,
        });
        expect(calls).toBe(1);
      });
    });

    describe("a document read in pages", () => {
      const record = {
        kind: "test.counter",
        scope: { kind: "session" },
      } as const;

      test("a long chain of deltas is read over several calls", async () => {
        const { client } = await sessions.leased(200);
        let reads = 0;
        const counting: SessionStoreClient = {
          ...client,
          readDocument: (request, options) => {
            reads++;
            return client.readDocument(request, options);
          },
        };
        const storage = await open(counting);
        const id = 10 as DocumentId;
        await commit(storage, [
          [
            {
              type: "document.create",
              record: { id, ...record },
              content: {
                kind: "base",
                version: 1,
                value: { count: 0, log: [] },
              },
            },
          ],
        ]);
        for (let count = 1; count <= 40; count++) {
          await commit(storage, [
            [
              {
                type: "document.change",
                id,
                content: {
                  kind: "delta",
                  version: 1,
                  ops: [
                    ["s", ["count"], count],
                    ["p", ["log"], count - 1, 0, [`step ${count}`]],
                  ],
                },
              },
            ],
          ]);
        }

        const stored = await storage.document(id, "current", context);

        expect(reads, "the chain did not fit one reply").toBeGreaterThan(1);
        expect(stored?.deltasSinceBase).toBe(40);
        expect(stored?.value).toEqual({
          count: 40,
          log: Array.from({ length: 40 }, (_, index) => `step ${index + 1}`),
        });
      });

      test("a base that is written between two pages replaces what was read", async () => {
        const { client } = await sessions.leased(200);
        const id = 10 as DocumentId;
        let storage: SessionStorage | undefined;
        let reads = 0;
        const writingBetweenPages: SessionStoreClient = {
          ...client,
          readDocument: async (request, options) => {
            const reply = await client.readDocument(request, options);
            reads++;
            if (reads === 1 && storage !== undefined) {
              await commit(storage, [
                [
                  {
                    type: "document.change",
                    id,
                    content: {
                      kind: "base",
                      version: 2,
                      value: { fresh: true },
                    },
                  },
                ],
              ]);
            }
            return reply;
          },
        };
        storage = await open(writingBetweenPages);
        await commit(storage, [
          [
            {
              type: "document.create",
              record: { id, ...record },
              content: { kind: "base", version: 1, value: { text: "" } },
            },
          ],
        ]);
        for (let step = 0; step < 10; step++) {
          await commit(storage, [
            [
              {
                type: "document.change",
                id,
                content: {
                  kind: "delta",
                  version: 1,
                  ops: [["a", ["text"], "x".repeat(50)]],
                },
              },
            ],
          ]);
        }

        const stored = await storage.document(id, "current", context);

        expect(reads, "the read took more than one page").toBeGreaterThan(1);
        expect(stored).toMatchObject({
          version: 2,
          value: { fresh: true },
          deltasSinceBase: 0,
        });
      });
    });

    describe("what a record carries beside what the service indexes", () => {
      test("a task comes back with its trace carrier, links and timestamps", async () => {
        const { client } = await sessions.leased();
        const storage = await open(client);
        const task: TaskRecord<JsonValue, JsonValue, JsonValue> = {
          trace: { traceparent: "00-0af7651916cd43dd8448eb211c80319c-01" },
          links: [{ traceparent: "00-11111111111111111111111111111111-01" }],
          id: 10 as TaskId<JsonValue>,
          conversationId: ROOT_CONVERSATION_ID,
          kind: "test.task",
          version: 3,
          input: { call: "c-1" },
          background: true,
          abortRequested: true,
          abortReason: "restart",
          startedAt: 1_765_432_100_123,
          restarts: 2,
          state: {
            status: "sleeping",
            checkpoint: { step: 4 },
            until: 1_765_432_160_000,
          },
          memos: { seen: [1, 2] },
        };
        await commit(storage, [[rootWrite, { type: "task", value: task }]]);

        const stored = await storage.task(task.id, context);

        expect(stored).toEqual(task);
      });

      test("a submission comes back with its trace carrier and its notification", async () => {
        const { client } = await sessions.leased();
        const storage = await open(client);
        const submission: SubmissionRecord = {
          trace: { traceparent: "00-22222222222222222222222222222222-01" },
          id: 10 as SubmissionId,
          conversationId: ROOT_CONVERSATION_ID,
          requestId: "request-7",
          notify: { taskId: 11 as TaskId, key: "settled" },
          type: "input",
          status: "unanswered",
          reason: "aborted",
          detail: { by: "curator" },
        };
        await commit(storage, [
          [rootWrite, { type: "submission", value: submission }],
        ]);

        const stored = await storage.submissionByRequest(
          ROOT_CONVERSATION_ID,
          "request-7",
          context,
        );

        expect(stored).toEqual(submission);
      });

      test("a conversation comes back with its owner and its fork point", async () => {
        const { client } = await sessions.leased();
        const storage = await open(client);
        const fork = {
          id: 12 as ConversationId,
          parent: { conversationId: ROOT_CONVERSATION_ID, at: 10 as EntryId },
          owner: { conversationId: ROOT_CONVERSATION_ID, taskId: 11 as TaskId },
        };
        await commit(storage, [
          [rootWrite, noteWrite(10, "before the fork")],
          [{ type: "conversation", value: fork }],
        ]);

        const stored = await storage.conversation(fork.id, context);

        expect(stored).toEqual(fork);
      });
    });
  });
}
