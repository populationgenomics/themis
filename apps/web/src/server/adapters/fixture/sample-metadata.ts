import { create, type MessageInitShape } from "@bufbuild/protobuf";
import {
  AffectedStatus,
  type DescribeProjectFamilyResponse,
  DescribeProjectFamilyResponseSchema,
  FileSetKind,
  type ListedFamily,
  ListedFamilySchema,
  type ListedFileSetSchema,
  type ListProjectFamiliesResponse,
  ListProjectFamiliesResponseSchema,
  type MemberSchema,
  type PhenotypeTermLabelSchema,
  Sex,
} from "@/models/sample-metadata";
import { RegistryFaultError, ResourceNotFoundError } from "../../errors";
import type { ProjectFamiliesPort } from "../../ports";
import { FIXTURE_PROJECT, SECOND_FIXTURE_PROJECT } from "./access";

// The offline sample registry: the first fixture Project holds enough families to scroll and filter
// through, and the second holds none. Every family is described once, and both the listing and the
// clinical record are read off that description, as the service reads both off one registry. Every
// family, person, id and note is invented; the ids follow docs/design/project-families.md, whose
// traced family `f-7` is seeded as it is drawn there. The families named `fam-…` are the ones the
// widget browser's examples of a case analysis are about (docs/runbooks/widget-browser.md).

// The init shape of each message, less the already-built-message form the init type also admits.
type MemberInit = Extract<
  MessageInitShape<typeof MemberSchema>,
  { $typeName?: undefined }
>;
type LabelInit = Extract<
  MessageInitShape<typeof PhenotypeTermLabelSchema>,
  { $typeName?: undefined }
>;
type FileSetInit = Extract<
  MessageInitShape<typeof ListedFileSetSchema>,
  { $typeName?: undefined }
>;

/** The release the fixture's labels stand for. */
export const FIXTURE_ONTOLOGY_RELEASE = "2026-09-01";

/** How many families the first fixture Project holds. */
export const FIXTURE_FAMILY_COUNT = 1204;

/** A family whose clinical record breaks a rule of the contract, so describing it is a fault. */
export const FAULTY_FAMILY_ID = "f-13";

/** How many terms the largest family's first member is recorded with: the most a member may be. */
const MOST_TERMS = 128;

/** Term `n` of the fixture's own, which names no real term. */
const inventedTermId = (n: number): string =>
  `HP:8${String(n).padStart(6, "0")}`;

/** Terms of the ontology, by id. Which terms the fixture's release marks obsolete is the fixture's
 *  own invention, and the ids from `HP:8000001` on name no real term. */
const LABELS: Readonly<Record<string, LabelInit>> = {
  ...Object.fromEntries(
    Array.from({ length: MOST_TERMS }, (_, k) => [
      inventedTermId(k + 1),
      { label: `Invented finding ${k + 1}` },
    ]),
  ),
  "HP:0001263": { label: "Global developmental delay" },
  "HP:0001250": { label: "Seizure" },
  "HP:0001252": { label: "Hypotonia" },
  "HP:0000252": { label: "Microcephaly" },
  "HP:0001249": { label: "Intellectual disability" },
  "HP:0000365": { label: "Hearing impairment" },
  "HP:0002650": { label: "Scoliosis" },
  "HP:0000518": { label: "Cataract" },
  "HP:0001290": { label: "Generalized hypotonia" },
  "HP:0000407": { label: "Sensorineural hearing impairment" },
  "HP:0011968": { label: "Feeding difficulties" },
  "HP:0002019": { label: "Constipation" },
  "HP:0001344": { label: "Absent speech", obsolete: true },
  "HP:0001999": { label: "Abnormal facial shape" },
  "HP:0012443": { label: "Abnormality of brain morphology" },
  "HP:0001626": { label: "Abnormality of the cardiovascular system" },
  "HP:0001251": { label: "Ataxia" },
  "HP:0002376": { label: "Developmental regression" },
  "HP:0001260": { label: "Dysarthria" },
  "HP:0000639": { label: "Nystagmus" },
  "HP:0002123": { label: "Generalized myoclonic seizure" },
  "HP:0000505": { label: "Visual impairment" },
  "HP:0001744": { label: "Splenomegaly" },
  "HP:0001347": { label: "Hyperreflexia" },
  "HP:0001324": { label: "Muscle weakness" },
  "HP:0002761": { label: "Generalized joint hypermobility" },
  "HP:0005692": {
    label: "Joint hyperflexibility",
    obsolete: true,
    replacedByTermId: "HP:0001382",
    replacedByLabel: "Joint hypermobility",
  },
  "HP:0003701": { label: "Proximal muscle weakness" },
  "HP:0003326": { label: "Myalgia" },
  "HP:0012378": { label: "Fatigue" },
  "HP:0003236": {
    label: "Elevated circulating creatine kinase concentration",
  },
  "HP:0000545": { label: "Myopia" },
  "HP:9000001": {
    label: "An obsolete term of the fixture",
    obsolete: true,
    replacedByTermId: "HP:0001250",
    replacedByLabel: "Seizure",
  },
  "HP:9000002": {
    label: "An obsolete term the fixture replaces by none",
    obsolete: true,
  },
};

