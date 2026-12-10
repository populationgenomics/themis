import { create, fromBinary, toBinary } from "@bufbuild/protobuf";
import { timestampFromDate } from "@bufbuild/protobuf/wkt";
import type { Attributes } from "@opentelemetry/api";
import type { Pool, PoolClient } from "pg";
import { ClinVarMaskSchema } from "@/gen/themis/rpc/auth_pb";
import { effortOfLevel } from "@/lib/effort";
import {
  type Analysis,
  type AnalysisInputs,
  AnalysisInputsSchema,
  AnalysisSchema,
  Effort,
} from "@/models/workbench";
import type { SessionClinVarMask } from "../../clinvar-mask";
import type { SessionDataScope } from "../../data-scope";
import {
  isUndecodableAnalysisError,
  ResourceNotFoundError,
  UndecodableAnalysisError,
} from "../../errors";
import { getPool, inTransaction, type SqlConfig } from "../../pg";
import type { SessionAttributes } from "../../ports";
import { clientSpan } from "../../tracing/spans";

// Cloud SQL (Postgres) persistence for the analysis-session lifecycle, over the shared
// process-wide pool (`server/pg.ts`).
//
// The create write is one transaction over two rows: the `analyses` row and the
// `session_context` row the auth service resolves a session bearer against. The web login may
// insert a `session_context` row and may not read one, so no statement here selects from that
// table or returns from its insert. No working-document SQL: the document is the workspace
// repository's, which the browser reads from its own copy.
//
// Each read, and the create's transaction, is a span named for the method, with the connection it runs
// on acquired in a `pg.connect` span of its own: the pool hands back an idle connection, or opens one
// through the Cloud SQL connector.

const ANALYSIS_COLUMNS =
  "id, session_id, project_id, inputs, created_by, created_at, model_id, effort";

interface AnalysisRow {
  id: string;
  session_id: string;
  project_id: string;
  // The serialized AnalysisInputs; pg hands a bytea back as a Buffer.
  inputs: Buffer;
  created_by: string;
  created_at: Date;
  // NULL in a row whose writer recorded neither (migration 0023).
  model_id: string | null;
  effort: string | null;
}

/** The create write: the `analyses` row plus its `session_context` grant row. */
export interface InsertAnalysisInput {
  id: string;
  sessionId: string;
  projectId: string;
  inputs: AnalysisInputs;
  createdBy: string;
  tokenHash: string;
  session: SessionAttributes;
  /** The model the session runs on, by the provider's id. */
  modelId: string;
  /** The provider's word for the level the session runs at, or null where its record states
   *  none. */
  effortLevel: string | null;
}

/** A `session_context` row as the create writes it, by column. */
interface SessionContextRow {
  token_hash: string;
  project_id: string;
  analysis_id: string;
  scope_family_ids: string[];
  clinvar_mask: Buffer;
}

export class Sql {
  private readonly openPool: () => Promise<Pool>;
  private readonly database: string;

  constructor(source: SqlConfig | Pool) {
    if ("connectionName" in source) {
      this.openPool = () => getPool(source);
      this.database = source.database;
    } else {
      this.openPool = async () => source;
      this.database = source.options.database ?? "postgres";
    }
  }

  private async pool(): Promise<Pool> {
    return this.openPool();
  }

  private attributes(): Attributes {
    return {
      "db.system.name": "postgresql",
      "db.namespace": this.database,
    };
  }

  private async connection(): Promise<PoolClient> {
    return clientSpan("pg.connect", this.attributes(), async () =>
      (await this.pool()).connect(),
    );
  }

  /** Run one statement on a pooled connection, as a span named for `operation`. A connection a statement
   *  failed on is discarded rather than returned to the pool, as `Pool.query` does. */
  private async query<R>(
    operation: string,
    text: string,
    values: unknown[] = [],
  ): Promise<R[]> {
    return clientSpan(
      `pg.${operation}`,
      { ...this.attributes(), "db.query.text": text },
      async () => {
        const client = await this.connection();
        let failure: Error | undefined;
        try {
          const result = await client.query(text, values);
          return result.rows as R[];
        } catch (error) {
          failure = error instanceof Error ? error : new Error(String(error));
          throw error;
        } finally {
          client.release(failure);
        }
      },
    );
  }

