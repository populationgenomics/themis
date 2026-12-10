"use client";

import { Star } from "lucide-react";
import type {
  CandidateDiagnoses_ClinVar as ClinVar,
  CandidateDiagnoses_Variant as Variant,
} from "@/models/widgets";
import { ScrollBox, unbroken } from "../case-analysis-layout";
import { SourceEntries } from "../source-entries";
import { MANE_SELECT_HELP } from "./help-text";
import {
  constraintLines,
  hasGnomadEntry,
  initialPointsWords,
  NO_GNOMAD_ENTRY,
  plural,
  scoreText,
} from "./model";
import {
  CallFileRow,
  Consequences,
  GAP,
  HEAD,
  Help,
  type HelpOf,
  NamedTranscript,
  NUMBER,
  PartHeading,
  ROWS,
  SEQUENCE,
  SourceLine,
  STATEMENT,
  TABLE,
  TAG,
  TERM,
  Unstated,
  VALUE,
} from "./parts";
import { PopulationTable } from "./population";
import { blockWords, predictorWord } from "./words";

// Everything the record holds of one variant, two clicks down from its diagnosis: the row of the
// call file, the annotation on its transcript, every predictor score, gnomAD's constraint values,
// the population counts with each callset's ancestry groups, what the source holds of ClinVar's
// record, each block under the source it came from, and each line saying what a block lacks or why
// it is absent.

const STARS = [1, 2, 3, 4];

/** The value of the transcript's row, which the help on a named transcript's tag opens under. */
const TRANSCRIPT_VALUE: HelpOf = (tag) => tag.closest("dd");

/** ClinVar's review status as its stars, of four. */
function ReviewStars({ stars }: { stars: number }): React.ReactElement {
  return (
    <span
      role="img"
      aria-label={`${plural(stars, "review star", "review stars")} of 4`}
      className="inline-flex gap-[1px] align-[-1.5px]"
    >
      {STARS.map((star) => (
        <Star
          key={star}
          aria-hidden
          className={`size-[11px] ${star <= stars ? "fill-ink-label text-ink-label" : "text-ink-ghost"}`}
          strokeWidth={1.6}
        />
      ))}
    </span>
  );
}

/** A ClinVar record's aggregate classification, in ClinVar's words as the record states them, and
 *  its review status. `lead` draws the classification as the value its line leads with; without
 *  it the classification is drawn as the values beside it are. */
export function ClinVarRecord({
  clinvar,
  lead = false,
}: {
  clinvar: ClinVar;
  lead?: boolean;
}): React.ReactElement {
  return (
    <>
      {clinvar.classification === "" ? (
        <span className={STATEMENT}>no classification stated</span>
      ) : (
        <span className={lead ? "text-ink-primary" : ""}>
          {clinvar.classification}
        </span>
      )}
      <ReviewStars stars={clinvar.reviewStars} />
    </>
  );
}

