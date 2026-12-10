"use client";

import { Fragment, useMemo } from "react";
import type { Member } from "@/models/sample-metadata";
import {
  CandidateDiagnoses_MemberCall_Zygosity as CallZygosity,
  type CandidateDiagnoses_CandidateDiagnosis as CandidateDiagnosis,
  type CandidateDiagnoses_Entry as Entry,
  type CandidateDiagnoses_Variant as Variant,
} from "@/models/widgets";
import { Pedigree, type SymbolLabel } from "../case-overview/pedigree";
import { layoutPedigree } from "../case-overview/pedigree-layout";
import type { FamilyState } from "../family/family";
import { CALLS_DIFFER, type MemberStatement, memberCall } from "./member-calls";
import { diagnosisName, variantName } from "./model";
import { FOCUS, STATEMENT } from "./parts";

// An entry's pedigree: a button under its rank opens it, as a fold at the top of the entry. It
// draws the family in the standard symbols, affected members filled, and under each sequenced
// member its genotype at every variant of the entry, as the entry's calls state it.

/** The button under an entry's rank that opens and shuts its pedigree. */
export function PedigreeButton({
  open,
  onToggle,
  controls,
  rank,
}: {
  open: boolean;
  onToggle: () => void;
  controls: string;
  rank: number;
}): React.ReactElement {
  return (
    <button
      type="button"
      aria-label={`Pedigree for entry ${rank}`}
      aria-expanded={open}
      aria-controls={controls}
      data-pedigree-button
      onClick={onToggle}
      className={`inline-flex size-[22px] items-center justify-center rounded-[5px] border ${
        open
          ? "border-ink-faint bg-surface-inset text-ink-primary"
          : "border-line-primary bg-white text-ink-muted"
      } hover:border-ink-faint hover:text-ink-primary ${FOCUS}`}
    >
      <PedigreeIcon />
    </button>
  );
}

/** A small pedigree: a man and a woman joined, and their affected child. */
function PedigreeIcon(): React.ReactElement {
  return (
    <svg
      aria-hidden
      width="14"
      height="14"
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.3"
    >
      <rect x="1.5" y="1.5" width="5" height="5" />
      <circle cx="12" cy="4" r="2.5" />
      <path d="M6.5 4h3M8 4v5.5" />
      <circle cx="8" cy="12.5" r="2.4" fill="currentColor" stroke="none" />
    </svg>
  );
}

/** The letter of each of an entry's diagnoses in the tags its variants go by under the symbols. */
const LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ";

/** At most this many lines stand under a symbol; past it the last says how many more there are. */
const MOST_LINES = 4;

/** A variant of the entry, with the diagnosis it is of, a key unique in the entry, and the tag it
 *  goes by under the symbols: its diagnosis's letter and its own number in the diagnosis, as
 *  "A1", "B2", where the entry has more than one variant, and empty where it has one. */
interface Named {
  key: string;
  tag: string;
  variant: Variant;
  diagnosis: CandidateDiagnosis;
}

/** What the calls state of a member's genotype, in a form short enough for the label box. A
 *  zygosity is "het", "alt" where every allele of the genotype is the variant's, or "ref" where
 *  none is. A call that states no zygosity is "carries" or "absent" as it states, and "no call"
 *  where it states neither. A member with no call in the record is "missing", and a member whose
 *  samples' calls state different things is "differs". */
function genotypeLabel(call: MemberStatement): SymbolLabel {
  if (call === undefined) {
    return { text: "missing", className: "text-ink-faintest" };
  }
  if (call === CALLS_DIFFER) {
    return { text: "differs", className: "text-ink-primary" };
  }
  switch (call.zygosity) {
    case CallZygosity.HET:
      return { text: "het", className: "font-medium text-ink-primary" };
    case CallZygosity.HOM_ALT:
      return { text: "alt", className: "font-medium text-ink-primary" };
    case CallZygosity.HOM_REF:
      return { text: "ref", className: "text-ink-muted" };
    default:
      return {
        text:
          call.carries === undefined
            ? "no call"
            : call.carries
              ? "carries"
              : "absent",
        className:
          call.carries === undefined
            ? "text-ink-faint"
            : call.carries
              ? "font-medium text-ink-primary"
              : "text-ink-muted",
      };
  }
}

