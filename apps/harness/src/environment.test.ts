import { expect, test } from "bun:test";
import { MalformedEnvironment, readEnvironment } from "./environment";

const TOLD = {
  POSTERN_HATCH: "/run/postern/hatch.sock",
  THEMIS_MODEL_EXIT_URL: "http://127.0.0.1:7376",
  THEMIS_TRACE_SAMPLE_RATIO: "0.25",
  THEMIS_ANTHROPIC_AGENT_MODEL_IDS: '["model-a", "model-b"]',
  TRACEPARENT: "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
};

test("the harness reads its hatch, the model exit, the trace settings and the models from what it is told", () => {
  expect(readEnvironment(TOLD)).toEqual({
    hatchSocket: "/run/postern/hatch.sock",
    modelExitUrl: "http://127.0.0.1:7376",
    traceparent: "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
    traceSampleRatio: "0.25",
    modelIds: ["model-a", "model-b"],
  });
});

test("an execution that records no trace tells the harness no trace context", () => {
  const { TRACEPARENT: _, ...untraced } = TOLD;

  expect(readEnvironment(untraced).traceparent).toBeUndefined();
});

test.each([
  "POSTERN_HATCH",
  "THEMIS_MODEL_EXIT_URL",
  "THEMIS_TRACE_SAMPLE_RATIO",
  "THEMIS_ANTHROPIC_AGENT_MODEL_IDS",
])("an environment without %s is refused by name", (name) => {
  const read = () => readEnvironment({ ...TOLD, [name]: undefined });

  expect(read).toThrow(MalformedEnvironment);
  expect(read).toThrow(name);
});

test.each([
  ["no JSON", "model-a", "is not JSON"],
  ["an empty list", "[]", "non-empty JSON list"],
  ["a blank entry", '["model-a", " "]', "entry 2"],
  ["whitespace around an id", '[" model-a"]', "whitespace around the id"],
  ["a repeated model", '["model-a", "model-a"]', "entries 1 and 2"],
])(
  "a list of models that is %s is refused, and the refusal quotes no model id",
  (_what, raw, problem) => {
    const read = () =>
      readEnvironment({ ...TOLD, THEMIS_ANTHROPIC_AGENT_MODEL_IDS: raw });

    expect(read).toThrow(problem);
    expect(read).not.toThrow("model-a");
  },
);
