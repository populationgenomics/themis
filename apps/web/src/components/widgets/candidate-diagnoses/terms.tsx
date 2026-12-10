"use client";

import { unbroken } from "../case-analysis-layout";
import { type FamilyState, termLabel } from "../family/family";
import type { Support } from "./model";
import { PartHeading, STATEMENT, SUPPORT_TONE, TAG } from "./parts";

// Phenotype terms the record names by the registry's ids, drawn with the labels the family's
// record carries for them.

/** Why terms are drawn by their ids alone while the family's record is not at hand; undefined
 *  once it is. */
export function termsUnread(family: FamilyState): string | undefined {
  switch (family.status) {
    case "ready":
      return undefined;
    case "none":
      return "This Analysis names no family, so terms are shown by their ids.";
    case "loading":
      return "The family's record is being read from the registry.";
    case "error":
      return `The family's record could not be read, so terms are shown by their ids. ${family.message}`;
  }
}

/** A term in the list's colour, which goes on its label, or on its id where no label is drawn. */
function Term({
  id,
  family,
  tone,
}: {
  id: string;
  family: FamilyState;
  tone: string;
}): React.ReactElement {
  const code = (colour: string): React.ReactElement => (
    <span className={`font-mono text-[13.5px] whitespace-nowrap ${colour}`}>
      {id}
    </span>
  );
  if (family.status !== "ready") return code(tone);
  const term = termLabel(family.family, id);
  if (term.label === "") {
    return (
      <>
        {code(tone)}{" "}
        <span className={`text-[14px] ${STATEMENT}`}>
          no label in the family's record
        </span>
      </>
    );
  }
  return (
    <>
      <span className={tone}>{unbroken(term.label)}</span>{" "}
      {code("text-ink-muted")}
      {term.obsolete && <span className={`ml-[5px] ${TAG}`}>obsolete</span>}
    </>
  );
}

/** A term of a list: how it bears on the diagnosis the list is drawn under, and what more is said
 *  of it, where anything is. */
export interface MarkedTerm {
  id: string;
  support: Support;
  note?: React.ReactNode;
}

/** A list of terms, under a heading where it is given one; `none` says what an empty list means. */
export function TermList({
  title,
  terms,
  family,
  none,
}: {
  title?: string;
  terms: readonly MarkedTerm[];
  family: FamilyState;
  none: string;
}): React.ReactElement {
  return (
    <div className="min-w-0">
      {title !== undefined && <PartHeading>{title}</PartHeading>}
      {terms.length === 0 ? (
        <p className={`m-0 text-[14.5px] ${STATEMENT}`}>{none}</p>
      ) : (
        <ul className="m-0 list-none p-0">
          {terms.map((term) => (
            <li
              key={term.id}
              data-support={term.support}
              className="text-[14.5px] leading-[1.55] wrap-anywhere"
            >
              <Term
                id={term.id}
                family={family}
                tone={SUPPORT_TONE[term.support]}
              />
              {term.note !== undefined && (
                <span className={`text-[14px] ${STATEMENT}`}>
                  {" "}
                  · {term.note}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
