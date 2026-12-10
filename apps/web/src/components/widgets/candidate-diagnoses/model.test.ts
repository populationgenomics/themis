import { describe, expect, test } from "bun:test";
import {
  create,
  type DescEnum,
  type MessageInitShape,
} from "@bufbuild/protobuf";
import {
  CandidateDiagnoses_Gap_Block as Block,
  CandidateDiagnoses_MemberCall_Zygosity as CallZygosity,
  CandidateDiagnoses_CandidateDiagnosis_InheritanceSchema,
  CandidateDiagnoses_CandidateDiagnosis_PhaseSchema,
  CandidateDiagnoses_CandidateDiagnosisSchema,
  CandidateDiagnoses_ClinVarSchema,
  CandidateDiagnoses_EntrySchema,
  CandidateDiagnoses_Gap_BlockSchema,
  CandidateDiagnoses_GeneFactsSchema,
  CandidateDiagnoses_MemberCall_ZygositySchema,
  CandidateDiagnoses_MemberCallSchema,
  CandidateDiagnoses_OutcomeSchema,
  CandidateDiagnoses_PanelEntry_ConfidenceSchema,
  CandidateDiagnoses_PopulationSchema,
  CandidateDiagnoses_PredictorScore_PredictorSchema,
  CandidateDiagnoses_StrengthSchema,
  CandidateDiagnoses_Variant_DisomySchema,
  CandidateDiagnoses_Variant_OriginSchema,
  CandidateDiagnoses_Variant_ParentOfOriginSchema,
  CandidateDiagnoses_Variant_ZygositySchema,
  CandidateDiagnoses_VariantFactsSchema,
  CandidateDiagnoses_VariantSchema,
  CandidateDiagnoses_VerdictSchema,
  CandidateDiagnoses_PanelEntry_Confidence as Confidence,
  CandidateDiagnoses_Variant_Disomy as Disomy,
  CandidateDiagnoses_CandidateDiagnosis_Inheritance as Inheritance,
  CandidateDiagnoses_Variant_Origin as Origin,
  CandidateDiagnoses_Outcome as Outcome,
  CandidateDiagnoses_Variant_ParentOfOrigin as ParentOfOrigin,
  CandidateDiagnoses_CandidateDiagnosis_Phase as Phase,
  CandidateDiagnoses_PredictorScore_Predictor as Predictor,
  CandidateDiagnoses_Strength as Strength,
  CandidateDiagnoses_Verdict as Verdict,
  CandidateDiagnoses_Variant_Zygosity as Zygosity,
} from "@/models/widgets";
import {
  alleleBalance,
  alleleText,
  ancestryGroupName,
  basesLength,
  callFileName,
  clinvarUrl,
  countOverNumber,
  curationsInOrder,
  cutParts,
  disomyWords,
  evidenceHoldings,
  frequencyText,
  fullAllele,
  gapReason,
  geneName,
  gnomadUrl,
  grouped,
  hasGnomadEntry,
  hgvsName,
  hgvsText,
  initialPointsWords,
  leadingEntry,
  plural,
  populationLines,
  structuralSpan,
  variantFormats,
  variantName,
  withoutAccession,
} from "./model";
import {
  blockWords,
  callWord,
  callZygosityWord,
  confidenceWord,
  disomyWord,
  inheritanceWord,
  originWord,
  outcomeWord,
  parentOfOriginWord,
  phaseWord,
  predictorWord,
  strengthWord,
  verdictWord,
  zygosityWord,
} from "./words";

// What the widget reads off a list's payload: the word for each member of the record's
// vocabularies, the arithmetic it does where it shows the result, the order and the folding of rows
// by a field the record states, the print of a position, an allele and a structural variant's span,
// and the links to a variant's pages.

interface Vocabulary {
  name: string;
  schema: DescEnum;
  wordOf: (value: number) => string;
  /** The word a curator reads for each member that states a value. */
  words: [number, string][];
}

