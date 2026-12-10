import {
  defaultVariantSymbolEncoding,
  type Exon,
  exonTrack,
  type GlyphShape,
  segmentBandTrack,
  type Track,
  type TrackOrGroup,
  type Transcript,
  type UtrExon,
  type VariantCategory,
  type ViewerVariant,
  variantTrack,
} from "@populationgenomics/gene-glyph";
import type { Citation } from "@/components/workbench/citation";
import { MolecularConsequence } from "@/gen/themis/evidence/models/evidence_pb";
import type {
  TranscriptMap,
  TranscriptMap_Citation,
  TranscriptMap_Track,
  TranscriptMap_Transcript,
  TranscriptMap_Variant,
} from "@/models/widgets";

/** gene-glyph's category and the Sequence Ontology term for each consequence. The category picks a
 *  variant's colour and shape. A term has a named category only where the term is that category:
 *  `stop_gained` is gene-glyph's nonsense, an in-frame insertion and an in-frame deletion are its
 *  in-frame indels, the acceptor and the donor variant are its splice, the two UTR terms are its
 *  UTR, and `intron_variant` is its intronic. Every other term has `other`, gene-glyph's category
 *  for a term that is none of its named ones, so that no mark groups a term with a category that
 *  the term does not state. The term is what the map says of a variant in words: in its legend,
 *  and in the name and the tooltip of its mark. */
export const CONSEQUENCE: Record<
  Exclude<MolecularConsequence, MolecularConsequence.UNSPECIFIED>,
  { category: VariantCategory; term: string }
> = {
  [MolecularConsequence.TRANSCRIPT_ABLATION]: {
    category: "other",
    term: "transcript_ablation",
  },
  [MolecularConsequence.SPLICE_ACCEPTOR_VARIANT]: {
    category: "splice",
    term: "splice_acceptor_variant",
  },
  [MolecularConsequence.SPLICE_DONOR_VARIANT]: {
    category: "splice",
    term: "splice_donor_variant",
  },
  [MolecularConsequence.STOP_GAINED]: {
    category: "nonsense",
    term: "stop_gained",
  },
  [MolecularConsequence.FRAMESHIFT_VARIANT]: {
    category: "frameshift",
    term: "frameshift_variant",
  },
  [MolecularConsequence.STOP_LOST]: {
    category: "stop_lost",
    term: "stop_lost",
  },
  [MolecularConsequence.START_LOST]: {
    category: "start_lost",
    term: "start_lost",
  },
  [MolecularConsequence.TRANSCRIPT_AMPLIFICATION]: {
    category: "other",
    term: "transcript_amplification",
  },
  [MolecularConsequence.FEATURE_ELONGATION]: {
    category: "other",
    term: "feature_elongation",
  },
  [MolecularConsequence.FEATURE_TRUNCATION]: {
    category: "other",
    term: "feature_truncation",
  },
  [MolecularConsequence.INFRAME_INSERTION]: {
    category: "inframe_indel",
    term: "inframe_insertion",
  },
  [MolecularConsequence.INFRAME_DELETION]: {
    category: "inframe_indel",
    term: "inframe_deletion",
  },
  [MolecularConsequence.MISSENSE_VARIANT]: {
    category: "missense",
    term: "missense_variant",
  },
  [MolecularConsequence.PROTEIN_ALTERING_VARIANT]: {
    category: "other",
    term: "protein_altering_variant",
  },
  [MolecularConsequence.SPLICE_DONOR_5TH_BASE_VARIANT]: {
    category: "other",
    term: "splice_donor_5th_base_variant",
  },
  [MolecularConsequence.SPLICE_REGION_VARIANT]: {
    category: "other",
    term: "splice_region_variant",
  },
  [MolecularConsequence.SPLICE_DONOR_REGION_VARIANT]: {
    category: "other",
    term: "splice_donor_region_variant",
  },
  [MolecularConsequence.SPLICE_POLYPYRIMIDINE_TRACT_VARIANT]: {
    category: "other",
    term: "splice_polypyrimidine_tract_variant",
  },
  [MolecularConsequence.INCOMPLETE_TERMINAL_CODON_VARIANT]: {
    category: "other",
    term: "incomplete_terminal_codon_variant",
  },
  [MolecularConsequence.START_RETAINED_VARIANT]: {
    category: "other",
    term: "start_retained_variant",
  },
  [MolecularConsequence.STOP_RETAINED_VARIANT]: {
    category: "other",
    term: "stop_retained_variant",
  },
  [MolecularConsequence.SYNONYMOUS_VARIANT]: {
    category: "synonymous",
    term: "synonymous_variant",
  },
  [MolecularConsequence.CODING_SEQUENCE_VARIANT]: {
    category: "other",
    term: "coding_sequence_variant",
  },
  [MolecularConsequence.MATURE_MIRNA_VARIANT]: {
    category: "other",
    term: "mature_miRNA_variant",
  },
  [MolecularConsequence.FIVE_PRIME_UTR_VARIANT]: {
    category: "utr",
    term: "5_prime_UTR_variant",
  },
  [MolecularConsequence.THREE_PRIME_UTR_VARIANT]: {
    category: "utr",
    term: "3_prime_UTR_variant",
  },
  [MolecularConsequence.NON_CODING_TRANSCRIPT_EXON_VARIANT]: {
    category: "other",
    term: "non_coding_transcript_exon_variant",
  },
  [MolecularConsequence.INTRON_VARIANT]: {
    category: "intronic",
    term: "intron_variant",
  },
  [MolecularConsequence.NMD_TRANSCRIPT_VARIANT]: {
    category: "other",
    term: "NMD_transcript_variant",
  },
  [MolecularConsequence.NON_CODING_TRANSCRIPT_VARIANT]: {
    category: "other",
    term: "non_coding_transcript_variant",
  },
  [MolecularConsequence.CODING_TRANSCRIPT_VARIANT]: {
    category: "other",
    term: "coding_transcript_variant",
  },
  [MolecularConsequence.UPSTREAM_GENE_VARIANT]: {
    category: "other",
    term: "upstream_gene_variant",
  },
  [MolecularConsequence.DOWNSTREAM_GENE_VARIANT]: {
    category: "other",
    term: "downstream_gene_variant",
  },
};

