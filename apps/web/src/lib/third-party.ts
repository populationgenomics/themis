// Every address outside Themis that a page of the workbench sends a request to. The splice look-up
// page is the one page that does (docs/design/splice-lookup.md): it asks the Broad Institute's
// SpliceAI-lookup services, GeneBe, gnomAD and myvariant.info, and reads track files from a bucket
// of the Broad Institute's. The page takes the addresses of its requests from here and the content
// security policy takes its sources from here (`connectSources`), so a request the page makes is a
// request the policy admits.

/** The Broad Institute's SpliceAI-lookup services for GRCh38 with the basic Gencode gene set, and
 *  its look-up of other scores. Each is its own Cloud Run host. */
const BROAD_SPLICEAI = "https://spliceai-38-xwkwwwxdwq-uc.a.run.app/spliceai/";
const BROAD_PANGOLIN = "https://pangolin-38-xwkwwwxdwq-uc.a.run.app/pangolin/";
const BROAD_SCORE_LOOKUP = "https://score-lookup-xwkwwwxdwq-uc.a.run.app/";

/** GeneBe's public call that reads a variant written as an HGVS name, an rs id, SPDI or a protein
 *  change. */
const GENEBE_VARIANT_RELAXED =
  "https://api.genebe.net/cloud/api-public/v1/variant-relaxed";

/** gnomAD's public GraphQL API, which the page asks for a variant's in-silico predictor values
 *  (CADD, PhyloP, PolyPhen, REVEL, SIFT). The host also serves the gnomAD browser. */
const GNOMAD_API = "https://gnomad.broadinstitute.org/api";

/** myvariant.info's call for one variant by its HGVS id, which the page asks for the variant's
 *  dbNSFP scores. The id follows as one path segment. */
const MYVARIANT_VARIANT = "https://myvariant.info/v1/variant/";

/** The Broad Institute's public bucket of genome-browser tracks, as Cloud Storage's JSON API serves
 *  its objects. igv.js asks for every object of `storage.googleapis.com` through this API, whatever
 *  form of address it is given: the object `a/b` as `<this>a%2Fb?alt=media`. */
const BROAD_TRACKS =
  "https://storage.googleapis.com/storage/v1/b/tgg-viewer/o/";

/** Where the splice look-up page sends each of its requests outside the Workbench rpc. */
export interface SpliceLookupEndpoints {
  /** Answers `?hg=38&bc=basic&distance=&mask=&variant=` with SpliceAI1's scores. */
  spliceai: string;
  /** Answers the same query with Pangolin's scores. */
  pangolin: string;
  /** Answers `?hg=38&chrom=&pos=&ref=&alt=` with the other scores. */
  scoreLookup: string;
  /** Answers `?variant=&genome=hg38` with the variant's coordinates. */
  genebe: string;
  /** Answers a POST of a GraphQL query with gnomAD's in-silico predictor values of a variant. */
  gnomad: string;
  /** The prefix of myvariant.info's call for one variant, ending in a slash: the variant's HGVS id
   *  follows as one percent-encoded path segment, then `?fields=dbnsfp&size=10&assembly=hg38`. */
  myvariant: string;
  /** The prefix of every track file of the genome view, ending in a slash; null where the view has
   *  no track files to read. */
  tracks: string | null;
}

/** The third parties' own addresses. */
export const THIRD_PARTY_ENDPOINTS: SpliceLookupEndpoints = {
  spliceai: BROAD_SPLICEAI,
  pangolin: BROAD_PANGOLIN,
  scoreLookup: BROAD_SCORE_LOOKUP,
  genebe: GENEBE_VARIANT_RELAXED,
  gnomad: GNOMAD_API,
  myvariant: MYVARIANT_VARIANT,
  tracks: BROAD_TRACKS,
};

/** Whether an endpoint is a path of the app's own origin. An endpoint that is neither such a path
 *  nor an `https` address is no endpoint the page may be handed. */
function sameOrigin(endpoint: string): boolean {
  if (endpoint.startsWith("/") && !endpoint.startsWith("//")) return true;
  if (!endpoint.startsWith("https://")) {
    throw new Error(`not an endpoint of the page: ${JSON.stringify(endpoint)}`);
  }
  return false;
}

/**
 * The `connect-src` sources that requests to `endpoints` need beside the app's own origin, none
 * twice. A service is admitted by its host alone, since a service's host is its own. The tracks
 * are admitted by their whole prefix, because their host serves every bucket of every customer.
 */
export function connectSources(endpoints: SpliceLookupEndpoints): string[] {
  const services = [
    endpoints.spliceai,
    endpoints.pangolin,
    endpoints.scoreLookup,
    endpoints.genebe,
    endpoints.gnomad,
    endpoints.myvariant,
  ]
    .filter((endpoint) => !sameOrigin(endpoint))
    .map((endpoint) => new URL(endpoint).origin);
  const tracks =
    endpoints.tracks === null || sameOrigin(endpoints.tracks)
      ? []
      : [endpoints.tracks];
  return [...new Set([...services, ...tracks])];
}

/** The address igv.js is given for the track file `name` under the tracks prefix. igv.js
 *  percent-encodes the name's slashes itself and adds `alt=media`, so the name goes in as it is:
 *  encoded here, igv.js would encode its percent signs again. */
export function trackUrl(tracks: string, name: string): string {
  const plain = name
    .split("/")
    .every(
      (segment) =>
        /^[A-Za-z0-9._-]+$/.test(segment) &&
        segment !== "." &&
        segment !== "..",
    );
  if (!plain) {
    throw new Error(`not a track file's name: ${JSON.stringify(name)}`);
  }
  return `${tracks}${name}`;
}