/** An id the fixture's release does not know. */
const UNKNOWN_TERM = "HP:9999999";

const PRESENT_TERMS = [
  "HP:0001263",
  "HP:0001252",
  "HP:0000252",
  "HP:0001249",
  "HP:0000365",
  "HP:0002650",
  "HP:0000518",
];
const ONSETS = ["Congenital onset", "Infantile onset", "Childhood onset", ""];

interface SeededFamily {
  familyId: string;
  externalId: string;
  description: string;
  members: MemberInit[];
  fileSets: FileSetInit[];
  /** Set for a family whose record is at fault: what the service would say of it. */
  fault?: string;
}

/** A family as its people are recorded, before what the pipeline made from its samples. */
type FamilyRecord = Omit<SeededFamily, "fileSets">;

const sampleIdsOf = (members: readonly MemberInit[]): string[] =>
  members.flatMap((member) =>
    (member.samples ?? []).map((sample) => sample.sampleId ?? ""),
  );

/** The family with the file sets of one whose every sample went through the whole pipeline:
 *  aligned reads and a genome VCF for each sample, and one set of annotation tables made from all
 *  of them. A family that was never sequenced has none. */
function throughPipeline(family: FamilyRecord): SeededFamily {
  const sampleIds = sampleIdsOf(family.members);
  return {
    ...family,
    fileSets:
      sampleIds.length === 0
        ? []
        : [
            ...perSample(FileSetKind.ALIGNED_READS, sampleIds),
            ...perSample(FileSetKind.GENOME_VCF, sampleIds),
            { kind: FileSetKind.ANNOTATION_TABLES, sampleIds },
          ],
  };
}

/** One file set of `kind` for each of `sampleIds`: a kind that is made from one sample. */
function perSample(
  kind: FileSetKind,
  sampleIds: readonly string[],
): FileSetInit[] {
  return sampleIds.map((sampleId) => ({ kind, sampleIds: [sampleId] }));
}

/** A member's terms with what the release says of each, as the service adds it. */
function withLabels(member: MemberInit): MemberInit {
  const termIds = [
    ...(member.phenotypeTermsPresent ?? []),
    ...(member.phenotypeTermsAbsent ?? []),
  ];
  return {
    ...member,
    phenotypeTermLabels: [...new Set(termIds)].map((termId) => ({
      termId,
      ...LABELS[termId],
    })),
  };
}

const pad = (value: number): string => String(value).padStart(4, "0");

/** A deterministic stream of small integers for family `n`, so the seed is the same on every run. */
function variation(n: number): (bound: number) => number {
  let state = (n * 2654435761) >>> 0;
  return (bound) => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return (state >>> 8) % bound;
  };
}

/** The family the design doc traces. */
function tracedFamily(): FamilyRecord {
  return {
    familyId: "f-7",
    externalId: "fam-19",
    description: "Developmental delay in the child. Parents unaffected.",
    members: [
      {
        participantId: "p-71",
        externalId: "inst-0042",
        sex: Sex.FEMALE,
        affected: AffectedStatus.AFFECTED,
        fatherParticipantId: "p-73",
        motherParticipantId: "p-72",
        phenotypeTermsPresent: ["HP:0001263"],
        phenotypeTermsAbsent: ["HP:0001250"],
        ageOfOnset: "Infantile onset",
        notes: "Hypotonia from birth.",
        samples: [
          { sampleId: "s-711", sequencingType: "exome" },
          { sampleId: "s-712", sequencingType: "genome" },
        ],
      },
      {
        participantId: "p-72",
        externalId: "inst-0043",
        sex: Sex.FEMALE,
        affected: AffectedStatus.UNAFFECTED,
        samples: [{ sampleId: "s-721", sequencingType: "genome" }],
      },
      {
        participantId: "p-73",
        externalId: "inst-0044",
        sex: Sex.MALE,
        affected: AffectedStatus.UNAFFECTED,
      },
    ],
  };
}

