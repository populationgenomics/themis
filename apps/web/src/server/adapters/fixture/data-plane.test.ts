import { describe, expect, test } from "bun:test";
import path from "node:path";
import { create, toJson } from "@bufbuild/protobuf";
import { hasSessionStorage } from "@/lib/harness";
import {
  type Analysis,
  AnalysisInputsSchema,
  Effort,
  type PollResponse,
  PollResponseSchema,
  StoredSessionState_LeaseState,
  type SubAgent,
  SubAgentStatus,
  WorkerNotice_Kind,
} from "@/models/workbench";
import { gitText, runGit, scratchDir } from "@/workspace-copy/git.test-support";
import { NoSessionStorageError, ResourceNotFoundError } from "../../errors";
import type { RunSettings, SessionAttributes } from "../../ports";
import { COLLABORATIVE_BRANCH } from "../../workspace";
import { FIXTURE_PROJECT, SECOND_FIXTURE_PROJECT } from "./access";
import { FixtureDataPlane } from "./data-plane";
import { documentMarkdown, FINAL_DOC_VERSION } from "./timeline";
import { FixtureWorkspace } from "./workspace";
import { WORKING_DOCUMENT_PATH } from "./workspace-seed";

// The offline run as the workbench reads it: polled from a cursor, steered and stopped through the
// port a deployment's data plane implements, with the seeded runs that hold a state for a person
// to look at.

/** More polls than any run of the script needs to reach its end, a curator's turn included. */
const PLAYS_TO_THE_END = 30;

/** A turn's id, where a test does not turn on it. */
const TURN = "4e1c7f6a-2b3d-4c5e-8f90-a1b2c3d4e5f6";
/** The id of a second turn of the same test. */
const LATER_TURN = "9a0b1c2d-3e4f-4a5b-8c6d-7e8f9a0b1c2d";

/** A request that never goes away: these reads are not about cancellation. */
const NEVER = new AbortController().signal;

/** A create that states neither a model nor an effort level. */
const NOTHING_STATED: RunSettings = {
  modelId: undefined,
  effort: Effort.UNSPECIFIED,
};

/** The collaborative branch's tip in `run`'s repository, or undefined before its first commit. */
async function tipOf(
  workspace: FixtureWorkspace,
  run: Analysis,
): Promise<string | undefined> {
  const snapshot = await workspace.readRefDoc(run, NEVER);
  const target = snapshot.document?.refs[COLLABORATIVE_BRANCH]?.target;
  return target?.case === "oid" ? target.value : undefined;
}

/** The working document at `commit` in `run`'s repository, read by `git` from the packs its ref
 *  document lists, as the browser's copy would read it. */
async function documentAt(
  workspace: FixtureWorkspace,
  run: Analysis,
  commit: string,
): Promise<string> {
  const scratch = scratchDir("fixture-document");
  try {
    const gitDir = path.join(scratch.dir, "repo.git");
    runGit(gitDir, ["init", "--bare", "--quiet", gitDir]);
    const { document } = await workspace.readRefDoc(run, NEVER);
    if (document === undefined) throw new Error(`${run.id} has no repository`);
    for (const packId of document.packs) {
      const pack = await workspace.readPack(run, packId, NEVER);
      runGit(
        gitDir,
        ["index-pack", "--stdin"],
        new Uint8Array(await new Response(pack).arrayBuffer()),
      );
    }
    return gitText(gitDir, ["show", `${commit}:${WORKING_DOCUMENT_PATH}`]);
  } finally {
    scratch.remove();
  }
}

/** Whether `run`'s branch holds the script's final document at its tip. */
async function atFinalDocument(
  workspace: FixtureWorkspace,
  run: Analysis,
): Promise<boolean> {
  const tip = await tipOf(workspace, run);
  if (tip === undefined) return false;
  return (
    (await documentAt(workspace, run, tip)) ===
    documentMarkdown(run, FINAL_DOC_VERSION).trimEnd()
  );
}

