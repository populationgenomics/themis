import { describe, expect, test } from "bun:test";
import type { ListedFamily } from "@/models/sample-metadata";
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
