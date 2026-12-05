import { expect, test } from "bun:test";
import { create, type MessageInitShape } from "@bufbuild/protobuf";
import { renderToStaticMarkup } from "react-dom/server";
import { GateLevel } from "@/gen/themis/rpc/gene_disease_pb";
import { Svcv4Classification_EntitySchema } from "@/models/widgets";
import { EntityValidity } from "./sections";

// What the routing shows the gate level to rest on, in each state a record can state it in: a
// curation whose level the builder looked up, a level the agent stated beside a curation or with
// none, and the two fields of a record written before `curation`.

/** The lines the entity's validity draws, one per element, as their text. */
function lines(
  entity: MessageInitShape<typeof Svcv4Classification_EntitySchema>,
  gateCapped = false,
): string[] {
  const html = renderToStaticMarkup(
    <EntityValidity
      entity={create(Svcv4Classification_EntitySchema, entity)}
      gateCapped={gateCapped}
    />,
  );
  return html
    .replace(/^<div[^>]*>|<\/div>$/g, "")
    .split("</div>")
    .map((line) =>
      line
        .replace(/<!-- -->/g, "")
        .replace(/<[^>]+>/g, "")
        .replace(/&#x27;/g, "'")
        .trim(),
    )
    .filter((line) => line !== "");
}

const SUBMISSION = {
  source: "GenCC",
  submitter: "Submitter Z",
  mondoId: "MONDO:9999900",
  diseaseLabel: "synthetic disorder",
  inheritanceTerm: "Autosomal dominant",
  validityClassification: "Supportive",
  rationale: "The submission is on the broader term.",
};

test("a curation whose level was looked up shows its source, its term and why it bears", () => {
  expect(
    lines({
      gateLevel: GateLevel.DEFINITIVE,
      curation: {
        ...SUBMISSION,
        source: "ClinGen Gene Validity",
        submitter: "",
        inheritanceTerm: "AD",
        validityClassification: "Definitive",
      },
    }),
  ).toEqual([
    "ClinGen Gene Validity: Definitive, gate Definitive",
    "Curated as synthetic disorder MONDO:9999900 · AD",
    "Why this curation The submission is on the broader term.",
  ]);
});

test("a level the agent stated beside a curation is marked as stated, with its reason", () => {
  expect(
    lines(
      {
        gateLevel: GateLevel.LIMITED,
        curation: SUBMISSION,
        gateLevelRationale: "Two families and no functional study.",
      },
      true,
    ),
  ).toEqual([
    "GenCC, Submitter Z: Supportive, gate Limited stated by the agent · the gate capped the class",
    "Curated as synthetic disorder MONDO:9999900 · Autosomal dominant",
    "Why this curation The submission is on the broader term.",
    "Why this level Two families and no functional study.",
  ]);
});

test("a level stated with no curation says that none is relied on", () => {
  expect(
    lines({
      gateLevel: GateLevel.MODERATE,
      gateLevelRationale: "No source curates the gene for this disease.",
    }),
  ).toEqual([
    "No curation relied on, gate Moderate stated by the agent",
    "Why this level No source curates the gene for this disease.",
  ]);
});

test("a record written before `curation` shows the source and classification it states", () => {
  expect(
    lines({
      gateLevel: GateLevel.STRONG,
      validitySource: "ClinGen Gene Validity",
      validityClassification: "Strong",
    }),
  ).toEqual(["ClinGen Gene Validity: Strong, gate Strong"]);
});

test.each([
  ["neither a curation, a reason nor the two earlier fields", {}],
  [
    "the earlier source without its classification",
    { validitySource: "ClinGen Gene Validity" },
  ],
  [
    "the earlier classification without its source",
    { validityClassification: "Strong" },
  ],
])("an entity stating %s does not draw", (_state, stated) => {
  expect(() => lines({ gateLevel: GateLevel.STRONG, ...stated })).toThrow(
    "the entity states no curation and no reason for its gate level",
  );
});
