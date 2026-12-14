import type {
  PredictSpliceAi2Response,
  SpliceAi2Gene,
  SpliceAi2Site,
} from "@/models/splice";

// SpliceAI2's answer as the look-up's table and its genome panels read it: one group of four rows
// for each strand, in the order of the Broad Institute's tables, each row's value in one of the
// three forms the evidence service's answer distinguishes (schema/proto/themis/rpc/splice.proto).
// A row with numbers has up to three sites, the strongest first.

/** How many sites of an effect an answer lists at most, and a computed answer always. */
const LISTED_SITES = 3;

export type Spliceai2EffectKind =
  | "acceptorLoss"
  | "donorLoss"
  | "acceptorGain"
  | "donorGain";

/** The four effects in the order of the tables, each with its label. */
export const SPLICEAI2_EFFECTS: readonly {
  effect: Spliceai2EffectKind;
  label: string;
}[] = [
  { effect: "acceptorLoss", label: "Acceptor loss" },
  { effect: "donorLoss", label: "Donor loss" },
  { effect: "acceptorGain", label: "Acceptor gain" },
  { effect: "donorGain", label: "Donor gain" },
];

/** The sites of a row that has numbers: the strongest, and after it the weaker ones in their
 *  order. */
export type Spliceai2RowSites = readonly [SpliceAi2Site, ...SpliceAi2Site[]];

/** A row's value. */
export type Spliceai2Cell =
  /** Numbers from Illumina's precomputed scores: the effect's sites at or above their cutoff. */
  | { form: "precomputed"; sites: Spliceai2RowSites }
  /** Illumina scored every site of the effect below the cutoff, and Themis keeps neither a number
   *  nor a position. */
  | { form: "belowCutoff"; cutoff: number }
  /** Numbers from a run of the model, which no cutoff bounds: the effect's three strongest
   *  sites. */
  | { form: "computed"; sites: Spliceai2RowSites };

export interface Spliceai2Row {
  effect: Spliceai2EffectKind;
  label: string;
  cell: Spliceai2Cell;
}

export interface Spliceai2Strand {
  strand: "+" | "-";
  genes: SpliceAi2Gene[];
  rows: Spliceai2Row[];
}

/** An answer as the section draws it. */
export interface Spliceai2Table {
  source: "precomputed" | "computed";
  /** SpliceAI2's release that the scores are from, as the answer states it: `2.0`. */
  release: string;
  strands: Spliceai2Strand[];
}

function strandSign(strand: number): "+" | "-" {
  if (strand === 1) return "+";
  if (strand === -1) return "-";
  throw new Error(`a SpliceAI2 answer states the strand ${strand}`);
}

/** The sites of one effect as the answer lists them. Raises for a list that is not strongest
 *  first. */
function listed(
  sites: readonly SpliceAi2Site[],
  effect: Spliceai2EffectKind,
): readonly SpliceAi2Site[] {
  const deltas = sites.map((site) => site.deltaScore);
  if (deltas.some((delta, index) => index > 0 && delta > deltas[index - 1])) {
    throw new Error(
      `a SpliceAI2 answer lists the sites of ${effect} with the scores [${deltas.join(", ")}], not strongest first`,
    );
  }
  return sites;
}

/** The table of an answer. Raises for an answer that breaks its contract: one with neither kind of
 *  scores, no release, no strand or one strand twice, a strand that is neither +1 nor -1, an
 *  effect whose sites are not strongest first, a precomputed effect with more than three sites or
 *  with a site below the cutoff, a computed effect with other than three sites, or a precomputed
 *  answer with no cutoff. */
export function spliceai2Table(
  response: PredictSpliceAi2Response,
): Spliceai2Table {
  const table = tableOf(response);
  if (table.release === "") {
    throw new Error("a SpliceAI2 answer states no release");
  }
  const strands = table.strands.map((strand) => strand.strand);
  if (strands.length === 0 || new Set(strands).size !== strands.length) {
    throw new Error(
      `a SpliceAI2 answer states the strands [${strands.join(", ")}]: none, or one twice`,
    );
  }
  return table;
}

