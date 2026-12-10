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
import { CallerClaimSchema } from "@/gen/themis/rpc/auth_pb";
import { CallingAs } from "@/gen/themis/rpc/sandbox_options_pb";
import {
  SHEAF_DEADLINES_MS,
  type SheafDeadlines,
} from "@/lib/workspace-deadlines";
import { PACK_ID } from "@/lib/workspace-packs";
import {
  type ListPacksResponse,
  type PackChunk,
  type PublishIntent,
  type PublishRequestSchema,
  type PublishResponse,
  type RefDocSnapshot,
  Sheaf,
} from "@/models/sheaf";
import type { Analysis } from "@/models/workbench";
import {
  ResourceNotFoundError,
  WorkspaceDamagedError,
  WorkspacePublishError,
  type WorkspacePublishFailure,
  WorkspaceUnavailableError,
} from "../../errors";
import type { WorkspaceRepository } from "../../ports";
import { tracingInterceptor } from "../../tracing/connect";
import type { SheafConfig } from "./config";
import type { BearerDeriver } from "./derive";
import { idTokenInterceptor } from "./id-token";

// The live workspace repository: the sheaf service over gRPC, called as the web tier. Each call
// presents the web tier's own ID token and names the Analysis through a self claim carrying a session
// bearer derived from the analysis row (docs/design/rpc-authorization.md), so the service opens that
// Analysis's repository and no other.

/** The metadata key the claim rides on (`themis/clients/auth/claim.py`, `CLAIM_METADATA`). */
export const CLAIM_METADATA = "x-themis-claim-bin";

/** Under gRPC's 4 MiB default per-message limit, with margin, as the sandbox worker chunks. */
export const PUBLISH_CHUNK_BYTES = 1 << 20;

/** The sheaf codes a publish passes to the browser as themselves, by what each means. */
const PUBLISH_FAILURES: ReadonlyMap<Code, WorkspacePublishFailure> = new Map([
  [Code.Aborted, "raceLost"],
  [Code.FailedPrecondition, "branchMoved"],
  [Code.ResourceExhausted, "overCeiling"],
  [Code.InvalidArgument, "malformed"],
]);

type PublishRequestInit = MessageInitShape<typeof PublishRequestSchema>;

/** The Publish stream for one intent: the intent, then each pack's bytes in order, in chunks under
 *  the message limit. A generator, so a chunk is cut only as the transport draws it and a stream the
 *  service answers early stops being drawn. */
export async function* publishStream(
  intent: PublishIntent,
  packs: readonly Uint8Array[],
): AsyncGenerator<PublishRequestInit> {
  yield { message: { case: "intent", value: intent } };
  for (const [pack, bytes] of packs.entries()) {
    for (let start = 0; start < bytes.length; start += PUBLISH_CHUNK_BYTES) {
      yield {
        message: {
          case: "chunk",
          value: {
            pack,
            content: bytes.subarray(start, start + PUBLISH_CHUNK_BYTES),
          },
        },
      };
    }
  }
}

export class LiveWorkspace implements WorkspaceRepository {
  constructor(
    private readonly client: Client<typeof Sheaf>,
    private readonly deriver: BearerDeriver,
    private readonly deadlines: SheafDeadlines,
  ) {}

  async readRefDoc(
    analysis: Analysis,
    signal: AbortSignal,
  ): Promise<RefDocSnapshot> {
    const options = await this.callingFor(
      analysis,
      this.deadlines.readRefDoc,
      signal,
    );
    try {
      return await this.client.readRefDoc({}, options);
    } catch (error) {
      throw damageTyped(analysis, error);
    }
  }

  async publish(
    analysis: Analysis,
    intent: PublishIntent,
    packs: readonly Uint8Array[],
  ): Promise<PublishResponse> {
    const options = await this.callingFor(analysis, this.deadlines.publish);
    try {
      return await this.client.publish(publishStream(intent, packs), options);
    } catch (error) {
      if (error instanceof ConnectError) {
        const failure = PUBLISH_FAILURES.get(error.code);
        if (failure !== undefined) {
          throw new WorkspacePublishError(failure, error.rawMessage);
        }
      }
      throw damageTyped(analysis, error);
    }
  }

  async listPacks(
    analysis: Analysis,
    signal: AbortSignal,
  ): Promise<ListPacksResponse> {
    const options = await this.callingFor(
      analysis,
      this.deadlines.listPacks,
      signal,
    );
    try {
      return await this.client.listPacks({}, options);
    } catch (error) {
      throw damageTyped(analysis, error);
    }
  }

