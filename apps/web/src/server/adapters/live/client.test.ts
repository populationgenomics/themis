import { afterEach, describe, expect, mock, spyOn, test } from "bun:test";
import Anthropic from "@anthropic-ai/sdk";
import type { BetaManagedAgentsSessionEvent } from "@anthropic-ai/sdk/resources/beta/sessions/events";
import { timestampDate } from "@bufbuild/protobuf/wkt";
import {
  type ConversationEvent,
  Effort,
  type SubAgent,
  SubAgentStatus,
} from "@/models/workbench";
import {
  ClientInputError,
  ResourceNotFoundError,
  SessionBusyError,
} from "../../errors";
import type { RunSettings } from "../../ports";
import {
  anthropicClientOverFetch,
  anthropicErrorResponse,
  jsonResponse,
  TEST_ANTHROPIC_CONFIG,
} from "./anthropic.test-support";
import { foldEvents, foldThreadEvents, MANAGED_AGENTS_BETA } from "./client";

// The projection is the production path (the fixture bypasses it), so its
// load-bearing behaviours are pinned here: agent/user messages fold to
// assistant/user narration; the custom `shell` tool (agent.custom_tool_use →
// user.custom_tool_result) folds to a row labelled by its model-stated `intent`; a
// prebuilt tool (agent.tool_use) is labelled by its target field; and a call with
// no result event yet stays awaiting.

// Synthetic beta events, cast to the SDK union — the fold only reads the fields each
// `type` carries, so a partial object typed here is enough. Every event the events
// API returns is stamped with `processed_at`, so the helper supplies one.
function ev(e: Record<string, unknown>): BetaManagedAgentsSessionEvent {
  return {
    processed_at: "2024-01-01T00:00:00Z",
    ...e,
  } as unknown as BetaManagedAgentsSessionEvent;
}

const text = (t: string) => [{ type: "text", text: t }];

describe("foldEvents", () => {
  test("projects narration and paired tool calls onto the oneof stream", () => {
    const raw = [
      ev({ type: "session.status_running" }),
      ev({ type: "user.message", id: "u1", content: text("kickoff") }),
      ev({
        type: "agent.message",
        id: "m1",
        content: text("narrating **bold**"),
      }),
      // Custom shell tool: labelled by its model-stated intent, paired by
      // custom_tool_use_id.
      ev({
        type: "agent.custom_tool_use",
        id: "t1",
        name: "shell",
        input: { command: "ls /workspace", intent: "list the workspace" },
      }),
      ev({
        type: "user.custom_tool_result",
        id: "r1",
        custom_tool_use_id: "t1",
        content: text("doc.md"),
        is_error: false,
      }),
      // Prebuilt tool: labelled by its target field, paired by tool_use_id.
      ev({
        type: "agent.tool_use",
        id: "t2",
        name: "read",
        input: { file_path: "/workspace/doc.md" },
      }),
      ev({
        type: "user.tool_result",
        id: "r2",
        tool_use_id: "t2",
        content: text("contents"),
        is_error: false,
      }),
      // A tool with no result event yet → result stays absent (awaiting).
      ev({
        type: "agent.tool_use",
        id: "t3",
        name: "write",
        input: { file_path: "/workspace/out.md" },
      }),
      ev({ type: "session.status_idle", stop_reason: { type: "end_turn" } }),
    ];

    const { events } = foldEvents(raw);

    expect(events.map((e) => e.kind.case)).toEqual([
      "user",
      "assistant",
      "tool",
      "tool",
      "tool",
    ]);
    // Every projected event carries its ordering key.
    expect(events.every((e) => e.occurredAt !== undefined)).toBe(true);

    const [user, assistant, shell, read, write] = events;
    expect(user.kind.case === "user" && user.kind.value.text).toBe("kickoff");
    expect(
      assistant.kind.case === "assistant" && assistant.kind.value.text,
    ).toBe("narrating **bold**");

    if (shell.kind.case !== "tool") throw new Error("expected a tool call");
    expect(shell.kind.value).toMatchObject({
      name: "shell",
      intent: "list the workspace",
      command: "ls /workspace",
    });
    expect(shell.kind.value.result).toMatchObject({
      output: "doc.md",
      isError: false,
    });

    if (read.kind.case !== "tool") throw new Error("expected a tool call");
    expect(read.kind.value.intent).toBe("/workspace/doc.md");
    expect(read.kind.value.result?.output).toBe("contents");

    if (write.kind.case !== "tool") throw new Error("expected a tool call");
    expect(write.kind.value.result).toBeUndefined();
  });

  test("an agent turn with only tool calls emits no narration", () => {
    const { events } = foldEvents([
      ev({ type: "agent.message", id: "m", content: [] }),
      ev({
        type: "agent.tool_use",
        id: "t",
        name: "read",
        input: { file_path: "/x" },
      }),
    ]);
    expect(events.map((e) => e.kind.case)).toEqual(["tool"]);
  });
});

// The coordinator's own thread is the root; a spawned thread is a card on its stream and
// a body of its own. The session-scope listing IS the coordinator's thread listing, so a
// sub-agent's narration is not on it at all and its tool calls are only cross-posted
// there — which is what the properties below pin.

const ROOT = "sthr_root";
const THREAD = "sthr_child";

const cards = (events: readonly ConversationEvent[]): SubAgent[] =>
  events.flatMap((event) =>
    event.kind.case === "subAgent" ? event.kind.value : [],
  );

const kinds = (events: readonly ConversationEvent[]) =>
  events.map((event) => event.kind.case);

