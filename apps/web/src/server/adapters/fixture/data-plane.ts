import { create } from "@bufbuild/protobuf";
import { timestampDate, timestampFromDate } from "@bufbuild/protobuf/wkt";
import { isManagedSession, UNMANAGED_SESSION_PREFIX } from "@/lib/harness";
import {
  type Analysis,
  type AnalysisInputs,
  AnalysisInputsSchema,
  AnalysisSchema,
  Effort,
  type PollResponse,
  PollResponseSchema,
  type ThreadResponse,
  ThreadResponseSchema,
} from "@/models/workbench";
import { clinvarMaskFor } from "../../clinvar-mask";
import { dataScopeFor } from "../../data-scope";
import {
  ResourceNotFoundError,
  SessionBusyError,
  UnmanagedSessionError,
} from "../../errors";
import type {
  AnalysisDataPlane,
  CreateAnalysisInput,
  CreatedAnalysis,
  RunSettings,
  SessionAttributes,
} from "../../ports";
import { COLLABORATIVE_BRANCH } from "../../workspace";
import { FIXTURE_PROJECT, SECOND_FIXTURE_PROJECT } from "./access";
import { DEV_USER_EMAIL } from "./identity";
import {
  afterPoll,
  awaitingToolResult,
  documentFiles,
  FANOUT_PARTIAL_REVEAL,
  FANOUT_SPAWNED_REVEAL,
  FINAL_DOC_VERSION,
  finishedHistory,
  initialRunState,
  interrupted,
  type RunState,
  refusedRunState,
  SCRIPTED_STAGES,
  steered,
  threadTimeline,
  timelineAt,
} from "./timeline";
import type { FixtureWorkspace } from "./workspace";
import { AGENT, type SeedFiles } from "./workspace-seed";

interface Entry {
  analysis: Analysis;
  // What the live adapter writes to the session's row; `sessionOf` reads it.
  session: SessionAttributes;
  // The reveal is server-side state: each poll releases one more timeline stage, and
  // a curator turn splices two more into the script at the frontier it arrived at.
  run: RunState;
  // Monotonic: the highest working-document version the poll reveal has released.
  // 0 before the run's first write.
  revealedDocVersion: number;
  // The highest version the scripted agent has pushed to the workspace repository, which the
  // browser's copy reads the document from: the poll pushes each version as the reveal releases it.
  publishedDocVersion: number;
}

/** Where a seeded run's reveal starts, and whether a poll advances it. A number holds
 *  the run at that many released stages (docs/design/conversation-view.md). */
type SeedReveal = "start" | "finished" | "refused" | { heldAt: number };

/** The other accounts whose Analyses the offline navigator shows beside the dev user's: a second
 *  member of the Project, and the account a tool creates Analyses as. */
const COLLEAGUE_EMAIL = "colleague@localhost";
const TOOL_EMAIL = "tool@localhost";

