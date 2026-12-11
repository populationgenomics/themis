import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  test,
} from "bun:test";
import { create } from "@bufbuild/protobuf";
import { Code, ConnectError } from "@connectrpc/connect";
import {
  click,
  findAll,
  install,
  MiniElement,
} from "@/components/minidom.test-support";
import {
  AffectedStatus,
  type DescribeProjectFamilyResponse,
  DescribeProjectFamilyResponseSchema,
  FileSetKind,
  MemberSchema,
  Sex,
} from "@/models/sample-metadata";
import {
  memberLabel,
  memberOfSample,
  samplesWithAlignedReads,
  termLabel,
  useFamilyRead,
} from "./family";
import { FamilySurface, familyReads } from "./family.test-support";

// What a widget learns about the family of its Analysis: the registry's record as the surface's
// read answers it, and what the record says of a member, a term and the family's reads.

describe("a member's label", () => {
  test.each([
    [Sex.FEMALE, AffectedStatus.AFFECTED, "FAM-1-02 (affected female)"],
    [Sex.MALE, AffectedStatus.UNAFFECTED, "FAM-1-02 (unaffected male)"],
    [
      Sex.UNKNOWN,
      AffectedStatus.UNAFFECTED,
      "FAM-1-02 (unaffected, sex unknown)",
    ],
    [Sex.FEMALE, AffectedStatus.UNKNOWN, "FAM-1-02 (status unknown, female)"],
  ])(
    "is the external id with the recorded status and sex (sex %p, status %p)",
    (sex, affected, label) => {
      const member = create(MemberSchema, {
        participantId: "p-2",
        externalId: "FAM-1-02",
        sex,
        affected,
      });
      expect(memberLabel(member)).toBe(label);
    },
  );
});

describe("the member of a sample", () => {
  const family = create(DescribeProjectFamilyResponseSchema, {
    members: [
      { participantId: "p-1", samples: [{ sampleId: "s-11" }] },
      {
        participantId: "p-2",
        samples: [{ sampleId: "s-21" }, { sampleId: "s-22" }],
      },
    ],
  });

  test("is the member who holds it", () => {
    expect(memberOfSample(family, "s-22")?.participantId).toBe("p-2");
  });

  test("is undefined for a sample of no member", () => {
    expect(memberOfSample(family, "s-99")).toBeUndefined();
  });
});

describe("a term's label", () => {
  const family = create(DescribeProjectFamilyResponseSchema, {
    members: [
      { participantId: "p-1" },
      {
        participantId: "p-2",
        phenotypeTermLabels: [
          { termId: "HP:0001250", label: "Seizure" },
          { termId: "HP:9000001", label: "A retired term", obsolete: true },
          { termId: "HP:9999999" },
        ],
      },
    ],
  });

  test("is the release's label for a term the record holds", () => {
    expect(termLabel(family, "HP:0001250")).toEqual({
      id: "HP:0001250",
      label: "Seizure",
      obsolete: false,
    });
  });

  test("says that the release marks the term obsolete", () => {
    expect(termLabel(family, "HP:9000001").obsolete).toBe(true);
  });

  test.each([
    ["an id the release does not know", "HP:9999999"],
    ["an id the record holds for no member", "HP:0000252"],
  ])("is empty for %s", (_what, termId) => {
    expect(termLabel(family, termId)).toEqual({
      id: termId,
      label: "",
      obsolete: false,
    });
  });
});

test("the samples with aligned reads are those of the file sets of that kind, in the members' order", () => {
  const family = create(DescribeProjectFamilyResponseSchema, {
    members: [
      {
        participantId: "p-1",
        samples: [{ sampleId: "s-11" }, { sampleId: "s-12" }],
      },
      { participantId: "p-2", samples: [{ sampleId: "s-21" }] },
      { participantId: "p-3", samples: [{ sampleId: "s-31" }] },
    ],
    fileSets: [
      { kind: FileSetKind.ALIGNED_READS, sampleIds: ["s-31"] },
      { kind: FileSetKind.GENOME_VCF, sampleIds: ["s-21"] },
      { kind: FileSetKind.ALIGNED_READS, sampleIds: ["s-12"] },
      { kind: FileSetKind.ANNOTATION_TABLES, sampleIds: ["s-11", "s-21"] },
    ],
  });
  expect(samplesWithAlignedReads(family)).toEqual(["s-12", "s-31"]);
});

