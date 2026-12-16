/**
 * The requests that the harness sends to the model exit, recorded from real runs and reduced to
 * their shapes.
 *
 * The model exit forwards a request only if every field, every kind of content block and every
 * beta feature of it is on its allowed lists (`themis/services/sandbox_worker/
 * model_exit_request.py`). What pi-ai puts into a request depends on the model's catalogue entry,
 * so `recordedShapes` runs one conversation for every model of pi-ai's Anthropic catalogue,
 * configured as the harness configures a model, against a stand-in for the model exit. The
 * conversation has a kickoff, a reply with thinking and three tool calls, a result with an image,
 * a sub-agent that the reply starts and its report, a steer, and a later harness whose agent has a
 * changed skill and one more tool.
 *
 * A shape keeps a request's structure and drops what varies with the text: the strings that hold
 * content, names and ids, every number, and the schemas and arguments that the model exit does
 * not read. The items of a list are reduced to the distinct shapes among them. The shapes are
 * committed in `model-requests.json`, which `models.test.ts` holds to what pi-ai builds
 * and `tests/test_harness_model_requests.py` holds to the model exit's lists.
 */

import { anthropicProvider } from "@earendil-works/pi-ai/providers/anthropic";
import {
  createRegistry,
  defineExtension,
  defineTool,
  type RegistryReader,
} from "@earendil-works/pi-durable";
import { createFitImagesExtension } from "@earendil-works/pi-durable/images/fit";
import type { ImageProcessor } from "@earendil-works/pi-durable/tools";
import { agentExtension } from "../agent/extension";
import { IdleResponse_Answer } from "../gen/themis/harness/rpc/harness_host_pb";
import { modelExitModels } from "../models";
import { SUBAGENT_TOOL_NAME, Subagents } from "../subagents";
import { textResult } from "./fake-host";
import { ModelExitStandIn, type Recorded, reply } from "./model-exit";
import { noisePng } from "./png";
import { Rig, SKILLS } from "./rig";

/** The shape of one request: where it went, what it asked for in its head, and its body's structure. */
export type RequestShape = {
  readonly method: string;
  readonly target: string;
  /** The value of `anthropic-version`. */
  readonly version: string | null;
  /** The beta features of `anthropic-beta`, in the order sent. */
  readonly betas: readonly string[];
  /** The names of the header fields, sorted. */
  readonly headers: readonly string[];
  readonly body: unknown;
};

/** The keys whose strings hold text, names or ids. */
const OPAQUE = new Set([
  "content",
  "data",
  "description",
  "id",
  "model",
  "name",
  "signature",
  "text",
  "thinking",
  "tool_use_id",
]);
/** The keys whose objects the model exit passes on unread. */
const UNREAD = new Set(["input", "input_schema"]);

function bodyShape(value: unknown, key?: string): unknown {
  if (typeof value === "string") {
    return key !== undefined && OPAQUE.has(key) ? "…" : value;
  }
  if (typeof value === "number") return 0;
  if (Array.isArray(value)) {
    const distinct = new Map<string, unknown>();
    for (const item of value) {
      const shape = bodyShape(item, key);
      distinct.set(JSON.stringify(shape), shape);
    }
    return [...distinct.values()];
  }
  if (value !== null && typeof value === "object") {
    if (key !== undefined && UNREAD.has(key)) return {};
    return Object.fromEntries(
      Object.entries(value).map(([name, member]) => [
        name,
        bodyShape(member, name),
      ]),
    );
  }
  return value;
}

export function shapeOf(request: Recorded): RequestShape {
  return {
    method: request.method,
    target: request.target,
    version: request.headers["anthropic-version"] ?? null,
    betas: (request.headers["anthropic-beta"] ?? "")
      .split(",")
      .map((beta) => beta.trim())
      .filter((beta) => beta !== ""),
    headers: Object.keys(request.headers).sort(),
    body: bodyShape(request.body),
  };
}

/** Every cache marker of a request's body, in the order of the body. */
export function cacheMarkers(body: unknown): unknown[] {
  if (Array.isArray(body)) return body.flatMap(cacheMarkers);
  if (body === null || typeof body !== "object") return [];
  return Object.entries(body).flatMap(([key, member]) =>
    key === "cache_control" ? [member] : cacheMarkers(member),
  );
}

