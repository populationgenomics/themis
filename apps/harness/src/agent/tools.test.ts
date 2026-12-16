import { expect, test } from "bun:test";
import { Code, ConnectError } from "@connectrpc/connect";
import type { ToolResultMessage } from "@earendil-works/pi-ai";
import {
  fauxAssistantMessage,
  fauxToolCall,
} from "@earendil-works/pi-ai/providers/faux";
import { ROOT_CONVERSATION_ID } from "@earendil-works/pi-durable";
import type { ImageProcessor } from "@earendil-works/pi-durable/tools";
import {
  BasicTracerProvider,
  InMemorySpanExporter,
  SimpleSpanProcessor,
} from "@opentelemetry/sdk-trace-base";
import declarations from "../../../../themis/services/sandbox_worker/tool_declarations.json";
import {
  IdleResponse_Answer,
  ToolDiagnostic_Severity,
} from "../gen/themis/harness/rpc/harness_host_pb";
import { telemetryContext, UNDECLARED_TOOL } from "../telemetry";
import { textResult } from "../testing/fake-host";
import { noisePng } from "../testing/png";
import { MODEL_ID, Rig } from "../testing/rig";
import { AGENT_TOOL_NAMES } from "./registry";

const KICKOFF = "Read the plot.";
const kickoff = {
  case: "kickoff",
  value: { text: KICKOFF, modelId: MODEL_ID },
} as const;

/** A processor that returns every image as it is. */
const UNCHANGED: ImageProcessor = {
  prepare: async (bytes, mimeType) => ({
    data: Buffer.from(bytes).toString("base64"),
    mimeType,
  }),
};

/** A session whose model calls `tool` once with `input` under the id `call-1`, and then answers. */
function oneCall(tool: string, input: Record<string, string>): Rig {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) =>
    request.lastText === KICKOFF
      ? fauxAssistantMessage(fauxToolCall(tool, input, { id: "call-1" }), {
          stopReason: "toolUse",
        })
      : fauxAssistantMessage("Done."),
  );
  rig.inbound.append("r-1", kickoff);
  return rig;
}

async function storedResult(rig: Rig) {
  const root = await rig.transcript(ROOT_CONVERSATION_ID);
  const entry = root.entries.find((found) => found.kind === "pi.tool-result");
  return { message: entry?.model?.[0] as ToolResultMessage, data: entry?.data };
}

test("the model is offered each tool as the worker declares it", async () => {
  const rig = oneCall("glob", { pattern: "*.md" });
  rig.host.tool("glob", () => [textResult("notes.md")]);

  await rig.start().ended;

  const offered = rig.requests[0]?.context.messages.flatMap((message) =>
    message.role === "system" ? (message.toolsAdded ?? []) : [],
  );
  expect(
    offered
      ?.filter((tool) => tool.name !== "subagent")
      .map(({ name, description, parameters }) => ({
        name,
        description,
        input_schema: parameters,
      })),
  ).toEqual(declarations);
});

test("a call reaches the worker with the model's id for it and its arguments as JSON", async () => {
  const rig = oneCall("edit", {
    file_path: "notes.md",
    old_string: "VUS",
    new_string: "likely pathogenic",
  });
  rig.host.tool("edit", () => [textResult("edited")]);

  await rig.start().ended;

  expect(
    rig.host.calls.map((call) => [
      call.tool,
      call.callId,
      JSON.parse(call.arguments),
    ]),
  ).toEqual([
    [
      "edit",
      "call-1",
      {
        file_path: "notes.md",
        old_string: "VUS",
        new_string: "likely pathogenic",
      },
    ],
  ]);
});

