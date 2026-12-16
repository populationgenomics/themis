import type {
  DescribeProjectFamilyResponse,
  ListProjectFamiliesResponse,
} from "@/models/sample-metadata";
import type {
  ListPacksResponse,
  PublishIntent,
  PublishResponse,
  RefDocSnapshot,
} from "@/models/sheaf";
import type {
  Analysis,
  AnalysisInputs,
  PollResponse,
  Project,
  StoredConversation,
  ThreadResponse,
  WorkspaceTip,
} from "@/models/workbench";
import {
  ClientInputError,
  isUndecodableAnalysisError,
  isWorkspaceDamagedError,
  ResourceNotFoundError,
} from "./errors";
import type {
  AnalysisDataPlane,
  CreatedAnalysis,
  DocumentFiles,
  DocumentSeeding,
  ProjectFamiliesPort,
  ProjectMembership,
  ReadsFile,
  ReadsPort,
  RunSettings,
  SessionAttributes,
  WorkspaceRepository,
} from "./ports";
import type { RangedBytes, RangedRead } from "./ranged-read";
import { damagedTip, readTip, unavailableTip } from "./workspace";

// The authorization chokepoint (docs/design/workspace-model.md Authorization;
// docs/design/security.md). Wraps the raw data plane, workspace repository, family port and reads port and admits
// every access only for the bound user: create, seed, list and the family reads name a Project the
// user must belong to, and a point access must clear the analysis's Project-membership check. `userContext` is the sole
// constructor, so a route never reaches the data plane unscoped.

export class AuthorizedBackend {
  constructor(
    private readonly data: AnalysisDataPlane,
    private readonly workspace: WorkspaceRepository,
    private readonly documents: DocumentSeeding | null,
    /** Built on a family method's first call and not before, so a deployment whose configuration
     *  cannot build it fails those methods and no other. */
    private readonly families: () => ProjectFamiliesPort,
    /** Built on the first read of a sample's reads, as `families` is on its first call. */
    private readonly reads: () => ReadsPort,
    private readonly membership: ProjectMembership,
    private readonly userEmail: string,
    private readonly pollTipBudgetMs: number,
  ) {}

  async listProjects(): Promise<Project[]> {
    return this.membership.projects();
  }

  /** Create an Analysis in a Project the user belongs to. A model that the deployment does not
   *  offer is refused as the caller's error, and nothing is created. The refusal repeats neither
   *  the offered ids nor the stated one (docs/design/agent-runtime.md, "The model and effort of an
   *  Analysis"). */
  async createAnalysis(input: {
    inputs: AnalysisInputs;
    projectId: string;
    session: SessionAttributes;
    run: RunSettings;
  }): Promise<CreatedAnalysis> {
    this.requireMemberOf(input.projectId);
    const { modelId } = input.run;
    if (modelId !== undefined && !this.data.offeredModels().includes(modelId)) {
      throw new ClientInputError(
        "model_id names no model that this deployment offers",
      );
    }
    return this.data.createAnalysis({
      inputs: input.inputs,
      projectId: input.projectId,
      userEmail: this.userEmail,
      session: input.session,
      run: input.run,
    });
  }

  /** The ids of the models the deployment offers for an Analysis, the default first. They are
   *  for members only, so the caller names a Project they belong to. */
  async offeredModels(projectId: string): Promise<readonly string[]> {
    this.requireMemberOf(projectId);
    return this.data.offeredModels();
  }

  /** Open `files` as a new Analysis that no run drives, in the Project the backend seeds documents
   *  into, which the user must belong to: a case analysis of the family `familyId` names, or a
   *  free-form one for null. Raises on a backend that seeds none, the live one. */
  async seedDocument(
    prompt: string,
    files: DocumentFiles,
    familyId: string | null,
  ): Promise<Analysis> {
    if (this.documents === null) {
      throw new Error("this backend does not seed documents");
    }
    const { projectId } = this.documents;
    this.requireMemberOf(projectId);
    return this.documents.seedDocument(projectId, prompt, files, familyId);
  }

  async listAnalyses(projectId: string): Promise<Analysis[]> {
    this.requireMemberOf(projectId);
    return this.data.listAnalysesIn([projectId]);
  }