const VOCABULARIES: Vocabulary[] = [
  {
    name: "zygosity",
    schema: CandidateDiagnoses_Variant_ZygositySchema,
    wordOf: zygosityWord,
    words: [
      [Zygosity.HETEROZYGOUS, "het"],
      [Zygosity.HOMOZYGOUS, "hom"],
      [Zygosity.HEMIZYGOUS, "hemi"],
      [Zygosity.UNKNOWN, "zygosity unknown"],
      [Zygosity.HOMOPLASMIC, "homoplasmic"],
      [Zygosity.HETEROPLASMIC, "heteroplasmic"],
    ],
  },
  {
    name: "zygosity of a call",
    schema: CandidateDiagnoses_MemberCall_ZygositySchema,
    wordOf: callZygosityWord,
    words: [
      [CallZygosity.HOM_REF, "hom ref"],
      [CallZygosity.HET, "heterozygous"],
      [CallZygosity.HOM_ALT, "this allele only"],
    ],
  },
  {
    name: "origin",
    schema: CandidateDiagnoses_Variant_OriginSchema,
    wordOf: originWord,
    words: [
      [Origin.DE_NOVO, "de novo"],
      [Origin.MATERNAL, "maternal"],
      [Origin.PATERNAL, "paternal"],
      [Origin.BIPARENTAL, "biparental"],
      [Origin.INHERITED, "inherited"],
      [Origin.UNKNOWN, "origin unknown"],
    ],
  },
  {
    name: "parent of origin",
    schema: CandidateDiagnoses_Variant_ParentOfOriginSchema,
    wordOf: parentOfOriginWord,
    words: [
      [ParentOfOrigin.PATERNAL, "paternal origin"],
      [ParentOfOrigin.MATERNAL, "maternal origin"],
    ],
  },
  {
    name: "kind of disomy",
    schema: CandidateDiagnoses_Variant_DisomySchema,
    wordOf: disomyWord,
    words: [
      [Disomy.ISODISOMY, "isodisomy"],
      [Disomy.HETERODISOMY, "heterodisomy"],
      [Disomy.MIXED, "mixed iso- and heterodisomy"],
    ],
  },
  {
    name: "phase",
    schema: CandidateDiagnoses_CandidateDiagnosis_PhaseSchema,
    wordOf: phaseWord,
    words: [
      [Phase.TRANS, "trans"],
      [Phase.CIS, "cis"],
      [Phase.UNKNOWN, "unknown"],
    ],
  },
  {
    name: "predictor",
    schema: CandidateDiagnoses_PredictorScore_PredictorSchema,
    wordOf: predictorWord,
    words: [
      [Predictor.REVEL, "REVEL"],
      [Predictor.ALPHAMISSENSE, "AlphaMissense"],
      [Predictor.ALPHAMISSENSE_ISOFORM, "AlphaMissense (isoform prediction)"],
      [Predictor.ALPHAMISSENSE_MAX, "AlphaMissense (max over transcripts)"],
      [Predictor.SPLICEAI_MAX, "SpliceAI2 (max Δ)"],
    ],
  },
  {
    name: "confidence level",
    schema: CandidateDiagnoses_PanelEntry_ConfidenceSchema,
    wordOf: confidenceWord,
    words: [
      [Confidence.GREEN, "Green"],
      [Confidence.AMBER, "Amber"],
      [Confidence.RED, "Red"],
      [Confidence.NO_LIST, "No list"],
    ],
  },
  {
    name: "mode of inheritance",
    schema: CandidateDiagnoses_CandidateDiagnosis_InheritanceSchema,
    wordOf: inheritanceWord,
    words: [
      [Inheritance.AUTOSOMAL_DOMINANT, "autosomal dominant"],
      [Inheritance.AUTOSOMAL_RECESSIVE, "autosomal recessive"],
      [Inheritance.X_LINKED_DOMINANT, "X-linked dominant"],
      [Inheritance.X_LINKED_RECESSIVE, "X-linked recessive"],
      [Inheritance.MITOCHONDRIAL, "mitochondrial"],
      [Inheritance.IMPRINTED, "imprinted"],
    ],
  },
  {
    name: "outcome",
    schema: CandidateDiagnoses_OutcomeSchema,
    wordOf: outcomeWord,
    words: [
      [Outcome.STRONG_CANDIDATE, "Strong candidate"],
      [Outcome.POSSIBLE_CANDIDATE, "Possible candidate"],
      [Outcome.NO_STRONG_CANDIDATE, "No strong candidate"],
    ],
  },
  {
    name: "strength",
    schema: CandidateDiagnoses_StrengthSchema,
    wordOf: strengthWord,
    words: [
      [Strength.STRONG, "strong"],
      [Strength.MODERATE, "moderate"],
      [Strength.WEAK, "weak"],
    ],
  },
  {
    name: "verdict",
    schema: CandidateDiagnoses_VerdictSchema,
    wordOf: verdictWord,
    words: [
      [Verdict.VIABLE, "Viable"],
      [Verdict.FOLLOW_UP, "Follow up"],
      [Verdict.NOT_VIABLE, "Not viable"],
    ],
  },
];

