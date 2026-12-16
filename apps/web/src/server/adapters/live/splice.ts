import { create } from "@bufbuild/protobuf";
import {
  type Client,
  Code,
  ConnectError,
  createClient,
} from "@connectrpc/connect";
import { createGrpcTransport } from "@connectrpc/connect-node";
import {
  Splice,
  SpliceAi2NotScored_Reason,
  type SpliceAi2Outcome,
  SpliceAi2OutcomeSchema,
} from "@/models/splice";
import { SpliceDeadlineError, SpliceUnavailableError } from "../../errors";
import type { SplicePort } from "../../ports";
import { tracingInterceptor } from "../../tracing/connect";
import type { SpliceConfig } from "./config";
import { idTokenInterceptor } from "./id-token";

// SpliceAI2's scores for a variant, as the evidence service's Splice.PredictSpliceAi2 answers them.
// The web tier calls as itself, with its own ID token and no session: the rpc admits the web tier
// and reads no session (docs/design/splice-lookup.md). The answer is the rpc's response as it
// stands, or, for the three statuses that are statements about the variant, the reason with the
// service's own message.

/**
 * How long one call may take: past the evidence service's own deadline for a handler
 * (`_RPC_DEADLINE_S` in themis/services/evidence/serving.py), so that a slow model is the
 * service's answer and not this deadline's.
 */
export const SPLICE_DEADLINE_MS = 90_000;

/** The reason each status of the rpc stands for (workbench.proto, `SpliceAi2NotScored.Reason`). */
const NOT_SCORED: ReadonlyMap<Code, SpliceAi2NotScored_Reason> = new Map([
  [Code.InvalidArgument, SpliceAi2NotScored_Reason.VARIANT_INVALID],
  [Code.FailedPrecondition, SpliceAi2NotScored_Reason.POSITION_NOT_SERVED],
  [Code.NotFound, SpliceAi2NotScored_Reason.POSITION_NOT_SCORABLE],
]);

export class LiveSplice implements SplicePort {
  constructor(
    private readonly client: Client<typeof Splice>,
    private readonly deadlineMs: number = SPLICE_DEADLINE_MS,
  ) {}

  async predictSpliceAi2(
    variant: string,
    signal: AbortSignal,
  ): Promise<SpliceAi2Outcome> {
    try {
      const scores = await this.client.predictSpliceAi2(
        { variant },
        { signal, timeoutMs: this.deadlineMs },
      );
      return create(SpliceAi2OutcomeSchema, {
        outcome: { case: "scores", value: scores },
      });
    } catch (error) {
      return notScored(error, signal);
    }
  }
}

/** The service's refusal as the Workbench's answer or the port's typed error, by its status alone.
 *  A call the caller abandoned, and every status the contract does not give this rpc, is thrown as
 *  raised. */
function notScored(error: unknown, signal: AbortSignal): SpliceAi2Outcome {
  if (signal.aborted || !(error instanceof ConnectError)) throw error;
  const reason = NOT_SCORED.get(error.code);
  if (reason !== undefined) {
    if (error.rawMessage === "") {
      // The page shows the service's message, and the Workbench's contract requires one.
      throw new Error(
        `the evidence service refused a variant with status ${Code[error.code]} and no message`,
        { cause: error },
      );
    }
    return create(SpliceAi2OutcomeSchema, {
      outcome: {
        case: "notScored",
        value: { reason, detail: error.rawMessage },
      },
    });
  }
  switch (error.code) {
    case Code.Unavailable:
      throw new SpliceUnavailableError(error.rawMessage, { cause: error });
    case Code.DeadlineExceeded:
      throw new SpliceDeadlineError(error.rawMessage, { cause: error });
    default:
      throw error;
  }
}

/** The splice port over the evidence service `config` names, calling as the web tier. */
export function createSplice(config: SpliceConfig): SplicePort {
  const transport = createGrpcTransport({
    baseUrl: config.evidenceUrl,
    interceptors: [tracingInterceptor, idTokenInterceptor(config.evidenceUrl)],
  });
  return new LiveSplice(createClient(Splice, transport));
}
