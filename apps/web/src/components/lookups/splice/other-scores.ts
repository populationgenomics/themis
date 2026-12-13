import type { OtherScores, Outcome } from "./broad";
import { type Coordinates, variantId } from "./variant-input";

// The other scores of a variant, as the Broad Institute's SpliceAI-lookup page gathers them: that
// institute's score look-up service holds four methods' tables, and the rest come from gnomAD's
// API and from myvariant.info's copy of dbNSFP. This is what the look-up asks the last two and how
// it reads their answers, and the table's rows as the three sources' answers fill them. The
// variant goes to each source as the page holds it. Each value is read as a number, and an answer
// of another form than the expected one is `unreadable` as a whole.

/** Where a score of the table came from. */
export type ScoreSource = "scoreLookup" | "gnomad" | "myvariant";

export const SOURCE_NAME: Record<ScoreSource, string> = {
  scoreLookup: "Broad Institute score look-up",
  gnomad: "gnomAD",
  myvariant: "myvariant.info (dbNSFP)",
};

/** gnomAD's in-silico predictor values of a variant, each present where gnomAD states one. */
export interface GnomadScores {
  cadd?: number;
  phylop?: number;
  polyphenMax?: number;
  revelMax?: number;
  siftMax?: number;
}

/** The scores of a variant in myvariant.info's copy of dbNSFP, each present where it states one. */
export interface MyvariantScores {
  revel?: number;
  cadd?: number;
  alphaMissense?: number;
  sift?: number;
}

type Json = Record<string, unknown>;

