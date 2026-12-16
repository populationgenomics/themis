/**
 * An in-memory session store for one Analysis: the storage rpcs and `ReadTranscript` as
 * `schema/proto/themis/rpc/session_store.proto` states them.
 *
 * It follows the service's contract and nothing of the storage package. It keeps the typed fields
 * of each row and never parses a record's JSON text, so a filter here reads what the writer put
 * beside the text, as a query on the tables does. A request passes the proto's validation rules
 * first, and a request and its reply cross the binary encoding.
 *
 * What it leaves out: the lease rpcs, the wake decision, the bound on a reply's inbound messages,
 * and the passing of time. A lease is granted, released and expired by three methods in place of
 * the lease rpcs and of a clock, which need a holder and the session's work. A worker's recorded
 * outcome and the limit of starts are set by methods too. A wake-up is counted and goes nowhere.
 */

import {
  create,
  type DescMessage,
  fromBinary,
  type MessageInitShape,
  type MessageShape,
  toBinary,
} from "@bufbuild/protobuf";
import { type Timestamp, timestampFromDate } from "@bufbuild/protobuf/wkt";
import { createValidator } from "@bufbuild/protovalidate";
import { type Client, Code, ConnectError } from "@connectrpc/connect";
import { AUTHORED_STATUS_METADATA } from "../calls";
import type { SessionStoreClient } from "../client";
import {
  type AckInboundRequest,
  AckInboundRequestSchema,
  AckInboundResponseSchema,
  type AppendInboundRequest,
  AppendInboundRequestSchema,
  AppendInboundResponseSchema,
  type CommitRequest,
  CommitRequestSchema,
  CommitResponseSchema,
  type DocumentAddress,
  type DocumentRevision,
  DocumentRevision_Kind,
  DocumentRevisionSchema,
  type DocumentState,
  DocumentStateSchema,
  type Entry,
  EntrySchema,
  type FindDocumentRequest,
  FindDocumentRequestSchema,
  FindDocumentResponseSchema,
  FindInboundRequestSchema,
  FindInboundResponseSchema,
  type InboundMessage,
  InboundMessageSchema,
  LeaseState,
  type ReadCommitStateRequest,
  ReadCommitStateRequestSchema,
  ReadCommitStateResponseSchema,
  ReadCountersRequestSchema,
  ReadCountersResponseSchema,
  type ReadDocumentRequest,
  ReadDocumentRequestSchema,
  ReadDocumentResponseSchema,
  ReadInboundRequestSchema,
  ReadInboundResponseSchema,
  type ReadRecordRequest,
  ReadRecordRequestSchema,
  ReadRecordResponseSchema,
  type ReadTranscriptRequest,
  ReadTranscriptRequestSchema,
  ReadTranscriptResponseSchema,
  RecordKind,
  RecordPageSchema,
  type RowChange,
  type ScanConversationsRequest,
  ScanConversationsRequestSchema,
  type ScanDocumentsRequest,
  ScanDocumentsRequestSchema,
  type ScanEntriesRequest,
  ScanEntriesRequestSchema,
  ScanEntriesResponseSchema,
  ScanOrder,
  type ScanSubmissionsRequest,
  ScanSubmissionsRequestSchema,
  type ScanTasksRequest,
  ScanTasksRequestSchema,
  type SessionStore,
  type WorkerOutcome_Kind,
} from "../gen/themis/rpc/session_store_pb";

type Rpc<I extends DescMessage, O extends DescMessage> = (
  request: MessageInitShape<I>,
) => Promise<MessageShape<O>>;

/** The client of a fake: the storage port, the inbound messages, and the web tier's read. */
export type FakeSessionStoreClient = SessionStoreClient &
  Pick<
    Client<typeof SessionStore>,
    | "readTranscript"
    | "appendInbound"
    | "findInbound"
    | "readInbound"
    | "ackInbound"
  >;

/** What a caller's claim says beside its session. */
export type FakeClaim = {
  /** The epoch of the writer lease, which the worker puts into the claim of a writer-side call. */
  readonly leaseEpoch?: bigint;
};

type ConversationRow = {
  readonly ownerConversationId: bigint | undefined;
  readonly ownerTaskId: bigint | undefined;
  readonly record: string;
};
type EntryRow = {
  readonly conversationId: bigint;
  readonly head: bigint | undefined;
  readonly commitSeq: bigint;
  readonly record: string;
};
type TaskRow = {
  readonly conversationId: bigint;
  readonly kind: string;
  readonly status: string;
  readonly abortRequested: boolean;
  readonly background: boolean;
  readonly record: string;
};
type SubmissionRow = {
  readonly conversationId: bigint;
  readonly requestId: string | undefined;
  readonly status: string;
  readonly record: string;
};
type DocumentRow = {
  readonly address: string;
  readonly scope: string;
  readonly kind: string;
  readonly createdSeq: bigint;
  readonly retiredSeq: bigint | undefined;
  readonly record: string;
};

