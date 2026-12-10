"use client";

import { Fragment, type ReactNode, useId } from "react";
import {
  CandidateDiagnoses_Gap_Block as Block,
  type CandidateDiagnoses_CandidateDiagnosis as CandidateDiagnosis,
  CandidateDiagnoses_PanelEntry_Confidence as Confidence,
  type CandidateDiagnoses_Entry as Entry,
  type CandidateDiagnoses_GeneFacts as GeneFacts,
  CandidateDiagnoses_CandidateDiagnosis_Phase as Phase,
  type CandidateDiagnoses_Source as Source,
} from "@/models/widgets";
import { ScrollBox, unbroken } from "../case-analysis-layout";
import { DisclosurePanel, DisclosureRow } from "../disclosure";
import {
  CURATIONS_HELP,
  PANELS_HELP,
  PHASE_AXIS_HELP,
  PHASE_HELP,
  STATEMENT_DATE_HELP,
  VARIANT_EVIDENCE_HELP,
} from "./help-text";
import {
  curationsInOrder,
  gapReason,
  geneName,
  type PanelLevel,
  panelLevels,
  plural,
} from "./model";
import {
  Blank,
  GapLine,
  Help,
  PartHeading,
  RatingLine,
  SourceLine,
  STATEMENT,
  TABLE_IN_VIEW,
  TAG,
  within,
} from "./parts";
import type { Scope } from "./scope";
import { TermList, termsUnread } from "./terms";
import { VariantCard } from "./variant-card";
import { VariantLines } from "./variant-lines";
import {
  blockWords,
  confidenceWord,
  inheritanceWord,
  phaseWord,
} from "./words";

// One candidate diagnosis: its title line, which opens its evidence, one line for each of its
// variants, the phase that two or more of them state, and how strong the evidence is that the
// variants cause the disease. Its evidence, a click down: the phenotype against it, what the
// sources say of its gene, and a card for each variant.

/** A chip on the title line: a sourced fact about the diagnosis's gene. `CHIP` holds its text on
 *  one line; `CHIP_BOX` alone is for a text that may have to break inside its chip. */
const CHIP_BOX =
  "inline-block rounded-badge border border-line-primary bg-white px-[6px] text-[11.5px] leading-[1.55] text-ink-label";
const CHIP = `${CHIP_BOX} whitespace-nowrap`;

/** A diagnosis's title line, which the help on one of its chips opens under: a narrow widget wraps
 *  the line into several. */
const TITLE_LINE = within("[data-disclosure-row]");

/** What the widget says where a source answered and holds nothing of the gene. */
const NO_CURATION = "No curation in ClinGen or GenCC";
const NO_PANEL = "No gene entry on a PanelApp Australia panel";

/** The width of the disclosure's gutter and gap, which what stands under a title line is moved in
 *  by, so that it starts under the title's text. */
const UNDER_TITLE = "pl-[22px]";

