import {
  type OwnTrack,
  ownTrack,
  type ReadsBrowserOptions,
} from "@/components/widgets/reads/igv";
import type { Locus } from "@/components/widgets/reads/locus";
import { locusQuery } from "@/components/widgets/reads/locus";
import { REFERENCE_URLS } from "@/components/widgets/reads/tracks";
import { trackUrl } from "@/lib/third-party";
import type {
  PangolinAnswer,
  PangolinPosition,
  PangolinReferenceAnswer,
  SpliceAiAnswer,
  SpliceAiPosition,
  SpliceAiReferenceAnswer,
  SpliceAiReferencePosition,
} from "./broad";
import { BAR_COLOURS, BROAD_CUT_OFFS, SPLICEAI2_CUT_OFFS } from "./shading";
import {
  drawnMarks,
  SPLICE_PREDICTION_TRACK,
  type SpliceMark,
  type SplicePredictionConfig,
} from "./splice-prediction-track";
import {
  type Spliceai2Marker,
  type Spliceai2Table,
  spliceai2Sites,
} from "./spliceai2";
import type { Coordinates, Position } from "./variant-input";

// What the look-up's genome view shows: the tracks igv.js is created with and the stretch it opens
// at, worked out from the answers the page already holds. The score panels need no file. Every
// other track is a public file of the Broad Institute's, read by the browser from that institute's
// bucket where the page has a prefix for them.

/** A GTEx tissue the Broad Institute's bucket holds tracks of, with the samples they sum. */
export interface Tissue {
  id: string;
  label: string;
  file: string;
  samples: number;
}

export const GTEX_TISSUES: readonly Tissue[] = [
  { id: "blood", label: "blood", file: "GTEX_blood.755_samples", samples: 755 },
  {
    id: "fibroblasts",
    label: "fibroblasts",
    file: "GTEX_fibs.504_samples",
    samples: 504,
  },
  {
    id: "muscle",
    label: "muscle",
    file: "GTEX_muscle.803_samples",
    samples: 803,
  },
  {
    id: "lymphocytes",
    label: "LCLs",
    file: "GTEX_lymphocytes.174_samples",
    samples: 174,
  },
  {
    id: "brain-cortex",
    label: "brain cortex",
    file: "GTEX_brain_cortex.255_samples",
    samples: 255,
  },
];

/** A track of Illumina's precomputed SpliceAI1 scores in the Broad Institute's bucket: the gains
 *  or the losses at or above a score. */
export interface PrecomputedTrack {
  id: string;
  /** As on the Broad Institute's page. */
  label: string;
  effect: "gain" | "loss";
  /** The lowest score the file holds, as its name writes it. */
  minScore: string;
}

/** In the order of the checkboxes of the Broad Institute's page. */
export const PRECOMPUTED_TRACKS: readonly PrecomputedTrack[] = [
  { id: "gain-0.5", label: "gain ≥ 0.5", effect: "gain", minScore: "0.5" },
  { id: "loss-0.5", label: "loss ≥ 0.5", effect: "loss", minScore: "0.5" },
  { id: "gain-0.2", label: "gain ≥ 0.2", effect: "gain", minScore: "0.2" },
  { id: "loss-0.2", label: "loss ≥ 0.2", effect: "loss", minScore: "0.2" },
];

/** The Gencode release of the gene track, which is the release the Broad Institute's services
 *  score on (`GENCODE_VERSION` of its page). */
export const GENCODE_VERSION = "v50";

/** Which tracks the view shows. */
export interface TrackChoices {
  variant: boolean;
  spliceai2RefAlt: boolean;
  spliceai2: boolean;
  spliceaiRefAlt: boolean;
  spliceaiDelta: boolean;
  pangolinDelta: boolean;
  /** The ids of the tissues whose per-sample average is shown. */
  gtexAverage: readonly string[];
  /** The ids of the tissues whose sum over all samples is shown. */
  gtexAll: readonly string[];
  /** The ids of the precomputed SpliceAI1 tracks that are shown. */
  precomputed: readonly string[];
  /** The gene models that Illumina's precomputed SpliceAI1 scores were made with. */
  precomputedGenes: boolean;
  gencodeGenes: boolean;
  maneGenes: boolean;
  mappability: boolean;
  segdups: boolean;
}

