import { expect, test } from "bun:test";
import { Code, ConnectError } from "@connectrpc/connect";
import type { Message, ToolResultMessage } from "@earendil-works/pi-ai";
import {
  fauxAssistantMessage,
  fauxToolCall,
} from "@earendil-works/pi-ai/providers/faux";
import { ROOT_CONVERSATION_ID } from "@earendil-works/pi-durable";
import { STORAGE_FORMAT, WriterReplaced } from "@themis/session-storage";
import {
  HALT_ADDRESS,
  sessionHalted,
} from "@themis/session-storage/agent-turn";
import { IdleResponse_Answer } from "./gen/themis/harness/rpc/harness_host_pb";
import { ExecutionEnding, LeaseLost, SessionEndedByFailure } from "./run-loop";
import { output, type ToolScript, textResult } from "./testing/fake-host";
import { MODEL_ID, type ModelRequest, Rig } from "./testing/rig";

const kickoff = (text: string, effort?: string, modelId = MODEL_ID) =>
  ({ case: "kickoff", value: { text, modelId, effort } }) as const;
const steer = (text: string) => ({ case: "steer", value: { text } }) as const;
const INTERRUPT = { case: "interrupt", value: {} } as const;

const LIVE = {
  kind: "pi.live",
  scope: { kind: "conversation", conversationId: ROOT_CONVERSATION_ID },
} as const;

const INBOX = {
  kind: "pi.inbox",
  scope: { kind: "conversation", conversationId: ROOT_CONVERSATION_ID },
} as const;

const shell = (command: string, id?: string) =>
  fauxToolCall("shell", { command, intent: "run it" }, { id });
const read = (path: string, id?: string) =>
  fauxToolCall("read", { file_path: path }, { id });
const edit = (path: string, from: string, to: string, id?: string) =>
  fauxToolCall(
    "edit",
    { file_path: path, old_string: from, new_string: to },
    { id },
  );
const calls = (...toolCalls: ReturnType<typeof fauxToolCall>[]) =>
  fauxAssistantMessage(toolCalls, { stopReason: "toolUse" });

/** A tool that answers `reply` once `release` resolves, and tells `cancelled` if its call is cancelled first. */
function held(
  release: Promise<void>,
  reply: ReturnType<typeof textResult>,
  cancelled?: () => void,
): ToolScript {
  return async function* (_request, signal) {
    signal?.addEventListener("abort", () => cancelled?.());
    await release;
    yield reply;
  };
}

/** The tool results of a request, each as the call it answers and its text. */
function toolResults(request: ModelRequest | undefined) {
  return (request?.context.messages ?? [])
    .filter(
      (message): message is ToolResultMessage => message.role === "toolResult",
    )
    .map((message) => ({
      callId: message.toolCallId,
      isError: message.isError,
      text: message.content
        .flatMap((block) => (block.type === "text" ? [block.text] : []))
        .join(""),
    }));
}

/** The text of each user message of a request, in the order of the conversation. */
const userTexts = (request: ModelRequest | undefined): string[] =>
  (request?.context.messages ?? [])
    .filter((message) => message.role === "user")
    .map((message) =>
      typeof message.content === "string"
        ? message.content
        : message.content
            .flatMap((block) => (block.type === "text" ? [block.text] : []))
            .join(""),
    );

/** The roles of a request's conversation, without the system messages. */
const roles = (request: ModelRequest | undefined): Message["role"][] =>
  (request?.context.messages ?? [])
    .map((message) => message.role)
    .filter((role) => role !== "system");

test("a kickoff runs through a tool call to a final answer, and the loop ends when the worker releases the lease", async () => {
  const rig = new Rig();
  rig.host.tool("shell", () => [textResult("3 submissions")]);
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) =>
    request.lastText === "Classify the variant."
      ? calls(shell("python3 clinvar.py"))
      : fauxAssistantMessage(`ClinVar has ${request.lastText}.`),
  );
  rig.inbound.append("r-1", kickoff("Classify the variant."));

  const end = await rig.start().ended;

  expect(end).toBe("released");
  expect(rig.logged).toEqual([]);
  expect(rig.inbound.acknowledged).toEqual([
    { requestId: "r-1", result: "delivered" },
  ]);
  expect(rig.host.calls.map((call) => [call.tool, call.arguments])).toEqual([
    ["shell", '{"command":"python3 clinvar.py","intent":"run it"}'],
  ]);
  expect(toolResults(rig.requests[1])).toEqual([
    { callId: expect.any(String), isError: false, text: "3 submissions" },
  ]);
  expect(rig.host.idled).toEqual([undefined]);
});

test("a kickoff's model and effort are what the root conversation asks the model with", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model(() => fauxAssistantMessage("Done."));
  rig.inbound.append("r-1", kickoff("Classify the variant.", "xhigh"));

  await rig.start().ended;

  expect(
    rig.requests.map((request) => [request.modelId, request.reasoning]),
  ).toEqual([[MODEL_ID, "xhigh"]]);
});

