/**
 * The harness's telemetry: Pi's telemetry interface on the OpenTelemetry SDK, exported through the
 * hatch (docs/design/agent-harness.md §Telemetry).
 *
 * The harness has no network, so the SDK's exporters send each OTLP export request to the worker
 * with `HarnessHost.ExportTelemetry`. The worker replaces the request's resource with its own and
 * sends it on. Pi records spans for inputs, for the phases of each task and for model requests, and
 * metrics of counts and durations. Neither holds content, with two exceptions that are closed here.
 * Pi records the name of a tool call as the model wrote it, also where the agent has no tool of
 * that name. Such a name is free text of the model's, so it is replaced before it is recorded. Pi
 * also gives a failed span its error's message, which can quote a reply of the model, so a span
 * records the error's type and not its message.
 *
 * A trace is recorded whole or not at all. Every Themis process decides from the trace id by the
 * same rule at the same ratio (`themis/telemetry/tracing.py`), which `TraceIdRatioSampler` is.
 */

import type {
  SpanAttributes,
  SpanLink,
  SpanOptions,
  SpanStatus,
  TelemetryCarrier,
  TelemetryContext,
  TelemetryMetrics,
  TelemetryPropagation,
  TelemetrySpan,
} from "@earendil-works/pi-telemetry";
import {
  type Attributes,
  type AttributeValue,
  type Context as OtelContext,
  ROOT_CONTEXT,
  type Span,
  type SpanContext,
  SpanStatusCode,
  type Tracer,
  trace,
} from "@opentelemetry/api";
import {
  type ExportResult,
  ExportResultCode,
  W3CTraceContextPropagator,
} from "@opentelemetry/core";
import {
  ProtobufMetricsSerializer,
  ProtobufTraceSerializer,
} from "@opentelemetry/otlp-transformer";
import { resourceFromAttributes } from "@opentelemetry/resources";
import {
  AggregationTemporality,
  MeterProvider,
  PeriodicExportingMetricReader,
  type PushMetricExporter,
  type ResourceMetrics,
} from "@opentelemetry/sdk-metrics";
import {
  BasicTracerProvider,
  BatchSpanProcessor,
  type ReadableSpan,
  type Sampler,
  SamplingDecision,
  type SamplingResult,
  type SpanExporter,
  type SpanProcessor,
} from "@opentelemetry/sdk-trace-base";
import type { HarnessHostClient } from "./agent/tools";

/** The name the harness's spans and metrics are recorded under until the worker sets its own. */
const SERVICE_NAME = "themis-harness";
const INSTRUMENTATION = "themis-harness";
/** The attribute that holds the name of the error a span ended with, as OpenTelemetry names it. */
export const ERROR_TYPE = "error.type";
/** How often the metrics of a running harness are exported. Each `Idle` exports what is left. */
const METRIC_EXPORT_INTERVAL_MS = 60_000;