/** The choices of the Broad Institute's page as it opens: every score panel and the variant, and
 *  MANE's gene models in place of the gene track that page reads from UCSC. */
export const DEFAULT_CHOICES: TrackChoices = {
  variant: true,
  spliceai2RefAlt: true,
  spliceai2: true,
  spliceaiRefAlt: true,
  spliceaiDelta: true,
  pangolinDelta: true,
  gtexAverage: [],
  gtexAll: [],
  precomputed: [],
  precomputedGenes: false,
  gencodeGenes: false,
  maneGenes: true,
  mappability: false,
  segdups: false,
};

/** What the view of a variant is drawn from. */
export interface VariantScores {
  kind: "variant";
  /** The variant as the page asked every service about it. */
  asked: Coordinates;
  /** The max distance the Broad Institute's services were asked with. */
  distance: number;
  spliceai2: Spliceai2Table | null;
  spliceai: SpliceAiAnswer | null;
  pangolin: PangolinAnswer | null;
}

/** What the view of a position with no alleles is drawn from: SpliceAI1's and Pangolin's scores
 *  of the reference sequence around it. There is no change to draw, and no SpliceAI2 score. */
export interface PositionScores {
  kind: "position";
  /** The position as the page asked the two services about it. */
  asked: Position;
  distance: number;
  spliceai: SpliceAiReferenceAnswer | null;
  pangolin: PangolinReferenceAnswer | null;
}

/** What the view is drawn from. */
export type GenomeScores = VariantScores | PositionScores;

/** The contig of a variant as the reference genome names it. */
export function contigOf(chrom: string): string {
  return `chr${chrom === "MT" ? "M" : chrom}`;
}

/** The marks of SpliceAI1's answer: at every position the acceptor's scores and the donor's. The
 *  track draws those whose scores are large enough for its mode. */
export function spliceAiMarks(
  positions: readonly SpliceAiPosition[],
): SpliceMark[] {
  return positions.flatMap((position) => [
    {
      pos: position.pos,
      letter: "A" as const,
      ref: position.refAcceptor,
      alt: position.altAcceptor,
    },
    {
      pos: position.pos,
      letter: "D" as const,
      ref: position.refDonor,
      alt: position.altDonor,
    },
  ]);
}

/** The marks of SpliceAI1's answer about a position with no alleles: at every position the
 *  acceptor's and the donor's score with the reference sequence, which is the one score a
 *  `reference` track reads. */
export function spliceAiReferenceMarks(
  positions: readonly SpliceAiReferencePosition[],
): SpliceMark[] {
  return positions.flatMap((position) => [
    {
      pos: position.pos,
      letter: "A" as const,
      ref: position.acceptor,
      alt: position.acceptor,
    },
    {
      pos: position.pos,
      letter: "D" as const,
      ref: position.donor,
      alt: position.donor,
    },
  ]);
}

/** The marks of Pangolin's answer, as the Broad Institute's track picks them: at a position whose
 *  loss rounds to 0.01 or more, the loss; else, where its gain does, the gain. */
export function pangolinMarks(
  positions: readonly PangolinPosition[],
): SpliceMark[] {
  const round2 = (value: number): number => Number(value.toFixed(2));
  return positions.flatMap((position): SpliceMark[] => {
    if (round2(position.altLoss - position.refLoss) <= -0.01) {
      return [
        {
          pos: position.pos,
          letter: "P",
          ref: position.refLoss,
          alt: position.altLoss,
        },
      ];
    }
    if (round2(position.altGain - position.refGain) >= 0.01) {
      return [
        {
          pos: position.pos,
          letter: "P",
          ref: position.refGain,
          alt: position.altGain,
        },
      ];
    }
    return [];
  });
}

