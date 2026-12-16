/**
 * The read side for the web tier: one reply of `ReadTranscript` as Pi Durable's records and
 * current document values.
 *
 * The web tier polls. Entries and child conversations never change, so a poll reads them from a
 * cursor. A document changes all the time, so the caller keeps what it has replayed and tells the
 * service up to which sequence number it holds each one. The reply then carries only the deltas
 * after that number, or a new base, and `replayTranscript` brings the held values up to date.
 *
 * The rows of a reply were written by a harness, and the service stores what a harness sends, so
 * they are untrusted input here. A row that does not parse or replay throws, which fails the one
 * poll that read it.
 *
 * This module loads the delta functions of `@earendil-works/chord` and nothing else of Pi at run
 * time.
 */

import type { MessageInitShape } from "@bufbuild/protobuf";
import type {
  ConversationRecord,
  DocumentAddress,
  DocumentRecord,
  EntryRecord,
  JsonObject,
  Seq,
  SubmissionRecord,
  TaskRecord,
} from "@earendil-works/pi-durable";
import { baseValue, replayOwned, replayShared } from "./documents";
import { MalformedReply, StorageFormatTooNew } from "./errors";
import { STORAGE_FORMAT } from "./format";
import type {
  DocumentState,
  ReadTranscriptRequest_DocumentReadSchema,
  ReadTranscriptResponse,
} from "./gen/themis/rpc/session_store_pb";
import { addressKey, addressMessage, parseJson } from "./records";

export type {
  AssistantMessage,
  ToolResultMessage,
  UserMessage,
} from "@earendil-works/pi-ai";
export type {
  ConversationId,
  ConversationRecord,
  DocumentAddress,
  EntryId,
  EntryRecord,
  InboxState,
  JsonObject,
  LiveState,
} from "@earendil-works/pi-durable";
export { MalformedReply, StorageFormatTooNew } from "./errors";
export { STORAGE_FORMAT } from "./format";

/** A document's content as a reader holds it between polls. */
export type HeldDocument = {
  readonly record: DocumentRecord;
  /** The definition version of `value`. */
  readonly version: number;
  /** The sequence number of the last revision that was replayed into `value`. */
  readonly seq: Seq;
  /** The current value. A later replay shares its unchanged parts, so a holder never changes it. */
  readonly value: JsonObject;
};

/** Held documents by address (`documentAddressKey`). */
export type HeldDocuments = ReadonlyMap<string, HeldDocument>;

/** A task record of any definition, as it is stored. */
export type StoredTask = TaskRecord<unknown, unknown, unknown>;

export type Transcript = {
  /** The entries behind the request's cursor, oldest first. */
  readonly entries: readonly EntryRecord[];
  /** The child conversations behind the request's cursor, oldest first. */
  readonly children: readonly ConversationRecord[];
  /**
   * The conversation's submissions behind the request's cursor, oldest first, each as it is stored
   * now. Empty when the request asked for none. Pi replaces a submission's record until the
   * submission settles, so a caller that needs the current state of all reads them from the start.
   */
  readonly submissions: readonly SubmissionRecord[];
  /**
   * Every task of the session with the kind and one of the statuses that the request asked for,
   * of whichever conversation, oldest first, each as it is stored now. Empty when the request
   * asked for none. No reply stops short of them.
   */
  readonly tasks: readonly StoredTask[];
  /**
   * The requested documents that exist, each with its current value, to hold for the next poll. A
   * requested address is missing when it has no document now, and when the reply had no room left
   * for a document of which the caller holds nothing.
   */
  readonly documents: HeldDocuments;
  /**
   * Whether the reply stopped short in entries, children, submissions or a document. The caller then reads
   * again with its cursors advanced and with `documents` as what it holds, and it has one
   * consistent state once a reply stops short in no part.
   */
  readonly more: boolean;
};

/** The key of a document address in `HeldDocuments`. */
export function documentAddressKey(address: DocumentAddress): string {
  return addressKey(address);
}

