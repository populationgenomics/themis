import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { ProjectGrantSchema, Role } from "@/gen/themis/rpc/auth_pb";
import {
  type DescribeProjectFamilyResponse,
  DescribeProjectFamilyResponseSchema,
  type ListProjectFamiliesResponse,
  ListProjectFamiliesResponseSchema,
} from "@/models/sample-metadata";
import {
  type ListPacksResponse,
  ListPacksResponseSchema,
  type PublishIntent,
  PublishIntentSchema,
  type PublishResponse,
  PublishResponseSchema,
  type RefDocSnapshot,
  RefDocSnapshotSchema,
  type RefTarget,
} from "@/models/sheaf";
import {
  type Analysis,
  AnalysisInputsSchema,
  AnalysisSchema,
  Effort,
  type PollResponse,
  PollResponseSchema,
  type StoredConversation,
  StoredConversationSchema,
  type ThreadResponse,
  ThreadResponseSchema,
} from "@/models/workbench";
import { AuthorizedBackend } from "./authorized-backend";
import {
  ClientInputError,
  isWorkspaceDamagedError,
  ResourceNotFoundError,
  UndecodableAnalysisError,
  WorkspaceDamagedError,
} from "./errors";
import { GrantedMembership } from "./membership";
import type {
  AnalysisDataPlane,
  CreateAnalysisInput,
  CreatedAnalysis,
  DocumentFiles,
  DocumentSeeding,
  ProjectFamiliesPort,
  ReadsPort,
  RunSettings,
  SessionAttributes,
  WorkspaceRepository,
} from "./ports";
import { COLLABORATIVE_BRANCH } from "./workspace";

/** The caller's membership, granted the Projects named. */
function membershipOf(projectIds: readonly string[]): GrantedMembership {
  return new GrantedMembership(
    projectIds.map((id) =>
      create(ProjectGrantSchema, { id, roles: [Role.CURATOR] }),
    ),
  );
}

/** The events every poll of the fake data plane answers with. */
const EVENT_IDS = ["ev_1", "ev_2"];

/** A turn's id, where a test does not turn on it. */
const TURN = "2a6f0d0e-93b1-4c58-8f0a-6f1f0c2d7e11";

class FakeDataPlane implements AnalysisDataPlane {
  readonly creates: CreateAnalysisInput[] = [];
  readonly steers: { analysisId: string; text: string; turnId: string }[] = [];
  readonly interrupts: string[] = [];
  readonly threads: {
    analysisId: string;
    threadId: string;
    cursor: bigint | undefined;
  }[] = [];
  readonly polls: { analysisId: string; cursor: bigint | undefined }[] = [];
  readonly storedReads: {
    analysisId: string;
    threadId: string | undefined;
    cursor: bigint | undefined;
  }[] = [];
  /** How many times the authorizing row was read — the chokepoint hands it on rather
   *  than making each access re-read it. */
  rowReads = 0;
  listScope: readonly string[] = [];
  constructor(private readonly projectByAnalysis: Record<string, string>) {}

