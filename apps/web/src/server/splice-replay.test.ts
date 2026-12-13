import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import {
  GET,
  POST,
} from "@/app/api/lookups/splice/replay/[service]/[[...rest]]/route";
import { referenceUrl } from "@/components/lookups/splice/broad";
import {
  gnomadRequest,
  myvariantUrl,
} from "@/components/lookups/splice/other-scores";
import { connectSources } from "@/lib/third-party";
import {
  REPLAY_ENDPOINTS,
  spliceLookupEndpoints,
  spliceLookupExamples,
} from "./splice-lookup";
import {
  type AskedRequest,
  REPLAYED_SERVICES,
  replay,
  restOfPath,
} from "./splice-replay";

// The recorded answers of the outside services, as the offline look-up page is served them, and
// which addresses the page is handed under each backend.

/** A GET to a service's endpoint itself with the query `text`. */
const query = (text: string): AskedRequest => ({
  rest: "",
  query: new URLSearchParams(text),
  body: null,
});

/** The query the page asks gnomAD with, and the variable it holds the variant in. */
const GNOMAD_QUERY =
  "query ($variantId: String!) { variant(variantId: $variantId, dataset: gnomad_r4) { in_silico_predictors { id value } } }";
const gnomadBody = (query: string, variantId: string): string =>
  JSON.stringify({ query, variables: { variantId } });

/** A POST to gnomAD's endpoint with `body`. */
const posted = (body: string): AskedRequest => ({
  rest: "",
  query: new URLSearchParams(),
  body,
});

const MYVARIANT_QUERY = "fields=dbnsfp&size=10&assembly=hg38";
/** A GET of myvariant.info's record of the variant `id`. */
const record = (id: string, text: string = MYVARIANT_QUERY): AskedRequest => ({
  rest: id,
  query: new URLSearchParams(text),
  body: null,
});

const PREDICTION = "hg=38&bc=basic&distance=500&mask=0&variant=8-140300616-T-G";
/** The query the page asks a prediction service about the example's position with. */
const POSITION = "hg=38&bc=basic&distance=500&variant=8-140300616";

