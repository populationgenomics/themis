import { ChevronRight } from "lucide-react";
import { Fragment, type ReactNode, useId } from "react";
import {
  affectedLabel,
  hasPhenotype,
  relationLabel,
  type ShownTerm,
  sequencingLabel,
  sexLabel,
  shownTerms,
} from "@/lib/families";
import { cn } from "@/lib/utils";
import type {
  DescribeProjectFamilyResponse,
  ListedFamily,
  ListedMember,
  Member,
} from "@/models/sample-metadata";

// One family of the Project's family list (docs/design/project-families.md §"The page"): closed, what
// a curator needs to recognise it; open, its clinical record beneath. Every string of the registry
// is drawn as plain text. These components hold no state and fetch nothing: the list that places
// them does both.

const COLUMNS = "grid grid-cols-[minmax(0,240px)_minmax(0,1fr)] gap-x-[18px]";

// A member's line and the clinical record beneath share their first column, so a member's name in
// the record sits under the same name in the row.
const NAME_COLUMN = "minmax(0,240px)";
const NAME = "font-mono text-[12px] text-ink-primary [overflow-wrap:anywhere]";

/** A family's row. `children` is what the open row shows beneath its members: the clinical record,
 *  or where its read stands. */
export function FamilyRow({
  family,
  open,
  onToggle,
  children,
}: {
  family: ListedFamily;
  open: boolean;
  onToggle: () => void;
  children?: ReactNode;
}) {
  const recordId = useId();
  return (
    <div
      className={cn(COLUMNS, "border-b border-line-row px-[22px] py-[11px]")}
    >
      <div>
        <button
          type="button"
          aria-expanded={open}
          aria-controls={open ? recordId : undefined}
          onClick={onToggle}
          className="flex w-full items-start gap-[7px] rounded-field text-left hover:bg-surface-idle focus-visible:shadow-focus-ring"
        >
          <ChevronRight
            className={cn(
              "mt-[4px] size-[13px] shrink-0 text-ink-faint transition-transform",
              open && "rotate-90",
            )}
            aria-hidden
          />
          <span className="font-mono text-[13px] font-medium text-ink-primary [overflow-wrap:anywhere]">
            {family.externalId}
          </span>
        </button>
      </div>
      {family.members.length === 0 ? (
        <p className="text-[12.5px] text-ink-faintest">no member recorded</p>
      ) : (
        <ul
          aria-label={`Members of ${family.externalId}`}
          className="flex flex-col gap-[3px]"
        >
          {family.members.map((member) => (
            <MemberLine
              key={member.participantId}
              member={member}
              family={family}
            />
          ))}
        </ul>
      )}
      {open && (
        <section
          id={recordId}
          aria-label={`Clinical record of ${family.externalId}`}
          className="col-start-2 mt-[10px] border-t border-line-softest pt-[10px]"
        >
          {children}
        </section>
      )}
    </div>
  );
}

function MemberLine({
  member,
  family,
}: {
  member: ListedMember;
  family: ListedFamily;
}) {
  const relation = relationLabel(member, family);
  return (
    <li
      className="grid items-baseline gap-x-[14px] text-[12.5px] leading-[1.5] text-ink-body"
      style={{
        gridTemplateColumns: `${NAME_COLUMN} 96px 116px minmax(0,1fr) minmax(0,1.6fr)`,
      }}
    >
      <span className={NAME}>{member.externalId}</span>
      <span>{sexLabel(member.sex)}</span>
      <span>{affectedLabel(member.affected)}</span>
      <span
        className={cn(
          "[overflow-wrap:anywhere]",
          member.sequencingTypes.length === 0 && "text-ink-faintest",
        )}
      >
        {sequencingLabel(member.sequencingTypes)}
      </span>
      <span className="text-ink-muted [overflow-wrap:anywhere]">
        {relation}
      </span>
    </li>
  );
}

/** A family's clinical record: the registry's description of the family, and what it records about
 *  each member. */
