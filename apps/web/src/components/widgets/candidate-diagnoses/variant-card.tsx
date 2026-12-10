"use client";

import { Check } from "lucide-react";
import { useId, useState } from "react";
import {
  CandidateDiagnoses_Gap_Block as Block,
  type CandidateDiagnoses_CandidateDiagnosis as CandidateDiagnosis,
  type CandidateDiagnoses_Entry as Entry,
  type CandidateDiagnoses_Variant as Variant,
  type CandidateDiagnoses_VariantFacts as VariantFacts,
  CandidateDiagnoses_Variant_Zygosity as Zygosity,
} from "@/models/widgets";
import { PROSE, unbroken } from "../case-analysis-layout";
import { DisclosurePanel, DisclosureRow } from "../disclosure";
import { JudgementFailure, JudgementMarker } from "../judgement-controls";
import { VariantReads } from "../reads/variant-reads";
import type { GuardState } from "../use-judgements";
import { AllEvidence, ClinVarRecord, ConditionList } from "./all-evidence";
import { CallsTable } from "./calls-table";
import { CLINVAR_HELP, POPULATION_HELP, PREDICTOR_HELP } from "./help-text";
import {
  clinvarUrl,
  disomyWords,
  evidenceHoldings,
  gapReason,
  gnomadUrl,
  hasGnomadEntry,
  initialPointsWords,
  isUniparentalDisomy,
  NO_GNOMAD_ENTRY,
  NO_POLICY_SCORE,
  plural,
  scoreText,
  variantName,
} from "./model";
import {
  Consequences,
  GapLine,
  Help,
  type HelpOf,
  InFullFolds,
  NamedTranscript,
  OriginWord,
  OutLink,
  ROWS,
  STATEMENT,
  TERM,
  VALUE,
  VariantNameText,
  within,
} from "./parts";
import { PopulationTable } from "./population";
import { guardAt, readsAddress, type Scope } from "./scope";
import { blockWords, predictorWord, zygosityWord } from "./words";

// One variant's evidence, a click down from its diagnosis, as a card with a row at its head: the
// variant's name, its consequence, and its zygosity and origin as the run states them. The row
// folds the card. The cards of a diagnosis of one or two variants start open; those of a diagnosis
// of more start folded, so that many variants read as a list of rows of which a reader opens one.
// An open card holds the transcript the run named for the variant, with the run's reason, where
// it named one, the calls in the family's members, what ClinVar, every predictor score and the
// population say, the reads, and a curator's tick that they looked at them. One more click down
// is every fact the record holds of the variant.

/** The most variants a diagnosis has for its cards to start open. */
const OPEN_UP_TO = 2;

/** The value that a label of the variant's facts names, which the help on the label opens under:
 *  it stands beside the label, and under it in a narrow widget. */
const NAMED_VALUE: HelpOf = (label) => label.closest("dt")?.nextElementSibling;

/** The named transcript with the run's reason, which the help on its tag opens under. */
const NAMED_TRANSCRIPT = within('[data-section="named-transcript"]');

/** The row at a card's head, which the help on the variant's origin opens under. */
const HEAD_ROW = within("[data-disclosure-row]");

/** What stands in the place of a block the record does not hold: the line saying why it is
 *  absent, or that the record holds neither. */
function Missing({
  evidence,
  block,
}: {
  evidence: VariantFacts;
  block: Block;
}): React.ReactElement {
  return (
    <span className={STATEMENT}>
      {gapReason(evidence.gaps, block) ?? blockWords(block).absent}
    </span>
  );
}