function secondTracedFamily(): FamilyRecord {
  return {
    familyId: "f-8",
    externalId: "fam-20",
    description: "",
    members: [
      {
        participantId: "p-81",
        externalId: "inst-0051",
        sex: Sex.MALE,
        affected: AffectedStatus.AFFECTED,
        samples: [{ sampleId: "s-811", sequencingType: "genome" }],
      },
    ],
  };
}

/** A family whose one member's terms the release marks obsolete, or does not know. */
function familyOfUnusualTerms(): FamilyRecord {
  return {
    familyId: "f-14",
    externalId: "fam-26",
    description: "Terms recorded against an older release of the ontology.",
    members: [
      {
        participantId: "p-141",
        externalId: "inst-0084",
        sex: Sex.UNKNOWN,
        affected: AffectedStatus.AFFECTED,
        phenotypeTermsPresent: ["HP:9000001", "HP:9000002", UNKNOWN_TERM],
        phenotypeTermsAbsent: ["HP:0000365"],
        samples: [{ sampleId: "s-1411", sequencingType: "genome" }],
      },
    ],
  };
}

/** A family of twelve, most of them never sequenced. Its members' names lie past the generated
 *  families' range. */
function largeFamily(): FamilyRecord {
  const members: MemberInit[] = [];
  for (let k = 1; k <= 12; k++) {
    const child = k > 4;
    members.push({
      participantId: `p-15-${k}`,
      externalId: `inst-${pad(9000 + k)}`,
      sex: k % 2 === 0 ? Sex.FEMALE : Sex.MALE,
      affected:
        k % 3 === 0
          ? AffectedStatus.AFFECTED
          : k % 5 === 0
            ? AffectedStatus.UNKNOWN
            : AffectedStatus.UNAFFECTED,
      fatherParticipantId: child ? "p-15-1" : undefined,
      motherParticipantId: child ? "p-15-2" : undefined,
      phenotypeTermsPresent: k % 3 === 0 ? ["HP:0000365"] : [],
      samples:
        k % 4 === 1
          ? [{ sampleId: `s-15-${k}`, sequencingType: "genome" }]
          : [],
    });
  }
  return {
    familyId: "f-15",
    externalId: "fam-27",
    description:
      "Hearing impairment in several siblings. Only part of the family was sequenced.",
    members,
  };
}

/** A family that a clinic named at length. */
function familyOfLongNames(): FamilyRecord {
  return {
    familyId: "f-16",
    externalId:
      "neurodevelopmental-study-site-04-referral-batch-2025-11-family-0028",
    description: "",
    members: [
      {
        participantId: "p-161",
        externalId:
          "neurodevelopmental-study-site-04-referral-batch-2025-11-individual-0061",
        sex: Sex.FEMALE,
        affected: AffectedStatus.AFFECTED,
        phenotypeTermsPresent: ["HP:0001249"],
        samples: [{ sampleId: "s-1611", sequencingType: "exome" }],
      },
    ],
  };
}

function faultyFamily(): FamilyRecord {
  return {
    familyId: FAULTY_FAMILY_ID,
    externalId: "fam-25",
    description: "",
    members: [
      {
        participantId: "p-131",
        externalId: "inst-0078",
        sex: Sex.MALE,
        affected: AffectedStatus.AFFECTED,
        samples: [{ sampleId: "s-1311", sequencingType: "genome" }],
      },
    ],
    fault:
      `member 'p-131' of family '${FAULTY_FAMILY_ID}': a phenotype term recorded as present is no ` +
      "ontology id of the form HP:0001263, of at most 32 characters",
  };
}

const AUTHORED: readonly FamilyRecord[] = [
  tracedFamily(),
  secondTracedFamily(),
  faultyFamily(),
  familyOfUnusualTerms(),
  largeFamily(),
  familyOfLongNames(),
];

/** A genome trio: an affected son and his unaffected parents. Repeat calls were made for the son
 *  alone. */
