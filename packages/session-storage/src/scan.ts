// Where a scan starts and how its cursor continues it. Ported from Pi Durable 1.8.0
// (`packages/durable/src/storage/scan.ts`, MIT, see ../THIRD_PARTY_NOTICES.md), whose conformance
// suite asserts these rules and the wording of their errors.

import {
  type Cursor,
  type Id,
  type ScanOrder,
  StorageRequestError,
} from "@earendil-works/pi-durable";

export type ScanStart = {
  readonly order: ScanOrder;
  /** The last id that an earlier page returned. */
  readonly after: number | undefined;
};

/**
 * The order and position of a scan. A cursor continues in the order it was created with, whether
 * the query repeats that order or omits it, and a query that asks for the other order is refused.
 */
export function scanStart(
  requested: ScanOrder | undefined,
  cursor: Cursor | undefined,
  fallback: ScanOrder,
): ScanStart {
  if (
    requested !== undefined &&
    requested !== "ascending" &&
    requested !== "descending"
  ) {
    throw new StorageRequestError(`Invalid scan order: ${String(requested)}`);
  }
  if (cursor === undefined) {
    return { order: requested ?? fallback, after: undefined };
  }
  const { after, order: stored } = cursor;
  if (typeof after !== "number" || !Number.isSafeInteger(after)) {
    throw new StorageRequestError("Invalid storage cursor");
  }
  if (
    stored !== undefined &&
    stored !== "ascending" &&
    stored !== "descending"
  ) {
    throw new StorageRequestError("Invalid storage cursor");
  }
  const order = stored ?? fallback;
  if (requested !== undefined && requested !== order) {
    throw new StorageRequestError(
      `The cursor continues a ${order} scan; the query asks for ${requested}`,
    );
  }
  return { order, after };
}

/** The position behind `id` in a scan that has no order of its own to keep. */
export function cursorId(cursor: Cursor | undefined): number | undefined {
  const after = cursor?.after;
  if (after === undefined) return undefined;
  if (typeof after !== "number" || !Number.isSafeInteger(after)) {
    throw new StorageRequestError("Invalid storage cursor");
  }
  return after;
}

export function nextCursor(id: Id<string>, order: ScanOrder): Cursor {
  return { after: id, order };
}
