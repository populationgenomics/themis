import { describe, expect, test } from "bun:test";
import { create, type MessageInitShape } from "@bufbuild/protobuf";
import {
  GenomicSpanSchema,
  MolecularConsequence,
} from "@/gen/themis/evidence/models/evidence_pb";
import {
  TranscriptMap_ExonSchema,
  TranscriptMap_RunSchema,
} from "@/gen/themis/widgets/models/transcript_map_pb";
import { TranscriptMapSchema } from "@/models/widgets";
import {
  CONSEQUENCE,
  citationAt,
  type Lane,
  legendOf,
  toGeneGlyph,
} from "./adapter";

const DOC_ID = "11111111-1111-4111-8111-111111111111";

type Tracks = MessageInitShape<typeof TranscriptMapSchema>["tracks"];
type VariantInit = NonNullable<
  Extract<
    NonNullable<NonNullable<Tracks>[number]["content"]>,
    { case: "variants" }
  >["value"]["items"]
>[number];

/** A minus-strand transcript whose first exon lies wholly in the 5' UTR and last wholly in the 3' UTR,
 *  with the tracks given. c.1 is n.61, at g.2690; the stop's last base, c.183, is n.243, at g.2329. */
function payload(tracks: Tracks) {
  return create(TranscriptMapSchema, {
    transcript: {
      accession: "NM_900002.1",
      geneSymbol: "TSTREV",
      protein: "NP_900002.1",
      genomeBuild: "GRCh38",
      chromosomeAccession: "NC_000099.1",
      strand: -1,
      maneSelect: true,
      codingLength: 183,
      cdsStart: 61,
      exons: [
        {
          start: 1,
          end: 50,
          genomic: { start: BigInt(2901), end: BigInt(2950) },
          runs: [{ start: 1, genomicStart: BigInt(2901), length: 50 }],
        },
        {
          start: 51,
          end: 150,
          genomic: { start: BigInt(2601), end: BigInt(2700) },
          runs: [{ start: 51, genomicStart: BigInt(2601), length: 100 }],
        },
        {
          start: 151,
          end: 271,
          genomic: { start: BigInt(2301), end: BigInt(2420) },
          // n.191 (c.131) lies on the transcript alone, splitting the exon into two runs.
          runs: [
            { start: 151, genomicStart: BigInt(2381), length: 40 },
            { start: 192, genomicStart: BigInt(2301), length: 80 },
          ],
        },
        {
          start: 272,
          end: 331,
          genomic: { start: BigInt(2101), end: BigInt(2160) },
          runs: [{ start: 272, genomicStart: BigInt(2101), length: 60 }],
        },
      ],
    },
    tracks,
    provenance: [{ source: "test" }],
  });
}

/** The one lane a payload with a single variants track of `items` draws. */
function variantLane(
  items: VariantInit[],
): Extract<Lane, { kind: "variants" }> {
  const lane = toGeneGlyph(
    payload([
      {
        label: "Reported",
        content: {
          case: "variants",
          value: { spec: { method: "Named in the test" }, items },
        },
      },
    ]),
  ).lanes[0];
  if (lane?.kind !== "variants") throw new Error("no variants lane");
  return lane;
}

