import { execFileSync } from "node:child_process";
import {
  copyFileSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { isSymbolic, readsLoci } from "../src/components/widgets/reads/locus";
import { FileSetKind } from "../src/models/sample-metadata";
import {
  CandidateDiagnoses_MemberCall_Zygosity as CallZygosity,
  type CandidateDiagnoses_MemberCall,
  type CandidateDiagnoses_Variant,
} from "../src/models/widgets";
import { FIXTURE_PROJECT } from "../src/server/adapters/fixture/access";
import {
  CONTIGS,
  fixtureBase,
  READS_SEED_DIR,
  REFERENCE_ALLELES_FILE,
  type ReferenceAlleles,
} from "../src/server/adapters/fixture/reads";
import {
  type SeedSite,
  seedSites,
} from "../src/server/adapters/fixture/reads-seed";
import { FixtureProjectFamilies } from "../src/server/adapters/fixture/sample-metadata";
import { EXAMPLES_DIR } from "../src/server/widget-examples";

// Write the offline reads the fixture backend serves (src/server/adapters/fixture/reads.ts): for
// every Candidates example that names a fixture family, invented reads at each of its variants for
// each sample of the family that has aligned reads, as one CRAM and index per sample, and the
// reference alleles the examples state, which the fixture's genome then holds.
//
// The reads follow what the example says of each sample: the depth and the alternate reads of its
// call where the example has one, and reference reads otherwise. Two heterozygous variants within
// one read's reach lie on different copies. Every base is invented: the genome is a scramble of the
// position, and the reads are copies of it.
//
// Run with `bun run scripts/reads-fixture.ts` from apps/web after a change to an example's variants
// or to a fixture family's samples. Needs `samtools` on PATH, which writes the CRAMs.

const WEB_ROOT = join(import.meta.dir, "..");
const OUT = join(WEB_ROOT, READS_SEED_DIR);

const READ_LENGTH = 100;
/** How far past a locus the reads reach, so a viewer that pans a little still has reads. */
const MARGIN = 150;
/** The depth of a sample an example states no call for. */
const DEFAULT_DEPTH = 32;
/** One base in this many is a sequencing error. */
const ERROR_RATE = 400;

/** A stretch of one chromosome that reads are written over, and the variants within it. */
interface Region {
  contig: number;
  first: number;
  last: number;
  sites: SeedSite[];
}

interface Read {
  contig: number;
  start: number;
  cigar: string;
  bases: string;
  qualities: string;
  reverse: boolean;
}

/** A seeded stream of numbers in [0, 1), so a rerun writes the same reads. */
function seeded(seed: string): () => number {
  let state = 2166136261;
  for (let i = 0; i < seed.length; i++) {
    state = Math.imul(state ^ seed.charCodeAt(i), 16777619);
  }
  return () => {
    state = (state + 0x6d2b79f5) | 0;
    let mixed = Math.imul(state ^ (state >>> 15), 1 | state);
    mixed = (mixed + Math.imul(mixed ^ (mixed >>> 7), 61 | mixed)) ^ mixed;
    return ((mixed ^ (mixed >>> 14)) >>> 0) / 4294967296;
  };
}

function contigIndex(chrom: string): number {
  const index = CONTIGS.findIndex(([name]) => name === chrom);
  if (index === -1) throw new Error(`${chrom} is no chromosome of the genome`);
  return index;
}

/** The variants the reads view shows reads for, of every Candidates example that names a family:
 *  by family, each variant once, as the first example that ranks it states it. */
function sitesByFamily(): Map<string, SeedSite[]> {
  const byFamily = new Map<string, Map<string, SeedSite>>();
  for (const site of seedSites(join(WEB_ROOT, EXAMPLES_DIR))) {
    const { variant } = site;
    const sites = byFamily.get(site.familyId) ?? new Map<string, SeedSite>();
    byFamily.set(site.familyId, sites);
    const key = `${variant.chrom}:${variant.pos}:${variant.ref}:${variant.alt}`;
    if (readsLoci(variant).length > 0 && !sites.has(key)) {
      sites.set(key, site);
    }
  }
  return new Map(
    [...byFamily].map(([familyId, sites]) => [familyId, [...sites.values()]]),
  );
}

/** The reference alleles the examples state. Raises where two state different bases for one
 *  position. */
function statedAlleles(
  variants: Iterable<CandidateDiagnoses_Variant>,
): ReferenceAlleles {
  const alleles: Record<string, Record<number, string>> = {};
  for (const variant of variants) {
    const stated = isSymbolic(variant) ? variant.ref.slice(0, 1) : variant.ref;
    [...stated].forEach((base, offset) => {
      if (base === "N") return;
      const ofContig = alleles[variant.chrom] ?? {};
      alleles[variant.chrom] = ofContig;
      const position = variant.pos + offset;
      const earlier = ofContig[position];
      if (earlier !== undefined && earlier !== base) {
        throw new Error(
          `two examples state ${earlier} and ${base} for ${variant.chrom}:${position}`,
        );
      }
      ofContig[position] = base;
    });
  }
  return alleles;
}

/** The stretches to write reads over for `sites`: what the reads view shows of each variant, with
 *  a margin, and overlapping stretches joined. */
function regionsOf(sites: readonly SeedSite[]): Region[] {
  const stretches = sites
    .flatMap((site) =>
      readsLoci(site.variant).map((locus) => {
        const contig = contigIndex(locus.chrom);
        return {
          contig,
          first: Math.max(1, locus.start - MARGIN),
          last: Math.min(CONTIGS[contig][1], locus.end + MARGIN),
          sites: [site],
        };
      }),
    )
    .sort((a, b) => a.contig - b.contig || a.first - b.first);
  const regions: Region[] = [];
  for (const stretch of stretches) {
    const open = regions[regions.length - 1];
    if (
      open !== undefined &&
      open.contig === stretch.contig &&
      stretch.first <= open.last
    ) {
      open.last = Math.max(open.last, stretch.last);
      if (!open.sites.includes(stretch.sites[0])) {
        open.sites.push(stretch.sites[0]);
      }
    } else {
      regions.push(stretch);
    }
  }
  return regions;
}

const callOf = (
  site: SeedSite,
  sampleId: string,
): CandidateDiagnoses_MemberCall | undefined =>
  site.calls.find((call) => call.sampleId === sampleId);

/** How large a share of a sample's reads at a variant carry it. */
function alternateShare(
  call: CandidateDiagnoses_MemberCall | undefined,
): number {
  if (call === undefined) return 0;
  if (call.depth !== undefined && call.altReads !== undefined) {
    return call.depth === 0 ? 0 : call.altReads / call.depth;
  }
  switch (call.zygosity) {
    case CallZygosity.HET:
      return 0.5;
    case CallZygosity.HOM_ALT:
      return 1;
    case CallZygosity.HOM_REF:
      return 0;
    case CallZygosity.UNSPECIFIED:
      return call.carries === true ? 0.5 : 0;
  }
}

/** A variant as one sample carries it within a region: on which share of the reads, and for a
 *  heterozygous one on which of the two copies. */
interface Carried {
  variant: CandidateDiagnoses_Variant;
  share: number;
  copy: 0 | 1 | "both";
}

class Writer {
  readonly reads: Read[] = [];

  constructor(
    private readonly alleles: ReferenceAlleles,
    private readonly sampleId: string,
  ) {}

  private reference(contig: number, start: number, length: number): string {
    let bases = "";
    for (let position = start; position < start + length; position++) {
      bases += fixtureBase(this.alleles, contig, position);
    }
    return bases;
  }

  /** The sample's reads over one region. */
  write(region: Region): void {
    const calls = region.sites.map((site) => callOf(site, this.sampleId));
    const depths = calls.map((call) => call?.depth ?? DEFAULT_DEPTH);
    const depth = depths.reduce((sum, one) => sum + one, 0) / depths.length;
    let heterozygous = 0;
    const carried: Carried[] = region.sites
      .map(({ variant }, index): Carried => {
        const share = alternateShare(calls[index]);
        const onOneCopy = share > 0 && share < 0.8;
        return {
          variant,
          share,
          copy: onOneCopy ? ((heterozygous++ % 2) as 0 | 1) : "both",
        };
      })
      .filter((one) => one.share > 0)
      .sort((a, b) => a.variant.pos - b.variant.pos);
    const random = seeded(
      `${this.sampleId}|${region.contig}|${region.first}|${region.last}`,
    );
    const span = region.last - region.first + 1;
    const count = Math.round((depth * span) / READ_LENGTH);
    for (let n = 0; n < count; n++) {
      const start = Math.max(
        1,
        region.first -
          READ_LENGTH +
          1 +
          Math.floor(random() * (span + READ_LENGTH)),
      );
      // Where the read falls between the two copies: the first copy's reads are the low draws.
      const draw = random();
      const shown = carried.filter(({ share, copy }) =>
        copy === 1 ? draw > 1 - share : draw < share,
      );
      const read = this.read(region.contig, start, shown, random);
      if (read !== null) this.reads.push({ ...read, reverse: random() < 0.5 });
    }
  }

  /** One read starting at `start`: a copy of the genome that shows each of `shown` it reaches.
   *  Null for a read that a deletion it carries removes whole. */
  private read(
    contig: number,
    start: number,
    shown: readonly Carried[],
    random: () => number,
  ): Omit<Read, "reverse"> | null {
    const structural = shown.find(({ variant }) => isSymbolic(variant));
    const drawn =
      structural === undefined
        ? this.withAlleles(
            contig,
            start,
            shown.map(({ variant }) => variant),
          )
        : this.acrossBreakpoint(contig, start, structural.variant);
    if (drawn === null) return null;
    let bases = "";
    let qualities = "";
    for (const base of drawn.bases) {
      if (random() * ERROR_RATE < 1) {
        bases += "ACGT".replace(base, "")[Math.floor(random() * 3)];
        qualities += "+";
      } else {
        bases += base;
        qualities += "F";
      }
    }
    return { contig, start: drawn.start, cigar: drawn.cigar, bases, qualities };
  }

  /** A read with the alternate allele of each sequence variant that it reaches a base beyond on
   *  either side, which is what shows an allele unambiguously. */
  private withAlleles(
    contig: number,
    start: number,
    variants: readonly CandidateDiagnoses_Variant[],
  ): { start: number; cigar: string; bases: string } {
    let cursor = start;
    let bases = "";
    let matched = 0;
    let cigar = "";
    for (const { pos, ref, alt } of variants) {
      const before = pos - cursor;
      const left = READ_LENGTH - bases.length - before - alt.length;
      if (before <= 0 || left <= 0) continue;
      const aligned = Math.min(ref.length, alt.length);
      bases += this.reference(contig, cursor, before) + alt;
      matched += before + aligned;
      if (alt.length !== ref.length) {
        cigar += `${matched}M`;
        matched = 0;
        cigar +=
          alt.length > ref.length
            ? `${alt.length - aligned}I`
            : `${ref.length - aligned}D`;
      }
      cursor = pos + ref.length;
    }
    const rest = READ_LENGTH - bases.length;
    bases += this.reference(contig, cursor, rest);
    cigar += `${matched + rest}M`;
    return { start, cigar, bases };
  }

  /** A read of a carrier of a structural variant: clipped where it crosses either end, and absent
   *  inside a deletion. */
  private acrossBreakpoint(
    contig: number,
    start: number,
    variant: CandidateDiagnoses_Variant,
  ): { start: number; cigar: string; bases: string } | null {
    const { pos, end: last, alt } = variant;
    const end = start + READ_LENGTH - 1;
    if (alt === "<DEL>" && start > pos && end <= last) return null;
    if (start <= pos && end > pos) {
      const kept = pos - start + 1;
      return {
        start,
        cigar: `${kept}M${READ_LENGTH - kept}S`,
        bases:
          this.reference(contig, start, kept) +
          this.reference(contig, last + 1, READ_LENGTH - kept),
      };
    }
    if (start <= last && end > last) {
      const clipped = last - start + 1;
      return {
        start: last + 1,
        cigar: `${clipped}S${READ_LENGTH - clipped}M`,
        bases:
          this.reference(contig, Math.max(1, pos - clipped), clipped) +
          this.reference(contig, last + 1, READ_LENGTH - clipped),
      };
    }
    return {
      start,
      cigar: `${READ_LENGTH}M`,
      bases: this.reference(contig, start, READ_LENGTH),
    };
  }

  sam(): string {
    const header = [
      "@HD\tVN:1.6\tSO:coordinate",
      ...CONTIGS.map(([name, length]) => `@SQ\tSN:${name}\tLN:${length}`),
      `@RG\tID:${this.sampleId}\tSM:${this.sampleId}`,
    ];
    const sorted = [...this.reads].sort(
      (a, b) => a.contig - b.contig || a.start - b.start,
    );
    const lines = sorted.map((read, n) =>
      [
        `${this.sampleId}.${n + 1}`,
        read.reverse ? 16 : 0,
        CONTIGS[read.contig][0],
        read.start,
        60,
        read.cigar,
        "*",
        0,
        0,
        read.bases,
        read.qualities,
        `RG:Z:${this.sampleId}`,
      ].join("\t"),
    );
    return `${[...header, ...lines].join("\n")}\n`;
  }
}

const byFamily = sitesByFamily();
if (byFamily.size === 0) {
  throw new Error(
    "no Candidates example names a family and reads as a payload, so the seed is left as it is",
  );
}
const alleles = statedAlleles(
  [...byFamily.values()].flat().map((site) => site.variant),
);
const registry = new FixtureProjectFamilies();
const scratch = mkdtempSync(join(tmpdir(), "reads-fixture-"));

mkdirSync(OUT, { recursive: true });
for (const name of readdirSync(OUT)) {
  if (name.endsWith(".cram") || name.endsWith(".cram.crai")) {
    rmSync(join(OUT, name));
  }
}

for (const [familyId, sites] of byFamily) {
  const family = await registry.describeProjectFamily(
    FIXTURE_PROJECT,
    familyId,
  );
  const sampleIds = family.fileSets
    .filter((set) => set.kind === FileSetKind.ALIGNED_READS)
    .flatMap((set) => set.sampleIds);
  const regions = regionsOf(sites);
  for (const sampleId of sampleIds) {
    const writer = new Writer(alleles, sampleId);
    for (const region of regions) writer.write(region);
    const cram = `${sampleId}.cram`;
    writeFileSync(join(scratch, `${sampleId}.sam`), writer.sam());
    // Run inside the scratch directory, under bare file names: a CRAM records the path it was
    // written to, and `--no-PG` keeps the command line out of its header. `no_ref`: the reads
    // carry their own bases, so writing them needs no FASTA of the genome.
    execFileSync(
      "samtools",
      [
        "view",
        "--no-PG",
        "-C",
        "--output-fmt-option",
        "no_ref=1",
        "-o",
        cram,
        `${sampleId}.sam`,
      ],
      { cwd: scratch },
    );
    execFileSync("samtools", ["index", cram], { cwd: scratch });
    for (const name of [cram, `${cram}.crai`]) {
      copyFileSync(join(scratch, name), join(OUT, name));
    }
    console.log(`${cram}: ${writer.reads.length} reads`);
  }
}

rmSync(scratch, { recursive: true });
writeFileSync(
  join(OUT, REFERENCE_ALLELES_FILE),
  `${JSON.stringify(alleles, null, 2)}\n`,
);