export function Diagnosis({
  entry,
  diagnosis,
  scope,
  headingId,
  namedBy,
  open,
  onToggle,
  reasonsWhole,
  entryFit,
}: {
  entry: Entry;
  diagnosis: CandidateDiagnosis;
  scope: Scope;
  headingId: string;
  /** The ids of what names the heading: the entry's rank and caption, then the heading itself. */
  namedBy: string;
  /** Whether the diagnosis's evidence is open, which its entry holds. */
  open: boolean;
  onToggle: () => void;
  /** Whether the entry draws its ratings' reasons whole. */
  reasonsWhole: boolean;
  /** The entry's phenotype-fit rating, for the diagnosis that is its entry's only one: it is drawn
   *  under the diagnosis's own rating. */
  entryFit?: ReactNode;
}): React.ReactElement {
  const panel = useId();
  const gene = geneName(diagnosis);
  return (
    <div>
      <DisclosureRow
        open={open}
        onToggle={onToggle}
        controls={panel}
        label={`Evidence for ${gene?.text ?? diagnosis.disease}`}
        className="py-[1px]"
      >
        <div className="flex flex-wrap items-baseline gap-x-[8px] gap-y-[2px]">
          <h4
            id={headingId}
            aria-labelledby={namedBy}
            className="m-0 min-w-0 text-[14.5px] leading-[1.45] font-normal text-ink-body wrap-anywhere"
          >
            {gene !== undefined && (
              <>
                <span
                  className={
                    gene.symbol
                      ? "text-[15px] font-semibold text-ink-primary italic"
                      : "font-mono text-[13px] font-semibold text-ink-primary"
                  }
                >
                  {gene.text}
                </span>{" "}
              </>
            )}
            <span
              className={
                gene === undefined ? "font-semibold text-ink-primary" : ""
              }
            >
              {unbroken(diagnosis.disease)}
            </span>
          </h4>
          {diagnosis.ontologyId === "" ? (
            <span className={`text-[12px] ${STATEMENT}`}>no ontology id</span>
          ) : (
            <span className="min-w-0 break-all font-mono text-[12px] text-ink-muted">
              {diagnosis.ontologyId}
            </span>
          )}
          <span className={TAG}>{inheritanceWord(diagnosis.inheritance)}</span>
          <GeneChips gene={diagnosis.geneFacts} />
        </div>
      </DisclosureRow>
      <div className={`${UNDER_TITLE} mt-[1px]`}>
        <VariantLines diagnosis={diagnosis} labelledBy={headingId} />
        <PhaseLine phase={diagnosis.phase} />
        <div className="mt-[2px]">
          <RatingLine
            label="Variant evidence"
            help={VARIANT_EVIDENCE_HELP}
            rating={diagnosis.variantEvidence}
            whole={reasonsWhole}
          />
          {entryFit}
        </div>
      </div>
      {open && (
        <DisclosurePanel id={panel} className="mt-[4px] mb-[6px]">
          <DiagnosisEvidence
            entry={entry}
            diagnosis={diagnosis}
            scope={scope}
          />
        </DisclosurePanel>
      )}
    </div>
  );
}

/** The phase that a diagnosis of two or more variants states, under their lines: its word, what
 *  the word says of the variants, and on hover and focus what a phase is. Nothing for a diagnosis
 *  that states none, as the record's rules have it for one variant, with or without a uniparental
 *  disomy beside it. */
function PhaseLine({ phase }: { phase: Phase }): React.ReactElement | null {
  if (phase === Phase.UNSPECIFIED) return null;
  return (
    <p data-phase className="m-0 text-[12.5px] leading-[1.55]">
      <Help
        className="text-ink-label"
        help={PHASE_AXIS_HELP}
        of={within("[data-phase]")}
      >
        Phase
      </Help>{" "}
      <span
        className={
          phase === Phase.UNKNOWN
            ? "text-amber-uncertainty-heading"
            : "font-medium text-ink-primary"
        }
      >
        {phaseWord(phase)}
      </span>
      <span className={`ml-[6px] ${STATEMENT}`}>{PHASE_HELP[phase]}</span>
    </p>
  );
}

/** What the sources say of the diagnosis's gene, on a line of their own under what the diagnosis
 *  claims, so that they start at one place in every entry of the list: how many curations of its
 *  validity the record holds, of whatever disease, then how many gene entries of PanelApp
 *  Australia's panels it holds at each confidence level. Neither chip names one classification
 *  or one level for the gene: the record does not state which curation or which panel is about
 *  the diagnosis's disease. */
function GeneChips({
  gene: evidence,
}: {
  gene: GeneFacts | undefined;
}): React.ReactElement | null {
  if (evidence === undefined) return null;
  const curated = evidence.validity.length;
  const levels = panelLevels(evidence.panels);
  // A source that answered and holds nothing of the gene is a fact of its own.
  const uncurated = curated === 0 && evidence.validitySource !== undefined;
  const unlisted = levels.length === 0 && evidence.panelsSource !== undefined;
  if (curated === 0 && levels.length === 0 && !uncurated && !unlisted)
    return null;
  return (
    <span className="flex basis-full flex-wrap items-baseline gap-[5px]">
      {uncurated && (
        <span className={`${CHIP} text-ink-muted`}>{NO_CURATION}</span>
      )}
      {curated > 0 && (
        <Help plain of={TITLE_LINE} className={CHIP} help={CURATIONS_HELP}>
          {plural(curated, "validity curation", "validity curations")}
        </Help>
      )}
      {levels.length > 0 && (
        <Help
          plain
          of={TITLE_LINE}
          className={`${CHIP_BOX} max-w-full`}
          help={PANELS_HELP}
        >
          <PanelCounts levels={levels} />
        </Help>
      )}
      {unlisted && <span className={`${CHIP} text-ink-muted`}>{NO_PANEL}</span>}
    </span>
  );
}

