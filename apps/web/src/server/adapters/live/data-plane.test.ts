import { afterEach, describe, expect, mock, spyOn, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { Code, ConnectError } from "@connectrpc/connect";
import { WorkerOutcome_Kind } from "@themis/session-storage/contract";
import {
  initialProvenance,
  PROVENANCE_DOCUMENT,
  type ProvenanceState,
} from "@themis/session-storage/provenance";
import {
  BACKGROUND_CONTEXT as context,
  defineDoc,
  defineExtension,
  defineTool,
  type FakeSessionStore,
  fauxAssistantMessage,
  fauxToolCall,
  openScriptedHarness,
} from "@themis/session-storage/testing";
import {
  type Analysis,
  AnalysisSchema,
  Effort,
  StoredSessionState_LeaseState,
} from "@/models/workbench";
import { freeForm } from "@/models/workbench.test-support";
import {
  ClientInputError,
  NoSessionStorageError,
  ResourceNotFoundError,
  SessionStoreUnavailableError,
} from "../../errors";
import type {
  CreateAnalysisInput,
  RunSettings,
  SessionAttributes,
} from "../../ports";
import {
  conversation,
  gatedShell,
  KICKOFF,
  KICKOFF_TEXT,
} from "./conversation.test-support";
import type { DataPlane } from "./data-plane";
import {
  creatingDataPlane,
  FakeSessionStores,
} from "./data-plane.test-support";

// The live data plane over the package's fake session store, one store for each Analysis, and
// where a test needs a conversation, over a Pi Durable harness that writes it with a scripted
// model.

const EMPTY_SESSION: SessionAttributes = {
  dataScope: { familyIds: [] },
  clinvarMask: { smallVariants: [], structuralVariants: [] },
};

function createInput(
  session: SessionAttributes = EMPTY_SESSION,
  run: RunSettings = { modelId: undefined, effort: Effort.UNSPECIFIED },
): CreateAnalysisInput {
  return {
    inputs: freeForm("Summarise the cohort."),
    projectId: "proj_a",
    userEmail: "someone@example.org",
    session,
    run,
  };
}

/** A row as the database holds one of an Analysis with no session storage. */
function analysisWith(sessionId: string): Analysis {
  return create(AnalysisSchema, {
    id: "an_1",
    sessionId,
    projectId: "proj_a",
  });
}

const TURN = "7d3f2a10-5c4b-4e6a-9b8c-1d2e3f4a5b6c";

/** The provenance document as a harness of the job's image defines it. */
const Provenance = defineDoc<ProvenanceState>({
  ...PROVENANCE_DOCUMENT,
  initial: initialProvenance,
  checkpointWhen: () => false,
});

afterEach(() => {
  mock.restore();
});

describe("a created Analysis's session id", () => {
  test("is of the form that says its conversation is in session storage, and one component of a git ref name", async () => {
    const { plane } = creatingDataPlane();

    const { analysis } = await plane.createAnalysis(createInput());

    expect(analysis.sessionId).toMatch(/^ths_[0-9a-f]{32}$/);
  });

  test("differs between two creates", async () => {
    const { plane } = creatingDataPlane();

    const first = await plane.createAnalysis(createInput());
    const second = await plane.createAnalysis(createInput());

    expect(second.analysis.sessionId).not.toBe(first.analysis.sessionId);
  });
});

describe("a created Analysis's kickoff", () => {
  test("is stored as its session's one unread message, with the rendered text", async () => {
    const { plane } = creatingDataPlane();

    const { analysis } = await plane.createAnalysis(createInput());

    const reply = await plane.pollEvents(analysis, undefined);
    expect(reply.queuedTurns.map((turn) => turn.text)).toEqual([
      "Summarise the cohort.",
    ]);
  });

  test("carries the stated model and the stated effort level in the provider's word", async () => {
    const { plane, stores } = creatingDataPlane();

    const { analysis } = await plane.createAnalysis(
      createInput(EMPTY_SESSION, { modelId: "model-b", effort: Effort.XHIGH }),
    );

    const unread = await stores
      .of(analysis.sessionId)
      .client({})
      .readInbound({});
    expect(unread.messages.map((inbound) => inbound.message?.message)).toEqual([
      {
        case: "kickoff",
        value: expect.objectContaining({
          modelId: "model-b",
          effort: "xhigh",
        }),
      },
    ]);
  });

  test("carries the default model and the default level where the create states neither", async () => {
    const { plane, stores } = creatingDataPlane();

    const { analysis } = await plane.createAnalysis(createInput());

    const unread = await stores
      .of(analysis.sessionId)
      .client({})
      .readInbound({});
    expect(unread.messages.map((inbound) => inbound.message?.message)).toEqual([
      {
        case: "kickoff",
        value: expect.objectContaining({ modelId: "model-a", effort: "high" }),
      },
    ]);
  });

  test("enqueues one wake-up", async () => {
    const { plane, stores } = creatingDataPlane();

    const { analysis } = await plane.createAnalysis(createInput());

    expect(stores.of(analysis.sessionId).wakeUps).toBe(1);
  });

  test("is not stored when the write of the rows fails", async () => {
    const { plane, sessions } = creatingDataPlane(
      new Error("the write was refused"),
    );

    await expect(plane.createAnalysis(createInput())).rejects.toThrow(
      "the write was refused",
    );
    expect(sessions).toEqual([]);
  });
});

describe("a create whose kickoff could not be stored", () => {
  test("fails, with the session store's failure", async () => {
    spyOn(console, "error").mockImplementation(() => {});
    const { plane, stores } = creatingDataPlane();
    stores.failure = new ConnectError("no route", Code.Unavailable);

    await expect(plane.createAnalysis(createInput())).rejects.toThrow(
      "no route",
    );
  });

  test("leaves an Analysis whose first poll stores the kickoff", async () => {
    spyOn(console, "error").mockImplementation(() => {});
    const { plane, stores, rows } = creatingDataPlane();
    stores.failure = new ConnectError("no route", Code.Unavailable);
    await plane.createAnalysis(createInput()).catch(() => {});
    stores.failure = undefined;
    const [row] = rows;
    // The row as a later request reads it back from the database.
    const analysis = create(AnalysisSchema, {
      id: row.id,
      sessionId: row.sessionId,
      projectId: row.projectId,
      inputs: row.inputs,
      modelId: row.modelId ?? undefined,
      effort: Effort.HIGH,
    });

    const reply = await plane.pollEvents(analysis, undefined);

    expect(reply.queuedTurns.map((turn) => turn.text)).toEqual([
      "Summarise the cohort.",
    ]);
    expect(reply.agentTurnGoing).toBe(true);
  });

  test("succeeds with one kickoff stored where the reply to its first append was lost", async () => {
    const { plane, stores } = creatingDataPlane();
    stores.loseNextReply = true;

    const { analysis } = await plane.createAnalysis(createInput());

    const unread = await stores
      .of(analysis.sessionId)
      .client({})
      .readInbound({});
    expect(unread.messages.map((inbound) => inbound.requestId)).toEqual([
      "web:kickoff",
    ]);
  });

  test("does not repeat an append that the session store answered with its own verdict", async () => {
    spyOn(console, "error").mockImplementation(() => {});
    const { plane, stores } = creatingDataPlane();
    stores.failure = new ConnectError(
      "the Analysis has no row",
      Code.NotFound,
      { "x-themis-status-authored": "1" },
    );

    await plane.createAnalysis(createInput()).catch(() => {});

    expect(stores.made.map((call) => call.rpc)).toEqual(["appendInbound"]);
  });

  test("succeeds where the first append stored the kickoff without a wake-up and its repeat got no answer", async () => {
    spyOn(console, "warn").mockImplementation(() => {});
    const { plane, stores } = creatingDataPlane();
    stores.wakeUpsFail = true;
    const append = stores.calls.appendInbound;
    let appends = 0;
    stores.calls.appendInbound = async (request, options) => {
      appends += 1;
      if (appends > 1) throw new ConnectError("no route", Code.Unavailable);
      return append(request, options);
    };

    const { analysis } = await plane.createAnalysis(createInput());

    const unread = await stores
      .of(analysis.sessionId)
      .client({})
      .readInbound({});
    expect(unread.messages).toHaveLength(1);
  });

  test("leaves an Analysis whose kickoff a poll stores although a steer was stored first", async () => {
    spyOn(console, "error").mockImplementation(() => {});
    const { plane, stores, rows } = creatingDataPlane();
    stores.failure = new ConnectError("no route", Code.Unavailable);
    await plane.createAnalysis(createInput()).catch(() => {});
    stores.failure = undefined;
    const [row] = rows;
    const analysis = create(AnalysisSchema, {
      id: row.id,
      sessionId: row.sessionId,
      projectId: row.projectId,
      inputs: row.inputs,
      modelId: row.modelId ?? undefined,
      effort: Effort.HIGH,
    });
    await plane.steerAnalysis(analysis, "Also check splice.", TURN);

    const reply = await plane.pollEvents(analysis, undefined);

    expect(reply.queuedTurns.map((turn) => turn.text).sort()).toEqual([
      "Also check splice.",
      "Summarise the cohort.",
    ]);
  });

  test("succeeds where the session store stored the kickoff and could not enqueue its wake-up", async () => {
    spyOn(console, "warn").mockImplementation(() => {});
    const { plane, stores } = creatingDataPlane();
    stores.wakeUpsFail = true;

    const { analysis } = await plane.createAnalysis(createInput());

    const unread = await stores
      .of(analysis.sessionId)
      .client({})
      .readInbound({});
    expect(unread.messages.map((inbound) => inbound.requestId)).toEqual([
      "web:kickoff",
    ]);
  });
});

describe("a poll of an Analysis whose kickoff is stored", () => {
  test("stores no second kickoff", async () => {
    const { plane, sessions } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());

    await plane.pollEvents(analysis, undefined);

    expect(sessions).toEqual(["Summarise the cohort."]);
  });
});