describe("a fan-out of spawned threads", () => {
  test("the root thread carries status events and still never becomes a card", () => {
    // The root's own status events are on this listing and name it, so folding a card
    // per thread id seen would draw the coordinator as its own sub-agent.
    const { events } = foldEvents([
      ev({ type: "session.thread_status_running", session_thread_id: ROOT }),
      ev({ type: "session.thread_created", session_thread_id: THREAD }),
      ev({ type: "session.thread_status_running", session_thread_id: THREAD }),
      ev({
        type: "session.thread_status_idle",
        session_thread_id: ROOT,
        stop_reason: { type: "end_turn" },
      }),
    ]);
    expect(cards(events).map((card) => card.threadId)).toEqual([THREAD]);
  });

  test("a status arriving before the thread's creation still folds to one card", () => {
    const { events } = foldEvents([
      ev({ type: "session.thread_status_running", session_thread_id: THREAD }),
      ev({ type: "session.thread_created", session_thread_id: THREAD }),
      ev({
        type: "session.thread_status_terminated",
        session_thread_id: THREAD,
      }),
    ]);
    expect(cards(events)).toHaveLength(1);
    // The card carries where the thread ended, not where it was first seen.
    expect(cards(events)[0].status).toBe(SubAgentStatus.DONE);
  });

  test("a spawned thread never heard from is running", () => {
    // Never the zero value: zero is what an unknown status name decodes to on a stale
    // client, so the projection always names a state.
    const projected = cards(
      foldEvents([
        ev({ type: "session.thread_created", session_thread_id: THREAD }),
      ]).events,
    );
    expect(projected).toHaveLength(1);
    expect(projected[0].status).toBe(SubAgentStatus.RUNNING);
  });

  test.each([
    ["session.thread_status_running", SubAgentStatus.RUNNING],
    ["session.thread_status_rescheduled", SubAgentStatus.RUNNING],
    ["session.thread_status_idle", SubAgentStatus.IDLE],
    ["session.thread_status_terminated", SubAgentStatus.DONE],
  ] as const)("%s folds to SubAgentStatus %p", (type, expectedStatus) => {
    const projected = cards(
      foldEvents([
        ev({ type: "session.thread_created", session_thread_id: THREAD }),
        // Every idle carries a stop reason; the other statuses ignore it.
        ev({
          type,
          session_thread_id: THREAD,
          stop_reason: { type: "end_turn" },
        }),
      ]).events,
    );
    expect(projected).toHaveLength(1);
    expect(projected[0].status).toBe(expectedStatus);
  });

  test("the card states the first instruction sent and the last reply returned", () => {
    // A thread the coordinator addressed without a `thread_created` is spawned all the
    // same; neither the instruction nor the reply is a turn of the coordinator's stream.
    const { events } = foldEvents([
      ev({
        type: "agent.thread_message_sent",
        id: "s1",
        to_session_thread_id: THREAD,
        content: text("gather the functional evidence"),
      }),
      ev({
        type: "agent.thread_message_received",
        id: "r1",
        from_session_thread_id: THREAD,
        content: text("a first pass"),
      }),
      ev({
        type: "agent.thread_message_sent",
        id: "s2",
        to_session_thread_id: THREAD,
        content: text("now check the frequency"),
      }),
      ev({
        type: "agent.thread_message_received",
        id: "r2",
        from_session_thread_id: THREAD,
        content: text("three alleles in gnomAD v4"),
      }),
    ]);
    expect(cards(events)).toEqual([
      expect.objectContaining({
        prompt: "gather the functional evidence",
        summary: "three alleles in gnomAD v4",
      }),
    ]);
    expect(kinds(events)).toEqual(["subAgent"]);
  });

  test("a sub-agent's tool call is its own thread's, not the coordinator's", () => {
    // Both halves together: the same call, cross-posted onto the session scope and
    // native to the thread scope, must be absent from one and present in the other.
    const call = {
      type: "agent.custom_tool_use",
      id: "t_sub",
      name: "shell",
      input: { command: "ls /corpus", intent: "list the corpus" },
    };
    const { events } = foldEvents([
      ev({ type: "session.thread_created", session_thread_id: THREAD }),
      ev({
        type: "agent.tool_use",
        id: "t_coordinator",
        name: "read",
        input: { file_path: "/workspace/document.md" },
      }),
      ev({ ...call, session_thread_id: THREAD }),
      // The result is cross-posted too, as its own record under its own event id.
      ev({
        type: "user.custom_tool_result",
        id: "r_sub_crossposted",
        custom_tool_use_id: "t_sub",
        content: text("corpus.md"),
      }),
    ]);
    expect(
      events.flatMap((event) => (event.kind.case === "tool" ? event.id : [])),
    ).toEqual(["t_coordinator"]);

    const body = foldThreadEvents(THREAD, [
      ev({
        type: "agent.thread_message_received",
        id: "m_in",
        from_session_thread_id: ROOT,
        content: text("list what the corpus holds"),
      }),
      ev(call),
      ev({
        type: "user.custom_tool_result",
        id: "r_sub_own",
        custom_tool_use_id: "t_sub",
        content: text("corpus.md"),
      }),
    ]);
    const tool = body.find((event) => event.kind.case === "tool");
    expect(tool?.id).toBe("t_sub");
    expect(tool?.kind.case === "tool" && tool.kind.value.result?.output).toBe(
      "corpus.md",
    );
  });

  test("at thread scope a stray cross-post marker does not vanish the row", () => {
    // The SDK promises `session_thread_id` empty on a thread's own events; if one
    // carries it anyway, the call is still this listing's own work and renders.
    const body = foldThreadEvents(THREAD, [
      ev({
        type: "agent.thread_message_received",
        id: "m_in",
        from_session_thread_id: ROOT,
        content: text("gather the evidence"),
      }),
      ev({
        type: "agent.custom_tool_use",
        id: "t_marked",
        name: "shell",
        input: { command: "ls /corpus", intent: "list the corpus" },
        session_thread_id: THREAD,
      }),
    ]);
    expect(kinds(body)).toEqual(["user", "tool"]);
  });

  test("a thread body opens on its instruction and carries no card", () => {
    const body = foldThreadEvents(THREAD, [
      ev({
        type: "agent.thread_message_received",
        id: "m_in",
        from_session_thread_id: ROOT,
        content: text("gather the evidence"),
      }),
      ev({ type: "session.thread_created", session_thread_id: "sthr_deeper" }),
      ev({ type: "session.thread_status_running", session_thread_id: THREAD }),
      ev({ type: "agent.message", id: "m1", content: text("reading") }),
      // The sender's own echo of narration it already emitted.
      ev({
        type: "agent.thread_message_sent",
        id: "m_out",
        to_session_thread_id: ROOT,
        content: text("reading"),
      }),
    ]);
    expect(kinds(body)).toEqual(["user", "assistant"]);
    expect(body[0].kind.case === "user" && body[0].kind.value.text).toBe(
      "gather the evidence",
    );
  });
});

