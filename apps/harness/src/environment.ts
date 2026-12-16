/**
 * What the worker tells the harness through its environment
 * (`themis/services/sandbox_worker/harness_launch.py` has the table).
 */

/** The path of the Unix socket of the harness's hatch, which postern sets. */
export const HATCH_ENV = "POSTERN_HATCH";
/** The base URL of the model exit. */
export const MODEL_EXIT_URL_ENV = "THEMIS_MODEL_EXIT_URL";
/** The W3C trace context of the execution's span. Absent where the execution records no trace. */
export const TRACEPARENT_ENV = "TRACEPARENT";
/** The fraction of traces that the deployment records. */
export const TRACE_SAMPLE_RATIO_ENV = "THEMIS_TRACE_SAMPLE_RATIO";
/** The ids of the models that the deployment offers, as a JSON list, under the web tier's name for it. */
export const MODEL_IDS_ENV = "THEMIS_ANTHROPIC_AGENT_MODEL_IDS";

export type Environment = {
  readonly hatchSocket: string;
  readonly modelExitUrl: string;
  readonly traceparent: string | undefined;
  /** The text of the sample ratio, which `telemetry.sampleRatio` reads. */
  readonly traceSampleRatio: string;
  readonly modelIds: readonly string[];
};

/** A variable of the harness's environment that is missing or malformed. The message says which. */
export class MalformedEnvironment extends Error {
  constructor(message: string) {
    super(message);
    this.name = "MalformedEnvironment";
  }
}

type Variables = Readonly<Record<string, string | undefined>>;

function required(variables: Variables, name: string): string {
  const value = variables[name];
  if (value === undefined || value === "") {
    throw new MalformedEnvironment(`${name} is not set`);
  }
  return value;
}

/**
 * The ids of the models that the deployment offers: a JSON list of one or more non-blank strings,
 * none with whitespace around it and no two equal, as the web tier reads the same list. No error
 * quotes the value or an entry of it, because a model id is confidential and the message is
 * logged. A JSON parser's own message can repeat its input, so it is not passed on either.
 */
function modelIds(variables: Variables): string[] {
  let parsed: unknown;
  try {
    parsed = JSON.parse(required(variables, MODEL_IDS_ENV));
  } catch (error) {
    if (!(error instanceof SyntaxError)) throw error;
    throw new MalformedEnvironment(`${MODEL_IDS_ENV} is not JSON`);
  }
  if (!Array.isArray(parsed) || parsed.length === 0) {
    throw new MalformedEnvironment(
      `${MODEL_IDS_ENV} must be a non-empty JSON list of model ids`,
    );
  }
  const ids: string[] = [];
  for (const [index, entry] of parsed.entries()) {
    if (typeof entry !== "string" || entry.trim() === "") {
      throw new MalformedEnvironment(
        `entry ${index + 1} of ${MODEL_IDS_ENV} is not a non-blank string`,
      );
    }
    if (entry !== entry.trim()) {
      throw new MalformedEnvironment(
        `entry ${index + 1} of ${MODEL_IDS_ENV} has whitespace around the id`,
      );
    }
    const earlier = ids.indexOf(entry);
    if (earlier !== -1) {
      throw new MalformedEnvironment(
        `entries ${earlier + 1} and ${index + 1} of ${MODEL_IDS_ENV} are the same model`,
      );
    }
    ids.push(entry);
  }
  return ids;
}

/** Read the harness's environment. Throws `MalformedEnvironment` for what the worker left out. */
export function readEnvironment(variables: Variables): Environment {
  return {
    hatchSocket: required(variables, HATCH_ENV),
    modelExitUrl: required(variables, MODEL_EXIT_URL_ENV),
    traceparent: variables[TRACEPARENT_ENV] || undefined,
    traceSampleRatio: required(variables, TRACE_SAMPLE_RATIO_ENV),
    modelIds: modelIds(variables),
  };
}