describe("a created Analysis's model and effort level", () => {
  test("are the stated ones, in the row and in the answer", async () => {
    const { plane, rows } = creatingDataPlane();

    const created = await plane.createAnalysis(
      createInput(EMPTY_SESSION, { modelId: "model-b", effort: Effort.MAX }),
    );

    expect(rows.map((row) => [row.modelId, row.effortLevel])).toEqual([
      ["model-b", "max"],
    ]);
    expect(created.analysis.modelId).toBe("model-b");
    expect(created.analysis.effort).toBe(Effort.MAX);
  });

  test("are the deployment's default model and the default level where the create states neither", async () => {
    const { plane, rows } = creatingDataPlane();

    const created = await plane.createAnalysis(createInput());

    expect(rows.map((row) => [row.modelId, row.effortLevel])).toEqual([
      ["model-a", "high"],
    ]);
    expect(created.analysis.modelId).toBe("model-a");
    expect(created.analysis.effort).toBe(Effort.HIGH);
  });
});

describe("a created Analysis's creator", () => {
  test("is written with the Analysis's row as the account the request was made as", async () => {
    const { plane, rows } = creatingDataPlane();

    await plane.createAnalysis({
      ...createInput(),
      userEmail: "jane.roe@example.org",
    });

    expect(rows.map((row) => row.createdBy)).toEqual(["jane.roe@example.org"]);
  });

  test("is stated by the create's answer", async () => {
    const { plane } = creatingDataPlane();

    const created = await plane.createAnalysis({
      ...createInput(),
      userEmail: "jane.roe@example.org",
    });

    expect(created.analysis.createdBy).toBe("jane.roe@example.org");
  });
});

