import { describe, expect, test } from "bun:test";
import { locusQuery, locusText, readsLoci } from "./locus";

// Where the reads view looks for a variant, as a function of the variant alone.

describe("the loci of a variant", () => {
  test.each([
    // The base 2000 among 101.
    ["a substitution of one base", 2000, "G", "A", 1950, 2050],
    // The bases 2000 and 2001: the first, which both alleles have, is shown as the second is.
    ["a deletion written with the base before it", 2000, "AT", "A", 1950, 2051],
    // The ten bases 2000 to 2009.
    ["a deletion of nine bases", 2000, "CAGTTAGGCA", "C", 1950, 2059],
    // The base 2000, whatever goes in after it.
    [
      "an insertion written with the base before it",
      2000,
      "T",
      "TACGTACGTACGTACGTACG",
      1950,
      2050,
    ],
  ])(
    "%s is shown over the bases of its reference allele as the record states it, with fifty on each side",
    (_kind, pos, ref, alt, start, end) => {
      expect(readsLoci({ chrom: "chr5", pos, ref, alt, end: 0 })).toEqual([
        { chrom: "chr5", start, end },
      ]);
    },
  );

  test("a variant near the start of its chromosome is shown from the first base", () => {
    expect(
      readsLoci({ chrom: "chrM", pos: 12, ref: "A", alt: "G", end: 0 }),
    ).toEqual([{ chrom: "chrM", start: 1, end: 62 }]);
  });

  test("a long structural variant is shown at its position, the base before its first, and at its last base", () => {
    expect(
      readsLoci({
        chrom: "chr2",
        pos: 1000000,
        ref: "N",
        alt: "<DEL>",
        end: 1050000,
      }),
    ).toEqual([
      { chrom: "chr2", start: 999950, end: 1000050 },
      { chrom: "chr2", start: 1049950, end: 1050050 },
    ]);
  });

  // The row of a call file has at its position the base before a structural variant: the 300
  // bases are 7001 to 7300.
  test("a structural variant that covers 300 bases is shown in one view, from its position to its end", () => {
    expect(
      readsLoci({
        chrom: "chrX",
        pos: 7000,
        ref: "N",
        alt: "<DUP>",
        end: 7300,
      }),
    ).toEqual([{ chrom: "chrX", start: 6950, end: 7350 }]);
  });

  test("a structural variant that covers 301 bases is shown in two views", () => {
    expect(
      readsLoci({
        chrom: "chrX",
        pos: 7000,
        ref: "N",
        alt: "<DUP>",
        end: 7301,
      }),
    ).toEqual([
      { chrom: "chrX", start: 6950, end: 7050 },
      { chrom: "chrX", start: 7251, end: 7351 },
    ]);
  });

  test("a uniparental disomy has none", () => {
    expect(
      readsLoci({
        chrom: "chr15",
        pos: 1,
        ref: "N",
        alt: "<UPD>",
        end: 101991189,
      }),
    ).toEqual([]);
  });
});

describe("a locus in writing", () => {
  const locus = { chrom: "chr5", start: 49999950, end: 50000050 };

  test("groups its digits for a person", () => {
    expect(locusText(locus)).toBe("chr5:49,999,950-50,000,050");
  });

  test("has plain numbers for the viewer", () => {
    expect(locusQuery(locus)).toBe("chr5:49999950-50000050");
  });
});
