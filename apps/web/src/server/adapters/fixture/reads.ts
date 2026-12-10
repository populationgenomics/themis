import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { FileSetKind } from "@/models/sample-metadata";
import { ResourceNotFoundError } from "../../errors";
import type {
  ProjectFamiliesPort,
  ReadsFile,
  ReadsPort,
  ReferenceFile,
  ReferenceGenomePort,
} from "../../ports";
import {
  type RangedBytes,
  type RangedRead,
  rangedBytes,
  type StoredFile,
} from "../../ranged-read";

// The offline reads: seeded CRAMs of invented reads for samples of the fixture's families, and an
// invented genome they are aligned to. The genome is no file. Its sequence is a fixed function of
// the position, so a viewer can read any locus of any chromosome and the fixture commits no
// sequence, and it holds the reference allele an example states wherever the seed names one.
// `scripts/reads-fixture.ts` writes the seed from the widget browser's examples.

/** Where the seed is, from the web app's root, which `bun run dev` runs in. */
export const READS_SEED_DIR = path.join("fixtures", "reads");

/** The seed's file that states the genome's bases where an example names a reference allele. */
export const REFERENCE_ALLELES_FILE = "reference-alleles.json";

/** The files of samples' reads by file name, which is `<sample id>` and `.cram` or `.cram.crai`. */
export type ReadsStore = ReadonlyMap<string, Uint8Array>;

/** The seeded reads: every `.cram` and `.cram.crai` of `dir`. */
export function seedReadsStore(dir: string = READS_SEED_DIR): ReadsStore {
  const store = new Map<string, Uint8Array>();
  for (const name of readdirSync(/*turbopackIgnore: true*/ dir)) {
    if (!name.endsWith(".cram") && !name.endsWith(".cram.crai")) continue;
    store.set(
      name,
      new Uint8Array(
        readFileSync(path.join(/*turbopackIgnore: true*/ dir, name)),
      ),
    );
  }
  return store;
}

/** How many bytes one chunk of a streamed body holds. */
const CHUNK_BYTES = 256 * 1024;

/** A file of `size` bytes whose `bytes` are had for any stretch of it, from `start` up to, not
 *  including, `end`. A read takes them chunk by chunk as its reader asks. */
function storedFile(
  size: number,
  bytes: (start: number, end: number) => Uint8Array,
): StoredFile {
  return {
    size,
    read(start, end) {
      let next = start;
      return new ReadableStream<Uint8Array>({
        pull(controller) {
          if (next >= end) {
            controller.close();
            return;
          }
          const until = Math.min(end, next + CHUNK_BYTES);
          controller.enqueue(bytes(next, until));
          next = until;
        },
      });
    },
  };
}

/** The seeded reads, answered as the live adapter answers: only for a sample of the family that the
 *  registry lists aligned reads for. */
export class FixtureReads implements ReadsPort {
  constructor(
    private readonly families: ProjectFamiliesPort,
    private readonly store: ReadsStore,
  ) {}

  async readSampleReads(
    sample: { projectId: string; familyId: string; sampleId: string },
    file: ReadsFile,
    read: RangedRead,
  ): Promise<RangedBytes> {
    const family = await this.families.describeProjectFamily(
      sample.projectId,
      sample.familyId,
      read.signal,
    );
    const hasReads = family.fileSets.some(
      (set) =>
        set.kind === FileSetKind.ALIGNED_READS &&
        set.sampleIds.includes(sample.sampleId),
    );
    if (!hasReads) {
      throw new ResourceNotFoundError(
        `family ${sample.familyId} has no aligned reads of a sample ${sample.sampleId}`,
      );
    }
    const name = `${sample.sampleId}${file === "reads" ? ".cram" : ".cram.crai"}`;
    const stored = this.store.get(name);
    if (stored === undefined) {
      throw new ResourceNotFoundError(`no seeded file ${name}`);
    }
    return rangedBytes(
      storedFile(stored.length, (start, end) => stored.subarray(start, end)),
      read,
    );
  }
}

/** The chromosomes of GRCh38 as call files name them, with their lengths. */
export const CONTIGS: ReadonlyArray<readonly [name: string, length: number]> = [
  ["chr1", 248956422],
  ["chr2", 242193529],
  ["chr3", 198295559],
  ["chr4", 190214555],
  ["chr5", 181538259],
  ["chr6", 170805979],
  ["chr7", 159345973],
  ["chr8", 145138636],
  ["chr9", 138394717],
  ["chr10", 133797422],
  ["chr11", 135086622],
  ["chr12", 133275309],
  ["chr13", 114364328],
  ["chr14", 107043718],
  ["chr15", 101991189],
  ["chr16", 90338345],
  ["chr17", 83257441],
  ["chr18", 80373285],
  ["chr19", 58617616],
  ["chr20", 64444167],
  ["chr21", 46709983],
  ["chr22", 50818468],
  ["chrX", 156040895],
  ["chrY", 57227415],
  ["chrM", 16569],
];

