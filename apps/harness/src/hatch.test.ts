import { afterEach, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { Code, ConnectError } from "@connectrpc/connect";
import * as grpc from "@grpc/grpc-js";
import { AUTHORED_STATUS_METADATA } from "@themis/session-storage";
import {
  ReadRecordRequestSchema,
  ReadRecordResponseSchema,
  RecordKind,
} from "@themis/session-storage/contract";
import {
  type ExportTelemetryRequest,
  ExportTelemetryRequestSchema,
  ExportTelemetryResponseSchema,
  IdleRequestSchema,
  IdleResponse_Answer,
  IdleResponseSchema,
  type RunToolRequest,
  RunToolRequestSchema,
  type RunToolResponse,
  RunToolResponseSchema,
} from "./gen/themis/harness/rpc/harness_host_pb";
import { openHatch } from "./hatch";
import { HATCH_REPLY_LIMIT_BYTES, HATCH_REQUEST_LIMIT_BYTES } from "./limits";
import {
  type Method,
  type ServedSocket,
  serveOnUnixSocket,
} from "./testing/grpc-server";

const RUN_TOOL = "/themis.harness.rpc.HarnessHost/RunTool";
const IDLE = "/themis.harness.rpc.HarnessHost/Idle";
const EXPORT_TELEMETRY = "/themis.harness.rpc.HarnessHost/ExportTelemetry";
const READ_RECORD = "/themis.rpc.session_store.SessionStore/ReadRecord";

let served: ServedSocket | undefined;

afterEach(async () => {
  await served?.close();
  served = undefined;
});

async function serving(...methods: Method[]): Promise<string> {
  served = await serveOnUnixSocket(methods, HATCH_REPLY_LIMIT_BYTES);
  return served.socketPath;
}

const text = (data: string) => new TextEncoder().encode(data);

test("a unary call over the socket is answered with the server's reply", async () => {
  const socketPath = await serving({
    kind: "unary",
    path: IDLE,
    input: IdleRequestSchema,
    output: IdleResponseSchema,
    handle: () =>
      create(IdleResponseSchema, { answer: IdleResponse_Answer.CONTINUE }),
  });

  const reply = await openHatch(socketPath).host.idle({});

  expect(reply.answer).toBe(IdleResponse_Answer.CONTINUE);
});

test("a server stream gives each message in the order the server wrote them, and ends", async () => {
  const socketPath = await serving({
    kind: "serverStream",
    path: RUN_TOOL,
    input: RunToolRequestSchema,
    output: RunToolResponseSchema,
    handle: (request: RunToolRequest, call) => {
      const output = (data: string) =>
        create(RunToolResponseSchema, {
          event: { case: "output", value: { data: text(data) } },
        });
      call.write(output(`${request.tool} one`));
      call.write(output(`${request.tool} two`));
      call.write(
        create(RunToolResponseSchema, {
          event: { case: "result", value: { isError: true } },
        }),
      );
      call.end();
    },
  });

  const received: RunToolResponse["event"][] = [];
  const stream = openHatch(socketPath).host.runTool({
    tool: "shell",
    callId: "call-1",
    arguments: "{}",
  });
  for await (const message of stream) received.push(message.event);

  expect(received).toEqual([
    {
      case: "output",
      value: expect.objectContaining({ data: text("shell one") }),
    },
    {
      case: "output",
      value: expect.objectContaining({ data: text("shell two") }),
    },
    { case: "result", value: expect.objectContaining({ isError: true }) },
  ]);
});

test("aborting a server stream that the server holds open cancels the rpc at the server", async () => {
  const cancelled = Promise.withResolvers<void>();
  const socketPath = await serving({
    kind: "serverStream",
    path: RUN_TOOL,
    input: RunToolRequestSchema,
    output: RunToolResponseSchema,
    handle: (_request, call) => {
      call.on("cancelled", () => cancelled.resolve());
      call.write(
        create(RunToolResponseSchema, {
          event: { case: "output", value: { data: text("started") } },
        }),
      );
    },
  });
  const abort = new AbortController();
  const stream = openHatch(socketPath).host.runTool(
    { tool: "shell", callId: "call-1", arguments: "{}" },
    { signal: abort.signal },
  );

  const reading = (async () => {
    for await (const message of stream) {
      if (message.event.case === "output") abort.abort();
    }
  })();

  await expect(reading).rejects.toMatchObject({ code: Code.Canceled });
  await cancelled.promise;
});

test("a request of the largest size reaches the server whole", async () => {
  const sizes: number[] = [];
  const socketPath = await serving({
    kind: "unary",
    path: EXPORT_TELEMETRY,
    input: ExportTelemetryRequestSchema,
    output: ExportTelemetryResponseSchema,
    handle: (request: ExportTelemetryRequest) => {
      sizes.push(request.request.value?.byteLength ?? -1);
      return create(ExportTelemetryResponseSchema);
    },
  });
  // The field's bytes, with room for the tag and the length that frame them in the message.
  const traces = new Uint8Array(HATCH_REQUEST_LIMIT_BYTES - 16).fill(7);

  await openHatch(socketPath).host.exportTelemetry({
    request: { case: "traces", value: traces },
  });

  expect(sizes).toEqual([HATCH_REQUEST_LIMIT_BYTES - 16]);
});

test("a reply of the largest size that the harness accepts is received whole", async () => {
  const record = "r".repeat(HATCH_REPLY_LIMIT_BYTES - 16);
  const socketPath = await serving({
    kind: "unary",
    path: READ_RECORD,
    input: ReadRecordRequestSchema,
    output: ReadRecordResponseSchema,
    handle: () => create(ReadRecordResponseSchema, { record }),
  });

  const reply = await openHatch(socketPath).sessionStore.readRecord({
    kind: RecordKind.ENTRY,
    id: 5n,
  });

  expect(reply.record?.length).toBe(HATCH_REPLY_LIMIT_BYTES - 16);
});

test("a failed call rejects with the status's code and details, and with the mark of a service's own status", async () => {
  const socketPath = await serving({
    kind: "unary",
    path: IDLE,
    input: IdleRequestSchema,
    output: IdleResponseSchema,
    handle: () => {
      const metadata = new grpc.Metadata();
      metadata.set(AUTHORED_STATUS_METADATA, "1");
      return Object.assign(new Error("refused"), {
        code: grpc.status.FAILED_PRECONDITION,
        details: "the worker no longer holds the lease",
        metadata,
      });
    },
  });

  const failure = await openHatch(socketPath)
    .host.idle({})
    .catch((error: unknown) => error);

  expect(failure).toBeInstanceOf(ConnectError);
  const error = failure as ConnectError;
  expect(error.code).toBe(Code.FailedPrecondition);
  expect(error.rawMessage).toBe("the worker no longer holds the lease");
  expect(error.metadata.get(AUTHORED_STATUS_METADATA)).toBe("1");
});

test("a call whose deadline passes while the server holds it rejects as exceeded", async () => {
  const socketPath = await serving({
    kind: "serverStream",
    path: RUN_TOOL,
    input: RunToolRequestSchema,
    output: RunToolResponseSchema,
    handle: () => {},
  });
  const stream = openHatch(socketPath).host.runTool(
    { tool: "shell", callId: "call-1", arguments: "{}" },
    { timeoutMs: 50 },
  );

  const reading = (async () => {
    for await (const _ of stream) {
      // The server writes nothing.
    }
  })();

  await expect(reading).rejects.toMatchObject({ code: Code.DeadlineExceeded });
});

test("a request above the hatch's limit is refused before it is sent", async () => {
  let arrived = 0;
  const socketPath = await serving({
    kind: "unary",
    path: EXPORT_TELEMETRY,
    input: ExportTelemetryRequestSchema,
    output: ExportTelemetryResponseSchema,
    handle: () => {
      arrived++;
      return create(ExportTelemetryResponseSchema);
    },
  });
  const traces = new Uint8Array(HATCH_REQUEST_LIMIT_BYTES + 1).fill(7);

  const failure = await openHatch(socketPath)
    .host.exportTelemetry({ request: { case: "traces", value: traces } })
    .catch((error: unknown) => error);

  expect(failure).toMatchObject({ code: Code.ResourceExhausted });
  expect(arrived).toBe(0);
});

test("a reply above the size that the harness accepts fails the call", async () => {
  const record = "r".repeat(HATCH_REPLY_LIMIT_BYTES + 1);
  // This server may send a larger message than the harness takes.
  served = await serveOnUnixSocket(
    [
      {
        kind: "unary",
        path: READ_RECORD,
        input: ReadRecordRequestSchema,
        output: ReadRecordResponseSchema,
        handle: () => create(ReadRecordResponseSchema, { record }),
      },
    ],
    2 * HATCH_REPLY_LIMIT_BYTES,
  );

  const failure = await openHatch(served.socketPath)
    .sessionStore.readRecord({ kind: RecordKind.ENTRY, id: 5n })
    .catch((error: unknown) => error);

  expect(failure).toMatchObject({ code: Code.ResourceExhausted });
});