// The prior analyses the offline navigator browses. Nothing persists across a restart, so without
// these the Projects and Project pages render empty and neither can be tried or reviewed. `agedHours`
// is how long before startup the run was created. Every clinical context below is composed for this
// fixture — no case, record, or participant is behind any of them.
const SEEDS: ReadonlyArray<{
  projectId: string;
  agedHours: number;
  createdBy: string;
  reveal: SeedReveal;
  inputs: AnalysisInputs;
  /** Seeded with a session the platform does not hold, so the offline navigator can see what a run
   *  driven by another harness looks like: a working document, and no conversation. */
  unmanaged?: boolean;
}> = [
  {
    projectId: FIXTURE_PROJECT,
    agedHours: 1.5,
    createdBy: DEV_USER_EMAIL,
    reveal: "finished",
    inputs: variantClassification(
      "NM_001382309.1",
      "c.332del",
      "Proband with global developmental delay, expressive language disorder and hypotonia; exome sequencing identified no other candidate variant, and parental testing confirms the variant is de novo.",
    ),
  },
  {
    projectId: FIXTURE_PROJECT,
    agedHours: 6,
    createdBy: COLLEAGUE_EMAIL,
    reveal: "finished",
    inputs: variantClassification(
      "NM_000059.4",
      "c.7007G>A",
      "Unaffected 41-year-old with a maternal history of early-onset breast cancer; predictive testing, no tumour tissue available.",
    ),
  },
  {
    projectId: FIXTURE_PROJECT,
    agedHours: 27,
    createdBy: DEV_USER_EMAIL,
    reveal: "start",
    inputs: variantClassification(
      "NM_000535.7",
      "c.2117del",
      "34-year-old with a Lynch-consistent tumour panel; MSI-high, loss of PMS2 on IHC, no germline confirmation yet.",
    ),
  },
  {
    projectId: FIXTURE_PROJECT,
    agedHours: 96,
    createdBy: COLLEAGUE_EMAIL,
    reveal: "finished",
    inputs: freeForm(
      "Re-review the MYH7 variants this cohort previously called VUS against the current gene-specific criteria, and list the ones whose class would change.",
    ),
  },
  {
    projectId: FIXTURE_PROJECT,
    agedHours: 0.4,
    createdBy: DEV_USER_EMAIL,
    reveal: { heldAt: FANOUT_SPAWNED_REVEAL },
    inputs: variantClassification(
      "NM_004006.3",
      "c.1704G>A",
      "Boy of 7 with progressive proximal weakness and calf hypertrophy; creatine kinase 14,000 U/L, no muscle biopsy.",
    ),
  },
  {
    projectId: FIXTURE_PROJECT,
    agedHours: 0.7,
    createdBy: DEV_USER_EMAIL,
    reveal: { heldAt: FANOUT_PARTIAL_REVEAL },
    inputs: variantClassification(
      "NM_000257.4",
      "c.1988G>A",
      "Asymptomatic 29-year-old with a father diagnosed with hypertrophic cardiomyopathy at 44; cascade testing, normal echocardiogram.",
    ),
  },
  {
    projectId: FIXTURE_PROJECT,
    agedHours: 3,
    createdBy: DEV_USER_EMAIL,
    reveal: "refused",
    inputs: variantClassification(
      "NM_000548.5",
      "c.1832G>A",
      "Infant with cardiac rhabdomyomas on prenatal ultrasound and three hypomelanotic macules; no family history of tuberous sclerosis.",
    ),
  },
  {
    projectId: SECOND_FIXTURE_PROJECT,
    agedHours: 10,
    createdBy: DEV_USER_EMAIL,
    reveal: "finished",
    inputs: variantClassification(
      "NM_021007.3",
      "c.2614C>T",
      "Neonatal-onset epileptic encephalopathy, no family history; SCN2A is the only gene with a candidate variant on the panel.",
    ),
  },
  {
    projectId: SECOND_FIXTURE_PROJECT,
    agedHours: 52,
    createdBy: COLLEAGUE_EMAIL,
    reveal: "start",
    inputs: freeForm(
      "Summarise gnomAD v4 constraint for SCN2A and flag which missense regions are depleted.",
    ),
  },
  {
    projectId: FIXTURE_PROJECT,
    agedHours: 0.5,
    createdBy: TOOL_EMAIL,
    reveal: "finished",
    unmanaged: true,
    inputs: variantClassification(
      "NM_004333.6",
      "c.1799T>A",
      "Driven by another harness rather than the workbench, so the run produces a working document and its conversation lives wherever it was driven from.",
    ),
  },
  {
    projectId: FIXTURE_PROJECT,
    agedHours: 2,
    createdBy: DEV_USER_EMAIL,
    reveal: "start",
    inputs: caseAnalysis("f-7", "fam-19"),
  },
  // Repeats, so that the Project page has groups of more than one Analysis to show: a variant and
  // a family that two people ran, and a family that a tool ran without its name.
  {
    projectId: FIXTURE_PROJECT,
    agedHours: 30,
    createdBy: COLLEAGUE_EMAIL,
    reveal: "finished",
    inputs: variantClassification(
      "NM_001382309.1",
      "c.332del",
      "Proband with global developmental delay and hypotonia; trio exome, variant absent from both parents.",
    ),
  },
  {
    projectId: FIXTURE_PROJECT,
    agedHours: 50,
    createdBy: COLLEAGUE_EMAIL,
    reveal: "start",
    inputs: caseAnalysis("f-7", "fam-19"),
  },
  {
    projectId: FIXTURE_PROJECT,
    agedHours: 200,
    createdBy: TOOL_EMAIL,
    reveal: "start",
    inputs: caseAnalysis("f-7"),
  },
  {
    projectId: FIXTURE_PROJECT,
    agedHours: 75,
    createdBy: COLLEAGUE_EMAIL,
    reveal: "start",
    inputs: caseAnalysis("f-8", "fam-20"),
  },
];