describe.each(
  VOCABULARIES.map((vocabulary) => [vocabulary.name, vocabulary] as const),
)("a %s", (name, { schema, wordOf, words }) => {
  test.each(words)("of member %d reads as %s", (member, text) => {
    expect(wordOf(member)).toBe(text);
  });

  test("has a word for every member the schema declares", () => {
    // 0 is the member that states no value.
    const declared = schema.values
      .map((member) => member.number)
      .filter((number) => number !== 0);
    expect(words.map(([member]) => member).sort()).toEqual(declared.sort());
  });

  test("the record does not state has no word, and asking for one raises", () => {
    expect(() => wordOf(0)).toThrow(`${name} numbered 0`);
  });

  test("this build has no member for has no word, and asking for one raises", () => {
    const beyond = Math.max(...schema.values.map((member) => member.number));
    expect(() => wordOf(beyond + 1)).toThrow(`${name} numbered ${beyond + 1}`);
  });
});

describe("a block of facts", () => {
  test.each([
    [Block.CALLS, "Calls"],
    [Block.ANNOTATION, "Annotation"],
    [Block.POPULATION, "Population"],
    [Block.SCORES, "Predictor scores"],
    [Block.CLINVAR, "ClinVar"],
    [Block.VALIDITY, "Gene-disease validity"],
    [Block.PANELS, "PanelApp Australia panels"],
    [Block.TRANSCRIPT_MAP, "Gene view"],
  ])("of member %d is named %s", (block, name) => {
    expect(blockWords(block).name).toBe(name);
  });

  test("has a sentence for its absence, for every block the schema declares", () => {
    // 0 is the member that names no block.
    const sentences = CandidateDiagnoses_Gap_BlockSchema.values
      .filter((member) => member.number !== 0)
      .map((member) => blockWords(member.number).absent);
    expect(
      sentences.every((sentence) => sentence.startsWith("The record")),
    ).toBe(true);
  });

  test.each([0, 12])(
    "numbered %d, which names no block of this build, has no words, and asking for them raises",
    (number) => {
      expect(() => blockWords(number as Block)).toThrow(
        `block numbered ${number}`,
      );
    },
  );

  test("that the builder could not fill gives the reason of its own line", () => {
    const { gaps } = create(CandidateDiagnoses_VariantFactsSchema, {
      gaps: [
        { block: Block.CALLS, reason: "The tables hold no row." },
        { block: Block.CLINVAR, reason: "The tables were made without it." },
      ],
    });
    expect(gapReason(gaps, Block.CLINVAR)).toBe(
      "The tables were made without it.",
    );
    expect(gapReason(gaps, Block.POPULATION)).toBeUndefined();
  });
});

describe("a count with its noun", () => {
  test.each([
    [0, "0 entries"],
    [1, "1 entry"],
    [2, "2 entries"],
    [1200, "1,200 entries"],
  ])("of %d reads %s", (count, text) => {
    expect(plural(count, "entry", "entries")).toBe(text);
  });

  test("takes a count too large for a number", () => {
    expect(plural(BigInt(1), "allele", "alleles")).toBe("1 allele");
    expect(plural(BigInt(9421), "allele", "alleles")).toBe("9,421 alleles");
  });
});

describe("an allele in its line", () => {
  test("is drawn whole up to twenty letters, a symbolic allele among them", () => {
    for (const allele of ["A", "CAG", "<DEL>", "ACGT".repeat(5)]) {
      expect(alleleText(allele)).toEqual({ shown: allele, cut: false });
    }
  });

  test.each([21, 300, 5000])("of %d bases is cut to its two ends", (length) => {
    const allele = `ACCGGTTA${"N".repeat(length - 12)}TGCA`;
    expect(alleleText(allele)).toEqual({ shown: "ACCGGTTA…TGCA", cut: true });
  });
});

describe("an HGVS expression in its line", () => {
  test("is drawn whole up to two hundred characters", () => {
    const expression = `c.100_101ins${"ACGT".repeat(47)}`;
    expect(expression).toHaveLength(200);
    expect(hgvsText(expression)).toEqual({ shown: expression, cut: false });
  });

  test("of 201 characters is cut to its first sixty and its last twenty", () => {
    const expression = `c.100_101ins${"A".repeat(48)}${"C".repeat(121)}${"G".repeat(16)}TTTT`;
    expect(expression).toHaveLength(201);
    expect(hgvsText(expression)).toEqual({
      shown: `c.100_101ins${"A".repeat(48)}…${"G".repeat(16)}TTTT`,
      cut: true,
    });
  });
});

