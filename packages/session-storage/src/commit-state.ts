// The checks that Pi Durable leaves to its storage, run before a commit is sent: one id space for
// all kinds of record, immutable conversations and entries, and the rules of a document's life.
// Ported from Pi Durable 1.8.0 (`packages/durable/src/storage/sqlite/commit.ts`, MIT, see
// ../THIRD_PARTY_NOTICES.md). The conformance suite asserts the wording of the refusals.

import type {
  DocumentCreate,
  DocumentPoint,
  DocumentRecord,
} from "@earendil-works/pi-durable";
import type { ReadCommitStateResponse } from "./gen/themis/rpc/session_store_pb";
import {
  addressKey,
  addressMessageKey,
  type DetachedWrite,
  type EncodedContent,
  parseJson,
  type RecordTable,
  tableOfKind,
} from "./records";

/** What one commit does to one document: its creation or copy, its new content, its retirement. */
export type DocumentAction = {
  create?: DocumentCreate;
  copy?: { readonly id: number; readonly at: DocumentPoint };
  content?: EncodedContent;
  retire: boolean;
};

/** The record id that a write claims and its table, if it claims one. */
export function claimOf(
  write: DetachedWrite,
): { readonly id: number; readonly table: RecordTable } | undefined {
  switch (write.type) {
    case "conversation":
    case "entry":
    case "task":
    case "submission":
      return { id: write.id, table: write.type };
    case "document.create":
    case "document.copy":
      return { id: write.record.id, table: "document" };
    case "document.change":
    case "document.retire":
      return undefined;
  }
}

/** One commit's writes per document. Throws when a document gets two content commands or two retirements. */
export function prepareDocumentActions(
  writes: readonly DetachedWrite[],
): Map<number, DocumentAction> {
  const actions = new Map<number, DocumentAction>();
  for (const write of writes) {
    if (
      write.type !== "document.create" &&
      write.type !== "document.copy" &&
      write.type !== "document.change" &&
      write.type !== "document.retire"
    ) {
      continue;
    }
    const id =
      write.type === "document.create" || write.type === "document.copy"
        ? write.record.id
        : write.id;
    let action = actions.get(id);
    if (action === undefined) {
      action = { retire: false };
      actions.set(id, action);
    }
    switch (write.type) {
      case "document.create":
        if (
          action.create !== undefined ||
          action.content !== undefined ||
          action.copy !== undefined
        ) {
          throw new Error(`Document ${id} has more than one content command`);
        }
        action.create = write.record;
        action.content = write.content;
        break;
      case "document.copy":
        if (
          action.create !== undefined ||
          action.content !== undefined ||
          action.copy !== undefined
        ) {
          throw new Error(`Document ${id} has more than one content command`);
        }
        action.create = write.record;
        action.copy = write.source;
        break;
      case "document.change":
        if (action.content !== undefined || action.copy !== undefined) {
          throw new Error(`Document ${id} has more than one content command`);
        }
        action.content = write.content;
        break;
      case "document.retire":
        if (action.retire) {
          throw new Error(`Document ${id} is retired more than once`);
        }
        action.retire = true;
        break;
    }
  }
  return actions;
}

/** What `ReadCommitState` is asked about for a group of commits. */
export function touchedState(batches: readonly (readonly DetachedWrite[])[]): {
  readonly ids: number[];
  readonly documentIds: number[];
  readonly addresses: (DocumentCreate | DocumentRecord)[];
} {
  const ids = new Set<number>();
  const documentIds = new Set<number>();
  const addresses = new Map<string, DocumentCreate>();
  for (const writes of batches) {
    for (const write of writes) {
      const claim = claimOf(write);
      if (claim !== undefined) ids.add(claim.id);
      switch (write.type) {
        case "document.create":
        case "document.copy":
          documentIds.add(write.record.id);
          addresses.set(addressKey(write.record), write.record);
          break;
        case "document.change":
        case "document.retire":
          documentIds.add(write.id);
          break;
        default:
          break;
      }
    }
  }
  return {
    ids: [...ids],
    documentIds: [...documentIds],
    addresses: [...addresses.values()],
  };
}

/**
 * The stored state of every id, document and address that a group of commits touches, read once
 * and then advanced in memory by each accepted commit, so that a later commit of the group is
 * checked against what the earlier ones leave.
 */
export class CommitState {
  /** The table of each taken id. */
  readonly #recordIds = new Map<number, RecordTable>();
  readonly #documents = new Map<number, DocumentRecord>();
  /** The version of each document's newest revision. */
  readonly #versions = new Map<number, number>();
  /** The document that is not retired at each address that the group creates a document at. */
  readonly #current = new Map<string, number | undefined>();

