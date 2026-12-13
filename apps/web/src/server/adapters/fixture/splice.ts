import { create, type MessageInitShape } from "@bufbuild/protobuf";
import {
  type PredictSpliceAi2ResponseSchema,
  type SpliceAi2GeneSchema,
  SpliceAi2NotScored_Reason,
  type SpliceAi2Outcome,
  SpliceAi2OutcomeSchema,
  type SpliceAi2SiteSchema,
} from "@/models/splice";
import type { SplicePort } from "../../ports";

// The offline SpliceAI2: a handful of variants, each answered the way the evidence service answers
// one kind of variant, so that the look-up page can be drawn in every state without a network.
// Every gene, id, release and number is invented. The repository holds no row of Illumina's scores,
// and none of these is one: the genes are named FIXTURE…, and the provenance says "fixture".

type SiteInit = MessageInitShape<typeof SpliceAi2SiteSchema>;
type GeneInit = MessageInitShape<typeof SpliceAi2GeneSchema>;
type ScoresInit = MessageInitShape<typeof PredictSpliceAi2ResponseSchema>;

/** The Broad Institute's own public example, which the replayed recordings answer too
 *  (fixtures/splice-lookup). Its SpliceAI2 answer here is as invented as the others, with two
 *  losses as large as SpliceAI2's real ones for this variant, so that the page is drawn with
 *  bars near their full length, and with effects of no, one, two and three sites. */
export const FIXTURE_EXAMPLE_VARIANT = "8-140300616-T-G";
/** A single-base change with a protein-coding gene on each strand. */
export const FIXTURE_TWO_STRAND_VARIANT = "1-1000-A-G";
/** A deletion the precomputed scores do not hold, so the model ran. */
export const FIXTURE_COMPUTED_VARIANT = "1-2000-AT-A";
/** A position with no gene, so the model ran on both strands. */
export const FIXTURE_NO_GENE_VARIANT = "1-3000-C-T";
/** A chrY position inside a pseudoautosomal region. */
export const FIXTURE_NOT_SERVED_VARIANT = "Y-20000-A-G";
/** A position too near the end of its chromosome. */
export const FIXTURE_NOT_SCORABLE_VARIANT = "1-50000-G-C";

const GENE_MINUS: GeneInit = {
  symbol: "FIXTURE1",
  hgncId: "HGNC:99000001",
  ensemblGeneId: "ENSG09999990001",
};
const GENE_PLUS: GeneInit = {
  symbol: "FIXTURE2",
  hgncId: "HGNC:99000002",
  ensemblGeneId: "ENSG09999990002",
};
/** A gene whose source states no HGNC id and no Ensembl id for it. */
const GENE_UNNAMED: GeneInit = { symbol: "FIXTURE3" };

const site = (
  deltaScore: number,
  distance: number,
  referenceScore: number,
  alternateScore: number,
): SiteInit => ({ deltaScore, distance, referenceScore, alternateScore });
/** A precomputed effect with every site below the cutoff. */
const BELOW_CUTOFF: SiteInit[] = [];
/** A computed effect's three sites: the ones given, then positions beside the variant that it
 *  does not change, as the model lists them where fewer than three positions change. */
const computed = (...sites: SiteInit[]): SiteInit[] =>
  [...sites, site(0, 0, 0, 0), site(0, -1, 0, 0), site(0, 1, 0, 0)].slice(0, 3);

const PRECOMPUTED_RELEASE = "0.1-fixture";
const COMPUTED_RELEASE = "0.2-fixture";
const PRECOMPUTED_PROVENANCE: ScoresInit["provenance"] = [
  {
    source: "Illumina SpliceAI2 precomputed scores (fixture)",
    datasetVersions: [`SpliceAI2 ${PRECOMPUTED_RELEASE}`, "fixture/prefix"],
    query: "fixture://spliceai2/precomputed",
  },
];
const COMPUTED_PROVENANCE: ScoresInit["provenance"] = [
  {
    source: "SpliceAI2 model (fixture)",
    datasetVersions: [
      `SpliceAI2 ${COMPUTED_RELEASE}`,
      "checkpoint sha256:fixture-01",
      "checkpoint sha256:fixture-02",
    ],
    query: "fixture://spliceai2/model",
    retrievedAt: { seconds: BigInt(1_800_000_000) },
  },
];

