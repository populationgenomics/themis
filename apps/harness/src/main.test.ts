import { expect, test } from "bun:test";
import {
  SessionStoreUnreachable,
  WriterReplaced,
} from "@themis/session-storage";
import { MalformedEnvironment } from "./environment";
import { EXIT, failure, main, SELF_CHECK } from "./main";
import { UnknownModel } from "./models";
import { ExecutionEnding, LeaseLost, SessionEndedByFailure } from "./run-loop";
import { BUILD } from "./testing/rig";

test.each([
  [
    "a write that the session store refused",
    new SessionEndedByFailure(new WriterReplaced(new Error("refused"))),
    EXIT.leaseLost,
    "the writer lease is lost",
  ],
  [
    "an Idle that the worker answered without the lease",
    new LeaseLost(new Error("no lease")),
    EXIT.leaseLost,
    "the writer lease is lost",
  ],
  [
    "an Idle that the worker answered while its execution was ending",
    new ExecutionEnding(new Error("ending")),
    EXIT.executionEnding,
    "the worker is ending the execution",
  ],
  [
    "a session store that gave no answer",
    new SessionEndedByFailure(
      new SessionStoreUnreachable("Commit", 6, new Error("unavailable")),
    ),
    EXIT.storageFailed,
    "the session storage failed",
  ],
  [
    "an environment that lacks a variable",
    new MalformedEnvironment("POSTERN_HATCH is not set"),
    EXIT.misconfigured,
    "harness: cannot start: POSTERN_HATCH is not set",
  ],
  [
    "a model that the catalogue lacks",
    new UnknownModel(2),
    EXIT.misconfigured,
    "harness: cannot start: entry 2 of THEMIS_ANTHROPIC_AGENT_MODEL_IDS is not in the catalogue of the pinned pi-ai",
  ],
  ["any other error", new TypeError("unexpected"), EXIT.failed, "failed"],
] as const)(
  "%s ends the process with a status and a line of its own",
  (_what, error, status, said) => {
    const ended = failure(error);

    expect(ended.status).toBe(status);
    expect(ended.line).toContain(said);
  },
);

test("a harness that is told nothing about its hatch ends as misconfigured and says which variable is missing", async () => {
  const logged: string[] = [];

  const status = await main(BUILD, {}, [], (line) => logged.push(line));

  expect(status).toBe(EXIT.misconfigured);
  expect(logged.join("\n")).toContain("POSTERN_HATCH is not set");
});

test("a harness that is offered a model which the catalogue lacks ends on a last line that states the reason after the prefix the worker reads", async () => {
  const logged: string[] = [];
  const told = {
    POSTERN_HATCH: "/nonexistent/hatch.sock",
    THEMIS_MODEL_EXIT_URL: "http://127.0.0.1:7376",
    THEMIS_TRACE_SAMPLE_RATIO: "0",
    THEMIS_ANTHROPIC_AGENT_MODEL_IDS: '["model-of-no-catalogue"]',
  };

  const status = await main(BUILD, told, [], (line) => logged.push(line));

  expect(status).toBe(2);
  expect(logged.at(-1)).toBe(
    "harness: cannot start: entry 1 of THEMIS_ANTHROPIC_AGENT_MODEL_IDS is not in the catalogue of the pinned pi-ai",
  );
});

test("the self-check loads what the executable embeds, and ends with status 0", async () => {
  const logged: string[] = [];

  const status = await main(BUILD, {}, [SELF_CHECK], (line) =>
    logged.push(line),
  );

  expect(status).toBe(0);
  expect(logged).toEqual([
    "harness: self-check passed (image commit-1, pi 1.8.0, 2 skills)",
  ]);
});

test("an argument that the harness does not know ends it as misconfigured", async () => {
  const status = await main(BUILD, {}, ["--verbose"], () => {});

  expect(status).toBe(EXIT.misconfigured);
});
