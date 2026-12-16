import { expect, test } from "bun:test";
import { FixtureSession, ROOT } from "./session";

// The states of the agent's turn that the fixture's session can hold and the scripted run of
// ./timeline.ts does not pass through: its coordinator keeps a run for as long as a sub-agent has
// one.

const START = { id: "call-start", name: "subagent", input: {} };

/** A session whose coordinator has started the sub-agent `reader`, which is at work. */
function delegated() {
  const session = new FixtureSession("fixture-model-a", 0);
  session.appendInbound("web:kickoff", { kind: "kickoff", text: "Go." });
  session.workerStarts();
  session.deliver("web:kickoff");
  session.calls(ROOT, undefined, [START]);
  const reader = session.startsSubagent(START.id, "reader", "Read the paper.");
  return { session, reader };
}

test("the agent's turn is going while the coordinator has answered and a sub-agent has a run", () => {
  const { session } = delegated();
  session.answers(ROOT, "The reader is at work.");

  expect(session.agentTurn()).toEqual({ state: "going" });
});

const INTERRUPT = "web:interrupt:1";

test("the agent's turn has ended as stopped once an interrupt has found the sub-agent in a run after the coordinator answered", () => {
  const { session } = delegated();
  session.answers(ROOT, "The reader is at work.");
  session.appendInbound(INTERRUPT, { kind: "interrupt" });

  session.interrupts(INTERRUPT);

  expect(session.agentTurn()).toEqual({ state: "ended", kind: "stopped" });
});

test("the agent's turn has ended as answered where the coordinator stopped the sub-agent and then answered", () => {
  const { session, reader } = delegated();
  session.aborts(reader);
  session.answers(ROOT, "I stopped the reader.");

  expect(session.agentTurn()).toEqual({ state: "ended", kind: "answered" });
});

test("the agent's turn stays answered where an interrupt finds nothing left to stop", () => {
  const { session, reader } = delegated();
  session.aborts(reader);
  session.answers(ROOT, "I stopped the reader.");
  session.appendInbound(INTERRUPT, { kind: "interrupt" });

  session.interrupts(INTERRUPT);

  expect(session.agentTurn()).toEqual({ state: "ended", kind: "answered" });
});

test("the agent's turn has ended as answered once the run of a steer that followed the interrupt has answered", () => {
  const { session } = delegated();
  session.answers(ROOT, "The reader is at work.");
  session.appendInbound(INTERRUPT, { kind: "interrupt" });
  session.interrupts(INTERRUPT);
  session.appendInbound("web:steer:1", { kind: "steer", text: "Go on." });
  session.deliver("web:steer:1");

  session.answers(ROOT, "Going on without the reader.");

  expect(session.agentTurn()).toEqual({ state: "ended", kind: "answered" });
});
