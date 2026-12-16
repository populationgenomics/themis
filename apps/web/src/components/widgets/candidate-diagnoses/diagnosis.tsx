"use client";

import { Fragment, type ReactNode, useId } from "react";
import {
  CandidateDiagnoses_Gap_Block as Block,
  type CandidateDiagnoses_CandidateDiagnosis as CandidateDiagnosis,
  CandidateDiagnoses_PanelEntry_Confidence as Confidence,
  type CandidateDiagnoses_Entry as Entry,
  type CandidateDiagnoses_GeneFacts as GeneFacts,
  type CandidateDiagnoses_PanelEntry as PanelEntry,
  CandidateDiagnoses_CandidateDiagnosis_Phase as Phase,
  type CandidateDiagnoses_Source as Source,
  type CandidateDiagnoses_Validity as Validity,
} from "@/models/widgets";
import { ScrollBox, unbroken } from "../case-analysis-layout";
import { DisclosurePanel, DisclosureRow } from "../disclosure";
import { GeneView } from "./gene-view";
import {
  PANELS_HELP,
  PHASE_AXIS_HELP,
  PHASE_HELP,
  SEGREGATION_HELP,
  STATEMENT_DATE_HELP,
  VARIANT_EVIDENCE_HELP,
} from "./help-text";
import {
  curationsInOrder,
  curationUrl,
  diagnosisName,
  gapReason,
  geneName,
  genePages,
  type PanelLevel,
  panelEntryUrl,
  panelLevels,
} from "./model";
import {
  Blank,
  FOCUS,
  GapLine,
  Help,
  LINK_OUT,
  OutLink,
  RatingLine,
  SourcedHeading,
  SourceWords,
  STATEMENT,
  TABLE_IN_VIEW,
  TAG,
  within,
} from "./parts";
import type { Scope } from "./scope";
import {
  type MarkedPhenotype,
  marked,
  PhenotypeList,
  termsUnread,
} from "./terms";
import { VariantLines } from "./variant-lines";
import {
  blockWords,
  confidenceWord,
  inheritanceShort,
  inheritanceWord,
  phaseWord,
} from "./words";

// One candidate diagnosis: its title line, which opens the gene's evidence, one line for each of
// its variants, which opens that variant's facts, the phase where the record states one, how
// strong the evidence is that the variants cause the disease, and how well they go with the
// disease in the family where the record rates that. The gene's evidence: what HGNC records of
// the gene and its pages on other sites, the phenotype against the diagnosis, the gene view, and
// what the sources say of the gene. A block that the record holds from a source names the source
// and its versions in the help on its heading.

/** A chip on the title line: a sourced fact about the diagnosis's gene. `CHIP` holds its text on
 *  one line; `CHIP_BOX` alone is for a text that may have to break inside its chip. */