type SessionRow = {
  nextId: bigint;
  nextSeq: bigint;
  epoch: bigint;
  /** The state of the lease of `epoch`. NOT_GRANTED exactly while `epoch` is 0. */
  lease: LeaseState;
  storageFormat: number;
  /** The token of the last commit that was applied. */
  lastCommitToken: string | undefined;
};

/** A stored inbound message. `failed` holds the reason once the message was acknowledged as failed. */
type InboundRow = {
  readonly message: InboundMessage;
  readonly appendedAt: Timestamp;
  state: "unread" | "delivered" | { readonly failed: string };
};

class Tables {
  recordIds = new Map<bigint, RecordKind>();
  conversations = new Map<bigint, ConversationRow>();
  entries = new Map<bigint, EntryRow>();
  tasks = new Map<bigint, TaskRow>();
  submissions = new Map<bigint, SubmissionRow>();
  documents = new Map<bigint, DocumentRow>();
  /** Each document's revisions in the order of their sequence numbers. An array is replaced, never changed. */
  revisions = new Map<bigint, readonly DocumentRevision[]>();

  copy(): Tables {
    const copy = new Tables();
    copy.recordIds = new Map(this.recordIds);
    copy.conversations = new Map(this.conversations);
    copy.entries = new Map(this.entries);
    copy.tasks = new Map(this.tasks);
    copy.submissions = new Map(this.submissions);
    copy.documents = new Map(this.documents);
    copy.revisions = new Map(this.revisions);
    return copy;
  }
}

function authored(code: Code, message: string): ConnectError {
  return new ConnectError(message, code, { [AUTHORED_STATUS_METADATA]: "1" });
}

const scopeKey = (scope: DocumentAddress["scope"]): string => {
  const owner = scope?.scope;
  switch (owner?.case) {
    case "session":
      return "session";
    case "conversationId":
      return `conversation ${owner.value}`;
    case "taskId":
      return `task ${owner.value}`;
    default:
      throw authored(Code.InvalidArgument, "a document scope is required");
  }
};

const addressKey = (address: DocumentAddress): string =>
  JSON.stringify([address.kind, scopeKey(address.scope), address.key ?? null]);

const byteLength = (text: string): number =>
  new TextEncoder().encode(text).byteLength;

function hasNul(value: unknown): boolean {
  if (typeof value === "string") return value.includes("\0");
  if (Array.isArray(value)) return value.some(hasNul);
  if (value !== null && typeof value === "object") {
    return Object.values(value).some(hasNul);
  }
  return false;
}

function inOrder<Row>(
  rows: ReadonlyMap<bigint, Row>,
  order: ScanOrder,
): [bigint, Row][] {
  const sorted = [...rows].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  return order === ScanOrder.DESCENDING ? sorted.reverse() : sorted;
}

const behind = (
  id: bigint,
  afterId: bigint | undefined,
  order: ScanOrder,
): boolean =>
  afterId === undefined ||
  (order === ScanOrder.DESCENDING ? id < afterId : id > afterId);

/** The bound on one reply. The first item always fits, so a reply with matches is never empty. */
class ReplyRoom {
  #used = 0;
  readonly #budget: number;

  constructor(budget: number) {
    this.#budget = budget;
  }

  take(bytes: number): boolean {
    if (this.#used > 0 && this.#used + bytes > this.#budget) return false;
    this.#used += Math.max(bytes, 1);
    return true;
  }
}

/** The leading items that the limit and the reply's room admit, and whether a match is left behind them. */
function cut<T>(
  matches: readonly T[],
  limit: number,
  room: ReplyRoom,
  size: (item: T) => number,
): { taken: T[]; more: boolean } {
  const taken: T[] = [];
  for (const item of matches) {
    if (taken.length >= limit || !room.take(size(item))) break;
    taken.push(item);
  }
  return { taken, more: taken.length < matches.length };
}

const revisionSize = (revision: DocumentRevision): number =>
  toBinary(DocumentRevisionSchema, revision).byteLength;

export class FakeSessionStore {
  readonly #replyByteBudget: number;
  readonly #validator = createValidator();
  readonly #now: () => Date;
  #session: SessionRow | undefined;
  #tables = new Tables();
  /** By request id, in the order of the appends. */
  readonly #inbound = new Map<string, InboundRow>();
  #outcome: { kind: WorkerOutcome_Kind; detail: string } | undefined;
  #startLimitReached = false;
  #wakeUps = 0;
  #wakeUpsFail = false;