export function ClinicalRecord({
  record,
}: {
  record: DescribeProjectFamilyResponse;
}) {
  return (
    <dl
      className="grid items-baseline gap-x-[14px] gap-y-[7px] text-[12.5px] leading-[1.5] text-ink-body"
      style={{ gridTemplateColumns: `${NAME_COLUMN} minmax(0,1fr)` }}
    >
      <dt className="text-ink-muted">Family</dt>
      <dd>
        {record.description === "" ? (
          <span className="text-ink-faintest">no description recorded</span>
        ) : (
          <FreeText text={record.description} />
        )}
      </dd>
      {record.members.map((member) => (
        <Fragment key={member.participantId}>
          <dt className={NAME}>{member.externalId}</dt>
          <dd>
            {hasPhenotype(member) ? (
              <MemberPhenotype member={member} />
            ) : (
              <span className="text-ink-faintest">no phenotype recorded</span>
            )}
          </dd>
        </Fragment>
      ))}
    </dl>
  );
}

function MemberPhenotype({ member }: { member: Member }) {
  const present = shownTerms(
    member.phenotypeTermsPresent,
    member.phenotypeTermLabels,
  );
  const absent = shownTerms(
    member.phenotypeTermsAbsent,
    member.phenotypeTermLabels,
  );
  return (
    <div className="flex flex-col gap-[3px]">
      <Terms found="present" terms={present} />
      <Terms found="absent" terms={absent} />
      {member.ageOfOnset !== "" && (
        <p>
          <span className="text-ink-muted">onset </span>
          <FreeText text={member.ageOfOnset} />
        </p>
      )}
      {member.notes !== "" && (
        <p>
          <span className="text-ink-muted">notes </span>
          <FreeText text={member.notes} />
        </p>
      )}
    </div>
  );
}

function Terms({
  found,
  terms,
}: {
  found: "present" | "absent";
  terms: readonly ShownTerm[];
}) {
  if (terms.length === 0) return null;
  return (
    <div className="grid grid-cols-[52px_minmax(0,1fr)] gap-x-[10px]">
      <span className="text-ink-muted">{found}</span>
      <ul aria-label={`Phenotype terms ${found}`} className="flex flex-col">
        {terms.map((term) => (
          <li key={term.termId}>
            <Term term={term} />
          </li>
        ))}
      </ul>
    </div>
  );
}

function Term({ term }: { term: ShownTerm }) {
  const id = (
    <span className="font-mono text-[11.5px] text-ink-muted">
      {term.termId}
    </span>
  );
  if (term.label === null) return id;
  return (
    <>
      {term.label} ({id})
      {term.obsolete && (
        <span className="text-ink-muted">
          {" obsolete"}
          {term.replacedBy !== null && (
            <>
              , replaced by {term.replacedBy.label} (
              <span className="font-mono text-[11.5px]">
                {term.replacedBy.termId}
              </span>
              )
            </>
          )}
        </span>
      )}
    </>
  );
}

/** Free text an institution wrote, quoted so that it reads as the registry's words. */
function FreeText({ text }: { text: string }) {
  return (
    <span className="whitespace-pre-wrap [overflow-wrap:anywhere]">
      “{text}”
    </span>
  );
}

/** The statement the ontology's publisher asks of a service that shows its terms: that it is used,
 *  and in which release. */
export function OntologyNotice({ releases }: { releases: readonly string[] }) {
  if (releases.length === 0) return null;
  return (
    <p className="text-[11.5px] text-ink-faint">
      This page uses the Human Phenotype Ontology,{" "}
      {releases.length === 1 ? "release" : "releases"} {releases.join(", ")}.{" "}
      <a
        href="https://human-phenotype-ontology.org"
        target="_blank"
        rel="noreferrer"
        className="underline hover:text-ink-primary"
      >
        human-phenotype-ontology.org
      </a>
    </p>
  );
}