describe("a replay", () => {
  test.each([
    ["spliceai", PREDICTION, "allNonZeroScores"],
    ["pangolin", PREDICTION, "DS_SL"],
    [
      "score-lookup",
      "hg=38&chrom=chr8&pos=140300616&ref=T&alt=G",
      "alphagenome_avi",
    ],
    ["genebe", "variant=NM_001160372.4%3Ac.1623-2A%3EC&genome=hg38", "TRAPPC9"],
  ] as const)(
    "of %s answers the request its recording answers, with the recording",
    (service, asked, held) => {
      const { status, body } = replay(service, query(asked));
      expect(status).toBe(200);
      expect(body).toContain(held);
    },
  );

  test.each([
    ["spliceai", "RA_MAX"],
    ["pangolin", "S_REF"],
  ] as const)(
    "of %s answers the request about the position with no alleles with its own recording",
    (service, held) => {
      const { status, body } = replay(service, query(POSITION));
      expect(status).toBe(200);
      expect(body).toContain(held);
      expect(body).not.toContain("DS_");
    },
  );

  test("of a prediction answers the variant's request with the variant's recording, which is not the position's", () => {
    const { body } = replay("spliceai", query(PREDICTION));
    expect(body).toContain("DS_AL");
    expect(body).not.toContain("RA_MAX");
  });

  test.each([
    ["another position", POSITION.replace("140300616", "140300617")],
    ["another max distance", POSITION.replace("distance=500", "distance=50")],
    [
      "a position with masking, which the page does not ask",
      `${POSITION}&mask=0`,
    ],
  ])(
    "of a prediction about %s is not found, and says which requests it answers",
    (_, asked) => {
      const { status, body } = replay("pangolin", query(asked));
      expect(status).toBe(404);
      const { error } = JSON.parse(body) as { error: string };
      expect(error).toContain("variant=8-140300616-T-G");
      expect(error).toContain("distance=500&variant=8-140300616.");
    },
  );

  test.each([
    ["another variant", PREDICTION.replace("140300616", "140300617")],
    ["another max distance", PREDICTION.replace("distance=500", "distance=50")],
    ["masked scores", PREDICTION.replace("mask=0", "mask=1")],
    ["no variant", "hg=38&bc=basic&distance=500&mask=0"],
    ["a parameter the recording's request has not", `${PREDICTION}&force=1`],
    ["the variant twice", `${PREDICTION}&variant=8-140300616-T-G`],
  ])(
    "of a prediction for %s is not found, and says which request it answers",
    (_, asked) => {
      const { status, body } = replay("spliceai", query(asked));
      expect(status).toBe(404);
      expect((JSON.parse(body) as { error: string }).error).toContain(
        "variant=8-140300616-T-G",
      );
    },
  );

  test.each([
    [
      "a name the recording does not hold",
      "variant=NM_000000.0%3Ac.1A%3EG&genome=hg38",
    ],
    ["another genome", "variant=NM_001160372.4%3Ac.1623-2A%3EC&genome=hg19"],
  ])("of GeneBe for %s is not found", (_, asked) => {
    expect(replay("genebe", query(asked)).status).toBe(404);
  });

  test("of GeneBe answers the coordinates the recording was asked with, too", () => {
    expect(
      replay("genebe", query("variant=chr8-140300616-T-G&genome=hg38")).status,
    ).toBe(200);
  });

  test("of gnomAD answers the recorded POST with the recording, which holds no variant", () => {
    const { status, body } = replay(
      "gnomad",
      posted(gnomadBody(GNOMAD_QUERY, "8-140300616-T-G")),
    );
    expect(status).toBe(200);
    expect(JSON.parse(body)).toEqual({
      errors: [{ message: "Variant not found" }],
      data: { variant: null },
    });
  });

  test("of gnomAD answers the recorded query however its text is spaced", () => {
    const spaced = GNOMAD_QUERY.replace(/ /g, "\n    ");
    expect(
      replay("gnomad", posted(gnomadBody(spaced, "8-140300616-T-G"))).status,
    ).toBe(200);
  });

  test.each([
    ["another variant", posted(gnomadBody(GNOMAD_QUERY, "8-140300617-T-G"))],
    [
      "another dataset",
      posted(
        gnomadBody(
          GNOMAD_QUERY.replace("gnomad_r4", "gnomad_r2_1"),
          "8-140300616-T-G",
        ),
      ),
    ],
    [
      "a variable the recorded request has not",
      posted(
        JSON.stringify({
          query: GNOMAD_QUERY,
          variables: { variantId: "8-140300616-T-G", rsid: "rs1" },
        }),
      ),
    ],
    ["a body that is no JSON", posted("variantId=8-140300616-T-G")],
    ["a GET", query("variantId=8-140300616-T-G")],
  ])("of gnomAD for %s is not found", (_, asked) => {
    const { status, body } = replay("gnomad", asked);
    expect(status).toBe(404);
    expect((JSON.parse(body) as { error: string }).error).toContain(
      '"variantId":"8-140300616-T-G"',
    );
  });

  test("of myvariant.info answers the recorded variant's record, with the recording", () => {
    const { status, body } = replay("myvariant", record("chr8:g.140300616T>G"));
    expect(status).toBe(200);
    expect((JSON.parse(body) as { _id: string })._id).toBe(
      "chr8:g.140300616T>G",
    );
  });

  test.each([
    ["another variant", record("chr8:g.140300617T>G")],
    ["no variant", record("")],
    [
      "another genome",
      record("chr8:g.140300616T>G", "fields=dbnsfp&size=10&assembly=hg19"),
    ],
    ["every field", record("chr8:g.140300616T>G", "size=10&assembly=hg38")],
    [
      "a POST",
      { ...record("chr8:g.140300616T>G"), body: "{}" } satisfies AskedRequest,
    ],
  ])("of myvariant.info for %s is not found", (_, asked) => {
    const { status, body } = replay("myvariant", asked);
    expect(status).toBe(404);
    expect((JSON.parse(body) as { error: string }).error).toContain(
      "chr8:g.140300616T>G?fields=dbnsfp",
    );
  });

  test("of a prediction is not found for a POST, or under a path below the service's", () => {
    expect(
      replay("spliceai", { ...query(PREDICTION), body: "{}" }).status,
    ).toBe(404);
    expect(
      replay("spliceai", { ...query(PREDICTION), rest: "scores" }).status,
    ).toBe(404);
  });
});