/** Every analysis the fixture seeds. */
function everyRun(data: FixtureDataPlane): Promise<Analysis[]> {
  return data.listAnalysesIn([FIXTURE_PROJECT, SECOND_FIXTURE_PROJECT]);
}

describe("an Analysis the fixture holds", () => {
  test("states the account that its create request was made as", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const { analysis } = await data.createAnalysis({
      projectId: FIXTURE_PROJECT,
      inputs: create(AnalysisInputsSchema, {
        scenario: { case: "freeForm", value: { prompt: "Summarise PS3." } },
      }),
      userEmail: "jane.roe@example.org",
      session: {
        dataScope: { familyIds: [] },
        clinvarMask: { smallVariants: [], structuralVariants: [] },
      },
      run: NOTHING_STATED,
    });

    expect((await data.getAnalysis(analysis.id)).createdBy).toBe(
      "jane.roe@example.org",
    );
  });

  test("states a creator where the fixture seeded it, since the Project page lists none without", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());

    const creators = (await everyRun(data)).map(({ createdBy }) => createdBy);
    expect(creators.length).toBeGreaterThan(0);
    expect(creators.filter((creator) => creator === "")).toEqual([]);
  });
});

/** A new Analysis of the fixture, with its kickoff stored and no worker started. */
async function created(data: FixtureDataPlane): Promise<Analysis> {
  const { analysis } = await data.createAnalysis({
    projectId: FIXTURE_PROJECT,
    inputs: create(AnalysisInputsSchema, {
      scenario: { case: "freeForm", value: { prompt: "Summarise PS3." } },
    }),
    userEmail: "user@localhost",
    session: {
      dataScope: { familyIds: [] },
      clinvarMask: { smallVariants: [], structuralVariants: [] },
    },
    run: NOTHING_STATED,
  });
  return analysis;
}

/** The seeded Analysis of the variant `hgvsC`. */
async function seeded(
  data: FixtureDataPlane,
  hgvsC: string,
): Promise<Analysis> {
  const run = (await everyRun(data)).find(
    (analysis) =>
      analysis.inputs?.scenario.case === "variantClassification" &&
      analysis.inputs.scenario.value.hgvsC === hgvsC,
  );
  if (run === undefined) throw new Error(`no seeded Analysis of ${hgvsC}`);
  return run;
}

/** The seeded Analysis whose free-form prompt starts with `opening`. */
async function seededPrompt(
  data: FixtureDataPlane,
  opening: string,
): Promise<Analysis> {
  const run = (await everyRun(data)).find(
    (analysis) =>
      analysis.inputs?.scenario.case === "freeForm" &&
      analysis.inputs.scenario.value.prompt.startsWith(opening),
  );
  if (run === undefined) throw new Error(`no seeded Analysis: ${opening}`);
  return run;
}

/** The opening of the prompt of the seeded run that is held with every state of the conversation
 *  region on show. */
const SHOWCASE = "Classify NM_000138.5:c.4082G>A";
/** The seeded run that ended in refusals. */
const REFUSED = "c.1832G>A";
/** The seeded run that is held with an edit in flight. */
const EDIT_IN_FLIGHT = "c.350C>T";

/** What a tab holds after it has polled `run` `ticks` times, each time from the cursor of the
 *  reply before. */
async function polledFor(
  data: FixtureDataPlane,
  run: Analysis,
  ticks: number,
): Promise<{ texts: string[]; last: PollResponse }> {
  const texts: string[] = [];
  if (ticks < 1) throw new Error("a tab polls at least once");
  let cursor: bigint | undefined;
  let last: PollResponse | undefined;
  for (let tick = 0; tick < ticks; tick += 1) {
    last = await data.pollEvents(run, cursor);
    cursor = last.cursor ?? cursor;
    for (const event of last.events) {
      if (event.kind.case === "user" || event.kind.case === "assistant") {
        texts.push(event.kind.value.text);
      }
    }
  }
  if (last === undefined) throw new Error("no poll was made");
  return { texts, last };
}

