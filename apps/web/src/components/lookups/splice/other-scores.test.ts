import { describe, expect, test } from "bun:test";
import fs from "node:fs";
import path from "node:path";
import type { OtherScores } from "./broad";
import {
  type Asked,
  type AskedSources,
  type GnomadScores,
  gnomadRequest,
  type MyvariantScores,
  myvariantUrl,
  otherScoresTable,
  readGnomad,
  readMyvariant,
} from "./other-scores";

// gnomAD's and myvariant.info's answers as the look-up reads them, against the answers the two
// gave for the Broad Institute's example variant (fixtures/splice-lookup) and against small
// bodies of the forms they answer in, and the table the three sources' answers fill.

const recorded = (file: string): unknown =>
  JSON.parse(
    fs.readFileSync(
      path.join(
        import.meta.dir,
        "../../../../fixtures/splice-lookup",
        `${file}.json`,
      ),
      "utf8",
    ),
  );

const EXAMPLE = { chrom: "8", pos: 140300616, ref: "T", alt: "G" };

/** gnomAD's answer about a variant it holds, with these predictors. */
const gnomadAnswer = (predictors: unknown): unknown => ({
  data: { variant: { in_silico_predictors: predictors } },
});

describe("the request to gnomAD", () => {
  test("is a POST to the endpoint that holds the variant as a variable, outside the query's text", () => {
    const { url, body } = gnomadRequest("https://gnomad.example/api", EXAMPLE);
    expect(url).toBe("https://gnomad.example/api");
    const { query, variables } = JSON.parse(body) as {
      query: string;
      variables: unknown;
    };
    expect(variables).toEqual({ variantId: "8-140300616-T-G" });
    expect(query).toContain("dataset: gnomad_r4");
    expect(query).not.toContain("140300616");
  });

  test("states an insertion as the page holds it, with no base taken off", () => {
    const { body } = gnomadRequest("https://gnomad.example/api", {
      chrom: "1",
      pos: 1042601,
      ref: "AG",
      alt: "AGAGAG",
    });
    expect((JSON.parse(body) as { variables: unknown }).variables).toEqual({
      variantId: "1-1042601-AG-AGAGAG",
    });
  });
});