function isObject(value: unknown): value is Json {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** A number, or a string that writes one in decimals, as both services send their scores. */
function numberOf(value: unknown): number | undefined {
  if (typeof value === "number") {
    return Number.isFinite(value) ? value : undefined;
  }
  if (
    typeof value !== "string" ||
    !/^-?(\d+\.?\d*|\.\d+)(e[-+]?\d+)?$/i.test(value)
  ) {
    return undefined;
  }
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : undefined;
}

/** A service's own account of a failure in the `error` field of its answer, as the Broad
 *  Institute's services give one. */
function saidError(body: unknown): string | undefined {
  return isObject(body) &&
    typeof body.error === "string" &&
    body.error.trim() !== ""
    ? body.error.trim()
    : undefined;
}

// Variables, so that no part of a variant stands in the query's text.
const GNOMAD_QUERY =
  "query ($variantId: String!) { variant(variantId: $variantId, dataset: gnomad_r4) { in_silico_predictors { id value } } }";

/** The request to gnomAD's API for the in-silico predictor values of `variant` on GRCh38: a POST of
 *  `body` to `url`. */
export function gnomadRequest(
  endpoint: string,
  variant: Coordinates,
): { url: string; body: string } {
  return {
    url: endpoint,
    body: JSON.stringify({
      query: GNOMAD_QUERY,
      variables: { variantId: variantId(variant) },
    }),
  };
}

/** gnomAD's ids of the predictors the table shows, as the Broad Institute's page reads them. The
 *  dataset of GRCh37 names REVEL `revel`. */
const GNOMAD_IDS: Record<string, keyof GnomadScores> = {
  cadd: "cadd",
  phylop: "phylop",
  polyphen_max: "polyphenMax",
  revel_max: "revelMax",
  revel: "revelMax",
  sift_max: "siftMax",
};

/** What gnomAD says of a variant its dataset does not hold, in a 200 whose variant is null. */
const GNOMAD_NOT_FOUND = "Variant not found";

/** The messages of a GraphQL answer's `errors`; undefined where the field has another form. */
function graphqlErrors(body: Json): string[] | undefined {
  const { errors } = body;
  if (errors === undefined || errors === null) return [];
  if (!Array.isArray(errors)) return undefined;
  const messages: string[] = [];
  for (const one of errors) {
    if (!isObject(one) || typeof one.message !== "string") return undefined;
    messages.push(one.message);
  }
  return messages;
}

/** gnomAD's answer to one request. A variant that gnomAD does not hold is an answer with no
 *  score. Any other error that gnomAD states is its account of why it gives no scores, also
 *  beside a variant: a field that failed arrives as null with its error, which would otherwise
 *  read as a variant without scores. A predictor whose value is no number is left out, and so is
 *  every predictor the table does not show. */
export function readGnomad(
  status: number,
  body: unknown,
): Outcome<GnomadScores> {
  const said = saidError(body);
  if (said !== undefined) return { kind: "error", message: said };
  const messages = isObject(body) ? graphqlErrors(body) : undefined;
  const problem =
    messages !== undefined && messages.length > 0 ? messages.join("; ") : null;
  if (status < 200 || status >= 300) {
    return problem === null
      ? { kind: "failed", status }
      : { kind: "error", message: problem };
  }
  if (!isObject(body) || messages === undefined) return { kind: "unreadable" };
  const { data } = body;
  if (!isObject(data) || !("variant" in data)) {
    return problem === null
      ? { kind: "unreadable" }
      : { kind: "error", message: problem };
  }
  const { variant } = data;
  if (variant === null) {
    return messages.every((message) => message === GNOMAD_NOT_FOUND)
      ? { kind: "answer", answer: {} }
      : { kind: "error", message: messages.join("; ") };
  }
  if (problem !== null) return { kind: "error", message: problem };
  if (!isObject(variant)) return { kind: "unreadable" };
  const predictors = variant.in_silico_predictors ?? [];
  if (!Array.isArray(predictors)) return { kind: "unreadable" };
  const scores: GnomadScores = {};
  for (const predictor of predictors) {
    if (!isObject(predictor) || typeof predictor.id !== "string") {
      return { kind: "unreadable" };
    }
    const key = Object.hasOwn(GNOMAD_IDS, predictor.id)
      ? GNOMAD_IDS[predictor.id]
      : undefined;
    const value = numberOf(predictor.value);
    if (key !== undefined && value !== undefined && scores[key] === undefined) {
      scores[key] = value;
    }
  }
  return { kind: "answer", answer: scores };
}

/** The address of myvariant.info's dbNSFP record of `variant` on GRCh38. The id is written as the
 *  Broad Institute's page writes it for every variant: `chr8:g.140300616T>G`. */
export function myvariantUrl(endpoint: string, variant: Coordinates): string {
  const id = `chr${variant.chrom}:g.${variant.pos}${variant.ref}>${variant.alt}`;
  return `${endpoint}${encodeURIComponent(id)}?fields=dbnsfp&size=10&assembly=hg38`;
}

/** The fields of a dbNSFP record that the table shows, as the Broad Institute's page reads them. */
const DBNSFP_FIELDS: readonly [keyof MyvariantScores, string, string][] = [
  ["revel", "revel", "score"],
  ["cadd", "cadd", "phred"],
  ["alphaMissense", "alphamissense", "score"],
  ["sift", "sift", "score"],
];

/** myvariant.info's answer to one request. A variant it has no record of, which it answers with
 *  the status 404, is an answer with no score, and so is a record without dbNSFP's part. A field
 *  that holds a list counts by its first entry, and one that is no number is left out. */
export function readMyvariant(
  status: number,
  body: unknown,
): Outcome<MyvariantScores> {
  if (status === 404) return { kind: "answer", answer: {} };
  const said = saidError(body);
  if (said !== undefined) return { kind: "error", message: said };
  if (status < 200 || status >= 300) return { kind: "failed", status };
  if (!isObject(body)) return { kind: "unreadable" };
  const { dbnsfp } = body;
  if (dbnsfp === undefined || dbnsfp === null) {
    return { kind: "answer", answer: {} };
  }
  if (!isObject(dbnsfp)) return { kind: "unreadable" };
  const scores: MyvariantScores = {};
  for (const [key, method, field] of DBNSFP_FIELDS) {
    const held = dbnsfp[method];
    if (!isObject(held)) continue;
    const stated: unknown = held[field];
    const value = numberOf(Array.isArray(stated) ? stated[0] : stated);
    if (value !== undefined) scores[key] = value;
  }
  return { kind: "answer", answer: scores };
}

export type OtherMethod =
  | "alphaGenomeAvi"
  | "alphaMissense"
  | "cadd"
  | "phylop"
  | "polyphenMax"
  | "primateAi3d"
  | "promoterAi"
  | "revelMax"
  | "siftMax";

/** The methods in the order and under the names of the table of the Broad Institute's page, each
 *  with the sources that can hold its score. Where two hold one, the first is shown. */
export const OTHER_METHODS: readonly {
  method: OtherMethod;
  label: string;
  sources: readonly ScoreSource[];
}[] = [
  {
    method: "alphaGenomeAvi",
    label: "AlphaGenome Variant Impact (AVI)",
    sources: ["scoreLookup"],
  },
  {
    method: "alphaMissense",
    label: "AlphaMissense",
    sources: ["scoreLookup", "myvariant"],
  },
  { method: "cadd", label: "CADD", sources: ["gnomad", "myvariant"] },
  { method: "phylop", label: "PhyloP", sources: ["gnomad"] },
  { method: "polyphenMax", label: "PolyPhen (max)", sources: ["gnomad"] },
  { method: "primateAi3d", label: "PrimateAI-3D", sources: ["scoreLookup"] },
  { method: "promoterAi", label: "PromoterAI", sources: ["scoreLookup"] },
  { method: "revelMax", label: "REVEL", sources: ["gnomad", "myvariant"] },
  { method: "siftMax", label: "SIFT (max)", sources: ["gnomad", "myvariant"] },
];

/** One source's state for the table: not answered yet, no answer the page can read, or its
 *  scores. */
export type Asked<T> =
  | { state: "pending" }
  | { state: "failed" }
  | { state: "answered"; scores: T };

/** One row of the table: a method's score from the first of its sources that holds one. */
export interface OtherScoreRow {
  method: OtherMethod;
  label: string;
  /** The score as the Broad Institute's page writes it. */
  score: string;
  /** What that page writes after the score: where a PHRED score ranks, or the gene's threshold.
   *  Empty for a method with nothing to add. */
  detail: string;
  source: ScoreSource;
  /** PromoterAI's shade, at its authors' two cut-offs on the score as shown: 2 from 0.5 either
   *  way, 1 from 0.1. 0 for every other method. */
  shade: 0 | 1 | 2;
}

export interface OtherScoresTable {
  /** In the order of `OTHER_METHODS`. A method has no row while a source ahead of the one that
   *  holds its score has not answered. */
  rows: OtherScoreRow[];
  /** The names of the methods that a source still to answer may hold. */
  waiting: string[];
  /** The names of the methods that no source holds, every source of theirs having answered or
   *  failed. */
  missing: string[];
  /** Each source that failed, with the names in `missing` that it could have held, which may be
   *  none. */
  unanswered: { source: ScoreSource; labels: string[] }[];
  /** Each table whose query the score look-up reports as failed, in the service's words, with
   *  the names in `missing` that the table could have held. */
  failedTables: { table: string; message: string; labels: string[] }[];
  /** The names in `missing` that are known to have no score: no source of theirs failed, and no
   *  table that could hold them. */
  unavailable: string[];
}

/** The three sources' states. */
export interface AskedSources {
  scoreLookup: Asked<OtherScores>;
  gnomad: Asked<GnomadScores>;
  myvariant: Asked<MyvariantScores>;
}

type Shown = Pick<OtherScoreRow, "score" | "detail" | "shade">;

/** A score of gnomAD's or dbNSFP's as the Broad Institute's page writes it: to three decimals,
 *  without the zeros at the end. */
function threeDecimals(score: number | undefined): Shown | undefined {
  return score === undefined
    ? undefined
    : { score: String(Number(score.toFixed(3))), detail: "", shade: 0 };
}

function fromScoreLookup(
  method: OtherMethod,
  scores: OtherScores,
): Shown | undefined {
  switch (method) {
    case "alphaGenomeAvi": {
      const avi = scores.alphaGenomeAvi;
      if (avi === undefined) return undefined;
      // The PHRED score is -10·log10(p), where p is the share of GRCh38 single-base changes that
      // score higher.
      const top = 100 * 10 ** (-avi.phredScore / 10);
      return {
        score: avi.phredScore.toFixed(2),
        detail: `(top ${top.toFixed(1)}% of all SNVs)`,
        shade: 0,
      };
    }
    case "alphaMissense":
      return scores.alphaMissense === undefined
        ? undefined
        : { score: String(scores.alphaMissense.score), detail: "", shade: 0 };
    case "primateAi3d": {
      const primate = scores.primateAi3d;
      return primate === undefined
        ? undefined
        : {
            score: primate.percentile.toFixed(2),
            detail: `(gene-specific threshold: ${primate.genePercentileThreshold.toFixed(2)})`,
            shade: 0,
          };
    }
    case "promoterAi": {
      if (scores.promoterAi === undefined) return undefined;
      const score = scores.promoterAi.score.toFixed(2);
      const size = Math.abs(Number(score));
      return {
        score,
        detail: "",
        shade: size >= 0.5 ? 2 : size >= 0.1 ? 1 : 0,
      };
    }
    default:
      return undefined;
  }
}

function fromGnomad(
  method: OtherMethod,
  scores: GnomadScores,
): Shown | undefined {
  switch (method) {
    case "cadd":
    case "phylop":
    case "polyphenMax":
    case "revelMax":
    case "siftMax":
      return threeDecimals(scores[method]);
    default:
      return undefined;
  }
}

function fromMyvariant(
  method: OtherMethod,
  scores: MyvariantScores,
): Shown | undefined {
  switch (method) {
    case "alphaMissense":
      return threeDecimals(scores.alphaMissense);
    case "cadd":
      return threeDecimals(scores.cadd);
    case "revelMax":
      return threeDecimals(scores.revel);
    case "siftMax":
      return threeDecimals(scores.sift);
    default:
      return undefined;
  }
}

/** What `source` says of `method`: that it has not answered, that it failed, or the score it
 *  holds, which may be none. */
function held(
  method: OtherMethod,
  source: ScoreSource,
  asked: AskedSources,
): "pending" | "failed" | Shown | undefined {
  switch (source) {
    case "scoreLookup":
      return asked.scoreLookup.state === "answered"
        ? fromScoreLookup(method, asked.scoreLookup.scores)
        : asked.scoreLookup.state;
    case "gnomad":
      return asked.gnomad.state === "answered"
        ? fromGnomad(method, asked.gnomad.scores)
        : asked.gnomad.state;
    case "myvariant":
      return asked.myvariant.state === "answered"
        ? fromMyvariant(method, asked.myvariant.scores)
        : asked.myvariant.state;
  }
}

const SOURCES: readonly ScoreSource[] = ["scoreLookup", "gnomad", "myvariant"];

/** The methods that each GRCh38 table of the Broad Institute's score look-up holds, under the
 *  name the service gives the table where its query failed (`lookup.js` of that service). */
const SCORE_LOOKUP_TABLES: ReadonlyMap<string, readonly OtherMethod[]> =
  new Map([
    ["AlphaGenome AVI", ["alphaGenomeAvi"]],
    ["AlphaMissense", ["alphaMissense"]],
    ["PrimateAI-3D and PromoterAI", ["primateAi3d", "promoterAi"]],
  ]);

/** The methods a failed table of the score look-up could have held. A table under a name the
 *  page does not know could have held any method of that service. */
function methodsOfTable(table: string): readonly OtherMethod[] {
  return (
    SCORE_LOOKUP_TABLES.get(table) ??
    OTHER_METHODS.filter(({ sources }) => sources.includes("scoreLookup")).map(
      ({ method }) => method,
    )
  );
}

/** Where one method stands: its score from the first source that holds one, or that a source
 *  ahead of any score has not answered, or that no source holds one, with the sources that
 *  failed. */
function standing(
  method: OtherMethod,
  sources: readonly ScoreSource[],
  asked: AskedSources,
):
  | { kind: "shown"; shown: Shown; source: ScoreSource }
  | { kind: "waiting" }
  | { kind: "missing"; failed: ScoreSource[] } {
  const failed: ScoreSource[] = [];
  for (const source of sources) {
    const said = held(method, source, asked);
    if (said === "pending") return { kind: "waiting" };
    if (said === "failed") failed.push(source);
    else if (said !== undefined) return { kind: "shown", shown: said, source };
  }
  return { kind: "missing", failed };
}

/** The table as the three sources' states fill it. */
export function otherScoresTable(asked: AskedSources): OtherScoresTable {
  const rows: OtherScoreRow[] = [];
  const waiting: string[] = [];
  const missing: {
    method: OtherMethod;
    label: string;
    failed: ScoreSource[];
  }[] = [];
  for (const { method, label, sources } of OTHER_METHODS) {
    const stands = standing(method, sources, asked);
    if (stands.kind === "shown") {
      rows.push({ method, label, ...stands.shown, source: stands.source });
    } else if (stands.kind === "waiting") {
      waiting.push(label);
    } else {
      missing.push({ method, label, failed: stands.failed });
    }
  }
  const failedTables = (
    asked.scoreLookup.state === "answered"
      ? asked.scoreLookup.scores.failedTables
      : []
  ).map(({ table, message }) => {
    const held = methodsOfTable(table);
    return {
      table,
      message,
      methods: missing
        .filter(({ method }) => held.includes(method))
        .map(({ method }) => method),
    };
  });
  const label = (method: OtherMethod): string =>
    missing.find((one) => one.method === method)?.label ?? method;
  return {
    rows,
    waiting,
    missing: missing.map((one) => one.label),
    unanswered: SOURCES.filter(
      (source) => asked[source].state === "failed",
    ).map((source) => ({
      source,
      labels: missing
        .filter(({ failed }) => failed.includes(source))
        .map((one) => one.label),
    })),
    failedTables: failedTables.map(({ table, message, methods }) => ({
      table,
      message,
      labels: methods.map(label),
    })),
    unavailable: missing
      .filter(
        ({ method, failed }) =>
          failed.length === 0 &&
          !failedTables.some(({ methods }) => methods.includes(method)),
      )
      .map((one) => one.label),
  };
}