describe("what a variant's line cuts", () => {
  test("is nothing for a variant with a short name and short alleles", () => {
    expect(
      cutParts(
        create(CandidateDiagnoses_VariantSchema, {
          ref: "AC",
          alt: "A",
          facts: { annotation: { hgvsC: "NM_000000.0:c.412del" } },
        }),
      ),
    ).toEqual([]);
  });

  test("is each long expression without its accession and each long allele, with the unit of its length", () => {
    const inserted = "ACGT".repeat(60);
    expect(
      cutParts(
        create(CandidateDiagnoses_VariantSchema, {
          ref: "A",
          alt: `A${inserted}`,
          facts: {
            annotation: {
              hgvsC: `NM_000000.0:c.100_101ins${inserted}`,
              hgvsP: "NP_000000.0:p.(Gln34_Arg35ins80)",
            },
          },
        }),
      ),
    ).toEqual([
      {
        title: "HGVS c.",
        whole: `c.100_101ins${inserted}`,
        unit: "characters",
      },
      { title: "Alternate allele", whole: `A${inserted}`, unit: "bp" },
    ]);
  });
});

describe("an allele in full", () => {
  test("is drawn whole up to ten thousand letters", () => {
    const allele = `A${"C".repeat(9_998)}T`;
    expect(fullAllele(allele)).toEqual({ head: allele, omitted: 0, tail: "" });
  });

  test("above that is its first and last five thousand letters and a count of the rest", () => {
    const allele = `${"A".repeat(5_000)}${"N".repeat(990_000)}${"T".repeat(5_000)}`;
    expect(fullAllele(allele)).toEqual({
      head: "A".repeat(5_000),
      omitted: 990_000,
      tail: "T".repeat(5_000),
    });
  });

  test("leaves out one letter of an allele one letter over", () => {
    const { head, omitted, tail } = fullAllele("G".repeat(10_001));
    expect([head.length, omitted, tail.length]).toEqual([5_000, 1, 5_000]);
  });
});

describe("a length in bases", () => {
  test.each([
    [1, "1 bp"],
    [850, "850 bp"],
    [999, "999 bp"],
    [1000, "1 kb"],
    [5300, "5.3 kb"],
    [48_600, "48.6 kb"],
    [999_499, "999 kb"],
    [999_500, "1 Mb"],
    [1_250_000, "1.25 Mb"],
    [155_000_000, "155 Mb"],
  ])("of %d prints as %s", (bases, printed) => {
    expect(basesLength(bases)).toBe(printed);
  });
});

describe("a structural variant's span", () => {
  function variant(pos: number, alt: string, end: number) {
    return create(CandidateDiagnoses_VariantSchema, {
      pos,
      ref: "T",
      alt,
      end,
    });
  }

  // The row of a call file has at its position the base before a structural variant.
  test.each([
    ["<DEL>", 100, 150, "50 bp"],
    ["<DUP>", 2_004_500, 2_009_800, "5.3 kb"],
    ["<INV>", 7_000, 7_999, "999 bp"],
  ])(
    "of a %s is its end, and the bases after its position up to its end",
    (alt, pos, end, length) => {
      expect(structuralSpan(variant(pos, alt, end))).toEqual({ end, length });
    },
  );

  test("of a uniparental disomy is its end, and the bases from its position to its end, both included", () => {
    expect(structuralSpan(variant(1, "<UPD>", 1_000))).toEqual({
      end: 1_000,
      length: "1 kb",
    });
  });

  test("has no length where a structural variant's end is its position", () => {
    expect(structuralSpan(variant(100, "<INV>", 100))).toEqual({
      end: 100,
      length: undefined,
    });
  });

  test("is not stated by a variant written in bases", () => {
    expect(structuralSpan(variant(100, "TG", 0))).toBeUndefined();
  });
});

test("a position is printed with its thousands grouped", () => {
  expect(grouped(950)).toBe("950");
  expect(grouped(2_004_500)).toBe("2,004,500");
  expect(grouped(248_956_422)).toBe("248,956,422");
});

describe("what a uniparental disomy says in the place of a zygosity and an origin", () => {
  test("is its parent of origin and its kind", () => {
    const variant = create(CandidateDiagnoses_VariantSchema, {
      alt: "<UPD>",
      parentOfOrigin: ParentOfOrigin.PATERNAL,
      disomy: Disomy.ISODISOMY,
    });
    expect(disomyWords(variant)).toEqual(["paternal origin", "isodisomy"]);
  });

  test("is its parent of origin alone where it states no kind", () => {
    const variant = create(CandidateDiagnoses_VariantSchema, {
      alt: "<UPD>",
      parentOfOrigin: ParentOfOrigin.MATERNAL,
    });
    expect(disomyWords(variant)).toEqual(["maternal origin"]);
  });
});