describe("gnomAD's answer", () => {
  test("recorded for the example variant, which gnomAD does not hold, is an answer with no score", () => {
    expect(readGnomad(200, recorded("gnomad"))).toEqual({
      kind: "answer",
      answer: {},
    });
  });

  test("holds the five predictors the table shows, and none of the splice scores it states too", () => {
    expect(
      readGnomad(
        200,
        gnomadAnswer([
          { id: "cadd", value: "27.3" },
          { id: "phylop", value: "-1.25" },
          { id: "polyphen_max", value: "0.998" },
          { id: "revel_max", value: "0.812" },
          { id: "sift_max", value: "0.02" },
          { id: "spliceai_ds_max", value: "0.83" },
          { id: "pangolin_largest_ds", value: "0.85" },
        ]),
      ),
    ).toEqual({
      kind: "answer",
      answer: {
        cadd: 27.3,
        phylop: -1.25,
        polyphenMax: 0.998,
        revelMax: 0.812,
        siftMax: 0.02,
      },
    });
  });

  test("names REVEL `revel` in a dataset of GRCh37, which reads as the same score", () => {
    expect(
      readGnomad(200, gnomadAnswer([{ id: "revel", value: "0.644" }])),
    ).toEqual({ kind: "answer", answer: { revelMax: 0.644 } });
  });

  test.each([["n/a"], [""], [null], ["0.5 (damaging)"]])(
    "leaves out a predictor whose value %p is no number",
    (value) => {
      expect(
        readGnomad(
          200,
          gnomadAnswer([
            { id: "cadd", value },
            { id: "phylop", value: "6.428" },
          ]),
        ),
      ).toEqual({ kind: "answer", answer: { phylop: 6.428 } });
    },
  );

  test("about a variant with no predictors is an answer with no score", () => {
    expect(readGnomad(200, gnomadAnswer(null))).toEqual({
      kind: "answer",
      answer: {},
    });
  });

  test("about a variant with a field that failed is that error in gnomAD's words, and no answer without scores", () => {
    expect(
      readGnomad(200, {
        errors: [{ message: "Cannot return null for in_silico_predictors" }],
        data: { variant: { in_silico_predictors: null } },
      }),
    ).toEqual({
      kind: "error",
      message: "Cannot return null for in_silico_predictors",
    });
  });

  test("with another error than an unknown variant is that error in gnomAD's words", () => {
    expect(
      readGnomad(200, {
        errors: [{ message: "Rate limit exceeded" }],
        data: { variant: null },
      }),
    ).toEqual({ kind: "error", message: "Rate limit exceeded" });
  });

  test("that refuses the query under an error status is that error in gnomAD's words", () => {
    expect(
      readGnomad(400, {
        errors: [{ message: 'Unknown argument "variantid"' }],
      }),
    ).toEqual({ kind: "error", message: 'Unknown argument "variantid"' });
  });

  test("under an error status with no account of it is a failure with the status", () => {
    expect(readGnomad(503, undefined)).toEqual({ kind: "failed", status: 503 });
  });

  test("with an `error` text, as the offline replay answers an unrecorded request, is that error", () => {
    expect(readGnomad(404, { error: "no recording of this request" })).toEqual({
      kind: "error",
      message: "no recording of this request",
    });
  });

  test.each([
    ["no object", ["cadd", "27.3"]],
    ["an object without data", { variant: null }],
    ["data without a variant", { data: {} }],
    ["predictors that are no list", gnomadAnswer({ cadd: "27.3" })],
    ["a predictor without an id", gnomadAnswer([{ value: "27.3" }])],
    ["errors that are no list", { errors: "none", data: { variant: null } }],
  ])("of another form (%s) is unreadable as a whole", (_, body) => {
    expect(readGnomad(200, body)).toEqual({ kind: "unreadable" });
  });
});

describe("the request to myvariant.info", () => {
  test("names the variant by the id the Broad Institute's page writes, as one encoded path segment", () => {
    expect(myvariantUrl("https://myvariant.example/v1/variant/", EXAMPLE)).toBe(
      "https://myvariant.example/v1/variant/chr8%3Ag.140300616T%3EG?fields=dbnsfp&size=10&assembly=hg38",
    );
  });

  test("writes a deletion with its alleles as the page holds them", () => {
    expect(
      myvariantUrl("https://myvariant.example/v1/variant/", {
        chrom: "1",
        pos: 1042466,
        ref: "GGGC",
        alt: "G",
      }),
    ).toBe(
      "https://myvariant.example/v1/variant/chr1%3Ag.1042466GGGC%3EG?fields=dbnsfp&size=10&assembly=hg38",
    );
  });
});