describe("the transcript", () => {
  test("lists the exons with a coding part apart from those wholly in a UTR, keeping their numbers", () => {
    const { transcript } = toGeneGlyph(payload([]));
    expect(transcript.exons.map((exon) => exon.number)).toEqual([2, 3]);
  });

  test("gives an exon wholly in the 5' UTR its genomic span", () => {
    const { transcript } = toGeneGlyph(payload([]));
    expect(transcript.utr5Exons).toEqual([
      {
        number: 1,
        chr: "NC_000099.1",
        genomicStart: 2901,
        genomicEnd: 2950,
      },
    ]);
  });

  test("gives an exon wholly in the 3' UTR its genomic span", () => {
    const { transcript } = toGeneGlyph(payload([]));
    expect(transcript.utr3Exons).toEqual([
      {
        number: 4,
        chr: "NC_000099.1",
        genomicStart: 2101,
        genomicEnd: 2160,
      },
    ]);
  });

  test("gives each exon its coding part's c. and genomic spans, alignment and UTR lengths", () => {
    const drawn = toGeneGlyph(payload([]));
    expect(drawn.transcript.exons[0]).toEqual({
      number: 2,
      cdsStart: 1,
      cdsEnd: 90,
      genomicStart: 2601,
      genomicEnd: 2690,
      chr: "NC_000099.1",
      blocks: [{ cdsStart: 1, genomicStart: 2601, length: 90 }],
      utr5Bp: 10,
      utr3Bp: 0,
    });
  });

  test("gives a coding exon's UTR its length on the chromosome, not its count of transcript bases", () => {
    const map = payload([]);
    const transcript = map.transcript;
    const last = transcript?.exons[2];
    if (transcript === undefined || last === undefined) {
      throw new Error("no exon 3");
    }
    // The 28 aligned bases after the stop, then a 20-base poly-A tail the chromosome lacks.
    last.end = 291;
    transcript.exons = transcript.exons.slice(0, 3);
    expect(toGeneGlyph(map).transcript.exons[1]?.utr3Bp).toBe(28);
  });

  test("gives no UTR to a coding exon holding neither c.1 nor the stop, where its span reaches past its runs", () => {
    const map = payload([]);
    const second = map.transcript?.exons[1];
    if (second === undefined) throw new Error("no exon 2");
    // Three bases the transcript lacks at the exon's 3' edge, below its run on the minus strand.
    second.genomic = create(GenomicSpanSchema, {
      start: BigInt(2598),
      end: BigInt(2700),
    });
    expect(toGeneGlyph(map).transcript.exons[0]).toMatchObject({
      utr5Bp: 10,
      utr3Bp: 0,
    });
  });

  test("on the plus strand gives a coding exon's 5' UTR the bases below its coding part, its 3' UTR those above", () => {
    const map = payload([]);
    if (map.transcript === undefined) throw new Error("no transcript");
    map.transcript.strand = 1;
    map.transcript.cdsStart = 31;
    map.transcript.codingLength = 60;
    map.transcript.exons = [
      create(TranscriptMap_ExonSchema, {
        start: 1,
        end: 100,
        genomic: { start: BigInt(1001), end: BigInt(1100) },
        runs: [{ start: 1, genomicStart: BigInt(1001), length: 100 }],
      }),
    ];
    expect(toGeneGlyph(map).transcript.exons[0]).toMatchObject({
      cdsStart: 1,
      cdsEnd: 60,
      genomicStart: 1031,
      genomicEnd: 1090,
      utr5Bp: 30,
      utr3Bp: 10,
    });
  });

  test("gives a coding part split by an alignment gap each of its runs, in transcript order", () => {
    const drawn = toGeneGlyph(payload([]));
    expect(drawn.transcript.exons[1]).toMatchObject({
      genomicStart: 2329,
      genomicEnd: 2420,
      blocks: [
        { cdsStart: 91, genomicStart: 2381, length: 40 },
        { cdsStart: 132, genomicStart: 2329, length: 52 },
      ],
    });
  });

  test("with exons out of transcript order fails to draw, naming the first out of place", () => {
    const map = payload([]);
    const transcript = map.transcript;
    if (transcript === undefined) throw new Error("no transcript");
    const [first, second, third, fourth] = transcript.exons;
    if (!first || !second || !third || !fourth) throw new Error("no exons");
    transcript.exons = [first, second, fourth, third];
    expect(() => toGeneGlyph(map)).toThrow("exon 3 starts at n.272, not n.151");
  });

  test("with an exon lying against the strand's direction fails to draw, naming it", () => {
    const map = payload([]);
    const fourth = map.transcript?.exons[3];
    if (fourth === undefined) throw new Error("no exon 4");
    // On the minus strand exon 4 lies below exon 3 (g.2301-2420); here it lies above it.
    fourth.genomic = create(GenomicSpanSchema, {
      start: BigInt(2501),
      end: BigInt(2560),
    });
    fourth.runs = [
      create(TranscriptMap_RunSchema, {
        start: 272,
        genomicStart: BigInt(2501),
        length: 60,
      }),
    ];
    expect(() => toGeneGlyph(map)).toThrow(
      "exon 4 does not lie past exon 3 along the chromosome",
    );
  });

  test("with an exon's runs out of transcript order fails to draw, naming the run", () => {
    const map = payload([]);
    const third = map.transcript?.exons[2];
    if (third === undefined) throw new Error("no exon 3");
    third.runs.reverse();
    expect(() => toGeneGlyph(map)).toThrow(
      "exon 3's run from n.151 overlaps or precedes the run before it",
    );
  });

  test("with a coding part wholly on bases the chromosome lacks fails to draw, naming the exon", () => {
    const map = payload([]);
    const second = map.transcript?.exons[1];
    if (second === undefined) throw new Error("no exon 2");
    // Only exon 2's 5' UTR, n.51-60, is aligned.
    second.runs = [
      create(TranscriptMap_RunSchema, {
        start: 51,
        genomicStart: BigInt(2691),
        length: 10,
      }),
    ];
    expect(() => toGeneGlyph(map)).toThrow(
      "exon 2's coding part lies wholly on bases the chromosome lacks",
    );
  });

  test("names the gene, accession, strand, CDS length and MANE status", () => {
    const {
      exons: _exons,
      utr5Exons: _utr5,
      utr3Exons: _utr3,
      ...rest
    } = toGeneGlyph(payload([])).transcript;
    expect(rest).toEqual({
      geneSymbol: "TSTREV",
      transcriptId: "NM_900002.1",
      isManeSelect: true,
      cdsLength: 183,
      strand: "-",
    });
  });
});

