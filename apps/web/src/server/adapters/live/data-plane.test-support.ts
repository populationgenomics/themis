import { create } from "@bufbuild/protobuf";
import { timestampFromDate } from "@bufbuild/protobuf/wkt";
import {
  type CallOptions,
  Code,
  ConnectError,
  decodeBinaryHeader,
} from "@connectrpc/connect";
import { FakeSessionStore } from "@themis/session-storage/testing";
import { CallerClaimSchema } from "@/gen/themis/rpc/auth_pb";
import { effortOfLevel } from "@/lib/effort";
import { AnalysisSchema } from "@/models/workbench";
import { ResourceNotFoundError } from "../../errors";
import { DataPlane } from "./data-plane";
import type { BearerDeriver } from "./derive";
import { SessionStoreAdapter, type SessionStoreCalls } from "./session-store";
import type { InsertAnalysisInput, Sql } from "./sql";
import { CLAIM_METADATA } from "./workspace";

/** The models the stand-in deployment offers, the default first. */
export const OFFERED_MODELS: readonly string[] = ["model-a", "model-b"];

/** The session token the stand-in deriver gives a session id. */
export const tokenOf = (sessionId: string): string => `bearer-of-${sessionId}`;

export const DERIVER: BearerDeriver = {
  deriveBearer: async (sessionId) => tokenOf(sessionId),
};

/** The session store as the web tier reaches it: one fake store for each Analysis, chosen by the
 *  session token in the claim of a call, as the service chooses a session. `calls` lists the rpcs
 *  made, in order. */
export class FakeSessionStores {
  private readonly stores = new Map<string, FakeSessionStore>();
  readonly made: {
    rpc: "readTranscript" | "appendInbound" | "findInbound";
    token: string;
    /** How many documents the request said that the caller holds, for a read. */
    held: number;
    /** Whether the request asked for the conversation's submissions, for a read. */
    submissions: boolean;
  }[] = [];
  /** Set to fail every call with it, as a session store that cannot be reached does. */
  failure: Error | undefined;
  /** Set to have every store keep a message and fail to enqueue its wake-up. */
  wakeUpsFail = false;
  /** Set to have the next append stored and its reply lost on the way back. */
  loseNextReply = false;

  /** `replyByteBudget` is the size at which each store cuts a reply short. */
  constructor(private readonly replyByteBudget = 1 << 20) {}

  /** The store of the Analysis whose session id is `sessionId`. */
  of(sessionId: string): FakeSessionStore {
    return this.byToken(tokenOf(sessionId));
  }

  readonly calls: SessionStoreCalls = {
    readTranscript: async (request, options) => {
      const held = (request.documents ?? []).filter(
        (read) => read.held !== undefined,
      ).length;
      const token = this.called(
        "readTranscript",
        options,
        held,
        request.submissions !== undefined,
      );
      return this.byToken(token).client({}).readTranscript(request);
    },
    appendInbound: async (request, options) => {
      const store = this.byToken(
        this.called("appendInbound", options, 0, false),
      );
      store.failWakeUps(this.wakeUpsFail);
      const reply = await store.client({}).appendInbound(request);
      if (this.loseNextReply) {
        this.loseNextReply = false;
        throw new ConnectError("the connection was reset", Code.Unavailable);
      }
      return reply;
    },
    findInbound: async (request, options) => {
      const token = this.called("findInbound", options, 0, false);
      return this.byToken(token).client({}).findInbound(request);
    },
  };

  private byToken(token: string): FakeSessionStore {
    let store = this.stores.get(token);
    if (store === undefined) {
      store = new FakeSessionStore({
        replyByteBudget: this.replyByteBudget,
        now: () => new Date("2026-08-01T00:00:00Z"),
      });
      this.stores.set(token, store);
    }
    return store;
  }

  private called(
    rpc: "readTranscript" | "appendInbound" | "findInbound",
    options: CallOptions | undefined,
    held: number,
    submissions: boolean,
  ): string {
    const header = new Headers(options?.headers).get(CLAIM_METADATA);
    if (header === null) throw new Error(`${rpc} was called without a claim`);
    const claim = decodeBinaryHeader(header, CallerClaimSchema);
    if (claim.sessionToken === "") {
      throw new Error(`${rpc} was called without a session token`);
    }
    this.made.push({ rpc, token: claim.sessionToken, held, submissions });
    if (this.failure !== undefined) throw this.failure;
    return claim.sessionToken;
  }
}

const CREATED_AT = new Date("2026-08-01T00:00:00Z");

/** The live data plane over fake session stores and over stand-ins for KMS and the database.
 *  `rows` holds each create write, which fails with `writeFailure` where one is given, and the
 *  read of an Analysis's row answers from them. `sessions` is the text of every kickoff that a
 *  create has stored. */
export function creatingDataPlane(
  writeFailure?: Error,
  stores: FakeSessionStores = new FakeSessionStores(),
) {
  const rows: InsertAnalysisInput[] = [];
  const sql = {
    insertAnalysis: async (input: InsertAnalysisInput) => {
      if (writeFailure !== undefined) throw writeFailure;
      rows.push(input);
      return CREATED_AT;
    },
    getAnalysis: async (id: string) => {
      const row = rows.find((written) => written.id === id);
      if (row === undefined) {
        throw new ResourceNotFoundError(`analysis not found: ${id}`);
      }
      return create(AnalysisSchema, {
        id: row.id,
        sessionId: row.sessionId,
        projectId: row.projectId,
        inputs: row.inputs,
        createdBy: row.createdBy,
        createdAt: timestampFromDate(CREATED_AT),
        modelId: row.modelId,
        effort:
          row.effortLevel === null ? undefined : effortOfLevel(row.effortLevel),
      });
    },
  } as unknown as Sql;
  const sessions: string[] = [];
  const recording: SessionStoreCalls = {
    readTranscript: stores.calls.readTranscript,
    findInbound: stores.calls.findInbound,
    appendInbound: async (request, options) => {
      const reply = await stores.calls.appendInbound(request, options);
      const message = request.message as
        | { message?: { case?: string; value?: { text?: string } } }
        | undefined;
      if (message?.message?.case === "kickoff") {
        sessions.push(message.message.value?.text ?? "");
      }
      return reply;
    },
  };
  return {
    plane: new DataPlane(
      new SessionStoreAdapter(recording, DERIVER),
      DERIVER,
      sql,
      OFFERED_MODELS,
    ),
    stores,
    sessions,
    rows,
  };
}
