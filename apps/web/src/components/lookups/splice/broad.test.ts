import { afterEach, describe, expect, test } from "bun:test";
import fs from "node:fs";
import path from "node:path";
import {
  failureText,
  fetchJson,
  isMainTranscript,
  mainTranscriptLabel,
  otherScoresUrl,
  predictionUrl,
  type ReferenceTranscript,
  readOtherScores,
  readPangolin,
  readPangolinReference,
  readSpliceAi,
  readSpliceAiReference,
  referenceUrl,
  type ScoredTranscript,
  sortedReferenceTranscripts,
  sortedTranscripts,
  type Transcript,
} from "./broad";

// How the look-up reads the Broad Institute's answers, against the recorded answers of the real
// services for that institute's own example variant (fixtures/splice-lookup), which the offline
// page replays too.

const recorded = (name: string): unknown =>
  JSON.parse(
    fs.readFileSync(
      path.join(import.meta.dir, "../../../../fixtures/splice-lookup", name),
      "utf8",
    ),
  );

const VARIANT = { chrom: "8", pos: 140300616, ref: "T", alt: "G" };

describe("the SpliceAI service's recorded answer", () => {
  const outcome = readSpliceAi(200, recorded("spliceai.json"));
  if (outcome.kind !== "answer") throw new Error("the recording is not read");
  const { answer } = outcome;

  test("names the variant as the service scored it", () => {
    expect([answer.chrom, answer.pos, answer.ref, answer.alt]).toEqual([
      "8",
      140300616,
      "T",
      "G",
    ]);
  });

  test("holds the four effects of the MANE Select transcript, as numbers", () => {
    const mane = answer.transcripts.find(
      (transcript) => transcript.priority === "MS",
    );
    expect(mane?.transcriptId).toBe("ENST00000438773.4");
    expect(mane?.geneName).toBe("TRAPPC9");
    expect(mane?.strand).toBe("-");
    expect(mane?.refseqIds).toEqual(["NM_001160372.4"]);
    expect(mane?.effects).toEqual({
      acceptorLoss: { delta: 0.827, position: -2, ref: 0.827, alt: 0 },
      donorLoss: { delta: 0.618, position: -147, ref: 0.915, alt: 0.297 },
      acceptorGain: { delta: 0.045, position: -32, ref: 0.013, alt: 0.058 },
      donorGain: { delta: 0, position: 66, ref: 0, alt: 0 },
    });
  });

  test("holds a transcript the service states no RefSeq accession for, with none", () => {
    const without = answer.transcripts.find(
      (transcript) => transcript.transcriptId === "ENST00000889109.2",
    );
    expect(without?.refseqIds).toEqual([]);
  });

  test("holds the changed positions of one transcript, for the genome view", () => {
    expect(answer.positionsOf).toEqual({
      transcriptId: "ENST00000438773.4",
      strand: "-",
    });
    expect(answer.positions[0]).toEqual({
      pos: 140300469,
      refAcceptor: 0,
      altAcceptor: 0,
      refDonor: 0.915,
      altDonor: 0.297,
    });
  });

  test("holds SAI-10k-calc's prediction for the transcript it read the scores of", () => {
    expect(answer.sai10k).toEqual({
      kind: "predictions",
      transcriptId: "ENST00000438773.4",
      aberrations: [
        {
          description: {
            label: "Exon 11 skipping",
            sizeBp: 146,
            sizeIsCoding: true,
            consequence: null,
            status: "frameshift",
            introducesStopCodon: true,
            extendsPastNativeStop: false,
          },
          frameshift: true,
          altScore: null,
          wtProtein: {
            prefixHiddenAa: 526,
            visibleAa: "LTLPPVPFTKLPIVRHVKLLNLPASLRPHK",
            changedAa: null,
            trailingVisibleAa: "",
            suffixHiddenAa: 592,
            totalAa: 1148,
          },
          alteredProtein: {
            prefixHiddenAa: 526,
            visibleAa: "LTLPPVPFTKLPIVR",
            changedAa: "FPVGSRRCV*",
            trailingVisibleAa: "",
            suffixHiddenAa: 0,
            totalAa: 550,
          },
        },
      ],
    });
  });
});

