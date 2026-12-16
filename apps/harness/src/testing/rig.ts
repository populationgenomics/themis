/**
 * One session for the loop's tests: the storage package's in-memory session store, the inbound
 * messages, a `HarnessHost`, and pi-ai's faux provider in the place of the model. `start` runs the
 * harness's loop over them as a worker that took the lease would.
 */

import { create, toBinary } from "@bufbuild/protobuf";
import { BACKGROUND_CONTEXT } from "@earendil-works/chord/context";
import type {
  AssistantMessage,
  Message,
  Context as ModelContext,
} from "@earendil-works/pi-ai";
import { createModels, type Models } from "@earendil-works/pi-ai/models";
import {
  type FauxProviderHandle,
  fauxProvider,
} from "@earendil-works/pi-ai/providers/faux";
import type {
  ConversationRecord,
  DocumentAddress,
  EntryRecord,
  HarnessSettings,
  JsonObject,
  RegistryReader,
} from "@earendil-works/pi-durable";
import type { ImageProcessor } from "@earendil-works/pi-durable/tools";
import type { TelemetryContext } from "@earendil-works/pi-telemetry";
import { STORAGE_FORMAT } from "@themis/session-storage";
import { CommitRequestSchema } from "@themis/session-storage/contract";
import { FakeSessionStore } from "@themis/session-storage/testing";
import {
  documentAddressKey,
  documentReads,
  type HeldDocuments,
  replayTranscript,
} from "@themis/session-storage/transcript";
import { agentRegistry } from "../agent/registry";
import type { Skill } from "../agent/skills";
import { SCENARIO_SKILLS } from "../agent/system-text";
import { PROVIDER } from "../models";
import type { Build } from "../provenance";
import { type HatchSessionStore, type RunLoopEnd, runLoop } from "../run-loop";
import { FakeHarnessHost } from "./fake-host";
import { FakeInbound } from "./fake-inbound";

/** A model of the deployment's list, as a kickoff names it. */
export const MODEL_ID = "model-a";

/** The skills that the system text routes to, with synthetic descriptions. */
export const SKILLS: readonly Skill[] = Object.values(SCENARIO_SKILLS).map(
  (name, index) => ({
    name,
    description: `Synthetic description of ${name}.`,
    digest: `digest-${index + 1}`,
  }),
);

export const BUILD: Build = {
  imageCommit: "commit-1",
  piVersion: "1.8.0",
  skills: SKILLS,
};

/** A processor for a session whose tools return no image. */
const NO_IMAGES: ImageProcessor = {
  prepare: () => {
    throw new Error("The scenario prepares no image");
  },
};

/** One model request, as the faux provider received it. */
export type ModelRequest = {
  readonly context: ModelContext;
  /** The text of the last message that is no system message. */
  readonly lastText: string;
  /** The requested model's id. */
  readonly modelId: string;
  /** The thinking level that the request asks for. */
  readonly reasoning: string | undefined;
};

export type ModelScript = (
  request: ModelRequest,
) => AssistantMessage | Promise<AssistantMessage>;

function textOf(message: Message | undefined): string {
  if (message === undefined) return "";
  if (typeof message.content === "string") return message.content;
  return message.content
    .flatMap((block) => (block.type === "text" ? [block.text] : []))
    .join("");
}

/** The system prompt of a request: every section in effect, in the order of the prompt. */
export function systemText(context: ModelContext): string {
  const sections = new Map<string, string>();
  for (const message of context.messages) {
    if (message.role !== "system") continue;
    for (const [key, text] of Object.entries(message.sections ?? {})) {
      if (text === null) sections.delete(key);
      else sections.set(key, text);
    }
  }
  return [...sections.values()].join("\n");
}

/** The names of the tools that a request offers the model. */
export function offeredTools(context: ModelContext): string[] {
  const offered = new Set<string>();
  for (const message of context.messages) {
    if (message.role !== "system") continue;
    for (const tool of message.toolsRemoved ?? []) offered.delete(tool.name);
    for (const tool of message.toolsAdded ?? []) offered.add(tool.name);
  }
  return [...offered];
}

export type Running = {
  /** How the loop ended, or the error it failed with. */
  readonly ended: Promise<RunLoopEnd>;
  /** Tell the loop to stop, as the process's termination signal does. */
  terminate(): void;
};

