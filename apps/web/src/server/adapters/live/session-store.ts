import { create, type MessageInitShape } from "@bufbuild/protobuf";
import {
  type CallOptions,
  type Client,
  Code,
  ConnectError,
  createClient,
  encodeBinaryHeader,
} from "@connectrpc/connect";
import { createGrpcTransport } from "@connectrpc/connect-node";
import {
  type AgentTurn,
  conversationState,
  HALT_ADDRESS,
  REPORTERS_AT_WORK,
  sessionHalted,
  turnDocuments,
} from "@themis/session-storage/agent-turn";
import {
  type Inbound,
  type InboundMessageSchema,
  type ReadTranscriptResponse,
  SessionStore,
  WorkerOutcome_Kind,
} from "@themis/session-storage/contract";
import { authoredCode } from "@themis/session-storage/inbound";
import {
  type BuildRecord,
  PROVENANCE_ADDRESS,
  readBuilds,
} from "@themis/session-storage/provenance";
import {
  readSubagents,
  type Subagent,
  subagentsAddress,
} from "@themis/session-storage/subagents";
import {
  type ConversationId,
  type DocumentAddress,
  documentAddressKey,
  documentReads,
  type EntryRecord,
  type HeldDocument,
  type LiveState,
  MalformedReply,
  replayTranscript,
  type StoredTask,
} from "@themis/session-storage/transcript";
import { CallerClaimSchema } from "@/gen/themis/rpc/auth_pb";
import { CallingAs } from "@/gen/themis/rpc/sandbox_options_pb";
import type { Analysis } from "@/models/workbench";
import {
  interruptDue,
  type TurnRecords,
  turnOf,
} from "../../conversation/agent-turn";
import {
  type RunFailure,
  respondedAfter,
} from "../../conversation/run-failure";
import type {
  ConversationSnapshot,
  SessionState,
  StoredInbound,
  WorkerOutcome,
} from "../../conversation/snapshot";
import { SessionStoreUnavailableError } from "../../errors";
import { tracingInterceptor } from "../../tracing/connect";
import type { SessionStoreConfig } from "./config";
import type { BearerDeriver } from "./derive";
import { idTokenInterceptor } from "./id-token";
import { CLAIM_METADATA } from "./workspace";

// The session store as the web tier calls it (docs/design/session-store.md, "What the web tier
// reads"): one read of a conversation's transcript, one write that stores a message for the agent
// loop, and one lookup of a stored message by its request id. Each call presents the web tier's own ID token and names the Analysis through a self
// claim that carries the session token derived from the analysis row, as a call to the sheaf
// service does, so the service confines the call to that Analysis's session storage.

/** The three rpcs of the session store that admit the web tier. */
export type SessionStoreCalls = Pick<
  Client<typeof SessionStore>,
  "readTranscript" | "appendInbound" | "findInbound"
>;

/** The root conversation's id, which the agent loop's library fixes. */
export const ROOT_CONVERSATION = 1 as ConversationId;

/** A cursor behind every entry and every child conversation: a read from it returns neither. */
export const BEHIND_EVERYTHING = BigInt(Number.MAX_SAFE_INTEGER);

/** The time one call to the session store may take. */
const CALL_TIMEOUT_MS = 10_000;

/** The most documents one `ReadTranscript` request names (`ReadTranscriptRequest.documents`). */
const DOCUMENTS_PER_READ = 128;

/** How many sessions' documents one instance keeps between polls. */
const HELD_SESSIONS = 256;

const settingsAddress = (conversationId: ConversationId): DocumentAddress => ({
  kind: "pi.agent",
  scope: { kind: "conversation", conversationId },
});

/** What one instance holds of a session between two reads: the documents it has replayed, by
 *  address, and each conversation's children as far as it has read them. Both only ever move
 *  forward, and what is held is restated in every request, so a reply continues exactly this.
 *  `failures` holds, for a conversation whose live state keeps a failed run, what its entries said
 *  about that run once that can no longer change.
 *  No submission is held: Pi replaces a submission's record until the submission settles, so a
 *  read that wants the submissions reads them from the first. */