function trioFamily(): SeededFamily {
  const members: MemberInit[] = [
    {
      participantId: "pt-1001",
      externalId: "FAM-0417-01",
      sex: Sex.MALE,
      affected: AffectedStatus.AFFECTED,
      fatherParticipantId: "pt-1003",
      motherParticipantId: "pt-1002",
      ageOfOnset: "Infantile onset",
      notes: "Small head size noted during infancy.",
      phenotypeTermsPresent: [
        "HP:0001250",
        "HP:0001263",
        "HP:0001290",
        "HP:0000252",
        "HP:0000407",
        "HP:0011968",
        "HP:0002019",
        "HP:0001344",
      ],
      phenotypeTermsAbsent: ["HP:0001999", "HP:0012443", "HP:0001626"],
      samples: [{ sampleId: "S-0417-01", sequencingType: "genome" }],
    },
    {
      participantId: "pt-1002",
      externalId: "FAM-0417-02",
      sex: Sex.FEMALE,
      affected: AffectedStatus.UNAFFECTED,
      samples: [{ sampleId: "S-0417-02", sequencingType: "genome" }],
    },
    {
      participantId: "pt-1003",
      externalId: "FAM-0417-03",
      sex: Sex.MALE,
      affected: AffectedStatus.UNAFFECTED,
      samples: [{ sampleId: "S-0417-03", sequencingType: "genome" }],
    },
  ];
  const sampleIds = sampleIdsOf(members);
  return {
    familyId: "fam-0417",
    externalId: "FAM-0417",
    description:
      "Seizures and hearing impairment in the child. Parents unaffected.",
    members,
    fileSets: [
      ...perSample(FileSetKind.ALIGNED_READS, sampleIds),
      ...perSample(FileSetKind.GENOME_VCF, sampleIds),
      { kind: FileSetKind.STRUCTURAL_VARIANT_CALLS, sampleIds },
      { kind: FileSetKind.COPY_NUMBER_CALLS, sampleIds },
      ...perSample(FileSetKind.SHORT_TANDEM_REPEAT_CALLS, ["S-0417-01"]),
      { kind: FileSetKind.ANNOTATION_TABLES, sampleIds },
    ],
  };
}

/** A genome quad: an affected brother and sister and their unaffected parents. Repeat calls were
 *  made for the two children alone. The registry records some terms as present for one member and
 *  as absent for another: one for each child that the other was found not to have, and one for the
 *  mother, with her age of onset, that neither child has. */
function quadFamily(): SeededFamily {
  const members: MemberInit[] = [
    {
      participantId: "pt-2001",
      externalId: "FAM-0522-01",
      sex: Sex.MALE,
      affected: AffectedStatus.AFFECTED,
      fatherParticipantId: "pt-2003",
      motherParticipantId: "pt-2002",
      ageOfOnset: "Childhood onset",
      notes: "Seizures in this child only.",
      phenotypeTermsPresent: [
        "HP:0001251",
        "HP:0002376",
        "HP:0001260",
        "HP:0000639",
        "HP:0002123",
        "HP:0000505",
      ],
      phenotypeTermsAbsent: ["HP:0000407", "HP:0001744", "HP:0001324"],
      samples: [{ sampleId: "S-0522-01", sequencingType: "genome" }],
    },
    {
      participantId: "pt-2002",
      externalId: "FAM-0522-02",
      sex: Sex.FEMALE,
      affected: AffectedStatus.UNAFFECTED,
      ageOfOnset: "Adult onset",
      notes: "Hearing impairment from her thirties.",
      phenotypeTermsPresent: ["HP:0000407"],
      samples: [{ sampleId: "S-0522-02", sequencingType: "genome" }],
    },
    {
      participantId: "pt-2003",
      externalId: "FAM-0522-03",
      sex: Sex.MALE,
      affected: AffectedStatus.UNAFFECTED,
      samples: [{ sampleId: "S-0522-03", sequencingType: "genome" }],
    },
    {
      participantId: "pt-2004",
      externalId: "FAM-0522-04",
      sex: Sex.FEMALE,
      affected: AffectedStatus.AFFECTED,
      fatherParticipantId: "pt-2003",
      motherParticipantId: "pt-2002",
      ageOfOnset: "Infantile onset",
      notes: "No seizures in this child.",
      phenotypeTermsPresent: [
        "HP:0001251",
        "HP:0002376",
        "HP:0001260",
        "HP:0000639",
        "HP:0001347",
        "HP:0001324",
      ],
      phenotypeTermsAbsent: ["HP:0001250", "HP:0000407", "HP:0000505"],
      samples: [{ sampleId: "S-0522-04", sequencingType: "genome" }],
    },
  ];
  const sampleIds = sampleIdsOf(members);
  return {
    familyId: "fam-0522",
    externalId: "FAM-0522",
    description:
      "Ataxia and loss of skills in both children. Parents unaffected.",
    members,
    fileSets: [
      ...perSample(FileSetKind.ALIGNED_READS, sampleIds),
      ...perSample(FileSetKind.GENOME_VCF, sampleIds),
      { kind: FileSetKind.STRUCTURAL_VARIANT_CALLS, sampleIds },
      { kind: FileSetKind.COPY_NUMBER_CALLS, sampleIds },
      ...perSample(FileSetKind.SHORT_TANDEM_REPEAT_CALLS, [
        "S-0522-01",
        "S-0522-04",
      ]),
      { kind: FileSetKind.ANNOTATION_TABLES, sampleIds },
    ],
  };
}

