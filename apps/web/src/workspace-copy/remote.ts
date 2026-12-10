import type {
  PackDescriptor,
  PublishIntent,
  RefDocSnapshot,
} from "@/models/sheaf";
import { WORKSPACE_DAMAGED } from "./protocol";

// What the copy needs from the outside, for one Analysis: the three Workbench rpcs that relay the
// sheaf service, and a download of one pack from the workbench's pack route. The SharedWorker
// implements it over Connect and `fetch`; tests implement it over the fixture store.

/** Each relayed call raises `WorkspaceDamagedError` when the service reports the repository
 *  damaged. */
export interface Remote {
  readRefDoc(): Promise<RefDocSnapshot>;
  /** Every pack the current document lists, with its size. The document may have been replaced
   *  since the copy read it, so a pack the copy's read lists can be absent here. */
  listPacks(): Promise<PackDescriptor[]>;
  /** The `size` bytes of one pack, as the listing declared them. Raises `StalePackListError` when
   *  the route holds no such pack for the caller, `DownloadDeniedError` when it denies the caller,
   *  and `DownloadError` on any other failure, a body of any other length included. */
  downloadPack(packId: string, size: number): Promise<Uint8Array>;
  /** Publish one commit's pack. Raises `PublishRefusedError` for the four refusals the relay passes
   *  through, `PublishFaultError` when the outcome is unknown (the response was lost, or the service
   *  faulted), and anything else as it came. */
  publish(intent: PublishIntent, pack: Uint8Array): Promise<bigint>;
}

/** The repository is damaged: its stored document does not parse, or a pack it lists is not held.
 *  No call clears it, so nothing that meets it is tried again. */
export class WorkspaceDamagedError extends Error {
  constructor(message: string) {
    super(message);
    this.name = WORKSPACE_DAMAGED;
  }
}

/** A pack the copy's read of the ref document lists is not there to fetch: missing from the
 *  listing, or answered "not found" by the pack route. The read no longer describes the
 *  repository, so the document is read again. */
export class StalePackListError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "StalePackListError";
  }
}

/** The pack route denied the caller, with a 401 or a 403. Asking again is denied again, so nothing
 *  that meets it is tried again. */
export class DownloadDeniedError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "DownloadDeniedError";
  }
}

/** A download that failed in a way another attempt can clear. */
export class DownloadError extends Error {
  constructor(message: string, options?: ErrorOptions) {
    super(message, options);
    this.name = "DownloadError";
  }
}

/** The four refusals of a publish the browser acts on, each as the design names its response. */
export type PublishRefusal =
  | "raceLost"
  | "branchMoved"
  | "overCeiling"
  | "malformed";

export class PublishRefusedError extends Error {
  constructor(
    readonly refusal: PublishRefusal,
    message: string,
  ) {
    super(message);
    this.name = "PublishRefusedError";
  }
}

/** A publish whose outcome is unknown: sending the identical intent again is safe, since the service
 *  answers a publish that already landed with success. */
export class PublishFaultError extends Error {
  constructor(message: string, options?: ErrorOptions) {
    super(message, options);
    this.name = "PublishFaultError";
  }
}
