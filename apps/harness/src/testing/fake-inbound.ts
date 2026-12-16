/**
 * The inbound messages of one session in memory, with `ReadInbound` and `AckInbound` as
 * `schema/proto/themis/rpc/session_store.proto` states them. Over the two rpcs it gives a test a
 * message of a kind that the harness does not know, an acknowledgement that is lost on its way,
 * and the reads and acknowledgements as events to wait for.
 *
 * A client carries the epoch of a lease, and an acknowledgement under another epoch than the
 * session's is answered as the service answers the writer that was replaced.
 */

import type { MessageInitShape } from "@bufbuild/protobuf";
import { create } from "@bufbuild/protobuf";
import { type Client, Code, ConnectError } from "@connectrpc/connect";
import { AUTHORED_STATUS_METADATA } from "@themis/session-storage";
import {
  AckInboundResponseSchema,
  type Inbound,
  InboundSchema,
  ReadInboundResponseSchema,
  type SessionStore,
} from "@themis/session-storage/contract";

type Acknowledgement =
  | { readonly requestId: string; readonly result: "delivered" }
  | {
      readonly requestId: string;
      readonly result: "failed";
      readonly reason: string;
    };

function refusal(code: Code, message: string): ConnectError {
  return new ConnectError(message, code, { [AUTHORED_STATUS_METADATA]: "1" });
}

export class FakeInbound {
  /** The epoch of the lease that the session holds. */
  epoch = 0n;
  /** Each acknowledgement that was stored, in order. */
  readonly acknowledged: Acknowledgement[] = [];
  /** How often `ReadInbound` was called. */
  reads = 0;
  readonly #messages: Inbound[] = [];
  #onAcknowledged: (() => void)[] = [];
  #lostAcknowledgements = 0;
  #onRead: { requestId: string; resolve: () => void }[] = [];
  #onNextRead: (() => void)[] = [];

  /** Resolves once a `ReadInbound` after this call has returned the message `requestId`. */
  readOf(requestId: string): Promise<void> {
    return new Promise((resolve) => this.#onRead.push({ requestId, resolve }));
  }

  /** Resolves once a `ReadInbound` that starts after this call has been answered. */
  nextRead(): Promise<void> {
    return new Promise((resolve) => this.#onNextRead.push(resolve));
  }

  /** Lose the next acknowledgement on its way: the call fails without an answer and stores nothing. */
  failNextAcknowledgement(): void {
    this.#lostAcknowledgements++;
  }

  /** Store a message, as `AppendInbound` does. */
  append(
    requestId: string,
    message: NonNullable<
      MessageInitShape<typeof InboundSchema>["message"]
    >["message"],
  ): void {
    this.#messages.push(
      create(InboundSchema, { requestId, message: { message } }),
    );
  }

  /** Resolves once the message `requestId` is acknowledged. */
  async acknowledgementOf(requestId: string): Promise<Acknowledgement> {
    for (;;) {
      const found = this.acknowledged.find(
        (acknowledgement) => acknowledgement.requestId === requestId,
      );
      if (found !== undefined) return found;
      await new Promise<void>((resolve) => this.#onAcknowledged.push(resolve));
    }
  }

  /** A client whose calls carry the lease epoch `leaseEpoch`. */
  client(
    leaseEpoch: bigint,
  ): Pick<Client<typeof SessionStore>, "readInbound" | "ackInbound"> {
    return {
      readInbound: async () => {
        this.reads++;
        for (const resolve of this.#onNextRead.splice(0)) resolve();
        const unread = this.#messages.filter(
          (message) =>
            !this.acknowledged.some(
              (acknowledgement) =>
                acknowledgement.requestId === message.requestId,
            ),
        );
        const waiting = this.#onRead;
        this.#onRead = waiting.filter(
          ({ requestId }) =>
            !unread.some((message) => message.requestId === requestId),
        );
        for (const { requestId, resolve } of waiting) {
          if (unread.some((message) => message.requestId === requestId)) {
            resolve();
          }
        }
        return create(ReadInboundResponseSchema, { messages: unread });
      },
      ackInbound: async ({ requestId, result }) => {
        if (this.#lostAcknowledgements > 0) {
          this.#lostAcknowledgements--;
          throw new ConnectError("the connection was lost", Code.Unavailable);
        }
        if (leaseEpoch !== this.epoch) {
          throw refusal(
            Code.FailedPrecondition,
            "the claim's epoch holds no lease on the session",
          );
        }
        if (requestId === undefined || result?.case === undefined) {
          throw refusal(Code.InvalidArgument, "a request id and a result");
        }
        if (
          !this.#messages.some((message) => message.requestId === requestId)
        ) {
          throw refusal(Code.NotFound, "the session has no such message");
        }
        const acknowledgement: Acknowledgement =
          result.case === "failed"
            ? {
                requestId,
                result: "failed",
                reason: result.value.reason ?? "",
              }
            : { requestId, result: "delivered" };
        const stored = this.acknowledged.find(
          (earlier) => earlier.requestId === requestId,
        );
        if (stored === undefined) {
          this.acknowledged.push(acknowledgement);
        } else if (stored.result !== acknowledgement.result) {
          throw refusal(
            Code.AlreadyExists,
            "the message was acknowledged with the other result",
          );
        }
        for (const resolve of this.#onAcknowledged.splice(0)) resolve();
        return create(AckInboundResponseSchema);
      },
    };
  }
}
