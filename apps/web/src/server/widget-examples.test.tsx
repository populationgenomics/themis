import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  spyOn,
  test,
} from "bun:test";
import {
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { equals, isMessage } from "@bufbuild/protobuf";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";
import {
  click,
  findAll,
  install,
  MiniElement,
} from "@/components/minidom.test-support";
import { drawAsset } from "@/components/widgets/draw";
import { WidgetSurface } from "@/components/widgets/embed";
import {
  type AnalysisFamily,
  AnalysisFamilyContext,
} from "@/components/widgets/family/family";
import { FamilySurface } from "@/components/widgets/family/family.test-support";
import { WIDGETS } from "@/components/widgets/registry";
import type { WidgetRevision } from "@/components/widgets/revision";
import { WidgetStatesProvider } from "@/components/widgets/widget-state";
import type { FamilyReads } from "@/lib/queries";
import {
  CandidateDiagnoses_CandidateDiagnosisSchema,
  Svcv4ClassificationSchema,
} from "@/models/widgets";
import { readAny, readPayload, writePayload } from "@/widgets/asset";
import {
  atListLimits,
  type SetApart,
} from "@/widgets/list-limits.test-support";
import { payloadSchema } from "@/widgets/payloads";
import { fbn1Classification } from "@/widgets/svcv4-classification-fixture";
import { parseTextproto } from "@/widgets/textproto";
import { WORKING_DOCUMENT_PATH } from "@/workspace-copy/service";
import { FIXTURE_PROJECT } from "./adapters/fixture/access";
import { FixtureProjectFamilies } from "./adapters/fixture/sample-metadata";
import {
  exampleDocument,
  examplePath,
  familyOfExamples,
  familySets,
  listExamples,
  readExample,
  type WidgetExample,
} from "./widget-examples";

// The widget browser's examples: every committed one reads as a payload that passes its rules and
// draws with its widget, and one that does not is reported rather than dropped.

const ROOT = path.join(import.meta.dir, "..", "widgets", "examples");
const COMMIT = "c41e".padEnd(40, "0");
const REVISION: WidgetRevision = {
  analysisId: "an_1",
  tip: COMMIT,
  commit: COMMIT,
  curatorEmail: null,
  pinned: false,
};
const CHECKLIST_HEADER = "# proto-message: themis.widgets.models.Checklist\n";
const CASE_OVERVIEW = "themis.widgets.models.CaseOverview";
const CANDIDATE_DIAGNOSES = "themis.widgets.models.CandidateDiagnoses";

/** The widget that draws each payload type, by the name its outermost element carries. */
const DRAWN_BY: Partial<Record<string, string>> = {
  [CANDIDATE_DIAGNOSES]: "candidate-diagnoses",
  [CASE_OVERVIEW]: "case-overview",
  "themis.widgets.models.Checklist": "checklist",
  "themis.widgets.models.Svcv4Classification": "svcv4-classification",
  "themis.widgets.models.TranscriptMap": "transcript-map",
};

/** What each Candidates example of a family draws, with its first diagnosis open, that only the
 *  family's record holds: the external id of a member one of whose samples has a call, or the
 *  label of a phenotype term. The payload states sample ids and term ids alone. */
const CANDIDATES_FROM_THE_FAMILY: Partial<Record<string, string>> = {
  "candidate-diagnoses/four-generation-dominant": "FAM-0788-14",
  "candidate-diagnoses/free-text-only": "FAM-0932-01",
  "candidate-diagnoses/gaps": "FAM-0417-01",
  "candidate-diagnoses/no-evidence": "Global developmental delay",
  "candidate-diagnoses/quad-recessive": "FAM-0522-01",
  "candidate-diagnoses/singleton-no-strong": "FAM-0603-01",
  "candidate-diagnoses/singleton-uncertain": "FAM-0603-01",
  "candidate-diagnoses/trio-de-novo": "FAM-0417-01",
  "candidate-diagnoses/unrated": "FAM-0603-01",
  "candidate-diagnoses/verdicts": "FAM-0417-01",
};

/** What makes the copies differ in a list that a rule in CEL holds to distinct elements:
 *  `entry.diagnoses.distinct_variants` refuses two diagnoses of an entry with the same variants, so
 *  each copy of a diagnosis has its variants moved by as many bases as its number. */
const SET_APART: Readonly<Record<string, SetApart>> = {
  "themis.widgets.models.CandidateDiagnoses.Entry.diagnoses": (copy, bases) => {
    if (!isMessage(copy, CandidateDiagnoses_CandidateDiagnosisSchema)) {
      throw new Error("no diagnosis");
    }
    for (const variant of copy.variants) variant.pos += bases;
  },
};

/** The two lists of a transcript map that keep the length an example gives them, each for a
 *  reason of its own. `transcript_map.transcript.exons_tile` has each exon start where the one
 *  before it ends, so no copy of the first exon lengthens the list into a valid one, and
 *  src/widgets/transcript-map-rules.test.ts holds that rule to a transcript of `max_items` exons.
 *  The guest's validator stops `transcript_map.residues_within_protein` on a map whose tracks are
 *  at their limit, which themis/widgets/tests/test_examples.py holds it to; the browser's validator
 *  evaluates the rule there, and a test in src/widgets/list-limits.test.ts holds it to that. */
const AS_WRITTEN: ReadonlySet<string> = new Set([
  "themis.widgets.models.TranscriptMap.Transcript.exons",
  "themis.widgets.models.TranscriptMap.tracks",
]);

/** The examples with no list to lengthen. `largest-family` fills no list, and `long-summary` fills
 *  its two lists, the highlighted terms and features, each with the eight that the contract
 *  allows. */
const AT_THEIR_LIMITS: ReadonlySet<string> = new Set([
  "case-overview/largest-family",
  "case-overview/long-summary",
]);

/** The example's widget, on a surface that says which family the example is about. */
function widget(example: WidgetExample): React.ReactNode {
  if (example.asset === undefined) throw new Error("no asset");
  const result = drawAsset({ bytes: example.asset, mode: "100644" }, WIDGETS);
  if (result.kind !== "drawn") throw new Error(result.reason);
  return (
    <WidgetStatesProvider>
      {result.draw({
        path: "assets/example.binpb",
        drawnAt: COMMIT,
        revision: REVISION,
        current: true,
        onCitation: () => {},
      })}
    </WidgetStatesProvider>
  );
}

/** The family an example is about, as its Analysis in the fixture Project names it. */
function familyOf(example: WidgetExample): AnalysisFamily | null {
  return example.familyId === null
    ? null
    : { projectId: FIXTURE_PROJECT, familyId: example.familyId };
}

describe("the committed examples", () => {
  const examples = listExamples(ROOT);
  const ofFamilies = examples.filter((example) => example.familyId !== null);
  const registry = new FixtureProjectFamilies();
  /** The fixture registry, as the reads a browser makes of it. */
  const reads: FamilyReads = {
    listProjectFamilies: (() => {
      throw new Error("a widget lists no families");
    }) as FamilyReads["listProjectFamilies"],
    describeProjectFamily: ((request: {
      projectId: string;
      familyId: string;
    }) =>
      registry.describeProjectFamily(
        request.projectId,
        request.familyId,
      )) as FamilyReads["describeProjectFamily"],
  };

  test("are found, at least one per widget the browser starts with", () => {
    const types = new Set(examples.map((example) => example.typeName));
    expect(types).toContain("themis.widgets.models.CandidateDiagnoses");
    expect(types).toContain("themis.widgets.models.CaseOverview");
    expect(types).toContain("themis.widgets.models.Checklist");
    expect(types).toContain("themis.widgets.models.Svcv4Classification");
    expect(types).toContain("themis.widgets.models.TranscriptMap");
  });

  test.each(
    examples.map((example) => [`${example.group}/${example.name}`, example]),
  )("%s reads, passes its rules and draws with its widget", (_id, example) => {
    expect(example.error).toBeUndefined();
    const drawnBy = DRAWN_BY[example.typeName];
    if (drawnBy === undefined) {
      throw new Error(`name the widget that draws ${example.typeName}`);
    }
    const markup = renderToStaticMarkup(
      <QueryClientProvider client={new QueryClient()}>
        <AnalysisFamilyContext.Provider value={familyOf(example)}>
          {widget(example)}
        </AnalysisFamilyContext.Provider>
      </QueryClientProvider>,
    );
    expect(markup).toContain(`data-widget="${drawnBy}"`);
    expect(example.description).not.toBe("");
  });

  /** The example's asset with its lists at their limits. `writePayload` raises on a payload failing
   *  a rule, and on a rule it cannot evaluate. */
  function lengthened(example: WidgetExample): Uint8Array {
    const schema = payloadSchema(example.typeName);
    if (schema === undefined || example.asset === undefined) {
      throw new Error("no payload");
    }
    return writePayload(
      schema,
      atListLimits(
        schema,
        readPayload(readAny(example.asset), schema),
        SET_APART,
        AS_WRITTEN,
      ),
    );
  }

  test.each(
    examples
      .map((example): [string, WidgetExample] => [
        `${example.group}/${example.name}`,
        example,
      ])
      .filter(([id]) => !AT_THEIR_LIMITS.has(id)),
  )(
    "%s with its lists at their limits still passes its rules",
    (_id, example) => {
      expect(lengthened(example).length).toBeGreaterThan(
        (example.asset as Uint8Array).length,
      );
    },
  );

  test.each([...AT_THEIR_LIMITS])(
    "%s has its lists at their limits as it is committed",
    (id) => {
      const example = examples.find(
        (each) => `${each.group}/${each.name}` === id,
      );
      if (example === undefined) throw new Error(`no example ${id}`);
      expect(lengthened(example)).toEqual(example.asset as Uint8Array);
    },
  );

  describe("about a family", () => {
    let dom: ReturnType<typeof install>;
    let React: typeof import("react");
    let createRoot: typeof import("react-dom/client").createRoot;
    const unmounts: (() => void)[] = [];

    beforeAll(async () => {
      dom = install();
      React = await import("react");
      ({ createRoot } = await import("react-dom/client"));
    });

    afterEach(() => {
      while (unmounts.length > 0) unmounts.pop()?.();
    });

    afterAll(() => {
      dom.uninstall();
    });

    const named = (typeName: string): [string, WidgetExample][] =>
      ofFamilies
        .filter((example) => example.typeName === typeName)
        .map((example) => [`${example.group}/${example.name}`, example]);

    /** The example's widget in the page, once the fixture registry has answered for its family
     *  with `record`. Raises for a family the fixture registry does not hold. */
    async function mounted(example: WidgetExample): Promise<{
      container: MiniElement;
      record: Awaited<ReturnType<typeof registry.describeProjectFamily>>;
      unmount: () => Promise<void>;
    }> {
      const family = familyOf(example);
      if (family === null) throw new Error("no family");
      const record = await registry.describeProjectFamily(
        family.projectId,
        family.familyId,
      );
      const container = dom.document.createElement("div");
      dom.document.body.appendChild(container);
      const root = createRoot(container as unknown as Element);
      unmounts.push(() => React.act(() => root.unmount()));
      await React.act(async () =>
        root.render(
          <FamilySurface family={family} reads={reads}>
            <WidgetSurface value={{ revision: REVISION, onCitation: () => {} }}>
              {widget(example)}
            </WidgetSurface>
          </FamilySurface>,
        ),
      );
      for (let turn = 0; turn < 3; turn++) {
        await React.act(
          async () => new Promise<void>((done) => setTimeout(done, 0)),
        );
      }
      return {
        container,
        record,
        unmount: () => React.act(async () => root.unmount()),
      };
    }

    test("are each a Case or a Candidates example, which the tests below cover", () => {
      expect(
        ofFamilies
          .filter(
            (example) =>
              example.typeName !== CASE_OVERVIEW &&
              example.typeName !== CANDIDATE_DIAGNOSES,
          )
          .map((example) => `${example.group}/${example.name}`),
      ).toEqual([]);
    });

    test.each(named(CASE_OVERVIEW))(
      "%s names its family as the fixture registry's record does",
      async (_id, example) => {
        const { container, record, unmount } = await mounted(example);
        // The family's own name, which only its record holds.
        expect(container.textContent).toContain(record.externalId);
        await unmount();
      },
    );

    test.each(named(CANDIDATE_DIAGNOSES))(
      "%s draws, with its first diagnosis and its first variant opened, what only its family's record holds",
      async (id, example) => {
        const fromRecord = CANDIDATES_FROM_THE_FAMILY[id];
        if (fromRecord === undefined) {
          throw new Error(
            `state what ${id} draws that only its family's record holds`,
          );
        }
        const { container, unmount } = await mounted(example);
        const [evidence] = findAll(
          container,
          (node) =>
            node instanceof MiniElement &&
            (node.getAttribute("data-disclosure") ?? "").startsWith(
              "Evidence for ",
            ),
        );
        if (!(evidence instanceof MiniElement)) {
          throw new Error(`${id} draws no diagnosis to open`);
        }
        await React.act(async () => click(container, evidence));
        // A variant's calls, which name the family's members, open from the chevron on its line.
        const [facts] = findAll(
          container,
          (node) =>
            node instanceof MiniElement &&
            (node.getAttribute("data-disclosure") ?? "").startsWith(
              "Facts about ",
            ),
        );
        if (facts instanceof MiniElement) {
          await React.act(async () => click(container, facts));
        }
        expect(container.textContent).toContain(fromRecord);
        await unmount();
      },
    );
  });
});

test("the FBN1 example is the widget tests' fixture, read back exactly", () => {
  // Printed by protobuf's reference text-format printer from `fbn1Classification()`, so reading it
  // back with this parser must give the same message.
  const text = readFileSync(
    path.join(ROOT, "svcv4-classification", "fbn1-likely-pathogenic.txtpb"),
    "utf8",
  );
  expect(
    equals(
      Svcv4ClassificationSchema,
      parseTextproto(Svcv4ClassificationSchema, text),
      fbn1Classification(),
    ),
  ).toBe(true);
});

describe("the family an example is about", () => {
  const CASE_HEADER =
    "# proto-file: themis/widgets/models/case_overview.proto\n# proto-message: themis.widgets.models.CaseOverview\n";
  const BODY = 'phenotype_summary: "Seizures from infancy."\n';

  test("is the one its family line names, which is no part of its description", () => {
    const read = readExample(
      "case-overview",
      "trio",
      `${CASE_HEADER}# family: fam-0417\n#\n# A trio.\n\n${BODY}`,
    );
    expect(read.error).toBeUndefined();
    expect(read.familyId).toBe("fam-0417");
    expect(read.description).toBe("A trio.");
  });

  test("is none for a file with no family line", () => {
    const read = readExample(
      "case-overview",
      "bare",
      `${CASE_HEADER}#\n# No family.\n\n${BODY}`,
    );
    expect(read.error).toBeUndefined();
    expect(read.familyId).toBeNull();
  });

  test("is not read from a comment below the header", () => {
    const read = readExample(
      "case-overview",
      "late",
      `${CASE_HEADER}\n# family: fam-0417\n${BODY}`,
    );
    expect(read.familyId).toBeNull();
  });

  test.each([
    ["no id", "# family:"],
    ["two words", "# family: fam-0417 fam-0522"],
    [
      "an external id with a character no registry id has",
      "# family: FAM/0417",
    ],
  ])(
    "is the example's error for a family line that names %s",
    (_what, line) => {
      const read = readExample(
        "case-overview",
        "bad",
        `${CASE_HEADER}${line}\n\n${BODY}`,
      );
      expect(read.asset).toBeUndefined();
      expect(read.error).toContain('"# family:" line names no family id');
    },
  );

  const of = (name: string, family: string | null) =>
    readExample(
      "case-overview",
      name,
      `${CASE_HEADER}${family === null ? "" : `# family: ${family}\n`}\n${BODY}`,
    );

  test("is shared by examples that open together", () => {
    expect(familyOfExamples([of("a", "fam-0417"), of("b", "fam-0417")])).toBe(
      "fam-0417",
    );
  });

  test("is none for examples that name none", () => {
    expect(familyOfExamples([of("a", null), of("b", null)])).toBeNull();
  });

  test.each([
    ["two families", "fam-0522"],
    ["a family and none", null],
  ])(
    "is refused for examples of %s, which no one Analysis is about",
    (_what, other) => {
      expect(() =>
        familyOfExamples([of("a", "fam-0417"), of("b", other)]),
      ).toThrow("several families");
    },
  );

  test("is named in the document its examples open in", () => {
    const files = exampleDocument("Widget example", [of("a", "fam-0417")]);
    expect(files[WORKING_DOCUMENT_PATH]).toContain("family `fam-0417`");
  });

  test("splits a group into the sets that open together, one for each family and one for none", () => {
    expect(
      familySets([
        of("a", "fam-0417"),
        of("b", null),
        of("c", "fam-0522"),
        of("d", "fam-0417"),
      ]),
    ).toEqual([
      { familyId: "fam-0417", count: 2 },
      { familyId: null, count: 1 },
      { familyId: "fam-0522", count: 1 },
    ]);
  });
});

describe("an example that does not draw", () => {
  test("is reported when it names no type", () => {
    const read = readExample(
      "checklist",
      "bare",
      'items { id: "a" label: "x" }',
    );
    expect(read.asset).toBeUndefined();
    expect(read.error).toContain("proto-message");
  });

  test("is reported when it names a type no widget draws", () => {
    const read = readExample(
      "x",
      "y",
      "# proto-message: google.protobuf.Timestamp\nseconds: 1\n",
    );
    expect(read.error).toContain("not a widget payload type");
  });

  test("is reported with the line where it does not parse", () => {
    const read = readExample(
      "checklist",
      "broken",
      `${CHECKLIST_HEADER}items {\n  nope: 1\n}\n`,
    );
    expect(read.asset).toBeUndefined();
    expect(read.error).toStartWith("line 3:3:");
  });

  test("that parses and fails its rules is still written, so its embed says why", () => {
    const read = readExample(
      "checklist",
      "no-label",
      `${CHECKLIST_HEADER}items { id: "a" }\n`,
    );
    expect(read.error).toBeUndefined();
    if (read.asset === undefined) throw new Error("no asset");
    const result = drawAsset({ bytes: read.asset, mode: "100644" }, WIDGETS);
    if (result.kind !== "placeholder") throw new Error("drawn");
    expect(result.reason).toContain("items[0].label");
  });

  test("is reported when its file name makes no asset path", () => {
    const read = readExample(
      "checklist",
      "has space",
      `${CHECKLIST_HEADER}items { id: "a" label: "x" }\n`,
    );
    expect(read.asset).toBeUndefined();
    expect(read.error).toContain("makes no asset path");
  });
});

describe("listing examples", () => {
  test("reads only <group>/<name>.txtpb, and reports a bad file on its own card", () => {
    const root = mkdtempSync(path.join(tmpdir(), "widget-examples-"));
    mkdirSync(path.join(root, "checklist", "nested"), { recursive: true });
    mkdirSync(path.join(root, "svcv4"));
    const write = (file: string, text: string) =>
      writeFileSync(path.join(root, file), text);
    write("top.txtpb", CHECKLIST_HEADER);
    write("checklist/nested/deep.txtpb", CHECKLIST_HEADER);
    write("checklist/notes.md", "not an example");
    write("checklist/good.txtpb", `${CHECKLIST_HEADER}items { id: "a" }\n`);
    write("checklist/typo.txtpb", `${CHECKLIST_HEADER}items { lable: "a" }\n`);
    write(
      "svcv4/enum-past-int32.txtpb",
      "# proto-message: themis.widgets.models.Svcv4Classification\ncodes { confidence: 3000000000 }\n",
    );
    mkdirSync(path.join(root, "checklist", "a-directory.txtpb"));
    // The unreadable file is logged in full for its author; captured here, not printed.
    const logged = spyOn(console, "error").mockImplementation(() => {});
    let listed: ReturnType<typeof listExamples>;
    let calls: unknown[][];
    try {
      listed = listExamples(root);
    } finally {
      calls = [...logged.mock.calls];
      logged.mockRestore();
      rmSync(root, { recursive: true });
    }
    expect(calls.map(([first]) => first)).toEqual([
      "widget example checklist/a-directory:",
    ]);
    expect(listed.map((each) => `${each.group}/${each.name}`)).toEqual([
      "checklist/a-directory",
      "checklist/good",
      "checklist/typo",
      "svcv4/enum-past-int32",
    ]);
    const [directory, good, typo, enumPast] = listed;
    expect(directory.error).toContain("the browser failed to read it");
    expect(good.error).toBeUndefined();
    expect(typo.error).toContain("has no field lable");
    expect(enumPast.error).toContain("out of range for an enum");
  });
});

describe("the document examples open in", () => {
  test("embeds each example that reads, and says why for one that does not", () => {
    const good = readExample(
      "checklist",
      "good",
      `${CHECKLIST_HEADER}#\n# One item.\n\nitems { id: "a" label: "x" }\n`,
    );
    const bad = readExample("checklist", "bad", `${CHECKLIST_HEADER}items {`);
    const files = exampleDocument("Widget examples: checklist", [good, bad]);
    const markdown = files[WORKING_DOCUMENT_PATH];
    if (typeof markdown !== "string") throw new Error("no document");
    expect(markdown).toContain(`::embed[${examplePath("checklist", "good")}]`);
    expect(markdown).toContain("One item.");
    expect(markdown).toContain("does not read as a payload");
    expect(files[examplePath("checklist", "good")]).toBe(
      good.asset as Uint8Array,
    );
    expect(files[examplePath("checklist", "bad")]).toBeUndefined();
  });
});