describe("an HGVS expression", () => {
  test.each([
    ["NM_000000.0:c.100A>G", "c.100A>G"],
    ["NP_000000.0:p.(Gly34Asp)", "p.(Gly34Asp)"],
    ["NC_000005.10:g.50000000G>A", "g.50000000G>A"],
    ["c.412del", "c.412del"],
    ["", ""],
  ])("%s is drawn on a variant's line as %s", (stated, drawn) => {
    expect(withoutAccession(stated)).toBe(drawn);
  });
});

describe("a variant's name", () => {
  const ROW = { chrom: "chr6", pos: 60_000_060, ref: "AC", alt: "A" };
  const annotated = (annotation: { hgvsC?: string; hgvsP?: string }) =>
    create(CandidateDiagnoses_VariantSchema, { ...ROW, facts: { annotation } });

  test("is its HGVS c. and p. without their accessions where its facts annotate it", () => {
    const variant = annotated({
      hgvsC: "NM_000000.0:c.412del",
      hgvsP: "NP_000000.0:p.(Gln138Serfs*9)",
    });
    expect(hgvsName(variant)).toEqual({
      c: "c.412del",
      p: "p.(Gln138Serfs*9)",
    });
    expect(variantName(variant)).toBe("c.412del");
  });

  test("is its p. where the annotation states no c.", () => {
    expect(variantName(annotated({ hgvsP: "NP_000000.0:p.(Gln138Arg)" }))).toBe(
      "p.(Gln138Arg)",
    );
  });

  test.each([
    ["no facts", create(CandidateDiagnoses_VariantSchema, ROW)],
    [
      "facts with no annotation",
      create(CandidateDiagnoses_VariantSchema, { ...ROW, facts: {} }),
    ],
    ["an annotation that states neither", annotated({})],
  ])("is the row of the call file under %s", (_what, variant) => {
    expect(hgvsName(variant)).toBeUndefined();
    expect(variantName(variant)).toBe("chr6:60,000,060 AC>A");
  });

  test("of a symbolic allele states its end and leaves out its reference base", () => {
    expect(
      callFileName(
        create(CandidateDiagnoses_VariantSchema, {
          chrom: "chr8",
          pos: 80_012_000,
          ref: "G",
          alt: "<DEL>",
          end: 80_018_500,
        }),
      ),
    ).toBe("chr8:80,012,000 <DEL> to 80,018,500");
  });

  test("cuts a long allele to its two ends", () => {
    expect(
      callFileName(
        create(CandidateDiagnoses_VariantSchema, {
          chrom: "chr2",
          pos: 500,
          ref: "T",
          alt: `ACCGGTTA${"N".repeat(288)}TGCA`,
        }),
      ),
    ).toBe("chr2:500 T>ACCGGTTA…TGCA");
  });
});

describe("a call's allele balance", () => {
  const call = (reads: { depth?: number; altReads?: number }) =>
    create(CandidateDiagnoses_MemberCallSchema, reads);

  test.each([
    [38, 17, "0.45"],
    [48, 12, "0.25"],
    [19, 19, "1.00"],
    [41, 0, "0.00"],
  ])(
    "at depth %d with %d alternate reads is %s",
    (depth, altReads, balance) => {
      expect(alleleBalance(call({ depth, altReads }))).toBe(balance);
    },
  );

  test.each([
    ["no depth", { altReads: 4 }],
    ["no alternate reads", { depth: 30 }],
    ["a depth of 0", { depth: 0, altReads: 0 }],
  ])("is absent for a call with %s", (_what, reads) => {
    expect(alleleBalance(call(reads))).toBeUndefined();
  });
});

describe("an allele frequency", () => {
  test.each([
    [0.005837, "0.0058"],
    [0.0098, "0.0098"],
    [0.0000037, "3.7e-6"],
    [0.000019, "1.9e-5"],
    [0.0121, "0.012"],
    [0.5, "0.50"],
    [0, "0"],
  ])("of %d is written %s", (stated, written) => {
    expect(frequencyText(stated)).toBe(written);
  });
});

