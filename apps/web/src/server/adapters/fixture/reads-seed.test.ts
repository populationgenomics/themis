import { expect, test } from "bun:test";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { gunzipSync } from "node:zlib";
import { isSymbolic, readsLoci } from "@/components/widgets/reads/locus";
import { FileSetKind } from "@/models/sample-metadata";
import { EXAMPLES_DIR } from "../../widget-examples";
import { FIXTURE_PROJECT } from "./access";
import {
  CONTIGS,
  READS_SEED_DIR,
  REFERENCE_ALLELES_FILE,
  seedReferenceAlleles,
} from "./reads";
import { seedSites } from "./reads-seed";
import { FixtureProjectFamilies } from "./sample-metadata";

// The committed seed against the widget browser's examples: `scripts/reads-fixture.ts` writes the
// seed from the examples, so an example that gains a variant, or names a family for the first
// time, leaves the seed behind until the script is run again.

const WEB_ROOT = path.join(import.meta.dir, "..", "..", "..", "..");
const SEED = path.join(WEB_ROOT, READS_SEED_DIR);

/** The stretches a sample's index lists reads in: a CRAM index is gzipped lines of sequence
 *  index, first position and span, then three offsets. */
function indexed(
  sampleId: string,
): { contig: number; first: number; last: number }[] {
  const text = gunzipSync(
    readFileSync(path.join(SEED, `${sampleId}.cram.crai`)),
  ).toString("utf8");
  return text
    .trimEnd()
    .split("\n")
    .map((line) => {
      const [contig, first, span] = line.split("\t").map(Number);
      return { contig, first, last: first + span - 1 };
    });
}

/** What the seed lacks for the examples, one line for each thing missing. */
async function gaps(): Promise<{ checked: number; missing: string[] }> {
  const registry = new FixtureProjectFamilies();
  const alleles = seedReferenceAlleles(SEED);
  const missing: string[] = [];
  let checked = 0;
  for (const site of seedSites(path.join(WEB_ROOT, EXAMPLES_DIR))) {
    const { variant } = site;
    const where = `${site.example}: ${variant.chrom}:${variant.pos}`;
    if (!isSymbolic(variant) && variant.ref !== "N") {
      const stated = [...variant.ref]
        .map((_, offset) => alleles[variant.chrom]?.[variant.pos + offset])
        .join("");
      if (stated !== variant.ref) {
        missing.push(
          `${where}: ${REFERENCE_ALLELES_FILE} lacks ${variant.ref}`,
        );
      }
    }
    const family = await registry.describeProjectFamily(
      FIXTURE_PROJECT,
      site.familyId,
    );
    const sampleIds = family.fileSets
      .filter((set) => set.kind === FileSetKind.ALIGNED_READS)
      .flatMap((set) => set.sampleIds);
    for (const locus of readsLoci(variant)) {
      const contig = CONTIGS.findIndex(([name]) => name === locus.chrom);
      for (const sampleId of sampleIds) {
        // The seed follows the example's calls, and a call of depth 0 says the sample has no
        // read at the variant.
        const uncovered = site.calls.some(
          (call) => call.sampleId === sampleId && call.depth === 0,
        );
        if (uncovered) continue;
        checked += 1;
        if (!existsSync(path.join(SEED, `${sampleId}.cram`))) {
          missing.push(`${where}: no ${sampleId}.cram`);
        } else if (
          !indexed(sampleId).some(
            (stretch) =>
              stretch.contig === contig &&
              stretch.first <= locus.end &&
              stretch.last >= locus.start,
          )
        ) {
          missing.push(`${where}: ${sampleId}.cram has no reads there`);
        }
      }
    }
  }
  return { checked, missing };
}

test("the seed has the stated reference allele at every variant of every example that names a family, and reads of each sample the example gives a depth above 0 or no call", async () => {
  const { checked, missing } = await gaps();
  // Anything listed here is cleared by `bun run scripts/reads-fixture.ts` in apps/web.
  expect(missing).toEqual([]);
  // Non-zero rules out a pass because no example names a family.
  expect(checked).toBeGreaterThan(0);
});
