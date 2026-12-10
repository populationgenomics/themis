import { expect, test } from "bun:test";
import { create, getOption } from "@bufbuild/protobuf";
import { createValidator } from "@bufbuild/protovalidate";
import { field } from "@/gen/buf/validate/validate_pb";
import {
  TranscriptMap_TranscriptSchema,
  TranscriptMapSchema,
} from "@/models/widgets";

// The rule on the order of a transcript map's exons, as protovalidate's TypeScript runtime reads it.
// The guest validates a map in Python (themis/widgets/tests/test_transcript_map_rules.py) with
// another CEL implementation, and the rule compares two lists it builds, so each runtime is held
// to the same answers here.

const TILE = "transcript_map.transcript.exons_tile";

const validator = createValidator();

/** A plus-strand exon of n.`start`-`end`, aligned without a gap from `genomicStart`. */
function exon(start: number, end: number, genomicStart: number) {
  const length = end - start + 1;
  return {
    start,
    end,
    genomic: {
      start: BigInt(genomicStart),
      end: BigInt(genomicStart + length - 1),
    },
    runs: [{ start, genomicStart: BigInt(genomicStart), length }],
  };
}

/** The ids of the rules a map of `exons` breaks, its CDS being the 90 bases from `cdsStart`. */
function violated(exons: ReturnType<typeof exon>[], cdsStart: number) {
  const payload = create(TranscriptMapSchema, {
    transcript: {
      accession: "NM_000001.1",
      geneSymbol: "TST1",
      protein: "NP_000001.1",
      genomeBuild: "GRCh38",
      chromosomeAccession: "NC_000017.11",
      strand: 1,
      codingLength: 90,
      cdsStart,
      exons,
    },
    tracks: [
      {
        label: "Reported",
        content: {
          case: "genomicRegions",
          value: { spec: { method: "Named in the test" }, items: [] },
        },
      },
    ],
    provenance: [{ source: "test" }],
  });
  const result = validator.validate(TranscriptMapSchema, payload);
  if (result.kind === "error") throw result.error;
  return result.kind === "invalid"
    ? result.violations.map((violation) => violation.ruleId)
    : [];
}

test("a transcript of as many exons as a payload may list is drawable", () => {
  const listed = getOption(TranscriptMap_TranscriptSchema.field.exons, field);
  if (listed.type.case !== "repeated") {
    throw new Error("the exons carry no rule on their number");
  }
  const most = Number(listed.type.value.maxItems);
  const exons = Array.from({ length: most }, (_, index) =>
    exon(1 + 10 * index, 10 + 10 * index, 1000 + 100 * index),
  );

  expect(exons.length).toBeGreaterThan(0);
  expect(violated(exons, 1)).toEqual([]);
});

test("exons that leave part of the transcript uncovered are refused", () => {
  expect(violated([exon(1, 50, 1000), exon(61, 150, 2000)], 61)).toContain(
    TILE,
  );
});

test("an exon starting before the one before it ends is refused", () => {
  expect(violated([exon(1, 50, 1000), exon(41, 130, 2000)], 41)).toContain(
    TILE,
  );
});

test("exons that do not start at the transcript's first base are refused", () => {
  expect(violated([exon(11, 100, 1000)], 11)).toContain(TILE);
});

test("two exons starting at the same base are refused", () => {
  expect(violated([exon(1, 90, 1000), exon(1, 90, 2000)], 1)).toContain(TILE);
});

test("exons listed out of transcript order are refused", () => {
  expect(violated([exon(51, 140, 2000), exon(1, 50, 1000)], 51)).toContain(
    TILE,
  );
});