interface HeldSession {
  documents: Map<string, HeldDocument>;
  children: Map<ConversationId, ConversationId[]>;
  failures: Map<ConversationId, { taskId: number; responded: boolean }>;
}

/** One conversation as a read found it. */
export interface ConversationRead {
  /** Whether the session storage holds the conversation. A root conversation does not exist until
   *  a harness has created it. */
  readonly exists: boolean;
  readonly snapshot: ConversationSnapshot;
  /** The state of the agent's turn, of the snapshot's records. Undefined for the conversation of
   *  a sub-agent, and while the Analysis's first message is not stored. */
  readonly agentTurn: AgentTurn | undefined;
  /** Whether an interrupt is to be stored (`interruptDue`), of the snapshot's records. Undefined
   *  for the conversation of a sub-agent. */
  readonly interruptDue: boolean | undefined;
}

/** One conversation's stored records, as `ReadStoredConversation` returns them. */
export interface StoredRead {
  readonly exists: boolean;
  /** The JSON text of each entry record after the cursor, oldest first. */
  readonly entries: readonly string[];
  readonly lastEntryId: bigint | undefined;
  readonly moreEntries: boolean;
  readonly settings: string | undefined;
  readonly liveState: string | undefined;
  readonly children: readonly ConversationId[];
  readonly session: SessionState;
  /** The builds that the session's provenance document lists, oldest first. None where the
   *  session has no such document. */
  readonly builds: readonly BuildRecord[];
  /** The JSON text of every submission record of the conversation, oldest first. */
  readonly submissions: readonly string[];
  /** As `ConversationRead.agentTurn`. */
  readonly agentTurn: AgentTurn | undefined;
}

/** What a read loop ends with: every entry row and every submission record it met, and the last
 *  reply, whose documents and session state are of one snapshot. */
interface Completed {
  rows: { record: string; entry: EntryRecord }[];
  /** The JSON text of each submission record, oldest first. Empty where the read asked for none. */
  submissions: string[];
  /** The tasks that the read asked for, as the last reply has them. */
  tasks: readonly StoredTask[];
  reply: ReadTranscriptResponse;
  exists: boolean;
  documents: ReadonlyMap<string, HeldDocument>;
  children: readonly ConversationId[];
  moreEntries: boolean;
}

/** The session store's rpcs with their failures typed. A call that got no answer from the service
 *  rejects with `SessionStoreUnavailableError`, whichever method made it. */
export class SessionStoreAdapter {
  /** By session id, least recently read first. */
  private readonly held = new Map<string, HeldSession>();

  private readonly client: SessionStoreCalls;
  private readonly heldSessions: number;
  private readonly documentsPerRead: number;

  /** `limits` lowers the two bounds, for a test that reaches them. */
  constructor(
    client: SessionStoreCalls,
    private readonly deriver: BearerDeriver,
    limits: { heldSessions?: number; documentsPerRead?: number } = {},
  ) {
    this.client = {
      readTranscript: (request, options) =>
        answered(client.readTranscript(request, options), options?.signal),
      appendInbound: (request, options) =>
        answered(client.appendInbound(request, options), options?.signal),
      findInbound: (request, options) =>
        answered(client.findInbound(request, options), options?.signal),
    };
    this.heldSessions = limits.heldSessions ?? HELD_SESSIONS;
    this.documentsPerRead = limits.documentsPerRead ?? DOCUMENTS_PER_READ;
  }

  /** Store `message` for the Analysis's agent loop under `requestId`. Idempotent on the id. A
   *  status that the session store wrote propagates as raised. */
  async appendInbound(
    analysis: Analysis,
    requestId: string,
    message: MessageInitShape<typeof InboundMessageSchema>,
  ): Promise<void> {
    await this.client.appendInbound(
      { requestId, message },
      await this.callingFor(analysis),
    );
  }

  /** Whether the Analysis's session holds a message under `requestId`, unread or taken by a
   *  worker. */
  async holdsInbound(analysis: Analysis, requestId: string): Promise<boolean> {
    const { inbound } = await this.client.findInbound(
      { requestId },
      await this.callingFor(analysis),
    );
    return inbound !== undefined;
  }