function tableOf(response: PredictSpliceAi2Response): Spliceai2Table {
  const { answer } = response;
  switch (answer.case) {
    case "precomputed": {
      const cutoff = answer.value.scoreCutoff;
      if (!(cutoff > 0)) {
        throw new Error(
          `a precomputed SpliceAI2 answer states the cutoff ${cutoff}`,
        );
      }
      return {
        source: "precomputed",
        release: response.spliceai2Release,
        strands: answer.value.strands.map((strand) => ({
          strand: strandSign(strand.strand),
          genes: strand.genes,
          rows: SPLICEAI2_EFFECTS.map(({ effect, label }) => {
            const [strongest, ...weaker] = listed(strand[effect], effect);
            if (strongest === undefined) {
              return { effect, label, cell: { form: "belowCutoff", cutoff } };
            }
            if (weaker.length >= LISTED_SITES) {
              throw new Error(
                `a precomputed SpliceAI2 answer lists ${weaker.length + 1} sites of ${effect}`,
              );
            }
            if (strand[effect].some((site) => site.deltaScore < cutoff)) {
              throw new Error(
                `a precomputed SpliceAI2 answer lists a site of ${effect} below its cutoff ${cutoff}`,
              );
            }
            return {
              effect,
              label,
              cell: { form: "precomputed", sites: [strongest, ...weaker] },
            };
          }),
        })),
      };
    }
    case "computed":
      return {
        source: "computed",
        release: response.spliceai2Release,
        strands: answer.value.strands.map((strand) => ({
          strand: strandSign(strand.strand),
          genes: strand.genes,
          rows: SPLICEAI2_EFFECTS.map(({ effect, label }) => {
            const [strongest, ...weaker] = listed(strand[effect], effect);
            if (strongest === undefined || weaker.length !== LISTED_SITES - 1) {
              throw new Error(
                `a computed SpliceAI2 answer lists ${strand[effect].length} sites of ${effect}`,
              );
            }
            return {
              effect,
              label,
              cell: { form: "computed", sites: [strongest, ...weaker] },
            };
          }),
        })),
      };
    default:
      throw new Error("a SpliceAI2 answer holds neither kind of scores");
  }
}

/** The table of an answer, or null for an answer that breaks its contract, which is logged and of
 *  which the page then draws no part. */
export function drawableTable(
  response: PredictSpliceAi2Response,
): Spliceai2Table | null {
  try {
    return spliceai2Table(response);
  } catch (error) {
    console.error("a SpliceAI2 answer the look-up cannot draw", error);
    return null;
  }
}

/** One marker of the genome view's SpliceAI2 panels: one site of one effect on one strand. */
export interface Spliceai2Marker {
  /** The site's coordinate: the variant's position plus the site's distance. */
  pos: number;
  strand: "+" | "-";
  effect: Spliceai2EffectKind;
  /** The change in the site's score, negative for a loss. */
  delta: number;
  /** The site's score with the reference and with the alternate allele, as the answer states
   *  them: an acceptor's scores for an acceptor's effect, a donor's for a donor's. */
  referenceScore: number;
  alternateScore: number;
}

/** The sites of an answer that have a position: every site of every effect, which leaves out the
 *  effects below the precomputed cutoff, for which Themis keeps none. At most twelve for each
 *  strand. */
export function spliceai2Sites(
  table: Spliceai2Table,
  variantPos: number,
): Spliceai2Marker[] {
  return table.strands.flatMap(({ strand, rows }) =>
    rows.flatMap(({ effect, cell }) =>
      cell.form === "belowCutoff"
        ? []
        : cell.sites.map((site) => ({
            pos: variantPos + site.distance,
            strand,
            effect,
            delta:
              effect === "acceptorLoss" || effect === "donorLoss"
                ? -site.deltaScore
                : site.deltaScore,
            referenceScore: site.referenceScore,
            alternateScore: site.alternateScore,
          })),
    ),
  );
}