function variantClassification(
  transcript: string,
  hgvsC: string,
  clinicalContext: string,
): AnalysisInputs {
  return create(AnalysisInputsSchema, {
    scenario: {
      case: "variantClassification",
      value: { transcript, hgvsC, clinicalContext },
    },
  });
}

function freeForm(prompt: string): AnalysisInputs {
  return create(AnalysisInputsSchema, {
    scenario: { case: "freeForm", value: { prompt } },
  });
}

function caseAnalysis(
  familyId: string,
  familyExternalId?: string,
): AnalysisInputs {
  return create(AnalysisInputsSchema, {
    scenario: {
      case: "caseAnalysis",
      value:
        familyExternalId === undefined
          ? { familyId }
          : { familyId, familyExternalId },
    },
  });
}

/** What a session is stored with when its create request states neither a scope nor a mask. */
function defaultSession(inputs: AnalysisInputs): SessionAttributes {
  return {
    dataScope: dataScopeFor(inputs, undefined),
    clinvarMask: clinvarMaskFor(undefined),
  };
}

/** The models the fixture deployment offers, the default first. Made up: no provider knows them. */
export const FIXTURE_MODELS: readonly string[] = [
  "fixture-model-a",
  "fixture-model-b",
];

/** The level a fixture run records where its create states none, as the level a deployment's agent
 *  declares. */
export const FIXTURE_DEFAULT_EFFORT = Effort.HIGH;

/** A create that states neither a model nor a level. */
const NOTHING_STATED: RunSettings = {
  modelId: undefined,
  effort: Effort.UNSPECIFIED,
};

const HOUR_MS = 60 * 60 * 1000;

/** In-memory, deterministic data plane — the offline/demo path. Holds the created
 *  analyses and advances each run's reveal one stage per poll. Authorization is
 *  `AuthorizedBackend`'s job; this layer trusts the ids it is handed. */
function refuseUnmanaged(analysis: Analysis, message: string): void {
  if (!isManagedSession(analysis.sessionId))
    throw new UnmanagedSessionError(message);
}

export class FixtureDataPlane implements AnalysisDataPlane {
  private readonly entries = new Map<string, Entry>();
  private counter = 0;