export function VariantCard({
  entry,
  diagnosis,
  variant,
  scope,
}: {
  entry: Entry;
  diagnosis: CandidateDiagnosis;
  variant: Variant;
  scope: Scope;
}): React.ReactElement {
  const [shown, setShown] = useState(diagnosis.variants.length <= OPEN_UP_TO);
  const [open, setOpen] = useState(false);
  const body = useId();
  const panel = useId();
  const heading = useId();
  const evidence = variant.facts;
  const name = variantName(variant);
  const reads = guardAt(scope, readsAddress(entry, diagnosis, variant));
  const consequences = evidence?.annotation?.consequences ?? [];
  return (
    <section
      data-section="variant-evidence"
      aria-labelledby={heading}
      // Folded cards stand closer, so that many of them read as one list.
      className={`rounded-[8px] border border-line-soft bg-white px-[11px] ${shown ? "mt-[10px] py-[9px]" : "mt-[5px] py-[4px]"}`}
    >
      <DisclosureRow
        open={shown}
        onToggle={() => setShown(!shown)}
        controls={body}
        label={`Facts about ${name}`}
      >
        <div className="flex flex-wrap items-baseline gap-x-[8px] text-[12.5px]">
          <h5 id={heading} className="m-0 text-[12.5px] font-semibold">
            <VariantNameText variant={variant} />
          </h5>
          {consequences.length > 0 && (
            <span className="min-w-0 text-ink-muted wrap-anywhere">
              <Consequences terms={consequences} />
            </span>
          )}
          <Carried variant={variant} />
          {/* The tick is inside a folded card, so its row says where one stands. */}
          {!shown && reads.view.value === true && <ReadsCheckedMark />}
        </div>
      </DisclosureRow>
      {shown && (
        <div id={body}>
          <InFullFolds variant={variant} name={name} />
          {variant.transcript !== undefined && (
            <dl data-section="named-transcript" className={`mt-[5px] ${ROWS}`}>
              <dt className={TERM}>Transcript</dt>
              <dd className={VALUE}>
                <NamedTranscript
                  accession={variant.transcript.accession}
                  of={NAMED_TRANSCRIPT}
                />
                <span className={`block wrap-anywhere ${PROSE}`}>
                  <span className={STATEMENT}>Run's reason</span>{" "}
                  {unbroken(variant.transcript.reason)}
                </span>
              </dd>
            </dl>
          )}
          {evidence === undefined ? (
            <p className={`m-0 mt-[5px] text-[12.5px] ${STATEMENT}`}>
              The record holds no facts about this variant from a source.
            </p>
          ) : (
            <>
              {evidence.calls.length > 0 && (
                <CallsTable evidence={evidence} family={scope.family} />
              )}
              <dl className={`mt-[7px] ${ROWS}`}>
                {evidence.calls.length === 0 && (
                  <>
                    <dt className={TERM}>Calls</dt>
                    <dd className={VALUE}>
                      <Missing evidence={evidence} block={Block.CALLS} />
                    </dd>
                  </>
                )}
                <dt className={TERM}>
                  <Help help={CLINVAR_HELP} of={NAMED_VALUE}>
                    ClinVar
                  </Help>
                </dt>
                <dd className={VALUE}>
                  <ClinVarLine evidence={evidence} />
                </dd>
                <dt className={TERM}>
                  <Help help={PREDICTOR_HELP} of={NAMED_VALUE}>
                    Predictors
                  </Help>
                </dt>
                <dd className={VALUE}>
                  <PredictorLine evidence={evidence} />
                </dd>
                <dt className={TERM}>
                  <Help help={POPULATION_HELP} of={NAMED_VALUE}>
                    Population
                  </Help>
                </dt>
                <dd className={VALUE}>
                  <PopulationBlock variant={variant} evidence={evidence} />
                </dd>
              </dl>
            </>
          )}
          <div className="mt-[8px] flex flex-wrap items-start gap-x-[14px] gap-y-[6px]">
            <VariantReads variant={variant} />
            <ReadsChecked guard={reads} name={name} offered={scope.offered} />
          </div>
          <JudgementFailure failure={reads.failure} />
          <div className="mt-[7px] border-t border-line-row pt-[5px]">
            <DisclosureRow
              open={open}
              onToggle={() => setOpen(!open)}
              controls={panel}
              label={`All evidence for ${name}`}
            >
              <span className="flex flex-wrap items-baseline gap-x-[12px] text-[12px] text-ink-muted">
                <span className="text-ink-label">All evidence</span>
                {evidenceHoldings(evidence).map((holding) => (
                  <span key={holding}>{holding}</span>
                ))}
              </span>
            </DisclosureRow>
            {open && (
              <DisclosurePanel id={panel}>
                <AllEvidence variant={variant} />
              </DisclosurePanel>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

/** What the run states of how the member carries the variant, at the card's head: the zygosity
 *  and beside it the origin, each in the word of its value, or a uniparental disomy's parent of
 *  origin and kind. */
function Carried({ variant }: { variant: Variant }): React.ReactElement {
  if (isUniparentalDisomy(variant)) {
    return <span data-carried>{disomyWords(variant).join(", ")}</span>;
  }
  return (
    <span data-carried>
      <span
        className={
          variant.zygosity === Zygosity.UNKNOWN
            ? "text-amber-uncertainty-heading"
            : ""
        }
      >
        {zygosityWord(variant.zygosity)}
      </span>
      , <OriginWord origin={variant.origin} of={HEAD_ROW} />
    </span>
  );
}

function ClinVarLine({
  evidence,
}: {
  evidence: VariantFacts;
}): React.ReactElement {
  const clinvar = evidence.clinvar;
  if (clinvar === undefined) {
    return <Missing evidence={evidence} block={Block.CLINVAR} />;
  }
  const url = clinvarUrl(clinvar);
  return (
    <>
      {clinvar.noRecord ? (
        <span className={STATEMENT}>
          No ClinVar record in the family's tables
        </span>
      ) : (
        <>
          <span className="flex flex-wrap items-baseline gap-x-[9px]">
            <ClinVarRecord clinvar={clinvar} lead />
            {url !== undefined && <OutLink href={url}>View in ClinVar</OutLink>}
          </span>
          <ClinVarConditions conditions={clinvar.conditions} />
        </>
      )}
      <GapLine reason={gapReason(evidence.gaps, Block.CLINVAR)} />
    </>
  );
}

/** The conditions of a ClinVar record, under its classification: how many the record lists, and
 *  each in ClinVar's words, which include its words for a submission that names none. The
 *  classification is read against them, and the widget matches none of them with the diagnosis's
 *  disease. A list of more than five lines scrolls inside itself. */
function ClinVarConditions({
  conditions,
}: {
  conditions: readonly string[];
}): React.ReactElement {
  if (conditions.length === 0) {
    return <span className={`block ${STATEMENT}`}>no condition stated</span>;
  }
  return (
    <>
      <span className="block text-ink-label">
        {plural(conditions.length, "condition", "conditions")}, in ClinVar's
        words
      </span>
      <ConditionList conditions={conditions} className="max-h-[97px]" />
    </>
  );
}

/** Every score the record holds of a variant, in the record's order, each with its predictor's
 *  name. The score that the record marks as the policy's says so, with its initial points. Where the
 *  record marks none, a sentence after the scores says that. */
function PredictorLine({
  evidence,
}: {
  evidence: VariantFacts;
}): React.ReactElement {
  if (evidence.scores.length === 0) {
    return <Missing evidence={evidence} block={Block.SCORES} />;
  }
  return (
    <>
      <ul
        aria-label="Predictor scores"
        className="m-0 flex list-none flex-col p-0"
      >
        {evidence.scores.map((score, index) => (
          <li
            // biome-ignore lint/suspicious/noArrayIndexKey: two scores may be of one predictor, and are drawn as written
            key={index}
            {...(score.policyPick ? { "data-policy-pick": "" } : {})}
            className="flex flex-wrap items-baseline gap-x-[9px]"
          >
            <span className="text-ink-primary">
              {predictorWord(score.predictor)}{" "}
              <span className="tabular-nums">{scoreText(score.score)}</span>
            </span>
            {score.policyPick && (
              <>
                {score.points !== "" && (
                  <span className="tabular-nums">
                    {initialPointsWords(score.points)}
                  </span>
                )}
                <span className="text-ink-muted">
                  selected by the SVCv4 predictor policy
                </span>
              </>
            )}
          </li>
        ))}
      </ul>
      {!evidence.scores.some((score) => score.policyPick) && (
        <span className={`block ${STATEMENT}`}>{NO_POLICY_SCORE}</span>
      )}
      <GapLine reason={gapReason(evidence.gaps, Block.SCORES)} />
    </>
  );
}

/** The population block of a variant's card: the joint counts and each callset's under one row of
 *  headings, then the link to the variant's page in gnomAD on a line of its own, where no count
 *  moves it, and what the block lacks. A block whose source holds no entry says so on one line,
 *  with the link beside it. */
function PopulationBlock({
  variant,
  evidence,
}: {
  variant: Variant;
  evidence: VariantFacts;
}): React.ReactElement {
  const population = evidence.population;
  if (population === undefined) {
    return <Missing evidence={evidence} block={Block.POPULATION} />;
  }
  const url = gnomadUrl(variant);
  // The record names no dataset of gnomAD's browser, so the link says which one it opens.
  const link = url !== undefined && (
    <OutLink href={url}>View in gnomAD, current release</OutLink>
  );
  return (
    <>
      {hasGnomadEntry(population) ? (
        <>
          <PopulationTable population={population} />
          {link !== false && <span className="mt-[2px] block">{link}</span>}
        </>
      ) : (
        <span className="flex flex-wrap items-baseline gap-x-[12px]">
          <span className="text-ink-primary">{NO_GNOMAD_ENTRY}</span>
          {link}
        </span>
      )}
      <GapLine reason={gapReason(evidence.gaps, Block.POPULATION)} />
    </>
  );
}

/** That a curator ticked the reads at the variant, in words. */
function ReadsCheckedMark(): React.ReactElement {
  return (
    <span className="inline-flex items-center gap-[4px] text-[12px] text-ink-label">
      <Check aria-hidden className="size-[13px]" strokeWidth={2.2} />
      Reads checked
    </span>
  );
}

/** A curator's tick that they looked at the reads at the variant. A revision that is only read
 *  says whether the tick was made, and offers none. */
function ReadsChecked({
  guard,
  name,
  offered,
}: {
  guard: GuardState;
  name: string;
  offered: boolean;
}): React.ReactElement {
  const checked = guard.view.value === true;
  if (!offered) {
    return checked ? (
      <span className="inline-flex py-[2px]">
        <ReadsCheckedMark />
      </span>
    ) : (
      <span className={`py-[2px] text-[12px] ${STATEMENT}`}>
        Reads not checked
      </span>
    );
  }
  return (
    <label className="inline-flex shrink-0 cursor-pointer items-center gap-[6px] py-[2px] text-[12px] text-ink-label has-disabled:cursor-default">
      <input
        type="checkbox"
        checked={checked}
        disabled={!guard.editable}
        onChange={(event) => guard.set(event.target.checked)}
        aria-label={`Reads checked: ${name}`}
        className="size-[13px] accent-primary"
      />
      Reads checked
      {guard.view.marker !== undefined && (
        <JudgementMarker state={guard.view.marker} />
      )}
    </label>
  );
}
