import Anthropic from "@anthropic-ai/sdk";
import { oidcFederationProvider } from "@anthropic-ai/sdk/lib/credentials/oidc-federation";
import type {
  BetaManagedAgentsSessionEvent,
  BetaManagedAgentsSessionStatusIdleEvent,
  BetaManagedAgentsSessionThreadStatusIdleEvent,
  EventSendParams,
} from "@anthropic-ai/sdk/resources/beta/sessions/events";
import type { BetaManagedAgentsSession } from "@anthropic-ai/sdk/resources/beta/sessions/sessions";
import { create, type MessageInitShape } from "@bufbuild/protobuf";
import { timestampFromDate } from "@bufbuild/protobuf/wkt";
import { GoogleAuth } from "google-auth-library";
import { type EffortLevel, namedEffort } from "@/lib/effort";
import {
  type ConversationEvent,
  ConversationEventSchema,
  SubAgentStatus,
} from "@/models/workbench";
import {
  ClientInputError,
  ResourceNotFoundError,
  SessionBusyError,
} from "../../errors";
import type { RunSettings } from "../../ports";
import { projectToolCall } from "../../tool-projection";
import type { AnthropicConfig } from "./config";

// The Managed Agents control/data plane over WIF Path B. Creates the agent session,
// kicks it off with the user's prompt as a `user.message`, and pages the
// session's event log — folding the raw beta events into the projected conversation
// stream: agent message → assistant, user message → user, a tool call
// (prebuilt `agent.tool_use` or the custom `shell` tool's `agent.custom_tool_use`)
// → a tool event paired with its later result, each spawned thread → one
// sub-agent card, and an idle whose turn was refused → a refusal line.
// A session runs on the agent as it is, or on an override of its model and effort level that the
// create request stated; the model and level that the provider records for it are returned either way.
// Stateless: `listEvents` re-pages the whole log each poll (the
// events API has no replay-since cursor); the client re-projects and the caller
// replaces by id. `listThreadEvents` pages one spawned thread's own log the same way
// (docs/design/conversation-view.md).

export const MANAGED_AGENTS_BETA = "managed-agents-2026-04-01";

/** The send body for one `user.message` turn. Seeding a new session and steering a
 *  running one are the same event, so both go through here — the blank check
 *  included, which keeps an empty turn off the wire on either path. A blank turn is a
 *  broken caller invariant, so it raises rather than borrowing the not-found that
 *  hides existence. */
function userMessageSend(text: string): EventSendParams {
  if (text.trim() === "") {
    throw new Error("refusing a blank user.message turn");
  }
  return {
    events: [{ type: "user.message", content: [{ type: "text", text }] }],
    betas: [MANAGED_AGENTS_BETA],
  };
}

// WIF Path B: the SDK exchanges a Google-signed OIDC ID token (minted for the
// runtime SA the federation rule pins) for a short-lived Anthropic token via the
// RFC 7523 jwt-bearer grant. google-auth requests the token with `format=full`, so
// it carries the `email` claim the rule matches.
const ANTHROPIC_AUDIENCE = "https://api.anthropic.com";

/** Build the Anthropic client on the federation credential provider. `apiKey` /
 *  `authToken` are pinned null so a stray `ANTHROPIC_*` env can never outrank WIF
 *  (the SDK wraps `credentials` in its own refreshing token cache). */
function buildClient(config: AnthropicConfig): Anthropic {
  const auth = new GoogleAuth();
  const credentials = oidcFederationProvider({
    // `fetchIdToken` bypasses the client's own token cache: the federation
    // provider calls this on each Anthropic-token refresh and needs a fresh
    // assertion.
    identityTokenProvider: async () => {
      const idTokenClient = await auth.getIdTokenClient(ANTHROPIC_AUDIENCE);
      return idTokenClient.idTokenProvider.fetchIdToken(ANTHROPIC_AUDIENCE);
    },
    federationRuleId: config.federationRuleId,
    organizationId: config.organizationId,
    serviceAccountId: config.serviceAccountId,
    workspaceId: config.workspaceId,
    baseURL: ANTHROPIC_AUDIENCE,
    fetch: globalThis.fetch,
  });
  return new Anthropic({ apiKey: null, authToken: null, credentials });
}

/** The event log projected to the conversation stream. */
export interface SessionEvents {
  events: ConversationEvent[];
}