  /** The conversation `conversationId` of the Analysis with every entry after `cursor`, and what
   *  is in motion beside them, as of one snapshot. The calls repeat until a reply has left nothing
   *  out and names no sub-agent whose live state was not asked for. Where a conversation has more
   *  sub-agents than one request names documents, the documents beyond that number are of a
   *  later snapshot, so such a sub-agent's card can be one poll ahead of its report. */
  readConversation(
    analysis: Analysis,
    conversationId: ConversationId,
    cursor: bigint | undefined,
    signal?: AbortSignal,
  ): Promise<ConversationRead> {
    return this.conversation(analysis, conversationId, cursor, signal, true);
  }

  /** As `readConversation`, with the entries after `cursor` as far as one page of the session
   *  store's reply holds them. `snapshot.moreEntries` says whether entries follow, which a read
   *  from the last entry's id continues with. What is in motion is whole, and of the snapshot of
   *  the page. */
  readConversationPage(
    analysis: Analysis,
    conversationId: ConversationId,
    cursor: bigint | undefined,
    signal?: AbortSignal,
  ): Promise<ConversationRead> {
    return this.conversation(analysis, conversationId, cursor, signal, false);
  }

  private async conversation(
    analysis: Analysis,
    conversationId: ConversationId,
    cursor: bigint | undefined,
    signal: AbortSignal | undefined,
    wholeEntries: boolean,
  ): Promise<ConversationRead> {
    const coordinating = conversationId === ROOT_CONVERSATION;
    const done = await this.read(analysis, conversationId, cursor, signal, {
      own: [
        ...turnDocuments(conversationId),
        subagentsAddress(conversationId),
        ...(coordinating ? [HALT_ADDRESS] : []),
      ],
      perChild: turnDocuments,
      wholeEntries,
      submissions: false,
      reporters: coordinating,
    });
    const liveOf = async (id: ConversationId) => {
      const live = conversationState(done.documents, id).live;
      return {
        live,
        respondedSinceFailure: await this.respondedSinceFailure(
          analysis,
          id,
          live,
          signal,
        ),
      };
    };
    const listed = listedSubagents(done, conversationId);
    const subagents = await Promise.all(
      listed.map(async (subagent) => ({
        subagent,
        ...(await liveOf(subagent.conversationId)),
      })),
    );
    const own = await liveOf(conversationId);
    const session = sessionState(done.reply);
    const records = coordinating
      ? turnRecords(done, listed, own.respondedSinceFailure)
      : undefined;
    return {
      exists: done.exists,
      snapshot: {
        entries: done.rows.map((row) => row.entry),
        moreEntries: done.moreEntries,
        ...own,
        inbox: conversationState(done.documents, conversationId).inbox,
        subagents,
        session,
      },
      agentTurn: records && turnOf(records, session),
      interruptDue: records && interruptDue(records, session),
    };
  }

  /** Whether a run after the one that `live.runFailure` is about has stored a response in the
   *  conversation (../../conversation/run-failure.ts). Record ids rise in the order of creation
   *  across entries and tasks, so the entries after the task that ended the failed run are read,
   *  which are the end of that run and what later runs stored. They are of a later snapshot than
   *  `live`.
   *  The answer for one failure goes from no to yes at most, and only while a run is going, so it
   *  is held once it is final. */
  private async respondedSinceFailure(
    analysis: Analysis,
    conversationId: ConversationId,
    live: LiveState | undefined,
    signal: AbortSignal | undefined,
  ): Promise<boolean> {
    const failure = live?.runFailure;
    if (failure === undefined) return false;
    if (!Number.isSafeInteger(failure.taskId) || failure.taskId < 1) {
      throw new MalformedReply(
        `The live state of conversation ${conversationId} keeps a failed run without a task id`,
      );
    }
    const held = this.held
      .get(analysis.sessionId)
      ?.failures.get(conversationId);
    if (held?.taskId === failure.taskId) return held.responded;
    const responded = await this.readRespondedAfter(
      analysis,
      conversationId,
      failure,
      signal,
    );
    if (responded || live?.run === undefined) {
      const session = this.heldOf(analysis.sessionId);
      session.failures.set(conversationId, {
        taskId: failure.taskId,
        responded,
      });
      this.touch(analysis.sessionId, session);
    }
    return responded;
  }

