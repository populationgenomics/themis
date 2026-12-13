import { describe, expect, test } from "bun:test";
import {
  type FormFields,
  fragmentOf,
  type Lookup,
  lookupOf,
  parseCoordinates,
  parseDistance,
  parsePosition,
  readFragment,
  type Unoffered,
  variantId,
  variantLabel,
} from "./variant-input";

describe("a variant typed as coordinates", () => {
  test.each([
    ["chr8-140300616-T-G", "8-140300616-T-G"],
    ["8:140300616 T>G", "8-140300616-T-G"],
    ["6  31740453  G  T", "6-31740453-G-T"],
    ["1:930130:C:G", "1-930130-C-G"],
    ["1-1042601-A-AGAGAG", "1-1042601-A-AGAGAG"],
    ["1-1042466-GGGC-G", "1-1042466-GGGC-G"],
    ["  chrx-1,234,567-a-c  ", "X-1234567-A-C"],
    ["chrMT-100-A-G", "MT-100-A-G"],
    ["8–140300616–T–G", "8-140300616-T-G"],
  ])("%p is read as %p", (typed, id) => {
    const coordinates = parseCoordinates(typed);
    if (coordinates === null) throw new Error("not read as coordinates");
    expect(variantId(coordinates)).toBe(id);
  });

  test.each([
    "NM_001089.3(ABCA3):c.875A>T (p.Glu292Val)",
    "NM_000249.4:c.116G>A",
    "rs1799966",
    "chr8:140300616",
    "chr8-140300616-T-G and more",
    "chr8-140300616-T-N",
    "8-0-T-G",
    "",
  ])("%p is not coordinates", (typed) => {
    expect(parseCoordinates(typed)).toBeNull();
  });

  test("the bases are kept as typed: a deletion written with extra bases stays as written", () => {
    expect(parseCoordinates("1-1000095-CGC-C")).toEqual({
      chrom: "1",
      pos: 1000095,
      ref: "CGC",
      alt: "C",
    });
  });

  test("a long allele is cut short for a person, and its length is said", () => {
    const label = variantLabel({
      chrom: "1",
      pos: 2000,
      ref: "A".repeat(31),
      alt: "A",
    });
    expect(label).toBe(`chr1:2000 ${"A".repeat(30)}… (31 bases)>A`);
  });
});

describe("a position typed with no alleles", () => {
  test.each([
    ["chr8:140300616", { chrom: "8", pos: 140300616 }],
    ["8-140300616", { chrom: "8", pos: 140300616 }],
    [" chrX 1,234,567 ", { chrom: "X", pos: 1234567 }],
    ["mt:100", { chrom: "MT", pos: 100 }],
  ])("%p is read as a position", (typed, position) => {
    expect(parsePosition(typed)).toEqual(position);
  });

  test.each([
    ["a variant with its alleles", "chr8-140300616-T-G"],
    ["a variant written with a colon and an arrow", "8:140300616 T>G"],
    ["a position with one allele after it", "chr8:140300616 T"],
    ["a position 0", "chr8:0"],
    ["an rs id", "rs1799966"],
    ["an HGVS name", "NM_001160372.4:c.1623-2A>C"],
  ])("%s is none", (_, typed) => {
    expect(parsePosition(typed)).toBeNull();
  });

  test("is no variant, so the two parses never both read one text", () => {
    expect(parseCoordinates("chr8:140300616")).toBeNull();
  });
});

describe("the max distance", () => {
  test.each([
    ["500", 500],
    [" 50 ", 50],
    ["10000", 10_000],
    ["1", 1],
  ])("%p is %p", (typed, distance) => {
    expect(parseDistance(typed)).toBe(distance);
  });

  test.each(["0", "10001", "-5", "5e2", "50.5", "", "five"])(
    "%p is no distance",
    (typed) => {
      expect(parseDistance(typed)).toBeNull();
    },
  );
});

