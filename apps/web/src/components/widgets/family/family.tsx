"use client";

import { createContext, useContext } from "react";
import { affectedLabel, familyErrorText, sexLabel } from "@/lib/families";
import { type FamilyReads, useFamilyRecords } from "@/lib/queries";
import {
  AffectedStatus,
  type DescribeProjectFamilyResponse,
  FileSetKind,
  type Member,
  Sex,
} from "@/models/sample-metadata";

// The family a widget of a case analysis is about. A payload names no family and repeats nothing
// the sample registry holds: the family is the one the document's Analysis was created for, and
// what the registry says about it is read when a widget is shown, through the read the Project's
// family list makes, so one answer serves both and every widget of the document.

/** The family of the Analysis a document belongs to. Null where the Analysis names none. */
export interface AnalysisFamily {
  projectId: string;
  familyId: string;
}

/** The family of the Analysis whose document is drawn beneath. A surface that draws a working
 *  document provides it, also with null for an Analysis that names no family; `useFamily` raises
 *  under a surface that provides nothing, which cannot tell the two apart. */
export const AnalysisFamilyContext = createContext<
  AnalysisFamily | null | undefined
>(undefined);

/** What the family is read through, where that is not the browser's own Workbench client: a test's
 *  reads. */
export const FamilyReadsContext = createContext<FamilyReads | undefined>(
  undefined,
);

export type FamilyState =
  /** The Analysis names no family. */
  | { status: "none" }
  | { status: "loading" }
  /** The registry gave no answer; the message is for a person. */
  | { status: "error"; message: string }
  | { status: "ready"; family: DescribeProjectFamilyResponse };

/** The registry's description of the Analysis's family, read when a widget is shown, and a way to
 *  ask the registry again after it gave no answer. */
export function useFamilyRead(): { state: FamilyState; retry: () => void } {
  const named = useContext(AnalysisFamilyContext);
  if (named === undefined) {
    throw new Error(
      "this surface does not say which family its Analysis is about",
    );
  }
  const reads = useContext(FamilyReadsContext);
  const [record] = useFamilyRecords(
    named === null ? "" : named.projectId,
    named === null ? [] : [named.familyId],
    reads,
  );
  if (named === null || record === undefined) {
    return { state: { status: "none" }, retry: () => {} };
  }
  const retry = (): void => {
    void record.refetch();
  };
  if (record.isPending || record.isFetching) {
    return { state: { status: "loading" }, retry };
  }
  if (record.isError) {
    return {
      state: {
        status: "error",
        message: familyErrorText(record.error, "record"),
      },
      retry,
    };
  }
  return { state: { status: "ready", family: record.data }, retry };
}

/** The registry's description of the Analysis's family, read when a widget is shown. */
export function useFamily(): FamilyState {
  return useFamilyRead().state;
}

/** The member one of whose samples is `sampleId`. */
export function memberOfSample(
  family: DescribeProjectFamilyResponse,
  sampleId: string,
): Member | undefined {
  return family.members.find((member) =>
    member.samples.some((sample) => sample.sampleId === sampleId),
  );
}

/** A member's affected status and sex in words, as "affected female", or with a comma where the
 *  registry records one of the two as unknown. */
export function memberDescription(member: Member): string {
  const status = affectedLabel(member.affected);
  const sex = sexLabel(member.sex);
  const plain =
    (member.affected === AffectedStatus.AFFECTED ||
      member.affected === AffectedStatus.UNAFFECTED) &&
    (member.sex === Sex.FEMALE || member.sex === Sex.MALE);
  return plain ? `${status} ${sex}` : `${status}, ${sex}`;
}

/** What a person calls the member: the external id, then in brackets the member's status and
 *  sex. */
export function memberLabel(member: Member): string {
  return `${member.externalId} (${memberDescription(member)})`;
}

/** What the ontology's release says of `termId`, as the family's record carries it. The label is
 *  empty for an id the release does not know and for one the record holds for no member. */
export function termLabel(
  family: DescribeProjectFamilyResponse,
  termId: string,
): { id: string; label: string; obsolete: boolean } {
  for (const member of family.members) {
    const entry = member.phenotypeTermLabels.find(
      (label) => label.termId === termId,
    );
    if (entry !== undefined) {
      return { id: termId, label: entry.label, obsolete: entry.obsolete };
    }
  }
  return { id: termId, label: "", obsolete: false };
}

/** The family's samples that have aligned reads, in the order of its members and their samples. */
export function samplesWithAlignedReads(
  family: DescribeProjectFamilyResponse,
): string[] {
  const withReads = new Set(
    family.fileSets
      .filter((fileSet) => fileSet.kind === FileSetKind.ALIGNED_READS)
      .flatMap((fileSet) => fileSet.sampleIds),
  );
  return family.members
    .flatMap((member) => member.samples.map((sample) => sample.sampleId))
    .filter((sampleId) => withReads.has(sampleId));
}