describe("the SAI-10k-calc part of a SpliceAI answer", () => {
  // The recorded answer's scores, without the part under test.
  const scores = Object.fromEntries(
    Object.entries(recorded("spliceai.json") as object).filter(
      ([field]) => !field.startsWith("sai10k"),
    ),
  );
  const sai10kOf = (part: Record<string, unknown>) => {
    const outcome = readSpliceAi(200, { ...scores, ...part });
    if (outcome.kind !== "answer") throw new Error("the scores are not read");
    return outcome.answer.sai10k;
  };
  const aberration = (label: string, altScore?: number) => ({
    description: { label, size_bp: 12, status: "in-frame" },
    frameshift: false,
    ...(altScore === undefined ? {} : { alt_score: altScore }),
  });

  test("with no aberration is a prediction of none", () => {
    expect(
      sai10kOf({
        sai10kPredictions: { aberrations: [], transcript_id: "ENST1.1" },
      }),
    ).toEqual({
      kind: "predictions",
      transcriptId: "ENST1.1",
      aberrations: [],
    });
  });

  test("lists cryptic sites by falling alternate score and leaves every other aberration in its place", () => {
    const sai10k = sai10kOf({
      sai10kPredictions: {
        aberrations: [
          aberration("Exon 3 skipping"),
          aberration("Partial exon 3 deletion", 0.21),
          aberration("Partial intron 2 retention", 0.64),
        ],
      },
    });
    if (sai10k.kind !== "predictions") throw new Error("no predictions");
    expect(
      sai10k.aberrations.map((one) => [one.description.label, one.altScore]),
    ).toEqual([
      ["Exon 3 skipping", null],
      ["Partial intron 2 retention", 0.64],
      ["Partial exon 3 deletion", 0.21],
    ]);
  });

  test("leaves out an aberration the service gives no description", () => {
    const sai10k = sai10kOf({
      sai10kPredictions: {
        aberrations: [
          { description: null, frameshift: true },
          aberration("Exon 3 skipping"),
        ],
      },
    });
    if (sai10k.kind !== "predictions") throw new Error("no predictions");
    expect(sai10k.aberrations.map((one) => one.description.label)).toEqual([
      "Exon 3 skipping",
    ]);
  });

  test("that the service says failed is the service's account of it", () => {
    expect(
      sai10kOf({
        sai10kPredictions: null,
        sai10kPredictionsError: "Internal error computing SAI-10k predictions.",
      }),
    ).toEqual({
      kind: "failed",
      message: "Internal error computing SAI-10k predictions.",
    });
  });

  test.each([
    ["left out", {}],
    ["null", { sai10kPredictions: null }],
  ])(
    "that is %s is no part, and the scores are read all the same",
    (_, part) => {
      const outcome = readSpliceAi(200, { ...scores, ...part });
      if (outcome.kind !== "answer") throw new Error("the scores are not read");
      expect(outcome.answer.sai10k).toEqual({ kind: "none" });
      expect(outcome.answer.transcripts).toHaveLength(6);
    },
  );

  test.each([
    ["a list", { sai10kPredictions: [] }],
    [
      "one whose aberrations are no list",
      { sai10kPredictions: { aberrations: "none" } },
    ],
    [
      "one with a label that is no text",
      {
        sai10kPredictions: {
          aberrations: [{ description: { label: 11 }, frameshift: false }],
        },
      },
    ],
  ])(
    "that is %s is a part the page does not read, apart from no part, and the scores are read all the same",
    (_, part) => {
      const outcome = readSpliceAi(200, { ...scores, ...part });
      if (outcome.kind !== "answer") throw new Error("the scores are not read");
      expect(outcome.answer.sai10k).toEqual({ kind: "unreadable" });
      expect(outcome.answer.transcripts).toHaveLength(6);
    },
  );
});

describe("the Pangolin service's recorded answer", () => {
  const outcome = readPangolin(200, recorded("pangolin.json"));
  if (outcome.kind !== "answer") throw new Error("the recording is not read");

  test("holds the loss, which the service signs, and the gain of a transcript", () => {
    expect(outcome.answer.transcripts[0].effects).toEqual({
      spliceLoss: { delta: -0.85, position: -2, ref: 0.902, alt: 0.052 },
      spliceGain: { delta: 0.289, position: 34, ref: 0.061, alt: 0.349 },
    });
  });

  test("holds each changed position's loss and gain scores", () => {
    expect(outcome.answer.positions[0]).toEqual({
      pos: 140300469,
      refLoss: 0.916,
      altLoss: 0.651,
      refGain: 0.912,
      altGain: 0.779,
    });
  });
});

