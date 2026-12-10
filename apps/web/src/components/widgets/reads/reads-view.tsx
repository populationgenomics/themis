"use client";

import { LocateFixed, X, ZoomIn, ZoomOut } from "lucide-react";
import { Fragment, useEffect, useId, useRef, useState } from "react";
import { Tooltip, TooltipPanel, useTooltip } from "@/components/ui/tooltip";
import type { Igv, LoadIgv, ReadsBrowser, ReadsBrowserOptions } from "./igv";
import { type Locus, locusQuery, locusText } from "./locus";
import {
  type FailedRead,
  failureLines,
  failureReason,
  REFERENCE_URLS,
  type ReadsTrack,
  readsUrl,
  routeError,
  type UnreadTrack,
} from "./tracks";

// The open reads view: igv.js under a header of this app's own. igv.js draws the reads and takes
// the drag that pans them; zooming, going back to the variant and closing are the header's, and
// igv.js's own navigation and menus are off (igv.ts). A track is labelled with its member's short
// label, because the stylesheet leaves a label less than half a window's width
// (reads-view-css.ts). The whole label is in the header, whose members are in the tracks' order,
// and beside the track's label while the pointer is over it.

/** Read one byte of `url`, as the viewer's ranged reads go: null where the bytes can be read, else
 *  how the read failed. */
async function probe(
  url: string,
  signal: AbortSignal,
): Promise<FailedRead | null> {
  let response: Response;
  try {
    response = await fetch(url, { headers: { range: "bytes=0-0" }, signal });
  } catch (error) {
    if (signal.aborted) throw error;
    return { status: null, error: null };
  }
  if (response.ok) {
    await response.body?.cancel();
    return null;
  }
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    // A failure outside the route answers without the route's account of it: the status is all
    // the view then tells of it.
  }
  return { status: response.status, error: routeError(body) };
}

/** Whether a track's two files can be read: null where both can, else the first that cannot. */
async function probeTrack(
  analysisId: string,
  track: ReadsTrack,
  signal: AbortSignal,
): Promise<UnreadTrack | null> {
  const [reads, index] = await Promise.all([
    probe(readsUrl(analysisId, track.sampleId, "reads"), signal),
    probe(readsUrl(analysisId, track.sampleId, "index"), signal),
  ]);
  if (reads !== null) {
    return { label: track.label, file: "reads", failure: reads };
  }
  if (index !== null) {
    return { label: track.label, file: "index", failure: index };
  }
  return null;
}

type ViewState =
  | { status: "loading" }
  /** Drawn; `unread` says, for a person, which tracks are missing and why. */
  | { status: "ready"; unread: string[] }
  /** Nothing can be drawn; `reasons` say why, for a person. */
  | { status: "failed"; reasons: string[] };

interface Viewer {
  igv: Igv;
  browser: ReadsBrowser;
}

function browserOptions(
  analysisId: string,
  loci: readonly Locus[],
  tracks: readonly ReadsTrack[],
  softClips: boolean,
): ReadsBrowserOptions {
  return {
    loadDefaultGenomes: false,
    search: false,
    reference: {
      id: "broad-hg38",
      name: "GRCh38",
      fastaURL: REFERENCE_URLS.sequence,
      indexURL: REFERENCE_URLS.index,
      wholeGenomeView: false,
    },
    locus: loci.map(locusQuery).join(" "),
    showNavigation: false,
    showIdeogram: false,
    showControls: false,
    showRuler: true,
    showCenterGuide: true,
    showCursorTrackingGuide: false,
    showSVGButton: false,
    showSampleNames: false,
    showCircularView: false,
    showGearColumn: false,
    showTrackDragHandles: false,
    tracks: tracks.map((track) => ({
      type: "alignment",
      format: "cram",
      name: track.shortLabel,
      url: readsUrl(analysisId, track.sampleId, "reads"),
      indexURL: readsUrl(analysisId, track.sampleId, "index"),
      displayMode: "SQUISHED",
      squishedRowHeight: 4,
      autoHeight: true,
      minHeight: 80,
      maxHeight: 320,
      coverageTrackHeight: 30,
      showSoftClips: softClips,
    })),
  };
}

