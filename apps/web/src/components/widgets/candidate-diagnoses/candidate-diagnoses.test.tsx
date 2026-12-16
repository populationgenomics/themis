import {
  afterAll,
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  test,
} from "bun:test";
import {
  create,
  fromBinary,
  type MessageInitShape,
  toBinary,
} from "@bufbuild/protobuf";
import { AnySchema, anyPack, anyUnpack } from "@bufbuild/protobuf/wkt";
import {
  click,
  findAll,
  hover,
  install,
  MiniElement,
} from "@/components/minidom.test-support";
import { MolecularConsequence } from "@/gen/themis/evidence/models/evidence_pb";
import {
  AffectedStatus,
  DescribeProjectFamilyResponseSchema,
  FileSetKind,
  MemberSchema,
  Sex,
} from "@/models/sample-metadata";
import {
  CandidateDiagnoses_Gap_Block as Block,
  CandidateDiagnoses_MemberCall_Zygosity as CallZygosity,
  type CandidateDiagnoses,
  type CandidateDiagnoses_CandidateDiagnosisSchema,
  type CandidateDiagnoses_EntrySchema,
  type CandidateDiagnoses_GeneFactsSchema,
  type CandidateDiagnoses_VariantFactsSchema,
  type CandidateDiagnoses_VariantSchema,
  CandidateDiagnosesSchema,
  CandidateDiagnoses_PanelEntry_Confidence as Confidence,
  CandidateDiagnoses_Variant_Disomy as Disomy,
  CandidateDiagnoses_CandidateDiagnosis_Inheritance as Inheritance,
  CandidateDiagnoses_Variant_Origin as Origin,
  CandidateDiagnoses_Outcome as Outcome,
  CandidateDiagnoses_Variant_ParentOfOrigin as ParentOfOrigin,
  CandidateDiagnoses_CandidateDiagnosis_Phase as Phase,
  CandidateDiagnoses_PredictorScore_Predictor as Predictor,
  CandidateDiagnoses_Strength as Strength,
  CandidateDiagnoses_Verdict as Verdict,
  CandidateDiagnoses_Variant_Zygosity as Zygosity,
} from "@/models/widgets";
import { workspaceCopy } from "@/workspace-copy/client";
import { WidgetSurface } from "../embed";
import { FamilySurface, familyReads } from "../family/family.test-support";
import type { WidgetRevision } from "../revision";
import { WidgetStatesProvider } from "../widget-state";
import { CandidateDiagnosesWidget } from "./candidate-diagnoses";
import {
  AFFECTED_HELP,
  CALL_HELP,
  CLINVAR_HELP,
  CONSTRAINT_HELP,
  GENOMIC_CONSTRAINT_HELP,
  GENOTYPE_HELP,
  MANE_SELECT_HELP,
  MPC_HELP,
  ORIGIN_AXIS_HELP,
  ORIGIN_HELP,
  OUTCOME_AXIS_HELP,
  OUTCOME_HELP,
  PANELS_HELP,
  PHASE_AXIS_HELP,
  PHASE_HELP,
  PHENOTYPE_FIT_HELP,
  PREDICTOR_HELP,
  REGIONAL_MISSENSE_HELP,
  SEGREGATION_HELP,
  UNRATED_HELP,
  VARIANT_EVIDENCE_HELP,
} from "./help-text";

// The Candidates widget as a person meets it: the call on the list and the leading entry, each
// entry's diagnoses with their variants in columns, what opens a click and two clicks down, what a
// missing fact says of itself, and a curator's verdict, note and tick.

const COMMIT = "c41e".padEnd(40, "0");
const PATH = "assets/candidates.binpb";
const FAMILY = { projectId: "ds-a", familyId: "f-1" };

/** A trio: an affected son and his parents, each with one sample. */
const TRIO = create(DescribeProjectFamilyResponseSchema, {
  familyId: "f-1",
  externalId: "FAM-1",
  members: [
    {
      participantId: "p-1",
      externalId: "FAM-1-01",
      sex: Sex.MALE,
      affected: AffectedStatus.AFFECTED,
      motherParticipantId: "p-2",
      fatherParticipantId: "p-3",
      phenotypeTermsPresent: ["HP:0001250", "HP:0000407", "HP:9000001"],
      phenotypeTermLabels: [
        { termId: "HP:0001250", label: "Seizure" },
        { termId: "HP:0000407", label: "Sensorineural hearing impairment" },
        { termId: "HP:9000001", label: "A retired term", obsolete: true },
      ],
      samples: [{ sampleId: "s-1", sequencingType: "genome" }],
    },
    {
      participantId: "p-2",
      externalId: "FAM-1-02",
      sex: Sex.FEMALE,
      affected: AffectedStatus.UNAFFECTED,
      samples: [{ sampleId: "s-2", sequencingType: "genome" }],
    },
    {
      participantId: "p-3",
      externalId: "FAM-1-03",
      sex: Sex.MALE,
      affected: AffectedStatus.UNAFFECTED,
      samples: [{ sampleId: "s-3", sequencingType: "genome" }],
    },
  ],
  fileSets: [{ kind: FileSetKind.ALIGNED_READS, sampleIds: ["s-1"] }],
});

/** The trio with a second affected child, a daughter: affected members of one generation. */
const SIBS = create(DescribeProjectFamilyResponseSchema, {
  ...TRIO,
  members: [
    ...TRIO.members,
    create(MemberSchema, {
      participantId: "p-4",
      externalId: "FAM-1-04",
      sex: Sex.FEMALE,
      affected: AffectedStatus.AFFECTED,
      motherParticipantId: "p-2",
      fatherParticipantId: "p-3",
      samples: [{ sampleId: "s-4", sequencingType: "genome" }],
    }),
  ],
});

/** Three generations: an affected grandfather, his affected daughter and her affected son, with
 *  the son's unaffected father. The grandmother was not sequenced. */
const GENERATIONS = create(DescribeProjectFamilyResponseSchema, {
  familyId: "f-1",
  externalId: "FAM-1",
  members: [
    {
      participantId: "p-1",
      externalId: "FAM-1-01",
      sex: Sex.MALE,
      affected: AffectedStatus.AFFECTED,
      motherParticipantId: "p-2",
      fatherParticipantId: "p-3",
      samples: [{ sampleId: "s-1", sequencingType: "genome" }],
    },
    {
      participantId: "p-2",
      externalId: "FAM-1-02",
      sex: Sex.FEMALE,
      affected: AffectedStatus.AFFECTED,
      motherParticipantId: "p-6",
      fatherParticipantId: "p-5",
      samples: [{ sampleId: "s-2", sequencingType: "genome" }],
    },
    {
      participantId: "p-3",
      externalId: "FAM-1-03",
      sex: Sex.MALE,
      affected: AffectedStatus.UNAFFECTED,
      samples: [{ sampleId: "s-3", sequencingType: "genome" }],
    },
    {
      participantId: "p-5",
      externalId: "FAM-1-05",
      sex: Sex.MALE,
      affected: AffectedStatus.AFFECTED,
      samples: [{ sampleId: "s-5", sequencingType: "genome" }],
    },
    {
      participantId: "p-6",
      externalId: "FAM-1-06",
      sex: Sex.FEMALE,
      affected: AffectedStatus.UNAFFECTED,
    },
  ],
});

type VariantInit = Exclude<
  MessageInitShape<typeof CandidateDiagnoses_VariantSchema>,
  { $typeName: string }
>;
type DiagnosisInit = Exclude<
  MessageInitShape<typeof CandidateDiagnoses_CandidateDiagnosisSchema>,
  { $typeName: string }
>;
type EntryInit = MessageInitShape<typeof CandidateDiagnoses_EntrySchema>;
type FactsInit = Exclude<
  MessageInitShape<typeof CandidateDiagnoses_VariantFactsSchema>,
  { $typeName: string }
>;
type GeneInit = Exclude<
  MessageInitShape<typeof CandidateDiagnoses_GeneFactsSchema>,
  { $typeName: string }
>;
type ListInit = MessageInitShape<typeof CandidateDiagnosesSchema>;

const SOURCE = { name: "variants", versions: ["release 1"] };

/** What the widget says of a variant whose record holds scores and none of the policy's predictor. */
const NO_POLICY_SCORE =
  "The record holds no score of the predictor that the SVCv4 predictor policy selects.";

/** A heterozygous variant with no facts; a test gives it the origin and the evidence that it is
 *  about. */
function variant(init: VariantInit = {}): VariantInit {
  return {
    id: "v1",
    chrom: "chr5",
    pos: 50_000_000,
    ref: "G",
    alt: "A",
    zygosity: Zygosity.HETEROZYGOUS,
    origin: Origin.INHERITED,
    ...init,
  };
}

function diagnosis(init: DiagnosisInit = {}): DiagnosisInit {
  return {
    id: "d1",
    disease: "Example encephalopathy",
    ontologyId: "MONDO:9999901",
    inheritance: Inheritance.AUTOSOMAL_DOMINANT,
    variants: [variant()],
    ...init,
  };
}

function entry(init: EntryInit = {}): EntryInit {
  return { id: "e1", diagnoses: [diagnosis()], ...init };
}

/** A list of one entry of one diagnosis of one variant, unless a test states otherwise. */
function list(init: ListInit = {}): CandidateDiagnoses {
  return create(CandidateDiagnosesSchema, { ranked: [entry()], ...init });
}

/** A list whose one variant, on no gene, has the facts `evidence`, and states `stated`. */
function withEvidence(
  evidence: FactsInit,
  of: DiagnosisInit = {},
  stated: VariantInit = {},
): CandidateDiagnoses {
  return list({
    ranked: [
      entry({
        diagnoses: [
          diagnosis({
            variants: [variant({ facts: evidence, ...stated })],
            ...of,
          }),
        ],
      }),
    ],
  });
}

const GENE = "HGNC:99991";

/** A list whose one diagnosis rests on the gene `GENE`, which has the facts `gene`. */
function withGene(gene: GeneInit, of: DiagnosisInit = {}): CandidateDiagnoses {
  return list({
    ranked: [
      entry({
        diagnoses: [diagnosis({ hgncId: GENE, geneFacts: gene, ...of })],
      }),
    ],
  });
}

let dom: ReturnType<typeof install>;
let React: typeof import("react");
let createRoot: typeof import("react-dom/client").createRoot;
const unmounts: (() => void)[] = [];
const realPublish = workspaceCopy.publish;

beforeAll(async () => {
  dom = install();
  React = await import("react");
  ({ createRoot } = await import("react-dom/client"));
});

afterEach(() => {
  while (unmounts.length > 0) unmounts.pop()?.();
  workspaceCopy.publish = realPublish;
});

afterAll(() => {
  dom.uninstall();
});

async function settle(): Promise<void> {
  for (let turn = 0; turn < 3; turn++) {
    await React.act(
      async () => new Promise<void>((done) => setTimeout(done, 0)),
    );
  }
}

/** The widget drawn from `payload`: in an Analysis of the trio whose record the registry answers
 *  with, or of no family for `family: null`. `curatorEmail` is null for a revision that is only
 *  read. */
async function mount(
  payload: CandidateDiagnoses,
  {
    family = FAMILY,
    registry = TRIO,
    curatorEmail = "curator@example.org",
    current = true,
  }: {
    family?: { projectId: string; familyId: string } | null;
    /** The family's record that the registry answers with. */
    registry?: typeof TRIO;
    curatorEmail?: string | null;
    /** Whether the asset drawn is the one the revision's tip holds. */
    current?: boolean;
  } = {},
): Promise<MiniElement> {
  const revision: WidgetRevision = {
    analysisId: "an_1",
    tip: COMMIT,
    commit: COMMIT,
    curatorEmail,
    pinned: false,
  };
  const container = dom.document.createElement("div");
  dom.document.body.appendChild(container);
  const root = createRoot(container as unknown as Element);
  unmounts.push(() => {
    React.act(() => root.unmount());
    dom.document.body.removeChild(container);
  });
  await React.act(async () =>
    root.render(
      <FamilySurface family={family} reads={familyReads(registry)}>
        <WidgetSurface value={{ revision, onCitation: () => {} }}>
          <WidgetStatesProvider>
            <CandidateDiagnosesWidget
              payload={payload}
              asset={{
                bytes: toBinary(
                  AnySchema,
                  anyPack(CandidateDiagnosesSchema, payload),
                ),
                mode: "100644",
              }}
              path={PATH}
              drawnAt={COMMIT}
              revision={revision}
              current={current}
              onCitation={() => {}}
            />
          </WidgetStatesProvider>
        </WidgetSurface>
      </FamilySurface>,
    ),
  );
  await settle();
  return container;
}

function all(
  root: MiniElement,
  matches: (element: MiniElement) => boolean,
): MiniElement[] {
  return findAll(
    root,
    (node) => node instanceof MiniElement && matches(node),
  ) as MiniElement[];
}

function section(page: MiniElement, name: string): MiniElement {
  const [found] = all(
    page,
    (element) => element.getAttribute("data-section") === name,
  );
  if (found === undefined) throw new Error(`no section ${name}`);
  return found;
}

/** The text of `node` that is drawn in a widget wide enough for the variants' columns: all of it
 *  but help that opens on hover, text kept for a screen reader alone, and a column's heading
 *  before a value, which only a narrower widget draws. */
function drawn(node: MiniElement["childNodes"][number]): string {
  if (!(node instanceof MiniElement)) return node.textContent;
  const hidden =
    node.hasAttribute("hidden") ||
    node.hasAttribute("data-tooltip-text") ||
    node.hasAttribute("data-column-label") ||
    (node.getAttribute("class") ?? "").split(" ").includes("sr-only");
  return hidden ? "" : node.childNodes.map(drawn).join("");
}

/** The title line of the first diagnosis drawn. */
function titleLine(page: MiniElement): MiniElement {
  const [row] = all(page, (element) =>
    element.hasAttribute("data-disclosure-row"),
  );
  if (row === undefined) throw new Error("no title line");
  return row;
}

/** What the one text with help under `node` says on hover and on keyboard focus. Raises where
 *  `node` holds no such text, or one that the keyboard does not reach. */
function helpOn(node: MiniElement): string {
  const [text] = all(node, (element) =>
    element.hasAttribute("aria-describedby"),
  );
  if (text === undefined) throw new Error("no text with help");
  if (text.getAttribute("tabindex") !== "0") {
    throw new Error("the text with help takes no keyboard focus");
  }
  const [help] = all(
    node,
    (element) =>
      element.getAttribute("id") === text.getAttribute("aria-describedby"),
  );
  if (help === undefined) throw new Error("the help is not in the page");
  return help.textContent;
}

/** The heading that draws `name` under `node`. */
function heading(node: MiniElement, name: string): MiniElement {
  const [found] = all(
    node,
    (element) => element.tagName === "H5" && drawn(element) === name,
  );
  if (found === undefined) throw new Error(`no heading ${name}`);
  return found;
}

/** Opens the evidence of the first variant drawn, from the chevron on its line. */
async function openVariant(page: MiniElement): Promise<void> {
  const [chevron] = all(
    page,
    (element) =>
      element.getAttribute("data-disclosure")?.startsWith("Facts about ") ===
      true,
  );
  if (chevron === undefined) throw new Error("no variant's line to open");
  await React.act(async () => click(page, chevron));
}

async function toggle(page: MiniElement, label: string): Promise<void> {
  const [chevron] = all(
    page,
    (element) => element.getAttribute("data-disclosure") === label,
  );
  if (chevron === undefined) throw new Error(`no disclosure named ${label}`);
  await React.act(async () => click(page, chevron));
}

/** The rating labelled `label` of the first entry drawn. */
function rating(page: MiniElement, label: string): MiniElement {
  const [found] = all(
    page,
    (element) => element.getAttribute("data-rating") === label,
  );
  if (found === undefined) throw new Error(`no rating ${label}`);
  return found;
}

/** Whether a rating's passage is cut after its second line. The cut is the browser's, by the
 *  passage's class, so the class is all a page without layout shows of it. */
function clamped(passage: MiniElement): boolean {
  return (passage.getAttribute("class") ?? "")
    .split(" ")
    .includes("line-clamp-2");
}

/** Whether each of the two ratings of the first entry is cut. */
function cut(page: MiniElement): Record<string, boolean> {
  return {
    "Variant evidence": clamped(rating(page, "Variant evidence")),
    "Phenotype fit": clamped(rating(page, "Phenotype fit")),
  };
}

/** What each variant's line draws in its columns, in the order of the lines: six cells, the
 *  name, the consequence, the zygosity with its origin, ClinVar, the population and the scores. */
function variantLines(page: MiniElement): string[][] {
  return all(page, (element) => element.getAttribute("role") === "row")
    .map((row) =>
      all(row, (element) => element.getAttribute("role") === "cell").map(drawn),
    )
    .filter((cells) => cells.length >= 5);
}

/** The rows of the first population table under `node`, each as the text of its cells. */
function populationRows(node: MiniElement): string[][] {
  const [table] = all(node, (element) =>
    element.hasAttribute("data-population"),
  );
  if (table === undefined) throw new Error("no population table");
  return all(table, (element) => element.tagName === "TR")
    .slice(1)
    .map((row) =>
      all(
        row,
        (element) => element.tagName === "TH" || element.tagName === "TD",
      ).map(drawn),
    );
}

describe("the header of the list", () => {
  test("counts the entries and the candidates set aside", async () => {
    const page = await mount(
      list({
        ranked: [entry({ id: "e1" }), entry({ id: "e2" })],
        setAside: [{ candidate: "GENE9", reason: "too common" }],
      }),
    );
    expect(drawn(section(page, "header"))).toContain("2 entries, 1 set aside");
  });

  test("states the call on the list and the leading entry by gene and mode of inheritance", async () => {
    const page = await mount(
      list({
        outcome: Outcome.POSSIBLE_CANDIDATE,
        ranked: [
          entry({
            diagnoses: [
              diagnosis({
                id: "d1",
                hgncId: "HGNC:99991",
                geneFacts: { geneSymbol: "TST1" },
              }),
              diagnosis({
                id: "d2",
                hgncId: "HGNC:99992",
                geneFacts: { geneSymbol: "TST2" },
                inheritance: Inheritance.AUTOSOMAL_RECESSIVE,
                variants: [variant({ pos: 500 })],
              }),
            ],
          }),
        ],
      }),
    );
    expect(drawn(section(page, "outcome"))).toBe(
      "Possible candidateTST1 autosomal dominant and TST2 autosomal recessive",
    );
  });

  test.each([
    Outcome.STRONG_CANDIDATE,
    Outcome.POSSIBLE_CANDIDATE,
    Outcome.NO_STRONG_CANDIDATE,
  ] as const)(
    "says what the call %d means, in the help table's words",
    async (outcome) => {
      const page = await mount(list({ outcome }));
      expect(section(page, "outcome").textContent).toContain(
        `${OUTCOME_HELP[outcome]}${OUTCOME_AXIS_HELP}`,
      );
    },
  );

  test("draws no call for a list that states none", async () => {
    const page = await mount(list({ outcome: Outcome.UNSPECIFIED }));
    expect(drawn(section(page, "outcome"))).toBe(
      "Example encephalopathy autosomal dominant",
    );
  });

  test("draws the summary as text, never as markup", async () => {
    const page = await mount(list({ summary: "A <b>de novo</b> variant." }));
    expect(drawn(section(page, "header"))).toContain(
      "A <b>de novo</b> variant.",
    );
    expect(all(page, (element) => element.tagName === "B")).toEqual([]);
  });
});

describe("an empty list", () => {
  test("says that the search found no candidate", async () => {
    const page = await mount(
      create(CandidateDiagnosesSchema, {
        outcome: Outcome.NO_STRONG_CANDIDATE,
      }),
    );
    expect(drawn(page)).toContain(
      "The run searched and found no candidate diagnosis.",
    );
    expect(drawn(section(page, "header"))).toContain("no entries");
  });
});

describe("the entries", () => {
  test("are numbered in the list's order, with or between two of them", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({ id: "e1", diagnoses: [diagnosis({ disease: "First" })] }),
          entry({ id: "e2", diagnoses: [diagnosis({ disease: "Second" })] }),
        ],
      }),
    );
    const entries = all(page, (element) => element.hasAttribute("data-entry"));
    expect(entries.map((each) => each.getAttribute("data-entry"))).toEqual([
      "1",
      "2",
    ]);
    expect(drawn(entries[0])).toStartWith("1First");
    expect(drawn(entries[1])).toStartWith("or2Second");
  });

  test("hold several diagnoses under one caption, with and between them", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [
              diagnosis({ id: "d1", disease: "First" }),
              diagnosis({
                id: "d2",
                disease: "Second",
                variants: [variant({ pos: 500 })],
              }),
            ],
          }),
        ],
      }),
    );
    const [held] = all(page, (element) => element.hasAttribute("data-entry"));
    expect(drawn(held)).toStartWith("12 diagnoses, claimed togetherFirst");
    const [, second] = all(
      held,
      (element) => element.tagName === "LI" && element !== held,
    );
    expect(drawn(second)).toStartWith("andSecond");
  });

  test("name a diagnosis's heading by the entry's rank before the diagnosis itself", async () => {
    const page = await mount(list());
    const [title] = all(page, (element) => element.tagName === "H4");
    /** The text of `node` that a name is worked out from: all but what is hidden from everyone. */
    const spoken = (node: MiniElement["childNodes"][number]): string =>
      !(node instanceof MiniElement)
        ? node.textContent
        : node.hasAttribute("hidden")
          ? ""
          : node.childNodes.map(spoken).join("");
    const named = (title.getAttribute("aria-labelledby") ?? "")
      .split(" ")
      .map((id) =>
        spoken(all(page, (element) => element.getAttribute("id") === id)[0]),
      );
    expect(named).toEqual(["Rank 1:", "Example encephalopathy"]);
  });
});

