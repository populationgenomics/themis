import type { UserIdentity } from "../../identity";
import type {
  AnalysisPorts,
  AuthServicePorts,
  LiteraturePort,
  ProjectFamiliesPort,
  ReadsPort,
  ReferenceGenomePort,
  SplicePort,
} from "../../ports";
import { FIXTURE_PROJECT, FixtureAccess } from "./access";
import { FixtureDataPlane } from "./data-plane";
import { DEV_USER_EMAIL, DevUserIdentity } from "./identity";
import { FixtureLiterature } from "./literature";
import {
  FixtureReads,
  FixtureReferenceGenome,
  seedReadsStore,
  seedReferenceAlleles,
} from "./reads";
import { FixtureProjectFamilies } from "./sample-metadata";
import { FixtureSplice } from "./splice";
import { FixtureWorkspace } from "./workspace";

/** A FRESH in-memory data plane, the workspace repositories its scripted runs wrote, and document
 *  seeding into the fixture's Project. The runtime composition root (`../index.ts`) memoizes one
 *  set so a POST that creates an analysis and the following polls share the same in-memory state. */
export function createAnalysisPorts(): AnalysisPorts {
  const workspace = new FixtureWorkspace();
  const dataPlane = new FixtureDataPlane(workspace);
  return {
    dataPlane,
    workspace,
    documents: {
      projectId: FIXTURE_PROJECT,
      seedDocument: (projectId, prompt, files, familyId) =>
        dataPlane.seedDocument(projectId, prompt, files, familyId),
    },
  };
}

/** The fixture's seeded access answers. */
export function createAccess(): AuthServicePorts {
  return new FixtureAccess();
}

/** Offline every request is the dev user, so the dev user is the caller the ping's path admits. */
export function pingAccount(): string {
  return DEV_USER_EMAIL;
}

/** The seeded offline literature corpus. */
export function createLiterature(): LiteraturePort {
  return new FixtureLiterature();
}

/** The seeded offline sample registry. */
export function createProjectFamilies(): ProjectFamiliesPort {
  return new FixtureProjectFamilies();
}

/** The seeded offline reads of the seeded registry's samples. */
export function createReads(): ReadsPort {
  return new FixtureReads(createProjectFamilies(), seedReadsStore());
}

/** The fixture's invented genome. */
export function createReferenceGenome(): ReferenceGenomePort {
  return new FixtureReferenceGenome(seedReferenceAlleles());
}

/** The offline SpliceAI2, which answers a handful of variants with invented scores. */
export function createSplice(): SplicePort {
  return new FixtureSplice();
}

/** The offline identity: every request is the seed dev user, no credential. */
export function createIdentity(): UserIdentity {
  return new DevUserIdentity();
}