describe("a created Analysis's session attributes", () => {
  test.each<[string, SessionAttributes]>([
    [
      "the empty scope and the empty mask",
      {
        dataScope: { familyIds: [] },
        clinvarMask: { smallVariants: [], structuralVariants: [] },
      },
    ],
    [
      "a scope of two families",
      {
        dataScope: { familyIds: ["f-2", "f-1"] },
        clinvarMask: { smallVariants: [], structuralVariants: [] },
      },
    ],
    [
      "a mask with an entry in each list",
      {
        dataScope: { familyIds: [] },
        clinvarMask: {
          smallVariants: [{ chromosome: "chr2", start: 5200, end: 5200 }],
          structuralVariants: [
            { chromosome: "chr2", start: 90000, end: 94999 },
          ],
        },
      },
    ],
  ])(
    "with %s are written with the session's row, and the create answers with what it wrote",
    async (_what, session) => {
      const { plane, rows } = creatingDataPlane();

      const created = await plane.createAnalysis(createInput(session));

      expect(rows.map((row) => row.session)).toEqual([session]);
      expect(rows.map((row) => row.id)).toEqual([created.analysis.id]);
      // The same value, not an equal one: the answer cannot state what the write did not bind.
      expect(created.session).toBe(rows[0]?.session);
    },
  );
});