// PanelApp's colour for each of its levels, as a small mark before the level's count. A mark is
// of one count, never of the gene.
const LEVEL_MARK: Record<
  Exclude<Confidence, Confidence.UNSPECIFIED>,
  string
> = {
  [Confidence.GREEN]: "bg-status-done-dot",
  [Confidence.AMBER]: "bg-amber-uncertainty-icon",
  [Confidence.RED]: "bg-error-text",
  [Confidence.NO_LIST]: "bg-ink-ghost",
};

/** A gene's entries on PanelApp's panels, as the words of its chip: how many state each
 *  confidence level that occurs, as "PanelApp gene entries: 2 Green, 1 Amber, 2 Red". A chip
 *  wider than its line breaks between two counts. */
function PanelCounts({
  levels,
}: {
  levels: readonly PanelLevel[];
}): React.ReactElement {
  return (
    <>
      PanelApp gene entries:
      {levels.map(({ confidence, entries }, index) => (
        <Fragment key={confidence}>
          {" "}
          <span className="whitespace-nowrap">
            <span
              aria-hidden
              className={`mr-[3px] inline-block size-[6px] rounded-full align-[1px] ${LEVEL_MARK[stated(confidence)]}`}
            />
            {entries} {confidenceWord(confidence)}
            {index < levels.length - 1 && ","}
          </span>
        </Fragment>
      ))}
    </>
  );
}

/** A panel's confidence level as one of the levels a record states. Raises for the member that
 *  states none, which the record's rules refuse on a panel. */
function stated(
  confidence: Confidence,
): Exclude<Confidence, Confidence.UNSPECIFIED> {
  if (confidence === Confidence.UNSPECIFIED) {
    throw new Error("a panel states its confidence level");
  }
  return confidence;
}

function DiagnosisEvidence({
  entry,
  diagnosis,
  scope,
}: {
  entry: Entry;
  diagnosis: CandidateDiagnosis;
  scope: Scope;
}): React.ReactElement {
  const unread = termsUnread(scope.family);
  return (
    <div data-section="evidence" className="pt-[5px] pb-[4px]">
      <div
        data-section="phenotype"
        className="grid grid-cols-1 gap-x-[20px] gap-y-[8px] @[560px]:grid-cols-2"
      >
        <TermList
          title="Phenotype explained by this diagnosis"
          ids={diagnosis.explainedTermIds}
          family={scope.family}
          none="The record names no term that this diagnosis explains."
        />
        <TermList
          title="Left unexplained by the entry"
          ids={entry.unexplainedTermIds}
          family={scope.family}
          none="The record names no term that the entry leaves unexplained."
          tone="text-amber-uncertainty-heading"
        />
      </div>
      {unread !== undefined && (
        <p className={`m-0 mt-[4px] text-[12px] ${STATEMENT}`}>{unread}</p>
      )}
      <GeneTables diagnosis={diagnosis} />
      {diagnosis.variants.map((variant) => (
        <VariantCard
          key={variant.id}
          entry={entry}
          diagnosis={diagnosis}
          variant={variant}
          scope={scope}
        />
      ))}
    </div>
  );
}

// At least wide enough for its columns to read, and scrolled inside its box in a narrower widget.
const TABLE = "w-full border-collapse text-[12.5px] leading-[1.5]";
const HEAD =
  "sticky top-0 border-b border-line-row bg-white py-[2px] pr-[10px] text-left text-[11.5px] font-medium text-ink-label";