/** A processor that returns every image as it is. */
const UNCHANGED: ImageProcessor = {
  prepare: async (bytes, mimeType) => ({
    data: Buffer.from(bytes).toString("base64"),
    mimeType,
  }),
};

/** The agent after a deploy that changed a skill's description and added a tool. */
function changedRegistry(rig: Rig): RegistryReader {
  const registry = createRegistry();
  registry.install(
    agentExtension(
      rig.host.client,
      SKILLS.map((skill, index) =>
        index === 0
          ? { ...skill, description: "A description that a deploy changed." }
          : skill,
      ),
    ),
  );
  registry.install(Subagents);
  registry.install(createFitImagesExtension(UNCHANGED));
  registry.install(
    defineExtension({
      name: "test.added",
      tools: [
        defineTool({
          name: "added",
          description: "A tool that a deploy added.",
          parameters: { type: "object", properties: {} },
          execute: async () => ({ output: [{ type: "text", text: "ran" }] }),
        }),
      ],
    }),
  );
  return registry;
}

/** The requests of one conversation on the catalogue's model `modelId`, as the stand-in received them. */
export async function recordedRequests(modelId: string): Promise<Recorded[]> {
  const exit = new ModelExitStandIn();
  try {
    const models = modelExitModels([modelId], exit.url);
    const rig = new Rig();
    rig.host.tool("shell", () => [textResult("built")]);
    rig.host.tool("read", () => [
      {
        event: {
          case: "result",
          value: {
            content: [
              { content: { case: "text", value: "plot.png, 2 by 2 pixels" } },
              {
                content: {
                  case: "image",
                  value: { data: noisePng(2, 2), mimeType: "image/png" },
                },
              },
            ],
          },
        },
      },
    ]);
    exit.answer(
      reply(modelId, [
        {
          type: "thinking",
          thinking: "The plot comes first.",
          signature: "c2lnbmF0dXJl",
        },
        { type: "text", text: "I build and read the plot." },
        {
          type: "tool_use",
          id: "toolu_01",
          name: "shell",
          input: { command: "make plot", intent: "build the plot" },
        },
        {
          type: "tool_use",
          id: "toolu_02",
          name: "read",
          input: { file_path: "plot.png" },
        },
        {
          type: "tool_use",
          id: "toolu_03",
          name: SUBAGENT_TOOL_NAME,
          input: {
            action: "start",
            name: "literature",
            brief: "Sweep the literature for the variant.",
          },
        },
      ]),
      // The root conversation and the sub-agent take the replies from here on in the order in
      // which their requests arrive, so each of these is a final answer of text alone.
      reply(modelId, [{ type: "text", text: "The coverage is even." }]),
      reply(modelId, [{ type: "text", text: "Two papers report it." }]),
      reply(modelId, [{ type: "text", text: "The report agrees." }]),
      reply(modelId, [{ type: "text", text: "The father's is even too." }]),
      reply(modelId, [{ type: "text", text: "Nothing changes." }]),
    );
    rig.host.answerIdle(() => {
      rig.inbound.append("r-2", {
        case: "steer",
        value: { text: "And the father's coverage?" },
      });
      return IdleResponse_Answer.CONTINUE;
    }, IdleResponse_Answer.STOP);
    rig.inbound.append("r-1", {
      case: "kickoff",
      value: { text: "Plot the coverage.", modelId, effort: "high" },
    });
    await rig.start({ models, registry: rig.registry(UNCHANGED) }).ended;

    rig.host.answerIdle(IdleResponse_Answer.STOP);
    rig.inbound.append("r-3", {
      case: "steer",
      value: { text: "Does the new panel change anything?" },
    });
    await rig.start({ models, registry: changedRegistry(rig) }).ended;
    return exit.requests;
  } finally {
    await exit.close();
  }
}

/** The distinct shapes of the requests of every model in pi-ai's Anthropic catalogue, in a fixed order. */
export async function recordedShapes(): Promise<RequestShape[]> {
  const distinct = new Map<string, RequestShape>();
  for (const model of anthropicProvider().getModels()) {
    for (const request of await recordedRequests(model.id)) {
      const shape = shapeOf(request);
      distinct.set(JSON.stringify(shape), shape);
    }
  }
  return [...distinct.entries()]
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
    .map(([, shape]) => shape);
}
