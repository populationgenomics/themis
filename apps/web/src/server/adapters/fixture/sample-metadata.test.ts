import { describe, expect, test } from "bun:test";
import { layoutPedigree } from "@/components/widgets/case-overview/pedigree-layout";
import { layoutFaults } from "@/components/widgets/case-overview/pedigree-layout.test-support";
import { FileSetKind, type ListedFamily } from "@/models/sample-metadata";
import { isRegistryFaultError, isResourceNotFoundError } from "../../errors";
import type { ProjectFamiliesPort } from "../../ports";
import { FIXTURE_PROJECT, SECOND_FIXTURE_PROJECT } from "./access";
import {
  FAULTY_FAMILY_ID,
  FIXTURE_FAMILY_COUNT,
  FIXTURE_ONTOLOGY_RELEASE,
  FixtureProjectFamilies,
} from "./sample-metadata";

// The offline registry answers as the sample metadata service does, so what it seeds has to keep the
// rules of the service's contract (schema/proto/themis/rpc/sample_metadata.proto): the page is
// developed against it, and a seed the service could never answer would hide a fault in the page.

/** A request that never goes away: these reads are not about cancellation. */
const NEVER = new AbortController().signal;

const registry: ProjectFamiliesPort = new FixtureProjectFamilies();

async function listed(
  projectId: string = FIXTURE_PROJECT,
): Promise<ListedFamily[]> {
  return (await registry.listProjectFamilies(projectId, NEVER)).families;
}

async function thrown(promise: Promise<unknown>): Promise<unknown> {
  return promise.then(
    () => {
      throw new Error("expected a failure");
    },
    (error: unknown) => error,
  );
}

describe("the seeded listing", () => {
  test("holds enough families to scroll and filter through", async () => {
    expect(await listed()).toHaveLength(FIXTURE_FAMILY_COUNT);
  });

  test("names every family and every member once, by a registry id and an external id", async () => {
    const families = await listed();
    const members = families.flatMap((family) => family.members);
    const once = (values: string[]): boolean =>
      new Set(values).size === values.length && !values.includes("");
    expect(once(families.map((family) => family.familyId))).toBe(true);
    expect(once(families.map((family) => family.externalId))).toBe(true);
    expect(once(members.map((member) => member.participantId))).toBe(true);
    expect(once(members.map((member) => member.externalId))).toBe(true);
  });

  test("keeps the contract's rules for a family and its members", async () => {
    for (const family of await listed()) {
      expect(family.familyId).toMatch(/^[A-Za-z0-9_-]{1,64}$/);
      expect(family.members.length).toBeLessThanOrEqual(64);
      const ids = new Set(family.members.map((member) => member.participantId));
      for (const member of family.members) {
        // A parent is named only where they are a member of the family.
        for (const parent of [
          member.fatherParticipantId,
          member.motherParticipantId,
        ]) {
          if (parent !== undefined) expect(ids.has(parent)).toBe(true);
        }
        expect(member.sequencingTypes).toEqual(
          [...new Set(member.sequencingTypes)].sort(),
        );
        for (const sequencingType of member.sequencingTypes) {
          expect(sequencingType).toMatch(/^[a-z][a-z0-9_-]{0,31}$/);
        }
      }
    }
  });

  test("is empty for the Project whose dataset holds no family", async () => {
    expect(await listed(SECOND_FIXTURE_PROJECT)).toEqual([]);
  });

  test("is not-found for a Project the registry holds no dataset for", async () => {
    const error = await thrown(
      registry.listProjectFamilies("no-such-dataset", NEVER),
    );
    expect(isResourceNotFoundError(error)).toBe(true);
  });
});

