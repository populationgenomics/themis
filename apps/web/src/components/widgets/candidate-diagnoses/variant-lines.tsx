"use client";

import { Fragment } from "react";
import {
  CandidateDiagnoses_Gap_Block as Block,
  type CandidateDiagnoses_CandidateDiagnosis as CandidateDiagnosis,
  type CandidateDiagnoses_PredictorScore as PredictorScore,
  type CandidateDiagnoses_Variant as Variant,
  type CandidateDiagnoses_VariantFacts as VariantFacts,
  CandidateDiagnoses_Variant_Zygosity as Zygosity,
} from "@/models/widgets";
import { POPULATION_HELP, PREDICTOR_HELP } from "./help-text";
import {
  cutParts,
  disomyWords,
  gapReason,
  hasGnomadEntry,
  isUniparentalDisomy,
  NO_GNOMAD_ENTRY,
  NO_POLICY_SCORE,
  pointsSigned,
  policyPickWords,
  populationLines,
  populationSaid,
  scoreText,
  variantName,
} from "./model";
import {
  Absent,
  Consequences,
  GapMark,
  Help,
  InFullFolds,
  NamedTranscript,
  OriginWord,
  TAG,
  TAG_BOX,
  TAG_OUTLINED,
  VariantNameText,
  within,
} from "./parts";
import { blockWords, predictorWord, zygosityWord } from "./words";

// The variants of one candidate diagnosis, one line each and as many lines as the diagnosis has
// variants, in columns that have the same places in every diagnosis of the widget: the variant's
// name, its consequence as the source states it, its zygosity and its origin as the run states
// them and its population counts, and under them every predictor score of the variant, which no
// column is wide enough for. A uniparental disomy, which states neither a zygosity nor an origin,
// says its parent of origin and its kind over the two columns. A variant that the run named a
// transcript for says so under its name, with the accession. The lines are a table: in columns
// under one row of headings where the widget is wide enough to hold a row, and each row wrapping
// as a line of separate items, a value under the words of its heading, where it is not. A display
// other than a table's own drops the table roles in some browsers, so every element of the table
// states the role it already has.

// One template for every row of every table, so that the columns line up from one diagnosis to
// the next. It starts at the narrowest widget whose first column holds a c. or a p. of usual
// length on a line.
const COLUMNS =
  "@[790px]:grid @[790px]:grid-cols-[minmax(0,1fr)_116px_94px_88px_190px] @[790px]:gap-x-[8px]";

// Where each cell of a variant's line stands in the template. A line states the places, because
// the name's cell of a variant with a named transcript reaches over all of them.
const NAME_PLACE = "@[790px]:col-start-1 @[790px]:row-start-1";
const CONSEQUENCE_PLACE = "@[790px]:col-start-2 @[790px]:row-start-1";
const ZYGOSITY_PLACE = "@[790px]:col-start-3 @[790px]:row-start-1";
const ORIGIN_PLACE = "@[790px]:col-start-4 @[790px]:row-start-1";
const DISOMY_PLACE =
  "@[790px]:col-start-3 @[790px]:col-span-2 @[790px]:row-start-1";
const POPULATION_PLACE = "@[790px]:col-start-5 @[790px]:row-start-1";
// A variant's scores, up to five of them with their predictors' names, take the line's whole
// width in a row of their own: under the name, and under the transcript's note where the variant
// has one.
const SCORES_PLACE = "@[790px]:col-span-full @[790px]:row-start-2";
const SCORES_UNDER_NOTE_PLACE = "@[790px]:col-span-full @[790px]:row-start-3";

// The name's cell of a variant with a named transcript, where the lines are in columns: it takes
// the line's own columns and two rows of it, the name in the first column of the first and the
// transcript's note over the whole of the second. The note so has the line's width and moves no
// column, and the other cells stand beside the name as in every line.
const NAME_OVER_NOTE =
  "@[790px]:grid @[790px]:grid-cols-subgrid @[790px]:grid-rows-subgrid @[790px]:[grid-column:1/-1] @[790px]:[grid-row:1/span_2]";
const NOTE_PLACE = "@[790px]:col-span-full @[790px]:row-start-2";

/** A variant's line, which the help on one of its facts opens under: a narrow widget wraps the
 *  line into several. */
const LINE = within('[role="row"]');

/** A column: the words that head it, and what a screen reader calls it where those words alone
 *  would not say what its values are. */
interface Column {
  heading: string;
  name?: string;
}

