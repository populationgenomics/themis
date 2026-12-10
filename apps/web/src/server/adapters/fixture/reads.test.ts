import { describe, expect, test } from "bun:test";
import { AffectedStatus, FileSetKind, Sex } from "@/models/sample-metadata";
import { isResourceNotFoundError } from "../../errors";
import type { ByteRange, RangedBytes } from "../../ranged-read";
import { FixtureReads, FixtureReferenceGenome } from "./reads";
import { FixtureProjectFamilies } from "./sample-metadata";

// The offline reads: a sample's seeded files, read only as the registry lists them, and the
// invented genome they are aligned to.

// A read with a limit above every part these tests ask for.
const read = (range: ByteRange | null) => ({
  range,
  longest: 1024 * 1024,
  signal: new AbortController().signal,
});

const from = (first: number, last: number): ByteRange => ({ first, last });

/** The bytes of a read that was answered with a part of the file. */
async function bytesOf(answer: RangedBytes): Promise<Uint8Array> {
  if (answer.kind !== "part") {
    throw new Error(`the read was answered ${answer.kind}`);
  }
  return new Uint8Array(await new Response(answer.body).arrayBuffer());
}

describe("the fixture's reads of a sample", () => {
  /** A registry whose Project `ds-a` holds one family: a child with aligned reads and a mother
   *  with a genome VCF alone. The store holds a CRAM for each of them all the same. */
  function reads(): FixtureReads {
    const registry = new FixtureProjectFamilies(
      new Map([
        [
          "ds-a",
          [
            {
              familyId: "f-1",
              externalId: "TST-1",
              description: "",
              members: [
                {
                  participantId: "p-child",
                  externalId: "TST-1-01",
                  sex: Sex.FEMALE,
                  affected: AffectedStatus.AFFECTED,
                  samples: [{ sampleId: "s-child", sequencingType: "genome" }],
                },
                {
                  participantId: "p-mother",
                  externalId: "TST-1-02",
                  sex: Sex.FEMALE,
                  affected: AffectedStatus.UNAFFECTED,
                  samples: [{ sampleId: "s-mother", sequencingType: "genome" }],
                },
              ],
              fileSets: [
                { kind: FileSetKind.ALIGNED_READS, sampleIds: ["s-child"] },
                { kind: FileSetKind.GENOME_VCF, sampleIds: ["s-mother"] },
              ],
            },
          ],
        ],
      ]),
    );
    return new FixtureReads(
      registry,
      new Map([
        ["s-child.cram", new Uint8Array([1, 2, 3, 4, 5, 6])],
        ["s-child.cram.crai", new Uint8Array([7, 8, 9])],
        ["s-mother.cram", new Uint8Array([10, 11])],
      ]),
    );
  }

  const child = { projectId: "ds-a", familyId: "f-1", sampleId: "s-child" };

  test("reads the part of the reads a range asks for, and says where it lies", async () => {
    const answer = await reads().readSampleReads(
      child,
      "reads",
      read(from(1, 3)),
    );
    expect(answer).toMatchObject({ kind: "part", start: 1, end: 4, size: 6 });
    expect([...(await bytesOf(answer))]).toEqual([2, 3, 4]);
  });

  test("reads the index as the file of its own it is", async () => {
    const answer = await reads().readSampleReads(child, "index", read(null));
    expect([...(await bytesOf(answer))]).toEqual([7, 8, 9]);
  });

  test.each([
    ["a sample the registry lists no aligned reads for", "f-1", "s-mother"],
    ["a sample of no member of the family", "f-1", "s-stranger"],
    ["a family the Project's dataset does not hold", "f-2", "s-child"],
  ])("answers not found for %s", async (_what, familyId, sampleId) => {
    const raised = await reads()
      .readSampleReads(
        { projectId: "ds-a", familyId, sampleId },
        "reads",
        read(null),
      )
      .catch((error: unknown) => error);
    expect(isResourceNotFoundError(raised)).toBe(true);
  });
});

describe("the fixture's genome", () => {
  const text = async (answer: RangedBytes): Promise<string> =>
    new TextDecoder().decode(await bytesOf(answer));

  test("indexes the chromosomes of GRCh38 by name, with where each one's bases start", async () => {
    const genome = new FixtureReferenceGenome({});
    const lines = (await text(await genome.readReference("index", read(null))))
      .trimEnd()
      .split("\n");
    expect(lines).toHaveLength(25);
    expect(lines[0]).toBe("chr1\t248956422\t6\t60\t61");
    // chr1's record is its 6-byte name line, 248956422 bases and a newline after every 60.
    expect(lines[1]).toBe("chr2\t242193529\t253105708\t60\t61");
    expect(lines[24]).toMatch(/^chrM\t16569\t\d+\t60\t61$/);
  });

  test("starts with the first chromosome's name and lines of sixty bases", async () => {
    const genome = new FixtureReferenceGenome({});
    const start = await text(
      await genome.readReference("sequence", read(from(0, 127))),
    );
    expect(start).toMatch(/^>chr1\n[ACGT]{60}\n[ACGT]{60}\n$/);
  });

  test("holds a stated allele at the byte its index gives for the position", async () => {
    // Positions 60 and 61 of chr1 are the last base of the first line and the first of the second:
    // bytes 6 + 59 and 6 + 61, with the line's newline between them.
    const genome = new FixtureReferenceGenome({ chr1: { 60: "N", 61: "N" } });
    const around = await text(
      await genome.readReference("sequence", read(from(64, 68))),
    );
    expect(around).toMatch(/^[ACGT]N\nN[ACGT]$/);
  });

  test("gives one base for one position, whichever range reads it", async () => {
    const genome = new FixtureReferenceGenome({});
    const wide = await text(
      await genome.readReference("sequence", read(from(1000, 1199))),
    );
    const narrow = await text(
      await genome.readReference("sequence", read(from(1050, 1099))),
    );
    expect(narrow).toBe(wide.slice(50, 100));
  });

  test("runs from one chromosome's last line into the next one's name", async () => {
    const genome = new FixtureReferenceGenome({});
    const boundary = await text(
      await genome.readReference("sequence", read(from(253105700, 253105708))),
    );
    expect(boundary).toMatch(/^[ACGT]\n>chr2\n[ACGT]$/);
  });

  test("ends with the last line of the last chromosome", async () => {
    const genome = new FixtureReferenceGenome({});
    const end = await text(
      await genome.readReference("sequence", read({ suffix: 2 })),
    );
    expect(end).toMatch(/^[ACGT]\n$/);
  });
});