/** Bases the genome holds at stated places: for a chromosome, the 1-based position of each. */
export type ReferenceAlleles = Readonly<
  Record<string, Readonly<Record<number, string>>>
>;

/** The seed's reference alleles: a JSON object of chromosome to position to base. */
export function seedReferenceAlleles(
  dir: string = READS_SEED_DIR,
): ReferenceAlleles {
  return JSON.parse(
    readFileSync(
      path.join(/*turbopackIgnore: true*/ dir, REFERENCE_ALLELES_FILE),
      "utf8",
    ),
  ) as ReferenceAlleles;
}

const BASES = "ACGT";

/** The fixture genome's base at a 1-based position: the stated one where `alleles` states it, else
 *  a fixed scramble of the chromosome's index and the position. */
export function fixtureBase(
  alleles: ReferenceAlleles,
  contig: number,
  position: number,
): string {
  const stated = alleles[CONTIGS[contig][0]]?.[position];
  if (stated !== undefined) return stated;
  let mixed = Math.imul(
    position ^ Math.imul(contig + 1, 0x9e3779b1),
    0x85ebca6b,
  );
  mixed ^= mixed >>> 15;
  mixed = Math.imul(mixed, 0xc2b2ae35);
  mixed ^= mixed >>> 13;
  return BASES[mixed & 3];
}

const LINE_BASES = 60;
const LINE_BYTES = LINE_BASES + 1;
const NEWLINE = 0x0a;

/** One chromosome's record in the FASTA, by byte offsets into the file. */
interface PlacedContig {
  index: number;
  /** The record's `>name` line, its newline included. */
  header: Uint8Array;
  headerStart: number;
  /** Where the first base lies. */
  sequenceStart: number;
  /** How many bases the chromosome has. */
  length: number;
  /** Where the next record starts. */
  end: number;
}

function placedContigs(): PlacedContig[] {
  const encoder = new TextEncoder();
  const placed: PlacedContig[] = [];
  let at = 0;
  CONTIGS.forEach(([name, length], index) => {
    const header = encoder.encode(`>${name}\n`);
    const sequenceStart = at + header.length;
    // Every line ends with a newline, the last one too.
    const end = sequenceStart + length + Math.ceil(length / LINE_BASES);
    placed.push({
      index,
      header,
      headerStart: at,
      sequenceStart,
      length,
      end,
    });
    at = end;
  });
  return placed;
}

/** The fixture genome as the two files a viewer reads: the FASTA, whose bytes are computed where
 *  they are read, and its index. */
export class FixtureReferenceGenome implements ReferenceGenomePort {
  private readonly contigs = placedContigs();
  private readonly sequence: StoredFile;
  private readonly index: StoredFile;

  constructor(private readonly alleles: ReferenceAlleles) {
    const last = this.contigs[this.contigs.length - 1];
    this.sequence = storedFile(last.end, (start, end) =>
      this.fasta(start, end),
    );
    const index = new TextEncoder().encode(
      this.contigs
        .map(
          (contig) =>
            `${CONTIGS[contig.index][0]}\t${contig.length}\t${contig.sequenceStart}\t${LINE_BASES}\t${LINE_BYTES}\n`,
        )
        .join(""),
    );
    this.index = storedFile(index.length, (start, end) =>
      index.subarray(start, end),
    );
  }

  async readReference(
    file: ReferenceFile,
    read: RangedRead,
  ): Promise<RangedBytes> {
    return rangedBytes(file === "sequence" ? this.sequence : this.index, read);
  }

  /** The FASTA's bytes from `start` up to, not including, `end`. */
  private fasta(start: number, end: number): Uint8Array {
    const bytes = new Uint8Array(end - start);
    let contig = this.contigs.findIndex((placed) => start < placed.end);
    for (let at = start; at < end; at++) {
      let placed = this.contigs[contig];
      if (at >= placed.end) {
        contig += 1;
        placed = this.contigs[contig];
      }
      if (at < placed.sequenceStart) {
        bytes[at - start] = placed.header[at - placed.headerStart];
        continue;
      }
      const offset = at - placed.sequenceStart;
      const column = offset % LINE_BYTES;
      const position = Math.floor(offset / LINE_BYTES) * LINE_BASES + column;
      bytes[at - start] =
        column === LINE_BASES || position >= placed.length
          ? NEWLINE
          : fixtureBase(this.alleles, placed.index, position + 1).charCodeAt(0);
    }
    return bytes;
  }
}
