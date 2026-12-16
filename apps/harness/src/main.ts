/**
 * The harness's process: it reads what the worker told it, builds the agent, and runs the loop
 * until the worker has released the lease (docs/design/agent-harness.md §"The launch").
 *
 * The process ends with status 0 once the worker has answered `Idle` that the lease is released.
 * Every other end is a failure with a status of its own and one last line on stderr that says
 * which.
 */

import { BACKGROUND_CONTEXT } from "@earendil-works/chord/context";
import { SessionFailed } from "@earendil-works/pi-durable";
import {
  SessionStoreUnreachable,
  WriterReplaced,
} from "@themis/session-storage";
import { imageProcessor } from "./agent/images";
import { AGENT_TOOL_NAMES, agentRegistry } from "./agent/registry";
import { MalformedEnvironment, readEnvironment } from "./environment";
import { openHatch } from "./hatch";
import { modelExitModels, UnknownModel } from "./models";
import type { Build } from "./provenance";
import {
  ExecutionEnding,
  LeaseLost,
  POLL_INTERVAL_MS,
  runLoop,
  SessionEndedByFailure,
  TIMER_FLOOR_MS,
} from "./run-loop";
import { hatchTelemetry, sampleRatio } from "./telemetry";

/** The statuses that the harness's process ends with. */
export const EXIT = {
  /** The worker released the lease. */
  released: 0,
  /** An error that is none of the others. */
  failed: 1,
  /** The environment or the deployment's list of models is not usable. */
  misconfigured: 2,
  /** Pi's storage failed: the session store gave no answer, or refused a write. */
  storageFailed: 3,
  /** Another worker holds the writer lease. */
  leaseLost: 4,
  /** The worker is ending the execution without a release of the lease. The session is closed. */
  executionEnding: 5,
  /** The process was told to stop, and closed Pi. The status of a process that SIGTERM ended. */
  terminated: 143,
} as const;

/**
 * How the last line begins that a harness writes when it cannot start on what the worker told it
 * (`EXIT.misconfigured`). The rest of the line is the reason. The worker reads it there and
 * records it as the reason of a failed start, which the workbench shows to the curator
 * (`CANNOT_START_PREFIX` in `themis/services/sandbox_worker/harness_launch.py`).
 */
export const CANNOT_START = "harness: cannot start: ";

/** The option with which the build checks an executable in the root file system it assembled. */
export const SELF_CHECK = "--self-check";

/** A 1 by 1 PNG, for the check that the image processor's WebAssembly runs. */
const PIXEL = Uint8Array.from(
  atob(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=",
  ),
  (character) => character.charCodeAt(0),
);

function causes(error: unknown): unknown[] {
  const chain: unknown[] = [];
  for (
    let current = error;
    current !== undefined && current !== null && !chain.includes(current);
    current = current instanceof Error ? current.cause : undefined
  ) {
    chain.push(current);
  }
  return chain;
}

function describe(error: unknown): string {
  return causes(error)
    .map((cause) =>
      cause instanceof Error
        ? `${cause.name}: ${cause.message}`
        : String(cause),
    )
    .join(" <- ");
}

/** The status and the log line of a loop that failed with `error`. */
export function failure(error: unknown): { status: number; line: string } {
  const chain = causes(error);
  if (
    chain.some(
      (cause) => cause instanceof WriterReplaced || cause instanceof LeaseLost,
    )
  ) {
    return {
      status: EXIT.leaseLost,
      line: `harness: the writer lease is lost, another worker holds the session: ${describe(error)}`,
    };
  }
  if (chain.some((cause) => cause instanceof ExecutionEnding)) {
    return {
      status: EXIT.executionEnding,
      line: `harness: the worker is ending the execution without a release of the lease, and the session is closed: ${describe(error)}`,
    };
  }
  if (
    chain.some(
      (cause) =>
        cause instanceof SessionStoreUnreachable ||
        cause instanceof SessionEndedByFailure ||
        cause instanceof SessionFailed,
    )
  ) {
    return {
      status: EXIT.storageFailed,
      line: `harness: the session storage failed: ${describe(error)}`,
    };
  }
  const unusable = chain.find(
    (cause) =>
      cause instanceof MalformedEnvironment || cause instanceof UnknownModel,
  );
  if (unusable !== undefined) {
    // The error's own message and nothing around it: the worker records the line's rest as it is.
    return {
      status: EXIT.misconfigured,
      line: `${CANNOT_START}${unusable.message}`,
    };
  }
  return { status: EXIT.failed, line: `harness: failed: ${describe(error)}` };
}

/** Load what the executable embeds and needs at run time, without a hatch. */
async function selfCheck(build: Build): Promise<void> {
  const images = await imageProcessor();
  const prepared = await images.prepare(PIXEL, "image/png", {
    maxWidth: 16,
    maxHeight: 16,
    maxBytes: 1024,
  });
  if (prepared === undefined) {
    throw new Error("The image processor prepared no image");
  }
  const noHost = openHatch("/nonexistent").host;
  agentRegistry(noHost, build.skills, images);
}

/**
 * Run the harness.
 *
 * Args:
 *   build: What the executable was built from.
 *   variables: The process's environment.
 *   argv: The process's arguments, which are none when the worker launches it.
 *   log: Writes one line to the job's log.
 *
 * Returns:
 *   The status to exit with.
 */
export async function main(
  build: Build,
  variables: Readonly<Record<string, string | undefined>>,
  argv: readonly string[],
  log: (line: string) => void,
): Promise<number> {
  try {
    if (argv.length === 1 && argv[0] === SELF_CHECK) {
      await selfCheck(build);
      log(
        `harness: self-check passed (image ${build.imageCommit}, pi ${build.piVersion}, ${build.skills.length} skills)`,
      );
      return EXIT.released;
    }
    if (argv.length > 0) {
      throw new MalformedEnvironment(
        `the harness takes no argument, got ${argv.length}`,
      );
    }
    const environment = readEnvironment(variables);
    const ratio = sampleRatio(environment.traceSampleRatio);
    const models = modelExitModels(
      environment.modelIds,
      environment.modelExitUrl,
    );
    const hatch = openHatch(environment.hatchSocket);
    const telemetry = hatchTelemetry(
      hatch.host,
      ratio,
      environment.traceparent,
      AGENT_TOOL_NAMES,
    );
    const registry = agentRegistry(
      hatch.host,
      build.skills,
      await imageProcessor(),
    );
    const terminated = new AbortController();
    // The handlers stay, so a second signal does not end the process while it closes Pi.
    for (const signal of ["SIGTERM", "SIGINT"] as const) {
      process.on(signal, () => terminated.abort());
    }
    log(`harness: started (image ${build.imageCommit}, pi ${build.piVersion})`);
    const end = await runLoop({
      sessionStore: hatch.sessionStore,
      host: hatch.host,
      models,
      registry,
      build,
      telemetry: telemetry.context,
      flushTelemetry: telemetry.flush,
      clock: {
        now: Date.now,
        setTimer: (callback, delayMs) => {
          const timer = setTimeout(callback, delayMs);
          return () => clearTimeout(timer);
        },
      },
      pollIntervalMs: POLL_INTERVAL_MS,
      timerFloorMs: TIMER_FLOOR_MS,
      terminated: terminated.signal,
      context: BACKGROUND_CONTEXT,
      log: (line) => log(`harness: ${line}`),
    });
    if (end === "terminated") {
      log("harness: told to stop, and closed the session");
      return EXIT.terminated;
    }
    log("harness: the lease is released");
    return EXIT.released;
  } catch (error) {
    const { status, line } = failure(error);
    log(line);
    return status;
  }
}