  /** Insert the analysis and its session-context grant in one transaction, so a
   *  created session always has a resolvable bearer (or neither row exists).
   *
   *  Returns the stored `created_at`: the column is database-assigned, so the
   *  create response and every later read of the row carry the same instant. */
  async insertAnalysis(input: InsertAnalysisInput): Promise<Date> {
    return clientSpan("pg.insertAnalysis", this.attributes(), () =>
      this.insertAnalysisInTransaction(input),
    );
  }

  private async insertAnalysisInTransaction(
    input: InsertAnalysisInput,
  ): Promise<Date> {
    // Checked out through `connection()`, so the transaction's `pg.connect` span is its child.
    const connections = { connect: () => this.connection() };
    return inTransaction(connections, (client) =>
      insertAnalysisRows(client, input),
    );
  }

  /** The analysis row by id. Unknown id → a typed not-found (→ 404). A drifted
   *  column fails loud through the row mapping rather than shaping a
   *  malformed model. */
  async getAnalysis(id: string): Promise<Analysis> {
    const rows = await this.query<AnalysisRow>(
      "getAnalysis",
      `SELECT ${ANALYSIS_COLUMNS} FROM analyses WHERE id = $1`,
      [id],
    );
    const row = rows[0];
    if (row === undefined) {
      throw new ResourceNotFoundError(`analysis not found: ${id}`);
    }
    return parseAnalysis(row);
  }

  /** Analyses in the given Projects, newest first — the session switcher's source.
   *  An empty Project set yields no rows (the query is short-circuited). A drifted
   *  column in any row fails loud through the row mapping. */
  async listAnalysesIn(projectIds: readonly string[]): Promise<Analysis[]> {
    if (projectIds.length === 0) return [];
    const rows = await this.query<AnalysisRow>(
      "listAnalysesIn",
      `SELECT ${ANALYSIS_COLUMNS} FROM analyses
       WHERE project_id = ANY($1::text[]) ORDER BY created_at DESC`,
      [projectIds],
    );
    // A row whose payload will not decode costs its own entry, not the listing it sits in — `/` is the
    // entry route, and one corrupt row must not be the whole surface. It degrades to the same unset
    // oneof a scenario this build predates produces, so `lib/scenario.ts` renders it as unrecognised
    // by the case it already has. Opening that Analysis still raises: see `getAnalysis`.
    return rows.map(analysisForListing);
  }
}

/** The create write's two rows, on a connection that is inside a transaction. Returns the
 *  `analyses` row's `created_at`. */
async function insertAnalysisRows(
  client: PoolClient,
  input: InsertAnalysisInput,
): Promise<Date> {
  const analysis = await client.query<{ created_at: Date }>(
    `INSERT INTO analyses
       (id, session_id, project_id, inputs, created_by, model_id, effort)
     VALUES ($1, $2, $3, $4, $5, $6, $7)
     RETURNING created_at`,
    [
      input.id,
      input.sessionId,
      input.projectId,
      Buffer.from(toBinary(AnalysisInputsSchema, input.inputs)),
      input.createdBy,
      input.modelId,
      input.effortLevel,
    ],
  );
  const createdAt = analysis.rows[0]?.created_at;
  if (createdAt === undefined) {
    throw new Error(`analyses INSERT returned no created_at for ${input.id}`);
  }
  // The statement's columns and its values are both read off the one row, in one order.
  const row = sessionContextRow(input);
  const columns = Object.keys(row);
  const placeholders = columns.map((_, index) => `$${index + 1}`);
  await client.query(
    `INSERT INTO session_context (${columns.join(", ")})
     VALUES (${placeholders.join(", ")})`,
    Object.values(row),
  );
  return createdAt;
}

/** The `session_context` row the create writes. It states the scope and the mask as well as
 *  the session's key, so neither is left to a column default. */
