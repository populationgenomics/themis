/** The row changes that store one accepted commit of the library, in the order that the service's contract asks for. */

import { create, toBinary } from "@bufbuild/protobuf";
import type { DocumentRecord } from "@earendil-works/pi-durable";
import type { CommitState, DocumentAction } from "./commit-state";
import {
  DocumentRevision_Kind,
  type RowChange,
  RowChangeSchema,
} from "./gen/themis/rpc/session_store_pb";
import {
  addressMessage,
  type DetachedWrite,
  encodeJson,
  isCurrentOnly,
} from "./records";

type Change = NonNullable<Parameters<typeof create<typeof RowChangeSchema>>[1]>;

const change = (init: Change): RowChange => create(RowChangeSchema, init);

function tableChange(write: DetachedWrite, seq: number): RowChange | undefined {
  switch (write.type) {
    case "conversation":
      return change({
        change: {
          case: "insertConversation",
          value: {
            id: BigInt(write.id),
            owner:
              write.owner === undefined
                ? undefined
                : {
                    conversationId: BigInt(write.owner.conversationId),
                    taskId: BigInt(write.owner.taskId),
                  },
            record: write.record,
          },
        },
      });
    case "entry":
      return change({
        change: {
          case: "insertEntry",
          value: {
            id: BigInt(write.id),
            conversationId: BigInt(write.conversationId),
            head: write.head === undefined ? undefined : BigInt(write.head),
            commitSeq: BigInt(seq),
            record: write.record,
          },
        },
      });
    case "task":
      return change({
        change: {
          case: "upsertTask",
          value: {
            id: BigInt(write.id),
            conversationId: BigInt(write.conversationId),
            kind: write.kind,
            status: write.status,
            abortRequested: write.abortRequested,
            background: write.background,
            record: write.record,
          },
        },
      });
    case "submission":
      return change({
        change: {
          case: "upsertSubmission",
          value: {
            id: BigInt(write.id),
            conversationId: BigInt(write.conversationId),
            requestId: write.requestId,
            status: write.status,
            record: write.record,
          },
        },
      });
    default:
      return undefined;
  }
}

/**
 * The changes of one commit that `state` has accepted and applied at `seq`, with every copy resolved
 * to its content.
 *
 * The documents follow the table rows in three passes. Retirements come before insertions, because
 * the service checks after each change that an address holds one live document, and a commit may
 * retire the document at an address and create its successor. Revisions come last, when every
 * document row that they refer to is in place.
 */
export function rowChanges(
  writes: readonly DetachedWrite[],
  actions: ReadonlyMap<number, DocumentAction>,
  seq: number,
  state: CommitState,
): RowChange[] {
  const changes: RowChange[] = [];
  for (const write of writes) {
    const row = tableChange(write, seq);
    if (row !== undefined) changes.push(row);
  }
  const records = new Map<number, DocumentRecord>();
  for (const id of actions.keys()) records.set(id, state.document(id));
  const recordOf = (id: number): DocumentRecord =>
    records.get(id) as DocumentRecord;

  for (const [id, action] of actions) {
    if (!action.retire || action.create !== undefined) continue;
    changes.push(
      change({
        change: {
          case: "retireDocument",
          value: {
            id: BigInt(id),
            retiredSeq: BigInt(seq),
            record: encodeJson(recordOf(id)),
          },
        },
      }),
    );
  }
  for (const [id, action] of actions) {
    if (action.create === undefined) continue;
    const record = recordOf(id);
    changes.push(
      change({
        change: {
          case: "insertDocument",
          value: {
            id: BigInt(id),
            address: addressMessage(record),
            createdSeq: BigInt(seq),
            retiredSeq: action.retire ? BigInt(seq) : undefined,
            record: encodeJson(record),
          },
        },
      }),
    );
  }
  for (const [id, action] of actions) {
    const currentOnly = isCurrentOnly(recordOf(id));
    const stored = action.create === undefined;
    const content = action.content;
    // A document without history keeps the revisions since its newest base, and none once retired.
    const dropsStored =
      currentOnly && stored && (action.retire || content?.kind === "base");
    if (dropsStored) {
      changes.push(
        change({
          change: { case: "deleteDocumentRevisions", value: BigInt(id) },
        }),
      );
    }
    if (content === undefined || (currentOnly && action.retire)) continue;
    changes.push(
      change({
        change: {
          case: "insertDocumentRevision",
          value: {
            documentId: BigInt(id),
            revision: {
              seq: BigInt(seq),
              kind:
                content.kind === "base"
                  ? DocumentRevision_Kind.BASE
                  : DocumentRevision_Kind.DELTA,
              version: content.version,
              content: content.json,
            },
          },
        },
      }),
    );
  }
  return changes;
}

/** The encoded size of the changes. Their commit request adds a tag and a length to each, and its three counters. */
export function encodedSize(changes: readonly RowChange[]): number {
  let bytes = 0;
  for (const row of changes) bytes += toBinary(RowChangeSchema, row).byteLength;
  return bytes;
}
