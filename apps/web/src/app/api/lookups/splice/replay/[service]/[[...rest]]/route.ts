import { selectedBackend } from "@/server/backend";
import { isReplayedService, replay, restOfPath } from "@/server/splice-replay";

const NOT_FOUND = () =>
  Response.json(
    { error: { code: "not_found", message: "resource not found" } },
    { status: 404, headers: { "cache-control": "private, no-store" } },
  );

type Context = { params: Promise<{ service: string; rest?: string[] }> };

/** The recorded answer to `request`, whose body `posted` reads where the request is a POST. The
 *  route exists on the fixture backend alone: on the live one it is not found before it reads a
 *  request. */
async function replayed(
  request: Request,
  ctx: Context,
  posted: () => Promise<string | null>,
): Promise<Response> {
  if (selectedBackend() !== "fixture") return NOT_FOUND();
  const { service } = await ctx.params;
  if (!isReplayedService(service)) return NOT_FOUND();
  const url = new URL(request.url);
  // Read from the address, where the path stands as the browser sent it, and decoded once.
  const rest = restOfPath(url.pathname, service);
  if (rest === null) return NOT_FOUND();
  const { status, body } = replay(service, {
    rest,
    query: url.searchParams,
    body: await posted(),
  });
  return new Response(body, {
    status,
    headers: {
      "content-type": "application/json",
      "cache-control": "private, no-store",
    },
  });
}

/** GET /api/lookups/splice/replay/[service]/[[...rest]] — a recorded answer of one of the outside
 *  services that the splice look-up page asks, for the page as the fixture backend serves it
 *  (docs/design/splice-lookup.md §Offline). On the live backend the page asks the services
 *  themselves. The recordings are answers of public services about one public example variant. */
export function GET(request: Request, ctx: Context): Promise<Response> {
  return replayed(request, ctx, async () => null);
}

/** POST to the same route — the recorded answer of a service that is asked by a POST, as gnomAD's
 *  API is. */
export function POST(request: Request, ctx: Context): Promise<Response> {
  return replayed(request, ctx, () => request.text());
}