  private async readRespondedAfter(
    analysis: Analysis,
    conversationId: ConversationId,
    failure: RunFailure,
    signal: AbortSignal | undefined,
  ): Promise<boolean> {
    let afterEntryId = BigInt(failure.taskId);
    for (;;) {
      const reply = await this.client.readTranscript(
        {
          conversationId: BigInt(conversationId),
          afterEntryId,
          afterChildId: BEHIND_EVERYTHING,
          documents: [],
        },
        await this.callingFor(analysis, signal),
      );
      const { entries } = replayTranscript(reply, new Map());
      if (respondedAfter(failure, entries)) return true;
      if (!reply.moreEntries) return false;
      const last = entries.at(-1);
      if (last === undefined) {
        throw new MalformedReply(
          `ReadTranscript returned no entry of conversation ${conversationId} and said that more exist`,
        );
      }
      if (!Number.isSafeInteger(last.id) || BigInt(last.id) <= afterEntryId) {
        throw new MalformedReply(
          `ReadTranscript returned an entry of conversation ${conversationId} that is not behind the cursor ${afterEntryId}`,
        );
      }
      afterEntryId = BigInt(last.id);
    }
  }

  /** The stored records of one conversation after entry `cursor`, for a caller that reads them in
   *  the agent loop's own form. The entries can stop short, and the rest is whole. The submissions
   *  are all of the conversation's, whatever the cursor. A reply's room can spread them over
   *  several calls, and a record that an earlier call returned is of that call's snapshot. */
  async readStored(
    analysis: Analysis,
    conversationId: ConversationId,
    cursor: bigint | undefined,
    signal?: AbortSignal,
  ): Promise<StoredRead> {
    const coordinating = conversationId === ROOT_CONVERSATION;
    const done = await this.read(analysis, conversationId, cursor, signal, {
      own: [
        ...turnDocuments(conversationId),
        settingsAddress(conversationId),
        PROVENANCE_ADDRESS,
        ...(coordinating
          ? [subagentsAddress(conversationId), HALT_ADDRESS]
          : []),
      ],
      perChild: coordinating ? turnDocuments : undefined,
      wholeEntries: false,
      submissions: true,
      reporters: coordinating,
    });
    const live = conversationState(done.documents, conversationId).live;
    const session = sessionState(done.reply);
    const provenance = done.documents.get(
      documentAddressKey(PROVENANCE_ADDRESS),
    );
    const text = (address: DocumentAddress): string | undefined => {
      const document = done.documents.get(documentAddressKey(address));
      return document === undefined
        ? undefined
        : JSON.stringify(document.value);
    };
    const last = done.rows.at(-1)?.entry.id;
    return {
      exists: done.exists,
      entries: done.rows.map((row) => row.record),
      lastEntryId: last === undefined ? cursor : BigInt(last),
      moreEntries: done.moreEntries,
      settings: text(settingsAddress(conversationId)),
      liveState: live === undefined ? undefined : JSON.stringify(live),
      children: done.children,
      session,
      builds: provenance === undefined ? [] : readBuilds(provenance.value),
      submissions: done.submissions,
      agentTurn: coordinating
        ? turnOf(
            turnRecords(
              done,
              listedSubagents(done, conversationId),
              await this.respondedSinceFailure(
                analysis,
                conversationId,
                live,
                signal,
              ),
            ),
            session,
          )
        : undefined,
    };
  }