describe("the replay route", () => {
  let saved: string | undefined;
  beforeEach(() => {
    saved = process.env.THEMIS_BACKEND;
  });
  afterEach(() => {
    if (saved === undefined) delete process.env.THEMIS_BACKEND;
    else process.env.THEMIS_BACKEND = saved;
  });

  const get = (service: string, asked: string): Promise<Response> =>
    GET(
      new Request(
        `http://localhost/api/lookups/splice/replay/${service}?${asked}`,
      ),
      { params: Promise.resolve({ service }) },
    );

  const post = (service: string, body: string): Promise<Response> =>
    POST(
      new Request(`http://localhost/api/lookups/splice/replay/${service}`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body,
      }),
      { params: Promise.resolve({ service }) },
    );

  test("serves a recording on the fixture backend, to no cache", async () => {
    process.env.THEMIS_BACKEND = "fixture";
    const response = await get("pangolin", PREDICTION);
    expect(response.status).toBe(200);
    expect(response.headers.get("cache-control")).toBe("private, no-store");
    expect(((await response.json()) as { variant: string }).variant).toBe(
      "8-140300616-T-G",
    );
  });

  test("serves gnomAD's recording to the POST the page sends", async () => {
    process.env.THEMIS_BACKEND = "fixture";
    const response = await post(
      "gnomad",
      gnomadBody(GNOMAD_QUERY, "8-140300616-T-G"),
    );
    expect(response.status).toBe(200);
    expect(response.headers.get("cache-control")).toBe("private, no-store");
    expect(await response.json()).toEqual({
      errors: [{ message: "Variant not found" }],
      data: { variant: null },
    });
  });

  test("serves myvariant.info's recording at the variant's id as one encoded path segment", async () => {
    process.env.THEMIS_BACKEND = "fixture";
    const response = await GET(
      new Request(
        `http://localhost/api/lookups/splice/replay/myvariant/chr8%3Ag.140300616T%3EG?${MYVARIANT_QUERY}`,
      ),
      { params: Promise.resolve({ service: "myvariant" }) },
    );
    expect(response.status).toBe(200);
    expect(((await response.json()) as { _id: string })._id).toBe(
      "chr8:g.140300616T>G",
    );
  });

  test("a POST is not found on the live backend", async () => {
    process.env.THEMIS_BACKEND = "live";
    const response = await post(
      "gnomad",
      gnomadBody(GNOMAD_QUERY, "8-140300616-T-G"),
    );
    expect(response.status).toBe(404);
  });

  test.each([...REPLAYED_SERVICES])(
    "is not found on the live backend, for %s too",
    async (service) => {
      process.env.THEMIS_BACKEND = "live";
      expect((await get(service, PREDICTION)).status).toBe(404);
    },
  );

  test.each(["recordings", "..", "spliceai.json"])(
    "is not found for %p, which is no service",
    async (service) => {
      process.env.THEMIS_BACKEND = "fixture";
      expect((await get(service, PREDICTION)).status).toBe(404);
    },
  );
});

describe("the addresses the look-up page is handed", () => {
  test("on the fixture backend are the app's own replay routes, which need no outside source", () => {
    expect(spliceLookupEndpoints("fixture")).toEqual(REPLAY_ENDPOINTS);
    expect(connectSources(spliceLookupEndpoints("fixture"))).toEqual([]);
    expect(spliceLookupEndpoints("fixture").tracks).toBeNull();
  });

  test("on the live backend are the third parties' own", () => {
    for (const endpoint of Object.values(spliceLookupEndpoints("live"))) {
      expect(endpoint).toMatch(/^https:\/\//);
    }
  });

  test("each replay endpoint is the replay route's path of one service, or the prefix of the paths under it", () => {
    const { tracks: _, ...services } = REPLAY_ENDPOINTS;
    expect(
      Object.values(services)
        .map((endpoint) => endpoint.replace(/\/$/, "").split("/").pop())
        .sort(),
    ).toEqual([...REPLAYED_SERVICES].sort());
    for (const service of REPLAYED_SERVICES) {
      expect(
        Object.values(services).filter(
          (endpoint) => restOfPath(endpoint, service) === "",
        ),
      ).toHaveLength(1);
    }
  });

  test("the requests the page builds for the example's other scores are the ones the replay answers", () => {
    const example = { chrom: "8", pos: 140300616, ref: "T", alt: "G" };
    const gnomad = gnomadRequest(REPLAY_ENDPOINTS.gnomad, example);
    expect(gnomad.url).toBe("/api/lookups/splice/replay/gnomad");
    expect(replay("gnomad", posted(gnomad.body)).status).toBe(200);

    const myvariant = new URL(
      myvariantUrl(REPLAY_ENDPOINTS.myvariant, example),
      "http://localhost",
    );
    expect(restOfPath(myvariant.pathname, "myvariant")).toBe(
      "chr8:g.140300616T>G",
    );
    expect(
      replay(
        "myvariant",
        record("chr8:g.140300616T>G", String(myvariant.searchParams)),
      ).status,
    ).toBe(200);
  });

  test("the offline examples are answered by the replay: the example's coordinates, its HGVS name and its position", () => {
    const [coordinates, name, position] = spliceLookupExamples("fixture");
    expect(coordinates).toBe("chr8-140300616-T-G");
    expect(position).toBe("chr8:140300616");
    for (const service of ["spliceai", "pangolin"] as const) {
      const asked = new URL(
        referenceUrl(
          REPLAY_ENDPOINTS[service],
          { chrom: "8", pos: 140300616 },
          500,
        ),
        "http://localhost",
      );
      expect(
        replay(service, {
          rest: "",
          query: asked.searchParams,
          body: null,
        }).status,
      ).toBe(200);
    }
    expect(
      replay(
        "genebe",
        query(String(new URLSearchParams({ variant: name, genome: "hg38" }))),
      ).status,
    ).toBe(200);
  });
});
