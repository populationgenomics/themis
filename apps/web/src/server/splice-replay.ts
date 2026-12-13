import fs from "node:fs";
import path from "node:path";
import { THIRD_PARTY_ENDPOINTS } from "@/lib/third-party";

// The recorded answers of the outside services that the splice look-up page asks, replayed offline
// (docs/design/splice-lookup.md §Offline). fixtures/splice-lookup holds the answers, each as it was
// answered, and `recordings.json` beside them lists each service's recordings with when each was
// recorded and by which request. A replay answers the request a recording answers and no other:
// an answer made up for another variant would show the page its author's idea of a service's
// format.

/** Where the recordings lie, from the directory the server runs in. */
export const RECORDINGS_DIR = path.join("fixtures", "splice-lookup");

/** The path of the replay route, under which each service's name stands
 *  (app/api/lookups/splice/replay). */
export const REPLAY_ROUTE = "/api/lookups/splice/replay/";

/** The services a recording exists for, as the replay route's path names them. */
export const REPLAYED_SERVICES = [
  "spliceai",
  "pangolin",
  "score-lookup",
  "genebe",
  "gnomad",
  "myvariant",
] as const;
export type ReplayedService = (typeof REPLAYED_SERVICES)[number];

export function isReplayedService(name: string): name is ReplayedService {
  return (REPLAYED_SERVICES as readonly string[]).includes(name);
}

/** Each service's own address. A recorded request lies under it, and what follows it in that
 *  request's path is what follows the service's name in the replay route's. */
const ENDPOINT: Record<ReplayedService, string> = {
  spliceai: THIRD_PARTY_ENDPOINTS.spliceai,
  pangolin: THIRD_PARTY_ENDPOINTS.pangolin,
  "score-lookup": THIRD_PARTY_ENDPOINTS.scoreLookup,
  genebe: THIRD_PARTY_ENDPOINTS.genebe,
  gnomad: THIRD_PARTY_ENDPOINTS.gnomad,
  myvariant: THIRD_PARTY_ENDPOINTS.myvariant,
};

/** One request to a replayed service. */
export interface AskedRequest {
  /** What follows the service's endpoint in the request's path, decoded; empty for a request to
   *  the endpoint itself. */
  rest: string;
  query: URLSearchParams;
  /** The body of a POST as it was sent; null for a GET. */
  body: string | null;
}

/** The JSON body of a GraphQL request. */
interface GraphqlBody {
  query: string;
  variables: Record<string, string>;
}

interface Recording {
  /** The request the recording answers. */
  request: URL;
  /** What follows the service's endpoint in that request's path, decoded. */
  rest: string;
  /** The body the request was a POST of; null for a GET. */
  posted: GraphqlBody | null;
  /** The answer's body, as the service sent it. */
  body: string;
}

/** A parameter of the Broad Institute's services that only repeats the typed text in the answer,
 *  and that the look-up page does not send. */
const ECHO_ONLY = "raw";

/** `value` as a GraphQL request's body: a query's text and variables that are all strings. Null
 *  for anything else. */
function graphqlBody(value: unknown): GraphqlBody | null {
  if (typeof value !== "object" || value === null) return null;
  const { query, variables } = value as Record<string, unknown>;
  if (
    typeof query !== "string" ||
    typeof variables !== "object" ||
    variables === null ||
    Array.isArray(variables) ||
    !Object.values(variables).every((one) => typeof one === "string")
  ) {
    return null;
  }
  return { query, variables: variables as Record<string, string> };
}

interface ManifestEntry {
  request: string;
  file: string;
  post?: unknown;
}

/** The recordings of `service` that the manifest in `dir` lists, in its order. */
function recordings(service: ReplayedService, dir: string): Recording[] {
  const manifest = JSON.parse(
    fs.readFileSync(path.join(dir, "recordings.json"), "utf8"),
  ) as { recordings: Record<string, ManifestEntry[] | undefined> };
  const entries = manifest.recordings[service];
  if (!Array.isArray(entries) || entries.length === 0) {
    throw new Error(`recordings.json lists no recording of ${service}`);
  }
  const endpoint = new URL(ENDPOINT[service]);
  return entries.map((entry) => {
    const request = new URL(entry.request);
    if (
      request.origin !== endpoint.origin ||
      !request.pathname.startsWith(endpoint.pathname)
    ) {
      throw new Error(
        `a recorded request of ${service} is not a request to ${endpoint.href}`,
      );
    }
    const posted = entry.post === undefined ? null : graphqlBody(entry.post);
    if (entry.post !== undefined && posted === null) {
      throw new Error(
        `a recorded request of ${service} posts no GraphQL request`,
      );
    }
    return {
      request,
      rest: decodeURIComponent(
        request.pathname.slice(endpoint.pathname.length),
      ),
      posted,
      body: fs.readFileSync(path.join(dir, path.basename(entry.file)), "utf8"),
    };
  });
}