  async createAnalysis(input: CreateAnalysisInput): Promise<CreatedAnalysis> {
    this.creates.push(input);
    return {
      analysis: create(AnalysisSchema, {
        id: "an_new",
        projectId: input.projectId,
        inputs: input.inputs,
      }),
      session: input.session,
    };
  }
  async listAnalysesIn(projectIds: readonly string[]): Promise<Analysis[]> {
    this.listScope = projectIds;
    return Object.entries(this.projectByAnalysis)
      .filter(([, projectId]) => projectIds.includes(projectId))
      .map(([id, projectId]) => create(AnalysisSchema, { id, projectId }));
  }
  async pollEvents(
    analysis: Analysis,
    cursor: bigint | undefined,
  ): Promise<PollResponse> {
    this.polls.push({ analysisId: analysis.id, cursor });
    return create(PollResponseSchema, {
      events: EVENT_IDS.map((id) => ({
        id,
        kind: {
          case: "assistant" as const,
          value: { text: `narration ${id}` },
        },
      })),
    });
  }
  async getThread(
    analysis: Analysis,
    threadId: string,
    cursor: bigint | undefined,
  ): Promise<ThreadResponse> {
    this.threads.push({ analysisId: analysis.id, threadId, cursor });
    return create(ThreadResponseSchema, {});
  }
  async steerAnalysis(
    analysis: Analysis,
    text: string,
    turnId: string,
  ): Promise<void> {
    this.steers.push({ analysisId: analysis.id, text, turnId });
  }
  async readStoredConversation(
    analysis: Analysis,
    threadId: string | undefined,
    cursor: bigint | undefined,
  ): Promise<StoredConversation> {
    this.storedReads.push({ analysisId: analysis.id, threadId, cursor });
    return create(StoredConversationSchema, {});
  }
  async interruptAnalysis(analysis: Analysis): Promise<boolean> {
    this.interrupts.push(analysis.id);
    return true;
  }
  offeredModels(): readonly string[] {
    return ["model-a", "model-b"];
  }
  async getAnalysis(analysisId: string): Promise<Analysis> {
    this.rowReads += 1;
    const projectId = this.projectByAnalysis[analysisId];
    if (projectId === undefined) {
      throw new ResourceNotFoundError(`analysis not found: ${analysisId}`);
    }
    // A row whose stored payload does not decode, as the SQL adapter reports one.
    if (analysisId.startsWith("an_corrupt")) {
      throw new UndecodableAnalysisError(analysisId, projectId);
    }
    return create(AnalysisSchema, { id: analysisId, projectId });
  }
}

/** Records which Analysis each call reached, and answers with `snapshot` or the read failure. A
 *  read that `stalls` answers only when its signal aborts, with the abort, as the live adapter's does. */
class FakeWorkspace implements WorkspaceRepository {
  readonly reached: { method: string; analysisId: string }[] = [];
  snapshot: RefDocSnapshot = create(RefDocSnapshotSchema, {});
  readFailure: Error | null = null;
  stalls = false;

  async readRefDoc(
    analysis: Analysis,
    signal: AbortSignal,
  ): Promise<RefDocSnapshot> {
    this.reached.push({ method: "readRefDoc", analysisId: analysis.id });
    if (this.stalls) {
      await new Promise<never>((_, reject) => {
        signal.addEventListener("abort", () => reject(signal.reason), {
          once: true,
        });
      });
    }
    if (this.readFailure !== null) throw this.readFailure;
    return this.snapshot;
  }
  async listPacks(analysis: Analysis): Promise<ListPacksResponse> {
    this.reached.push({ method: "listPacks", analysisId: analysis.id });
    return create(ListPacksResponseSchema, {});
  }
  async publish(analysis: Analysis): Promise<PublishResponse> {
    this.reached.push({ method: "publish", analysisId: analysis.id });
    return create(PublishResponseSchema, {});
  }
  async readPack(analysis: Analysis): Promise<ReadableStream<Uint8Array>> {
    this.reached.push({ method: "readPack", analysisId: analysis.id });
    return new Blob([]).stream();
  }
}

const INPUTS = create(AnalysisInputsSchema, {
  scenario: {
    case: "variantClassification",
    value: {
      transcript: "NM_001382309.1",
      hgvsC: "c.332del",
      clinicalContext: "de novo, developmental delay",
    },
  },
});

// The user is a member of proj_a but not proj_b. an_mine ∈ proj_a; an_theirs ∈ proj_b.
const USER = "user@example.org";

/** A request that never goes away: these calls are not about cancellation. */
const NEVER = new AbortController().signal;

/** The Poll's budget for its tip read, short so a stalled read costs the suite little. */
const POLL_TIP_BUDGET_MS = 50;

/** A family port that records the Project each call reached it for. */
class FakeFamilies implements ProjectFamiliesPort {
  readonly reached: { method: string; projectId: string }[] = [];