/** A singleton exome: an affected woman whose parents are in the pedigree and were never
 *  sequenced, with a short record and one obsolete term. */
function singletonFamily(): SeededFamily {
  return {
    familyId: "fam-0603",
    externalId: "FAM-0603",
    description:
      "Joint hypermobility in one adult. Her parents were not sequenced.",
    members: [
      {
        participantId: "pt-3001",
        externalId: "FAM-0603-01",
        sex: Sex.FEMALE,
        affected: AffectedStatus.AFFECTED,
        fatherParticipantId: "pt-3003",
        motherParticipantId: "pt-3002",
        ageOfOnset: "Childhood onset",
        notes: "Muscle strength was not formally tested. Bruises easily.",
        phenotypeTermsPresent: [
          "HP:0002761",
          "HP:0005692",
          "HP:0003326",
          "HP:0003701",
          "HP:0012378",
        ],
        phenotypeTermsAbsent: ["HP:0002650", "HP:0003236"],
        samples: [{ sampleId: "S-0603-01", sequencingType: "exome" }],
      },
      {
        participantId: "pt-3002",
        externalId: "FAM-0603-02",
        sex: Sex.FEMALE,
        affected: AffectedStatus.UNKNOWN,
        notes: "Not examined.",
      },
      {
        participantId: "pt-3003",
        externalId: "FAM-0603-03",
        sex: Sex.MALE,
        affected: AffectedStatus.UNAFFECTED,
        notes: "No joint problems reported.",
      },
    ],
    fileSets: [
      { kind: FileSetKind.ALIGNED_READS, sampleIds: ["S-0603-01"] },
      { kind: FileSetKind.GENOME_VCF, sampleIds: ["S-0603-01"] },
      { kind: FileSetKind.COPY_NUMBER_CALLS, sampleIds: ["S-0603-01"] },
      { kind: FileSetKind.ANNOTATION_TABLES, sampleIds: ["S-0603-01"] },
    ],
  };
}

/** A singleton genome whose record holds free text and no phenotype term: an affected man whose
 *  phenotype is in his notes alone. */
function freeTextFamily(): SeededFamily {
  return throughPipeline({
    familyId: "fam-0932",
    externalId: "FAM-0932",
    description:
      "Hearing loss and poor night vision in one adult. His parents are not in the registry.",
    members: [
      {
        participantId: "pt-7001",
        externalId: "FAM-0932-01",
        sex: Sex.MALE,
        affected: AffectedStatus.AFFECTED,
        ageOfOnset: "Young adult onset",
        notes:
          "Hearing loss in both ears since his twenties. Poor night vision since school age. Kidney cysts on ultrasound. No seizures.",
        samples: [{ sampleId: "S-0932-01", sequencingType: "genome" }],
      },
    ],
  });
}

/** Four generations with a dominant eye disease: seventeen members, of whom nine were
 *  sequenced, three married in, and three are of unknown status. */