describe("a poll of a fixture run", () => {
  test("shows a new Analysis's kickoff as a queued turn before any line", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);

    const reply = await data.pollEvents(run, undefined);

    expect(reply.events).toEqual([]);
    expect(reply.queuedTurns.map((turn) => turn.text)).toEqual([
      "Summarise PS3.",
    ]);
    expect(reply.agentTurnGoing).toBe(true);
  });

  test("returns every line once to a tab that polls from its cursor", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);

    const { texts } = await polledFor(data, run, PLAYS_TO_THE_END);

    const whole = await data.pollEvents(run, undefined);
    expect(texts).toEqual(
      whole.events.flatMap((event) =>
        event.kind.case === "user" || event.kind.case === "assistant"
          ? [event.kind.value.text]
          : [],
      ),
    );
    expect(texts[0]).toBe("Summarise PS3.");
  });

  test("ends with the agent's turn over, nothing queued and every call returned", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);

    const { last } = await polledFor(data, run, PLAYS_TO_THE_END);

    expect(last.agentTurnGoing).toBe(false);
    expect(last.queuedTurns).toEqual([]);
    expect(last.live?.runningTools).toEqual([]);
  });

  test("carries a running command's output while the command runs", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);
    const outputs = new Set<string>();

    for (let tick = 0; tick < PLAYS_TO_THE_END; tick += 1) {
      const reply = await data.pollEvents(run, undefined);
      for (const tool of reply.live?.runningTools ?? []) {
        if (tool.output !== "") outputs.add(tool.output);
      }
    }

    expect([...outputs]).toEqual(["papers: 2\n"]);
  });

  test("carries the answer the agent is streaming before the response is a line", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);
    const streamed = new Set<string>();

    for (let tick = 0; tick < PLAYS_TO_THE_END; tick += 1) {
      const reply = await data.pollEvents(run, undefined);
      if (reply.live?.streamedAnswer !== undefined) {
        streamed.add(reply.live.streamedAnswer);
      }
    }

    expect([...streamed]).toContain("Starting the run. Reading the workspace");
  });
});

describe("the fixture's sub-agents", () => {
  test("every card a run shows resolves to a conversation", async () => {
    // A card whose thread id did not resolve would fail the moment a curator expanded it, and
    // nothing short of expanding it would show that.
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const runs = await everyRun(data);
    let seen = 0;
    for (const run of runs) {
      for (let tick = 0; tick < PLAYS_TO_THE_END; tick += 1) {
        const { subAgents } = await data.pollEvents(run, undefined);
        for (const card of subAgents) {
          seen += 1;
          await expect(
            data.getThread(run, card.threadId, undefined),
          ).resolves.toBeDefined();
        }
      }
    }
    expect(seen).toBeGreaterThan(0);
    // Walks every seeded run to its end, so its time grows with the seeds.
  }, 15_000);

  test("every card is on a tool call of the stream", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seededPrompt(data, SHOWCASE);

    const reply = await data.pollEvents(run, undefined);

    const calls = reply.events.flatMap((event) =>
      event.kind.case === "tool" ? [event.kind.value.callId] : [],
    );
    expect(calls).toEqual(
      expect.arrayContaining(reply.subAgents.map((card) => card.callId)),
    );
    expect(reply.subAgents.length).toBeGreaterThan(0);
  });

  test("a conversation that the run never started is not-found", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seededPrompt(data, SHOWCASE);

    await expect(
      data.getThread(run, "999999", undefined),
    ).rejects.toBeInstanceOf(ResourceNotFoundError);
  });

  test("reading a sub-agent's conversation plays nothing of the run", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);
    let card: SubAgent | undefined;
    for (let tick = 0; card === undefined; tick += 1) {
      if (tick > PLAYS_TO_THE_END)
        throw new Error("the run starts no sub-agent");
      [card] = (await data.pollEvents(run, undefined)).subAgents;
    }
    const lines = async (threadId: string) =>
      (await data.getThread(run, threadId, undefined)).events.map((e) => e.id);
    const before = await lines(card.threadId);

    for (let read = 0; read < 3; read += 1) {
      await data.getThread(run, card.threadId, undefined);
    }

    expect(await lines(card.threadId)).toEqual(before);
  });

  test("a sub-agent's conversation opens on the brief its card states", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seededPrompt(data, SHOWCASE);
    const [card] = (await data.pollEvents(run, undefined)).subAgents;

    const thread = await data.getThread(run, card.threadId, undefined);

    expect(thread.events[0]?.kind).toEqual({
      case: "user",
      value: expect.objectContaining({ text: card.prompt }),
    });
  });
});