describe("an ancestry group", () => {
  test.each([
    ["afr", "African/African American"],
    ["ami", "Amish"],
    ["amr", "Admixed American"],
    ["asj", "Ashkenazi Jewish"],
    ["eas", "East Asian"],
    ["fin", "European (Finnish)"],
    ["mid", "Middle Eastern"],
    ["nfe", "European (non-Finnish)"],
    ["sas", "South Asian"],
    ["remaining", "Remaining"],
  ])("of gnomAD's code %s has gnomAD's name %s", (code, name) => {
    expect(ancestryGroupName(code)).toBe(name);
  });

  test.each(["Example group", "NFE", "nfe ", "oth", ""])(
    "labelled %p, which is none of the codes as gnomAD writes them, has no name",
    (label) => {
      expect(ancestryGroupName(label)).toBeUndefined();
    },
  );
});

describe("a count over an allele number", () => {
  test("is the share of the alleles counted that carry the allele", () => {
    expect(countOverNumber(BigInt(3), BigInt(1200))).toBe(0.0025);
  });

  test.each([
    ["no allele number", undefined],
    ["an allele number of 0", BigInt(0)],
  ])("is not worked out from %s", (_what, alleleNumber) => {
    expect(countOverNumber(BigInt(3), alleleNumber)).toBeUndefined();
  });
});

describe("a population block", () => {
  const population = (
    stated: MessageInitShape<typeof CandidateDiagnoses_PopulationSchema>,
  ) => create(CandidateDiagnoses_PopulationSchema, stated);

  test("holds a gnomAD entry where it holds the joint counts or a callset's", () => {
    expect(
      [
        population({ joint: { alleleCount: BigInt(0) } }),
        population({ exomes: { alleleCount: BigInt(0) } }),
        population({ genomes: { alleleCount: BigInt(0) } }),
        population({ source: { name: "variants" } }),
      ].map(hasGnomadEntry),
    ).toEqual([true, true, true, false]);
  });

  test("in lines names the joint counts, and each callset's count over its own allele number", () => {
    expect(
      populationLines(
        population({
          joint: {
            alleleCount: BigInt(5),
            homozygotes: BigInt(1),
            frequency: 0.0000041,
          },
          exomes: {
            alleleCount: BigInt(3),
            alleleNumber: BigInt(1_210_000),
            homozygotes: BigInt(1),
            hemizygotes: BigInt(2),
          },
          genomes: { alleleCount: BigInt(2), alleleNumber: BigInt(152_000) },
        }),
      ),
    ).toEqual([
      "Total: 5 alleles, frequency 4.1e-6, 1 homozygote",
      "Exomes: 3 of 1,210,000 alleles, 1 homozygote, 2 hemizygotes",
      "Genomes: 2 of 152,000 alleles",
    ]);
  });

  test("in lines says of a line that the record does not hold that it holds none, and draws no zero for it", () => {
    expect(
      populationLines(population({ exomes: { alleleCount: BigInt(3) } })),
    ).toEqual([
      "Total: the source states no total count",
      "Exomes: 3 alleles",
      "Genomes: the callset does not hold the allele",
    ]);
  });

  test("in lines is the one line that there is no entry for a block that holds no count", () => {
    expect(
      populationLines(population({ source: { name: "variants" } })),
    ).toEqual(["No gnomAD entry"]);
  });
});

describe("a predictor score", () => {
  test.each([
    ["2.0", "+2 initial points"],
    ["1.0", "+1 initial point"],
    ["0.5", "+0.5 initial points"],
    ["0.0", "0 initial points"],
    ["-1.0", "−1 initial point"],
    ["-2.5", "−2.5 initial points"],
  ])("with the points %s is said to give %s", (points, words) => {
    expect(initialPointsWords(points)).toBe(words);
  });

  test.each(["two or more", ""])(
    "with the points %p, which are no decimal number, raises",
    (points) => {
      expect(() => initialPointsWords(points)).toThrow("no decimal number");
    },
  );
});

describe("a diagnosis's gene", () => {
  const diagnosis = (hgncId: string, geneSymbol?: string) =>
    create(CandidateDiagnoses_CandidateDiagnosisSchema, {
      hgncId,
      geneFacts: geneSymbol === undefined ? undefined : { geneSymbol },
    });

  test("is named by the symbol the diagnosis's facts about it state", () => {
    expect(geneName(diagnosis("HGNC:11", "GENE1"))).toEqual({
      text: "GENE1",
      symbol: true,
    });
  });

  test.each([
    ["no facts about the gene", diagnosis("HGNC:11")],
    ["facts that state no symbol", diagnosis("HGNC:11", "")],
  ])("is named by its HGNC id where the record holds %s", (_what, of) => {
    expect(geneName(of)).toEqual({ text: "HGNC:11", symbol: false });
  });

  test("has no name where the diagnosis rests on no single gene", () => {
    expect(geneName(diagnosis(""))).toBeUndefined();
  });
});