  /** Seeds the prior analyses. A finished run is seeded with the workspace repository its agent
   *  would have left, one publish per document version; every other run has published nothing, so
   *  its repository does not exist yet. */
  constructor(private readonly workspace: FixtureWorkspace) {
    const startup = Date.now();
    for (const seed of SEEDS) {
      const createdAt = new Date(startup - seed.agedHours * HOUR_MS);
      const entry = this.mint(
        seed.projectId,
        seed.inputs,
        seed.createdBy,
        createdAt,
        defaultSession(seed.inputs),
        seed.unmanaged ? null : NOTHING_STATED,
      );
      if (seed.reveal === "finished") {
        entry.run = { ...entry.run, revealed: SCRIPTED_STAGES };
        entry.revealedDocVersion = FINAL_DOC_VERSION;
        entry.publishedDocVersion = FINAL_DOC_VERSION;
        workspace.seedCommits(
          entry.analysis.id,
          finishedHistory(entry.analysis),
          createdAt,
        );
      } else if (seed.reveal === "refused") {
        entry.run = refusedRunState();
      } else if (seed.reveal !== "start") {
        entry.run = { ...entry.run, revealed: seed.reveal.heldAt, held: true };
      }
    }
  }

  /** Mint an analysis, hold it, and return its entry — the one place an id and a
   *  session are assigned, so seeded and created runs cannot drift apart. `run` is what the create
   *  states about its run, and the Analysis records the stated model or the default and the stated
   *  level or the fixture's. A null `run` is a run the platform does not hold, which records
   *  neither. */
  private mint(
    projectId: string,
    inputs: AnalysisInputs,
    createdBy: string,
    createdAt: Date,
    session: SessionAttributes,
    run: RunSettings | null,
  ): Entry {
    this.counter += 1;
    const analysis = create(AnalysisSchema, {
      id: `an_${this.counter}`,
      sessionId:
        run === null
          ? `${UNMANAGED_SESSION_PREFIX}${this.counter}`
          : `sess_${this.counter}`,
      projectId,
      inputs,
      createdBy,
      createdAt: timestampFromDate(createdAt),
      ...(run !== null && {
        modelId: run.modelId ?? FIXTURE_MODELS[0],
        effort:
          run.effort === Effort.UNSPECIFIED
            ? FIXTURE_DEFAULT_EFFORT
            : run.effort,
      }),
    });
    const entry: Entry = {
      analysis,
      session,
      run: initialRunState(),
      revealedDocVersion: 0,
      publishedDocVersion: 0,
    };
    this.entries.set(analysis.id, entry);
    return entry;
  }

  private require(analysisId: string): Entry {
    const entry = this.entries.get(analysisId);
    if (!entry) {
      throw new ResourceNotFoundError(`analysis not found: ${analysisId}`);
    }
    return entry;
  }

  /** Mint an Analysis in `projectId` that no session drives, its repository one agent commit of
   *  `files`: a working document and no conversation, which the widget browser opens its examples
   *  in. With a `familyId` the Analysis is a case analysis of that family, and a free-form one for
   *  null. The repository is the fixture's in-memory one, so a curator's ticks and notes land there
   *  and go with the process. */
  seedDocument(
    projectId: string,
    prompt: string,
    files: SeedFiles,
    familyId: string | null,
  ): Analysis {
    const createdAt = new Date();
    const inputs =
      familyId === null ? freeForm(prompt) : caseAnalysis(familyId);
    const entry = this.mint(
      projectId,
      inputs,
      // Offline, every request is the dev user's, the one that asks for a document included.
      DEV_USER_EMAIL,
      createdAt,
      defaultSession(inputs),
      null,
    );
    // The scripted run has nothing left to push over the seeded document.
    entry.revealedDocVersion = FINAL_DOC_VERSION;
    entry.publishedDocVersion = FINAL_DOC_VERSION;
    this.workspace.seedCommits(
      entry.analysis.id,
      [{ files, author: AGENT, message: prompt }],
      createdAt,
    );
    return entry.analysis;
  }

  async createAnalysis(input: CreateAnalysisInput): Promise<CreatedAnalysis> {
    const entry = this.mint(
      input.projectId,
      input.inputs,
      input.userEmail,
      new Date(),
      input.session,
      input.run,
    );
    return {
      analysis: entry.analysis,
      session: this.sessionOf(entry.analysis.id),
    };
  }

  offeredModels(): readonly string[] {
    return FIXTURE_MODELS;
  }