describe("the fixture's held run with every state on show", () => {
  test("has a sub-agent in each status the projection gives", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seededPrompt(data, SHOWCASE);

    const reply = await data.pollEvents(run, undefined);

    expect(reply.subAgents.map((card) => card.status).sort()).toEqual([
      SubAgentStatus.RUNNING,
      SubAgentStatus.IDLE,
      SubAgentStatus.DONE,
      SubAgentStatus.FAILED,
    ]);
  });

  test("has an answer being streamed, a turn that waits and one that was not delivered", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seededPrompt(data, SHOWCASE);

    const reply = await data.pollEvents(run, undefined);

    expect(reply.live?.streamedAnswer).toContain("21% of wild type");
    expect(reply.queuedTurns.map((turn) => turn.text)).toEqual([
      "Also check the splice predictions.",
    ]);
    expect(reply.undeliveredTurns.map((turn) => turn.text)).toEqual([
      "Use the attached pedigree for the segregation evidence.",
    ]);
  });

  test("stays as it is across polls", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seededPrompt(data, SHOWCASE);
    const asJson = (response: PollResponse) =>
      JSON.stringify(toJson(PollResponseSchema, response));
    const first = await data.pollEvents(run, undefined);

    await data.pollEvents(run, undefined);
    const third = await data.pollEvents(run, undefined);

    expect(asJson(third)).toBe(asJson(first));
  });
});

describe("a fixture Analysis whose worker did not start", () => {
  test("says so while another start is tried, with its kickoff still queued", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seededPrompt(data, "List the ClinVar submissions");

    const reply = await data.pollEvents(run, undefined);

    expect(reply.workerNotice?.kind).toBe(WorkerNotice_Kind.START_FAILED);
    expect(reply.agentTurnGoing).toBe(true);
    expect(reply.queuedTurns).toHaveLength(1);
  });

  test("says that starting was given up, with the agent's turn over", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seededPrompt(data, "Summarise the segregation evidence");

    const reply = await data.pollEvents(run, undefined);

    expect(reply.workerNotice?.kind).toBe(WorkerNotice_Kind.START_GIVEN_UP);
    expect(reply.agentTurnGoing).toBe(false);
  });

  test("shows a kickoff that the agent could not take as not delivered", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seededPrompt(data, "Compare the gnomAD v4 frequencies");

    const reply = await data.pollEvents(run, undefined);

    expect(reply.undeliveredTurns).toHaveLength(1);
    expect(reply.queuedTurns).toEqual([]);
    expect(reply.agentTurnGoing).toBe(false);
  });
});

