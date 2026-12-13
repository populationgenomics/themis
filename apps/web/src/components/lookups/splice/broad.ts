import {
  type Coordinates,
  type Position,
  positionId,
  variantId,
} from "./variant-input";

// What the look-up asks of the Broad Institute's three public services, and how it reads what they
// answer. An answer is a third party's data on a page that runs with a curator's sign-in: every
// value is read here as a number or a string, and an answer that does not have the expected form
// is `unreadable` as a whole, so the page draws no part of it.

/** One request to an outside service: its answer's status and, where the body is JSON, its body.
 *  A request with `post` is a POST of that JSON text; every other is a GET. */
export type FetchJson = (
  url: string,
  signal: AbortSignal,
  post?: { body: string },
) => Promise<{ status: number; body: unknown }>;

/** `fetch` as the page asks an outside service: with no cookie of Themis, no referrer, and no
 *  redirect followed, so a request ends where the page's policy admitted it. A body that is not
 *  JSON is `undefined`. */
export const fetchJson: FetchJson = async (url, signal, post) => {
  const response = await fetch(url, {
    signal,
    credentials: "omit",
    redirect: "error",
    referrerPolicy: "no-referrer",
    ...(post === undefined
      ? {}
      : {
          method: "POST",
          headers: {
            "content-type": "application/json",
            accept: "application/json",
          },
          body: post.body,
        }),
  });
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    body = undefined;
  }
  return { status: response.status, body };
};

/** What a service said. */
export type Outcome<Answer> =
  | { kind: "answer"; answer: Answer }
  /** The service's own account of why it gives no scores, which arrives inside a 200 as well as
   *  under an error status. */
  | { kind: "error"; message: string }
  /** The page did not ask the service, and `message` says why. */
  | { kind: "notAsked"; message: string }
  /** An error status with no account of it. */
  | { kind: "failed"; status: number }
  /** An answer that does not have the form the page reads. */
  | { kind: "unreadable" };

type Json = Record<string, unknown>;

