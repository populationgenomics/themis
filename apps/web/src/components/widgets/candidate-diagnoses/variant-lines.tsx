"use client";

import { Fragment, useId, useState } from "react";
import type { DescribeProjectFamilyResponse } from "@/models/sample-metadata";
import {
  CandidateDiagnoses_Gap_Block as Block,
  type CandidateDiagnoses_CandidateDiagnosis as CandidateDiagnosis,
  type CandidateDiagnoses_Entry as Entry,
  CandidateDiagnoses_Variant_Origin as Origin,
  type CandidateDiagnoses_PredictorScore as PredictorScore,
  type CandidateDiagnoses_Variant as Variant,
  type CandidateDiagnoses_VariantFacts as VariantFacts,
  CandidateDiagnoses_Variant_Zygosity as Zygosity,
} from "@/models/widgets";
import { DisclosureChevron, DisclosurePanel } from "../disclosure";
import { CopyVariant } from "./copy-variant";
import { AFFECTED_HELP } from "./help-text";
import { affectedCalls, CALLS_DIFFER, sequencedAffected } from "./member-calls";
import {
  clinvarUrl,
  cutParts,
  disomyWords,
  gapReason,
  gnomadUrl,
  hasGnomadEntry,
  isUniparentalDisomy,
  NO_GNOMAD_ENTRY_REASON,
  policyPickWords,
  populationLines,
  populationSaid,
  scoreSupport,
  scoreText,
  variantName,
} from "./model";
import {
  Absent,
  Consequences,
  FOCUS,
  GapMark,
  Help,
  InFullFolds,
  LINK_OUT,
  NamedTranscript,
  OriginWord,
  PredictorName,
  scoreTone,
  VariantNameText,
  within,
} from "./parts";
import { guardAt, readsAddress, type Scope } from "./scope";
import { ReadsCheckedMark, VariantDetails } from "./variant-card";
import {
  blockWords,
  callWord,
  clinvarShort,
  NO_CALL_HELD,
  SAMPLES_CALLS_DIFFER,
  zygositySpoken,
  zygosityWord,
} from "./words";

// The variants of one candidate diagnosis, one line each and as many lines as the diagnosis has
// variants, in columns that have the same places in every diagnosis of the widget: the variant's
// name, its consequence as the source states it, its zygosity as the run states it with the origin
// in brackets where the run knows it, as "het (maternal)", its ClinVar classification and its
// population counts, each of the last two a link to the source's page for the variant, and under
// them every predictor score of the variant, which no column is wide enough for. A uniparental
// disomy, which states neither a zygosity nor an origin, says its parent of origin and its kind in
// the zygosity's column. In a family of two or more sequenced affected members a column after the
// zygosity's counts how many of them carry the variant, by their calls. A variant that the run
// named a transcript for says so under its name, with the accession. The lines are a table: in columns
// under one row of headings where the widget is wide enough to hold a row, and each row wrapping
// as a line of separate items, a value under the words of its heading, where it is not. A display
// other than a table's own drops the table roles in some browsers, so every element of the table
// states the role it already has.

// One template for every row of every table of the widget, so that the columns line up from one
// diagnosis to the next: every table is of one family, which has the column of its affected
// members' carriers or has it not. It starts at the narrowest widget whose first column holds a
// c. or a p. of usual length on a line. With the column of the affected members' carriers the
// other columns are a little narrower, so that the name keeps most of its width. A line states the
// place of each cell, because the name's cell of a variant with a named transcript reaches over
// all of them.
interface Layout {
  columns: string;
  clinvar: string;
  population: string;
}

const NAME_PLACE = "@[790px]:col-start-1 @[790px]:row-start-1";
const CONSEQUENCE_PLACE = "@[790px]:col-start-2 @[790px]:row-start-1";
const ZYGOSITY_PLACE = "@[790px]:col-start-3 @[790px]:row-start-1";
const AFFECTED_PLACE = "@[790px]:col-start-4 @[790px]:row-start-1";

