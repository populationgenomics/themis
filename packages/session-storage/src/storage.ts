/**
 * Pi Durable's `Storage` on the rpcs of the session store (docs/design/session-store.md).
 *
 * One process writes a session at a time. The storage therefore reads the session's id and sequence
 * counters once, when it opens, allocates from them in memory, and writes them back with each
 * commit. The service applies a commit only if the caller's lease epoch and sequence number are
 * still the session's, so a second writer is refused instead of interleaved.
 *
 * The entry scans, the document reads and the resolution of copies follow Pi Durable's reference
 * storages (MIT, see ../THIRD_PARTY_NOTICES.md).
 */

import { create } from "@bufbuild/protobuf";
import { type CallOptions, Code, ConnectError } from "@connectrpc/connect";
import type { Context } from "@earendil-works/chord/context";
import type { JsonValue } from "@earendil-works/chord/json";
import {
  type CommitResult,
  type ConversationId,
  type ConversationQuery,
  type ConversationRecord,
  type Cursor,
  type DocumentAddress,
  type DocumentId,
  type DocumentPoint,
  type DocumentQuery,
  type DocumentRecord,
  type EntryId,
  type EntryQuery,
  type EntryRecord,
  type Id,
  type Page,
  type ScanOrder,
  type Seq,
  type Storage,
  StorageRequestError,
  type StorageWrite,
  type StoredDocument,
  type SubmissionId,
  type SubmissionQuery,
  type SubmissionRecord,
  type TaskId,
  type TaskQuery,
  type TaskRecord,
} from "@earendil-works/pi-durable";
import {
  type CallEnvironment,
  callUntilAnswered,
  DEFAULT_RETRY_POLICY,
  isAuthored,
  type RetryPolicy,
} from "./calls";
import type { SessionStoreClient } from "./client";
import {
  CommitState,
  claimOf,
  type DocumentAction,
  prepareDocumentActions,
  touchedState,
} from "./commit-state";
import { baseValue, replayOwned } from "./documents";
import { MalformedReply, WriterReplaced } from "./errors";
import {
  CommitRequestSchema,
  type DocumentRevision,
  RecordKind,
  type RecordPage,
  type RowChange,
} from "./gen/themis/rpc/session_store_pb";
import {
  addressMessage,
  detachWrite,
  encodeJson,
  isAliveAt,
  isCurrentOnly,
  orderMessage,
  parseJson,
  scopeMessage,
} from "./records";
import { encodedSize, rowChanges } from "./row-changes";
import { cursorId, nextCursor, type ScanStart, scanStart } from "./scan";

type StoredTask = TaskRecord<JsonValue, JsonValue, JsonValue>;
type StoredEntry = { readonly entry: EntryRecord; readonly commitSeq: Seq };

/** The service's bound on the `limit` of a scan request. */
const SCAN_REQUEST_LIMIT = 1000;

export type SessionStorageOptions = {
  /**
   * The most bytes of row changes that one `Commit` rpc carries. A group of the library's commits
   * above it is sent as several rpcs. A single commit above it is sent alone, so the message limit
   * on the path to the service has to fit the largest single commit, and this budget has to stay
   * below that limit.
   */
  readonly commitByteBudget: number;
  /** How a call without an answer from the service is retried. Default: `DEFAULT_RETRY_POLICY`. */
  readonly retry?: RetryPolicy;
  /** Waits between attempts. Default: a timer. */
  readonly sleep?: (ms: number) => Promise<void>;
  /** The jitter of a wait, in [0, 1). Default: `Math.random`. */
  readonly random?: () => number;
};

type RawDocument = {
  readonly record: string;
  readonly base: DocumentRevision | undefined;
  readonly deltas: readonly DocumentRevision[];
};

/** The accepted commits of one `commit()` call that no rpc has carried yet. */
class UnsentCommits {
  changes: RowChange[] = [];
  bytes = 0;
  commits = 0;
  lastSeq = 0;
  highestId = 0;

  add(changes: readonly RowChange[], bytes: number, seq: number): void {
    this.changes.push(...changes);
    this.bytes += bytes;
    this.commits++;
    this.lastSeq = seq;
  }

