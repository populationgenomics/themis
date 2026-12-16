/**
 * The mapping between Pi Durable's records and the rows of the session store.
 *
 * A record crosses as the JSON text of the whole record, so every field that Pi stores comes back,
 * trace carriers, links and timestamps included. The typed fields beside the text repeat what the
 * service filters and orders by. They are derived from the record here and never read back.
 */

import { create } from "@bufbuild/protobuf";
import type {
  ConversationRecord,
  DocumentAddress,
  DocumentCreate,
  DocumentPoint,
  DocumentRecord,
  EntryRecord,
  ScanOrder,
  StorageWrite,
  SubmissionRecord,
  TaskRecord,
} from "@earendil-works/pi-durable";
import {
  type DocumentAddress as DocumentAddressMessage,
  DocumentAddressSchema,
  type DocumentScope as DocumentScopeMessage,
  DocumentScopeSchema,
  RecordKind,
  ScanOrder as ScanOrderMessage,
} from "./gen/themis/rpc/session_store_pb";

export type RecordTable =
  | "conversation"
  | "entry"
  | "task"
  | "submission"
  | "document";

export type EncodedContent = {
  readonly kind: "base" | "delta";
  readonly version: number;
  /** JSON text: the value of a base, or the operations of a delta. */
  readonly json: string;
};

/**
 * One write with nothing left that its caller could still change: every payload is JSON text
 * already, and a document's small record is a copy.
 */
export type DetachedWrite =
  | {
      readonly type: "conversation";
      readonly id: number;
      readonly owner?: {
        readonly conversationId: number;
        readonly taskId: number;
      };
      readonly record: string;
    }
  | {
      readonly type: "entry";
      readonly id: number;
      readonly conversationId: number;
      readonly head?: number;
      readonly record: string;
    }
  | {
      readonly type: "task";
      readonly id: number;
      readonly conversationId: number;
      readonly kind: string;
      readonly status: string;
      readonly abortRequested: boolean;
      readonly background: boolean;
      readonly record: string;
    }
  | {
      readonly type: "submission";
      readonly id: number;
      readonly conversationId: number;
      readonly requestId?: string;
      readonly status: string;
      readonly record: string;
    }
  | {
      readonly type: "document.create";
      readonly record: DocumentCreate;
      readonly content: EncodedContent;
    }
  | {
      readonly type: "document.copy";
      readonly record: DocumentCreate;
      readonly source: { readonly id: number; readonly at: DocumentPoint };
    }
  | {
      readonly type: "document.change";
      readonly id: number;
      readonly content: EncodedContent;
    }
  | { readonly type: "document.retire"; readonly id: number };

export const encodeJson = (value: unknown): string =>
  JSON.stringify(value) as string;

export const parseJson = <T>(text: string): T => JSON.parse(text) as T;

function encodeContent(
  content: Extract<StorageWrite, { type: "document.change" }>["content"],
): EncodedContent {
  return {
    kind: content.kind,
    version: content.version,
    json: encodeJson(content.kind === "base" ? content.value : content.ops),
  };
}

export function detachWrite(write: StorageWrite): DetachedWrite {
  switch (write.type) {
    case "conversation": {
      const value: ConversationRecord = write.value;
      return {
        type: "conversation",
        id: value.id,
        owner:
          value.owner === undefined
            ? undefined
            : {
                conversationId: value.owner.conversationId,
                taskId: value.owner.taskId,
              },
        record: encodeJson(value),
      };
    }
    case "entry": {
      const value: EntryRecord = write.value;
      return {
        type: "entry",
        id: value.id,
        conversationId: value.conversationId,
        head: value.head,
        record: encodeJson(value),
      };
    }
    case "task": {
      const value: TaskRecord<unknown, unknown, unknown> = write.value;
      return {
        type: "task",
        id: value.id,
        conversationId: value.conversationId,
        kind: value.kind,
        status: value.state.status,
        abortRequested: value.abortRequested,
        background: value.background,
        record: encodeJson(value),
      };
    }
    case "submission": {
      const value: SubmissionRecord = write.value;
      return {
        type: "submission",
        id: value.id,
        conversationId: value.conversationId,
        requestId: value.requestId,
        status: value.status,
        record: encodeJson(value),
      };
    }
    case "document.create":
      return {
        type: "document.create",
        record: parseJson<DocumentCreate>(encodeJson(write.record)),
        content: encodeContent(write.content),
      };
    case "document.copy":
      return {
        type: "document.copy",
        record: parseJson<DocumentCreate>(encodeJson(write.record)),
        source: { id: write.source.id, at: write.source.at },
      };
    case "document.change":
      return {
        type: "document.change",
        id: write.id,
        content: encodeContent(write.content),
      };
    case "document.retire":
      return { type: "document.retire", id: write.id };
  }
}