/** A created session, and what the provider's record of it states that it runs on. */
export interface CreatedSession {
  sessionId: string;
  /** The model, by the provider's id. */
  modelId: string;
  /** The provider's word for the effort level, which may be one that `lib/effort.ts` does not
   *  name; undefined where the record states no level. */
  effortLevel: string | undefined;
}

/** The model and the effort level a create states for its session, each stated or left out. */
interface StatedRun {
  modelId: string | undefined;
  level: EffortLevel | undefined;
}

/** What a create reply states about its session, held to what the create stated. Raises on a reply
 *  that names no model, on one that names another model than the stated one, and on one whose
 *  effort level is not the stated one. No message repeats a model id. */
function confirmedRecord(
  session: BetaManagedAgentsSession,
  stated: StatedRun,
): CreatedSession {
  // Typed as always present; a reply that breaks that fails by name, not as a TypeError.
  const model = session.agent?.model;
  if (typeof model?.id !== "string" || model.id.trim() === "") {
    throw new Error(`the reply for session ${session.id} names no model`);
  }
  if (stated.modelId !== undefined && model.id !== stated.modelId) {
    throw new Error(
      `session ${session.id} does not run on the model its create stated`,
    );
  }
  const effortLevel: string | undefined = model.effort?.type;
  if (stated.level !== undefined && effortLevel !== stated.level) {
    const recorded =
      effortLevel === undefined
        ? "no effort level"
        : `the effort level ${JSON.stringify(effortLevel)}`;
    throw new Error(
      `session ${session.id} runs at ${recorded}, and its create stated ${JSON.stringify(stated.level)}`,
    );
  }
  return { sessionId: session.id, modelId: model.id, effortLevel };
}

/** Why the provider refused a request, as its error body states it. A body without the reason is
 *  given as the SDK renders it. */
function refusalReason(error: InstanceType<typeof Anthropic.APIError>): string {
  const body = error.error as { error?: { message?: unknown } } | undefined;
  const reason = body?.error?.message;
  return typeof reason === "string" && reason !== "" ? reason : error.message;
}

export class AnthropicClient {
  private client?: Anthropic;

  /** `client` sends the Managed Agents requests; a test passes one whose
   *  `fetch` it controls. */
  constructor(
    private readonly config: AnthropicConfig,
    client?: Anthropic,
  ) {
    this.client = client;
  }

  private beta(): Anthropic["beta"] {
    if (!this.client) {
      this.client = buildClient(this.config);
    }
    return this.client.beta;
  }

  /** Create the agent session and seed it with the user prompt. Returns the
   *  Anthropic-minted session id (the HMAC input for the bearer) with the model and the effort
   *  level that the provider's reply states for the session. The body is built before the session
   *  is minted, so a blank prompt leaves no empty session behind.
   *
   *  With nothing stated the session is created against the agent as it is. A stated model or
   *  level is applied as an override on that one session
   *  (docs/design/agent-runtime.md, "The model and effort of an Analysis"), and a refusal of the
   *  override by the provider is the caller's error, raised as `ClientInputError` with the
   *  provider's reason. A reply that states another model or another effort level than the create
   *  stated fails the create before the kickoff is sent. The session then stays at the provider,
   *  idle, and an error line says which one. */
  async createSession(
    prompt: string,
    run: RunSettings,
  ): Promise<CreatedSession> {
    const body = userMessageSend(prompt);
    const beta = this.beta();
    const stated: StatedRun = {
      modelId: run.modelId,
      level: namedEffort(run.effort)?.level,
    };
    const session =
      stated.modelId === undefined && stated.level === undefined
        ? await beta.sessions.create({
            agent: this.config.agentId,
            environment_id: this.config.environmentId,
            betas: [MANAGED_AGENTS_BETA],
          })
        : await this.createOverridden(stated);
    let created: CreatedSession;
    try {
      created = confirmedRecord(session, stated);
    } catch (error) {
      // A session cannot be deleted, so this one stays at the provider with no kickoff.
      console.error(
        `session ${session.id} is left idle, with no kickoff: ${error instanceof Error ? error.message : String(error)}`,
      );
      throw error;
    }
    await beta.sessions.events.send(session.id, body);
    return created;
  }