  clear(): void {
    this.changes = [];
    this.bytes = 0;
    this.commits = 0;
  }
}

function materialize(
  raw: RawDocument,
  id: number,
  at: DocumentPoint,
): StoredDocument | undefined {
  const record = parseJson<DocumentRecord>(raw.record);
  if (at !== "current" && isCurrentOnly(record)) {
    throw new StorageRequestError(
      `Document ${id} does not retain historical content`,
    );
  }
  if (!isAliveAt(record, at)) return undefined;
  if (raw.base === undefined) {
    throw new Error(`Document ${id} is missing a required base`);
  }
  const value = replayOwned(
    id,
    baseValue(id, raw.base),
    raw.base.version,
    raw.deltas,
  );
  return {
    record,
    version: raw.base.version,
    value,
    deltasSinceBase: raw.deltas.length,
  };
}

function page<T extends { readonly id: Id<string> }>(
  values: readonly T[],
  limit: number,
  order: ScanOrder,
): Page<T, Cursor> {
  const items = values.slice(0, limit);
  const last = items.at(-1);
  if (values.length <= limit || last === undefined) return { items };
  return { items, next: nextCursor(last.id, order) };
}

function checkLimit(limit: number): void {
  if (!Number.isSafeInteger(limit) || limit < 1) {
    throw new RangeError(`A scan limit must be a positive integer: ${limit}`);
  }
}

const optionalId = (id: number | undefined): bigint | undefined =>
  id === undefined ? undefined : BigInt(id);

const atSeq = (at: DocumentPoint): bigint | undefined =>
  at === "current" ? undefined : BigInt(at);

export class SessionStorage implements Storage {
  readonly #client: SessionStoreClient;
  readonly #environment: CallEnvironment;
  readonly #commitByteBudget: number;
  #nextId: number;
  #nextSeq: number;
  #closed = false;
  #committing = false;
  /** The error of the `Commit` rpc that failed. No later commit is sent. */
  #commitFailure: { readonly error: unknown } | undefined;
  /** Conversation records by id, as JSON text. A conversation never changes once it is stored. */
  readonly #conversations = new Map<number, string>();

  private constructor(
    client: SessionStoreClient,
    environment: CallEnvironment,
    commitByteBudget: number,
    nextId: number,
    nextSeq: number,
  ) {
    this.#client = client;
    this.#environment = environment;
    this.#commitByteBudget = commitByteBudget;
    this.#nextId = nextId;
    this.#nextSeq = nextSeq;
  }

  /**
   * Open the storage of the session that `client`'s calls are scoped to. The caller is the one
   * writer of that session: it holds the writer lease, and its calls carry the lease's epoch.
   */
  static async open(
    client: SessionStoreClient,
    options: SessionStorageOptions,
  ): Promise<SessionStorage> {
    if (
      !Number.isSafeInteger(options.commitByteBudget) ||
      options.commitByteBudget < 1
    ) {
      throw new RangeError(
        `commitByteBudget must be a positive integer: ${options.commitByteBudget}`,
      );
    }
    const environment: CallEnvironment = {
      retry: options.retry ?? DEFAULT_RETRY_POLICY,
      sleep:
        options.sleep ??
        ((ms) => new Promise((resolve) => setTimeout(resolve, ms))),
      random: options.random ?? Math.random,
    };
    const counters = await callUntilAnswered(
      "ReadCounters",
      (call) => client.readCounters({}, call),
      environment,
    );
    return new SessionStorage(
      client,
      environment,
      options.commitByteBudget,
      Number(counters.nextId),
      Number(counters.nextSeq),
    );
  }

