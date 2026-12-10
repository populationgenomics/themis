import type { AnthropicClient, CreatedSession } from "./client";
import { DataPlane } from "./data-plane";
import type { BearerDeriver } from "./derive";
import type { InsertAnalysisInput, Sql } from "./sql";

/** The models the stand-in deployment offers, the default first. */
export const OFFERED_MODELS: readonly string[] = ["model-a", "model-b"];

/** The live data plane over stand-ins for the platform, KMS and the database. `sessions` holds the
 *  kickoff of each session a create started, and `rows` each create write, which fails with
 *  `writeFailure` where one is given. Every session is recorded as running on the default model at
 *  the level `high`, whatever its create stated. */
export function creatingDataPlane(writeFailure?: Error) {
  const sessions: string[] = [];
  const rows: InsertAnalysisInput[] = [];
  const anthropic = {
    createSession: async (kickoff: string): Promise<CreatedSession> => {
      sessions.push(kickoff);
      return {
        sessionId: `sesn_${sessions.length}`,
        modelId: OFFERED_MODELS[0],
        effortLevel: "high",
      };
    },
  } as unknown as AnthropicClient;
  const deriver: BearerDeriver = {
    deriveBearer: async (sessionId) => `bearer-of-${sessionId}`,
  };
  const sql = {
    insertAnalysis: async (input: InsertAnalysisInput) => {
      if (writeFailure !== undefined) throw writeFailure;
      rows.push(input);
      return new Date("2026-08-01T00:00:00Z");
    },
  } as unknown as Sql;
  return {
    plane: new DataPlane(anthropic, deriver, sql, OFFERED_MODELS),
    sessions,
    rows,
  };
}