test("a result's text, image, error flag, details and remarks are stored as the worker sent them", async () => {
  const rig = oneCall("read", { file_path: "plot.png" });
  const image = noisePng(4, 4);
  rig.host.tool("read", () => [
    {
      event: {
        case: "result",
        value: {
          content: [
            { content: { case: "text", value: "plot.png, 4 by 4 pixels" } },
            {
              content: {
                case: "image",
                value: { data: image, mimeType: "image/png" },
              },
            },
          ],
          isError: true,
          details: '{"path":"plot.png"}',
          diagnostics: [
            {
              severity: ToolDiagnostic_Severity.WARN,
              message: "1,200 characters were left out",
              code: "truncated",
            },
          ],
        },
      },
    },
  ]);

  await rig.start({ registry: rig.registry(UNCHANGED) }).ended;

  const { message, data } = await storedResult(rig);
  expect(message.isError).toBe(true);
  expect(message.details).toEqual({ path: "plot.png" });
  expect(message.content.slice(0, 2)).toEqual([
    { type: "text", text: "plot.png, 4 by 4 pixels" },
    {
      type: "image",
      data: Buffer.from(image).toString("base64"),
      mimeType: "image/png",
    },
  ]);
  expect(data).toEqual({
    diagnostics: [
      {
        severity: "warn",
        message: "1,200 characters were left out",
        code: "truncated",
      },
    ],
  });
  // Pi words the remarks for the model in a block of their own behind the tool's content.
  expect(message.content.at(-1)).toEqual({
    type: "text",
    text: expect.stringContaining("1,200 characters were left out"),
  });
});

test("a call carries the trace context of Pi's span for it", async () => {
  const recorded = new InMemorySpanExporter();
  const tracers = new BasicTracerProvider({
    spanProcessors: [new SimpleSpanProcessor(recorded)],
  });
  const execution = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01";
  const rig = oneCall("glob", { pattern: "*.md" });
  rig.host.tool("glob", () => [textResult("notes.md")]);

  await rig.start({
    telemetry: telemetryContext(
      tracers.getTracer("test"),
      undefined,
      { traceparent: execution },
      { toolNames: AGENT_TOOL_NAMES, errorMessages: false },
    ),
  }).ended;

  const [, traceId, spanId] =
    rig.host.calls[0]?.traceContext.traceparent?.split("-") ?? [];
  expect(traceId).toBe("0af7651916cd43dd8448eb211c80319c");
  const span = recorded
    .getFinishedSpans()
    .find((finished) => finished.spanContext().spanId === spanId);
  expect(span?.attributes).toMatchObject({
    "tool.name": "glob",
    "tool.call_id": "call-1",
  });
});

test("a call that the worker ends with its execution stays open, and the next harness reports it as interrupted", async () => {
  const rig = oneCall("shell", { command: "make", intent: "build" });
  rig.host.tool("shell", () => {
    throw new ConnectError("the execution is ending", Code.Unavailable);
  });
  const ending = rig.start();
  await rig.host.nextCall();

  // The worker stops the harness after it has ended the call.
  ending.terminate();
  expect(await ending.ended).toBe("terminated");
  rig.host.tool("shell", () => [textResult("built")]);
  await rig.start().ended;

  expect(rig.host.calls.map((call) => call.tool)).toEqual(["shell"]);
  const { message } = await storedResult(rig);
  expect(message.isError).toBe(true);
  expect(JSON.stringify(message.content)).toContain("interrupted");
});

test("a failure of the worker on a call is an error result that the model reads", async () => {
  const rig = oneCall("glob", { pattern: "*.md" });
  rig.host.tool("glob", () => {
    throw new ConnectError("the launch could not be started", Code.Internal);
  });

  await rig.start().ended;

  const { message } = await storedResult(rig);
  expect(message.isError).toBe(true);
  expect(JSON.stringify(message.content)).toContain(
    "the launch could not be started",
  );
});

test("a call of a name that is no tool of the agent reaches neither the worker nor the telemetry, and the model reads that it is not available", async () => {
  const recorded = new InMemorySpanExporter();
  const tracers = new BasicTracerProvider({
    spanProcessors: [new SimpleSpanProcessor(recorded)],
  });
  const rig = oneCall("patient-born-1987-03-04", { note: "free text" });

  await rig.start({
    telemetry: telemetryContext(
      tracers.getTracer("test"),
      undefined,
      undefined,
      { toolNames: AGENT_TOOL_NAMES, errorMessages: false },
    ),
  }).ended;

  expect(rig.host.calls).toEqual([]);
  const { message } = await storedResult(rig);
  expect(message.isError).toBe(true);
  expect(JSON.stringify(message.content)).toContain("not available");
  const spans = recorded.getFinishedSpans();
  expect(
    JSON.stringify(spans.map((span) => [span.attributes, span.events])),
  ).not.toContain("patient-born-1987-03-04");
  expect(
    spans.map((span) => span.attributes["tool.name"]).filter(Boolean),
  ).toContain(UNDECLARED_TOOL);
});