describe("a filled-in form", () => {
  const FIELDS: FormFields = {
    variant: " chr8-140300616-T-G ",
    distance: "500",
    mask: false,
    refAlt: false,
  };

  test("asks for the look-up it states, with the variant as typed but for the spaces around it", () => {
    expect(lookupOf(FIELDS)).toEqual({
      lookup: {
        variant: "chr8-140300616-T-G",
        distance: 500,
        mask: false,
        refAlt: false,
      },
    });
  });

  test.each([
    ["no variant", { variant: "  " }, "Enter a variant."],
    [
      "the same allele twice",
      { variant: "chr8-140300616-T-T" },
      "REF and ALT are the same",
    ],
    ["a distance that is none", { distance: "far" }, "Max distance"],
    ["a distance over the limit", { distance: "10001" }, "Max distance"],
    [
      "a paragraph that is not coordinates",
      { variant: `the proband ${"x".repeat(200)}` },
      "did not send it to GeneBe",
    ],
    [
      "two lines that are not coordinates",
      { variant: "NM_000249.4:c.116G>A\nseen in the proband" },
      "did not send it to GeneBe",
    ],
  ])("with %s asks for nothing and says why", (_, changed, problem) => {
    const judged = lookupOf({ ...FIELDS, ...changed });
    if (!("problem" in judged)) throw new Error("expected a problem");
    expect(judged.problem).toContain(problem);
  });

  test("a position with no alleles is a look-up, kept as typed", () => {
    expect(lookupOf({ ...FIELDS, variant: "chr8:140300616" })).toEqual({
      lookup: {
        variant: "chr8:140300616",
        distance: 500,
        mask: false,
        refAlt: false,
      },
    });
  });

  test("a deletion of 300 bases written as coordinates is a look-up, long as it is", () => {
    const judged = lookupOf({
      ...FIELDS,
      variant: `1-2000-${"ACGT".repeat(75)}A-A`,
    });
    expect("lookup" in judged).toBe(true);
  });
});

describe("the look-up in the address", () => {
  const LOOKUP: Lookup = {
    variant: "NM_001089.3(ABCA3):c.875A>T (p.Glu292Val)",
    distance: 50,
    mask: true,
    refAlt: true,
  };

  /** The look-up that a link asks for, as the page takes it: the form the link fills in, judged. */
  const asked = (fragment: string): Lookup | null => {
    const { fields } = readFragment(fragment);
    if (fields === null) return null;
    const judged = lookupOf(fields);
    return "lookup" in judged ? judged.lookup : null;
  };

  test("is written in the form of the Broad Institute's page", () => {
    expect(
      fragmentOf({
        variant: "chr8-140300616-T-G",
        distance: 500,
        mask: false,
        refAlt: false,
      }),
    ).toBe(
      "#variant=chr8-140300616-T-G&hg=38&bc=basic&distance=500&mask=0&ra=0",
    );
  });

  test("is read back as it was written", () => {
    expect(asked(fragmentOf(LOOKUP))).toEqual(LOOKUP);
    expect(readFragment(fragmentOf(LOOKUP)).unoffered).toEqual([]);
  });

  test("keeps a plus of an HGVS offset, written bare in a link, as a plus", () => {
    expect(asked("#variant=NM_000249.4:c.116+1G>A&hg=38")?.variant).toBe(
      "NM_000249.4:c.116+1G>A",
    );
  });

  test("a link of the Broad Institute's page with only a variant gets that page's defaults", () => {
    expect(asked("#variant=chr8-140300616-T-G")).toEqual({
      variant: "chr8-140300616-T-G",
      distance: 500,
      mask: false,
      refAlt: false,
    });
  });

  test.each(["", "#", "#distance=50&mask=1", "#variant=%20"])(
    "%p fills in no form",
    (fragment) => {
      expect(readFragment(fragment)).toEqual({ fields: null, unoffered: [] });
    },
  );

  test.each<[string, Unoffered]>([
    ["hg=37", "genome"],
    ["hg=19", "genome"],
    ["hg=38&bc=comprehensive", "geneSet"],
  ])("a link with %s says what the page does not offer", (asks, unoffered) => {
    expect(readFragment(`#variant=1-1000-A-G&${asks}`).unoffered).toEqual([
      unoffered,
    ]);
  });

  test("a distance that is none in a link is carried into the form as written, where it is a problem", () => {
    const { fields } = readFragment("#variant=1-1000-A-G&distance=99999");
    expect(fields?.distance).toBe("99999");
    expect(asked("#variant=1-1000-A-G&distance=99999")).toBeNull();
  });
});