  /**
   * `replyByteBudget` is the size at which the store cuts a reply short and says that more is left.
   * A transcript's unread messages have a bound of that size to themselves.
   * `now` is the clock that stamps an inbound message.
   */
  constructor(options: {
    readonly replyByteBudget: number;
    readonly now?: () => Date;
  }) {
    this.#replyByteBudget = options.replyByteBudget;
    this.#now = options.now ?? (() => new Date());
  }

  /** Creates the session's row, as the first `AppendInbound` for an Analysis does. */
  createSession(): void {
    if (this.#session !== undefined) throw new Error("The session has a row");
    this.#session = {
      nextId: 2n,
      nextSeq: 1n,
      epoch: 0n,
      lease: LeaseState.NOT_GRANTED,
      storageFormat: 0,
      lastCommitToken: undefined,
    };
  }

  /** How many wake-ups the store has enqueued. */
  get wakeUps(): number {
    return this.#wakeUps;
  }

  /** From now on an `AppendInbound` stores its message and then fails to enqueue the wake-up, or enqueues again. */
  failWakeUps(fail: boolean): void {
    this.#wakeUpsFail = fail;
  }

  /** What `RecordStartFailure` and a release with a failed push record. A grant of the lease clears it. */
  recordOutcome(kind: WorkerOutcome_Kind, detail: string): void {
    this.#requireSession("RecordStartFailure");
    this.#outcome = { kind, detail };
  }

  /** Whether the session counts as having reached the limit of starts without progress. A new inbound message resets it. */
  setStartLimitReached(reached: boolean): void {
    this.#startLimitReached = reached;
  }

  /**
   * What a granted `TakeLease` does to the session's row: the epoch rises by one, the recorded
   * timer is cleared, and the row keeps the highest storage format that a lease was granted to.
   * Returns the new epoch.
   */
  grantLease(storageFormat: number): bigint {
    const session = this.#requireSession("TakeLease");
    if (storageFormat < session.storageFormat) {
      throw authored(
        Code.FailedPrecondition,
        `the session was granted to storage format ${session.storageFormat}`,
      );
    }
    session.epoch += 1n;
    session.lease = LeaseState.LIVE;
    session.storageFormat = storageFormat;
    this.#outcome = undefined;
    return session.epoch;
  }

  /**
   * What `ReleaseLease` does to the row when it releases: the epoch stays, and the lease admits no
   * write.
   */
  releaseLease(): void {
    const session = this.#requireSession("ReleaseLease");
    if (session.lease === LeaseState.NOT_GRANTED) {
      throw new Error("The session has no lease to release");
    }
    // A repeated release changes nothing.
    if (session.lease === LeaseState.RELEASED) return;
    session.lease = LeaseState.RELEASED;
  }

  /**
   * What the passing of the lease's expiry does, as when its worker has died: the lease is no
   * longer live and was not released. It admits a write until another worker takes it.
   */
  expireLease(): void {
    const session = this.#requireSession("TakeLease");
    if (session.lease !== LeaseState.LIVE) {
      throw new Error("The session has no live lease to expire");
    }
    session.lease = LeaseState.EXPIRED;
  }