function isObject(value: unknown): value is Json {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** A number, or a string that writes one in plain decimals, as the services send their scores. */
function numberOf(value: unknown): number | undefined {
  if (typeof value === "number") {
    return Number.isFinite(value) ? value : undefined;
  }
  if (typeof value !== "string" || !/^-?\d+(\.\d+)?$/.test(value)) {
    return undefined;
  }
  return Number(value);
}

/** A score or a change of one: a number from -1 to 1. */
function scoreOf(value: unknown): number | undefined {
  const parsed = numberOf(value);
  return parsed !== undefined && parsed >= -1 && parsed <= 1
    ? parsed
    : undefined;
}

/** The largest window the services take, which bounds every offset from the variant
 *  (`MAX_DISTANCE_LIMIT` of the services). */
const MAX_OFFSET = 10_000;

function offsetOf(value: unknown): number | undefined {
  const parsed = integerOf(value);
  return parsed !== undefined && Math.abs(parsed) <= MAX_OFFSET
    ? parsed
    : undefined;
}

function coordinateOf(value: unknown): number | undefined {
  const parsed = integerOf(value);
  return parsed !== undefined && parsed >= 1 ? parsed : undefined;
}

function integerOf(value: unknown): number | undefined {
  const parsed = numberOf(value);
  return parsed !== undefined && Number.isSafeInteger(parsed)
    ? parsed
    : undefined;
}

function stringOf(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined;
}

/** Raised inside a reader where a field does not have its form. */
class Unreadable extends Error {}

function need<T>(value: T | undefined): T {
  if (value === undefined) throw new Unreadable();
  return value;
}

/** How a transcript ranks among its gene's: MANE Select, MANE Plus Clinical, canonical, or none. */
export type TranscriptPriority = "MS" | "MP" | "C" | "N";
const PRIORITIES: readonly string[] = ["MS", "MP", "C", "N"];

/** A transcript as both prediction services describe it. */
export interface Transcript {
  geneName: string;
  geneId: string;
  transcriptId: string;
  /** The RefSeq accessions of the transcript; empty where the service states none. */
  refseqIds: string[];
  priority: TranscriptPriority;
  strand: "+" | "-";
  /** The Gencode biotype, as `protein_coding`. */
  type: string;
}

/** One effect of one transcript: the change in the score, where it is strongest as an offset from
 *  the variant in bases, and the score with each allele. */
export interface Effect {
  delta: number;
  position: number;
  ref: number;
  alt: number;
}

export type SpliceAiEffect =
  | "acceptorLoss"
  | "donorLoss"
  | "acceptorGain"
  | "donorGain";
export type PangolinEffect = "spliceLoss" | "spliceGain";

/** The effects in the order of the tables of the Broad Institute's page, each with its label there
 *  and the letters of its fields in the service's answer. */
export const SPLICEAI_EFFECTS: readonly {
  effect: SpliceAiEffect;
  label: string;
  key: string;
}[] = [
  { effect: "acceptorLoss", label: "Acceptor loss", key: "AL" },
  { effect: "donorLoss", label: "Donor loss", key: "DL" },
  { effect: "acceptorGain", label: "Acceptor gain", key: "AG" },
  { effect: "donorGain", label: "Donor gain", key: "DG" },
];
export const PANGOLIN_EFFECTS: readonly {
  effect: PangolinEffect;
  label: string;
  key: string;
}[] = [
  { effect: "spliceLoss", label: "Splice loss", key: "SL" },
  { effect: "spliceGain", label: "Splice gain", key: "SG" },
];

export interface ScoredTranscript<E extends string> extends Transcript {
  effects: Record<E, Effect>;
}

/** The scores of one position near the variant with each allele, for the genome view. */
export interface SpliceAiPosition {
  pos: number;
  refAcceptor: number;
  altAcceptor: number;
  refDonor: number;
  altDonor: number;
}
export interface PangolinPosition {
  pos: number;
  refLoss: number;
  altLoss: number;
  refGain: number;
  altGain: number;
}

/** A prediction service's answer. `pos`, `ref` and `alt` are the variant as the service scored it,
 *  which it may write shorter than it was asked; every position of the answer is counted from
 *  there. */
export interface PredictionAnswer<E extends string, P> {
  chrom: string;
  pos: number;
  ref: string;
  alt: string;
  transcripts: ScoredTranscript<E>[];
  /** Every position whose score the variant changes, on one transcript. */
  positions: P[];
  /** The strand and the id of that transcript; null where the answer has no such positions. */
  positionsOf: { transcriptId: string; strand: "+" | "-" } | null;
}
export type PangolinAnswer = PredictionAnswer<PangolinEffect, PangolinPosition>;

/** A stretch of a protein as SAI-10k-calc shows it: the residues in view, with the count of those
 *  left out before and after them. */
export interface ProteinWindow {
  prefixHiddenAa: number;
  visibleAa: string;
  /** The residues that change. Null: the window marks no change. Empty: a change site that holds
   *  no residue on this side, as the original protein's at an insertion. */
  changedAa: string | null;
  trailingVisibleAa: string;
  suffixHiddenAa: number;
  totalAa: number;
}

/** What SAI-10k-calc says one predicted aberration is, in the parts the Broad Institute's page
 *  writes it from. */
export interface Sai10kDescription {
  /** As `Exon 11 skipping`. */
  label: string;
  sizeBp: number | null;
  sizeIsCoding: boolean;
  consequence: string | null;
  /** As `frameshift` or `in-frame`. */
  status: string | null;
  introducesStopCodon: boolean;
  extendsPastNativeStop: boolean;
}

export interface Sai10kAberration {
  description: Sai10kDescription;
  frameshift: boolean;
  /** The alternate score of a cryptic site; null for every other kind of aberration. */
  altScore: number | null;
  wtProtein: ProteinWindow | null;
  alteredProtein: ProteinWindow | null;
}

/** The SAI-10k-calc part of the SpliceAI service's answer: the splicing aberrations that
 *  calculator predicts from SpliceAI1's scores on one transcript. */
export type Sai10k =
  /** The predictions in the order of the Broad Institute's page: cryptic sites by falling
   *  alternate score, every other one where the service put it. Empty where the calculator
   *  predicted none. */
  | {
      kind: "predictions";
      transcriptId: string | null;
      aberrations: Sai10kAberration[];
    }
  /** The service's own account of the calculator failing. */
  | { kind: "failed"; message: string }
  /** The answer has no such part. */
  | { kind: "none" }
  /** The answer has the part, in a form the page does not read. */
  | { kind: "unreadable" };

export interface SpliceAiAnswer
  extends PredictionAnswer<SpliceAiEffect, SpliceAiPosition> {
  sai10k: Sai10k;
}

function strandOf(value: unknown): "+" | "-" | undefined {
  return value === "+" || value === "-" ? value : undefined;
}

function transcriptOf(scores: Json): Transcript {
  const priority = need(stringOf(scores.t_priority));
  if (!PRIORITIES.includes(priority)) throw new Unreadable();
  const refseq = scores.t_refseq_ids;
  if (refseq !== null && refseq !== undefined && !Array.isArray(refseq)) {
    throw new Unreadable();
  }
  return {
    geneName: need(stringOf(scores.g_name)),
    geneId: need(stringOf(scores.g_id)),
    transcriptId: need(stringOf(scores.t_id)),
    refseqIds: (refseq ?? []).map((id: unknown) => need(stringOf(id))),
    priority: priority as TranscriptPriority,
    strand: need(strandOf(scores.t_strand)),
    type: need(stringOf(scores.t_type)),
  };
}

/** The positions an answer states scores for on one transcript, and which transcript that is. */
function scoredPositions<P>(
  body: Json,
  positionOf: (position: Json) => P,
): {
  positions: P[];
  positionsOf: { transcriptId: string; strand: "+" | "-" } | null;
} {
  // A service leaves the list out where it has no position to state.
  const positions = body.allNonZeroScores ?? [];
  if (!Array.isArray(positions)) throw new Unreadable();
  const transcriptId = stringOf(body.allNonZeroScoresTranscriptId);
  const strand = strandOf(body.allNonZeroScoresStrand);
  if (
    positions.length > 0 &&
    (transcriptId === undefined || strand === undefined)
  ) {
    throw new Unreadable();
  }
  return {
    positions: positions.map((one: unknown) => {
      if (!isObject(one)) throw new Unreadable();
      return positionOf(one);
    }),
    positionsOf:
      transcriptId === undefined || strand === undefined
        ? null
        : { transcriptId, strand },
  };
}

function prediction<E extends string, P>(
  body: Json,
  effectsOf: (scores: Json) => Record<E, Effect>,
  positionOf: (position: Json) => P,
): PredictionAnswer<E, P> {
  const scores = body.scores;
  if (!Array.isArray(scores)) throw new Unreadable();
  const { positions, positionsOf } = scoredPositions(body, positionOf);
  return {
    chrom: need(stringOf(body.chrom)),
    pos: need(coordinateOf(body.pos)),
    ref: need(stringOf(body.ref)),
    alt: need(stringOf(body.alt)),
    transcripts: scores.map((one: unknown) => {
      if (!isObject(one)) throw new Unreadable();
      return { ...transcriptOf(one), effects: effectsOf(one) };
    }),
    positions,
    positionsOf,
  };
}

function read<Answer>(
  status: number,
  body: unknown,
  answerOf: (body: Json) => Answer,
): Outcome<Answer> {
  if (
    isObject(body) &&
    typeof body.error === "string" &&
    body.error.trim() !== ""
  ) {
    return { kind: "error", message: body.error.trim() };
  }
  if (status < 200 || status >= 300) return { kind: "failed", status };
  if (!isObject(body)) return { kind: "unreadable" };
  try {
    return { kind: "answer", answer: answerOf(body) };
  } catch (error) {
    if (error instanceof Unreadable) return { kind: "unreadable" };
    throw error;
  }
}

function nullable<T>(
  value: unknown,
  of: (value: unknown) => T | undefined,
): T | null {
  return value === null || value === undefined ? null : need(of(value));
}

function booleanOf(value: unknown): boolean | undefined {
  return typeof value === "boolean" ? value : undefined;
}

function proteinWindow(value: unknown): ProteinWindow | null {
  if (!isObject(value)) return null;
  return {
    prefixHiddenAa: nullable(value.prefix_hidden_aa, integerOf) ?? 0,
    visibleAa: need(stringOf(value.visible_aa)),
    changedAa: nullable(value.changed_aa, stringOf),
    trailingVisibleAa: nullable(value.trailing_visible_aa, stringOf) ?? "",
    suffixHiddenAa: nullable(value.suffix_hidden_aa, integerOf) ?? 0,
    totalAa: need(integerOf(value.total_aa)),
  };
}

function sai10kAberration(value: unknown): Sai10kAberration | null {
  if (!isObject(value)) throw new Unreadable();
  const described = value.description;
  // The Broad Institute's page lists an aberration by its description, and none without one.
  if (described === null || described === undefined) return null;
  if (!isObject(described)) throw new Unreadable();
  return {
    description: {
      label: need(stringOf(described.label)),
      sizeBp: nullable(described.size_bp, integerOf),
      sizeIsCoding: nullable(described.size_is_coding, booleanOf) ?? false,
      consequence: nullable(described.consequence, stringOf),
      status: nullable(described.status, stringOf),
      introducesStopCodon:
        nullable(described.introduces_stop_codon, booleanOf) ?? false,
      extendsPastNativeStop:
        nullable(described.extends_past_native_stop, booleanOf) ?? false,
    },
    frameshift: nullable(value.frameshift, booleanOf) ?? false,
    altScore: nullable(value.alt_score, numberOf),
    wtProtein: proteinWindow(value.wt_protein_window),
    alteredProtein: proteinWindow(value.altered_protein_window),
  };
}

/** The aberrations in the order of the Broad Institute's page: those with an alternate score take
 *  the places such aberrations hold, the highest score first, and every other one stays in its
 *  place. */
function inListedOrder(aberrations: Sai10kAberration[]): Sai10kAberration[] {
  const scored = aberrations
    .filter((one) => one.altScore !== null)
    .sort((a, b) => (b.altScore ?? 0) - (a.altScore ?? 0));
  return aberrations.map((one) =>
    one.altScore === null ? one : (scored.shift() ?? one),
  );
}

/** The SAI-10k-calc part of the SpliceAI service's answer. A part in another form than the page
 *  reads is no part: the scores beside it are read all the same. */
function sai10kOf(body: Json): Sai10k {
  const failure = body.sai10kPredictionsError;
  if (typeof failure === "string" && failure.trim() !== "") {
    return { kind: "failed", message: failure.trim() };
  }
  const predictions = body.sai10kPredictions;
  if (predictions === null || predictions === undefined) {
    return { kind: "none" };
  }
  if (!isObject(predictions)) return { kind: "unreadable" };
  try {
    const listed = predictions.aberrations ?? [];
    if (!Array.isArray(listed)) throw new Unreadable();
    return {
      kind: "predictions",
      transcriptId: nullable(predictions.transcript_id, stringOf),
      aberrations: inListedOrder(
        listed.flatMap((one: unknown) => sai10kAberration(one) ?? []),
      ),
    };
  } catch (error) {
    if (error instanceof Unreadable) return { kind: "unreadable" };
    throw error;
  }
}

/** The SpliceAI service's answer to one request. */
export function readSpliceAi(
  status: number,
  body: unknown,
): Outcome<SpliceAiAnswer> {
  return read(status, body, (json) => ({
    ...prediction(
      json,
      (scores) =>
        Object.fromEntries(
          SPLICEAI_EFFECTS.map(({ effect, key }) => [
            effect,
            {
              delta: need(scoreOf(scores[`DS_${key}`])),
              position: need(offsetOf(scores[`DP_${key}`])),
              ref: need(scoreOf(scores[`DS_${key}_REF`])),
              alt: need(scoreOf(scores[`DS_${key}_ALT`])),
            },
          ]),
        ) as Record<SpliceAiEffect, Effect>,
      (position) => ({
        pos: need(coordinateOf(position.pos)),
        refAcceptor: need(scoreOf(position.RA)),
        altAcceptor: need(scoreOf(position.AA)),
        refDonor: need(scoreOf(position.RD)),
        altDonor: need(scoreOf(position.AD)),
      }),
    ),
    sai10k: sai10kOf(json),
  }));
}

/** The Pangolin service's answer to one request. */
export function readPangolin(
  status: number,
  body: unknown,
): Outcome<PangolinAnswer> {
  return read(status, body, (json) =>
    prediction(
      json,
      (scores) =>
        Object.fromEntries(
          PANGOLIN_EFFECTS.map(({ effect, key }) => [
            effect,
            {
              delta: need(scoreOf(scores[`DS_${key}`])),
              position: need(offsetOf(scores[`DP_${key}`])),
              ref: need(scoreOf(scores[`${key}_REF`])),
              alt: need(scoreOf(scores[`${key}_ALT`])),
            },
          ]),
        ) as Record<PangolinEffect, Effect>,
      (position) => ({
        pos: need(coordinateOf(position.pos)),
        refLoss: need(scoreOf(position.SL_REF)),
        altLoss: need(scoreOf(position.SL_ALT)),
        refGain: need(scoreOf(position.SG_REF)),
        altGain: need(scoreOf(position.SG_ALT)),
      }),
    ),
  );
}

/** The strongest site of one kind that a model predicts near a position with the reference
 *  sequence alone: its score, and where it lies as an offset from the position in bases. */
export interface ReferenceSite {
  score: number;
  position: number;
}

export type SpliceAiSiteKind = "acceptor" | "donor";
export type PangolinSiteKind = "spliceSite";

/** The kinds of site in the order of the tables of the Broad Institute's page, each with its label
 *  there and the names of its fields in the service's answer. */
export const SPLICEAI_SITES: readonly {
  site: SpliceAiSiteKind;
  label: string;
  score: string;
  position: string;
}[] = [
  {
    site: "acceptor",
    label: "Acceptor",
    score: "RA_MAX",
    position: "RA_MAX_POS",
  },
  { site: "donor", label: "Donor", score: "RD_MAX", position: "RD_MAX_POS" },
];
export const PANGOLIN_SITES: readonly {
  site: PangolinSiteKind;
  label: string;
  score: string;
  position: string;
}[] = [
  {
    site: "spliceSite",
    label: "Splice site",
    score: "S_REF",
    position: "DP_S",
  },
];

export interface ReferenceTranscript<S extends string> extends Transcript {
  sites: Record<S, ReferenceSite>;
}

/** The scores of one position near the one asked about, with the reference sequence. */
export interface SpliceAiReferencePosition {
  pos: number;
  acceptor: number;
  donor: number;
}
export interface PangolinReferencePosition {
  pos: number;
  score: number;
}

/** A prediction service's answer about a position with no alleles: for each transcript the
 *  strongest site of each kind within the max distance, scored on the reference sequence. */
export interface ReferenceAnswer<S extends string, P> {
  chrom: string;
  pos: number;
  transcripts: ReferenceTranscript<S>[];
  /** Every position the service states a score for, on one transcript. */
  positions: P[];
  /** The strand and the id of that transcript; null where the answer has no such positions. */
  positionsOf: { transcriptId: string; strand: "+" | "-" } | null;
}
export type SpliceAiReferenceAnswer = ReferenceAnswer<
  SpliceAiSiteKind,
  SpliceAiReferencePosition
>;
export type PangolinReferenceAnswer = ReferenceAnswer<
  PangolinSiteKind,
  PangolinReferencePosition
>;

function reference<S extends string, P>(
  body: Json,
  sites: readonly { site: S; score: string; position: string }[],
  positionOf: (position: Json) => P,
): ReferenceAnswer<S, P> {
  const scores = body.scores;
  if (!Array.isArray(scores)) throw new Unreadable();
  const { positions, positionsOf } = scoredPositions(body, positionOf);
  return {
    chrom: need(stringOf(body.chrom)),
    pos: need(coordinateOf(body.pos)),
    transcripts: scores.map((one: unknown) => {
      if (!isObject(one)) throw new Unreadable();
      return {
        ...transcriptOf(one),
        sites: Object.fromEntries(
          sites.map(({ site, score, position }) => [
            site,
            {
              score: need(scoreOf(one[score])),
              position: need(offsetOf(one[position])),
            },
          ]),
        ) as Record<S, ReferenceSite>,
      };
    }),
    positions,
    positionsOf,
  };
}

/** The SpliceAI service's answer to one request about a position with no alleles. */
export function readSpliceAiReference(
  status: number,
  body: unknown,
): Outcome<SpliceAiReferenceAnswer> {
  return read(status, body, (json) =>
    reference(json, SPLICEAI_SITES, (position) => ({
      pos: need(coordinateOf(position.pos)),
      acceptor: need(scoreOf(position.RA)),
      donor: need(scoreOf(position.RD)),
    })),
  );
}

/** The Pangolin service's answer to one request about a position with no alleles. */
export function readPangolinReference(
  status: number,
  body: unknown,
): Outcome<PangolinReferenceAnswer> {
  return read(status, body, (json) =>
    reference(json, PANGOLIN_SITES, (position) => ({
      pos: need(coordinateOf(position.pos)),
      score: need(scoreOf(position.S_REF)),
    })),
  );
}

/** The other scores of a variant, each present where the service's tables hold one. */
export interface OtherScores {
  alphaMissense?: { score: number };
  primateAi3d?: { percentile: number; genePercentileThreshold: number };
  promoterAi?: { score: number };
  alphaGenomeAvi?: { rawScore: number; phredScore: number };
  /** The tables whose look-up failed at the service, each with the service's message. */
  failedTables: { table: string; message: string }[];
}

function scoreRecord<K extends string>(
  value: unknown,
  keys: readonly K[],
): Record<K, number> | undefined {
  if (value === undefined) return undefined;
  if (!isObject(value)) throw new Unreadable();
  return Object.fromEntries(
    keys.map((key) => [key, need(numberOf(value[key]))]),
  ) as Record<K, number>;
}

/** The score look-up service's answer to one request. */
export function readOtherScores(
  status: number,
  body: unknown,
): Outcome<OtherScores> {
  return read(status, body, (json) => {
    const scores = json.scores;
    if (!isObject(scores)) throw new Unreadable();
    const { errors } = json;
    if (!Array.isArray(errors)) throw new Unreadable();
    return {
      alphaMissense: scoreRecord(scores.alphamissense, ["score"]),
      primateAi3d: scoreRecord(scores.primateai3d, [
        "percentile",
        "genePercentileThreshold",
      ]),
      promoterAi: scoreRecord(scores.promoterai, ["score"]),
      alphaGenomeAvi: scoreRecord(scores.alphagenome_avi, [
        "rawScore",
        "phredScore",
      ]),
      failedTables: errors.map((one: unknown) => {
        if (!isObject(one)) throw new Unreadable();
        return {
          table: need(stringOf(one.table)),
          message: need(stringOf(one.message)),
        };
      }),
    };
  });
}

/** The options of the two prediction services. */
export interface PredictionOptions {
  distance: number;
  mask: boolean;
}

/** The longest query the Broad Institute's services take: their front server answers a longer
 *  request line with a page that is no JSON (`MAX_QUERY_STRING_LENGTH` of the Broad Institute's
 *  page). */
export const MAX_QUERY_LENGTH = 4000;

/** The address of one request to a prediction service for a variant, or null where the variant
 *  makes the request longer than the service takes. */
export function predictionUrl(
  endpoint: string,
  variant: Coordinates,
  options: PredictionOptions,
): string | null {
  const query = new URLSearchParams({
    hg: "38",
    bc: "basic",
    distance: String(options.distance),
    mask: options.mask ? "1" : "0",
    variant: variantId(variant),
  }).toString();
  return query.length > MAX_QUERY_LENGTH ? null : `${endpoint}?${query}`;
}

/** The address of one request to a prediction service for a position with no alleles. The
 *  services take no masking for it, since masking is of a change. */
export function referenceUrl(
  endpoint: string,
  position: Position,
  distance: number,
): string {
  const query = new URLSearchParams({
    hg: "38",
    bc: "basic",
    distance: String(distance),
    variant: positionId(position),
  });
  return `${endpoint}?${query}`;
}

/** The address of one request to the score look-up service for a variant. */
export function otherScoresUrl(endpoint: string, variant: Coordinates): string {
  const query = new URLSearchParams({
    hg: "38",
    chrom: `chr${variant.chrom}`,
    pos: String(variant.pos),
    ref: variant.ref,
    alt: variant.alt,
  });
  return `${endpoint}?${query}`;
}

/** What the page says where a service gave no answer it can draw, by the service's name. */
export function failureText(
  service: string,
  outcome: Exclude<Outcome<unknown>, { kind: "answer" }>,
): string {
  switch (outcome.kind) {
    case "error":
    case "notAsked":
      return outcome.message;
    case "failed":
      return `${service} answered with an error and no explanation (status ${outcome.status}).`;
    case "unreadable":
      return `${service} sent an answer that this page could not read, so the page shows nothing from that answer.`;
  }
}

/** The transcript priorities in the order of their rank, highest first. */
const PRIORITY_RANK: Record<TranscriptPriority, number> = {
  MS: 3,
  MP: 2,
  C: 1,
  N: 0,
};

/** Transcripts in the order of the Broad Institute's page: the MANE transcripts first, then
 *  protein-coding before the others, then by rank, then the larger `sum` of scores first. */
function inPageOrder<T extends Transcript>(
  transcripts: readonly T[],
  sum: (transcript: T) => number,
): T[] {
  const key = (transcript: T): number =>
    100 * (transcript.priority.startsWith("M") ? 0 : 1) +
    10 * (transcript.type === "protein_coding" ? 0 : 1) -
    PRIORITY_RANK[transcript.priority] -
    0.001 * sum(transcript);
  return [...transcripts].sort((a, b) => key(a) - key(b));
}

/** The transcripts of a variant's answer in the order of the Broad Institute's page, the larger
 *  changes first among transcripts that rank alike. */
export function sortedTranscripts<E extends string>(
  transcripts: readonly ScoredTranscript<E>[],
): ScoredTranscript<E>[] {
  return inPageOrder(transcripts, (transcript) => {
    const effects: Effect[] = Object.values(transcript.effects);
    return effects.reduce((total, effect) => total + Math.abs(effect.delta), 0);
  });
}

/** The transcripts of a position's answer in the same order, the stronger sites first among
 *  transcripts that rank alike. */
export function sortedReferenceTranscripts<S extends string>(
  transcripts: readonly ReferenceTranscript<S>[],
): ReferenceTranscript<S>[] {
  return inPageOrder(transcripts, (transcript) => {
    const sites: ReferenceSite[] = Object.values(transcript.sites);
    return sites.reduce((total, site) => total + Math.abs(site.score), 0);
  });
}

/** What the transcripts that the tables show first are called: MANE Select where either service
 *  names one, else MANE Plus Clinical, else canonical. Null where no transcript of either answer
 *  has a rank, and the tables show all. */
export function mainTranscriptLabel(
  answers: readonly (readonly Transcript[])[],
): string | null {
  const priorities = new Set(
    answers.flat().map((transcript) => transcript.priority),
  );
  if (priorities.has("MS")) return "MANE Select";
  if (priorities.has("MP")) return "MANE Plus Clinical";
  if (priorities.has("C")) return "Canonical";
  return null;
}

/** Whether a table shows `transcript` before "all transcripts" is chosen: a MANE transcript always,
 *  and a canonical one where the same table holds no MANE Select transcript. */
export function isMainTranscript(
  transcript: Transcript,
  table: readonly Transcript[],
): boolean {
  if (transcript.priority === "N") return false;
  return (
    transcript.priority !== "C" ||
    !table.some((other) => other.priority === "MS")
  );
}

/** How a transcript's rank reads beside it; empty for a transcript with none. */
export const PRIORITY_LABEL: Record<TranscriptPriority, string> = {
  MS: "MANE Select",
  MP: "MANE Plus Clinical",
  C: "Canonical",
  N: "",
};