/** The letter of a SpliceAI2 site: its effect is an acceptor's or a donor's. */
function spliceai2Letter(effect: Spliceai2Marker["effect"]): "A" | "D" {
  return effect === "acceptorLoss" || effect === "acceptorGain" ? "A" : "D";
}

/** The marks of SpliceAI2's sites on one strand, up to three for each effect: each site's change
 *  as the answer states it, drawn from zero. */
export function spliceai2Marks(
  sites: readonly Spliceai2Marker[],
  strand: "+" | "-",
): SpliceMark[] {
  return sites
    .filter((site) => site.strand === strand)
    .map((site) => ({
      pos: site.pos,
      letter: spliceai2Letter(site.effect),
      ref: 0,
      alt: site.delta,
    }));
}

/** The marks of SpliceAI2's sites on one strand for a REF/ALT panel, one for each site: the
 *  site's score with the reference and with the alternate allele as the answer states them, which
 *  are an acceptor's for a site of an acceptor's effect and a donor's for a site of a donor's. */
export function spliceai2RefAltMarks(
  sites: readonly Spliceai2Marker[],
  strand: "+" | "-",
): SpliceMark[] {
  return sites
    .filter((site) => site.strand === strand)
    .map((site) => ({
      pos: site.pos,
      letter: spliceai2Letter(site.effect),
      ref: site.referenceScore,
      alt: site.alternateScore,
    }));
}

/** The sites of a SpliceAI2 answer that its panels draw: those whose change shows as 0.01 or
 *  more, as for every bar of the view. */
export function drawnSites(
  table: Spliceai2Table,
  variantPos: number,
): Spliceai2Marker[] {
  return spliceai2Sites(table, variantPos).filter(
    (site) => Math.abs(Number(site.delta.toFixed(2))) >= 0.01,
  );
}

/** The marks of the SpliceAI2 REF/ALT panel of one strand, or null for a strand that has no such
 *  panel because the panel would draw no site: a `raw` track has no short form that says so, as a
 *  Δ panel has. */
function spliceai2RefAltPanel(
  sites: readonly Spliceai2Marker[],
  strand: "+" | "-",
): SpliceMark[] | null {
  const marks = spliceai2RefAltMarks(sites, strand);
  return drawnMarks(marks, "raw").length > 0 ? marks : null;
}

/** Whether a strand of a SpliceAI2 answer has a REF/ALT panel in the view. */
export function hasSpliceai2RefAltPanel(
  table: Spliceai2Table,
  variantPos: number,
): boolean {
  const sites = drawnSites(table, variantPos);
  return table.strands.some(
    ({ strand }) => spliceai2RefAltPanel(sites, strand) !== null,
  );
}

/** Whether the SpliceAI2 Δ panel of a strand of an answer has a bar. Where none has, each is the
 *  short strip that says so. */
export function hasSpliceai2DeltaBar(
  table: Spliceai2Table,
  variantPos: number,
): boolean {
  const sites = drawnSites(table, variantPos);
  return table.strands.some(({ strand }) =>
    hasDeltaBar(spliceai2Marks(sites, strand)),
  );
}

/** The name of the SpliceAI2 Δ panel of one strand. */
export function spliceai2TrackName(strand: "+" | "-"): string {
  return `SpliceAI2 Δ, strongest sites, ${strand === "+" ? "plus" : "minus"} strand`;
}

/** The name of the SpliceAI2 REF/ALT panel of one strand. */
export function spliceai2RefAltTrackName(strand: "+" | "-"): string {
  return `SpliceAI2 REF/ALT, strongest sites, ${strand === "+" ? "plus" : "minus"} strand`;
}

/** The name of the SpliceAI2 Δ panel of a strand that has no site to draw. */
export function spliceai2EmptyTrackName(strand: "+" | "-"): string {
  return `No SpliceAI2 site to draw, ${strand === "+" ? "plus" : "minus"} strand`;
}

