import { type Client, createClient } from "@connectrpc/connect";
import { createGrpcTransport } from "@connectrpc/connect-node";
import {
  Health,
  HealthCheckResponse_ServingStatus,
} from "@/gen/grpc/health/v1/health_pb";
import { Auth, type GetAccessResponse } from "@/gen/themis/rpc/auth_pb";
import type { AccessPort, AuthHealthPort } from "../../ports";
import { tracingInterceptor } from "../../tracing/connect";
import type { AuthServiceConfig } from "./config";
import { idTokenInterceptor } from "./id-token";

// What a person may reach, as the auth service reads it from the ACL, and the health check that
// the scheduled ping sends the service. The web tier calls as itself, with its own ID token and
// no claim: it authenticated the person, and relays nobody's.

/**
 * How long one GetAccess may take: long enough for the auth service to start from zero instances,
 * which takes several seconds, so the first request after an idle spell waits rather than fails.
 */
export const GET_ACCESS_DEADLINE_MS = 30_000;

/** How long one health check may take: a start of the auth service from zero instances. */
const HEALTH_CHECK_DEADLINE_MS = 30_000;

/** Both of the auth service's ports over one transport, so the ping's health check keeps the
 *  connection and the ID token that a person's request then finds ready. */
export class LiveAccess implements AccessPort, AuthHealthPort {
  constructor(
    private readonly client: Client<typeof Auth>,
    private readonly health: Client<typeof Health>,
    private readonly deadlineMs: number = GET_ACCESS_DEADLINE_MS,
  ) {}

  async getAccess(email: string): Promise<GetAccessResponse> {
    return this.client.getAccess({ email }, { timeoutMs: this.deadlineMs });
  }

  async checkHealth(): Promise<void> {
    // The empty service name asks about the server as a whole, as Cloud Run's startup probe does.
    const { status } = await this.health.check(
      { service: "" },
      { timeoutMs: HEALTH_CHECK_DEADLINE_MS },
    );
    if (status !== HealthCheckResponse_ServingStatus.SERVING) {
      throw new Error(
        `the auth service's health check answered ${HealthCheckResponse_ServingStatus[status] ?? status}`,
      );
    }
  }
}

export function createAccess(config: AuthServiceConfig): LiveAccess {
  const transport = createGrpcTransport({
    baseUrl: config.authUrl,
    interceptors: [tracingInterceptor, idTokenInterceptor(config.authUrl)],
  });
  return new LiveAccess(
    createClient(Auth, transport),
    createClient(Health, transport),
  );
}
