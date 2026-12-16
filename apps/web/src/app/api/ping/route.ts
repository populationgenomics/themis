import { NextResponse } from "next/server";
import { isNotAdmittedError, isUnauthenticatedError } from "@/server/errors";
import { getPingGate, servePing } from "@/server/ping";

/** POST /api/ping — the scheduled ping (server/ping.ts). Admits the ping account alone, checked
 *  here again after the perimeter, and answers once the auth service has answered a health check.
 *  A check the auth service fails or does not answer is a 500, which the schedule records as a
 *  failed run. */
export async function POST(request: Request): Promise<Response> {
  try {
    await servePing(request.headers, getPingGate());
  } catch (error) {
    if (isUnauthenticatedError(error)) {
      return NextResponse.json(
        { code: "unauthenticated", message: "unauthenticated" },
        { status: 401 },
      );
    }
    if (isNotAdmittedError(error)) {
      return NextResponse.json(
        { code: "permission_denied", message: "not admitted" },
        { status: 403 },
      );
    }
    throw error;
  }
  return NextResponse.json({ status: "ok" });
}