  /** Read until the documents and the children are whole, the entries too where `wholeEntries`
   *  asks for it, and the conversation's submissions where `submissions` asks for them. `perChild`
   *  names the documents to read of each child conversation, and `reporters` asks for the tasks
   *  that carry a sub-agent's report and have not ended. Each
   *  request states what this instance holds, each reply is replayed over exactly that, and the
   *  result is put back for the next read, without the submissions (`HeldSession`). */
  private async read(
    analysis: Analysis,
    conversationId: ConversationId,
    cursor: bigint | undefined,
    signal: AbortSignal | undefined,
    want: {
      own: readonly DocumentAddress[];
      perChild: ((child: ConversationId) => DocumentAddress[]) | undefined;
      wholeEntries: boolean;
      submissions: boolean;
      reporters: boolean;
    },
  ): Promise<Completed> {
    const session = this.heldOf(analysis.sessionId);
    const started: ReadonlyMap<string, HeldDocument> = new Map(
      session.documents,
    );
    let documents = started;
    const children = [...(session.children.get(conversationId) ?? [])];
    const rows: Completed["rows"] = [];
    const submissions: string[] = [];
    let afterEntryId = cursor;
    let afterSubmissionId: bigint | undefined;
    for (;;) {
      const addresses = [
        ...want.own,
        ...(want.perChild === undefined ? [] : children.flatMap(want.perChild)),
      ];
      // A request names a bounded number of documents. Those beyond the bound are the documents
      // of further sub-agents, which are read by calls of their own below.
      const first = addresses.slice(0, this.documentsPerRead);
      const reply = await this.client.readTranscript(
        {
          conversationId: BigInt(conversationId),
          afterEntryId,
          afterChildId: lastOf(children),
          documents: documentReads(first, documents),
          submissions: want.submissions
            ? { afterId: afterSubmissionId }
            : undefined,
          tasks: want.reporters ? REPORTERS_AT_WORK : undefined,
        },
        await this.callingFor(analysis, signal),
      );
      const transcript = replayTranscript(reply, documents);
      for (const [index, entry] of transcript.entries.entries()) {
        rows.push({ record: reply.entries[index].record, entry });
        afterEntryId = BigInt(entry.id);
      }
      for (const [index, submission] of transcript.submissions.entries()) {
        // The next request's cursor is this id, so one that does not rise would return the same
        // submissions again without end.
        if (
          !Number.isSafeInteger(submission?.id) ||
          (afterSubmissionId !== undefined &&
            BigInt(submission.id) <= afterSubmissionId)
        ) {
          throw new MalformedReply(
            `ReadTranscript returned a submission of conversation ${conversationId} whose id is not above the request's cursor`,
          );
        }
        submissions.push(reply.submissions[index]);
        afterSubmissionId = BigInt(submission.id);
      }
      const grew = transcript.children.length > 0;
      children.push(...transcript.children.map((child) => child.id));
      const partsDue = want.wholeEntries
        ? transcript.more
        : reply.moreChildren ||
          reply.moreSubmissions ||
          reply.documents.some((state) => state.more);
      if (partsDue || (grew && want.perChild !== undefined)) {
        documents = merged(documents, transcript.documents);
        continue;
      }
      // Nothing was left out, so an address that the reply lacks has no document now.
      const current = new Map(documents);
      for (const address of first) {
        const key = documentAddressKey(address);
        const document = transcript.documents.get(key);
        if (document === undefined) current.delete(key);
        else current.set(key, document);
      }
      for (
        let start = this.documentsPerRead;
        start < addresses.length;
        start += this.documentsPerRead
      ) {
        await this.readDocuments(
          analysis,
          conversationId,
          addresses.slice(start, start + this.documentsPerRead),
          current,
          signal,
        );
      }
      this.keep(analysis.sessionId, conversationId, addresses, current, {
        started,
        children,
      });
      return {
        rows,
        submissions,
        tasks: transcript.tasks,
        reply,
        exists: reply.conversation !== undefined,
        documents: current,
        children,
        moreEntries: reply.moreEntries,
      };
    }
  }

