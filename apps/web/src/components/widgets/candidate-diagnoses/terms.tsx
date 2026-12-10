"use client";

import { unbroken } from "../case-analysis-layout";
import { type FamilyState, termLabel } from "../family/family";
import { PartHeading, STATEMENT, TAG } from "./parts";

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

function Term({
  id,
  family,
}: {
  id: string;
  family: FamilyState;
}): React.ReactElement {
  const code = (
    <span className="font-mono text-[11.5px] whitespace-nowrap text-ink-muted">
      {id}
    </span>
  );
  if (family.status !== "ready") return code;
  const term = termLabel(family.family, id);
  if (term.label === "") {
    return (
      <>
        {code}{" "}
        <span className={`text-[12px] ${STATEMENT}`}>
          no label in the family's record
        </span>
      </>
    );
  }
  return (
    <>
      {unbroken(term.label)} {code}
      {term.obsolete && <span className={`ml-[5px] ${TAG}`}>obsolete</span>}
    </>
  );
}

/** A list of terms, under a heading where it is given one; `none` says what an empty list means. */
export function TermList({
  title,
  ids,
  family,
  none,
  tone = "",
}: {
  title?: string;
  ids: readonly string[];
  family: FamilyState;
  none: string;
  /** The colour of the terms' labels, where the list's meaning has one. */
  tone?: string;
}): React.ReactElement {
  return (
    <div className="min-w-0">
      {title !== undefined && <PartHeading>{title}</PartHeading>}
      {ids.length === 0 ? (
        <p className={`m-0 text-[12.5px] ${STATEMENT}`}>{none}</p>
      ) : (
        <ul className="m-0 list-none p-0">
          {ids.map((id) => (
            <li
              key={id}
              className={`text-[12.5px] leading-[1.55] wrap-anywhere ${tone}`}
            >
              <Term id={id} family={family} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
