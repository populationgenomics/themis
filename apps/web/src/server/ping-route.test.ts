import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { POST } from "@/app/api/ping/route";
import type { DeploymentGate } from "./admission";
import { UnauthenticatedError } from "./errors";

// The ping's route as a live deployment runs it, with the process-wide gate's identity and auth
// service supplied: who it admits, and that admitting a ping is what sends the auth service a health
// check.

const PING_ACCOUNT = "ping@example-project.iam.gserviceaccount.com";
const CURATOR = "curator@example.org";

/** A gate that verifies every request as `caller`, or refuses it for `null`, and counts the health
 *  checks it is asked for. Fails the test if the route asks what the caller may reach. */
function gate(caller: string | null): DeploymentGate & { checks: number } {
  const g = {
    checks: 0,
    identity: {
      async authenticate() {
        if (caller === null) {
          throw new UnauthenticatedError("missing x-goog-iap-jwt-assertion");
        }
        return { email: caller };
      },
    },
    access: {
      async getAccess(): Promise<never> {
        throw new Error("access was asked on the ping's route");
      },
      async checkHealth() {
        g.checks += 1;
      },
    },
  };
  return g;
}

const holder = globalThis as typeof globalThis & {
  __themisGate?: DeploymentGate;
};
let savedGate: DeploymentGate | undefined;
let savedBackend: string | undefined;
let savedAccount: string | undefined;

beforeEach(() => {
  savedGate = holder.__themisGate;
  savedBackend = process.env.THEMIS_BACKEND;
  savedAccount = process.env.THEMIS_PING_ACCOUNT;
  process.env.THEMIS_BACKEND = "live";
  process.env.THEMIS_PING_ACCOUNT = PING_ACCOUNT;
});

afterEach(() => {
  holder.__themisGate = savedGate;
  if (savedBackend === undefined) delete process.env.THEMIS_BACKEND;
  else process.env.THEMIS_BACKEND = savedBackend;
  if (savedAccount === undefined) delete process.env.THEMIS_PING_ACCOUNT;
  else process.env.THEMIS_PING_ACCOUNT = savedAccount;
});

const ping = (g: DeploymentGate): Promise<Response> => {
  holder.__themisGate = g;
  return POST(
    new Request("https://themis.example/api/ping", { method: "POST" }),
  );
};

describe("the ping's route", () => {
  test("a ping from the ping account sends the auth service one health check", async () => {
    const g = gate(PING_ACCOUNT);
    const response = await ping(g);
    expect(response.status).toBe(200);
    expect(g.checks).toBe(1);
  });

  test("any other authenticated caller is refused 403 and causes no health check", async () => {
    const g = gate(CURATOR);
    const response = await ping(g);
    expect(response.status).toBe(403);
    expect(g.checks).toBe(0);
  });

  test("a request with no verifiable assertion is refused 401 and causes no health check", async () => {
    const g = gate(null);
    const response = await ping(g);
    expect(response.status).toBe(401);
    expect(g.checks).toBe(0);
  });

  test("a health check the auth service does not answer fails the ping", async () => {
    const base = gate(PING_ACCOUNT);
    const failing: DeploymentGate = {
      ...base,
      access: {
        ...base.access,
        async checkHealth() {
          throw new Error("auth service: ECONNREFUSED");
        },
      },
    };
    await expect(ping(failing)).rejects.toThrow("ECONNREFUSED");
  });

  test("a deployment that states no ping account fails the ping and causes no health check", async () => {
    delete process.env.THEMIS_PING_ACCOUNT;
    const g = gate(PING_ACCOUNT);
    await expect(ping(g)).rejects.toThrow("THEMIS_PING_ACCOUNT");
    expect(g.checks).toBe(0);
  });

  test("offline, the dev user every request is attributed to is the caller the path admits", async () => {
    process.env.THEMIS_BACKEND = "fixture";
    delete process.env.THEMIS_PING_ACCOUNT;
    const g = gate("user@localhost");
    expect((await ping(g)).status).toBe(200);
    expect(g.checks).toBe(1);
  });
});