  /** Create a session that overrides the agent's model configuration. The override replaces that
   *  configuration whole, so it is the one read from the agent with the stated model and the stated
   *  level put in, and the session is pinned to the agent version that was read. */
  private async createOverridden(
    stated: StatedRun,
  ): Promise<BetaManagedAgentsSession> {
    const beta = this.beta();
    const agent = await beta.agents.retrieve(this.config.agentId, {
      betas: [MANAGED_AGENTS_BETA],
    });
    const effort = stated.level ?? agent.model.effort?.type;
    if (effort === undefined) {
      throw new Error(
        `agent ${agent.id} version ${agent.version} states no effort level to keep`,
      );
    }
    try {
      return await beta.sessions.create({
        agent: {
          type: "agent_with_overrides",
          id: agent.id,
          version: agent.version,
          model: {
            ...agent.model,
            id: stated.modelId ?? agent.model.id,
            effort,
          },
        },
        environment_id: this.config.environmentId,
        betas: [MANAGED_AGENTS_BETA],
      });
    } catch (error) {
      if (error instanceof Anthropic.BadRequestError) {
        // An invalid-input answer is logged nowhere else. The body stays out of the line: it can
        // quote a model id.
        console.warn(
          `the provider refused an overridden session create (${error.type}, request ${error.requestID})`,
        );
        throw new ClientInputError(
          `the provider refused a session with this model and effort level: ${refusalReason(error)}`,
        );
      }
      throw error;
    }
  }

  /** Append a curator turn to a live session — the same send that seeds a new one.
   *  A busy refusal — the session is mid-step, accepting only tool-result-shaped
   *  events until the pending call resolves — is a state the curator acts on (wait,
   *  or interrupt), so it surfaces typed. Every other failure propagates: the caller
   *  resolved the analysis before calling, so any other refusal is our database and
   *  the session store disagreeing — a broken invariant (→ 500, logged), not a caller
   *  reference that resolves to nothing. A turn the session never accepted must never
   *  be reported as delivered. */
  async sendUserMessage(sessionId: string, text: string): Promise<void> {
    try {
      await this.beta().sessions.events.send(sessionId, userMessageSend(text));
    } catch (error) {
      if (isBusyRefusal(error)) {
        throw new SessionBusyError(`session ${sessionId} is mid-step`);
      }
      throw error;
    }
  }

  /** Halt the session's current step: one `user.interrupt` event. The API closes any
   *  pending tool call with an error result and idles the session; against an
   *  already-idle session the interrupt is a no-op, so the send is safe to race a
   *  step completing. Every failure propagates, for `sendUserMessage`'s reason. */
  async sendInterrupt(sessionId: string): Promise<void> {
    await this.beta().sessions.events.send(sessionId, {
      events: [{ type: "user.interrupt" }],
      betas: [MANAGED_AGENTS_BETA],
    });
  }

  /** Page the whole session log and project it. An unknown session id → a typed
   *  not-found (→ 404); every other failure propagates (→ 500). */
  async listEvents(sessionId: string): Promise<SessionEvents> {
    const beta = this.beta();
    const raw: BetaManagedAgentsSessionEvent[] = [];
    try {
      for await (const event of beta.sessions.events.list(sessionId, {
        order: "asc",
        betas: [MANAGED_AGENTS_BETA],
      })) {
        raw.push(event);
      }
    } catch (error) {
      if (error instanceof Anthropic.NotFoundError) {
        throw new ResourceNotFoundError(`unknown session: ${sessionId}`);
      }
      throw error;
    }
    return foldEvents(raw);
  }

  /** Page one spawned thread's own log and project it — the body a curator's expanded
   *  sub-agent card reveals. Scoping the listing by `sessionId` is the authorization
   *  (the `ThreadRequest` proto comment). */
  async listThreadEvents(
    sessionId: string,
    threadId: string,
  ): Promise<ConversationEvent[]> {
    const raw: BetaManagedAgentsSessionEvent[] = [];
    try {
      for await (const event of this.beta().sessions.threads.events.list(
        threadId,
        { session_id: sessionId, betas: [MANAGED_AGENTS_BETA] },
      )) {
        raw.push(event);
      }
    } catch (error) {
      if (error instanceof Anthropic.NotFoundError) {
        throw new ResourceNotFoundError(`unknown thread: ${threadId}`);
      }
      throw error;
    }
    return foldThreadEvents(threadId, raw);
  }
}

/** The pure projection of a paged session log — exported for the projection test;
 *  `listEvents` wraps it around the SDK paging. */
export function foldEvents(
  raw: readonly BetaManagedAgentsSessionEvent[],
): SessionEvents {
  return {
    events: project(raw, { kind: "session", threads: scanThreads(raw) }),
  };
}