  /** Bring `addresses` in `into` up to date with calls that read documents alone. Their cursors
   *  are behind every entry and child, so a reply's room goes to revisions, each call returns at
   *  least one that is due, and the calls end. */
  private async readDocuments(
    analysis: Analysis,
    conversationId: ConversationId,
    addresses: readonly DocumentAddress[],
    into: Map<string, HeldDocument>,
    signal: AbortSignal | undefined,
  ): Promise<void> {
    for (;;) {
      const reply = await this.client.readTranscript(
        {
          conversationId: BigInt(conversationId),
          afterEntryId: BEHIND_EVERYTHING,
          afterChildId: BEHIND_EVERYTHING,
          documents: documentReads(addresses, into),
        },
        await this.callingFor(analysis, signal),
      );
      const transcript = replayTranscript(reply, into);
      const due = reply.documents.some((state) => state.more);
      for (const address of addresses) {
        const key = documentAddressKey(address);
        const document = transcript.documents.get(key);
        if (document !== undefined) into.set(key, document);
        else if (!due) into.delete(key);
      }
      if (!due) return;
    }
  }

  private heldOf(sessionId: string): HeldSession {
    return (
      this.held.get(sessionId) ?? {
        documents: new Map(),
        children: new Map(),
        failures: new Map(),
      }
    );
  }

  /** Put a finished read's documents and children back. Two reads of one session can overlap, so
   *  a document is replaced only by one that is further on, and removed only if nothing has
   *  replaced the one this read started from. */
  private keep(
    sessionId: string,
    conversationId: ConversationId,
    addresses: readonly DocumentAddress[],
    current: ReadonlyMap<string, HeldDocument>,
    read: {
      started: ReadonlyMap<string, HeldDocument>;
      children: readonly ConversationId[];
    },
  ): void {
    const session = this.heldOf(sessionId);
    for (const address of addresses) {
      const key = documentAddressKey(address);
      const document = current.get(key);
      const kept = session.documents.get(key);
      if (document === undefined) {
        if (kept === read.started.get(key)) {
          session.documents.delete(key);
        }
      } else if (kept === undefined || !isBehind(document, kept)) {
        session.documents.set(key, document);
      }
    }
    const keptChildren = session.children.get(conversationId) ?? [];
    if (read.children.length > keptChildren.length) {
      session.children.set(conversationId, [...read.children]);
    }
    this.touch(sessionId, session);
  }

  /** Hold `session` as the one read last, and drop the sessions read longest ago beyond the
   *  bound. */
  private touch(sessionId: string, session: HeldSession): void {
    // Re-inserted, so the map's order is the order of last use.
    this.held.delete(sessionId);
    this.held.set(sessionId, session);
    for (const oldest of this.held.keys()) {
      if (this.held.size <= this.heldSessions) break;
      this.held.delete(oldest);
    }
  }

  /** The call options that name `analysis` to the service. */
  private async callingFor(
    analysis: Analysis,
    signal?: AbortSignal,
  ): Promise<CallOptions> {
    const claim = create(CallerClaimSchema, {
      callingAs: CallingAs.SELF,
      sessionToken: await this.deriver.deriveBearer(analysis.sessionId),
    });
    return {
      headers: {
        [CLAIM_METADATA]: encodeBinaryHeader(claim, CallerClaimSchema),
      },
      signal,
      timeoutMs: CALL_TIMEOUT_MS,
    };
  }
}

/** The reply of a call to the session store, or its failure as the adapter's callers read it. A
 *  failure without the service's mark that is UNAVAILABLE or DEADLINE_EXCEEDED is a call that got
 *  no answer, and becomes `SessionStoreUnavailableError`. A status that the service wrote is its
 *  answer, and it propagates as raised, as do a call that its caller abandoned and every other
 *  failure. */
async function answered<T>(
  call: Promise<T>,
  signal: AbortSignal | undefined,
): Promise<T> {
  try {
    return await call;
  } catch (error) {
    if (
      signal?.aborted ||
      !(error instanceof ConnectError) ||
      authoredCode(error) !== undefined ||
      (error.code !== Code.Unavailable && error.code !== Code.DeadlineExceeded)
    ) {
      throw error;
    }
    throw new SessionStoreUnavailableError(error.rawMessage, { cause: error });
  }
}