  constructor(
    stored: ReadCommitStateResponse,
    addresses: readonly (DocumentCreate | DocumentRecord)[],
  ) {
    for (const taken of stored.takenIds) {
      this.#recordIds.set(Number(taken.id), tableOfKind(taken.kind));
    }
    for (const document of stored.documents) {
      const record = parseJson<DocumentRecord>(document.record);
      this.#documents.set(record.id, record);
      if (document.latestVersion !== undefined) {
        this.#versions.set(record.id, document.latestVersion);
      }
    }
    for (const address of addresses) {
      this.#current.set(addressKey(address), undefined);
    }
    for (const current of stored.currentDocuments) {
      if (current.address === undefined) {
        throw new TypeError("A current document without its address");
      }
      this.#current.set(
        addressMessageKey(current.address),
        Number(current.documentId),
      );
    }
  }

  /** Throws the refusal of a commit that breaks one of the library's rules for a storage. */
  check(
    writes: readonly DetachedWrite[],
    actions: ReadonlyMap<number, DocumentAction>,
  ): void {
    this.#checkIds(writes);
    this.#checkDocuments(actions);
  }

  /** Advances the state past an accepted commit that is stored at `seq`. */
  apply(
    writes: readonly DetachedWrite[],
    actions: ReadonlyMap<number, DocumentAction>,
    seq: number,
  ): void {
    for (const write of writes) {
      const claim = claimOf(write);
      if (claim !== undefined) this.#recordIds.set(claim.id, claim.table);
    }
    for (const [id, action] of actions) {
      if (action.create !== undefined) {
        const record = {
          ...action.create,
          createdAt: seq,
          ...(action.retire ? { retiredAt: seq } : {}),
        } as DocumentRecord;
        this.#documents.set(id, record);
        if (!action.retire) this.#current.set(addressKey(record), id);
      } else if (action.retire) {
        const record = {
          ...this.#storedDocument(id),
          retiredAt: seq,
        } as DocumentRecord;
        this.#documents.set(id, record);
        // The commit may already have created the next document at the address.
        const key = addressKey(record);
        if (this.#current.get(key) === id) this.#current.set(key, undefined);
      }
      if (action.content !== undefined) {
        this.#versions.set(id, action.content.version);
      }
    }
  }

  /** A document's record as the accepted commits leave it. */
  document(id: number): DocumentRecord {
    return this.#storedDocument(id);
  }

  #storedDocument(id: number): DocumentRecord {
    const record = this.#documents.get(id);
    if (record === undefined) throw new Error(`Unknown document: ${id}`);
    return record;
  }

  #checkIds(writes: readonly DetachedWrite[]): void {
    const claimed = new Map<number, RecordTable>();
    for (const write of writes) {
      const claim = claimOf(write);
      if (claim === undefined) continue;
      const { id, table } = claim;
      const existing = this.#recordIds.get(id);
      const earlier = claimed.get(id);
      if (
        table === "conversation" ||
        table === "entry" ||
        table === "document"
      ) {
        if (existing !== undefined) {
          throw new Error(`ID ${id} already belongs to ${existing}`);
        }
        if (earlier !== undefined) {
          throw new Error(`ID ${id} is written more than once`);
        }
      } else {
        if (existing !== undefined && existing !== table) {
          throw new Error(`ID ${id} already belongs to ${existing}`);
        }
        if (earlier !== undefined && earlier !== table) {
          throw new Error(`ID ${id} is written as two record types`);
        }
      }
      claimed.set(id, table);
    }
  }

  #checkDocuments(actions: ReadonlyMap<number, DocumentAction>): void {
    const liveCounts = new Map<string, number>();
    for (const [id, action] of actions) {
      if (action.copy !== undefined && actions.has(action.copy.id)) {
        throw new Error(
          `Document copy ${id} source is changed in the copy batch`,
        );
      }
      const existing = this.#documents.get(id);
      if (action.create === undefined && existing === undefined) {
        throw new Error(`Unknown document: ${id}`);
      }
      if (action.create !== undefined && existing !== undefined) {
        throw new Error(`Document ${id} already exists`);
      }
      if (existing?.retiredAt !== undefined) {
        throw new Error(`Document ${id} is retired`);
      }
      if (action.content?.kind === "delta") {
        const previous = this.#versions.get(id);
        if (previous === undefined) {
          throw new Error(`Document ${id} delta has no base`);
        }
        if (previous !== action.content.version) {
          throw new Error(`Document ${id} version transition requires a base`);
        }
      }
      // A plain change leaves the number of live documents at its address as it is.
      const addressed = action.create ?? (action.retire ? existing : undefined);
      if (addressed === undefined) continue;
      const key = addressKey(addressed);
      let live = liveCounts.get(key);
      // Only the addresses of created documents were read. An address without a creation can only
      // lose a document, so its count never exceeds one.
      if (live === undefined)
        live = this.#current.get(key) === undefined ? 0 : 1;
      if (action.retire && existing !== undefined) live--;
      if (action.create !== undefined && !action.retire) live++;
      liveCounts.set(key, live);
    }
    for (const live of liveCounts.values()) {
      if (live > 1) {
        throw new Error("Document address already has a current incarnation");
      }
    }
  }
}