describe("the leading entry", () => {
  const leading = (
    diagnoses: MessageInitShape<
      typeof CandidateDiagnoses_CandidateDiagnosisSchema
    >[],
  ) => leadingEntry(create(CandidateDiagnoses_EntrySchema, { diagnoses }));

  test("is worded by each diagnosis's gene and mode, a disease standing in for no gene", () => {
    expect(
      leading([
        {
          disease: "Example encephalopathy",
          inheritance: Inheritance.AUTOSOMAL_DOMINANT,
          hgncId: "HGNC:11",
          geneFacts: { geneSymbol: "GENE1" },
        },
        {
          disease: "Example imprinting disorder",
          inheritance: Inheritance.IMPRINTED,
        },
      ]),
    ).toEqual([
      {
        name: "GENE1",
        symbol: true,
        inheritance: "autosomal dominant",
      },
      {
        name: "Example imprinting disorder",
        symbol: false,
        inheritance: "imprinted",
      },
    ]);
  });

  test("words a diagnosis whose gene has an id and no symbol by its disease", () => {
    expect(
      leading([
        {
          disease: "Example encephalopathy",
          inheritance: Inheritance.AUTOSOMAL_DOMINANT,
          hgncId: "HGNC:11",
        },
      ]).map((diagnosis) => diagnosis.name),
    ).toEqual(["Example encephalopathy"]);
  });
});

describe("a call's words", () => {
  test.each([
    [{ zygosity: CallZygosity.HET, carries: true }, "heterozygous"],
    [{ zygosity: CallZygosity.HOM_ALT, carries: true }, "this allele only"],
    [{ zygosity: CallZygosity.HOM_REF, carries: false }, "hom ref"],
  ])(
    "are those of the zygosity that the call states: %o reads as %s",
    (call, words) => {
      expect(callWord(call)).toBe(words);
    },
  );

  test.each([
    [{ zygosity: CallZygosity.UNSPECIFIED, carries: true }, "carries it"],
    [
      { zygosity: CallZygosity.UNSPECIFIED, carries: false },
      "does not carry it",
    ],
    [{ zygosity: CallZygosity.UNSPECIFIED, carries: undefined }, "no call"],
  ])(
    "of a call that states no zygosity say whether the member carries the allele: %o reads as %s",
    (call, words) => {
      expect(callWord(call)).toBe(words);
    },
  );
});

describe("a gene's curations", () => {
  type Curation = {
    source: string;
    disease?: string;
    ontologyId?: string;
    inheritance?: string;
    statements: { classification: string }[];
  };
  const gene = (validity: Curation[]) =>
    create(CandidateDiagnoses_GeneFactsSchema, { validity });

  test("are ordered by source and then by the disease's label, and by no word of a classification", () => {
    expect(
      curationsInOrder(
        gene([
          {
            source: "GenCC",
            disease: "example syndrome B",
            statements: [{ classification: "Definitive" }],
          },
          {
            source: "GenCC",
            disease: "example syndrome A",
            statements: [{ classification: "Refuted Evidence" }],
          },
          {
            source: "ClinGen Gene Validity",
            disease: "example syndrome B",
            statements: [{ classification: "Limited" }],
          },
        ]).validity,
      ).map((curation) => [curation.source, curation.disease]),
    ).toEqual([
      ["ClinGen Gene Validity", "example syndrome B"],
      ["GenCC", "example syndrome A"],
      ["GenCC", "example syndrome B"],
    ]);
  });

  test("of one source and one label are ordered by the disease's id and then by the mode of inheritance", () => {
    expect(
      curationsInOrder(
        gene([
          {
            source: "GenCC",
            ontologyId: "MONDO:9999902",
            inheritance: "Autosomal dominant",
            statements: [{ classification: "Strong" }],
          },
          {
            source: "GenCC",
            ontologyId: "MONDO:9999901",
            inheritance: "Autosomal recessive",
            statements: [{ classification: "Limited" }],
          },
          {
            source: "GenCC",
            ontologyId: "MONDO:9999901",
            inheritance: "Autosomal dominant",
            statements: [{ classification: "Moderate" }],
          },
        ]).validity,
      ).map((curation) => [curation.ontologyId, curation.inheritance]),
    ).toEqual([
      ["MONDO:9999901", "Autosomal dominant"],
      ["MONDO:9999901", "Autosomal recessive"],
      ["MONDO:9999902", "Autosomal dominant"],
    ]);
  });

  test("that state the same source, disease and mode keep the record's order", () => {
    expect(
      curationsInOrder(
        gene([
          { source: "GenCC", statements: [{ classification: "Supportive" }] },
          { source: "GenCC", statements: [{ classification: "Definitive" }] },
        ]).validity,
      ).map((curation) => curation.statements[0].classification),
    ).toEqual(["Supportive", "Definitive"]);
  });
});

