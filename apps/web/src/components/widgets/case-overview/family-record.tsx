"use client";

import {
  affectedLabel,
  type ShownTerm,
  sexLabel,
  shownTerms,
} from "@/lib/families";
import type {
  DescribeProjectFamilyResponse,
  Member,
} from "@/models/sample-metadata";
import { PROSE, ScrollBox, unbroken } from "../case-analysis-layout";
import { memberDescription } from "../family/family";
import {
  kindWords,
  memberKinds,
  membersWithRecord,
  sequencingTypeLabel,
  sequencingTypes,
} from "./model";

// The family's record as the sample registry holds it, one click below the Case widget's band: the
// registry's description of the family, every member with what was sequenced of them and what was
// made from it, and the clinical record of each member who has one. Every string of the registry
// is drawn as text.

const ID = "font-mono text-[11.5px] whitespace-nowrap";

export function FamilyRecord({
  family,
  pedigreeDrawn,
}: {
  family: DescribeProjectFamilyResponse;
  /** Whether the band draws the pedigree. Without one, the table is where the registry's
   *  `father_participant_id` and `mother_participant_id` of a member are read. */
  pedigreeDrawn: boolean;
}): React.ReactElement {
  const recorded = membersWithRecord(family);
  return (
    <div data-section="family-record" className="pt-[6px] pb-[4px] text-[13px]">
      {family.description !== "" && (
        <div data-section="description" className="mb-[12px]">
          <div className="mb-[2px] text-[12px] text-ink-faint">
            The registry&apos;s description of the family
          </div>
          <p
            className={`m-0 whitespace-pre-wrap leading-[1.55] text-ink-body [overflow-wrap:anywhere] ${PROSE}`}
          >
            {unbroken(family.description)}
          </p>
        </div>
      )}
      <MemberTable family={family} withParentIds={!pedigreeDrawn} />
      {recorded.map((member) => (
        <ClinicalRecord key={member.participantId} member={member} />
      ))}
      <p className="m-0 mt-[12px] text-[11.5px] leading-[1.5] text-ink-faint">
        Phenotype terms are from the{" "}
        <a
          href="https://human-phenotype-ontology.org"
          target="_blank"
          rel="noreferrer"
          className="underline hover:text-ink-primary"
        >
          Human Phenotype Ontology
        </a>
        , release {unbroken(family.phenotypeOntologyRelease)}. The
        registry&apos;s id of the family is{" "}
        <span className={ID}>{family.familyId}</span>.
      </p>
    </div>
  );
}