const TWO_TO_THE_64 = 2 ** 64;
const DECIMAL = /^\s*[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?\s*$/i;

/** `x` rounded to an integer with ties to even, as Python's `round` does. `x` is a non-negative double. */
function roundHalfEven(x: number): bigint {
  const floor = Math.floor(x);
  const fraction = x - floor;
  if (fraction < 0.5) return BigInt(floor);
  if (fraction > 0.5) return BigInt(floor + 1);
  return BigInt(floor % 2 === 0 ? floor : floor + 1);
}

/**
 * Records a trace when the low 64 bits of its id fall under the ratio times 2^64, which is the rule
 * of the Python SDK's `TraceIdRatioBased` and of the web server's sampler
 * (`apps/web/src/server/tracing/sampler.ts`). It reads the trace id alone.
 */
export class TraceIdRatioSampler implements Sampler {
  readonly #bound: bigint;
  readonly #ratio: number;

  constructor(ratio: number) {
    if (!(Number.isFinite(ratio) && ratio >= 0 && ratio <= 1)) {
      throw new Error(`A sample ratio is from 0 to 1, got ${ratio}`);
    }
    this.#ratio = ratio;
    // `ratio * 2^64` is exact: scaling a double by a power of two loses nothing.
    this.#bound = roundHalfEven(ratio * TWO_TO_THE_64);
  }

  shouldSample(context: OtelContext, traceId: string): SamplingResult {
    const low = BigInt(`0x${traceId.slice(16)}`);
    return {
      decision:
        low < this.#bound
          ? SamplingDecision.RECORD_AND_SAMPLED
          : SamplingDecision.NOT_RECORD,
      traceState: trace.getSpanContext(context)?.traceState,
    };
  }

  toString(): string {
    return `TraceIdRatioSampler{${this.#ratio}}`;
  }
}

/**
 * The fraction of traces to record, from the text of `THEMIS_TRACE_SAMPLE_RATIO`: a decimal number
 * from 0 to 1, as Python's `float` reads it in the worker.
 */
export function sampleRatio(raw: string): number {
  const ratio = DECIMAL.test(raw) ? Number(raw) : Number.NaN;
  if (!(Number.isFinite(ratio) && ratio >= 0 && ratio <= 1)) {
    throw new Error(
      `The trace sample ratio is a number from 0 to 1, got ${JSON.stringify(raw)}`,
    );
  }
  return ratio;
}

function settledBy(
  call: Promise<unknown>,
  resultCallback: (result: ExportResult) => void,
): void {
  call.then(
    () => resultCallback({ code: ExportResultCode.SUCCESS }),
    (error: unknown) =>
      resultCallback({
        code: ExportResultCode.FAILED,
        error: error instanceof Error ? error : new Error(String(error)),
      }),
  );
}

/** Sends each batch of spans to the worker as one OTLP trace export request. */
export class HatchSpanExporter implements SpanExporter {
  readonly #host: HarnessHostClient;

  constructor(host: HarnessHostClient) {
    this.#host = host;
  }

  export(
    spans: ReadableSpan[],
    resultCallback: (result: ExportResult) => void,
  ): void {
    const bytes = ProtobufTraceSerializer.serializeRequest(spans);
    if (bytes === undefined) {
      resultCallback({ code: ExportResultCode.SUCCESS });
      return;
    }
    settledBy(
      this.#host.exportTelemetry({ request: { case: "traces", value: bytes } }),
      resultCallback,
    );
  }

  async shutdown(): Promise<void> {}
}

/** Sends each collection of metrics to the worker as one OTLP metrics export request. */
export class HatchMetricExporter implements PushMetricExporter {
  readonly #host: HarnessHostClient;

  constructor(host: HarnessHostClient) {
    this.#host = host;
  }

  export(
    metrics: ResourceMetrics,
    resultCallback: (result: ExportResult) => void,
  ): void {
    const bytes = ProtobufMetricsSerializer.serializeRequest(metrics);
    if (bytes === undefined) {
      resultCallback({ code: ExportResultCode.SUCCESS });
      return;
    }
    settledBy(
      this.#host.exportTelemetry({
        request: { case: "metrics", value: bytes },
      }),
      resultCallback,
    );
  }

  // Cumulative sums, as the worker's own metrics are exported.
  selectAggregationTemporality(): AggregationTemporality {
    return AggregationTemporality.CUMULATIVE;
  }

  async forceFlush(): Promise<void> {}

  async shutdown(): Promise<void> {}
}

/** The attributes in which Pi and pi-ai record the name of a tool call. */
const TOOL_NAME_ATTRIBUTES: ReadonlySet<string> = new Set([
  "tool.name",
  "tool",
]);
/** What is recorded in the place of a tool name that is no tool of the agent. */
export const UNDECLARED_TOOL = "(no tool of the agent)";

function attributesOf(
  attributes: SpanAttributes | undefined,
  toolNames: ReadonlySet<string>,
): Attributes {
  const copied: Attributes = {};
  for (const [name, value] of Object.entries(attributes ?? {})) {
    if (value === undefined) continue;
    if (TOOL_NAME_ATTRIBUTES.has(name)) {
      copied[name] =
        typeof value === "string" && toolNames.has(value)
          ? value
          : UNDECLARED_TOOL;
      continue;
    }
    copied[name] = (
      Array.isArray(value) ? [...value] : value
    ) as AttributeValue;
  }
  return copied;
}

const propagator = new W3CTraceContextPropagator();

const carrierAccess = {
  set: (carrier: TelemetryCarrier, key: string, value: string) => {
    carrier[key] = value;
  },
  get: (carrier: TelemetryCarrier, key: string) => carrier[key],
  keys: (carrier: TelemetryCarrier) => Object.keys(carrier),
};

/** What the adapter records of text that the model can have written. */
export type Recorded = {
  /**
   * The names of the agent's tools. A tool call's name outside them is recorded as
   * `UNDECLARED_TOOL`.
   */
  readonly toolNames: ReadonlySet<string>;
  /**
   * Whether a failed span records its error's message beside the error's type. The harness
   * records none, because a message can quote a reply of the model or a name that it wrote.
   */
  readonly errorMessages: boolean;
};

