import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  test,
} from "bun:test";
import { create } from "@bufbuild/protobuf";
import {
  click,
  findAll,
  install,
  MiniElement,
} from "@/components/minidom.test-support";
import { WidgetSurface } from "@/components/widgets/embed";
import {
  FamilySurface,
  familyReads,
} from "@/components/widgets/family/family.test-support";
import {
  AffectedStatus,
  type DescribeProjectFamilyResponse,
  DescribeProjectFamilyResponseSchema,
  FileSetKind,
  Sex,
} from "@/models/sample-metadata";
import {
  type CandidateDiagnoses_Variant,
  CandidateDiagnoses_VariantSchema,
} from "@/models/widgets";
import { VariantReads } from "./variant-reads";

// The reads control of a variant, through what it draws: whether there is a control, and what the
// opened view says when the files cannot be read. The viewer itself (igv.js) needs a browser's
// canvas and is looked at in one (docs/runbooks/widget-browser.md).

/** A mother and her affected child. The registry lists aligned reads for the samples in
 *  `withReads`. */
function duo(withReads: string[]): DescribeProjectFamilyResponse {
  return create(DescribeProjectFamilyResponseSchema, {
    familyId: "f-7",
    externalId: "TST-7",
    members: [
      {
        participantId: "p-child",
        externalId: "TST-7-01",
        sex: Sex.FEMALE,
        affected: AffectedStatus.AFFECTED,
        motherParticipantId: "p-mother",
        samples: [{ sampleId: "s-child", sequencingType: "genome" }],
      },
      {
        participantId: "p-mother",
        externalId: "TST-7-02",
        sex: Sex.FEMALE,
        affected: AffectedStatus.UNAFFECTED,
        samples: [{ sampleId: "s-mother", sequencingType: "genome" }],
      },
    ],
    fileSets: withReads.map((sampleId) => ({
      kind: FileSetKind.ALIGNED_READS,
      sampleIds: [sampleId],
    })),
  });
}

const SUBSTITUTION = create(CandidateDiagnoses_VariantSchema, {
  id: "v1",
  chrom: "chr5",
  pos: 50000000,
  ref: "G",
  alt: "A",
});

const DISOMY = create(CandidateDiagnoses_VariantSchema, {
  id: "v2",
  chrom: "chr15",
  pos: 1,
  ref: "N",
  alt: "<UPD>",
  end: 101991189,
});

describe("the reads control of a variant", () => {
  let dom: ReturnType<typeof install>;
  let React: typeof import("react");
  let createRoot: typeof import("react-dom/client").createRoot;
  const unmounts: (() => void)[] = [];
  const realFetch = globalThis.fetch;

  beforeAll(async () => {
    dom = install();
    React = await import("react");
    ({ createRoot } = await import("react-dom/client"));
  });

  afterEach(() => {
    while (unmounts.length > 0) unmounts.pop()?.();
    globalThis.fetch = realFetch;
  });

  afterAll(() => {
    dom.uninstall();
  });

  async function settle(): Promise<void> {
    for (let turn = 0; turn < 4; turn++) {
      await React.act(
        async () => new Promise<void>((done) => setTimeout(done, 0)),
      );
    }
  }

  /** The control mounted in an Analysis `an_42` about family `f-7`, which the registry describes
   *  as `family`, or is still being asked about for a promise that never settles. */
  async function mount(
    variant: CandidateDiagnoses_Variant,
    family:
      | DescribeProjectFamilyResponse
      | Promise<DescribeProjectFamilyResponse>,
  ): Promise<MiniElement> {
    const container = dom.document.createElement("div");
    dom.document.body.appendChild(container);
    const root = createRoot(container as unknown as Element);
    unmounts.push(() => {
      React.act(() => root.unmount());
      dom.document.body.removeChild(container);
    });
    await React.act(async () =>
      root.render(
        <FamilySurface
          family={{ projectId: "ds-a", familyId: "f-7" }}
          reads={familyReads(family)}
        >
          <WidgetSurface
            value={{
              revision: {
                analysisId: "an_42",
                tip: "c1",
                commit: "c1",
                curatorEmail: null,
                pinned: false,
              },
              onCitation: () => {},
            }}
          >
            <VariantReads variant={variant} />
          </WidgetSurface>
        </FamilySurface>,
      ),
    );
    await settle();
    return container;
  }

  const buttons = (page: MiniElement): MiniElement[] =>
    findAll(
      page,
      (node) => node instanceof MiniElement && node.tagName === "BUTTON",
    ) as MiniElement[];

  /** Answer every read of a file by the status `statusOf` gives its path, and list the paths
   *  read. */
  function answering(statusOf: (path: string) => number): string[] {
    const read: string[] = [];
    globalThis.fetch = (async (input: string | URL | Request) => {
      const path = String(input);
      read.push(path);
      return new Response(null, { status: statusOf(path) });
    }) as typeof fetch;
    return read;
  }

  test("is offered where a member of the family has aligned reads", async () => {
    const page = await mount(SUBSTITUTION, duo(["s-child"]));
    expect(buttons(page).map((button) => button.textContent)).toEqual([
      "Show reads",
    ]);
  });

  test("is absent where no member of the family has aligned reads", async () => {
    const page = await mount(SUBSTITUTION, duo([]));
    expect(buttons(page)).toEqual([]);
  });

  test("is absent for a uniparental disomy, which no read shows", async () => {
    const page = await mount(DISOMY, duo(["s-child", "s-mother"]));
    expect(buttons(page)).toEqual([]);
  });

  test("is absent until the registry has described the family", async () => {
    const page = await mount(SUBSTITUTION, new Promise(() => {}));
    expect(buttons(page)).toEqual([]);
  });

  test("opens a view that reads each member's reads and their index through the Analysis's route", async () => {
    const read = answering(() => 404);
    const page = await mount(SUBSTITUTION, duo(["s-child", "s-mother"]));

    await React.act(async () => click(page, buttons(page)[0]));
    await settle();

    expect(read.sort()).toEqual([
      "/api/analyses/an_42/reads/s-child.cram",
      "/api/analyses/an_42/reads/s-child.cram.crai",
      "/api/analyses/an_42/reads/s-mother.cram",
      "/api/analyses/an_42/reads/s-mother.cram.crai",
      "/api/reference/broad-hg38/genome.fa",
    ]);
  });

  test("says why where no member's reads can be read", async () => {
    answering((path) => (path.includes("/reference/") ? 206 : 404));
    const page = await mount(SUBSTITUTION, duo(["s-child", "s-mother"]));

    await React.act(async () => click(page, buttons(page)[0]));
    await settle();

    expect(page.textContent).toContain(
      "No member's reads could be loaded: no file was found (404).",
    );
  });

  test("says that the reference genome cannot be read, whatever the reads answer", async () => {
    answering((path) => (path.includes("/reference/") ? 500 : 206));
    const page = await mount(SUBSTITUTION, duo(["s-child"]));

    await React.act(async () => click(page, buttons(page)[0]));
    await settle();

    expect(page.textContent).toContain(
      "The reference genome could not be loaded: the server failed (500).",
    );
  });

  test("names the stretch of the genome it shows", async () => {
    answering(() => 404);
    const page = await mount(SUBSTITUTION, duo(["s-child"]));

    await React.act(async () => click(page, buttons(page)[0]));
    await settle();

    expect(page.textContent).toContain("chr5:49,999,950-50,000,050");
  });
});