function sessionContextRow(input: InsertAnalysisInput): SessionContextRow {
  return {
    token_hash: input.tokenHash,
    project_id: input.projectId,
    analysis_id: input.id,
    scope_family_ids: scopeFamilyIdsColumn(input.session.dataScope),
    clinvar_mask: clinvarMaskColumn(input.session.clinvarMask),
  };
}

/** A data scope as `session_context.scope_family_ids` holds it: its family ids, the empty list for
 *  the empty scope and never NULL. Raises on a value that states no list, which would otherwise be
 *  written as the empty scope. */
function scopeFamilyIdsColumn(scope: SessionDataScope): string[] {
  if (!Array.isArray(scope?.familyIds)) {
    throw new Error(`not a data scope: ${JSON.stringify(scope)}`);
  }
  return [...scope.familyIds];
}

/** A ClinVar mask as `session_context.clinvar_mask` holds it: the serialized `ClinVarMask` of the
 *  auth contract, which is zero bytes for the empty mask and never NULL. Raises on a value that
 *  states no two lists, which would otherwise be written as the empty mask. The error quotes none
 *  of the mask. */
function clinvarMaskColumn(mask: SessionClinVarMask): Buffer {
  if (
    !Array.isArray(mask?.smallVariants) ||
    !Array.isArray(mask?.structuralVariants)
  ) {
    throw new Error("not a ClinVar mask");
  }
  const stored = create(ClinVarMaskSchema, {
    smallVariants: mask.smallVariants.map((entry) => ({ ...entry })),
    structuralVariants: mask.structuralVariants.map((entry) => ({ ...entry })),
  });
  return Buffer.from(toBinary(ClinVarMaskSchema, stored));
}

/** An Analysis whose stored inputs did not decode, shaped so a listing can render it: the oneof is
 *  unset, which is the state `lib/scenario.ts` already names as a scenario it cannot read. */
function analysisForListing(row: AnalysisRow): Analysis {
  try {
    return parseAnalysis(row);
  } catch (e) {
    if (isUndecodableAnalysisError(e)) return unreadableAnalysis(row);
    throw e;
  }
}

function unreadableAnalysis(row: AnalysisRow): Analysis {
  return create(AnalysisSchema, {
    id: row.id,
    sessionId: row.session_id,
    projectId: row.project_id,
    inputs: create(AnalysisInputsSchema, {}),
    createdBy: row.created_by,
    createdAt: timestampFromDate(row.created_at),
    ...recordedRun(row.model_id, row.effort),
  });
}

/** The model and the effort level of an Analysis as its row records them, in the contract's terms:
 *  no model and `EFFORT_UNSPECIFIED` for a row that records neither. The column holds the level in
 *  the provider's word, whose vocabulary is open, so a word this contract does not name also reads
 *  as `EFFORT_UNSPECIFIED`. A read says nothing about such a word: the create that stores it
 *  does. */
export function recordedRun(
  modelId: string | null,
  effortLevel: string | null,
): { modelId: string | undefined; effort: Effort } {
  const effort = effortLevel === null ? undefined : effortOfLevel(effortLevel);
  return {
    modelId: modelId ?? undefined,
    effort: effort ?? Effort.UNSPECIFIED,
  };
}

function parseAnalysis(row: AnalysisRow): Analysis {
  // A scenario this build predates parses into an unset oneof — proto keeps the member it does not
  // know as an unknown field. The row is returned as it is; naming it is `lib/scenario.ts`'s job, so
  // one such Analysis costs its own row rather than the listing it appears in.
  // A decode failure carries its Project: the point-access check authorizes against it, so an
  // unreadable row answers a non-member exactly as an unknown id does.
  let inputs: AnalysisInputs;
  try {
    inputs = fromBinary(AnalysisInputsSchema, row.inputs);
  } catch (cause) {
    throw new UndecodableAnalysisError(row.id, row.project_id, { cause });
  }
  return create(AnalysisSchema, {
    id: row.id,
    sessionId: row.session_id,
    projectId: row.project_id,
    inputs,
    createdBy: row.created_by,
    // pg hands back timestamptz as a Date; the wire carries a Timestamp.
    createdAt: timestampFromDate(row.created_at),
    ...recordedRun(row.model_id, row.effort),
  });
}