const VARIANT: Column = { heading: "Variant" };
const CONSEQUENCE: Column = { heading: "Consequence" };
const ZYGOSITY: Column = {
  heading: "Zygosity",
  name: "Zygosity, or a uniparental disomy's parent of origin and kind, as the run states it",
};
const ORIGIN: Column = {
  heading: "Origin",
  name: "Origin, as the run states it",
};
const POPULATION: Column = { heading: "gnomAD", name: "Population in gnomAD" };
const PREDICTOR: Column = { heading: "Predictors" };

/** Why the record holds no `block` of a variant with the facts `facts`: its gap line, or that it
 *  holds neither. */
function missing(facts: VariantFacts | undefined, block: Block): string {
  return gapReason(facts?.gaps ?? [], block) ?? blockWords(block).absent;
}

export function VariantLines({
  diagnosis,
  labelledBy,
}: {
  diagnosis: CandidateDiagnosis;
  /** The id of the heading the table stands under, which names it. */
  labelledBy: string;
}): React.ReactElement {
  return (
    <table
      // biome-ignore lint/a11y/noRedundantRoles: kept under the block display the widget gives it
      role="table"
      aria-labelledby={labelledBy}
      className="block w-full border-collapse text-[13px] leading-[1.6]"
    >
      {/* biome-ignore lint/a11y/noRedundantRoles: kept under the block display the widget gives it */}
      <thead role="rowgroup" className="block">
        <Row>
          <ColumnHeading column={VARIANT} unseen />
          <ColumnHeading column={CONSEQUENCE} />
          <ColumnHeading column={ZYGOSITY} />
          <ColumnHeading column={ORIGIN} />
          <ColumnHeading column={POPULATION} />
          {/* The scores stand under no heading: their cell says what it holds at every width. */}
          <ColumnHeading column={PREDICTOR} unseen />
        </Row>
      </thead>
      {/* Each line is several rows: a few rows of items in a narrow widget, and the columns over
          the row of the scores in a wide one. The lines of a diagnosis with several so stand a
          little apart. */}
      <tbody
        // biome-ignore lint/a11y/noRedundantRoles: kept under the block display the widget gives it
        role="rowgroup"
        className="flex flex-col gap-y-[5px]"
      >
        {diagnosis.variants.map((variant) => (
          <VariantLine key={variant.id} variant={variant} />
        ))}
      </tbody>
    </table>
  );
}

function Row({ children }: { children: React.ReactNode }): React.ReactElement {
  return (
    <tr
      // biome-ignore lint/a11y/noRedundantRoles: kept under the flex display the widget gives it
      role="row"
      className={`flex flex-wrap items-baseline gap-x-[10px] ${COLUMNS}`}
    >
      {children}
    </tr>
  );
}

/** A column's heading, which names each cell under it for a screen reader. Its words are drawn
 *  over the column where the lines are in columns, and are not copied with a selection of the
 *  rows; `unseen` draws none, for a column whose values say what they are and for the cell that
 *  stands in a row of its own. */
function ColumnHeading({
  column,
  unseen = false,
}: {
  column: Column;
  unseen?: boolean;
}): React.ReactElement {
  const named = column.name ?? column.heading;
  return (
    <th
      // biome-ignore lint/a11y/noRedundantRoles: kept under the block display the widget gives it
      role="columnheader"
      scope="col"
      className="block p-0 text-left text-[11.5px] leading-[1.5] font-normal text-ink-faint"
    >
      {!unseen && (
        <span
          aria-hidden
          data-column-heading
          className="hidden select-none @[790px]:inline"
        >
          {column.heading}
        </span>
      )}
      <span className="sr-only select-none">{named}</span>
    </th>
  );
}

function Cell({
  column,
  labelled = false,
  className = "",
  dash = false,
  span,
  children,
}: {
  /** The column the cell is of. Its heading stands before the cell's value where a narrow widget
   *  draws no row of headings; the name and the consequence, on the line's first row, have none. */
  column?: Column;
  /** The heading stands before the value at every width, for a cell that no row of headings is
   *  drawn over. */
  labelled?: boolean;
  className?: string;
  /** The cell holds the dash of a fact the record lacks. A dash says which fact only by its
   *  column's place, so a widget too narrow for columns leaves the cell out; the variant's
   *  evidence says the same in words. */
  dash?: boolean;
  /** How many columns the cell takes, where it takes more than one. */
  span?: number;
  children: React.ReactNode;
}): React.ReactElement {
  return (
    <td
      // biome-ignore lint/a11y/noRedundantRoles: kept under the block display the widget gives it
      role="cell"
      colSpan={span}
      className={`${dash ? "hidden @[790px]:block" : "block"} min-w-0 p-0 ${className}`}
    >
      {column !== undefined && (
        // The column's heading names the cell for a screen reader already.
        <span
          aria-hidden
          data-column-label
          className={`mr-[4px] text-[11.5px] text-ink-faint select-none ${labelled ? "@[790px]:mr-[6px]" : "@[790px]:hidden"}`}
        >
          {column.heading}
        </span>
      )}
      {children}
    </td>
  );
}

