import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { connectSources, THIRD_PARTY_ENDPOINTS } from "@/lib/third-party";
import { PredictSpliceAi2ResponseSchema } from "@/models/splice";
import type { PangolinAnswer, SpliceAiAnswer } from "./broad";
import {
  DEFAULT_CHOICES,
  drawnSites,
  genomeTracks,
  genomeViewOptions,
  NAME_STRIP,
  openingLocus,
  type PositionScores,
  pangolinMarks,
  spliceAiMarks,
  spliceAiReferenceMarks,
  spliceai2Marks,
  spliceai2RefAltMarks,
  type VariantScores,
} from "./genome-tracks";
import {
  barOf,
  LABEL_HEIGHT,
  type SplicePredictionConfig,
} from "./splice-prediction-track";
import { type Spliceai2Marker, spliceai2Table } from "./spliceai2";

// What the genome view is created with: the panels, their marks and the stretch it opens at.

const site = (deltaScore: number, distance: number) => ({
  deltaScore,
  distance,
  referenceScore: 0.4,
  alternateScore: 0.4,
});
/** A computed effect's three sites: the one given, and two that the variant does not change. */
const effect = (deltaScore: number, distance: number) => [
  site(deltaScore, distance),
  site(0, 0),
  site(0, -1),
];

const SPLICEAI2 = spliceai2Table(
  create(PredictSpliceAi2ResponseSchema, {
    answer: {
      case: "computed",
      value: {
        strands: [1, -1].map((strand) => ({
          strand,
          acceptorLoss: effect(0.6, -2),
          donorLoss: effect(0.3, -147),
          acceptorGain: effect(0.2, 40),
          donorGain: effect(0.1, 20_000),
        })),
      },
    },
    spliceai2Release: "9.9",
  }),
);

/** A precomputed answer with every effect of its one strand below the cutoff, so none has a
 *  position. */
const BELOW_CUTOFF = spliceai2Table(
  create(PredictSpliceAi2ResponseSchema, {
    answer: {
      case: "precomputed",
      value: {
        scoreCutoff: 0.05,
        strands: [
          {
            strand: -1,
            acceptorLoss: [],
            donorLoss: [],
            acceptorGain: [],
            donorGain: [],
          },
        ],
      },
    },
    spliceai2Release: "9.9",
  }),
);

const SPLICEAI: SpliceAiAnswer = {
  chrom: "8",
  pos: 5000,
  ref: "T",
  alt: "G",
  transcripts: [],
  positions: [
    { pos: 4850, refAcceptor: 0, altAcceptor: 0, refDonor: 0.9, altDonor: 0.3 },
    {
      pos: 5066,
      refAcceptor: 0.01,
      altAcceptor: 0.06,
      refDonor: 0,
      altDonor: 0,
    },
  ],
  positionsOf: { transcriptId: "ENST09999990001.1", strand: "-" },
  sai10k: { kind: "none" },
};

const PANGOLIN: PangolinAnswer = {
  chrom: "8",
  pos: 5000,
  ref: "T",
  alt: "G",
  positionsOf: { transcriptId: "ENST09999990001.1", strand: "-" },
  transcripts: [],
  positions: [
    { pos: 4998, refLoss: 0.9, altLoss: 0.05, refGain: 0.9, altGain: 0.4 },
    { pos: 5034, refLoss: 0.06, altLoss: 0.17, refGain: 0.06, altGain: 0.35 },
    { pos: 5100, refLoss: 0.5, altLoss: 0.5, refGain: 0.5, altGain: 0.504 },
  ],
};

const SCORES: VariantScores = {
  kind: "variant",
  asked: { chrom: "8", pos: 5000, ref: "T", alt: "G" },
  distance: 500,
  spliceai2: SPLICEAI2,
  spliceai: SPLICEAI,
  pangolin: PANGOLIN,
};

const names = (tracks: { name?: string }[]): (string | undefined)[] =>
  tracks.map((track) => track.name);

/** One site of a SpliceAI2 answer as the panels read it, on the plus strand unless a test says
 *  otherwise. */
const marker = (
  pos: number,
  effect: Spliceai2Marker["effect"],
  delta: number,
  referenceScore: number,
  alternateScore: number,
  strand: "+" | "-" = "+",
): Spliceai2Marker => ({
  pos,
  strand,
  effect,
  delta,
  referenceScore,
  alternateScore,
});