test("a kickoff that states no effort runs at the default level", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model(() => fauxAssistantMessage("Done."));
  rig.inbound.append("r-1", kickoff("Classify the variant."));

  await rig.start().ended;

  expect(rig.requests.map((request) => request.reasoning)).toEqual(["high"]);
});

test("the output of a running shell call is in the live state before the call returns", async () => {
  const rig = new Rig();
  const release = Promise.withResolvers<void>();
  rig.host.tool("shell", async function* () {
    yield output("scored 100 of 400\n");
    await release.promise;
    yield textResult("scored 400 of 400");
  });
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) =>
    request.lastText === "Score the variants."
      ? calls(shell("python3 score.py", "call-1"))
      : fauxAssistantMessage("Scored."),
  );
  rig.inbound.append("r-1", kickoff("Score the variants."));
  const running = rig.start({
    settings: { progress: { outputIntervalMs: 1, persistWithinMs: 1 } },
  });

  let shown: unknown;
  while (shown === undefined) {
    await rig.nextCommit();
    const live = (await rig.transcript(ROOT_CONVERSATION_ID, [LIVE])).document(
      LIVE,
    );
    const slot = (
      live?.tools as { callId: string; output?: string }[] | undefined
    )?.find((tool) => tool.callId === "call-1");
    shown = slot?.output;
  }
  release.resolve();
  await running.ended;

  expect(shown).toBe("scored 100 of 400\n");
});

test("the tool calls of one reply are open at the worker at the same time", async () => {
  const rig = new Rig();
  const release = Promise.withResolvers<void>();
  rig.host.tool("shell", held(release.promise, textResult("ran")));
  rig.host.tool("read", held(release.promise, textResult("file text")));
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) =>
    request.lastText === "Run and read."
      ? calls(shell("make", "call-1"), read("notes.md", "call-2"))
      : fauxAssistantMessage("Both are done."),
  );
  rig.inbound.append("r-1", kickoff("Run and read."));
  const running = rig.start();

  // Neither call returns before both have arrived.
  while (rig.host.calls.length < 2) await rig.host.nextCall();
  release.resolve();
  await running.ended;

  expect(toolResults(rig.requests[1])).toEqual([
    { callId: "call-1", isError: false, text: "ran" },
    { callId: "call-2", isError: false, text: "file text" },
  ]);
});

test("two edits of one file in one reply both land", async () => {
  const rig = new Rig();
  let file = "gene: unset\nscore: unset\n";
  // An edit as the worker runs it: it reads the whole file, and later writes the whole file.
  rig.host.tool("edit", async function* (request) {
    const { old_string, new_string } = JSON.parse(request.arguments);
    const read = file;
    await rig.inbound.nextRead();
    file = read.replace(old_string, new_string);
    yield textResult("edited");
  });
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) =>
    request.lastText === "Fill in the notes."
      ? calls(
          edit("notes.md", "gene: unset", "gene: BRCA2", "call-1"),
          edit("notes.md", "score: unset", "score: 0.93", "call-2"),
        )
      : fauxAssistantMessage("Filled in."),
  );
  rig.inbound.append("r-1", kickoff("Fill in the notes."));

  await rig.start().ended;

  expect(file).toBe("gene: BRCA2\nscore: 0.93\n");
});

test("a command behind a write in one reply runs after the write has ended", async () => {
  const rig = new Rig();
  let file = "";
  rig.host.tool("write", async function* (request) {
    await rig.inbound.nextRead();
    file = JSON.parse(request.arguments).content;
    yield textResult("written");
  });
  rig.host.tool("shell", function* () {
    yield textResult(file);
  });
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) =>
    request.lastText === "Write the script and run it."
      ? calls(
          fauxToolCall(
            "write",
            { file_path: "score.py", content: "print(0.93)" },
            { id: "call-1" },
          ),
          shell("cat score.py", "call-2"),
        )
      : fauxAssistantMessage("Ran."),
  );
  rig.inbound.append("r-1", kickoff("Write the script and run it."));

  await rig.start().ended;

  expect(toolResults(rig.requests[1])).toEqual([
    { callId: "call-1", isError: false, text: "written" },
    { callId: "call-2", isError: false, text: "print(0.93)" },
  ]);
});

test("a steer during a run joins the run after the current round of tools", async () => {
  const rig = new Rig();
  const release = Promise.withResolvers<void>();
  rig.host.tool("shell", held(release.promise, textResult("ran")));
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) =>
    request.lastText === "Classify the variant."
      ? calls(shell("make"))
      : fauxAssistantMessage("Classified, with the splice predictions."),
  );
  rig.inbound.append("r-1", kickoff("Classify the variant."));
  const running = rig.start();

  await rig.host.nextCall();
  rig.inbound.append("r-2", steer("Also check the splice predictions."));
  await rig.inbound.acknowledgementOf("r-2");
  release.resolve();
  await running.ended;

  // One run answered both: the second request has the tool's result and then the steer.
  expect(rig.requests).toHaveLength(2);
  expect(roles(rig.requests[1])).toEqual([
    "user",
    "assistant",
    "toolResult",
    "user",
  ]);
  expect(rig.requests[1]?.lastText).toBe("Also check the splice predictions.");
});