  /** A client whose calls are scoped to this session and carry `claim`. */
  client(claim: FakeClaim): FakeSessionStoreClient {
    return {
      readCounters: this.#rpc(
        ReadCountersRequestSchema,
        ReadCountersResponseSchema,
        () => {
          const { nextId, nextSeq } = this.#requireSession("ReadCounters");
          return { nextId, nextSeq };
        },
      ),
      readRecord: this.#rpc(
        ReadRecordRequestSchema,
        ReadRecordResponseSchema,
        (request) => ({ record: this.#readRecord(request) }),
      ),
      scanConversations: this.#rpc(
        ScanConversationsRequestSchema,
        RecordPageSchema,
        (request) => this.#scanConversations(request),
      ),
      scanEntries: this.#rpc(
        ScanEntriesRequestSchema,
        ScanEntriesResponseSchema,
        (request) => this.#scanEntries(request),
      ),
      scanTasks: this.#rpc(
        ScanTasksRequestSchema,
        RecordPageSchema,
        (request) => this.#scanTasks(request),
      ),
      scanSubmissions: this.#rpc(
        ScanSubmissionsRequestSchema,
        RecordPageSchema,
        (request) => this.#scanSubmissions(request),
      ),
      findDocument: this.#rpc(
        FindDocumentRequestSchema,
        FindDocumentResponseSchema,
        (request) => ({ record: this.#findDocument(request)?.[1].record }),
      ),
      readDocument: this.#rpc(
        ReadDocumentRequestSchema,
        ReadDocumentResponseSchema,
        (request) => ({ document: this.#readDocument(request) }),
      ),
      scanDocuments: this.#rpc(
        ScanDocumentsRequestSchema,
        RecordPageSchema,
        (request) => this.#scanDocuments(request),
      ),
      readCommitState: this.#rpc(
        ReadCommitStateRequestSchema,
        ReadCommitStateResponseSchema,
        (request) => this.#readCommitState(request),
      ),
      commit: this.#rpc(
        CommitRequestSchema,
        CommitResponseSchema,
        (request) => {
          this.#commit(request, claim);
          return {};
        },
      ),
      readTranscript: this.#rpc(
        ReadTranscriptRequestSchema,
        ReadTranscriptResponseSchema,
        (request) => this.#readTranscript(request),
      ),
      appendInbound: this.#rpc(
        AppendInboundRequestSchema,
        AppendInboundResponseSchema,
        (request) => {
          this.#appendInbound(request);
          return {};
        },
      ),
      findInbound: this.#rpc(
        FindInboundRequestSchema,
        FindInboundResponseSchema,
        ({ requestId }) => {
          const row = this.#inbound.get(requestId);
          return {
            inbound: row === undefined ? undefined : inboundOf(requestId, row),
          };
        },
      ),
      readInbound: this.#rpc(
        ReadInboundRequestSchema,
        ReadInboundResponseSchema,
        () => ({ messages: this.#unreadInbound() }),
      ),
      ackInbound: this.#rpc(
        AckInboundRequestSchema,
        AckInboundResponseSchema,
        (request) => {
          this.#ackInbound(request, claim);
          return {};
        },
      ),
    };
  }

  #appendInbound(request: AppendInboundRequest): void {
    if (request.message === undefined) {
      throw new Error("AppendInbound passed validation without a message");
    }
    if (this.#session === undefined) this.createSession();
    const stored = this.#inbound.get(request.requestId);
    if (stored === undefined) {
      this.#inbound.set(request.requestId, {
        message: request.message,
        appendedAt: timestampFromDate(this.#now()),
        state: "unread",
      });
      this.#startLimitReached = false;
    } else if (!sameMessage(stored.message, request.message)) {
      throw authored(
        Code.AlreadyExists,
        "AppendInbound: the request id is stored with a different message",
      );
    }
    if (this.#wakeUpsFail) {
      throw authored(
        Code.Unavailable,
        "AppendInbound: the message is stored, and the wake-up could not be enqueued",
      );
    }
    this.#wakeUps += 1;
  }

  #ackInbound(request: AckInboundRequest, claim: FakeClaim): void {
    if (claim.leaseEpoch === undefined) {
      throw authored(
        Code.Internal,
        "AckInbound: the claim carries no lease epoch",
      );
    }
    const session = this.#session;
    if (
      session === undefined ||
      claim.leaseEpoch !== session.epoch ||
      (session.lease !== LeaseState.LIVE &&
        session.lease !== LeaseState.EXPIRED)
    ) {
      throw authored(
        Code.FailedPrecondition,
        "AckInbound: the claim's epoch holds no lease on the session",
      );
    }
    const stored = this.#inbound.get(request.requestId);
    if (stored === undefined) {
      throw authored(
        Code.NotFound,
        "AckInbound: the session has no message with the request id",
      );
    }
    const failed = request.result.case === "failed";
    if (stored.state !== "unread") {
      if (isFailed(stored.state) !== failed) {
        throw authored(
          Code.AlreadyExists,
          "AckInbound: the message was acknowledged with the other result",
        );
      }
      // A repeat with the same result keeps what the first call stored.
      return;
    }
    stored.state =
      request.result.case === "failed"
        ? { failed: request.result.value.reason }
        : "delivered";
  }

  /** The unread messages, oldest first. */
  #unreadInbound() {
    return [...this.#inbound]
      .filter(([, row]) => row.state === "unread")
      .map(([requestId, row]) => inboundOf(requestId, row));
  }

  #rpc<I extends DescMessage, O extends DescMessage>(
    input: I,
    output: O,
    handle: (request: MessageShape<I>) => MessageInitShape<O>,
  ): Rpc<I, O> {
    return async (init) => {
      const request = fromBinary(input, toBinary(input, create(input, init)));
      const validity = this.#validator.validate(input, request);
      if (validity.kind !== "valid") {
        throw authored(Code.InvalidArgument, validity.error.message);
      }
      if (hasNul(request)) {
        throw authored(Code.InvalidArgument, "a string holds a NUL character");
      }
      return fromBinary(
        output,
        toBinary(output, create(output, handle(request))),
      );
    };
  }

  #requireSession(rpc: string): SessionRow {
    if (this.#session === undefined) {
      throw authored(Code.NotFound, `${rpc}: the Analysis has no session row`);
    }
    return this.#session;
  }

  #room(): ReplyRoom {
    return new ReplyRoom(this.#replyByteBudget);
  }

  #readRecord(request: ReadRecordRequest): string | undefined {
    switch (request.kind) {
      case RecordKind.CONVERSATION:
        return this.#tables.conversations.get(request.id)?.record;
      case RecordKind.TASK:
        return this.#tables.tasks.get(request.id)?.record;
      case RecordKind.SUBMISSION:
        return this.#tables.submissions.get(request.id)?.record;
      default:
        throw authored(Code.InvalidArgument, "ReadRecord: kind");
    }
  }

  #recordPage(
    matches: readonly { readonly record: string }[],
    limit: number,
  ): MessageInitShape<typeof RecordPageSchema> {
    const { taken, more } = cut(matches, limit, this.#room(), (row) =>
      byteLength(row.record),
    );
    return { records: taken.map((row) => row.record), more };
  }

  #scanConversations(
    request: ScanConversationsRequest,
  ): MessageInitShape<typeof RecordPageSchema> {
    const matches = inOrder(this.#tables.conversations, request.order)
      .filter(
        ([id, row]) =>
          behind(id, request.afterId, request.order) &&
          (request.ownerConversationId === undefined ||
            row.ownerConversationId === request.ownerConversationId) &&
          (request.ownerTaskId === undefined ||
            row.ownerTaskId === request.ownerTaskId),
      )
      .map(([, row]) => row);
    return this.#recordPage(matches, request.limit);
  }

  #scanEntries(
    request: ScanEntriesRequest,
  ): MessageInitShape<typeof ScanEntriesResponseSchema> {
    const matches = inOrder(this.#tables.entries, request.order)
      .filter(
        ([id, row]) =>
          (request.conversationId === undefined ||
            row.conversationId === request.conversationId) &&
          (request.minId === undefined || id >= request.minId) &&
          (request.maxId === undefined || id <= request.maxId) &&
          (!request.headMarkersOnly || row.head !== undefined),
      )
      .map(([, row]) =>
        create(EntrySchema, { record: row.record, commitSeq: row.commitSeq }),
      );
    const { taken, more } = cut(matches, request.limit, this.#room(), (entry) =>
      byteLength(entry.record),
    );
    return { entries: taken, more };
  }

  #scanTasks(
    request: ScanTasksRequest,
  ): MessageInitShape<typeof RecordPageSchema> {
    const matches = inOrder(this.#tables.tasks, request.order)
      .filter(
        ([id, row]) =>
          behind(id, request.afterId, request.order) &&
          (request.conversationId === undefined ||
            row.conversationId === request.conversationId) &&
          (request.kind === undefined || row.kind === request.kind) &&
          (request.status === undefined || row.status === request.status) &&
          (request.abortRequested === undefined ||
            row.abortRequested === request.abortRequested) &&
          (request.background === undefined ||
            row.background === request.background),
      )
      .map(([, row]) => row);
    return this.#recordPage(matches, request.limit);
  }

  #scanSubmissions(
    request: ScanSubmissionsRequest,
  ): MessageInitShape<typeof RecordPageSchema> {
    const matches = inOrder(this.#tables.submissions, request.order)
      .filter(
        ([id, row]) =>
          behind(id, request.afterId, request.order) &&
          (request.conversationId === undefined ||
            row.conversationId === request.conversationId) &&
          (request.status === undefined || row.status === request.status) &&
          (request.requestId === undefined ||
            row.requestId === request.requestId),
      )
      .map(([, row]) => row);
    return this.#recordPage(matches, request.limit);
  }

  #aliveAt(row: DocumentRow, atSeq: bigint | undefined): boolean {
    if (atSeq === undefined) return row.retiredSeq === undefined;
    return (
      row.createdSeq <= atSeq &&
      (row.retiredSeq === undefined || atSeq < row.retiredSeq)
    );
  }

  #findDocument(
    request: FindDocumentRequest,
  ): [bigint, DocumentRow] | undefined {
    if (request.address === undefined) {
      throw authored(Code.InvalidArgument, "FindDocument: address");
    }
    const address = addressKey(request.address);
    return inOrder(this.#tables.documents, ScanOrder.ASCENDING).find(
      ([, row]) => row.address === address && this.#aliveAt(row, request.atSeq),
    );
  }

  /**
   * The revisions that a reader lacks up to a point: from the latest base when it holds nothing or
   * a base is newer than what it holds, and otherwise the deltas behind what it holds.
   */
  #lackedRevisions(
    documentId: bigint,
    atSeq: bigint | undefined,
    heldSeq: bigint | undefined,
  ): readonly DocumentRevision[] {
    const stored = (this.#tables.revisions.get(documentId) ?? []).filter(
      (revision) => atSeq === undefined || revision.seq <= atSeq,
    );
    const latestBase = stored.findLastIndex(
      (revision) => revision.kind === DocumentRevision_Kind.BASE,
    );
    const base = stored[latestBase];
    if (heldSeq !== undefined && (base === undefined || base.seq <= heldSeq)) {
      return stored.filter((revision) => revision.seq > heldSeq);
    }
    return latestBase < 0 ? [] : stored.slice(latestBase);
  }

  #documentState(
    record: string,
    lacked: readonly DocumentRevision[],
    room: ReplyRoom,
  ): DocumentState {
    const { taken, more } = cut(
      lacked,
      Number.POSITIVE_INFINITY,
      room,
      revisionSize,
    );
    const [first, ...rest] = taken;
    const startsFromBase = first?.kind === DocumentRevision_Kind.BASE;
    return create(DocumentStateSchema, {
      record,
      base: startsFromBase ? first : undefined,
      deltas: startsFromBase ? rest : taken,
      more,
    });
  }

  #readDocument(request: ReadDocumentRequest): DocumentState | undefined {
    const row = this.#tables.documents.get(request.id);
    if (row === undefined) return undefined;
    return this.#documentState(
      row.record,
      this.#lackedRevisions(request.id, request.atSeq, request.heldSeq),
      this.#room(),
    );
  }

  #scanDocuments(
    request: ScanDocumentsRequest,
  ): MessageInitShape<typeof RecordPageSchema> {
    const scope = scopeKey(request.scope);
    const matches = inOrder(this.#tables.documents, ScanOrder.ASCENDING)
      .filter(
        ([id, row]) =>
          row.scope === scope &&
          behind(id, request.afterId, ScanOrder.ASCENDING) &&
          (request.kind === undefined || row.kind === request.kind) &&
          this.#aliveAt(row, request.atSeq),
      )
      .map(([, row]) => row);
    return this.#recordPage(matches, request.limit);
  }

  #readCommitState(
    request: ReadCommitStateRequest,
  ): MessageInitShape<typeof ReadCommitStateResponseSchema> {
    const takenIds = [];
    for (const id of request.ids) {
      const kind = this.#tables.recordIds.get(id);
      if (kind !== undefined) takenIds.push({ id, kind });
    }
    const documents = [];
    for (const id of request.documentIds) {
      const row = this.#tables.documents.get(id);
      if (row === undefined) continue;
      documents.push({
        record: row.record,
        latestVersion: this.#tables.revisions.get(id)?.at(-1)?.version,
      });
    }
    const currentDocuments = [];
    for (const address of request.addresses) {
      const key = addressKey(address);
      for (const [documentId, row] of this.#tables.documents) {
        if (row.address === key && row.retiredSeq === undefined) {
          currentDocuments.push({ address, documentId });
        }
      }
    }
    return { takenIds, documents, currentDocuments };
  }

  #commit(request: CommitRequest, claim: FakeClaim): void {
    if (claim.leaseEpoch === undefined) {
      throw authored(Code.Internal, "Commit: the claim carries no lease epoch");
    }
    // The range is checked on the request alone, ahead of the session's state, so a request that
    // breaks it is invalid whatever its epoch and its token.
    for (const seq of sequenceNumbers(request)) checkSeq(seq, request);
    const session = this.#session;
    if (session === undefined || session.epoch !== claim.leaseEpoch) {
      throw authored(
        Code.FailedPrecondition,
        "Commit: the claim's epoch is not the session's",
      );
    }
    // Under the session's epoch a request is the retry of the last commit applied only when its token is equal.
    if (session.lastCommitToken === request.commitToken) return;
    if (
      session.lease !== LeaseState.LIVE &&
      session.lease !== LeaseState.EXPIRED
    ) {
      throw authored(
        Code.FailedPrecondition,
        "Commit: the lease of the claim's epoch admits no write",
      );
    }
    if (session.nextSeq !== request.expectedNextSeq) {
      throw authored(
        Code.FailedPrecondition,
        `Commit: the session's next_seq is ${session.nextSeq}, not ${request.expectedNextSeq}`,
      );
    }
    const draft = this.#tables.copy();
    for (const change of request.changes) applyChange(draft, change);
    this.#tables = draft;
    session.nextSeq = request.nextSeq;
    if (request.nextId > session.nextId) session.nextId = request.nextId;
    session.lastCommitToken = request.commitToken;
  }

  #readTranscript(
    request: ReadTranscriptRequest,
  ): MessageInitShape<typeof ReadTranscriptResponseSchema> {
    const room = this.#room();
    const entries = inOrder(this.#tables.entries, ScanOrder.ASCENDING)
      .filter(
        ([id, row]) =>
          row.conversationId === request.conversationId &&
          behind(id, request.afterEntryId, ScanOrder.ASCENDING),
      )
      .map(
        ([, row]): Entry =>
          create(EntrySchema, { record: row.record, commitSeq: row.commitSeq }),
      );
    const cutEntries = cut(entries, Number.POSITIVE_INFINITY, room, (entry) =>
      byteLength(entry.record),
    );
    const children = inOrder(this.#tables.conversations, ScanOrder.ASCENDING)
      .filter(
        ([id, row]) =>
          row.ownerConversationId === request.conversationId &&
          behind(id, request.afterChildId, ScanOrder.ASCENDING),
      )
      .map(([, row]) => row.record);
    const cutChildren = cut(
      children,
      Number.POSITIVE_INFINITY,
      room,
      byteLength,
    );
    const documents: DocumentState[] = [];
    for (const read of request.documents) {
      const found = this.#findDocument(
        create(FindDocumentRequestSchema, { address: read.address }),
      );
      if (found === undefined) continue;
      const [documentId, row] = found;
      const heldSeq =
        read.held?.documentId === documentId ? read.held.seq : undefined;
      documents.push(
        this.#documentState(
          row.record,
          this.#lackedRevisions(documentId, undefined, heldSeq),
          room,
        ),
      );
    }
    const submissions =
      request.submissions === undefined
        ? []
        : inOrder(this.#tables.submissions, ScanOrder.ASCENDING)
            .filter(
              ([id, row]) =>
                row.conversationId === request.conversationId &&
                behind(id, request.submissions?.afterId, ScanOrder.ASCENDING),
            )
            .map(([, row]) => row.record);
    const cutSubmissions = cut(
      submissions,
      Number.POSITIVE_INFINITY,
      room,
      byteLength,
    );
    // The tasks are returned whole: they draw on no bound.
    const wanted = request.tasks;
    const tasks =
      wanted === undefined
        ? []
        : inOrder(this.#tables.tasks, ScanOrder.ASCENDING)
            .filter(
              ([, row]) =>
                row.kind === wanted.kind &&
                wanted.statuses.includes(row.status),
            )
            .map(([, row]) => row.record);
    const leaseState = this.#session?.lease ?? LeaseState.NOT_GRANTED;
    const submitted = new Set(
      [...this.#tables.submissions.values()].map((row) => row.requestId),
    );
    // The unread messages have a bound of their own, of the size of the paged parts' bound.
    const unread = cut(
      this.#unreadInbound().filter(
        (inbound) => !submitted.has(inbound.requestId),
      ),
      Number.POSITIVE_INFINITY,
      this.#room(),
      (inbound) => toBinary(InboundMessageSchema, inbound.message).byteLength,
    );
    return {
      conversation: this.#tables.conversations.get(request.conversationId)
        ?.record,
      entries: cutEntries.taken,
      moreEntries: cutEntries.more,
      documents,
      children: cutChildren.taken,
      moreChildren: cutChildren.more,
      submissions: cutSubmissions.taken,
      moreSubmissions: cutSubmissions.more,
      tasks,
      unreadInbound: unread.taken,
      moreUnreadInbound: unread.more,
      failedInbound: this.#failedInbound(),
      leaseState,
      lastOutcome: this.#outcome,
      startLimitReached: this.#startLimitReached,
      storageFormat: this.#session?.storageFormat ?? 0,
    };
  }

  /**
   * The newest failed inbound messages, oldest first. A failed kickoff is in front of them where
   * it is not among them, as the session store returns it whatever its bound leaves.
   */
  #failedInbound() {
    const failed = [...this.#inbound].flatMap(([requestId, row]) =>
      isFailed(row.state)
        ? [
            {
              isKickoff: row.message.message.case === "kickoff",
              listed: {
                inbound: inboundOf(requestId, row),
                reason: row.state.failed,
              },
            },
          ]
        : [],
    );
    const newest = failed.slice(-FAILED_INBOUND_SHOWN);
    const kickoff = failed.find((each) => each.isKickoff);
    const shown =
      kickoff === undefined || newest.includes(kickoff)
        ? newest
        : [kickoff, ...newest];
    return shown.map((each) => each.listed);
  }
}