  /**
   * Store `batches` in order, each with a sequence number of its own, in as few `Commit` rpcs as
   * the byte budget allows. Each batch is checked against the stored state with the batches before
   * it applied, and the first one that the library's rules refuse ends the call. A batch with a
   * document copy reads the copy's source from the service, so the batches before it are sent
   * first.
   *
   * Rejects when a `Commit` rpc fails: with `WriterReplaced` when another writer has the session,
   * and with `SessionStoreUnreachable` when the outcome of the last rpc is unknown. The batches of
   * the rpcs before it are stored and receive their receipts. The storage then sends no further
   * commit.
   */
  async commit(
    batches: readonly (readonly StorageWrite[])[],
    receive: (index: number, seq: Seq) => void,
    _context: Context,
  ): Promise<CommitResult> {
    this.#assertOpen();
    if (this.#commitFailure !== undefined) throw this.#commitFailure.error;
    if (this.#committing) {
      throw new Error(
        "Storage.commit() was called while a commit is in flight",
      );
    }
    const detached = batches.map((writes) => writes.map(detachWrite));
    this.#committing = true;
    const seqs: number[] = [];
    let stored = 0;
    let refused: { readonly error: unknown } | undefined;
    try {
      const touched = touchedState(detached);
      const reply = await this.#call("ReadCommitState", (call) =>
        this.#client.readCommitState(
          {
            ids: touched.ids.map((id) => BigInt(id)),
            documentIds: touched.documentIds.map((id) => BigInt(id)),
            addresses: touched.addresses.map(addressMessage),
          },
          call,
        ),
      );
      const state = new CommitState(reply, touched.addresses);
      const unsent = new UnsentCommits();
      let seq = this.#nextSeq;
      for (const writes of detached) {
        let actions: Map<number, DocumentAction>;
        try {
          actions = prepareDocumentActions(writes);
          state.check(writes, actions);
        } catch (error) {
          refused = { error };
          break;
        }
        if ([...actions.values()].some((action) => action.copy !== undefined)) {
          stored += await this.#send(unsent);
          const rejection = await this.#resolveCopies(actions);
          if (rejection !== undefined) {
            refused = { error: rejection };
            break;
          }
        }
        state.apply(writes, actions, seq);
        const changes = rowChanges(writes, actions, seq, state);
        const bytes = encodedSize(changes);
        if (
          unsent.commits > 0 &&
          unsent.bytes + bytes > this.#commitByteBudget
        ) {
          stored += await this.#send(unsent);
        }
        unsent.add(changes, bytes, seq);
        for (const write of writes) {
          unsent.highestId = Math.max(
            unsent.highestId,
            claimOf(write)?.id ?? 0,
          );
        }
        seqs.push(seq);
        seq++;
      }
      stored += await this.#send(unsent);
    } finally {
      this.#committing = false;
      for (let index = 0; index < stored; index++) {
        receive(index, seqs[index] as Seq);
      }
    }
    return refused === undefined
      ? { kind: "stored", stored }
      : { kind: "refused", stored, refused: refused.error };
  }

  /** Sends the unsent commits as one rpc and returns how many it stored. */
  async #send(unsent: UnsentCommits): Promise<number> {
    if (unsent.commits === 0) return 0;
    const nextSeq = unsent.lastSeq + 1;
    const nextId = Math.max(this.#nextId, unsent.highestId + 1);
    const request = create(CommitRequestSchema, {
      expectedNextSeq: BigInt(this.#nextSeq),
      nextSeq: BigInt(nextSeq),
      nextId: BigInt(nextId),
      changes: unsent.changes,
      commitToken: crypto.randomUUID(),
    });
    try {
      // A retry sends the same request, which the service recognises by its token if it stored the first one.
      await this.#call("Commit", (call) => this.#client.commit(request, call));
    } catch (error) {
      const replaced =
        error instanceof ConnectError &&
        isAuthored(error) &&
        error.code === Code.FailedPrecondition;
      this.#commitFailure = {
        error: replaced ? new WriterReplaced(error) : error,
      };
      throw this.#commitFailure.error;
    }
    this.#nextSeq = nextSeq;
    this.#nextId = Math.max(this.#nextId, nextId);
    const commits = unsent.commits;
    unsent.clear();
    return commits;
  }

  /**
   * Gives each copy its content: the source document as of the copy's point. Returns the refusal
   * when the library's rules reject a copy. A fault of the read rejects instead.
   */
  async #resolveCopies(
    actions: Map<number, DocumentAction>,
  ): Promise<Error | undefined> {
    for (const [id, action] of actions) {
      const { copy, create: copied } = action;
      if (copy === undefined || copied === undefined) continue;
      const raw = await this.#readDocument(copy.id, copy.at, undefined);
      try {
        const source =
          raw === undefined ? undefined : materialize(raw, copy.id, copy.at);
        if (source === undefined) {
          throw new Error(`Fork source document ${copy.id} cannot be read`);
        }
        if (
          source.record.scope.kind !== "conversation" ||
          copied.scope.kind !== "conversation" ||
          source.record.kind !== copied.kind ||
          source.record.key !== copied.key ||
          source.record.history !== copied.history ||
          source.record.fork !== copied.fork
        ) {
          throw new Error(
            `Fork source document ${copy.id} does not match the copied record`,
          );
        }
        action.content = {
          kind: "base",
          version: source.version,
          json: encodeJson(source.value),
        };
      } catch (error) {
        return new Error(`Document copy ${id} was rejected`, { cause: error });
      }
    }
    return undefined;
  }

  async mintId<I extends Id<string>>(): Promise<I> {
    this.#assertOpen();
    if (!Number.isSafeInteger(this.#nextId)) {
      throw new Error("ID space is exhausted");
    }
    return this.#nextId++ as I;
  }

  async conversation(
    id: ConversationId,
    context: Context,
  ): Promise<ConversationRecord | undefined> {
    this.#assertOpen();
    return this.#readConversation(id, context.abortSignal);
  }

  async scanConversations(
    query: ConversationQuery,
    limit: number,
    cursor: Cursor | undefined,
    context: Context,
  ): Promise<Page<ConversationRecord, Cursor>> {
    this.#assertOpen();
    const start = scanStart(query.order, cursor, "ascending");
    return this.#scanRecords(
      "ScanConversations",
      (afterId, pageLimit, call) =>
        this.#client.scanConversations(
          {
            ownerConversationId: optionalId(query.ownerConversationId),
            ownerTaskId: optionalId(query.ownerTaskId),
            order: orderMessage(start.order),
            afterId,
            limit: pageLimit,
          },
          call,
        ),
      start,
      limit,
      context,
    );
  }

  entry(id: EntryId, context: Context): Promise<StoredEntry | undefined>;
  entry(
    conversationId: ConversationId,
    id: EntryId,
    context: Context,
  ): Promise<StoredEntry | undefined>;
  async entry(
    idOrConversationId: EntryId | ConversationId,
    idOrContext: EntryId | Context,
    context?: Context,
  ): Promise<StoredEntry | undefined> {
    this.#assertOpen();
    if (context === undefined) {
      return this.#readEntry(
        idOrConversationId,
        (idOrContext as Context).abortSignal,
      );
    }
    if (typeof idOrContext !== "number") {
      throw new StorageRequestError("Storage.entry() requires an entry ID");
    }
    const signal = context.abortSignal;
    let conversation = await this.#knownConversation(
      idOrConversationId,
      signal,
    );
    const found = await this.#readEntry(idOrContext, signal);
    if (found === undefined) return undefined;
    let upperEntryId = Number.POSITIVE_INFINITY;
    while (conversation.id !== found.entry.conversationId) {
      if (conversation.parent === undefined) return undefined;
      upperEntryId = Math.min(upperEntryId, conversation.parent.at);
      conversation = await this.#ancestor(conversation, signal);
    }
    return found.entry.id > upperEntryId ? undefined : found;
  }

  async findLatestHeadMarker(
    conversationId: ConversationId,
    atOrBeforeEntryId: EntryId | undefined,
    context: Context,
  ): Promise<(EntryRecord & { readonly head: EntryId }) | undefined> {
    this.#assertOpen();
    const signal = context.abortSignal;
    let conversation = await this.#knownConversation(conversationId, signal);
    let upper: number | undefined = atOrBeforeEntryId;
    while (true) {
      const [marker] = await this.#readEntries(
        {
          conversationId: conversation.id,
          maxId: upper,
          headMarkersOnly: true,
          order: "descending",
        },
        1,
        signal,
      );
      if (marker !== undefined) {
        return marker.entry as EntryRecord & { readonly head: EntryId };
      }
      if (conversation.parent === undefined) return undefined;
      upper =
        upper === undefined
          ? conversation.parent.at
          : Math.min(upper, conversation.parent.at);
      conversation = await this.#ancestor(conversation, signal);
    }
  }

  /**
   * A fork sees the entries of its ancestors up to each fork point. The service scans one
   * conversation at a time, so the scan walks the chain of ancestors with a call for each.
   */
  async scanEntries(
    query: EntryQuery,
    limit: number,
    cursor: Cursor | undefined,
    context: Context,
  ): Promise<Page<EntryRecord, Cursor>> {
    this.#assertOpen();
    checkLimit(limit);
    const { order, after } = scanStart(query.order, cursor, "descending");
    const signal = context.abortSignal;
    let conversation = await this.#knownConversation(
      query.conversationId,
      signal,
    );
    let lower: number | undefined = query.minEntryId;
    let upper: number | undefined = query.maxEntryId;
    if (after !== undefined && order === "descending") {
      upper = Math.min(upper ?? after - 1, after - 1);
    }
    if (after !== undefined && order === "ascending") {
      lower = Math.max(lower ?? after + 1, after + 1);
    }

    // The chain's segments, from the scanned conversation back to the oldest ancestor in range.
    const segments: { conversationId: number; upper: number | undefined }[] =
      [];
    while (true) {
      segments.push({ conversationId: conversation.id, upper });
      if (conversation.parent === undefined) break;
      upper =
        upper === undefined
          ? conversation.parent.at
          : Math.min(upper, conversation.parent.at);
      if (lower !== undefined && upper < lower) break;
      conversation = await this.#ancestor(conversation, signal);
    }
    if (order === "ascending") segments.reverse();

    const values: EntryRecord[] = [];
    for (const segment of segments) {
      const found = await this.#readEntries(
        {
          conversationId: segment.conversationId,
          minId: lower,
          maxId: segment.upper,
          headMarkersOnly: false,
          order,
        },
        limit + 1 - values.length,
        signal,
      );
      for (const { entry } of found) values.push(entry);
      if (values.length > limit) break;
    }
    return page(values, limit, order);
  }

  async task(id: TaskId, context: Context): Promise<StoredTask | undefined> {
    this.#assertOpen();
    return this.#readRecord<StoredTask>(
      RecordKind.TASK,
      id,
      context.abortSignal,
    );
  }

  async scanTasks(
    query: TaskQuery,
    limit: number,
    cursor: Cursor | undefined,
    context: Context,
  ): Promise<Page<StoredTask, Cursor>> {
    this.#assertOpen();
    const start = scanStart(query.order, cursor, "ascending");
    return this.#scanRecords(
      "ScanTasks",
      (afterId, pageLimit, call) =>
        this.#client.scanTasks(
          {
            conversationId: optionalId(query.conversationId),
            kind: query.kind,
            status: query.status,
            abortRequested: query.abortRequested,
            background: query.background,
            order: orderMessage(start.order),
            afterId,
            limit: pageLimit,
          },
          call,
        ),
      start,
      limit,
      context,
    );
  }

  async submission(
    id: SubmissionId,
    context: Context,
  ): Promise<SubmissionRecord | undefined> {
    this.#assertOpen();
    return this.#readRecord<SubmissionRecord>(
      RecordKind.SUBMISSION,
      id,
      context.abortSignal,
    );
  }

  async scanSubmissions(
    query: SubmissionQuery,
    limit: number,
    cursor: Cursor | undefined,
    context: Context,
  ): Promise<Page<SubmissionRecord, Cursor>> {
    this.#assertOpen();
    const start = scanStart(query.order, cursor, "ascending");
    return this.#scanRecords(
      "ScanSubmissions",
      (afterId, pageLimit, call) =>
        this.#client.scanSubmissions(
          {
            conversationId: optionalId(query.conversationId),
            status: query.status,
            order: orderMessage(start.order),
            afterId,
            limit: pageLimit,
          },
          call,
        ),
      start,
      limit,
      context,
    );
  }

  async submissionByRequest(
    conversationId: ConversationId,
    requestId: string,
    context: Context,
  ): Promise<SubmissionRecord | undefined> {
    this.#assertOpen();
    const reply = await this.#call(
      "ScanSubmissions",
      (call) =>
        this.#client.scanSubmissions(
          {
            conversationId: BigInt(conversationId),
            requestId,
            order: orderMessage("descending"),
            limit: 1,
          },
          call,
        ),
      context.abortSignal,
    );
    const [record] = reply.records;
    return record === undefined
      ? undefined
      : parseJson<SubmissionRecord>(record);
  }

  async findDocument(
    address: DocumentAddress,
    at: DocumentPoint,
    context: Context,
  ): Promise<DocumentRecord | undefined> {
    this.#assertOpen();
    const reply = await this.#call(
      "FindDocument",
      (call) =>
        this.#client.findDocument(
          { address: addressMessage(address), atSeq: atSeq(at) },
          call,
        ),
      context.abortSignal,
    );
    return reply.record === undefined
      ? undefined
      : parseJson<DocumentRecord>(reply.record);
  }

  async document(
    id: DocumentId,
    at: DocumentPoint,
    context: Context,
  ): Promise<StoredDocument | undefined> {
    this.#assertOpen();
    const raw = await this.#readDocument(id, at, context.abortSignal);
    return raw === undefined ? undefined : materialize(raw, id, at);
  }

  async scanDocuments(
    query: DocumentQuery,
    limit: number,
    cursor: Cursor | undefined,
    context: Context,
  ): Promise<Page<DocumentRecord, Cursor>> {
    this.#assertOpen();
    const start: ScanStart = { order: "ascending", after: cursorId(cursor) };
    return this.#scanRecords(
      "ScanDocuments",
      (afterId, pageLimit, call) =>
        this.#client.scanDocuments(
          {
            scope: scopeMessage(query.scope),
            kind: query.kind,
            atSeq: atSeq(query.at),
            afterId,
            limit: pageLimit,
          },
          call,
        ),
      start,
      limit,
      context,
    );
  }

  async close(_context: Context): Promise<void> {
    this.#closed = true;
  }

  #assertOpen(): void {
    if (this.#closed) throw new Error("SessionStorage is closed");
  }

  #call<T>(
    rpc: string,
    attempt: (call: CallOptions) => Promise<T>,
    signal?: AbortSignal,
  ): Promise<T> {
    return callUntilAnswered(rpc, attempt, this.#environment, signal);
  }

  async #readRecord<T>(
    kind: RecordKind,
    id: number,
    signal: AbortSignal | undefined,
  ): Promise<T | undefined> {
    const reply = await this.#call(
      "ReadRecord",
      (call) => this.#client.readRecord({ kind, id: BigInt(id) }, call),
      signal,
    );
    return reply.record === undefined ? undefined : parseJson<T>(reply.record);
  }

  async #readConversation(
    id: number,
    signal: AbortSignal | undefined,
  ): Promise<ConversationRecord | undefined> {
    let record = this.#conversations.get(id);
    if (record === undefined) {
      const reply = await this.#call(
        "ReadRecord",
        (call) =>
          this.#client.readRecord(
            { kind: RecordKind.CONVERSATION, id: BigInt(id) },
            call,
          ),
        signal,
      );
      if (reply.record === undefined) return undefined;
      record = reply.record;
      this.#conversations.set(id, record);
    }
    return parseJson<ConversationRecord>(record);
  }

  async #knownConversation(
    id: number,
    signal: AbortSignal | undefined,
  ): Promise<ConversationRecord> {
    const conversation = await this.#readConversation(id, signal);
    if (conversation === undefined) {
      throw new StorageRequestError(`Unknown conversation: ${id}`);
    }
    return conversation;
  }

  async #ancestor(
    fork: ConversationRecord,
    signal: AbortSignal | undefined,
  ): Promise<ConversationRecord> {
    const parentId = fork.parent?.conversationId;
    const parent =
      parentId === undefined
        ? undefined
        : await this.#readConversation(parentId, signal);
    if (parent === undefined) {
      throw new Error(
        `Conversation ${fork.id} is forked from a conversation that is not stored`,
      );
    }
    return parent;
  }

  async #readEntry(
    id: number,
    signal: AbortSignal | undefined,
  ): Promise<StoredEntry | undefined> {
    const [found] = await this.#readEntries(
      { minId: id, maxId: id, headMarkersOnly: false, order: "ascending" },
      1,
      signal,
    );
    return found;
  }

  /** Up to `count` entries of one conversation's own rows, across as many pages as the service cuts. */
  async #readEntries(
    filter: {
      readonly conversationId?: number;
      readonly minId?: number;
      readonly maxId?: number;
      readonly headMarkersOnly: boolean;
      readonly order: ScanOrder;
    },
    count: number,
    signal: AbortSignal | undefined,
  ): Promise<StoredEntry[]> {
    let { minId, maxId } = filter;
    const found: StoredEntry[] = [];
    while (found.length < count) {
      if (maxId !== undefined && (maxId < 0 || (minId ?? 0) > maxId)) break;
      const request = {
        conversationId: optionalId(filter.conversationId),
        minId: optionalId(minId),
        maxId: optionalId(maxId),
        headMarkersOnly: filter.headMarkersOnly,
        order: orderMessage(filter.order),
        limit: Math.min(count - found.length, SCAN_REQUEST_LIMIT),
      };
      const reply = await this.#call(
        "ScanEntries",
        (call) => this.#client.scanEntries(request, call),
        signal,
      );
      for (const row of reply.entries) {
        found.push({
          entry: parseJson<EntryRecord>(row.record),
          commitSeq: Number(row.commitSeq) as Seq,
        });
      }
      if (!reply.more) break;
      const last = found.at(-1);
      if (reply.entries.length === 0 || last === undefined) {
        throw new MalformedReply(
          "ScanEntries announced more entries and returned none",
        );
      }
      if (filter.order === "ascending") minId = last.entry.id + 1;
      else maxId = last.entry.id - 1;
    }
    return found;
  }

  /** One page of the library's scan, across as many pages as the service cuts. */
  async #scanRecords<T extends { readonly id: Id<string> }>(
    rpc: string,
    fetch: (
      afterId: bigint | undefined,
      limit: number,
      call: CallOptions,
    ) => Promise<RecordPage>,
    start: ScanStart,
    limit: number,
    context: Context,
  ): Promise<Page<T, Cursor>> {
    checkLimit(limit);
    const items: T[] = [];
    let after = start.after;
    while (true) {
      const afterId = optionalId(after);
      const pageLimit = Math.min(limit - items.length, SCAN_REQUEST_LIMIT);
      const reply = await this.#call(
        rpc,
        (call) => fetch(afterId, pageLimit, call),
        context.abortSignal,
      );
      for (const record of reply.records) items.push(parseJson<T>(record));
      if (!reply.more) return { items };
      const last = items.at(-1);
      if (reply.records.length === 0 || last === undefined) {
        throw new MalformedReply(
          `${rpc} announced more records and returned none`,
        );
      }
      if (items.length >= limit) {
        return { items, next: nextCursor(last.id, start.order) };
      }
      after = last.id;
    }
  }

  /**
   * A document's record with the base and the deltas that give its content at a point, or
   * `undefined` when the session has no document with the id. The service bounds a reply, so a
   * long chain of deltas arrives over several calls, each continuing behind the last revision of
   * the one before.
   */
  async #readDocument(
    id: number,
    at: DocumentPoint,
    signal: AbortSignal | undefined,
  ): Promise<RawDocument | undefined> {
    let base: DocumentRevision | undefined;
    let deltas: DocumentRevision[] = [];
    let heldSeq: bigint | undefined;
    while (true) {
      const request = { id: BigInt(id), atSeq: atSeq(at), heldSeq };
      const reply = await this.#call(
        "ReadDocument",
        (call) => this.#client.readDocument(request, call),
        signal,
      );
      const state = reply.document;
      if (state === undefined) return undefined;
      if (state.base !== undefined) {
        // A base newer than what is held replaces it.
        base = state.base;
        deltas = [];
      }
      deltas.push(...state.deltas);
      if (!state.more) return { record: state.record, base, deltas };
      const last = state.deltas.at(-1) ?? state.base;
      if (last === undefined) {
        throw new MalformedReply(
          `ReadDocument announced more revisions of document ${id} and returned none`,
        );
      }
      heldSeq = last.seq;
    }
  }
}
