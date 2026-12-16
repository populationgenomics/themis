/**
 * What a harness writes into session storage about the build it runs as, for the web tier to read:
 * the document that records each build of the job's image that opened the session
 * (docs/design/agent-runtime.md, "A run reads the definition of the image it runs in").
 *
 * A changed skill body changes no prompt text, so the transcript alone does not show which build
 * wrote an entry. The harness writes the document and the web tier reads it, so its address and
 * shape are defined once, here. This module loads nothing of Pi at run time. The harness passes
 * `PROVENANCE_DOCUMENT` to Pi's `defineDoc` with `initial: initialProvenance` and a
 * `checkpointWhen` of its own choice.
 */

import type { DocumentAddress, JsonObject } from "@earendil-works/pi-durable";
import { MalformedReply } from "./errors";

/** Where the provenance document is stored: one for the session, in the session's scope. */
export const PROVENANCE_DOCUMENT = {
  kind: "themis.provenance",
  version: 1,
  scope: "session",
} as const;

/** The address of the session's provenance document. */
export const PROVENANCE_ADDRESS: DocumentAddress = {
  kind: PROVENANCE_DOCUMENT.kind,
  scope: { kind: "session" },
};

/** One build of the job's image: what a harness that opened the session was built from. */
export type BuildRecord = {
  /** When a harness of this build first opened the session, in milliseconds since the epoch. */
  since: number;
  /** The commit that the job's image was built from. */
  imageCommit: string;
  /** The version of Pi Durable in the image. */
  piVersion: string;
  /** Each skill of the image with the digest of its directory, in ascending order of name. */
  skills: { name: string; digest: string }[];
};

/**
 * The document's value: a record for each change of build, oldest first. A harness appends one
 * when it opens the session with a build that differs from the last record's, so an entry was
 * written under the last record whose `since` is not after the entry's time.
 */
export type ProvenanceState = { builds: BuildRecord[] };

/** The value of a session that no harness has opened. */
export const initialProvenance = (): ProvenanceState => ({ builds: [] });

function readSkill(
  skill: unknown,
  build: number,
): BuildRecord["skills"][number] {
  if (skill === null || typeof skill !== "object" || Array.isArray(skill)) {
    throw new MalformedReply(`A skill of build ${build} is not an object`);
  }
  const { name, digest } = skill as JsonObject;
  if (typeof name !== "string" || typeof digest !== "string") {
    throw new MalformedReply(
      `A skill of build ${build} lacks a name or a digest`,
    );
  }
  return { name, digest };
}

/**
 * The builds that a stored document value lists. The value was written by a harness, so it is
 * checked: a value of another shape throws `MalformedReply`.
 */
export function readBuilds(value: JsonObject): readonly BuildRecord[] {
  const { builds } = value;
  if (!Array.isArray(builds)) {
    throw new MalformedReply("A provenance document without a `builds` list");
  }
  return builds.map((entry, index): BuildRecord => {
    if (entry === null || typeof entry !== "object" || Array.isArray(entry)) {
      throw new MalformedReply(`Build ${index} is not an object`);
    }
    const { since, imageCommit, piVersion, skills } = entry as JsonObject;
    if (
      !Number.isSafeInteger(since) ||
      typeof imageCommit !== "string" ||
      typeof piVersion !== "string" ||
      !Array.isArray(skills)
    ) {
      throw new MalformedReply(
        `Build ${index} lacks a time, an image commit, a library version or a list of skills`,
      );
    }
    return {
      since: since as number,
      imageCommit,
      piVersion,
      skills: skills.map((skill) => readSkill(skill, index)),
    };
  });
}
