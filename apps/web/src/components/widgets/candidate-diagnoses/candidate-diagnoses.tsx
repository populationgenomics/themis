"use client";

import { Fragment, useId, useState } from "react";
import { CitationMark } from "@/components/workbench/citation";
import {
  type CandidateDiagnoses,
  CandidateDiagnosesSchema,
  type CandidateDiagnoses_CandidateDiagnosis as CandidateDiagnosis,
  type CandidateDiagnoses_Citation as Citation,
  type CandidateDiagnoses_Entry as Entry,
  CandidateDiagnoses_Outcome as Outcome,
  type CandidateDiagnoses_SetAside as SetAside,
} from "@/models/widgets";
import { CARD_WIDTH, PROSE, unbroken } from "../case-analysis-layout";
import { DisclosurePanel, DisclosureRow } from "../disclosure";
import { useFamily } from "../family/family";
import { JudgementFailure, NoteControl } from "../judgement-controls";
import type { WidgetProps } from "../registry";
import { useJudgements } from "../use-judgements";
import { Diagnosis } from "./diagnosis";
import {
  OUTCOME_AXIS_HELP,
  OUTCOME_HELP,
  PHENOTYPE_FIT_HELP,
} from "./help-text";
import { leadingEntry, plural, setAsideNames } from "./model";
import { Help, PartHeading, RatingLine, STATEMENT, within } from "./parts";
import { PedigreeButton, PedigreeFold } from "./pedigree";
import { entryAddress, guardAddresses, guardAt, type Scope } from "./scope";
import { marked, PhenotypeList, termsUnread } from "./terms";
import { VerdictControl, VerdictShown } from "./verdict";
import { outcomeWord } from "./words";

// The candidate diagnoses of a family's case, as the working document draws them
// (docs/design/analysis-scenarios.md): a header with the call on the list and the leading entry,
// then the entries in rank order, each a numbered block with "or" on the rule above it and the
// diagnoses of one entry held in one bracket and joined by "and", and last the candidates set
// aside. Several things open from it: an entry's rationale, a diagnosis's evidence of its gene and
// its curations, each variant's evidence from the chevron on its line, and a variant's full
// evidence one click further. A curator gives each entry a verdict and a
// note, and ticks a variant whose reads they checked. The registry validates a payload before it
// is drawn.

export function CandidateDiagnosesWidget(
  props: WidgetProps<CandidateDiagnoses>,
): React.ReactElement {
  const { payload, ...host } = props;
  const { onCitation, revision } = host;
  const title = useId();
  const guards = useJudgements(
    props,
    CandidateDiagnosesSchema,
    guardAddresses(payload.ranked),
  );
  const scope: Scope = {
    family: useFamily(),
    guards,
    offered: revision.curatorEmail !== null,
    onCitation,
    host,
  };
  const entries = payload.ranked;
  return (
    <section
      data-widget="candidate-diagnoses"
      aria-labelledby={title}
      className={`@container my-[16px] rounded-card border border-line-primary bg-white text-ink-body ${CARD_WIDTH}`}
    >
      <header data-section="header" className="px-[14px] pt-[10px] pb-[11px]">
        <div className="flex flex-wrap items-baseline gap-x-[10px] gap-y-[2px]">
          <h3
            id={title}
            className="m-0 flex-1 text-[15.5px] font-semibold text-ink-primary"
          >
            Candidates
          </h3>
          <span className="text-[14.5px] text-ink-muted">
            {entries.length === 0
              ? "no entries"
              : plural(entries.length, "entry", "entries")}
            {payload.setAside.length > 0 &&
              `, ${payload.setAside.length} set aside`}
          </span>
        </div>
        {(payload.outcome !== Outcome.UNSPECIFIED || entries.length > 0) && (
          <div
            data-section="outcome"
            className="mt-[7px] flex flex-wrap items-baseline gap-x-[10px] gap-y-[4px]"
          >
            <OutcomeChip outcome={payload.outcome} />
            {entries.length > 0 && <Leading entry={entries[0]} />}
          </div>
        )}
        {payload.summary !== "" && (
          <p
            className={`m-0 mt-[6px] text-[15.5px] leading-[1.55] text-ink-body ${PROSE}`}
          >
            {unbroken(payload.summary)}
          </p>
        )}
      </header>
      {entries.length === 0 ? (
        <p className="m-0 border-t border-line-primary px-[14px] py-[11px] text-[15.5px] leading-[1.5] text-ink-muted">
          The run searched and found no candidate diagnosis.
        </p>
      ) : (
        <ol className="m-0 list-none p-0">
          {entries.map((entry, index) => (
            <EntryBlock
              key={entry.id}
              entry={entry}
              rank={index + 1}
              scope={scope}
            />
          ))}
        </ol>
      )}
      {payload.setAside.length > 0 && <SetAsideRow items={payload.setAside} />}
    </section>
  );
}

