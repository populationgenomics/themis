import { create, type MessageInitShape } from "@bufbuild/protobuf";
import {
  AffectedStatus,
  type DescribeProjectFamilyResponse,
  DescribeProjectFamilyResponseSchema,
  type ListedFamily,
  ListedFamilySchema,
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
// traced family `f-7` is seeded as it is drawn there.

// The init shape of each message, less the already-built-message form the init type also admits.
type MemberInit = Extract<
  MessageInitShape<typeof MemberSchema>,
  { $typeName?: undefined }
>;
type LabelInit = Extract<
  MessageInitShape<typeof PhenotypeTermLabelSchema>,
  { $typeName?: undefined }
>;

/** The release the fixture's labels stand for. */
export const FIXTURE_ONTOLOGY_RELEASE = "2026-09-01";

/** How many families the first fixture Project holds. */
export const FIXTURE_FAMILY_COUNT = 1204;

/** A family whose clinical record breaks a rule of the contract, so describing it is a fault. */
export const FAULTY_FAMILY_ID = "f-13";

/** Terms of the ontology, by id. The last two ids are the fixture's own and name no real term. */
const LABELS: Readonly<Record<string, LabelInit>> = {
  "HP:0001263": { label: "Global developmental delay" },
  "HP:0001250": { label: "Seizure" },
  "HP:0001252": { label: "Hypotonia" },
  "HP:0000252": { label: "Microcephaly" },
  "HP:0001249": { label: "Intellectual disability" },
  "HP:0000365": { label: "Hearing impairment" },
  "HP:0002650": { label: "Scoliosis" },
  "HP:0000518": { label: "Cataract" },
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
  /** Set for a family whose record is at fault: what the service would say of it. */
  fault?: string;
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
function tracedFamily(): SeededFamily {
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

function secondTracedFamily(): SeededFamily {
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
function familyOfUnusualTerms(): SeededFamily {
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
function largeFamily(): SeededFamily {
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
function familyOfLongNames(): SeededFamily {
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

function faultyFamily(): SeededFamily {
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

const AUTHORED: readonly SeededFamily[] = [
  tracedFamily(),
  secondTracedFamily(),
  faultyFamily(),
  familyOfUnusualTerms(),
  largeFamily(),
  familyOfLongNames(),
];

/** Family `n` of the generated ones: a singleton, a duo, a trio or a quad, by `n`. */
function generatedFamily(n: number): SeededFamily {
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

function seededFamilies(count: number): SeededFamily[] {
  const authored = new Map(AUTHORED.map((family) => [family.familyId, family]));
  const families: SeededFamily[] = [];
  for (let n = 1; families.length < count; n++) {
    families.push(authored.get(`f-${n}`) ?? generatedFamily(n));
  }
  return families;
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