/** One stretch a band lane draws: genomic positions on the transcript's chromosome, or residues. */
export interface Band {
  id: string;
  start: number;
  end: number;
  label: string;
}

/** One of the payload's tracks, as gene-glyph draws it: points, or bands in one coordinate system;
 *  with the payload's account of how the track's data was made. */
export type Lane =
  | {
      kind: "variants";
      id: string;
      label: string;
      method: string;
      variants: ViewerVariant[];
    }
  | {
      kind: "genomic-bands";
      id: string;
      label: string;
      method: string;
      chr: string;
      bands: Band[];
    }
  | {
      kind: "protein-bands";
      id: string;
      label: string;
      method: string;
      bands: Band[];
    };

/** What gene-glyph draws for a payload; and by feature id, the citation behind a drawn feature, and
 *  what a variant's tooltip says: its label and its consequence term, as `markName` words them. */
export interface Drawn {
  transcript: Transcript;
  lanes: Lane[];
  citations: ReadonlyMap<string, TranscriptMap_Citation>;
  labels: ReadonlyMap<string, string>;
}

/** What a click on a drawn feature reveals: the paper, or the quote within it, its citation names;
 *  nothing for a feature with no citation. */
export function citationAt(
  drawn: Drawn,
  featureId: string,
): Citation | undefined {
  const citation = drawn.citations.get(featureId);
  if (citation === undefined) return undefined;
  return citation.quote === ""
    ? { kind: "paper", docId: citation.docId }
    : { kind: "quote", docId: citation.docId, quote: citation.quote };
}