/** Draws the state a widget would be given, and a button that asks the registry again. */
function Probe(): React.ReactElement {
  const { state, retry } = useFamilyRead();
  return (
    <div>
      <output>
        {state.status === "ready"
          ? `ready ${state.family.externalId}`
          : state.status === "error"
            ? `error ${state.message}`
            : state.status}
      </output>
      <button type="button" onClick={retry}>
        again
      </button>
    </div>
  );
}

describe("the family a widget reads", () => {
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

  const RECORD = create(DescribeProjectFamilyResponseSchema, {
    familyId: "f-7",
    externalId: "fam-19",
  });

  async function settle(): Promise<void> {
    for (let turn = 0; turn < 3; turn++) {
      await React.act(
        async () => new Promise<void>((done) => setTimeout(done, 0)),
      );
    }
  }

  async function mount(
    family: { projectId: string; familyId: string } | null,
    reads: ReturnType<typeof familyReads>,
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
        <FamilySurface family={family} reads={reads}>
          <Probe />
        </FamilySurface>,
      ),
    );
    return container;
  }

  function shown(page: MiniElement): string {
    const [output] = findAll(
      page,
      (node) => node instanceof MiniElement && node.tagName === "OUTPUT",
    );
    return output.textContent;
  }

  test("is none for an Analysis that names no family, and the registry is not asked", async () => {
    const reads = familyReads();
    const page = await mount(null, reads);
    await settle();
    expect(shown(page)).toBe("none");
    expect(reads.described).toEqual([]);
  });

  test("is loading until the registry answers, then the family it answered", async () => {
    const answer = Promise.withResolvers<DescribeProjectFamilyResponse>();
    const reads = familyReads(answer.promise);
    const page = await mount({ projectId: "ds-a", familyId: "f-7" }, reads);
    expect(shown(page)).toBe("loading");

    answer.resolve(RECORD);
    await settle();
    expect(shown(page)).toBe("ready fam-19");
    expect(reads.described).toEqual(["f-7"]);
  });

  test("is an error that says the registry gave no answer", async () => {
    const reads = familyReads(new ConnectError("down", Code.Unavailable));
    const page = await mount({ projectId: "ds-a", familyId: "f-7" }, reads);
    await settle();
    expect(shown(page)).toBe(
      "error The sample registry gave no answer. Try again in a moment.",
    );
  });

  test("asks the registry again when told to, and not before", async () => {
    const reads = familyReads(
      new ConnectError("down", Code.Unavailable),
      RECORD,
    );
    const page = await mount({ projectId: "ds-a", familyId: "f-7" }, reads);
    await settle();
    expect(reads.described).toEqual(["f-7"]);

    const [again] = findAll(
      page,
      (node) => node instanceof MiniElement && node.tagName === "BUTTON",
    ) as MiniElement[];
    await React.act(async () => click(page, again));
    await settle();
    expect(shown(page)).toBe("ready fam-19");
    expect(reads.described).toEqual(["f-7", "f-7"]);
  });

  test("raises on a surface that does not say which family its Analysis is about", async () => {
    const { renderToStaticMarkup } = await import("react-dom/server");
    const { QueryClient, QueryClientProvider } = await import(
      "@tanstack/react-query"
    );
    expect(() =>
      renderToStaticMarkup(
        <QueryClientProvider client={new QueryClient()}>
          <Probe />
        </QueryClientProvider>,
      ),
    ).toThrow("does not say which family");
  });
});
