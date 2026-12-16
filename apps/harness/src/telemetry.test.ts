import { describe, expect, test } from "bun:test";
import type {
  SpanAttributes,
  SpanStatus,
  TelemetryCarrier,
} from "@earendil-works/pi-telemetry";
import { createTelemetryAdapterConformance } from "@earendil-works/pi-telemetry/testing";
import {
  type SpanContext,
  SpanStatusCode,
  TraceFlags,
} from "@opentelemetry/api";
import {
  AlwaysOnSampler,
  BasicTracerProvider,
  InMemorySpanExporter,
  type ReadableSpan,
  SimpleSpanProcessor,
} from "@opentelemetry/sdk-trace-base";
import {
  ERROR_TYPE,
  hatchTelemetry,
  sampleRatio,
  TraceIdRatioSampler,
  telemetryContext,
} from "./telemetry";
import { FakeHarnessHost } from "./testing/fake-host";

const carrierOf = (context: SpanContext): TelemetryCarrier => ({
  traceparent: `00-${context.traceId}-${context.spanId}-0${context.traceFlags & TraceFlags.SAMPLED}`,
});

/** A finished span in the form that Pi's conformance suite reads. */
function recorded(spans: readonly ReadableSpan[]) {
  const ids = new Map(
    spans.map((span, index) => [span.spanContext().spanId, index + 1]),
  );
  return spans.map((span, index) => {
    const { [ERROR_TYPE]: errorType, ...attributes } = span.attributes;
    const status: SpanStatus =
      span.status.code === SpanStatusCode.ERROR
        ? {
            status: "error",
            error:
              typeof errorType === "string"
                ? { name: errorType, message: span.status.message ?? "" }
                : undefined,
          }
        : { status: "ok" };
    const parent = span.parentSpanContext;
    return {
      id: index + 1,
      parentId: parent === undefined ? null : (ids.get(parent.spanId) ?? null),
      context: carrierOf(span.spanContext()),
      parentContext: parent === undefined ? null : carrierOf(parent),
      links: span.links.map((link) => ({
        context: carrierOf(link.context),
        attributes: (link.attributes ?? {}) as SpanAttributes,
      })),
      name: span.name,
      attributes: attributes as SpanAttributes,
      events: span.events.map((event) => ({
        name: event.name,
        attributes: (event.attributes ?? {}) as SpanAttributes,
      })),
      status:
        status.status === "error" && status.error === undefined
          ? ({ status: "error" } as const)
          : status,
      settled: true,
      endSequence: index,
    };
  });
}

describe("Pi's conformance suite for a telemetry adapter", () => {
  const cases = createTelemetryAdapterConformance(async () => {
    const exporter = new InMemorySpanExporter();
    const tracers = new BasicTracerProvider({
      sampler: new AlwaysOnSampler(),
      spanProcessors: [new SimpleSpanProcessor(exporter)],
    });
    // The suite reads an error's message back, which the harness's own context does not record.
    const context = telemetryContext(
      tracers.getTracer("conformance"),
      undefined,
      undefined,
      { toolNames: new Set(), errorMessages: true },
    );
    return {
      context,
      propagation: context.propagation,
      getSpans: async () => recorded(exporter.getFinishedSpans()),
      [Symbol.asyncDispose]: () => tracers.shutdown(),
    };
  });
  for (const conformance of cases) {
    test(`${conformance.group}: ${conformance.name}`, () => conformance.run());
  }
});

test("a span that Pi records reaches the worker in a trace export", async () => {
  const host = new FakeHarnessHost();
  const telemetry = hatchTelemetry(host.client, 1, undefined, new Set());

  await telemetry.context.startSpan({ name: "pi.durable.phase" }, () => {});
  await telemetry.flush();

  const [exported] = host.exported.filter((sent) => sent.kind === "traces");
  expect(new TextDecoder().decode(exported?.bytes)).toContain(
    "pi.durable.phase",
  );
});

test("a span that fails is exported with its error's type and without the error's message", async () => {
  const host = new FakeHarnessHost();
  const telemetry = hatchTelemetry(host.client, 1, undefined, new Set());

  await telemetry.context
    .startSpan({ name: "pi.ai.request" }, () => {
      throw new RangeError("the reply said: the proband's variant is benign");
    })
    .catch(() => {});
  await telemetry.flush();

  const [exported] = host.exported.filter((sent) => sent.kind === "traces");
  const sent = new TextDecoder().decode(exported?.bytes);
  expect(sent).toContain("RangeError");
  expect(sent).not.toContain("the reply said");
});

test("a measurement that Pi records reaches the worker in a metrics export", async () => {
  const host = new FakeHarnessHost();
  const telemetry = hatchTelemetry(host.client, 1, undefined, new Set());

  telemetry.context.metrics
    ?.counter("pi.durable.reports", { unit: "{report}" })
    .add(3, { kind: "task_faulted" });
  await telemetry.flush();

  const [exported] = host.exported.filter((sent) => sent.kind === "metrics");
  expect(new TextDecoder().decode(exported?.bytes)).toContain(
    "pi.durable.reports",
  );
});

test("at a ratio of 0 no span is exported", async () => {
  const host = new FakeHarnessHost();
  const telemetry = hatchTelemetry(host.client, 0, undefined, new Set());

  await telemetry.context.startSpan({ name: "pi.durable.phase" }, () => {});
  await telemetry.flush();

  expect(host.exported.filter((sent) => sent.kind === "traces")).toEqual([]);
});

test("a span of the harness belongs to the trace of the execution that it was told", async () => {
  const host = new FakeHarnessHost();
  const telemetry = hatchTelemetry(
    host.client,
    1,
    "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
    new Set(),
  );

  const carrier = await telemetry.context.startSpan({ name: "run" }, (span) =>
    span.propagation?.inject(span),
  );

  expect(carrier?.traceparent).toMatch(
    /^00-0af7651916cd43dd8448eb211c80319c-[0-9a-f]{16}-01$/,
  );
});

test.each([
  // The low 64 bits of the trace id, against a quarter of 2^64.
  ["0af7651916cd43dd3fffffffffffffff", true],
  ["0af7651916cd43dd4000000000000000", false],
])(
  "at a ratio of a quarter the trace %s is recorded: %p",
  (traceId, sampled) => {
    const host = new FakeHarnessHost();
    const telemetry = hatchTelemetry(
      host.client,
      0.25,
      `00-${traceId}-b7ad6b7169203331-01`,
      new Set(),
    );

    return telemetry.context
      .startSpan({ name: "run" }, (span) => span.propagation?.inject(span))
      .then((carrier) => {
        expect(carrier?.traceparent?.endsWith(sampled ? "-01" : "-00")).toBe(
          true,
        );
      });
  },
);

test.each([
  ["0", 0],
  ["1", 1],
  [" 0.25 ", 0.25],
  ["2.5e-1", 0.25],
])("the sample ratio %p is read as %p", (raw, ratio) => {
  expect(sampleRatio(raw)).toBe(ratio);
});

test.each(["", "1.5", "-0.1", "0x1", "a quarter", "NaN"])(
  "the sample ratio %p is refused",
  (raw) => {
    expect(() => sampleRatio(raw)).toThrow("number from 0 to 1");
  },
);

test("a sampler refuses a ratio outside 0 to 1", () => {
  expect(() => new TraceIdRatioSampler(1.5)).toThrow("from 0 to 1");
});
