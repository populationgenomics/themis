import { create } from "@bufbuild/protobuf";
import type { PackDescriptor, PublishIntent } from "@/models/sheaf";
import { type Analysis, AnalysisSchema } from "@/models/workbench";
import { FixtureWorkspace } from "@/server/adapters/fixture/workspace";
import {
  isWorkspacePublishError,
  ResourceNotFoundError,
} from "@/server/errors";
import {
  DownloadError,
  PublishFaultError,
  type PublishRefusal,
  PublishRefusedError,
  type Remote,
  StalePackListError,
} from "./remote";

// A copy's remote over the offline sheaf store, which decides a publish as the service does. Each
// call is counted, and a test can make the next downloads or a publish's response go missing.

const REFUSALS: Record<string, PublishRefusal> = {
  raceLost: "raceLost",
  branchMoved: "branchMoved",
  overCeiling: "overCeiling",
  malformed: "malformed",
};

/** The BFF request a store call rides on, which never goes away here: no browser leaves. */
const NEVER = new AbortController().signal;

export interface FixtureRemote extends Remote {
  analysis: Analysis;
  store: FixtureWorkspace;
  calls: {
    readRefDoc: number;
    listPacks: number;
    /** The id of each pack a download was asked for, in order. */
    downloads: string[];
    publishes: number;
  };
  /** Fail the next `count` downloads. */
  failDownloads(count: number): void;
  /** Store the next publish and then lose its response. */
  loseNextResponse(): void;
  /** Run `hook` before the next publish reaches the store: another writer racing this one. */
  beforeNextPublish(hook: () => Promise<void>): void;
  /** Corrupt the bytes the next download returns. */
  corruptNextDownload(): void;
}

export function fixtureRemote(
  store: FixtureWorkspace,
  analysisId: string,
): FixtureRemote {
  const analysis = create(AnalysisSchema, {
    id: analysisId,
    sessionId: `sess_${analysisId}`,
  });
  const calls = {
    readRefDoc: 0,
    listPacks: 0,
    downloads: [] as string[],
    publishes: 0,
  };
  let failingDownloads = 0;
  let corrupt = false;
  let loseResponse = false;
  let hook: (() => Promise<void>) | undefined;
  return {
    analysis,
    store,
    calls,
    failDownloads: (count) => {
      failingDownloads = count;
    },
    loseNextResponse: () => {
      loseResponse = true;
    },
    beforeNextPublish: (next) => {
      hook = next;
    },
    corruptNextDownload: () => {
      corrupt = true;
    },
    async readRefDoc() {
      calls.readRefDoc += 1;
      return store.readRefDoc(analysis, NEVER);
    },
    async listPacks(): Promise<PackDescriptor[]> {
      calls.listPacks += 1;
      return (await store.listPacks(analysis, NEVER)).packs;
    },
    async downloadPack(packId: string, size: number): Promise<Uint8Array> {
      calls.downloads.push(packId);
      if (failingDownloads > 0) {
        failingDownloads -= 1;
        throw new DownloadError(`download of pack ${packId} failed`);
      }
      let pack: ReadableStream<Uint8Array>;
      try {
        pack = await store.readPack(analysis, packId, NEVER);
      } catch (error) {
        // What the pack route's "not found" is to the copy.
        if (error instanceof ResourceNotFoundError) {
          throw new StalePackListError(error.message);
        }
        throw error;
      }
      const bytes = new Uint8Array(await new Response(pack).arrayBuffer());
      if (corrupt) {
        corrupt = false;
        bytes[bytes.length - 1] ^= 0xff;
      }
      if (bytes.length !== size) {
        throw new DownloadError(
          `pack ${packId} delivered ${bytes.length} of ${size} bytes`,
        );
      }
      return bytes;
    },
    async publish(intent: PublishIntent, pack: Uint8Array): Promise<bigint> {
      calls.publishes += 1;
      if (hook !== undefined) {
        const run = hook;
        hook = undefined;
        await run();
      }
      try {
        const response = await store.publish(analysis, intent, [pack]);
        if (loseResponse) {
          loseResponse = false;
          throw new PublishFaultError("the response was lost");
        }
        return response.generation;
      } catch (error) {
        if (isWorkspacePublishError(error)) {
          throw new PublishRefusedError(REFUSALS[error.failure], error.message);
        }
        throw error;
      }
    },
  };
}

/** One pack's bytes, listed and downloaded as a copy would. */
export async function packBytes(
  remote: Remote,
  packId: string,
): Promise<Uint8Array> {
  const listed = (await remote.listPacks()).find(
    (pack) => pack.packId === packId,
  );
  if (listed === undefined) throw new Error(`no pack ${packId} is listed`);
  return remote.downloadPack(packId, Number(listed.size));
}

export { FixtureWorkspace };