/** The pure projection of one spawned thread's own paged log. */
export function foldThreadEvents(
  threadId: string,
  raw: readonly BetaManagedAgentsSessionEvent[],
): ConversationEvent[] {
  return project(raw, { kind: "thread", threadId });
}

/** True when the API refused an event send because the session is awaiting responses
 *  to earlier events — a tool call in flight. The refusal is a plain 400
 *  `invalid_request_error` whose only discriminator is this message text (no
 *  structured code exists), so a reworded upstream message degrades to the unmatched
 *  path (→ 500), never to a misclassification. The phrase is specific to the
 *  pending-tool-events refusal; the budget-cap refusal words itself differently. */
function isBusyRefusal(error: unknown): boolean {
  return (
    error instanceof Anthropic.BadRequestError &&
    error.message.includes("waiting on responses to events")
  );
}

/** Join the text blocks of an event's content into one string. A tool result may
 *  carry no content blocks (an empty result). */
function joinText(
  content: ReadonlyArray<{ type: string; text?: string | null }> | undefined,
): string {
  return (content ?? [])
    .filter((block) => block.type === "text" && typeof block.text === "string")
    .map((block) => block.text)
    .join("");
}

interface ToolResultInit {
  output: string;
  isError: boolean;
}

/** Pair each tool result to its call, keyed for O(1) lookup as the stream is
 *  folded. A prebuilt tool result (`user.tool_result` / `agent.tool_result`) keys
 *  on `tool_use_id`; a custom tool result (`user.custom_tool_result`, the `shell`
 *  tool the worker answers) keys on `custom_tool_use_id`. Both id spaces match the
 *  originating tool-call event's `id`, so the pairing is uniform downstream.
 *
 *  Pairing is within one listing: a sub-agent's result is cross-posted to the
 *  session scope as a second record with its own event id, so a call and the result
 *  a card's body shows it are read from the same log, never merged across two. */
function collectToolResults(
  raw: readonly BetaManagedAgentsSessionEvent[],
): Map<string, ToolResultInit> {
  const results = new Map<string, ToolResultInit>();
  for (const event of raw) {
    if (
      event.type === "user.tool_result" ||
      event.type === "agent.tool_result"
    ) {
      results.set(event.tool_use_id, {
        output: joinText(event.content),
        isError: event.is_error === true,
      });
    } else if (event.type === "user.custom_tool_result") {
      results.set(event.custom_tool_use_id, {
        output: joinText(event.content),
        isError: event.is_error === true,
      });
    }
  }
  return results;
}

/** Milliseconds for an event's RFC 3339 `processed_at`, or null where it carries none
 *  or one that does not parse. */
function stampMs(processedAt: string | null | undefined): number | null {
  if (!processedAt) return null;
  const ms = Date.parse(processedAt);
  return Number.isNaN(ms) ? null : ms;
}

/** What a card states about one spawned thread, folded over the whole log before the
 *  stream is projected — so the card is complete where its first event placed it,
 *  whichever of its events comes first. */
interface ThreadFold {
  status: SubAgentStatus;
  /** Absent until the coordinator's first message lands — absent, not empty, because a
   *  message with no text block folds to an empty string. */
  prompt: string | undefined;
  /** Absent until the thread returns a message, on the same terms. */
  summary: string | undefined;
}

/** The display state a thread's status event puts its card in. A rescheduled thread is
 *  retrying a transient failure, so it is still running; an idle whose turn was refused
 *  is refused, not idle. */
function threadStatus(
  event: Extract<
    BetaManagedAgentsSessionEvent,
    {
      type:
        | "session.thread_status_running"
        | "session.thread_status_rescheduled"
        | "session.thread_status_idle"
        | "session.thread_status_terminated";
    }
  >,
): SubAgentStatus {
  switch (event.type) {
    case "session.thread_status_running":
    case "session.thread_status_rescheduled":
      return SubAgentStatus.RUNNING;
    case "session.thread_status_idle":
      return refusalOf(event) ? SubAgentStatus.REFUSED : SubAgentStatus.IDLE;
    case "session.thread_status_terminated":
      return SubAgentStatus.DONE;
  }
}

/** The refusal an idle reports, or null for an idle whose turn ended any other way.
 *  `stop_reason` is what says the turn was refused; `stop_details` only elaborates, and
 *  upstream may leave it null, so a refusal without it is still a refusal — one with
 *  nothing more to say. */
