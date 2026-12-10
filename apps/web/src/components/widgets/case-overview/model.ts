import { hasPhenotype } from "@/lib/families";
import {
  AffectedStatus,
  type DescribeProjectFamilyResponse,
  FileSetKind,
  type Member,
} from "@/models/sample-metadata";

// What the Case widget says about a family, as pure functions of the registry's record: every
// count, word and grouping the component draws is worked out here.

/** The members of whom at least one sample was sequenced. */
export function sequencedMembers(
  family: DescribeProjectFamilyResponse,
): Member[] {
  return family.members.filter((member) => member.samples.length > 0);
}

export function affectedMembers(
  family: DescribeProjectFamilyResponse,
): Member[] {
  return family.members.filter(
    (member) => member.affected === AffectedStatus.AFFECTED,
  );
}

/** The members for whom the registry records an age of onset, in the members' order and whatever
 *  status it records for them: an onset is recorded of a member, and the registry can record one
 *  for a member whose status it does not know. */
export function membersWithOnset(
  family: DescribeProjectFamilyResponse,
): Member[] {
  return family.members.filter((member) => member.ageOfOnset !== "");
}

/** `count` things, in words: "1 member", "3 members". */
export function counted(
  count: number,
  singular: string,
  plural: string,
): string {
  return `${count} ${count === 1 ? singular : plural}`;
}

/** One term the agent highlighted, as the family's record holds it. A term is of no one state for
 *  the family: the record holds it member by member, and can hold it as present for one member and
 *  as looked for and absent for another. */
export interface HighlightedTerm {
  id: string;
  /** The release's label; empty for an id the release does not know or the record does not hold. */
  label: string;
  obsolete: boolean;
  /** The members the record holds the term as present for, and as absent for. Both are empty for
   *  a term the record holds for nobody. */
  presentIn: Member[];
  absentIn: Member[];
}

/** The agent's highlighted terms, each with what the family's record says of it. None is dropped:
 *  an id the record holds for no member is drawn as what it is. */
export function highlightedTerms(
  family: DescribeProjectFamilyResponse,
  termIds: readonly string[],
): HighlightedTerm[] {
  return termIds.map((id) => {
    const presentIn = family.members.filter((member) =>
      member.phenotypeTermsPresent.includes(id),
    );
    const absentIn = family.members.filter((member) =>
      member.phenotypeTermsAbsent.includes(id),
    );
    const entry = family.members
      .flatMap((member) => member.phenotypeTermLabels)
      .find((label) => label.termId === id);
    return {
      id,
      label: entry?.label ?? "",
      obsolete: entry?.obsolete ?? false,
      presentIn,
      absentIn,
    };
  });
}

/** How many distinct terms the record holds as present for a member and as absent for a member,
 *  over all members. A term that it holds as present for one member and as absent for another
 *  counts in both. `besides` leaves terms out of both counts. */
export function termCounts(
  family: DescribeProjectFamilyResponse,
  besides: readonly string[] = [],
): {
  present: number;
  absent: number;
} {
  const distinct = (of: (member: Member) => readonly string[]): number =>
    new Set(family.members.flatMap(of).filter((id) => !besides.includes(id)))
      .size;
  return {
    present: distinct((member) => member.phenotypeTermsPresent),
    absent: distinct((member) => member.phenotypeTermsAbsent),
  };
}

/** What lies behind the widget's one disclosure, as the words of its row: the members, the terms,
 *  the registry's description where there is one, and the members with a clinical record. */
export function recordContents(family: DescribeProjectFamilyResponse): string {
  const { present, absent } = termCounts(family);
  const terms =
    present > 0 && absent > 0
      ? `${present} present and ${counted(absent, "absent term", "absent terms")}`
      : present > 0
        ? counted(present, "present term", "present terms")
        : absent > 0
          ? counted(absent, "absent term", "absent terms")
          : "no phenotype terms";
  const recorded = membersWithRecord(family).length;
  return [
    counted(family.members.length, "member", "members"),
    terms,
    ...(family.description === "" ? [] : ["the registry's description"]),
    ...(recorded === 0
      ? []
      : [
          recorded === 1
            ? "the clinical record of 1 member"
            : `the clinical records of ${recorded} members`,
        ]),
  ].join(", ");
}

/** The kinds of file set in the order the widget lists them. */
export const KIND_ORDER: readonly FileSetKind[] = [
  FileSetKind.ALIGNED_READS,
  FileSetKind.GENOME_VCF,
  FileSetKind.STRUCTURAL_VARIANT_CALLS,
  FileSetKind.COPY_NUMBER_CALLS,
  FileSetKind.SHORT_TANDEM_REPEAT_CALLS,
  FileSetKind.ANNOTATION_TABLES,
];