  async readPack(
    analysis: Analysis,
    packId: string,
    signal: AbortSignal,
  ): Promise<ReadableStream<Uint8Array>> {
    if (!PACK_ID.test(packId)) {
      throw new ResourceNotFoundError(
        `${analysis.id}: ${JSON.stringify(packId)} is not a pack id`,
      );
    }
    // The client's stream cannot be returned early, so a reader that goes away cancels the call
    // through its signal.
    const reader = new AbortController();
    // Awaited before the stream exists, so a pack the repository does not hold is raised as one,
    // where a failure met after the stream is handed on can only error it.
    let chunks: AsyncIterator<PackChunk>;
    let first: IteratorResult<PackChunk>;
    try {
      const options = await this.callingFor(
        analysis,
        this.deadlines.fetchPack,
        AbortSignal.any([signal, reader.signal]),
      );
      chunks = this.client
        .fetchPack({ packId }, options)
        [Symbol.asyncIterator]();
      first = await chunks.next();
    } catch (error) {
      if (
        !signal.aborted &&
        error instanceof ConnectError &&
        error.code === Code.NotFound
      ) {
        throw new ResourceNotFoundError(`${analysis.id}: no pack ${packId}`);
      }
      throw unfetched(analysis, packId, error, signal);
    }
    const bytes = contents(first, chunks);
    return new ReadableStream<Uint8Array>({
      async pull(controller) {
        const next = await bytes.next().catch((error: unknown) => {
          throw unfetched(analysis, packId, error, signal);
        });
        if (next.done) controller.close();
        else controller.enqueue(next.value);
      },
      cancel: () => reader.abort(),
    });
  }

  /** The call options naming `analysis` to the service: a self claim carrying its session bearer,
   *  and what is left of the call's `timeoutMs` once the bearer is derived, so the derivation and
   *  the rpc share one deadline and one request. */
  private async callingFor(
    analysis: Analysis,
    timeoutMs: number,
    signal?: AbortSignal,
  ): Promise<CallOptions> {
    const deadline = Date.now() + timeoutMs;
    const sessionToken = await beforeDeadline(
      this.deriver.deriveBearer(analysis.sessionId),
      deadline,
      signal,
    );
    const claim = create(CallerClaimSchema, {
      callingAs: CallingAs.SELF,
      sessionToken,
    });
    return {
      headers: {
        [CLAIM_METADATA]: encodeBinaryHeader(claim, CallerClaimSchema),
      },
      signal,
      timeoutMs: remainingMs(deadline),
    };
  }
}

/** The bytes of a `FetchPack` stream from its `first` message on, one chunk at a time. */
async function* contents(
  first: IteratorResult<PackChunk>,
  rest: AsyncIterator<PackChunk>,
): AsyncGenerator<Uint8Array> {
  for (let next = first; !next.done; next = await rest.next()) {
    yield next.value.content;
  }
}

/** A failure of `FetchPack` for `packId` of `analysis` as the port's error: an answer of the
 *  service is `WorkspaceUnavailableError` with the answer's status code, and holds nothing else of
 *  the transport's error. A call the caller abandoned, and an error that is no answer of the
 *  service, propagate as raised. */
function unfetched(
  analysis: Analysis,
  packId: string,
  error: unknown,
  signal: AbortSignal,
): unknown {
  if (signal.aborted || !(error instanceof ConnectError)) return error;
  const code = Code[error.code];
  return new WorkspaceUnavailableError(
    `${analysis.id}: FetchPack of pack ${packId} was answered ${code}`,
    code,
  );
}

/** The damage the service's `DataLoss` reports about `analysis`'s repository; any other failure as
 *  it was raised. */
function damageTyped(analysis: Analysis, error: unknown): unknown {
  return error instanceof ConnectError && error.code === Code.DataLoss
    ? new WorkspaceDamagedError(`${analysis.id}: ${error.rawMessage}`)
    : error;
}

/** The milliseconds left before `deadline`, raising `DeadlineExceeded` when none are. */
function remainingMs(deadline: number): number {
  const left = deadline - Date.now();
  if (left <= 0) {
    throw new ConnectError("the call's deadline passed", Code.DeadlineExceeded);
  }
  return left;
}

/** `work`, or `DeadlineExceeded` at `deadline`, or `Canceled` when `signal` aborts — the codes the
 *  rpc itself answers with for either. The work is not stopped, only no longer waited on. */
async function beforeDeadline<T>(
  work: Promise<T>,
  deadline: number,
  signal: AbortSignal | undefined,
): Promise<T> {
  if (signal?.aborted) {
    throw new ConnectError("the request was cancelled", Code.Canceled);
  }
  let timer: ReturnType<typeof setTimeout> | undefined;
  let onAbort: (() => void) | undefined;
  const stop = new Promise<never>((_, reject) => {
    timer = setTimeout(
      () =>
        reject(
          new ConnectError("the call's deadline passed", Code.DeadlineExceeded),
        ),
      remainingMs(deadline),
    );
    onAbort = () =>
      reject(new ConnectError("the request was cancelled", Code.Canceled));
    signal?.addEventListener("abort", onAbort, { once: true });
  });
  try {
    return await Promise.race([work, stop]);
  } finally {
    clearTimeout(timer);
    if (onAbort !== undefined) signal?.removeEventListener("abort", onAbort);
  }
}

/** The live workspace repository over the sheaf service `config` names. */
export function createWorkspace(
  config: SheafConfig,
  deriver: BearerDeriver,
): WorkspaceRepository {
  const transport = createGrpcTransport({
    baseUrl: config.sheafUrl,
    interceptors: [tracingInterceptor, idTokenInterceptor(config.sheafUrl)],
  });
  return new LiveWorkspace(
    createClient(Sheaf, transport),
    deriver,
    SHEAF_DEADLINES_MS,
  );
}