describe("the SpliceAI service's recorded answer about a position with no alleles", () => {
  const outcome = readSpliceAiReference(
    200,
    recorded("spliceai-position.json"),
  );
  if (outcome.kind !== "answer") throw new Error("the recording is not read");
  const { answer } = outcome;

  test("names the position and no allele", () => {
    expect([answer.chrom, answer.pos]).toEqual(["8", 140300616]);
    expect(answer).not.toHaveProperty("ref");
  });

  test("holds the strongest acceptor and donor of the MANE Select transcript with the reference sequence, as numbers", () => {
    const mane = answer.transcripts.find(
      (transcript) => transcript.priority === "MS",
    );
    expect(mane?.transcriptId).toBe("ENST00000438773.4");
    expect(mane?.sites).toEqual({
      acceptor: { score: 0.827, position: -2 },
      donor: { score: 0.915, position: -147 },
    });
    expect(answer.transcripts).toHaveLength(6);
  });

  test("holds each scored position's acceptor and donor score on one transcript, for the genome view", () => {
    expect(answer.positionsOf).toEqual({
      transcriptId: "ENST00000438773.4",
      strand: "-",
    });
    expect(answer.positions).toEqual([
      { pos: 140300469, acceptor: 0, donor: 0.915 },
      { pos: 140300584, acceptor: 0.013, donor: 0 },
      { pos: 140300614, acceptor: 0.827, donor: 0 },
      { pos: 140300927, acceptor: 0, donor: 0.232 },
    ]);
  });
});

describe("the Pangolin service's recorded answer about a position with no alleles", () => {
  const outcome = readPangolinReference(
    200,
    recorded("pangolin-position.json"),
  );
  if (outcome.kind !== "answer") throw new Error("the recording is not read");
  const { answer } = outcome;

  test("holds the strongest splice site of its one transcript with the reference sequence", () => {
    expect(
      answer.transcripts.map((transcript) => [
        transcript.transcriptId,
        transcript.sites,
      ]),
    ).toEqual([
      ["ENST00000438773.4", { spliceSite: { score: 0.916, position: -147 } }],
    ]);
  });

  test("holds each scored position's score", () => {
    expect(answer.positions).toEqual([
      { pos: 140300469, score: 0.916 },
      { pos: 140300614, score: 0.902 },
      { pos: 140300927, score: 0.119 },
    ]);
  });
});

describe("an answer about a position that is not in the form the page reads", () => {
  test("a variant's answer is no position's answer, and the other way round", () => {
    expect(readSpliceAiReference(200, recorded("spliceai.json"))).toEqual({
      kind: "unreadable",
    });
    expect(readSpliceAi(200, recorded("spliceai-position.json"))).toEqual({
      kind: "unreadable",
    });
    expect(readPangolinReference(200, recorded("pangolin.json"))).toEqual({
      kind: "unreadable",
    });
  });

  test("a score that is markup makes the whole answer unreadable", () => {
    const body = recorded("pangolin-position.json") as { scores: object[] };
    expect(
      readPangolinReference(200, {
        ...body,
        scores: [{ ...body.scores[0], S_REF: "<b>0.9</b>" }],
      }),
    ).toEqual({ kind: "unreadable" });
  });

  test("the service's own error is its account, as for a variant", () => {
    expect(
      readSpliceAiReference(400, { error: "Invalid position: 8-0" }),
    ).toEqual({ kind: "error", message: "Invalid position: 8-0" });
  });
});

describe("the score look-up service's recorded answer", () => {
  test("holds the one score its tables have for the variant, and no failed table", () => {
    expect(readOtherScores(200, recorded("score-lookup.json"))).toEqual({
      kind: "answer",
      answer: {
        alphaMissense: undefined,
        primateAi3d: undefined,
        promoterAi: undefined,
        alphaGenomeAvi: { rawScore: 1.59, phredScore: 30.48 },
        failedTables: [],
      },
    });
  });

  test("an answer with every score and a failed table is read whole", () => {
    const outcome = readOtherScores(200, {
      variant: {},
      scores: {
        alphamissense: { score: 0.4321 },
        primateai3d: { percentile: 0.81, genePercentileThreshold: 0.77 },
        promoterai: { score: -0.12 },
      },
      errors: [{ table: "AlphaGenome AVI", message: "timed out" }],
    });
    expect(outcome).toMatchObject({
      kind: "answer",
      answer: {
        alphaMissense: { score: 0.4321 },
        primateAi3d: { percentile: 0.81, genePercentileThreshold: 0.77 },
        promoterAi: { score: -0.12 },
        failedTables: [{ table: "AlphaGenome AVI", message: "timed out" }],
      },
    });
  });
});

