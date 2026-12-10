"use client";

import {
  CandidateDiagnoses_Gap_Block as Block,
  type CandidateDiagnoses_GeneFacts as GeneFacts,
} from "@/models/widgets";
import { sourcesOf } from "../transcript-map/adapter";
import { TranscriptMapWidget } from "../transcript-map/transcript-map";
import { gapReason } from "./model";
import { GapLine, SourcedHeading } from "./parts";
import type { Scope } from "./scope";
import { blockWords } from "./words";

/** The gene view of a candidate diagnosis, in its evidence between the phenotype and the gene's
 *  tables: one transcript of the gene with the diagnosis's variants on it, drawn by the transcript
 *  map's own widget, and under it the line that says what the map lacks. Its heading says the
 *  map's sources and their versions on hover and on keyboard focus. That widget reads its
 *  payload and `onCitation` and edits nothing, so it is given this widget's context. Nothing is
 *  drawn for a diagnosis whose gene's facts hold no map. */
export function GeneView({
  gene,
  scope,
}: {
  gene: GeneFacts | undefined;
  scope: Scope;
}): React.ReactNode {
  const map = gene?.transcriptMap;
  if (gene === undefined || map === undefined) return null;
  return (
    // The map's own source lines are hidden in a diagnosis's gene view: the heading holds them.
    <div
      data-section="gene-view"
      className="mt-[22px] [&_[data-map-source]]:hidden"
    >
      <SourcedHeading sources={sourcesOf(map)}>
        {blockWords(Block.TRANSCRIPT_MAP).name}
      </SourcedHeading>
      <TranscriptMapWidget {...scope.host} payload={map} />
      <div className="mt-[3px]">
        <GapLine reason={gapReason(gene.gaps, Block.TRANSCRIPT_MAP)} />
      </div>
    </div>
  );
}