/** The lines under a member's symbol: a dash for a member who was not sequenced, and otherwise
 *  the member's genotype at each variant, after the variant's letter where there are several. */
function memberLabels(
  member: Member,
  variants: readonly Named[],
): SymbolLabel[] {
  const samples = new Set(member.samples.map((sample) => sample.sampleId));
  if (samples.size === 0)
    return [{ text: "–", className: "text-ink-faintest" }];
  const lines = variants.map(({ variant, tag }) => {
    const label = genotypeLabel(memberCall(member, variant));
    return tag === "" ? label : { ...label, text: `${tag} ${label.text}` };
  });
  if (lines.length <= MOST_LINES) return lines;
  return [
    ...lines.slice(0, MOST_LINES - 1),
    {
      text: `+${lines.length - MOST_LINES + 1} more`,
      className: "text-ink-faint",
    },
  ];
}

/** An entry's pedigree, as the fold under its rank's button opens it. */
export function PedigreeFold({
  entry,
  family,
}: {
  entry: Entry;
  family: FamilyState;
}): React.ReactElement {
  const several =
    entry.diagnoses.reduce((sum, d) => sum + d.variants.length, 0) > 1;
  const variants: Named[] = entry.diagnoses.flatMap((diagnosis, letter) =>
    diagnosis.variants.map((variant, number) => ({
      key: `${diagnosis.id}.${variant.id}`,
      tag: several ? `${LETTERS[letter]}${number + 1}` : "",
      variant,
      diagnosis,
    })),
  );
  const members = family.status === "ready" ? family.family.members : [];
  const layout = useMemo(() => layoutPedigree(members), [members]);
  return (
    <div data-section="entry-pedigree" className="py-[2px]">
      <VariantKey variants={variants} />
      {family.status === "loading" && (
        <p className={`m-0 text-[14px] ${STATEMENT}`}>
          The family's record is being read from the registry.
        </p>
      )}
      {family.status === "error" && (
        <p className={`m-0 text-[14px] ${STATEMENT}`}>
          The family's record could not be read. {family.message}
        </p>
      )}
      {family.status === "ready" &&
        (layout === null ? (
          <p className={`m-0 text-[14px] ${STATEMENT}`}>
            This family's pedigree cannot be drawn in rows.
          </p>
        ) : (
          <Pedigree
            family={family.family}
            layout={layout}
            labels={(member) => memberLabels(member, variants)}
            labelLines={Math.min(Math.max(variants.length, 1), MOST_LINES)}
          />
        ))}
    </div>
  );
}

/** Which variant each tag under the symbols stands for, a line for each diagnosis with its gene,
 *  or the one variant the genotypes are at. */
function VariantKey({
  variants,
}: {
  variants: readonly Named[];
}): React.ReactElement {
  const named = (diagnosis: CandidateDiagnosis) => {
    const { name, symbol } = diagnosisName(diagnosis);
    return symbol ? <span className="italic">{name}</span> : name;
  };
  if (variants.length === 1) {
    const [{ variant, diagnosis }] = variants;
    return (
      <p className="m-0 mb-[6px] text-[14px] text-ink-label">
        Genotypes at {named(diagnosis)}{" "}
        <span className="font-mono text-[13.5px]">{variantName(variant)}</span>
      </p>
    );
  }
  const diagnoses = [...new Set(variants.map((each) => each.diagnosis))];
  return (
    <ul className="m-0 mb-[6px] list-none p-0 text-[14px] text-ink-label">
      {diagnoses.map((diagnosis) => (
        <li key={diagnosis.id} className="flex flex-wrap gap-x-[14px]">
          <span className="min-w-[56px]">{named(diagnosis)}</span>{" "}
          {variants
            .filter((each) => each.diagnosis === diagnosis)
            .map((each) => (
              <Fragment key={each.key}>
                <span className="whitespace-nowrap">
                  <span className="mr-[5px] font-medium text-ink-primary">
                    {each.tag}
                  </span>{" "}
                  <span className="font-mono text-[13.5px]">
                    {variantName(each.variant)}
                  </span>
                </span>{" "}
              </Fragment>
            ))}
        </li>
      ))}
    </ul>
  );
}
