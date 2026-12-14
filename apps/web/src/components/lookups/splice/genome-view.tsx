"use client";

import { LocateFixed, ZoomIn, ZoomOut } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { Tooltip } from "@/components/ui/tooltip";
import type {
  Igv,
  LoadIgv,
  ReadsBrowser,
} from "@/components/widgets/reads/igv";
import { locusQuery, locusText } from "@/components/widgets/reads/locus";
import {
  failureReason,
  REFERENCE_URLS,
  routeError,
} from "@/components/widgets/reads/tracks";
import { cn } from "@/lib/utils";
import {
  DEFAULT_CHOICES,
  GENCODE_VERSION,
  type GenomeScores,
  GTEX_TISSUES,
  genomeTracks,
  genomeViewOptions,
  hasSpliceai2DeltaBar,
  hasSpliceai2RefAltPanel,
  openingLocus,
  PRECOMPUTED_TRACKS,
  type TrackChoices,
} from "./genome-tracks";
import { Notice, NUMBER, PlainButton } from "./parts";
import {
  BAR_COLOURS,
  BROAD_CUT_OFFS,
  type CutOffs,
  SPLICEAI2_CUT_OFFS,
} from "./shading";
import { ALTERNATE_COLOUR, REFERENCE_COLOUR } from "./splice-prediction-track";
import { SPLICEAI2_EFFECTS, type Spliceai2Marker } from "./spliceai2";

// The look-up's genome view, the last part of its results: igv.js under the wrapper the reads view
// uses, with the tracks of the Broad Institute's page and SpliceAI2's panels
// (docs/design/splice-lookup.md §"The genome view"). igv.js's menus and pop-ups are off, so what a
// panel shows is said here, beside the view, in the page's own text: nothing a service answered is
// handed to igv.js as markup.

type ViewState =
  | { status: "closed" }
  | { status: "loading" }
  | { status: "ready" }
  | { status: "failed"; reason: string };

interface Viewer {
  igv: Igv;
  browser: ReadsBrowser;
}

const grouped = new Intl.NumberFormat("en-US");

const CHECK = "flex items-center gap-[7px] text-[13px] text-ink-label";
const BOX = "size-[14px] accent-teal-fg";
const GROUP_TITLE = "text-[12.5px] font-semibold text-ink-label";

function Check({
  name,
  checked,
  disabled = false,
  onChange,
  children,
}: {
  name: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
  children: React.ReactNode;
}): React.ReactElement {
  return (
    <label className={cn(CHECK, disabled && "opacity-50")}>
      <input
        type="checkbox"
        name={name}
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
        className={BOX}
      />
      {children}
    </label>
  );
}

/** `chosen` with `id` added or taken out. */
function withChoice(
  chosen: readonly string[],
  id: string,
  on: boolean,
): string[] {
  return on ? [...chosen, id] : chosen.filter((one) => one !== id);
}

/** The swatches of a panel's three bar colours with their cut-offs. */
function BarSteps({ cutOffs }: { cutOffs: CutOffs }): React.ReactElement {
  return (
    <>
      {cutOffs.map((cutOff, step) => (
        <span
          key={cutOff}
          className="mr-[10px] inline-flex items-center gap-[5px]"
        >
          <span
            aria-hidden
            className="inline-block h-[12px] w-[4px] rounded-[1px]"
            style={{ backgroundColor: BAR_COLOURS.steps[step] }}
          />
          <span className={NUMBER}>{cutOff.toFixed(2)}</span>
        </span>
      ))}
    </>
  );
}

/** What the two colours of a REF/ALT panel's letters mean, how a letter is turned, and its
 *  number. */
function AlleleLetters(): React.ReactElement {
  return (
    <>
      A{" "}
      <span className="font-semibold" style={{ color: REFERENCE_COLOUR }}>
        dark blue
      </span>{" "}
      letter is drawn at the height of the score with the reference allele, and
      a{" "}
      <span className="font-semibold" style={{ color: "#03898b" }}>
        <span
          aria-hidden
          className="mr-[4px] inline-block size-[9px] rounded-full"
          style={{ backgroundColor: ALTERNATE_COLOUR }}
        />
        cyan
      </span>{" "}
      letter is drawn at the height of the score with the alternate allele.
      Where the two scores are the same, the dark blue letter covers the cyan
      letter. Where the alternate score is lower than the reference score, an A
      is upside down and the round side of a D points down. Otherwise an A is
      upright and the round side of a D points up. The dark blue number is the
      reference score.
    </>
  );
}

