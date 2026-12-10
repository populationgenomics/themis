"use client";

import { useId, useState } from "react";
import { useWidgetRevision } from "@/components/widgets/embed";
import { useFamily } from "@/components/widgets/family/family";
import type { CandidateDiagnoses_Variant } from "@/models/widgets";
import { loadIgv } from "./igv";
import { isSymbolic, readsLoci } from "./locus";
import { ReadsView } from "./reads-view";
import { readsTracks } from "./tracks";

export interface VariantReadsProps {
  variant: CandidateDiagnoses_Variant;
}

/** The aligned reads at a variant, for each member of the family that has them: a control that
 *  opens the view, and the view beneath it. Draws nothing until the registry has described the
 *  family, for a family none of whose samples has aligned reads, and for a variant no read shows (a
 *  uniparental disomy). The wrapper has no box, so the control sits in its parent's row and the
 *  open view takes a line of its own beneath. */
export function VariantReads({ variant }: VariantReadsProps): React.ReactNode {
  const family = useFamily();
  const { analysisId } = useWidgetRevision();
  const [open, setOpen] = useState(false);
  const panel = useId();
  if (family.status !== "ready") return null;
  const tracks = readsTracks(family.family);
  const loci = readsLoci(variant);
  if (tracks.length === 0 || loci.length === 0) return null;
  return (
    <div className="contents">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={open ? panel : undefined}
        data-control="show-reads"
        onClick={() => setOpen(!open)}
        className="rounded-button border border-line-input px-[8px] py-[1px] text-[12.5px] text-ink-body hover:bg-surface-inset focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-agent-fg"
      >
        {open ? "Hide reads" : "Show reads"}
      </button>
      {open && (
        <ReadsView
          id={panel}
          analysisId={analysisId}
          loci={loci}
          tracks={tracks}
          softClips={isSymbolic(variant)}
          loadIgv={loadIgv}
          onClose={() => setOpen(false)}
        />
      )}
    </div>
  );
}