const UNCERTAIN = "text-amber-uncertainty-heading";

function VariantLine({ variant }: { variant: Variant }): React.ReactElement {
  const evidence = variant.facts;
  const annotation = evidence?.annotation;
  return (
    <>
      <Row>
        {variant.transcript === undefined ? (
          <Cell className={`max-w-full ${NAME_PLACE}`}>
            <VariantNameText variant={variant} />
          </Cell>
        ) : (
          <Cell className={`max-w-full ${NAME_OVER_NOTE}`}>
            <span className={`min-w-0 ${NAME_PLACE}`}>
              <VariantNameText variant={variant} />
            </span>
            {/* Under the name and before every fact that is read on the transcript. Where the
                lines wrap, the cell is as wide as the wider of the two, so the tag stays beside
                its accession while the widget has room for both. */}
            <span
              className={`block text-[12px] leading-[1.6] text-ink-muted ${NOTE_PLACE}`}
            >
              on{" "}
              <NamedTranscript
                accession={variant.transcript.accession}
                of={LINE}
              />
            </span>
          </Cell>
        )}
        <Cell
          // A term is drawn as the source states it, which is without a space: it breaks after
          // an underscore, and anywhere where a part of it is still too long.
          className={`${CONSEQUENCE_PLACE} wrap-anywhere`}
          dash={
            annotation === undefined || annotation.consequences.length === 0
          }
        >
          {annotation === undefined ? (
            <Absent reason={missing(evidence, Block.ANNOTATION)} />
          ) : annotation.consequences.length === 0 ? (
            // The dash says what the annotation lacks in the words of its line, where it has one.
            <Absent
              reason={
                gapReason(evidence?.gaps ?? [], Block.ANNOTATION) ??
                "The annotation states no consequence."
              }
            />
          ) : (
            <>
              <Consequences terms={annotation.consequences} />
              <Lacks facts={evidence} block={Block.ANNOTATION} />
            </>
          )}
        </Cell>
        {/* In a narrow widget the name and the consequence are one line, and what the run and the
            sources say starts the next. */}
        <td aria-hidden className="block basis-full p-0 @[790px]:hidden" />
        {isUniparentalDisomy(variant) ? (
          <Cell span={2} className={DISOMY_PLACE}>
            {disomyWords(variant).join(", ")}
          </Cell>
        ) : (
          <>
            <Cell column={ZYGOSITY} className={ZYGOSITY_PLACE}>
              <span
                className={
                  variant.zygosity === Zygosity.UNKNOWN ? UNCERTAIN : ""
                }
              >
                {zygosityWord(variant.zygosity)}
              </span>
            </Cell>
            <Cell column={ORIGIN} className={ORIGIN_PLACE}>
              <OriginWord origin={variant.origin} of={LINE} />
            </Cell>
          </>
        )}
        <Cell
          column={POPULATION}
          className={POPULATION_PLACE}
          dash={evidence?.population === undefined}
        >
          <PopulationCell facts={evidence} />
        </Cell>
        <Cell
          column={PREDICTOR}
          labelled
          className={
            variant.transcript === undefined
              ? SCORES_PLACE
              : SCORES_UNDER_NOTE_PLACE
          }
          dash={evidence === undefined || evidence.scores.length === 0}
        >
          <PredictorCell facts={evidence} />
        </Cell>
      </Row>
      {cutParts(variant).length > 0 && (
        <Row>
          <Cell className="col-span-full basis-full">
            <InFullFolds variant={variant} name={variantName(variant)} />
          </Cell>
        </Row>
      )}
    </>
  );
}

/** The mark beside a fact of a block that the record holds and says lacks something. Nothing where
 *  the record holds no line for the block. */
function Lacks({
  facts,
  block,
}: {
  facts: VariantFacts | undefined;
  block: Block;
}): React.ReactElement | null {
  const reason = gapReason(facts?.gaps ?? [], block);
  return reason === undefined ? null : <GapMark reason={reason} />;
}

