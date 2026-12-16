import { beforeAll, expect, test } from "bun:test";
import { anthropicProvider } from "@earendil-works/pi-ai/providers/anthropic";
import { DELEGATED } from "./agent/system-text";
import {
  modelExitModels,
  PLACEHOLDER_KEY,
  PROVIDER,
  UnknownModel,
} from "./models";
import type { Recorded } from "./testing/model-exit";
import {
  cacheMarkers,
  type RequestShape,
  recordedRequests,
  shapeOf,
} from "./testing/model-requests";
import committed from "./testing/model-requests.json";

const CATALOGUE = anthropicProvider()
  .getModels()
  .map((model) => model.id);

let requests: Recorded[];

beforeAll(async () => {
  requests = [];
  for (const modelId of CATALOGUE) {
    requests.push(...(await recordedRequests(modelId)));
  }
});

test("the requests that pi-ai builds for the catalogue's models have the recorded shapes, and no other", () => {
  const built = new Map<string, RequestShape>();
  for (const request of requests) {
    const shape = shapeOf(request);
    built.set(JSON.stringify(shape), shape);
  }
  const sorted = [...built.entries()]
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
    .map(([, shape]) => shape);

  // A difference means that pi-ai builds another request than the model exit was held to:
  // `bun run record-model-requests` records it, and `tests/test_harness_model_requests.py`
  // says whether the model exit forwards it.
  expect(sorted).toEqual(committed as RequestShape[]);
});

test("every request carries the placeholder as its key and no other credential", () => {
  expect(requests.length).toBeGreaterThan(0);
  for (const request of requests) {
    expect(request.headers["x-api-key"]).toBe(PLACEHOLDER_KEY);
    expect(request.headers).not.toHaveProperty("authorization");
  }
});

test("the placeholder is no key that pi-ai takes for a Claude subscription login", () => {
  expect(PLACEHOLDER_KEY).not.toContain("sk-ant-oat");
});

test("every request goes to the model exit's address and to no other", () => {
  expect(new Set(requests.map((request) => request.target))).toEqual(
    new Set(["/v1/messages?beta=true"]),
  );
});

/** Whether a sub-agent's conversation sent `request`: its system text says that it is delegated. */
function isSubagents(request: Recorded): boolean {
  const { system } = request.body as { system: { text: string }[] };
  return system.some((block) => block.text.includes(DELEGATED));
}

test("the cache markers of a request are found wherever the body holds them", () => {
  const body = {
    tools: [{ name: "shell" }, { name: "read", cache_control: { at: 1 } }],
    system: [{ type: "text", text: "…", cache_control: { at: 2 } }],
    messages: [
      { role: "user", content: "…" },
      {
        role: "user",
        content: [{ type: "text", text: "…", cache_control: { at: 3 } }],
      },
    ],
  };

  expect(cacheMarkers(body)).toEqual([{ at: 1 }, { at: 2 }, { at: 3 }]);
});

test("every cache marker of the root conversation's requests lives an hour", () => {
  const ofRoot = requests.filter((request) => !isSubagents(request));

  expect(ofRoot.length).toBeGreaterThan(0);
  for (const request of ofRoot) {
    const markers = cacheMarkers(request.body);
    expect(markers.length).toBeGreaterThan(0);
    for (const marker of markers) {
      expect(marker).toEqual({ type: "ephemeral", ttl: "1h" });
    }
  }
});

test("every cache marker of a sub-agent's requests lives five minutes, which a marker without a lifetime does", () => {
  const ofSubagents = requests.filter(isSubagents);

  expect(ofSubagents.length).toBeGreaterThan(0);
  for (const request of ofSubagents) {
    const markers = cacheMarkers(request.body);
    expect(markers.length).toBeGreaterThan(0);
    for (const marker of markers) {
      expect(marker).toEqual({ type: "ephemeral" });
    }
  }
});

test("a deployment's model that the catalogue lacks stops the set-up, and the error gives its place and quotes no model id", () => {
  const offered = [CATALOGUE[0] as string, "model-of-no-catalogue"];

  const setUp = () => modelExitModels(offered, "http://127.0.0.1:7376");

  expect(setUp).toThrow(UnknownModel);
  expect(setUp).toThrow(
    "entry 2 of THEMIS_ANTHROPIC_AGENT_MODEL_IDS is not in the catalogue of the pinned pi-ai",
  );
  expect(setUp).not.toThrow("model-of-no-catalogue");
  expect(setUp).not.toThrow(CATALOGUE[0] as string);
});

test("only the deployment's models are offered to a conversation", () => {
  const offered = CATALOGUE[0] as string;
  const other = CATALOGUE[1] as string;

  const models = modelExitModels([offered], "http://127.0.0.1:7376");

  expect(models.getModel(PROVIDER, offered)?.id).toBe(offered);
  expect(models.getModel(PROVIDER, other)).toBeUndefined();
});