function MemberTable({
  family,
  withParentIds,
}: {
  family: DescribeProjectFamilyResponse;
  withParentIds: boolean;
}): React.ReactElement {
  const types = sequencingTypes(family);
  const externalId = new Map(
    family.members.map((member) => [member.participantId, member.externalId]),
  );
  // The registry's two fields of a member that name another member, each under the field's own
  // name and in the registry's order.
  const parentIds = withParentIds
    ? ([
        ["Father", (member: Member) => member.fatherParticipantId],
        ["Mother", (member: Member) => member.motherParticipantId],
      ] as const)
    : [];
  // The columns stand closer in a narrow widget, where they would otherwise not all fit.
  const gap = "pr-[8px] @[520px]:pr-[14px]";
  const head = `py-[4px] ${gap} text-left font-medium whitespace-nowrap`;
  const cell = `py-[5px] ${gap} align-top`;
  return (
    <ScrollBox label={`Members of ${family.externalId}`}>
      <table
        data-section="members"
        className="w-full border-collapse text-[12.5px]"
      >
        <caption className="sr-only">Members of {family.externalId}</caption>
        <thead>
          <tr className="text-ink-label">
            <th scope="col" className={head}>
              Member
            </th>
            <th scope="col" className={head}>
              Sex
            </th>
            <th scope="col" className={head}>
              Status
            </th>
            {parentIds.map(([field]) => (
              <th key={field} scope="col" className={head}>
                {field}
              </th>
            ))}
            {types.map((type) => (
              <th key={type} scope="col" className={head}>
                {sequencingTypeLabel(type)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {family.members.map((member) => (
            <tr key={member.participantId} className="border-t border-line-row">
              <th scope="row" className={`${cell} text-left font-normal`}>
                <span className={`${ID} text-ink-primary`}>
                  {member.externalId}
                </span>
              </th>
              <td className={`${cell} whitespace-nowrap`}>
                {sexLabel(member.sex)}
              </td>
              <td className={`${cell} whitespace-nowrap`}>
                {affectedLabel(member.affected)}
              </td>
              {parentIds.map(([field, idOf]) => (
                <td key={field} className={`${cell} whitespace-nowrap`}>
                  <NamedMember
                    participantId={idOf(member)}
                    externalId={externalId}
                  />
                </td>
              ))}
              {member.samples.length === 0 && types.length > 0 ? (
                <td colSpan={types.length} className={`${cell} text-ink-faint`}>
                  not sequenced
                </td>
              ) : (
                types.map((type) => (
                  <td key={type} className={`${cell} text-ink-muted`}>
                    <Kinds family={family} member={member} type={type} />
                  </td>
                ))
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </ScrollBox>
  );
}

/** The member that one of the registry's two parent fields names, by their external id, or that
 *  the field is unset. The registry sets the field only to the id of a member of the family. */
function NamedMember({
  participantId,
  externalId,
}: {
  participantId: string | undefined;
  externalId: ReadonlyMap<string, string>;
}): React.ReactElement {
  if (participantId === undefined) {
    return (
      <span className="text-ink-faintest">
        <span aria-hidden>–</span>
        <span className="sr-only">none recorded</span>
      </span>
    );
  }
  const name = externalId.get(participantId);
  if (name === undefined) {
    throw new Error(
      `the family's record names ${participantId} as a member's father or mother, and has no such member`,
    );
  }
  return <span className={ID}>{name}</span>;
}

/** What was made from a member's samples of one sequencing type. */
function Kinds({
  family,
  member,
  type,
}: {
  family: DescribeProjectFamilyResponse;
  member: Member;
  type: string;
}): React.ReactElement {
  const kinds = memberKinds(family, member, type);
  if (kinds === null) {
    return (
      <span className="text-ink-faintest">
        <span aria-hidden>–</span>
        <span className="sr-only">no {type}</span>
      </span>
    );
  }
  if (kinds.length === 0) {
    return <span className="text-ink-faint">no file set registered</span>;
  }
  return (
    <ul
      aria-label={`${sequencingTypeLabel(type)} data of ${member.externalId}`}
      className="m-0 flex min-w-[92px] list-none flex-wrap gap-[4px] p-0 @[520px]:min-w-[150px]"
    >
      {kinds.map((kind) => (
        <li
          key={kind}
          className="rounded-tag bg-surface-inset px-[6px] py-[0.5px] text-[11.5px] whitespace-nowrap text-ink-body"
        >
          {kindWords(kind).short}
        </li>
      ))}
    </ul>
  );
}

/** What the registry records about one member's phenotype: the terms present and absent, the age
 *  of onset, and the notes. */
function ClinicalRecord({ member }: { member: Member }): React.ReactElement {
  return (
    <section
      data-section="clinical-record"
      aria-label={`Clinical record of ${member.externalId}`}
      className="mt-[14px] border-t border-line-row pt-[9px]"
    >
      <h4 className="m-0 mb-[5px] text-[12.5px] font-normal">
        <span className={`${ID} text-ink-primary`}>{member.externalId}</span>
        <span className="pl-[8px] text-ink-muted">
          {memberDescription(member)}
        </span>
      </h4>
      <dl className="m-0 grid grid-cols-[58px_minmax(0,1fr)] gap-x-[8px] gap-y-[5px] text-[12.5px]">
        {member.ageOfOnset !== "" && (
          <>
            <dt className="text-ink-label">Onset</dt>
            <dd className="m-0 [overflow-wrap:anywhere]">
              {member.ageOfOnset}
            </dd>
          </>
        )}
        <TermList
          name="Present"
          found="present"
          terms={shownTerms(
            member.phenotypeTermsPresent,
            member.phenotypeTermLabels,
          )}
        />
        <TermList
          name="Absent"
          found="absent"
          terms={shownTerms(
            member.phenotypeTermsAbsent,
            member.phenotypeTermLabels,
          )}
        />
        {member.notes !== "" && (
          <>
            <dt className="text-ink-label">Notes</dt>
            <dd
              className={`m-0 whitespace-pre-wrap leading-[1.5] [overflow-wrap:anywhere] ${PROSE}`}
            >
              {unbroken(member.notes)}
            </dd>
          </>
        )}
      </dl>
    </section>
  );
}

function TermList({
  name,
  found,
  terms,
}: {
  name: string;
  found: "present" | "absent";
  terms: readonly ShownTerm[];
}): React.ReactElement | null {
  if (terms.length === 0) return null;
  return (
    <>
      <dt className="pt-[1px] text-ink-label">{name}</dt>
      <dd className="m-0">
        <ul
          aria-label={`Terms ${found}`}
          className="m-0 flex list-none flex-wrap gap-[4px] p-0"
        >
          {terms.map((term) => (
            <li
              key={term.termId}
              className={`inline-flex max-w-full flex-wrap items-baseline gap-x-[5px] rounded-chip border px-[6px] py-[0.5px] text-[12px] leading-[18px] ${
                found === "present"
                  ? "border-line-soft bg-surface-cream text-ink-body"
                  : "border-dashed border-line-input bg-white text-ink-muted"
              }`}
            >
              {term.label !== null && (
                <span className="[overflow-wrap:anywhere]">
                  {unbroken(term.label)}
                </span>
              )}
              <span className="font-mono text-[10.5px] whitespace-nowrap text-ink-faint">
                {term.termId}
              </span>
              {term.obsolete && (
                <span className="text-[11px] text-amber-uncertainty-heading">
                  obsolete
                  {term.replacedBy !== null && (
                    <>
                      , now {term.replacedBy.label}{" "}
                      <span className="font-mono text-[10.5px] whitespace-nowrap">
                        {term.replacedBy.termId}
                      </span>
                    </>
                  )}
                </span>
              )}
            </li>
          ))}
        </ul>
      </dd>
    </>
  );
}