describe("a diagnosis's title line", () => {
  test("states the gene, the disease and the mode of inheritance, and not the disease's ontology id", async () => {
    const page = await mount(withGene({ geneSymbol: "TST1" }));
    expect(drawn(titleLine(page))).toBe("TST1 Example encephalopathy AD");
  });

  test("says the disease's id in the help on the disease's name, which the keyboard reaches", async () => {
    const page = await mount(
      withGene({ geneSymbol: "TST1" }, { ontologyId: "MONDO:9999901" }),
    );
    const [title] = all(page, (element) => element.tagName === "H4");
    expect(helpOn(title)).toBe("Disease id MONDO:9999901");
  });

  test("draws the name of a disease that states no id as plain text, with no help", async () => {
    const page = await mount(
      withGene({ geneSymbol: "TST1" }, { ontologyId: "" }),
    );
    const [title] = all(page, (element) => element.tagName === "H4");
    expect({
      text: title.textContent,
      helps: all(title, (element) => element.hasAttribute("aria-describedby"))
        .length,
    }).toEqual({ text: "TST1 Example encephalopathy", helps: 0 });
  });

  test("names the mode of inheritance in full to a screen reader", async () => {
    const page = await mount(withGene({ geneSymbol: "TST1" }));
    expect(titleLine(page).textContent).toContain("autosomal dominant");
  });

  test("names a gene the diagnosis holds no facts about by its HGNC id", async () => {
    const page = await mount(
      list({
        ranked: [entry({ diagnoses: [diagnosis({ hgncId: "HGNC:99993" })] })],
      }),
    );
    expect(drawn(titleLine(page))).toBe("HGNC:99993 Example encephalopathy AD");
  });

  test("draws nothing of the gene's curations, which its evidence lists", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        validity: [
          {
            source: "GenCC",
            disease: "example syndrome 9",
            ontologyId: "MONDO:9999909",
            statements: [{ classification: "Definitive" }],
          },
        ],
        validitySource: SOURCE,
      }),
    );
    expect(drawn(titleLine(page))).toBe("TST1 Example encephalopathy AD");
  });

  test("counts the gene's panel entries at each confidence level, in PanelApp's order, and picks no level for the gene", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        panels: [
          { panel: "Example panel 1", confidence: Confidence.RED },
          { panel: "Example panel 2", confidence: Confidence.GREEN },
          { panel: "Example panel 3", confidence: Confidence.AMBER },
          { panel: "Example panel 4", confidence: Confidence.RED },
          { panel: "Example panel 5", confidence: Confidence.GREEN },
        ],
        panelsSource: SOURCE,
      }),
    );
    expect(drawn(titleLine(page))).toEndWith(
      "ADPanelApp gene entries: 2 Green, 1 Amber, 2 Red",
    );
  });

  test("counts the one panel entry of a gene with its level", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        panels: [{ panel: "Example panel 1", confidence: Confidence.RED }],
        panelsSource: SOURCE,
      }),
    );
    expect(drawn(titleLine(page))).toEndWith("ADPanelApp gene entries: 1 Red");
  });

  test("counts two entries of one panel that state two levels as entries, one at each level", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        panels: [
          { panel: "Example panel 1", confidence: Confidence.GREEN },
          { panel: "Example panel 1", confidence: Confidence.AMBER },
        ],
        panelsSource: SOURCE,
      }),
    );
    expect(drawn(titleLine(page))).toEndWith(
      "ADPanelApp gene entries: 1 Green, 1 Amber",
    );
  });

  test("counts two entries of one panel that state the same level and mode as two, as the chip's help says", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        panels: [
          {
            panel: "Example panel 1",
            confidence: Confidence.GREEN,
            inheritance: "Example mode of inheritance",
          },
          {
            panel: "Example panel 1",
            confidence: Confidence.GREEN,
            inheritance: "Example mode of inheritance",
          },
        ],
        panelsSource: SOURCE,
      }),
    );
    expect(drawn(titleLine(page))).toEndWith(
      "ADPanelApp gene entries: 2 Green",
    );
    expect(titleLine(page).textContent).toContain(
      "Every entry of the record is counted",
    );
  });

  test("says on the chip of the panel entries that the record does not state which panel bears on the diagnosis", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        panels: [{ panel: "Example panel 1", confidence: Confidence.GREEN }],
        panelsSource: SOURCE,
      }),
    );
    expect(titleLine(page).textContent).toContain(PANELS_HELP);
  });

  test("says that the PanelApp snapshot answered and holds no entry of the gene", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST3",
        validitySource: SOURCE,
        panelsSource: SOURCE,
      }),
    );
    expect(drawn(titleLine(page))).toBe(
      "TST3 Example encephalopathy ADNo gene entry on a PanelApp Australia panel",
    );
  });
});

describe("a variant's line", () => {
  test("draws each fact in its column", async () => {
    const page = await mount(
      withEvidence(
        {
          annotation: {
            hgvsC: "NM_000000.1:c.500G>A",
            hgvsP: "NP_000000.1:p.(Gly167Glu)",
            consequences: ["missense_variant"],
            source: SOURCE,
          },
          population: { source: SOURCE },
          scores: [
            {
              predictor: Predictor.ALPHAMISSENSE,
              score: 0.98,
              policyPick: true,
              source: SOURCE,
            },
          ],
        },
        {},
        { zygosity: Zygosity.HETEROZYGOUS, origin: Origin.DE_NOVO },
      ),
    );
    expect(variantLines(page)).toEqual([
      [
        "c.500G>A p.(Gly167Glu)",
        "missense",
        "het (de novo)",
        "—",
        "—",
        "AlphaMissense 0.98",
      ],
    ]);
  });

  describe("of an HGVS c. that writes out an insertion of 968 bases", () => {
    const WHOLE = `c.100_101ins${"A".repeat(48)}${"C".repeat(900)}${"G".repeat(16)}TTTT`;
    const CUT = `c.100_101ins${"A".repeat(48)}…${"G".repeat(16)}TTTT`;
    const LONG = withEvidence({
      annotation: { hgvsC: `NM_000000.1:${WHOLE}`, source: SOURCE },
    });

    test("draws the expression's first sixty and last twenty characters, and its length", async () => {
      const page = await mount(LONG);
      expect(variantLines(page)[0][0]).toBe(`${CUT} (980 characters)`);
    });

    test("holds the expression in full in a fold under the line", async () => {
      const page = await mount(LONG);
      const [fold] = all(
        page,
        (element) =>
          element.getAttribute("aria-label") === `HGVS c. in full, ${CUT}`,
      );
      await React.act(async () => click(page, fold));
      const [box] = all(
        page,
        (element) =>
          element.getAttribute("aria-labelledby") === fold.getAttribute("id"),
      );
      expect(box.textContent).toBe(WHOLE);
    });

    test("states the expression whole, with its accession, in the full evidence", async () => {
      const page = await mount(LONG);
      await openVariant(page);
      await toggle(page, `All evidence for ${CUT}`);
      expect(drawn(section(page, "all-evidence"))).toContain(
        `HGVS c.NM_000000.1:${WHOLE}HGVS p.`,
      );
    });
  });

  test("draws every consequence term of the annotation shortened, in the record's order", async () => {
    const page = await mount(
      withEvidence({
        annotation: {
          // Not the order of severity, so a widget that sorted the terms would fail.
          consequences: [
            "splice_region_variant",
            "missense_variant",
            "NMD_transcript_variant",
          ],
          source: SOURCE,
        },
      }),
    );
    expect(variantLines(page)[0][1]).toBe(
      "splice region, missense, NMD transcript",
    );
  });

  test("shortens a term that does not end in _variant by its underscores alone", async () => {
    const page = await mount(
      withEvidence({
        annotation: { consequences: ["stop_gained"], source: SOURCE },
      }),
    );
    expect(variantLines(page)[0][1]).toBe("stop gained");
  });

  test("heads the zygosity, with the origin in its column, and the scores, which stand in a row of their own, with none", async () => {
    const page = await mount(list());
    expect(
      all(
        page,
        (element) => element.getAttribute("role") === "columnheader",
      ).map(drawn),
    ).toEqual(["", "Consequence", "Zygosity", "ClinVar", "gnomAD", ""]);
  });

  test("says before a variant's scores, which no heading stands over, that they are predictors", async () => {
    const page = await mount(
      withEvidence({
        scores: [{ predictor: Predictor.REVEL, score: 0.5, source: SOURCE }],
      }),
    );
    const [cell] = all(
      page,
      (element) => element.getAttribute("role") === "cell",
    ).slice(5);
    expect(
      all(cell, (element) => element.hasAttribute("data-column-label"))
        .map((label) => label.textContent)
        .concat(drawn(cell)),
    ).toEqual(["Predictors", "REVEL 0.5"]);
  });

  test("names the cell of a variant's scores to a screen reader by a heading that is not drawn", async () => {
    const page = await mount(list());
    expect(
      all(
        page,
        (element) => element.getAttribute("role") === "columnheader",
      ).at(-1)?.textContent,
    ).toBe("Predictors");
  });

  test("names the zygosity and the origin to a screen reader as what the run states", async () => {
    const page = await mount(list());
    const headings = all(
      page,
      (element) => element.getAttribute("role") === "columnheader",
    );
    expect(headings[2].textContent).toBe(
      "ZygosityZygosity and origin, or a uniparental disomy's parent of origin and kind, as the run states them",
    );
  });

  test("puts a column's heading before its value where a narrow widget draws no headings", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [
              diagnosis({
                variants: [
                  variant({
                    zygosity: Zygosity.HOMOZYGOUS,
                    origin: Origin.BIPARENTAL,
                  }),
                ],
              }),
            ],
          }),
        ],
      }),
    );
    const [line] = all(
      page,
      (element) => element.getAttribute("role") === "row",
    )
      .map((row) =>
        all(row, (element) => element.getAttribute("role") === "cell"),
      )
      .filter((cells) => cells.length === 6);
    const labelled = (cell: MiniElement) =>
      all(cell, (element) => element.hasAttribute("data-column-label"))
        .map((label) => label.textContent)
        .concat(drawn(cell));
    expect(labelled(line[2])).toEqual(["Zygosity", "hom (biparental)"]);
  });

  test.each([
    Origin.DE_NOVO,
    Origin.MATERNAL,
    Origin.PATERNAL,
    Origin.BIPARENTAL,
    Origin.INHERITED,
  ] as const)(
    "says what the origin numbered %d means, in the help table's words",
    async (origin) => {
      const page = await mount(
        list({
          ranked: [
            entry({
              diagnoses: [diagnosis({ variants: [variant({ origin })] })],
            }),
          ],
        }),
      );
      const [cells] = all(
        page,
        (element) => element.getAttribute("role") === "row",
      )
        .map((row) =>
          all(row, (element) => element.getAttribute("role") === "cell"),
        )
        .filter((line) => line.length === 6);
      expect(cells[2].textContent).toContain(
        `${ORIGIN_HELP[origin]}${ORIGIN_AXIS_HELP}`,
      );
    },
  );

  test("says a uniparental disomy's parent of origin and kind in the zygosity's column, and no zygosity or origin", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [
              diagnosis({
                inheritance: Inheritance.IMPRINTED,
                variants: [
                  {
                    id: "v1",
                    chrom: "chr15",
                    pos: 1,
                    ref: "N",
                    alt: "<UPD>",
                    end: 101_991_189,
                    parentOfOrigin: ParentOfOrigin.PATERNAL,
                    disomy: Disomy.ISODISOMY,
                  },
                ],
              }),
            ],
          }),
        ],
      }),
    );
    expect(variantLines(page)).toEqual([
      [
        "chr15:1 <UPD>, end 101,991,189 (102 Mb)",
        "—",
        "paternal origin, isodisomy",
        "—",
        "—",
        "—",
      ],
    ]);
  });

  test("draws one line for each variant of a diagnosis of many, in the record's order", async () => {
    const positions = [100, 200, 300, 400, 500, 600, 700, 800, 900];
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [
              diagnosis({
                phase: Phase.TRANS,
                variants: positions.map((pos) =>
                  variant({ id: `v${pos}`, pos }),
                ),
              }),
            ],
          }),
        ],
      }),
    );
    expect(variantLines(page).map((cells) => cells[0])).toEqual([
      "chr5:100 G > A",
      "chr5:200 G > A",
      "chr5:300 G > A",
      "chr5:400 G > A",
      "chr5:500 G > A",
      "chr5:600 G > A",
      "chr5:700 G > A",
      "chr5:800 G > A",
      "chr5:900 G > A",
    ]);
  });

  test("draws a variant the record does not annotate as the row of a call file", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [
              diagnosis({
                variants: [
                  variant({
                    chrom: "chr6",
                    pos: 60_000_060,
                    ref: "AC",
                    alt: "A",
                  }),
                ],
              }),
            ],
          }),
        ],
      }),
    );
    expect(variantLines(page)[0][0]).toBe("chr6:60,000,060 AC > A");
  });

  test("draws a structural variant by its symbolic allele, its end and its length", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [
              diagnosis({
                inheritance: Inheritance.AUTOSOMAL_RECESSIVE,
                variants: [
                  variant({
                    chrom: "chr4",
                    pos: 5_000_100,
                    ref: "A",
                    alt: "<DEL>",
                    end: 5_000_950,
                    zygosity: Zygosity.HOMOZYGOUS,
                  }),
                ],
              }),
            ],
          }),
        ],
      }),
    );
    expect(variantLines(page)[0].slice(0, 3)).toEqual([
      "chr4:5,000,100 <DEL>, end 5,000,950 (850 bp)",
      "—",
      "hom (inherited)",
    ]);
  });

  test.each([
    Inheritance.AUTOSOMAL_DOMINANT,
    Inheritance.AUTOSOMAL_RECESSIVE,
    Inheritance.X_LINKED_RECESSIVE,
  ])(
    "says the population by the joint frequency and the joint homozygotes, with no word before them, and by a callset's hemizygotes, under the mode of inheritance numbered %d as under any",
    async (inheritance) => {
      const page = await mount(
        withEvidence(
          {
            population: {
              joint: {
                alleleCount: BigInt(9421),
                homozygotes: BigInt(14),
                frequency: 0.0071,
              },
              exomes: {
                alleleCount: BigInt(9000),
                alleleNumber: BigInt(1_461_000),
                hemizygotes: BigInt(7),
              },
              source: SOURCE,
            },
          },
          { inheritance },
        ),
      );
      expect(variantLines(page)[0][4]).toBe("0.0071 (14 hom, exomes 7 hemi)");
    },
  );

  test("works out no joint frequency from a callset's count and allele number", async () => {
    const page = await mount(
      withEvidence({
        population: {
          joint: { alleleCount: BigInt(9421), homozygotes: BigInt(14) },
          exomes: {
            alleleCount: BigInt(9421),
            alleleNumber: BigInt(1_613_870),
          },
          source: SOURCE,
        },
      }),
    );
    expect(variantLines(page)[0][4]).toBe("9,421 alleles (14 hom)");
  });

  test("states a joint count of 0 homozygotes that the source states", async () => {
    const page = await mount(
      withEvidence({
        population: {
          joint: {
            alleleCount: BigInt(1),
            homozygotes: BigInt(0),
            frequency: 0.0000037,
          },
          source: SOURCE,
        },
      }),
    );
    expect(variantLines(page)[0][4]).toBe("3.7e-6 (0 hom)");
  });

  test("says a block without joint counts by each callset's count, over the callset's allele number where it states one, and adds up none", async () => {
    const page = await mount(
      withEvidence({
        population: {
          exomes: { alleleCount: BigInt(3), alleleNumber: BigInt(20_000) },
          genomes: { alleleCount: BigInt(1) },
          source: SOURCE,
        },
      }),
    );
    expect(variantLines(page)[0][4]).toBe(
      "exomes 3 of 20,000 alleles, genomes 1 allele",
    );
  });

  test("states the hemizygotes of each callset that states them, by the callset's name, and no sum of them", async () => {
    const page = await mount(
      withEvidence({
        population: {
          joint: { alleleCount: BigInt(40), frequency: 0.000031 },
          exomes: {
            alleleCount: BigInt(31),
            alleleNumber: BigInt(1_100_000),
            hemizygotes: BigInt(12),
          },
          genomes: {
            alleleCount: BigInt(9),
            alleleNumber: BigInt(110_000),
            hemizygotes: BigInt(0),
          },
          source: SOURCE,
        },
      }),
    );
    expect(variantLines(page)[0][4]).toBe(
      "3.1e-5 (exomes 12 hemi, genomes 0 hemi)",
    );
  });

  test("says in the help on the population what the joint line and each callset state", async () => {
    const page = await mount(
      withEvidence({
        population: {
          joint: { alleleCount: BigInt(5), frequency: 0.0000041 },
          exomes: { alleleCount: BigInt(5), alleleNumber: BigInt(1_210_000) },
          source: SOURCE,
        },
      }),
    );
    const cells = all(
      page,
      (element) => element.getAttribute("role") === "cell",
    );
    expect(cells[4].textContent).toContain(
      "Total: 5 alleles, frequency 4.1e-6Exomes: 5 of 1,210,000 allelesGenomes: the callset does not hold the allele",
    );
  });

  test.each([
    [0.9894, "0.9894"],
    [0.5, "0.5"],
    [29.44, "29.44"],
    [-0.3812, "-0.3812"],
  ])(
    "prints the score %d as the record states it, %s, on the line, on the card and in the full evidence",
    async (score, stated) => {
      const page = await mount(
        withEvidence({
          scores: [
            {
              predictor: Predictor.ALPHAMISSENSE,
              score,
              policyPick: true,
              source: SOURCE,
            },
          ],
        }),
      );
      expect(variantLines(page)[0][5]).toContain(`AlphaMissense ${stated}`);
      await openVariant(page);
      const card = section(page, "variant-evidence");
      expect(drawn(card)).toContain(`AlphaMissense ${stated}`);
      await toggle(page, "All evidence for chr5:50,000,000 G>A");
      const [row] = all(
        section(page, "all-evidence"),
        (element) =>
          element.tagName === "TR" &&
          drawn(element).startsWith("AlphaMissense"),
      );
      expect(drawn(row)).toContain(`${stated}selected`);
    },
  );

  /** The cell of the scores on the first variant's line. */
  const scoresCell = (page: MiniElement): MiniElement =>
    all(page, (element) => element.getAttribute("role") === "cell")[5];

  test("draws a splicing score where the record holds no score of the policy's predictor", async () => {
    const page = await mount(
      withEvidence({
        annotation: {
          consequences: ["splice_region_variant"],
          source: SOURCE,
        },
        scores: [
          { predictor: Predictor.SPLICEAI_MAX, score: 0.9, source: SOURCE },
          { predictor: Predictor.REVEL, score: 0.12, source: SOURCE },
        ],
      }),
    );
    expect(drawn(scoresCell(page))).toBe("SpliceAI2 (max Δ) 0.9 REVEL 0.12");
  });

  test("writes SpliceAI2's name on the variant's line as plain text, with no link", async () => {
    const page = await mount(
      withEvidence({
        scores: [
          { predictor: Predictor.SPLICEAI_MAX, score: 0.9, source: SOURCE },
        ],
      }),
    );
    const cell = scoresCell(page);
    expect(drawn(cell)).toBe("SpliceAI2 (max Δ) 0.9");
    expect(all(cell, (element) => element.tagName === "A")).toEqual([]);
  });

  /** The lines of the predictor scores in the first variant's opened facts. */
  async function scoreLines(page: MiniElement): Promise<MiniElement[]> {
    await openVariant(page);
    const [scores] = all(
      section(page, "variant-evidence"),
      (element) => element.getAttribute("aria-label") === "Predictor scores",
    );
    if (scores === undefined) throw new Error("no list of predictor scores");
    return all(scores, (element) => element.tagName === "LI");
  }

  /** Each link under `lines` as the line it stands on, its text, its address and its target. */
  const lineLinks = (lines: MiniElement[]): (string | null)[][] =>
    lines.flatMap((line) =>
      all(line, (element) => element.tagName === "A").map((link) => [
        drawn(line),
        drawn(link),
        link.getAttribute("href"),
        link.getAttribute("target"),
      ]),
    );

  test("links Themis's splice look-up page for the variant beside the SpliceAI2 score of its opened facts, in a new tab, and beside no other score", async () => {
    const page = await mount(
      withEvidence({
        scores: [
          { predictor: Predictor.REVEL, score: 0.12, source: SOURCE },
          { predictor: Predictor.SPLICEAI_MAX, score: 0.9, source: SOURCE },
        ],
      }),
    );
    expect(lineLinks(await scoreLines(page))).toEqual([
      [
        "SpliceAI2 (max Δ) 0.9Splice look-up",
        "Splice look-up",
        "/lookups/splice#variant=chr5-50000000-G-A",
        "_blank",
      ],
    ]);
  });

  test("says in the help on the link to the splice look-up page that SpliceAI1 scores are on a different scale", async () => {
    const page = await mount(
      withEvidence({
        scores: [
          { predictor: Predictor.SPLICEAI_MAX, score: 0.9, source: SOURCE },
        ],
      }),
    );
    const [line] = await scoreLines(page);
    const [link] = all(line, (element) => element.tagName === "A");
    const [help] = all(
      line,
      (element) =>
        element.getAttribute("id") === link.getAttribute("aria-describedby"),
    );
    expect(help?.textContent).toBe(
      "Opens Themis's splice look-up page for this variant in a new tab. The page shows SpliceAI2 scores for all four effects. It also shows SpliceAI1 and Pangolin scores, which the browser fetches from the Broad Institute's public services. SpliceAI1 scores are on a different scale from the SpliceAI2 score shown here.",
    );
  });

  test("draws no link to the splice look-up page for a variant on chrM, which its predictors do not score", async () => {
    const page = await mount(
      withEvidence(
        {
          scores: [
            { predictor: Predictor.SPLICEAI_MAX, score: 0.9, source: SOURCE },
          ],
        },
        {},
        { chrom: "chrM", pos: 5000 },
      ),
    );
    const lines = await scoreLines(page);
    expect(lines.map(drawn)).toEqual(["SpliceAI2 (max Δ) 0.9"]);
    expect(lineLinks(lines)).toEqual([]);
  });

  test("marks the policy's score among the scores, and says in the help on it whose it is and its points", async () => {
    const page = await mount(
      withEvidence({
        scores: [
          { predictor: Predictor.REVEL, score: 0.94, source: SOURCE },
          {
            predictor: Predictor.ALPHAMISSENSE,
            score: 0.9894,
            policyPick: true,
            points: "4.0",
            source: SOURCE,
          },
          { predictor: Predictor.SPLICEAI_MAX, score: 0.02, source: SOURCE },
        ],
      }),
    );
    const cell = scoresCell(page);
    expect(drawn(cell)).toBe(
      "REVEL 0.94 AlphaMissense 0.9894 SpliceAI2 (max Δ) 0.02",
    );
    expect(
      all(cell, (element) => element.hasAttribute("data-policy-pick")).map(
        drawn,
      ),
    ).toEqual(["AlphaMissense 0.9894"]);
    expect(cell.textContent).toContain(
      "AlphaMissense is the predictor that the SVCv4 predictor policy selects for this gene. Its SVCv4 threshold table gives this score +4 initial points.",
    );
  });

  test.each([
    ["4.0", "strong"],
    ["2.0", "strong"],
    ["1.0", "moderate"],
    ["0.0", "neutral"],
    ["-1.0", "against"],
  ])(
    "colours the policy's score of %s initial points as %s, and no other score",
    async (points, support) => {
      const page = await mount(
        withEvidence({
          scores: [
            { predictor: Predictor.REVEL, score: 0.94, source: SOURCE },
            {
              predictor: Predictor.ALPHAMISSENSE,
              score: 0.5,
              policyPick: true,
              points,
              source: SOURCE,
            },
          ],
        }),
      );
      expect(
        all(scoresCell(page), (element) =>
          element.hasAttribute("data-support"),
        ).map((element) => [
          drawn(element),
          element.getAttribute("data-support"),
          (element.getAttribute("class") ?? "").includes(
            `text-support-${support}`,
          ),
        ]),
      ).toEqual([["0.5", support, true]]);
    },
  );

  test("leaves a policy's score that the record states no points for uncoloured", async () => {
    const page = await mount(
      withEvidence({
        scores: [
          {
            predictor: Predictor.REVEL,
            score: 0.41,
            policyPick: true,
            source: SOURCE,
          },
        ],
      }),
    );
    expect(
      all(scoresCell(page), (element) => element.hasAttribute("data-support")),
    ).toEqual([]);
  });

  test("says in the help on a policy's score without points that its table does not cover the score", async () => {
    const page = await mount(
      withEvidence({
        scores: [
          {
            predictor: Predictor.REVEL,
            score: 0.41,
            policyPick: true,
            source: SOURCE,
          },
        ],
      }),
    );
    expect(drawn(scoresCell(page))).toBe("REVEL 0.41");
    expect(scoresCell(page).textContent).toContain(
      "REVEL is the predictor that the SVCv4 predictor policy selects for this gene. Its SVCv4 threshold table does not cover this score.",
    );
  });

  test("draws all five scores of a variant that has five, in the record's order", async () => {
    const page = await mount(
      withEvidence({
        scores: [
          {
            predictor: Predictor.ALPHAMISSENSE,
            score: 0.71,
            policyPick: true,
            points: "1.0",
            source: SOURCE,
          },
          {
            predictor: Predictor.ALPHAMISSENSE_ISOFORM,
            score: 0.66,
            source: SOURCE,
          },
          { predictor: Predictor.REVEL, score: 0.52, source: SOURCE },
          {
            predictor: Predictor.ALPHAMISSENSE_MAX,
            score: 0.83,
            source: SOURCE,
          },
          { predictor: Predictor.SPLICEAI_MAX, score: 0.31, source: SOURCE },
        ],
      }),
    );
    expect(drawn(scoresCell(page))).toBe(
      "AlphaMissense 0.71 AlphaMissense (isoform prediction) 0.66 REVEL 0.52 AlphaMissense (max over transcripts) 0.83 SpliceAI2 (max Δ) 0.31",
    );
  });

  test("puts one dash in the place of a consequence the annotation lacks, with the reason the annotation's line gives", async () => {
    const page = await mount(
      withEvidence({
        annotation: { hgvsG: "NC_000005.10:g.50000000G>A", source: SOURCE },
        gaps: [
          {
            block: Block.ANNOTATION,
            reason: "The tables hold no transcript of a gene here.",
          },
        ],
      }),
    );
    const [line] = all(
      page,
      (element) => element.getAttribute("role") === "row",
    )
      .map((row) =>
        all(row, (element) => element.getAttribute("role") === "cell"),
      )
      .filter((cells) => cells.length === 6);
    expect(line[1].textContent).toBe(
      "—The tables hold no transcript of a gene here.",
    );
  });

  test("puts a dash in the place of a block the record lacks, with the reason its line gives", async () => {
    const page = await mount(
      withEvidence({
        gaps: [
          {
            block: Block.POPULATION,
            reason: "No source of this block covers this variant.",
          },
        ],
      }),
    );
    const [line] = all(
      page,
      (element) => element.getAttribute("role") === "row",
    )
      .map((row) =>
        all(row, (element) => element.getAttribute("role") === "cell"),
      )
      .filter((cells) => cells.length === 6);
    expect(drawn(line[4])).toBe("—");
    expect(line[4].textContent).toContain(
      "No source of this block covers this variant.",
    );
  });

  test("says that the record holds no such block where no line says why", async () => {
    const page = await mount(list());
    const cells = all(
      page,
      (element) => element.getAttribute("role") === "cell",
    );
    expect(cells[4].textContent).toContain(
      "The record holds no population count for this variant.",
    );
  });

  test("marks a block that is there and lacks something, with what it lacks", async () => {
    const page = await mount(
      withEvidence({
        population: { joint: { alleleCount: BigInt(3) }, source: SOURCE },
        gaps: [
          {
            block: Block.POPULATION,
            reason: "The tables state no allele number.",
          },
        ],
      }),
    );
    const cells = all(
      page,
      (element) => element.getAttribute("role") === "cell",
    );
    expect(drawn(cells[4])).toBe("3 alleles");
    expect(cells[4].textContent).toContain(
      "The tables state no allele number.",
    );
  });

  test.each([
    [Phase.TRANS, "trans"],
    [Phase.CIS, "cis"],
    [Phase.UNKNOWN, "unknown"],
  ] as const)(
    "states the phase numbered %d of three variants under their lines, in its word and what the word says of them",
    async (phase, word) => {
      const page = await mount(
        list({
          ranked: [
            entry({
              diagnoses: [
                diagnosis({
                  inheritance: Inheritance.AUTOSOMAL_RECESSIVE,
                  phase,
                  variants: [
                    variant({ id: "v1" }),
                    variant({ id: "v2", pos: 500 }),
                    variant({ id: "v3", pos: 900 }),
                  ],
                }),
              ],
            }),
          ],
        }),
      );
      const [line] = all(page, (element) => element.hasAttribute("data-phase"));
      expect(drawn(line)).toBe(`Phase ${word}${PHASE_HELP[phase]}`);
      expect(line.textContent).toContain(PHASE_AXIS_HELP);
    },
  );

  test("draws no phase under the one line of a diagnosis that states none", async () => {
    const page = await mount(list());
    expect(all(page, (element) => element.hasAttribute("data-phase"))).toEqual(
      [],
    );
  });

  /** A diagnosis of two heterozygous variants on one chromosome, of the phase and origins given. */
  const phased = (
    phase: Phase,
    first: Origin,
    second: Origin,
  ): CandidateDiagnoses =>
    list({
      ranked: [
        entry({
          diagnoses: [
            diagnosis({
              inheritance: Inheritance.AUTOSOMAL_RECESSIVE,
              phase,
              variants: [
                variant({ id: "v1", origin: first }),
                variant({ id: "v2", pos: 500, origin: second }),
              ],
            }),
          ],
        }),
      ],
    });

  test.each([
    [Phase.TRANS, Origin.MATERNAL, Origin.PATERNAL, "trans"],
    [Phase.CIS, Origin.PATERNAL, Origin.PATERNAL, "cis"],
    [Phase.UNKNOWN, Origin.MATERNAL, Origin.DE_NOVO, "unknown"],
    [Phase.TRANS, Origin.UNKNOWN, Origin.UNKNOWN, "trans"],
    [Phase.CIS, Origin.MATERNAL, Origin.PATERNAL, "cis"],
  ] as const)(
    "states the phase numbered %d that the record states, whatever the origins %d and %d of its variants",
    async (phase, first, second, word) => {
      const page = await mount(phased(phase, first, second));
      expect(
        all(page, (element) => element.hasAttribute("data-phase")).map(drawn),
      ).toEqual([`Phase ${word}${PHASE_HELP[phase]}`]);
    },
  );
});

