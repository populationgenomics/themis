"use client";

import type { UseQueryResult } from "@tanstack/react-query";
import { cn } from "@/lib/utils";
import { failureText, type OtherScores, type Outcome } from "./broad";
import { alphaGenomeUrl } from "./links";
import {
  type Asked,
  type GnomadScores,
  type MyvariantScores,
  type OtherMethod,
  otherScoresTable,
  type ScoreSource,
  SOURCE_NAME,
} from "./other-scores";
import {
  CELL,
  HEAD_CELL,
  Hinted,
  HintText,
  NUMBER,
  Outside,
  PlainButton,
  TABLE,
  TableFrame,
} from "./parts";
import { SHADE_CLASS } from "./shading";
import { VariantCell } from "./variant-cell";
import type { Coordinates } from "./variant-input";

// The last table of scores, as on the Broad Institute's page: one row for each other method that
// has a score for the variant, and a closing row that names the methods without one. The scores
// come from three public services that this browser asks (other-scores.ts); the last column says
// which one gave each. The page shows the scores and no reading of them: the Broad Institute's
// page adds ACMG points and shades by them, which this table leaves out.

type Query<T> = UseQueryResult<Outcome<T>>;

function stateOf<T>(query: Query<T>): Asked<T> {
  if (query.isPending || query.isFetching) return { state: "pending" };
  return query.data?.kind === "answer"
    ? { state: "answered", scores: query.data.answer }
    : { state: "failed" };
}

/** A source as a sentence names it. */
const SOURCE_IN_WORDS: Record<ScoreSource, string> = {
  scoreLookup: "the Broad Institute's score look-up service",
  gnomad: "gnomAD",
  myvariant: "myvariant.info",
};
/** The same at the start of a sentence. */
const SOURCE_AT_START: Record<ScoreSource, string> = {
  ...SOURCE_IN_WORDS,
  scoreLookup: "The Broad Institute's score look-up service",
};

/** Why a source gave no scores: that the browser could not reach it, or what it answered. */
function whyUnanswered(source: ScoreSource, query: Query<unknown>): string {
  const outcome = query.data;
  if (query.isError || outcome === undefined || outcome.kind === "answer") {
    return `This browser could not reach ${SOURCE_IN_WORDS[source]}.`;
  }
  return outcome.kind === "error"
    ? `${SOURCE_AT_START[source]} says: ${outcome.message}`
    : failureText(SOURCE_AT_START[source], outcome);
}

/** What a method's name says on hover. The methods without an entry say nothing more. */
const METHOD_HINT: Partial<Record<OtherMethod, string>> = {
  alphaGenomeAvi:
    "AlphaGenome Variant Impact (AVI) combines AlphaGenome's regulatory predictions with AlphaMissense, protein-truncation annotations and conservation to score coding and non-coding SNVs. The PHRED score ranks the variant among all possible GRCh38 SNVs: a score of 10 is in the top 10%, a score of 20 is in the top 1%, and a score of 30 is in the top 0.1%. The authors do not define a threshold. Google DeepMind precomputed the scores, and the scores are for research use only.",
  primateAi3d:
    "The PrimateAI-3D score is a percentile. The table also shows the threshold that the authors of PrimateAI-3D provide for the gene.",
  promoterAi:
    "A PromoterAI score ranges from -1 to 1. A score of 0 means no effect, a negative score means under-expression, and a positive score means over-expression. The table shades scores from ±0.1, which is the authors' cut-off for high sensitivity, and from ±0.5, which is the authors' cut-off for high precision.",
};

const SOURCES_HINT =
  "The Broad Institute's score look-up service reads AlphaGenome Variant Impact, AlphaMissense, PrimateAI-3D and PromoterAI scores from public tables of precomputed scores. If these tables have no AlphaMissense score, the AlphaMissense score comes from myvariant.info. CADD, REVEL and SIFT scores come from gnomAD, or from myvariant.info if gnomAD has no score. PhyloP and PolyPhen scores come only from gnomAD. The page asks each source about the variant exactly as it is written here.";

const listed = new Intl.ListFormat("en-US", {
  style: "long",
  type: "conjunction",
});

/** PromoterAI's two shades, in the yellow and the red of the predictor tables. */
const PROMOTER_SHADE = { 0: "", 1: SHADE_CLASS[2], 2: SHADE_CLASS[3] } as const;