/** One of the header's controls: an icon named by `label`, which is also its hover text. */
function HeaderButton({
  label,
  disabled,
  onClick,
  children,
}: {
  label: string;
  disabled: boolean;
  onClick: () => void;
  children: React.ReactNode;
}): React.ReactElement {
  return (
    <Tooltip content={label} describes={false}>
      {/* A disabled button takes no pointer events, so the box around it is the hover target. */}
      <span className="inline-flex">
        <button
          type="button"
          aria-label={label}
          disabled={disabled}
          onClick={onClick}
          className="inline-flex size-[22px] items-center justify-center rounded-[6px] text-ink-muted hover:bg-surface-inset hover:text-ink-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-agent-fg disabled:pointer-events-none disabled:text-ink-ghost"
        >
          {children}
        </button>
      </span>
    </Tooltip>
  );
}

export function ReadsView({
  id,
  analysisId,
  loci,
  tracks,
  softClips,
  loadIgv,
  onClose,
}: {
  /** The panel's id, which the control that opened it names. */
  id: string;
  analysisId: string;
  /** Where the view opens: one stretch, or a structural variant's two ends. */
  loci: readonly Locus[];
  tracks: readonly ReadsTrack[];
  /** Whether the reads' clipped ends are drawn from the start: what shows a breakpoint. */
  softClips: boolean;
  /** How the view gets igv.js, once the files it is to show can be read. */
  loadIgv: LoadIgv;
  onClose: () => void;
}): React.ReactElement {
  const host = useRef<HTMLDivElement>(null);
  const viewer = useRef<Viewer | null>(null);
  const [state, setState] = useState<ViewState>({ status: "loading" });
  const [shown, setShown] = useState<string[]>(() => loci.map(locusText));
  // The whole label of the track whose label the pointer is over.
  const { open, show, hide, hideNow, hold, release } = useTooltip<string>(
    (a, b) => a === b,
  );
  const wholeLabel = useId();
  const home = loci.map(locusQuery).join(" ");
  const trackKey = tracks.map((track) => track.sampleId).join(" ");

  // biome-ignore lint/correctness/useExhaustiveDependencies: `home` and `trackKey` stand for `loci` and `tracks`, which a parent rebuilds on every render
  useEffect(() => {
    const div = host.current;
    if (div === null) return;
    const controller = new AbortController();
    let cancelled = false;
    setState({ status: "loading" });

    const open = async (): Promise<void> => {
      const [reference, ...probed] = await Promise.all([
        probe(REFERENCE_URLS.sequence, controller.signal),
        ...tracks.map((track) =>
          probeTrack(analysisId, track, controller.signal),
        ),
      ]);
      if (cancelled) return;
      if (reference !== null) {
        setState({
          status: "failed",
          reasons: [
            `The reference genome could not be loaded: ${failureReason(reference)}.`,
          ],
        });
        return;
      }
      const unread = failureLines(
        probed.filter((one) => one !== null),
        tracks.length,
      );
      const readable = tracks.filter((_, index) => probed[index] === null);
      if (readable.length === 0) {
        setState({ status: "failed", reasons: unread });
        return;
      }
      const igv = await loadIgv();
      if (cancelled) return;
      const browser = await igv.createBrowser(
        div,
        browserOptions(analysisId, loci, readable, softClips),
        (pointed) => {
          if (cancelled) return;
          const track = readable.find(
            (one) => one.shortLabel === pointed?.name,
          );
          if (pointed === null || track === undefined) {
            release();
            hide();
            return;
          }
          show(pointed.box, track.label);
        },
      );
      if (cancelled) {
        igv.removeBrowser(browser);
        return;
      }
      viewer.current = { igv, browser };
      browser.on("locuschange", (frames) => {
        setShown(frames.map((frame) => frame.getLocusString()));
      });
      setState({ status: "ready", unread });
    };

    open().catch((error: unknown) => {
      if (cancelled) return;
      console.error("the reads view did not open", error);
      setState({
        status: "failed",
        reasons: [
          `The reads view did not open: ${error instanceof Error ? error.message : String(error)}`,
        ],
      });
    });

    return () => {
      cancelled = true;
      controller.abort();
      hideNow();
      const drawn = viewer.current;
      viewer.current = null;
      if (drawn !== null) drawn.igv.removeBrowser(drawn.browser);
    };
  }, [
    analysisId,
    home,
    trackKey,
    softClips,
    loadIgv,
    show,
    hide,
    hideNow,
    release,
  ]);

  const ready = state.status === "ready";
  return (
    <section
      id={id}
      aria-label="Aligned reads"
      data-section="reads"
      data-state={state.status}
      className="@container order-last mt-[2px] w-full min-w-0 basis-full rounded-[8px] border border-line-primary bg-white"
    >
      {/* From 560px of the view's own width the loci, the members and the controls stand side by
          side: two loci one above the other, each on one line, so that the members have the room
          beside them, and the members whole, on as many lines as they take. Narrower, the members
          take the rows beneath, and the controls a row above the loci where a row is too short
          for both. The rows of the narrow header fill from its foot, which is what puts the
          controls, the last in a row, on top once they leave it. */}
      <header className="flex flex-wrap-reverse items-end gap-x-[12px] gap-y-[2px] rounded-t-[7px] border-b border-line-row bg-surface-warm-panel px-[10px] py-[5px] text-[14px] leading-[20px] text-ink-muted @[560px]:flex-nowrap @[560px]:items-start">
        <span className="order-2 flex flex-auto flex-col py-[2px] font-mono text-[13.5px] whitespace-nowrap text-ink-label @[560px]:order-none @[560px]:flex-none">
          {shown.map((locus) => (
            <span key={locus}>{locus}</span>
          ))}
        </span>
        <span
          data-section="reads-members"
          className="order-1 min-w-0 basis-full py-[2px] @[560px]:order-none @[560px]:flex-1 @[560px]:basis-0"
        >
          {tracks.map((track, index) => (
            // A member's label is held on one line while a line has room for it.
            <Fragment key={track.sampleId}>
              <span className="inline-block max-w-full">
                {track.label}
                {index < tracks.length - 1 && ","}
              </span>{" "}
            </Fragment>
          ))}
        </span>
        <span className="order-3 ml-auto inline-flex flex-none items-center gap-[2px] @[560px]:order-none @[560px]:ml-0">
          <HeaderButton
            label="Zoom out"
            disabled={!ready}
            onClick={() => viewer.current?.browser.zoomOut()}
          >
            <ZoomOut aria-hidden className="size-[14px]" />
          </HeaderButton>
          <HeaderButton
            label="Zoom in"
            disabled={!ready}
            onClick={() => viewer.current?.browser.zoomIn()}
          >
            <ZoomIn aria-hidden className="size-[14px]" />
          </HeaderButton>
          <HeaderButton
            label="Back to the variant"
            disabled={!ready}
            onClick={() => viewer.current?.browser.search(home)}
          >
            <LocateFixed aria-hidden className="size-[14px]" />
          </HeaderButton>
          <HeaderButton label="Hide reads" disabled={false} onClick={onClose}>
            <X aria-hidden className="size-[14px]" />
          </HeaderButton>
        </span>
      </header>
      {state.status === "ready" && state.unread.length > 0 && (
        <ul
          data-section="reads-unread"
          className="border-b border-line-row px-[10px] py-[5px] text-[14px] text-amber-uncertainty-body"
        >
          {state.unread.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}
      {state.status === "loading" && (
        <p
          role="status"
          className="px-[10px] py-[10px] text-[14px] text-ink-muted"
        >
          Loading reads…
        </p>
      )}
      {state.status === "failed" && (
        <ul
          role="alert"
          className="px-[10px] py-[10px] text-[14px] text-ink-body"
        >
          {state.reasons.map((reason) => (
            <li key={reason}>{reason}</li>
          ))}
        </ul>
      )}
      <div ref={host} hidden={state.status === "failed"} />
      {open !== null && (
        <TooltipPanel
          id={wholeLabel}
          anchor={open.anchor}
          onPointerEnter={hold}
          onPointerLeave={hide}
        >
          {open.value}
        </TooltipPanel>
      )}
    </section>
  );
}