  async listProjectFamilies(
    projectId: string,
  ): Promise<ListProjectFamiliesResponse> {
    this.reached.push({ method: "list", projectId });
    return create(ListProjectFamiliesResponseSchema, {});
  }

  async describeProjectFamily(
    projectId: string,
  ): Promise<DescribeProjectFamilyResponse> {
    this.reached.push({ method: "describe", projectId });
    return create(DescribeProjectFamilyResponseSchema, {});
  }
}

/** The family port of a backend whose test reads no family. */
function noFamilies(): ProjectFamiliesPort {
  throw new Error("this test reads no family");
}

/** The reads port of a backend whose test reads no sample's reads. */
function noReads(): ReadsPort {
  throw new Error("this test reads no sample's reads");
}

function backend(extra: Record<string, string> = {}): {
  authz: AuthorizedBackend;
  data: FakeDataPlane;
  workspace: FakeWorkspace;
} {
  const data = new FakeDataPlane({
    an_mine: "proj_a",
    an_theirs: "proj_b",
    ...extra,
  });
  const workspace = new FakeWorkspace();
  const membership = membershipOf(["proj_a"]);
  return {
    authz: new AuthorizedBackend(
      data,
      workspace,
      null,
      noFamilies,
      noReads,
      membership,
      USER,
      POLL_TIP_BUDGET_MS,
    ),
    data,
    workspace,
  };
}

describe("AuthorizedBackend point access", () => {
  test("an unreadable row tells a non-member exactly what an unknown id does", async () => {
    // The decode runs before the membership check, so without the Project riding on the failure a
    // corrupt row in someone else's Project would answer differently from an absent one — an
    // existence oracle for any id a caller cares to guess.
    const { authz } = backend({ an_corrupt_theirs: "proj_b" });
    const unknown = await authz
      .getThread("an_absent", "sthr_1", undefined)
      .catch((e: unknown) => e);
    const corrupt = await authz
      .getThread("an_corrupt_theirs", "sthr_1", undefined)
      .catch((e: unknown) => e);
    expect(corrupt).toBeInstanceOf(ResourceNotFoundError);
    expect((corrupt as Error).constructor).toBe((unknown as Error).constructor);
    expect((corrupt as Error).message).not.toContain("proj_b");
  });

  test("a member sees an unreadable row as the fault it is", async () => {
    const { authz } = backend({ an_corrupt_mine: "proj_a" });
    await expect(
      authz.getThread("an_corrupt_mine", "sthr_1", undefined),
    ).rejects.toBeInstanceOf(UndecodableAnalysisError);
  });

  test("reading one analysis is authorized on the same terms", async () => {
    // The Analysis page resolves its subject through this, so a row outside the caller's Projects
    // must not reach it — and must not be distinguishable from one that does not exist.
    const { authz } = backend();
    await expect(authz.getAnalysis("an_mine")).resolves.toMatchObject({
      id: "an_mine",
    });
    await expect(authz.getAnalysis("an_theirs")).rejects.toBeInstanceOf(
      ResourceNotFoundError,
    );
    await expect(authz.getAnalysis("an_absent")).rejects.toBeInstanceOf(
      ResourceNotFoundError,
    );
  });
});

