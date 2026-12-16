import { afterEach, expect, test } from "bun:test";
import type { ToolResultMessage } from "@earendil-works/pi-ai";
import { anthropicProvider } from "@earendil-works/pi-ai/providers/anthropic";
import { ROOT_CONVERSATION_ID } from "@earendil-works/pi-durable";
import { imageProcessor } from "./agent/images";
import { IdleResponse_Answer } from "./gen/themis/harness/rpc/harness_host_pb";
import {
  HATCH_REQUEST_LIMIT_BYTES,
  STORED_IMAGE_BASE64_LIMIT_BYTES,
} from "./limits";
import { modelExitModels } from "./models";
import { ModelExitStandIn, reply } from "./testing/model-exit";
import { noisePng } from "./testing/png";
import { Rig } from "./testing/rig";

let exit: ModelExitStandIn | undefined;

afterEach(async () => {
  await exit?.close();
  exit = undefined;
});

test.each([
  // 4,178,380 bytes of pixels: a little under the 4 MiB of image bytes that the worker lets one
  // result carry (`tool_calls.RESULT_IMAGE_LIMIT_BYTES`), so the largest image it can return.
  ["the largest image that the worker returns", 1180],
  // 3,001,000 bytes of pixels, which is 4 MiB as base64: within what the model takes, and more
  // than one request to the hatch holds.
  ["an image that the model would take as it is", 1000],
])(
  "%s is fitted before it is stored, and no commit exceeds the hatch's limit",
  async (_what, side) => {
    const image = noisePng(side, side);
    expect(image.byteLength).toBeGreaterThan(3 * side * side);
    expect(image.byteLength).toBeLessThanOrEqual(4 * 1024 * 1024);
    exit = new ModelExitStandIn();
    // Any model of the catalogue: the limit is the harness's, whatever the model's own is.
    const modelId = anthropicProvider().getModels()[0]?.id as string;
    const rig = new Rig();
    rig.host.answerIdle(IdleResponse_Answer.STOP);
    rig.host.tool("read", () => [
      {
        event: {
          case: "result",
          value: {
            content: [
              {
                content: {
                  case: "image",
                  value: { data: image, mimeType: "image/png" },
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
          type: "tool_use",
          id: "toolu_01",
          name: "read",
          input: { file_path: "plot.png" },
        },
      ]),
      reply(modelId, [{ type: "text", text: "The coverage is even." }]),
    );
    rig.inbound.append("r-1", {
      case: "kickoff",
      value: { text: "Read the plot.", modelId },
    });

    await rig.start({
      models: modelExitModels([modelId], exit.url),
      registry: rig.registry(await imageProcessor()),
    }).ended;

    const root = await rig.transcript(ROOT_CONVERSATION_ID);
    const result = root.entries.find((entry) => entry.kind === "pi.tool-result")
      ?.model?.[0] as ToolResultMessage;
    const [stored] = result.content.filter((block) => block.type === "image");
    expect(stored?.data.length).toBeGreaterThan(0);
    expect(stored?.data.length).toBeLessThanOrEqual(
      STORED_IMAGE_BASE64_LIMIT_BYTES,
    );
    expect(Math.max(...rig.commitBytes)).toBeLessThan(
      HATCH_REQUEST_LIMIT_BYTES,
    );
  },
);