/**
 * How many inbound messages that were acknowledged as failed a transcript read returns, newest
 * kept, as the session store's `FAILED_INBOUND_SHOWN`.
 */
const FAILED_INBOUND_SHOWN = 20;

const inboundOf = (requestId: string, row: InboundRow) => ({
  requestId,
  message: row.message,
  appendedAt: row.appendedAt,
});

const isFailed = (state: InboundRow["state"]): state is { failed: string } =>
  typeof state === "object";

function sameMessage(left: InboundMessage, right: InboundMessage): boolean {
  const bytes = (message: InboundMessage) =>
    Buffer.from(toBinary(InboundMessageSchema, message));
  return bytes(left).equals(bytes(right));
}

function claimId(tables: Tables, id: bigint, kind: RecordKind): void {
  const holder = tables.recordIds.get(id);
  if (holder !== undefined && holder !== kind) {
    throw authored(
      Code.AlreadyExists,
      `Commit: id ${id} belongs to a record of another kind`,
    );
  }
  tables.recordIds.set(id, kind);
}

function insertId(tables: Tables, id: bigint, kind: RecordKind): void {
  if (tables.recordIds.has(id)) {
    throw authored(Code.AlreadyExists, `Commit: id ${id} is taken`);
  }
  tables.recordIds.set(id, kind);
}