const WITHOUT_AFFECTED: Layout = {
  columns:
    "@[790px]:grid @[790px]:grid-cols-[minmax(0,1fr)_136px_130px_100px_180px] @[790px]:gap-x-[8px]",
  clinvar: "@[790px]:col-start-4 @[790px]:row-start-1",
  population: "@[790px]:col-start-5 @[790px]:row-start-1",
};
const WITH_AFFECTED: Layout = {
  columns:
    "@[790px]:grid @[790px]:grid-cols-[minmax(0,1fr)_128px_126px_64px_92px_168px] @[790px]:gap-x-[8px]",
  clinvar: "@[790px]:col-start-5 @[790px]:row-start-1",
  population: "@[790px]:col-start-6 @[790px]:row-start-1",
};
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

/** The gutter a variant's chevron hangs in: the chevron's width and the gap after it. The variant's
 *  opened facts start back in it, so that their rule hangs under the chevron and their text lines
 *  up with the name. */
const CHEVRON_GUTTER = "pl-[24px]";
const IN_GUTTER = "-ml-[24px]";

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
  name: "Zygosity and origin, or a uniparental disomy's parent of origin and kind, as the run states them",
};
const AFFECTED: Column = {
  heading: "Affected",
  name: "How many of the family's sequenced affected members carry the variant, by their calls",
};

/** The fewest sequenced affected members of a family whose lines count the carriers among them. */
const SEVERAL_AFFECTED = 2;
const CLINVAR: Column = {
  heading: "ClinVar",
  name: "ClinVar classification",
};
const POPULATION: Column = { heading: "gnomAD", name: "Population in gnomAD" };
const PREDICTOR: Column = { heading: "Predictors" };

/** Why the record holds no `block` of a variant with the facts `facts`: its gap line, or that it
 *  holds neither. */
function missing(facts: VariantFacts | undefined, block: Block): string {
  return gapReason(facts?.gaps ?? [], block) ?? blockWords(block).absent;
}

export function VariantLines({
  entry,
  diagnosis,
  scope,
  labelledBy,
}: {
  entry: Entry;
  diagnosis: CandidateDiagnosis;
  scope: Scope;
  /** The id of the heading the table stands under, which names it. */
  labelledBy: string;
}): React.ReactElement {
  // The family, where its lines count the carriers among its sequenced affected members.
  const family =
    scope.family.status === "ready" &&
    sequencedAffected(scope.family.family).length >= SEVERAL_AFFECTED
      ? scope.family.family
      : undefined;
  const layout = family === undefined ? WITHOUT_AFFECTED : WITH_AFFECTED;
  return (
    <table
      // biome-ignore lint/a11y/noRedundantRoles: kept under the block display the widget gives it
      role="table"
      aria-labelledby={labelledBy}
      className={`block w-full border-collapse text-[15px] leading-[1.6] ${CHEVRON_GUTTER}`}
    >
      {/* biome-ignore lint/a11y/noRedundantRoles: kept under the block display the widget gives it */}
      <thead role="rowgroup" className="block">
        <Row layout={layout}>
          <ColumnHeading column={VARIANT} unseen />
          <ColumnHeading column={CONSEQUENCE} />
          <ColumnHeading column={ZYGOSITY} />
          {family !== undefined && <ColumnHeading column={AFFECTED} />}
          <ColumnHeading column={CLINVAR} />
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
        className="flex flex-col gap-y-[12px]"
      >
        {diagnosis.variants.map((variant) => (
          <VariantLine
            key={variant.id}
            entry={entry}
            diagnosis={diagnosis}
            variant={variant}
            scope={scope}
            family={family}
            layout={layout}
          />
        ))}
      </tbody>
    </table>
  );
}

function Row({
  layout,
  children,
}: {
  layout: Layout;
  children: React.ReactNode;
}): React.ReactElement {
  return (
    <tr
      // biome-ignore lint/a11y/noRedundantRoles: kept under the flex display the widget gives it
      role="row"
      className={`flex flex-wrap items-baseline gap-x-[10px] ${layout.columns}`}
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
      className="block p-0 text-left text-[13.5px] leading-[1.5] font-normal text-ink-faint"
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
  children: React.ReactNode;
}): React.ReactElement {
  return (
    <td
      // biome-ignore lint/a11y/noRedundantRoles: kept under the block display the widget gives it
      role="cell"
      className={`${dash ? "hidden @[790px]:block" : "block"} min-w-0 p-0 ${className}`}
    >
      {column !== undefined && (
        // The column's heading names the cell for a screen reader already.
        <span
          aria-hidden
          data-column-label
          className={`mr-[4px] text-[13.5px] text-ink-faint select-none ${labelled ? "@[790px]:mr-[6px]" : "@[790px]:hidden"}`}
        >
          {column.heading}
        </span>
      )}
      {children}
    </td>
  );
}