export const TRACK_NAMES = {
  variant: "Variant",
  position: "Ref. position",
  spliceaiRefAlt: "SpliceAI1 REF/ALT",
  spliceaiRef: "SpliceAI1 REF",
  spliceaiDelta: "SpliceAI1 Δ",
  spliceaiDeltaEmpty: "No SpliceAI1 Δ of 0.01 or more",
  pangolinDelta: "Pangolin Δ",
  pangolinDeltaEmpty: "No Pangolin Δ of 0.01 or more",
  gencodeGenes: `Gencode ${GENCODE_VERSION} genes`,
  maneGenes: "MANE v1.4 genes",
  precomputedGenes: "Genes used for precomputed SpliceAI1 scores",
  mappability: "100-mer mappability",
  segdups: "Segmental duplications",
} as const;

/** The name of a track of precomputed SpliceAI1 scores. */
export function precomputedTrackName(track: PrecomputedTrack): string {
  return `SpliceAI1 precomputed: acceptor or donor ${track.effect} ≥ ${track.minScore}`;
}

/** The colour of the gene models that are not MANE's, as on the Broad Institute's page. */
const GENE_COLOUR = "rgb(76,171,225)";

/** The stretch the view opens at, as on the Broad Institute's page: from the first to the last
 *  position that a panel marks, with a margin, or around the variant where none is marked.
 *  SpliceAI2 looks much further than the other two were asked to, so the sites its panel draws
 *  count only within the max distance, and `outside` lists the ones the opening view leaves
 *  out. */
export function openingLocus(scores: GenomeScores): {
  locus: Locus;
  outside: Spliceai2Marker[];
} {
  const { asked, distance } = scores;
  const sites =
    scores.kind === "position" || scores.spliceai2 === null
      ? []
      : drawnSites(scores.spliceai2, asked.pos);
  const near = (site: Spliceai2Marker): boolean =>
    Math.abs(site.pos - asked.pos) <= distance;
  const marked = [
    ...(scores.spliceai?.positions ?? []).map((position) => position.pos),
    ...(scores.pangolin?.positions ?? []).map((position) => position.pos),
    ...sites.filter(near).map((site) => site.pos),
    asked.pos,
  ];
  const first = Math.min(...marked);
  const last = Math.max(...marked);
  const margin = last - first < 200 ? 15 : 50;
  return {
    locus: {
      chrom: contigOf(asked.chrom),
      start: Math.max(1, first - margin),
      end: last + margin,
    },
    outside: sites.filter((site) => !near(site)),
  };
}

type Track = NonNullable<ReadsBrowserOptions["tracks"]>[number];

/** The height of the strip at the top of a track that stays empty for the track's name: igv.js
 *  draws the name over the track's top left corner (reads-view-css.ts), where a site can lie. */
export const NAME_STRIP = 24;

/** The heights of the score panels, each with its strip: a Δ panel has the 200 pixels of the Broad
 *  Institute's page, and a REF/ALT panel that page's 100 pixels under the strip. */
const DELTA_HEIGHT = 200;
const RAW_HEIGHT = NAME_STRIP + 100;
/** The height of a Δ panel that has no site to draw: its name over the zero line. */
const EMPTY_HEIGHT = NAME_STRIP + 12;

type PanelConfig = Omit<
  SplicePredictionConfig,
  "colours" | "fontFamily" | "height" | "top"
>;

function predictionTrack(
  name: string,
  height: number,
  config: PanelConfig,
  fontFamily: string,
): OwnTrack {
  return ownTrack<SplicePredictionConfig & { type: string; name: string }>({
    type: SPLICE_PREDICTION_TRACK.type,
    name,
    height,
    top: NAME_STRIP,
    colours: BAR_COLOURS,
    fontFamily,
    ...config,
  });
}

/** Whether a Δ panel of `marks` draws a bar. */
function hasDeltaBar(marks: readonly SpliceMark[]): boolean {
  return drawnMarks(marks, "delta").length > 0;
}