const KIND_WORDS: Record<FileSetKind, { short: string; full: string }> = {
  [FileSetKind.UNSPECIFIED]: { short: "Unspecified", full: "Unspecified kind" },
  [FileSetKind.ALIGNED_READS]: { short: "Reads", full: "Aligned reads" },
  [FileSetKind.GENOME_VCF]: {
    short: "SNV/indel",
    full: "Small-variant calls",
  },
  [FileSetKind.STRUCTURAL_VARIANT_CALLS]: {
    short: "SV",
    full: "Structural-variant calls",
  },
  [FileSetKind.COPY_NUMBER_CALLS]: { short: "CNV", full: "Copy-number calls" },
  [FileSetKind.SHORT_TANDEM_REPEAT_CALLS]: {
    short: "STR",
    full: "Repeat calls",
  },
  [FileSetKind.ANNOTATION_TABLES]: {
    short: "Annotations",
    full: "Annotation tables",
  },
};

/** What a kind of file set is called on a chip and in full. A kind this build does not know, which
 *  a newer service states, is called by its number. */
export function kindWords(kind: FileSetKind): { short: string; full: string } {
  return (
    (KIND_WORDS as Partial<typeof KIND_WORDS>)[kind] ?? {
      short: `Kind ${kind}`,
      full: `File sets of kind ${kind}`,
    }
  );
}

/** A sequencing type as a heading: the registry's word with a capital. */
export function sequencingTypeLabel(sequencingType: string): string {
  return sequencingType.charAt(0).toUpperCase() + sequencingType.slice(1);
}

/** The kinds of file set made from each sample, by sample id. */
function kindsBySample(
  family: DescribeProjectFamilyResponse,
): Map<string, Set<FileSetKind>> {
  const kinds = new Map<string, Set<FileSetKind>>();
  for (const fileSet of family.fileSets) {
    for (const sampleId of fileSet.sampleIds) {
      const held = kinds.get(sampleId) ?? new Set<FileSetKind>();
      held.add(fileSet.kind);
      kinds.set(sampleId, held);
    }
  }
  return kinds;
}

/** The kinds in the widget's order, then any this build does not know by number. */
function ordered(kinds: Iterable<FileSetKind>): FileSetKind[] {
  const held = new Set(kinds);
  return [
    ...KIND_ORDER.filter((kind) => held.has(kind)),
    ...[...held].filter((kind) => !KIND_ORDER.includes(kind)).sort(),
  ];
}

/** The sequencing types of the family's samples, each once, in alphabetical order. */
export function sequencingTypes(
  family: DescribeProjectFamilyResponse,
): string[] {
  return [
    ...new Set(
      family.members.flatMap((member) =>
        member.samples.map((sample) => sample.sequencingType),
      ),
    ),
  ].sort();
}

/** What the family has of one sequencing type. */
export interface DataLine {
  sequencingType: string;
  /** How many members have a sample of the type. */
  members: number;
  /** Each kind of file set made from a sample of the type, with how many of those members have
   *  one. */
  kinds: { kind: FileSetKind; members: number }[];
}

function kindsOfMember(
  made: ReadonlyMap<string, ReadonlySet<FileSetKind>>,
  member: Member,
  sequencingType: string,
): FileSetKind[] | null {
  const samples = member.samples.filter(
    (sample) => sample.sequencingType === sequencingType,
  );
  if (samples.length === 0) return null;
  return ordered(
    samples.flatMap((sample) => [...(made.get(sample.sampleId) ?? [])]),
  );
}

/** The data the family has: one line for each sequencing type. */
export function dataLines(family: DescribeProjectFamilyResponse): DataLine[] {
  const made = kindsBySample(family);
  return sequencingTypes(family).map((sequencingType) => {
    const holders = family.members
      .map((member) => kindsOfMember(made, member, sequencingType))
      .filter((kinds) => kinds !== null);
    return {
      sequencingType,
      members: holders.length,
      kinds: ordered(holders.flat()).map((kind) => ({
        kind,
        members: holders.filter((kinds) => kinds.includes(kind)).length,
      })),
    };
  });
}

/** The kinds of file set made from a member's samples of one sequencing type, or null where the
 *  member has no sample of that type. */
export function memberKinds(
  family: DescribeProjectFamilyResponse,
  member: Member,
  sequencingType: string,
): FileSetKind[] | null {
  return kindsOfMember(kindsBySample(family), member, sequencingType);
}

/** The members whose clinical record the widget spells out: those the registry records a term, an
 *  age of onset or a note for, the affected ones first. */
export function membersWithRecord(
  family: DescribeProjectFamilyResponse,
): Member[] {
  const recorded = family.members.filter(hasPhenotype);
  return [
    ...recorded.filter((member) => member.affected === AffectedStatus.AFFECTED),
    ...recorded.filter((member) => member.affected !== AffectedStatus.AFFECTED),
  ];
}