describe("myvariant.info's answer", () => {
  test("recorded for the example variant holds its CADD score and none of the missense scores", () => {
    expect(readMyvariant(200, recorded("myvariant"))).toEqual({
      kind: "answer",
      answer: { cadd: 27.3 },
    });
  });

  test("holds the four scores the table shows, a list counting by its first entry", () => {
    expect(
      readMyvariant(200, {
        _id: "chr1:g.55039916G>A",
        dbnsfp: {
          revel: { score: [0.812, 0.644] },
          cadd: { phred: 25.3, raw_score: 4.1 },
          alphamissense: { score: [0.9731], pred: ["P"] },
          sift: { score: [0.02, 0.5] },
          phylop: { "100way_vertebrate": { score: 6.428 } },
        },
      }),
    ).toEqual({
      kind: "answer",
      answer: { revel: 0.812, cadd: 25.3, alphaMissense: 0.9731, sift: 0.02 },
    });
  });

  test.each([
    ["a text", { score: "tolerated" }],
    ["a list that starts with no score", { score: [null, 0.02] }],
    ["nothing", {}],
  ])("leaves out a score stated as %s", (_, sift) => {
    expect(
      readMyvariant(200, { dbnsfp: { sift, cadd: { phred: 25.3 } } }),
    ).toEqual({ kind: "answer", answer: { cadd: 25.3 } });
  });

  test("with the status 404, for a variant it has no record of, is an answer with no score", () => {
    expect(
      readMyvariant(404, { success: false, error: "ID not found" }),
    ).toEqual({ kind: "answer", answer: {} });
  });

  test("without dbNSFP's part is an answer with no score", () => {
    expect(readMyvariant(200, { _id: "chr8:g.140300616T>G" })).toEqual({
      kind: "answer",
      answer: {},
    });
  });

  test("under another error status with no account of it is a failure with the status", () => {
    expect(readMyvariant(500, undefined)).toEqual({
      kind: "failed",
      status: 500,
    });
  });

  test("under another error status with an `error` text is that error", () => {
    expect(readMyvariant(400, { error: "invalid assembly" })).toEqual({
      kind: "error",
      message: "invalid assembly",
    });
  });

  test.each([
    ["a list of records", [{ dbnsfp: { cadd: { phred: 25.3 } } }]],
    ["dbNSFP's part as a list", { dbnsfp: [{ cadd: { phred: 25.3 } }] }],
    ["no JSON", undefined],
  ])("of another form (%s) is unreadable as a whole", (_, body) => {
    expect(readMyvariant(200, body)).toEqual({ kind: "unreadable" });
  });
});

const answered = <T>(scores: T): Asked<T> => ({ state: "answered", scores });
const PENDING = { state: "pending" } as const;
const FAILED = { state: "failed" } as const;

/** The three sources, each answered with no score unless `over` says otherwise. */
const sources = (over: Partial<AskedSources> = {}): AskedSources => ({
  scoreLookup: answered<OtherScores>({ failedTables: [] }),
  gnomad: answered<GnomadScores>({}),
  myvariant: answered<MyvariantScores>({}),
  ...over,
});

