/**
 * An in-memory `HarnessHost` for the harness's tests: what the worker does for the harness, as
 * `schema/proto/themis/harness/rpc/harness_host.proto` states it.
 *
 * A request and each reply cross the binary encoding and the proto's validation rules. A tool's
 * behaviour is a script that the test gives, which yields the messages of the reply. A call whose
 * signal is aborted ends as cancelled, as it does on the hatch, and the script sees the same
 * signal. `Idle` and `ExportTelemetry` record what they were sent.
 */

import {
  create,
  type DescMessage,
  fromBinary,
  type MessageInitShape,
  type MessageShape,
  toBinary,
} from "@bufbuild/protobuf";
import { timestampMs } from "@bufbuild/protobuf/wkt";
import { createValidator } from "@bufbuild/protovalidate";
import { type CallOptions, Code, ConnectError } from "@connectrpc/connect";
import type { HarnessHostClient } from "../agent/tools";
import {
  ExportTelemetryRequestSchema,
  ExportTelemetryResponseSchema,
  IdleRequestSchema,
  type IdleResponse_Answer,
  IdleResponseSchema,
  type RunToolRequest,
  RunToolRequestSchema,
  type RunToolResponse,
  RunToolResponseSchema,
} from "../gen/themis/harness/rpc/harness_host_pb";

export type ToolReply = MessageInitShape<typeof RunToolResponseSchema>;

/** What one tool does with a call: the messages of the reply, in order, ending with one result. */
export type ToolScript = (
  request: RunToolRequest,
  signal: AbortSignal | undefined,
) => AsyncIterable<ToolReply> | Iterable<ToolReply>;

/** A reply of one text result. */
export const textResult = (text: string, isError = false): ToolReply => ({
  event: {
    case: "result",
    value: { content: [{ content: { case: "text", value: text } }], isError },
  },
});

/** A reply of one piece of running output. */
export const output = (text: string): ToolReply => ({
  event: {
    case: "output",
    value: { data: new TextEncoder().encode(text) },
  },
});

type IdleAnswer =
  | IdleResponse_Answer
  | ConnectError
  | (() => IdleResponse_Answer | ConnectError);

const validator = createValidator();

function received<Desc extends DescMessage>(
  schema: Desc,
  init: MessageInitShape<Desc>,
): MessageShape<Desc> {
  const message = fromBinary(schema, toBinary(schema, create(schema, init)));
  const validity = validator.validate(schema, message);
  if (validity.kind !== "valid") {
    throw new ConnectError(validity.error.message, Code.InvalidArgument);
  }
  return message;
}

function aborted(signal: AbortSignal | undefined): Promise<never> {
  return new Promise((_, reject) => {
    const cancel = () =>
      reject(new ConnectError("the call was cancelled", Code.Canceled));
    if (signal?.aborted) cancel();
    else signal?.addEventListener("abort", cancel, { once: true });
  });
}

export class FakeHarnessHost {
  /** Each tool call that arrived, in the order of arrival. */
  readonly calls: RunToolRequest[] = [];
  /** The earliest timer of each `Idle`, in milliseconds since the epoch, or undefined for none. */
  readonly idled: (number | undefined)[] = [];
  /** The bytes of each trace export and of each metrics export. */
  readonly exported: {
    readonly kind: "traces" | "metrics";
    bytes: Uint8Array;
  }[] = [];
  readonly #tools = new Map<string, ToolScript>();
  readonly #idleAnswers: IdleAnswer[] = [];
  #onCall: ((request: RunToolRequest) => void) | undefined;
  #onIdle: (() => void) | undefined;

  /** Give the tool `name` its behaviour. A call of a tool without one fails as NOT_FOUND. */
  tool(name: string, script: ToolScript): void {
    this.#tools.set(name, script);
  }

  /**
   * Queue the answers of the next `Idle` calls: an answer, a status to fail with, or a function
   * that gives one of the two when the call arrives. An `Idle` with no answer queued fails the test.
   */
  answerIdle(...answers: IdleAnswer[]): void {
    this.#idleAnswers.push(...answers);
  }

  /** Resolves with the next tool call that arrives. */
  nextCall(): Promise<RunToolRequest> {
    return new Promise((resolve) => {
      this.#onCall = resolve;
    });
  }

  /** Resolves when the next `Idle` arrives. */
  nextIdle(): Promise<void> {
    return new Promise((resolve) => {
      this.#onIdle = resolve;
    });
  }

  readonly client: HarnessHostClient = {
    runTool: (init, options) => this.#runTool(init, options),
    idle: async (init) => {
      const request = received(IdleRequestSchema, init);
      this.idled.push(
        request.earliestTimerAt === undefined
          ? undefined
          : timestampMs(request.earliestTimerAt),
      );
      this.#onIdle?.();
      this.#onIdle = undefined;
      const queued = this.#idleAnswers.shift();
      if (queued === undefined) {
        throw new Error("Idle was called and the test queued no answer for it");
      }
      const answer = typeof queued === "function" ? queued() : queued;
      if (answer instanceof ConnectError) throw answer;
      return create(IdleResponseSchema, { answer });
    },
    exportTelemetry: async (init) => {
      const { request } = received(ExportTelemetryRequestSchema, init);
      if (request.case === undefined) {
        throw new ConnectError("no telemetry", Code.InvalidArgument);
      }
      this.exported.push({ kind: request.case, bytes: request.value });
      return create(ExportTelemetryResponseSchema);
    },
  };

  async *#runTool(
    init: MessageInitShape<typeof RunToolRequestSchema>,
    options: CallOptions | undefined,
  ): AsyncGenerator<RunToolResponse> {
    const request = received(RunToolRequestSchema, init);
    this.calls.push(request);
    this.#onCall?.(request);
    this.#onCall = undefined;
    const script = this.#tools.get(request.tool);
    if (script === undefined) {
      throw new ConnectError(
        "the worker runs no tool of that name",
        Code.NotFound,
      );
    }
    const cancelled = aborted(options?.signal);
    // Nothing awaits the promise once the call has ended.
    cancelled.catch(() => {});
    const replies = script(request, options?.signal);
    const iterator =
      Symbol.asyncIterator in replies
        ? replies[Symbol.asyncIterator]()
        : replies[Symbol.iterator]();
    for (;;) {
      const next = await Promise.race([iterator.next(), cancelled]);
      if (next.done) return;
      yield received(RunToolResponseSchema, next.value);
    }
  }
}