describe("a curator's turn sent to a fixture run", () => {
  test("is a queued turn at the next poll", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);
    await polledFor(data, run, 4);

    await data.steerAnalysis(run, "Say more about the frequency.", TURN);

    const reply = await data.pollEvents(run, undefined);
    expect(reply.queuedTurns.map((turn) => turn.text)).toEqual([
      "Say more about the frequency.",
    ]);
  });

  test("becomes a line, is no longer queued, and is taken up by the agent", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);
    await polledFor(data, run, 4);

    await data.steerAnalysis(run, "Say more about the frequency.", TURN);

    const { texts, last } = await polledFor(data, run, PLAYS_TO_THE_END);
    const at = texts.indexOf("Say more about the frequency.");
    expect(at).toBeGreaterThan(0);
    expect(texts.slice(at + 1).join("\n")).toContain(
      "Taking that up: **Say more about the frequency.**",
    );
    expect(last.queuedTurns).toEqual([]);
  });

  test("is accepted while a tool call of the run is in flight", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seeded(data, EDIT_IN_FLIGHT);

    await data.steerAnalysis(run, "Keep the Sources heading.", TURN);

    const reply = await data.pollEvents(run, undefined);
    expect(reply.queuedTurns.map((turn) => turn.text)).toEqual([
      "Keep the Sources heading.",
    ]);
  });

  test("sent twice under one id is one turn", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);
    await polledFor(data, run, 4);

    await data.steerAnalysis(run, "Say more about the frequency.", TURN);
    await data.steerAnalysis(run, "Say more about the frequency.", TURN);

    const reply = await data.pollEvents(run, undefined);
    expect(reply.queuedTurns).toHaveLength(1);
  });

  test("sent again under its id after the run has taken it is not taken a second time", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);
    await polledFor(data, run, 4);
    await data.steerAnalysis(run, "Say more about the frequency.", TURN);
    await polledFor(data, run, PLAYS_TO_THE_END);

    await data.steerAnalysis(run, "Say more about the frequency.", TURN);

    const { texts } = await polledFor(data, run, PLAYS_TO_THE_END);
    expect(
      texts.filter((text) => text === "Say more about the frequency."),
    ).toHaveLength(1);
  });

  test("releases a held run, which then runs to its final document", async () => {
    // The hold is a display seed, not a frozen analysis: a run spoken to goes on.
    const workspace = new FixtureWorkspace();
    const data = new FixtureDataPlane(workspace);
    const run = await seeded(data, EDIT_IN_FLIGHT);

    await data.steerAnalysis(run, "Keep the Sources heading.", TURN);
    await polledFor(data, run, PLAYS_TO_THE_END);

    expect(await atFinalDocument(workspace, run)).toBe(true);
  });

  test("starts a new run of an Analysis whose run has ended", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);
    await polledFor(data, run, PLAYS_TO_THE_END);

    await data.steerAnalysis(run, "One more question.", TURN);

    const { texts, last } = await polledFor(data, run, PLAYS_TO_THE_END);
    expect(texts.join("\n")).toContain(
      "Taking that up: **One more question.**",
    );
    expect(last.agentTurnGoing).toBe(false);
  });
});

describe("an interrupt of a fixture run", () => {
  test("is stored, ends a tool call in flight with an error result and stops the run", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seeded(data, EDIT_IN_FLIGHT);
    const before = await data.pollEvents(run, undefined);
    const [inFlight] = before.live?.runningTools ?? [];

    const stored = await data.interruptAnalysis(run);
    await polledFor(data, run, 4);

    expect(stored).toBe(true);

    const after = await data.pollEvents(run, undefined);
    const result = after.toolResults.find(
      (each) => each.callId === inFlight?.callId,
    );
    expect(result?.result?.isError).toBe(true);
    expect(after.agentTurnGoing).toBe(false);
  });

  test("keeps the rest of the script from playing", async () => {
    // A run that is not held, which plays to its final document unless it is stopped.
    const workspace = new FixtureWorkspace();
    const data = new FixtureDataPlane(workspace);
    const run = await created(data);
    await polledFor(data, run, 5);

    await data.interruptAnalysis(run);
    await polledFor(data, run, PLAYS_TO_THE_END);

    expect(await atFinalDocument(workspace, run)).toBe(false);
  });

  test("leaves a turn queued that waited behind the run", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seeded(data, EDIT_IN_FLIGHT);
    await data.steerAnalysis(run, "Keep the Sources heading.", TURN);
    // One poll: the run's worker takes the turn while the edit is in flight.
    await polledFor(data, run, 1);

    await data.interruptAnalysis(run);

    const { last } = await polledFor(data, run, 4);
    expect(last.agentTurnGoing).toBe(false);
    expect(last.queuedTurns.map((turn) => turn.text)).toEqual([
      "Keep the Sources heading.",
    ]);
  });

  test("has the next turn's run take up the turn that it left queued", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seeded(data, EDIT_IN_FLIGHT);
    await data.steerAnalysis(run, "Keep the Sources heading.", TURN);
    await polledFor(data, run, 1);
    await data.interruptAnalysis(run);
    await polledFor(data, run, 4);

    await data.steerAnalysis(run, "Go on with the frequency.", LATER_TURN);

    const { texts, last } = await polledFor(data, run, PLAYS_TO_THE_END);
    const turns = ["Keep the Sources heading.", "Go on with the frequency."];
    expect(texts.filter((text) => turns.includes(text))).toEqual(turns);
    expect(last.queuedTurns).toEqual([]);
  });

  test("is not stored for a run that has ended, and changes nothing of it", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);
    await polledFor(data, run, PLAYS_TO_THE_END);
    const asJson = (response: PollResponse) =>
      JSON.stringify(toJson(PollResponseSchema, response));
    const before = await data.pollEvents(run, undefined);

    const stored = await data.interruptAnalysis(run);
    await polledFor(data, run, 4);

    expect(stored).toBe(false);
    expect(asJson(await data.pollEvents(run, undefined))).toBe(asJson(before));
  });
});