describe.each([
  ["a session Anthropic hosts", "sesn_01xyz"],
  ["a run a tool drove outside the workbench", "pi_abc"],
])("an Analysis without session storage (%s)", (_kind, sessionId) => {
  test("polls to an empty conversation without a call to the session store", async () => {
    const { plane, stores } = creatingDataPlane();

    const reply = await plane.pollEvents(analysisWith(sessionId), undefined);

    expect(reply.events).toEqual([]);
    expect(stores.made).toEqual([]);
  });

  test.each([
    [
      "a thread read",
      (plane: DataPlane) =>
        plane.getThread(analysisWith(sessionId), "57", undefined),
    ],
    [
      "a steer",
      (plane: DataPlane) =>
        plane.steerAnalysis(analysisWith(sessionId), "hello", TURN),
    ],
    [
      "an interrupt",
      (plane: DataPlane) => plane.interruptAnalysis(analysisWith(sessionId)),
    ],
    [
      "a read of its stored conversation",
      (plane: DataPlane) =>
        plane.readStoredConversation(
          analysisWith(sessionId),
          undefined,
          undefined,
        ),
    ],
  ] as const)(
    "refuses %s without a call to the session store",
    async (_label, act) => {
      const { plane, stores } = creatingDataPlane();

      await expect(act(plane)).rejects.toBeInstanceOf(NoSessionStorageError);
      expect(stores.made).toEqual([]);
    },
  );
});

describe("an Analysis whose session id is of no known form", () => {
  test("is read from the session store, so a failed read surfaces", async () => {
    const { plane, stores } = creatingDataPlane();
    stores.failure = new ConnectError("no such session", Code.PermissionDenied);

    await expect(
      plane.pollEvents(analysisWith("unknown_123"), undefined),
    ).rejects.toThrow("no such session");
  });

  test("gets no kickoff stored by a poll", async () => {
    const { plane, stores } = creatingDataPlane();

    await plane.pollEvents(analysisWith("unknown_123"), undefined);

    expect(stores.made.map((call) => call.rpc)).toEqual(["readTranscript"]);
  });
});

describe("a steer", () => {
  test("is stored for the agent loop and shown as a queued turn by the next poll", async () => {
    const { plane } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());

    await plane.steerAnalysis(analysis, "Also check splice.", TURN);

    const reply = await plane.pollEvents(analysis, undefined);
    expect(reply.queuedTurns.map((turn) => turn.text)).toEqual([
      "Summarise the cohort.",
      "Also check splice.",
    ]);
  });

  test("sent twice under one request id is stored once", async () => {
    const { plane } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());

    await plane.steerAnalysis(analysis, "Also check splice.", TURN);
    await plane.steerAnalysis(analysis, "Also check splice.", TURN);

    const reply = await plane.pollEvents(analysis, undefined);
    expect(reply.queuedTurns).toHaveLength(2);
  });

  test("is accepted while a tool call of the run is in flight", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const run = await runningTool(stores.of(analysis.sessionId));

    await plane.steerAnalysis(analysis, "Also check splice.", TURN);

    const reply = await plane.pollEvents(analysis, undefined);
    expect(reply.queuedTurns.map((turn) => turn.text)).toContain(
      "Also check splice.",
    );
    await run.finish();
  });

  test("fails as a session store to ask again where it stored the turn and could not enqueue its wake-up", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    stores.wakeUpsFail = true;

    await expect(
      plane.steerAnalysis(analysis, "Also check splice.", TURN),
    ).rejects.toBeInstanceOf(SessionStoreUnavailableError);
  });

  test("for an Analysis whose row has gone is answered as an Analysis that does not exist", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    stores.failure = new ConnectError(
      "the Analysis has no row",
      Code.NotFound,
      { "x-themis-status-authored": "1" },
    );

    await expect(
      plane.steerAnalysis(analysis, "Also check splice.", TURN),
    ).rejects.toBeInstanceOf(ResourceNotFoundError);
  });
});

/** A harness on `store` whose run has a tool call in flight. `finish` lets the call return and
 *  closes the harness. */
async function runningTool(
  store: FakeSessionStore,
): Promise<{ finish(): Promise<void> }> {
  let release: () => void = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  let started: () => void = () => {};
  const running = new Promise<void>((resolve) => {
    started = resolve;
  });
  const scripted = await openScriptedHarness(store, {
    extensions: [
      defineExtension({
        name: "test-tools",
        tools: [
          defineTool({
            name: "shell",
            description: "Run a command.",
            parameters: { type: "object", properties: {} },
            execute: async () => {
              started();
              await held;
              return { output: [{ type: "text", text: "done" }] };
            },
          }),
        ],
      }),
    ],
  });
  scripted.model.setResponses([
    fauxAssistantMessage([fauxToolCall("shell", {}, { id: "call-1" })], {
      stopReason: "toolUse",
    }),
    fauxAssistantMessage("Done."),
  ]);
  const submission = await scripted.root.submit(
    { type: "input", content: "Go.", requestId: "web:kickoff" },
    context,
  );
  await running;
  return {
    finish: async () => {
      release();
      await submission.wait(context);
      await scripted.close();
    },
  };
}

