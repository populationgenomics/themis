"use client";

import { Check } from "lucide-react";
import { useId, useState } from "react";
import {
  CandidateDiagnoses_Gap_Block as Block,
  type CandidateDiagnoses_CandidateDiagnosis as CandidateDiagnosis,
  type CandidateDiagnoses_Constraint as Constraint,
  type CandidateDiagnoses_Entry as Entry,
  CandidateDiagnoses_PredictorScore_Predictor as Predictor,
  type CandidateDiagnoses_Variant as Variant,
  type CandidateDiagnoses_VariantFacts as VariantFacts,
} from "@/models/widgets";
import { PROSE, unbroken } from "../case-analysis-layout";
import { DisclosurePanel, DisclosureRow } from "../disclosure";
import { JudgementFailure, JudgementMarker } from "../judgement-controls";
import { VariantReads } from "../reads/variant-reads";
import type { GuardState } from "../use-judgements";
import { AllEvidence, ClinVarRecord, ConditionList } from "./all-evidence";
import { CallsTable } from "./calls-table";
import {
  CLINVAR_HELP,
  CONSTRAINT_HELP,
  GENOMIC_CONSTRAINT_HELP,
  MPC_HELP,
  PREDICTOR_HELP,
  REGIONAL_MISSENSE_HELP,
  SPLICE_LOOKUP_HELP,
} from "./help-text";
import {
  type ConstraintKey,
  clinvarUrl,
  constraintLines,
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
  spliceLookupUrl,
  variantName,
} from "./model";
import {
  GapLine,
  Help,
  type HelpOf,
  LINK_OUT,
  NamedTranscript,
  OriginWord,
  OutLink,
  ROWS,
  SourceWords,
  STATEMENT,
  scoreTone,
  TERM,
  VALUE,
  within,
} from "./parts";
import { PopulationTable } from "./population";
import { guardAt, readsAddress, type Scope } from "./scope";
import { blockWords, predictorWord } from "./words";

// One variant's evidence, opened from the chevron on its line: the origin as the run states it,
// the transcript the run named for the variant, with the run's reason, where it named one, the
// calls in the family's members, what ClinVar, every predictor score, gnomAD's constraint values
// and the population say, the reads, and a curator's tick that they looked at them. One more click down is every fact the
// record holds of the variant.

/** The value that a label of the variant's facts names, which the help on the label opens under:
 *  it stands beside the label, and under it in a narrow widget. */
const NAMED_VALUE: HelpOf = (label) => label.closest("dt")?.nextElementSibling;

/** The named transcript with the run's reason, which the help on its tag opens under. */
const NAMED_TRANSCRIPT = within('[data-section="named-transcript"]');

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

export function VariantDetails({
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
  const [open, setOpen] = useState(false);
  const panel = useId();
  const evidence = variant.facts;
  const name = variantName(variant);
  const reads = guardAt(scope, readsAddress(entry, diagnosis, variant));
  return (
    <section
      data-section="variant-evidence"
      aria-label={`Facts about ${name}`}
      className="pt-[3px] pb-[6px]"
    >
      {!isUniparentalDisomy(variant) && (
        <dl className={`mb-[12px] ${ROWS}`}>
          <dt className={TERM}>Origin</dt>
          <dd className={VALUE}>
            <OriginWord origin={variant.origin} of={NAMED_VALUE} headed />
          </dd>
        </dl>
      )}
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
        <p className={`m-0 mt-[5px] text-[14.5px] ${STATEMENT}`}>
          The record holds no facts about this variant from a source.
        </p>
      ) : (
        <>
          {evidence.calls.length > 0 && (
            <CallsTable evidence={evidence} family={scope.family} />
          )}
          <dl className={`mt-[14px] ${ROWS}`}>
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
              <PredictorLine variant={variant} evidence={evidence} />
            </dd>
            {evidence.constraint !== undefined && (
              <ConstraintRow constraint={evidence.constraint} />
            )}
            <dt className={TERM}>Population</dt>
            <dd className={VALUE}>
              <PopulationBlock variant={variant} evidence={evidence} />
            </dd>
          </dl>
        </>
      )}
      <div className="mt-[14px] flex flex-wrap items-start gap-x-[14px] gap-y-[6px]">
        <VariantReads variant={variant} />
        <ReadsChecked guard={reads} name={name} offered={scope.offered} />
      </div>
      <JudgementFailure failure={reads.failure} />
      <div className="mt-[14px] border-t border-line-row pt-[8px]">
        <DisclosureRow
          open={open}
          onToggle={() => setOpen(!open)}
          controls={panel}
          label={`All evidence for ${name}`}
        >
          <span className="flex flex-wrap items-baseline gap-x-[12px] text-[14px] text-ink-muted">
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
    </section>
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
      <ConditionList conditions={conditions} className="max-h-[112px]" />
    </>
  );
}

