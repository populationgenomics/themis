import {
  afterAll,
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  mock,
  spyOn,
  test,
} from "bun:test";
import { create, fromBinary, toBinary } from "@bufbuild/protobuf";
import { timestampDate } from "@bufbuild/protobuf/wkt";
import { ClinVarMaskSchema } from "@/gen/themis/rpc/auth_pb";
import { AnalysisInputsSchema, Effort } from "@/models/workbench";
import { freeForm } from "@/models/workbench.test-support";
import type { SessionClinVarMask } from "@/server/clinvar-mask";
import {
  ResourceNotFoundError,
  UndecodableAnalysisError,
} from "@/server/errors";
import {
  type MigratedDatabase,
  openMigratedDatabase,
  SKIP_WITHOUT_POSTGRES,
} from "@/server/migrated-postgres.test-support";
import type { SessionAttributes } from "@/server/ports";
import { type InsertAnalysisInput, Sql } from "./sql";

const VALID_INPUTS = create(AnalysisInputsSchema, {
  scenario: {
    case: "variantClassification",
    value: {
      transcript: "NM_000138.5",
      hgvsC: "c.7003C>T",
      clinicalContext: "Tall stature.",
    },
  },
});

const EMPTY_MASK: SessionClinVarMask = {
  smallVariants: [],
  structuralVariants: [],
};

const EMPTY_SCOPE: SessionAttributes = {
  dataScope: { familyIds: [] },
  clinvarMask: EMPTY_MASK,
};

/** What a create records of its run, for a test that is about something else. */
const RECORDED_RUN = { modelId: "model-a", effortLevel: "high" };

/** A create write of the Analysis `an_1`, recording `run` where the test states one. */
function insertInput(
  session: SessionAttributes,
  run: { modelId: string; effortLevel: string | null } = RECORDED_RUN,
): InsertAnalysisInput {
  return {
    id: "an_1",
    sessionId: "sesn_1",
    projectId: "proj_a",
    inputs: freeForm("Summarise the cohort."),
    createdBy: "someone@example.org",
    tokenHash: "0".repeat(64),
    session,
    ...run,
  };
}

/** A stored mask entry's three fields, without the message's own bookkeeping. */
function entryOf(entry: { chromosome: string; start: number; end: number }) {
  return {
    chromosome: entry.chromosome,
    start: entry.start,
    end: entry.end,
  };
}

// Family ids the contract admits and an unquoted Postgres array literal would misread.
const AWKWARD_IDS = ["NULL", "null", "-", "_", "f".repeat(64)];

/** A session's attributes, and the family ids its row has to hold for them: the empty list for
 *  the empty scope, never NULL. */
const SESSIONS: [string, SessionAttributes, string[]][] = [
  ["the empty scope", EMPTY_SCOPE, []],
  [
    "a scope of two families",
    {
      dataScope: { familyIds: ["f-2", "f-1"] },
      clinvarMask: EMPTY_MASK,
    },
    ["f-2", "f-1"],
  ],
  [
    "a scope whose ids an array literal has to quote",
    {
      dataScope: { familyIds: AWKWARD_IDS },
      clinvarMask: EMPTY_MASK,
    },
    AWKWARD_IDS,
  ],
];

