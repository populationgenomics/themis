import { describe, expect, test } from "bun:test";
import { create, type MessageInitShape } from "@bufbuild/protobuf";
import {
  type PrecomputedStrandSchema,
  PredictSpliceAi2ResponseSchema,
} from "@/models/splice";
import { spliceai2Sites, spliceai2Table } from "./spliceai2";

// SpliceAI2's answer as the look-up's table and genome panel read it.

type StrandInit = MessageInitShape<typeof PrecomputedStrandSchema>;

const site = (deltaScore: number, distance: number) => ({
  deltaScore,
  distance,
  referenceScore: 0.5,
  alternateScore: 0.5,
});
/** A computed effect's three sites: the one given, and two that the variant does not change. */
const computed = (deltaScore: number, distance: number) => [
  site(deltaScore, distance),
  site(0, 0),
  site(0, -1),
];

const precomputed = (strands: StrandInit[], spliceai2Release = "9.9") =>
  create(PredictSpliceAi2ResponseSchema, {
    answer: { case: "precomputed", value: { scoreCutoff: 0.05, strands } },
    spliceai2Release,
  });

const PLUS: StrandInit = {
  strand: 1,
  genes: [{ symbol: "GENE1" }],
  acceptorLoss: [],
  donorLoss: [site(0.31, 2), site(0.31, 90), site(0.06, -400)],
  acceptorGain: [],
  donorGain: [site(0.12, -38)],
};

describe("the table of an answer", () => {
  test("has the four effects of each strand in the order of the Broad Institute's tables", () => {
    const table = spliceai2Table(precomputed([PLUS]));
    expect(table.strands[0].rows.map((row) => row.label)).toEqual([
      "Acceptor loss",
      "Donor loss",
      "Acceptor gain",
      "Donor gain",
    ]);
  });

  test("tells a precomputed effect with sites from one that lists none, which is below the cutoff and has the cutoff and no number", () => {
    const table = spliceai2Table(precomputed([PLUS]));
    expect(table.source).toBe("precomputed");
    expect(table.strands[0].rows.map((row) => row.cell.form)).toEqual([
      "belowCutoff",
      "precomputed",
      "belowCutoff",
      "precomputed",
    ]);
    expect(table.strands[0].rows[0].cell).toEqual({
      form: "belowCutoff",
      cutoff: 0.05,
    });
  });

  test("has an effect's sites in the answer's order, the strongest first", () => {
    const [, donorLoss, , donorGain] = spliceai2Table(precomputed([PLUS]))
      .strands[0].rows;
    expect(
      donorLoss.cell.form === "precomputed" &&
        donorLoss.cell.sites.map((one) => [one.deltaScore, one.distance]),
    ).toEqual([
      [0.31, 2],
      [0.31, 90],
      [0.06, -400],
    ]);
    expect(
      donorGain.cell.form === "precomputed" &&
        donorGain.cell.sites.map((one) => [one.deltaScore, one.distance]),
    ).toEqual([[0.12, -38]]);
  });

  test("marks every number of a computed answer as computed, a low one too", () => {
    const table = spliceai2Table(
      create(PredictSpliceAi2ResponseSchema, {
        answer: {
          case: "computed",
          value: {
            strands: [
              {
                strand: -1,
                acceptorLoss: computed(0, 14),
                donorLoss: computed(0.52, 3),
                acceptorGain: computed(0.02, -117),
                donorGain: computed(0.1, -41),
              },
            ],
          },
        },
        spliceai2Release: "9.9",
      }),
    );
    expect(table.source).toBe("computed");
    expect(table.strands[0].strand).toBe("-");
    expect(table.strands[0].rows.map((row) => row.cell.form)).toEqual([
      "computed",
      "computed",
      "computed",
      "computed",
    ]);
  });

  test("has the release that the answer states", () => {
    const table = spliceai2Table(precomputed([PLUS], "8.7"));
    expect(table.release).toBe("8.7");
  });

  test.each<[string, () => unknown]>([
    [
      "neither kind of scores",
      () =>
        spliceai2Table(
          create(PredictSpliceAi2ResponseSchema, { spliceai2Release: "9.9" }),
        ),
    ],
    ["no release", () => spliceai2Table(precomputed([PLUS], ""))],
    ["no strand", () => spliceai2Table(precomputed([]))],
    ["one strand twice", () => spliceai2Table(precomputed([PLUS, PLUS]))],
    [
      "a precomputed cutoff of zero",
      () =>
        spliceai2Table(
          create(PredictSpliceAi2ResponseSchema, {
            answer: { case: "precomputed", value: { strands: [PLUS] } },
            spliceai2Release: "9.9",
          }),
        ),
    ],
    [
      "a strand that is neither plus nor minus",
      () => spliceai2Table(precomputed([{ ...PLUS, strand: 0 }])),
    ],
    [
      "four precomputed sites of an effect",
      () =>
        spliceai2Table(
          precomputed([
            {
              ...PLUS,
              donorGain: [
                site(0.4, 1),
                site(0.3, 2),
                site(0.2, 3),
                site(0.1, 4),
              ],
            },
          ]),
        ),
    ],
    [
      "a precomputed site below the cutoff",
      () =>
        spliceai2Table(
          precomputed([{ ...PLUS, donorGain: [site(0.31, 1), site(0.03, 2)] }]),
        ),
    ],
    [
      "sites that are not strongest first",
      () =>
        spliceai2Table(
          precomputed([{ ...PLUS, donorGain: [site(0.1, 4), site(0.4, 1)] }]),
        ),
    ],
    [
      "two computed sites of an effect",
      () =>
        spliceai2Table(
          create(PredictSpliceAi2ResponseSchema, {
            answer: {
              case: "computed",
              value: {
                strands: [
                  {
                    strand: 1,
                    acceptorLoss: computed(0, 14),
                    donorLoss: computed(0.52, 3).slice(0, 2),
                    acceptorGain: computed(0.02, -117),
                    donorGain: computed(0.1, -41),
                  },
                ],
              },
            },
            spliceai2Release: "9.9",
          }),
        ),
    ],
    [
      "a computed effect without a site",
      () =>
        spliceai2Table(
          create(PredictSpliceAi2ResponseSchema, {
            answer: {
              case: "computed",
              value: {
                strands: [
                  {
                    strand: 1,
                    acceptorLoss: [],
                    donorLoss: computed(0.52, 3),
                    acceptorGain: computed(0.02, -117),
                    donorGain: computed(0.1, -41),
                  },
                ],
              },
            },
            spliceai2Release: "9.9",
          }),
        ),
    ],
  ])(
    "an answer with %s is refused, and no part of it becomes a table",
    (_, table) => {
      expect(table).toThrow();
    },
  );
});