  /** The attributes stored with an Analysis's session, which the live adapter writes to the row
   *  the auth service resolves. Raises `ResourceNotFoundError` for an unknown Analysis. */
  sessionOf(analysisId: string): SessionAttributes {
    return this.require(analysisId).session;
  }

  async listAnalysesIn(projectIds: readonly string[]): Promise<Analysis[]> {
    const scope = new Set(projectIds);
    return [...this.entries.values()]
      .map((entry) => entry.analysis)
      .filter((analysis) => scope.has(analysis.projectId))
      .sort((a, b) => createdMs(b) - createdMs(a));
  }

  async getAnalysis(analysisId: string): Promise<Analysis> {
    return this.require(analysisId).analysis;
  }

  async pollEvents(analysis: Analysis): Promise<PollResponse> {
    const entry = this.require(analysis.id);
    if (!isManagedSession(analysis.sessionId)) {
      // No session here to read, and the document keeps advancing — the live adapter's answer.
      entry.revealedDocVersion = FINAL_DOC_VERSION;
      this.publishRevealed(entry);
      return create(PollResponseSchema, { events: [] });
    }
    entry.run = afterPoll(entry.run);
    const tick = timelineAt(entry.analysis, entry.run);
    if (tick.documentVersion > entry.revealedDocVersion) {
      entry.revealedDocVersion = tick.documentVersion;
    }
    this.publishRevealed(entry);
    return create(PollResponseSchema, { events: tick.events });
  }

  /** Push each document version the reveal has released and the agent has not pushed yet, one
   *  publish per version, dated a minute apart from the run's creation as a seeded history is. */
  private publishRevealed(entry: Entry): void {
    const created = createdMs(entry.analysis);
    while (entry.publishedDocVersion < entry.revealedDocVersion) {
      const version = entry.publishedDocVersion + 1;
      this.workspace.agentPublishes(
        entry.analysis.id,
        COLLABORATIVE_BRANCH,
        documentFiles(entry.analysis, version),
        new Date(created + (version - 1) * 60_000),
      );
      entry.publishedDocVersion = version;
    }
  }

  /** A spawned thread's body at the run's current reveal. A read: it advances nothing,
   *  so expanding a card never moves the run it belongs to. */
  async getThread(
    analysis: Analysis,
    threadId: string,
  ): Promise<ThreadResponse> {
    const entry = this.require(analysis.id);
    refuseUnmanaged(
      analysis,
      "this run is driven outside the workbench and has no threads here",
    );
    const events = threadTimeline(entry.analysis, entry.run, threadId);
    if (events === null) {
      throw new ResourceNotFoundError(`thread not found: ${threadId}`);
    }
    return create(ThreadResponseSchema, { events });
  }

  async steerAnalysis(analysis: Analysis, text: string): Promise<void> {
    const entry = this.require(analysis.id);
    refuseUnmanaged(
      analysis,
      "this run is driven outside the workbench and takes no turns from here",
    );
    if (text.trim() === "") {
      throw new Error("refusing a blank curator turn");
    }
    if (awaitingToolResult(entry.analysis, entry.run)) {
      throw new SessionBusyError(`analysis ${analysis.id} is mid-step`);
    }
    entry.run = steered(entry.run, text);
  }

  async interruptAnalysis(analysis: Analysis): Promise<void> {
    const entry = this.require(analysis.id);
    refuseUnmanaged(
      analysis,
      "this run is driven outside the workbench and cannot be interrupted from here",
    );
    // A settled run no-ops inside `interrupted`, as the live API treats an idle
    // session; racing a completing step is safe on either backend.
    entry.run = interrupted(entry.run);
  }
}

/** Milliseconds since epoch for an analysis's created_at Timestamp — the list sort
 *  key (newest first). */
function createdMs(analysis: Analysis): number {
  return analysis.createdAt ? timestampDate(analysis.createdAt).getTime() : 0;
}