const SCORES: Readonly<Record<string, ScoresInit>> = {
  [FIXTURE_EXAMPLE_VARIANT]: {
    answer: {
      case: "precomputed",
      value: {
        scoreCutoff: 0.05,
        strands: [
          {
            strand: -1,
            genes: [GENE_MINUS],
            acceptorLoss: [
              site(0.85, -2, 0.93, 0.08),
              site(0.21, 318, 0.44, 0.23),
            ],
            donorLoss: [
              site(0.69, -147, 0.88, 0.19),
              site(0.09, -161, 0.35, 0.26),
              site(0.06, 404, 0.2, 0.14),
            ],
            acceptorGain: BELOW_CUTOFF,
            donorGain: [site(0.12, 66, 0.01, 0.13)],
          },
        ],
      },
    },
    spliceai2Release: PRECOMPUTED_RELEASE,
    provenance: PRECOMPUTED_PROVENANCE,
  },
  [FIXTURE_TWO_STRAND_VARIANT]: {
    answer: {
      case: "precomputed",
      value: {
        scoreCutoff: 0.05,
        strands: [
          {
            strand: 1,
            genes: [GENE_PLUS, GENE_UNNAMED],
            acceptorLoss: BELOW_CUTOFF,
            donorLoss: [site(0.25, 2, 0.93, 0.68)],
            acceptorGain: BELOW_CUTOFF,
            donorGain: [site(0.05, -38, 0.02, 0.07)],
          },
          {
            strand: -1,
            genes: [GENE_MINUS],
            acceptorLoss: BELOW_CUTOFF,
            donorLoss: BELOW_CUTOFF,
            acceptorGain: BELOW_CUTOFF,
            donorGain: BELOW_CUTOFF,
          },
        ],
      },
    },
    spliceai2Release: PRECOMPUTED_RELEASE,
    provenance: PRECOMPUTED_PROVENANCE,
  },
  [FIXTURE_COMPUTED_VARIANT]: {
    answer: {
      case: "computed",
      value: {
        strands: [
          {
            strand: 1,
            genes: [GENE_PLUS],
            acceptorLoss: computed(),
            donorLoss: computed(
              site(0.52, 3, 0.94, 0.42),
              site(0.08, -212, 0.31, 0.23),
              site(0.01, 40, 0.02, 0.01),
            ),
            acceptorGain: computed(site(0.02, -117, 0.01, 0.03)),
            donorGain: computed(
              site(0.1, -41, 0.03, 0.13),
              site(0.1, -44, 0.02, 0.12),
            ),
          },
        ],
      },
    },
    spliceai2Release: COMPUTED_RELEASE,
    provenance: COMPUTED_PROVENANCE,
  },
  [FIXTURE_NO_GENE_VARIANT]: {
    answer: {
      case: "computed",
      value: {
        strands: [
          {
            strand: 1,
            genes: [],
            acceptorLoss: computed(),
            donorLoss: computed(site(0.01, -6, 0.02, 0.01)),
            acceptorGain: computed(site(0.04, 25, 0, 0.04)),
            donorGain: computed(),
          },
          {
            strand: -1,
            genes: [],
            acceptorLoss: computed(site(0.01, 9, 0.03, 0.02)),
            donorLoss: computed(),
            acceptorGain: computed(
              site(0.27, -52, 0.05, 0.32),
              site(0.06, 1400, 0.01, 0.07),
            ),
            donorGain: computed(site(0.03, 77, 0.01, 0.04)),
          },
        ],
      },
    },
    spliceai2Release: COMPUTED_RELEASE,
    provenance: COMPUTED_PROVENANCE,
  },
};

const NOT_SCORED: Readonly<
  Record<string, { reason: SpliceAi2NotScored_Reason; detail: string }>
> = {
  [FIXTURE_NOT_SERVED_VARIANT]: {
    reason: SpliceAi2NotScored_Reason.POSITION_NOT_SERVED,
    detail:
      "Y-20000-A-G is in a pseudoautosomal region of chrY. The sequence of this region is the same as on chrX, where the same base is X-20000 (fixture).",
  },
  [FIXTURE_NOT_SCORABLE_VARIANT]: {
    reason: SpliceAi2NotScored_Reason.POSITION_NOT_SCORABLE,
    detail:
      "1-50000-G-C is within 98,304 bases of an end of chr1, so the model cannot read the sequence around the position (fixture).",
  },
};

/** The variants the fixture answers, each as `chrom-pos-ref-alt`. */
export const FIXTURE_VARIANTS: readonly string[] = [
  ...Object.keys(SCORES),
  ...Object.keys(NOT_SCORED),
];

/** The offline splice port. A variant written with a `chr` prefix is the same variant, as it is to
 *  the evidence service. Any variant the fixture holds no answer for is answered as one the rpc
 *  does not take, with a message that lists the ones it does: offline, those are the only ones. */
export class FixtureSplice implements SplicePort {
  async predictSpliceAi2(variant: string): Promise<SpliceAi2Outcome> {
    const id = variant.replace(/^chr/, "");
    if (Object.hasOwn(SCORES, id)) {
      return create(SpliceAi2OutcomeSchema, {
        outcome: { case: "scores", value: SCORES[id] },
      });
    }
    const refused = Object.hasOwn(NOT_SCORED, id)
      ? NOT_SCORED[id]
      : {
          reason: SpliceAi2NotScored_Reason.VARIANT_INVALID,
          detail: `The fixture backend has SpliceAI2 scores only for ${FIXTURE_VARIANTS.join(", ")}. It has no scores for ${JSON.stringify(variant.slice(0, 80))}.`,
        };
    return create(SpliceAi2OutcomeSchema, {
      outcome: { case: "notScored", value: refused },
    });
  }
}
