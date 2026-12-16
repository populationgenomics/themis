"use client";

import { unbroken } from "../case-analysis-layout";
import { type FamilyState, termLabel } from "../family/family";
import type { Support } from "./model";
import { PartHeading, STATEMENT, SUPPORT_TONE, TAG } from "./parts";

// The phenotypes a record lists: terms that it names by the registry's ids, drawn with the labels
// the family's record carries for them, and features that it states in its own words.

/** Why the terms among `phenotypes` are drawn by their ids alone while the family's record is not
 *  at hand; undefined once it is, and where no term is among them. */
export function termsUnread(
  family: FamilyState,
  phenotypes: readonly MarkedPhenotype[],
): string | undefined {
  if (!phenotypes.some((phenotype) => "term" in phenotype)) return undefined;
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

/** A phenotype of a list, which is a term by its id or a feature in the record's words: how it
 *  bears on the diagnosis the list is drawn under, and what more is said of it, where anything
 *  is. */
export type MarkedPhenotype = ({ term: string } | { feature: string }) & {
  support: Support;
  note?: React.ReactNode;
};

/** The terms and then the features of one list of a record, all bearing one way. */
export function marked(
  terms: readonly string[],
  features: readonly string[],
  support: Support,
): MarkedPhenotype[] {
  return [
    ...terms.map((term) => ({ term, support })),
    ...features.map((feature) => ({ feature, support })),
  ];
}

/** A list of phenotypes, under a heading where it is given one; `none` says what an empty list
 *  means. */
export function PhenotypeList({
  title,
  phenotypes,
  family,
  none,
}: {
  title?: string;
  phenotypes: readonly MarkedPhenotype[];
  family: FamilyState;
  none: string;
}): React.ReactElement {
  return (
    <div className="min-w-0">
      {title !== undefined && <PartHeading>{title}</PartHeading>}
      {phenotypes.length === 0 ? (
        <p className={`m-0 text-[14.5px] ${STATEMENT}`}>{none}</p>
      ) : (
        <ul className="m-0 list-none p-0">
          {phenotypes.map((phenotype) => (
            <li
              // A term's id holds no space, so no feature's key is a term's.
              key={
                "term" in phenotype
                  ? phenotype.term
                  : `feature ${phenotype.feature}`
              }
              data-support={phenotype.support}
              className="text-[14.5px] leading-[1.55] wrap-anywhere"
            >
              {"term" in phenotype ? (
                <Term
                  id={phenotype.term}
                  family={family}
                  tone={SUPPORT_TONE[phenotype.support]}
                />
              ) : (
                <span className={SUPPORT_TONE[phenotype.support]}>
                  {unbroken(phenotype.feature)}
                </span>
              )}
              {phenotype.note !== undefined && (
                <span className={`text-[14px] ${STATEMENT}`}>
                  {" "}
                  · {phenotype.note}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