describe("AuthorizedBackend steer", () => {
  test("a member's turn reaches the run", async () => {
    const { authz, data } = backend();
    await authz.steerAnalysis(
      "an_mine",
      "Treat the exon as clinically relevant.",
      TURN,
    );
    expect(data.steers).toEqual([
      {
        analysisId: "an_mine",
        text: "Treat the exon as clinically relevant.",
        turnId: TURN,
      },
    ]);
  });

  test("a non-member's turn is not-found and never reaches the run", async () => {
    // A turn is a write into someone else's session, so the refusal has to land before the data
    // plane — and it must not distinguish a Project the caller cannot reach from one that is not
    // there at all.
    const { authz, data } = backend();
    const error = await authz
      .steerAnalysis("an_theirs", "Most", TURN)
      .catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ResourceNotFoundError);
    expect((error as Error).message).not.toContain("proj_b");
    await expect(
      authz.steerAnalysis("an_absent", "Most", TURN),
    ).rejects.toBeInstanceOf(ResourceNotFoundError);
    expect(data.steers).toEqual([]);
  });

  test("a member's interrupt reaches the run", async () => {
    const { authz, data } = backend();
    await authz.interruptAnalysis("an_mine");
    expect(data.interrupts).toEqual(["an_mine"]);
  });

  test("a non-member's interrupt is not-found and never reaches the run", async () => {
    // An interrupt is a write into someone else's session on the same terms a turn is.
    const { authz, data } = backend();
    await expect(authz.interruptAnalysis("an_theirs")).rejects.toBeInstanceOf(
      ResourceNotFoundError,
    );
    await expect(authz.interruptAnalysis("an_absent")).rejects.toBeInstanceOf(
      ResourceNotFoundError,
    );
    expect(data.interrupts).toEqual([]);
  });
});

describe("AuthorizedBackend stored-conversation read", () => {
  test("a member reads a stored conversation of their own Analysis, against the row this resolved", async () => {
    const { authz, data } = backend();
    await authz.readStoredConversation("an_mine", "57", BigInt(12));
    expect(data.storedReads).toEqual([
      { analysisId: "an_mine", threadId: "57", cursor: BigInt(12) },
    ]);
  });

  test("a non-member's read of a stored conversation is not-found and never reaches the data plane", async () => {
    const { authz, data } = backend();
    const error = await authz
      .readStoredConversation("an_theirs", undefined, undefined)
      .catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ResourceNotFoundError);
    expect((error as Error).message).not.toContain("proj_b");
    await expect(
      authz.readStoredConversation("an_absent", undefined, undefined),
    ).rejects.toBeInstanceOf(ResourceNotFoundError);
    expect(data.storedReads).toEqual([]);
  });
});

describe("AuthorizedBackend thread read", () => {
  test("a member reads a thread of their own run, against the row this resolved", async () => {
    // The session the thread is looked up in comes from the row, so the data plane is
    // handed the row and never an id the caller could have named a session with.
    const { authz, data } = backend();
    await authz.getThread("an_mine", "sthr_1", BigInt(41));
    expect(data.threads).toEqual([
      { analysisId: "an_mine", threadId: "sthr_1", cursor: BigInt(41) },
    ]);
    // One read of the row per access: the chokepoint hands it on rather than making
    // the data plane fetch it again.
    expect(data.rowReads).toBe(1);
  });

  test("a non-member's thread read is not-found and never reaches the data plane", async () => {
    const { authz, data } = backend();
    const error = await authz
      .getThread("an_theirs", "sthr_1", undefined)
      .catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ResourceNotFoundError);
    expect((error as Error).message).not.toContain("proj_b");
    await expect(
      authz.getThread("an_absent", "sthr_1", undefined),
    ).rejects.toBeInstanceOf(ResourceNotFoundError);
    expect(data.threads).toEqual([]);
  });
});

describe("AuthorizedBackend listing", () => {
  test("lists the named Project's analyses for a member", async () => {
    const { authz, data } = backend();
    const analyses = await authz.listAnalyses("proj_a");
    expect(data.listScope).toEqual(["proj_a"]);
    expect(analyses.map((a) => a.id)).toEqual(["an_mine"]);
  });

  test("listing across Projects is scoped to the membership", async () => {
    // The Projects page counts from this one read, so its scope is the whole access boundary: an
    // Analysis in a Project the caller does not belong to must not be counted anywhere.
    const { authz, data } = backend();
    const analyses = await authz.listAllAnalyses();
    expect(data.listScope).toEqual(["proj_a"]);
    expect(analyses.map((a) => a.id)).toEqual(["an_mine"]);
  });

  test("listing a non-member Project is not-found and never reaches the data", async () => {
    const { authz, data } = backend();
    await expect(authz.listAnalyses("proj_b")).rejects.toBeInstanceOf(
      ResourceNotFoundError,
    );
    expect(data.listScope).toEqual([]);
  });
});

