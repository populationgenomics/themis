import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  test,
} from "bun:test";
import { create, fromBinary, toBinary } from "@bufbuild/protobuf";
import { AnySchema, anyPack, anyUnpack } from "@bufbuild/protobuf/wkt";
import { Code, ConnectError } from "@connectrpc/connect";
import {
  click,
  findAll,
  input,
  install,
  MiniElement,
} from "@/components/minidom.test-support";
import {
  AffectedStatus,
  type DescribeProjectFamilyResponse,
  DescribeProjectFamilyResponseSchema,
  FileSetKind,
  Sex,
} from "@/models/sample-metadata";
import { type CaseOverview, CaseOverviewSchema } from "@/models/widgets";
import { workspaceCopy } from "@/workspace-copy/client";
import {
  type FamilyAnswer,
  FamilySurface,
  familyReads,
} from "../family/family.test-support";
import type { WidgetRevision } from "../revision";
import { WidgetStatesProvider } from "../widget-state";
import { CaseOverviewWidget } from "./case-overview";

// The Case widget as a person meets it: the agent's summary beside the family the registry
// describes, while that family is being read, when it cannot be read, and when the Analysis is
// about none.

const COMMIT = "c41e".padEnd(40, "0");
const PATH = "assets/case.binpb";

/** A trio: an affected daughter with one obsolete term, and her parents, of whom the father was
 *  never sequenced. */
const TRIO = create(DescribeProjectFamilyResponseSchema, {
  familyId: "f-1",
  externalId: "FAM-1",
  description: "Seizures in the <i>child</i>.",
  phenotypeOntologyRelease: "2026-09-01",
  members: [
    {
      participantId: "p-1",
      externalId: "FAM-1-01",
      sex: Sex.FEMALE,
      affected: AffectedStatus.AFFECTED,
      motherParticipantId: "p-2",
      fatherParticipantId: "p-3",
      ageOfOnset: "Infantile onset",
      notes: "Hypotonia from birth.",
      phenotypeTermsPresent: ["HP:0001250", "HP:0001263", "HP:9000001"],
      phenotypeTermsAbsent: ["HP:0000407"],
      phenotypeTermLabels: [
        { termId: "HP:0001250", label: "Seizure" },
        { termId: "HP:0001263", label: "Global developmental delay" },
        {
          termId: "HP:9000001",
          label: "A retired term",
          obsolete: true,
          replacedByTermId: "HP:0001252",
          replacedByLabel: "Hypotonia",
        },
        { termId: "HP:0000407", label: "Sensorineural hearing impairment" },
      ],
      samples: [{ sampleId: "s-11", sequencingType: "genome" }],
    },
    {
      participantId: "p-2",
      externalId: "FAM-1-02",
      sex: Sex.FEMALE,
      affected: AffectedStatus.UNAFFECTED,
      samples: [{ sampleId: "s-21", sequencingType: "genome" }],
    },
    {
      participantId: "p-3",
      externalId: "FAM-1-03",
      sex: Sex.MALE,
      affected: AffectedStatus.UNKNOWN,
    },
  ],
  fileSets: [
    { kind: FileSetKind.ALIGNED_READS, sampleIds: ["s-11"] },
    { kind: FileSetKind.ALIGNED_READS, sampleIds: ["s-21"] },
    { kind: FileSetKind.SHORT_TANDEM_REPEAT_CALLS, sampleIds: ["s-11"] },
  ],
});

const FAMILY = { projectId: "ds-a", familyId: "f-1" };

