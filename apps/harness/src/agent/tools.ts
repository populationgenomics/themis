/**
 * The agent's six tools: `shell`, `read`, `write`, `edit`, `glob` and `grep`
 * (docs/design/tool-surface.md §"The agent's tools").
 *
 * None of them does its work in the harness, which has no workspace. Each is declared to the model
 * from the worker's declaration and executed as one `HarnessHost.RunTool` call, which the worker
 * runs in a guest (docs/design/agent-harness.md §"A tool call, end to end").
 */

import type { Client } from "@connectrpc/connect";
import { Code, ConnectError } from "@connectrpc/connect";
import type { Context } from "@earendil-works/chord/context";
import type { JsonValue } from "@earendil-works/chord/json";
import type { ImageContent, TextContent } from "@earendil-works/pi-ai";
import {
  defineTool,
  type ToolDiagnostic,
  type ToolExecutionApi,
  type ToolExecutionMode,
  type ToolExecutionResult,
  type ToolRegistration,
} from "@earendil-works/pi-durable";
import declarations from "../../../../themis/services/sandbox_worker/tool_declarations.json";
import {
  type HarnessHost,
  type ToolDiagnostic as HostDiagnostic,
  ToolDiagnostic_Severity,
  type ToolResult,
} from "../gen/themis/harness/rpc/harness_host_pb";
import { TOOL_RESULT_TEXT_LIMIT } from "../limits";

export type HarnessHostClient = Client<typeof HarnessHost>;

/**
 * How Pi treats the calls of one tool.
 *
 * `replay` is whether a call that a crash cut off may run again. A call of a tool that only reads
 * can run twice without harm. A command, a write or an edit may already have taken effect, so such
 * a call is not run again, and the model gets an error result that says it was interrupted.
 *
 * `executionMode` is how the calls of one reply run. `write` and `edit` each write their file
 * whole, so two of them on one file at the same time would lose one change while both report
 * success. Pi runs a reply that holds a call of either one call after the other, in the order of
 * the reply, and the calls of any other reply at the same time.
 */
const TREATMENT: Readonly<
  Record<
    string,
    {
      readonly replay: "safe" | "unsafe";
      readonly executionMode: ToolExecutionMode;
    }
  >
> = {
  shell: { replay: "unsafe", executionMode: "parallel" },
  write: { replay: "unsafe", executionMode: "sequential" },
  edit: { replay: "unsafe", executionMode: "sequential" },
  read: { replay: "safe", executionMode: "parallel" },
  glob: { replay: "safe", executionMode: "parallel" },
  grep: { replay: "safe", executionMode: "parallel" },
};

/** The one tool whose output arrives while it runs, and whose omissions Pi counts from the tail. */
const STREAMING_TOOL = "shell";

const SEVERITY: Readonly<
  Record<ToolDiagnostic_Severity, ToolDiagnostic["severity"] | undefined>
> = {
  [ToolDiagnostic_Severity.UNSPECIFIED]: undefined,
  [ToolDiagnostic_Severity.INFO]: "info",
  [ToolDiagnostic_Severity.WARN]: "warn",
  [ToolDiagnostic_Severity.ERROR]: "error",
};

function diagnosticOf(diagnostic: HostDiagnostic): ToolDiagnostic {
  const severity = SEVERITY[diagnostic.severity];
  if (severity === undefined) {
    throw new Error(
      `The worker sent a diagnostic of an unknown severity (${diagnostic.severity})`,
    );
  }
  return {
    severity,
    message: diagnostic.message,
    ...(diagnostic.code === undefined ? {} : { code: diagnostic.code }),
  };
}

function resultOf(result: ToolResult): ToolExecutionResult {
  const output = result.content.map((block): TextContent | ImageContent => {
    switch (block.content.case) {
      case "text":
        return { type: "text", text: block.content.value };
      case "image":
        return {
          type: "image",
          data: Buffer.from(block.content.value.data).toString("base64"),
          mimeType: block.content.value.mimeType,
        };
      default:
        throw new Error("The worker sent a result block without content");
    }
  });
  return {
    output,
    isError: result.isError,
    ...(result.details === undefined
      ? {}
      : { details: JSON.parse(result.details) as JsonValue }),
    diagnostics: result.diagnostics.map(diagnosticOf),
  };
}

/** Resolves never, and rejects once `signal` is aborted. */
function untilAborted(signal: AbortSignal | undefined): Promise<never> {
  return new Promise((_, reject) => {
    if (signal === undefined) return;
    const abort = () => reject(signal.reason);
    if (signal.aborted) abort();
    else signal.addEventListener("abort", abort, { once: true });
  });
}

async function runTool(
  host: HarnessHostClient,
  tool: string,
  args: unknown,
  api: ToolExecutionApi,
  context: Context,
): Promise<ToolExecutionResult> {
  const traceContext =
    context.telemetry.propagation?.inject(context.telemetry) ?? {};
  const stream = host.runTool(
    { tool, callId: api.callId, arguments: JSON.stringify(args), traceContext },
    { signal: context.abortSignal },
  );
  try {
    for await (const { event } of stream) {
      if (event.case === "output") {
        const { data, skipped } = event.value;
        api.output(
          data,
          skipped === undefined
            ? undefined
            : {
                bytes: Number(skipped.bytes),
                newlines: Number(skipped.newlines),
                endsWithNewline: skipped.endsWithNewline,
              },
        );
      } else if (event.case === "result") {
        return resultOf(event.value);
      }
    }
  } catch (error) {
    // The worker ends an open call with this status when its execution ends, and then stops the
    // harness. The call stays open until Pi aborts it, so that the next execution finds a call
    // that was cut off, and not a result that says the worker was busy ending.
    if (error instanceof ConnectError && error.code === Code.Unavailable) {
      return untilAborted(context.abortSignal);
    }
    throw error;
  }
  throw new Error(`The worker ended the ${tool} call without a result`);
}

/** The six tools, each executed by `host`. */
export function sandboxTools(host: HarnessHostClient): ToolRegistration[] {
  return declarations.map((declaration) => {
    const treatment = TREATMENT[declaration.name];
    if (treatment === undefined) {
      throw new Error(
        `The worker declares the tool ${JSON.stringify(declaration.name)}, which has no treatment here`,
      );
    }
    return defineTool({
      name: declaration.name,
      description: declaration.description,
      parameters: declaration.input_schema,
      replay: treatment.replay,
      executionMode: treatment.executionMode,
      outputLimits: {
        ...TOOL_RESULT_TEXT_LIMIT,
        retain: declaration.name === STREAMING_TOOL ? "tail" : "head",
      },
      execute: (args, api, context) =>
        runTool(host, declaration.name, args, api, context),
    });
  });
}