/** Every sequence number that the changes of a commit carry. */
function* sequenceNumbers(request: CommitRequest): Generator<bigint> {
  for (const { change } of request.changes) {
    switch (change.case) {
      case "insertEntry":
        yield change.value.commitSeq;
        break;
      case "insertDocument":
        yield change.value.createdSeq;
        if (change.value.retiredSeq !== undefined)
          yield change.value.retiredSeq;
        break;
      case "retireDocument":
        yield change.value.retiredSeq;
        break;
      case "insertDocumentRevision":
        if (change.value.revision !== undefined) {
          yield change.value.revision.seq;
        }
        break;
      default:
        break;
    }
  }
}

function checkSeq(seq: bigint, request: CommitRequest): void {
  if (seq < request.expectedNextSeq || seq >= request.nextSeq) {
    throw authored(
      Code.InvalidArgument,
      `Commit: sequence number ${seq} lies outside the commit's range`,
    );
  }
}

function applyChange(tables: Tables, { change }: RowChange): void {
  switch (change.case) {
    case "insertConversation": {
      const row = change.value;
      insertId(tables, row.id, RecordKind.CONVERSATION);
      tables.conversations.set(row.id, {
        ownerConversationId: row.owner?.conversationId,
        ownerTaskId: row.owner?.taskId,
        record: row.record,
      });
      return;
    }
    case "insertEntry": {
      const row = change.value;
      insertId(tables, row.id, RecordKind.ENTRY);
      tables.entries.set(row.id, {
        conversationId: row.conversationId,
        head: row.head,
        commitSeq: row.commitSeq,
        record: row.record,
      });
      return;
    }
    case "upsertTask": {
      const row = change.value;
      claimId(tables, row.id, RecordKind.TASK);
      tables.tasks.set(row.id, {
        conversationId: row.conversationId,
        kind: row.kind,
        status: row.status,
        abortRequested: row.abortRequested,
        background: row.background,
        record: row.record,
      });
      return;
    }
    case "upsertSubmission": {
      const row = change.value;
      claimId(tables, row.id, RecordKind.SUBMISSION);
      tables.submissions.set(row.id, {
        conversationId: row.conversationId,
        requestId: row.requestId,
        status: row.status,
        record: row.record,
      });
      return;
    }
    case "insertDocument": {
      const row = change.value;
      if (row.address === undefined) {
        throw authored(Code.InvalidArgument, "Commit: a document's address");
      }
      insertId(tables, row.id, RecordKind.DOCUMENT);
      const address = addressKey(row.address);
      if (row.retiredSeq === undefined) {
        for (const stored of tables.documents.values()) {
          if (stored.address === address && stored.retiredSeq === undefined) {
            throw authored(
              Code.AlreadyExists,
              `Commit: the address of document ${row.id} has a document that is not retired`,
            );
          }
        }
      }
      tables.documents.set(row.id, {
        address,
        scope: scopeKey(row.address.scope),
        kind: row.address.kind,
        createdSeq: row.createdSeq,
        retiredSeq: row.retiredSeq,
        record: row.record,
      });
      return;
    }
    case "retireDocument": {
      const row = change.value;
      const stored = tables.documents.get(row.id);
      if (stored === undefined || stored.retiredSeq !== undefined) {
        throw authored(
          Code.NotFound,
          `Commit: no document ${row.id} that is not retired`,
        );
      }
      tables.documents.set(row.id, {
        ...stored,
        retiredSeq: row.retiredSeq,
        record: row.record,
      });
      return;
    }
    case "deleteDocumentRevisions":
      tables.revisions.delete(change.value);
      return;
    case "insertDocumentRevision": {
      const { documentId, revision } = change.value;
      if (revision === undefined) {
        throw authored(Code.InvalidArgument, "Commit: a revision");
      }
      if (!tables.documents.has(documentId)) {
        throw authored(
          Code.NotFound,
          `Commit: document ${documentId} of a revision is not stored`,
        );
      }
      const stored = tables.revisions.get(documentId) ?? [];
      if (stored.some((other) => other.seq === revision.seq)) {
        throw authored(
          Code.AlreadyExists,
          `Commit: document ${documentId} has a revision at ${revision.seq}`,
        );
      }
      tables.revisions.set(
        documentId,
        [...stored, revision].sort((a, b) =>
          a.seq < b.seq ? -1 : a.seq > b.seq ? 1 : 0,
        ),
      );
      return;
    }
    default:
      throw authored(Code.InvalidArgument, "Commit: a change without a case");
  }
}