export class Rig {
  readonly store = new FakeSessionStore({ replyByteBudget: 4 * 1024 * 1024 });
  readonly inbound = new FakeInbound();
  readonly host = new FakeHarnessHost();
  /** Every model request, in the order of arrival. */
  readonly requests: ModelRequest[] = [];
  /** Each line that a loop logged. */
  readonly logged: string[] = [];
  /** The size of each `Commit` request that a loop sent, as it crosses the hatch. */
  readonly commitBytes: number[] = [];
  readonly models: Models;
  readonly #faux: FauxProviderHandle;
  readonly #onCommit: (() => void)[] = [];
  #script: ModelScript = () => {
    throw new Error("The test scripted no model response");
  };

  constructor() {
    this.store.createSession();
    this.#faux = fauxProvider({
      provider: PROVIDER,
      models: [{ id: MODEL_ID }],
    });
    this.#faux.setResponses([this.#respond]);
    const models = createModels();
    models.setProvider(this.#faux.provider);
    this.models = models;
  }

  /** Answer every model request with `script`. */
  model(script: ModelScript): void {
    this.#script = script;
  }

  readonly #respond = async (
    context: ModelContext,
    options: { reasoning?: string } | undefined,
    _state: unknown,
    model: { id: string },
  ): Promise<AssistantMessage> => {
    // The provider takes one response for each request, so each request queues the next.
    this.#faux.appendResponses([this.#respond]);
    const request: ModelRequest = {
      context,
      lastText: textOf(
        context.messages.findLast((message) => message.role !== "system"),
      ),
      modelId: model.id,
      reasoning: options?.reasoning,
    };
    this.requests.push(request);
    return this.#script(request);
  };

  /**
   * One conversation as the web tier reads it: its entries, its child conversations, and the
   * current value of each document of `addresses` that exists.
   */
  async transcript(
    conversationId: number,
    addresses: readonly DocumentAddress[] = [],
  ): Promise<{
    entries: EntryRecord[];
    children: ConversationRecord[];
    documents: HeldDocuments;
    document(address: DocumentAddress): JsonObject | undefined;
  }> {
    const reply = await this.store.client({}).readTranscript({
      conversationId: BigInt(conversationId),
      documents: documentReads(addresses, new Map()),
    });
    const transcript = replayTranscript(reply, new Map());
    if (transcript.more) {
      throw new Error("The transcript did not fit one reply of the fake");
    }
    return {
      entries: [...transcript.entries],
      children: [...transcript.children],
      documents: transcript.documents,
      document: (address) =>
        transcript.documents.get(documentAddressKey(address))?.value,
    };
  }

  /** Resolves once the session store has stored a commit after this call. */
  nextCommit(): Promise<void> {
    return new Promise((resolve) => this.#onCommit.push(resolve));
  }

  /** The registry of the agent as the image holds it, over this rig's host. */
  registry(images: ImageProcessor = NO_IMAGES): RegistryReader {
    return agentRegistry(this.host.client, SKILLS, images);
  }

  /**
   * Run the harness's loop as a worker that has just taken the lease. A loop that an earlier call
   * started can write nothing from then on, as a worker that was replaced.
   */
  start(
    options: {
      readonly build?: Build;
      readonly settings?: HarnessSettings;
      readonly now?: () => number;
      readonly timerFloorMs?: number;
      readonly registry?: RegistryReader;
      readonly telemetry?: TelemetryContext;
      /** What sends the telemetry before each `Idle`. */
      readonly flushTelemetry?: () => Promise<void>;
      /** The models in the place of the faux provider's. */
      readonly models?: Models;
      /**
       * Called before each `Commit` request reaches the store, with the request's number from 1.
       * The request waits for what it returns.
       */
      readonly beforeCommit?: (number: number) => Promise<void> | undefined;
    } = {},
  ): Running {
    const options_ = options;
    let commits = 0;
    const leaseEpoch = this.store.grantLease(STORAGE_FORMAT);
    this.inbound.epoch = leaseEpoch;
    const storage = this.store.client({ leaseEpoch });
    const sessionStore: HatchSessionStore = {
      ...storage,
      ...this.inbound.client(leaseEpoch),
      commit: async (request, options) => {
        await options_.beforeCommit?.(++commits);
        this.commitBytes.push(
          toBinary(CommitRequestSchema, create(CommitRequestSchema, request))
            .byteLength,
        );
        const reply = await storage.commit(request, options);
        for (const resolve of this.#onCommit.splice(0)) resolve();
        return reply;
      },
    };
    const terminated = new AbortController();
    const ended = runLoop({
      sessionStore,
      host: this.host.client,
      models: options.models ?? this.models,
      registry: options.registry ?? this.registry(),
      build: options.build ?? BUILD,
      settings: options.settings,
      telemetry: options.telemetry,
      flushTelemetry: options.flushTelemetry,
      clock: {
        now: options.now ?? Date.now,
        setTimer: (callback, delayMs) => {
          const timer = setTimeout(callback, delayMs);
          return () => clearTimeout(timer);
        },
      },
      pollIntervalMs: 2,
      timerFloorMs: options.timerFloorMs ?? 60_000,
      terminated: terminated.signal,
      context: BACKGROUND_CONTEXT,
      log: (line) => this.logged.push(line),
    });
    return { ended, terminate: () => terminated.abort() };
  }
}
