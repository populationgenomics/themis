import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { createValidator } from "@bufbuild/protovalidate";
import { Code, ConnectError } from "@connectrpc/connect";
import { AUTHORED_STATUS_METADATA } from "./calls";
import { InboundMessageSchema } from "./gen/themis/rpc/session_store_pb";
import {
  authoredCode,
  interruptMessage,
  interruptRequestId,
  isKickoffEffort,
  KICKOFF_EFFORT_LEVELS,
  KICKOFF_REQUEST_ID,
  kickoffMessage,
  steerMessage,
  steerRequestId,
  storedWithoutWakeUp,
} from "./inbound";

const authored = (code: Code) =>
  new ConnectError("the service's answer", code, {
    [AUTHORED_STATUS_METADATA]: "1",
  });

describe("an inbound message the web tier builds", () => {
  const validator = createValidator();

  test.each([
    [
      "a kickoff",
      kickoffMessage({
        text: "Classify it.",
        modelId: "model-a",
        effort: "high",
      }),
    ],
    ["a steer", steerMessage("Also check splice.")],
    ["an interrupt", interruptMessage()],
  ])("%s passes the contract's rules", (_what, message) => {
    const result = validator.validate(
      InboundMessageSchema,
      create(InboundMessageSchema, message),
    );
    expect(result.kind).toBe("valid");
  });

  test("a kickoff states the model and the effort level beside its text", () => {
    const message = create(
      InboundMessageSchema,
      kickoffMessage({
        text: "Classify it.",
        modelId: "model-b",
        effort: "max",
      }),
    );

    expect(message.message).toEqual({
      case: "kickoff",
      value: expect.objectContaining({
        text: "Classify it.",
        modelId: "model-b",
        effort: "max",
      }),
    });
  });
});

describe("an effort level of a kickoff", () => {
  test.each([...KICKOFF_EFFORT_LEVELS])("%s is one", (level) => {
    expect(isKickoffEffort(level)).toBe(true);
  });

  test.each([["off"], ["minimal"], ["ultra"], [""]])("%p is none", (level) => {
    expect(isKickoffEffort(level)).toBe(false);
  });
});

describe("the request ids of the web tier's messages", () => {
  test("differ between a kickoff, a steer and an interrupt made from one id", () => {
    const id = "3f2a1b0c-9d8e-4f7a-b6c5-d4e3f2a1b0c9";

    const ids = [
      KICKOFF_REQUEST_ID,
      steerRequestId(id),
      interruptRequestId(id),
    ];

    expect(new Set(ids).size).toBe(3);
  });

  test.each([
    ["a kickoff's", KICKOFF_REQUEST_ID],
    ["a steer's", steerRequestId("3f2a1b0c-9d8e-4f7a-b6c5-d4e3f2a1b0c9")],
    [
      "an interrupt's",
      interruptRequestId("3f2a1b0c-9d8e-4f7a-b6c5-d4e3f2a1b0c9"),
    ],
  ])(
    "%s starts with the prefix that a harness's own request ids avoid",
    (_what, id) => {
      expect(id).toStartWith("web:");
    },
  );
});

describe("the status of a failed call", () => {
  test("is the service's verdict where the status carries the service's mark", () => {
    expect(authoredCode(authored(Code.NotFound))).toBe(Code.NotFound);
  });

  test("is no verdict where the status carries no mark", () => {
    expect(
      authoredCode(new ConnectError("no route", Code.Unavailable)),
    ).toBeUndefined();
  });

  test("is no verdict for an error that is no status", () => {
    expect(authoredCode(new Error("Failed to fetch"))).toBeUndefined();
  });
});

describe("a message stored without its wake-up", () => {
  test("is what the service's own UNAVAILABLE says", () => {
    expect(storedWithoutWakeUp(authored(Code.Unavailable))).toBe(true);
  });

  test("is not what an UNAVAILABLE of the path to the service says", () => {
    expect(
      storedWithoutWakeUp(new ConnectError("no route", Code.Unavailable)),
    ).toBe(false);
  });

  test("is not what another status of the service says", () => {
    expect(storedWithoutWakeUp(authored(Code.AlreadyExists))).toBe(false);
  });
});