describe("a variant", () => {
  test("at a genomic span on a minus-strand transcript is drawn at its highest base, its 5' end", () => {
    const lane = variantLane([
      {
        label: "c.10del",
        position: {
          case: "genomic",
          value: { start: BigInt(2681), end: BigInt(2682) },
        },
        consequence: MolecularConsequence.FRAMESHIFT_VARIANT,
      },
    ]);
    expect(lane.variants[0]?.coord).toEqual({
      kind: "genomic",
      chr: "NC_000099.1",
      pos: 2682,
    });
  });

  test("has a tooltip of the payload's label and its consequence term, by its feature id", () => {
    const drawn = toGeneGlyph(
      payload([
        {
          label: "Reported",
          content: {
            case: "variants",
            value: {
              spec: { method: "Named in the test" },
              items: [
                {
                  label: "c.90+5G>A",
                  position: {
                    case: "genomic",
                    value: { start: BigInt(2596), end: BigInt(2596) },
                  },
                  consequence: MolecularConsequence.INTRON_VARIANT,
                },
              ],
            },
          },
        },
      ]),
    );
    const [variant] =
      drawn.lanes[0]?.kind === "variants" ? drawn.lanes[0].variants : [];
    expect(drawn.labels.get(variant?.id ?? "")).toBe(
      "c.90+5G>A, intron_variant",
    );
  });

  test("at a residue span is drawn at its first residue on the protein", () => {
    const lane = variantLane([
      {
        label: "p.Glu20_Lys22del",
        position: { case: "residues", value: { start: 20, end: 22 } },
        consequence: MolecularConsequence.INFRAME_DELETION,
      },
    ]);
    expect(lane.variants[0]?.coord).toEqual({ kind: "protein", aa: 20 });
  });

  test("whose term is one of gene-glyph's categories is coloured by that category and named with the SO term", () => {
    const lane = variantLane([
      {
        label: "c.91-1G>T",
        position: {
          case: "genomic",
          value: { start: BigInt(2421), end: BigInt(2421) },
        },
        consequence: MolecularConsequence.SPLICE_ACCEPTOR_VARIANT,
      },
    ]);
    expect(lane.variants[0]).toMatchObject({
      label: "c.91-1G>T, splice_acceptor_variant",
      category: "splice",
      consequence: "splice_acceptor_variant",
    });
  });

  test("with no consequence fails to draw, naming it", () => {
    expect(() =>
      variantLane([
        {
          label: "p.Glu20Asp",
          position: { case: "residues", value: { start: 20, end: 20 } },
        },
      ]),
    ).toThrow("p.Glu20Asp has no consequence");
  });
});

describe("a click on a drawn variant", () => {
  const drawn = toGeneGlyph(
    payload([
      {
        label: "Reported",
        content: {
          case: "variants",
          value: {
            spec: { method: "Named in the test" },
            items: [
              {
                label: "p.Glu20Asp",
                position: { case: "residues", value: { start: 20, end: 20 } },
                consequence: MolecularConsequence.MISSENSE_VARIANT,
              },
              {
                label: "p.Arg30His",
                position: { case: "residues", value: { start: 30, end: 30 } },
                consequence: MolecularConsequence.MISSENSE_VARIANT,
                citation: { docId: DOC_ID, quote: "a recurrent change" },
              },
              {
                label: "p.Lys40Asn",
                position: { case: "residues", value: { start: 40, end: 40 } },
                consequence: MolecularConsequence.MISSENSE_VARIANT,
                citation: { docId: DOC_ID },
              },
            ],
          },
        },
      },
    ]),
  );
  const ids = (() => {
    const lane = drawn.lanes[0];
    if (lane?.kind !== "variants") throw new Error("no variants lane");
    return lane.variants.map((variant) => variant.id ?? "");
  })();

  test("reveals nothing when the variant cites nothing", () => {
    expect(citationAt(drawn, ids[0] ?? "")).toBeUndefined();
  });

  test("reveals the quote within the paper when it cites a passage", () => {
    expect(citationAt(drawn, ids[1] ?? "")).toEqual({
      kind: "quote",
      docId: DOC_ID,
      quote: "a recurrent change",
    });
  });

  test("reveals the paper when it cites the paper as a whole", () => {
    expect(citationAt(drawn, ids[2] ?? "")).toEqual({
      kind: "paper",
      docId: DOC_ID,
    });
  });
});