/** A Δ panel under `name`. Where the panel would draw no site, it is a short strip under `empty`,
 *  which says so. */
function deltaPanel(
  name: string,
  empty: string,
  config: Omit<PanelConfig, "mode">,
  fontFamily: string,
): OwnTrack {
  const drawn = hasDeltaBar(config.marks);
  return predictionTrack(
    drawn ? name : empty,
    drawn ? DELTA_HEIGHT : EMPTY_HEIGHT,
    { ...config, mode: "delta" },
    fontFamily,
  );
}

/** An annotation track that is as tall as its rows of features, up to `maxHeight`, with the rows
 *  under the strip kept for the track's name. igv.js reads `margin`, the room over the first row,
 *  which its declarations leave out. */
function annotationTrack(
  track: Track & { type: "annotation" },
  maxHeight?: number,
): Track {
  const sized: Track & { margin: number } = {
    ...track,
    autoHeight: true,
    margin: NAME_STRIP,
    ...(maxHeight === undefined ? {} : { maxHeight }),
  };
  return sized;
}

/** The panels of a position with no alleles, as on the Broad Institute's page: a mark at the
 *  position and SpliceAI1's scores of the reference sequence. That page draws no Pangolin panel
 *  for a position, and there is no change to draw a Δ panel from. */
function positionPanels(
  scores: PositionScores,
  choices: TrackChoices,
  fontFamily: string,
): Track[] {
  const { asked, spliceai } = scores;
  const chr = contigOf(asked.chrom);
  const shown: Track[] = [];
  if (choices.variant) {
    shown.push(
      annotationTrack({
        type: "annotation",
        name: TRACK_NAMES.position,
        displayMode: "EXPANDED",
        color: "#f05436",
        // The one base asked about, 0-based and half-open.
        features: [{ chr, start: asked.pos - 1, end: asked.pos, name: "" }],
      }),
    );
  }
  if (choices.spliceaiRefAlt && spliceai?.positionsOf != null) {
    shown.push(
      predictionTrack(
        TRACK_NAMES.spliceaiRef,
        RAW_HEIGHT,
        {
          mode: "reference",
          strand: spliceai.positionsOf.strand,
          chr,
          marks: spliceAiReferenceMarks(spliceai.positions),
          cutOffs: BROAD_CUT_OFFS,
          axisLabel: "SpliceAI1",
          signedLabels: false,
        },
        fontFamily,
      ),
    );
  }
  return shown;
}

/** The tracks of the view, top to bottom. `tracks` is the prefix of the track files, or null where
 *  the page has none, and the view then shows the panels that need no file. */
export function genomeTracks(
  scores: GenomeScores,
  choices: TrackChoices,
  tracks: string | null,
  fontFamily: string,
): Track[] {
  const shown =
    scores.kind === "position"
      ? positionPanels(scores, choices, fontFamily)
      : variantPanels(scores, choices, fontFamily);
  return tracks === null ? shown : [...shown, ...fileTracks(choices, tracks)];
}

