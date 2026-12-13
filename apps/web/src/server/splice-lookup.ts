import {
  type SpliceLookupEndpoints,
  THIRD_PARTY_ENDPOINTS,
} from "@/lib/third-party";
import {
  FIXTURE_EXAMPLE_VARIANT,
  FIXTURE_VARIANTS,
} from "./adapters/fixture/splice";
import type { Backend } from "./backend";

// Where the splice look-up page sends its requests outside the Workbench rpc. The page's server
// component hands the browser these addresses, and the proxy builds the page's policy from the
// same ones, so the policy admits what the page asks and nothing else.

/** The app's own routes that replay recorded answers of the outside services. They exist for the
 *  fixture backend alone (app/api/lookups/splice/replay). */
export const REPLAY_ENDPOINTS: SpliceLookupEndpoints = {
  spliceai: "/api/lookups/splice/replay/spliceai",
  pangolin: "/api/lookups/splice/replay/pangolin",
  scoreLookup: "/api/lookups/splice/replay/score-lookup",
  genebe: "/api/lookups/splice/replay/genebe",
  gnomad: "/api/lookups/splice/replay/gnomad",
  myvariant: "/api/lookups/splice/replay/myvariant/",
  tracks: null,
};

/** The position of the example variant with no alleles, as a curator would type it. The recordings
 *  hold SpliceAI1's and Pangolin's answer about it (fixtures/splice-lookup). */
const FIXTURE_EXAMPLE_POSITION = "chr8:140300616";

/** The page's endpoints under `backend`: the third parties' own, or, offline, the replay routes. */
export function spliceLookupEndpoints(backend: Backend): SpliceLookupEndpoints {
  return backend === "live" ? THIRD_PARTY_ENDPOINTS : REPLAY_ENDPOINTS;
}

/** What the page offers to try: two of the examples of the Broad Institute's own page, or,
 *  offline, the variants and the one position that the fixture backend and the recordings
 *  answer. */
export function spliceLookupExamples(backend: Backend): string[] {
  return backend === "live"
    ? ["chr8-140300616-T-G", "NM_001089.3(ABCA3):c.875A>T (p.Glu292Val)"]
    : [
        `chr${FIXTURE_EXAMPLE_VARIANT}`,
        "NM_001160372.4:c.1623-2A>C",
        FIXTURE_EXAMPLE_POSITION,
        ...FIXTURE_VARIANTS.filter(
          (variant) => variant !== FIXTURE_EXAMPLE_VARIANT,
        ).map((variant) => `chr${variant}`),
      ];
}