test("an interrupt cancels the open tool call and ends the run without another model request", async () => {
  const rig = new Rig();
  const cancelled = Promise.withResolvers<void>();
  rig.host.tool(
    "shell",
    held(new Promise(() => {}), textResult("never"), cancelled.resolve),
  );
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model(() => calls(shell("sleep 600")));
  rig.inbound.append("r-1", kickoff("Classify the variant."));
  const running = rig.start();

  await rig.host.nextCall();
  rig.inbound.append("r-2", INTERRUPT);
  await cancelled.promise;
  const end = await running.ended;

  expect(end).toBe("released");
  expect(rig.inbound.acknowledged).toEqual([
    { requestId: "r-1", result: "delivered" },
    { requestId: "r-2", result: "delivered" },
  ]);
  expect(rig.requests).toHaveLength(1);
});

test("a steer that waits behind a tool call when an interrupt arrives is answered by the run of the curator's next message", async () => {
  const rig = new Rig();
  const cancelled = Promise.withResolvers<void>();
  rig.host.tool(
    "shell",
    held(new Promise(() => {}), textResult("never"), cancelled.resolve),
  );
  // The curator's next message arrives once the interrupt has left nothing to run.
  let requestsBeforeTheNextMessage: number | undefined;
  rig.host.answerIdle(() => {
    requestsBeforeTheNextMessage = rig.requests.length;
    rig.inbound.append("r-4", steer("Go on without the build."));
    return IdleResponse_Answer.CONTINUE;
  }, IdleResponse_Answer.STOP);
  rig.model((request) =>
    request.lastText === "Classify the variant."
      ? calls(shell("sleep 600"))
      : fauxAssistantMessage(`Answer to: ${request.lastText}`),
  );
  rig.inbound.append("r-1", kickoff("Classify the variant."));
  const running = rig.start();

  await rig.host.nextCall();
  rig.inbound.append("r-2", steer("Also check the splice predictions."));
  await rig.inbound.acknowledgementOf("r-2");
  rig.inbound.append("r-3", INTERRUPT);
  await cancelled.promise;
  await running.ended;

  expect(
    requestsBeforeTheNextMessage,
    "the kept steer started no run of its own",
  ).toBe(1);
  expect(userTexts(rig.requests.at(-1))).toEqual([
    "Classify the variant.",
    "Also check the splice predictions.",
    "Go on without the build.",
  ]);
});

test("a message that arrives before the lease is released is taken up when the worker answers continue", async () => {
  const rig = new Rig();
  rig.host.answerIdle(() => {
    rig.inbound.append("r-2", steer("Check the father too."));
    return IdleResponse_Answer.CONTINUE;
  }, IdleResponse_Answer.STOP);
  rig.model((request) =>
    fauxAssistantMessage(`Answer to: ${request.lastText}`),
  );
  rig.inbound.append("r-1", kickoff("Classify the variant."));

  const end = await rig.start().ended;

  expect(end).toBe("released");
  expect(rig.requests.map((request) => request.lastText)).toEqual([
    "Classify the variant.",
    "Check the father too.",
  ]);
  expect(rig.host.idled).toEqual([undefined, undefined]);
});

test("a pause before a model request is sent again is waited out without an Idle", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model(() =>
    rig.requests.length === 1
      ? fauxAssistantMessage("", {
          stopReason: "error",
          errorMessage: "overloaded",
        })
      : fauxAssistantMessage("Classified."),
  );
  rig.inbound.append("r-1", kickoff("Classify the variant."));

  const end = await rig.start({
    settings: { retry: { baseDelayMs: 40 } },
    timerFloorMs: 60_000,
  }).ended;

  // An Idle during the pause would have been answered with the one queued stop, before the second request.
  expect(end).toBe("released");
  expect(rig.requests).toHaveLength(2);
  expect(rig.host.idled).toEqual([undefined]);
});

test("a pause whose timer fires before the harness's clock reaches its end is waited out to the end", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  let steppedBackMs = 0;
  rig.model(() => {
    if (rig.requests.length > 1) return fauxAssistantMessage("Classified.");
    // The clock steps back during the pause, after its timer was armed for the full 200 ms.
    setTimeout(() => {
      steppedBackMs = 60;
    }, 80);
    return fauxAssistantMessage("", {
      stopReason: "error",
      errorMessage: "overloaded",
    });
  });
  rig.inbound.append("r-1", kickoff("Classify the variant."));

  const end = await rig.start({
    settings: { retry: { baseDelayMs: 200 } },
    timerFloorMs: 60_000,
    now: () => Date.now() - steppedBackMs,
  }).ended;

  expect(end).toBe("released");
  expect(rig.requests).toHaveLength(2);
  expect(rig.host.idled).toEqual([undefined]);
});