describe("a fixture Analysis without session storage", () => {
  test("polls to an empty conversation", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seeded(data, "c.1799T>A");

    const reply = await data.pollEvents(run, undefined);

    expect(reply.events).toEqual([]);
    expect(reply.agentTurnGoing).toBe(false);
  });

  test("takes no turn", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seeded(data, "c.1799T>A");

    await expect(
      data.steerAnalysis(run, "Say more.", TURN),
    ).rejects.toBeInstanceOf(NoSessionStorageError);
  });
});

describe("a read of a fixture run's stored conversation", () => {
  test("returns the coordinator's entries in the agent loop's own form", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);
    await polledFor(data, run, PLAYS_TO_THE_END);

    const stored = await data.readStoredConversation(run, undefined, undefined);

    const kinds = new Set(
      stored.entries.map(
        (entry) => (JSON.parse(entry) as { kind: string }).kind,
      ),
    );
    expect([...kinds].sort()).toEqual([
      "pi.assistant",
      "pi.tool-result",
      "pi.user",
      "themis.subagent-report",
    ]);
    expect(stored.threadIds).toHaveLength(2);
  });

  test("states no lease before a worker has started", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);

    const stored = await data.readStoredConversation(run, undefined, undefined);

    expect(stored.session?.leaseState).toBe(
      StoredSessionState_LeaseState.NOT_GRANTED,
    );
  });

  test("states a live lease while the run's worker holds it", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);
    await polledFor(data, run, 2);

    const stored = await data.readStoredConversation(run, undefined, undefined);

    expect(stored.session?.leaseState).toBe(StoredSessionState_LeaseState.LIVE);
  });

  test("states a released lease once the run has ended", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);
    await polledFor(data, run, PLAYS_TO_THE_END);

    const stored = await data.readStoredConversation(run, undefined, undefined);

    expect(stored.session?.leaseState).toBe(
      StoredSessionState_LeaseState.RELEASED,
    );
  });

  test("states that starting a worker was given up", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seededPrompt(data, "Summarise the segregation evidence");

    const stored = await data.readStoredConversation(run, undefined, undefined);

    expect(stored.session?.startLimitReached).toBe(true);
  });
});