export function toGeneGlyph(payload: TranscriptMap): Drawn {
  const transcript = payload.transcript;
  if (transcript === undefined) {
    throw new Error("the transcript map has no transcript");
  }
  const citations = new Map<string, TranscriptMap_Citation>();
  const labels = new Map<string, string>();
  const lanes = payload.tracks.map((track, index) =>
    laneOf(track, `track-${index}`, transcript, { citations, labels }),
  );
  return {
    transcript: drawnTranscript(transcript),
    lanes,
    citations,
    labels,
  };
}

/** Band fill: a region is a stretch, not a consequence, so it takes a neutral light
 *  fill that gene-glyph's dark band labels read on. */
const BAND_PALETTE = { region: "var(--chart-1)" } as const;

/** A variant's mark in words, for its accessible name and its tooltip: the payload's label, then
 *  the consequence term as the payload's consequence spells it. */
export function markName(label: string, term: string): string {
  return `${label}, ${term}`;
}

/** One consequence term the map draws, with the mark of its variants. */
export interface LegendEntry {
  /** The Sequence Ontology term, which is the entry's text. */
  term: string;
  shape: GlyphShape;
  fill: string;
}

/** The consequence terms the lanes' variants are drawn with, in first-drawn order, each with its
 *  mark. The mark is gene-glyph's for the term's category, so two terms of one category show the
 *  same one, as every two terms of `other` do. */
export function legendOf(lanes: readonly Lane[]): LegendEntry[] {
  const seen = new Map<string, LegendEntry>();
  for (const lane of lanes) {
    if (lane.kind !== "variants") continue;
    for (const variant of lane.variants) {
      const term = variant.consequence;
      if (term === undefined) {
        throw new Error(`the variant ${variant.label} has no consequence`);
      }
      if (seen.has(term)) continue;
      seen.set(term, {
        term,
        shape: defaultVariantSymbolEncoding.shape(variant),
        fill: defaultVariantSymbolEncoding.fill(variant),
      });
    }
  }
  return [...seen.values()];
}

/** A source that the map was drawn against, with every version that its provenance states. */
export interface MapSource {
  name: string;
  versions: readonly string[];
}

/** The sources of the payload's provenance in its order, each with all of its versions. Entries
 *  of one source with the same versions are drawn once: the builder states an entry for each call
 *  to a source, and two calls differ in their query, which the map does not draw. */
export function sourcesOf(payload: TranscriptMap): MapSource[] {
  const sources = new Map<string, MapSource>();
  for (const { source, datasetVersions } of payload.provenance) {
    const key = JSON.stringify([source, datasetVersions]);
    if (!sources.has(key)) {
      sources.set(key, { name: source, versions: datasetVersions });
    }
  }
  return [...sources.values()];
}

/** gene-glyph's tracks for the lanes, under the exon track. */
export function tracksOf(lanes: readonly Lane[]): TrackOrGroup[] {
  return [exonTrack({}), ...lanes.map(trackOf)];
}

function trackOf(lane: Lane): Track {
  switch (lane.kind) {
    case "variants": {
      const track = variantTrack({
        id: lane.id,
        source: lane.variants,
        // Stacked, so variants at one position sit beside each other rather than on top.
        stackedVariantStyle: defaultVariantSymbolEncoding,
      });
      return {
        ...track,
        label: lane.label,
        // gene-glyph adds to the name of a mark in an intron the c. position it works out from the
        // drawn base, which can differ from the name the payload states: the name stays the payload's.
        load: async (context) => {
          const { intronic: _worked_out, ...data } = await track.load(context);
          return data;
        },
      };
    }
    case "genomic-bands":
      return {
        ...segmentBandTrack({
          id: lane.id,
          coordSystem: "genomic",
          source: lane.bands.map((band) => ({
            ...band,
            chr: lane.chr,
            category: "region" as const,
          })),
          palette: BAND_PALETTE,
          showLabels: true,
        }),
        label: lane.label,
      };
    case "protein-bands":
      return {
        ...segmentBandTrack({
          id: lane.id,
          coordSystem: "protein",
          source: lane.bands.map((band) => ({
            ...band,
            category: "region" as const,
          })),
          palette: BAND_PALETTE,
          showLabels: true,
        }),
        label: lane.label,
      };
  }
}

