import type { RefDoc } from "@/models/sheaf";
import type { DocumentState, WorkspaceCopy } from "./copy";
import { sha256Hex } from "./pack";
import { DownloadError, type Remote, StalePackListError } from "./remote";

// Bringing a copy up to date, as the sandbox worker's mirror does (docs/design/workbench-workspace.md,
// "The browser keeps its own copy of the repository"): read the ref document, learn the sizes of the
// packs the copy lacks, download and verify and index each, then flush and set the refs to exactly
// what the document says, and delete the packs it no longer lists. Refs move only at the end, so a
// hydration cut short leaves the packs it indexed and the next one asks only for the rest.

/** How often a hydration reads the ref document again after finding its pack list stale. */
const MAX_DOCUMENT_READS = 4;
/** How often one pack is downloaded before the hydration fails. Only a `DownloadError` is tried
 *  again: a pack that is not there sends the hydration back to the document, and a denied caller
 *  ends it. */
const MAX_DOWNLOAD_ATTEMPTS = 3;

/** The document state a copy was brought to; what a publish is built against. */
export type Hydrated = DocumentState;

/** Decides whether a copy may grow to a size, before any byte of the growth is downloaded. */
export interface Admission {
  /** Raises when a copy of `bytes` is refused; may make room first, by evicting other copies. */
  admit(bytes: number): Promise<void>;
}

/** The ref document kept changing under a hydration, or its packs could not be downloaded. */
export class HydrationError extends Error {
  constructor(message: string, options?: ErrorOptions) {
    super(message, options);
    this.name = "HydrationError";
  }
}

/** Bring `copy` to the repository's current ref document. Raises `WorkspaceDamagedError` from the
 *  first read or listing that finds the repository damaged, with nothing read or listed again, and
 *  `DownloadDeniedError` from the first download the pack route denies, with nothing asked again.
 *  On any failure the copy's cache is replaced, since an index read during the failed attempt may
 *  be one that attempt left bad. */
export async function hydrate(
  copy: WorkspaceCopy,
  remote: Remote,
  admission: Admission,
): Promise<Hydrated> {
  try {
    for (let read = 1; read <= MAX_DOCUMENT_READS; read += 1) {
      const snapshot = await remote.readRefDoc();
      const document = snapshot.document;
      if (document === undefined) {
        if (snapshot.generation !== BigInt(0)) {
          throw new HydrationError(
            `a repository with no document at generation ${snapshot.generation}`,
          );
        }
        await copy.setRefs(new Map(), snapshot.generation);
        await copy.prunePacks(new Set());
        return { generation: snapshot.generation, refs: new Map() };
      }
      const refs = documentRefs(document);
      try {
        await fetchMissing(copy, remote, admission, document.packs);
      } catch (error) {
        if (error instanceof StalePackListError) continue;
        throw error;
      }
      await copy.setRefs(refs, snapshot.generation);
      // After the refs, so no ref ever names an object only a deleted pack held.
      await copy.prunePacks(new Set(document.packs));
      return { generation: snapshot.generation, refs };
    }
    throw new HydrationError(
      `the ref document's pack list was stale on ${MAX_DOCUMENT_READS} reads in a row`,
    );
  } catch (error) {
    copy.resetCache();
    throw error;
  }
}

/** The refs a document names, each a commit id. Raises on a symbolic ref, which no writer of a
 *  sheaf repository publishes. */
export function documentRefs(document: RefDoc): Map<string, string> {
  const refs = new Map<string, string>();
  for (const [name, target] of Object.entries(document.refs)) {
    if (target.target.case !== "oid") {
      throw new HydrationError(`${name} is not a commit in the ref document`);
    }
    refs.set(name, target.target.value);
  }
  return refs;
}

/** Download and index the packs of `listed` the copy lacks. Raises `StalePackListError` when one
 *  of them is not there to fetch: the repository's listing no longer holds it, or the pack route
 *  answers that it is not found. The packs indexed before that stay. */
async function fetchMissing(
  copy: WorkspaceCopy,
  remote: Remote,
  admission: Admission,
  listed: readonly string[],
): Promise<void> {
  const have = await copy.indexedPacks();
  const missing = listed.filter((id) => !have.has(id));
  if (missing.length === 0) return;
  // A compaction's new pack is indexed beside the packs it replaced; the cache is dropped first so
  // those are not held in memory through the indexing peak.
  if (await copy.holdsUnlisted(new Set(listed))) copy.resetCache();
  const sizes = new Map<string, number>();
  for (const pack of await remote.listPacks()) {
    sizes.set(pack.packId, Number(pack.size));
  }
  const incoming: [packId: string, size: number][] = [];
  for (const packId of missing) {
    const size = sizes.get(packId);
    if (size === undefined) {
      throw new StalePackListError(
        `the repository's listing holds no pack ${packId}`,
      );
    }
    incoming.push([packId, size]);
  }
  // Measured by the packs the document lists: packs it no longer lists are deleted once the refs
  // move, so they do not count against the copy.
  await admission.admit(
    (await copy.packBytes(listed)) +
      incoming.reduce((sum, [, size]) => sum + size, 0),
  );
  for (const [packId, size] of incoming) {
    await copy.addPack(packId, await download(remote, packId, size));
  }
}

/** One pack's bytes, verified against its id. Raises as `Remote.downloadPack` does for a pack that
 *  is not there and for a denied caller, each on the first answer, and `HydrationError` once every
 *  attempt has failed another way. */
async function download(
  remote: Remote,
  packId: string,
  size: number,
): Promise<Uint8Array> {
  let lastFailure: unknown;
  for (let attempt = 1; attempt <= MAX_DOWNLOAD_ATTEMPTS; attempt += 1) {
    try {
      const bytes = await remote.downloadPack(packId, size);
      const digest = await sha256Hex(bytes);
      if (digest !== packId) {
        throw new DownloadError(
          `pack ${packId} downloaded as bytes hashing to ${digest}`,
        );
      }
      return bytes;
    } catch (error) {
      if (!(error instanceof DownloadError)) throw error;
      lastFailure = error;
    }
  }
  throw new HydrationError(
    `pack ${packId} failed to download ${MAX_DOWNLOAD_ATTEMPTS} times`,
    { cause: lastFailure },
  );
}
