import { describe, expect, test } from "bun:test";
import {
  connectSources,
  type SpliceLookupEndpoints,
  THIRD_PARTY_ENDPOINTS,
  trackUrl,
} from "./third-party";

const SAME_ORIGIN: SpliceLookupEndpoints = {
  spliceai: "/api/x/spliceai",
  pangolin: "/api/x/pangolin",
  scoreLookup: "/api/x/score-lookup",
  genebe: "/api/x/genebe",
  gnomad: "/api/x/gnomad",
  myvariant: "/api/x/myvariant/",
  tracks: null,
};

describe("the sources a page's requests need", () => {
  test("are none where every endpoint is a path of the app's own origin", () => {
    expect(connectSources(SAME_ORIGIN)).toEqual([]);
  });

  test("are a service's host alone, whatever path the service is asked at", () => {
    expect(
      connectSources({
        ...SAME_ORIGIN,
        genebe: "https://api.example.org/v1/translate",
      }),
    ).toEqual(["https://api.example.org"]);
  });

  test("are a service's host alone where the endpoint is a prefix of the paths the page asks", () => {
    expect(
      connectSources({
        ...SAME_ORIGIN,
        myvariant: "https://variants.example.org/v1/variant/",
      }),
    ).toEqual(["https://variants.example.org"]);
  });

  test("name gnomAD's API and myvariant.info by host among the third parties' own", () => {
    const sources = connectSources(THIRD_PARTY_ENDPOINTS);
    expect(sources).toContain("https://gnomad.broadinstitute.org");
    expect(sources).toContain("https://myvariant.info");
  });

  test("name a host once where two services share it", () => {
    expect(
      connectSources({
        ...SAME_ORIGIN,
        spliceai: "https://scores.example.org/spliceai/",
        pangolin: "https://scores.example.org/pangolin/",
      }),
    ).toEqual(["https://scores.example.org"]);
  });

  test("are the tracks' whole prefix, since their host serves every bucket", () => {
    expect(
      connectSources({
        ...SAME_ORIGIN,
        tracks: "https://storage.example.org/v1/b/a-bucket/o/",
      }),
    ).toEqual(["https://storage.example.org/v1/b/a-bucket/o/"]);
  });

  test.each([
    "//evil.example/x",
    "http://plain.example/x",
    "relative/path",
    "",
  ])(
    "the endpoint %p, neither a path of the app's own origin nor an https address, is refused",
    (endpoint) => {
      expect(() =>
        connectSources({ ...SAME_ORIGIN, genebe: endpoint }),
      ).toThrow("not an endpoint of the page");
    },
  );
});

describe("a track file's address", () => {
  const prefix = THIRD_PARTY_ENDPOINTS.tracks ?? "";

  test("lies under the prefix the policy admits, with the name as it is for igv.js to encode", () => {
    expect(trackUrl(prefix, "ref/GRCh38/gtex_v8/a.bigWig")).toBe(
      "https://storage.googleapis.com/storage/v1/b/tgg-viewer/o/ref/GRCh38/gtex_v8/a.bigWig",
    );
  });

  test.each(["../other-bucket/o/x", "a?alt=json", "a%2Fb", "a b", ""])(
    "the name %p is refused",
    (name) => {
      expect(() => trackUrl(prefix, name)).toThrow("not a track file's name");
    },
  );
});