describe("the table of other scores", () => {
  test("for the example variant's three answers has a row for AVI and one for CADD, and names the rest as missing", () => {
    const table = otherScoresTable(
      sources({
        scoreLookup: answered<OtherScores>({
          alphaGenomeAvi: { rawScore: 1.59, phredScore: 30.48 },
          failedTables: [],
        }),
        gnomad: answered<GnomadScores>({}),
        myvariant: answered<MyvariantScores>({ cadd: 27.3 }),
      }),
    );
    expect(table.rows).toEqual([
      {
        method: "alphaGenomeAvi",
        label: "AlphaGenome Variant Impact (AVI)",
        score: "30.48",
        detail: "(top 0.1% of all SNVs)",
        source: "scoreLookup",
        shade: 0,
      },
      {
        method: "cadd",
        label: "CADD",
        score: "27.3",
        detail: "",
        source: "myvariant",
        shade: 0,
      },
    ]);
    expect(table.missing).toEqual([
      "AlphaMissense",
      "PhyloP",
      "PolyPhen (max)",
      "PrimateAI-3D",
      "PromoterAI",
      "REVEL",
      "SIFT (max)",
    ]);
    expect(table.unavailable).toEqual(table.missing);
    expect(table.waiting).toEqual([]);
    expect(table.unanswered).toEqual([]);
    expect(table.failedTables).toEqual([]);
  });

  test("shows gnomAD's score where gnomAD and myvariant.info both hold one", () => {
    const { rows } = otherScoresTable(
      sources({
        gnomad: answered<GnomadScores>({
          cadd: 25.31,
          revelMax: 0.812,
          siftMax: 0.02,
        }),
        myvariant: answered<MyvariantScores>({
          cadd: 25.3,
          revel: 0.644,
          sift: 0.5,
        }),
      }),
    );
    expect(
      rows.map(({ label, score, source }) => [label, score, source]),
    ).toEqual([
      ["CADD", "25.31", "gnomad"],
      ["REVEL", "0.812", "gnomad"],
      ["SIFT (max)", "0.02", "gnomad"],
    ]);
  });

  test("shows the score look-up's AlphaMissense score as it arrived, ahead of myvariant.info's", () => {
    const { rows } = otherScoresTable(
      sources({
        scoreLookup: answered<OtherScores>({
          alphaMissense: { score: 0.97312 },
          failedTables: [],
        }),
        myvariant: answered<MyvariantScores>({ alphaMissense: 0.9731 }),
      }),
    );
    expect(
      rows.map(({ label, score, source }) => [label, score, source]),
    ).toEqual([["AlphaMissense", "0.97312", "scoreLookup"]]);
  });

  test("shows myvariant.info's score where the source ahead of it holds none", () => {
    const { rows } = otherScoresTable(
      sources({
        myvariant: answered<MyvariantScores>({
          alphaMissense: 0.97312,
          revel: 0.6444,
          sift: 0.5,
        }),
      }),
    );
    expect(
      rows.map(({ label, score, source }) => [label, score, source]),
    ).toEqual([
      ["AlphaMissense", "0.973", "myvariant"],
      ["REVEL", "0.644", "myvariant"],
      ["SIFT (max)", "0.5", "myvariant"],
    ]);
  });

  test("writes PrimateAI-3D's percentile beside its gene's threshold", () => {
    const { rows } = otherScoresTable(
      sources({
        scoreLookup: answered<OtherScores>({
          primateAi3d: { percentile: 0.8249, genePercentileThreshold: 0.791 },
          failedTables: [],
        }),
      }),
    );
    expect(rows).toEqual([
      {
        method: "primateAi3d",
        label: "PrimateAI-3D",
        score: "0.82",
        detail: "(gene-specific threshold: 0.79)",
        source: "scoreLookup",
        shade: 0,
      },
    ]);
  });

  test.each([
    [0.04, "0.04", 0],
    [0.0995, "0.10", 1],
    [-0.31, "-0.31", 1],
    [0.5, "0.50", 2],
    [-0.87, "-0.87", 2],
  ] as const)(
    "shades PromoterAI's score %p, shown as %p, in step %p",
    (score, shown, shade) => {
      const { rows } = otherScoresTable(
        sources({
          scoreLookup: answered<OtherScores>({
            promoterAi: { score },
            failedTables: [],
          }),
        }),
      );
      expect(rows.map((row) => [row.label, row.score, row.shade])).toEqual([
        ["PromoterAI", shown, shade],
      ]);
    },
  );

  test("holds a method back while the source ahead of the one with its score has not answered", () => {
    const table = otherScoresTable(
      sources({
        gnomad: PENDING,
        myvariant: answered<MyvariantScores>({ cadd: 27.3 }),
      }),
    );
    expect(table.rows).toEqual([]);
    expect(table.waiting).toEqual([
      "CADD",
      "PhyloP",
      "PolyPhen (max)",
      "REVEL",
      "SIFT (max)",
    ]);
    expect(table.missing).toEqual([
      "AlphaGenome Variant Impact (AVI)",
      "AlphaMissense",
      "PrimateAI-3D",
      "PromoterAI",
    ]);
  });

  test("shows a score at once where the first source of its method holds it, whatever the others do", () => {
    const table = otherScoresTable(
      sources({
        scoreLookup: PENDING,
        gnomad: answered<GnomadScores>({ cadd: 25.3 }),
        myvariant: PENDING,
      }),
    );
    expect(table.rows.map(({ label, source }) => [label, source])).toEqual([
      ["CADD", "gnomad"],
    ]);
    expect(table.waiting).toEqual([
      "AlphaGenome Variant Impact (AVI)",
      "AlphaMissense",
      "PrimateAI-3D",
      "PromoterAI",
      "REVEL",
      "SIFT (max)",
    ]);
    expect(table.missing).toEqual(["PhyloP", "PolyPhen (max)"]);
  });

  test("takes the next source's score where the first failed, and says what the failed one could have held", () => {
    const table = otherScoresTable(
      sources({
        gnomad: FAILED,
        myvariant: answered<MyvariantScores>({ cadd: 27.3 }),
      }),
    );
    expect(table.rows.map(({ label, source }) => [label, source])).toEqual([
      ["CADD", "myvariant"],
    ]);
    expect(table.waiting).toEqual([]);
    expect(table.unanswered).toEqual([
      {
        source: "gnomad",
        labels: ["PhyloP", "PolyPhen (max)", "REVEL", "SIFT (max)"],
      },
    ]);
  });

  test("names every failed source, in the sources' order, with the missing methods each could have held", () => {
    const table = otherScoresTable(
      sources({
        scoreLookup: FAILED,
        gnomad: answered<GnomadScores>({ cadd: 25.3, revelMax: 0.812 }),
        myvariant: FAILED,
      }),
    );
    expect(table.unanswered).toEqual([
      {
        source: "scoreLookup",
        labels: [
          "AlphaGenome Variant Impact (AVI)",
          "AlphaMissense",
          "PrimateAI-3D",
          "PromoterAI",
        ],
      },
      { source: "myvariant", labels: ["AlphaMissense", "SIFT (max)"] },
    ]);
  });

  test("a failed source that could have held nothing that is missing is named with no method", () => {
    const table = otherScoresTable(
      sources({
        scoreLookup: answered<OtherScores>({
          alphaMissense: { score: 0.97312 },
          failedTables: [],
        }),
        gnomad: answered<GnomadScores>({
          cadd: 25.3,
          revelMax: 0.812,
          siftMax: 0.02,
        }),
        myvariant: FAILED,
      }),
    );
    expect(table.unanswered).toEqual([{ source: "myvariant", labels: [] }]);
  });
  test("does not call a method unavailable whose table the score look-up could not query", () => {
    const table = otherScoresTable(
      sources({
        scoreLookup: answered<OtherScores>({
          alphaGenomeAvi: { rawScore: 1.59, phredScore: 30.48 },
          failedTables: [
            { table: "PrimateAI-3D and PromoterAI", message: "timed out" },
          ],
        }),
      }),
    );
    expect(table.failedTables).toEqual([
      {
        table: "PrimateAI-3D and PromoterAI",
        message: "timed out",
        labels: ["PrimateAI-3D", "PromoterAI"],
      },
    ]);
    expect(table.unavailable).toEqual([
      "AlphaMissense",
      "CADD",
      "PhyloP",
      "PolyPhen (max)",
      "REVEL",
      "SIFT (max)",
    ]);
  });

  test("a failed table whose method another source holds is named with no method", () => {
    const table = otherScoresTable(
      sources({
        scoreLookup: answered<OtherScores>({
          failedTables: [{ table: "AlphaMissense", message: "timed out" }],
        }),
        myvariant: answered<MyvariantScores>({ alphaMissense: 0.412 }),
      }),
    );
    expect(table.rows.map(({ method, source }) => [method, source])).toEqual([
      ["alphaMissense", "myvariant"],
    ]);
    expect(table.failedTables).toEqual([
      { table: "AlphaMissense", message: "timed out", labels: [] },
    ]);
  });

  test("a failed table under a name the page does not know may have held any method of the score look-up", () => {
    const table = otherScoresTable(
      sources({
        scoreLookup: answered<OtherScores>({
          failedTables: [{ table: "A new table", message: "timed out" }],
        }),
      }),
    );
    expect(table.failedTables[0].labels).toEqual([
      "AlphaGenome Variant Impact (AVI)",
      "AlphaMissense",
      "PrimateAI-3D",
      "PromoterAI",
    ]);
    expect(table.unavailable).toEqual([
      "CADD",
      "PhyloP",
      "PolyPhen (max)",
      "REVEL",
      "SIFT (max)",
    ]);
  });

  test("does not call a method unavailable that a failed source could have held", () => {
    const table = otherScoresTable(sources({ gnomad: FAILED }));
    expect(table.unavailable).toEqual([
      "AlphaGenome Variant Impact (AVI)",
      "AlphaMissense",
      "PrimateAI-3D",
      "PromoterAI",
    ]);
  });
});
