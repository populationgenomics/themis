import { randomUUID } from "node:crypto";
import { create } from "@bufbuild/protobuf";
import { timestampFromDate, timestampFromMs } from "@bufbuild/protobuf/wkt";
import { Code } from "@connectrpc/connect";
import {
  authoredCode,
  interruptMessage,
  interruptRequestId,
  KICKOFF_REQUEST_ID,
  kickoffMessage,
  steerMessage,
  steerRequestId,
  storedWithoutWakeUp,
} from "@themis/session-storage/inbound";
import type { BuildRecord } from "@themis/session-storage/provenance";
import { DEFAULT_EFFORT, namedEffort } from "@/lib/effort";
import {
  hasSessionStorage,
  isMintedSessionId,
  mintedSessionId,
} from "@/lib/harness";
import {
  type Analysis,
  AnalysisSchema,
  type PollResponse,
  PollResponseSchema,
  type StoredConversation,
  StoredConversationSchema,
  StoredSessionState_WorkerOutcome_Kind,
  type ThreadResponse,
  ThreadResponseSchema,
} from "@/models/workbench";
import { storedAgentTurn } from "../../conversation/agent-turn";
import { pollReply, threadReply } from "../../conversation/projection";
import type {
  InboundTurn,
  SessionState,
  WorkerOutcome,
} from "../../conversation/snapshot";
import { storedLeaseState } from "../../conversation/stored";
import {
  NO_CONVERSATION,
  requireSessionStorage,
  threadConversation,
} from "../../conversation/threads";
import {
  ClientInputError,
  ResourceNotFoundError,
  SessionStoreUnavailableError,
} from "../../errors";
import { kickoffText } from "../../kickoff";
import type {
  AnalysisDataPlane,
  CreateAnalysisInput,
  CreatedAnalysis,
} from "../../ports";
import { type BearerDeriver, hashBearer } from "./derive";
import {
  BEHIND_EVERYTHING,
  ROOT_CONVERSATION,
  type SessionStoreAdapter,
  type StoredRead,
} from "./session-store";
import type { Sql } from "./sql";

// The raw `AnalysisDataPlane` of a deployment: Cloud SQL for the Analysis's rows, a KMS-derived
// session token, and the session store for the Analysis's conversation
// (docs/design/conversation-view.md). Authorization is the AuthorizedBackend decorator's job; this
// layer trusts the (user, project) its caller resolved.

export class DataPlane implements AnalysisDataPlane {
  /** `modelIds` are the ids of the models the deployment offers, the default first. */
  constructor(
    private readonly sessions: SessionStoreAdapter,
    private readonly deriver: BearerDeriver,
    private readonly sql: Sql,
    private readonly modelIds: readonly string[],
  ) {}

  offeredModels(): readonly string[] {
    return this.modelIds;
  }

  /** Writes the Analysis's two rows and then stores its kickoff. A kickoff that could not be
   *  stored fails the create and leaves the rows: the first read of the Analysis's conversation
   *  stores it (`pollEvents`). */
  async createAnalysis(input: CreateAnalysisInput): Promise<CreatedAnalysis> {
    const analysisId = `an_${randomUUID()}`;
    const sessionId = mintedSessionId(randomUUID());
    const { session } = input;
    const modelId = input.run.modelId ?? this.modelIds[0];
    const effort = namedEffort(input.run.effort) ?? DEFAULT_EFFORT;
    const bearer = await this.deriver.deriveBearer(sessionId);
    const createdAt = await this.sql.insertAnalysis({
      id: analysisId,
      sessionId,
      projectId: input.projectId,
      inputs: input.inputs,
      createdBy: input.userEmail,
      tokenHash: hashBearer(bearer),
      session,
      modelId,
      effortLevel: effort.level,
    });
    const analysis = create(AnalysisSchema, {
      id: analysisId,
      sessionId,
      projectId: input.projectId,
      inputs: input.inputs,
      createdBy: input.userEmail,
      createdAt: timestampFromDate(createdAt),
      modelId,
      effort: effort.effort,
    });
    try {
      await this.storeKickoff(analysis);
    } catch (error) {
      console.error(
        `analysis ${analysisId} is created without a stored kickoff; its first poll stores it`,
      );
      throw error;
    }
    return { analysis, session };
  }