  /** Every Analysis the user can reach, newest first — what the Projects page counts
   *  and dates each Project by. One read over the whole membership, not one per
   *  Project. */
  async listAllAnalyses(): Promise<Analysis[]> {
    const projects = this.membership.projects();
    return this.data.listAnalysesIn(projects.map((p) => p.id));
  }

  async getAnalysis(analysisId: string): Promise<Analysis> {
    return this.authorizedAnalysis(analysisId);
  }

  /** One liveness tick: the conversation after `cursor`, and where the workspace repository's
   *  collaborative branch stands. A damaged ref document is reported as damaged, and one the tick
   *  cannot read within `pollTipBudgetMs` as unavailable; either way the conversation still
   *  arrives (the `PollResponse.workspace_tip` proto comment). */
  async pollEvents(
    analysisId: string,
    cursor: bigint | undefined,
    signal: AbortSignal,
  ): Promise<PollResponse> {
    const analysis = await this.authorizedAnalysis(analysisId);
    const [response, workspaceTip] = await Promise.all([
      this.data.pollEvents(analysis, cursor, signal),
      this.workspaceTip(analysis, signal),
    ]);
    response.workspaceTip = workspaceTip;
    return response;
  }

  /** The Poll's tip. A read that fails is logged, as the fault it is, and answered as damaged when
   *  the service found the document damaged, else as unavailable; running out of the budget is such
   *  a failure. One the caller abandoned propagates, since no answer reaches anyone. */
  private async workspaceTip(
    analysis: Analysis,
    signal: AbortSignal,
  ): Promise<WorkspaceTip> {
    const budget = AbortSignal.any([
      signal,
      AbortSignal.timeout(this.pollTipBudgetMs),
    ]);
    try {
      return readTip(await this.workspace.readRefDoc(analysis, budget));
    } catch (error) {
      if (signal.aborted) throw error;
      if (budget.aborted) {
        console.error(
          `the workspace ref document of ${analysis.id} did not read within ${this.pollTipBudgetMs} ms`,
        );
        return unavailableTip();
      }
      if (isWorkspaceDamagedError(error)) {
        console.error(
          `the workspace ref document of ${analysis.id} is damaged`,
          error,
        );
        return damagedTip();
      }
      console.error(
        `the workspace ref document of ${analysis.id} is unreadable`,
        error,
      );
      return unavailableTip();
    }
  }

  /** One sub-agent's own stream after `cursor`. A point access like the poll's; the thread is
   *  looked up in the session storage of the resolved row (the `ThreadRequest` proto comment). */
  async getThread(
    analysisId: string,
    threadId: string,
    cursor: bigint | undefined,
  ): Promise<ThreadResponse> {
    return this.data.getThread(
      await this.authorizedAnalysis(analysisId),
      threadId,
      cursor,
    );
  }

  /** Store a curator turn for an Analysis's agent. Authorized exactly as a point read is: a
   *  non-member is answered not-found, and the turn is never stored. */
  async steerAnalysis(
    analysisId: string,
    text: string,
    turnId: string,
  ): Promise<void> {
    return this.data.steerAnalysis(
      await this.authorizedAnalysis(analysisId),
      text,
      turnId,
    );
  }

  /** One conversation's stored records, authorized as a point read is. */
  async readStoredConversation(
    analysisId: string,
    threadId: string | undefined,
    cursor: bigint | undefined,
  ): Promise<StoredConversation> {
    return this.data.readStoredConversation(
      await this.authorizedAnalysis(analysisId),
      threadId,
      cursor,
    );
  }

  /** Halt a running Analysis's current step, authorized as a point read is. Returns whether the
   *  call stored an interrupt, or a call before it under the same `interruptId` did. */
  async interruptAnalysis(
    analysisId: string,
    interruptId?: string,
  ): Promise<boolean> {
    return this.data.interruptAnalysis(
      await this.authorizedAnalysis(analysisId),
      interruptId,
    );
  }

  /** The workspace repository's ref document, for the browser's copy of it. */
  async readWorkspaceRefDoc(
    analysisId: string,
    signal: AbortSignal,
  ): Promise<RefDocSnapshot> {
    return this.workspace.readRefDoc(
      await this.authorizedAnalysis(analysisId),
      signal,
    );
  }

  /** Publish a curator's commit. Authorized as a point read is, so a non-member's bytes never reach
   *  the repository. */
  async publishWorkspace(
    analysisId: string,
    intent: PublishIntent,
    packs: readonly Uint8Array[],
  ): Promise<PublishResponse> {
    return this.workspace.publish(
      await this.authorizedAnalysis(analysisId),
      intent,
      packs,
    );
  }