test("a sleep beyond the floor ends the execution, and Idle carries when it is due", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model(() =>
    fauxAssistantMessage("", {
      stopReason: "error",
      errorMessage: "overloaded",
    }),
  );
  rig.inbound.append("r-1", kickoff("Classify the variant."));

  const end = await rig.start({
    settings: { retry: { baseDelayMs: 60_000 } },
    timerFloorMs: 10_000,
    now: () => 1_800_000_000_000,
  }).ended;

  expect(end).toBe("released");
  expect(rig.requests).toHaveLength(1);
  expect(rig.host.idled).toEqual([1_800_000_000_000 + 60_000]);
});

test.each([
  [
    "a model outside the deployment's list",
    kickoff("Classify the variant.", "high", "model-outside-the-list"),
    "This deployment's agent does not know the model that the Analysis was created with.",
  ],
  [
    "an effort level that is none of the provider's",
    kickoff("Classify the variant.", "extreme"),
    "This deployment's agent does not know the effort level that the Analysis was created with.",
  ],
] as const)(
  "a kickoff that names %s is acknowledged as failed, and nothing runs",
  async (_what, message, reason) => {
    const rig = new Rig();
    rig.host.answerIdle(IdleResponse_Answer.STOP);
    rig.inbound.append("r-1", message);

    const end = await rig.start().ended;

    expect(end).toBe("released");
    expect(rig.inbound.acknowledged).toEqual([
      { requestId: "r-1", result: "failed", reason },
    ]);
    expect(rig.requests).toEqual([]);
  },
);

test("a steer for a session without a conversation is acknowledged as failed", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.inbound.append("r-1", steer("Check the father too."));

  await rig.start().ended;

  expect(rig.inbound.acknowledged).toEqual([
    {
      requestId: "r-1",
      result: "failed",
      reason:
        "The Analysis has no conversation that this message could join: its first message did not start one.",
    },
  ]);
});

test("a message whose acknowledgement did not arrive is handed to Pi once", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model(() => fauxAssistantMessage("Classified."));
  rig.inbound.append("r-1", kickoff("Classify the variant."));
  rig.inbound.failNextAcknowledgement();

  await rig.start().ended;

  expect(rig.inbound.acknowledged).toEqual([
    { requestId: "r-1", result: "delivered" },
  ]);
  const root = await rig.transcript(ROOT_CONVERSATION_ID);
  expect(root.entries.filter((entry) => entry.kind === "pi.user")).toHaveLength(
    1,
  );
  expect(rig.requests).toHaveLength(1);
});

test("a harness whose lease another worker took before it acknowledged a message fails the loop as a lost lease", async () => {
  const rig = new Rig();
  rig.inbound.append("r-1", steer("Check the father too."));
  const read = rig.inbound.readOf("r-1");
  const replaced = rig.start();
  await read;

  rig.inbound.epoch = rig.store.grantLease(STORAGE_FORMAT);
  const failure = await replaced.ended.catch((error: unknown) => error);

  expect(failure).toBeInstanceOf(LeaseLost);
});

test("a message that is stored as acknowledged with the other result is logged, and the message behind it is delivered", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model(() => fauxAssistantMessage("Classified."));
  // The harness acknowledges a steer for a session without a conversation as failed.
  rig.inbound.append("r-1", steer("Check the father too."));
  rig.inbound.append("r-2", kickoff("Classify the variant."));
  const read = rig.inbound.readOf("r-1");
  const running = rig.start();
  await read;

  await rig.inbound
    .client(rig.inbound.epoch)
    .ackInbound({ requestId: "r-1", result: { case: "delivered", value: {} } });
  const end = await running.ended;

  expect(end).toBe("released");
  expect(rig.inbound.acknowledged).toEqual([
    { requestId: "r-1", result: "delivered" },
    { requestId: "r-2", result: "delivered" },
  ]);
  expect(rig.logged.filter((line) => line.includes("r-1"))).toHaveLength(1);
});