test("a genomic region is a band on the transcript's chromosome at its span", () => {
  const drawn = toGeneGlyph(
    payload([
      {
        label: "Deleted in family 2",
        content: {
          case: "genomicRegions",
          value: {
            spec: { method: "Named in the test" },
            items: [
              {
                label: "Exons 2-3",
                span: { start: BigInt(2301), end: BigInt(2700) },
              },
            ],
          },
        },
      },
    ]),
  );
  expect(drawn.lanes[0]).toMatchObject({
    kind: "genomic-bands",
    label: "Deleted in family 2",
    chr: "NC_000099.1",
    bands: [{ start: 2301, end: 2700, label: "Exons 2-3" }],
  });
});

test("a protein region is a band at its residues", () => {
  const drawn = toGeneGlyph(
    payload([
      {
        label: "Hotspot",
        content: {
          case: "proteinRegions",
          value: {
            spec: { method: "Named in the test" },
            items: [{ label: "Residues 30-40", span: { start: 30, end: 40 } }],
          },
        },
      },
    ]),
  );
  expect(drawn.lanes[0]).toMatchObject({
    kind: "protein-bands",
    label: "Hotspot",
    bands: [{ start: 30, end: 40, label: "Residues 30-40" }],
  });
});

test("an empty track is kept as an empty lane", () => {
  const drawn = toGeneGlyph(
    payload([
      {
        label: "ClinVar pathogenic",
        content: {
          case: "variants",
          value: { spec: { method: "Named in the test" }, items: [] },
        },
      },
    ]),
  );
  expect(drawn.lanes).toMatchObject([
    { kind: "variants", label: "ClinVar pathogenic", variants: [] },
  ]);
});

test("the legend names each consequence term drawn once, in the order first drawn", () => {
  const drawn = toGeneGlyph(
    payload([
      {
        label: "Reported",
        content: {
          case: "variants",
          value: {
            spec: { method: "Named in the test" },
            items: [
              {
                label: "p.Glu20Asp",
                position: { case: "residues", value: { start: 20, end: 20 } },
                consequence: MolecularConsequence.MISSENSE_VARIANT,
              },
              {
                label: "c.91-3C>T",
                position: {
                  case: "genomic",
                  value: { start: BigInt(2423), end: BigInt(2423) },
                },
                consequence: MolecularConsequence.SPLICE_REGION_VARIANT,
              },
              {
                label: "p.Arg30His",
                position: { case: "residues", value: { start: 30, end: 30 } },
                consequence: MolecularConsequence.MISSENSE_VARIANT,
              },
              {
                label: "c.90+1G>A",
                position: {
                  case: "genomic",
                  value: { start: BigInt(2600), end: BigInt(2600) },
                },
                consequence: MolecularConsequence.SPLICE_DONOR_VARIANT,
              },
            ],
          },
        },
      },
    ]),
  );
  expect(legendOf(drawn.lanes).map((entry) => entry.term)).toEqual([
    "missense_variant",
    "splice_region_variant",
    "splice_donor_variant",
  ]);
});

/** The enum value name the proto gives a Sequence Ontology term: upper-cased, leading digits spelled out. */
function enumName(term: string): string {
  return term
    .replace("5_prime", "five_prime")
    .replace("3_prime", "three_prime")
    .toUpperCase();
}

const NAMED = Object.entries(CONSEQUENCE).map(
  ([value, { term }]) => [MolecularConsequence[Number(value)], term] as const,
);

test("every consequence value but unspecified has a term", () => {
  const values = Object.values(MolecularConsequence).filter(
    (v) => typeof v === "number" && v !== MolecularConsequence.UNSPECIFIED,
  );
  expect(NAMED).toHaveLength(values.length);
});

test.each(NAMED)(
  "the consequence %s keeps the term %s it is named after",
  (name, term) => {
    expect(enumName(term)).toBe(name ?? "");
  },
);

test("a lane carries the payload's account of how its track was made", () => {
  const [lane] = toGeneGlyph(
    payload([
      {
        label: "Deleted in family 2",
        content: {
          case: "genomicRegions",
          value: { spec: { method: "The paper's table 2" }, items: [] },
        },
      },
    ]),
  ).lanes;
  expect(lane?.method).toBe("The paper's table 2");
});

test("a track that does not say how it was made is refused", () => {
  expect(() =>
    toGeneGlyph(
      payload([
        {
          label: "Reported",
          content: { case: "variants", value: { items: [] } },
        },
      ]),
    ),
  ).toThrow("the track Reported does not say how it was made");
});
