import { randomUUID } from "node:crypto";
import { create } from "@bufbuild/protobuf";
import { timestampFromDate } from "@bufbuild/protobuf/wkt";
import { effortOfLevel } from "@/lib/effort";
import { isManagedSession } from "@/lib/harness";
import {
  type Analysis,
  AnalysisSchema,
  type PollResponse,
  PollResponseSchema,
  type ThreadResponse,
  ThreadResponseSchema,
} from "@/models/workbench";
import { UnmanagedSessionError } from "../../errors";
import { kickoffText } from "../../kickoff";
import type {
  AnalysisDataPlane,
  CreateAnalysisInput,
  CreatedAnalysis,
} from "../../ports";
import type { AnthropicClient } from "./client";
import { type BearerDeriver, hashBearer } from "./derive";
import { recordedRun, type Sql } from "./sql";

// The raw `AnalysisDataPlane` over the self-hosted data plane: Anthropic session control, a
// KMS-derived bearer, Cloud SQL persistence. Authorization is the
// AuthorizedBackend decorator's job; this layer trusts the (user, project) its caller resolved.

/** Refuse a call that needs the platform's session for a run the platform does not hold. */
function refuseUnmanaged(analysis: Analysis, message: string): void {
  if (!isManagedSession(analysis.sessionId))
    throw new UnmanagedSessionError(message);
}

const NO_THREADS =
  "this run is driven outside the workbench and has no threads here";
const NO_STEER =
  "this run is driven outside the workbench and takes no turns from here";
const NO_INTERRUPT =
  "this run is driven outside the workbench and cannot be interrupted from here";

export class DataPlane implements AnalysisDataPlane {
  /** `modelIds` are the ids of the models the deployment offers, the default first. */
  constructor(
    private readonly anthropic: AnthropicClient,
    private readonly deriver: BearerDeriver,
    private readonly sql: Sql,
    private readonly modelIds: readonly string[],
  ) {}

  offeredModels(): readonly string[] {
    return this.modelIds;
  }

  async createAnalysis(input: CreateAnalysisInput): Promise<CreatedAnalysis> {
    const analysisId = `an_${randomUUID()}`;
    // The model and the level stored and answered are the provider's record of the session.
    const { sessionId, modelId, effortLevel } =
      await this.anthropic.createSession(kickoffText(input.inputs), input.run);
    const bearer = await this.deriver.deriveBearer(sessionId);
    // The one value the insert binds and the caller is answered with.
    const { session } = input;
    const stored = { modelId, effortLevel: effortLevel ?? null };
    const createdAt = await this.sql.insertAnalysis({
      id: analysisId,
      sessionId,
      projectId: input.projectId,
      inputs: input.inputs,
      createdBy: input.userEmail,
      tokenHash: hashBearer(bearer),
      session,
      ...stored,
    });
    if (
      stored.effortLevel !== null &&
      effortOfLevel(stored.effortLevel) === undefined
    ) {
      // Said once, here: every read of the row maps the word without a line.
      console.warn(
        `analysis ${analysisId} is stored with the effort level ${JSON.stringify(stored.effortLevel)}, which the Effort enum does not name`,
      );
    }
    return {
      analysis: create(AnalysisSchema, {
        id: analysisId,
        sessionId,
        projectId: input.projectId,
        inputs: input.inputs,
        createdBy: input.userEmail,
        createdAt: timestampFromDate(createdAt),
        ...recordedRun(stored.modelId, stored.effortLevel),
      }),
      session,
    };
  }

  async listAnalysesIn(projectIds: readonly string[]): Promise<Analysis[]> {
    return this.sql.listAnalysesIn(projectIds);
  }

  async getAnalysis(analysisId: string): Promise<Analysis> {
    return this.sql.getAnalysis(analysisId);
  }

  async pollEvents(analysis: Analysis): Promise<PollResponse> {
    // The workspace tip rides on this response, so a run with no session here still has to answer:
    // skipping the read is what leaves the document pane a tip to follow.
    const events = isManagedSession(analysis.sessionId)
      ? (await this.anthropic.listEvents(analysis.sessionId)).events
      : [];
    // The full event list replaces the client's set by id each tick; the event log
    // has no since-cursor, so the whole log is re-projected each poll.
    return create(PollResponseSchema, { events });
  }

  async getThread(
    analysis: Analysis,
    threadId: string,
  ): Promise<ThreadResponse> {
    refuseUnmanaged(analysis, NO_THREADS);
    return create(ThreadResponseSchema, {
      events: await this.anthropic.listThreadEvents(
        analysis.sessionId,
        threadId,
      ),
    });
  }

  async steerAnalysis(analysis: Analysis, text: string): Promise<void> {
    refuseUnmanaged(analysis, NO_STEER);
    await this.anthropic.sendUserMessage(analysis.sessionId, text);
  }

  async interruptAnalysis(analysis: Analysis): Promise<void> {
    refuseUnmanaged(analysis, NO_INTERRUPT);
    await this.anthropic.sendInterrupt(analysis.sessionId);
  }
}