test("the harness that follows a crash runs the reading tools again and reports the command as interrupted", async () => {
  const rig = new Rig();
  rig.host.tool("shell", async function* () {
    yield output("applied 2 of 5\n");
    await new Promise(() => {});
  });
  for (const tool of ["read", "glob", "grep"]) {
    rig.host.tool(tool, held(new Promise(() => {}), textResult("never")));
  }
  rig.model((request) =>
    request.lastText === "Work on the files."
      ? calls(
          shell("./apply.sh", "shell-1"),
          read("notes.md", "read-1"),
          fauxToolCall("glob", { pattern: "*.md" }, { id: "glob-1" }),
          fauxToolCall("grep", { pattern: "PVS1" }, { id: "grep-1" }),
        )
      : fauxAssistantMessage("Recovered."),
  );
  rig.inbound.append("r-1", kickoff("Work on the files."));
  const crashed = rig.start({
    settings: { progress: { outputIntervalMs: 1, persistWithinMs: 1 } },
  });
  let stored: unknown;
  while (stored === undefined || rig.host.calls.length < 4) {
    await rig.nextCommit();
    const live = (await rig.transcript(ROOT_CONVERSATION_ID, [LIVE])).document(
      LIVE,
    );
    stored = (live?.tools as { output?: string }[] | undefined)?.find(
      (tool) => tool.output !== undefined,
    );
  }

  // The next worker takes the lease, so the first harness can write nothing more: what it left is
  // what a process that died leaves.
  for (const tool of ["shell", "read", "glob", "grep"]) {
    rig.host.tool(tool, () => [textResult(`second ${tool}`)]);
  }
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const following = rig.start();
  crashed.terminate();
  await crashed.ended.catch(() => {});
  await following.ended;

  expect(
    rig.host.calls
      .slice(4)
      .map((call) => call.tool)
      .sort(),
  ).toEqual(["glob", "grep", "read"]);
  const results = new Map(
    toolResults(rig.requests.at(-1)).map((result) => [result.callId, result]),
  );
  expect(results.get("read-1")).toMatchObject({
    isError: false,
    text: "second read",
  });
  expect(results.get("glob-1")).toMatchObject({
    isError: false,
    text: "second glob",
  });
  expect(results.get("grep-1")).toMatchObject({
    isError: false,
    text: "second grep",
  });
  expect(results.get("shell-1")).toMatchObject({ isError: true });
  expect(results.get("shell-1")?.text).toContain("interrupted");
  // What the command had printed before the crash is in the result that the model reads.
  expect(results.get("shell-1")?.text).toContain("applied 2 of 5");
});

test.each([
  ["write", { file_path: "a.md", content: "a" }],
  ["edit", { file_path: "a.md", old_string: "a", new_string: "b" }],
] as const)(
  "the harness that follows a crash during a call of %s reports the call as interrupted and does not run it again",
  async (tool, args) => {
    const rig = new Rig();
    rig.host.tool(tool, held(new Promise(() => {}), textResult("never")));
    rig.model((request) =>
      request.lastText === "Work on the file."
        ? calls(fauxToolCall(tool, args, { id: "call-1" }))
        : fauxAssistantMessage("Recovered."),
    );
    rig.inbound.append("r-1", kickoff("Work on the file."));
    const crashed = rig.start();
    await rig.host.nextCall();

    rig.host.tool(tool, () => [textResult(`second ${tool}`)]);
    rig.host.answerIdle(IdleResponse_Answer.STOP);
    const following = rig.start();
    crashed.terminate();
    await crashed.ended.catch(() => {});
    await following.ended;

    expect(rig.host.calls).toHaveLength(1);
    const [result] = toolResults(rig.requests.at(-1));
    expect(result).toMatchObject({ callId: "call-1", isError: true });
    expect(result?.text).toContain("interrupted");
  },
);

test("a harness whose lease another worker took fails at its next write, with the session store's refusal", async () => {
  const rig = new Rig();
  const release = Promise.withResolvers<void>();
  rig.host.tool("shell", held(release.promise, textResult("ran")));
  rig.model(() => calls(shell("make")));
  rig.inbound.append("r-1", kickoff("Classify the variant."));
  const replaced = rig.start();
  await rig.host.nextCall();

  rig.store.grantLease(STORAGE_FORMAT);
  release.resolve();
  const failure = await replaced.ended.catch((error: unknown) => error);

  const chain: unknown[] = [];
  for (let cause = failure; cause instanceof Error; cause = cause.cause) {
    chain.push(cause);
  }
  expect(chain.some((cause) => cause instanceof WriterReplaced)).toBe(true);
});

test("a harness that is told to stop and cannot store its close fails, and does not end as stopped", async () => {
  const rig = new Rig();
  rig.host.tool("shell", held(new Promise(() => {}), textResult("never")));
  rig.model(() => calls(shell("sleep 600")));
  rig.inbound.append("r-1", kickoff("Classify the variant."));
  const replaced = rig.start();
  await rig.host.nextCall();

  rig.store.grantLease(STORAGE_FORMAT);
  replaced.terminate();
  const failure = await replaced.ended.catch((error: unknown) => error);

  expect(failure).toBeInstanceOf(SessionEndedByFailure);
});

test("a termination during a tool call cancels the call and ends the loop without an Idle", async () => {
  const rig = new Rig();
  const cancelled = Promise.withResolvers<void>();
  rig.host.tool(
    "shell",
    held(new Promise(() => {}), textResult("never"), cancelled.resolve),
  );
  rig.model(() => calls(shell("sleep 600")));
  rig.inbound.append("r-1", kickoff("Classify the variant."));
  const running = rig.start();
  await rig.host.nextCall();

  running.terminate();
  const end = await running.ended;
  await cancelled.promise;

  expect(end).toBe("terminated");
  expect(rig.host.idled).toEqual([]);
});