describe("AuthorizedBackend create", () => {
  const SESSION: SessionAttributes = {
    dataScope: { familyIds: ["f-1"] },
    clinvarMask: {
      smallVariants: [{ chromosome: "chr2", start: 5200, end: 5200 }],
      structuralVariants: [],
    },
  };

  /** A create that states neither a model nor an effort level. */
  const NOTHING_STATED: RunSettings = {
    modelId: undefined,
    effort: Effort.UNSPECIFIED,
  };

  test("creates in the named Project with the session attributes given, and records the user", async () => {
    const { authz, data } = backend();
    const created = await authz.createAnalysis({
      inputs: INPUTS,
      projectId: "proj_a",
      session: SESSION,
      run: NOTHING_STATED,
    });
    expect(created.analysis.projectId).toBe("proj_a");
    expect(created.session).toEqual(SESSION);
    expect(data.creates).toEqual([
      {
        inputs: INPUTS,
        projectId: "proj_a",
        userEmail: USER,
        session: SESSION,
        run: NOTHING_STATED,
      },
    ]);
  });

  test("creating in a non-member Project is not-found and creates nothing", async () => {
    const { authz, data } = backend();
    await expect(
      authz.createAnalysis({
        inputs: INPUTS,
        projectId: "proj_b",
        session: SESSION,
        run: NOTHING_STATED,
      }),
    ).rejects.toBeInstanceOf(ResourceNotFoundError);
    expect(data.creates).toEqual([]);
  });

  test("hands on a model the deployment offers, with the effort level stated", async () => {
    const { authz, data } = backend();
    await authz.createAnalysis({
      inputs: INPUTS,
      projectId: "proj_a",
      session: SESSION,
      run: { modelId: "model-b", effort: Effort.MAX },
    });
    expect(data.creates.map((made) => made.run)).toEqual([
      { modelId: "model-b", effort: Effort.MAX },
    ]);
  });

  test("refuses a model the deployment does not offer as the caller's error, creating nothing", async () => {
    const { authz, data } = backend();
    await expect(
      authz.createAnalysis({
        inputs: INPUTS,
        projectId: "proj_a",
        session: SESSION,
        run: { modelId: "model-c", effort: Effort.UNSPECIFIED },
      }),
    ).rejects.toBeInstanceOf(ClientInputError);
    expect(data.creates).toEqual([]);
  });

  test("repeats neither the offered ids nor the stated one where it refuses a model", async () => {
    // The fake offers `model-a` and `model-b`.
    const { authz } = backend();
    const refusal = await authz
      .createAnalysis({
        inputs: INPUTS,
        projectId: "proj_a",
        session: SESSION,
        run: { modelId: "model-c", effort: Effort.UNSPECIFIED },
      })
      .catch((e: unknown) => e);
    expect((refusal as Error).message).not.toMatch(/model-[abc]/);
  });

  test("answers a non-member who names a model the deployment does not offer as it answers any non-member", async () => {
    // The membership check comes first: the other answer would tell a non-member that the Project
    // exists.
    const { authz, data } = backend();
    await expect(
      authz.createAnalysis({
        inputs: INPUTS,
        projectId: "proj_b",
        session: SESSION,
        run: { modelId: "model-c", effort: Effort.UNSPECIFIED },
      }),
    ).rejects.toBeInstanceOf(ResourceNotFoundError);
    expect(data.creates).toEqual([]);
  });
});