/** Whether `asked` has every parameter of the recorded request with the recorded value, the echo
 *  parameter and those in `except` apart, and no other parameter. */
function sameQuery(
  asked: URLSearchParams,
  recorded: URLSearchParams,
  except: readonly string[] = [],
): boolean {
  const skipped = new Set([ECHO_ONLY, ...except]);
  const expected = [...recorded.keys()].filter((key) => !skipped.has(key));
  const given = [...asked.keys()].filter((key) => !skipped.has(key));
  return (
    given.length === expected.length &&
    expected.every(
      (key) =>
        asked.getAll(key).length === 1 && asked.get(key) === recorded.get(key),
    )
  );
}

/** A GraphQL query's text with each run of white space as one space, which changes nothing a
 *  server reads in a query that holds no string of its own. */
function spaced(query: string): string {
  return query.replace(/\s+/g, " ").trim();
}

/** Whether `asked` is the recorded POST: the same query, however its text is spaced, with the same
 *  variables. A GET is the recorded request where that was a GET too. */
function sameBody(asked: string | null, recorded: GraphqlBody | null): boolean {
  if (asked === null || recorded === null) return asked === recorded;
  let parsed: unknown;
  try {
    parsed = JSON.parse(asked);
  } catch {
    return false;
  }
  const body = graphqlBody(parsed);
  if (body === null) return false;
  const names = Object.keys(recorded.variables);
  return (
    spaced(body.query) === spaced(recorded.query) &&
    Object.keys(body.variables).length === names.length &&
    names.every((name) => body.variables[name] === recorded.variables[name])
  );
}

/** The names GeneBe's recorded answer itself gives the variant: the recorded request's own text,
 *  and each transcript's HGVS name of the variant. */
function recordedNames(recorded: Recording): Set<string> {
  const answer = JSON.parse(recorded.body) as {
    variants?: {
      consequences?: { feature?: unknown; hgvs_c?: unknown }[];
    }[];
  };
  const names = new Set<string>();
  const asked = recorded.request.searchParams.get("variant");
  if (asked !== null) names.add(asked);
  for (const variant of answer.variants ?? []) {
    for (const consequence of variant.consequences ?? []) {
      if (
        typeof consequence.feature === "string" &&
        typeof consequence.hgvs_c === "string"
      ) {
        names.add(`${consequence.feature}:${consequence.hgvs_c}`);
      }
    }
  }
  return names;
}

/** The recorded request in words, for the answer to a request that is not it. */
function described(recorded: Recording): string {
  const query = new URLSearchParams(recorded.request.searchParams);
  query.delete(ECHO_ONLY);
  const address = `${recorded.rest}?${query}`;
  return recorded.posted === null
    ? address
    : `${address} with a POST of the variables ${JSON.stringify(recorded.posted.variables)}`;
}

/** What a replay answers: a status and a JSON body. */
export interface Replayed {
  status: number;
  body: string;
}

/** Whether `recorded` is the answer to the request `asked` of `service`. */
function answers(
  service: ReplayedService,
  recorded: Recording,
  asked: AskedRequest,
): boolean {
  const recordedQuery = recorded.request.searchParams;
  return (
    asked.rest === recorded.rest &&
    sameBody(asked.body, recorded.posted) &&
    (service === "genebe"
      ? sameQuery(asked.query, recordedQuery, ["variant"]) &&
        asked.query.getAll("variant").length === 1 &&
        recordedNames(recorded).has(asked.query.get("variant") ?? "")
      : sameQuery(asked.query, recordedQuery))
  );
}

/**
 * The recorded answer of `service` to the request `asked`, or a 404 that says which requests the
 * service's recordings answer. GeneBe's recording answers every name of the variant that the
 * recording itself holds, since a look-up asks GeneBe by a name as well as by coordinates.
 */
export function replay(
  service: ReplayedService,
  asked: AskedRequest,
  dir: string = RECORDINGS_DIR,
): Replayed {
  const held = recordings(service, dir);
  const recorded = held.find((one) => answers(service, one, asked));
  if (recorded !== undefined) return { status: 200, body: recorded.body };
  return {
    status: 404,
    body: JSON.stringify({
      error:
        held.length === 1
          ? `The fixture backend has no recorded answer for this request. It has one recorded answer of this service, for the request ${described(held[0])}.`
          : `The fixture backend has no recorded answer for this request. It has ${held.length} recorded answers of this service, for the requests ${held.map(described).join(" and ")}.`,
    }),
  };
}

/** What follows `service`'s name in the path of a request to the replay route, decoded; empty for
 *  a request to the name itself. Null for a path that is no request to that service. */
export function restOfPath(
  pathname: string,
  service: ReplayedService,
): string | null {
  const own = `${REPLAY_ROUTE}${service}`;
  if (pathname === own) return "";
  if (!pathname.startsWith(`${own}/`)) return null;
  try {
    return decodeURIComponent(pathname.slice(own.length + 1));
  } catch {
    return null;
  }
}
