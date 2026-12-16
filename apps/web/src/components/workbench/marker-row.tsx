"use client";

import { useState } from "react";
import { type Marker, Marker_Kind } from "@/models/workbench";

// A point of the conversation where the model's context changed, or an entry that this build of
// the projection could not draw (docs/design/conversation-view.md, "Each entry maps to lines of
// the stream"). A rule with a caption; a compaction keeps its summary behind the caption, since
// the summary is what the agent remembers from there on.

// Zero has no entry on purpose: the client's JSON parse decodes a kind this build does not know
// to 0.
const CAPTION: Readonly<Partial<Record<Marker_Kind, string>>> = {
  [Marker_Kind.COMPACTION]: "earlier conversation summarised for the model",
  [Marker_Kind.RESET]: "the model's context starts over here",
  [Marker_Kind.UNKNOWN_ENTRY]:
    "an entry this version of the workbench cannot show",
};

export function MarkerRow({ marker }: { marker: Marker }) {
  const [open, setOpen] = useState(false);
  const caption = CAPTION[marker.kind] ?? "a marker this version cannot show";
  const detail = marker.detail;
  // An unknown entry's detail is the stored name of its kind, which belongs in the caption.
  const named = marker.kind === Marker_Kind.UNKNOWN_ENTRY;
  const expandable = detail !== undefined && !named;
  return (
    <div>
      <div className="flex items-center gap-[10px] text-[11px] text-ink-faintest">
        <span className="h-px flex-1 bg-line-soft" aria-hidden />
        {expandable ? (
          <button
            type="button"
            aria-expanded={open}
            onClick={() => setOpen((shown) => !shown)}
            className="shrink-0 font-mono hover:text-ink-body"
          >
            {caption}
          </button>
        ) : (
          <span className="shrink-0 font-mono">
            {named && detail !== undefined ? `${caption} (${detail})` : caption}
          </span>
        )}
        <span className="h-px flex-1 bg-line-soft" aria-hidden />
      </div>
      {expandable && open && (
        <p className="mt-[8px] whitespace-pre-wrap break-words rounded-button border border-line-softest bg-surface-inset px-[11px] py-[8px] text-[12px] leading-[1.55] text-ink-label">
          {detail}
        </p>
      )}
    </div>
  );
}