const CALL =
  "inline-block shrink-0 rounded-badge border px-[8px] py-[1px] text-[14.5px] font-semibold whitespace-nowrap";

/** The colours of a call on the list: green for a strong candidate, amber for a possible one,
 *  slate for none. */
const OUTCOME_TONE: Record<Exclude<Outcome, Outcome.UNSPECIFIED>, string> = {
  [Outcome.STRONG_CANDIDATE]:
    "border-status-done-border bg-status-done-bg text-status-done-fg",
  [Outcome.POSSIBLE_CANDIDATE]:
    "border-amber-uncertainty-border bg-amber-uncertainty-bg text-amber-uncertainty-heading",
  [Outcome.NO_STRONG_CANDIDATE]:
    "border-status-idle-border bg-status-idle-bg text-status-idle-fg",
};

/** The call on the list. Nothing for a list that states none, as a list with entries may. */
function OutcomeChip({
  outcome,
}: {
  outcome: Outcome;
}): React.ReactElement | null {
  if (outcome === Outcome.UNSPECIFIED) return null;
  return (
    <Help
      plain
      // The leading entry stands beside the call, and under it in a narrow widget.
      of={within('[data-section="outcome"]')}
      className={`${CALL} ${OUTCOME_TONE[outcome]}`}
      help={
        <>
          <span className="block text-ink-primary">
            {OUTCOME_HELP[outcome]}
          </span>
          <span className="mt-[4px] block">{OUTCOME_AXIS_HELP}</span>
        </>
      }
    >
      {outcomeWord(outcome)}
    </Help>
  );
}

/** The leading entry in words: each of its diagnoses by its gene and the mode of inheritance it
 *  claims. */
function Leading({ entry }: { entry: Entry }): React.ReactElement {
  const diagnoses = leadingEntry(entry);
  return (
    <span className="min-w-0 text-[17.5px] leading-[1.4] text-ink-primary wrap-anywhere">
      {diagnoses.map((diagnosis, index) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: the words follow the entry's diagnoses in their order
        <Fragment key={index}>
          {index > 0 && <span className="text-ink-muted"> and </span>}
          <span className={`font-semibold ${diagnosis.symbol ? "italic" : ""}`}>
            {unbroken(diagnosis.name)}
          </span>{" "}
          <span className="text-[16px] text-ink-muted">
            {diagnosis.inheritance}
          </span>
        </Fragment>
      ))}
    </span>
  );
}

/** One entry. It is named by its rank and by what it holds: the caption of several diagnoses, or
 *  the one diagnosis's heading. Each diagnosis's heading carries the same name before its own, so
 *  a reader who moves by entry or by heading keeps the rank and whether diagnoses are claimed
 *  together. */