describe("the marks of a panel", () => {
  test("SpliceAI1's are an acceptor and a donor at every changed position", () => {
    expect(spliceAiMarks(SPLICEAI.positions)).toEqual([
      { pos: 4850, letter: "A", ref: 0, alt: 0 },
      { pos: 4850, letter: "D", ref: 0.9, alt: 0.3 },
      { pos: 5066, letter: "A", ref: 0.01, alt: 0.06 },
      { pos: 5066, letter: "D", ref: 0, alt: 0 },
    ]);
  });

  test("Pangolin's are a position's loss where it has one, else its gain, else nothing", () => {
    expect(pangolinMarks(PANGOLIN.positions)).toEqual([
      { pos: 4998, letter: "P", ref: 0.9, alt: 0.05 },
      { pos: 5034, letter: "P", ref: 0.06, alt: 0.35 },
    ]);
  });

  test("SpliceAI2's are a strand's strongest sites, each drawn from zero by the change the answer states", () => {
    const sites = [
      marker(4998, "acceptorLoss", -0.6, 0.9, 0.3),
      marker(5040, "donorGain", 0.2, 0.05, 0.25),
      marker(4853, "donorLoss", -0.3, 0.7, 0.4, "-"),
    ];
    expect(spliceai2Marks(sites, "+")).toEqual([
      { pos: 4998, letter: "A", ref: 0, alt: -0.6 },
      { pos: 5040, letter: "D", ref: 0, alt: 0.2 },
    ]);
  });

  test("SpliceAI2's REF/ALT marks are a strand's sites, each with its two scores as the answer states them: an acceptor's for an acceptor's effect, a donor's for a donor's", () => {
    const sites = [
      marker(4998, "acceptorLoss", -0.6, 0.9, 0.3),
      marker(5010, "acceptorGain", 0.15, 0.02, 0.17),
      marker(4853, "donorLoss", -0.3, 0.7, 0.4),
      marker(5040, "donorGain", 0.2, 0.05, 0.25),
      marker(5200, "donorGain", 0.5, 0.1, 0.6, "-"),
    ];
    expect(spliceai2RefAltMarks(sites, "+")).toEqual([
      { pos: 4998, letter: "A", ref: 0.9, alt: 0.3 },
      { pos: 5010, letter: "A", ref: 0.02, alt: 0.17 },
      { pos: 4853, letter: "D", ref: 0.7, alt: 0.4 },
      { pos: 5040, letter: "D", ref: 0.05, alt: 0.25 },
    ]);
  });

  test("SpliceAI2's REF/ALT marks keep a score of 0: the reference score of an inserted position and the alternate score of a deleted one", () => {
    const sites = [
      marker(5000, "donorGain", 0.45, 0, 0.45),
      marker(5003, "acceptorLoss", -0.8, 0.8, 0),
    ];
    expect(spliceai2RefAltMarks(sites, "+")).toEqual([
      { pos: 5000, letter: "D", ref: 0, alt: 0.45 },
      { pos: 5003, letter: "A", ref: 0.8, alt: 0 },
    ]);
  });

  test("SpliceAI2's REF/ALT marks hold a mark for each site that the answer lists, two at one position too, as an insertion's anchor and an inserted base are", () => {
    const sites = [
      marker(5000, "donorLoss", -0.5, 0.6, 0.1),
      marker(5000, "donorGain", 0.3, 0, 0.3),
      marker(5000, "acceptorGain", 0.3, 0, 0.3),
    ];
    expect(spliceai2RefAltMarks(sites, "+")).toEqual([
      { pos: 5000, letter: "D", ref: 0.6, alt: 0.1 },
      { pos: 5000, letter: "D", ref: 0, alt: 0.3 },
      { pos: 5000, letter: "A", ref: 0, alt: 0.3 },
    ]);
  });

  test("has a mark for each of an effect's three sites, two at one position too, and none for a site that shows as 0.00", () => {
    const table = spliceai2Table(
      create(PredictSpliceAi2ResponseSchema, {
        answer: {
          case: "computed",
          value: {
            strands: [
              {
                strand: 1,
                acceptorLoss: effect(0, 14),
                // An insertion: its anchor and an inserted base have one distance.
                donorLoss: [site(0.5, 0), site(0.3, 0), site(0.2, -147)],
                acceptorGain: effect(0.004, 9),
                donorGain: effect(0, 300),
              },
            ],
          },
        },
        spliceai2Release: "9.9",
      }),
    );
    expect(spliceai2Marks(drawnSites(table, 5000), "+")).toEqual([
      { pos: 5000, letter: "D", ref: 0, alt: -0.5 },
      { pos: 5000, letter: "D", ref: 0, alt: -0.3 },
      { pos: 4853, letter: "D", ref: 0, alt: -0.2 },
    ]);
  });
});

