import type { ClinVarMask } from "@/models/workbench";

// An Analysis's ClinVar mask: the genome positions at which the evidence services hide what
// ClinVar records. Fixed when the Analysis is created and stored with its session
// (docs/design/sandbox-rpc-exposure.md, "The ClinVar mask").

/** One entry of a mask: a stretch of a GRCh38 chromosome, counted from 1 with both ends included. */
export interface MaskInterval {
  readonly chromosome: string;
  readonly start: number;
  readonly end: number;
}

/** A ClinVar mask as a session carries it. A session always states one, and both lists of the
 *  empty mask hold no entry. */
export interface SessionClinVarMask {
  readonly smallVariants: readonly MaskInterval[];
  readonly structuralVariants: readonly MaskInterval[];
}

/** The mask a new Analysis gets: the one its create request states, entry for entry and in the
 *  request's order, else the empty mask. The boundary has checked the request's mask against the
 *  rules of its contract, and nothing is looked up here. */
export function clinvarMaskFor(
  stated: ClinVarMask | undefined,
): SessionClinVarMask {
  if (stated === undefined) {
    return { smallVariants: [], structuralVariants: [] };
  }
  return {
    smallVariants: stated.smallVariants.map(maskInterval),
    structuralVariants: stated.structuralVariants.map(maskInterval),
  };
}

function maskInterval(entry: MaskInterval): MaskInterval {
  return { chromosome: entry.chromosome, start: entry.start, end: entry.end };
}
