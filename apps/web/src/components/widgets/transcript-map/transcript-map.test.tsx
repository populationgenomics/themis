import { expect, test } from "bun:test";
import { create, type MessageInitShape } from "@bufbuild/protobuf";
import { renderToStaticMarkup } from "react-dom/server";
import { TranscriptMapSchema } from "@/models/widgets";
import { TranscriptMapWidget } from "./transcript-map";

const COMMIT = "c41e".padEnd(40, "0");

type MapInit = MessageInitShape<typeof TranscriptMapSchema>;

/** The markup of the widget for a map of a one-exon transcript on GRCh38 with the tracks and the
 *  provenance given. */
function markupOf(
  tracks: MapInit["tracks"],
  provenance: MapInit["provenance"],
): string {
  const payload = create(TranscriptMapSchema, {
    transcript: {
      accession: "NM_900001.2",
      geneSymbol: "TSTFWD",
      protein: "NP_900001.2",
      genomeBuild: "GRCh38",
      chromosomeAccession: "NC_000099.1",
      strand: 1,
      codingLength: 90,
      cdsStart: 1,
      exons: [
        {
          start: 1,
          end: 90,
          genomic: { start: BigInt(1001), end: BigInt(1090) },
          runs: [{ start: 1, genomicStart: BigInt(1001), length: 90 }],
        },
      ],
    },
    tracks,
    provenance,
  });
  return renderToStaticMarkup(
    <TranscriptMapWidget
      payload={payload}
      asset={{ bytes: new Uint8Array(), mode: "100644" }}
      path="assets/map.binpb"
      drawnAt={COMMIT}
      revision={{
        analysisId: "an_1",
        tip: COMMIT,
        commit: COMMIT,
        curatorEmail: null,
        pinned: false,
      }}
      current
      onCitation={() => {}}
    />,
  );
}

/** The text of each line that the footer draws for a source, in the footer's order. */
function sourceLines(markup: string): string[] {
  return [...markup.matchAll(/<p data-map-source[^>]*>(.*?)<\/p>/g)].map(
    ([, line]) => (line ?? "").replace(/<[^>]+>/g, ""),
  );
}

test("the figure's key states how each track was made", () => {
  const markup = markupOf(
    [
      {
        label: "Deleted in family 2",
        content: {
          case: "genomicRegions",
          value: { spec: { method: "The paper's table 2" }, items: [] },
        },
      },
    ],
    [{ source: "test" }],
  );

  expect(markup).toMatch(
    /<dt[^>]*>Deleted in family 2<\/dt><dd[^>]*>The paper&#x27;s table 2<\/dd>/,
  );
});

test("the key's heading says that the record states how each track was made", () => {
  const markup = markupOf(
    [
      {
        label: "Candidate variants",
        content: {
          case: "variants",
          value: { spec: { method: "Placed from the tables" }, items: [] },
        },
      },
    ],
    [{ source: "test" }],
  );

  expect(markup).toContain("Track descriptions");
});

test("the footer draws every version that each source of the provenance states", () => {
  const markup = markupOf(
    [],
    [
      {
        source: "Transcript store",
        datasetVersions: [
          "RefSeq TST_2026-01",
          "store/tst-1",
          "genome/tst.fa",
          "reader 1.2.0",
          "reader-data 3.4.5",
        ],
      },
      {
        source: "Consequence service",
        datasetVersions: ["TST 116", "cache 9"],
      },
    ],
  );

  expect(sourceLines(markup)).toEqual([
    "Source Transcript store: RefSeq TST_2026-01, store/tst-1, genome/tst.fa, reader 1.2.0, reader-data 3.4.5",
    "Source Consequence service: TST 116, cache 9",
  ]);
});

test("the footer draws a source once however many calls with the same versions rest on it", () => {
  const markup = markupOf(
    [],
    [
      {
        source: "Consequence service",
        datasetVersions: ["TST 116"],
        query: "batch 1",
      },
      {
        source: "Consequence service",
        datasetVersions: ["TST 116"],
        query: "batch 2",
      },
      {
        source: "Consequence service",
        datasetVersions: ["TST 117"],
        query: "batch 3",
      },
    ],
  );

  expect(sourceLines(markup)).toEqual([
    "Source Consequence service: TST 116",
    "Source Consequence service: TST 117",
  ]);
});

test("the footer names the genome build of the transcript", () => {
  const markup = markupOf([], [{ source: "test" }]);

  expect(markup).toMatch(/<span[^>]*>GRCh38<\/span>/);
});