describe("the stretch the view opens at", () => {
  test("spans the marked positions with a margin, and leaves out a SpliceAI2 site beyond the max distance", () => {
    const { locus, outside } = openingLocus(SCORES);
    expect(locus).toEqual({ chrom: "chr8", start: 4800, end: 5150 });
    expect(outside.map((site) => [site.strand, site.effect, site.pos])).toEqual(
      [
        ["+", "donorGain", 25000],
        ["-", "donorGain", 25000],
      ],
    );
  });

  test("takes no account of a SpliceAI2 site whose change shows as 0.00, which no panel draws", () => {
    const quiet = spliceai2Table(
      create(PredictSpliceAi2ResponseSchema, {
        answer: {
          case: "computed",
          value: {
            strands: [
              {
                strand: 1,
                acceptorLoss: effect(0, -450),
                donorLoss: effect(0.004, 30_000),
                acceptorGain: effect(0.2, 40),
                donorGain: effect(0, 300),
              },
            ],
          },
        },
        spliceai2Release: "9.9",
      }),
    );
    const { locus, outside } = openingLocus({
      ...SCORES,
      spliceai2: quiet,
      spliceai: null,
      pangolin: null,
    });
    expect(locus).toEqual({ chrom: "chr8", start: 4985, end: 5055 });
    expect(outside).toEqual([]);
  });

  test("is the variant with a small margin where no panel marks a position", () => {
    expect(
      openingLocus({
        ...SCORES,
        spliceai2: null,
        spliceai: null,
        pangolin: null,
      }).locus,
    ).toEqual({ chrom: "chr8", start: 4985, end: 5015 });
  });

  test("names the mitochondrial contig as the reference genome does", () => {
    expect(
      openingLocus({
        ...SCORES,
        asked: { ...SCORES.asked, chrom: "MT" },
        spliceai2: null,
        spliceai: null,
        pangolin: null,
      }).locus.chrom,
    ).toBe("chrM");
  });
});