function fourGenerationFamily(): SeededFamily {
  const eye = {
    phenotypeTermsPresent: ["HP:0000518", "HP:0000545"],
    phenotypeTermsAbsent: ["HP:0000365"],
  };
  const member = (
    number: number,
    sex: Sex,
    affected: AffectedStatus,
    more: Partial<MemberInit> = {},
  ): MemberInit => ({
    participantId: `pt-40${String(number).padStart(2, "0")}`,
    externalId: `FAM-0788-${String(number).padStart(2, "0")}`,
    sex,
    affected,
    ...more,
  });
  const childOf = (father: number, mother: number): Partial<MemberInit> => ({
    fatherParticipantId: `pt-40${String(father).padStart(2, "0")}`,
    motherParticipantId: `pt-40${String(mother).padStart(2, "0")}`,
  });
  const sequenced = (number: number, type: string): Partial<MemberInit> => ({
    samples: [
      {
        sampleId: `S-0788-${String(number).padStart(2, "0")}`,
        sequencingType: type,
      },
    ],
  });
  const { AFFECTED, UNAFFECTED, UNKNOWN } = AffectedStatus;
  const members: MemberInit[] = [
    member(1, Sex.MALE, AFFECTED, {
      ...eye,
      phenotypeTermsPresent: ["HP:0000518", "HP:0000545", "HP:0000505"],
      ageOfOnset: "Late onset",
      notes: "Recorded from an older letter.",
    }),
    member(2, Sex.FEMALE, UNAFFECTED),
    member(3, Sex.FEMALE, AFFECTED, {
      ...childOf(1, 2),
      ...eye,
      phenotypeTermsPresent: ["HP:0000518", "HP:0000545", "HP:0000639"],
      ageOfOnset: "Middle age onset",
      ...sequenced(3, "genome"),
    }),
    member(4, Sex.MALE, UNAFFECTED),
    member(5, Sex.MALE, UNAFFECTED, childOf(1, 2)),
    member(6, Sex.MALE, AFFECTED, {
      ...childOf(1, 2),
      ...eye,
      ageOfOnset: "Middle age onset",
      ...sequenced(6, "exome"),
    }),
    member(7, Sex.FEMALE, UNAFFECTED, sequenced(7, "genome")),
    member(8, Sex.FEMALE, AFFECTED, {
      ...childOf(4, 3),
      ...eye,
      ageOfOnset: "Young adult onset",
      notes: "Vision corrected with glasses.",
      ...sequenced(8, "genome"),
    }),
    member(9, Sex.MALE, UNAFFECTED, {
      ...childOf(4, 3),
      phenotypeTermsAbsent: ["HP:0000518"],
      notes: "No cataract on examination.",
      ...sequenced(9, "genome"),
    }),
    member(10, Sex.MALE, UNAFFECTED, sequenced(10, "genome")),
    member(11, Sex.MALE, AFFECTED, {
      ...childOf(6, 7),
      ...eye,
      ageOfOnset: "Young adult onset",
      ...sequenced(11, "genome"),
    }),
    member(12, Sex.FEMALE, UNKNOWN, {
      ...childOf(6, 7),
      notes: "Never examined.",
    }),
    member(13, Sex.UNKNOWN, UNKNOWN, childOf(6, 7)),
    member(14, Sex.FEMALE, AFFECTED, {
      ...childOf(10, 8),
      phenotypeTermsPresent: ["HP:0000518"],
      phenotypeTermsAbsent: ["HP:0000545"],
      ageOfOnset: "Childhood onset",
      ...sequenced(14, "genome"),
    }),
    member(15, Sex.MALE, UNAFFECTED, {
      ...childOf(10, 8),
      phenotypeTermsAbsent: ["HP:0000518"],
      ...sequenced(15, "genome"),
    }),
    member(16, Sex.FEMALE, UNKNOWN, {
      ...childOf(10, 8),
      notes: "Not yet examined.",
    }),
    member(17, Sex.FEMALE, UNAFFECTED, childOf(1, 2)),
  ];
  return throughPipeline({
    familyId: "fam-0788",
    externalId: "FAM-0788",
    description:
      "Cataract and myopia in four generations. Only part of the family was sequenced.",
    members,
  });
}

/** The largest family the contract admits: sixty-four members over four generations, a third of
 *  them sequenced, the first recorded with as many terms as a member may have. */
function largestFamily(): SeededFamily {
  const members: MemberInit[] = [];
  const add = (
    parents: { father: string; mother: string } | null,
    sex: Sex,
  ): string => {
    const number = members.length + 1;
    const participantId = `pt-5${String(number).padStart(3, "0")}`;
    members.push({
      participantId,
      externalId: `FAM-0964-${String(number).padStart(2, "0")}`,
      sex,
      affected:
        number % 5 === 1
          ? AffectedStatus.AFFECTED
          : number % 11 === 0
            ? AffectedStatus.UNKNOWN
            : AffectedStatus.UNAFFECTED,
      fatherParticipantId: parents?.father,
      motherParticipantId: parents?.mother,
      phenotypeTermsPresent:
        number === 1
          ? Array.from({ length: MOST_TERMS }, (_, k) => inventedTermId(k + 1))
          : number % 5 === 1
            ? ["HP:0000365"]
            : [],
      samples:
        number % 3 === 1
          ? [
              {
                sampleId: `S-0964-${String(number).padStart(2, "0")}`,
                sequencingType: number % 2 === 0 ? "exome" : "genome",
              },
            ]
          : [],
    });
    return participantId;
  };
  /** A couple of whom `child` is one, the other married in. */
  const couple = (child: string, childSex: Sex) => {
    const spouse = add(null, childSex === Sex.MALE ? Sex.FEMALE : Sex.MALE);
    return childSex === Sex.MALE
      ? { father: child, mother: spouse }
      : { father: spouse, mother: child };
  };
  const sexOf = (k: number): Sex => (k % 2 === 0 ? Sex.MALE : Sex.FEMALE);
  const founders = {
    father: add(null, Sex.MALE),
    mother: add(null, Sex.FEMALE),
  };
  const second = Array.from({ length: 6 }, (_, k) => ({
    id: add(founders, sexOf(k)),
    sex: sexOf(k),
  }));
  const secondCouples = second.map(({ id, sex }) => couple(id, sex));
  const third = secondCouples.flatMap((parents) =>
    Array.from({ length: 3 }, (_, k) => ({
      id: add(parents, sexOf(k)),
      sex: sexOf(k),
    })),
  );
  // Eight of the third generation have a partner and three children; the rest have neither.
  const thirdCouples = third
    .filter((_, index) => index % 2 === 0)
    .slice(0, 8)
    .map(({ id, sex }) => couple(id, sex));
  for (const parents of thirdCouples) {
    for (let k = 0; k < 3; k++) add(parents, sexOf(k + 1));
  }
  return throughPipeline({
    familyId: "fam-0964",
    externalId: "FAM-0964",
    description:
      "Hearing impairment in several branches of a large family. A third of its members were sequenced.",
    members,
  });
}