describe("an interrupt", () => {
  test("is stored while a run is going, and the call says so", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const store = stores.of(analysis.sessionId);
    const run = await runningTool(store);

    const stored = await plane.interruptAnalysis(analysis);

    expect(stored).toBe(true);
    const unread = await store.client({}).readInbound({});
    expect(
      unread.messages.map((inbound) => inbound.message?.message.case),
    ).toContain("interrupt");
    await run.finish();
  });

  test("is stored once while it waits, however often the curator presses stop, and a later call says that it stored none", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const store = stores.of(analysis.sessionId);
    const run = await runningTool(store);

    const first = await plane.interruptAnalysis(analysis);
    const second = await plane.interruptAnalysis(analysis);

    expect([first, second]).toEqual([true, false]);
    const unread = await store.client({}).readInbound({});
    expect(
      unread.messages.filter(
        (inbound) => inbound.message?.message.case === "interrupt",
      ),
    ).toHaveLength(1);
    await run.finish();
  });

  test("is stored again once a steer waits behind the interrupt that waits, which will not stop the steer's run", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const store = stores.of(analysis.sessionId);
    const run = await runningTool(store);
    await plane.interruptAnalysis(analysis);
    await plane.steerAnalysis(analysis, "Also check splice.", TURN);

    const stored = await plane.interruptAnalysis(analysis);

    expect(stored).toBe(true);
    const unread = await store.client({}).readInbound({});
    expect(
      unread.messages.filter(
        (inbound) => inbound.message?.message.case === "interrupt",
      ),
    ).toHaveLength(2);
    await run.finish();
  });

  test("is stored once behind a steer that waits, however often the curator presses stop", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const store = stores.of(analysis.sessionId);
    const run = await runningTool(store);
    await plane.steerAnalysis(analysis, "Also check splice.", TURN);

    const first = await plane.interruptAnalysis(analysis);
    const second = await plane.interruptAnalysis(analysis);

    expect([first, second]).toEqual([true, false]);
    const unread = await store.client({}).readInbound({});
    expect(
      unread.messages.filter(
        (inbound) => inbound.message?.message.case === "interrupt",
      ),
    ).toHaveLength(1);
    await run.finish();
  });

  test("a repeat under the id of the interrupt that waits stores nothing new and says that one is stored", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const store = stores.of(analysis.sessionId);
    const run = await runningTool(store);
    const interruptId = "3f2b8c1e-7a4d-4e9b-9c0f-5d6e7f8a9b0c";

    const first = await plane.interruptAnalysis(analysis, interruptId);
    const repeat = await plane.interruptAnalysis(analysis, interruptId);

    expect([first, repeat]).toEqual([true, true]);
    const unread = await store.client({}).readInbound({});
    expect(
      unread.messages.filter(
        (inbound) => inbound.message?.message.case === "interrupt",
      ),
    ).toHaveLength(1);
    await run.finish();
  });

  test("a repeat under the id of an interrupt that a worker took, sent after the run has stopped, stores nothing and says that one is stored", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const store = stores.of(analysis.sessionId);
    const run = await runningTool(store);
    const interruptId = "3f2b8c1e-7a4d-4e9b-9c0f-5d6e7f8a9b0c";
    const first = await plane.interruptAnalysis(analysis, interruptId);
    const writer = store.client({ leaseEpoch: BigInt(1) });
    for (const requestId of ["web:kickoff", `web:interrupt:${interruptId}`]) {
      await writer.ackInbound({
        requestId,
        result: { case: "delivered", value: {} },
      });
    }
    await run.finish();

    const repeat = await plane.interruptAnalysis(analysis, interruptId);

    expect([first, repeat]).toEqual([true, true]);
    expect((await store.client({}).readInbound({})).messages).toEqual([]);
  });

  test("a repeat of a call whose interrupt was stored without a wake-up enqueues the wake-up and stores nothing new", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const store = stores.of(analysis.sessionId);
    const run = await runningTool(store);
    const interruptId = "3f2b8c1e-7a4d-4e9b-9c0f-5d6e7f8a9b0c";
    stores.wakeUpsFail = true;
    await expect(
      plane.interruptAnalysis(analysis, interruptId),
    ).rejects.toBeInstanceOf(SessionStoreUnavailableError);
    stores.wakeUpsFail = false;
    const before = store.wakeUps;

    const repeat = await plane.interruptAnalysis(analysis, interruptId);

    expect(repeat).toBe(true);
    expect(store.wakeUps).toBe(before + 1);
    const unread = await store.client({}).readInbound({});
    expect(
      unread.messages.filter(
        (inbound) => inbound.message?.message.case === "interrupt",
      ),
    ).toHaveLength(1);
    await run.finish();
  });

  test("under an id that the session holds a steer with is the caller's fault", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const interruptId = "3f2b8c1e-7a4d-4e9b-9c0f-5d6e7f8a9b0c";
    await stores
      .of(analysis.sessionId)
      .client({})
      .appendInbound({
        requestId: `web:interrupt:${interruptId}`,
        message: {
          message: { case: "steer", value: { text: "Check the father." } },
        },
      });

    await expect(
      plane.interruptAnalysis(analysis, interruptId),
    ).rejects.toBeInstanceOf(ClientInputError);
  });

  test("stores nothing where no work of the agent's turn is left, and the call says so", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const store = stores.of(analysis.sessionId);
    const scripted = await openScriptedHarness(store);
    scripted.model.setResponses([fauxAssistantMessage("Done.")]);
    const submission = await scripted.root.submit(
      { type: "input", content: "Go.", requestId: "web:kickoff" },
      context,
    );
    await submission.wait(context);
    await store.client({ leaseEpoch: BigInt(1) }).ackInbound({
      requestId: "web:kickoff",
      result: { case: "delivered", value: {} },
    });
    await scripted.close();
    const before = store.wakeUps;

    const stored = await plane.interruptAnalysis(analysis);

    expect(stored).toBe(false);
    expect(store.wakeUps).toBe(before);
    expect((await store.client({}).readInbound({})).messages).toEqual([]);
  });
});