export function scopeMessage(
  scope: DocumentRecord["scope"],
): DocumentScopeMessage {
  switch (scope.kind) {
    case "session":
      return create(DocumentScopeSchema, {
        scope: { case: "session", value: {} },
      });
    case "conversation":
      return create(DocumentScopeSchema, {
        scope: {
          case: "conversationId",
          value: BigInt(scope.conversationId),
        },
      });
    case "task":
      return create(DocumentScopeSchema, {
        scope: { case: "taskId", value: BigInt(scope.taskId) },
      });
  }
}

export function addressMessage(
  address: DocumentAddress | DocumentCreate | DocumentRecord,
): DocumentAddressMessage {
  return create(DocumentAddressSchema, {
    kind: address.kind,
    scope: scopeMessage(address.scope),
    key: address.key,
  });
}

/** One string for each document address, the same for an address in Pi's shape and in a message. */
export function addressKey(
  address: DocumentAddress | DocumentCreate | DocumentRecord,
): string {
  const owner =
    address.scope.kind === "session"
      ? 0
      : address.scope.kind === "conversation"
        ? address.scope.conversationId
        : address.scope.taskId;
  return JSON.stringify([
    address.kind,
    address.scope.kind,
    owner,
    address.key === undefined ? 0 : 1,
    address.key ?? "",
  ]);
}

export function addressMessageKey(address: DocumentAddressMessage): string {
  const scope = address.scope?.scope;
  if (scope === undefined || scope.case === undefined) {
    throw new TypeError("A document address without a scope");
  }
  const kind =
    scope.case === "session"
      ? "session"
      : scope.case === "conversationId"
        ? "conversation"
        : "task";
  const owner = scope.case === "session" ? 0 : Number(scope.value);
  return JSON.stringify([
    address.kind,
    kind,
    owner,
    address.key === undefined ? 0 : 1,
    address.key ?? "",
  ]);
}

export function tableOfKind(kind: RecordKind): RecordTable {
  switch (kind) {
    case RecordKind.CONVERSATION:
      return "conversation";
    case RecordKind.ENTRY:
      return "entry";
    case RecordKind.TASK:
      return "task";
    case RecordKind.SUBMISSION:
      return "submission";
    case RecordKind.DOCUMENT:
      return "document";
    default:
      throw new TypeError(`A record kind outside the contract: ${kind}`);
  }
}

export function orderMessage(order: ScanOrder): ScanOrderMessage {
  return order === "ascending"
    ? ScanOrderMessage.ASCENDING
    : ScanOrderMessage.DESCENDING;
}

/** A document keeps only its current state unless it belongs to a conversation and is rewindable. */
export const isCurrentOnly = (
  record: DocumentRecord | DocumentCreate,
): boolean =>
  record.scope.kind !== "conversation" || record.history === "latest";

export const isAliveAt = (
  record: DocumentRecord,
  at: DocumentPoint,
): boolean => {
  if (at === "current") return record.retiredAt === undefined;
  return (
    record.createdAt <= at &&
    (record.retiredAt === undefined || at < record.retiredAt)
  );
};