function EntryBlock({
  entry,
  rank,
  scope,
}: {
  entry: Entry;
  rank: number;
  scope: Scope;
}): React.ReactElement {
  const id = useId();
  const rankId = `${id}-rank`;
  const captionId = `${id}-caption`;
  const pedigreePanel = `${id}-pedigree`;
  const count = entry.diagnoses.length;
  // What of the entry is open: a diagnosis's evidence by the diagnosis's id, and the two parts of
  // its footer.
  const [opened, setOpened] = useState<ReadonlySet<string>>(NOTHING_OPEN);
  const toggle = (part: string) =>
    setOpened((held) => {
      const next = new Set(held);
      if (!next.delete(part)) next.add(part);
      return next;
    });
  // One rule for every rating of the entry: its reason is cut to two lines while the entry is
  // closed, and drawn whole once anything of the entry is open.
  const reasonsWhole = opened.size > 0;
  const fit = (
    <RatingLine
      label="Phenotype fit"
      help={PHENOTYPE_FIT_HELP}
      rating={entry.phenotypeFit}
      whole={reasonsWhole}
    />
  );
  // The entry's pedigree opens under its first diagnosis's title, the one its button stands beside.
  const pedigree = scope.family.status !== "none" && opened.has(PEDIGREE) && (
    <DisclosurePanel id={pedigreePanel} className="mt-[6px] mb-[14px]">
      <PedigreeFold entry={entry} family={scope.family} />
    </DisclosurePanel>
  );
  const diagnosisProps = (diagnosis: CandidateDiagnosis) => ({
    entry,
    diagnosis,
    scope,
    open: opened.has(`${DIAGNOSIS}${diagnosis.id}`),
    onToggle: () => toggle(`${DIAGNOSIS}${diagnosis.id}`),
    reasonsWhole,
  });
  return (
    <li
      data-entry={rank}
      aria-labelledby={`${rankId} ${captionId}`}
      // The rank's column is wide enough for the pedigree's button under the rank and, beside it,
      // the bracket of an entry of several diagnoses.
      className="relative grid grid-cols-[34px_minmax(0,1fr)] border-t border-line-primary px-[14px] pt-[12px] pb-[11px]"
    >
      {rank > 1 && (
        // Centred on the divider by its lowercase letters, which sit below the middle of the line box,
        // in a gap of the divider as wide on each side, its letters over the rank's.
        <span className="absolute top-[-12px] left-[6px] bg-white px-[8px] text-[14px] leading-[19px] font-medium text-ink-label">
          or
        </span>
      )}
      {/* The rank, and centred under it the button of the entry's pedigree where the Analysis names
          a family. Moved left by half the button's overhang, so that a rank of one digit stays where
          it stands without one. */}
      <div className="-ml-[6px] flex w-fit flex-col items-center gap-[8px]">
        <span
          id={rankId}
          className="text-[16.5px] leading-[1.5] font-semibold text-ink-primary tabular-nums"
        >
          <span className="sr-only select-none">Rank </span>
          {rank}
          <span className="sr-only select-none">:</span>
        </span>
        {scope.family.status !== "none" && (
          <PedigreeButton
            open={opened.has(PEDIGREE)}
            onToggle={() => toggle(PEDIGREE)}
            controls={pedigreePanel}
            rank={rank}
          />
        )}
      </div>
      <div className="min-w-0">
        {count === 1 ? (
          <Diagnosis
            {...diagnosisProps(entry.diagnoses[0])}
            headingId={captionId}
            namedBy={`${rankId} ${captionId}`}
            entryFit={fit}
            pedigree={pedigree}
          />
        ) : (
          <>
            <p
              id={captionId}
              className="m-0 text-[14.5px] leading-[1.55] font-semibold text-ink-label"
            >
              {count} diagnoses, claimed together
            </p>
            {/* Drawn in the rank's column, so a diagnosis starts where it does in an entry of one. */}
            <div className="relative mt-[5px]">
              <span
                aria-hidden
                className="absolute inset-y-0 left-[-14px] w-[7px] rounded-l-tag border-y-[1.5px] border-l-[1.5px] border-ink-faint"
              />
              <ul className="m-0 list-none px-0 py-[3px]">
                {entry.diagnoses.map((diagnosis, index) => {
                  const headingId = `${id}-diagnosis-${index}`;
                  return (
                    <li key={diagnosis.id}>
                      {index > 0 && (
                        <div className="py-[12px] pl-[22px] text-[14px] leading-[19px] font-medium text-ink-label">
                          and
                        </div>
                      )}
                      <Diagnosis
                        {...diagnosisProps(diagnosis)}
                        headingId={headingId}
                        namedBy={`${rankId} ${captionId} ${headingId}`}
                        pedigree={index === 0 ? pedigree : undefined}
                      />
                    </li>
                  );
                })}
              </ul>
            </div>
            <div className="mt-[10px] pl-[22px]">{fit}</div>
          </>
        )}
        <EntryFooter
          entry={entry}
          rank={rank}
          scope={scope}
          terms={opened.has(TERMS)}
          onTerms={() => toggle(TERMS)}
          argued={opened.has(RATIONALE)}
          onArgue={() => toggle(RATIONALE)}
        />
      </div>
    </li>
  );
}

const NOTHING_OPEN: ReadonlySet<string> = new Set();
// The parts of an entry that open, as its block holds them. A diagnosis is held by its id behind a
// prefix, which no name of a footer's part starts with.
const DIAGNOSIS = "diagnosis:";
const TERMS = "terms";
const RATIONALE = "rationale";
const PEDIGREE = "pedigree";