const CHIP_BOX =
  "inline-block rounded-badge border border-line-primary bg-white px-[6px] text-[13.5px] leading-[1.55] text-ink-label";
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
  pedigree,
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
  /** The entry's pedigree, for the entry's first diagnosis while it is open: it opens under the
   *  title, above the gene's evidence. */
  pedigree?: ReactNode;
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
        {/* The title runs on with the mode right after its last word; the panels' chip stands at
            the line's right end, and under the title where the widget is too narrow for both. */}
        <div className="flex flex-wrap items-baseline gap-x-[12px] gap-y-[2px]">
          <div className="min-w-0 flex-[1_1_240px]">
            <h4
              id={headingId}
              aria-labelledby={namedBy}
              className="m-0 inline text-[16.5px] leading-[1.45] font-normal text-ink-body wrap-anywhere"
            >
              {gene !== undefined && (
                <>
                  <span
                    className={
                      gene.symbol
                        ? "text-[17px] font-semibold text-ink-primary italic"
                        : "font-mono text-[15px] font-semibold text-ink-primary"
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
                <Disease diagnosis={diagnosis} />
              </span>
            </h4>{" "}
            <span className={`${TAG} ml-[4px]`}>
              <span aria-hidden>{inheritanceShort(diagnosis.inheritance)}</span>
              <span className="sr-only">
                {inheritanceWord(diagnosis.inheritance)}
              </span>
            </span>
          </div>
          <PanelChip gene={diagnosis.geneFacts} />
        </div>
      </DisclosureRow>
      {pedigree}
      {/* The gene's evidence opens under the title and the sources' chips, above the variants. */}
      {open && (
        <DisclosurePanel id={panel} className="mt-[6px] mb-[18px]">
          <DiagnosisEvidence
            entry={entry}
            diagnosis={diagnosis}
            scope={scope}
          />
        </DisclosurePanel>
      )}
      <div className={`${UNDER_TITLE} mt-[8px]`}>
        <VariantLines
          entry={entry}
          diagnosis={diagnosis}
          scope={scope}
          labelledBy={headingId}
        />
        <div className="mt-[10px]">
          <PhaseLine phase={diagnosis.phase} />
          <div className="mt-[2px]">
            <RatingLine
              label="Variant evidence"
              help={VARIANT_EVIDENCE_HELP}
              rating={diagnosis.variantEvidence}
              whole={reasonsWhole}
            />
            {diagnosis.segregation !== undefined && (
              <RatingLine
                label="Segregation"
                help={SEGREGATION_HELP}
                rating={diagnosis.segregation}
                whole={reasonsWhole}
              />
            )}
            {entryFit}
          </div>
        </div>
      </div>
    </div>
  );
}

/** A diagnosis's disease by its label. Where the record states the disease's id, the label says it
 *  on hover and on keyboard focus. */
function Disease({
  diagnosis,
}: {
  diagnosis: CandidateDiagnosis;
}): React.ReactNode {
  if (diagnosis.ontologyId === "") return unbroken(diagnosis.disease);
  return (
    <Help
      of={TITLE_LINE}
      help={
        <span data-disease-id>
          Disease id{" "}
          <span className="font-mono text-[12px] whitespace-nowrap">
            {diagnosis.ontologyId}
          </span>
        </span>
      }
    >
      {unbroken(diagnosis.disease)}
    </Help>
  );
}

/** The phase that a diagnosis of two or more variants states, under their lines: its word, what
 *  the word says of the variants, and on hover and focus what a phase is. Nothing for a diagnosis
 *  that states none, as the record's rules have it for one variant, with or without a uniparental
 *  disomy beside it. */
function PhaseLine({ phase }: { phase: Phase }): React.ReactElement | null {
  if (phase === Phase.UNSPECIFIED) return null;
  return (
    <p data-phase className="m-0 text-[14.5px] leading-[1.55]">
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

/** What PanelApp Australia's panels hold of the diagnosis's gene, at the right end of its title
 *  line, so that it stands at one place in every entry of the list: how many gene entries the
 *  record holds at each confidence level, or that the snapshot holds none. The chip names no one
 *  level for the gene: the record does not state which panel is about the diagnosis's disease. The
 *  gene's curations are in its evidence. */
function PanelChip({
  gene: evidence,
}: {
  gene: GeneFacts | undefined;
}): React.ReactElement | null {
  if (evidence === undefined) return null;
  const levels = panelLevels(evidence.panels);
  if (levels.length > 0) {
    return (
      <Help
        plain
        of={TITLE_LINE}
        className={`${CHIP_BOX} ml-auto max-w-full`}
        help={PANELS_HELP}
      >
        <PanelCounts levels={levels} />
      </Help>
    );
  }
  // A snapshot that answered and holds no entry of the gene is a fact of its own.
  if (evidence.panelsSource !== undefined) {
    return <span className={`${CHIP} ml-auto text-ink-muted`}>{NO_PANEL}</span>;
  }
  return null;
}

/** A panel's name in the gene's table: a link to PanelApp Australia's page for the gene's entry on
 *  the panel, opened in a new tab, where the record states the panel's id. */
function PanelName({
  entry,
  gene,
}: {
  entry: PanelEntry;
  gene: GeneFacts;
}): React.ReactNode {
  const url = panelEntryUrl(entry, gene);
  if (url === undefined) return unbroken(entry.panel);
  return (
    <a
      href={url}
      target="_blank"
      rel="noreferrer"
      className={`${LINK_OUT} ${FOCUS}`}
    >
      {unbroken(entry.panel)}
      <span className="sr-only"> (opens in a new tab)</span>
    </a>
  );
}

/** The disease of a curation in the gene's table, as its source labels it: a link to the source's
 *  page for the curation (`curationUrl`), opened in a new tab, for a source that has one. */
function CurationDisease({
  curation,
  hgncId,
}: {
  curation: Validity;
  hgncId: string;
}): React.ReactNode {
  const url = curationUrl(curation, hgncId);
  if (url === undefined || curation.disease === "") {
    return unbroken(curation.disease);
  }
  return (
    <a
      href={url}
      target="_blank"
      rel="noreferrer"
      className={`${LINK_OUT} ${FOCUS}`}
    >
      {unbroken(curation.disease)}
      <span className="sr-only"> (opens in a new tab)</span>
    </a>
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

/** The phenotypes that `diagnosis` does not explain, as its entry states them: first those the
 *  entry leaves unexplained, against it, then those another of its diagnoses explains, which bear
 *  on it neither way. Each that another diagnosis explains names it. In each of the two the terms
 *  come before the features. */
function notExplained(
  entry: Entry,
  diagnosis: CandidateDiagnosis,
): MarkedPhenotype[] {
  const all: MarkedPhenotype[] = [
    ...notExplainedOf(
      entry,
      diagnosis,
      entry.unexplainedTermIds,
      (of) => of.explainedTermIds,
    ).map(({ value, ...how }) => ({ term: value, ...how })),
    ...notExplainedOf(
      entry,
      diagnosis,
      entry.unexplainedFeatures,
      (of) => of.explainedFeatures,
    ).map(({ value, ...how }) => ({ feature: value, ...how })),
  ];
  return [
    ...all.filter((phenotype) => phenotype.support === "against"),
    ...all.filter((phenotype) => phenotype.support === "neutral"),
  ];
}

/** `notExplained` for the terms alone or the features alone, each by its id or its words:
 *  `unexplained` is the entry's list of them, and `explained` reads a diagnosis's. A feature is
 *  the same one where its words are the same. */
function notExplainedOf(
  entry: Entry,
  diagnosis: CandidateDiagnosis,
  unexplained: readonly string[],
  explained: (of: CandidateDiagnosis) => readonly string[],
): { value: string; support: "against" | "neutral"; note?: React.ReactNode }[] {
  const own = new Set(explained(diagnosis));
  const open = new Set(unexplained);
  const explainers = new Map<string, CandidateDiagnosis[]>();
  for (const other of entry.diagnoses) {
    if (other === diagnosis) continue;
    for (const value of explained(other)) {
      if (own.has(value)) continue;
      explainers.set(value, [...(explainers.get(value) ?? []), other]);
    }
  }
  return [
    ...unexplained,
    ...[...explainers.keys()].filter((value) => !open.has(value)),
  ].map((value) => {
    const by = explainers.get(value);
    return {
      value,
      support: open.has(value) ? "against" : "neutral",
      note: by === undefined ? undefined : <ExplainedBy diagnoses={by} />,
    };
  });
}

function ExplainedBy({
  diagnoses,
}: {
  diagnoses: readonly CandidateDiagnosis[];
}): React.ReactElement {
  return (
    <>
      explained by{" "}
      {diagnoses.map((other, index) => {
        const { name, symbol } = diagnosisName(other);
        return (
          <Fragment key={other.id}>
            {index > 0 && " and "}
            {symbol ? <i>{name}</i> : unbroken(name)}
          </Fragment>
        );
      })}
    </>
  );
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
  const explained = marked(
    diagnosis.explainedTermIds,
    diagnosis.explainedFeatures,
    "strong",
  );
  const open = notExplained(entry, diagnosis);
  const unread = termsUnread(scope.family, [...explained, ...open]);
  // A diagnosis that rests on no single gene, as a uniparental disomy does, is named as a diagnosis.
  const subject = diagnosis.hgncId === "" ? "diagnosis" : "gene";
  return (
    <div data-section="evidence" className="pt-[5px] pb-[4px]">
      <GeneRecord diagnosis={diagnosis} />
      <div
        data-section="phenotype"
        className="grid grid-cols-1 gap-x-[20px] gap-y-[8px] @[560px]:grid-cols-2"
      >
        <PhenotypeList
          title={`Phenotype explained by this ${subject}`}
          phenotypes={explained}
          family={scope.family}
          none="None"
        />
        <PhenotypeList
          title={`Left unexplained by this ${subject}`}
          phenotypes={open}
          family={scope.family}
          none="None"
        />
      </div>
      {unread !== undefined && (
        <p className={`m-0 mt-[4px] text-[14px] ${STATEMENT}`}>{unread}</p>
      )}
      <GeneView gene={diagnosis.geneFacts} scope={scope} />
      <GeneTables diagnosis={diagnosis} />
    </div>
  );
}

/** Which gene a diagnosis rests on, at the head of its evidence: the name HGNC approves for it,
 *  which says the source of HGNC's record and its versions on hover and on keyboard focus, the
 *  other symbols HGNC records for it and its pages on other sites, HGNC's last. Nothing for a
 *  diagnosis that rests on no single gene. */
function GeneRecord({
  diagnosis,
}: {
  diagnosis: CandidateDiagnosis;
}): React.ReactElement | null {
  const hgnc = diagnosis.geneFacts?.hgnc;
  const pages = genePages(diagnosis);
  if (hgnc === undefined && pages.length === 0) return null;
  // A screen reader's list of a page's links names every diagnosis's links alike without the gene.
  const gene = geneName(diagnosis);
  const others =
    hgnc !== undefined &&
    (hgnc.previousSymbols.length > 0 || hgnc.aliasSymbols.length > 0);
  return (
    <div
      data-section="gene-record"
      className="mb-[14px] text-[14.5px] leading-[1.5] text-ink-body"
    >
      {hgnc !== undefined && (
        <p data-hgnc-name className="m-0 text-[15px]">
          {hgnc.source === undefined ? (
            unbroken(hgnc.name)
          ) : (
            <Help help={<SourceWords sources={[hgnc.source]} />}>
              {unbroken(hgnc.name)}
            </Help>
          )}
        </p>
      )}
      {others && (
        <p className="m-0 flex flex-wrap gap-x-[16px]">
          <Symbols label="Previous symbols" symbols={hgnc.previousSymbols} />
          <Symbols label="Alias symbols" symbols={hgnc.aliasSymbols} />
        </p>
      )}
      {pages.length > 0 && (
        <p className="m-0 mt-[2px] flex flex-wrap gap-x-[14px]">
          {pages.map((page) => (
            <Fragment key={page.href}>
              <OutLink href={page.href}>
                {page.label}
                {gene !== undefined && (
                  <span className="sr-only"> for {gene.text}</span>
                )}
              </OutLink>{" "}
            </Fragment>
          ))}
        </p>
      )}
    </div>
  );
}

/** One kind of a gene's other symbols, after its label; nothing where the gene has none. */
function Symbols({
  label,
  symbols,
}: {
  label: string;
  symbols: readonly string[];
}): React.ReactElement | null {
  if (symbols.length === 0) return null;
  return (
    <span>
      <span className="font-medium text-ink-label">{label}</span>{" "}
      <span className="italic">{symbols.join(", ")}</span>{" "}
    </span>
  );
}

// At least wide enough for its columns to read, and scrolled inside its box in a narrower widget.
const TABLE = "w-full border-collapse text-[14.5px] leading-[1.5]";
const HEAD =
  "sticky top-0 border-b border-line-row bg-white py-[2px] pr-[10px] text-left text-[13.5px] font-medium text-ink-label";
const CELL = "py-[2px] pr-[10px] align-top";
// A long list scrolls inside itself, under its headings.
const SCROLLS = "max-h-[227px]";
// A statement's date, in a box at least as wide as a date with a time of day
// (`2018-03-30 13:31:56`, 19 characters), so that the column holds one on a line beside long
// texts. The sources' longer forms are one word, which `unbroken` holds. A box of several lines
// stands on its row's baseline by its first line where the browser knows `baseline-source`.
const DATE =
  "inline-block min-w-[19ch] font-mono text-[13.5px] text-ink-muted [baseline-source:first]";

/** One of the two lists of a gene's facts in its place: under the block's name the list where the
 *  record holds entries, or that the source holds none where it answered with none, and otherwise
 *  why the record holds no such block. The name says the block's source and its versions on hover
 *  and on keyboard focus. A line saying what a block that is held lacks stands under it. */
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
      <p className={`m-0 text-[14.5px] ${STATEMENT}`}>
        {gap ?? blockWords(block).absent}
      </p>
    );
  }
  return (
    <>
      <SourcedHeading sources={source === undefined ? [] : [source]}>
        {blockWords(block).name}
      </SourcedHeading>
      {children ?? <p className="m-0 text-[14.5px]">{none}</p>}
      <GapLine reason={gap} />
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
 *  holds, and every entry of a PanelApp Australia panel for it, each list under its name. The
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
    <div data-section="gene" className="mt-[22px]">
      {/* Drawn for a screen reader alone, so that the tables do not read as part of the gene view. */}
      <h5 className="sr-only">
        {gene === undefined ? "Gene" : `Gene ${gene.text}`}
      </h5>
      {evidence === undefined ? (
        <p className={`m-0 text-[14.5px] ${STATEMENT}`}>
          {diagnosis.hgncId === ""
            ? "This diagnosis rests on no single gene."
            : "The record holds no facts about this gene from a source."}
        </p>
      ) : (
        <div className="grid grid-cols-1 gap-y-[22px]">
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
                          Panel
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
                        // biome-ignore lint/suspicious/noArrayIndexKey: two entries of one panel share its id, and are drawn as written
                        <tr key={index} className="border-b border-line-row">
                          <td className={`${CELL} wrap-break-word`}>
                            <PanelName entry={listed} gene={evidence} />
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
                                    <CurationDisease
                                      curation={curation}
                                      hgncId={diagnosis.hgncId}
                                    />{" "}
                                    <span className="font-mono text-[13.5px] whitespace-nowrap text-ink-muted">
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
        </div>
      )}
      {evidence !== undefined && evidence.transcriptMap === undefined && (
        <NoGeneView reason={gapReason(evidence.gaps, Block.TRANSCRIPT_MAP)} />
      )}
    </div>
  );
}

/** Why the record holds no gene view of the diagnosis, among the gene's facts: the line of its
 *  gaps. Nothing where the record holds no such line. */
function NoGeneView({
  reason,
}: {
  reason: string | undefined;
}): React.ReactElement | null {
  if (reason === undefined) return null;
  return (
    <p
      data-section="no-gene-view"
      className={`m-0 mt-[6px] text-[14px] leading-[1.5] ${STATEMENT}`}
    >
      <span className="font-medium text-ink-label">
        {blockWords(Block.TRANSCRIPT_MAP).name}
      </span>{" "}
      {unbroken(reason)}
    </p>
  );
}
