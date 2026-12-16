/**
 * A stand-in for the model exit on a loopback port: it records each request as it arrived over
 * HTTP and answers with the next scripted reply of the Messages API, as a stream of server-sent
 * events.
 */

import type { Server } from "bun";

/** One request as the stand-in received it. */
export type Recorded = {
  readonly method: string;
  /** The path and the query, as on the request line. */
  readonly target: string;
  /** The header fields, each name in lower case. */
  readonly headers: Readonly<Record<string, string>>;
  readonly body: unknown;
};

const frame = (event: string, payload: object): string =>
  `event: ${event}\ndata: ${JSON.stringify({ type: event, ...payload })}\n\n`;

/** A content block of a scripted reply. */
export type ReplyBlock =
  | { readonly type: "text"; readonly text: string }
  | {
      readonly type: "thinking";
      readonly thinking: string;
      readonly signature: string;
    }
  | {
      readonly type: "tool_use";
      readonly id: string;
      readonly name: string;
      readonly input: object;
    };

function blockFrames(block: ReplyBlock, index: number): string {
  const stop = frame("content_block_stop", { index });
  switch (block.type) {
    case "text":
      return (
        frame("content_block_start", {
          index,
          content_block: { type: "text", text: "" },
        }) +
        frame("content_block_delta", {
          index,
          delta: { type: "text_delta", text: block.text },
        }) +
        stop
      );
    case "thinking":
      return (
        frame("content_block_start", {
          index,
          content_block: { type: "thinking", thinking: "", signature: "" },
        }) +
        frame("content_block_delta", {
          index,
          delta: { type: "thinking_delta", thinking: block.thinking },
        }) +
        frame("content_block_delta", {
          index,
          delta: { type: "signature_delta", signature: block.signature },
        }) +
        stop
      );
    case "tool_use":
      return (
        frame("content_block_start", {
          index,
          content_block: {
            type: "tool_use",
            id: block.id,
            name: block.name,
            input: {},
          },
        }) +
        frame("content_block_delta", {
          index,
          delta: {
            type: "input_json_delta",
            partial_json: JSON.stringify(block.input),
          },
        }) +
        stop
      );
  }
}

/** The stream of one reply with `blocks`, which ends as a reply that calls tools or as a final one. */
export function reply(model: string, blocks: readonly ReplyBlock[]): string {
  const callsTools = blocks.some((block) => block.type === "tool_use");
  return (
    frame("message_start", {
      message: {
        id: "msg_01",
        type: "message",
        role: "assistant",
        model,
        content: [],
        stop_reason: null,
        stop_sequence: null,
        usage: { input_tokens: 25, output_tokens: 1 },
      },
    }) +
    blocks.map(blockFrames).join("") +
    frame("message_delta", {
      delta: {
        stop_reason: callsTools ? "tool_use" : "end_turn",
        stop_sequence: null,
      },
      usage: { output_tokens: 15 },
    }) +
    frame("message_stop", {})
  );
}

export class ModelExitStandIn {
  /** Each request that arrived, in order. */
  readonly requests: Recorded[] = [];
  readonly #replies: string[] = [];
  readonly #server: Server<undefined>;

  constructor() {
    this.#server = Bun.serve({
      hostname: "127.0.0.1",
      port: 0,
      fetch: async (request) => {
        const url = new URL(request.url);
        this.requests.push({
          method: request.method,
          target: url.pathname + url.search,
          headers: Object.fromEntries(request.headers.entries()),
          body: await request.json(),
        });
        const scripted = this.#replies.shift();
        if (scripted === undefined) {
          return new Response("the test scripted no reply for this request", {
            status: 500,
          });
        }
        return new Response(scripted, {
          headers: { "content-type": "text/event-stream" },
        });
      },
    });
  }

  /** The base URL that a model is given. */
  get url(): string {
    return `http://127.0.0.1:${this.#server.port}`;
  }

  /** Queue the stream of each next reply. */
  answer(...replies: string[]): void {
    this.#replies.push(...replies);
  }

  async close(): Promise<void> {
    await this.#server.stop(true);
  }
}