describe("an answer that is no scores", () => {
  const error = {
    variant: "8-140300616-A-G",
    source: "spliceai",
    error: "Unexpected reference allele: the hg38 reference is T",
    inputError: true,
  };

  test.each([200, 400])(
    "an error with status %p is the service's own account, whatever the status",
    (status) => {
      expect(readSpliceAi(status, error)).toEqual({
        kind: "error",
        message: "Unexpected reference allele: the hg38 reference is T",
      });
      expect(readPangolin(status, { ...error, source: "pangolin" })).toEqual({
        kind: "error",
        message: "Unexpected reference allele: the hg38 reference is T",
      });
    },
  );

  test("an error of blanks is no account, and the answer is read by its status", () => {
    expect(readOtherScores(503, { error: "  " })).toEqual({
      kind: "failed",
      status: 503,
    });
  });

  test("a score look-up answer without its list of failed tables is unreadable", () => {
    expect(readOtherScores(200, { variant: {}, scores: {} })).toEqual({
      kind: "unreadable",
    });
  });

  test("an error status with no account is a failure by its status", () => {
    expect(readSpliceAi(502, undefined)).toEqual({
      kind: "failed",
      status: 502,
    });
    expect(readOtherScores(500, { message: "x" })).toEqual({
      kind: "failed",
      status: 500,
    });
  });

  test.each<[string, (answer: Record<string, unknown>) => unknown]>([
    ["no list of transcripts", (answer) => ({ ...answer, scores: {} })],
    ["a position that is no number", (answer) => ({ ...answer, pos: "here" })],
    [
      "a score that is markup",
      (answer) => ({
        ...answer,
        scores: [
          { ...(answer.scores as object[])[0], DS_AG: "<img src=x onerror=1>" },
        ],
      }),
    ],
    [
      "a score over 1",
      (answer) => ({
        ...answer,
        scores: [{ ...(answer.scores as object[])[0], DS_AL: "5.000" }],
      }),
    ],
    [
      "a score written with an exponent",
      (answer) => ({
        ...answer,
        scores: [{ ...(answer.scores as object[])[0], DS_AL: "1e-1" }],
      }),
    ],
    [
      "an offset beyond the largest window",
      (answer) => ({
        ...answer,
        scores: [{ ...(answer.scores as object[])[0], DP_AL: 10_001 }],
      }),
    ],
    [
      "a strand that is neither",
      (answer) => ({
        ...answer,
        scores: [{ ...(answer.scores as object[])[0], t_strand: "?" }],
      }),
    ],
    [
      "a transcript rank it does not know",
      (answer) => ({
        ...answer,
        scores: [{ ...(answer.scores as object[])[0], t_priority: "ZZ" }],
      }),
    ],
    [
      "changed positions of no stated transcript",
      (answer) => ({ ...answer, allNonZeroScoresTranscriptId: undefined }),
    ],
  ])("an answer with %s is unreadable as a whole", (_, broken) => {
    const answer = recorded("spliceai.json") as Record<string, unknown>;
    expect(readSpliceAi(200, broken(answer))).toEqual({ kind: "unreadable" });
  });

  test.each<[string, unknown]>([
    ["no JSON", undefined],
    ["null", null],
    ["a string", "ok"],
    ["a number", 7],
    ["a list", []],
  ])("a 200 whose body is %s is unreadable", (_, body) => {
    expect(readSpliceAi(200, body)).toEqual({ kind: "unreadable" });
  });

  test("what the page says of each names the service, or is the service's own words", () => {
    expect(
      failureText("Pangolin", { kind: "error", message: "its words" }),
    ).toBe("its words");
    expect(failureText("Pangolin", { kind: "failed", status: 502 })).toContain(
      "Pangolin answered with an error",
    );
    expect(failureText("Pangolin", { kind: "unreadable" })).toContain(
      "Pangolin sent an answer that this page could not read",
    );
  });
});

describe("a request as the browser sends it", () => {
  const realFetch = globalThis.fetch;
  afterEach(() => {
    globalThis.fetch = realFetch;
  });

  test("carries no cookie and no referrer, and follows no redirect", async () => {
    const sent: RequestInit[] = [];
    globalThis.fetch = (async (_url: string, init: RequestInit) => {
      sent.push(init);
      return Response.json({ ok: true });
    }) as unknown as typeof fetch;

    const answer = await fetchJson(
      "https://s.example/spliceai/?variant=1-1000-A-G",
      new AbortController().signal,
    );

    expect(sent).toHaveLength(1);
    expect(sent[0]).toMatchObject({
      credentials: "omit",
      redirect: "error",
      referrerPolicy: "no-referrer",
    });
    expect(answer).toEqual({ status: 200, body: { ok: true } });
  });

  test("gives a body that is no JSON as none, with the status", async () => {
    globalThis.fetch = (async () =>
      new Response("<html>Bad Request</html>", {
        status: 400,
      })) as unknown as typeof fetch;
    expect(
      await fetchJson("https://s.example/", new AbortController().signal),
    ).toEqual({ status: 400, body: undefined });
  });
});