  /** The size of every pack the workspace repository's ref document lists. */
  async listWorkspacePacks(
    analysisId: string,
    signal: AbortSignal,
  ): Promise<ListPacksResponse> {
    return this.workspace.listPacks(
      await this.authorizedAnalysis(analysisId),
      signal,
    );
  }

  /** One pack of the workspace repository, as a stream of its bytes. Authorized on every call as a
   *  point read is, so each pack a copy downloads is checked against the caller's membership as it
   *  is asked for. */
  async readWorkspacePack(
    analysisId: string,
    packId: string,
    signal: AbortSignal,
  ): Promise<ReadableStream<Uint8Array>> {
    return this.workspace.readPack(
      await this.authorizedAnalysis(analysisId),
      packId,
      signal,
    );
  }

  /** The families of a Project's dataset. The Project is the caller's to name only once they are
   *  found to be a member of it: the sample metadata service trusts the Project it is given
   *  (docs/design/project-families.md). */
  async listProjectFamilies(
    projectId: string,
    signal: AbortSignal,
  ): Promise<ListProjectFamiliesResponse> {
    this.requireMemberOf(projectId);
    return this.families().listProjectFamilies(projectId, signal);
  }

  /** One family's clinical record, under the membership check of `listProjectFamilies`. */
  async describeProjectFamily(
    projectId: string,
    familyId: string,
    signal: AbortSignal,
  ): Promise<DescribeProjectFamilyResponse> {
    this.requireMemberOf(projectId);
    return this.families().describeProjectFamily(projectId, familyId, signal);
  }

  /** One file of the aligned reads of a sample of the family an Analysis is about, or a part of it
   *  (docs/design/access-control.md, "The web tier serves a family's reads to a member of the
   *  Project"). Authorized as a point read is, on every read. The Project and the family are the
   *  Analysis's own, so the caller names a sample and nothing else; an Analysis whose scenario names
   *  no family has no reads, and is answered not-found, as a sample that is not the family's is by
   *  the port. */
  async readSampleReads(
    analysisId: string,
    sampleId: string,
    file: ReadsFile,
    read: RangedRead,
  ): Promise<RangedBytes> {
    const analysis = await this.authorizedAnalysis(analysisId);
    const scenario = analysis.inputs?.scenario;
    if (scenario?.case !== "caseAnalysis") {
      throw new ResourceNotFoundError(
        `analysis ${analysisId} names no family, so it has no reads`,
      );
    }
    return this.reads().readSampleReads(
      {
        projectId: analysis.projectId,
        familyId: scenario.value.familyId,
        sampleId,
      },
      file,
      read,
    );
  }

  /** Authorize a point access and hand back the row it authorized against: the
   *  analysis's Project must be one the user belongs to. A non-member is answered
   *  with not-found, never a distinguishable 403 — a caller must not learn an
   *  analysis outside their Projects exists. The row is handed on rather than
   *  re-read: a poll tick every 2.5s would otherwise query it twice. */
  private async authorizedAnalysis(analysisId: string): Promise<Analysis> {
    let analysis: Analysis;
    try {
      analysis = await this.data.getAnalysis(analysisId);
    } catch (e) {
      // An unreadable payload still authorizes: the error carries the row's Project, so a non-member
      // gets the same not-found as an unknown id and cannot tell the row exists. A member sees the
      // fault, which is theirs to know about.
      if (isUndecodableAnalysisError(e)) {
        if (!this.membership.isMember(e.projectId)) {
          throw new ResourceNotFoundError(`analysis not found: ${analysisId}`);
        }
      }
      throw e;
    }
    if (!this.membership.isMember(analysis.projectId)) {
      throw new ResourceNotFoundError(`analysis not found: ${analysisId}`);
    }
    return analysis;
  }

  /** Authorize access to a named Project: the caller must belong to it. A non-member
   *  Project is answered not-found for the same existence-hiding reason — a caller
   *  must not learn a Project outside their membership exists. */
  private requireMemberOf(projectId: string): void {
    if (!this.membership.isMember(projectId)) {
      throw new ResourceNotFoundError(`project not found: ${projectId}`);
    }
  }
}
