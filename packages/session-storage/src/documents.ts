/**
 * A document's value from its stored revisions: the latest base and the deltas after it, replayed
 * with the delta functions of `@earendil-works/chord`, which refuse a malformed operation and a
 * path into an object's prototype.
 */

import {
  apply,
  applyImmutableBatches,
  type Op,
} from "@earendil-works/chord/delta";
import type { JsonObject } from "@earendil-works/pi-durable";
import {
  type DocumentRevision,
  DocumentRevision_Kind,
} from "./gen/themis/rpc/session_store_pb";
import { parseJson } from "./records";

function* deltaBatches(
  id: number,
  version: number,
  deltas: readonly DocumentRevision[],
): Generator<readonly Op[]> {
  for (const delta of deltas) {
    if (
      delta.kind !== DocumentRevision_Kind.DELTA ||
      delta.version !== version
    ) {
      throw new Error(
        `Document ${id} crosses a stored version boundary without a base`,
      );
    }
    yield parseJson<readonly Op[]>(delta.content);
  }
}

/** The value of a base revision. */
export function baseValue(id: number, base: DocumentRevision): JsonObject {
  if (base.kind !== DocumentRevision_Kind.BASE) {
    throw new Error(`Document ${id} is missing a required base`);
  }
  return parseJson<JsonObject>(base.content);
}

/** Replays `deltas` over a value that nobody else holds, and changes it in place. */
export function replayOwned(
  id: number,
  value: JsonObject,
  version: number,
  deltas: readonly DocumentRevision[],
): JsonObject {
  let current = value;
  for (const ops of deltaBatches(id, version, deltas)) {
    current = apply(current, ops);
  }
  return current;
}

/** Replays `deltas` over a value that its holder keeps, and leaves that value as it is. */
export function replayShared(
  id: number,
  value: JsonObject,
  version: number,
  deltas: readonly DocumentRevision[],
): JsonObject {
  return applyImmutableBatches(value, deltaBatches(id, version, deltas));
}