  async listAnalysesIn(projectIds: readonly string[]): Promise<Analysis[]> {
    return this.sql.listAnalysesIn(projectIds);
  }

  async getAnalysis(analysisId: string): Promise<Analysis> {
    return this.sql.getAnalysis(analysisId);
  }

  async pollEvents(
    analysis: Analysis,
    cursor: bigint | undefined,
    signal?: AbortSignal,
  ): Promise<PollResponse> {
    // The workspace tip rides on this response, so an Analysis with no conversation here still
    // answers.
    if (!hasSessionStorage(analysis.sessionId)) {
      return create(PollResponseSchema, { live: {} });
    }
    let read = await this.sessions.readConversationPage(
      analysis,
      ROOT_CONVERSATION,
      cursor,
      signal,
    );
    if (kickoffMissing(analysis, read.exists, read.snapshot.session)) {
      await this.storeKickoff(analysis);
      read = await this.sessions.readConversationPage(
        analysis,
        ROOT_CONVERSATION,
        cursor,
        signal,
      );
    }
    return create(
      PollResponseSchema,
      pollReply(read.snapshot, cursor, read.agentTurn),
    );
  }

  async getThread(
    analysis: Analysis,
    threadId: string,
    cursor: bigint | undefined,
  ): Promise<ThreadResponse> {
    requireSessionStorage(analysis, NO_CONVERSATION.thread);
    const read = await this.sessions.readConversationPage(
      analysis,
      threadConversation(threadId),
      cursor,
    );
    if (!read.exists) {
      throw new ResourceNotFoundError(`thread not found: ${threadId}`);
    }
    return create(ThreadResponseSchema, threadReply(read.snapshot, cursor));
  }

  async steerAnalysis(
    analysis: Analysis,
    text: string,
    turnId: string,
  ): Promise<void> {
    requireSessionStorage(analysis, NO_CONVERSATION.steer);
    await this.append(analysis, steerRequestId(turnId), steerMessage(text));
  }

  async interruptAnalysis(
    analysis: Analysis,
    interruptId?: string,
  ): Promise<boolean> {
    requireSessionStorage(analysis, NO_CONVERSATION.interrupt);
    const requestId = interruptRequestId(interruptId ?? randomUUID());
    // A repeat of a call that stored its interrupt, whether a worker has taken the interrupt or
    // not. The append is sent again: it stores nothing, and it enqueues the wake-up that the
    // first call may have failed to enqueue.
    const repeated =
      interruptId !== undefined &&
      (await this.sessions.holdsInbound(analysis, requestId));
    if (!repeated) {
      const read = await this.sessions.readConversation(
        analysis,
        ROOT_CONVERSATION,
        BEHIND_EVERYTHING,
      );
      // Nothing to stop: a stored interrupt would start a worker only to find that out.
      if (read.interruptDue !== true) return false;
    }
    await this.append(analysis, requestId, interruptMessage());
    return true;
  }

  async readStoredConversation(
    analysis: Analysis,
    threadId: string | undefined,
    cursor: bigint | undefined,
  ): Promise<StoredConversation> {
    requireSessionStorage(analysis, NO_CONVERSATION.stored);
    const conversationId =
      threadId === undefined ? ROOT_CONVERSATION : threadConversation(threadId);
    let read = await this.sessions.readStored(analysis, conversationId, cursor);
    if (threadId !== undefined && !read.exists) {
      throw new ResourceNotFoundError(`thread not found: ${threadId}`);
    }
    if (
      threadId === undefined &&
      kickoffMissing(analysis, read.exists, read.session)
    ) {
      await this.storeKickoff(analysis);
      read = await this.sessions.readStored(analysis, conversationId, cursor);
    }
    return create(StoredConversationSchema, storedConversation(read));
  }