const EFFECT_LABEL = Object.fromEntries(
  SPLICEAI2_EFFECTS.map(({ effect, label }) => [effect, label]),
) as Record<Spliceai2Marker["effect"], string>;

function siteText(
  site: Spliceai2Marker,
  contig: string,
  variantPos: number,
): string {
  return `${EFFECT_LABEL[site.effect]} ${Math.abs(site.delta).toFixed(2)} at ${contig}:${grouped.format(site.pos)} (${site.pos - variantPos} bp, ${site.strand === "+" ? "plus" : "minus"} strand)`;
}

/** Read one byte of the reference genome, as igv.js's ranged reads go: null where it can be read,
 *  else why not, for a person. */
async function referenceFault(signal: AbortSignal): Promise<string | null> {
  let response: Response;
  try {
    response = await fetch(REFERENCE_URLS.sequence, {
      headers: { range: "bytes=0-0" },
      signal,
    });
  } catch (error) {
    if (signal.aborted) throw error;
    return failureReason({ status: null, error: null });
  }
  if (response.ok) {
    await response.body?.cancel();
    return null;
  }
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    // An answer from outside the route has no account of the failure: the status is all there is.
  }
  return failureReason({ status: response.status, error: routeError(body) });
}

export function GenomeView({
  scores,
  tracks,
  loadIgv,
}: {
  /** What the view is drawn from; null where the page holds no answer to draw. */
  scores: GenomeScores | null;
  /** The prefix of the track files of the Broad Institute's bucket; null where the page has none. */
  tracks: string | null;
  loadIgv: LoadIgv;
}): React.ReactElement {
  const headingId = useId();
  const host = useRef<HTMLDivElement>(null);
  const viewer = useRef<Viewer | null>(null);
  const [draft, setDraft] = useState<TrackChoices>(DEFAULT_CHOICES);
  // The choices the view on screen was drawn with; null while the view is closed.
  const [applied, setApplied] = useState<TrackChoices | null>(null);
  const [state, setState] = useState<ViewState>({ status: "closed" });
  const [shownLocus, setShownLocus] = useState<string | null>(null);

  const opening = useMemo(
    () => (scores === null ? null : openingLocus(scores)),
    [scores],
  );
  const home = opening === null ? null : locusQuery(opening.locus);

  // `scores` is the same object for as long as the page holds the same answers, so the view is
  // drawn anew when an answer arrives or goes, and not when the page draws itself again.
  useEffect(() => {
    const div = host.current;
    setShownLocus(null);
    if (
      div === null ||
      scores === null ||
      opening === null ||
      applied === null
    ) {
      setState({ status: "closed" });
      return;
    }
    const controller = new AbortController();
    let cancelled = false;
    setState({ status: "loading" });

    const open = async (): Promise<void> => {
      const fault = await referenceFault(controller.signal);
      if (cancelled) return;
      if (fault !== null) {
        setState({
          status: "failed",
          reason: `The reference genome could not be loaded: ${fault}.`,
        });
        return;
      }
      const igv = await loadIgv();
      if (cancelled) return;
      const { locus } = opening;
      const browser = await igv.createBrowser(
        div,
        genomeViewOptions(
          locus,
          genomeTracks(
            scores,
            applied,
            tracks,
            getComputedStyle(document.body).fontFamily,
          ),
        ),
        () => {},
      );
      if (cancelled) {
        igv.removeBrowser(browser);
        return;
      }
      viewer.current = { igv, browser };
      setShownLocus(locusText(locus));
      browser.on("locuschange", (frames) => {
        setShownLocus(frames.map((frame) => frame.getLocusString()).join(" "));
      });
      setState({ status: "ready" });
    };

    open().catch((error: unknown) => {
      if (cancelled) return;
      console.error("the genome view did not open", error);
      setState({
        status: "failed",
        reason: `The genome view did not open: ${error instanceof Error ? error.message : String(error)}`,
      });
    });

    return () => {
      cancelled = true;
      controller.abort();
      const drawn = viewer.current;
      viewer.current = null;
      if (drawn !== null) drawn.igv.removeBrowser(drawn.browser);
    };
  }, [scores, opening, applied, tracks, loadIgv]);

  const open = applied !== null;
  const ready = state.status === "ready";
  const changed = open && JSON.stringify(draft) !== JSON.stringify(applied);
  const contig = opening?.locus.chrom ?? "";
  // A variant's view has every model's panel; a position's has the mark and SpliceAI1's scores
  // of the reference sequence, as on the Broad Institute's page.
  const variant = scores?.kind === "variant" ? scores : null;
  const position = scores?.kind === "position" ? scores : null;
  const spliceai2 = variant?.spliceai2 ?? null;
  const spliceai2Strands = spliceai2?.strands.length ?? 0;
  const spliceai2RefAltPanel = useMemo(
    () =>
      variant !== null &&
      variant.spliceai2 !== null &&
      hasSpliceai2RefAltPanel(variant.spliceai2, variant.asked.pos),
    [variant],
  );
  const spliceai2DeltaBar = useMemo(
    () =>
      variant !== null &&
      variant.spliceai2 !== null &&
      hasSpliceai2DeltaBar(variant.spliceai2, variant.asked.pos),
    [variant],
  );
  const spliceaiOf = variant?.spliceai?.positionsOf ?? null;
  const pangolinOf = variant?.pangolin?.positionsOf ?? null;
  const referenceOf = position?.spliceai?.positionsOf ?? null;

  return (
    <section
      aria-labelledby={headingId}
      data-section="genome-view"
      data-state={state.status}
      className="flex flex-col gap-[12px]"
    >
      <h2 id={headingId} className="text-[15px] font-semibold text-ink-primary">
        Visualizations
      </h2>

      <div
        data-part="track-choices"
        className="grid grid-cols-[repeat(auto-fit,minmax(170px,1fr))] gap-x-[24px] gap-y-[14px] rounded-field border border-line-soft bg-surface-warm-panel px-[14px] py-[12px]"
      >
        <fieldset className="flex flex-col gap-[5px]">
          <legend className={cn(GROUP_TITLE, "mb-[5px]")}>Score panels</legend>
          <Check
            name="igv-variant"
            checked={draft.variant}
            onChange={(variant) => setDraft({ ...draft, variant })}
          >
            {position === null ? "Variant" : "Ref. position"}
          </Check>
          <Check
            name="igv-spliceai2-ref-alt"
            checked={draft.spliceai2RefAlt}
            disabled={position !== null}
            onChange={(spliceai2RefAlt) =>
              setDraft({ ...draft, spliceai2RefAlt })
            }
          >
            SpliceAI2 REF & ALT, strongest sites
          </Check>
          <Check
            name="igv-spliceai2"
            checked={draft.spliceai2}
            disabled={position !== null}
            onChange={(spliceai2) => setDraft({ ...draft, spliceai2 })}
          >
            SpliceAI2 Δ, strongest sites
          </Check>
          <Check
            name="igv-spliceai-ref-alt"
            checked={draft.spliceaiRefAlt}
            onChange={(spliceaiRefAlt) =>
              setDraft({ ...draft, spliceaiRefAlt })
            }
          >
            {position === null
              ? "SpliceAI1 REF & ALT scores"
              : "SpliceAI1 REF scores"}
          </Check>
          <Check
            name="igv-spliceai-delta-scores"
            checked={draft.spliceaiDelta}
            disabled={position !== null}
            onChange={(spliceaiDelta) => setDraft({ ...draft, spliceaiDelta })}
          >
            SpliceAI1 Δ scores
          </Check>
          <Check
            name="igv-pangolin-delta-scores"
            checked={draft.pangolinDelta}
            disabled={position !== null}
            onChange={(pangolinDelta) => setDraft({ ...draft, pangolinDelta })}
          >
            Pangolin Δ scores
          </Check>
        </fieldset>
        <fieldset
          className="flex flex-col gap-[5px]"
          disabled={tracks === null}
        >
          <legend className={cn(GROUP_TITLE, "mb-[5px]")}>
            GTEx RNA: average per sample
          </legend>
          {GTEX_TISSUES.map((tissue) => (
            <Check
              key={tissue.id}
              name={`igv-gtex-${tissue.id}`}
              checked={draft.gtexAverage.includes(tissue.id)}
              disabled={tracks === null}
              onChange={(on) =>
                setDraft({
                  ...draft,
                  gtexAverage: withChoice(draft.gtexAverage, tissue.id, on),
                })
              }
            >
              {tissue.label}
            </Check>
          ))}
        </fieldset>
        <fieldset
          className="flex flex-col gap-[5px]"
          disabled={tracks === null}
        >
          <legend className={cn(GROUP_TITLE, "mb-[5px]")}>
            GTEx RNA: all splice junctions
          </legend>
          {GTEX_TISSUES.map((tissue) => (
            <Check
              key={tissue.id}
              name={`igv-gtex-${tissue.id}-all`}
              checked={draft.gtexAll.includes(tissue.id)}
              disabled={tracks === null}
              onChange={(on) =>
                setDraft({
                  ...draft,
                  gtexAll: withChoice(draft.gtexAll, tissue.id, on),
                })
              }
            >
              {tissue.label}
            </Check>
          ))}
        </fieldset>
        <fieldset
          className="flex flex-col gap-[5px]"
          disabled={tracks === null}
        >
          <legend className={cn(GROUP_TITLE, "mb-[5px]")}>
            SpliceAI1: precomputed scores
          </legend>
          {PRECOMPUTED_TRACKS.map((track) => (
            <Check
              key={track.id}
              name={`igv-spliceai-precomputed-${track.id}`}
              checked={draft.precomputed.includes(track.id)}
              disabled={tracks === null}
              onChange={(on) =>
                setDraft({
                  ...draft,
                  precomputed: withChoice(draft.precomputed, track.id, on),
                })
              }
            >
              {track.label}
            </Check>
          ))}
          <Check
            name="igv-spliceai-precomputed-score-genes"
            checked={draft.precomputedGenes}
            disabled={tracks === null}
            onChange={(precomputedGenes) =>
              setDraft({ ...draft, precomputedGenes })
            }
          >
            genes used for precomputed scores
          </Check>
        </fieldset>
        <fieldset
          className="flex flex-col gap-[5px]"
          disabled={tracks === null}
        >
          <legend className={cn(GROUP_TITLE, "mb-[5px]")}>Reference</legend>
          <Check
            name="igv-gencode-genes"
            checked={draft.gencodeGenes}
            disabled={tracks === null}
            onChange={(gencodeGenes) => setDraft({ ...draft, gencodeGenes })}
          >
            Gencode {GENCODE_VERSION} genes
          </Check>
          <Check
            name="igv-mane-genes"
            checked={draft.maneGenes}
            disabled={tracks === null}
            onChange={(maneGenes) => setDraft({ ...draft, maneGenes })}
          >
            MANE v1.4 genes
          </Check>
          <Check
            name="igv-100-mer-mappability"
            checked={draft.mappability}
            disabled={tracks === null}
            onChange={(mappability) => setDraft({ ...draft, mappability })}
          >
            100-mer mappability
          </Check>
          <Check
            name="igv-segdups"
            checked={draft.segdups}
            disabled={tracks === null}
            onChange={(segdups) => setDraft({ ...draft, segdups })}
          >
            segmental duplications
          </Check>
        </fieldset>
      </div>
      <p data-part="track-source" className="text-[12.5px] text-ink-muted">
        {tracks === null
          ? "Every track except the score panels is a file in a public bucket of the Broad Institute. This offline deployment cannot reach the bucket, so only the score panels are available."
          : "Every track except the score panels is a public file that this browser reads from a bucket of the Broad Institute. From these requests, the Broad Institute can see roughly which region is on screen."}
      </p>

      <div className="flex flex-wrap items-center gap-[10px]">
        <PlainButton
          onClick={() => setApplied(draft)}
          disabled={scores === null || (open && !changed)}
        >
          {open ? "Update the view" : "Show the genome view"}
        </PlainButton>
        {scores === null && (
          <span className="text-[13px] text-ink-faint">
            No model has returned scores yet.
          </span>
        )}
        {open && (
          <>
            <span className="font-mono text-[12.5px] text-ink-label">
              {shownLocus ?? ""}
            </span>
            <span className="ml-auto inline-flex items-center gap-[2px]">
              {(
                [
                  [
                    "Zoom out",
                    ZoomOut,
                    () => viewer.current?.browser.zoomOut(),
                  ],
                  ["Zoom in", ZoomIn, () => viewer.current?.browser.zoomIn()],
                  [
                    "Back to the opening view",
                    LocateFixed,
                    () => {
                      if (home !== null) viewer.current?.browser.search(home);
                    },
                  ],
                ] as const
              ).map(([label, Icon, act]) => (
                <Tooltip key={label} content={label} describes={false}>
                  {/* A disabled button takes no pointer events, so the box around it is the hover target. */}
                  <span className="inline-flex">
                    <button
                      type="button"
                      aria-label={label}
                      disabled={!ready}
                      onClick={act}
                      className="inline-flex size-[26px] items-center justify-center rounded-[6px] text-ink-muted hover:bg-surface-inset hover:text-ink-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-agent-fg disabled:pointer-events-none disabled:text-ink-ghost"
                    >
                      <Icon aria-hidden className="size-[15px]" />
                    </button>
                  </span>
                </Tooltip>
              ))}
            </span>
          </>
        )}
      </div>

      {state.status === "loading" && (
        <Notice tone="wait" role="status">
          <p>Loading the genome view…</p>
        </Notice>
      )}
      {state.status === "failed" && (
        <Notice tone="problem" role="alert">
          <p>{state.reason}</p>
        </Notice>
      )}
      <div
        ref={host}
        data-part="igv"
        hidden={!open || state.status === "failed"}
        className="overflow-hidden rounded-[8px] border border-line-primary"
      />

      {open && scores !== null && applied !== null && (
        <dl
          data-part="track-legends"
          className="grid grid-cols-[max-content_1fr] gap-x-[16px] gap-y-[8px] text-[12.5px] leading-[1.5] text-ink-muted"
        >
          {position !== null && applied.variant && (
            <>
              <dt className="font-semibold text-ink-label">Ref. position</dt>
              <dd data-legend="position">
                This track marks the queried position. The look-up has no
                alternate allele, so the view shows no change.
              </dd>
            </>
          )}
          {position !== null && applied.spliceaiRefAlt && (
            <>
              <dt className="font-semibold text-ink-label">SpliceAI1 REF</dt>
              <dd data-legend="spliceai-ref">
                {position.spliceai === null ? (
                  <>
                    SpliceAI1 did not answer for this position, so the view does
                    not draw this panel.
                  </>
                ) : referenceOf === null ? (
                  <>
                    SpliceAI1&apos;s answer has no score for any position within{" "}
                    {grouped.format(position.distance)} bases, so the view does
                    not draw this panel.
                  </>
                ) : (
                  <>
                    The letters A (acceptor) and D (donor) mark each position
                    that SpliceAI1 scores at 0.01 or more as a splice site with
                    the reference sequence. Each letter is drawn at the height
                    of its score, and the number is the score. SpliceAI1 scored
                    transcript {referenceOf.transcriptId} (
                    {referenceOf.strand === "-" ? "minus" : "plus"} strand)
                    within {grouped.format(position.distance)} bases of the
                    queried position.
                  </>
                )}
              </dd>
            </>
          )}
          {spliceai2 !== null &&
            // A Δ panel is drawn for every strand, as a strip where the strand has no site.
            (applied.spliceai2 ||
              (applied.spliceai2RefAlt && spliceai2RefAltPanel)) && (
              <>
                <dt className="font-semibold text-ink-label">
                  SpliceAI2 sites
                </dt>
                <dd data-legend="spliceai2-sites">
                  A SpliceAI2 panel shows up to three sites per effect on a
                  strand, the strongest ones, so a panel has at most twelve
                  sites
                  {spliceai2Strands > 1 &&
                    ", and the sites of each strand are in panels of their own"}
                  . SpliceAI2&apos;s answer has no scores for the other
                  positions, so a panel is not a profile along the sequence.
                  {spliceai2.source === "precomputed" &&
                    " A site below the cut-off of the precomputed scores has no position, so the site has no marker."}{" "}
                  A panel does not draw a site whose change shows as 0.00.
                  {opening !== null && opening.outside.length > 0 && (
                    <span data-part="outside" className="block">
                      These sites are outside the opening view:{" "}
                      {opening.outside
                        .map((site) => siteText(site, contig, scores.asked.pos))
                        .join("; ")}
                      .
                    </span>
                  )}
                </dd>
              </>
            )}
          {applied.spliceai2RefAlt && spliceai2 !== null && (
            <>
              <dt className="font-semibold text-ink-label">
                SpliceAI2 REF/ALT
              </dt>
              <dd data-legend="spliceai2-ref-alt">
                {spliceai2RefAltPanel ? (
                  <>
                    This panel shows each site&apos;s score with either allele.
                    A site of an acceptor effect is marked A and shows the
                    acceptor scores. A site of a donor effect is marked D and
                    shows the donor scores. <AlleleLetters />
                  </>
                ) : (
                  <>
                    SpliceAI2&apos;s answer has no site to draw, so the view
                    does not draw this panel.
                  </>
                )}
              </dd>
            </>
          )}
          {applied.spliceai2 && spliceai2 !== null && (
            <>
              <dt className="font-semibold text-ink-label">SpliceAI2 Δ</dt>
              <dd data-legend="spliceai2">
                {spliceai2DeltaBar ? (
                  <>
                    This panel has a bar at each site. A marks an acceptor and D
                    marks a donor, and a bar rises for a gain and falls for a
                    loss. Bars are coloured from{" "}
                    <BarSteps cutOffs={SPLICEAI2_CUT_OFFS} />
                  </>
                ) : (
                  <>
                    SpliceAI2&apos;s answer has no site to draw, so this panel
                    is a short strip without bars.
                  </>
                )}
              </dd>
            </>
          )}
          {applied.spliceaiRefAlt && spliceaiOf !== null && (
            <>
              <dt className="font-semibold text-ink-label">
                SpliceAI1 REF/ALT
              </dt>
              <dd data-legend="spliceai-ref-alt">
                The letters A (acceptor) and D (donor) mark each position that
                SpliceAI1 scores at 0.01 or more with either allele.{" "}
                <AlleleLetters /> SpliceAI1 scored transcript{" "}
                {spliceaiOf.transcriptId} (
                {spliceaiOf.strand === "-" ? "minus" : "plus"} strand) within{" "}
                {grouped.format(scores.distance)} bases of the variant.
              </dd>
            </>
          )}
          {applied.spliceaiDelta && spliceaiOf !== null && (
            <>
              <dt className="font-semibold text-ink-label">SpliceAI1 Δ</dt>
              <dd data-legend="spliceai-delta">
                This panel has a bar at every position where the variant changes
                the acceptor (A) or donor (D) score by 0.01 or more on{" "}
                {spliceaiOf.transcriptId}. Bars are coloured from{" "}
                <BarSteps cutOffs={BROAD_CUT_OFFS} />
              </dd>
            </>
          )}
          {applied.pangolinDelta && pangolinOf !== null && (
            <>
              <dt className="font-semibold text-ink-label">Pangolin Δ</dt>
              <dd data-legend="pangolin-delta">
                This panel has a bar marked P at every position where the
                variant changes the splice score by 0.01 or more on{" "}
                {pangolinOf.transcriptId}. Bars are coloured from{" "}
                <BarSteps cutOffs={BROAD_CUT_OFFS} />
              </dd>
            </>
          )}
          {tracks !== null && applied.precomputed.length > 0 && (
            <>
              <dt className="font-semibold text-ink-label">
                SpliceAI1 precomputed
              </dt>
              <dd data-legend="spliceai-precomputed">
                These tracks show Illumina&apos;s precomputed SpliceAI1 scores
                for SNVs and small insertions and deletions. For each variant
                that scores at or above the cut-off of the track, an arrow
                points from the position of the variant to the position of the
                variant&apos;s largest acceptor or donor change.
              </dd>
            </>
          )}
        </dl>
      )}
    </section>
  );
}
