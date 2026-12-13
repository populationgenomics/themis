import { describe, expect, test } from "bun:test";
import fs from "node:fs";
import path from "node:path";
import {
  consequenceOf,
  consequencesUrl,
  readAnnotation,
  readConsequences,
  transcriptKey,
} from "./consequences";

// How the look-up reads what a variant does to each transcript, against GeneBe's recorded answer
// for the Broad Institute's example variant (fixtures/splice-lookup/genebe.json).

const RECORDED: unknown = JSON.parse(
  fs.readFileSync(
    path.join(
      import.meta.dir,
      "../../../../fixtures/splice-lookup/genebe.json",
    ),
    "utf8",
  ),
);

/** The consequences of an answer about one variant with `records` for its transcripts. */
const read = (records: unknown, variant: Record<string, unknown> = {}) =>
  readConsequences(200, {
    variants: [
      {
        chr: "1",
        pos: 1000,
        ref: "C",
        alt: "T",
        consequences: records,
        ...variant,
      },
    ],
  });

describe("GeneBe's recorded answer", () => {
  const consequences = readConsequences(200, RECORDED);
  if (consequences === null) throw new Error("the recording is not read");

  test("gives the consequence of a transcript the prediction services score, whatever its version", () => {
    expect(consequenceOf(consequences, "ENST00000438773.4")).toEqual({
      text: "splice acceptor variant",
      ensemblTerm: true,
    });
    expect(consequenceOf(consequences, "enst00000438773.9")).toEqual({
      text: "splice acceptor variant",
      ensemblTerm: true,
    });
  });

  test("gives the most severe of a transcript's several terms", () => {
    // The recording lists this transcript with splice_acceptor_variant and NMD_transcript_variant.
    expect(consequences.get("ENST00000976738")).toBe("splice_acceptor_variant");
  });

  test("gives none for a transcript it does not list", () => {
    expect(consequenceOf(consequences, "ENST09999990001.1")).toBeNull();
  });
});

describe("the consequence of a transcript", () => {
  test("is the most severe term, wherever the record lists it", () => {
    expect(
      read([
        {
          feature: "ENST1.2",
          consequences: [
            "intron_variant",
            "missense_variant",
            "splice_region_variant",
          ],
        },
      ])?.get("ENST1"),
    ).toBe("missense_variant");
  });

  test("is ranked over every record of the transcript, since GeneBe may list one twice", () => {
    expect(
      read([
        { feature: "ENST1.2", consequences: ["stop_gained"] },
        { feature: "ENST1.3", consequences: ["intron_variant"] },
      ])?.get("ENST1"),
    ).toBe("stop_gained");
  });

  test("ranks a term of GeneBe's own beside the Ensembl term it stands for, and marks it as none of Ensembl's", () => {
    const consequences = read([
      {
        feature: "ENST1.2",
        consequences: ["splice_region_variant", "disruptive_inframe_deletion"],
      },
    ]);
    if (consequences === null) throw new Error("not read");
    expect(consequenceOf(consequences, "ENST1.2")).toEqual({
      text: "disruptive inframe deletion",
      ensemblTerm: false,
    });
  });

  test("ranks a term in neither list after every ranked one", () => {
    expect(
      read([
        {
          feature: "ENST1.2",
          consequences: ["term_of_tomorrow", "sequence_variant"],
        },
      ])?.get("ENST1"),
    ).toBe("sequence_variant");
  });

  test("is left out for a record that names no transcript or states no term", () => {
    const consequences = read([
      { feature: null, consequences: ["stop_gained"] },
      { feature: "ENST2.1", consequences: [] },
      { feature: "ENST3.1" },
      { feature: "ENST4.1", consequences: ["intron_variant"] },
    ]);
    expect([...(consequences ?? [])]).toEqual([["ENST4", "intron_variant"]]);
  });
});

describe("an answer the page takes no consequence from", () => {
  test("is one with a warning, which describes another variant than the one asked about", () => {
    expect(
      read([{ feature: "ENST1.2", consequences: ["stop_gained"] }], {
        warning: "Reference allele does not match the reference sequence (T)",
      }),
    ).toBeNull();
  });

  test.each([
    ["an error status", 500, { variants: [{ consequences: [] }] }],
    ["no variant", 200, { variants: [] }],
    ["no list of variants", 200, { message: "unknown" }],
    ["records that are no list", 200, { variants: [{ consequences: "none" }] }],
    [
      "a term that is no text",
      200,
      {
        variants: [
          { consequences: [{ feature: "ENST1.2", consequences: [7] }] },
        ],
      },
    ],
    [
      "a transcript id that is no text",
      200,
      {
        variants: [
          { consequences: [{ feature: 7, consequences: ["stop_gained"] }] },
        ],
      },
    ],
  ])("is one with %s", (_, status, body) => {
    expect(readConsequences(status, body)).toBeNull();
  });

  test("an answer with a variant and no record is read, and holds no consequence", () => {
    expect(read(undefined)?.size).toBe(0);
  });
});

describe("why an answer holds no consequence", () => {
  test.each([
    ["no variant", 200, { variants: [] }],
    [
      "a warning",
      200,
      {
        variants: [
          {
            warning: "Reference allele does not match",
            consequences: [
              { feature: "ENST1.2", consequences: ["stop_gained"] },
            ],
          },
        ],
      },
    ],
  ])("is that GeneBe has none for the variant, for %s", (_, status, body) => {
    expect(readAnnotation(status, body)).toEqual({ kind: "none" });
  });

  test.each([
    ["an error status", 500, { variants: [{ consequences: [] }] }],
    ["no list of variants", 200, { message: "unknown" }],
    ["no JSON", 200, undefined],
    ["records that are no list", 200, { variants: [{ consequences: "none" }] }],
    [
      "a term that is no text",
      200,
      {
        variants: [
          { consequences: [{ feature: "ENST1.2", consequences: [7] }] },
        ],
      },
    ],
  ])("is that the answer failed, for %s", (_, status, body) => {
    expect(readAnnotation(status, body)).toEqual({ kind: "failed" });
  });
});

describe("a request for a variant's consequences", () => {
  test("asks GeneBe's call about the coordinates, for GRCh38", () => {
    expect(
      consequencesUrl("https://g.example/variant-relaxed", {
        chrom: "8",
        pos: 140300616,
        ref: "T",
        alt: "G",
      }),
    ).toBe(
      "https://g.example/variant-relaxed?variant=chr8-140300616-T-G&genome=hg38",
    );
  });

  test("names a transcript without its version, in upper case", () => {
    expect(transcriptKey("enst00000616016.5_7")).toBe("ENST00000616016");
  });
});