describe("AuthorizedBackend offered models", () => {
  test("a member of the Project named gets the deployment's list, the default first", async () => {
    const { authz } = backend();
    expect(await authz.offeredModels("proj_a")).toEqual(["model-a", "model-b"]);
  });

  test("a non-member gets not-found and no list", async () => {
    const { authz } = backend();
    await expect(authz.offeredModels("proj_b")).rejects.toBeInstanceOf(
      ResourceNotFoundError,
    );
  });
});

/** Seeding into one Project, recording what it was asked to seed. */
class FakeSeeding implements DocumentSeeding {
  readonly seeded: {
    projectId: string;
    prompt: string;
    files: DocumentFiles;
    familyId: string | null;
  }[] = [];
  constructor(readonly projectId: string) {}
  seedDocument(
    projectId: string,
    prompt: string,
    files: DocumentFiles,
    familyId: string | null,
  ): Analysis {
    this.seeded.push({ projectId, prompt, files, familyId });
    return create(AnalysisSchema, { id: "an_seeded", projectId });
  }
}

function seedingBackend(documents: DocumentSeeding | null): AuthorizedBackend {
  return new AuthorizedBackend(
    new FakeDataPlane({}),
    new FakeWorkspace(),
    documents,
    noFamilies,
    noReads,
    membershipOf(["proj_a"]),
    USER,
    POLL_TIP_BUDGET_MS,
  );
}

describe("AuthorizedBackend family reads", () => {
  /** A backend of a member of proj_a, its family port, and how often that port was asked for. */
  function familyBackend(): {
    authz: AuthorizedBackend;
    families: FakeFamilies;
    built: () => number;
  } {
    const families = new FakeFamilies();
    let built = 0;
    const authz = new AuthorizedBackend(
      new FakeDataPlane({}),
      new FakeWorkspace(),
      null,
      () => {
        built += 1;
        return families;
      },
      noReads,
      membershipOf(["proj_a"]),
      USER,
      POLL_TIP_BUDGET_MS,
    );
    return { authz, families, built: () => built };
  }

  const calls: ReadonlyArray<
    [string, (authz: AuthorizedBackend, projectId: string) => Promise<unknown>]
  > = [
    ["list", (authz, id) => authz.listProjectFamilies(id, NEVER)],
    ["describe", (authz, id) => authz.describeProjectFamily(id, "f-7", NEVER)],
  ];

  test.each(calls)(
    "a member's %s reaches the registry for their Project",
    async (method, call) => {
      const { authz, families } = familyBackend();
      await call(authz, "proj_a");
      expect(families.reached).toEqual([{ method, projectId: "proj_a" }]);
    },
  );

  test.each(calls)(
    "a non-member's %s is not-found, and the Project they named reaches no registry",
    async (_method, call) => {
      const { authz, families, built } = familyBackend();
      const error = await call(authz, "proj_b").catch((e: unknown) => e);
      expect(error).toBeInstanceOf(ResourceNotFoundError);
      expect(families.reached).toEqual([]);
      expect(built()).toBe(0);
    },
  );

  test("a backend that reads no family never builds the family port", async () => {
    // A live deployment that cannot build the port still serves every other method.
    const { authz } = backend();
    await expect(authz.listAnalyses("proj_a")).resolves.toBeDefined();
  });
});

describe("AuthorizedBackend seeding", () => {
  const FILES: DocumentFiles = { "working_document.md": "# Seeded" };

  test("seeds into the seeding's Project for a member", async () => {
    const seeding = new FakeSeeding("proj_a");
    const analysis = await seedingBackend(seeding).seedDocument(
      "x",
      FILES,
      null,
    );
    expect(analysis.projectId).toBe("proj_a");
    expect(seeding.seeded).toEqual([
      { projectId: "proj_a", prompt: "x", files: FILES, familyId: null },
    ]);
  });

  test("seeds for the family it is given", async () => {
    const seeding = new FakeSeeding("proj_a");
    await seedingBackend(seeding).seedDocument("x", FILES, "f-8");
    expect(seeding.seeded.map((seeded) => seeded.familyId)).toEqual(["f-8"]);
  });

  test("seeding into a non-member Project is not-found and seeds nothing", async () => {
    const seeding = new FakeSeeding("proj_b");
    await expect(
      seedingBackend(seeding).seedDocument("x", FILES, null),
    ).rejects.toBeInstanceOf(ResourceNotFoundError);
    expect(seeding.seeded).toEqual([]);
  });

  test("a backend with no seeding, the live one, refuses", async () => {
    await expect(
      seedingBackend(null).seedDocument("x", FILES, null),
    ).rejects.toThrow("does not seed documents");
  });
});