function overview(
  init: Partial<
    Pick<
      CaseOverview,
      | "phenotypeSummary"
      | "highlightedTermIds"
      | "highlightedFeatures"
      | "summaryAccurate"
      | "note"
    >
  > = {},
): CaseOverview {
  return create(CaseOverviewSchema, {
    phenotypeSummary: "Seizures and delay from infancy.",
    ...init,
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

/** The widget drawn from `payload`, in an Analysis of `family`, over a registry that answers each
 *  read of the family with the next of `answers`. `curatorEmail` is null for a revision that is
 *  only read. */
async function mount(
  payload: CaseOverview,
  {
    family = FAMILY,
    answers = [TRIO],
    curatorEmail = "curator@example.org",
  }: {
    family?: { projectId: string; familyId: string } | null;
    answers?: FamilyAnswer[];
    curatorEmail?: string | null;
  } = {},
): Promise<{ page: MiniElement; reads: ReturnType<typeof familyReads> }> {
  const reads = familyReads(...answers);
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
      <FamilySurface family={family} reads={reads}>
        <WidgetStatesProvider>
          <CaseOverviewWidget
            payload={payload}
            asset={{
              bytes: toBinary(AnySchema, anyPack(CaseOverviewSchema, payload)),
              mode: "100644",
            }}
            path={PATH}
            drawnAt={COMMIT}
            revision={revision}
            current
            onCitation={() => {}}
          />
        </WidgetStatesProvider>
      </FamilySurface>,
    ),
  );
  await settle();
  return { page: container, reads };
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

const sections = (page: MiniElement): string[] =>
  all(page, (element) => element.hasAttribute("data-section")).map(
    (element) => element.getAttribute("data-section") ?? "",
  );

/** The lines of the hover text of what `holder` holds, as a screen reader is given them. */
function hoverLines(holder: MiniElement): string[] {
  const [text] = all(holder, (element) =>
    element.hasAttribute("data-tooltip-text"),
  );
  if (text === undefined) throw new Error("no hover text");
  const [lines] = all(text, (element) => element.parentNode === text);
  return all(lines, (element) => element.parentNode === lines).map(
    (line) => line.textContent,
  );
}

async function openRecord(page: MiniElement): Promise<void> {
  const [chevron] = all(page, (element) =>
    element.hasAttribute("data-disclosure"),
  );
  await React.act(async () => click(page, chevron));
}

describe("the Case widget with its family", () => {
  test("heads the case with the family's own name and how many members were sequenced and are affected", async () => {
    const { page } = await mount(overview());
    const [heading] = all(page, (element) => element.tagName === "H3");
    expect(heading.textContent).toBe("Case FAM-1");
    expect(
      all(section(page, "facts"), (element) => element.tagName === "DIV").map(
        (fact) => fact.textContent,
      ),
    ).toEqual([
      "Sequenced2 of 3 members",
      "Affected1 member",
      "OnsetInfantile onset in FAM-1-01",
    ]);
  });

  /** A family of sisters, one for each of `onsets`: the age of onset and the status that the
   *  registry records for her. */
  const sisters = (onsets: [string, AffectedStatus][]) =>
    create(DescribeProjectFamilyResponseSchema, {
      familyId: "f-1",
      externalId: "FAM-1",
      members: onsets.map(([ageOfOnset, affected], index) => ({
        participantId: `p-${index + 1}`,
        externalId: `FAM-1-0${index + 1}`,
        sex: Sex.FEMALE,
        affected,
        ageOfOnset,
      })),
    });

  test("lists every recorded age of onset with its member, whatever status the registry records for the member", async () => {
    const { page } = await mount(overview(), {
      answers: [
        sisters([
          ["Infantile onset", AffectedStatus.AFFECTED],
          ["", AffectedStatus.AFFECTED],
          ["Adult onset", AffectedStatus.UNKNOWN],
          ["Infantile onset", AffectedStatus.UNAFFECTED],
        ]),
      ],
    });
    expect(section(page, "facts").textContent).toEndWith(
      "OnsetInfantile onset in FAM-1-01; Adult onset in FAM-1-03; Infantile onset in FAM-1-04",
    );
  });

  test("says for how many members an age of onset is recorded where they are more than three", async () => {
    const { page } = await mount(overview(), {
      answers: [
        sisters([
          ["Infantile onset", AffectedStatus.AFFECTED],
          ["Childhood onset", AffectedStatus.AFFECTED],
          ["Adult onset", AffectedStatus.UNKNOWN],
          ["Infantile onset", AffectedStatus.AFFECTED],
        ]),
      ],
    });
    expect(section(page, "facts").textContent).toEndWith(
      "Onsetrecorded for 4 members",
    );
  });

  test("says nothing of an onset where the registry records none", async () => {
    const { page } = await mount(overview(), {
      answers: [sisters([["", AffectedStatus.AFFECTED]])],
    });
    expect(section(page, "facts").textContent).toEndWith("Affected1 member");
  });

  test("draws the agent's summary as text", async () => {
    const { page } = await mount(
      overview({ phenotypeSummary: "Seizures <b>from</b> infancy." }),
    );
    expect(section(page, "summary").textContent).toContain(
      "Seizures <b>from</b> infancy.",
    );
    expect(all(page, (element) => element.tagName === "B")).toEqual([]);
  });

  /** The words of each highlighted term's chip, without its hover text. */
  const chips = (page: MiniElement): string[][] =>
    all(section(page, "terms"), (element) =>
      element.hasAttribute("data-term"),
    ).map((chip) =>
      all(chip, (element) => element.tagName === "SPAN")
        .filter((span) => span.parentNode === chip)
        .map((span) => span.textContent),
    );

  test("says on each highlighted term's chip in how many members the registry records it as present or absent, and drops none", async () => {
    const { page } = await mount(
      overview({
        highlightedTermIds: [
          "HP:0001250",
          "HP:0000407",
          "HP:9000001",
          "HP:0000252",
        ],
      }),
    );
    expect(chips(page)).toEqual([
      ["Seizure", "present in 1"],
      ["Sensorineural hearing impairment", "absent in 1"],
      ["A retired term", "obsolete", "present in 1"],
      ["HP:0000252", "not in the record"],
    ]);
  });

  /** The words of each highlighted feature's chip, without its hover text. */
  const featureChips = (page: MiniElement): string[] =>
    all(section(page, "terms"), (element) =>
      element.hasAttribute("data-feature"),
    ).map((chip) => chip.textContent);

  test("draws each highlighted feature as a chip of the record's words", async () => {
    const { page } = await mount(
      overview({
        highlightedFeatures: ["Optic atrophy", "Absent deep tendon reflexes"],
      }),
    );
    expect(featureChips(page)).toEqual([
      "Optic atrophy",
      "Absent deep tendon reflexes",
    ]);
  });

  test("draws the highlighted features after the highlighted terms", async () => {
    const { page } = await mount(
      overview({
        highlightedTermIds: ["HP:0001250"],
        highlightedFeatures: ["Optic atrophy"],
      }),
    );
    expect(
      all(
        section(page, "terms"),
        (element) =>
          element.hasAttribute("data-term") ||
          element.hasAttribute("data-feature"),
      ).map(
        (chip) =>
          chip.getAttribute("data-term") ?? chip.getAttribute("data-feature"),
      ),
    ).toEqual(["HP:0001250", "Optic atrophy"]);
  });

  test("says on a highlighted feature's hover that the analysis states it from the record's free text", async () => {
    const { page } = await mount(
      overview({ highlightedFeatures: ["Optic atrophy"] }),
    );
    const [hover] = all(section(page, "terms"), (element) =>
      element.hasAttribute("data-tooltip-text"),
    );
    expect(hover.textContent).toContain(
      "Stated by the analysis from the free text of the family's record.",
    );
  });

  test("says of a term that an unaffected member has and two affected members were found not to have that it is present in 1 and absent in 2", async () => {
    const family = create(DescribeProjectFamilyResponseSchema, {
      familyId: "f-1",
      externalId: "FAM-1",
      members: [
        {
          participantId: "p-1",
          externalId: "FAM-1-01",
          sex: Sex.FEMALE,
          affected: AffectedStatus.UNAFFECTED,
          phenotypeTermsPresent: ["HP:0000407"],
          phenotypeTermLabels: [
            { termId: "HP:0000407", label: "Sensorineural hearing impairment" },
          ],
        },
        ...["p-2", "p-3"].map((participantId, index) => ({
          participantId,
          externalId: `FAM-1-0${index + 2}`,
          sex: Sex.MALE,
          affected: AffectedStatus.AFFECTED,
          motherParticipantId: "p-1",
          phenotypeTermsAbsent: ["HP:0000407"],
          phenotypeTermLabels: [
            { termId: "HP:0000407", label: "Sensorineural hearing impairment" },
          ],
        })),
      ],
    });
    const { page } = await mount(
      overview({ highlightedTermIds: ["HP:0000407"] }),
      { answers: [family] },
    );
    expect(chips(page)).toEqual([
      ["Sensorineural hearing impairment", "present in 1, absent in 2"],
    ]);
    expect(hoverLines(section(page, "terms"))).toEqual([
      "HP:0000407",
      "Present in FAM-1-01 (unaffected female)",
      "Absent in FAM-1-02 (affected male), FAM-1-03 (affected male)",
    ]);
  });

  test("says of a highlighted term which members the record holds it for, each by external id, status and sex", async () => {
    const family = create(DescribeProjectFamilyResponseSchema, {
      familyId: "f-1",
      externalId: "FAM-1",
      members: [
        {
          participantId: "p-1",
          externalId: "FAM-1-01",
          sex: Sex.MALE,
          affected: AffectedStatus.AFFECTED,
          motherParticipantId: "p-2",
          phenotypeTermsPresent: ["HP:0001250"],
          phenotypeTermLabels: [{ termId: "HP:0001250", label: "Seizure" }],
        },
        {
          participantId: "p-2",
          externalId: "FAM-1-02",
          sex: Sex.FEMALE,
          affected: AffectedStatus.UNAFFECTED,
          phenotypeTermsAbsent: ["HP:0001250"],
          phenotypeTermLabels: [{ termId: "HP:0001250", label: "Seizure" }],
        },
      ],
    });
    const { page } = await mount(
      overview({ highlightedTermIds: ["HP:0001250"] }),
      { answers: [family] },
    );
    expect(hoverLines(section(page, "terms"))).toEqual([
      "HP:0001250",
      "Present in FAM-1-01 (affected male)",
      "Absent in FAM-1-02 (unaffected female)",
    ]);
  });

  /** What stands after the chips: the count of the terms that no chip states. */
  const afterChips = (page: MiniElement): string | undefined => {
    const terms = section(page, "terms");
    return all(
      terms,
      (element) => element.tagName === "SPAN" && element.parentNode === terms,
    ).at(-1)?.textContent;
  };

  test("counts the terms it does not highlight", async () => {
    const { page } = await mount(
      overview({ highlightedTermIds: ["HP:0001250"] }),
    );
    expect(afterChips(page)).toBe("2 more present, 1 more absent");
  });

  test("counts no term again that a chip already states", async () => {
    const { page } = await mount(
      overview({ highlightedTermIds: ["HP:0001250", "HP:0000407"] }),
    );
    expect(afterChips(page)).toBe("2 more present");
  });

  test("says how many terms are present where it highlights none", async () => {
    const { page } = await mount(overview());
    expect(section(page, "terms").textContent).toBe(
      "3 terms present, 1 absent",
    );
  });

  test("states the data of each sequencing type, and how many members a kind covers where not all", async () => {
    const { page } = await mount(overview());
    const data = section(page, "data");
    expect(
      all(data, (element) => element.tagName === "DT").map(
        (name) => name.textContent,
      ),
    ).toEqual(["Genome2 members"]);
    expect(
      all(data, (element) => element.hasAttribute("data-kind")).map(
        (chip) => chip.textContent,
      ),
    ).toEqual(["Reads", "STR 1 of 2"]);
  });

  test("draws a symbol for every member in the pedigree", async () => {
    const { page } = await mount(overview());
    const pedigree = section(page, "pedigree");
    expect(pedigree.getAttribute("aria-label")).toBe("Pedigree of FAM-1");
    expect(
      all(pedigree, (element) => element.hasAttribute("data-member")).map(
        (symbol) => symbol.getAttribute("data-member"),
      ),
    ).toEqual(["p-1", "p-2", "p-3"]);
  });

  /** A mother and `children` children for whom the registry records her and no father. */
  const motherAlone = (children: number) =>
    create(DescribeProjectFamilyResponseSchema, {
      familyId: "f-1",
      externalId: "FAM-1",
      members: [
        {
          participantId: "p-1",
          externalId: "FAM-1-01",
          sex: Sex.FEMALE,
          affected: AffectedStatus.UNAFFECTED,
        },
        ...Array.from({ length: children }, (_, index) => ({
          participantId: `p-${index + 2}`,
          externalId: `FAM-1-0${index + 2}`,
          sex: Sex.MALE,
          affected: AffectedStatus.AFFECTED,
          motherParticipantId: "p-1",
        })),
      ],
    });

  /** The bars of the pedigree that hang from one stated parent. */
  const oneParentBars = (page: MiniElement): MiniElement[] =>
    all(section(page, "pedigree"), (element) =>
      element.hasAttribute("data-one-parent"),
    );

  test("says of two children with one stated parent that the family's record states no other, and does not show whether they share one", async () => {
    const { page } = await mount(overview(), { answers: [motherAlone(2)] });
    expect(oneParentBars(page)).toHaveLength(1);
    expect(section(page, "pedigree").textContent).toContain(
      "The family's record states FAM-1-01 alone as a parent of FAM-1-02 and FAM-1-03: the registry records no other parent, or one who is no member of this family. It does not show whether they have the same other parent.",
    );
  });

  test("says of an only child with one stated parent that the family's record states no other", async () => {
    const { page } = await mount(overview(), { answers: [motherAlone(1)] });
    expect(oneParentBars(page)).toHaveLength(1);
    const pedigree = section(page, "pedigree").textContent;
    expect(pedigree).toContain(
      "The family's record states FAM-1-01 alone as a parent of FAM-1-02: the registry records no other parent, or one who is no member of this family.",
    );
    expect(pedigree).not.toContain("the same other parent");
  });

  test("says nothing of another parent on the bar of a child with both parents stated", async () => {
    const { page } = await mount(overview());
    expect(oneParentBars(page)).toEqual([]);
    expect(section(page, "pedigree").textContent).not.toContain(
      "alone as a parent",
    );
  });

  test.each([
    ["p-1", ["FAM-1-01", "affected female", "sequenced: genome"]],
    ["p-2", ["FAM-1-02", "unaffected female", "sequenced: genome"]],
    ["p-3", ["FAM-1-03", "status unknown, male", "not sequenced"]],
  ])(
    "says of the pedigree's symbol of %s the member's external id, status and sex, and what was sequenced",
    async (participantId, lines) => {
      const { page } = await mount(overview());
      const [symbol] = all(
        section(page, "pedigree"),
        (element) => element.getAttribute("data-member") === participantId,
      );
      expect(hoverLines(symbol)).toEqual(lines);
    },
  );

  test("keeps the family's record behind one disclosure", async () => {
    const { page } = await mount(overview());
    expect(sections(page)).not.toContain("family-record");
    await openRecord(page);
    expect(sections(page)).toContain("family-record");
  });

  test("lists every member with their sex, status and data in the record", async () => {
    const { page } = await mount(overview());
    await openRecord(page);
    const rows = all(
      section(page, "members"),
      (element) => element.tagName === "TR" && element.parentNode !== null,
    ).slice(1);
    expect(
      rows.map((row) =>
        all(
          row,
          (element) => element.tagName === "TH" || element.tagName === "TD",
        ).map((cell) => cell.textContent),
      ),
    ).toEqual([
      ["FAM-1-01", "female", "affected", "ReadsSTR"],
      ["FAM-1-02", "female", "unaffected", "Reads"],
      ["FAM-1-03", "male", "status unknown", "not sequenced"],
    ]);
  });

  test("spells out an affected member's terms, onset and notes, an obsolete term with its replacement", async () => {
    const { page } = await mount(overview());
    await openRecord(page);
    const record = section(page, "clinical-record");
    expect(record.getAttribute("aria-label")).toBe(
      "Clinical record of FAM-1-01",
    );
    const terms = (found: string): string[] =>
      all(
        record,
        (element) =>
          element.tagName === "LI" &&
          (element.parentNode as MiniElement).getAttribute("aria-label") ===
            `Terms ${found}`,
      ).map((term) => term.textContent);
    expect(terms("present")).toEqual([
      "SeizureHP:0001250",
      "Global developmental delayHP:0001263",
      "A retired termHP:9000001obsolete, now Hypotonia HP:0001252",
    ]);
    expect(terms("absent")).toEqual([
      "Sensorineural hearing impairmentHP:0000407",
    ]);
    expect(record.textContent).toContain("Infantile onset");
    expect(record.textContent).toContain("Hypotonia from birth.");
  });

  test("heads a member's clinical record with their external id, status and sex", async () => {
    const family = create(DescribeProjectFamilyResponseSchema, {
      familyId: "f-1",
      externalId: "FAM-1",
      members: [
        {
          participantId: "p-1",
          externalId: "FAM-1-01",
          sex: Sex.MALE,
          affected: AffectedStatus.AFFECTED,
          motherParticipantId: "p-2",
        },
        {
          participantId: "p-2",
          externalId: "FAM-1-02",
          sex: Sex.FEMALE,
          affected: AffectedStatus.UNAFFECTED,
          notes: "Migraine since adolescence.",
        },
      ],
    });
    const { page } = await mount(overview(), { answers: [family] });
    await openRecord(page);
    expect(
      all(
        section(page, "clinical-record"),
        (element) => element.tagName === "H4",
      ).map((heading) => heading.textContent),
    ).toEqual(["FAM-1-02unaffected female"]);
  });

  test("draws the registry's description as text, and names the release and the registry's id", async () => {
    const { page } = await mount(overview());
    await openRecord(page);
    expect(section(page, "description").textContent).toContain(
      "Seizures in the <i>child</i>.",
    );
    expect(all(page, (element) => element.tagName === "I")).toEqual([]);
    expect(section(page, "family-record").textContent).toContain(
      "release 2026-09-01. The registry's id of the family is f-1.",
    );
  });

  test("holds the date of the ontology's release on one line", async () => {
    const { page } = await mount(overview());
    await openRecord(page);
    // A page without layout shows the hold by the class of the span that only holds its text.
    expect(
      all(
        section(page, "family-record"),
        (element) => element.getAttribute("class") === "whitespace-nowrap",
      ).map((element) => element.textContent),
    ).toContain("2026-09-01");
  });
});

describe("the Case widget without a pedigree to draw", () => {
  const TANGLED = create(DescribeProjectFamilyResponseSchema, {
    familyId: "f-1",
    externalId: "FAM-1",
    members: [
      {
        participantId: "p-1",
        externalId: "FAM-1-01",
        sex: Sex.MALE,
        affected: AffectedStatus.AFFECTED,
        fatherParticipantId: "p-2",
      },
      {
        participantId: "p-2",
        externalId: "FAM-1-02",
        sex: Sex.MALE,
        affected: AffectedStatus.UNAFFECTED,
        fatherParticipantId: "p-1",
      },
    ],
  });

  test("says that none is drawn", async () => {
    const { page } = await mount(overview(), { answers: [TANGLED] });
    expect(section(page, "pedigree").textContent).toContain(
      "No pedigree is drawn",
    );
  });

  test("gives each member's recorded father and mother in the table, under the registry's two field names", async () => {
    // Each of the two men is recorded as the other's father, which no pedigree draws.
    const family = create(DescribeProjectFamilyResponseSchema, {
      familyId: "f-1",
      externalId: "FAM-1",
      members: [
        {
          participantId: "p-1",
          externalId: "FAM-1-01",
          sex: Sex.MALE,
          affected: AffectedStatus.AFFECTED,
          fatherParticipantId: "p-2",
          motherParticipantId: "p-3",
        },
        {
          participantId: "p-2",
          externalId: "FAM-1-02",
          sex: Sex.MALE,
          affected: AffectedStatus.UNAFFECTED,
          fatherParticipantId: "p-1",
        },
        {
          participantId: "p-3",
          externalId: "FAM-1-03",
          sex: Sex.FEMALE,
          affected: AffectedStatus.UNAFFECTED,
        },
      ],
    });
    const { page } = await mount(overview(), { answers: [family] });
    await openRecord(page);
    const [head, ...rows] = all(
      section(page, "members"),
      (element) => element.tagName === "TR",
    ).map((row) =>
      all(
        row,
        (element) => element.tagName === "TH" || element.tagName === "TD",
      ).map((cell) => cell.textContent),
    );
    expect(head).toEqual(["Member", "Sex", "Status", "Father", "Mother"]);
    expect(rows).toEqual([
      ["FAM-1-01", "male", "affected", "FAM-1-02", "FAM-1-03"],
      ["FAM-1-02", "male", "unaffected", "FAM-1-01", "–none recorded"],
      ["FAM-1-03", "female", "unaffected", "–none recorded", "–none recorded"],
    ]);
  });
});

describe("the Case widget while its family is not there", () => {
  test("shows the summary and says that the family is being read, then draws the family", async () => {
    const answer = Promise.withResolvers<DescribeProjectFamilyResponse>();
    const { page } = await mount(overview(), { answers: [answer.promise] });
    expect(section(page, "summary").textContent).toContain(
      "Seizures and delay from infancy.",
    );
    expect(section(page, "family-loading").textContent).toBe(
      "Reading the family from the sample registry…",
    );

    answer.resolve(TRIO);
    await settle();
    expect(sections(page)).not.toContain("family-loading");
    expect(sections(page)).toContain("pedigree");
  });

  test("draws a highlighted feature while the family is being read", async () => {
    const answer = Promise.withResolvers<DescribeProjectFamilyResponse>();
    const { page } = await mount(
      overview({ highlightedFeatures: ["Optic atrophy"] }),
      { answers: [answer.promise] },
    );
    expect(
      all(section(page, "family-loading"), (element) =>
        element.hasAttribute("data-feature"),
      ).map((chip) => chip.textContent),
    ).toEqual(["Optic atrophy"]);
    answer.resolve(TRIO);
    await settle();
  });

  test("shows the summary and why the family is not shown when the registry gives no answer", async () => {
    const { page } = await mount(
      overview({ highlightedTermIds: ["HP:0001250"] }),
      { answers: [new ConnectError("down", Code.Unavailable)] },
    );
    expect(section(page, "summary").textContent).toContain(
      "Seizures and delay from infancy.",
    );
    expect(section(page, "family-error").textContent).toContain(
      "The family's members, terms and data are not shown. The sample registry gave no answer. Try again in a moment.",
    );
    // A highlighted term is still named, by the id that is all the widget has of it.
    expect(section(page, "terms").textContent).toBe("HP:0001250");
  });

  test("shows a highlighted feature when the registry gives no answer", async () => {
    const { page } = await mount(
      overview({ highlightedFeatures: ["Optic atrophy"] }),
      { answers: [new ConnectError("down", Code.Unavailable)] },
    );
    expect(
      all(section(page, "terms"), (element) =>
        element.hasAttribute("data-feature"),
      ).map((chip) => chip.textContent),
    ).toEqual(["Optic atrophy"]);
  });

  test("asks the registry again from its retry button", async () => {
    const { page, reads } = await mount(overview(), {
      answers: [new ConnectError("down", Code.Unavailable), TRIO],
    });
    const [retry] = all(
      section(page, "family-error"),
      (element) => element.tagName === "BUTTON",
    );
    await React.act(async () => click(page, retry));
    await settle();
    expect(reads.described).toEqual(["f-1", "f-1"]);
    expect(sections(page)).toContain("pedigree");
  });

  test("shows the summary and says so in an Analysis that is about no family", async () => {
    const { page, reads } = await mount(overview(), {
      family: null,
      answers: [],
    });
    expect(section(page, "summary").textContent).toContain(
      "Seizures and delay from infancy.",
    );
    expect(section(page, "family-none").textContent).toContain(
      "not a case analysis of a family",
    );
    expect(reads.described).toEqual([]);
  });
});

describe("a user's judgement of the summary", () => {
  const checkboxes = (page: MiniElement): MiniElement[] =>
    all(page, (element) => element.getAttribute("type") === "checkbox");

  test("is a tick that shows what the record holds", async () => {
    const { page } = await mount(overview({ summaryAccurate: true }));
    const [tick] = checkboxes(page);
    expect(tick.getAttribute("aria-label")).toBe(
      "The summary and the highlighted terms and features are accurate",
    );
    expect(tick.checked).toBe(true);
  });

  test("is published as the record with the tick set", async () => {
    const published: Uint8Array[] = [];
    workspaceCopy.publish = async (request) => {
      published.push(request.files[0].bytes);
      return { kind: "unchanged", commit: COMMIT };
    };
    const { page } = await mount(overview());
    await React.act(async () => click(page, checkboxes(page)[0]));
    await settle();
    expect(published).toHaveLength(1);
    const record = anyUnpack(
      fromBinary(AnySchema, published[0]),
      CaseOverviewSchema,
    );
    expect(record?.summaryAccurate).toBe(true);
    expect(record?.phenotypeSummary).toBe("Seizures and delay from infancy.");
  });

  test("shows a note the record holds, in the user's own colours", async () => {
    const { page } = await mount(
      overview({ note: "The summary leaves out the hearing impairment." }),
    );
    expect(section(page, "summary").textContent).toContain(
      "Your noteEditRemoveThe summary leaves out the hearing impairment.",
    );
  });

  const button = (page: MiniElement, named: string): MiniElement => {
    const [found] = all(
      section(page, "summary"),
      (element) =>
        element.tagName === "BUTTON" &&
        (element.getAttribute("aria-label") ?? element.textContent) === named,
    );
    if (found === undefined) throw new Error(`no button ${named}`);
    return found;
  };

  test("opens the note's editor with the keyboard's focus in it", async () => {
    const { page } = await mount(overview());
    await React.act(async () =>
      click(page, button(page, "Add a note on the case summary")),
    );
    const [editor] = all(page, (element) => element.tagName === "TEXTAREA");
    expect(editor).toBeDefined();
    expect(dom.document.activeElement).toBe(editor);
  });

  test.each([
    [3990, "10 characters left"],
    [3999, "1 character left"],
    [4000, "A note holds at most 4,000 characters"],
  ])(
    "says how much room a note of %i characters has left of the 4,000 its rule admits",
    async (length, words) => {
      const { page } = await mount(overview());
      await React.act(async () =>
        click(page, button(page, "Add a note on the case summary")),
      );
      const [editor] = all(page, (element) => element.tagName === "TEXTAREA");
      await React.act(async () => input(page, editor, "n".repeat(length)));
      expect(section(page, "summary").textContent).toContain(words);
    },
  );

  test("counts no room for a note far from its greatest length", async () => {
    const { page } = await mount(overview());
    await React.act(async () =>
      click(page, button(page, "Add a note on the case summary")),
    );
    const [editor] = all(page, (element) => element.tagName === "TEXTAREA");
    await React.act(async () => input(page, editor, "n".repeat(3000)));
    expect(section(page, "summary").textContent).not.toContain("left");
  });

  test("returns the focus to the note's button when the editor is cancelled", async () => {
    const { page } = await mount(overview());
    await React.act(async () =>
      click(page, button(page, "Add a note on the case summary")),
    );
    await React.act(async () => click(page, button(page, "Cancel")));
    expect(all(page, (element) => element.tagName === "TEXTAREA")).toEqual([]);
    expect(dom.document.activeElement).toBe(
      button(page, "Add a note on the case summary"),
    );
  });

  test.each([
    [true, "Marked accurate"],
    [false, "Not marked accurate"],
  ])(
    "in a revision that is only read is stated, with no control (ticked: %p)",
    async (summaryAccurate, words) => {
      const { page } = await mount(overview({ summaryAccurate }), {
        curatorEmail: null,
      });
      expect(checkboxes(page)).toEqual([]);
      expect(section(page, "summary").textContent).toContain(words);
    },
  );

  test("in a revision that is only read shows a stored note as a curator's, with nothing to press", async () => {
    const { page } = await mount(
      overview({ note: "The summary leaves out the hearing impairment." }),
      { curatorEmail: null },
    );
    expect(section(page, "note").textContent).toBe(
      "A curator's noteThe summary leaves out the hearing impairment.",
    );
    expect(
      all(section(page, "summary"), (element) => element.tagName === "BUTTON"),
    ).toEqual([]);
  });

  test("in a revision that is only read draws no note where the record holds none", async () => {
    const { page } = await mount(overview(), { curatorEmail: null });
    expect(sections(page)).not.toContain("note");
  });
});