/** The panels of a variant: the variant itself and each model's scores of it. */
function variantPanels(
  scores: VariantScores,
  choices: TrackChoices,
  fontFamily: string,
): Track[] {
  const { asked, spliceai2, spliceai, pangolin } = scores;
  const chr = contigOf(asked.chrom);
  const shown: Track[] = [];

  if (choices.variant) {
    shown.push(
      annotationTrack({
        type: "annotation",
        name: TRACK_NAMES.variant,
        displayMode: "EXPANDED",
        color: "#f05436",
        // The bases of the reference allele as the variant is written, 0-based and half-open: no
        // base of an allele is read as an anchor.
        features: [
          {
            chr,
            start: asked.pos - 1,
            end: asked.pos - 1 + asked.ref.length,
            name: `${asked.ref}>${asked.alt}`,
          },
        ],
      }),
    );
  }
  if (spliceai2 !== null) {
    const sites = drawnSites(spliceai2, asked.pos);
    for (const { strand } of spliceai2.strands) {
      const refAlt = spliceai2RefAltPanel(sites, strand);
      if (choices.spliceai2RefAlt && refAlt !== null) {
        shown.push(
          predictionTrack(
            spliceai2RefAltTrackName(strand),
            RAW_HEIGHT,
            {
              mode: "raw",
              strand,
              chr,
              marks: refAlt,
              cutOffs: SPLICEAI2_CUT_OFFS,
              axisLabel: "SpliceAI2",
              signedLabels: false,
            },
            fontFamily,
          ),
        );
      }
      if (choices.spliceai2) {
        shown.push(
          deltaPanel(
            spliceai2TrackName(strand),
            spliceai2EmptyTrackName(strand),
            {
              strand,
              chr,
              marks: spliceai2Marks(sites, strand),
              cutOffs: SPLICEAI2_CUT_OFFS,
              axisLabel: "SpliceAI2 Δ",
              signedLabels: false,
            },
            fontFamily,
          ),
        );
      }
    }
  }
  if (spliceai?.positionsOf != null) {
    const marks = spliceAiMarks(spliceai.positions);
    const { strand } = spliceai.positionsOf;
    if (choices.spliceaiRefAlt) {
      shown.push(
        predictionTrack(
          TRACK_NAMES.spliceaiRefAlt,
          RAW_HEIGHT,
          {
            mode: "raw",
            strand,
            chr,
            marks,
            cutOffs: BROAD_CUT_OFFS,
            axisLabel: "SpliceAI1",
            signedLabels: false,
          },
          fontFamily,
        ),
      );
    }
    if (choices.spliceaiDelta) {
      shown.push(
        deltaPanel(
          TRACK_NAMES.spliceaiDelta,
          TRACK_NAMES.spliceaiDeltaEmpty,
          {
            strand,
            chr,
            marks,
            cutOffs: BROAD_CUT_OFFS,
            axisLabel: "SpliceAI1 Δ",
            signedLabels: false,
          },
          fontFamily,
        ),
      );
    }
  }
  if (choices.pangolinDelta && pangolin?.positionsOf != null) {
    shown.push(
      deltaPanel(
        TRACK_NAMES.pangolinDelta,
        TRACK_NAMES.pangolinDeltaEmpty,
        {
          strand: pangolin.positionsOf.strand,
          chr,
          marks: pangolinMarks(pangolin.positions),
          cutOffs: BROAD_CUT_OFFS,
          axisLabel: "Pangolin Δ",
          signedLabels: true,
        },
        fontFamily,
      ),
    );
  }
  return shown;
}

