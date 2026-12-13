"use client";

import type { UseQueryResult } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { cn } from "@/lib/utils";
import {
  isMainTranscript,
  mainTranscriptLabel,
  type Outcome,
  PANGOLIN_SITES,
  type PangolinReferenceAnswer,
  type ReferenceAnswer,
  type ReferenceSite,
  SPLICEAI_SITES,
  type SpliceAiReferenceAnswer,
  sortedReferenceTranscripts,
} from "./broad";
import {
  answerOf,
  rowTint,
  TranscriptCell,
  TranscriptChoice,
  TranscriptHead,
  Unanswered,
} from "./broad-tables";
import {
  CELL,
  HEAD_CELL,
  Hinted,
  HintText,
  LAST_OF_GROUP,
  Notice,
  NUMBER,
  PredictorColumns,
  ScoreCell,
  ShadeLegend,
  TABLE,
  TableFrame,
  TablePart,
} from "./parts";
import { BROAD_CUT_OFFS } from "./shading";
import { PositionCell } from "./variant-cell";
import type { Position } from "./variant-input";

// The results of a look-up of a position with no alleles, as the Broad Institute's page shows one:
// SpliceAI1 and Pangolin score the reference sequence around the position, and each table states
// the strongest site of each kind within the max distance. The area keeps the order and the table
// design of a variant's results (results.tsx). There is no change to score, so it has no
// SpliceAI2 score, no predicted consequence and no other score, and none of those is asked for.

type Asked<Answer> = UseQueryResult<Outcome<Answer>>;

/** What the score and the position column of a model's table say on hover, in the words of the
 *  Broad Institute's page. */
interface ColumnHints {
  score: string;
  position: string;
}

const OFFSET_HINT =
  "The offset from the queried position to the strongest predicted site in the score column. A negative value is to the left in genomic coordinates, regardless of the transcript's strand.";

const SPLICEAI_HINTS: ColumnHints = {
  score:
    "SpliceAI1's probability that a position is a splice acceptor or donor with the reference sequence. The look-up has no alternate allele, so this score is for the strongest site that SpliceAI1 predicts within the max distance, and it is not a Δ score.",
  position: OFFSET_HINT,
};

const PANGOLIN_HINTS: ColumnHints = {
  score:
    "Pangolin's probability that a position is a splice site with the reference sequence. The look-up has no alternate allele, so this score is for the strongest site that Pangolin predicts within the max distance, and it is not a Δ score.",
  position: OFFSET_HINT,
};

/** The table of one prediction service's answer about a position: a group of rows for each
 *  transcript, one row for each kind of site. */