/** The sub-agents that the conversation's sub-agent document lists, in the order they were
 *  started. None where the conversation has no such document. */
function listedSubagents(
  done: Completed,
  conversationId: ConversationId,
): readonly Subagent[] {
  const listed = done.documents.get(
    documentAddressKey(subagentsAddress(conversationId)),
  );
  if (listed === undefined) return [];
  const known = new Set(done.children);
  const subagents = readSubagents(listed.value);
  for (const subagent of subagents) {
    if (!known.has(subagent.conversationId)) {
      throw new MalformedReply(
        `Sub-agent ${subagent.name} is listed with conversation ${subagent.conversationId}, which no task of conversation ${conversationId} owns`,
      );
    }
  }
  return subagents;
}

/** What the rule of the agent's turn reads, from a read of the coordinator's conversation that
 *  asked for the halt document, the turn documents of each sub-agent, and the reporters at work. */
function turnRecords(
  done: Completed,
  subagents: readonly Subagent[],
  respondedSinceFailure: boolean,
): TurnRecords {
  return {
    coordinator: {
      ...conversationState(done.documents, ROOT_CONVERSATION),
      respondedSinceFailure,
    },
    subagents: subagents.map((subagent) =>
      conversationState(done.documents, subagent.conversationId),
    ),
    tasks: done.tasks,
    halted: sessionHalted(done.documents),
  };
}

function lastOf(ids: readonly ConversationId[]): bigint | undefined {
  const last = ids.at(-1);
  return last === undefined ? undefined : BigInt(last);
}

/** `held` with each document of `replayed` in place of the one at its address. */
function merged(
  held: ReadonlyMap<string, HeldDocument>,
  replayed: ReadonlyMap<string, HeldDocument>,
): ReadonlyMap<string, HeldDocument> {
  return new Map([...held, ...replayed]);
}

/** Whether `document` is an earlier state than `kept`: an earlier document of the address, or the
 *  same one at an earlier revision. */
function isBehind(document: HeldDocument, kept: HeldDocument): boolean {
  return document.record.id === kept.record.id
    ? document.seq < kept.seq
    : document.record.id < kept.record.id;
}

function storedInbound(inbound: Inbound | undefined): StoredInbound {
  const message = inbound?.message?.message;
  if (inbound === undefined || message?.case === undefined) {
    throw new MalformedReply("An inbound message without a kind");
  }
  return {
    requestId: inbound.requestId,
    turn:
      message.case === "interrupt"
        ? { kind: "interrupt" }
        : { kind: message.case, text: message.value.text },
  };
}

function workerOutcome(
  outcome: ReadTranscriptResponse["lastOutcome"],
): WorkerOutcome | undefined {
  if (outcome === undefined) return undefined;
  const kind =
    outcome.kind === WorkerOutcome_Kind.START_FAILED
      ? "startFailed"
      : outcome.kind === WorkerOutcome_Kind.WORKSPACE_NOT_SAVED
        ? "workspaceNotSaved"
        : "unknown";
  return { kind, detail: outcome.detail };
}

function sessionState(reply: ReadTranscriptResponse): SessionState {
  return {
    unread: reply.unreadInbound.map(storedInbound),
    moreUnread: reply.moreUnreadInbound,
    failed: reply.failedInbound.map((failed) => ({
      ...storedInbound(failed.inbound),
      reason: failed.reason,
    })),
    leaseState: reply.leaseState,
    lastOutcome: workerOutcome(reply.lastOutcome),
    startLimitReached: reply.startLimitReached,
  };
}

/** The session store `config` names, called as the web tier. */
export function createSessionStore(
  config: SessionStoreConfig,
  deriver: BearerDeriver,
): SessionStoreAdapter {
  const transport = createGrpcTransport({
    baseUrl: config.sessionStoreUrl,
    interceptors: [
      tracingInterceptor,
      idTokenInterceptor(config.sessionStoreUrl),
    ],
  });
  return new SessionStoreAdapter(
    createClient(SessionStore, transport),
    deriver,
  );
}