/** The tracks that are files of the Broad Institute's bucket, under the prefix `tracks`. */
function fileTracks(choices: TrackChoices, tracks: string): Track[] {
  const shown: Track[] = [];
  if (choices.gencodeGenes) {
    const gencode = trackUrl(
      tracks,
      `ref/GRCh38/gencode_${GENCODE_VERSION}/gencode.${GENCODE_VERSION}.GRCh38.sorted.txt.gz`,
    );
    shown.push(
      annotationTrack(
        {
          type: "annotation",
          // igv.js reads `refgene`, genePredExt after a leading bin column, which its
          // declarations leave out of the formats they list.
          format: "refgene" as "genePredExt",
          name: TRACK_NAMES.gencodeGenes,
          url: gencode,
          indexURL: `${gencode}.tbi`,
          visibilityWindow: -1,
          displayMode: "EXPANDED",
          color: GENE_COLOUR,
        },
        350,
      ),
    );
  }
  if (choices.maneGenes) {
    const mane = trackUrl(
      tracks,
      "ref/GRCh38/MANE_v1_4/MANE.GRCh38.v1.4.ensembl_genomic.sorted.gtf.gz",
    );
    shown.push(
      annotationTrack(
        {
          type: "annotation",
          format: "gtf",
          name: TRACK_NAMES.maneGenes,
          url: mane,
          indexURL: `${mane}.tbi`,
          displayMode: "EXPANDED",
        },
        100,
      ),
    );
  }
  if (choices.precomputedGenes) {
    const genes = trackUrl(
      tracks,
      "ref/GRCh38/gencode_v24/gencode_v24_annotations.grch38.bed.gz",
    );
    shown.push(
      annotationTrack(
        {
          type: "annotation",
          format: "bed",
          name: TRACK_NAMES.precomputedGenes,
          url: genes,
          indexURL: `${genes}.tbi`,
          visibilityWindow: -1,
          displayMode: "EXPANDED",
          color: GENE_COLOUR,
        },
        350,
      ),
    );
  }
  // In the order the Broad Institute's page stacks them: the stricter cut-off first, and at each
  // the losses over the gains.
  for (const minScore of ["0.5", "0.2"]) {
    for (const effect of ["loss", "gain"]) {
      const track = PRECOMPUTED_TRACKS.find(
        (one) => one.minScore === minScore && one.effect === effect,
      );
      if (track === undefined || !choices.precomputed.includes(track.id)) {
        continue;
      }
      const scores = trackUrl(
        tracks,
        `ref/GRCh38/spliceai/spliceai_scores.raw.snps_and_indels.hg38.filtered.sorted.score_${minScore}.splice_${effect}.bed.gz`,
      );
      shown.push({
        type: "junction",
        format: "bed",
        name: precomputedTrackName(track),
        url: scores,
        indexURL: `${scores}.tbi`,
        height: 100,
        // igv.js's own default, which its declarations ask to be stated. The file gives every
        // arrow its colour.
        colorByNumReadsThreshold: 5,
      });
    }
  }
  for (const [chosen, normalized] of [
    [choices.gtexAverage, true],
    [choices.gtexAll, false],
  ] as const) {
    for (const tissue of GTEX_TISSUES) {
      if (!chosen.includes(tissue.id)) continue;
      const base = trackUrl(
        tracks,
        `ref/GRCh38/gtex_v8/${tissue.file}${normalized ? ".normalized" : ""}`,
      );
      shown.push({
        type: "merged",
        name: gtexTrackName(tissue, normalized),
        height: 100,
        tracks: [
          { type: "wig", format: "bigwig", url: `${base}.bigWig` },
          {
            type: "junction",
            format: "bed",
            url: `${base}.junctions.bed.gz`,
            indexURL: `${base}.junctions.bed.gz.tbi`,
            colorBy: "strand",
            minTotalReads: 3,
          },
        ],
      });
    }
  }
  if (choices.mappability) {
    shown.push({
      type: "wig",
      format: "bigwig",
      name: TRACK_NAMES.mappability,
      url: trackUrl(
        tracks,
        "ref/GRCh38/mappability/GRCh38_no_alt_analysis_set_GCA_000001405.15-k100_m2.bw",
      ),
      height: 100,
    });
  }
  if (choices.segdups) {
    const segdups = trackUrl(tracks, "ref/GRCh38/segdups/segdups.gtf.gz");
    shown.push(
      annotationTrack(
        {
          type: "annotation",
          format: "gtf",
          name: TRACK_NAMES.segdups,
          url: segdups,
          indexURL: `${segdups}.tbi`,
        },
        100,
      ),
    );
  }
  return shown;
}

/** The name of a GTEx track. */
export function gtexTrackName(tissue: Tissue, normalized: boolean): string {
  return normalized
    ? `GTEx ${tissue.label}, average per sample`
    : `GTEx ${tissue.label}, sum of ${tissue.samples} samples`;
}

/** The options igv.js is created with for the view. */
export function genomeViewOptions(
  locus: Locus,
  tracks: Track[],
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
    locus: locusQuery(locus),
    showNavigation: false,
    showIdeogram: false,
    showControls: false,
    showRuler: true,
    showCenterGuide: false,
    showCursorTrackingGuide: true,
    showSVGButton: false,
    showSampleNames: false,
    showCircularView: false,
    showGearColumn: false,
    showTrackDragHandles: false,
    tracks,
  };
}