const TIP = "c41e0000000000000000000000000000000000aa";
const INTENT: PublishIntent = create(PublishIntentSchema, {});

describe("AuthorizedBackend workspace repository", () => {
  const calls: ReadonlyArray<
    [string, (authz: AuthorizedBackend, analysisId: string) => Promise<unknown>]
  > = [
    ["readRefDoc", (authz, id) => authz.readWorkspaceRefDoc(id, NEVER)],
    ["listPacks", (authz, id) => authz.listWorkspacePacks(id, NEVER)],
    ["publish", (authz, id) => authz.publishWorkspace(id, INTENT, [])],
    ["readPack", (authz, id) => authz.readWorkspacePack(id, "p", NEVER)],
  ];

  test.each(calls)(
    "a member's %s reaches their Analysis's repository",
    async (method, call) => {
      const { authz, workspace } = backend();
      await call(authz, "an_mine");
      expect(workspace.reached).toEqual([{ method, analysisId: "an_mine" }]);
    },
  );

  test.each(calls)(
    "a non-member's %s is not-found and never reaches the repository",
    async (_method, call) => {
      // A publish is a write into someone else's repository, and a read would hand them its whole
      // history, so both refuse before the repository on the terms every point access does.
      const { authz, workspace } = backend();
      const error = await call(authz, "an_theirs").catch((e: unknown) => e);
      expect(error).toBeInstanceOf(ResourceNotFoundError);
      expect((error as Error).message).not.toContain("proj_b");
      await expect(call(authz, "an_absent")).rejects.toBeInstanceOf(
        ResourceNotFoundError,
      );
      expect(workspace.reached).toEqual([]);
    },
  );
});

/** What `console.error` received while `work` ran. */
async function loggedErrors(work: () => Promise<void>): Promise<unknown[]> {
  const logged: unknown[] = [];
  const wasError = console.error;
  console.error = (...args: unknown[]) => {
    logged.push(args);
  };
  try {
    await work();
  } finally {
    console.error = wasError;
  }
  return logged;
}

/** A ref document whose collaborative branch names `target`. */
function refDocNaming(target: RefTarget["target"]): RefDocSnapshot {
  return create(RefDocSnapshotSchema, {
    document: { refs: { [COLLABORATIVE_BRANCH]: { target } } },
    generation: BigInt(7),
  });
}