test("an Idle that finds a tool call still open at the worker is asked again", async () => {
  const rig = new Rig();
  rig.host.answerIdle(
    new ConnectError("a tool call is still open", Code.Aborted),
    IdleResponse_Answer.STOP,
  );
  rig.model(() => fauxAssistantMessage("Classified."));
  rig.inbound.append("r-1", kickoff("Classify the variant."));

  const end = await rig.start().ended;

  expect(end).toBe("released");
  expect(rig.host.idled).toEqual([undefined, undefined]);
});

test("an Idle that the worker answers without the lease fails the loop as a lost lease", async () => {
  const rig = new Rig();
  rig.host.answerIdle(
    new ConnectError(
      "the worker no longer holds the lease",
      Code.FailedPrecondition,
    ),
  );
  rig.model(() => fauxAssistantMessage("Classified."));
  rig.inbound.append("r-1", kickoff("Classify the variant."));

  const failure = await rig.start().ended.catch((error: unknown) => error);

  expect(failure).toBeInstanceOf(LeaseLost);
});

test("an Idle that the worker answers while its execution is ending fails the loop as an ending execution, with nothing left to store", async () => {
  const rig = new Rig();
  rig.host.answerIdle(
    new ConnectError(
      "the execution is ending without a release of the lease",
      Code.Unavailable,
    ),
  );
  rig.model(() => fauxAssistantMessage("Classified."));
  rig.inbound.append("r-1", kickoff("Classify the variant."));

  const failure = await rig.start().ended.catch((error: unknown) => error);

  expect(failure).toBeInstanceOf(ExecutionEnding);
  expect(rig.host.idled).toEqual([undefined]);
  const root = await rig.transcript(ROOT_CONVERSATION_ID);
  expect(root.entries.at(-1)?.kind).toBe("pi.assistant");
});

test("a steer that waits behind a run which fails starts a run of its own", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const steered = Promise.withResolvers<void>();
  rig.model(async (request) => {
    if (request.lastText !== "Classify the variant.") {
      return fauxAssistantMessage("Classified, with the splice predictions.");
    }
    await steered.promise;
    return fauxAssistantMessage("", {
      stopReason: "error",
      errorMessage: "overloaded",
    });
  });
  rig.inbound.append("r-1", kickoff("Classify the variant."));
  const running = rig.start({ settings: { retry: { enabled: false } } });

  await rig.inbound.acknowledgementOf("r-1");
  rig.inbound.append("r-2", steer("Also check the splice predictions."));
  await rig.inbound.acknowledgementOf("r-2");
  steered.resolve();
  await running.ended;

  expect(rig.requests.map((request) => request.lastText)).toEqual([
    "Classify the variant.",
    "Also check the splice predictions.",
  ]);
  const root = await rig.transcript(ROOT_CONVERSATION_ID);
  expect(root.entries.at(-1)?.kind).toBe("pi.assistant");
  expect(JSON.stringify(root.entries.at(-1)?.model)).toContain(
    "Classified, with the splice predictions.",
  );
});

test("a steer that waits behind a run which the agent loop faults starts a run of its own", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  const steered = Promise.withResolvers<void>();
  rig.model(async (request) => {
    if (request.lastText !== "Classify the variant.") {
      return fauxAssistantMessage("Classified, with the splice predictions.");
    }
    await steered.promise;
    // A number that is no JSON, which the agent loop cannot store: the run's task throws.
    return calls(
      fauxToolCall("shell", {
        command: "make",
        intent: "build",
        timeout_s: Number.NaN,
      }),
    );
  });
  rig.inbound.append("r-1", kickoff("Classify the variant."));
  const running = rig.start();

  await rig.inbound.acknowledgementOf("r-1");
  rig.inbound.append("r-2", steer("Also check the splice predictions."));
  await rig.inbound.acknowledgementOf("r-2");
  steered.resolve();
  await running.ended;

  expect(rig.requests.map((request) => request.lastText)).toEqual([
    "Classify the variant.",
    "Also check the splice predictions.",
  ]);
  const root = await rig.transcript(ROOT_CONVERSATION_ID);
  expect(JSON.stringify(root.entries.at(-1)?.model)).toContain(
    "Classified, with the splice predictions.",
  );
});