describe("a thread read", () => {
  test("of a conversation the Analysis's session storage does not hold is not-found", async () => {
    const { plane } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());

    await expect(
      plane.getThread(analysis, "57", undefined),
    ).rejects.toBeInstanceOf(ResourceNotFoundError);
  });

  test.each([
    "sthr_1",
    "1",
    "0",
    "-3",
    "1e3",
    "9007199254740993",
    "12345678901234567",
  ])(
    "of the id %s, which names no conversation, is not-found without a call to the session store",
    async (threadId) => {
      const { plane, stores } = creatingDataPlane();
      const { analysis } = await plane.createAnalysis(createInput());
      const before = stores.made.length;

      await expect(
        plane.getThread(analysis, threadId, undefined),
      ).rejects.toBeInstanceOf(ResourceNotFoundError);
      expect(stores.made).toHaveLength(before);
    },
  );
});

describe("a read of a stored conversation", () => {
  test("returns the coordinator's entries as the agent loop stored them", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const scripted = await openScriptedHarness(stores.of(analysis.sessionId));
    scripted.model.setResponses([fauxAssistantMessage("Done.")]);
    const submission = await scripted.root.submit(
      { type: "input", content: "Go.", requestId: "web:kickoff" },
      context,
    );
    await submission.wait(context);
    await scripted.close();

    const stored = await plane.readStoredConversation(
      analysis,
      undefined,
      undefined,
    );

    const kinds = stored.entries.map(
      (entry) => (JSON.parse(entry) as { kind: string }).kind,
    );
    expect(kinds).toEqual(["pi.user", "pi.assistant"]);
  });

  test("returns the conversation's settings, which state the model it asks for", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const scripted = await openScriptedHarness(stores.of(analysis.sessionId));
    await scripted.close();

    const stored = await plane.readStoredConversation(
      analysis,
      undefined,
      undefined,
    );

    expect(JSON.parse(stored.settings ?? "null")).toMatchObject({
      model: { provider: "faux" },
    });
  });

  test("reads on from the cursor of the reply before", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const scripted = await openScriptedHarness(stores.of(analysis.sessionId));
    scripted.model.setResponses([
      fauxAssistantMessage("First."),
      fauxAssistantMessage("Second."),
    ]);
    await (
      await scripted.root.submit({ type: "input", content: "One." }, context)
    ).wait(context);
    const first = await plane.readStoredConversation(
      analysis,
      undefined,
      undefined,
    );
    await (
      await scripted.root.submit({ type: "input", content: "Two." }, context)
    ).wait(context);
    await scripted.close();

    const second = await plane.readStoredConversation(
      analysis,
      undefined,
      first.cursor,
    );

    const kinds = second.entries.map(
      (entry) => (JSON.parse(entry) as { kind: string }).kind,
    );
    expect(kinds).toEqual(["pi.user", "pi.assistant"]);
  });

  test("states a kickoff that the agent loop acknowledged as failed as a turn that never started, with its reason", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const store = stores.of(analysis.sessionId);
    await store.client({ leaseEpoch: store.grantLease(1) }).ackInbound({
      requestId: "web:kickoff",
      result: { case: "failed", value: { reason: "unknown model" } },
    });

    const stored = await plane.readStoredConversation(
      analysis,
      undefined,
      undefined,
    );

    expect(stored.agentTurn?.state).toMatchObject({
      case: "notStarted",
      value: {
        cause: { case: "kickoffFailed", value: { reason: "unknown model" } },
      },
    });
  });

  test("states what the last worker recorded", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    stores
      .of(analysis.sessionId)
      .recordOutcome(WorkerOutcome_Kind.START_FAILED, "no workspace");

    const stored = await plane.readStoredConversation(
      analysis,
      undefined,
      undefined,
    );

    expect(stored.session?.lastOutcome?.detail).toBe("no workspace");
  });

  test("states that the session store has stopped starting workers", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    stores.of(analysis.sessionId).setStartLimitReached(true);

    const stored = await plane.readStoredConversation(
      analysis,
      undefined,
      undefined,
    );

    expect(stored.session?.startLimitReached).toBe(true);
  });

  test("of a thread the session storage does not hold is not-found", async () => {
    const { plane } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());

    await expect(
      plane.readStoredConversation(analysis, "57", undefined),
    ).rejects.toBeInstanceOf(ResourceNotFoundError);
  });

  test.each([
    [
      "no lease before a worker has taken one",
      (_store: FakeSessionStore) => {},
      StoredSessionState_LeaseState.NOT_GRANTED,
    ],
    [
      "a live lease while a worker holds it",
      (store: FakeSessionStore) => {
        store.grantLease(1);
      },
      StoredSessionState_LeaseState.LIVE,
    ],
    [
      "a released lease after its worker released it",
      (store: FakeSessionStore) => {
        store.grantLease(1);
        store.releaseLease();
      },
      StoredSessionState_LeaseState.RELEASED,
    ],
    [
      "an expired lease after its worker died",
      (store: FakeSessionStore) => {
        store.grantLease(1);
        store.expireLease();
      },
      StoredSessionState_LeaseState.EXPIRED,
    ],
  ])("states %s", async (_what, arrange, leaseState) => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    arrange(stores.of(analysis.sessionId));

    const stored = await plane.readStoredConversation(
      analysis,
      undefined,
      undefined,
    );

    expect(stored.session?.leaseState).toBe(leaseState);
  });

  test("states the build that the agent loop recorded in the session's provenance document", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const scripted = await openScriptedHarness(stores.of(analysis.sessionId));
    await scripted.harness.commit(async (tx) => {
      (await tx.doc(Provenance)).builds.push({
        since: 1_797_000_000_000,
        imageCommit: "4f2a9c1",
        piVersion: "1.8.0",
        skills: [
          { name: "evidence", digest: "sha256:aa11" },
          { name: "report", digest: "sha256:bb22" },
        ],
      });
    }, context);
    await scripted.close();

    const stored = await plane.readStoredConversation(
      analysis,
      undefined,
      undefined,
    );

    expect(stored.session?.builds).toMatchObject([
      {
        since: { seconds: BigInt(1_797_000_000), nanos: 0 },
        imageCommit: "4f2a9c1",
        libraryVersion: "1.8.0",
        skills: [
          { name: "evidence", digest: "sha256:aa11" },
          { name: "report", digest: "sha256:bb22" },
        ],
      },
    ]);
  });

  test("states a build that was recorded after an earlier read of the session, behind the one before it", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const scripted = await openScriptedHarness(stores.of(analysis.sessionId));
    await scripted.harness.commit(async (tx) => {
      (await tx.doc(Provenance)).builds.push({
        since: 1_797_000_000_000,
        imageCommit: "4f2a9c1",
        piVersion: "1.8.0",
        skills: [],
      });
    }, context);
    await plane.readStoredConversation(analysis, undefined, undefined);
    await scripted.harness.commit(async (tx) => {
      (await tx.doc(Provenance)).builds.push({
        since: 1_797_000_600_000,
        imageCommit: "9d0e7b3",
        piVersion: "1.8.0",
        skills: [],
      });
    }, context);
    await scripted.close();

    const stored = await plane.readStoredConversation(
      analysis,
      undefined,
      undefined,
    );

    expect(stored.session?.builds.map((build) => build.imageCommit)).toEqual([
      "4f2a9c1",
      "9d0e7b3",
    ]);
  });

  test("states no build of a session that has no provenance document", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const scripted = await openScriptedHarness(stores.of(analysis.sessionId));
    await scripted.close();

    const stored = await plane.readStoredConversation(
      analysis,
      undefined,
      undefined,
    );

    expect(stored.session?.builds).toEqual([]);
  });

  test("returns the conversation's submission record as the agent loop stored it", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    const scripted = await openScriptedHarness(stores.of(analysis.sessionId));
    scripted.model.setResponses([fauxAssistantMessage("Done.")]);
    const submission = await scripted.root.submit(
      { type: "input", content: "Go.", requestId: "web:kickoff" },
      context,
    );
    await submission.wait(context);
    await scripted.close();

    const stored = await plane.readStoredConversation(
      analysis,
      undefined,
      undefined,
    );

    expect(
      stored.submissions.map((record) => JSON.parse(record)),
    ).toMatchObject([
      { type: "input", status: "done", requestId: "web:kickoff" },
    ]);
  });

  test("returns every submission, oldest first, where a reply of the session store has room for one record", async () => {
    const { plane, stores } = creatingDataPlane(
      undefined,
      new FakeSessionStores(1),
    );
    const { analysis } = await plane.createAnalysis(createInput());
    const scripted = await openScriptedHarness(stores.of(analysis.sessionId));
    scripted.model.setResponses([
      fauxAssistantMessage("First."),
      fauxAssistantMessage("Second."),
      fauxAssistantMessage("Third."),
    ]);
    for (const requestId of ["turn-a", "turn-b", "turn-c"]) {
      const submission = await scripted.root.submit(
        { type: "input", content: "Go on.", requestId },
        context,
      );
      await submission.wait(context);
    }
    await scripted.close();

    const stored = await plane.readStoredConversation(
      analysis,
      undefined,
      undefined,
    );

    expect(
      stored.submissions.map(
        (record) => (JSON.parse(record) as { requestId: string }).requestId,
      ),
    ).toEqual(["turn-a", "turn-b", "turn-c"]);
  });

  test("returns a submission as it is stored at the read, where an earlier read from a cursor saw it in a run", async () => {
    const shell = gatedShell("working\n", "done");
    const scene = await conversation({ extensions: [shell.extension] });
    scene.scripted.model.setResponses([
      fauxAssistantMessage(
        [fauxToolCall("shell", { command: "wait" }, { id: "call-A" })],
        { stopReason: "toolUse" },
      ),
      fauxAssistantMessage("Done."),
    ]);
    const submission = await scene.take(KICKOFF, KICKOFF_TEXT);
    await shell.running;
    const during = await scene.plane.readStoredConversation(
      scene.analysis,
      undefined,
      undefined,
    );
    expect(
      during.submissions.map(
        (record) => (JSON.parse(record) as { status: string }).status,
      ),
    ).toEqual(["placed"]);
    shell.release();
    await submission.wait(context);
    await scene.scripted.close();

    const after = await scene.plane.readStoredConversation(
      scene.analysis,
      undefined,
      during.cursor,
    );

    expect(
      after.submissions.map(
        (record) => (JSON.parse(record) as { status: string }).status,
      ),
    ).toEqual(["done"]);
  });
});

describe("a poll after a read of the stored conversation", () => {
  test("asks the session store for no submissions", async () => {
    const { plane, stores } = creatingDataPlane();
    const { analysis } = await plane.createAnalysis(createInput());
    await plane.readStoredConversation(analysis, undefined, undefined);
    const before = stores.made.length;

    await plane.pollEvents(analysis, undefined);

    expect(
      new Set(stores.made.slice(before).map((call) => call.submissions)),
    ).toEqual(new Set([false]));
  });
});