describe("a request to a service", () => {
  test("asks a prediction service for GRCh38, the basic gene set, and the options", () => {
    expect(
      predictionUrl("https://s.example/spliceai/", VARIANT, {
        distance: 50,
        mask: true,
      }),
    ).toBe(
      "https://s.example/spliceai/?hg=38&bc=basic&distance=50&mask=1&variant=8-140300616-T-G",
    );
  });

  test("is not made for a variant that makes it longer than the services take", () => {
    expect(
      predictionUrl(
        "https://s.example/spliceai/",
        { ...VARIANT, ref: "A".repeat(4000) },
        { distance: 500, mask: false },
      ),
    ).toBeNull();
  });

  test("asks a prediction service about a position with no alleles and no masking", () => {
    expect(
      referenceUrl(
        "https://spliceai.test/spliceai/",
        { chrom: "8", pos: 140300616 },
        50,
      ),
    ).toBe(
      "https://spliceai.test/spliceai/?hg=38&bc=basic&distance=50&variant=8-140300616",
    );
  });

  test("asks the score look-up by the variant's four parts", () => {
    expect(otherScoresUrl("https://s.example/", VARIANT)).toBe(
      "https://s.example/?hg=38&chrom=chr8&pos=140300616&ref=T&alt=G",
    );
  });
});

const transcript = (
  transcriptId: string,
  priority: Transcript["priority"],
  type = "protein_coding",
  delta = 0,
): ScoredTranscript<"only"> => ({
  geneName: "GENE1",
  geneId: "ENSG09999990001.1",
  transcriptId,
  refseqIds: [],
  priority,
  strand: "+",
  type,
  effects: { only: { delta, position: 1, ref: 0, alt: delta } },
});

describe("the transcripts of a table", () => {
  test("stand in the order of the Broad Institute's page", () => {
    const sorted = sortedTranscripts([
      transcript("plain-weak", "N", "protein_coding", 0.1),
      transcript("noncoding", "N", "lncRNA", 0.9),
      transcript("canonical", "C"),
      transcript("plain-strong", "N", "protein_coding", -0.7),
      transcript("mane-plus", "MP"),
      transcript("mane", "MS"),
    ]);
    expect(sorted.map((one) => one.transcriptId)).toEqual([
      "mane",
      "mane-plus",
      "canonical",
      "plain-strong",
      "plain-weak",
      "noncoding",
    ]);
  });

  test("of a position's answer stand in the same order, the stronger sites first among those that rank alike", () => {
    const scored = (
      transcriptId: string,
      priority: Transcript["priority"],
      score: number,
    ): ReferenceTranscript<"only"> => ({
      geneName: "GENE1",
      geneId: "ENSG09999990001.1",
      transcriptId,
      refseqIds: [],
      priority,
      strand: "+",
      type: "protein_coding",
      sites: { only: { score, position: 1 } },
    });
    const sorted = sortedReferenceTranscripts([
      scored("plain-weak", "N", 0.2),
      scored("plain-strong", "N", 0.9),
      scored("mane", "MS", 0.1),
    ]);
    expect(sorted.map((one) => one.transcriptId)).toEqual([
      "mane",
      "plain-strong",
      "plain-weak",
    ]);
  });

  test.each<[string, Transcript["priority"][], string | null]>([
    ["MANE Select where one is", ["N", "C", "MS"], "MANE Select"],
    ["MANE Plus Clinical else", ["N", "MP", "C"], "MANE Plus Clinical"],
    ["canonical else", ["N", "C"], "Canonical"],
    ["nothing where none has a rank", ["N", "N"], null],
  ])("the main transcript is called %s", (_, priorities, label) => {
    expect(
      mainTranscriptLabel([
        priorities.map((priority, index) => transcript(`t${index}`, priority)),
      ]),
    ).toBe(label);
  });

  test("a canonical transcript is a main one only in a table with no MANE Select transcript", () => {
    const canonical = transcript("canonical", "C");
    expect(isMainTranscript(canonical, [canonical])).toBe(true);
    expect(
      isMainTranscript(canonical, [canonical, transcript("mane", "MS")]),
    ).toBe(false);
    expect(isMainTranscript(transcript("plain", "N"), [canonical])).toBe(false);
  });
});