describe("the agent's turn in a read of a fixture run's stored conversation", () => {
  test("is going while the kickoff waits for a worker", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);

    const stored = await data.readStoredConversation(run, undefined, undefined);

    expect(stored.agentTurn?.state.case).toBe("going");
  });

  test("has ended as answered once the run has played to its end", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);
    await polledFor(data, run, PLAYS_TO_THE_END);

    const stored = await data.readStoredConversation(run, undefined, undefined);

    expect(stored.agentTurn?.state).toMatchObject({
      case: "answered",
    });
  });

  test("has ended as stopped once an interrupt has stopped the run", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seeded(data, EDIT_IN_FLIGHT);
    await data.interruptAnalysis(run);
    await polledFor(data, run, 4);

    const stored = await data.readStoredConversation(run, undefined, undefined);

    expect(stored.agentTurn?.state).toMatchObject({
      case: "stopped",
    });
  });

  test("has ended as failed, for the agent loop's reason, where the coordinator's last response was refused", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seeded(data, REFUSED);

    const stored = await data.readStoredConversation(run, undefined, undefined);

    expect(stored.agentTurn?.state).toMatchObject({
      case: "failed",
      value: { cause: { case: "runFailed", value: { reason: "model_error" } } },
    });
  });

  test("has ended as not started where starting was given up while the kickoff waits", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seededPrompt(data, "Summarise the segregation evidence");

    const stored = await data.readStoredConversation(run, undefined, undefined);

    expect(stored.agentTurn?.state).toMatchObject({
      case: "notStarted",
      value: { cause: { case: "startGivenUp" } },
    });
  });

  test("has ended as not started, with the stored reason, where the agent could not take the kickoff", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await seededPrompt(data, "Compare the gnomAD v4 frequencies");

    const stored = await data.readStoredConversation(run, undefined, undefined);

    expect(stored.agentTurn?.state).toMatchObject({
      case: "notStarted",
      value: {
        cause: {
          case: "kickoffFailed",
          value: {
            reason:
              "This deployment's agent does not know the model that the Analysis was created with.",
          },
        },
      },
    });
  });

  test("is not stated in the reply for a sub-agent's conversation", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const run = await created(data);
    await polledFor(data, run, PLAYS_TO_THE_END);
    const coordinator = await data.readStoredConversation(
      run,
      undefined,
      undefined,
    );
    const [threadId] = coordinator.threadIds;

    const stored = await data.readStoredConversation(run, threadId, undefined);

    expect(stored.entries.length).toBeGreaterThan(0);
    expect(stored.agentTurn).toBeUndefined();
  });
});

describe("the fixture agent's workspace pushes", () => {
  test("each document version the reveal releases is pushed as the branch's next tip, with its own body", async () => {
    const workspace = new FixtureWorkspace();
    const data = new FixtureDataPlane(workspace);
    const { analysis: run } = await data.createAnalysis({
      projectId: FIXTURE_PROJECT,
      inputs: create(AnalysisInputsSchema, {
        scenario: { case: "freeForm", value: { prompt: "Summarise PS3." } },
      }),
      userEmail: "user@localhost",
      session: {
        dataScope: { familyIds: [] },
        clinvarMask: { smallVariants: [], structuralVariants: [] },
      },
      run: NOTHING_STATED,
    });
    const tips: string[] = [];
    for (let tick = 0; tick < PLAYS_TO_THE_END; tick += 1) {
      await data.pollEvents(run, undefined);
      const tip = await tipOf(workspace, run);
      if (tip !== undefined && tips.at(-1) !== tip) tips.push(tip);
    }
    const bodies = await Promise.all(
      tips.map((tip) => documentAt(workspace, run, tip)),
    );
    expect(bodies).toEqual(
      Array.from({ length: FINAL_DOC_VERSION }, (_, i) =>
        documentMarkdown(run, i + 1).trimEnd(),
      ),
    );
  });
});