type Runtime = Recorded & {
  readonly tracer: Tracer;
  readonly metrics: TelemetryMetrics | undefined;
  readonly propagation: TelemetryPropagation;
};

/**
 * One place in a trace as Pi holds it: the root, a parent that came from a carrier, or a span.
 * A span takes attributes, events, links and a status until its callback has settled. After that
 * every call on it does nothing, and a span started under it is not recorded.
 */
class Scope implements TelemetrySpan {
  readonly #runtime: Runtime;
  /** What a child hangs under. Unset at the root. */
  readonly #context: SpanContext | undefined;
  /** Set for a span that records. */
  readonly #span: Span | undefined;
  #settled = false;
  #explicit: SpanStatus | undefined;

  constructor(
    runtime: Runtime,
    context: SpanContext | undefined,
    span: Span | undefined,
    settled = false,
  ) {
    this.#runtime = runtime;
    this.#context = context;
    this.#span = span;
    this.#settled = settled;
  }

  get metrics(): TelemetryMetrics | undefined {
    return this.#runtime.metrics;
  }

  get propagation(): TelemetryPropagation {
    return this.#runtime.propagation;
  }

  /** The span context that a carrier of this scope states. */
  get spanContext(): SpanContext | undefined {
    return this.#context;
  }

  startSpan<T>(
    options: SpanOptions,
    callback: (span: TelemetrySpan) => T | Promise<T>,
  ): Promise<T> {
    if (this.#settled) {
      const inert = new Scope(this.#runtime, undefined, undefined, true);
      try {
        return Promise.resolve(callback(inert));
      } catch (error) {
        return Promise.reject(error);
      }
    }
    const parent =
      this.#context === undefined
        ? ROOT_CONTEXT
        : trace.setSpanContext(ROOT_CONTEXT, this.#context);
    const span = this.#runtime.tracer.startSpan(
      options.name,
      {
        attributes: attributesOf(options.attributes, this.#runtime.toolNames),
        links: (options.links ?? []).flatMap((link) =>
          linkOf(link, this.#runtime.toolNames),
        ),
      },
      parent,
    );
    const child = new Scope(this.#runtime, span.spanContext(), span);
    let result: T | Promise<T>;
    try {
      result = callback(child);
    } catch (error) {
      child.#settle(error, true);
      return Promise.reject(error);
    }
    return Promise.resolve(result).then(
      (value) => {
        child.#settle(undefined, false);
        return value;
      },
      (error: unknown) => {
        child.#settle(error, true);
        throw error;
      },
    );
  }

  #settle(error: unknown, failed: boolean): void {
    const status: SpanStatus =
      this.#explicit ??
      (failed
        ? {
            status: "error",
            error:
              error instanceof Error
                ? { name: error.name, message: error.message }
                : undefined,
          }
        : { status: "ok" });
    if (status.status === "error") {
      this.#span?.setStatus({
        code: SpanStatusCode.ERROR,
        ...(this.#runtime.errorMessages
          ? { message: status.error?.message }
          : {}),
      });
      if (status.error !== undefined) {
        this.#span?.setAttribute(ERROR_TYPE, status.error.name);
      }
    }
    this.#span?.end();
    this.#settled = true;
  }

  addLink(link: SpanLink): void {
    if (this.#settled) return;
    for (const made of linkOf(link, this.#runtime.toolNames)) {
      this.#span?.addLink(made);
    }
  }

  addEvent(name: string, attributes?: SpanAttributes): void {
    if (this.#settled) return;
    this.#span?.addEvent(
      name,
      attributesOf(attributes, this.#runtime.toolNames),
    );
  }

  setAttributes(attributes: SpanAttributes): void {
    if (this.#settled) return;
    this.#span?.setAttributes(
      attributesOf(attributes, this.#runtime.toolNames),
    );
  }

  setStatus(status: SpanStatus): void {
    if (this.#settled) return;
    this.#explicit = status;
  }
}

function linkOf(
  link: SpanLink,
  toolNames: ReadonlySet<string>,
): { context: SpanContext; attributes: Attributes }[] {
  const context =
    link.context instanceof Scope ? link.context.spanContext : undefined;
  return context === undefined
    ? []
    : [{ context, attributes: attributesOf(link.attributes, toolNames) }];
}

function propagationOver(runtime: () => Runtime): TelemetryPropagation {
  return {
    inject: (context: TelemetryContext) => {
      const spanContext =
        context instanceof Scope ? context.spanContext : undefined;
      if (spanContext === undefined) return undefined;
      const carrier: TelemetryCarrier = {};
      propagator.inject(
        trace.setSpanContext(ROOT_CONTEXT, spanContext),
        carrier,
        carrierAccess,
      );
      return carrier;
    },
    extract: (carrier: TelemetryCarrier | undefined) => {
      const extracted = propagator.extract(
        ROOT_CONTEXT,
        { ...carrier },
        carrierAccess,
      );
      return new Scope(runtime(), trace.getSpanContext(extracted), undefined);
    },
  };
}

function metricsOver(
  provider: MeterProvider,
  toolNames: ReadonlySet<string>,
): TelemetryMetrics {
  const meter = provider.getMeter(INSTRUMENTATION);
  return {
    counter: (name, options) => {
      const counter = meter.createCounter(name, { ...options });
      return {
        add: (value, attributes) =>
          counter.add(value, attributesOf(attributes, toolNames)),
      };
    },
    upDownCounter: (name, options) => {
      const counter = meter.createUpDownCounter(name, { ...options });
      return {
        add: (value, attributes) =>
          counter.add(value, attributesOf(attributes, toolNames)),
      };
    },
    histogram: (name, options) => {
      const histogram = meter.createHistogram(name, {
        description: options?.description,
        unit: options?.unit,
        advice:
          options?.boundaries === undefined
            ? undefined
            : { explicitBucketBoundaries: [...options.boundaries] },
      });
      return {
        record: (value, attributes) =>
          histogram.record(value, attributesOf(attributes, toolNames)),
      };
    },
  };
}

/**
 * Pi's telemetry context over a tracer and, where given, a meter provider.
 *
 * Args:
 *   tracer: Records the spans.
 *   meters: Records the measurements. Without one the context has no metrics.
 *   parent: The trace context that the root's spans hang under, as a carrier.
 *   recorded: What is recorded of text that the model can have written.
 */
export function telemetryContext(
  tracer: Tracer,
  meters: MeterProvider | undefined,
  parent: TelemetryCarrier | undefined,
  recorded: Recorded,
): TelemetryContext & { readonly propagation: TelemetryPropagation } {
  const runtime: Runtime = {
    ...recorded,
    tracer,
    metrics:
      meters === undefined
        ? undefined
        : metricsOver(meters, recorded.toolNames),
    propagation: propagationOver(() => runtime),
  };
  const root = runtime.propagation.extract(parent);
  return root as TelemetryContext & {
    readonly propagation: TelemetryPropagation;
  };
}

export type Telemetry = {
  /** What Pi records with. */
  readonly context: TelemetryContext;
  /** Export what was recorded and not yet sent. */
  flush(): Promise<void>;
};

/**
 * The harness's telemetry, exported through `host`.
 *
 * Args:
 *   host: The worker's service on the hatch.
 *   ratio: The fraction of traces to record.
 *   traceparent: The W3C trace context of the execution's span, under which the harness's spans are
 *     recorded, or nothing where the execution records no trace.
 *   toolNames: The names of the agent's tools (`Recorded.toolNames`).
 */
export function hatchTelemetry(
  host: HarnessHostClient,
  ratio: number,
  traceparent: string | undefined,
  toolNames: ReadonlySet<string>,
): Telemetry {
  const resource = resourceFromAttributes({ "service.name": SERVICE_NAME });
  const processor: SpanProcessor = new BatchSpanProcessor(
    new HatchSpanExporter(host),
  );
  const tracers = new BasicTracerProvider({
    resource,
    sampler: new TraceIdRatioSampler(ratio),
    spanProcessors: [processor],
  });
  const reader = new PeriodicExportingMetricReader({
    exporter: new HatchMetricExporter(host),
    exportIntervalMillis: METRIC_EXPORT_INTERVAL_MS,
  });
  const meters = new MeterProvider({ resource, readers: [reader] });
  return {
    context: telemetryContext(
      tracers.getTracer(INSTRUMENTATION),
      meters,
      traceparent === undefined ? undefined : { traceparent },
      { toolNames, errorMessages: false },
    ),
    flush: async () => {
      await Promise.all([processor.forceFlush(), reader.forceFlush()]);
    },
  };
}