/**
 * The `documents` of a `ReadTranscriptRequest`: each address once, with what the caller holds of
 * it. The reply to that request is replayed over the same `held`.
 */
export function documentReads(
  addresses: readonly DocumentAddress[],
  held: HeldDocuments,
): MessageInitShape<typeof ReadTranscriptRequest_DocumentReadSchema>[] {
  const distinct = new Map<string, DocumentAddress>();
  for (const address of addresses) distinct.set(addressKey(address), address);
  return [...distinct].map(([key, address]) => {
    const document = held.get(key);
    return {
      address: addressMessage(address),
      held:
        document === undefined
          ? undefined
          : {
              documentId: BigInt(document.record.id),
              seq: BigInt(document.seq),
            },
    };
  });
}

function replayDocument(
  state: DocumentState,
  held: HeldDocuments,
): HeldDocument | undefined {
  const record = parseJson<DocumentRecord>(state.record);
  if (!Number.isSafeInteger(record?.id) || record.id < 1) {
    throw new MalformedReply("A document record without a record id");
  }
  const last = state.deltas.at(-1) ?? state.base;
  if (state.base !== undefined) {
    const { version } = state.base;
    const base = baseValue(record.id, state.base);
    if (base === null || typeof base !== "object" || Array.isArray(base)) {
      throw new MalformedReply(
        `The base of document ${record.id} is not a JSON object`,
      );
    }
    return {
      record,
      version,
      seq: Number((last ?? state.base).seq) as Seq,
      value: replayOwned(record.id, base, version, state.deltas),
    };
  }
  const prior = held.get(addressKey(record));
  if (prior === undefined || prior.record.id !== record.id) {
    if (state.deltas.length > 0) {
      throw new MalformedReply(
        `ReadTranscript returned deltas of document ${record.id} without a base, and the caller holds none`,
      );
    }
    if (!state.more) {
      throw new Error(`Document ${record.id} is missing a required base`);
    }
    return undefined;
  }
  if (last === undefined) return { ...prior, record };
  const first = state.deltas[0];
  if (first !== undefined && first.seq <= BigInt(prior.seq)) {
    throw new MalformedReply(
      `The deltas of document ${record.id} start at ${first.seq}, and the caller holds it up to ${prior.seq}: the reply answers a request that stated other held content`,
    );
  }
  return {
    record,
    version: prior.version,
    seq: Number(last.seq) as Seq,
    value: replayShared(record.id, prior.value, prior.version, state.deltas),
  };
}

/**
 * Turn one reply into records and document values. `held` is what the caller kept from earlier
 * replies and stated in the request (`documentReads`); it is left as it is. The deltas of a reply
 * continue exactly what its request stated, so a caller with two polls in flight replays each
 * reply over the `held` of its own request.
 *
 * Throws `StorageFormatTooNew` when a newer harness has written the session, before it reads any
 * row.
 */
export function replayTranscript(
  reply: ReadTranscriptResponse,
  held: HeldDocuments,
): Transcript {
  if (reply.storageFormat > STORAGE_FORMAT) {
    throw new StorageFormatTooNew(reply.storageFormat, STORAGE_FORMAT);
  }
  const documents = new Map<string, HeldDocument>();
  for (const state of reply.documents) {
    const document = replayDocument(state, held);
    if (document !== undefined) {
      documents.set(addressKey(document.record), document);
    }
  }
  return {
    entries: reply.entries.map((row) => parseJson<EntryRecord>(row.record)),
    children: reply.children.map((record) =>
      parseJson<ConversationRecord>(record),
    ),
    submissions: reply.submissions.map((record) =>
      parseJson<SubmissionRecord>(record),
    ),
    tasks: reply.tasks.map((record) => parseJson<StoredTask>(record)),
    documents,
    more:
      reply.moreEntries ||
      reply.moreChildren ||
      reply.moreSubmissions ||
      reply.documents.some((state) => state.more),
  };
}
