/**
 * A gRPC server on a Unix socket for the transport's tests: `@grpc/grpc-js`, which shares no code
 * with the client under test.
 */

import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { DescMessage, Message, MessageShape } from "@bufbuild/protobuf";
import { fromBinary, toBinary } from "@bufbuild/protobuf";
import * as grpc from "@grpc/grpc-js";

type Unary<I extends DescMessage, O extends DescMessage> = {
  readonly kind: "unary";
  readonly path: string;
  readonly input: I;
  readonly output: O;
  handle(
    request: MessageShape<I>,
    call: grpc.ServerUnaryCall<MessageShape<I>, MessageShape<O>>,
  ): MessageShape<O> | grpc.ServiceError;
};

type ServerStream<I extends DescMessage, O extends DescMessage> = {
  readonly kind: "serverStream";
  readonly path: string;
  readonly input: I;
  readonly output: O;
  handle(
    request: MessageShape<I>,
    call: grpc.ServerWritableStream<MessageShape<I>, MessageShape<O>>,
  ): void;
};

// biome-ignore lint/suspicious/noExplicitAny: a list of methods of different message types
export type Method = Unary<any, any> | ServerStream<any, any>;

export type ServedSocket = {
  readonly socketPath: string;
  close(): Promise<void>;
};

/** Serves `methods` on a Unix socket in a directory of its own, with message limits of `maxMessageBytes`. */
export async function serveOnUnixSocket(
  methods: readonly Method[],
  maxMessageBytes: number,
): Promise<ServedSocket> {
  // A Unix socket's path has to fit `sun_path`, so the directory's name is short.
  const directory = await mkdtemp(join(tmpdir(), "hatch-"));
  const socketPath = join(directory, "s");
  const server = new grpc.Server({
    "grpc.max_receive_message_length": maxMessageBytes,
    "grpc.max_send_message_length": maxMessageBytes,
  });
  const definition: grpc.UntypedServiceImplementation = {};
  const service: Record<string, grpc.MethodDefinition<unknown, unknown>> = {};
  for (const method of methods) {
    service[method.path] = {
      path: method.path,
      requestStream: false,
      responseStream: method.kind === "serverStream",
      requestSerialize: (value) =>
        Buffer.from(toBinary(method.input, value as Message)),
      requestDeserialize: (bytes) => fromBinary(method.input, bytes),
      responseSerialize: (value) =>
        Buffer.from(toBinary(method.output, value as Message)),
      responseDeserialize: (bytes) => fromBinary(method.output, bytes),
    };
    definition[method.path] =
      method.kind === "unary"
        ? (
            call: grpc.ServerUnaryCall<Message, Message>,
            callback: grpc.sendUnaryData<Message>,
          ) => {
            const answer = method.handle(call.request, call);
            if (answer instanceof Error) callback(answer);
            else callback(null, answer);
          }
        : (call: grpc.ServerWritableStream<Message, Message>) =>
            method.handle(call.request, call);
  }
  server.addService(service, definition);
  await new Promise<void>((resolve, reject) => {
    server.bindAsync(
      `unix:${socketPath}`,
      grpc.ServerCredentials.createInsecure(),
      (error) => (error === null ? resolve() : reject(error)),
    );
  });
  return {
    socketPath,
    close: async () => {
      server.forceShutdown();
      await rm(directory, { recursive: true, force: true });
    },
  };
}