describe("a rating", () => {
  test("states its level in a word and its reason", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            phenotypeFit: {
              level: Strength.MODERATE,
              reason: "explains the seizures alone",
            },
          }),
        ],
      }),
    );
    expect(drawn(rating(page, "Phenotype fit"))).toBe(
      "Phenotype fitmoderate explains the seizures alone",
    );
  });

  test("reads not rated where the record states none", async () => {
    const page = await mount(list());
    expect(drawn(rating(page, "Variant evidence"))).toBe(
      "Variant evidence not rated",
    );
    expect(drawn(rating(page, "Phenotype fit"))).toBe(
      "Phenotype fit not rated",
    );
  });

  const RATED = list({
    ranked: [
      entry({
        rationale: "It arose de novo.",
        unexplainedTermIds: ["HP:0000407"],
        phenotypeFit: {
          level: Strength.MODERATE,
          reason: "explains the seizures alone",
        },
        diagnoses: [
          diagnosis({
            variantEvidence: {
              level: Strength.STRONG,
              reason: "in neither parent",
            },
          }),
        ],
      }),
    ],
  });

  test("cuts the reasons of both ratings of a closed entry after two lines", async () => {
    const page = await mount(RATED);
    expect(cut(page)).toEqual({
      "Variant evidence": true,
      "Phenotype fit": true,
    });
  });

  test.each([
    ["a diagnosis's evidence", "Evidence for Example encephalopathy"],
    ["the rationale", "Rationale for entry 1"],
    [
      "the phenotypes left unexplained",
      "Phenotypes that entry 1 leaves unexplained",
    ],
  ])(
    "draws the reasons of both ratings whole once %s is opened",
    async (_, disclosure) => {
      const page = await mount(RATED);
      await toggle(page, disclosure);
      expect(cut(page)).toEqual({
        "Variant evidence": false,
        "Phenotype fit": false,
      });
    },
  );

  test("cuts both reasons again once the entry is closed", async () => {
    const page = await mount(RATED);
    await toggle(page, "Rationale for entry 1");
    await toggle(page, "Rationale for entry 1");
    expect(cut(page)).toEqual({
      "Variant evidence": true,
      "Phenotype fit": true,
    });
  });

  test("leaves the reasons of a closed entry cut when another entry is opened", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({ id: "e1", rationale: "It arose de novo." }),
          entry({ id: "e2", rationale: "It is inherited." }),
        ],
      }),
    );
    await toggle(page, "Rationale for entry 2");
    expect(
      all(page, (element) => element.hasAttribute("data-rating")).map(
        (element) => clamped(element),
      ),
    ).toEqual([true, true, false, false]);
  });

  test.each([
    ["variant evidence", VARIANT_EVIDENCE_HELP],
    ["phenotype fit", PHENOTYPE_FIT_HELP],
  ])(
    "explains what %s rates and each of its levels, in the help table's words",
    async (_, help) => {
      const page = await mount(list());
      expect(page.textContent).toContain(
        `${help.axis}strong: ${help.levels[Strength.STRONG]}moderate: ${help.levels[Strength.MODERATE]}weak: ${help.levels[Strength.WEAK]}`,
      );
    },
  );

  /** The labels of the ratings drawn, in their order. */
  const ratings = (page: MiniElement): (string | null)[] =>
    all(page, (element) => element.hasAttribute("data-rating")).map((element) =>
      element.getAttribute("data-rating"),
    );

  test("draws the segregation that a diagnosis states, with its reason, between its variant evidence and the entry's phenotype fit", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [
              diagnosis({
                segregation: {
                  level: Strength.MODERATE,
                  reason: "An unaffected aunt carries the variant.",
                },
              }),
            ],
          }),
        ],
      }),
    );
    expect(ratings(page)).toEqual([
      "Variant evidence",
      "Segregation",
      "Phenotype fit",
    ]);
    expect(drawn(rating(page, "Segregation"))).toBe(
      "Segregationmoderate An unaffected aunt carries the variant.",
    );
  });

  test("draws nothing of segregation for a diagnosis that states none, whatever the calls of the family's members", async () => {
    const carriedByTheAffected = withEvidence(
      {
        calls: [
          { sampleId: "s-1", carries: true, zygosity: CallZygosity.HET },
          { sampleId: "s-2", carries: true, zygosity: CallZygosity.HET },
          { sampleId: "s-3", carries: false, zygosity: CallZygosity.HOM_REF },
          { sampleId: "s-5", carries: true, zygosity: CallZygosity.HET },
        ],
        callsSource: SOURCE,
      },
      { inheritance: Inheritance.AUTOSOMAL_DOMINANT },
    );
    const page = await mount(carriedByTheAffected, { registry: GENERATIONS });
    expect(ratings(page)).toEqual(["Variant evidence", "Phenotype fit"]);
    expect(page.textContent.toLowerCase()).not.toContain("segregat");
  });

  test("explains what segregation rates and each of its levels, in the help table's words", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [diagnosis({ segregation: { level: Strength.STRONG } })],
          }),
        ],
      }),
    );
    expect(rating(page, "Segregation").textContent).toContain(
      `${SEGREGATION_HELP.axis}strong: ${SEGREGATION_HELP.levels[Strength.STRONG]}moderate: ${SEGREGATION_HELP.levels[Strength.MODERATE]}weak: ${SEGREGATION_HELP.levels[Strength.WEAK]}`,
    );
  });

  test("says on not rated that no rating makes no statement", async () => {
    const page = await mount(list());
    expect(page.textContent).toContain(`not rated${UNRATED_HELP}`);
  });

  test("says nothing of an unset rating beside a rating that is set", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            phenotypeFit: { level: Strength.WEAK },
            diagnoses: [
              diagnosis({ variantEvidence: { level: Strength.STRONG } }),
            ],
          }),
        ],
      }),
    );
    expect(page.textContent).not.toContain(UNRATED_HELP);
  });
});

describe("a variant's line in a family of several affected members", () => {
  /** A dominant diagnosis's one heterozygous variant of maternal origin, whose calls state
   *  `carries` by sample id; a sample given `undefined` has a call that states neither. */
  const called = (carries: Record<string, boolean | undefined>) =>
    withEvidence(
      {
        calls: Object.entries(carries).map(([sampleId, carried]) => ({
          sampleId,
          carries: carried,
          zygosity:
            carried === undefined
              ? CallZygosity.UNSPECIFIED
              : carried
                ? CallZygosity.HET
                : CallZygosity.HOM_REF,
        })),
        callsSource: SOURCE,
      },
      { inheritance: Inheritance.AUTOSOMAL_DOMINANT },
      { zygosity: Zygosity.HETEROZYGOUS, origin: Origin.MATERNAL },
    );
  /** The words heading the columns that are drawn with a heading. */
  const headings = (page: MiniElement): string[] =>
    all(page, (element) => element.getAttribute("role") === "columnheader")
      .map(drawn)
      .filter((heading) => heading !== "");
  /** The cell that counts the carriers among the affected members, on the first line. */
  const affectedCell = (page: MiniElement): MiniElement => {
    const cells = all(
      all(page, (element) => element.getAttribute("role") === "row")[1],
      (element) => element.getAttribute("role") === "cell",
    );
    return cells[3];
  };

  test("counts no carriers where one affected member was sequenced", async () => {
    const page = await mount(
      called({ "s-1": true, "s-2": true, "s-3": false }),
    );
    expect(headings(page)).toEqual([
      "Consequence",
      "Zygosity",
      "ClinVar",
      "gnomAD",
    ]);
    expect(variantLines(page)[0][2]).toBe("het (maternal)");
  });

  test("states the run's zygosity and origin, and in a column after it how many sequenced affected members carry the variant", async () => {
    const page = await mount(
      called({ "s-1": true, "s-2": true, "s-3": false, "s-4": true }),
      { registry: SIBS },
    );
    expect(headings(page)).toEqual([
      "Consequence",
      "Zygosity",
      "Affected",
      "ClinVar",
      "gnomAD",
    ]);
    expect(variantLines(page)[0].slice(2, 4)).toEqual([
      "het (maternal)",
      "2 of 2",
    ]);
  });

  test("counts an affected member whose call states that they do not carry the variant among those called, and colours nothing by it", async () => {
    const page = await mount(
      called({ "s-1": true, "s-2": true, "s-3": false, "s-4": false }),
      { registry: SIBS },
    );
    expect(drawn(affectedCell(page))).toBe("1 of 2");
    expect(
      all(affectedCell(page), (element) =>
        (element.getAttribute("class") ?? "").includes("text-support-"),
      ),
    ).toEqual([]);
  });

  test("leaves an affected member whose call states neither out of the count", async () => {
    const page = await mount(
      called({ "s-1": true, "s-2": true, "s-3": false, "s-4": undefined }),
      { registry: SIBS },
    );
    expect(drawn(affectedCell(page))).toBe("1 of 1");
  });

  test("counts the carriers the same way where the affected members are of several generations", async () => {
    const page = await mount(
      called({ "s-1": true, "s-2": false, "s-3": false, "s-5": true }),
      { registry: GENERATIONS },
    );
    expect(headings(page)).toEqual([
      "Consequence",
      "Zygosity",
      "Affected",
      "ClinVar",
      "gnomAD",
    ]);
    expect(variantLines(page)[0].slice(2, 4)).toEqual([
      "het (maternal)",
      "2 of 3",
    ]);
  });

  test("says in the help on the count what the call of each affected member states, and what is counted", async () => {
    const page = await mount(
      called({ "s-1": true, "s-2": true, "s-3": false, "s-4": false }),
      { registry: SIBS },
    );
    expect(affectedCell(page).textContent).toContain(
      `FAM-1-01: heterozygousFAM-1-04: hom ref${AFFECTED_HELP}`,
    );
  });

  test("puts a dash where the record holds no call of an affected member that states whether they carry the variant", async () => {
    const page = await mount(withEvidence({}), { registry: SIBS });
    expect(affectedCell(page).textContent).toContain(
      "The record holds no call of an affected member at this variant that states whether the member carries it.",
    );
  });

  test("draws a count of no carriers among the affected members called", async () => {
    const page = await mount(
      called({ "s-1": false, "s-2": true, "s-3": false, "s-4": false }),
      { registry: SIBS },
    );
    expect(drawn(affectedCell(page))).toBe("0 of 2");
  });

  test("says in the help on the count that the call of a sequenced affected member is not in the record, where the record holds none", async () => {
    const page = await mount(
      called({ "s-1": true, "s-2": true, "s-3": false }),
      { registry: SIBS },
    );
    expect(affectedCell(page).textContent).toContain(
      `FAM-1-01: heterozygousFAM-1-04: not in the record${AFFECTED_HELP}`,
    );
  });

  test("says in the help on the count that a call of an affected member that states neither is no call", async () => {
    const page = await mount(
      called({ "s-1": true, "s-2": true, "s-3": false, "s-4": undefined }),
      { registry: SIBS },
    );
    expect(affectedCell(page).textContent).toContain(
      `FAM-1-01: heterozygousFAM-1-04: no call${AFFECTED_HELP}`,
    );
  });

  test("leaves an affected member without a sample out of the count and of its help", async () => {
    const registry = create(DescribeProjectFamilyResponseSchema, {
      ...SIBS,
      members: [
        ...SIBS.members,
        create(MemberSchema, {
          participantId: "p-7",
          externalId: "FAM-1-07",
          sex: Sex.MALE,
          affected: AffectedStatus.AFFECTED,
        }),
      ],
    });
    const page = await mount(
      called({ "s-1": true, "s-2": true, "s-3": false, "s-4": true }),
      { registry },
    );
    expect(drawn(affectedCell(page))).toBe("2 of 2");
    expect(affectedCell(page).textContent).toContain(
      `FAM-1-01: heterozygousFAM-1-04: heterozygous${AFFECTED_HELP}`,
    );
  });

  test.each([
    ["unknown", AffectedStatus.UNKNOWN],
    ["not recorded", AffectedStatus.UNSPECIFIED],
  ])(
    "leaves a sequenced carrier whose affected status is %s out of the count",
    async (_, affected) => {
      const registry = create(DescribeProjectFamilyResponseSchema, {
        ...SIBS,
        members: [
          ...SIBS.members,
          create(MemberSchema, {
            participantId: "p-7",
            externalId: "FAM-1-07",
            sex: Sex.MALE,
            affected,
            samples: [{ sampleId: "s-7", sequencingType: "genome" }],
          }),
        ],
      });
      const page = await mount(
        called({
          "s-1": true,
          "s-2": true,
          "s-3": false,
          "s-4": true,
          "s-7": true,
        }),
        { registry },
      );
      expect(drawn(affectedCell(page))).toBe("2 of 2");
    },
  );

  /** The trio and a second affected member, of whom the registry holds two samples. */
  const TWO_SAMPLES = create(DescribeProjectFamilyResponseSchema, {
    ...TRIO,
    members: [
      ...TRIO.members,
      create(MemberSchema, {
        participantId: "p-4",
        externalId: "FAM-1-04",
        sex: Sex.FEMALE,
        affected: AffectedStatus.AFFECTED,
        samples: [
          { sampleId: "s-4", sequencingType: "exome" },
          { sampleId: "s-4b", sequencingType: "genome" },
        ],
      }),
    ],
  });
  type Stated = { carries?: boolean; zygosity?: CallZygosity };
  /** The variant with a call of the first affected member, and the calls of the two samples of
   *  the second. */
  const ofTwoSamples = (proband: Stated, first: Stated, second: Stated) =>
    withEvidence({
      calls: [
        { sampleId: "s-1", ...proband },
        { sampleId: "s-4", ...first },
        { sampleId: "s-4b", ...second },
      ],
      callsSource: SOURCE,
    });

  test("counts a member of two samples once where both of her calls state the same", async () => {
    const page = await mount(
      ofTwoSamples(
        { carries: true, zygosity: CallZygosity.HET },
        { carries: true, zygosity: CallZygosity.HET },
        { carries: true, zygosity: CallZygosity.HET },
      ),
      { registry: TWO_SAMPLES },
    );
    expect(drawn(affectedCell(page))).toBe("2 of 2");
    expect(affectedCell(page).textContent).toContain(
      `FAM-1-01: heterozygousFAM-1-04: heterozygous${AFFECTED_HELP}`,
    );
  });

  test.each([
    [
      "whether she carries the variant",
      { carries: true, zygosity: CallZygosity.HET },
      { carries: false, zygosity: CallZygosity.HOM_REF },
    ],
    [
      "the zygosity alone",
      { carries: true, zygosity: CallZygosity.HET },
      { carries: true, zygosity: CallZygosity.HOM_ALT },
    ],
  ])(
    "leaves a member of two samples out of the count, and says that her calls differ, where they differ in %s",
    async (_, first, second) => {
      const page = await mount(
        ofTwoSamples(
          { carries: true, zygosity: CallZygosity.HET },
          first,
          second,
        ),
        { registry: TWO_SAMPLES },
      );
      expect(drawn(affectedCell(page))).toBe("1 of 1");
      expect(affectedCell(page).textContent).toContain(
        `FAM-1-01: heterozygousFAM-1-04: its samples' calls differ${AFFECTED_HELP}`,
      );
    },
  );

  test("puts a dash that says that a member's calls differ where no other affected member's call states whether they carry the variant", async () => {
    const page = await mount(
      ofTwoSamples(
        {},
        { carries: true, zygosity: CallZygosity.HET },
        { carries: false, zygosity: CallZygosity.HOM_REF },
      ),
      { registry: TWO_SAMPLES },
    );
    expect(affectedCell(page).textContent).toContain(
      "No affected member's calls at this variant state whether the member carries it: the calls of a member's samples differ.",
    );
  });
});