  /** Store a steer or an interrupt, with the session store's answers as the caller reads them.
   *  NOT_FOUND says that the Analysis's row has gone since the caller read it, which is answered
   *  as an Analysis that does not exist. ALREADY_EXISTS says that the request id is stored with
   *  another message, which is the caller's fault. The service's own UNAVAILABLE says that the
   *  message is stored and no wake-up was enqueued, which a repeat of the call enqueues. */
  private async append(
    analysis: Analysis,
    requestId: string,
    message: Parameters<SessionStoreAdapter["appendInbound"]>[2],
  ): Promise<void> {
    try {
      await this.sessions.appendInbound(analysis, requestId, message);
    } catch (error) {
      switch (authoredCode(error)) {
        case Code.NotFound:
          throw new ResourceNotFoundError(`analysis not found: ${analysis.id}`);
        case Code.AlreadyExists:
          throw new ClientInputError(
            "the request id was already used for a different message",
          );
        case Code.Unavailable:
          throw new SessionStoreUnavailableError(
            `the message ${requestId} of analysis ${analysis.id} is stored without a wake-up`,
            { cause: error },
          );
        default:
          throw error;
      }
    }
  }

  /** Store the Analysis's kickoff, rendered from its row: the same message whenever it is called,
   *  under the one request id a kickoff has, so a repeat stores nothing. An append that fails is
   *  repeated once, unless the failure is the session store's verdict on the request: a lost reply
   *  can be of a kickoff that was stored, and a kickoff that is stored while its wake-up could not
   *  be enqueued is enqueued by the repeat. If the repeat ends with the kickoff stored and no
   *  wake-up, the kickoff still counts as stored, and the session store's sweep starts the
   *  worker. */
  private async storeKickoff(analysis: Analysis): Promise<void> {
    const effort = namedEffort(analysis.effort);
    if (
      analysis.inputs === undefined ||
      analysis.modelId === undefined ||
      effort === undefined
    ) {
      throw new Error(
        `analysis ${analysis.id} states no inputs, no model or no effort level to kick off with`,
      );
    }
    const message = kickoffMessage({
      text: kickoffText(analysis.inputs),
      modelId: analysis.modelId,
      effort: effort.level,
    });
    const append = () =>
      this.sessions.appendInbound(analysis, KICKOFF_REQUEST_ID, message);
    try {
      await append();
    } catch (error) {
      const stored = storedWithoutWakeUp(error);
      if (authoredCode(error) !== undefined && !stored) throw error;
      try {
        await append();
      } catch (again) {
        // The first answer said that the kickoff is stored, whatever the repeat ended with.
        if (!stored && !storedWithoutWakeUp(again)) throw again;
        console.warn(
          `the kickoff of analysis ${analysis.id} is stored without a wake-up`,
        );
      }
    }
  }
}

/** Whether the Analysis's session holds nothing of its kickoff: no conversation, and no kickoff
 *  that waits or failed. Only a create whose append failed leaves that, so it is asked only of a
 *  session id that this web tier minted. */
function kickoffMissing(
  analysis: Analysis,
  conversationExists: boolean,
  session: SessionState,
): boolean {
  const isKickoff = (inbound: { turn: InboundTurn }) =>
    inbound.turn.kind === "kickoff";
  return (
    isMintedSessionId(analysis.sessionId) &&
    !conversationExists &&
    !session.unread.some(isKickoff) &&
    !session.failed.some(isKickoff)
  );
}

const OUTCOME_KINDS: Readonly<
  Record<WorkerOutcome["kind"], StoredSessionState_WorkerOutcome_Kind>
> = {
  startFailed: StoredSessionState_WorkerOutcome_Kind.START_FAILED,
  workspaceNotSaved: StoredSessionState_WorkerOutcome_Kind.WORKSPACE_NOT_SAVED,
  unknown: StoredSessionState_WorkerOutcome_Kind.UNSPECIFIED,
};

function storedBuild(build: BuildRecord) {
  return {
    since: timestampFromMs(build.since),
    imageCommit: build.imageCommit,
    libraryVersion: build.piVersion,
    skills: build.skills,
  };
}

function storedConversation(read: StoredRead) {
  const { session } = read;
  return {
    entries: [...read.entries],
    cursor: read.lastEntryId,
    moreEntries: read.moreEntries,
    settings: read.settings,
    liveState: read.liveState,
    threadIds: read.children.map(String),
    session: {
      leaseState: storedLeaseState(session.leaseState),
      builds: read.builds.map(storedBuild),
      lastOutcome:
        session.lastOutcome === undefined
          ? undefined
          : {
              kind: OUTCOME_KINDS[session.lastOutcome.kind],
              detail: session.lastOutcome.detail,
            },
      startLimitReached: session.startLimitReached,
    },
    submissions: [...read.submissions],
    agentTurn: storedAgentTurn(read.agentTurn),
  };
}