test("a steer that waits behind a run which the agent loop faults starts no run once an interrupt has arrived", async () => {
  const rig = new Rig();
  // The curator's next message arrives once the interrupt has left nothing to run.
  let requestsBeforeTheNextMessage: number | undefined;
  rig.host.answerIdle(() => {
    requestsBeforeTheNextMessage = rig.requests.length;
    rig.inbound.append("r-4", steer("Go on without the build."));
    return IdleResponse_Answer.CONTINUE;
  }, IdleResponse_Answer.STOP);
  const steered = Promise.withResolvers<void>();
  rig.model(async (request) => {
    if (request.lastText !== "Classify the variant.") {
      return fauxAssistantMessage(`Answer to: ${request.lastText}`);
    }
    await steered.promise;
    // The interrupt is stored as the reply arrives that faults the run's task.
    rig.inbound.append("r-3", INTERRUPT);
    return calls(
      fauxToolCall("shell", {
        command: "make",
        intent: "build",
        timeout_s: Number.NaN,
      }),
    );
  });
  rig.inbound.append("r-1", kickoff("Classify the variant."));
  const running = rig.start();

  await rig.inbound.acknowledgementOf("r-1");
  rig.inbound.append("r-2", steer("Also check the splice predictions."));
  await rig.inbound.acknowledgementOf("r-2");
  steered.resolve();
  await running.ended;

  expect(
    requestsBeforeTheNextMessage,
    "the kept steer started no run of its own",
  ).toBe(1);
  expect(userTexts(rig.requests.at(-1))).toEqual([
    "Classify the variant.",
    "Also check the splice predictions.",
    "Go on without the build.",
  ]);
});

/** Whether an interrupt halts the session, as a reader of its storage finds it. */
const halted = async (rig: Rig): Promise<boolean> =>
  sessionHalted(
    (await rig.transcript(ROOT_CONVERSATION_ID, [HALT_ADDRESS])).documents,
  );

test("an interrupt that finds a run going leaves the session halted for a reader of its storage, until a steer has reached the agent", async () => {
  const rig = new Rig();
  rig.host.tool("shell", held(new Promise(() => {}), textResult("never")));
  let afterTheInterrupt: Promise<boolean> | undefined;
  // The curator's next message arrives once the interrupt has left nothing to run.
  rig.host.answerIdle(() => {
    afterTheInterrupt = halted(rig);
    rig.inbound.append("r-3", steer("Go on without the build."));
    return IdleResponse_Answer.CONTINUE;
  }, IdleResponse_Answer.STOP);
  rig.model((request) =>
    request.lastText === "Classify the variant."
      ? calls(shell("sleep 600"))
      : fauxAssistantMessage(`Answer to: ${request.lastText}`),
  );
  rig.inbound.append("r-1", kickoff("Classify the variant."));
  const running = rig.start();

  await rig.host.nextCall();
  rig.inbound.append("r-2", INTERRUPT);
  await running.ended;

  expect(await afterTheInterrupt).toBe(true);
  expect(await halted(rig)).toBe(false);
});

test("an interrupt that finds the turn answered and nothing left does not halt the session", async () => {
  const rig = new Rig();
  let afterTheInterrupt: Promise<boolean> | undefined;
  rig.host.answerIdle(
    () => {
      rig.inbound.append("r-2", INTERRUPT);
      return IdleResponse_Answer.CONTINUE;
    },
    () => {
      afterTheInterrupt = halted(rig);
      return IdleResponse_Answer.STOP;
    },
  );
  rig.model(() => fauxAssistantMessage("Classified."));
  rig.inbound.append("r-1", kickoff("Classify the variant."));

  await rig.start().ended;

  expect(
    rig.inbound.acknowledged,
    "the harness applied the interrupt",
  ).toContainEqual({ requestId: "r-2", result: "delivered" });
  expect(await afterTheInterrupt).toBe(false);
});

test("the harness that follows one which died after an interrupt starts no run for the steer that waits behind the faulted run", async () => {
  const rig = new Rig();
  rig.host.answerIdle(
    new ConnectError("the execution is ending", Code.Unavailable),
    IdleResponse_Answer.STOP,
  );
  const steered = Promise.withResolvers<void>();
  rig.model(async () => {
    await steered.promise;
    // The interrupt is stored as the reply arrives that faults the run's task.
    rig.inbound.append("r-3", INTERRUPT);
    return calls(
      fauxToolCall("shell", {
        command: "make",
        intent: "build",
        timeout_s: Number.NaN,
      }),
    );
  });
  rig.inbound.append("r-1", kickoff("Classify the variant."));
  const died = rig.start();
  await rig.inbound.acknowledgementOf("r-1");
  rig.inbound.append("r-2", steer("Also check the splice predictions."));
  await rig.inbound.acknowledgementOf("r-2");
  steered.resolve();
  await died.ended.catch(() => {});
  const left = await rig.transcript(ROOT_CONVERSATION_ID, [LIVE, INBOX]);
  expect(
    left.document(LIVE),
    "the first harness left a run that the agent loop faulted",
  ).toMatchObject({ runFailure: { reason: "faulted" } });
  expect(
    left.document(INBOX)?.items,
    "the first harness left the steer queued behind that run",
  ).toHaveLength(1);
  expect(rig.inbound.acknowledged.map(({ requestId }) => requestId)).toEqual([
    "r-1",
    "r-2",
    "r-3",
  ]);

  const end = await rig.start().ended;

  expect(end).toBe("released");
  expect(rig.requests).toHaveLength(1);
});