describe("copying a variant", () => {
  /** What stands in for the browser's clipboard: it records each write, or rejects it. */
  let clipboard: { written: string[]; rejection: Error | null };
  let clipboardBefore: PropertyDescriptor | undefined;

  beforeAll(() => {
    clipboardBefore = Object.getOwnPropertyDescriptor(navigator, "clipboard");
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        async writeText(text: string): Promise<void> {
          if (clipboard.rejection !== null) throw clipboard.rejection;
          clipboard.written.push(text);
        },
      },
    });
  });

  beforeEach(() => {
    clipboard = { written: [], rejection: null };
  });

  afterAll(() => {
    if (clipboardBefore === undefined) {
      delete (navigator as { clipboard?: unknown }).clipboard;
    } else {
      Object.defineProperty(navigator, "clipboard", clipboardBefore);
    }
  });

  /** Opens the copy menu of the first variant drawn, and gives its items. */
  async function openCopy(page: MiniElement): Promise<MiniElement[]> {
    const [button] = all(
      page,
      (element) =>
        element.getAttribute("aria-haspopup") === "menu" &&
        (element.getAttribute("aria-label") ?? "").startsWith("Copy "),
    );
    await React.act(async () => click(page, button));
    return all(page, (element) => element.getAttribute("role") === "menuitem");
  }

  /** What the copy's status says. */
  const status = (page: MiniElement): string =>
    drawn(all(page, (element) => element.getAttribute("role") === "status")[0]);

  const SNV = withEvidence({
    annotation: { hgvsC: "NM_000000.1:c.500G>A", source: SOURCE },
  });

  test("offers the variant's HGVS c. name and its place as chrom-pos-ref-alt", async () => {
    const page = await mount(SNV);
    expect((await openCopy(page)).map(drawn)).toEqual([
      "Copy HGVS c.NM_000000.1:c.500G>A",
      "Copy chrom-pos-ref-altchr5-50000000-G-A",
    ]);
  });

  test("copies the form chosen to the clipboard and says so", async () => {
    const page = await mount(SNV);
    const [, place] = await openCopy(page);
    await React.act(async () => click(page, place));
    expect(clipboard.written).toEqual(["chr5-50000000-G-A"]);
    expect(status(page)).toBe("Copied chrom-pos-ref-alt");
  });

  /** A deletion whose row states the base before it at 50,000,000 and its last base at 50,000,900. */
  const DELETION = withEvidence({}, {}, { alt: "<DEL>", end: 50_000_900 });

  test("lists greyed, with the reason, a form a structural variant has none in, and offers the region it covers", async () => {
    const page = await mount(DELETION);
    expect(
      (await openCopy(page)).map((item) => [
        item.getAttribute("aria-disabled"),
        drawn(item),
      ]),
    ).toEqual([
      ["true", "No HGVS c.The record states no HGVS c. name for this variant."],
      [
        "true",
        "No chrom-pos-ref-altIts allele, <DEL>, is symbolic and has no bases to write.",
      ],
      [null, "Copy regionchr5:50000001-50000900"],
    ]);
  });

  test("copies a structural variant's region from the base after its row's position", async () => {
    const page = await mount(DELETION);
    const [, , region] = await openCopy(page);
    await React.act(async () => click(page, region));
    expect(clipboard.written).toEqual(["chr5:50000001-50000900"]);
  });

  test("says that the copy failed where the browser refuses it", async () => {
    clipboard.rejection = new Error("Write permission denied.");
    const page = await mount(SNV);
    const [hgvs] = await openCopy(page);
    await React.act(async () => click(page, hgvs));
    expect(clipboard.written).toEqual([]);
    expect(status(page)).toBe("Couldn't copy HGVS c.");
  });
});

describe("an entry's pedigree", () => {
  /** The buttons that open an entry's pedigree. */
  const pedigreeButtons = (page: MiniElement): MiniElement[] =>
    all(page, (element) => element.hasAttribute("data-pedigree-button"));

  test("is offered under each entry's rank where the Analysis names a family", async () => {
    const page = await mount(list({ ranked: [entry(), entry({ id: "e2" })] }));
    expect(
      pedigreeButtons(page).map((button) => button.getAttribute("aria-label")),
    ).toEqual(["Pedigree for entry 1", "Pedigree for entry 2"]);
  });

  test("is not offered where the Analysis names no family", async () => {
    const page = await mount(list(), { family: null });
    expect(pedigreeButtons(page).map(drawn)).toEqual([]);
  });

  /** The lines under the pedigree's symbol of each member, by participant id. */
  const underSymbols = (page: MiniElement): [string | null, string[]][] =>
    all(section(page, "pedigree"), (element) =>
      element.hasAttribute("data-member"),
    ).map((symbol) => {
      const label = symbol.childNodes
        .filter((node): node is MiniElement => node instanceof MiniElement)
        .at(-1);
      return [
        symbol.getAttribute("data-member"),
        (label?.childNodes ?? []).map((node) => node.textContent),
      ];
    });

  test("opens under the title of the entry's first diagnosis, above its variants, and shuts from its button", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [
              diagnosis(),
              diagnosis({
                id: "d2",
                disease: "Example hearing loss",
                variants: [variant({ id: "v2", pos: 60_000_000 })],
              }),
            ],
          }),
        ],
      }),
    );
    const [button] = pedigreeButtons(page);
    await React.act(async () => click(page, button));
    expect(button.getAttribute("aria-expanded")).toBe("true");
    // In the order of the page: each diagnosis's title, the fold, and each diagnosis's variants.
    expect(
      all(
        page,
        (element) =>
          element.tagName === "H4" ||
          element.getAttribute("data-section") === "entry-pedigree" ||
          element.getAttribute("role") === "table",
      ).map((element) =>
        element.tagName === "H4"
          ? drawn(element)
          : (element.getAttribute("data-section") ??
            element.getAttribute("role")),
      ),
    ).toEqual([
      "Example encephalopathy",
      "entry-pedigree",
      "table",
      "Example hearing loss",
      "table",
    ]);
    await React.act(async () => click(page, button));
    expect(
      all(
        page,
        (element) => element.getAttribute("data-section") === "entry-pedigree",
      ).map(drawn),
    ).toEqual([]);
  });

  test("draws each sequenced member's genotype under their symbol, as the calls state it", async () => {
    const page = await mount(
      withEvidence({
        calls: [
          { sampleId: "s-1", genotype: "0/1", zygosity: CallZygosity.HET },
          { sampleId: "s-2", genotype: "0/0", zygosity: CallZygosity.HOM_REF },
        ],
        callsSource: SOURCE,
      }),
    );
    await React.act(async () => click(page, pedigreeButtons(page)[0]));
    expect(underSymbols(page)).toEqual([
      ["p-1", ["het"]],
      ["p-2", ["ref"]],
      ["p-3", ["missing"]],
    ]);
  });

  test("draws a call that states no zygosity in short words: that the member carries the variant, does not, or that it is no call", async () => {
    const page = await mount(
      withEvidence(
        {
          calls: [
            { sampleId: "s-1", carries: true },
            { sampleId: "s-2", carries: false },
            { sampleId: "s-3", genotype: "./." },
          ],
          callsSource: SOURCE,
        },
        {},
        { alt: "<DUP>", end: 50_000_900 },
      ),
    );
    await React.act(async () => click(page, pedigreeButtons(page)[0]));
    expect(underSymbols(page)).toEqual([
      ["p-1", ["carries"]],
      ["p-2", ["absent"]],
      ["p-3", ["no call"]],
    ]);
  });

  /** The trio, with two samples of its first member. */
  const TWO_SAMPLES = create(DescribeProjectFamilyResponseSchema, {
    ...TRIO,
    members: [
      create(MemberSchema, {
        participantId: "p-1",
        externalId: "FAM-1-01",
        sex: Sex.MALE,
        affected: AffectedStatus.AFFECTED,
        motherParticipantId: "p-2",
        fatherParticipantId: "p-3",
        samples: [
          { sampleId: "s-1", sequencingType: "exome" },
          { sampleId: "s-1b", sequencingType: "genome" },
        ],
      }),
      ...TRIO.members.slice(1),
    ],
  });

  test("draws under a member of two samples what both of the calls state, where they state the same", async () => {
    const page = await mount(
      withEvidence({
        calls: [
          { sampleId: "s-1", carries: true, zygosity: CallZygosity.HET },
          { sampleId: "s-1b", carries: true, zygosity: CallZygosity.HET },
        ],
        callsSource: SOURCE,
      }),
      { registry: TWO_SAMPLES },
    );
    await React.act(async () => click(page, pedigreeButtons(page)[0]));
    expect(underSymbols(page)[0]).toEqual(["p-1", ["het"]]);
  });

  test.each([
    [
      "whether the member carries the variant",
      { carries: true, zygosity: CallZygosity.HET },
      { carries: false, zygosity: CallZygosity.HOM_REF },
    ],
    [
      "the zygosity alone",
      { carries: true, zygosity: CallZygosity.HET },
      { carries: true, zygosity: CallZygosity.HOM_ALT },
    ],
  ])(
    "draws under a member of two samples that the calls differ, where they differ in %s",
    async (_, first, second) => {
      const page = await mount(
        withEvidence({
          calls: [
            { sampleId: "s-1", ...first },
            { sampleId: "s-1b", ...second },
          ],
          callsSource: SOURCE,
        }),
        { registry: TWO_SAMPLES },
      );
      await React.act(async () => click(page, pedigreeButtons(page)[0]));
      expect(underSymbols(page)[0]).toEqual(["p-1", ["differs"]]);
    },
  );

  test("draws a line for each of the entry's variants, under the tag the key gives it by its gene and number", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [
              diagnosis({
                inheritance: Inheritance.AUTOSOMAL_RECESSIVE,
                phase: Phase.TRANS,
                variants: [
                  variant({
                    id: "v1",
                    origin: Origin.MATERNAL,
                    facts: {
                      calls: [
                        { sampleId: "s-1", zygosity: CallZygosity.HET },
                        { sampleId: "s-2", zygosity: CallZygosity.HET },
                        { sampleId: "s-3", zygosity: CallZygosity.HOM_REF },
                      ],
                      callsSource: SOURCE,
                    },
                  }),
                  variant({
                    id: "v2",
                    pos: 500,
                    origin: Origin.PATERNAL,
                    facts: {
                      calls: [
                        { sampleId: "s-1", zygosity: CallZygosity.HET },
                        { sampleId: "s-2", zygosity: CallZygosity.HOM_REF },
                        { sampleId: "s-3", zygosity: CallZygosity.HET },
                      ],
                      callsSource: SOURCE,
                    },
                  }),
                ],
              }),
            ],
          }),
        ],
      }),
    );
    await React.act(async () => click(page, pedigreeButtons(page)[0]));
    expect(underSymbols(page)).toEqual([
      ["p-1", ["A1 het", "A2 het"]],
      ["p-2", ["A1 het", "A2 ref"]],
      ["p-3", ["A1 ref", "A2 het"]],
    ]);
    expect(
      all(
        section(page, "entry-pedigree"),
        (element) => element.tagName === "LI",
      ).map(drawn),
    ).toEqual([
      "Example encephalopathy A1 chr5:50,000,000 G>A A2 chr5:500 G>A ",
    ]);
  });

  test("tags the variants of an entry of two genes by each gene's letter and their number in it", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [
              diagnosis(),
              diagnosis({
                id: "d2",
                disease: "Example hearing loss",
                hgncId: "HGNC:99992",
                geneFacts: { geneSymbol: "TST2" },
                inheritance: Inheritance.AUTOSOMAL_RECESSIVE,
                phase: Phase.TRANS,
                variants: [
                  variant({ id: "v2", chrom: "chr6", pos: 600 }),
                  variant({ id: "v3", chrom: "chr6", pos: 900 }),
                ],
              }),
            ],
          }),
        ],
      }),
    );
    await React.act(async () => click(page, pedigreeButtons(page)[0]));
    expect(
      all(
        section(page, "entry-pedigree"),
        (element) => element.tagName === "LI",
      ).map(drawn),
    ).toEqual([
      "Example encephalopathy A1 chr5:50,000,000 G>A ",
      "TST2 B1 chr6:600 G>A B2 chr6:900 G>A ",
    ]);
    expect(underSymbols(page)[0]).toEqual([
      "p-1",
      ["A1 missing", "B1 missing", "B2 missing"],
    ]);
  });

  test("draws a call of the variant's allele alone as alt, of a man on chrX too and whatever the genotype's text", async () => {
    const page = await mount(
      withEvidence(
        {
          calls: [
            {
              sampleId: "s-1",
              genotype: "1/1",
              zygosity: CallZygosity.HOM_ALT,
            },
            {
              sampleId: "s-2",
              genotype: "1/1",
              zygosity: CallZygosity.HOM_ALT,
            },
            { sampleId: "s-3", genotype: "1", zygosity: CallZygosity.HOM_ALT },
          ],
          callsSource: SOURCE,
        },
        { inheritance: Inheritance.X_LINKED_RECESSIVE },
        { chrom: "chrX", pos: 30_000_000, zygosity: Zygosity.HEMIZYGOUS },
      ),
    );
    await React.act(async () => click(page, pedigreeButtons(page)[0]));
    expect(underSymbols(page)).toEqual([
      ["p-1", ["alt"]],
      ["p-2", ["alt"]],
      ["p-3", ["alt"]],
    ]);
  });

  test("colours no genotype by the diagnosis's mode: an affected member without a dominant variant and an unaffected one with it are drawn as any other", async () => {
    const page = await mount(
      withEvidence(
        {
          calls: [
            { sampleId: "s-1", zygosity: CallZygosity.HOM_REF },
            { sampleId: "s-2", zygosity: CallZygosity.HET },
            { sampleId: "s-3", zygosity: CallZygosity.HOM_REF },
          ],
          callsSource: SOURCE,
        },
        { inheritance: Inheritance.AUTOSOMAL_DOMINANT },
      ),
    );
    await React.act(async () => click(page, pedigreeButtons(page)[0]));
    expect(underSymbols(page)).toEqual([
      ["p-1", ["ref"]],
      ["p-2", ["het"]],
      ["p-3", ["ref"]],
    ]);
    expect(
      all(section(page, "pedigree"), (element) =>
        (element.getAttribute("class") ?? "").includes("text-support-"),
      ),
    ).toEqual([]);
  });
});

describe("an entry's rationale", () => {
  test("is titled Rationale while closed, and shows all of it with what speaks against it once opened", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            rationale: "It arose de novo.\nIt lies in the pore.",
            against: "Two diagnoses are less likely than one.",
          }),
        ],
      }),
    );
    expect(drawn(section(page, "rationale"))).toBe("Rationale");
    await toggle(page, "Rationale for entry 1");
    expect(drawn(section(page, "argument"))).toBe(
      "It arose de novo.\nIt lies in the pore.What speaks against itTwo diagnoses are less likely than one.",
    );
  });

  test("opens the terms the entry leaves unexplained, by the labels of the family's record", async () => {
    const page = await mount(
      list({
        ranked: [entry({ unexplainedTermIds: ["HP:0000407", "HP:9000001"] })],
      }),
    );
    expect(drawn(section(page, "unexplained"))).toBe(
      "2 recorded phenotypes unexplained",
    );
    await toggle(page, "Phenotypes that entry 1 leaves unexplained");
    expect(
      all(
        section(page, "unexplained"),
        (element) => element.tagName === "LI",
      ).map(drawn),
    ).toEqual([
      "Sensorineural hearing impairment HP:0000407",
      "A retired term HP:9000001obsolete",
    ]);
  });

  test("counts the features an entry leaves unexplained where it names no term", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            unexplainedFeatures: ["Optic atrophy", "Murmur at two weeks"],
          }),
        ],
      }),
    );
    expect(drawn(section(page, "unexplained"))).toBe(
      "2 recorded phenotypes unexplained",
    );
  });

  test("opens the features the entry leaves unexplained in the record's words, after its terms", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            unexplainedTermIds: ["HP:0000407"],
            unexplainedFeatures: ["Murmur at two weeks"],
          }),
        ],
      }),
    );
    await toggle(page, "Phenotypes that entry 1 leaves unexplained");
    expect(
      all(
        section(page, "unexplained"),
        (element) => element.tagName === "LI",
      ).map(drawn),
    ).toEqual([
      "Sensorineural hearing impairment HP:0000407",
      "Murmur at two weeks",
    ]);
  });
});