describe("the sites of the genome view's panel", () => {
  test("are every site of every effect: at most twelve for a strand, and none for an effect below the cutoff", () => {
    const three = (deltaScore: number, distance: number) => [
      site(deltaScore, distance),
      site(deltaScore, distance + 10),
      site(deltaScore, distance + 20),
    ];
    const table = spliceai2Table(
      precomputed([
        PLUS,
        {
          strand: -1,
          acceptorLoss: three(0.6, -2),
          donorLoss: three(0.3, -147),
          acceptorGain: three(0.2, 40),
          donorGain: three(0.1, 66),
        },
      ]),
    );
    const sites = spliceai2Sites(table, 1000);
    expect(
      sites
        .filter((one) => one.strand === "+")
        .map((one) => [one.pos, one.effect, one.delta]),
    ).toEqual([
      [1002, "donorLoss", -0.31],
      [1090, "donorLoss", -0.31],
      [600, "donorLoss", -0.06],
      [962, "donorGain", 0.12],
    ]);
    expect(sites.filter((one) => one.strand === "-")).toHaveLength(12);
  });

  test("carry each site's score with the reference and with the alternate allele as the answer states them, a 0 too", () => {
    const table = spliceai2Table(
      precomputed([
        {
          strand: 1,
          acceptorLoss: [
            {
              deltaScore: 0.7,
              distance: 4,
              referenceScore: 0.7,
              alternateScore: 0,
            },
          ],
          donorLoss: [],
          acceptorGain: [],
          donorGain: [
            {
              deltaScore: 0.12,
              distance: -38,
              referenceScore: 0.02,
              alternateScore: 0.14,
            },
          ],
        },
      ]),
    );
    expect(spliceai2Sites(table, 1000)).toEqual([
      {
        pos: 1004,
        strand: "+",
        effect: "acceptorLoss",
        delta: -0.7,
        referenceScore: 0.7,
        alternateScore: 0,
      },
      {
        pos: 962,
        strand: "+",
        effect: "donorGain",
        delta: 0.12,
        referenceScore: 0.02,
        alternateScore: 0.14,
      },
    ]);
  });
});