function refusalOf(
  event:
    | BetaManagedAgentsSessionStatusIdleEvent
    | BetaManagedAgentsSessionThreadStatusIdleEvent,
): RefusalInit | null {
  // Typed as always present; a log that breaks that fails by name, not as a TypeError.
  if (!event.stop_reason) {
    throw new Error(`idle event ${event.id} carries no stop_reason`);
  }
  if (event.stop_reason.type !== "refusal") return null;
  const details = event.stop_details;
  return {
    category: details?.category ?? undefined,
    explanation: details?.explanation ?? undefined,
  };
}

/** The threads the coordinator spawned, each with its latest status, the first
 *  instruction sent to it and the last reply returned from it. A thread is spawned iff
 *  it was created or addressed: the root thread is neither — it carries status events
 *  of its own and receives replies, but nothing creates it and nothing sends to it — so
 *  it never becomes a card. */
function scanThreads(
  raw: readonly BetaManagedAgentsSessionEvent[],
): Map<string, ThreadFold> {
  const threads = new Map<string, ThreadFold>();
  const spawn = (id: string) => {
    // A spawned thread that has reported no status yet is running; the zero value is
    // never projected.
    if (!threads.has(id)) {
      threads.set(id, {
        status: SubAgentStatus.RUNNING,
        prompt: undefined,
        summary: undefined,
      });
    }
  };
  for (const event of raw) {
    if (event.type === "session.thread_created") spawn(event.session_thread_id);
    else if (event.type === "agent.thread_message_sent")
      spawn(event.to_session_thread_id);
  }
  for (const event of raw) {
    switch (event.type) {
      case "agent.thread_message_sent": {
        const fold = threads.get(event.to_session_thread_id);
        if (fold && fold.prompt === undefined) {
          fold.prompt = joinText(event.content);
        }
        break;
      }
      case "agent.thread_message_received": {
        const fold = threads.get(event.from_session_thread_id);
        if (fold) fold.summary = joinText(event.content);
        break;
      }
      case "session.thread_status_running":
      case "session.thread_status_rescheduled":
      case "session.thread_status_idle":
      case "session.thread_status_terminated": {
        const fold = threads.get(event.session_thread_id);
        if (fold) fold.status = threadStatus(event);
        break;
      }
      default:
        break;
    }
  }
  return threads;
}

/** Which log is being projected. A session-scope listing is the coordinator's own
 *  thread listing, with each spawned thread's status events and tool uses cross-posted
 *  onto it; a thread-scope listing is one spawned thread's own. */
type Scope =
  | { kind: "session"; threads: ReadonlyMap<string, ThreadFold> }
  | { kind: "thread"; threadId: string };

/** The variant an event is projected to — the init shape of the oneof, less the
 *  already-built-message form the init type also admits. */
type KindInit = Extract<
  MessageInitShape<typeof ConversationEventSchema>,
  { $typeName?: undefined }
>["kind"];

type RefusalInit = Extract<KindInit, { case: "refusal" }>["value"];

/** A projected event with the total, stable key the stream is ordered by: the stamp it
 *  was given, and the position it was folded at, which breaks a tie between equal
 *  stamps. */
interface Ordered {
  id: string;
  kind: KindInit;
  /** Null while no stamp has been seen; a leading unstamped run is filled in after the
   *  fold, from the first stamp behind it. */
  ms: number | null;
  position: number;
}