// A refused turn ends in an idle whose stop reason says so, on the session's own idle for
// the coordinator and on the thread's status for a spawned thread. A production session
// was observed reporting the coordinator's twice — the session idles, and so does the
// root thread — so the pair is the shape these properties are held against.

const REFUSED = { type: "refusal" };
const CYBER = {
  type: "refusal",
  category: "cyber",
  explanation: "blocked under Anthropic's Usage Policy",
};

const refusals = (events: readonly ConversationEvent[]) =>
  events.flatMap((event) =>
    event.kind.case === "refusal" ? event.kind.value : [],
  );

describe("a refused turn", () => {
  test("the coordinator's refusal is one line, however many idles report it", () => {
    const { events } = foldEvents([
      ev({ type: "agent.message", id: "m", content: text("checking") }),
      ev({
        type: "session.thread_status_idle",
        id: "root_idle",
        session_thread_id: ROOT,
        stop_reason: REFUSED,
        stop_details: CYBER,
      }),
      ev({
        type: "session.status_idle",
        id: "session_idle",
        stop_reason: REFUSED,
        stop_details: CYBER,
      }),
    ]);
    expect(kinds(events)).toEqual(["assistant", "refusal"]);
    expect(refusals(events)).toEqual([
      expect.objectContaining({
        category: "cyber",
        explanation: "blocked under Anthropic's Usage Policy",
      }),
    ]);
  });

  test("the coordinator refused while a sub-agent still runs is drawn all the same", () => {
    // The session idles only once every thread has, so here it never idles on the
    // refusal: the child returns and wakes the root first.
    const { events } = foldEvents([
      ev({ type: "session.thread_created", session_thread_id: THREAD }),
      ev({
        type: "session.thread_status_idle",
        id: "root_idle",
        session_thread_id: ROOT,
        stop_reason: REFUSED,
        stop_details: CYBER,
      }),
      ev({
        type: "session.thread_status_idle",
        session_thread_id: THREAD,
        stop_reason: { type: "end_turn" },
      }),
      ev({ type: "session.thread_status_running", session_thread_id: ROOT }),
    ]);
    expect(kinds(events)).toEqual(["subAgent", "refusal"]);
  });

  test("a refusal only the session's idle reports is drawn, and each turn's once", () => {
    const sessionIdle = (id: string) =>
      ev({
        type: "session.status_idle",
        id,
        stop_reason: REFUSED,
        stop_details: CYBER,
      });
    const { events } = foldEvents([
      ev({
        type: "session.thread_status_idle",
        session_thread_id: ROOT,
        stop_reason: REFUSED,
        stop_details: CYBER,
      }),
      sessionIdle("first"),
      // A second refused turn the root's idle did not report.
      ev({ type: "user.message", id: "u", content: text("try again") }),
      sessionIdle("second"),
    ]);
    expect(kinds(events)).toEqual(["refusal", "user", "refusal"]);
    expect(events.at(-1)?.id).toBe("second");
  });

  test("an idle carrying no stop reason fails by name", () => {
    expect(() =>
      foldEvents([ev({ type: "session.status_idle", id: "i" })]),
    ).toThrow("carries no stop_reason");
  });

  test("an idle that ended any other way draws nothing", () => {
    for (const stop_reason of [
      { type: "end_turn" },
      { type: "requires_action", event_ids: ["e"] },
      { type: "retries_exhausted" },
      { type: "budget_reached" },
    ]) {
      const { events } = foldEvents([
        ev({ type: "session.status_idle", id: "i", stop_reason }),
      ]);
      expect(events).toEqual([]);
    }
  });

  test("a refusal upstream gives no details for is still a refusal", () => {
    // The stop reason is what says the turn was refused; the details only elaborate.
    const { events } = foldEvents([
      ev({
        type: "session.status_idle",
        id: "i",
        stop_reason: REFUSED,
        stop_details: null,
      }),
    ]);
    expect(refusals(events)).toHaveLength(1);
    expect(refusals(events)[0].category).toBeUndefined();
    expect(refusals(events)[0].explanation).toBeUndefined();
  });

  test("a refused sub-agent is a refused card, and the line is its own thread's", () => {
    const refusedIdle = {
      type: "session.thread_status_idle",
      id: "child_idle",
      session_thread_id: THREAD,
      stop_reason: REFUSED,
      stop_details: CYBER,
    };
    const { events } = foldEvents([
      ev({ type: "session.thread_created", session_thread_id: THREAD }),
      ev(refusedIdle),
    ]);
    expect(kinds(events)).toEqual(["subAgent"]);
    expect(cards(events)[0].status).toBe(SubAgentStatus.REFUSED);

    const body = foldThreadEvents(THREAD, [
      ev({
        type: "agent.thread_message_received",
        id: "m_in",
        from_session_thread_id: ROOT,
        content: text("gather the evidence"),
      }),
      ev(refusedIdle),
    ]);
    expect(kinds(body)).toEqual(["user", "refusal"]);
    expect(refusals(body)[0].category).toBe("cyber");
    // Another thread's refusal is not this thread's line.
    expect(foldThreadEvents("sthr_sibling", [ev(refusedIdle)])).toEqual([]);
  });

  test("a refused thread addressed again is running, not refused", () => {
    const { events } = foldEvents([
      ev({ type: "session.thread_created", session_thread_id: THREAD }),
      ev({
        type: "session.thread_status_idle",
        session_thread_id: THREAD,
        stop_reason: REFUSED,
        stop_details: CYBER,
      }),
      ev({ type: "session.thread_status_running", session_thread_id: THREAD }),
    ]);
    expect(cards(events)[0].status).toBe(SubAgentStatus.RUNNING);
  });
});

