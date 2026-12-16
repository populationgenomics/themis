/**
 * The harness's writes to the session's provenance document, whose address and shape
 * `@themis/session-storage/provenance` defines for the harness and the web tier
 * (docs/design/agent-runtime.md §"A run reads the definition of the image it runs in").
 *
 * Each harness records, when it opens a session, the commit of its image and a digest of each
 * skill's directory, unless the last record already states the same build.
 */

import type { Context } from "@earendil-works/chord/context";
import { defineDoc, type Harness } from "@earendil-works/pi-durable";
import {
  type BuildRecord,
  initialProvenance,
  PROVENANCE_DOCUMENT,
  type ProvenanceState,
} from "@themis/session-storage/provenance";
import type { Skill } from "./agent/skills";

/** What a harness was built from. */
export type Build = {
  /** The commit that the job's image was built from. */
  readonly imageCommit: string;
  /** The version of Pi Durable that the harness was built against. */
  readonly piVersion: string;
  readonly skills: readonly Skill[];
};

const ProvenanceDoc = defineDoc<ProvenanceState>({
  ...PROVENANCE_DOCUMENT,
  initial: initialProvenance,
  checkpointWhen: () => false,
});

function sameBuild(
  record: Readonly<BuildRecord>,
  skills: BuildRecord["skills"],
  build: Build,
): boolean {
  return (
    record.imageCommit === build.imageCommit &&
    record.piVersion === build.piVersion &&
    record.skills.length === skills.length &&
    record.skills.every(
      (skill, index) =>
        skill.name === skills[index]?.name &&
        skill.digest === skills[index]?.digest,
    )
  );
}

/** Append `build` to the session's record, as of `now`, unless the last record states it. */
export async function recordBuild(
  harness: Harness,
  build: Build,
  now: number,
  context: Context,
): Promise<void> {
  const skills = [...build.skills]
    .sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0))
    .map(({ name, digest }) => ({ name, digest }));
  const stored = await harness.snapshot(ProvenanceDoc, context);
  const last = stored?.builds.at(-1);
  if (last !== undefined && sameBuild(last, skills, build)) return;
  await harness.commit(async (tx) => {
    (await tx.doc(ProvenanceDoc)).builds.push({
      since: now,
      imageCommit: build.imageCommit,
      piVersion: build.piVersion,
      skills,
    });
  }, context);
}