describe("AuthorizedBackend poll", () => {
  test("a member's poll reads the conversation from the caller's cursor", async () => {
    const { authz, data } = backend();
    await authz.pollEvents("an_mine", BigInt(105), NEVER);
    expect(data.polls).toEqual([
      { analysisId: "an_mine", cursor: BigInt(105) },
    ]);
  });

  test("a non-member's poll is not-found and reaches neither the data plane nor the workspace", async () => {
    const { authz, data, workspace } = backend();
    await expect(
      authz.pollEvents("an_theirs", undefined, NEVER),
    ).rejects.toBeInstanceOf(ResourceNotFoundError);
    expect(workspace.reached).toEqual([]);
    expect(data.polls).toEqual([]);
  });

  test("carries the collaborative branch's tip commit from the ref document", async () => {
    const { authz, workspace } = backend();
    workspace.snapshot = refDocNaming({ case: "oid", value: TIP });
    const response = await authz.pollEvents("an_mine", undefined, NEVER);
    expect(response.workspaceTip?.state).toEqual({
      case: "commit",
      value: TIP,
    });
  });

  test("a repository that does not exist yet has no commit", async () => {
    const { authz } = backend();
    const response = await authz.pollEvents("an_mine", undefined, NEVER);
    expect(response.workspaceTip?.state.case).toBe("noCommit");
  });

  test("an initialized repository whose collaborative branch is unborn has no commit", async () => {
    const { authz, workspace } = backend();
    workspace.snapshot = create(RefDocSnapshotSchema, {
      document: {
        refs: { "refs/sheaf/reflog": { target: { case: "oid", value: TIP } } },
        head: { target: { case: "ref", value: COLLABORATIVE_BRANCH } },
      },
      generation: BigInt(1),
    });
    const response = await authz.pollEvents("an_mine", undefined, NEVER);
    expect(response.workspaceTip?.state.case).toBe("noCommit");
  });

  test.each([
    [
      "a damaged ref document",
      (workspace: FakeWorkspace) => {
        workspace.readFailure = new WorkspaceDamagedError("refs.pb: truncated");
      },
      "damaged",
    ],
    [
      "an unreachable service",
      (workspace: FakeWorkspace) => {
        workspace.readFailure = new Error("sheaf unavailable");
      },
      "unavailable",
    ],
    [
      "a branch that names another ref",
      (workspace: FakeWorkspace) => {
        workspace.snapshot = refDocNaming({
          case: "ref",
          value: "refs/heads/other",
        });
      },
      "unavailable",
    ],
  ] as const)(
    "%s leaves the workspace %s and the events arriving",
    async (_name, arrange, state) => {
      const { authz, workspace } = backend();
      arrange(workspace);
      const logged = await loggedErrors(async () => {
        const response = await authz.pollEvents("an_mine", undefined, NEVER);
        expect(response.workspaceTip?.state.case).toBe(state);
        expect(response.events.map((event) => event.id)).toEqual(EVENT_IDS);
      });
      // A fault, not a normal state: it stays visible in the server log.
      expect(logged).toHaveLength(1);
    },
  );

  test("a stalled read leaves the workspace unavailable and the events on time", async () => {
    const { authz, workspace } = backend();
    workspace.stalls = true;
    const started = performance.now();
    const logged = await loggedErrors(async () => {
      const response = await authz.pollEvents("an_mine", undefined, NEVER);
      expect(response.workspaceTip?.state.case).toBe("unavailable");
      expect(response.events.map((event) => event.id)).toEqual(EVENT_IDS);
    });
    // The stalled read answers only on its budget's abort; nothing else ends it.
    expect(performance.now() - started).toBeLessThan(POLL_TIP_BUDGET_MS * 20);
    expect(logged).toHaveLength(1);
  });

  test("a read the caller abandoned fails the tick, unlogged", async () => {
    // No answer reaches a caller that went; the error interceptor answers it as cancelled.
    const { authz, workspace } = backend();
    const browser = new AbortController();
    browser.abort();
    workspace.readFailure = new Error("the request was cancelled");
    const logged = await loggedErrors(async () => {
      await expect(
        authz.pollEvents("an_mine", undefined, browser.signal),
      ).rejects.toThrow("the request was cancelled");
    });
    expect(logged).toEqual([]);
  });

  test("a damaged ref document still reaches ReadWorkspaceRefDoc as damage", async () => {
    const { authz, workspace } = backend();
    workspace.readFailure = new WorkspaceDamagedError("refs.pb: truncated");
    const read = await authz
      .readWorkspaceRefDoc("an_mine", NEVER)
      .catch((e: unknown) => e);
    expect(isWorkspaceDamagedError(read)).toBe(true);
  });
});

describe("AuthorizedBackend projects", () => {
  test("lists the Projects the user belongs to", async () => {
    const { authz } = backend();
    const projects = await authz.listProjects();
    expect(projects.map((p) => p.id)).toEqual(["proj_a"]);
  });
});