// The order of the exons and of their runs. Validation states only the first part, that the exons
// tile the transcript in n. order: that they lie along the chromosome in the strand's direction
// without overlapping, and that each exon's runs ascend in n., do not overlap, and run along the
// chromosome the same way, is checked here alone.
function checkOrder(transcript: TranscriptMap_Transcript, plus: boolean) {
  let next = 1;
  transcript.exons.forEach((exon, index) => {
    const number = index + 1;
    if (exon.start !== next) {
      throw new Error(
        `exon ${number} starts at n.${exon.start}, not n.${next}`,
      );
    }
    next = exon.end + 1;
    const previous = transcript.exons[index - 1]?.genomic;
    const genomic = exon.genomic;
    if (
      previous !== undefined &&
      genomic !== undefined &&
      (plus ? genomic.start <= previous.end : genomic.end >= previous.start)
    ) {
      throw new Error(
        `exon ${number} does not lie past exon ${index} along the chromosome`,
      );
    }
    exon.runs.forEach((run, at) => {
      const before = exon.runs[at - 1];
      if (before === undefined) return;
      const after5 = run.start >= before.start + before.length;
      const along = plus
        ? Number(run.genomicStart) >=
          Number(before.genomicStart) + before.length
        : Number(run.genomicStart) + run.length <= Number(before.genomicStart);
      if (!after5 || !along) {
        throw new Error(
          `exon ${number}'s run from n.${run.start} overlaps or precedes the run before it`,
        );
      }
    });
  });
}

// gene-glyph describes an exon with a coding part by that part alone, as its runs cut to the CDS,
// and lists the exons wholly in a UTR apart, before or after them. It lays the UTR beside c.1 and
// beside the stop out as one ungapped run, so the length given it is its length on the chromosome.
function drawnTranscript(transcript: TranscriptMap_Transcript): Transcript {
  const plus = strandOf(transcript.strand) === "+";
  checkOrder(transcript, plus);
  const first = transcript.cdsStart;
  const last = transcript.cdsStart + transcript.codingLength - 1;
  const exons: Exon[] = [];
  const utr5Exons: UtrExon[] = [];
  const utr3Exons: UtrExon[] = [];
  transcript.exons.forEach((exon, index) => {
    const number = index + 1;
    const genomic = required(exon.genomic, `exon ${number}`);
    if (exon.end < first || exon.start > last) {
      (exon.end < first ? utr5Exons : utr3Exons).push({
        number,
        chr: transcript.chromosomeAccession,
        genomicStart: Number(genomic.start),
        genomicEnd: Number(genomic.end),
      });
      return;
    }
    const blocks = exon.runs.flatMap((run) => {
      const runLast = run.start + run.length - 1;
      const low = Math.max(run.start, first);
      const high = Math.min(runLast, last);
      if (low > high) return [];
      const skipped = plus ? low - run.start : runLast - high;
      return [
        {
          cdsStart: low - first + 1,
          genomicStart: Number(run.genomicStart) + skipped,
          length: high - low + 1,
        },
      ];
    });
    if (blocks.length === 0) {
      throw new Error(
        `exon ${number}'s coding part lies wholly on bases the chromosome lacks`,
      );
    }
    const low = Math.min(...blocks.map((b) => b.genomicStart));
    const high = Math.max(...blocks.map((b) => b.genomicStart + b.length - 1));
    const below = low - Number(genomic.start);
    const above = Number(genomic.end) - high;
    const holdsFirst = exon.start <= first;
    const holdsLast = exon.end >= last;
    exons.push({
      number,
      cdsStart: Math.max(exon.start, first) - first + 1,
      cdsEnd: Math.min(exon.end, last) - first + 1,
      genomicStart: low,
      genomicEnd: high,
      chr: transcript.chromosomeAccession,
      blocks,
      utr5Bp: holdsFirst ? (plus ? below : above) : 0,
      utr3Bp: holdsLast ? (plus ? above : below) : 0,
    });
  });
  return {
    geneSymbol: transcript.geneSymbol,
    transcriptId: transcript.accession,
    isManeSelect: transcript.maneSelect,
    cdsLength: transcript.codingLength,
    strand: strandOf(transcript.strand),
    exons,
    utr5Exons,
    utr3Exons,
  };
}

