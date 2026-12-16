import { describe, expect, test } from "bun:test";
import {
  Code,
  ConnectError,
  createClient,
  createRouterTransport,
} from "@connectrpc/connect";
import {
  Health,
  HealthCheckResponse_ServingStatus,
} from "@/gen/grpc/health/v1/health_pb";
import { Auth } from "@/gen/themis/rpc/auth_pb";
import { LiveAccess } from "./access";

// The live adapter's health check, against an in-memory server that serves the standard gRPC health
// service as the auth service does: the call it makes, and what it does with each answer.

/** The adapter over a health service that answers Check with `answer`; collects what it was asked. */
function adapter(answer: () => HealthCheckResponse_ServingStatus) {
  const asked: string[] = [];
  const transport = createRouterTransport(({ service }) => {
    service(Health, {
      check(request) {
        asked.push(request.service);
        return { status: answer() };
      },
    });
  });
  const access = new LiveAccess(
    createClient(Auth, transport),
    createClient(Health, transport),
  );
  return { access, asked };
}

describe("the live health check of the auth service", () => {
  test("it asks about the server as a whole, once", async () => {
    const { access, asked } = adapter(
      () => HealthCheckResponse_ServingStatus.SERVING,
    );
    await access.checkHealth();
    expect(asked).toEqual([""]);
  });

  test("a service that says it is not serving fails the check", async () => {
    const { access } = adapter(
      () => HealthCheckResponse_ServingStatus.NOT_SERVING,
    );
    await expect(access.checkHealth()).rejects.toThrow("NOT_SERVING");
  });

  test("a call the service fails rejects with its status", async () => {
    const { access } = adapter(() => {
      throw new ConnectError("no healthy upstream", Code.Unavailable);
    });
    const error = await access
      .checkHealth()
      .then(() => undefined)
      .catch((thrown: unknown) => ConnectError.from(thrown));
    expect(error?.code).toBe(Code.Unavailable);
  });
});