const CELL = "py-[2px] pr-[10px] align-top";
// A long list scrolls inside itself, under its headings.
const SCROLLS = "max-h-[196px]";
// A statement's date, in a box at least as wide as a date with a time of day
// (`2018-03-30 13:31:56`, 19 characters), so that the column holds one on a line beside long
// texts. The sources' longer forms are one word, which `unbroken` holds. A box of several lines
// stands on its row's baseline by its first line where the browser knows `baseline-source`.
const DATE =
  "inline-block min-w-[19ch] font-mono text-[11.5px] text-ink-muted [baseline-source:first]";

/** One of the two lists of a gene's facts in its place: the list where the record holds entries,
 *  that the source holds none where it answered with none, and otherwise why the record holds no
 *  such block. A line saying what a block that is held lacks stands under it, above its source. */
function Listing({
  evidence,
  block,
  source,
  none,
  children,
}: {
  evidence: GeneFacts;
  block: Block;
  /** The block's source, set where it answered. */
  source: Source | undefined;
  /** What the widget says where the source answered and holds nothing of the gene. */
  none: string;
  /** The list, for a block that holds entries; null for one that holds none. */
  children: React.ReactElement | null;
}): React.ReactElement {
  const gap = gapReason(evidence.gaps, block);
  if (children === null && source === undefined) {
    return (
      <p className={`m-0 text-[12.5px] ${STATEMENT}`}>
        {gap ?? blockWords(block).absent}
      </p>
    );
  }
  return (
    <>
      {children ?? <p className="m-0 text-[12.5px]">{none}</p>}
      <GapLine reason={gap} />
      <SourceLine source={source} />
    </>
  );
}

/** What the list of panels says where the snapshot answered and holds no gene entry for the gene.
 *  The record's panels are PanelApp's gene entries, so a panel can still list the gene through an
 *  STR entry or inside a region entry. */
const NO_GENE_ENTRY =
  "No gene entry on a PanelApp Australia panel. A panel can still list the gene through an STR entry or inside a region entry, which the record does not hold.";

/** What the sources say of the diagnosis's gene: every curation of its validity, with the
 *  disease and the id that its source states and a row for each statement that the curation
 *  holds, and every entry of a PanelApp Australia panel for it, each list with its source. The
 *  curations stand in the order of `curationsInOrder` and a curation's statements in the record's
 *  order, so no classification stands first for being the highest and no statement for being the
 *  latest. A statement's date is drawn as the record holds it, the source's own text, and breaks
 *  as the texts beside it do, since the record sets no greatest length for it. A statement that
 *  states no date has a cell that is empty to the eye, because a dash there would read as a date.
 *  No curation is marked as the diagnosis's: which of them bears on the diagnosis is the agent's
 *  judgement, which its reasoning states. */