describe("the region a variant is copied as", () => {
  test.each([
    ["<DEL>", 1_000_000, 1_000_400, "chr8:1000001-1000400"],
    ["<DUP>", 1_000_000, 1_000_400, "chr8:1000001-1000400"],
    ["<UPD>", 1, 145_138_636, "chr8:1-145138636"],
  ] as const)("of a %s at %d to %d is %s", (alt, pos, end, region) => {
    const variant = create(CandidateDiagnoses_VariantSchema, {
      chrom: "chr8",
      pos,
      ref: "N",
      alt,
      end,
    });
    expect(
      variantFormats(variant).find((format) => format.label === "region")?.text,
    ).toBe(region);
  });

  test("is not offered for a variant written in bases", () => {
    const variant = create(CandidateDiagnoses_VariantSchema, {
      chrom: "chr8",
      pos: 1_000_000,
      ref: "G",
      alt: "A",
    });
    expect(variantFormats(variant).map((format) => format.label)).toEqual([
      "HGVS c.",
      "chrom-pos-ref-alt",
    ]);
  });
});

describe("the link to a variant's page", () => {
  test("in gnomAD names the variant by its row, without the chromosome's prefix, in gnomAD v4", () => {
    const variant = create(CandidateDiagnoses_VariantSchema, {
      chrom: "chr6",
      pos: 60_000_060,
      ref: "AC",
      alt: "A",
    });
    expect(gnomadUrl(variant)).toBe(
      "https://gnomad.broadinstitute.org/variant/6-60000060-AC-A?dataset=gnomad_r4",
    );
  });

  test("in gnomAD is absent for a variant on chrM, which gnomAD v4 does not hold", () => {
    const variant = create(CandidateDiagnoses_VariantSchema, {
      chrom: "chrM",
      pos: 3_243,
      ref: "A",
      alt: "G",
    });
    expect(gnomadUrl(variant)).toBeUndefined();
  });

  test("in gnomAD is absent for a symbolic allele", () => {
    const variant = create(CandidateDiagnoses_VariantSchema, {
      chrom: "chr8",
      pos: 80_012_000,
      ref: "G",
      alt: "<DEL>",
      end: 80_018_500,
    });
    expect(gnomadUrl(variant)).toBeUndefined();
  });

  test.each([
    ["VCV999999201", "999999201"],
    ["VCV999999201.3", "999999201"],
    ["VCV000999999201", "999999201"],
  ])("in ClinVar names the variation of the accession %s", (accession, id) => {
    expect(
      clinvarUrl(
        create(CandidateDiagnoses_ClinVarSchema, { variationId: accession }),
      ),
    ).toBe(`https://www.ncbi.nlm.nih.gov/clinvar/variation/${id}/`);
  });

  test("in ClinVar is absent where the record states no accession", () => {
    expect(
      clinvarUrl(create(CandidateDiagnoses_ClinVarSchema, { noRecord: true })),
    ).toBeUndefined();
  });
});

describe("what a variant's full evidence holds", () => {
  test("is one phrase for each list in it that is not empty, in the number it takes", () => {
    const facts = create(CandidateDiagnoses_VariantFactsSchema, {
      scores: [{ predictor: Predictor.REVEL, score: 0.9 }],
      population: {
        exomes: { byAncestry: [{ group: "afr" }, { group: "nfe" }] },
        genomes: { byAncestry: [{ group: "ami" }] },
      },
      clinvar: { conditions: ["Example syndrome", "not provided"] },
      gaps: [{ block: Block.CALLS, reason: "No row." }],
    });
    expect(evidenceHoldings(facts)).toEqual([
      "1 predictor score",
      "2 callsets by ancestry group",
      "2 ClinVar conditions",
      "1 gap",
    ]);
  });

  test("counts no callset that states no ancestry group", () => {
    const facts = create(CandidateDiagnoses_VariantFactsSchema, {
      population: {
        exomes: { byAncestry: [{ group: "afr" }] },
        genomes: { alleleCount: BigInt(2) },
      },
    });
    expect(evidenceHoldings(facts)).toEqual(["1 callset by ancestry group"]);
  });

  test("is nothing for a variant the record holds no facts about", () => {
    expect(evidenceHoldings(undefined)).toEqual([]);
  });
});