export function OtherScoresTable({
  asked,
  scoreLookup,
  gnomad,
  myvariant,
}: {
  /** The variant every source was asked about. */
  asked: Coordinates;
  scoreLookup: Query<OtherScores>;
  gnomad: Query<GnomadScores>;
  myvariant: Query<MyvariantScores>;
}): React.ReactElement {
  const queries = { scoreLookup, gnomad, myvariant };
  const table = otherScoresTable({
    scoreLookup: stateOf(scoreLookup),
    gnomad: stateOf(gnomad),
    myvariant: stateOf(myvariant),
  });
  const { unavailable, failedTables } = table;
  const closing =
    (table.waiting.length > 0 ? 1 : 0) +
    (unavailable.length > 0 ? 1 : 0) +
    table.unanswered.length +
    failedTables.length;
  const rowCount = table.rows.length + closing;
  const variantCell = (
    <VariantCell variant={asked} scoredAs={null} rows={rowCount} />
  );
  // The variant stands in the table's first row, whichever kind of row that is.
  let variantDrawn = false;
  const leading = (): React.ReactElement | null => {
    if (variantDrawn) return null;
    variantDrawn = true;
    return variantCell;
  };
  return (
    <TableFrame>
      <table className={TABLE} aria-label="Other scores">
        <colgroup>
          <col style={{ width: "22%" }} />
          <col style={{ width: "30%" }} />
          <col style={{ width: "26%" }} />
          <col style={{ width: "22%" }} />
        </colgroup>
        <thead>
          <tr>
            <th scope="col" className={HEAD_CELL}>
              Variant
            </th>
            <th scope="col" className={HEAD_CELL}>
              Method
            </th>
            <th scope="col" className={HEAD_CELL}>
              Score
            </th>
            <th scope="col" className={HEAD_CELL}>
              <Hinted hint={<HintText>{SOURCES_HINT}</HintText>}>Source</Hinted>
            </th>
          </tr>
        </thead>
        <tbody>
          {table.rows.map((row) => {
            const hint = METHOD_HINT[row.method];
            return (
              <tr key={row.method} data-method={row.method}>
                {leading()}
                <th scope="row" className={cn(CELL, "text-left font-normal")}>
                  {hint === undefined ? (
                    row.label
                  ) : (
                    <Hinted hint={<HintText>{hint}</HintText>}>
                      {row.label}
                    </Hinted>
                  )}
                </th>
                <td
                  data-shade={row.shade}
                  className={cn(CELL, NUMBER, PROMOTER_SHADE[row.shade])}
                >
                  {row.method === "alphaGenomeAvi" ? (
                    <Outside href={alphaGenomeUrl(asked)}>{row.score}</Outside>
                  ) : (
                    row.score
                  )}
                  {row.detail !== "" && (
                    <span className="font-sans text-[12.5px] text-ink-muted">
                      {" "}
                      {row.detail}
                    </span>
                  )}
                </td>
                <td
                  data-part="source"
                  className={cn(CELL, "text-[12.5px] text-ink-muted")}
                >
                  {SOURCE_NAME[row.source]}
                </td>
              </tr>
            );
          })}
          {table.waiting.length > 0 && (
            <tr data-row="waiting">
              {leading()}
              <td colSpan={3} className={cn(CELL, "text-ink-muted")}>
                <span role="status">
                  Asking for {listed.format(table.waiting)} scores…
                </span>
              </td>
            </tr>
          )}
          {unavailable.length > 0 && (
            <tr data-row="missing">
              {leading()}
              <td colSpan={3} className={cn(CELL, "text-ink-muted")}>
                <Hinted hint={<HintText>{SOURCES_HINT}</HintText>}>
                  {listed.format(unavailable)} scores are not available for this
                  variant
                </Hinted>
              </td>
            </tr>
          )}
          {table.unanswered.map(({ source, labels }) => (
            <tr key={source} data-row="unanswered" data-source={source}>
              {leading()}
              <td colSpan={3} className={cn(CELL, "text-ink-body")}>
                <span className="flex flex-wrap items-center gap-x-[12px] gap-y-[6px]">
                  <span role="alert">
                    <span className="font-semibold text-error-text">
                      No scores from {SOURCE_IN_WORDS[source]}.
                    </span>{" "}
                    <span data-part="detail">
                      {whyUnanswered(source, queries[source])}
                    </span>
                    {labels.length > 0 &&
                      ` ${listed.format(labels)} scores would have come from this source.`}
                  </span>
                  <PlainButton onClick={() => void queries[source].refetch()}>
                    Ask again
                  </PlainButton>
                </span>
              </td>
            </tr>
          ))}
          {failedTables.map(({ table: failed, message, labels }) => (
            <tr key={failed} data-row="failed-table">
              {leading()}
              <td
                colSpan={3}
                className={cn(CELL, "text-amber-uncertainty-body")}
              >
                <span role="status">
                  The Broad Institute&apos;s look-up of its {failed} table
                  failed: {message}
                  {labels.length > 0 &&
                    ` ${listed.format(labels)} scores would have come from this table.`}
                </span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </TableFrame>
  );
}
