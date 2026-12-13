import { describe, expect, test } from "bun:test";
import { SpliceAi2NotScored_Reason } from "@/models/splice";
import type { SplicePort } from "../../ports";
import {
  FIXTURE_COMPUTED_VARIANT,
  FIXTURE_EXAMPLE_VARIANT,
  FIXTURE_NO_GENE_VARIANT,
  FIXTURE_NOT_SCORABLE_VARIANT,
  FIXTURE_NOT_SERVED_VARIANT,
  FIXTURE_TWO_STRAND_VARIANT,
  FIXTURE_VARIANTS,
  FixtureSplice,
} from "./splice";

// The offline SpliceAI2 answers each kind of answer the evidence service gives, so the look-up page
// can be drawn in every state without a network.

const NEVER = new AbortController().signal;
const splice: SplicePort = new FixtureSplice();
const answer = (variant: string) => splice.predictSpliceAi2(variant, NEVER);

/** The delta scores of the sites of the four effects of each strand of a precomputed answer. */
async function precomputedDeltas(variant: string): Promise<number[][][]> {
  const { outcome } = await answer(variant);
  if (
    outcome.case !== "scores" ||
    outcome.value.answer.case !== "precomputed"
  ) {
    throw new Error("expected a precomputed answer");
  }
  return outcome.value.answer.value.strands.map((strand) =>
    [
      strand.acceptorLoss,
      strand.donorLoss,
      strand.acceptorGain,
      strand.donorGain,
    ].map((sites) => sites.map((site) => site.deltaScore)),
  );
}

describe("the offline SpliceAI2", () => {
  test("answers the Broad Institute's example from the precomputed scores, with effects of two, three, no and one site", async () => {
    expect(await precomputedDeltas(FIXTURE_EXAMPLE_VARIANT)).toEqual([
      [[0.85, 0.21], [0.69, 0.09, 0.06], [], [0.12]],
    ]);
  });

  test("answers a variant with a gene on each strand once for each strand", async () => {
    const { outcome } = await answer(FIXTURE_TWO_STRAND_VARIANT);
    if (
      outcome.case !== "scores" ||
      outcome.value.answer.case !== "precomputed"
    ) {
      throw new Error("expected a precomputed answer");
    }
    expect(
      outcome.value.answer.value.strands.map((strand) => strand.strand),
    ).toEqual([1, -1]);
  });

  test("answers a deletion from a run of the model, with a score below the precomputed cutoff", async () => {
    const { outcome } = await answer(FIXTURE_COMPUTED_VARIANT);
    if (outcome.case !== "scores" || outcome.value.answer.case !== "computed") {
      throw new Error("expected a computed answer");
    }
    expect(
      outcome.value.answer.value.strands[0].acceptorGain.map(
        (site) => site.deltaScore,
      ),
    ).toEqual([0.02, 0, 0]);
  });

  test("answers a position with no gene for both strands, with no gene on either", async () => {
    const { outcome } = await answer(FIXTURE_NO_GENE_VARIANT);
    if (outcome.case !== "scores" || outcome.value.answer.case !== "computed") {
      throw new Error("expected a computed answer");
    }
    expect(
      outcome.value.answer.value.strands.map((strand) => [
        strand.strand,
        strand.genes.length,
      ]),
    ).toEqual([
      [1, 0],
      [-1, 0],
    ]);
  });

  test.each([
    [FIXTURE_NOT_SERVED_VARIANT, SpliceAi2NotScored_Reason.POSITION_NOT_SERVED],
    [
      FIXTURE_NOT_SCORABLE_VARIANT,
      SpliceAi2NotScored_Reason.POSITION_NOT_SCORABLE,
    ],
    ["1-777-A-G", SpliceAi2NotScored_Reason.VARIANT_INVALID],
    ["not a variant", SpliceAi2NotScored_Reason.VARIANT_INVALID],
  ])(
    "gives %p no score, for reason %p, with a detail",
    async (variant, reason) => {
      const { outcome } = await answer(variant);
      if (outcome.case !== "notScored") throw new Error("expected no scores");
      expect(outcome.value.reason).toBe(reason);
      expect(outcome.value.detail).not.toBe("");
    },
  );

  test.each([
    ["the precomputed scores", FIXTURE_EXAMPLE_VARIANT, "0.1-fixture"],
    ["the precomputed scores", FIXTURE_TWO_STRAND_VARIANT, "0.1-fixture"],
    ["a run of the model", FIXTURE_COMPUTED_VARIANT, "0.2-fixture"],
    ["a run of the model", FIXTURE_NO_GENE_VARIANT, "0.2-fixture"],
  ])(
    "states the release of an answer from %s, as the evidence service does (%s)",
    async (_, variant, release) => {
      const { outcome } = await answer(variant);
      if (outcome.case !== "scores") throw new Error("expected scores");
      expect(outcome.value.spliceai2Release).toBe(release);
    },
  );

  test("reads a variant written with a chr prefix as the same variant", async () => {
    const { outcome } = await answer(`chr${FIXTURE_COMPUTED_VARIANT}`);
    expect(outcome.case).toBe("scores");
  });

  test("covers every reason a variant can have no score for", async () => {
    const reasons = new Set<SpliceAi2NotScored_Reason>();
    for (const variant of [...FIXTURE_VARIANTS, "1-777-A-G"]) {
      const { outcome } = await answer(variant);
      if (outcome.case === "notScored") reasons.add(outcome.value.reason);
    }
    const declared = Object.values(SpliceAi2NotScored_Reason).filter(
      (value): value is SpliceAi2NotScored_Reason =>
        typeof value === "number" &&
        value !== SpliceAi2NotScored_Reason.UNSPECIFIED,
    );
    expect([...reasons].sort()).toEqual(declared.sort());
  });
});
