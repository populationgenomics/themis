import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { timestampFromDate } from "@bufbuild/protobuf/wkt";
import {
  type Analysis,
  AnalysisInputsSchema,
  AnalysisSchema,
  type DiffLine,
  DiffLineKind,
  Effort,
  PollResponseSchema,
  type ToolCall,
} from "@/models/workbench";
import { pollReply } from "@/server/conversation/projection";
import { ROOT } from "./session";
import {
  documentMarkdown,
  FINAL_DOC_VERSION,
  finish,
  newRun,
} from "./timeline";

// The scripted run's working document, and what the script's tool calls say about it. How a run
// is polled, steered and stopped is tested at the fixture's data plane (./data-plane.test.ts).

const ANALYSIS: Analysis = create(AnalysisSchema, {
  id: "an_1",
  sessionId: "ths_00000000000000000000000000000001",
  projectId: "fixture-cohort",
  modelId: "fixture-model-a",
  effort: Effort.HIGH,
  createdAt: timestampFromDate(new Date("2026-01-01T00:00:00Z")),
  inputs: create(AnalysisInputsSchema, {
    scenario: { case: "freeForm", value: { prompt: "do the thing" } },
  }),
});

/** The tool calls of the coordinator's conversation once the script has played to its end. */
function finishedCalls(): ToolCall[] {
  const run = newRun(ANALYSIS);
  finish(run);
  const snapshot = run.play.session.snapshot(ROOT, undefined);
  if (snapshot === undefined) throw new Error("the run has no conversation");
  const reply = create(
    PollResponseSchema,
    pollReply(snapshot, undefined, run.play.session.agentTurn()),
  );
  return reply.events.flatMap((event) =>
    event.kind.case === "tool" ? [event.kind.value] : [],
  );
}

/** The two sides of a replacement, read back off the kinded lines the run ships. */
function replacementSides(diff: readonly DiffLine[]): {
  before: string;
  after: string;
} {
  const side = (kind: DiffLineKind) =>
    diff
      .filter(
        (line) => line.kind === kind || line.kind === DiffLineKind.CONTEXT,
      )
      .map((line) => line.text)
      .join("\n");
  return {
    before: side(DiffLineKind.REMOVED),
    after: side(DiffLineKind.ADDED),
  };
}

describe("the scripted run's working document", () => {
  test("is at its final version once a run has played to its end", () => {
    expect(finish(newRun(ANALYSIS))).toBe(FINAL_DOC_VERSION);
    expect(FINAL_DOC_VERSION).toBeGreaterThan(1);
  });

  test("has non-empty, pairwise-distinct markdown for every version", () => {
    const bodies = Array.from({ length: FINAL_DOC_VERSION }, (_, i) =>
      documentMarkdown(ANALYSIS, i + 1),
    );
    for (const body of bodies) {
      expect(body.length).toBeGreaterThan(0);
    }
    expect(new Set(bodies).size).toBe(bodies.length);
  });

  test.each([0, -1, 1.5, FINAL_DOC_VERSION + 1])(
    "has no version %p",
    (version) => {
      expect(() => documentMarkdown(ANALYSIS, version)).toThrow(
        "no such document version",
      );
    },
  );

  test("is the document that the run's own edit produced", () => {
    // The conversation shows the replacement and the pane serves the result; read one
    // off the other, so a fixture that drifted would show an edit the document lacks.
    const calls = finishedCalls();
    const edit = calls.find((call) => call.diff.length > 0);
    if (edit === undefined) throw new Error("the run makes no edit");
    const { before, after } = replacementSides(edit.diff);
    expect(before).not.toBe(after);

    const drafted = calls.find((call) => call.command.includes(before));
    if (drafted === undefined) {
      throw new Error("no write drafted the text the edit replaces");
    }
    const served = documentMarkdown(ANALYSIS, FINAL_DOC_VERSION);
    // The drafted text is itself the first version the pane can pin...
    expect(drafted.command).toBe(documentMarkdown(ANALYSIS, 1));
    // ...and the edit applied to it is the final one.
    expect(drafted.command.split(before).join(after)).toBe(served);
  });
});