test("the harness that follows one which died after an interrupt continues behind a faulted run again once a steer has reached the agent", async () => {
  const rig = new Rig();
  rig.host.answerIdle(
    new ConnectError("the execution is ending", Code.Unavailable),
    IdleResponse_Answer.STOP,
  );
  const faulting = () =>
    calls(
      fauxToolCall("shell", {
        command: "make",
        intent: "build",
        timeout_s: Number.NaN,
      }),
    );
  const steered = Promise.withResolvers<void>();
  rig.model(async (request) => {
    if (request.lastText === "Classify the variant.") {
      await steered.promise;
      // The interrupt is stored as the reply arrives that faults the run's task.
      rig.inbound.append("r-3", INTERRUPT);
      return faulting();
    }
    if (request.lastText === "Go on without the build.") {
      // A steer joins the queue of the run that this reply faults.
      rig.inbound.append("r-5", steer("And the segregation data."));
      await rig.inbound.acknowledgementOf("r-5");
      return faulting();
    }
    return fauxAssistantMessage("Classified.");
  });
  rig.inbound.append("r-1", kickoff("Classify the variant."));
  const died = rig.start();
  await rig.inbound.acknowledgementOf("r-1");
  rig.inbound.append("r-2", steer("Also check the splice predictions."));
  await rig.inbound.acknowledgementOf("r-2");
  steered.resolve();
  await died.ended.catch(() => {});
  expect(
    rig.inbound.acknowledged.map(({ requestId }) => requestId),
    "the first harness applied the interrupt",
  ).toEqual(["r-1", "r-2", "r-3"]);

  rig.inbound.append("r-4", steer("Go on without the build."));
  await rig.start().ended;

  expect(rig.requests.at(-1)?.lastText).toBe("And the segregation data.");
});

test("an interrupt whose acknowledgement did not arrive is not applied again behind the steer that followed it", async () => {
  const rig = new Rig();
  // The two messages arrive together once the kickoff's run has ended.
  rig.host.answerIdle(() => {
    rig.inbound.append("r-2", INTERRUPT);
    rig.inbound.append("r-3", steer("Go on with the segregation data."));
    rig.inbound.failNextAcknowledgement();
    return IdleResponse_Answer.CONTINUE;
  }, IdleResponse_Answer.STOP);
  rig.model(async (request) => {
    if (request.lastText === "Classify the variant.") {
      return fauxAssistantMessage("Classified.");
    }
    // The steer's run is still going when the loop has read the inbound messages twice more.
    await rig.inbound.acknowledgementOf("r-3");
    await rig.inbound.nextRead();
    await rig.inbound.nextRead();
    return fauxAssistantMessage("Taken up.");
  });
  rig.inbound.append("r-1", kickoff("Classify the variant."));

  await rig.start().ended;

  expect(rig.inbound.acknowledged.map(({ requestId }) => requestId)).toEqual([
    "r-1",
    "r-2",
    "r-3",
  ]);
  const root = await rig.transcript(ROOT_CONVERSATION_ID);
  expect(JSON.stringify(root.entries.at(-1)?.model)).toContain("Taken up.");
});

test("a message of a kind that the harness does not know is acknowledged as failed, and the message behind it is delivered", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model(() => fauxAssistantMessage("Classified."));
  rig.inbound.append("r-1", { case: undefined });
  rig.inbound.append("r-2", kickoff("Classify the variant."));

  await rig.start().ended;

  expect(rig.inbound.acknowledged).toEqual([
    {
      requestId: "r-1",
      result: "failed",
      reason: "This deployment's agent does not know this kind of message.",
    },
    { requestId: "r-2", result: "delivered" },
  ]);
});

test("telemetry that cannot be sent does not keep the loop from reporting that nothing is left to run", async () => {
  const rig = new Rig();
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model(() => fauxAssistantMessage("Classified."));
  rig.inbound.append("r-1", kickoff("Classify the variant."));

  const end = await rig.start({
    flushTelemetry: () => Promise.reject(new Error("the export failed")),
  }).ended;

  expect(end).toBe("released");
  expect(rig.host.idled).toEqual([undefined]);
});

test("a tool call that six terminations cut off runs in the seventh harness, since a close counts no restart", async () => {
  const rig = new Rig();
  rig.host.tool("read", held(new Promise(() => {}), textResult("never")));
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  rig.model((request) =>
    request.lastText === "Classify the variant."
      ? calls(read("notes.md", "read-1"))
      : fauxAssistantMessage("Classified."),
  );
  rig.inbound.append("r-1", kickoff("Classify the variant."));
  // One more than the five cut-offs in a row at which Pi ends a task.
  for (let stopped = 0; stopped < 6; stopped++) {
    const running = rig.start();
    await rig.host.nextCall();
    running.terminate();
    expect(await running.ended).toBe("terminated");
  }

  rig.host.tool("read", () => [textResult("the notes")]);
  await rig.start().ended;

  expect(toolResults(rig.requests.at(-1))).toEqual([
    { callId: "read-1", isError: false, text: "the notes" },
  ]);
});