describe("the tracks of the view", () => {
  test("without a prefix for track files are the panels that need no file, SpliceAI2's two for each strand with its REF/ALT panel over its Δ panel, as SpliceAI1's are", () => {
    expect(
      names(genomeTracks(SCORES, DEFAULT_CHOICES, null, "sans-serif")),
    ).toEqual([
      "Variant",
      "SpliceAI2 REF/ALT, strongest sites, plus strand",
      "SpliceAI2 Δ, strongest sites, plus strand",
      "SpliceAI2 REF/ALT, strongest sites, minus strand",
      "SpliceAI2 Δ, strongest sites, minus strand",
      "SpliceAI1 REF/ALT",
      "SpliceAI1 Δ",
      "Pangolin Δ",
    ]);
  });

  test("a SpliceAI2 Δ panel holds at most four marks, shaded at SpliceAI2's cut-offs", () => {
    const tracks = genomeTracks(
      SCORES,
      DEFAULT_CHOICES,
      null,
      "sans-serif",
    ) as unknown as {
      name: string;
      marks: unknown[];
      cutOffs: number[];
      type: string;
    }[];
    const plus = tracks.find(
      (track) => track.name === "SpliceAI2 Δ, strongest sites, plus strand",
    );
    expect(plus?.type).toBe("spliceprediction");
    expect(plus?.marks).toHaveLength(4);
    expect(plus?.cutOffs).toEqual([0.1, 0.25, 0.5]);
  });

  test("a SpliceAI2 REF/ALT panel draws the two scores of the sites that its strand's Δ panel draws, as SpliceAI1's REF/ALT panel draws its own, with guide lines at SpliceAI2's cut-offs", () => {
    const table = spliceai2Table(
      create(PredictSpliceAi2ResponseSchema, {
        answer: {
          case: "precomputed",
          value: {
            scoreCutoff: 0.05,
            strands: [
              {
                strand: -1,
                acceptorLoss: [
                  {
                    deltaScore: 0.6,
                    distance: -2,
                    referenceScore: 0.9,
                    alternateScore: 0.3,
                  },
                ],
                donorLoss: [],
                acceptorGain: [],
                donorGain: [
                  {
                    deltaScore: 0.12,
                    distance: 66,
                    referenceScore: 0.01,
                    alternateScore: 0.13,
                  },
                ],
              },
            ],
          },
        },
        spliceai2Release: "9.9",
      }),
    );
    const tracks = genomeTracks(
      { ...SCORES, spliceai2: table },
      DEFAULT_CHOICES,
      null,
      "sans-serif",
    ) as unknown as (Partial<SplicePredictionConfig> & { name: string })[];
    const panel = (name: string) => {
      const found = tracks.find((track) => track.name === name);
      if (found === undefined) throw new Error(`no panel ${name}`);
      return found;
    };
    const refAlt = panel("SpliceAI2 REF/ALT, strongest sites, minus strand");
    expect(refAlt.marks).toEqual([
      { pos: 4998, letter: "A", ref: 0.9, alt: 0.3 },
      { pos: 5066, letter: "D", ref: 0.01, alt: 0.13 },
    ]);
    expect({
      mode: refAlt.mode,
      strand: refAlt.strand,
      chr: refAlt.chr,
      cutOffs: refAlt.cutOffs,
      axisLabel: refAlt.axisLabel,
    }).toEqual({
      mode: "raw",
      strand: "-",
      chr: "chr8",
      cutOffs: [0.1, 0.25, 0.5],
      axisLabel: "SpliceAI2",
    });
    expect(refAlt.height).toBe(panel("SpliceAI1 REF/ALT").height);
    expect(
      panel("SpliceAI2 Δ, strongest sites, minus strand").marks?.map(
        (mark) => mark.pos,
      ),
    ).toEqual([4998, 5066]);
  });

  test("a strand with no site to draw has no SpliceAI2 REF/ALT panel, beside its Δ panel's strip that says so", () => {
    const table = spliceai2Table(
      create(PredictSpliceAi2ResponseSchema, {
        answer: {
          case: "computed",
          value: {
            strands: [
              {
                strand: 1,
                acceptorLoss: effect(0, 14),
                donorLoss: effect(0.004, 30),
                acceptorGain: effect(0, 9),
                donorGain: effect(0, 300),
              },
              {
                strand: -1,
                acceptorLoss: effect(0.6, -2),
                donorLoss: effect(0, 30),
                acceptorGain: effect(0, 9),
                donorGain: effect(0, 300),
              },
            ],
          },
        },
        spliceai2Release: "9.9",
      }),
    );
    expect(
      names(
        genomeTracks(
          { ...SCORES, spliceai2: table, spliceai: null, pangolin: null },
          { ...DEFAULT_CHOICES, variant: false },
          null,
          "sans-serif",
        ),
      ),
    ).toEqual([
      "No SpliceAI2 site to draw, plus strand",
      "SpliceAI2 REF/ALT, strongest sites, minus strand",
      "SpliceAI2 Δ, strongest sites, minus strand",
    ]);
  });

  test.each([
    [
      "its REF/ALT panels where they are switched off",
      { spliceai2RefAlt: false },
      [
        "SpliceAI2 Δ, strongest sites, plus strand",
        "SpliceAI2 Δ, strongest sites, minus strand",
      ],
    ],
    [
      "its Δ panels where they are switched off",
      { spliceai2: false },
      [
        "SpliceAI2 REF/ALT, strongest sites, plus strand",
        "SpliceAI2 REF/ALT, strongest sites, minus strand",
      ],
    ],
  ])("SpliceAI2 is drawn without %s", (_, off, panels) => {
    expect(
      names(
        genomeTracks(
          { ...SCORES, spliceai: null, pangolin: null },
          { ...DEFAULT_CHOICES, variant: false, ...off },
          null,
          "sans-serif",
        ),
      ),
    ).toEqual(panels);
  });

  test("the panels of SpliceAI1 and Pangolin are shaded at the Broad Institute's cut-offs", () => {
    const tracks = genomeTracks(
      SCORES,
      DEFAULT_CHOICES,
      null,
      "sans-serif",
    ) as unknown as {
      name: string;
      cutOffs?: number[];
    }[];
    for (const name of ["SpliceAI1 REF/ALT", "SpliceAI1 Δ", "Pangolin Δ"]) {
      expect(tracks.find((track) => track.name === name)?.cutOffs).toEqual([
        0.2, 0.5, 0.8,
      ]);
    }
  });

  test("leave out a panel that is switched off or whose service gave no answer", () => {
    expect(
      names(
        genomeTracks(
          { ...SCORES, pangolin: null },
          { ...DEFAULT_CHOICES, variant: false, spliceaiRefAlt: false },
          null,
          "sans-serif",
        ),
      ),
    ).toEqual([
      "SpliceAI2 REF/ALT, strongest sites, plus strand",
      "SpliceAI2 Δ, strongest sites, plus strand",
      "SpliceAI2 REF/ALT, strongest sites, minus strand",
      "SpliceAI2 Δ, strongest sites, minus strand",
      "SpliceAI1 Δ",
    ]);
  });

  test.each([
    ["a single-base change", "T", "G", 4999, 5000, "T>G"],
    ["an insertion", "T", "TAC", 4999, 5000, "T>TAC"],
    ["a deletion", "TAC", "T", 4999, 5002, "TAC>T"],
    [
      "a deletion-insertion whose alleles share no first base",
      "TAC",
      "GG",
      4999,
      5002,
      "TAC>GG",
    ],
  ])(
    "the variant track of %s marks the reference allele as written, under the variant as written",
    (_, ref, alt, start, end, name) => {
      const [variant] = genomeTracks(
        { ...SCORES, asked: { chrom: "8", pos: 5000, ref, alt } },
        DEFAULT_CHOICES,
        null,
        "sans-serif",
      ) as unknown as { features: unknown[] }[];
      expect(variant.features).toEqual([{ chr: "chr8", start, end, name }]);
    },
  );

  test("the variant track is as tall as its row, which lies under the strip kept for the track's name", () => {
    const [variant] = genomeTracks(
      SCORES,
      DEFAULT_CHOICES,
      null,
      "sans-serif",
    ) as unknown as { autoHeight: boolean; margin: number; height?: number }[];
    expect(variant.autoHeight).toBe(true);
    expect(variant.margin).toBe(NAME_STRIP);
    expect(variant.height).toBeUndefined();
  });

  test("a Δ panel with no site to draw is a short strip whose name says so", () => {
    const unchanged = SPLICEAI.positions.map((position) => ({
      ...position,
      altAcceptor: position.refAcceptor,
      altDonor: position.refDonor,
    }));
    const tracks = genomeTracks(
      {
        ...SCORES,
        spliceai2: BELOW_CUTOFF,
        spliceai: { ...SPLICEAI, positions: unchanged },
        pangolin: { ...PANGOLIN, positions: PANGOLIN.positions.slice(2) },
      },
      DEFAULT_CHOICES,
      null,
      "sans-serif",
    ) as unknown as { name: string; height: number }[];
    expect(
      tracks.slice(1).map((track) => [track.name, track.height < 60]),
    ).toEqual([
      ["No SpliceAI2 site to draw, minus strand", true],
      ["SpliceAI1 REF/ALT", false],
      ["No SpliceAI1 Δ of 0.01 or more", true],
      ["No Pangolin Δ of 0.01 or more", true],
    ]);
  });

  test.each([
    ["gain", 0, 1],
    ["loss", 1, 0],
  ])(
    "every Δ panel draws a %s of 1 as a bar of 40 pixels or more, with its letter and number under the strip kept for the panel's name and over the panel's lower edge",
    (_, ref, alt) => {
      const panels = (
        genomeTracks(
          SCORES,
          DEFAULT_CHOICES,
          null,
          "sans-serif",
        ) as unknown as (
          | (SplicePredictionConfig & { type: "spliceprediction" })
          | { type: "annotation" }
        )[]
      ).flatMap((track) =>
        track.type === "spliceprediction" && track.mode === "delta"
          ? [track]
          : [],
      );
      expect(panels).toHaveLength(4);
      const labelHeight = LABEL_HEIGHT;
      for (const panel of panels) {
        const bar = barOf({ pos: 5000, letter: "A", ref, alt }, panel, {
          bpStart: 4000,
          bpPerPixel: 1,
          top: panel.top,
          height: panel.height - panel.top,
          labelHeight,
        });
        expect(panel.top).toBe(NAME_STRIP);
        expect(Math.abs(bar.yEnd - bar.yBase)).toBeGreaterThanOrEqual(40);
        for (const y of [bar.yEnd, bar.yLetter, bar.yLabel]) {
          expect(y - labelHeight).toBeGreaterThanOrEqual(panel.top);
          expect(y + labelHeight).toBeLessThanOrEqual(panel.height);
        }
      }
    },
  );

  test("with a prefix add the gene models and the chosen GTEx tracks, every file under the one source the policy admits", () => {
    const prefix = THIRD_PARTY_ENDPOINTS.tracks;
    if (prefix === null) throw new Error("no prefix");
    const tracks = genomeTracks(
      SCORES,
      { ...DEFAULT_CHOICES, gtexAverage: ["muscle"], gtexAll: ["blood"] },
      prefix,
      "sans-serif",
    );
    expect(names(tracks).slice(-3)).toEqual([
      "MANE v1.4 genes",
      "GTEx muscle, average per sample",
      "GTEx blood, sum of 755 samples",
    ]);
    const urls = JSON.stringify(tracks).match(/https?:\/\/[^"]+/g) ?? [];
    expect(urls).toHaveLength(8);
    const [source] = connectSources(THIRD_PARTY_ENDPOINTS).filter((one) =>
      one.includes("storage"),
    );
    for (const url of urls) expect(url.startsWith(source)).toBe(true);
  });

  test("with a prefix add every other file track of the Broad Institute's page that is chosen, in that page's order and under the same source", () => {
    const prefix = THIRD_PARTY_ENDPOINTS.tracks;
    if (prefix === null) throw new Error("no prefix");
    const tracks = genomeTracks(
      { ...SCORES, spliceai2: null, spliceai: null, pangolin: null },
      {
        ...DEFAULT_CHOICES,
        variant: false,
        gtexAverage: ["muscle"],
        precomputed: ["gain-0.2", "loss-0.5", "gain-0.5", "loss-0.2"],
        precomputedGenes: true,
        gencodeGenes: true,
        mappability: true,
        segdups: true,
      },
      prefix,
      "sans-serif",
    );
    expect(names(tracks)).toEqual([
      "Gencode v50 genes",
      "MANE v1.4 genes",
      "Genes used for precomputed SpliceAI1 scores",
      "SpliceAI1 precomputed: acceptor or donor loss ≥ 0.5",
      "SpliceAI1 precomputed: acceptor or donor gain ≥ 0.5",
      "SpliceAI1 precomputed: acceptor or donor loss ≥ 0.2",
      "SpliceAI1 precomputed: acceptor or donor gain ≥ 0.2",
      "GTEx muscle, average per sample",
      "100-mer mappability",
      "Segmental duplications",
    ]);
    const urls = JSON.stringify(tracks).match(/https?:\/\/[^"]+/g) ?? [];
    expect(urls).toHaveLength(20);
    const [source] = connectSources(THIRD_PARTY_ENDPOINTS).filter((one) =>
      one.includes("storage"),
    );
    for (const url of urls) expect(url.startsWith(source)).toBe(true);
  });

  test("each added file track is of the type and format igv.js reads its file with", () => {
    const tracks = genomeTracks(
      { ...SCORES, spliceai2: null, spliceai: null, pangolin: null },
      {
        ...DEFAULT_CHOICES,
        variant: false,
        maneGenes: false,
        precomputed: ["loss-0.2"],
        precomputedGenes: true,
        gencodeGenes: true,
        mappability: true,
        segdups: true,
      },
      THIRD_PARTY_ENDPOINTS.tracks,
      "sans-serif",
    ) as unknown as { type: string; format: string; url: string }[];
    expect(
      tracks.map((track) => [
        track.type,
        track.format,
        track.url.split("/").pop(),
      ]),
    ).toEqual([
      ["annotation", "refgene", "gencode.v50.GRCh38.sorted.txt.gz"],
      ["annotation", "bed", "gencode_v24_annotations.grch38.bed.gz"],
      [
        "junction",
        "bed",
        "spliceai_scores.raw.snps_and_indels.hg38.filtered.sorted.score_0.2.splice_loss.bed.gz",
      ],
      [
        "wig",
        "bigwig",
        "GRCh38_no_alt_analysis_set_GCA_000001405.15-k100_m2.bw",
      ],
      ["annotation", "gtf", "segdups.gtf.gz"],
    ]);
  });

  test("a GTEx track is coverage with the standard junction track over it", () => {
    const tracks = genomeTracks(
      SCORES,
      { ...DEFAULT_CHOICES, gtexAverage: ["muscle"] },
      THIRD_PARTY_ENDPOINTS.tracks,
      "sans-serif",
    ) as unknown as {
      type: string;
      tracks?: { type: string; url: string }[];
    }[];
    const gtex = tracks[tracks.length - 1];
    expect(gtex.type).toBe("merged");
    expect(
      gtex.tracks?.map((one) => [one.type, one.url.split("/").pop()]),
    ).toEqual([
      ["wig", "GTEX_muscle.803_samples.normalized.bigWig"],
      ["junction", "GTEX_muscle.803_samples.normalized.junctions.bed.gz"],
    ]);
  });
});

describe("the view of a position with no alleles", () => {
  const POSITION: PositionScores = {
    kind: "position",
    asked: { chrom: "8", pos: 5000 },
    distance: 500,
    spliceai: {
      chrom: "8",
      pos: 5000,
      transcripts: [],
      positionsOf: { transcriptId: "ENST09999990001.1", strand: "-" },
      positions: [
        { pos: 4850, acceptor: 0, donor: 0.9 },
        { pos: 4998, acceptor: 0.8, donor: 0 },
      ],
    },
    pangolin: {
      chrom: "8",
      pos: 5000,
      transcripts: [],
      positionsOf: { transcriptId: "ENST09999990001.1", strand: "-" },
      positions: [{ pos: 5300, score: 0.2 }],
    },
  };

  test("has a mark at the one base and SpliceAI1's reference panel, and no panel of a change", () => {
    const tracks = genomeTracks(POSITION, DEFAULT_CHOICES, null, "sans-serif");
    expect(names(tracks)).toEqual(["Ref. position", "SpliceAI1 REF"]);
    expect(tracks[0]).toMatchObject({
      features: [{ chr: "chr8", start: 4999, end: 5000 }],
    });
    expect(tracks[1]).toMatchObject({
      mode: "reference",
      strand: "-",
      cutOffs: [0.2, 0.5, 0.8],
    });
  });

  test("gives the reference panel each position's acceptor and donor score with the reference sequence", () => {
    expect(spliceAiReferenceMarks(POSITION.spliceai?.positions ?? [])).toEqual([
      { pos: 4850, letter: "A", ref: 0, alt: 0 },
      { pos: 4850, letter: "D", ref: 0.9, alt: 0.9 },
      { pos: 4998, letter: "A", ref: 0.8, alt: 0.8 },
      { pos: 4998, letter: "D", ref: 0, alt: 0 },
    ]);
  });

  test.each([
    ["gave no answer", null],
    [
      "states no position",
      {
        chrom: "8",
        pos: 5000,
        transcripts: [],
        positionsOf: null,
        positions: [],
      },
    ],
  ])("is the mark alone where SpliceAI1 %s", (_, spliceai) => {
    expect(
      names(
        genomeTracks(
          { ...POSITION, spliceai },
          DEFAULT_CHOICES,
          null,
          "sans-serif",
        ),
      ),
    ).toEqual(["Ref. position"]);
  });

  test("opens over the positions either service scored, with a margin", () => {
    expect(openingLocus(POSITION)).toEqual({
      locus: { chrom: "chr8", start: 4800, end: 5350 },
      outside: [],
    });
  });

  test("keeps the chosen file tracks under the panels", () => {
    const tracks = genomeTracks(
      POSITION,
      DEFAULT_CHOICES,
      "https://tracks.test/o/",
      "sans-serif",
    );
    expect(names(tracks)).toEqual([
      "Ref. position",
      "SpliceAI1 REF",
      "MANE v1.4 genes",
    ]);
  });
});

describe("the options igv.js is created with", () => {
  test("read the reference from the app's own routes and keep igv.js's look-ups outside the app off", () => {
    const options = genomeViewOptions(
      { chrom: "chr8", start: 4800, end: 5116 },
      [],
    );
    expect(options.locus).toBe("chr8:4800-5116");
    expect(options.loadDefaultGenomes).toBe(false);
    expect(options.search).toBe(false);
    expect(JSON.stringify(options.reference)).not.toContain("http");
  });
});