function GeneTables({
  diagnosis,
}: {
  diagnosis: CandidateDiagnosis;
}): React.ReactElement {
  const evidence = diagnosis.geneFacts;
  const gene = geneName(diagnosis);
  return (
    <div data-section="gene" className="mt-[11px]">
      <PartHeading>
        Gene
        {gene?.symbol === true && (
          <>
            {" "}
            <span className="italic">{gene.text}</span>
          </>
        )}
        {diagnosis.hgncId !== "" && (
          <>
            {" "}
            <span className="font-mono text-[11.5px] font-normal text-ink-muted">
              {diagnosis.hgncId}
            </span>
          </>
        )}
      </PartHeading>
      {evidence === undefined ? (
        <p className={`m-0 text-[12.5px] ${STATEMENT}`}>
          {diagnosis.hgncId === ""
            ? "This diagnosis rests on no single gene."
            : "The record holds no facts about this gene from a source."}
        </p>
      ) : (
        <div className="grid grid-cols-1 gap-y-[8px]">
          <div className="min-w-0">
            <Listing
              evidence={evidence}
              block={Block.VALIDITY}
              source={evidence.validitySource}
              none={NO_CURATION}
            >
              {evidence.validity.length === 0 ? null : (
                <ScrollBox
                  label={blockWords(Block.VALIDITY).name}
                  className={SCROLLS}
                >
                  <table className={`${TABLE} min-w-[700px]`}>
                    <caption className="sr-only">
                      {blockWords(Block.VALIDITY).name}
                    </caption>
                    <thead>
                      <tr>
                        <th scope="col" className={HEAD}>
                          Curated by
                        </th>
                        <th scope="col" className={HEAD}>
                          Disease
                        </th>
                        <th scope="col" className={HEAD}>
                          Inheritance
                        </th>
                        <th scope="col" className={HEAD}>
                          Stated by
                        </th>
                        <th scope="col" className={HEAD}>
                          Classification
                        </th>
                        <th scope="col" className={`${HEAD} pr-0`}>
                          <Help help={STATEMENT_DATE_HELP} of={TABLE_IN_VIEW}>
                            Date
                          </Help>
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {curationsInOrder(evidence.validity).map(
                        (curation, index) =>
                          curation.statements.map((statement, place) => (
                            <tr
                              // biome-ignore lint/suspicious/noArrayIndexKey: curations and their statements carry no id
                              key={`${index}.${place}`}
                              className="border-b border-line-row"
                            >
                              {/* What a curation states once stands beside all its statements. */}
                              {place === 0 && (
                                <>
                                  <td
                                    rowSpan={curation.statements.length}
                                    className={CELL}
                                  >
                                    {unbroken(curation.source)}
                                  </td>
                                  <td
                                    rowSpan={curation.statements.length}
                                    className={CELL}
                                  >
                                    {unbroken(curation.disease)}{" "}
                                    <span className="font-mono text-[11.5px] whitespace-nowrap text-ink-muted">
                                      {curation.ontologyId}
                                    </span>
                                  </td>
                                  <td
                                    rowSpan={curation.statements.length}
                                    className={CELL}
                                  >
                                    {curation.inheritance}
                                  </td>
                                </>
                              )}
                              <td className={CELL}>
                                {statement.submitter === "" ? (
                                  <Blank />
                                ) : (
                                  unbroken(statement.submitter)
                                )}
                              </td>
                              <td className={`${CELL} text-ink-primary`}>
                                {statement.classification}
                              </td>
                              <td className={`${CELL} pr-0 wrap-anywhere`}>
                                {statement.date === "" ? (
                                  <span className="sr-only">not stated</span>
                                ) : (
                                  <span className={DATE}>
                                    {unbroken(statement.date)}
                                  </span>
                                )}
                              </td>
                            </tr>
                          )),
                      )}
                    </tbody>
                  </table>
                </ScrollBox>
              )}
            </Listing>
          </div>
          <div className="min-w-0">
            <Listing
              evidence={evidence}
              block={Block.PANELS}
              source={evidence.panelsSource}
              none={NO_GENE_ENTRY}
            >
              {evidence.panels.length === 0 ? null : (
                <ScrollBox
                  label={blockWords(Block.PANELS).name}
                  className={SCROLLS}
                >
                  <table className={`${TABLE} min-w-[440px]`}>
                    <caption className="sr-only">
                      {blockWords(Block.PANELS).name}
                    </caption>
                    <thead>
                      <tr>
                        <th scope="col" className={HEAD}>
                          PanelApp Australia panel
                        </th>
                        <th scope="col" className={HEAD}>
                          Confidence
                        </th>
                        <th scope="col" className={`${HEAD} pr-0`}>
                          Mode
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {evidence.panels.map((listed, index) => (
                        // biome-ignore lint/suspicious/noArrayIndexKey: panels carry no id, and are drawn as written
                        <tr key={index} className="border-b border-line-row">
                          <td className={`${CELL} wrap-break-word`}>
                            {unbroken(listed.panel)}
                          </td>
                          <td className={`${CELL} text-ink-primary`}>
                            {confidenceWord(listed.confidence)}
                          </td>
                          <td className={`${CELL} pr-0`}>
                            {listed.inheritance}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </ScrollBox>
              )}
            </Listing>
          </div>
        </div>
      )}
    </div>
  );
}