/** Every score the record holds of a variant, in the record's order, each with its predictor's
 *  name. The score that the record marks as the policy's says so, with its initial points, and takes
 *  their colour. The SpliceAI2 score has the link to the splice look-up page beside it. Where
 *  the record marks no score as the policy's, a sentence after the scores says that. */
function PredictorLine({
  variant,
  evidence,
}: {
  variant: Variant;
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
              <span className={`tabular-nums ${scoreTone(score)}`}>
                {scoreText(score.score)}
              </span>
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
            {score.predictor === Predictor.SPLICEAI_MAX && (
              <SpliceLookupLink variant={variant} />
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

/** The link to Themis's splice look-up page for a variant, with help that says what the page
 *  shows. It opens in a new tab, as a plain anchor: the page is served with a content security
 *  policy of its own, so it is reached by a document load and never through the app's router
 *  (docs/design/splice-lookup.md). Draws nothing for a variant that the page's predictors do not
 *  score. */
function SpliceLookupLink({
  variant,
}: {
  variant: Variant;
}): React.ReactElement | null {
  const url = spliceLookupUrl(variant);
  if (url === undefined) return null;
  return (
    <span className="whitespace-nowrap">
      <Help plain href={url} className={LINK_OUT} help={SPLICE_LOOKUP_HELP}>
        Splice look-up
      </Help>
    </span>
  );
}

/** What each of a variant's constraint values is, as the help on its label says it. */
const CONSTRAINT_VALUE_HELP: Record<ConstraintKey, string> = {
  regionalMissense: REGIONAL_MISSENSE_HELP,
  mpc: MPC_HELP,
  genomicZ: GENOMIC_CONSTRAINT_HELP,
};

/** The row of a variant's constraint values: under a label whose help says what the values are and
 *  where they came from, each value that the record states, with what it is in the help on its
 *  own label. */
function ConstraintRow({
  constraint,
}: {
  constraint: Constraint;
}): React.ReactElement {
  return (
    <>
      <dt className={TERM}>
        <Help
          of={NAMED_VALUE}
          help={
            <>
              <span className="mb-[4px] block">{CONSTRAINT_HELP}</span>
              <SourceWords
                sources={
                  constraint.source === undefined ? [] : [constraint.source]
                }
              />
            </>
          }
        >
          Constraint
        </Help>
      </dt>
      <dd className={VALUE}>
        <ul
          aria-label="Constraint values"
          className="m-0 flex list-none flex-col p-0"
        >
          {constraintLines(constraint).map((line) => (
            <li
              key={line.key}
              data-constraint={line.key}
              className="flex flex-wrap items-baseline gap-x-[9px]"
            >
              <span className="text-ink-primary">
                <Help help={CONSTRAINT_VALUE_HELP[line.key]}>{line.label}</Help>{" "}
                <span className="tabular-nums">{line.value}</span>
              </span>
              {line.note !== undefined && (
                <span className="text-ink-muted">{line.note}</span>
              )}
            </li>
          ))}
        </ul>
      </dd>
    </>
  );
}

/** The population block of a variant's evidence: the joint counts and each callset's under one row of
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
  const link = url !== undefined && (
    <OutLink href={url}>View in gnomAD v4</OutLink>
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
export function ReadsCheckedMark(): React.ReactElement {
  return (
    <span className="inline-flex items-center gap-[4px] text-[14px] text-ink-label">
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
      <span className={`py-[2px] text-[14px] ${STATEMENT}`}>
        Reads not checked
      </span>
    );
  }
  return (
    <label className="inline-flex shrink-0 cursor-pointer items-center gap-[6px] py-[2px] text-[14px] text-ink-label has-disabled:cursor-default">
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
