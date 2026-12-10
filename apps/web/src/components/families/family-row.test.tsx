import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { renderToStaticMarkup } from "react-dom/server";
import {
  AffectedStatus,
  DescribeProjectFamilyResponseSchema,
  ListedFamilySchema,
  Sex,
} from "@/models/sample-metadata";
import { ClinicalRecord, FamilyRow, OntologyNotice } from "./family-row";

// What one row of the family list shows a curator, closed and open, and how it names itself to a
// screen reader.

const TRIO = create(ListedFamilySchema, {
  familyId: "f-7",
  externalId: "fam-19",
  members: [
    {
      participantId: "p-71",
      externalId: "inst-0042",
      sex: Sex.FEMALE,
      affected: AffectedStatus.AFFECTED,
      fatherParticipantId: "p-73",
      motherParticipantId: "p-72",
      sequencingTypes: ["exome", "genome"],
    },
    {
      participantId: "p-72",
      externalId: "inst-0043",
      sex: Sex.FEMALE,
      affected: AffectedStatus.UNAFFECTED,
      sequencingTypes: ["genome"],
    },
    {
      participantId: "p-73",
      externalId: "inst-0044",
      sex: Sex.MALE,
      affected: AffectedStatus.UNAFFECTED,
    },
  ],
});

const RECORD = create(DescribeProjectFamilyResponseSchema, {
  familyId: "f-7",
  externalId: "fam-19",
  description: "Developmental delay in the child. <b>Parents</b> unaffected.",
  phenotypeOntologyRelease: "2026-09-01",
  members: [
    {
      participantId: "p-71",
      externalId: "inst-0042",
      phenotypeTermsPresent: ["HP:0001263", "HP:9000001", "HP:9999999"],
      phenotypeTermsAbsent: ["HP:0001250"],
      ageOfOnset: "Infantile onset",
      notes: "Hypotonia from birth.",
      phenotypeTermLabels: [
        { termId: "HP:0001263", label: "Global developmental delay" },
        {
          termId: "HP:9000001",
          label: "An obsolete term",
          obsolete: true,
          replacedByTermId: "HP:0001250",
          replacedByLabel: "Seizure",
        },
        { termId: "HP:9999999" },
        { termId: "HP:0001250", label: "Seizure" },
      ],
    },
    { participantId: "p-72", externalId: "inst-0043" },
  ],
});

/** The markup's text, tags removed and entities decoded where these tests read them. */
function text(markup: string): string {
  return markup
    .replace(/<[^>]+>/g, " ")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&#x27;/g, "'")
    .replace(/\s+/g, " ")
    .trim();
}

function row(open: boolean, children?: React.ReactNode): string {
  return renderToStaticMarkup(
    <FamilyRow family={TRIO} open={open} onToggle={() => {}}>
      {children}
    </FamilyRow>,
  );
}

describe("a closed row", () => {
  test("shows the family and each member by external id, with sex, status and sequencing", () => {
    const shown = text(row(false));
    expect(shown).toContain("fam-19");
    expect(shown).toContain("inst-0042 female affected exome, genome");
    expect(shown).toContain("inst-0043 female unaffected genome");
  });

  test("says of a member with no sample that they were not sequenced", () => {
    expect(text(row(false))).toContain(
      "inst-0044 male unaffected not sequenced",
    );
  });

  test("gives each parent's place in the family by the child's external id", () => {
    const shown = text(row(false));
    expect(shown).toContain("mother of inst-0042");
    expect(shown).toContain("father of inst-0042");
  });

  test("shows none of the registry's ids", () => {
    const markup = row(false);
    expect(markup).not.toContain("f-7");
    expect(markup).not.toContain("p-71");
  });

  test("is a button that says it is collapsed, and draws no record", () => {
    const markup = row(false, <ClinicalRecord record={RECORD} />);
    expect(markup).toContain('aria-expanded="false"');
    expect(markup).not.toContain("aria-controls");
    expect(markup).not.toContain("Global developmental delay");
  });

  test("names its member list for a screen reader", () => {
    expect(row(false)).toContain('aria-label="Members of fam-19"');
  });

  test("says so of a family with no member", () => {
    const empty = create(ListedFamilySchema, {
      familyId: "f-9",
      externalId: "fam-21",
    });
    const markup = renderToStaticMarkup(
      <FamilyRow family={empty} open={false} onToggle={() => {}} />,
    );
    expect(text(markup)).toContain("no member recorded");
  });
});

describe("an open row", () => {
  const markup = row(true, <ClinicalRecord record={RECORD} />);
  const shown = text(markup);

  test("says it is expanded and points at the record it controls", () => {
    expect(markup).toContain('aria-expanded="true"');
    const controlled = /aria-controls="([^"]+)"/.exec(markup)?.[1];
    expect(controlled).toBeDefined();
    expect(markup).toContain(`id="${controlled}"`);
    expect(markup).toContain('aria-label="Clinical record of fam-19"');
  });

  test("shows a term by its label with its id beside it", () => {
    expect(shown).toContain(
      "present Global developmental delay ( HP:0001263 )",
    );
    expect(shown).toContain("absent Seizure ( HP:0001250 )");
  });

  test("marks an obsolete term and gives its replacement beside it", () => {
    expect(shown).toContain(
      "An obsolete term ( HP:9000001 ) obsolete, replaced by Seizure ( HP:0001250 )",
    );
  });

  test("shows a term the release does not know by its id alone", () => {
    expect(shown).toMatch(/HP:0001250 \) HP:9999999 absent/);
  });

  test("shows the age of onset and the notes as the registry's words", () => {
    expect(shown).toContain("onset “Infantile onset”");
    expect(shown).toContain("notes “Hypotonia from birth.”");
  });

  test("says of a member with nothing recorded that no phenotype is", () => {
    expect(shown).toContain("inst-0043 no phenotype recorded");
  });

  test("draws the registry's free text as text, never as markup", () => {
    expect(markup).not.toContain("<b>");
    expect(shown).toContain(
      "“Developmental delay in the child. <b>Parents</b> unaffected.”",
    );
  });

  test("says so where the registry records no description of the family", () => {
    const bare = create(DescribeProjectFamilyResponseSchema, {
      familyId: "f-7",
      externalId: "fam-19",
    });
    expect(
      text(renderToStaticMarkup(<ClinicalRecord record={bare} />)),
    ).toContain("Family no description recorded");
  });
});

describe("the ontology's notice", () => {
  test("says the page uses the ontology, in which release, and points at its site", () => {
    const markup = renderToStaticMarkup(
      <OntologyNotice releases={["2026-09-01"]} />,
    );
    expect(text(markup)).toBe(
      "This page uses the Human Phenotype Ontology, release 2026-09-01. human-phenotype-ontology.org",
    );
    expect(markup).toContain('href="https://human-phenotype-ontology.org"');
  });

  test("is absent while the page shows no term", () => {
    expect(renderToStaticMarkup(<OntologyNotice releases={[]} />)).toBe("");
  });
});
