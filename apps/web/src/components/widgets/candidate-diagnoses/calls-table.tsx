"use client";

import { AffectedStatus, type Member, Sex } from "@/models/sample-metadata";
import {
  CandidateDiagnoses_Gap_Block as Block,
  type CandidateDiagnoses_MemberCall as MemberCall,
  type CandidateDiagnoses_VariantFacts as VariantFacts,
} from "@/models/widgets";
import { ScrollBox, unbroken } from "../case-analysis-layout";
import {
  type FamilyState,
  memberLabel,
  memberOfSample,
} from "../family/family";
import { CALL_HELP, GENOTYPE_HELP } from "./help-text";
import { alleleBalance, gapReason, grouped } from "./model";
import {
  Blank,
  GAP,
  GapLine,
  HEAD,
  Help,
  NUMBER,
  STATEMENT,
  TABLE,
  TABLE_IN_VIEW,
} from "./parts";
import { callWord } from "./words";

// The calls of a variant in the family's samples, each named by the member the registry gives the
// sample to: the genotype as the tables write it, what the tables state of the call in words, the
// depth, the reads that carry the alternate allele, the allele balance worked out from the two,
// and the genotype quality. No word is read off the genotype's text, the chromosome or a member's
// sex: the tables have none for a hemizygous call, and the record states none.

/** Why the calls are drawn by their samples' ids alone while the family's record is not at
 *  hand. */
function familyUnread(
  family: Exclude<FamilyState, { status: "ready" }>,
): string {
  switch (family.status) {
    case "none":
      return "This Analysis names no family, so the calls cannot be matched to its members.";
    case "loading":
      return "The family's record is being read from the registry.";
    case "error":
      return `The family's record could not be read, so the calls cannot be matched to its members. ${family.message}`;
  }
}

/** A member's pedigree symbol: a square for a male, a circle for a female, a diamond where the
 *  registry records neither; filled for an affected member, open for an unaffected one, and
 *  dashed where the registry records no status. Drawn for the eye: the member's label or the
 *  words beside it say the same. */
function MemberSymbol({ member }: { member: Member }): React.ReactElement {
  const paint = {
    fill: member.affected === AffectedStatus.AFFECTED ? "currentColor" : "none",
    stroke: "currentColor",
    strokeWidth: 1.3,
    strokeDasharray:
      member.affected === AffectedStatus.AFFECTED ||
      member.affected === AffectedStatus.UNAFFECTED
        ? undefined
        : "2 1.4",
  };
  return (
    <svg
      aria-hidden
      viewBox="0 0 12 12"
      className="mr-[6px] inline-block size-[10px] shrink-0 align-[-1px] text-ink-label"
    >
      {member.sex === Sex.MALE ? (
        <rect x="1.2" y="1.2" width="9.6" height="9.6" {...paint} />
      ) : member.sex === Sex.FEMALE ? (
        <circle cx="6" cy="6" r="4.9" {...paint} />
      ) : (
        <path d="M6 0.9 11.1 6 6 11.1 0.9 6Z" {...paint} />
      )}
    </svg>
  );
}

function MemberCell({
  call,
  family,
}: {
  call: MemberCall;
  family: FamilyState;
}): React.ReactElement {
  const sample = (
    <span className="font-mono text-[11.5px] text-ink-muted">
      {call.sampleId}
    </span>
  );
  if (family.status !== "ready") return sample;
  const member = memberOfSample(family.family, call.sampleId);
  if (member === undefined) {
    return (
      <>
        {sample}{" "}
        <span className={STATEMENT}>no sample of the family's record</span>
      </>
    );
  }
  const label = memberLabel(member);
  const first = label.split(/\s/, 1)[0];
  return (
    <>
      {/* The symbol stays with the label's first word where a narrow widget breaks the label. */}
      <span className="whitespace-nowrap">
        <MemberSymbol member={member} />
        {first}
      </span>
      {unbroken(label.slice(first.length))}
      {member.samples.length > 1 && <> {sample}</>}
    </>
  );
}

// The calls of a large family scroll inside the table's box, under its headings. The box holds
// about twelve rows, so that the calls of a family of usual size are all in view.
const SCROLLS = "max-h-[316px]";
const STAYS = `${HEAD} sticky top-0 bg-white`;

/** Whether the tables state that the member carries the allele, as the call's words are drawn: a
 *  call that carries it strongly, one that does not quietly, and a call that states neither in
 *  the tone of what is not known, because it shows nothing about the member. */
function carried(call: MemberCall): { state: string; tone: string } {
  if (call.carries === undefined) {
    return { state: "unstated", tone: "text-amber-uncertainty-heading" };
  }
  return call.carries
    ? { state: "yes", tone: "font-medium text-ink-primary" }
    : { state: "no", tone: "text-ink-muted" };
}

/** The calls of `evidence`, which holds at least one. */
export function CallsTable({
  evidence,
  family,
}: {
  evidence: VariantFacts;
  family: FamilyState;
}): React.ReactElement {
  return (
    <div className="mt-[6px]">
      <ScrollBox label="Calls in the family's members" className={SCROLLS}>
        <table className={TABLE}>
          <thead>
            <tr>
              <th scope="col" className={STAYS}>
                Member
              </th>
              <th scope="col" className={STAYS}>
                <Help help={GENOTYPE_HELP} of={TABLE_IN_VIEW}>
                  Genotype
                </Help>
              </th>
              <th scope="col" className={STAYS}>
                <Help help={CALL_HELP} of={TABLE_IN_VIEW}>
                  Call
                </Help>
              </th>
              <th scope="col" className={`${STAYS} text-right`}>
                Depth
              </th>
              <th scope="col" className={`${STAYS} text-right`}>
                Alt reads
              </th>
              <th scope="col" className={`${STAYS} text-right`}>
                Allele balance
              </th>
              <th scope="col" className={`${STAYS} text-right`}>
                <span aria-hidden>GQ</span>
                <span className="sr-only">Genotype quality</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {evidence.calls.map((call, index) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: two calls may carry one sample id, and are drawn as written
              <tr key={index} className="border-b border-line-row">
                {/* Held on one line where the widget has room for the row, and broken in a narrow one. */}
                <th
                  scope="row"
                  className={`py-[2px] ${GAP} text-left align-top font-normal @[560px]:whitespace-nowrap`}
                >
                  <MemberCell call={call} family={family} />
                </th>
                <td
                  className={`py-[2px] ${GAP} align-top font-mono text-[11.5px] whitespace-nowrap`}
                >
                  {call.genotype === "" ? <Blank /> : call.genotype}
                </td>
                <td
                  data-carries={carried(call).state}
                  className={`py-[2px] ${GAP} align-top whitespace-nowrap ${carried(call).tone}`}
                >
                  {callWord(call)}
                </td>
                <td className={NUMBER}>
                  {call.depth === undefined ? <Blank /> : grouped(call.depth)}
                </td>
                <td className={NUMBER}>
                  {call.altReads === undefined ? (
                    <Blank />
                  ) : (
                    grouped(call.altReads)
                  )}
                </td>
                <td className={NUMBER}>{alleleBalance(call) ?? <Blank />}</td>
                <td className={NUMBER}>
                  {call.genotypeQuality === undefined ? (
                    <Blank />
                  ) : (
                    call.genotypeQuality
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </ScrollBox>
      <GapLine reason={gapReason(evidence.gaps, Block.CALLS)} />
      {family.status !== "ready" && (
        <p className={`m-0 mt-[3px] text-[12px] ${STATEMENT}`}>
          {familyUnread(family)}
        </p>
      )}
    </div>
  );
}