const UNCERTAIN = "text-amber-uncertainty-heading";

/** A variant's line, with a chevron before its name that opens the variant's evidence under the
 *  line. A line whose evidence is shut says that a curator ticked its reads. */
function VariantLine({
  entry,
  diagnosis,
  variant,
  scope,
  family,
  layout,
}: {
  entry: Entry;
  diagnosis: CandidateDiagnosis;
  variant: Variant;
  scope: Scope;
  /** The family's record, where the line counts the carriers among its affected members. */
  family: DescribeProjectFamilyResponse | undefined;
  layout: Layout;
}): React.ReactElement {
  const [open, setOpen] = useState(false);
  const panel = useId();
  const name = variantName(variant);
  const readsChecked =
    guardAt(scope, readsAddress(entry, diagnosis, variant)).view.value === true;
  // The chevron hangs in the table's gutter, so that the name and every row of the variant under it
  // start at one edge.
  const chevron = (
    <span className="-ml-[24px] mr-[6px] inline-flex translate-y-[3px]">
      <DisclosureChevron
        open={open}
        onToggle={() => setOpen(!open)}
        label={`Facts about ${name}`}
        controls={panel}
      />
    </span>
  );
  const checkedMark = !open && readsChecked && (
    <span className="ml-[8px] inline-flex">
      <ReadsCheckedMark />
    </span>
  );
  const evidence = variant.facts;
  const annotation = evidence?.annotation;
  return (
    <>
      <Row layout={layout}>
        {variant.transcript === undefined ? (
          <Cell className={`max-w-full ${NAME_PLACE}`}>
            {chevron}
            <VariantNameText variant={variant} />
            <CopyVariant variant={variant} name={name} />
            {checkedMark}
          </Cell>
        ) : (
          <Cell className={`max-w-full ${NAME_OVER_NOTE}`}>
            <span className={`min-w-0 ${NAME_PLACE}`}>
              {chevron}
              <VariantNameText variant={variant} />
              <CopyVariant variant={variant} name={name} />
              {checkedMark}
            </span>
            {/* Under the name and before every fact that is read on the transcript. Where the
                lines wrap, the cell is as wide as the wider of the two, so the tag stays beside
                its accession while the widget has room for both. */}
            <span
              className={`block text-[14px] leading-[1.6] text-ink-muted ${NOTE_PLACE}`}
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
          // A term breaks at its spaces, and anywhere where a word of it is still too long.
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
              <Consequences terms={annotation.consequences} shortened />
              <Lacks facts={evidence} block={Block.ANNOTATION} />
            </>
          )}
        </Cell>
        {/* In a narrow widget the name and the consequence are one line, and what the run and the
            sources say starts the next. */}
        <td aria-hidden className="block basis-full p-0 @[790px]:hidden" />
        <Cell column={ZYGOSITY} className={ZYGOSITY_PLACE}>
          {isUniparentalDisomy(variant) ? (
            disomyWords(variant).join(", ")
          ) : (
            <>
              <span
                className={
                  variant.zygosity === Zygosity.UNKNOWN ? UNCERTAIN : ""
                }
              >
                <span aria-hidden>{zygosityWord(variant.zygosity)}</span>
                <span className="sr-only">
                  {zygositySpoken(variant.zygosity)}
                </span>
              </span>
              {/* An unknown origin is left off the line: the variant's evidence states it. */}
              {variant.origin !== Origin.UNKNOWN && (
                <>
                  {" "}
                  (<OriginWord origin={variant.origin} of={LINE} />)
                </>
              )}
            </>
          )}
        </Cell>
        {family !== undefined && (
          <Cell
            column={AFFECTED}
            className={AFFECTED_PLACE}
            dash={affectedCalls(family, variant).called === 0}
          >
            <AffectedCell family={family} variant={variant} />
          </Cell>
        )}
        <Cell
          column={CLINVAR}
          className={layout.clinvar}
          dash={
            evidence?.clinvar === undefined ||
            evidence.clinvar.noRecord ||
            evidence.clinvar.classification === ""
          }
        >
          <ClinVarCell facts={evidence} />
        </Cell>
        <Cell
          column={POPULATION}
          className={layout.population}
          // That gnomAD holds no entry of the variant is a finding, so its dash stays, under the
          // column's name, where the widget is too narrow for columns.
          dash={evidence?.population === undefined}
        >
          <PopulationCell variant={variant} facts={evidence} />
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
          <PredictorCell variant={variant} facts={evidence} />
        </Cell>
      </Row>
      {cutParts(variant).length > 0 && (
        <Row layout={layout}>
          <Cell className="col-span-full basis-full">
            <InFullFolds variant={variant} name={name} />
          </Cell>
        </Row>
      )}
      {open && (
        <tr
          // biome-ignore lint/a11y/noRedundantRoles: kept under the block display the widget gives it
          role="row"
          className="block"
        >
          <td
            // biome-ignore lint/a11y/noRedundantRoles: kept under the block display the widget gives it
            role="cell"
            className={`block p-0 ${IN_GUTTER}`}
          >
            <DisclosurePanel id={panel} className="mt-[6px] mb-[16px]">
              <VariantDetails
                entry={entry}
                diagnosis={diagnosis}
                variant={variant}
                scope={scope}
              />
            </DisclosurePanel>
          </td>
        </tr>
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

/** How many of a family's sequenced affected members carry a variant, of those whose call states
 *  whether they do, as "2 of 2", with each member's call in the tables' words on hover and focus.
 *  A member whose samples' calls differ is not counted, and the hover says so. A dash where no
 *  member is counted. */
function AffectedCell({
  family,
  variant,
}: {
  family: DescribeProjectFamilyResponse;
  variant: Variant;
}): React.ReactElement {
  const { members, called, carriers } = affectedCalls(family, variant);
  if (called === 0) {
    return (
      <Absent
        reason={
          members.some(({ call }) => call === CALLS_DIFFER)
            ? "No affected member's calls at this variant state whether the member carries it: the calls of a member's samples differ."
            : "The record holds no call of an affected member at this variant that states whether the member carries it."
        }
      />
    );
  }
  return (
    <Help
      plain
      of={LINE}
      help={
        <>
          {members.map(({ member, call }) => (
            <span key={member.participantId} className="block text-ink-primary">
              {member.externalId}:{" "}
              {call === undefined
                ? NO_CALL_HELD
                : call === CALLS_DIFFER
                  ? SAMPLES_CALLS_DIFFER
                  : callWord(call)}
            </span>
          ))}
          <span className="mt-[4px] block">{AFFECTED_HELP}</span>
        </>
      }
    >
      <span data-affected-carriers className="tabular-nums">
        {carriers} of {called}
      </span>
    </Help>
  );
}

/** A variant's ClinVar classification, which links to the variant's page in ClinVar: in its short
 *  form where the whole of it has one, and otherwise as the record states it. A dash stands in its
 *  place where the tables hold no record, or one without a classification, as for any fact the
 *  record lacks. */
function ClinVarCell({
  facts,
}: {
  facts: VariantFacts | undefined;
}): React.ReactElement {
  const clinvar = facts?.clinvar;
  if (clinvar === undefined) {
    return <Absent reason={missing(facts, Block.CLINVAR)} />;
  }
  if (clinvar.noRecord || clinvar.classification === "") {
    return (
      <>
        <Absent
          reason={
            clinvar.noRecord
              ? "No ClinVar record in the family's tables."
              : "The ClinVar record states no classification."
          }
        />
        <Lacks facts={facts} block={Block.CLINVAR} />
      </>
    );
  }
  const short = clinvarShort(clinvar.classification);
  const url = clinvarUrl(clinvar);
  return (
    <>
      {url === undefined ? (
        short
      ) : (
        <a
          href={url}
          target="_blank"
          rel="noreferrer"
          className={`${LINK_OUT} ${FOCUS}`}
        >
          {short}
          <span className="sr-only">
            {" "}
            (
            {short === clinvar.classification
              ? ""
              : `${clinvar.classification}, `}
            opens in a new tab)
          </span>
        </a>
      )}
      <Lacks facts={facts} block={Block.CLINVAR} />
    </>
  );
}

/** A variant's gnomAD counts, which link to the variant's page in gnomAD v4. A dash stands in
 *  their place where the record holds no counts, as for any fact the record lacks. */
function PopulationCell({
  variant,
  facts,
}: {
  variant: Variant;
  facts: VariantFacts | undefined;
}): React.ReactElement {
  // gnomAD's page for the variant, which every value of the cell and its dash link to.
  const url = gnomadUrl(variant);
  const population = facts?.population;
  if (population === undefined) {
    return <Absent reason={missing(facts, Block.POPULATION)} href={url} />;
  }
  if (!hasGnomadEntry(population)) {
    return (
      <>
        <Absent reason={NO_GNOMAD_ENTRY_REASON} href={url} />
        <Lacks facts={facts} block={Block.POPULATION} />
      </>
    );
  }
  const { joint, callsets, hemizygotes } = populationSaid(population);
  return (
    <>
      {/* The joint frequency, or the joint count where the source states none, leads as the
          link; the homozygotes and the hemizygotes follow in brackets as plain text. A block
          without joint counts leads with each callset's count. */}
      <Help
        plain
        of={LINE}
        href={url}
        className={`max-w-full ${url === undefined ? "" : LINK_OUT}`}
        help={populationLines(population).map((line) => (
          <span key={line} className="block text-ink-primary">
            {line}
          </span>
        ))}
      >
        <Values said={joint.length > 0 ? joint.slice(0, 1) : callsets} />
      </Help>
      {(joint.length > 1 || hemizygotes.length > 0) && (
        <>
          {" "}
          <span className="inline-block max-w-full">
            ({[...joint.slice(1), ...hemizygotes].join(", ")})
          </span>
        </>
      )}
      <Lacks facts={facts} block={Block.POPULATION} />
    </>
  );
}

/** The values of a cell as plain text, one after another with a comma between two. A line wider
 *  than its cell breaks between two values before it breaks inside one. */
function Values({ said }: { said: readonly string[] }): React.ReactElement {
  return (
    <>
      {said.map((each, index) => (
        <Fragment key={each}>
          {index > 0 && " "}
          <span className="inline-block max-w-full">
            {each}
            {index < said.length - 1 && ","}
          </span>
        </Fragment>
      ))}
    </>
  );
}

/** Every score that the record holds of a variant, in the record's order, each a chip with its
 *  predictor's name. The score of the predictor that the SVCv4 predictor policy selects is
 *  outlined and says so, with its initial points; no other score is left out for it. The chips run on
 *  from the cell's label and wrap as words do. A variant without a score has the dash of a block
 *  the record lacks. */
function PredictorCell({
  variant,
  facts,
}: {
  variant: Variant;
  facts: VariantFacts | undefined;
}): React.ReactElement {
  const scores = facts?.scores ?? [];
  if (scores.length === 0) {
    return <Absent reason={missing(facts, Block.SCORES)} />;
  }
  return (
    <>
      {scores.map((score, index) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: two scores may be of one predictor, and are drawn as written
        <Fragment key={index}>
          {index > 0 && " "}
          <ScoreText score={score} variant={variant} />
        </Fragment>
      ))}
      <Lacks facts={facts} block={Block.SCORES} />
    </>
  );
}

/** One score as plain text: its predictor's name, then the score. The score of the policy's
 *  predictor takes the colour of how its initial points bear on the diagnosis, and says on hover
 *  and focus what they are. A name longer than the column breaks and never runs out of it. */
function ScoreText({
  score,
  variant,
}: {
  score: PredictorScore;
  variant: Variant;
}): React.ReactElement {
  const support = scoreSupport(score);
  const value = (
    <span
      {...(support === undefined ? {} : { "data-support": support })}
      className={`tabular-nums ${scoreTone(score)}`}
    >
      {scoreText(score.score)}
    </span>
  );
  return (
    <span
      {...(score.policyPick ? { "data-policy-pick": "" } : {})}
      className="mr-[8px] inline-block max-w-full wrap-anywhere"
    >
      <span className="text-ink-label">
        <PredictorName score={score} variant={variant} />
      </span>{" "}
      {score.policyPick ? (
        <Help plain of={LINE} help={policyPickWords(score)}>
          {value}
        </Help>
      ) : (
        value
      )}
    </span>
  );
}
