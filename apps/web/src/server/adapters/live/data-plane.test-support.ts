import type { AnthropicClient } from "./client";
import { DataPlane } from "./data-plane";
import type { BearerDeriver } from "./derive";
import type { InsertAnalysisInput, Sql } from "./sql";

/** The live data plane over stand-ins for the platform, KMS and the database. `sessions` holds the
 *  kickoff of each session a create started, and `rows` each create write, which fails with
 *  `writeFailure` where one is given. */
export function creatingDataPlane(writeFailure?: Error) {
  const sessions: string[] = [];
  const rows: InsertAnalysisInput[] = [];
  const anthropic = {
    createSession: async (kickoff: string) => {
      sessions.push(kickoff);
      return `sesn_${sessions.length}`;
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
  return { plane: new DataPlane(anthropic, deriver, sql), sessions, rows };
}