/** A man with a child by each of three partners, which no pedigree in rows shows: he would stand
 *  beside all three. He and two of the children have ataxia. */
function threePartnersFamily(): SeededFamily {
  const ataxia = { phenotypeTermsPresent: ["HP:0001251", "HP:0001260"] };
  const member = (
    number: number,
    sex: Sex,
    affected: AffectedStatus,
    more: Partial<MemberInit> = {},
  ): MemberInit => ({
    participantId: `pt-600${number}`,
    externalId: `FAM-0851-0${number}`,
    sex,
    affected,
    ...more,
  });
  const genome = (number: number): MemberInit["samples"] => [
    { sampleId: `S-0851-0${number}`, sequencingType: "genome" },
  ];
  return throughPipeline({
    familyId: "fam-0851",
    externalId: "FAM-0851",
    description:
      "Ataxia in a man and two of his three children, each by a different partner.",
    members: [
      member(1, Sex.MALE, AffectedStatus.AFFECTED, {
        ...ataxia,
        ageOfOnset: "Adult onset",
        samples: genome(1),
      }),
      member(2, Sex.FEMALE, AffectedStatus.UNAFFECTED, { samples: genome(2) }),
      member(3, Sex.FEMALE, AffectedStatus.UNAFFECTED),
      member(4, Sex.FEMALE, AffectedStatus.UNKNOWN),
      member(5, Sex.FEMALE, AffectedStatus.AFFECTED, {
        ...ataxia,
        fatherParticipantId: "pt-6001",
        motherParticipantId: "pt-6002",
        ageOfOnset: "Juvenile onset",
        samples: genome(5),
      }),
      member(6, Sex.MALE, AffectedStatus.AFFECTED, {
        phenotypeTermsPresent: ["HP:0001251"],
        phenotypeTermsAbsent: ["HP:0001260"],
        fatherParticipantId: "pt-6001",
        motherParticipantId: "pt-6003",
        ageOfOnset: "Adult onset",
        samples: genome(6),
      }),
      member(7, Sex.MALE, AffectedStatus.UNAFFECTED, {
        fatherParticipantId: "pt-6001",
        motherParticipantId: "pt-6004",
      }),
    ],
  });
}

/** The families the widget browser's examples of a case analysis are about. */
const CASE_FAMILIES: readonly SeededFamily[] = [
  trioFamily(),
  quadFamily(),
  singletonFamily(),
  freeTextFamily(),
  fourGenerationFamily(),
  largestFamily(),
  threePartnersFamily(),
];

