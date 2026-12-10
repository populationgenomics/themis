"use client";

import "@populationgenomics/gene-glyph/styles.css";
import {
  GeneGlyph,
  type GutterItem,
  glyphPath,
} from "@populationgenomics/gene-glyph";
import { Fragment, useMemo } from "react";
import { Tooltip } from "@/components/ui/tooltip";
import type { TranscriptMap } from "@/models/widgets";
import { unbroken } from "../case-analysis-layout";
import type { WidgetProps } from "../registry";
import { SourceEntries } from "../source-entries";
import {
  citationAt,
  legendOf,
  sourcesOf,
  toGeneGlyph,
  tracksOf,
} from "./adapter";

// A transcript with the payload's tracks of variants and regions, drawn by gene-glyph in transcript view.
// The map is a figure: it has no judgement to record, so it reads no guards. Only a feature that
// carries a citation is clickable, and clicking it opens the citation as prose's citation marks do.

const GUTTER_PX = 168;

export function TranscriptMapWidget(
  props: WidgetProps<TranscriptMap>,
): React.ReactElement {
  const { payload, onCitation } = props;
  const drawn = useMemo(() => toGeneGlyph(payload), [payload]);
  const tracks = useMemo(() => tracksOf(drawn.lanes), [drawn]);
  const legend = useMemo(() => legendOf(drawn.lanes), [drawn]);
  const sources = useMemo(() => sourcesOf(payload), [payload]);
  return (
    <figure
      data-widget="transcript-map"
      // gene-glyph follows the OS colour scheme unless told otherwise; the workbench is light-only.
      data-vv-theme="light"
      className="rounded-[8px] border border-line-soft bg-surface-doc-pane px-[13px] py-[9px]"
    >
      <GeneGlyph
        transcript={drawn.transcript}
        tracks={tracks}
        mode="transcript"
        interactionMode="embed"
        // Every track the payload holds is drawn; gene-glyph's default budget drops the lanes past it.
        trackHeightBudget={Number.POSITIVE_INFINITY}
        isFeatureClickable={(featureId) => drawn.citations.has(featureId)}
        onFeatureClick={(featureId) => {
          const citation = citationAt(drawn, featureId);
          if (citation !== undefined) onCitation(citation);
        }}
        // gene-glyph's own box: gene-glyph decides when it is open and does not close it on scroll,
        // which a fixed-position TooltipPanel would need.
        renderTooltip={({ featureId, label }) =>
          drawn.labels.get(featureId) ?? label ?? null
        }
      >
        <GeneGlyph.LeftGutter width={GUTTER_PX}>
          {(item: GutterItem) =>
            item.label === undefined ? null : (
              <Tooltip content={item.label} describes={false} truncatedOnly>
                <span className="block truncate pr-[8px] text-[12px] text-ink-body">
                  {item.label}
                </span>
              </Tooltip>
            )
          }
        </GeneGlyph.LeftGutter>
        <GeneGlyph.Footer>
          <div className="w-full">
            <div className="flex flex-wrap items-center gap-x-[12px] gap-y-[4px] pt-[6px] text-[11px] text-ink-muted">
              {legend.map((entry) => (
                <span
                  key={entry.term}
                  data-legend-term={entry.term}
                  className="inline-flex items-center gap-[4px]"
                >
                  <svg width={10} height={10} viewBox="-5 -5 10 10" aria-hidden>
                    <path d={glyphPath(entry.shape, 4)} fill={entry.fill} />
                  </svg>
                  {entry.term}
                </span>
              ))}
              <span className="ml-auto">{payload.transcript?.genomeBuild}</span>
            </div>
            <div className="pt-[4px] text-[11px] leading-[1.5] text-ink-muted wrap-anywhere">
              {sources.map((source, index) => (
                // biome-ignore lint/suspicious/noArrayIndexKey: the sources are drawn in the payload's order
                <p key={index} data-map-source className="m-0">
                  <SourceEntries
                    name={<>Source {unbroken(source.name)}</>}
                    joint=": "
                    versions={source.versions}
                  />
                </p>
              ))}
            </div>
            <section className="pt-[8px] text-[11px] leading-[1.4]">
              <p className="text-ink-muted">Track descriptions</p>
              <dl className="grid grid-cols-[minmax(0,max-content)_minmax(0,1fr)] gap-x-[12px] gap-y-[2px] pt-[2px]">
                {drawn.lanes.map((lane) => (
                  <Fragment key={lane.id}>
                    <dt className="max-w-[24ch] break-words text-ink-body">
                      {lane.label}
                    </dt>
                    <dd className="min-w-0 break-words text-ink-muted">
                      {lane.method}
                    </dd>
                  </Fragment>
                ))}
              </dl>
            </section>
          </div>
        </GeneGlyph.Footer>
      </GeneGlyph>
    </figure>
  );
}