describe("a diagnosis's evidence", () => {
  const OPEN = "Evidence for Example encephalopathy";

  test("is in the page only once its title line is opened", async () => {
    const page = await mount(list());
    const sections = () =>
      all(
        page,
        (element) => element.getAttribute("data-section") === "evidence",
      );
    expect(sections()).toEqual([]);
    await toggle(page, OPEN);
    expect(sections()).toHaveLength(1);
  });

  test("names the terms it explains by the family's record, and a term the record lacks by its id", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [
              diagnosis({ explainedTermIds: ["HP:0001250", "HP:0000001"] }),
            ],
          }),
        ],
      }),
    );
    await toggle(page, OPEN);
    expect(
      all(
        section(page, "phenotype"),
        (element) => element.tagName === "LI",
      ).map(drawn),
    ).toEqual([
      "Seizure HP:0001250",
      "HP:0000001 no label in the family's record",
    ]);
  });

  /** An entry of two diagnoses: the default one, on no gene, explaining a seizure, and one on the
   *  gene TST2 explaining a hearing impairment; the entry leaves the retired term unexplained. */
  const twoDiagnoses = (): CandidateDiagnoses =>
    list({
      ranked: [
        entry({
          diagnoses: [
            diagnosis({ explainedTermIds: ["HP:0001250"] }),
            diagnosis({
              id: "d2",
              disease: "Example hearing loss",
              hgncId: "HGNC:99992",
              geneFacts: { geneSymbol: "TST2" },
              variants: [variant({ id: "v2", pos: 60_000_000 })],
              explainedTermIds: ["HP:0000407"],
            }),
          ],
          unexplainedTermIds: ["HP:9000001"],
        }),
      ],
    });

  /** Each term of the opened diagnosis's phenotype, as drawn, with how it bears on the diagnosis. */
  const phenotype = (page: MiniElement): [string, string | null][] =>
    all(section(page, "phenotype"), (element) => element.tagName === "LI").map(
      (item) => [drawn(item), item.getAttribute("data-support")],
    );

  test("draws the terms it explains as for it", async () => {
    const page = await mount(twoDiagnoses());
    await toggle(page, OPEN);
    expect(phenotype(page)[0]).toEqual(["Seizure HP:0001250", "strong"]);
  });

  test("lists the terms it does not explain: those its entry leaves unexplained against it, then those another of its diagnoses explains, named with it and coloured neither way", async () => {
    const page = await mount(twoDiagnoses());
    await toggle(page, OPEN);
    expect(phenotype(page).slice(1)).toEqual([
      ["A retired term HP:9000001obsolete", "against"],
      [
        "Sensorineural hearing impairment HP:0000407 · explained by TST2",
        "neutral",
      ],
    ]);
  });

  test("names a diagnosis that explains a term by its disease where it has no gene symbol", async () => {
    const page = await mount(twoDiagnoses());
    await toggle(page, "Evidence for TST2");
    expect(phenotype(page).slice(1)).toEqual([
      ["A retired term HP:9000001obsolete", "against"],
      ["Seizure HP:0001250 · explained by Example encephalopathy", "neutral"],
    ]);
  });

  /** `twoDiagnoses` with a feature beside each term: the default diagnosis explains an optic
   *  atrophy, the one on TST2 a nystagmus, and the entry leaves a murmur unexplained. */
  const twoDiagnosesWithFeatures = (): CandidateDiagnoses =>
    list({
      ranked: [
        entry({
          diagnoses: [
            diagnosis({
              explainedTermIds: ["HP:0001250"],
              explainedFeatures: ["Optic atrophy"],
            }),
            diagnosis({
              id: "d2",
              disease: "Example hearing loss",
              hgncId: "HGNC:99992",
              geneFacts: { geneSymbol: "TST2" },
              variants: [variant({ id: "v2", pos: 60_000_000 })],
              explainedTermIds: ["HP:0000407"],
              explainedFeatures: ["Nystagmus from birth"],
            }),
          ],
          unexplainedTermIds: ["HP:9000001"],
          unexplainedFeatures: ["Murmur at two weeks"],
        }),
      ],
    });

  test("draws the features it explains in the record's words, as for it, after its terms", async () => {
    const page = await mount(twoDiagnosesWithFeatures());
    await toggle(page, OPEN);
    expect(phenotype(page).slice(0, 2)).toEqual([
      ["Seizure HP:0001250", "strong"],
      ["Optic atrophy", "strong"],
    ]);
  });

  test("lists the features it does not explain after the terms: those its entry leaves unexplained against it, then those another of its diagnoses explains, named with it", async () => {
    const page = await mount(twoDiagnosesWithFeatures());
    await toggle(page, OPEN);
    expect(phenotype(page).slice(2)).toEqual([
      ["A retired term HP:9000001obsolete", "against"],
      ["Murmur at two weeks", "against"],
      [
        "Sensorineural hearing impairment HP:0000407 · explained by TST2",
        "neutral",
      ],
      ["Nystagmus from birth · explained by TST2", "neutral"],
    ]);
  });

  test("says in an Analysis that names no family that the terms it lists are shown by their ids", async () => {
    const page = await mount(twoDiagnoses(), { family: null });
    await toggle(page, OPEN);
    expect(section(page, "evidence").textContent).toContain(
      "This Analysis names no family, so terms are shown by their ids.",
    );
  });

  test("says nothing of term ids under a diagnosis whose lists hold features alone", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [diagnosis({ explainedFeatures: ["Optic atrophy"] })],
            unexplainedFeatures: ["Murmur at two weeks"],
          }),
        ],
      }),
      { family: null },
    );
    await toggle(page, OPEN);
    expect(phenotype(page)).toEqual([
      ["Optic atrophy", "strong"],
      ["Murmur at two weeks", "against"],
    ]);
    expect(section(page, "evidence").textContent).not.toContain(
      "shown by their ids",
    );
  });

  test("does not list a feature as unexplained by a diagnosis that explains it in the words of another diagnosis", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [
              diagnosis({ explainedFeatures: ["Optic atrophy"] }),
              diagnosis({
                id: "d2",
                disease: "Example hearing loss",
                variants: [variant({ id: "v2", pos: 60_000_000 })],
                explainedFeatures: ["Optic atrophy"],
              }),
            ],
          }),
        ],
      }),
    );
    await toggle(page, OPEN);
    expect(phenotype(page)).toEqual([["Optic atrophy", "strong"]]);
  });

  test("lists every curation of the gene with its mode, who states its classification and the date, under a heading whose help says the source and its versions", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        validity: [
          {
            source: "GenCC",
            disease: "example encephalopathy",
            ontologyId: "MONDO:9999901",
            statements: [
              {
                submitter: "Example Submitter A",
                classification: "Supportive",
                date: "2021-09-14",
              },
            ],
            inheritance: "Autosomal dominant",
          },
        ],
        validitySource: {
          name: "GeneDisease.DescribeGene",
          versions: ["ClinGen Gene Validity: 2026-10-01", "GenCC: 2026-09-18"],
        },
      }),
    );
    await toggle(page, "Evidence for TST1");
    const gene = section(page, "gene");
    expect(all(gene, (element) => element.tagName === "TD").map(drawn)).toEqual(
      [
        "GenCC",
        "example encephalopathy MONDO:9999901",
        "Autosomal dominant",
        "Example Submitter A",
        "Supportive",
        "2021-09-14",
      ],
    );
    expect(drawn(gene)).not.toContain("Source");
    expect(helpOn(heading(gene, "Gene-disease validity"))).toBe(
      "Source GeneDisease.DescribeGene: ClinGen Gene Validity: 2026-10-01, GenCC: 2026-09-18",
    );
  });

  test("says the source of the gene's panel entries and its versions in the help on their heading, and draws no line of it", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        panels: [
          {
            panel: "Example panel",
            confidence: Confidence.GREEN,
            inheritance: "MONOALLELIC",
          },
        ],
        panelsSource: {
          name: "panelapp_australia.entries",
          versions: ["PanelApp Australia: crawled 2026-11-16T01:42:00Z"],
        },
      }),
    );
    await toggle(page, "Evidence for TST1");
    const gene = section(page, "gene");
    expect(drawn(gene)).not.toContain("Source");
    expect(helpOn(heading(gene, "PanelApp Australia panels"))).toBe(
      "Source panelapp_australia.entries: PanelApp Australia: crawled 2026-11-16T01:42:00Z",
    );
  });

  test("heads a block whose source answered and holds nothing of the gene, with the source in the heading's help", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        validitySource: {
          name: "GeneDisease.DescribeGene",
          versions: ["GenCC: 2026-09-18"],
        },
      }),
    );
    await toggle(page, "Evidence for TST1");
    expect(
      helpOn(heading(section(page, "gene"), "Gene-disease validity")),
    ).toBe("Source GeneDisease.DescribeGene: GenCC: 2026-09-18");
  });

  /** The gene record at the head of the evidence of the gene `TST1`, with `hgnc` as its HGNC
   *  record. */
  async function geneRecord(
    hgnc: GeneInit["hgnc"],
  ): Promise<{ lines: string[]; links: [string, string | null][] }> {
    const page = await mount(withGene({ geneSymbol: "TST1", hgnc }));
    await toggle(page, "Evidence for TST1");
    const record = section(page, "gene-record");
    return {
      lines: all(record, (element) => element.tagName === "P").map(drawn),
      links: all(record, (element) => element.tagName === "A").map((link) => [
        drawn(link),
        link.getAttribute("href"),
      ]),
    };
  }

  const HGNC_SOURCE = {
    name: "GeneDisease.DescribeGene",
    versions: ["HGNC: 2026-07-07"],
  };

  test("heads the gene's evidence with the name HGNC approves and the gene's previous and alias symbols", async () => {
    const { lines } = await geneRecord({
      name: "example protein 1",
      previousSymbols: ["TSTOLD1", "TSTOLD2"],
      aliasSymbols: ["ALIAS1"],
      source: HGNC_SOURCE,
    });
    expect(lines.slice(0, 2)).toEqual([
      "example protein 1",
      "Previous symbols TSTOLD1, TSTOLD2 Alias symbols ALIAS1 ",
    ]);
  });

  test("says the source of the gene's HGNC record and its versions in the help on the approved name, and draws no line of it", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        hgnc: { name: "example protein 1", source: HGNC_SOURCE },
      }),
    );
    await toggle(page, "Evidence for TST1");
    const record = section(page, "gene-record");
    const [name] = all(record, (element) =>
      element.hasAttribute("data-hgnc-name"),
    );
    expect(drawn(record)).not.toContain("Source");
    expect(helpOn(name)).toBe(
      "Source GeneDisease.DescribeGene: HGNC: 2026-07-07",
    );
  });

  const HGNC_PAGE: [string, string] = [
    "HGNC",
    "https://www.genenames.org/data/gene-symbol-report/hgnc_id/HGNC:99991",
  ];

  test("links the gene to DECIPHER by its symbol, UniProt by each accession, gnomAD and GTEx by its Ensembl id, and last HGNC by its HGNC id", async () => {
    const { links } = await geneRecord({
      name: "example protein 1",
      ensemblGeneId: "ENSG09999990001",
      uniprotIds: ["O0TS01", "Q0TS01"],
      source: HGNC_SOURCE,
    });
    expect(links).toEqual([
      ["DECIPHER", "https://www.deciphergenomics.org/gene/TST1"],
      ["UniProt O0TS01", "https://www.uniprot.org/uniprotkb/O0TS01/entry"],
      ["UniProt Q0TS01", "https://www.uniprot.org/uniprotkb/Q0TS01/entry"],
      [
        "gnomAD",
        "https://gnomad.broadinstitute.org/gene/ENSG09999990001?dataset=gnomad_r4",
      ],
      ["GTEx", "https://gtexportal.org/home/gene/ENSG09999990001"],
      HGNC_PAGE,
    ]);
  });

  test("names no symbols but the gene's own, and links no page whose key HGNC records none of", async () => {
    const { lines, links } = await geneRecord({
      name: "example protein 1",
      source: HGNC_SOURCE,
    });
    expect({ lines, links }).toEqual({
      lines: ["example protein 1", "DECIPHER HGNC "],
      links: [
        ["DECIPHER", "https://www.deciphergenomics.org/gene/TST1"],
        HGNC_PAGE,
      ],
    });
  });

  test("still links a gene that the record holds no HGNC record of to DECIPHER and HGNC", async () => {
    const { lines, links } = await geneRecord(undefined);
    expect({ lines, links }).toEqual({
      lines: ["DECIPHER HGNC "],
      links: [
        ["DECIPHER", "https://www.deciphergenomics.org/gene/TST1"],
        HGNC_PAGE,
      ],
    });
  });

  test("links a gene that the record holds no facts about to HGNC alone, without writing its id", async () => {
    const page = await mount(
      list({ ranked: [entry({ diagnoses: [diagnosis({ hgncId: GENE })] })] }),
    );
    await toggle(page, "Evidence for HGNC:99991");
    const record = section(page, "gene-record");
    expect({
      text: drawn(record),
      links: all(record, (element) => element.tagName === "A").map((link) => [
        drawn(link),
        link.getAttribute("href"),
      ]),
    }).toEqual({ text: "HGNC ", links: [HGNC_PAGE] });
  });

  test("names the gene in each of its links' words for a screen reader", async () => {
    const page = await mount(withGene({ geneSymbol: "TST1" }));
    await toggle(page, "Evidence for TST1");
    const links = all(
      section(page, "gene-record"),
      (element) => element.tagName === "A",
    ).map((link) => link.textContent);
    expect(links).toEqual([
      "DECIPHER for TST1 (opens in a new tab)",
      "HGNC for TST1 (opens in a new tab)",
    ]);
  });

  test("heads the gene's tables for a screen reader, as the gene view's are not", async () => {
    const page = await mount(withGene({ geneSymbol: "TST1" }));
    await toggle(page, "Evidence for TST1");
    const [heading] = all(
      section(page, "gene"),
      (element) => element.tagName === "H5",
    );
    expect(heading?.textContent).toBe("Gene TST1");
  });

  /** The links of the gene's tables of `TST1`, each as its words and where it leads. */
  async function geneLinks(gene: GeneInit): Promise<[string, string | null][]> {
    const page = await mount(withGene({ geneSymbol: "TST1", ...gene }));
    await toggle(page, "Evidence for TST1");
    return all(section(page, "gene"), (element) => element.tagName === "A").map(
      (link) => [drawn(link), link.getAttribute("href")],
    );
  }

  test("links a ClinGen curation's disease to ClinGen's page for the disease, a GenCC one's to GenCC's page of the gene by disease", async () => {
    expect(
      await geneLinks({
        validity: [
          {
            source: "ClinGen Gene Validity",
            disease: "example encephalopathy",
            ontologyId: "MONDO:9999901",
            statements: [{ classification: "Definitive" }],
          },
          {
            source: "GenCC",
            disease: "example encephalopathy",
            ontologyId: "MONDO:9999901",
            statements: [{ classification: "Strong" }],
          },
        ],
        validitySource: SOURCE,
      }),
    ).toEqual([
      [
        "example encephalopathy",
        "https://search.clinicalgenome.org/kb/conditions/MONDO:9999901",
      ],
      [
        "example encephalopathy",
        "https://thegencc.org/genes/HGNC:99991/disease",
      ],
    ]);
  });

  test("links the disease of a ClinGen curation of no MONDO term to ClinGen's page for the gene", async () => {
    expect(
      await geneLinks({
        validity: [
          {
            source: "ClinGen Gene Validity",
            disease: "example encephalopathy",
            ontologyId: "OMIM:999901",
            statements: [{ classification: "Definitive" }],
          },
        ],
        validitySource: SOURCE,
      }),
    ).toEqual([
      [
        "example encephalopathy",
        "https://search.clinicalgenome.org/kb/genes/HGNC:99991",
      ],
    ]);
  });

  test("links a panel that the record states the id of to PanelApp's page for the gene on it, and no other", async () => {
    expect(
      await geneLinks({
        panels: [
          {
            panel: "Example panel 1",
            confidence: Confidence.GREEN,
            panelId: 901,
          },
          { panel: "Example panel 2", confidence: Confidence.RED },
        ],
        panelsSource: SOURCE,
      }),
    ).toEqual([
      ["Example panel 1", "https://panelapp-aus.org/panels/901/gene/TST1/"],
    ]);
  });

  /** The cells of the curations table of the gene `TST1`, row by row. */
  async function curations(
    validity: NonNullable<GeneInit["validity"]>,
    stated: DiagnosisInit = {},
  ): Promise<string[][]> {
    const page = await mount(
      withGene(
        {
          geneSymbol: "TST1",
          validity,
          validitySource: { name: "GeneDisease.DescribeGene" },
        },
        stated,
      ),
    );
    await toggle(page, "Evidence for TST1");
    const [table] = all(
      section(page, "gene"),
      (element) => element.tagName === "TABLE",
    );
    return all(table, (element) => element.tagName === "TR")
      .slice(1)
      .map((row) => all(row, (element) => element.tagName === "TD").map(drawn));
  }

  test("lists the curations by source and then by disease, the one with the highest classification not first", async () => {
    const rows = await curations([
      {
        source: "GenCC",
        disease: "example syndrome B",
        ontologyId: "MONDO:9999902",
        statements: [{ classification: "Definitive" }],
      },
      {
        source: "GenCC",
        disease: "example syndrome A",
        ontologyId: "MONDO:9999901",
        statements: [{ classification: "Refuted Evidence" }],
      },
      {
        source: "ClinGen Gene Validity",
        disease: "example syndrome B",
        ontologyId: "MONDO:9999902",
        statements: [{ classification: "Limited" }],
      },
    ]);
    expect(rows.map((cells) => [cells[0], cells[1], cells[4]])).toEqual([
      ["ClinGen Gene Validity", "example syndrome B MONDO:9999902", "Limited"],
      ["GenCC", "example syndrome A MONDO:9999901", "Refuted Evidence"],
      ["GenCC", "example syndrome B MONDO:9999902", "Definitive"],
    ]);
  });

  test("draws a row for each statement of a curation whose submitters disagree, in the record's order and each date as the record writes it", async () => {
    const rows = await curations([
      {
        source: "GenCC",
        disease: "example syndrome 9",
        ontologyId: "MONDO:9999909",
        inheritance: "Autosomal dominant",
        statements: [
          {
            submitter: "Example Submitter B",
            classification: "Disputed Evidence",
            date: "2024-08-29T00:00:00.000000Z",
          },
          {
            submitter: "Example Submitter A",
            classification: "Definitive",
            date: "2018-03-30 13:31:56",
          },
          {
            submitter: "Example Submitter C",
            classification: "Supportive",
            date: "2021-09-14",
          },
        ],
      },
    ]);
    // What the curation states once is drawn once, beside its three statements. The latest
    // statement stands first, as in the record.
    expect(rows).toEqual([
      [
        "GenCC",
        "example syndrome 9 MONDO:9999909",
        "Autosomal dominant",
        "Example Submitter B",
        "Disputed Evidence",
        "2024-08-29T00:00:00.000000Z",
      ],
      ["Example Submitter A", "Definitive", "2018-03-30 13:31:56"],
      ["Example Submitter C", "Supportive", "2021-09-14"],
    ]);
  });

  test("draws two statements of one curation that name no submitter, each with a dash for who states it and its own date", async () => {
    const rows = await curations([
      {
        source: "ClinGen Gene Validity",
        statements: [
          { classification: "Limited", date: "2023-05-02T16:00:00.000Z" },
          { classification: "Definitive", date: "2019-11-20T17:00:00.000Z" },
        ],
      },
    ]);
    expect(rows.map((cells) => cells.slice(-3))).toEqual([
      ["—", "Limited", "2023-05-02T16:00:00.000Z"],
      ["—", "Definitive", "2019-11-20T17:00:00.000Z"],
    ]);
  });

  test("leaves the date's cell of a statement that states no date empty", async () => {
    const rows = await curations([
      {
        source: "GenCC",
        statements: [
          { submitter: "Example Submitter A", classification: "Moderate" },
        ],
      },
    ]);
    expect(rows.map((cells) => cells.slice(3))).toEqual([
      ["Example Submitter A", "Moderate", ""],
    ]);
  });

  test("says to a screen reader in the date's cell of a statement that states no date that none is stated", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        validity: [
          {
            source: "GenCC",
            statements: [
              { submitter: "Example Submitter A", classification: "Moderate" },
            ],
          },
        ],
        validitySource: { name: "GeneDisease.DescribeGene" },
      }),
    );
    await toggle(page, "Evidence for TST1");
    const cells = all(
      section(page, "gene"),
      (element) => element.tagName === "TD",
    );
    expect(cells.slice(3).map((cell) => cell.textContent)).toEqual([
      "Example Submitter A",
      "Moderate",
      "not stated",
    ]);
  });

  test("says at the head of the date's column that the date is the source's own text and that the rows are in no order of time", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        validity: [
          {
            source: "GenCC",
            statements: [{ classification: "Moderate", date: "2021-09-14" }],
          },
        ],
        validitySource: { name: "GeneDisease.DescribeGene" },
      }),
    );
    await toggle(page, "Evidence for TST1");
    const [head] = all(
      section(page, "gene"),
      (element) => element.tagName === "TH" && drawn(element) === "Date",
    );
    expect(head.textContent).toContain("as the source writes it");
    expect(head.textContent).toContain("no order in time");
  });

  test("draws a curation's mode of inheritance as its source wrote it, an abbreviation too", async () => {
    const rows = await curations([
      {
        source: "ClinGen Gene Validity",
        statements: [{ classification: "Strong" }],
        inheritance: "AR",
      },
      {
        source: "GenCC",
        statements: [{ classification: "Strong" }],
        inheritance: "Autosomal recessive",
      },
    ]);
    expect(rows.map((cells) => cells[2])).toEqual([
      "AR",
      "Autosomal recessive",
    ]);
  });

  test("marks no curation as the diagnosis's, one that states the diagnosis's own id included", async () => {
    const rows = await curations(
      [
        {
          source: "GenCC",
          disease: "example syndrome 1",
          ontologyId: "MONDO:9999901",
          statements: [{ classification: "Strong" }],
        },
        {
          source: "GenCC",
          disease: "example syndrome 9",
          ontologyId: "MONDO:9999909",
          statements: [{ classification: "Limited" }],
        },
      ],
      { ontologyId: "MONDO:9999901" },
    );
    expect(rows.map((cells) => cells[1])).toEqual([
      "example syndrome 1 MONDO:9999901",
      "example syndrome 9 MONDO:9999909",
    ]);
  });

  test("says of a gene without a panel entry that the snapshot holds no gene entry, and not that no panel lists the gene", async () => {
    const page = await mount(
      withGene({ geneSymbol: "TST1", panels: [], panelsSource: SOURCE }),
    );
    await toggle(page, "Evidence for TST1");
    expect(drawn(section(page, "gene"))).toContain(
      "No gene entry on a PanelApp Australia panel. A panel can still list the gene through an STR entry or inside a region entry, which the record does not hold.",
    );
  });

  test("lists a panel's confidence level in PanelApp's word for it", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        panels: [
          {
            panel: "Example panel 1",
            confidence: Confidence.NO_LIST,
            inheritance: "Unknown",
          },
        ],
        panelsSource: SOURCE,
      }),
    );
    await toggle(page, "Evidence for TST1");
    expect(
      all(section(page, "gene"), (element) => element.tagName === "TD").map(
        drawn,
      ),
    ).toEqual(["Example panel 1", "No list", "Unknown"]);
  });

  test("says why a block of the gene's facts is absent, as its line does", async () => {
    const page = await mount(
      withGene({
        gaps: [
          {
            block: Block.PANELS,
            reason: "The Analysis has no snapshot of the panels.",
          },
        ],
      }),
    );
    await toggle(page, `Evidence for ${GENE}`);
    const text = drawn(section(page, "gene"));
    expect(text).toContain("The Analysis has no snapshot of the panels.");
    expect(text).toContain(
      "The record holds no gene-disease validity curation.",
    );
  });
});

describe("the gene view of a diagnosis", () => {
  /** A transcript of one exon on the plus strand, with two variants on one track. */
  const MAP = {
    transcript: {
      accession: "NM_999901.1",
      geneSymbol: "TST1",
      protein: "NP_999901.1",
      genomeBuild: "GRCh38",
      chromosomeAccession: "NC_000099.1",
      strand: 1,
      codingLength: 300,
      cdsStart: 101,
      exons: [
        {
          start: 1,
          end: 500,
          genomic: { start: BigInt(1001), end: BigInt(1500) },
          runs: [{ start: 1, genomicStart: BigInt(1001), length: 500 }],
        },
      ],
    },
    tracks: [
      {
        label: "Candidate variants",
        content: {
          case: "variants",
          value: {
            spec: { method: "Placed from the family's tables." },
            items: [
              {
                label: "c.100C>T",
                position: {
                  case: "genomic",
                  value: { start: BigInt(1200), end: BigInt(1200) },
                },
                consequence: MolecularConsequence.MISSENSE_VARIANT,
              },
              {
                label: "c.238C>T",
                position: {
                  case: "genomic",
                  value: { start: BigInt(1338), end: BigInt(1338) },
                },
                consequence: MolecularConsequence.STOP_GAINED,
              },
            ],
          },
        },
      },
    ],
    provenance: [{ source: "RefSeq", datasetVersions: ["release 1"] }],
  } satisfies GeneInit["transcriptMap"];

  /** The accessible name of each mark that the map of the gene view draws for a variant, in the
   *  order of the names: the map draws its marks in an order of its own. */
  function marked(view: MiniElement): (string | null)[] {
    return all(view, (element) => element.hasAttribute("data-vv-feature-id"))
      .map((mark) => mark.getAttribute("aria-label"))
      .sort();
  }

  /** The words of the map's legend, in its order. */
  function legend(view: MiniElement): string[] {
    return all(view, (element) => element.hasAttribute("data-legend-term")).map(
      drawn,
    );
  }

  test("draws the map of the gene's transcript with a mark for each variant, named by its label and its consequence term", async () => {
    const page = await mount(
      withGene({ geneSymbol: "TST1", transcriptMap: MAP }),
    );
    await toggle(page, "Evidence for TST1");
    const view = section(page, "gene-view");
    expect(marked(view)).toEqual([
      "c.100C>T, missense_variant",
      "c.238C>T, stop_gained",
    ]);
    expect(drawn(view)).toContain("Placed from the family's tables.");
  });

  /** `MAP` with one track of variants, one for each consequence in the order given, each named
   *  `c.<n>A>G` after its place in that order. */
  function mapOf(
    ...consequences: MolecularConsequence[]
  ): GeneInit["transcriptMap"] {
    return {
      ...MAP,
      tracks: [
        {
          label: "Candidate variants",
          content: {
            case: "variants",
            value: {
              spec: { method: "Placed from the family's tables." },
              items: consequences.map((consequence, index) => ({
                label: `c.${index + 1}A>G`,
                position: {
                  case: "genomic" as const,
                  value: {
                    start: BigInt(1101 + index),
                    end: BigInt(1101 + index),
                  },
                },
                consequence,
              })),
            },
          },
        },
      ],
    };
  }

  /** The mark that the map's legend draws beside each term: its outline and its fill. */
  function legendMarks(view: MiniElement): Record<string, string> {
    return Object.fromEntries(
      all(view, (element) => element.hasAttribute("data-legend-term")).map(
        (entry) => {
          const [mark] = all(entry, (element) => element.tagName === "PATH");
          if (mark === undefined) {
            throw new Error(`the legend draws no mark for ${drawn(entry)}`);
          }
          return [
            drawn(entry),
            `${mark.getAttribute("d")} ${mark.getAttribute("fill")}`,
          ];
        },
      ),
    );
  }

  test("words two consequence terms of one mark as the record states each, in the legend and on the marks", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        transcriptMap: mapOf(
          MolecularConsequence.SPLICE_DONOR_VARIANT,
          MolecularConsequence.SPLICE_ACCEPTOR_VARIANT,
        ),
      }),
    );
    await toggle(page, "Evidence for TST1");
    const view = section(page, "gene-view");
    expect(legend(view)).toEqual([
      "splice_donor_variant",
      "splice_acceptor_variant",
    ]);
    expect(marked(view)).toEqual([
      "c.1A>G, splice_donor_variant",
      "c.2A>G, splice_acceptor_variant",
    ]);
    const marks = legendMarks(view);
    expect(marks.splice_acceptor_variant).toBe(
      marks.splice_donor_variant ?? "",
    );
  });

  // Each row: a term that is near a category of the drawing library without being it, and a term
  // that is that category.
  test.each([
    [
      "splice_region_variant",
      "splice_donor_variant",
      MolecularConsequence.SPLICE_REGION_VARIANT,
      MolecularConsequence.SPLICE_DONOR_VARIANT,
    ],
    [
      "splice_donor_5th_base_variant",
      "splice_donor_variant",
      MolecularConsequence.SPLICE_DONOR_5TH_BASE_VARIANT,
      MolecularConsequence.SPLICE_DONOR_VARIANT,
    ],
    [
      "splice_donor_region_variant",
      "splice_donor_variant",
      MolecularConsequence.SPLICE_DONOR_REGION_VARIANT,
      MolecularConsequence.SPLICE_DONOR_VARIANT,
    ],
    [
      "splice_polypyrimidine_tract_variant",
      "splice_acceptor_variant",
      MolecularConsequence.SPLICE_POLYPYRIMIDINE_TRACT_VARIANT,
      MolecularConsequence.SPLICE_ACCEPTOR_VARIANT,
    ],
    [
      "start_retained_variant",
      "synonymous_variant",
      MolecularConsequence.START_RETAINED_VARIANT,
      MolecularConsequence.SYNONYMOUS_VARIANT,
    ],
    [
      "stop_retained_variant",
      "synonymous_variant",
      MolecularConsequence.STOP_RETAINED_VARIANT,
      MolecularConsequence.SYNONYMOUS_VARIANT,
    ],
  ])(
    "draws %s with the mark of a term of no category, which is not the mark of %s",
    async (term, categoryTerm, consequence, category) => {
      const page = await mount(
        withGene({
          geneSymbol: "TST1",
          transcriptMap: mapOf(
            category,
            consequence,
            MolecularConsequence.CODING_SEQUENCE_VARIANT,
          ),
        }),
      );
      await toggle(page, "Evidence for TST1");
      const view = section(page, "gene-view");
      expect(legend(view)).toEqual([
        categoryTerm,
        term,
        "coding_sequence_variant",
      ]);
      const marks = legendMarks(view);
      expect(marks[term]).toBe(marks.coding_sequence_variant ?? "");
      expect(marks[term]).not.toBe(marks[categoryTerm] ?? "");
    },
  );

  test.each([
    ["upstream_gene_variant", MolecularConsequence.UPSTREAM_GENE_VARIANT],
    ["downstream_gene_variant", MolecularConsequence.DOWNSTREAM_GENE_VARIANT],
    ["transcript_ablation", MolecularConsequence.TRANSCRIPT_ABLATION],
    ["transcript_amplification", MolecularConsequence.TRANSCRIPT_AMPLIFICATION],
    ["feature_elongation", MolecularConsequence.FEATURE_ELONGATION],
    ["feature_truncation", MolecularConsequence.FEATURE_TRUNCATION],
  ])(
    "draws %s, which names no category of the drawing library, with the mark of a term of no category",
    async (term, consequence) => {
      const page = await mount(
        withGene({
          geneSymbol: "TST1",
          transcriptMap: mapOf(
            consequence,
            MolecularConsequence.CODING_SEQUENCE_VARIANT,
          ),
        }),
      );
      await toggle(page, "Evidence for TST1");
      const marks = legendMarks(section(page, "gene-view"));
      expect(marks[term]).toBe(marks.coding_sequence_variant ?? "");
    },
  );

  test("draws a transcript of the 500 exons that a map may hold, with its variant", async () => {
    const exons = Array.from({ length: 500 }, (_, index) => ({
      start: index * 100 + 1,
      end: index * 100 + 100,
      genomic: {
        start: BigInt(900_000 - index * 1000 - 99),
        end: BigInt(900_000 - index * 1000),
      },
      runs: [
        {
          start: index * 100 + 1,
          genomicStart: BigInt(900_000 - index * 1000 - 99),
          length: 100,
        },
      ],
    }));
    const large: GeneInit["transcriptMap"] = {
      transcript: {
        accession: "NM_999902.1",
        geneSymbol: "TST1",
        protein: "NP_999902.1",
        genomeBuild: "GRCh38",
        chromosomeAccession: "NC_000099.1",
        strand: -1,
        codingLength: 49_800,
        cdsStart: 101,
        exons,
      },
      tracks: [
        {
          label: "Candidate variants",
          content: {
            case: "variants",
            value: {
              spec: { method: "Placed from the family's tables." },
              items: [
                {
                  label: "c.24901-20_24901-17del",
                  position: {
                    case: "genomic",
                    value: { start: BigInt(650_016), end: BigInt(650_020) },
                  },
                  consequence: MolecularConsequence.INTRON_VARIANT,
                },
              ],
            },
          },
        },
      ],
      provenance: [{ source: "RefSeq", datasetVersions: ["release 1"] }],
    };
    const page = await mount(
      withGene({ geneSymbol: "TST1", transcriptMap: large }),
    );
    await toggle(page, "Evidence for TST1");
    // The variant lies in an intron, and its mark is named as the payload names it and no other way.
    expect(marked(section(page, "gene-view"))).toEqual([
      "c.24901-20_24901-17del, intron_variant",
    ]);
  });

  test("says the map's sources and their versions in the help on its heading", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        transcriptMap: {
          ...MAP,
          provenance: [
            { source: "RefSeq", datasetVersions: ["release 1"] },
            {
              source: "variants",
              datasetVersions: ["VEP: 110", "tables: 0.5"],
            },
          ],
        },
      }),
    );
    await toggle(page, "Evidence for TST1");
    expect(helpOn(heading(section(page, "gene-view"), "Gene view"))).toBe(
      "Source RefSeq: release 1Source variants: VEP: 110, tables: 0.5",
    );
  });

  test("stands between the phenotype and the gene's tables", async () => {
    const page = await mount(
      withGene({ geneSymbol: "TST1", transcriptMap: MAP }),
    );
    await toggle(page, "Evidence for TST1");
    const parts = all(section(page, "evidence"), (element) =>
      ["phenotype", "gene-view", "gene"].includes(
        element.getAttribute("data-section") ?? "",
      ),
    ).map((element) => element.getAttribute("data-section"));
    expect(parts).toEqual(["phenotype", "gene-view", "gene"]);
  });

  test("says under the map what the map lacks, as the block's line does", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        transcriptMap: MAP,
        gaps: [
          {
            block: Block.TRANSCRIPT_MAP,
            reason: "The map lacks chr1:2300 N><DEL> to 2420.",
          },
        ],
      }),
    );
    await toggle(page, "Evidence for TST1");
    expect(drawn(section(page, "gene-view"))).toContain(
      "The map lacks chr1:2300 N><DEL> to 2420.",
    );
    expect(drawn(section(page, "gene"))).not.toContain("The map lacks");
  });

  test("of a gene without a map draws none, and the gene's facts say why", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        gaps: [
          {
            block: Block.TRANSCRIPT_MAP,
            reason: "No map is drawn: the release holds no such transcript.",
          },
        ],
      }),
    );
    await toggle(page, "Evidence for TST1");
    expect(
      all(
        page,
        (element) => element.getAttribute("data-section") === "gene-view",
      ),
    ).toEqual([]);
    expect(drawn(section(page, "gene"))).toContain(
      "Gene view No map is drawn: the release holds no such transcript.",
    );
  });

  test("of a gene with neither a map nor a line about one draws nothing", async () => {
    const page = await mount(withGene({ geneSymbol: "TST1" }));
    await toggle(page, "Evidence for TST1");
    expect(drawn(section(page, "evidence"))).not.toContain("Gene view");
  });
});