describe("the projected stream's order", () => {
  const at = (id: string, second: number) =>
    ev({
      type: "agent.message",
      id,
      content: text(id),
      processed_at: `2024-01-01T00:00:0${second}Z`,
    });

  /** A client-originated event as it can arrive: with no `processed_at` at all. */
  const unstampedUser = (id: string) =>
    ({
      type: "user.message",
      id,
      content: text(id),
    }) as unknown as BetaManagedAgentsSessionEvent;

  test("is its stamps, with position breaking a tie and an absent stamp inheriting", () => {
    // The thread-scope listing takes no `order` parameter at all, so the projection
    // orders rather than trusting the page order; the key has to be total for that.
    const unstamped = unstampedUser("unstamped");
    const { events } = foldEvents([
      at("late", 3),
      at("early", 1),
      at("tie-first", 2),
      at("tie-second", 2),
      unstamped,
    ]);

    expect(events.map((event) => event.id)).toEqual([
      "early",
      "tie-first",
      "tie-second",
      "unstamped",
      "late",
    ]);
    // The inherited stamp is on the wire, not only in the sort: another consumer
    // ordering the same proto3-JSON by `occurred_at` reaches the same stream.
    const stamps = events.map((event) =>
      event.occurredAt ? timestampDate(event.occurredAt).getTime() : null,
    );
    expect(stamps).toEqual([...stamps].sort((a, b) => (a ?? 0) - (b ?? 0)));
    expect(stamps[3]).toBe(stamps[2]);
  });

  test("a leading unstamped run inherits the first stamp behind it, not the epoch", () => {
    // The kickoff `user.message` can head a live listing unstamped; inheriting the
    // last-stamp-seen alone would start at zero and put 1970 on the wire.
    const { events } = foldEvents([unstampedUser("kickoff"), at("opening", 5)]);
    expect(events.map((event) => event.id)).toEqual(["kickoff", "opening"]);
    const stamps = events.map((event) =>
      event.occurredAt ? timestampDate(event.occurredAt).getTime() : null,
    );
    expect(stamps[0]).toBe(stamps[1]);
    expect(stamps[0]).not.toBeNull();
    expect(stamps[0]).not.toBe(0);
  });

  test("places a card where the thread's first event landed, not where it ended", () => {
    const { events } = foldEvents([
      ev({
        type: "agent.message",
        id: "before",
        content: text("delegating"),
        processed_at: "2024-01-01T00:00:01Z",
      }),
      ev({
        type: "session.thread_created",
        session_thread_id: THREAD,
        processed_at: "2024-01-01T00:00:02Z",
      }),
      ev({
        type: "agent.message",
        id: "after",
        content: text("carrying on"),
        processed_at: "2024-01-01T00:00:03Z",
      }),
      ev({
        type: "session.thread_status_idle",
        session_thread_id: THREAD,
        stop_reason: { type: "end_turn" },
        processed_at: "2024-01-01T00:00:04Z",
      }),
    ]);
    expect(events.map((event) => event.id)).toEqual([
      "before",
      THREAD,
      "after",
    ]);
  });
});

/** A create that states neither a model nor an effort level. */
const NOTHING_STATED: RunSettings = {
  modelId: undefined,
  effort: Effort.UNSPECIFIED,
};

/** A session create's reply, as far as a create reads it: the session's id, and the model
 *  configuration its agent snapshot states. */
function sessionOn(model: { id: string; effort?: { type: string } }): unknown {
  return {
    id: "sesn_created",
    agent: { model: { ...model, speed: "standard" } },
  };
}

/** What the platform answers a create's calls with: see `creating`. */
interface Replies {
  agent?: unknown;
  session: unknown;
}

/** A client of the agent `agent_cfg` in the environment `env_cfg`, over a platform that answers the
 *  read of that agent with `agent`, a session create with `session`, and accepts the kickoff of the
 *  session `sesn_created`. Either answer is a reply's body, or a whole response where the platform
 *  refuses. A create that should read no agent is given none, and the read then fails the test's
 *  create with a 404. */