function strandOf(strand: number): "+" | "-" {
  if (strand === 1) return "+";
  if (strand === -1) return "-";
  throw new Error(`the transcript's strand is ${strand}, not 1 or -1`);
}

function laneOf(
  track: TranscriptMap_Track,
  id: string,
  transcript: TranscriptMap_Transcript,
  by: {
    citations: Map<string, TranscriptMap_Citation>;
    labels: Map<string, string>;
  },
): Lane {
  const content = track.content;
  const cite = (
    featureId: string,
    citation: TranscriptMap_Citation | undefined,
  ) => {
    if (citation !== undefined) by.citations.set(featureId, citation);
  };
  if (content.case === undefined) {
    throw new Error(`the track ${track.label} has no kind`);
  }
  const spec = content.value.spec;
  if (spec === undefined) {
    throw new Error(`the track ${track.label} does not say how it was made`);
  }
  const method = spec.method;
  switch (content.case) {
    case "variants":
      return {
        kind: "variants",
        id,
        label: track.label,
        method,
        variants: content.value.items.map((item, index) => {
          cite(`${id}-${index}`, item.citation);
          const drawn = drawnVariant(item, `${id}-${index}`, transcript);
          by.labels.set(`${id}-${index}`, drawn.label);
          return drawn;
        }),
      };
    case "genomicRegions":
      return {
        kind: "genomic-bands",
        id,
        label: track.label,
        method,
        chr: transcript.chromosomeAccession,
        bands: content.value.items.map((item, index) => {
          cite(`${id}-${index}`, item.citation);
          const span = required(item.span, `${track.label}: ${item.label}`);
          return {
            id: `${id}-${index}`,
            start: Number(span.start),
            end: Number(span.end),
            label: item.label,
          };
        }),
      };
    case "proteinRegions":
      return {
        kind: "protein-bands",
        id,
        label: track.label,
        method,
        bands: content.value.items.map((item, index) => {
          cite(`${id}-${index}`, item.citation);
          const span = required(item.span, `${track.label}: ${item.label}`);
          return {
            id: `${id}-${index}`,
            start: span.start,
            end: span.end,
            label: item.label,
          };
        }),
      };
  }
}

function drawnVariant(
  variant: TranscriptMap_Variant,
  featureId: string,
  transcript: TranscriptMap_Transcript,
): ViewerVariant {
  const consequence = consequenceOf(variant.consequence, variant.label);
  const position = variant.position;
  switch (position.case) {
    case "genomic":
      return {
        id: featureId,
        label: markName(variant.label, consequence.term),
        coord: {
          kind: "genomic",
          chr: transcript.chromosomeAccession,
          // The end nearest the transcript's 5' end, where its name starts.
          pos: Number(
            transcript.strand === -1
              ? position.value.end
              : position.value.start,
          ),
        },
        category: consequence.category,
        consequence: consequence.term,
      };
    case "residues":
      return {
        id: featureId,
        label: markName(variant.label, consequence.term),
        coord: { kind: "protein", aa: position.value.start },
        category: consequence.category,
        consequence: consequence.term,
      };
    case undefined:
      throw new Error(`the variant ${variant.label} has no position`);
  }
}

function consequenceOf(
  consequence: MolecularConsequence,
  label: string,
): { category: VariantCategory; term: string } {
  if (consequence === MolecularConsequence.UNSPECIFIED) {
    throw new Error(`the variant ${label} has no consequence`);
  }
  return CONSEQUENCE[consequence];
}

function required<T>(value: T | undefined, what: string): T {
  if (value === undefined) throw new Error(`${what} has no span`);
  return value;
}