describe("a seeded clinical record", () => {
  test("describes the members its family is listed with", async () => {
    for (const family of (await listed()).slice(0, 40)) {
      if (family.familyId === FAULTY_FAMILY_ID) continue;
      const record = await registry.describeProjectFamily(
        FIXTURE_PROJECT,
        family.familyId,
        NEVER,
      );
      expect(record.externalId).toBe(family.externalId);
      expect(record.members.map((member) => member.externalId)).toEqual(
        family.members.map((member) => member.externalId),
      );
      expect(record.phenotypeOntologyRelease).toBe(FIXTURE_ONTOLOGY_RELEASE);
    }
  });

  test("carries what the release says of each recorded term, each id once", async () => {
    const record = await registry.describeProjectFamily(
      FIXTURE_PROJECT,
      "f-14",
      NEVER,
    );
    const [member] = record.members;
    const recorded = [
      ...member.phenotypeTermsPresent,
      ...member.phenotypeTermsAbsent,
    ];
    expect(member.phenotypeTermLabels.map((entry) => entry.termId)).toEqual(
      recorded,
    );
    const said = Object.fromEntries(
      member.phenotypeTermLabels.map((entry) => [entry.termId, entry]),
    );
    // An obsolete term with its replacement, one without, and an id the release does not know.
    expect(said["HP:9000001"].obsolete).toBe(true);
    expect(said["HP:9000001"].replacedByTermId).toBe("HP:0001250");
    expect(said["HP:9000002"].obsolete).toBe(true);
    expect(said["HP:9000002"].replacedByTermId).toBeUndefined();
    expect(said["HP:9999999"].label).toBe("");
  });

  test("states file sets that keep the contract's rules, each made from the family's own samples", async () => {
    const perSample = new Set([
      FileSetKind.ALIGNED_READS,
      FileSetKind.GENOME_VCF,
      FileSetKind.SHORT_TANDEM_REPEAT_CALLS,
    ]);
    const families = await listed();
    // The first families, generated and authored, and the last, which the case examples are about.
    for (const family of [...families.slice(0, 40), ...families.slice(-5)]) {
      if (family.familyId === FAULTY_FAMILY_ID) continue;
      const record = await registry.describeProjectFamily(
        FIXTURE_PROJECT,
        family.familyId,
        NEVER,
      );
      const samples = new Set(
        record.members.flatMap((member) =>
          member.samples.map((sample) => sample.sampleId),
        ),
      );
      expect(record.fileSets.length).toBeLessThanOrEqual(128);
      const made = new Set<string>();
      for (const fileSet of record.fileSets) {
        expect(fileSet.kind).not.toBe(FileSetKind.UNSPECIFIED);
        expect(fileSet.sampleIds.length).toBeGreaterThan(0);
        expect(new Set(fileSet.sampleIds).size).toBe(fileSet.sampleIds.length);
        for (const sampleId of fileSet.sampleIds) {
          expect(samples.has(sampleId)).toBe(true);
        }
        if (!perSample.has(fileSet.kind)) continue;
        // A kind made from one sample, which has at most one such set.
        expect(fileSet.sampleIds).toHaveLength(1);
        const key = `${fileSet.kind} ${fileSet.sampleIds[0]}`;
        expect(made.has(key)).toBe(false);
        made.add(key);
      }
    }
  });

  test("lists aligned reads for each sample of the traced family, and none for its member who was never sequenced", async () => {
    const record = await registry.describeProjectFamily(
      FIXTURE_PROJECT,
      "f-7",
      NEVER,
    );
    expect(
      record.fileSets
        .filter((fileSet) => fileSet.kind === FileSetKind.ALIGNED_READS)
        .map((fileSet) => fileSet.sampleIds),
    ).toEqual([["s-711"], ["s-712"], ["s-721"]]);
  });

  test("states repeat calls for the affected child of the trio alone", async () => {
    const record = await registry.describeProjectFamily(
      FIXTURE_PROJECT,
      "fam-0417",
      NEVER,
    );
    expect(
      record.fileSets
        .filter(
          (fileSet) => fileSet.kind === FileSetKind.SHORT_TANDEM_REPEAT_CALLS,
        )
        .map((fileSet) => fileSet.sampleIds),
    ).toEqual([["S-0417-01"]]);
  });

  test("holds a family at the contract's bounds: sixty-four members, one with 128 terms", async () => {
    const record = await registry.describeProjectFamily(
      FIXTURE_PROJECT,
      "fam-0964",
      NEVER,
    );
    expect(record.members).toHaveLength(64);
    expect(
      Math.max(
        ...record.members.map((member) => member.phenotypeTermsPresent.length),
      ),
    ).toBe(128);
  });

  test.each([
    ["fam-0417", 2],
    ["fam-0522", 2],
    ["fam-0603", 2],
    ["fam-0932", 1],
    ["fam-0788", 4],
    ["fam-0964", 4],
    ["f-15", 2],
  ])(
    "of %s can be drawn as a pedigree of its generations, every member in it and no line over another",
    async (familyId, generations) => {
      const record = await registry.describeProjectFamily(
        FIXTURE_PROJECT,
        familyId,
        NEVER,
      );
      const layout = layoutPedigree(record.members);
      if (layout === null) throw new Error("the pedigree does not lay out");
      expect(layout.generations).toBe(generations);
      expect(layout.members).toHaveLength(record.members.length);
      expect(layoutFaults(layout)).toEqual([]);
    },
  );

  test("of the man with children by three partners cannot be drawn as a pedigree", async () => {
    const record = await registry.describeProjectFamily(
      FIXTURE_PROJECT,
      "fam-0851",
      NEVER,
    );
    expect(layoutPedigree(record.members)).toBeNull();
  });

  test("is a fault in the registry for the family seeded with a faulty record, named by its id", async () => {
    const error = await thrown(
      registry.describeProjectFamily(FIXTURE_PROJECT, FAULTY_FAMILY_ID, NEVER),
    );
    expect(isRegistryFaultError(error)).toBe(true);
    expect((error as Error).message).toContain(`'${FAULTY_FAMILY_ID}'`);
    // The family is still listed: the fault is in its clinical record.
    const families = await listed(FIXTURE_PROJECT);
    expect(
      families.filter((family) => family.familyId === FAULTY_FAMILY_ID),
    ).toHaveLength(1);
  });

  test("is not-found for a family the dataset does not hold, and for one of another Project", async () => {
    for (const [projectId, familyId] of [
      [FIXTURE_PROJECT, "f-0"],
      [SECOND_FIXTURE_PROJECT, "f-7"],
      ["no-such-dataset", "f-7"],
    ]) {
      const error = await thrown(
        registry.describeProjectFamily(projectId, familyId, NEVER),
      );
      expect(isResourceNotFoundError(error)).toBe(true);
    }
  });
});