function PopulationCell({
  facts,
}: {
  facts: VariantFacts | undefined;
}): React.ReactElement {
  const population = facts?.population;
  if (population === undefined) {
    return <Absent reason={missing(facts, Block.POPULATION)} />;
  }
  const { joint, callsets, hemizygotes } = populationSaid(population);
  return (
    <>
      <Help
        plain
        of={LINE}
        className="inline-flex max-w-full flex-col items-start gap-y-[2px] align-baseline"
        help={
          <>
            {populationLines(population).map((line) => (
              <span key={line} className="block text-ink-primary">
                {line}
              </span>
            ))}
            <span className="mt-[4px] block">{POPULATION_HELP}</span>
          </>
        }
      >
        {!hasGnomadEntry(population) && (
          <span className={TAG}>{NO_GNOMAD_ENTRY}</span>
        )}
        {/* The word says of what the numbers after it are a count: of both callsets and every
            ancestry group together. */}
        {joint.length > 0 && <Chips label="joint" said={joint} />}
        {callsets.length > 0 && <Chips said={callsets} />}
        {hemizygotes.length > 0 && (
          <>
            {" "}
            <Chips said={hemizygotes} />
          </>
        )}
      </Help>
      <Lacks facts={facts} block={Block.POPULATION} />
    </>
  );
}

/** One row of chips in a cell, with the word they stand under before them where they have one. A
 *  row wider than its cell wraps between two chips, and a chip wider than its cell between two of
 *  its words. */
function Chips({
  label,
  said,
}: {
  label?: string;
  said: readonly string[];
}): React.ReactElement {
  return (
    <span className="inline-flex max-w-full flex-wrap items-baseline gap-x-[4px] gap-y-[2px]">
      {label !== undefined && (
        <>
          <span className="text-[11.5px] text-ink-muted">{label}</span>{" "}
        </>
      )}
      {said.map((each, index) => (
        <Fragment key={each}>
          {index > 0 && " "}
          <span className={`${TAG_BOX} max-w-full`}>{each}</span>
        </Fragment>
      ))}
    </span>
  );
}

/** Every score that the record holds of a variant, in the record's order, each a chip with its
 *  predictor's name. The score of the predictor that the SVCv4 predictor policy selects is
 *  outlined and says so, with its initial points; no other score is left out for it. The chips run on
 *  from the cell's label and wrap as words do. A variant without a score has the dash of a block
 *  the record lacks. */
function PredictorCell({
  facts,
}: {
  facts: VariantFacts | undefined;
}): React.ReactElement {
  const scores = facts?.scores ?? [];
  if (scores.length === 0) {
    return <Absent reason={missing(facts, Block.SCORES)} />;
  }
  const picks = scores.filter((score) => score.policyPick);
  return (
    <>
      <Help
        plain
        of={LINE}
        help={
          <>
            {picks.map((pick, index) => (
              <span
                // biome-ignore lint/suspicious/noArrayIndexKey: two scores may be of one predictor, and are drawn as written
                key={index}
                className="mb-[4px] block text-ink-primary"
              >
                {policyPickWords(pick)}
              </span>
            ))}
            {picks.length === 0 && (
              <span className="mb-[4px] block text-ink-primary">
                {NO_POLICY_SCORE}
              </span>
            )}
            <span className="block">{PREDICTOR_HELP}</span>
          </>
        }
      >
        {scores.map((score, index) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: two scores may be of one predictor, and are drawn as written
          <Fragment key={index}>
            {index > 0 && " "}
            <ScoreChip score={score} />
          </Fragment>
        ))}
      </Help>
      <Lacks facts={facts} block={Block.SCORES} />
    </>
  );
}

/** One score as a chip: its predictor's name and the score. The chip of the policy's predictor is
 *  outlined and ends with the framework's name and, where the record states them, the initial
 *  points that the predictor's threshold table gives the score, under the word "initial". A name
 *  longer than the column breaks inside the chip and never runs out of it. */
function ScoreChip({ score }: { score: PredictorScore }): React.ReactElement {
  const said = (
    <>
      {predictorWord(score.predictor)}{" "}
      <span className="tabular-nums">{scoreText(score.score)}</span>
    </>
  );
  if (!score.policyPick) {
    return (
      <span className={`${TAG_BOX} max-w-full wrap-anywhere`}>{said}</span>
    );
  }
  return (
    <span
      data-policy-pick
      className={`${TAG_OUTLINED} max-w-full wrap-anywhere`}
    >
      {said}{" "}
      <span className="whitespace-nowrap text-ink-muted">
        SVCv4
        {score.points !== "" && (
          <>
            {" initial "}
            <span className="tabular-nums">{pointsSigned(score.points)}</span>
          </>
        )}
      </span>
    </span>
  );
}
