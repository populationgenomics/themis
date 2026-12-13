import { describe, expect, test } from "bun:test";
import fs from "node:fs";
import path from "node:path";
import { readTranslation, translate, translationUrl } from "./genebe";

// How the look-up reads GeneBe's translation of a name, against GeneBe's recorded answer for the
// Broad Institute's example variant (fixtures/splice-lookup/genebe.json).

const RECORDED: unknown = JSON.parse(
  fs.readFileSync(
    path.join(
      import.meta.dir,
      "../../../../fixtures/splice-lookup/genebe.json",
    ),
    "utf8",
  ),
);
const NAME = "NM_001160372.4:c.1623-2A>C";

const translated = (variant: Record<string, unknown>, name = NAME) =>
  readTranslation(name, 200, { variants: [variant] });

describe("GeneBe's answer", () => {
  test("gives the recorded name its coordinates on GRCh38", () => {
    expect(readTranslation(NAME, 200, RECORDED)).toMatchObject({
      kind: "translated",
      coordinates: { chrom: "8", pos: 140300616, ref: "T", alt: "G" },
      note: null,
    });
  });

  test("carries what the same answer says the variant does to a transcript", () => {
    const translation = readTranslation(NAME, 200, RECORDED);
    if (translation.kind !== "translated") throw new Error("not translated");
    expect(translation.consequences?.get("ENST00000438773")).toBe(
      "splice_acceptor_variant",
    );
  });

  test("whose consequences are in no form the page reads translates the name all the same", () => {
    const translation = translated({
      chr: "1",
      pos: 1000,
      ref: "C",
      alt: "T",
      consequences: "none",
    });
    if (translation.kind !== "translated") throw new Error("not translated");
    expect(translation.consequences).toBeNull();
  });

  test("for an rs id says that GeneBe chose the allele", () => {
    const translation = translated(
      { chr: "17", pos: 43071077, ref: "T", alt: "A" },
      "rs1799966",
    );
    if (translation.kind !== "translated") throw new Error("not translated");
    expect(translation.note).toContain("GeneBe chose this allele");
  });

  test("with several variants for one name says that the first was taken", () => {
    const translation = readTranslation("GENE1 p.Ala2Val", 200, {
      variants: [
        { chr: "1", pos: 1000, ref: "C", alt: "T" },
        { chr: "1", pos: 1000, ref: "CG", alt: "TA" },
      ],
    });
    if (translation.kind !== "translated") throw new Error("not translated");
    expect(translation.coordinates.alt).toBe("T");
    expect(translation.note).toContain("GeneBe returned 2 variants");
  });

  test("with a warning is no translation, and the warning is shown", () => {
    const translation = translated({
      chr: "8",
      pos: 140300616,
      ref: "T",
      alt: "G",
      warning: "Reference allele does not match the reference sequence (T)",
    });
    expect(translation).toEqual({
      kind: "untranslated",
      message: `GeneBe translated "${NAME}" with this warning, so the page did not look up the variant: Reference allele does not match the reference sequence (T)`,
    });
  });

  test.each<[string, unknown]>([
    ["no variant", { variants: [] }],
    ["no list of variants", { message: "not found" }],
    ["nothing", undefined],
  ])("with %s says that GeneBe found no variant for the name", (_, body) => {
    const translation = readTranslation(NAME, 200, body);
    if (translation.kind !== "untranslated") throw new Error("translated");
    expect(translation.message).toContain("GeneBe found no variant for");
  });

  test.each<[string, Record<string, unknown>]>([
    [
      "an allele that is not bases",
      { chr: "8", pos: 5, ref: "T", alt: "<DEL>" },
    ],
    ["no position", { chr: "8", ref: "T", alt: "G" }],
    ["a position that is text", { chr: "8", pos: "5", ref: "T", alt: "G" }],
    [
      "a chromosome it does not know",
      { chr: "8_alt", pos: 5, ref: "T", alt: "G" },
    ],
  ])("with %s is an answer the page could not read", (_, variant) => {
    const translation = translated(variant);
    if (translation.kind !== "untranslated") throw new Error("translated");
    expect(translation.message).toContain("could not read GeneBe's answer");
  });

  test("under an error status is no translation, by the status", () => {
    const translation = readTranslation(NAME, 429, RECORDED);
    if (translation.kind !== "untranslated") throw new Error("translated");
    expect(translation.message).toContain("status 429");
  });
});

describe("a request to GeneBe", () => {
  test("carries the name as typed, for GRCh38", () => {
    expect(translationUrl("https://g.example/variant-relaxed", NAME)).toBe(
      "https://g.example/variant-relaxed?variant=NM_001160372.4%3Ac.1623-2A%3EC&genome=hg38",
    );
  });

  test("is one request, whose answer is the translation", async () => {
    const asked: string[] = [];
    const translation = await translate(
      "https://g.example/variant-relaxed",
      NAME,
      async (url) => {
        asked.push(url);
        return { status: 200, body: RECORDED };
      },
      new AbortController().signal,
    );
    expect(asked).toHaveLength(1);
    expect(translation.kind).toBe("translated");
  });
});