/** Family `n` of the generated ones: a singleton, a duo, a trio or a quad, by `n`. */
function generatedFamily(n: number): FamilyRecord {
  const next = variation(n);
  const childCount = [1, 1, 1, 2][next(4)];
  const parents = [0, 1, 2, 2][next(4)];
  const participant = (k: number): string => `p-${n}${k}`;
  const motherId = parents >= 1 ? participant(childCount + 1) : undefined;
  const fatherId = parents >= 2 ? participant(childCount + 2) : undefined;
  const sequenced = (k: number, always: boolean): MemberInit["samples"] => {
    const kind = always ? next(3) : next(4);
    if (kind === 3) return [];
    const types = [["genome"], ["exome"], ["exome", "genome"]][kind];
    return types.map((sequencingType, j) => ({
      sampleId: `s-${n}${k}${j + 1}`,
      sequencingType,
    }));
  };
  const members: MemberInit[] = [];
  for (let k = 1; k <= childCount; k++) {
    const affected = k === 1 || next(3) === 0;
    const terms = affected
      ? PRESENT_TERMS.filter(() => next(4) === 0).slice(0, 4)
      : [];
    members.push({
      participantId: participant(k),
      externalId: `inst-${pad(n * 6 + k - 1)}`,
      sex: next(12) === 0 ? Sex.UNKNOWN : [Sex.FEMALE, Sex.MALE][next(2)],
      affected: affected ? AffectedStatus.AFFECTED : AffectedStatus.UNAFFECTED,
      fatherParticipantId: fatherId,
      motherParticipantId: motherId,
      phenotypeTermsPresent: terms,
      phenotypeTermsAbsent:
        affected && next(3) === 0 && !terms.includes("HP:0001250")
          ? ["HP:0001250"]
          : [],
      ageOfOnset: affected ? ONSETS[next(ONSETS.length)] : "",
      samples: sequenced(k, true),
    });
  }
  if (motherId !== undefined) {
    members.push({
      participantId: motherId,
      externalId: `inst-${pad(n * 6 + childCount)}`,
      sex: Sex.FEMALE,
      affected:
        next(9) === 0 ? AffectedStatus.AFFECTED : AffectedStatus.UNAFFECTED,
      samples: sequenced(childCount + 1, false),
    });
  }
  if (fatherId !== undefined) {
    members.push({
      participantId: fatherId,
      externalId: `inst-${pad(n * 6 + childCount + 1)}`,
      sex: Sex.MALE,
      affected:
        next(11) === 0 ? AffectedStatus.UNKNOWN : AffectedStatus.UNAFFECTED,
      samples: sequenced(childCount + 2, false),
    });
  }
  return {
    familyId: `f-${n}`,
    externalId: `fam-${n + 12}`,
    description: next(5) === 0 ? "Referred for exome-negative reanalysis." : "",
    members,
  };
}

/** `count` families: the generated ones, each replaced by the authored family of its id where
 *  there is one, and after them the families of the case examples. */
function seededFamilies(count: number): SeededFamily[] {
  const authored = new Map(AUTHORED.map((family) => [family.familyId, family]));
  const families: SeededFamily[] = [];
  for (let n = 1; families.length < count - CASE_FAMILIES.length; n++) {
    families.push(
      throughPipeline(authored.get(`f-${n}`) ?? generatedFamily(n)),
    );
  }
  return [...families, ...CASE_FAMILIES];
}

/** The family's row in a listing, read off its description. */
function listed(family: SeededFamily): ListedFamily {
  return create(ListedFamilySchema, {
    familyId: family.familyId,
    externalId: family.externalId,
    members: family.members.map((member) => ({
      participantId: member.participantId,
      externalId: member.externalId,
      sex: member.sex,
      affected: member.affected,
      fatherParticipantId: member.fatherParticipantId,
      motherParticipantId: member.motherParticipantId,
      sequencingTypes: [
        ...new Set(
          (member.samples ?? []).map((sample) => sample.sequencingType ?? ""),
        ),
      ].sort(),
    })),
  });
}

const DATASETS: ReadonlyMap<string, readonly SeededFamily[]> = new Map([
  [FIXTURE_PROJECT, seededFamilies(FIXTURE_FAMILY_COUNT)],
  [SECOND_FIXTURE_PROJECT, []],
]);

/** The seeded registry, answered as the sample metadata service answers its two web rpcs. */
export class FixtureProjectFamilies implements ProjectFamiliesPort {
  constructor(
    private readonly datasets: ReadonlyMap<
      string,
      readonly SeededFamily[]
    > = DATASETS,
  ) {}

  async listProjectFamilies(
    projectId: string,
  ): Promise<ListProjectFamiliesResponse> {
    return create(ListProjectFamiliesResponseSchema, {
      families: this.dataset(projectId).map(listed),
    });
  }

  async describeProjectFamily(
    projectId: string,
    familyId: string,
  ): Promise<DescribeProjectFamilyResponse> {
    const family = this.dataset(projectId).find(
      (candidate) => candidate.familyId === familyId,
    );
    if (family === undefined) {
      throw new ResourceNotFoundError(
        `the dataset of ${projectId} holds no family ${familyId}`,
      );
    }
    if (family.fault !== undefined) throw new RegistryFaultError(family.fault);
    return create(DescribeProjectFamilyResponseSchema, {
      familyId: family.familyId,
      externalId: family.externalId,
      description: family.description,
      members: family.members.map(withLabels),
      phenotypeOntologyRelease: FIXTURE_ONTOLOGY_RELEASE,
      fileSets: family.fileSets,
    });
  }

  private dataset(projectId: string): readonly SeededFamily[] {
    const dataset = this.datasets.get(projectId);
    if (dataset === undefined) {
      throw new ResourceNotFoundError(
        `the fixture registry holds no dataset for ${projectId}`,
      );
    }
    return dataset;
  }
}
