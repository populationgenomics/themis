"use client";

import type { UseQueryResult } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import type { SpliceAi2Outcome } from "@/models/splice";
import {
  mainTranscriptLabel,
  type OtherScores,
  type Outcome,
  PANGOLIN_EFFECTS,
  type PangolinAnswer,
  SPLICEAI_EFFECTS,
  type SpliceAiAnswer,
} from "./broad";
import {
  answerOf,
  PANGOLIN_HINTS,
  PredictedConsequences,
  PredictionTable,
  SPLICEAI_HINTS,
  TranscriptChoice,
  Unanswered,
} from "./broad-tables";
import type { Consequences } from "./consequences";
import type { GnomadScores, MyvariantScores } from "./other-scores";
import { OtherScoresTable } from "./other-scores-table";
import { TablePart } from "./parts";
import type { Spliceai2Table } from "./spliceai2";
import { Spliceai2Scores } from "./spliceai2-table";
import type { Coordinates } from "./variant-input";

// The results of one look-up, as one area in the order of the Broad Institute's page: SpliceAI2's
// table, which that page does not have, then SpliceAI1's, Pangolin's, the predicted consequences
// and the other scores, and under them the genome view. Every predictor table has the same
// columns; a table that is still loading or failed says so in its own place, so each stands or
// falls alone.

type Asked<Answer> = UseQueryResult<Outcome<Answer>>;

/** What the look-up on screen asked of the Broad Institute's two prediction services, in the few
 *  words of a table's title line. */
function askedWith(distance: number, mask: boolean): string {
  return `(max distance ${distance.toLocaleString("en-US")}, ${mask ? "masked" : "not masked"})`;
}

export function Results({
  asked,
  distance,
  mask,
  refAlt,
  spliceai2,
  spliceai2Table,
  spliceai,
  pangolin,
  scoreLookup,
  gnomad,
  myvariant,
  consequences,
  consequencesFailed,
  children,
}: {
  /** The variant every service was asked about. */
  asked: Coordinates;
  /** The max distance and the masking that SpliceAI1 and Pangolin were asked with. */
  distance: number;
  mask: boolean;
  /** Whether the predictor tables show the REF and ALT scores. */
  refAlt: boolean;
  spliceai2: UseQueryResult<SpliceAi2Outcome>;
  /** The table of SpliceAI2's answer; null where it has none or it cannot be drawn. */
  spliceai2Table: Spliceai2Table | null;
  spliceai: Asked<SpliceAiAnswer>;
  pangolin: Asked<PangolinAnswer>;
  scoreLookup: Asked<OtherScores>;
  gnomad: Asked<GnomadScores>;
  myvariant: Asked<MyvariantScores>;
  /** What the variant does to each transcript; null where the page knows none. */
  consequences: Consequences | null;
  /** Whether GeneBe was asked for the consequences and gave no answer the page reads. */
  consequencesFailed: boolean;
  /** The genome view, the last part of the area. */
  children: ReactNode;
}): React.ReactElement {
  const [showAll, setShowAll] = useState(false);
  const spliceaiAnswer = answerOf(spliceai);
  const pangolinAnswer = answerOf(pangolin);
  const tables = [spliceaiAnswer, pangolinAnswer].flatMap((answer) =>
    answer === null ? [] : [answer.transcripts],
  );
  const mainLabel = mainTranscriptLabel(tables);
  const transcriptCount = new Set(
    tables.flat().map((transcript) => transcript.transcriptId),
  ).size;
  const all = showAll || mainLabel === null;
  const options = askedWith(distance, mask);

  return (
    <section
      aria-label="Results"
      data-section="results"
      className="flex flex-col rounded-card border border-line-primary bg-white"
    >
      <div className="flex flex-col gap-[22px] px-[20px] pt-[18px] pb-[20px]">
        <Spliceai2Scores
          asked={asked}
          answer={spliceai2}
          table={spliceai2Table}
          refAlt={refAlt}
        />

        <TablePart
          name="spliceai"
          title="SpliceAI1 scores"
          source={`Computed by the Broad Institute's service with the first SpliceAI model ${options}`}
        >
          <Unanswered model="SpliceAI1" asked={spliceai} />
          {spliceaiAnswer !== null && (
            <PredictionTable
              model="SpliceAI1"
              asked={asked}
              answer={spliceaiAnswer}
              effects={SPLICEAI_EFFECTS}
              hints={SPLICEAI_HINTS}
              showAll={all}
              mainLabel={mainLabel}
              refAlt={refAlt}
              consequences={consequences}
            />
          )}
        </TablePart>

        <TranscriptChoice
          mainLabel={mainLabel}
          transcriptCount={transcriptCount}
          showAll={showAll}
          onChoice={setShowAll}
        />

        <TablePart
          name="pangolin"
          title="Pangolin scores"
          source={`Computed by the Broad Institute's service ${options}`}
        >
          <Unanswered model="Pangolin" asked={pangolin} />
          {pangolinAnswer !== null && (
            <PredictionTable
              model="Pangolin"
              asked={asked}
              answer={pangolinAnswer}
              effects={PANGOLIN_EFFECTS}
              hints={PANGOLIN_HINTS}
              showAll={all}
              mainLabel={mainLabel}
              refAlt={refAlt}
              consequences={consequences}
            />
          )}
        </TablePart>

        {spliceaiAnswer !== null && (
          <TablePart
            name="predicted-consequences"
            title="Predicted splicing consequences"
            source="Predicted from SpliceAI1 scores by the Broad Institute's service"
          >
            <PredictedConsequences
              answer={spliceaiAnswer}
              consequences={consequences}
            />
          </TablePart>
        )}

        <TablePart name="other-scores" title="Other scores">
          <OtherScoresTable
            asked={asked}
            scoreLookup={scoreLookup}
            gnomad={gnomad}
            myvariant={myvariant}
          />
        </TablePart>

        <p
          data-part="public-services"
          className="text-[12.5px] leading-[1.5] text-ink-muted"
        >
          The SpliceAI2 scores come from Themis. This browser fetched every
          other table, and the consequence under each transcript, from public
          services: the Broad Institute&apos;s SpliceAI-lookup services, gnomAD,
          myvariant.info and GeneBe.
          {consequencesFailed && (
            <span data-part="no-consequences">
              {" "}
              This page did not get a readable answer from GeneBe, so the
              transcripts show no consequence.
            </span>
          )}
        </p>
      </div>
      <div className="border-t border-line-primary px-[20px] pt-[16px] pb-[18px]">
        {children}
      </div>
    </section>
  );
}
