import { fromBinary } from "@bufbuild/protobuf";
import { AnySchema, anyUnpack } from "@bufbuild/protobuf/wkt";
import {
  type CandidateDiagnoses_MemberCall,
  type CandidateDiagnoses_Variant,
  CandidateDiagnosesSchema,
} from "@/models/widgets";
import { listExamples } from "../../widget-examples";

// What the seed of the offline reads is written from: the variants of the widget browser's
// Candidates examples. `scripts/reads-fixture.ts` writes the seed from these, and a test holds the
// committed seed against them.

/** One variant of a Candidates example that names a fixture family. */
export interface SeedSite {
  /** The example's name, for a message about it. */
  example: string;
  /** The fixture family the example is about, by the registry's id. */
  familyId: string;
  variant: CandidateDiagnoses_Variant;
  /** What the example states of each sample at the variant; empty where it states no call. */
  calls: readonly CandidateDiagnoses_MemberCall[];
}

/** Every variant of every Candidates example under `examplesRoot` that names a family and reads as
 *  a payload, in the examples' order, a variant once for each example that ranks it. */
export function seedSites(examplesRoot: string): SeedSite[] {
  const sites: SeedSite[] = [];
  for (const example of listExamples(examplesRoot)) {
    if (
      example.familyId === null ||
      example.asset === undefined ||
      example.typeName !== CandidateDiagnosesSchema.typeName
    ) {
      continue;
    }
    const payload = anyUnpack(
      fromBinary(AnySchema, example.asset),
      CandidateDiagnosesSchema,
    );
    if (payload === undefined) continue;
    for (const entry of payload.ranked) {
      for (const diagnosis of entry.diagnoses) {
        for (const variant of diagnosis.variants) {
          sites.push({
            example: example.name,
            familyId: example.familyId,
            variant,
            calls: variant.facts?.calls ?? [],
          });
        }
      }
    }
  }
  return sites;
}