function ReferenceTable<S extends string>({
  model,
  asked,
  answer,
  sites,
  hints,
  showAll,
  mainLabel,
}: {
  model: string;
  /** The position the service was asked about. */
  asked: Position;
  answer: ReferenceAnswer<S, unknown>;
  sites: readonly { site: S; label: string }[];
  hints: ColumnHints;
  showAll: boolean;
  mainLabel: string | null;
}): React.ReactElement {
  const sorted = sortedReferenceTranscripts(answer.transcripts);
  const shown = showAll
    ? sorted
    : sorted.filter((transcript) => isMainTranscript(transcript, sorted));
  if (sorted.length === 0) {
    return (
      <Notice tone="caution" role="status">
        <p>{model} did not score the position on any transcript.</p>
      </Notice>
    );
  }
  return (
    <>
      <TableFrame>
        <table className={TABLE} aria-label={`${model} REF scores`}>
          <PredictorColumns refAlt={false} />
          <thead>
            <tr>
              <th scope="col" className={HEAD_CELL}>
                Position
              </th>
              <TranscriptHead mainLabel={mainLabel} />
              <th scope="col" className={HEAD_CELL}>
                Site type
              </th>
              <th scope="col" className={HEAD_CELL}>
                <Hinted hint={<HintText>{hints.score}</HintText>}>
                  {model} REF score
                </Hinted>
              </th>
              <th scope="col" className={HEAD_CELL}>
                <Hinted hint={<HintText>{hints.position}</HintText>}>
                  Position
                </Hinted>
              </th>
            </tr>
          </thead>
          {shown.length === 0 && (
            <tbody>
              <tr>
                <td
                  colSpan={5}
                  data-part="no-main-transcript"
                  className={cn(CELL, "text-ink-muted")}
                >
                  {model} did not score any transcript that the tables show by
                  default. Choose all transcripts to see the{" "}
                  {sorted.length === 1
                    ? "1 transcript"
                    : `${sorted.length} transcripts`}{" "}
                  that {model} scored.
                </td>
              </tr>
            </tbody>
          )}
          {shown.map((transcript, group) => (
            <tbody
              key={transcript.transcriptId}
              data-transcript={transcript.transcriptId}
              className={rowTint(
                transcript,
                isMainTranscript(transcript, sorted),
              )}
            >
              {sites.map(({ site, label }, index) => {
                const one: ReferenceSite = transcript.sites[site];
                const last = index === sites.length - 1;
                return (
                  <tr key={site} data-site={site}>
                    {index === 0 && (
                      <>
                        <PositionCell
                          position={group === 0 ? asked : null}
                          rows={sites.length}
                        />
                        <TranscriptCell
                          transcript={transcript}
                          rows={sites.length}
                          consequences={null}
                        />
                      </>
                    )}
                    <td
                      className={cn(
                        CELL,
                        "whitespace-nowrap",
                        last && LAST_OF_GROUP,
                      )}
                    >
                      {label}
                    </td>
                    <ScoreCell
                      score={one.score}
                      cutOffs={BROAD_CUT_OFFS}
                      greyZero
                      last={last}
                    />
                    <td
                      className={cn(
                        CELL,
                        NUMBER,
                        "whitespace-nowrap",
                        last && LAST_OF_GROUP,
                      )}
                    >
                      {`${one.position} bp`}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          ))}
        </table>
      </TableFrame>
      <ShadeLegend cutOffs={BROAD_CUT_OFFS}>
        <span>These REF scores are shaded at the cut-offs for Δ scores.</span>
      </ShadeLegend>
    </>
  );
}

export function PositionResults({
  asked,
  distance,
  spliceai,
  pangolin,
  children,
}: {
  /** The position the two services were asked about. */
  asked: Position;
  /** The max distance they were asked with. */
  distance: number;
  spliceai: Asked<SpliceAiReferenceAnswer>;
  pangolin: Asked<PangolinReferenceAnswer>;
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
  const options = `(max distance ${distance.toLocaleString("en-US")}, reference sequence only)`;

  return (
    <section
      aria-label="Results"
      data-section="results"
      data-lookup="position"
      className="flex flex-col rounded-card border border-line-primary bg-white"
    >
      <div className="flex flex-col gap-[22px] px-[20px] pt-[18px] pb-[20px]">
        <TablePart
          name="spliceai2"
          title="SpliceAI2 scores"
          source="Not available for a position"
        >
          <p data-part="no-score" className="text-[13px] text-ink-muted">
            SpliceAI2 scores the change that a variant causes. A position
            without alleles has no change to score, so the page did not ask
            Themis.
          </p>
        </TablePart>

        <TablePart
          name="spliceai"
          title="SpliceAI1 scores"
          source={`Computed by the Broad Institute's service with the first SpliceAI model ${options}`}
        >
          <Unanswered model="SpliceAI1" asked={spliceai} />
          {spliceaiAnswer !== null && (
            <ReferenceTable
              model="SpliceAI1"
              asked={asked}
              answer={spliceaiAnswer}
              sites={SPLICEAI_SITES}
              hints={SPLICEAI_HINTS}
              showAll={all}
              mainLabel={mainLabel}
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
            <ReferenceTable
              model="Pangolin"
              asked={asked}
              answer={pangolinAnswer}
              sites={PANGOLIN_SITES}
              hints={PANGOLIN_HINTS}
              showAll={all}
              mainLabel={mainLabel}
            />
          )}
        </TablePart>

        <p
          data-part="public-services"
          className="text-[12.5px] leading-[1.5] text-ink-muted"
        >
          This browser fetched the two tables from the Broad Institute&apos;s
          public SpliceAI-lookup services. A position without alleles has no
          predicted consequences and no other scores, so the page did not ask
          any other service.
        </p>
      </div>
      <div className="border-t border-line-primary px-[20px] pt-[16px] pb-[18px]">
        {children}
      </div>
    </section>
  );
}