function creating(replies: Replies) {
  const answer = (reply: unknown) =>
    reply instanceof Response ? reply : jsonResponse(reply);
  return anthropicClientOverFetch(
    (req) => {
      const call = `${req.method} ${req.url.pathname}`;
      if (call === "GET /v1/agents/agent_cfg" && replies.agent !== undefined) {
        return answer(replies.agent);
      }
      if (call === "POST /v1/sessions") return answer(replies.session);
      if (call === "POST /v1/sessions/sesn_created/events") {
        return jsonResponse({ data: [] });
      }
      return anthropicErrorResponse(404, "not_found_error", "unexpected path");
    },
    {
      ...TEST_ANTHROPIC_CONFIG,
      agentId: "agent_cfg",
      environmentId: "env_cfg",
    },
  );
}

describe("AnthropicClient over the SDK", () => {
  afterEach(() => {
    mock.restore();
  });

  test("the curator's text reaches the named session as a user.message", async () => {
    const { client, requests } = anthropicClientOverFetch(() =>
      jsonResponse({ data: [] }),
    );
    await client.sendUserMessage(
      "sesn_1",
      "Treat the exon as clinically relevant.",
    );

    expect(requests).toHaveLength(1);
    const [send] = requests;
    expect(send.method).toBe("POST");
    expect(send.url.pathname).toBe("/v1/sessions/sesn_1/events");
    expect(send.body).toEqual({
      events: [
        {
          type: "user.message",
          content: [
            { type: "text", text: "Treat the exon as clinically relevant." },
          ],
        },
      ],
    });
    // The header gates the whole Managed Agents surface and is optional in the SDK's
    // params type, so dropping it compiles and 400s every send.
    expect(send.headers.get("anthropic-beta")).toContain(MANAGED_AGENTS_BETA);
  });

  test("a blank turn is refused before the API is reached", async () => {
    const { client, requests } = anthropicClientOverFetch(() => {
      throw new Error("unexpected request");
    });
    const error = await client
      .sendUserMessage("sesn_1", "   \n  ")
      .catch((e: unknown) => e);

    expect(error).toBeInstanceOf(Error);
    // A blank turn is a broken caller invariant, not a reference that resolves to
    // nothing: it must not borrow the not-found that hides existence.
    expect(error).not.toBeInstanceOf(ResourceNotFoundError);
    expect(requests).toEqual([]);
  });

  test("a failed send propagates unchanged rather than resolving to not-found", async () => {
    // The analysis was resolved and membership cleared before the send, so a refusing
    // session is our database and the session store disagreeing — a broken invariant
    // (→ 500, logged), never a not-found the curator caused. The 404 branch logs
    // nothing, so remapping here would lose the one trace a dropped turn leaves.
    const { client } = anthropicClientOverFetch(() =>
      anthropicErrorResponse(404, "not_found_error", "session not found"),
    );
    const error = await client
      .sendUserMessage("sesn_1", "Most")
      .catch((e: unknown) => e);
    expect(error).toBeInstanceOf(Anthropic.NotFoundError);
    expect(error).not.toBeInstanceOf(ResourceNotFoundError);
  });

  test("a busy refusal surfaces typed — a state to act on, not a masked failure", async () => {
    // The API's refusal while a tool result is pending; its only discriminator is the
    // message text on a 400 `invalid_request_error`.
    const { client } = anthropicClientOverFetch(() =>
      anthropicErrorResponse(
        400,
        "invalid_request_error",
        "Invalid user.message event at events[0]: waiting on responses to events [sevt_x]; only `user.tool_confirmation`, `user.custom_tool_result`, `user.tool_result`, or `user.interrupt` may be sent (a `system.message` may trail a tool result)",
      ),
    );
    await expect(
      client.sendUserMessage("sesn_1", "Most"),
    ).rejects.toBeInstanceOf(SessionBusyError);
  });

  test("a different 400 propagates unchanged rather than reading as busy", async () => {
    const { client } = anthropicClientOverFetch(() =>
      anthropicErrorResponse(400, "invalid_request_error", "malformed request"),
    );
    const error = await client
      .sendUserMessage("sesn_1", "Most")
      .catch((e: unknown) => e);
    expect(error).toBeInstanceOf(Anthropic.BadRequestError);
    expect(error).not.toBeInstanceOf(SessionBusyError);
  });

  test("an unknown session on the poll is still a typed not-found", async () => {
    // The counterpart to the case above: on a read a 404 can mean a stale client's
    // unknown session, so the remap stays. The two directions differ deliberately.
    const { client } = anthropicClientOverFetch(() =>
      anthropicErrorResponse(404, "not_found_error", "session not found"),
    );
    await expect(client.listEvents("sesn_gone")).rejects.toBeInstanceOf(
      ResourceNotFoundError,
    );
  });

  test("an unknown thread on the thread listing is a typed not-found", async () => {
    const { client } = anthropicClientOverFetch(() =>
      anthropicErrorResponse(404, "not_found_error", "thread not found"),
    );
    await expect(
      client.listThreadEvents("sesn_1", "sthr_gone"),
    ).rejects.toBeInstanceOf(ResourceNotFoundError);
  });

  test("the halt reaches the named session as a user.interrupt", async () => {
    const { client, requests } = anthropicClientOverFetch(() =>
      jsonResponse({ data: [] }),
    );
    await client.sendInterrupt("sesn_1");

    expect(requests).toHaveLength(1);
    const [send] = requests;
    expect(send.method).toBe("POST");
    expect(send.url.pathname).toBe("/v1/sessions/sesn_1/events");
    expect(send.body).toEqual({ events: [{ type: "user.interrupt" }] });
    expect(send.headers.get("anthropic-beta")).toContain(MANAGED_AGENTS_BETA);
  });

  test("a blank kickoff mints no session", async () => {
    // The body is built before the session, so a refusal leaves nothing behind.
    const { client, requests } = anthropicClientOverFetch(() => {
      throw new Error("unexpected request");
    });
    await expect(
      client.createSession("  ", NOTHING_STATED),
    ).rejects.toBeInstanceOf(Error);
    expect(requests).toEqual([]);
  });

  test("creating a session mints it and seeds the kickoff turn", async () => {
    const { client, requests } = creating({
      session: sessionOn({ id: "model-a", effort: { type: "high" } }),
    });

    const created = await client.createSession(
      "Classify NM_000138.5:c.7003C>T",
      NOTHING_STATED,
    );

    expect(created.sessionId).toBe("sesn_created");
    expect(requests).toHaveLength(2);
    expect(requests[0].headers.get("anthropic-beta")).toContain(
      MANAGED_AGENTS_BETA,
    );
    // The agent by its bare id: no agent read, no override, and so the agent's latest version.
    expect(requests[0].body).toEqual({
      agent: "agent_cfg",
      environment_id: "env_cfg",
    });
    expect(requests[1].headers.get("anthropic-beta")).toContain(
      MANAGED_AGENTS_BETA,
    );
    expect(requests[1].body).toEqual({
      events: [
        {
          type: "user.message",
          content: [{ type: "text", text: "Classify NM_000138.5:c.7003C>T" }],
        },
      ],
    });
  });

  test.each<[string, RunSettings, { id: string; effort: string }]>([
    [
      "a model alone, with the level the agent declares",
      { modelId: "model-b", effort: Effort.UNSPECIFIED },
      { id: "model-b", effort: "high" },
    ],
    [
      "an effort level alone, with the agent's own model",
      { modelId: undefined, effort: Effort.MAX },
      { id: "model-a", effort: "max" },
    ],
    [
      "a model and an effort level, as stated",
      { modelId: "model-b", effort: Effort.LOW },
      { id: "model-b", effort: "low" },
    ],
  ])(
    "a create that states %s overrides the model of the agent version it read",
    async (_what, run, model) => {
      const { client, requests } = creating({
        agent: {
          id: "agent_cfg",
          version: 7,
          model: { id: "model-a", effort: { type: "high" } },
        },
        session: sessionOn({ id: model.id, effort: { type: model.effort } }),
      });

      await client.createSession("Summarise the cohort.", run);

      expect(requests).toHaveLength(3);
      const [read, create, kickoff] = requests;
      expect([read.method, read.url.pathname]).toEqual([
        "GET",
        "/v1/agents/agent_cfg",
      ]);
      expect(read.headers.get("anthropic-beta")).toContain(MANAGED_AGENTS_BETA);
      expect(create.url.pathname).toBe("/v1/sessions");
      expect(create.headers.get("anthropic-beta")).toContain(
        MANAGED_AGENTS_BETA,
      );
      expect(create.body).toEqual({
        agent: {
          type: "agent_with_overrides",
          id: "agent_cfg",
          version: 7,
          model,
        },
        environment_id: "env_cfg",
      });
      // The overridden session is started like any other.
      expect(kickoff.url.pathname).toBe("/v1/sessions/sesn_created/events");
      expect(kickoff.body).toEqual({
        events: [
          {
            type: "user.message",
            content: [{ type: "text", text: "Summarise the cohort." }],
          },
        ],
      });
    },
  );

  test("a create that states an effort level needs none from the agent", async () => {
    const { client, requests } = creating({
      agent: { id: "agent_cfg", version: 7, model: { id: "model-a" } },
      session: sessionOn({ id: "model-a", effort: { type: "low" } }),
    });

    await client.createSession("Summarise the cohort.", {
      modelId: undefined,
      effort: Effort.LOW,
    });

    expect(requests[1].body).toEqual({
      agent: {
        type: "agent_with_overrides",
        id: "agent_cfg",
        version: 7,
        model: { id: "model-a", effort: "low" },
      },
      environment_id: "env_cfg",
    });
  });

  test("an override keeps what else the agent's model configuration states", async () => {
    // The override replaces the configuration whole, so a part left out would be lost.
    const { client, requests } = creating({
      agent: {
        id: "agent_cfg",
        version: 7,
        model: {
          id: "model-a",
          effort: { type: "high" },
          speed: "fast",
          inference_geo: "eu",
        },
      },
      session: sessionOn({ id: "model-b", effort: { type: "high" } }),
    });

    await client.createSession("Summarise the cohort.", {
      modelId: "model-b",
      effort: Effort.UNSPECIFIED,
    });

    expect(requests[1].body).toEqual({
      agent: {
        type: "agent_with_overrides",
        id: "agent_cfg",
        version: 7,
        model: {
          id: "model-b",
          effort: "high",
          speed: "fast",
          inference_geo: "eu",
        },
      },
      environment_id: "env_cfg",
    });
  });

  test("a create that states nothing returns the model and the level the reply states for the session", async () => {
    const { client } = creating({
      session: sessionOn({ id: "model-z", effort: { type: "medium" } }),
    });

    expect(
      await client.createSession("Summarise the cohort.", NOTHING_STATED),
    ).toEqual({
      sessionId: "sesn_created",
      modelId: "model-z",
      effortLevel: "medium",
    });
  });

  test.each<[string, { type: string } | undefined, string]>([
    ["another level", { type: "medium" }, '"medium"'],
    ["no level", undefined, "no effort level"],
  ])(
    "a stated effort level fails the create where the reply states %s, with both in the message, and the session gets no kickoff",
    async (_what, effort, recorded) => {
      spyOn(console, "error").mockImplementation(() => {});
      const { client, requests } = creating({
        agent: {
          id: "agent_cfg",
          version: 7,
          model: { id: "model-a", effort: { type: "high" } },
        },
        session: sessionOn({ id: "model-a", effort }),
      });

      const failure = await client
        .createSession("Summarise the cohort.", {
          modelId: undefined,
          effort: Effort.MAX,
        })
        .catch((e: unknown) => e);

      expect(failure).toBeInstanceOf(Error);
      expect((failure as Error).message).toContain(recorded);
      expect((failure as Error).message).toContain('"max"');
      expect(requests.map((req) => req.url.pathname)).toEqual([
        "/v1/agents/agent_cfg",
        "/v1/sessions",
      ]);
    },
  );

  test.each<[string, RunSettings, Replies]>([
    [
      "names another model than the stated one",
      { modelId: "model-b", effort: Effort.UNSPECIFIED },
      {
        agent: {
          id: "agent_cfg",
          version: 7,
          model: { id: "model-a", effort: { type: "high" } },
        },
        session: sessionOn({ id: "model-a", effort: { type: "high" } }),
      },
    ],
    [
      "states another effort level than the stated one",
      { modelId: undefined, effort: Effort.MAX },
      {
        agent: {
          id: "agent_cfg",
          version: 7,
          model: { id: "model-a", effort: { type: "high" } },
        },
        session: sessionOn({ id: "model-a", effort: { type: "high" } }),
      },
    ],
    ["names no model", NOTHING_STATED, { session: { id: "sesn_created" } }],
  ])(
    "a create whose reply %s logs the session it leaves idle, in one error line that repeats no model id",
    async (_what, run, replies) => {
      const logged = spyOn(console, "error").mockImplementation(() => {});
      const { client } = creating(replies);

      await client.createSession("Summarise the cohort.", run).catch(() => {});

      expect(logged.mock.calls).toHaveLength(1);
      const [line] = logged.mock.calls[0];
      expect(line).toContain("sesn_created");
      expect(line).not.toMatch(/model-[a-z]/);
    },
  );

  test("a reply that states no effort level returns none", async () => {
    const { client } = creating({ session: sessionOn({ id: "model-a" }) });

    const created = await client.createSession(
      "Summarise the cohort.",
      NOTHING_STATED,
    );

    expect(created.effortLevel).toBeUndefined();
  });

  test("a stated model that the reply does not name fails the create, and the session gets no kickoff", async () => {
    spyOn(console, "error").mockImplementation(() => {});
    const { client, requests } = creating({
      agent: {
        id: "agent_cfg",
        version: 7,
        model: { id: "model-a", effort: { type: "high" } },
      },
      session: sessionOn({ id: "model-a", effort: { type: "high" } }),
    });

    await expect(
      client.createSession("Summarise the cohort.", {
        modelId: "model-b",
        effort: Effort.UNSPECIFIED,
      }),
    ).rejects.toThrow("does not run on the model its create stated");
    expect(requests.map((req) => req.url.pathname)).toEqual([
      "/v1/agents/agent_cfg",
      "/v1/sessions",
    ]);
  });

  test.each<[string, unknown]>([
    ["no agent snapshot", { id: "sesn_created" }],
    ["a blank model id", sessionOn({ id: " ", effort: { type: "high" } })],
  ])(
    "a reply with %s fails the create for naming no model, and the session gets no kickoff",
    async (_what, session) => {
      spyOn(console, "error").mockImplementation(() => {});
      const { client, requests } = creating({ session });

      await expect(
        client.createSession("Summarise the cohort.", NOTHING_STATED),
      ).rejects.toThrow("names no model");
      expect(requests.map((req) => req.url.pathname)).toEqual(["/v1/sessions"]);
    },
  );

  test("a create that states a model alone fails before any session is created where the agent declares no effort level", async () => {
    // Sent without a level, the model would run at whatever the provider assumes for it.
    const { client, requests } = creating({
      agent: { id: "agent_cfg", version: 7, model: { id: "model-a" } },
      session: sessionOn({ id: "model-b", effort: { type: "high" } }),
    });

    await expect(
      client.createSession("Summarise the cohort.", {
        modelId: "model-b",
        effort: Effort.UNSPECIFIED,
      }),
    ).rejects.toThrow("states no effort level");
    expect(requests.map((req) => req.url.pathname)).toEqual([
      "/v1/agents/agent_cfg",
    ]);
  });

  /** A create of a session on `model-b` at `xhigh`, over a platform that refuses the override
   *  with `refusal`: what the create raised, the requests made, and what was logged as a warning. */
  async function refusedOverride(refusal: Response) {
    const warned = spyOn(console, "warn").mockImplementation(() => {});
    const { client, requests } = creating({
      agent: {
        id: "agent_cfg",
        version: 7,
        model: { id: "model-a", effort: { type: "high" } },
      },
      session: refusal,
    });
    const raised = await client
      .createSession("Summarise the cohort.", {
        modelId: "model-b",
        effort: Effort.XHIGH,
      })
      .catch((e: unknown) => e);
    return { raised, requests, warnings: warned.mock.calls.map(String) };
  }

  test("the provider's refusal of an override reaches the caller as invalid input, with the provider's reason", async () => {
    const { raised, requests } = await refusedOverride(
      anthropicErrorResponse(
        400,
        "invalid_request_error",
        "effort xhigh is not supported by model-b",
      ),
    );

    expect(raised).toBeInstanceOf(ClientInputError);
    expect((raised as Error).message).toEndWith(
      ": effort xhigh is not supported by model-b",
    );
    expect(requests.map((req) => req.url.pathname)).toEqual([
      "/v1/agents/agent_cfg",
      "/v1/sessions",
    ]);
  });

  test("the provider's refusal of an override is logged without its reason, which can quote a model id", async () => {
    const { warnings } = await refusedOverride(
      anthropicErrorResponse(
        400,
        "invalid_request_error",
        "effort xhigh is not supported by model-b",
      ),
    );

    expect(warnings).toHaveLength(1);
    expect(warnings[0]).not.toContain("model-b");
  });

  test("a refusal of an override whose body states no reason still reaches the caller as invalid input", async () => {
    const { raised } = await refusedOverride(
      new Response("refused", { status: 400 }),
    );

    expect(raised).toBeInstanceOf(ClientInputError);
    expect((raised as Error).message).toContain("refused");
  });

  test.each<[string, RunSettings, Replies, new (...args: never[]) => Error]>([
    [
      "a 400 for a create that states nothing",
      NOTHING_STATED,
      {
        session: anthropicErrorResponse(
          400,
          "invalid_request_error",
          "the environment is archived",
        ),
      },
      Anthropic.BadRequestError,
    ],
    [
      "a 404 for a create that overrides",
      { modelId: "model-b", effort: Effort.UNSPECIFIED },
      {
        agent: {
          id: "agent_cfg",
          version: 7,
          model: { id: "model-a", effort: { type: "high" } },
        },
        session: anthropicErrorResponse(
          404,
          "not_found_error",
          "model not found",
        ),
      },
      Anthropic.NotFoundError,
    ],
    [
      "a 400 for the agent read of a create that overrides",
      { modelId: "model-b", effort: Effort.UNSPECIFIED },
      {
        agent: anthropicErrorResponse(
          400,
          "invalid_request_error",
          "malformed agent id",
        ),
        session: sessionOn({ id: "model-b", effort: { type: "high" } }),
      },
      Anthropic.BadRequestError,
    ],
  ])(
    "%s stays the provider's error, which is a fault of the server's",
    async (_what, run, replies, raised) => {
      const { client } = creating(replies);

      const failure = await client
        .createSession("Summarise the cohort.", run)
        .catch((e: unknown) => e);

      expect(failure).toBeInstanceOf(raised);
      expect(failure).not.toBeInstanceOf(ClientInputError);
    },
  );

  test("listing session events requests ascending order and pages cursors to the end", async () => {
    const { client, requests } = anthropicClientOverFetch((req) => {
      if (req.url.pathname !== "/v1/sessions/sesn_1/events") {
        return anthropicErrorResponse(
          404,
          "not_found_error",
          "unexpected path",
        );
      }
      return req.url.searchParams.get("page") === null
        ? jsonResponse({
            data: [
              ev({ type: "user.message", id: "u1", content: text("first") }),
            ],
            next_page: "cursor_2",
          })
        : jsonResponse({
            data: [
              ev({
                type: "agent.message",
                id: "m1",
                content: text("second"),
              }),
            ],
            next_page: null,
          });
    });

    const session = await client.listEvents("sesn_1");
    expect(session.events.map((e) => e.id)).toEqual(["u1", "m1"]);
    expect(requests).toHaveLength(2);
    expect(requests[0].url.searchParams.get("order")).toBe("asc");
    expect(requests[0].url.searchParams.get("page")).toBeNull();
    expect(requests[0].headers.get("anthropic-beta")).toContain(
      MANAGED_AGENTS_BETA,
    );
    expect(requests[1].url.searchParams.get("order")).toBe("asc");
    expect(requests[1].url.searchParams.get("page")).toBe("cursor_2");
    expect(requests[1].headers.get("anthropic-beta")).toContain(
      MANAGED_AGENTS_BETA,
    );
  });

  test("listing thread events scopes the path to the session and pages cursors to the end", async () => {
    const { client, requests } = anthropicClientOverFetch((req) => {
      if (req.url.pathname !== "/v1/sessions/sesn_1/threads/sthr_1/events") {
        return anthropicErrorResponse(
          404,
          "not_found_error",
          "unexpected path",
        );
      }
      return req.url.searchParams.get("page") === null
        ? jsonResponse({
            data: [
              ev({
                type: "agent.thread_message_received",
                id: "tin",
                from_session_thread_id: ROOT,
                content: text("sweep corpus"),
              }),
            ],
            next_page: "cursor_t2",
          })
        : jsonResponse({
            data: [
              ev({
                type: "agent.message",
                id: "tout",
                content: text("found two assays"),
              }),
            ],
            next_page: null,
          });
    });

    const thread = await client.listThreadEvents("sesn_1", "sthr_1");
    expect(thread.map((e) => e.id)).toEqual(["tin", "tout"]);
    expect(requests).toHaveLength(2);
    expect(requests[0].url.pathname).toBe(
      "/v1/sessions/sesn_1/threads/sthr_1/events",
    );
    expect(requests[0].url.searchParams.get("page")).toBeNull();
    expect(requests[0].headers.get("anthropic-beta")).toContain(
      MANAGED_AGENTS_BETA,
    );
    expect(requests[1].url.searchParams.get("page")).toBe("cursor_t2");
    expect(requests[1].headers.get("anthropic-beta")).toContain(
      MANAGED_AGENTS_BETA,
    );
  });
});