/** What stands under an entry's diagnoses: the phenotypes it leaves unexplained, the rationale for its
 *  rank, and a curator's verdict and note on it. Its entry holds which of the two is open. */
function EntryFooter({
  entry,
  rank,
  scope,
  terms,
  onTerms,
  argued: argument,
  onArgue,
}: {
  entry: Entry;
  rank: number;
  scope: Scope;
  terms: boolean;
  onTerms: () => void;
  argued: boolean;
  onArgue: () => void;
}): React.ReactElement {
  const termsPanel = useId();
  const argumentPanel = useId();
  const verdict = guardAt(scope, entryAddress(entry, "verdict"));
  const note = guardAt(scope, entryAddress(entry, "note"));
  const noteText = typeof note.view.value === "string" ? note.view.value : "";
  const unexplained = marked(
    entry.unexplainedTermIds,
    entry.unexplainedFeatures,
    "against",
  );
  const unread = termsUnread(scope.family, unexplained);
  const argues =
    entry.rationale.trim() !== "" ||
    entry.against.trim() !== "" ||
    entry.citations.length > 0;
  return (
    <div className="mt-[8px]">
      {unexplained.length > 0 && (
        <div data-section="unexplained">
          <DisclosureRow
            open={terms}
            onToggle={onTerms}
            controls={termsPanel}
            label={`Phenotypes that entry ${rank} leaves unexplained`}
          >
            <span className="text-[14.5px] text-support-against">
              {plural(
                unexplained.length,
                "recorded phenotype",
                "recorded phenotypes",
              )}{" "}
              unexplained
            </span>
          </DisclosureRow>
          {terms && (
            <DisclosurePanel id={termsPanel} className="mb-[4px] py-[2px]">
              <PhenotypeList
                phenotypes={unexplained}
                family={scope.family}
                none=""
              />
              {unread !== undefined && (
                <p className={`m-0 mt-[3px] text-[14px] ${STATEMENT}`}>
                  {unread}
                </p>
              )}
            </DisclosurePanel>
          )}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-x-[10px] gap-y-[5px]">
        <div className="min-w-[200px] flex-1" data-section="rationale">
          {argues ? (
            <DisclosureRow
              open={argument}
              onToggle={onArgue}
              controls={argumentPanel}
              label={`Rationale for entry ${rank}`}
            >
              <span className="block text-[14.5px] font-medium text-ink-label">
                Rationale
              </span>
            </DisclosureRow>
          ) : (
            // Moved in by the disclosure's gutter, so it starts where a rationale's line does.
            <span className={`block pl-[22px] text-[14.5px] ${STATEMENT}`}>
              No rationale stated
            </span>
          )}
        </div>
        {scope.offered ? (
          <>
            <VerdictControl guard={verdict} rank={rank} />
            <NoteControl guard={note} label={`entry ${rank}`} compact />
          </>
        ) : (
          <>
            <VerdictShown guard={verdict} />
            {noteText !== "" && (
              <div className="order-last w-full basis-full rounded-[9px] border border-user-bubble-border bg-user-bubble-bg px-[10px] py-[7px]">
                <div className="mb-[2px] text-[13.5px] text-ink-muted">
                  A curator's note
                </div>
                <p className="m-0 whitespace-pre-wrap text-[15.5px] leading-[1.5] text-ink-body">
                  {noteText}
                </p>
              </div>
            )}
          </>
        )}
        {argues && argument && (
          <DisclosurePanel id={argumentPanel} className="w-full basis-full">
            <Argument entry={entry} scope={scope} />
          </DisclosurePanel>
        )}
      </div>
      <JudgementFailure failure={verdict.failure} />
      <JudgementFailure failure={note.failure} />
    </div>
  );
}

/** Why the entry ranks where it does, what speaks against it, and what it cites. */
function Argument({
  entry,
  scope,
}: {
  entry: Entry;
  scope: Scope;
}): React.ReactElement {
  return (
    <div
      data-section="argument"
      className={`py-[3px] text-[15.5px] leading-[1.55] ${PROSE}`}
    >
      {entry.rationale.trim() === "" ? (
        <p className={`m-0 ${STATEMENT}`}>The entry states no rationale.</p>
      ) : (
        <p className="m-0 whitespace-pre-wrap wrap-anywhere">
          {unbroken(entry.rationale)}
        </p>
      )}
      {entry.against.trim() !== "" && (
        <div className="mt-[8px]">
          <PartHeading>What speaks against it</PartHeading>
          <p className="m-0 whitespace-pre-wrap wrap-anywhere">
            {unbroken(entry.against)}
          </p>
        </div>
      )}
      {entry.citations.length > 0 && (
        <div data-section="cited" className="mt-[8px]">
          <PartHeading>Cited</PartHeading>
          <Cited citations={entry.citations} onCitation={scope.onCitation} />
        </div>
      )}
    </div>
  );
}

/** The tag that names a citation's source, as the SVCv4 classification draws a paper's. */
const PAPER_TAG =
  "shrink-0 rounded-tag border border-agent-border bg-agent-tint px-[5px] py-[1px] font-mono text-[12.5px] leading-[1.4] whitespace-nowrap text-agent-fg";

/** What an entry cites, one line for each citation: the paper it is of, and the passage, which
 *  opens the paper at it. The record names a paper by its id alone, so the papers of an entry that
 *  cites several are numbered in the order it first cites them, and two passages of one paper
 *  carry one number. */
function Cited({
  citations,
  onCitation,
}: {
  citations: readonly Citation[];
  onCitation: Scope["onCitation"];
}): React.ReactElement {
  const papers = [...new Set(citations.map((citation) => citation.docId))];
  return (
    <ul className="m-0 list-none p-0">
      {citations.map((citation, index) => (
        <li
          // biome-ignore lint/suspicious/noArrayIndexKey: citations carry no id, and are drawn as written
          key={index}
          className="flex items-baseline gap-[8px] py-[1px] text-[15px]"
        >
          <span className={PAPER_TAG}>
            paper
            {papers.length > 1 && ` ${papers.indexOf(citation.docId) + 1}`}
          </span>
          {/* A box of its own lines, whose first the tag stands beside: a mark in a line of text
              would set the tag beside its last. */}
          <span className="flex min-w-0">
            <CitationMark
              citation={
                citation.quote === ""
                  ? { kind: "paper", docId: citation.docId }
                  : {
                      kind: "quote",
                      docId: citation.docId,
                      quote: citation.quote,
                    }
              }
              onCitation={onCitation}
            >
              {citation.quote === "" ? (
                "cited as a whole"
              ) : (
                <>“{unbroken(citation.quote)}”</>
              )}
            </CitationMark>
          </span>
        </li>
      ))}
    </ul>
  );
}

/** The candidates that were considered and left off the list, behind one row that counts them and
 *  names the list's leading ones, in its order, for as long as each is short and its line holds
 *  it: a candidate is free text, and the row draws one whole or stops before it. */
function SetAsideRow({
  items,
}: {
  items: readonly SetAside[];
}): React.ReactElement {
  const [open, setOpen] = useState(false);
  const panel = useId();
  return (
    <div
      data-section="set-aside"
      className="border-t border-line-primary px-[14px] py-[8px]"
    >
      <DisclosureRow
        open={open}
        onToggle={() => setOpen(!open)}
        controls={panel}
        label="Candidates set aside"
      >
        {/* One line of a box that wraps: a name that does not fit beside those before it goes to a
            second line, which is out of the box, and so do all after it. */}
        <span className="flex h-[21.5px] min-w-0 flex-wrap items-baseline gap-x-[14px] overflow-hidden text-[14.5px] leading-[21.5px] text-ink-muted">
          <span className="font-medium whitespace-nowrap text-ink-label">
            {items.length} set aside
          </span>
          {!open &&
            setAsideNames(items).map((candidate, index) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: two candidates may read the same
              <span key={index} className="whitespace-nowrap">
                {candidate}
              </span>
            ))}
        </span>
      </DisclosureRow>
      {open && (
        <DisclosurePanel id={panel}>
          <ul className={`m-0 mt-[3px] list-none p-0 ${PROSE}`}>
            {items.map((item, index) => (
              <li
                // biome-ignore lint/suspicious/noArrayIndexKey: two candidates may read the same
                key={index}
                className="grid grid-cols-1 gap-x-[14px] border-t border-line-row py-[4px] text-[14.5px] leading-[1.55] first:border-t-0 @[560px]:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]"
              >
                <span className="font-medium text-ink-primary wrap-anywhere">
                  {unbroken(item.candidate)}
                </span>
                <span className="text-pretty wrap-anywhere">
                  {unbroken(item.reason)}
                </span>
              </li>
            ))}
          </ul>
        </DisclosurePanel>
      )}
    </div>
  );
}