describe.skipIf(SKIP_WITHOUT_POSTGRES)("Sql against Postgres", () => {
  let db: MigratedDatabase;
  let sql: Sql;

  beforeAll(async () => {
    db = await openMigratedDatabase();
    sql = new Sql(db.webPool);
  }, 30_000);

  afterAll(async () => {
    await db?.close();
  });

  beforeEach(async () => {
    // CASCADE: session_store.sessions references analyses, and Postgres refuses to truncate a
    // referenced table without every table that references it.
    await db.adminPool.query("TRUNCATE session_context, analyses CASCADE");
  });

  afterEach(() => {
    mock.restore();
  });

  test("insertAnalysis writes the analysis and its session_context grant, and getAnalysis reads it back", async () => {
    const tokenHash = "a".repeat(64);
    const createdAt = await sql.insertAnalysis({
      id: "an_1",
      sessionId: "sesn_1",
      projectId: "proj_a",
      inputs: VALID_INPUTS,
      createdBy: "curator@example.org",
      tokenHash,
      session: EMPTY_SCOPE,
      ...RECORDED_RUN,
    });

    const loaded = await sql.getAnalysis("an_1");
    expect(loaded.id).toBe("an_1");
    expect(loaded.sessionId).toBe("sesn_1");
    expect(loaded.projectId).toBe("proj_a");
    expect(loaded.inputs?.scenario.case).toBe("variantClassification");
    expect(loaded.createdAt && timestampDate(loaded.createdAt).getTime()).toBe(
      createdAt.getTime(),
    );

    const grants = await db.adminPool.query<{
      project_id: string;
      analysis_id: string;
    }>(
      "SELECT project_id, analysis_id FROM session_context WHERE token_hash = $1",
      [tokenHash],
    );
    expect(grants.rows).toEqual([
      { project_id: "proj_a", analysis_id: "an_1" },
    ]);
  });

  test("insertAnalysis rolls back the analyses row when the session_context grant fails", async () => {
    const sharedHash = "c".repeat(64);
    await sql.insertAnalysis({
      id: "an_first",
      sessionId: "sesn_first",
      projectId: "proj_a",
      inputs: VALID_INPUTS,
      createdBy: "curator@example.org",
      tokenHash: sharedHash,
      session: EMPTY_SCOPE,
      ...RECORDED_RUN,
    });

    await expect(
      sql.insertAnalysis({
        id: "an_rolled_back",
        sessionId: "sesn_rolled_back",
        projectId: "proj_a",
        inputs: VALID_INPUTS,
        createdBy: "curator@example.org",
        tokenHash: sharedHash,
        session: EMPTY_SCOPE,
        ...RECORDED_RUN,
      }),
    ).rejects.toThrow();

    await expect(sql.getAnalysis("an_rolled_back")).rejects.toBeInstanceOf(
      ResourceNotFoundError,
    );
  });

  test("getAnalysis raises ResourceNotFoundError for an unknown id", async () => {
    await expect(sql.getAnalysis("an_missing")).rejects.toBeInstanceOf(
      ResourceNotFoundError,
    );
  });

  test("getAnalysis reads an Analysis back with the creator it was written with", async () => {
    await sql.insertAnalysis({
      id: "an_1",
      sessionId: "sesn_1",
      projectId: "proj_a",
      inputs: VALID_INPUTS,
      createdBy: "jane.roe@example.org",
      tokenHash: "a".repeat(64),
      session: EMPTY_SCOPE,
      ...RECORDED_RUN,
    });

    expect((await sql.getAnalysis("an_1")).createdBy).toBe(
      "jane.roe@example.org",
    );
  });

  test("listAnalysesIn lists an Analysis with the creator it was written with", async () => {
    await sql.insertAnalysis({
      id: "an_1",
      sessionId: "sesn_1",
      projectId: "proj_a",
      inputs: VALID_INPUTS,
      createdBy: "jane.roe@example.org",
      tokenHash: "a".repeat(64),
      session: EMPTY_SCOPE,
      ...RECORDED_RUN,
    });

    expect(
      (await sql.listAnalysesIn(["proj_a"])).map(({ createdBy }) => createdBy),
    ).toEqual(["jane.roe@example.org"]);
  });

  test("listAnalysesIn lists an undecodable row with its creator, which the Project page lists it by", async () => {
    await db.adminPool.query(
      `INSERT INTO analyses (id, session_id, project_id, inputs, created_by)
       VALUES ($1, $2, $3, $4, $5)`,
      [
        "an_corrupt",
        "sesn_corrupt",
        "proj_a",
        Buffer.from([0xff, 0xff, 0xff]),
        "jane.roe@example.org",
      ],
    );

    expect(
      (await sql.listAnalysesIn(["proj_a"])).map(({ createdBy }) => createdBy),
    ).toEqual(["jane.roe@example.org"]);
  });

  test("listAnalysesIn returns only rows in the requested Projects", async () => {
    await sql.insertAnalysis({
      id: "an_proj_a",
      sessionId: "sesn_a",
      projectId: "proj_a",
      inputs: VALID_INPUTS,
      createdBy: "curator@example.org",
      tokenHash: "d".repeat(64),
      session: EMPTY_SCOPE,
      ...RECORDED_RUN,
    });
    await sql.insertAnalysis({
      id: "an_proj_b",
      sessionId: "sesn_b",
      projectId: "proj_b",
      inputs: VALID_INPUTS,
      createdBy: "curator@example.org",
      tokenHash: "e".repeat(64),
      session: EMPTY_SCOPE,
      ...RECORDED_RUN,
    });

    const listed = await sql.listAnalysesIn(["proj_a"]);
    expect(listed.map((analysis) => analysis.id)).toEqual(["an_proj_a"]);
  });

  test("listAnalysesIn renders an undecodable row as an unreadable scenario while keeping decodable rows", async () => {
    await sql.insertAnalysis({
      id: "an_valid",
      sessionId: "sesn_valid",
      projectId: "proj_a",
      inputs: VALID_INPUTS,
      createdBy: "curator@example.org",
      tokenHash: "b".repeat(64),
      session: EMPTY_SCOPE,
      ...RECORDED_RUN,
    });
    await db.adminPool.query(
      `INSERT INTO analyses (id, session_id, project_id, inputs, created_by)
       VALUES ($1, $2, $3, $4, $5)`,
      [
        "an_corrupt",
        "sesn_corrupt",
        "proj_a",
        Buffer.from([0xff, 0xff, 0xff]),
        "curator@example.org",
      ],
    );

    const listed = await sql.listAnalysesIn(["proj_a"]);
    const corrupt = listed.find((analysis) => analysis.id === "an_corrupt");
    const valid = listed.find((analysis) => analysis.id === "an_valid");
    expect(corrupt?.projectId).toBe("proj_a");
    // `inputs` itself must be present (an empty AnalysisInputs message) so `requireInputs` on `/`
    // renders the Analysis as one of an unrecognised scenario instead of throwing on missing `inputs`.
    expect(corrupt?.inputs).toBeDefined();
    expect(corrupt?.inputs?.scenario.case).toBeUndefined();
    expect(valid?.inputs?.scenario.case).toBe("variantClassification");
  });

  test("getAnalysis raises UndecodableAnalysisError naming the row's Project when inputs do not decode", async () => {
    await db.adminPool.query(
      `INSERT INTO analyses (id, session_id, project_id, inputs, created_by)
       VALUES ($1, $2, $3, $4, $5)`,
      [
        "an_corrupt",
        "sesn_corrupt",
        "proj_a",
        Buffer.from([0xff, 0xff, 0xff]),
        "curator@example.org",
      ],
    );

    const error = await sql
      .getAnalysis("an_corrupt")
      .catch((thrown: unknown) => thrown);
    expect(error).toBeInstanceOf(UndecodableAnalysisError);
    expect((error as UndecodableAnalysisError).message).toContain("an_corrupt");
    expect((error as UndecodableAnalysisError).projectId).toBe("proj_a");
  });

  test("listAnalysesIn short-circuits when given no Projects", async () => {
    expect(await sql.listAnalysesIn([])).toEqual([]);
  });

  test.each<[string, string | null, Effort]>([
    ["a level the contract names", "xhigh", Effort.XHIGH],
    ["no level", null, Effort.UNSPECIFIED],
  ])(
    "an Analysis written with a model and %s reads back with that model and that level, by id and in a listing",
    async (_what, effortLevel, effort) => {
      await sql.insertAnalysis(
        insertInput(EMPTY_SCOPE, { modelId: "model-b", effortLevel }),
      );

      const stored = await db.adminPool.query(
        "SELECT model_id, effort FROM analyses WHERE id = 'an_1'",
      );
      expect(stored.rows).toEqual([
        { model_id: "model-b", effort: effortLevel },
      ]);
      const byId = await sql.getAnalysis("an_1");
      const listed = await sql.listAnalysesIn(["proj_a"]);
      expect([byId.modelId, byId.effort]).toEqual(["model-b", effort]);
      expect(listed.map((row) => [row.modelId, row.effort])).toEqual([
        ["model-b", effort],
      ]);
    },
  );

  test("a row that records neither a model nor a level reads as no model and no level", async () => {
    // What a row older than the two columns holds, and the row of a run the platform does not hold.
    await db.adminPool.query(
      `INSERT INTO analyses (id, session_id, project_id, inputs, created_by)
       VALUES ('an_old', 'sesn_old', 'proj_a', $1, 'curator@example.org')`,
      [Buffer.from(toBinary(AnalysisInputsSchema, VALID_INPUTS))],
    );

    const loaded = await sql.getAnalysis("an_old");

    expect(loaded.modelId).toBeUndefined();
    expect(loaded.effort).toBe(Effort.UNSPECIFIED);
  });

  test("a stored level the contract does not name reads as no level, by id and in a listing", async () => {
    await sql.insertAnalysis(
      insertInput(EMPTY_SCOPE, { modelId: "model-b", effortLevel: "ultra" }),
    );

    const byId = await sql.getAnalysis("an_1");
    const listed = await sql.listAnalysesIn(["proj_a"]);

    expect([byId.modelId, byId.effort]).toEqual([
      "model-b",
      Effort.UNSPECIFIED,
    ]);
    expect(listed.map((row) => [row.modelId, row.effort])).toEqual([
      ["model-b", Effort.UNSPECIFIED],
    ]);
  });

  test("a read of a stored level the contract does not name logs nothing", async () => {
    // A poll reads the row every few seconds: the create that stored the level has said so once.
    await sql.insertAnalysis(
      insertInput(EMPTY_SCOPE, { modelId: "model-b", effortLevel: "ultra" }),
    );
    const warned = spyOn(console, "warn").mockImplementation(() => {});
    const failed = spyOn(console, "error").mockImplementation(() => {});

    await sql.getAnalysis("an_1");
    await sql.listAnalysesIn(["proj_a"]);

    expect(warned.mock.calls).toEqual([]);
    expect(failed.mock.calls).toEqual([]);
  });

  test.each(SESSIONS)(
    "insertAnalysis stores %s with the session, and the empty mask as zero bytes",
    async (_what, session, familyIds) => {
      const input = insertInput(session);

      const createdAt = await sql.insertAnalysis(input);

      expect(createdAt).toBeInstanceOf(Date);
      const stored = await db.adminPool.query(
        "SELECT analysis_id, project_id, scope_family_ids, clinvar_mask FROM session_context WHERE token_hash = $1",
        [input.tokenHash],
      );
      expect(stored.rows).toEqual([
        {
          analysis_id: input.id,
          project_id: input.projectId,
          scope_family_ids: familyIds,
          clinvar_mask: Buffer.alloc(0),
        },
      ]);
    },
  );

  test("insertAnalysis stores a mask with entries as the auth contract's serialized ClinVarMask", async () => {
    const clinvarMask = {
      smallVariants: [
        { chromosome: "chr2", start: 5200, end: 5200 },
        { chromosome: "chr2", start: 5310, end: 5312 },
      ],
      structuralVariants: [{ chromosome: "chr2", start: 90000, end: 94999 }],
    };
    const input = insertInput({ dataScope: { familyIds: [] }, clinvarMask });

    await sql.insertAnalysis(input);

    const stored = await db.adminPool.query<{ clinvar_mask: Buffer }>(
      "SELECT clinvar_mask FROM session_context WHERE token_hash = $1",
      [input.tokenHash],
    );
    const masks = stored.rows.map((row) =>
      fromBinary(ClinVarMaskSchema, row.clinvar_mask),
    );
    expect(
      masks.map((mask) => ({
        smallVariants: mask.smallVariants.map(entryOf),
        structuralVariants: mask.structuralVariants.map(entryOf),
      })),
    ).toEqual([clinvarMask]);
  });

  test.each<[string, object]>([
    ["no mask", {}],
    ["a mask that states no list", { clinvarMask: {} }],
    [
      "a mask without its structural-variant list",
      { clinvarMask: { smallVariants: [] } },
    ],
  ])(
    "insertAnalysis writes nothing for a session that states %s",
    async (_what, stated) => {
      // The column takes no NULL, and a missing mask must not be written as the empty one.
      const session = {
        dataScope: { familyIds: ["f-1"] },
        ...stated,
      } as unknown as SessionAttributes;

      await expect(sql.insertAnalysis(insertInput(session))).rejects.toThrow(
        /^not a ClinVar mask/,
      );

      const analyses = await db.adminPool.query("SELECT id FROM analyses");
      expect(analyses.rows).toEqual([]);
    },
  );

  test.each<[string, object]>([
    ["no scope", {}],
    ["a scope that states no list", { dataScope: {} }],
    ["a scope whose list is null", { dataScope: { familyIds: null } }],
  ])(
    "insertAnalysis writes nothing for a session that states %s",
    async (_what, stated) => {
      // The column takes no NULL, and a missing scope must not be written as the empty one.
      const session = {
        clinvarMask: EMPTY_MASK,
        ...stated,
      } as unknown as SessionAttributes;

      await expect(sql.insertAnalysis(insertInput(session))).rejects.toThrow(
        /^not a data scope/,
      );

      const analyses = await db.adminPool.query("SELECT id FROM analyses");
      expect(analyses.rows).toEqual([]);
    },
  );

  test("a create whose session row is refused leaves no Analysis row either", async () => {
    // The Analysis row is inserted first and the session row second, so only the transaction
    // around the two takes the first one back. No request reaches here with a family id that
    // is NULL; the column's check refuses it, which makes the second insert fail.
    await expect(
      sql.insertAnalysis(
        insertInput({
          dataScope: { familyIds: ["f-1", null as unknown as string] },
          clinvarMask: EMPTY_MASK,
        }),
      ),
    ).rejects.toMatchObject({
      constraint: "session_context_scope_family_ids_check",
    });

    const analyses = await db.adminPool.query("SELECT id FROM analyses");
    expect(analyses.rows).toEqual([]);
  });

  test("an insert that returns a column of the session row is refused, and stores no row", async () => {
    const input = insertInput(EMPTY_SCOPE);
    await db.adminPool.query(
      "INSERT INTO analyses (id, session_id, project_id, inputs, created_by) VALUES ($1, $2, $3, $4, $5)",
      [input.id, input.sessionId, input.projectId, Buffer.from([]), "x"],
    );

    // 42501 is insufficient_privilege: `RETURNING` reads the row, which the login may not.
    await expect(
      db.webPool.query(
        "INSERT INTO session_context (token_hash, project_id, analysis_id, scope_family_ids, clinvar_mask) VALUES ($1, $2, $3, $4, $5) RETURNING token_hash",
        [input.tokenHash, input.projectId, input.id, [], Buffer.alloc(0)],
      ),
    ).rejects.toMatchObject({ code: "42501" });

    const sessions = await db.adminPool.query(
      "SELECT token_hash FROM session_context",
    );
    expect(sessions.rows).toEqual([]);
  });

  test("the web tier's login may not read a session row", async () => {
    await expect(
      db.webPool.query("SELECT token_hash FROM session_context"),
    ).rejects.toMatchObject({ code: "42501" });
  });
});
