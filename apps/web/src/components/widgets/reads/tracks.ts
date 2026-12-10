import {
  memberLabel,
  memberOfSample,
  samplesWithAlignedReads,
} from "@/components/widgets/family/family";
import {
  AffectedStatus,
  type DescribeProjectFamilyResponse,
} from "@/models/sample-metadata";

// What the reads view shows for a family: one track per sample that has aligned reads, each read
// through the web tier's routes for the Analysis. Derived where it is shown, from the registry's
// record of the family.

/** One sample's aligned reads in the view. */
export interface ReadsTrack {
  sampleId: string;
  /** What a person calls the track: the member with status and sex, and the sample's sequencing
   *  type where the member has several samples with reads. */
  label: string;
  /** What the track itself is labelled with, where the room is a part of one window's width: the
   *  member's external id, and the sequencing type as in `label`. */
  shortLabel: string;
}

/** The family's tracks: the affected members' first, then the others, each group in the family's
 *  order of members and samples. */
export function readsTracks(
  family: DescribeProjectFamilyResponse,
): ReadsTrack[] {
  const sampleIds = samplesWithAlignedReads(family);
  const placed = sampleIds.flatMap((sampleId) => {
    const member = memberOfSample(family, sampleId);
    if (member === undefined) return [];
    const shared =
      member.samples.filter((sample) => sampleIds.includes(sample.sampleId))
        .length > 1;
    const sample = member.samples.find((one) => one.sampleId === sampleId);
    const type =
      shared && sample !== undefined && sample.sequencingType !== ""
        ? `, ${sample.sequencingType}`
        : "";
    return [
      {
        track: {
          sampleId,
          label: `${memberLabel(member)}${type}`,
          shortLabel: `${member.externalId}${type}`,
        },
        affected: member.affected === AffectedStatus.AFFECTED,
      },
    ];
  });
  return [
    ...placed.filter((one) => one.affected),
    ...placed.filter((one) => !one.affected),
  ].map((one) => one.track);
}

/** One of the two files of a sample's reads, as the Analysis's route serves it. */
export function readsUrl(
  analysisId: string,
  sampleId: string,
  file: "reads" | "index",
): string {
  return `/api/analyses/${encodeURIComponent(analysisId)}/reads/${encodeURIComponent(sampleId)}${file === "reads" ? ".cram" : ".cram.crai"}`;
}

/** The reference genome's two files. */
export const REFERENCE_URLS = {
  sequence: "/api/reference/broad-hg38/genome.fa",
  index: "/api/reference/broad-hg38/genome.fa.fai",
} as const;

/** How a read of a file ended where it gave no bytes. Every read is of the workbench's own origin,
 *  which reads storage itself, so a failure of storage arrives as a status of the app's route. */
export interface FailedRead {
  /** The response's status, or null where the request to the workbench got no response at all. */
  status: number | null;
  /** What the app's route said of the failure, as its `{error: {code, message}}`; null for an
   *  answer of any other form, as one that something in front of the app composed. */
  error: { code: string; message: string } | null;
}

/** A track that cannot be drawn: which of the sample's two files could not be read, and how the
 *  read ended. */
export interface UnreadTrack {
  label: string;
  file: "reads" | "index";
  failure: FailedRead;
}

/** What the view says of the tracks that cannot be drawn, in lines for a person: one line per
 *  track, or a single line where none of several tracks' reads could be read and all for one
 *  reason. */
export function failureLines(
  unread: readonly UnreadTrack[],
  trackCount: number,
): string[] {
  const reasons = new Set(unread.map(({ failure }) => failureReason(failure)));
  if (
    unread.length === trackCount &&
    trackCount > 1 &&
    reasons.size === 1 &&
    unread.every(({ file }) => file === "reads")
  ) {
    return [`No member's reads could be loaded: ${[...reasons][0]}.`];
  }
  return unread.map(({ label, file, failure }) =>
    file === "reads"
      ? `The reads of ${label} could not be loaded: ${failureReason(failure)}.`
      : `The index of the reads of ${label} could not be loaded: ${failureReason(failure)}.`,
  );
}

/** Why a file could not be read, in words for a person: what the page knows, what to do about it
 *  where something can be done, and no cause it cannot tell from another. A status is named where
 *  one was answered. The failures of the sample registry and of storage are told by the app's
 *  route, which says of a faulty record only that it is one. */
export function failureReason(failure: FailedRead): string {
  const { status, error } = failure;
  if (status === null) {
    return "the workbench did not answer; check the connection, then reload the page";
  }
  if (status === 409 && error?.code === "failed_precondition") {
    return "the sample registry's record of these reads is faulty and has to be corrected in the registry (409)";
  }
  if (status === 503 && error?.code === "unavailable") {
    return "the sample registry gave no answer; try again later (503)";
  }
  if (status === 502 && error?.code === "storage_refused") {
    return "storage refused the workbench's read; whoever operates the deployment has to grant the workbench read access to this storage (502)";
  }
  if (status === 503 && error?.code === "storage_unavailable") {
    return "storage gave no answer; try again later (503)";
  }
  if (status === 404) return "no file was found (404)";
  if (status === 403) return "the read was refused (403)";
  if (status === 401) return "the sign-in has expired (401)";
  if (status >= 500) return `the server failed (${status})`;
  return `the request failed (${status})`;
}

/** The app's own account of a failure in a response's body, or null where the body is none. */
export function routeError(body: unknown): FailedRead["error"] {
  if (typeof body !== "object" || body === null || !("error" in body)) {
    return null;
  }
  const { error } = body;
  if (
    typeof error !== "object" ||
    error === null ||
    !("code" in error) ||
    !("message" in error) ||
    typeof error.code !== "string" ||
    typeof error.message !== "string"
  ) {
    return null;
  }
  return { code: error.code, message: error.message };
}