export function AllEvidence({
  variant,
}: {
  variant: Variant;
}): React.ReactElement {
  const evidence = variant.facts;
  const annotation = evidence?.annotation;
  const population = evidence?.population;
  const constraint = evidence?.constraint;
  const clinvar = evidence?.clinvar;
  const named = variant.transcript?.accession;
  return (
    <div data-section="all-evidence" className="pt-[5px] pb-[2px]">
      <dl className={ROWS}>
        <dt className={TERM}>Call file row</dt>
        <dd className={VALUE}>
          <CallFileRow variant={variant} whole />{" "}
          <span className="text-ink-muted">on GRCh38</span>
        </dd>
        {(annotation !== undefined || named !== undefined) && (
          <>
            <dt className={TERM}>Transcript</dt>
            <dd className={VALUE}>
              {/* The facts of a named transcript are on that one or state none, so the run's
                  choice names the transcript where the annotation does not. */}
              {named !== undefined ? (
                <NamedTranscript accession={named} of={TRANSCRIPT_VALUE} />
              ) : annotation === undefined || annotation.transcript === "" ? (
                <Unstated />
              ) : (
                <span className={SEQUENCE}>{annotation.transcript}</span>
              )}
              {/* An unset flag says nothing of the transcript, so no word stands for one, and
                  the tag's help says what a transcript without the tag can be. */}
              {annotation?.maneSelect === true && (
                <>
                  {" "}
                  <Help plain of={TRANSCRIPT_VALUE} help={MANE_SELECT_HELP}>
                    <span className={TAG}>MANE Select</span>
                  </Help>
                </>
              )}
            </dd>
          </>
        )}
        {annotation !== undefined && (
          <>
            <Expression term="HGVS c." value={annotation.hgvsC} />
            <Expression term="HGVS p." value={annotation.hgvsP} />
            <Expression term="HGVS g." value={annotation.hgvsG} />
            <dt className={TERM}>Consequences</dt>
            <dd className={`${VALUE} wrap-anywhere`}>
              {annotation.consequences.length === 0 ? (
                <Unstated />
              ) : (
                <Consequences terms={annotation.consequences} />
              )}
            </dd>
            <dt className={TERM}>Gene</dt>
            <dd className={VALUE}>
              {annotation.geneSymbol === "" ? (
                <Unstated />
              ) : (
                <span className="italic">{annotation.geneSymbol}</span>
              )}
            </dd>
          </>
        )}
      </dl>
      <SourceLine source={annotation?.source} />
      {evidence !== undefined && evidence.scores.length > 0 && (
        <Part title="Predictor scores">
          <ScrollBox label="Predictor scores">
            <table className={`${TABLE} w-full`}>
              <thead>
                <tr>
                  <th scope="col" className={HEAD}>
                    Predictor, and the score's source
                  </th>
                  <th scope="col" className={`${HEAD} text-right`}>
                    Score
                  </th>
                  <th scope="col" className={HEAD}>
                    SVCv4 predictor policy
                  </th>
                </tr>
              </thead>
              <tbody>
                {evidence.scores.map((score, index) => (
                  // biome-ignore lint/suspicious/noArrayIndexKey: two scores may be of one predictor, and are drawn as written
                  <tr key={index} className="border-b border-line-row">
                    <th
                      scope="row"
                      className={`py-[2px] ${GAP} text-left align-top font-normal text-ink-primary`}
                    >
                      {predictorWord(score.predictor)}
                      {score.source !== undefined && (
                        <span className="block text-[13.5px] text-ink-faint wrap-anywhere">
                          <SourceEntries
                            name={unbroken(score.source.name)}
                            joint=", "
                            versions={score.source.versions}
                          />
                        </span>
                      )}
                    </th>
                    <td className={NUMBER}>{scoreText(score.score)}</td>
                    <td className="py-[2px] align-top">
                      {score.policyPick ? (
                        <>
                          selected
                          {score.points !== "" &&
                            `, ${initialPointsWords(score.points)}`}
                        </>
                      ) : (
                        <span className="text-ink-muted">not selected</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </ScrollBox>
        </Part>
      )}
      {constraint !== undefined && (
        <Part title="Constraint in gnomAD">
          <dl className="m-0 text-[14.5px] leading-[1.55]">
            {constraintLines(constraint).map((line) => (
              <div key={line.key} className="flex flex-wrap gap-x-[9px]">
                <dt className={TERM}>{line.label}</dt>
                <dd className={`${VALUE} tabular-nums`}>{line.value}</dd>
                {line.note !== undefined && (
                  <dd className={`${VALUE} ${STATEMENT}`}>{line.note}</dd>
                )}
              </div>
            ))}
          </dl>
          <SourceLine source={constraint.source} />
        </Part>
      )}
      {population !== undefined && (
        <Part title="Population counts in gnomAD">
          {hasGnomadEntry(population) ? (
            <PopulationTable population={population} groups />
          ) : (
            <p className="m-0 text-[14.5px]">{NO_GNOMAD_ENTRY}</p>
          )}
          <SourceLine source={population.source} />
        </Part>
      )}
      {clinvar !== undefined && (
        <Part title="ClinVar">
          {clinvar.noRecord ? (
            <p className="m-0 text-[14.5px]">
              No ClinVar record in the family's tables
            </p>
          ) : (
            <dl className={ROWS}>
              <Named name="Accession">
                {clinvar.variationId === "" ? (
                  <Unstated />
                ) : (
                  <span className={SEQUENCE}>{clinvar.variationId}</span>
                )}
              </Named>
              <Named name="Classification">
                <span className="inline-flex flex-wrap items-baseline gap-x-[9px]">
                  <ClinVarRecord clinvar={clinvar} />
                </span>
              </Named>
              <Conditions clinvar={clinvar} />
            </dl>
          )}
          <SourceLine source={clinvar.source} />
        </Part>
      )}
      {evidence?.callsSource !== undefined && (
        <Part title="Calls">
          <p className="m-0 text-[14.5px]">
            {plural(evidence.calls.length, "sample", "samples")}, in the table
            above.
          </p>
          <SourceLine source={evidence.callsSource} />
        </Part>
      )}
      {evidence !== undefined && evidence.gaps.length > 0 && (
        <Part title="Gaps">
          <dl className={ROWS}>
            {evidence.gaps.map((gap, index) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: two lines may be about one block, and are drawn as written
              <Named key={index} name={blockWords(gap.block).name}>
                <span className="wrap-anywhere">{unbroken(gap.reason)}</span>
              </Named>
            ))}
          </dl>
        </Part>
      )}
    </div>
  );
}

/** The conditions a ClinVar record is about, each as the record states it, which includes
 *  ClinVar's own words for a submission that names none. */
function Conditions({ clinvar }: { clinvar: ClinVar }): React.ReactElement {
  const named = clinvar.conditions;
  return (
    <Named name={named.length === 1 ? "Condition" : "Conditions"}>
      {named.length === 0 ? (
        <Unstated />
      ) : (
        <ConditionList conditions={named} className="max-h-[227px]" />
      )}
    </Named>
  );
}

/** The conditions of a ClinVar record as a list, one to a line and every one of them. A record
 *  can hold fifty: a list taller than `className` allows scrolls inside itself. */
export function ConditionList({
  conditions,
  className,
}: {
  conditions: readonly string[];
  /** The list's greatest height. */
  className: string;
}): React.ReactElement {
  return (
    <ScrollBox label="ClinVar conditions" className={className}>
      <ul data-clinvar-conditions className="m-0 list-none p-0">
        {conditions.map((condition, index) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: two conditions may read the same
          <li key={index} className="wrap-anywhere">
            {unbroken(condition)}
          </li>
        ))}
      </ul>
    </ScrollBox>
  );
}

function Part({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}): React.ReactElement {
  return (
    <div className="mt-[9px]">
      <PartHeading>{title}</PartHeading>
      {children}
    </div>
  );
}

function Named({
  name,
  children,
}: {
  name: string;
  children: React.ReactNode;
}): React.ReactElement {
  return (
    <>
      <dt className={TERM}>{name}</dt>
      <dd className={`${VALUE} tabular-nums`}>{children}</dd>
    </>
  );
}

/** A sequence-like expression in full, as the source states it. An expression that writes out a
 *  long run of bases takes many lines, and scrolls inside its box beyond about seven. */
function Expression({
  term,
  value,
}: {
  term: string;
  value: string;
}): React.ReactElement {
  return (
    <Named name={term}>
      {value === "" ? (
        <Unstated />
      ) : (
        <ScrollBox label={term} className="max-h-[157px]">
          <span className={`${SEQUENCE} block break-all`}>{value}</span>
        </ScrollBox>
      )}
    </Named>
  );
}