describe("a variant's evidence", () => {
  const CALLS = {
    calls: [
      {
        sampleId: "s-1",
        genotype: "0/1",
        carries: true,
        zygosity: CallZygosity.HET,
        depth: 48,
        altReads: 12,
        genotypeQuality: 31,
      },
      { sampleId: "s-2", genotype: "./1", carries: true },
      {
        sampleId: "s-9",
        genotype: "0/0",
        carries: false,
        zygosity: CallZygosity.HOM_REF,
        depth: 0,
        altReads: 0,
      },
    ],
    callsSource: SOURCE,
  };

  /** The cells of the calls table, row by row. */
  async function calls(page: MiniElement): Promise<string[][]> {
    await openVariant(page);
    const card = section(page, "variant-evidence");
    return all(card, (element) => element.tagName === "TR")
      .map((row) =>
        all(
          row,
          (element) => element.tagName === "TH" || element.tagName === "TD",
        ).map(drawn),
      )
      .slice(1);
  }

  test("names each call's member, with the genotype, the reads and the allele balance worked out from them", async () => {
    const page = await mount(withEvidence(CALLS));
    expect((await calls(page))[0]).toEqual([
      "FAM-1-01 (affected male)",
      "0/1",
      "heterozygous",
      "48",
      "12",
      "0.25",
      "31",
    ]);
  });

  test("words a call that states no zygosity by whether the member carries the allele, and leaves what it does not state blank", async () => {
    const page = await mount(withEvidence(CALLS));
    expect((await calls(page))[1]).toEqual([
      "FAM-1-02 (unaffected female)",
      "./1",
      "carries it",
      "—",
      "—",
      "—",
      "—",
    ]);
  });

  test("says that a sample is none of the family's record, and works out no balance at depth 0", async () => {
    const page = await mount(withEvidence(CALLS));
    expect((await calls(page))[2]).toEqual([
      "s-9 no sample of the family's record",
      "0/0",
      "hom ref",
      "0",
      "0",
      "—",
      "—",
    ]);
  });

  /** The genotype, the words and the drawn state of each call of a table that holds `stated`. */
  async function callsOf(
    stated: { genotype?: string; carries?: boolean; zygosity?: CallZygosity }[],
    at: VariantInit = {},
  ): Promise<(string | null)[][]> {
    const page = await mount(
      withEvidence(
        {
          calls: stated.map((call, index) => ({
            sampleId: `s-${index + 1}`,
            ...call,
          })),
          callsSource: SOURCE,
        },
        {},
        at,
      ),
    );
    await openVariant(page);
    return all(
      section(page, "variant-evidence"),
      (element) => element.tagName === "TR",
    )
      .slice(1)
      .map((row) => {
        const cells = all(row, (element) => element.tagName === "TD");
        return [
          drawn(cells[0]),
          drawn(cells[1]),
          cells[1].getAttribute("data-carries"),
        ];
      });
  }

  test("words a call in which every allele is the variant's as this allele only, for a genotype of one allele as of two", async () => {
    expect(
      await callsOf([
        { genotype: "1", carries: true, zygosity: CallZygosity.HOM_ALT },
        { genotype: "1/1", carries: true, zygosity: CallZygosity.HOM_ALT },
      ]),
    ).toEqual([
      ["1", "this allele only", "yes"],
      ["1/1", "this allele only", "yes"],
    ]);
  });

  test("words a man's call on chrX as a woman's, by what the tables state of it", async () => {
    expect(
      await callsOf(
        [
          { genotype: "1/1", carries: true, zygosity: CallZygosity.HOM_ALT },
          { genotype: "1/1", carries: true, zygosity: CallZygosity.HOM_ALT },
        ],
        { chrom: "chrX", pos: 30_000_000, ref: "C", alt: "T" },
      ),
    ).toEqual([
      ["1/1", "this allele only", "yes"],
      ["1/1", "this allele only", "yes"],
    ]);
  });

  test("words a call without the allele by the tables' hom ref, which they also say of a member with another alternate allele", async () => {
    expect(
      await callsOf([
        { genotype: "0/0", carries: false, zygosity: CallZygosity.HOM_REF },
        { genotype: "0", carries: false, zygosity: CallZygosity.HOM_REF },
      ]),
    ).toEqual([
      ["0/0", "hom ref", "no"],
      ["0", "hom ref", "no"],
    ]);
  });

  test("draws a no-call as a state of its own, apart from a call without the allele", async () => {
    expect(
      await callsOf([
        { genotype: "./." },
        { genotype: "0/0", carries: false, zygosity: CallZygosity.HOM_REF },
      ]),
    ).toEqual([
      ["./.", "no call", "unstated"],
      ["0/0", "hom ref", "no"],
    ]);
  });

  test("draws a dash for a genotype that the tables do not state", async () => {
    expect(
      await callsOf([{ carries: true, zygosity: CallZygosity.HET }]),
    ).toEqual([["—", "heterozygous", "yes"]]);
  });

  test("says at the head of the calls what a genotype's digits are and that the tables have no word for a hemizygous call", async () => {
    const page = await mount(withEvidence(CALLS));
    await openVariant(page);
    const [heads] = all(
      section(page, "variant-evidence"),
      (element) => element.tagName === "TR",
    );
    expect(heads.textContent).toContain(GENOTYPE_HELP);
    expect(heads.textContent).toContain(CALL_HELP);
  });

  test("says under the calls of an Analysis that names no family that they cannot be matched to members", async () => {
    const page = await mount(withEvidence(CALLS), { family: null });
    await openVariant(page);
    expect(drawn(section(page, "variant-evidence"))).toContain(
      "This Analysis names no family, so the calls cannot be matched to its members.",
    );
  });

  test("states the origin in the variant's evidence as the run states it, with what it means", async () => {
    const page = await mount(
      withEvidence(
        CALLS,
        {},
        { zygosity: Zygosity.HEMIZYGOUS, origin: Origin.MATERNAL },
      ),
    );
    await openVariant(page);
    const card = section(page, "variant-evidence");
    expect(drawn(card)).toStartWith("Originmaternal");
    expect(card.textContent).toContain(
      `${ORIGIN_HELP[Origin.MATERNAL]}${ORIGIN_AXIS_HELP}`,
    );
  });

  test("reads no origin off the calls: a variant whose calls show it in neither parent reads as the run states it", async () => {
    const page = await mount(
      withEvidence(
        {
          calls: [
            {
              sampleId: "s-1",
              genotype: "0/1",
              carries: true,
              zygosity: CallZygosity.HET,
            },
            {
              sampleId: "s-2",
              genotype: "0/0",
              carries: false,
              zygosity: CallZygosity.HOM_REF,
            },
            {
              sampleId: "s-3",
              genotype: "0/0",
              carries: false,
              zygosity: CallZygosity.HOM_REF,
            },
          ],
          callsSource: SOURCE,
        },
        {},
        { origin: Origin.UNKNOWN },
      ),
    );
    expect(variantLines(page)[0][2]).toBe("het");
  });

  test("leaves an unknown origin off the variant's line, and says it is unknown in the variant's evidence", async () => {
    const page = await mount(
      withEvidence(
        CALLS,
        {},
        { zygosity: Zygosity.HETEROZYGOUS, origin: Origin.UNKNOWN },
      ),
    );
    expect(variantLines(page)[0][2]).toBe("het");
    await openVariant(page);
    expect(drawn(section(page, "variant-evidence"))).toStartWith(
      "Originunknown",
    );
  });

  test("says that the family's tables hold no ClinVar record, and never that ClinVar has none", async () => {
    const page = await mount(
      withEvidence({ clinvar: { noRecord: true, source: SOURCE } }),
    );
    await openVariant(page);
    expect(drawn(section(page, "variant-evidence"))).toContain(
      "ClinVarNo ClinVar record in the family's tables",
    );
  });

  test("states a ClinVar record's classification and review stars, and links to its page in a new tab", async () => {
    const page = await mount(
      withEvidence({
        clinvar: {
          variationId: "VCV999999201",
          classification: "Likely pathogenic",
          reviewStars: 2,
          source: SOURCE,
        },
      }),
    );
    await openVariant(page);
    const card = section(page, "variant-evidence");
    expect(drawn(card)).toContain("ClinVarLikely pathogenicView in ClinVar");
    const [stars] = all(
      card,
      (element) => element.getAttribute("role") === "img",
    );
    expect(stars.getAttribute("aria-label")).toBe("2 review stars of 4");
    const [link] = all(card, (element) => element.tagName === "A");
    expect([
      link.getAttribute("href"),
      link.getAttribute("target"),
      link.getAttribute("rel"),
    ]).toEqual([
      "https://www.ncbi.nlm.nih.gov/clinvar/variation/999999201/",
      "_blank",
      "noreferrer",
    ]);
  });

  test("follows a ClinVar record's classification on the card with how many conditions the record lists and each of them in ClinVar's words, the diagnosis's disease or not", async () => {
    const page = await mount(
      withEvidence(
        {
          clinvar: {
            variationId: "VCV999999201",
            classification: "Pathogenic",
            reviewStars: 2,
            conditions: [
              "Example deafness, recessive",
              "Example encephalopathy",
              "not provided",
            ],
            source: SOURCE,
          },
        },
        { disease: "Example encephalopathy" },
      ),
    );
    await openVariant(page);
    expect(drawn(section(page, "variant-evidence"))).toContain(
      "ClinVarPathogenicView in ClinVar3 conditions, in ClinVar's wordsExample deafness, recessiveExample encephalopathynot providedPredictors",
    );
  });

  test("holds every condition of a ClinVar record of sixty-three on the card, under their count", async () => {
    const page = await mount(
      withEvidence({
        clinvar: {
          variationId: "VCV999999201",
          classification: "Pathogenic",
          conditions: Array.from(
            { length: 63 },
            (_, index) => `Example condition ${index + 1}`,
          ),
          source: SOURCE,
        },
      }),
    );
    await openVariant(page);
    const card = section(page, "variant-evidence");
    expect(drawn(card)).toContain("63 conditions, in ClinVar's words");
    const [conditions] = all(card, (element) =>
      element.hasAttribute("data-clinvar-conditions"),
    );
    const listed = all(conditions, (element) => element.tagName === "LI").map(
      drawn,
    );
    expect(listed).toHaveLength(63);
    expect(listed.at(-1)).toBe("Example condition 63");
  });

  test.each([
    [["not provided"], "1 condition, in ClinVar's wordsnot provided"],
    [[], "no condition stated"],
  ])(
    "says of a ClinVar record with the conditions %p: %s",
    async (conditions, said) => {
      const page = await mount(
        withEvidence({
          clinvar: {
            variationId: "VCV999999201",
            classification: "Benign",
            conditions,
            source: SOURCE,
          },
        }),
      );
      await openVariant(page);
      expect(drawn(section(page, "variant-evidence"))).toContain(
        `ClinVarBenignView in ClinVar${said}Predictors`,
      );
    },
  );

  test("says nothing of conditions where the family's tables hold no ClinVar record", async () => {
    const page = await mount(
      withEvidence({ clinvar: { noRecord: true, source: SOURCE } }),
    );
    await openVariant(page);
    expect(drawn(section(page, "variant-evidence"))).toContain(
      "ClinVarNo ClinVar record in the family's tablesPredictors",
    );
  });

  test("states every score with its predictor's name, and the policy's with its initial points in words", async () => {
    const page = await mount(
      withEvidence({
        scores: [
          { predictor: Predictor.REVEL, score: 0.5, source: SOURCE },
          {
            predictor: Predictor.ALPHAMISSENSE,
            score: 0.98,
            policyPick: true,
            points: "3.0",
            source: SOURCE,
          },
        ],
      }),
    );
    await openVariant(page);
    const card = drawn(section(page, "variant-evidence"));
    expect(card).toContain(
      "PredictorsREVEL 0.5AlphaMissense 0.98+3 initial pointsselected by the SVCv4 predictor policyPopulation",
    );
    expect(card).not.toContain(NO_POLICY_SCORE);
  });

  // A constraint block's source as the builder writes it for the values that the block holds: the
  // tables of those values, and their files in the order of the z-score, the ratio and the MPC.
  const Z_FILE = "genomic_constraint: file windows.txt";
  const RATIO_FILE = "mcr: file regions.tsv";
  const MPC_FILE = "mpc: file scores.tsv";

  /** The lines of the constraint values of the first variant's opened evidence, each as its label
   *  and what is drawn after it. */
  function constraintValues(page: MiniElement): [string, string][] {
    return all(section(page, "variant-evidence"), (element) =>
      element.hasAttribute("data-constraint"),
    ).map((line) => {
      const [label] = all(line, (element) =>
        element.hasAttribute("aria-describedby"),
      );
      if (label === undefined) throw new Error("a line without a label");
      return [drawn(label), drawn(line).slice(drawn(label).length).trim()];
    });
  }

  test("states each constraint value that the record holds under its label, between the predictors and the population", async () => {
    const page = await mount(
      withEvidence({
        scores: [{ predictor: Predictor.REVEL, score: 0.5, source: SOURCE }],
        constraint: {
          regionalMissense: { observedExpected: 0.25, highCoverage: true },
          mpc: 1.5,
          genomicZ: 2.75,
          source: {
            name: "variants, transcripts",
            versions: [Z_FILE, RATIO_FILE, MPC_FILE],
          },
        },
      }),
    );
    await openVariant(page);
    expect(drawn(section(page, "variant-evidence"))).toContain(
      `PredictorsREVEL 0.5${NO_POLICY_SCORE}ConstraintRegional missense constraint (o/e) 0.25region with high coverage in gnomADMPC 1.5Genomic constraint (z) 2.75Population`,
    );
  });

  test("draws a constraint value of zero as a value that the record states", async () => {
    const page = await mount(
      withEvidence({
        constraint: {
          regionalMissense: { observedExpected: 0 },
          mpc: 0,
          genomicZ: 0,
          source: {
            name: "variants, transcripts",
            versions: [Z_FILE, RATIO_FILE, MPC_FILE],
          },
        },
      }),
    );
    await openVariant(page);
    expect(constraintValues(page)).toEqual([
      ["Regional missense constraint (o/e)", "0"],
      ["MPC", "0"],
      ["Genomic constraint (z)", "0"],
    ]);
  });

  test("draws no line for a constraint value that the record leaves unset", async () => {
    const page = await mount(
      withEvidence({
        constraint: {
          genomicZ: 2.75,
          source: { name: "variants", versions: [Z_FILE] },
        },
      }),
    );
    await openVariant(page);
    expect(constraintValues(page)).toEqual([
      ["Genomic constraint (z)", "2.75"],
    ]);
  });

  test("writes a constraint value in the fewest digits of its 32-bit number, a negative one with a minus sign", async () => {
    const page = await mount(
      withEvidence({
        constraint: {
          // What a reader of the wire gets for the 32-bit numbers 1.87 and -0.35.
          mpc: 1.8700000047683716,
          genomicZ: -0.3499999940395355,
          source: {
            name: "variants, transcripts",
            versions: [Z_FILE, MPC_FILE],
          },
        },
      }),
    );
    await openVariant(page);
    expect(constraintValues(page)).toEqual([
      ["MPC", "1.87"],
      ["Genomic constraint (z)", "\u22120.35"],
    ]);
  });

  test.each([
    [true, "0.25region with high coverage in gnomAD"],
    [false, "0.25region without high coverage in gnomAD"],
    [undefined, "0.25"],
  ])(
    "says of a region whose coverage the record states as %p what it states, beside the ratio",
    async (highCoverage, shown) => {
      const page = await mount(
        withEvidence({
          constraint: {
            regionalMissense: { observedExpected: 0.25, highCoverage },
            source: { name: "transcripts", versions: [RATIO_FILE] },
          },
        }),
      );
      await openVariant(page);
      expect(constraintValues(page)).toEqual([
        ["Regional missense constraint (o/e)", shown],
      ]);
    },
  );

  test("colours no constraint value, a low ratio and a high score included", async () => {
    const page = await mount(
      withEvidence({
        constraint: {
          regionalMissense: { observedExpected: 0.0625 },
          mpc: 3.5,
          genomicZ: 6.25,
          source: {
            name: "variants, transcripts",
            versions: [Z_FILE, RATIO_FILE, MPC_FILE],
          },
        },
      }),
    );
    await openVariant(page);
    const lines = all(section(page, "variant-evidence"), (element) =>
      element.hasAttribute("data-constraint"),
    );
    expect(lines.length).toBe(3);
    expect(
      lines.flatMap((line) =>
        all(
          line,
          (element) =>
            element.hasAttribute("data-support") ||
            (element.getAttribute("class") ?? "").includes("text-support-"),
        ),
      ),
    ).toEqual([]);
  });

  test("lists the constraint values in the full evidence, above their source", async () => {
    const page = await mount(
      withEvidence({
        constraint: {
          regionalMissense: { observedExpected: 0.25, highCoverage: false },
          genomicZ: 2.75,
          source: {
            name: "variants, transcripts",
            versions: [
              "genomic_constraint: file windows.txt",
              "mcr: file regions.tsv",
            ],
          },
        },
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for chr5:50,000,000 G>A");
    expect(drawn(section(page, "all-evidence"))).toContain(
      "Constraint in gnomADRegional missense constraint (o/e)0.25region without high coverage in gnomADGenomic constraint (z)2.75Source variants, transcripts: genomic_constraint: file windows.txt, mcr: file regions.tsv",
    );
  });

  test("says in the full evidence that the points beside the policy's score are initial points", async () => {
    const page = await mount(
      withEvidence({
        scores: [
          {
            predictor: Predictor.ALPHAMISSENSE,
            score: 0.98,
            policyPick: true,
            points: "3.0",
            source: SOURCE,
          },
        ],
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for chr5:50,000,000 G>A");
    expect(drawn(section(page, "all-evidence"))).toContain(
      "0.98selected, +3 initial points",
    );
  });

  test("names the conditions of a ClinVar record as the record states them, ClinVar's words for none among them, and counts them", async () => {
    const page = await mount(
      withEvidence({
        clinvar: {
          variationId: "VCV999999201",
          classification: "Likely pathogenic",
          conditions: ["Example syndrome", "not provided"],
          source: SOURCE,
        },
      }),
    );
    await openVariant(page);
    expect(drawn(section(page, "variant-evidence"))).toContain(
      "All evidence2 ClinVar conditions",
    );
    await toggle(page, "All evidence for chr5:50,000,000 G>A");
    expect(drawn(section(page, "all-evidence"))).toContain(
      "ConditionsExample syndromenot providedSource variants: release 1",
    );
  });

  test("draws ClinVar's words for no condition as the one condition of a record that holds them alone", async () => {
    const page = await mount(
      withEvidence({
        clinvar: {
          variationId: "VCV999999201",
          classification: "Uncertain significance",
          conditions: ["not specified"],
          source: SOURCE,
        },
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for chr5:50,000,000 G>A");
    expect(drawn(section(page, "all-evidence"))).toContain(
      "Conditionnot specifiedSource variants: release 1",
    );
  });

  test("says of a transcript the annotation does not state that alone", async () => {
    const page = await mount(
      withEvidence({
        annotation: { hgvsG: "NC_000005.10:g.50000000G>A", source: SOURCE },
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for chr5:50,000,000 G>A");
    expect(drawn(section(page, "all-evidence"))).toContain(
      "Transcriptnot statedHGVS c.",
    );
  });

  test("says nothing of MANE Select on a transcript whose annotation leaves the flag unset", async () => {
    const page = await mount(
      withEvidence({
        annotation: {
          transcript: "NM_000000.1",
          maneSelect: false,
          hgvsC: "NM_000000.1:c.500G>A",
          source: SOURCE,
        },
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for c.500G>A");
    expect(drawn(section(page, "all-evidence"))).toContain(
      "TranscriptNM_000000.1HGVS c.",
    );
  });

  test("says on the MANE Select tag that a transcript without the tag is not shown to be anything else", async () => {
    const page = await mount(
      withEvidence({
        annotation: {
          transcript: "NM_000000.1",
          maneSelect: true,
          hgvsC: "NM_000000.1:c.500G>A",
          source: SOURCE,
        },
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for c.500G>A");
    expect(section(page, "all-evidence").textContent).toContain(
      `MANE Select${MANE_SELECT_HELP}`,
    );
  });

  test("states the joint counts and each callset's under one row of headings, a callset's frequency being its own count over its own allele number", async () => {
    const page = await mount(
      withEvidence({
        population: {
          joint: {
            alleleCount: BigInt(3),
            homozygotes: BigInt(0),
            frequency: 0.0042,
          },
          exomes: {
            alleleCount: BigInt(2),
            alleleNumber: BigInt(1000),
            homozygotes: BigInt(0),
          },
          genomes: { alleleCount: BigInt(1), alleleNumber: BigInt(400) },
          source: SOURCE,
        },
      }),
    );
    await openVariant(page);
    const card = section(page, "variant-evidence");
    expect(
      all(card, (element) => element.hasAttribute("data-population")).flatMap(
        (table) =>
          all(table, (element) => element.tagName === "TR").slice(0, 1),
      )[0].textContent,
    ).toBe("CallsetAllelesAllele numberFrequencyHomozygotes");
    expect(populationRows(card)).toEqual([
      ["Total", "3", "—", "0.0042", "0"],
      ["Exomes", "2", "1,000", "0.0020", "0"],
      ["Genomes", "1", "400", "0.0025", "—"],
    ]);
  });

  test("says of a callset that the record does not hold that it does not hold the allele, and draws no zero for it", async () => {
    const page = await mount(
      withEvidence({
        population: {
          joint: { alleleCount: BigInt(3) },
          exomes: { alleleCount: BigInt(3), alleleNumber: BigInt(1000) },
          source: SOURCE,
        },
      }),
    );
    await openVariant(page);
    expect(populationRows(section(page, "variant-evidence"))[2]).toEqual([
      "Genomes",
      "does not hold the allele",
    ]);
  });

  test("says that the source states no joint count for a block that holds a callset alone", async () => {
    const page = await mount(
      withEvidence({
        population: {
          genomes: { alleleCount: BigInt(3), alleleNumber: BigInt(1000) },
          source: SOURCE,
        },
      }),
    );
    await openVariant(page);
    expect(populationRows(section(page, "variant-evidence"))).toEqual([
      ["Total", "no total count stated"],
      ["Exomes", "does not hold the allele"],
      ["Genomes", "3", "1,000", "0.0030", "—"],
    ]);
  });

  test("draws a column of hemizygotes where a callset states a count of them, and none for the joint line", async () => {
    const page = await mount(
      withEvidence({
        population: {
          joint: { alleleCount: BigInt(5) },
          exomes: {
            alleleCount: BigInt(5),
            alleleNumber: BigInt(2000),
            hemizygotes: BigInt(2),
          },
          genomes: { alleleCount: BigInt(0), alleleNumber: BigInt(500) },
          source: SOURCE,
        },
      }),
    );
    await openVariant(page);
    expect(populationRows(section(page, "variant-evidence"))).toEqual([
      ["Total", "5", "—", "—", "—", "—"],
      ["Exomes", "5", "2,000", "0.0025", "—", "2"],
      ["Genomes", "0", "500", "0", "—", "—"],
    ]);
  });

  test("puts the link to gnomAD on a line of its own under the counts, in words that say which release it opens", async () => {
    const page = await mount(
      withEvidence({
        population: { joint: { alleleCount: BigInt(3) }, source: SOURCE },
      }),
    );
    await openVariant(page);
    expect(drawn(section(page, "variant-evidence"))).toContain(
      "Genomesdoes not hold the alleleView in gnomAD v4Show reads",
    );
  });

  test("says of a variant the source holds no gnomAD entry for that there is no entry", async () => {
    const page = await mount(withEvidence({ population: { source: SOURCE } }));
    await openVariant(page);
    expect(drawn(section(page, "variant-evidence"))).toContain(
      "PopulationNo gnomAD entryView in gnomAD v4",
    );
  });

  test("says the same in the variant's full evidence, above the source", async () => {
    const page = await mount(withEvidence({ population: { source: SOURCE } }));
    await openVariant(page);
    await toggle(page, "All evidence for chr5:50,000,000 G>A");
    expect(drawn(section(page, "all-evidence"))).toContain(
      "Population counts in gnomADNo gnomAD entrySource variants: release 1",
    );
  });

  test("links to the variant's page in gnomAD", async () => {
    const page = await mount(
      withEvidence({
        population: { joint: { alleleCount: BigInt(3) }, source: SOURCE },
      }),
    );
    await openVariant(page);
    const card = section(page, "variant-evidence");
    const [link] = all(card, (element) => element.tagName === "A");
    expect(link.getAttribute("href")).toBe(
      "https://gnomad.broadinstitute.org/variant/5-50000000-G-A?dataset=gnomad_r4",
    );
  });

  test.each([
    ["Pathogenic", "P"],
    ["Likely pathogenic", "LP"],
    ["Pathogenic/Likely pathogenic", "P/LP"],
    ["Uncertain significance", "VUS"],
    ["Conflicting classifications of pathogenicity", "Conflicting"],
    ["Likely benign", "LB"],
    ["Benign", "B"],
    ["likely pathogenic", "LP"],
    [" Pathogenic ", "P"],
    ["Pathogenic; risk factor", "Pathogenic; risk factor"],
    ["Pathogenic, low penetrance", "Pathogenic, low penetrance"],
    ["risk factor", "risk factor"],
  ])(
    "words the ClinVar classification %p on a variant's line as %p: a short form for the whole of it alone",
    async (classification, short) => {
      const page = await mount(
        withEvidence({
          clinvar: {
            variationId: "VCV000012345",
            classification,
            source: SOURCE,
          },
        }),
      );
      expect(variantLines(page)[0][3]).toBe(short);
    },
  );

  test("links the ClinVar classification on a variant's line to its record in ClinVar, in a new tab", async () => {
    const page = await mount(
      withEvidence({
        clinvar: {
          variationId: "VCV000012345",
          classification: "Likely pathogenic",
          source: SOURCE,
        },
      }),
    );
    const cells = all(
      page,
      (element) => element.getAttribute("role") === "cell",
    );
    const links = all(cells[3], (element) => element.tagName === "A");
    expect(
      links.map((link) => [
        link.getAttribute("href"),
        link.getAttribute("target"),
      ]),
    ).toEqual([
      ["https://www.ncbi.nlm.nih.gov/clinvar/variation/12345/", "_blank"],
    ]);
  });

  test("puts a dash on a variant's line where the tables hold no ClinVar record, with the reason to a screen reader", async () => {
    const page = await mount(
      withEvidence({ clinvar: { noRecord: true, source: SOURCE } }),
    );
    const cells = all(
      page,
      (element) => element.getAttribute("role") === "cell",
    );
    expect(drawn(cells[3])).toBe("—");
    expect(cells[3].textContent).toContain(
      "No ClinVar record in the family's tables.",
    );
  });

  test("links the gnomAD frequency on a variant's line to its page in gnomAD v4, in a new tab, and leaves the homozygotes after it plain", async () => {
    const page = await mount(
      withEvidence({
        population: {
          joint: {
            alleleCount: BigInt(3),
            homozygotes: BigInt(2),
            frequency: 0.0000021,
          },
          source: SOURCE,
        },
      }),
    );
    const cells = all(
      page,
      (element) => element.getAttribute("role") === "cell",
    );
    const links = all(cells[4], (element) => element.tagName === "A");
    expect(
      links.map((link) => [
        drawn(link),
        link.getAttribute("href"),
        link.getAttribute("target"),
      ]),
    ).toEqual([
      [
        "2.1e-6",
        "https://gnomad.broadinstitute.org/variant/5-50000000-G-A?dataset=gnomad_r4",
        "_blank",
      ],
    ]);
    expect(drawn(cells[4])).toBe("2.1e-6 (2 hom)");
  });

  test("puts a dash on a variant's line where the source holds no gnomAD entry, with the reason to a screen reader", async () => {
    const page = await mount(withEvidence({ population: { source: SOURCE } }));
    const cells = all(
      page,
      (element) => element.getAttribute("role") === "cell",
    );
    expect(drawn(cells[4])).toBe("—");
    expect(cells[4].textContent).toContain(
      "No gnomAD entry: the family's tables hold none",
    );
  });

  test("links the dash of a variant that has no gnomAD entry to its page in gnomAD v4, in a new tab", async () => {
    const page = await mount(withEvidence({ population: { source: SOURCE } }));
    const cells = all(
      page,
      (element) => element.getAttribute("role") === "cell",
    );
    const links = all(cells[4], (element) => element.tagName === "A");
    expect(
      links.map((link) => [
        link.getAttribute("href"),
        link.getAttribute("target"),
      ]),
    ).toEqual([
      [
        "https://gnomad.broadinstitute.org/variant/5-50000000-G-A?dataset=gnomad_r4",
        "_blank",
      ],
    ]);
  });

  test("draws what a block that is there lacks as a line under it", async () => {
    const page = await mount(
      withEvidence({
        scores: [{ predictor: Predictor.REVEL, score: 0.5, source: SOURCE }],
        gaps: [
          {
            block: Block.SCORES,
            reason:
              "The tables hold no AlphaMissense score on this transcript.",
          },
        ],
      }),
    );
    await openVariant(page);
    expect(drawn(section(page, "variant-evidence"))).toContain(
      `PredictorsREVEL 0.5${NO_POLICY_SCORE}The tables hold no AlphaMissense score on this transcript.`,
    );
  });

  test("says that the record holds no facts about a variant with no evidence", async () => {
    const page = await mount(list());
    await openVariant(page);
    expect(drawn(section(page, "variant-evidence"))).toContain(
      "The record holds no facts about this variant from a source.",
    );
  });

  test("draws every HGVS expression whole, with its accession, two clicks down", async () => {
    const page = await mount(
      withEvidence({
        annotation: {
          transcript: "NM_000000.1",
          maneSelect: true,
          hgvsC: "NM_000000.1:c.500G>A",
          hgvsG: "NC_000005.10:g.50000000G>A",
          consequences: ["missense_variant", "splice_region_variant"],
          source: SOURCE,
        },
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for c.500G>A");
    const text = drawn(section(page, "all-evidence"));
    expect(text).toContain(
      "Consequencesmissense_variant, splice_region_variant",
    );
    expect(text).toContain("Call file rowchr5:50,000,000 G > A on GRCh38");
    expect(text).toContain("TranscriptNM_000000.1 MANE Select");
    expect(text).toContain("HGVS c.NM_000000.1:c.500G>A");
    expect(text).toContain("HGVS p.not stated");
    expect(text).toContain("HGVS g.NC_000005.10:g.50000000G>A");
    expect(text).toContain("Source variants: release 1");
  });

  test("lists every line saying what a block lacks, under the block's name", async () => {
    const page = await mount(
      withEvidence({
        gaps: [
          { block: Block.CALLS, reason: "The tables hold no row." },
          { block: Block.CLINVAR, reason: "The tables were made without it." },
        ],
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for chr5:50,000,000 G>A");
    expect(drawn(section(page, "all-evidence"))).toContain(
      "GapsCallsThe tables hold no row.ClinVarThe tables were made without it.",
    );
  });

  test("lists each callset's ancestry groups under its row, by gnomAD's name for the group's code with the code after it, and each with its own allele number", async () => {
    const page = await mount(
      withEvidence({
        population: {
          joint: { alleleCount: BigInt(7) },
          exomes: {
            alleleCount: BigInt(5),
            alleleNumber: BigInt(1500),
            byAncestry: [
              {
                group: "nfe",
                alleleCount: BigInt(5),
                alleleNumber: BigInt(1250),
                homozygotes: BigInt(0),
              },
              { group: "Example group", alleleCount: BigInt(0) },
            ],
          },
          genomes: {
            alleleCount: BigInt(2),
            alleleNumber: BigInt(400),
            byAncestry: [
              {
                group: "ami",
                alleleCount: BigInt(2),
                alleleNumber: BigInt(100),
              },
            ],
          },
          source: SOURCE,
        },
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for chr5:50,000,000 G>A");
    expect(populationRows(section(page, "all-evidence"))).toEqual([
      ["Total", "7", "—", "—", "—"],
      ["Exomes", "5", "1,500", "0.0033", "—"],
      ["European (non-Finnish) nfe", "5", "1,250", "0.0040", "0"],
      ["Example group", "0", "—", "—", "—"],
      ["Genomes", "2", "400", "0.0050", "—"],
      ["Amish ami", "2", "100", "0.020", "—"],
    ]);
  });

  test("leaves the ancestry groups out of the variant's card, which holds the callsets' rows alone", async () => {
    const page = await mount(
      withEvidence({
        population: {
          exomes: {
            alleleCount: BigInt(5),
            byAncestry: [{ group: "nfe", alleleCount: BigInt(5) }],
          },
          source: SOURCE,
        },
      }),
    );
    await openVariant(page);
    expect(
      populationRows(section(page, "variant-evidence")).map((row) => row[0]),
    ).toEqual(["Total", "Exomes", "Genomes"]);
  });

  test("states a ClinVar record's accession and classification in the full evidence", async () => {
    const page = await mount(
      withEvidence({
        clinvar: {
          variationId: "VCV999999201",
          classification: "Likely pathogenic",
          source: SOURCE,
        },
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for chr5:50,000,000 G>A");
    expect(drawn(section(page, "all-evidence"))).toContain(
      "AccessionVCV999999201ClassificationLikely pathogenic",
    );
  });
});

describe("the evidence of a diagnosis's variants", () => {
  const OPEN = "Evidence for Example encephalopathy";

  /** A list of one diagnosis of the variants at `positions`, each maternal, in `phase`. */
  function of(
    positions: number[],
    phase: Phase,
    stated: VariantInit = {},
  ): CandidateDiagnoses {
    return list({
      ranked: [
        entry({
          diagnoses: [
            diagnosis({
              inheritance: Inheritance.AUTOSOMAL_RECESSIVE,
              phase,
              variants: positions.map((pos) =>
                variant({
                  id: `v${pos}`,
                  pos,
                  zygosity: Zygosity.HETEROZYGOUS,
                  origin: Origin.MATERNAL,
                  ...stated,
                }),
              ),
            }),
          ],
        }),
      ],
    });
  }

  /** The variants whose evidence is open, by the label of the chevron on each line. */
  const opened = (page: MiniElement): string[] =>
    all(
      page,
      (element) => element.getAttribute("data-section") === "variant-evidence",
    ).map((section) => section.getAttribute("aria-label") ?? "");

  test("starts shut on every line", async () => {
    const page = await mount(of([100, 200], Phase.TRANS));
    expect(opened(page)).toEqual([]);
  });

  test("opens under its own line, one variant at a time", async () => {
    const page = await mount(of([100, 200, 300], Phase.TRANS));
    await toggle(page, "Facts about chr5:200 G>A");
    expect(opened(page)).toEqual(["Facts about chr5:200 G>A"]);
  });

  test("shuts again on the same chevron", async () => {
    const page = await mount(of([100], Phase.UNSPECIFIED));
    await toggle(page, "Facts about chr5:100 G>A");
    await toggle(page, "Facts about chr5:100 G>A");
    expect(opened(page)).toEqual([]);
  });

  test("is not in the gene's evidence, which the diagnosis's title opens", async () => {
    const page = await mount(of([100], Phase.UNSPECIFIED));
    await toggle(page, OPEN);
    expect(opened(page)).toEqual([]);
    expect(section(page, "evidence")).toBeDefined();
  });

  test("says on a shut line that its reads were checked", async () => {
    const page = await mount(
      of([100, 200], Phase.TRANS, { readsChecked: true }),
    );
    expect(variantLines(page).map((cells) => cells[0])).toEqual([
      "chr5:100 G > AReads checked",
      "chr5:200 G > AReads checked",
    ]);
  });
});

describe("the candidates set aside", () => {
  const SET_ASIDE = [
    {
      candidate: "GENE1 c.1A>G",
      reason: "inherited from an unaffected parent",
    },
    { candidate: "GENE2", reason: "no second variant" },
    { candidate: "GENE3", reason: "too common" },
    { candidate: "GENE4", reason: "benign in ClinVar" },
    {
      candidate:
        "Three missense in genes of dominant epilepsy, each from a parent",
      reason: "several candidates in one line",
    },
  ];

  test("are counted on one row that names each short one whole, and no phrase", async () => {
    const page = await mount(list({ setAside: SET_ASIDE }));
    expect(drawn(section(page, "set-aside"))).toBe(
      "5 set asideGENE1 c.1A>GGENE2GENE3GENE4",
    );
  });

  test("are named on the row up to the first phrase, and none after it", async () => {
    const page = await mount(
      list({
        setAside: [
          { candidate: "GENE1 c.1A>G", reason: "too common" },
          {
            candidate:
              "Three missense in genes of dominant epilepsy, each from a parent",
            reason: "several candidates in one line",
          },
          { candidate: "GENE2", reason: "no second variant" },
        ],
      }),
    );
    expect(drawn(section(page, "set-aside"))).toBe("3 set asideGENE1 c.1A>G");
  });

  test("are counted and not named on the row where the first is a phrase", async () => {
    const page = await mount(
      list({
        setAside: [
          {
            candidate:
              "Three missense in genes of dominant epilepsy, each from a parent",
            reason: "several candidates in one line",
          },
          { candidate: "GENE2", reason: "no second variant" },
        ],
      }),
    );
    expect(drawn(section(page, "set-aside"))).toBe("2 set aside");
  });

  test("are listed each with its reason once the row is opened, a phrase too", async () => {
    const page = await mount(list({ setAside: SET_ASIDE }));
    await toggle(page, "Candidates set aside");
    expect(
      all(
        section(page, "set-aside"),
        (element) => element.tagName === "LI",
      ).map(drawn),
    ).toEqual([
      "GENE1 c.1A>Ginherited from an unaffected parent",
      "GENE2no second variant",
      "GENE3too common",
      "GENE4benign in ClinVar",
      "Three missense in genes of dominant epilepsy, each from a parentseveral candidates in one line",
    ]);
  });
});

/** The entries of every source stated under `node`, in a line or in a heading's help, in the
 *  page's order. */
function sourceEntries(node: MiniElement): MiniElement[] {
  return all(node, (element) => element.hasAttribute("data-source-entry"));
}

describe("a source with its versions", () => {
  /** The whole text of each entry under `node`. An entry is one element, which a line breaks
   *  around before it breaks inside it; that break is the browser's and no page without layout
   *  shows it. */
  function entries(node: MiniElement): string[] {
    return sourceEntries(node).map((entry) => entry.textContent);
  }

  test("in the help on the heading of a gene's curations holds the source's name with its first version, and each further version, in an element of its own", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        validitySource: {
          name: "GeneDisease.DescribeGene",
          versions: ["ClinGen Gene Validity: 2026-10-01", "GenCC: 2026-09-18"],
        },
      }),
    );
    await toggle(page, "Evidence for TST1");
    expect(entries(section(page, "gene"))).toEqual([
      "Source GeneDisease.DescribeGene: ClinGen Gene Validity: 2026-10-01,",
      "GenCC: 2026-09-18",
    ]);
  });

  test("in a predictor score's row holds the source's name with its first version, and each further version, in an element of its own", async () => {
    const page = await mount(
      withEvidence({
        scores: [
          {
            predictor: Predictor.REVEL,
            score: 0.61,
            source: {
              name: "variants",
              versions: ["REVEL SmallVariant: 20200205", "dbNSFP: 4.9"],
            },
          },
        ],
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for chr5:50,000,000 G>A");
    expect(entries(section(page, "all-evidence"))).toEqual([
      "variants, REVEL SmallVariant: 20200205,",
      "dbNSFP: 4.9",
    ]);
  });

  test("of a source that states no version holds the name alone", async () => {
    const page = await mount(
      withEvidence({
        calls: [
          {
            sampleId: "s-1",
            genotype: "0/1",
            carries: true,
            zygosity: CallZygosity.HET,
          },
        ],
        callsSource: { name: "variants", versions: [] },
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for chr5:50,000,000 G>A");
    expect(entries(section(page, "all-evidence"))).toEqual(["Source variants"]);
  });
});

describe("a word that a line could end inside", () => {
  /** The words under `node` that are held on one line: the text of each span that only holds its
   *  text together. A page without layout shows the hold by that class alone. */
  function heldWords(node: MiniElement): string[] {
    return all(
      node,
      (element) => element.getAttribute("class") === "whitespace-nowrap",
    ).map((element) => element.textContent);
  }

  test("of a passage is held on one line, and an expression longer than a word is left to break", async () => {
    const page = await mount(
      list({
        summary:
          "An X-linked disease, by NM_000000000.12:c.1234-87_1456+212del.",
      }),
    );
    expect(heldWords(section(page, "header"))).toEqual(["X-linked"]);
  });

  test.each([
    ["a protein change", "The variant p.(Arg338Trp) is rare.", "p.(Arg338Trp)"],
    [
      "a range of coordinates",
      "It lies in chr7:1,000,000-1,400,000 with others.",
      "chr7:1,000,000-1,400,000",
    ],
    ["a date", "Read on 2026-10-02 from the tables.", "2026-10-02"],
    [
      "a label in brackets",
      "Seen in European (non-Finnish) samples.",
      "(non-Finnish)",
    ],
  ])("is held on one line where it is %s", async (_, summary, held) => {
    const page = await mount(list({ summary }));
    expect(heldWords(section(page, "header"))).toEqual([held]);
  });

  test("is held on one line in a rationale, a quoted passage and a reason for setting aside", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            rationale: "The change p.(Arg338Trp) is new.",
            citations: [
              {
                docId: "11111111-1111-4111-8111-111111111111",
                quote: "carriers of p.(Thr902Ser) were affected",
              },
            ],
          }),
        ],
        setAside: [{ candidate: "GENE9", reason: "benign as p.(Ala5Val)" }],
      }),
    );
    await toggle(page, "Rationale for entry 1");
    await toggle(page, "Candidates set aside");
    expect(heldWords(section(page, "argument"))).toEqual([
      "p.(Arg338Trp)",
      "p.(Thr902Ser)",
    ]);
    expect(heldWords(section(page, "set-aside"))).toEqual(["p.(Ala5Val)"]);
  });

  test("is held on one line in an ancestry group's name", async () => {
    const page = await mount(
      withEvidence({
        population: {
          exomes: {
            alleleCount: BigInt(7),
            byAncestry: [{ group: "nfe", alleleCount: BigInt(5) }],
          },
          source: SOURCE,
        },
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for chr5:50,000,000 G>A");
    expect(heldWords(section(page, "all-evidence"))).toContain("(non-Finnish)");
  });

  test("of a diagnosis's disease is held on one line", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [diagnosis({ disease: "Example X-linked syndrome" })],
          }),
        ],
      }),
    );
    expect(heldWords(titleLine(page))).toEqual(["X-linked"]);
  });

  test("of the leading entry's disease is held on one line", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [diagnosis({ disease: "Example X-linked syndrome" })],
          }),
        ],
      }),
    );
    expect(heldWords(section(page, "outcome"))).toEqual(["X-linked"]);
  });

  test("of a statement's date is held on one line, and the date may break between two of them", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        validity: [
          {
            source: "GenCC",
            statements: [
              {
                submitter: "Example Submitter A",
                classification: "Moderate",
                date: "2018-03-30 13:31:56",
              },
            ],
          },
        ],
        validitySource: { name: "GeneDisease.DescribeGene" },
      }),
    );
    await toggle(page, "Evidence for TST1");
    const date = all(
      section(page, "gene"),
      (element) => element.tagName === "TD",
    )[5];
    expect({
      held: heldWords(date),
      whole: (date.getAttribute("class") ?? "")
        .split(" ")
        .includes("whitespace-nowrap"),
    }).toEqual({ held: ["2018-03-30", "13:31:56"], whole: false });
  });

  test("of the source of a gene's curations, in the help on their heading, is held on one line", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        validitySource: {
          name: "GeneDisease.DescribeGene",
          versions: ["ClinGen Gene Validity: 2026-10-01"],
        },
      }),
    );
    await toggle(page, "Evidence for TST1");
    expect(sourceEntries(section(page, "gene")).map(heldWords)).toEqual([
      ["GeneDisease.DescribeGene", "2026-10-01"],
    ]);
  });

  test("of the source of a block of a variant's full evidence is held on one line", async () => {
    const page = await mount(
      withEvidence({
        population: {
          joint: { alleleCount: BigInt(7) },
          source: {
            name: "variants",
            versions: ["gnomad-exome SmallVariant: 20251104"],
          },
        },
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for chr5:50,000,000 G>A");
    expect(sourceEntries(section(page, "all-evidence")).map(heldWords)).toEqual(
      [["gnomad-exome"]],
    );
  });

  test("of a predictor score's source is held on one line", async () => {
    const page = await mount(
      withEvidence({
        scores: [
          {
            predictor: Predictor.REVEL,
            score: 0.61,
            source: {
              name: "variants",
              versions: ["REVEL archive: revel-v1.3.zip"],
            },
          },
        ],
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for chr5:50,000,000 G>A");
    expect(sourceEntries(section(page, "all-evidence")).map(heldWords)).toEqual(
      [["revel-v1.3.zip"]],
    );
  });

  test("of a candidate set aside is held on one line", async () => {
    const page = await mount(
      list({
        setAside: [
          { candidate: "A non-coding deletion", reason: "too common" },
        ],
      }),
    );
    await toggle(page, "Candidates set aside");
    expect(
      all(
        section(page, "set-aside"),
        (element) => element.tagName === "LI",
      ).map(heldWords),
    ).toEqual([["non-coding"]]);
  });
});

describe("what an entry cites", () => {
  const PAPER_A = "11111111-1111-4111-8111-111111111111";
  const PAPER_B = "22222222-2222-4222-8222-222222222222";

  async function cited(
    citations: { docId: string; quote?: string }[],
  ): Promise<string[]> {
    const page = await mount(
      list({ ranked: [entry({ rationale: "It arose de novo.", citations })] }),
    );
    await toggle(page, "Rationale for entry 1");
    return all(
      section(page, "cited"),
      (element) => element.tagName === "LI",
    ).map(drawn);
  }

  test("is named a paper, with the passage quoted", async () => {
    expect(
      await cited([{ docId: PAPER_A, quote: "a de novo missense" }]),
    ).toEqual(["paper“a de novo missense”"]);
  });

  test("is told apart by paper where several are cited, two passages of one paper under one number", async () => {
    expect(
      await cited([
        { docId: PAPER_A, quote: "a de novo missense" },
        { docId: PAPER_B },
        { docId: PAPER_A, quote: "in the pore" },
      ]),
    ).toEqual([
      "paper 1“a de novo missense”",
      "paper 2cited as a whole",
      "paper 1“in the pore”",
    ]);
  });
});

describe("the help on a variant's facts", () => {
  const FILLED = {
    population: { joint: { alleleCount: BigInt(3) }, source: SOURCE },
    scores: [
      {
        predictor: Predictor.ALPHAMISSENSE,
        score: 0.98,
        policyPick: true,
        source: SOURCE,
      },
    ],
    clinvar: {
      variationId: "VCV999999202",
      classification: "Uncertain significance",
      source: SOURCE,
    },
    constraint: {
      regionalMissense: { observedExpected: 0.25 },
      mpc: 1.5,
      genomicZ: 2.75,
      source: {
        name: "variants, transcripts",
        versions: [
          "genomic_constraint: file windows.txt",
          "mcr: file regions.tsv",
          "mpc: file scores.tsv",
        ],
      },
    },
  };

  test.each([
    ["ClinVar", CLINVAR_HELP],
    ["Predictors", PREDICTOR_HELP],
    [
      "Constraint",
      `${CONSTRAINT_HELP}Source variants, transcripts: genomic_constraint: file windows.txt, mcr: file regions.tsv, mpc: file scores.tsv`,
    ],
    ["Regional missense constraint (o/e)", REGIONAL_MISSENSE_HELP],
    ["MPC", MPC_HELP],
    ["Genomic constraint (z)", GENOMIC_CONSTRAINT_HELP],
  ])(
    "says on the label %s of its evidence what the line holds, in the help table's words",
    async (label, help) => {
      const page = await mount(withEvidence(FILLED));
      await openVariant(page);
      expect(section(page, "variant-evidence").textContent).toContain(
        `${label}${help}`,
      );
    },
  );
});

describe("the help on a column's head of a table longer than its box", () => {
  beforeEach(() => {
    dom.document.documentElement.clientWidth = 1440;
    dom.document.documentElement.clientHeight = 900;
  });

  afterEach(() => {
    dom.document.documentElement.clientWidth = undefined;
    dom.document.documentElement.clientHeight = undefined;
  });

  /** The text with help in the head named `name` of `table`. */
  function headText(table: MiniElement, name: string): MiniElement {
    const [head] = all(
      table,
      (element) => element.tagName === "TH" && drawn(element) === name,
    );
    if (head === undefined) throw new Error(`no head ${name}`);
    const [text] = all(
      head,
      (element) => element.getAttribute("tabindex") === "0",
    );
    if (text === undefined) throw new Error(`no help on the head ${name}`);
    return text;
  }

  /** The widget and the box that `table` scrolls in. */
  function around(table: MiniElement): {
    widget: MiniElement;
    scrollBox: MiniElement;
  } {
    const widget = table.closest("[data-widget]");
    const scrollBox = table.closest("[data-scroll-box]");
    if (widget === null || scrollBox === null) {
      throw new Error("the table stands in no widget or in no scroll box");
    }
    return { widget, scrollBox };
  }

  /** Where the help on `text` opens while the pointer is on it. A panel has no size in a page
   *  without layout, so this is the point it is placed from: the middle of the text, and a gap of
   *  6 px under what the help opens under. */
  async function helpPlace(
    page: MiniElement,
    text: MiniElement,
  ): Promise<{ left: unknown; top: unknown }> {
    await React.act(async () => hover(page, text));
    const [panel] = all(
      dom.document.body,
      (element) => element.getAttribute("role") === "tooltip",
    );
    if (panel === undefined) throw new Error("no help opened");
    const place = { left: panel.style.left, top: panel.style.top };
    // Focus leaving the text shuts its help at once, where a pointer leaving lets it linger.
    await React.act(async () => {
      text.focus();
      text.blur();
    });
    return place;
  }

  test("opens the help on the Date head of a gene's curations under the rows in view, whatever rows are scrolled out of view", async () => {
    const page = await mount(
      withGene({
        geneSymbol: "TST1",
        validity: [
          {
            source: "GenCC",
            statements: Array.from({ length: 12 }, (_, index) => ({
              submitter: `Example Submitter ${index + 1}`,
              classification: "Moderate",
              date: "2021-09-14",
            })),
          },
        ],
        validitySource: { name: "GeneDisease.DescribeGene" },
      }),
    );
    await toggle(page, "Evidence for TST1");
    const [table] = all(
      section(page, "gene"),
      (element) => element.tagName === "TABLE",
    );
    const text = headText(table, "Date");
    const { widget, scrollBox } = around(table);
    // Scrolled to its middle: the table reaches 150 px above its box and 154 px below it, and its
    // head stays at the top of the box.
    widget.box = { left: 200, right: 1160, top: 0, bottom: 2000 };
    scrollBox.box = { left: 220, right: 1000, top: 400, bottom: 596 };
    table.box = { left: 220, right: 1000, top: 250, bottom: 750 };
    text.box = { left: 900, right: 930, top: 402, bottom: 420 };

    expect(await helpPlace(page, text)).toEqual({
      left: "915px",
      top: "602px",
    });
  });

  test.each(["Genotype", "Call"])(
    "opens the help on the %s head of a variant's calls under the calls in view, whatever calls are scrolled out of view",
    async (name) => {
      const page = await mount(
        withEvidence({
          calls: Array.from({ length: 20 }, (_, index) => ({
            sampleId: `s-${index + 1}`,
            genotype: "0/1",
            carries: true,
          })),
          callsSource: SOURCE,
        }),
      );
      await openVariant(page);
      const [table] = all(
        section(page, "variant-evidence"),
        (element) => element.tagName === "TABLE",
      );
      const text = headText(table, name);
      const { widget, scrollBox } = around(table);
      // Scrolled to its middle: the table reaches 100 px above its box and 84 px below it.
      widget.box = { left: 200, right: 1160, top: 0, bottom: 2000 };
      scrollBox.box = { left: 220, right: 1000, top: 300, bottom: 616 };
      table.box = { left: 220, right: 1000, top: 200, bottom: 700 };
      text.box = { left: 400, right: 460, top: 302, bottom: 320 };

      expect(await helpPlace(page, text)).toEqual({
        left: "430px",
        top: "622px",
      });
    },
  );
});

describe("a curator's verdict on an entry", () => {
  const pressed = (page: MiniElement): string[] =>
    all(page, (element) => element.getAttribute("aria-pressed") === "true").map(
      (button) => button.textContent,
    );

  function button(page: MiniElement, word: string): MiniElement {
    const [found] = all(
      page,
      (element) => element.tagName === "BUTTON" && element.textContent === word,
    );
    if (found === undefined) throw new Error(`no button ${word}`);
    return found;
  }

  /** The verdicts of the records published while `act` ran. */
  async function published(act: () => Promise<void>): Promise<Verdict[][]> {
    const records: Verdict[][] = [];
    workspaceCopy.publish = async (request) => {
      const record = anyUnpack(
        fromBinary(AnySchema, request.files[0].bytes),
        CandidateDiagnosesSchema,
      );
      records.push((record?.ranked ?? []).map((each) => each.verdict));
      return { kind: "unchanged", commit: COMMIT };
    };
    await act();
    await settle();
    return records;
  }

  test("shows the verdict the record holds as the one button pressed", async () => {
    const page = await mount(
      list({ ranked: [entry({ verdict: Verdict.FOLLOW_UP })] }),
    );
    expect(pressed(page)).toEqual(["Follow up"]);
  });

  test("is published as the record with that entry's verdict set", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({ id: "e1" }),
          entry({ id: "e2", diagnoses: [diagnosis({ disease: "Second" })] }),
        ],
      }),
    );
    const [, second] = all(page, (element) =>
      element.hasAttribute("data-entry"),
    );
    expect(
      await published(() =>
        React.act(async () => click(page, button(second, "Not viable"))),
      ),
    ).toEqual([[Verdict.UNSPECIFIED, Verdict.NOT_VIABLE]]);
  });

  test("is taken back by pressing the verdict that stands", async () => {
    const page = await mount(
      list({ ranked: [entry({ verdict: Verdict.VIABLE })] }),
    );
    expect(
      await published(() =>
        React.act(async () => click(page, button(page, "Viable"))),
      ),
    ).toEqual([[Verdict.UNSPECIFIED]]);
  });

  test("publishes nothing when pressed on an asset that is not the revision's current one", async () => {
    const page = await mount(list(), { current: false });
    expect(
      await published(() =>
        React.act(async () => click(page, button(page, "Viable"))),
      ),
    ).toEqual([]);
  });

  test.each([
    [Verdict.NOT_VIABLE, "Verdict: Not viable"],
    [Verdict.UNSPECIFIED, "No verdict"],
  ])(
    "is stated with no control in a revision that is only read (verdict %d)",
    async (verdict, words) => {
      const page = await mount(list({ ranked: [entry({ verdict })] }), {
        curatorEmail: null,
      });
      expect(
        all(page, (element) => element.hasAttribute("aria-pressed")),
      ).toEqual([]);
      expect(page.textContent).toContain(words);
    },
  );

  test("stands beside a note the record holds, in a revision that is only read too", async () => {
    const page = await mount(
      list({ ranked: [entry({ note: "Ask the clinic about the nails." })] }),
      { curatorEmail: null },
    );
    expect(drawn(page)).toContain(
      "A curator's noteAsk the clinic about the nails.",
    );
  });
});

describe("a curator's tick that the reads were checked", () => {
  const checkboxes = (page: MiniElement): MiniElement[] =>
    all(page, (element) => element.getAttribute("type") === "checkbox");

  test("names the variant it is on, and shows what the record holds", async () => {
    const page = await mount(
      list({
        ranked: [
          entry({
            diagnoses: [
              diagnosis({ variants: [variant({ readsChecked: true })] }),
            ],
          }),
        ],
      }),
    );
    await openVariant(page);
    const [tick] = checkboxes(page);
    expect(tick.getAttribute("aria-label")).toBe(
      "Reads checked: chr5:50,000,000 G>A",
    );
    expect(tick.checked).toBe(true);
  });

  test("is published as the record with that variant ticked", async () => {
    const ticked: boolean[] = [];
    workspaceCopy.publish = async (request) => {
      const record = anyUnpack(
        fromBinary(AnySchema, request.files[0].bytes),
        CandidateDiagnosesSchema,
      );
      ticked.push(
        record?.ranked[0].diagnoses[0].variants[0].readsChecked ?? false,
      );
      return { kind: "unchanged", commit: COMMIT };
    };
    const page = await mount(list());
    await openVariant(page);
    await React.act(async () => click(page, checkboxes(page)[0]));
    await settle();
    expect(ticked).toEqual([true]);
  });

  test("publishes nothing when ticked on an asset that is not the revision's current one", async () => {
    let publishes = 0;
    workspaceCopy.publish = async () => {
      publishes += 1;
      return { kind: "unchanged", commit: COMMIT };
    };
    const page = await mount(list(), { current: false });
    await openVariant(page);
    const [tick] = checkboxes(page);
    expect(tick).toBeDefined();
    await React.act(async () => click(page, tick));
    await settle();
    expect(publishes).toBe(0);
  });

  test.each([
    [true, "Reads checked"],
    [false, "Reads not checked"],
  ])(
    "is stated with no control in a revision that is only read (ticked: %p)",
    async (readsChecked, words) => {
      const page = await mount(
        list({
          ranked: [
            entry({
              diagnoses: [diagnosis({ variants: [variant({ readsChecked })] })],
            }),
          ],
        }),
        { curatorEmail: null },
      );
      await openVariant(page);
      expect(checkboxes(page)).toEqual([]);
      expect(drawn(section(page, "variant-evidence"))).toContain(words);
    },
  );
});

describe("a variant on a transcript that the run named", () => {
  const ROW = { chrom: "chr5", pos: 50_000_000, ref: "G", alt: "A" };
  const CHOICE = {
    accession: "ENST00000000002.1",
    reason: "The exon that holds the variant is in this transcript alone.",
  };
  const ON_MANE_SELECT: FactsInit = {
    annotation: {
      transcript: "NM_000000.1",
      maneSelect: true,
      hgvsC: "NM_000000.1:c.869G>A",
      consequences: ["missense_variant"],
      source: SOURCE,
    },
  };
  const ON_NAMED: FactsInit = {
    annotation: {
      transcript: "ENST00000000002.1",
      hgvsC: "ENST00000000002.1:c.401+12G>A",
      consequences: ["intron_variant"],
      source: SOURCE,
    },
  };

  /** A list whose one variant, of a diagnosis on `GENE`, states `transcript` and holds `facts`. */
  function naming(
    transcript: VariantInit["transcript"],
    facts: FactsInit | undefined,
  ): CandidateDiagnoses {
    return list({
      ranked: [
        entry({
          diagnoses: [
            diagnosis({
              hgncId: GENE,
              variants: [variant({ ...ROW, transcript, facts })],
            }),
          ],
        }),
      ],
    });
  }

  test("has the facts that it holds on that transcript, and the accession under its name", async () => {
    const page = await mount(naming(CHOICE, ON_NAMED));
    expect(variantLines(page).map((cells) => cells.slice(0, 2))).toEqual([
      ["c.401+12G>Aon ENST00000000002.1 run's choice", "intron"],
    ]);
  });

  test("is drawn as the row of a call file under its transcript where it holds no facts", async () => {
    const page = await mount(naming(CHOICE, undefined));
    expect(variantLines(page).map((cells) => cells.slice(0, 2))).toEqual([
      ["chr5:50,000,000 G > Aon ENST00000000002.1 run's choice", "—"],
    ]);
  });

  test("leaves a variant that names no transcript without a word on its transcript", async () => {
    const page = await mount(naming(undefined, ON_MANE_SELECT));
    expect(variantLines(page).map((cells) => cells.slice(0, 2))).toEqual([
      ["c.869G>A", "missense"],
    ]);
  });

  test("states the run's reason in the opened variant", async () => {
    const page = await mount(naming(CHOICE, ON_NAMED));
    await openVariant(page);
    expect(drawn(section(page, "named-transcript"))).toBe(
      "TranscriptENST00000000002.1 run's choiceRun's reason The exon that holds the variant is in this transcript alone.",
    );
  });

  test("says in the variant's full evidence that the run named the transcript, and nothing of MANE Select where the flag is unset", async () => {
    const page = await mount(naming(CHOICE, ON_NAMED));
    await openVariant(page);
    await toggle(page, "All evidence for c.401+12G>A");
    expect(drawn(section(page, "all-evidence"))).toContain(
      "TranscriptENST00000000002.1 run's choiceHGVS c.",
    );
  });

  test("names the transcript in the variant's full evidence where no source describes the variant on it", async () => {
    const page = await mount(
      naming(CHOICE, {
        annotation: { hgvsG: "NC_000005.10:g.50000000G>A", source: SOURCE },
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for chr5:50,000,000 G>A");
    expect(drawn(section(page, "all-evidence"))).toContain(
      "TranscriptENST00000000002.1 run's choiceHGVS c.not stated",
    );
  });

  test("lists an isoform prediction on the transcript as a score that is not selected, under its source", async () => {
    const page = await mount(
      naming(CHOICE, {
        ...ON_NAMED,
        scores: [
          {
            predictor: Predictor.ALPHAMISSENSE_ISOFORM,
            score: 0.33,
            source: {
              name: "transcripts",
              versions: ["alphaMissense SmallVariant: 20230919"],
            },
          },
        ],
      }),
    );
    await openVariant(page);
    await toggle(page, "All evidence for c.401+12G>A");
    expect(drawn(section(page, "all-evidence"))).toContain(
      "AlphaMissense (isoform prediction)transcripts, alphaMissense SmallVariant: 202309190.33not selected",
    );
    expect(variantLines(page).map((cells) => cells.at(-1))).toEqual([
      "AlphaMissense (isoform prediction) 0.33",
    ]);
  });
});

describe("a list in which two elements share an id", () => {
  // The embed's boundary draws the placeholder with what the component raised.
  test.each([
    [
      "entries",
      list({ ranked: [entry(), entry()] }),
      "2 elements of ranked share the key e1",
    ],
    [
      "diagnoses of an entry",
      list({
        ranked: [
          entry({
            diagnoses: [
              diagnosis(),
              diagnosis({ variants: [variant({ pos: 50_000_001 })] }),
            ],
          }),
        ],
      }),
      "2 elements of diagnoses share the key d1",
    ],
    [
      "variants of a diagnosis",
      list({
        ranked: [
          entry({
            diagnoses: [
              diagnosis({
                variants: [variant(), variant({ pos: 50_000_001 })],
              }),
            ],
          }),
        ],
      }),
      "2 elements of variants share the key v1",
    ],
  ])(
    "fails to draw for two %s, with the reason",
    async (_which, payload, reason) => {
      await expect(mount(payload)).rejects.toThrow(reason);
    },
  );
});