describe("the attributes stored with a fixture session", () => {
  const sessions: SessionAttributes[] = [
    {
      dataScope: { familyIds: [] },
      clinvarMask: { smallVariants: [], structuralVariants: [] },
    },
    {
      dataScope: { familyIds: ["f-2", "f-1"] },
      clinvarMask: {
        smallVariants: [{ chromosome: "chr2", start: 5200, end: 5200 }],
        structuralVariants: [{ chromosome: "chr2", start: 90000, end: 94999 }],
      },
    },
  ];

  test("are the ones its create was given, and a later create leaves them as they are", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const created = [];
    for (const session of sessions) {
      created.push(
        await data.createAnalysis({
          projectId: FIXTURE_PROJECT,
          inputs: create(AnalysisInputsSchema, {
            scenario: { case: "freeForm", value: { prompt: "Summarise PS3." } },
          }),
          userEmail: "user@localhost",
          session,
          run: NOTHING_STATED,
        }),
      );
    }
    expect(created.map((one) => one.session)).toEqual(sessions);
    // Read once every create is done.
    expect(created.map((one) => data.sessionOf(one.analysis.id))).toEqual(
      sessions,
    );
  });

  test("are the empty mask for every seeded Analysis, and the scope a create of it would default to", async () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    const runs = await everyRun(data);
    const families = [];
    for (const run of runs) {
      const scenario = run.inputs?.scenario;
      const session = data.sessionOf(run.id);
      expect(session.clinvarMask).toEqual({
        smallVariants: [],
        structuralVariants: [],
      });
      if (scenario?.case === "caseAnalysis") {
        families.push(scenario.value.familyId);
        expect(session.dataScope).toEqual({
          familyIds: [scenario.value.familyId],
        });
      } else {
        expect(session.dataScope).toEqual({ familyIds: [] });
      }
    }
    // Both defaults are seeded, so neither branch above passes for want of a run.
    expect(families.length).toBeGreaterThan(0);
    expect(runs.length).toBeGreaterThan(families.length);
  });

  test("are not-found for an Analysis the fixture does not hold", () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());
    expect(() => data.sessionOf("an_unknown")).toThrow(ResourceNotFoundError);
  });
});

describe("a seeded document", () => {
  test("states the offline user as its creator, so that the Project page it lands on lists it", () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());

    const run = data.seedDocument(
      FIXTURE_PROJECT,
      "Widget examples",
      { [WORKING_DOCUMENT_PATH]: "# Widget examples\n" },
      null,
    );

    expect(run.createdBy).toBe("user@localhost");
  });

  test("seeded for a family is a case analysis of that family", () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());

    const run = data.seedDocument(
      FIXTURE_PROJECT,
      "Widget examples",
      { [WORKING_DOCUMENT_PATH]: "# Widget examples\n" },
      "f-8",
    );

    expect(run.inputs?.scenario).toEqual({
      case: "caseAnalysis",
      value: expect.objectContaining({ familyId: "f-8" }),
    });
  });

  test("seeded for no family is a free-form Analysis", () => {
    const data = new FixtureDataPlane(new FixtureWorkspace());

    const run = data.seedDocument(
      FIXTURE_PROJECT,
      "Widget examples",
      { [WORKING_DOCUMENT_PATH]: "# Widget examples\n" },
      null,
    );

    expect(run.inputs?.scenario.case).toBe("freeForm");
  });

  test("is an Analysis no session drives, whose tip is the document, and which no poll pushes over", async () => {
    const workspace = new FixtureWorkspace();
    const data = new FixtureDataPlane(workspace);
    const markdown =
      "# Widget examples\n\n::embed[assets/examples/c/x.binpb]\n";
    const run = data.seedDocument(
      FIXTURE_PROJECT,
      "Widget examples",
      {
        [WORKING_DOCUMENT_PATH]: markdown,
        "assets/examples/c/x.binpb": new Uint8Array([1, 2, 3]),
      },
      null,
    );
    expect(hasSessionStorage(run.sessionId)).toBe(false);
    expect(run.projectId).toBe(FIXTURE_PROJECT);
    // No session ran it, so there is no model to record.
    expect(run.modelId).toBeUndefined();
    const tip = await tipOf(workspace, run);
    if (tip === undefined) throw new Error("the seeded repository has no tip");
    for (let tick = 0; tick < PLAYS_TO_THE_END; tick += 1) {
      await data.pollEvents(run, undefined);
    }
    expect(await tipOf(workspace, run)).toBe(tip);
    expect(await documentAt(workspace, run, tip)).toBe(markdown.trimEnd());
  });
});