function project(
  raw: readonly BetaManagedAgentsSessionEvent[],
  scope: Scope,
): ConversationEvent[] {
  const results = collectToolResults(raw);
  const out: Ordered[] = [];
  const carded = new Set<string>();
  // Set by the root's refused idle until the turn after it starts, so the session's
  // idle reporting the same refusal draws no second line.
  let coordinatorRefusalDrawn = false;
  // An event upstream left unstamped inherits the last stamp seen, so the key stays
  // total and it sorts where it was folded.
  let ms: number | null = null;

  const push = (id: string, kind: KindInit) => {
    out.push({ id, kind, ms, position: out.length });
  };

  /** Place a spawned thread's card where its first event landed, once. */
  const placeCard = (threadId: string) => {
    if (scope.kind !== "session" || carded.has(threadId)) return;
    const fold = scope.threads.get(threadId);
    if (!fold) return;
    carded.add(threadId);
    push(threadId, { case: "subAgent", value: { threadId, ...fold } });
  };

  for (const event of raw) {
    ms = stampMs(event.processed_at) ?? ms;
    switch (event.type) {
      case "agent.message": {
        const text = joinText(event.content);
        // A turn with no text (an agent turn that only makes tool calls) is not a
        // narration.
        if (text === "") break;
        push(event.id, { case: "assistant", value: { text } });
        break;
      }
      case "user.message": {
        const text = joinText(event.content);
        if (text === "") break;
        push(event.id, { case: "user", value: { text } });
        break;
      }
      // The instruction a thread was given: its own user turn on its stream. On the
      // coordinator's it is a reply arriving from a sub-agent, which the card already
      // states as its summary.
      case "agent.thread_message_received": {
        if (scope.kind === "session") {
          placeCard(event.from_session_thread_id);
          break;
        }
        const text = joinText(event.content);
        if (text === "") break;
        push(event.id, { case: "user", value: { text } });
        break;
      }
      // At session scope, the coordinator's outbound instruction — the card states it
      // as its prompt; at thread scope, the sender's own echo of its reply. Never a row.
      case "agent.thread_message_sent":
        placeCard(event.to_session_thread_id);
        break;
      case "session.thread_created":
        placeCard(event.session_thread_id);
        break;
      // A spawned thread's status is card material at session scope. The root's idle is
      // the coordinator's own turn ending, and at thread scope the listed thread's idle
      // is its own: either, refused, is the line saying where the turn stopped.
      case "session.thread_status_idle": {
        const own =
          scope.kind === "thread"
            ? event.session_thread_id === scope.threadId
            : !scope.threads.has(event.session_thread_id);
        if (!own) {
          placeCard(event.session_thread_id);
          break;
        }
        const refusal = refusalOf(event);
        if (!refusal) break;
        push(event.id, { case: "refusal", value: refusal });
        if (scope.kind === "session") coordinatorRefusalDrawn = true;
        break;
      }
      case "session.thread_status_running":
      case "session.thread_status_rescheduled":
        if (
          scope.kind === "session" &&
          !scope.threads.has(event.session_thread_id)
        ) {
          coordinatorRefusalDrawn = false;
        }
        placeCard(event.session_thread_id);
        break;
      case "session.thread_status_terminated":
        placeCard(event.session_thread_id);
        break;
      // The session idles once every thread has, so the coordinator's refusal is
      // usually drawn from the root's idle already; this covers a log that carries only
      // the session's. Its other stop reasons are the run's status, which the stream
      // does not carry.
      case "session.status_idle": {
        if (scope.kind !== "session") break;
        const refusal = refusalOf(event);
        if (refusal && !coordinatorRefusalDrawn) {
          push(event.id, { case: "refusal", value: refusal });
        }
        coordinatorRefusalDrawn = false;
        break;
      }
      // Both shapes carry the same name + input; the custom `shell` tool arrives as
      // custom_tool_use. `result` is absent until the paired result event lands.
      case "agent.tool_use":
      case "agent.custom_tool_use": {
        // Set ⇒ cross-posted from a sub-agent's thread (the SDK documents the field, and
        // promises it empty at thread scope): card material at session scope, a row of
        // the thread's own stream anywhere else.
        if (scope.kind === "session" && event.session_thread_id) {
          placeCard(event.session_thread_id);
          break;
        }
        push(event.id, {
          case: "tool",
          value: {
            ...projectToolCall(event.name, event.input),
            result: results.get(event.id),
          },
        });
        break;
      }
      default:
        // thinking, spans, mcp tool calls, etc. have no conversation display slot.
        break;
    }
  }
  // A leading unstamped run inherits *forward* from the first stamp behind it: epoch
  // zero on the wire would be a fabricated instant, not an ordering key.
  const firstStamp = out.find((entry) => entry.ms !== null)?.ms ?? null;
  for (const entry of out) {
    if (entry.ms !== null) break;
    entry.ms = firstStamp;
  }
  return out
    .sort((a, b) => (a.ms ?? 0) - (b.ms ?? 0) || a.position - b.position)
    .map((entry) =>
      create(ConversationEventSchema, {
        id: entry.id,
        // Unset only when the whole listing is unstamped: there is no instant to state.
        occurredAt:
          entry.ms === null ? undefined : timestampFromDate(new Date(entry.ms)),
        kind: entry.kind,
      }),
    );
}
