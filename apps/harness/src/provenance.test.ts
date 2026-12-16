import { expect, test } from "bun:test";
import { ROOT_CONVERSATION_ID } from "@earendil-works/pi-durable";
import {
  type BuildRecord,
  PROVENANCE_ADDRESS,
  readBuilds,
} from "@themis/session-storage/provenance";
import { IdleResponse_Answer } from "./gen/themis/harness/rpc/harness_host_pb";
import type { Build } from "./provenance";
import { Rig } from "./testing/rig";

const FIRST: Build = {
  imageCommit: "commit-1",
  piVersion: "1.8.0",
  skills: [
    { name: "zeta", description: "Last.", digest: "digest-z1" },
    { name: "alpha", description: "First.", digest: "digest-a1" },
  ],
};

/** Open the session with a harness of `build` at `now`, which finds nothing to run and ends. */
async function opened(rig: Rig, build: Build, now: number): Promise<void> {
  rig.host.answerIdle(IdleResponse_Answer.STOP);
  await rig.start({ build, now: () => now }).ended;
}

/** The builds that the web tier reads from the session's provenance document. */
async function recorded(rig: Rig): Promise<readonly BuildRecord[]> {
  const root = await rig.transcript(ROOT_CONVERSATION_ID, [PROVENANCE_ADDRESS]);
  const value = root.document(PROVENANCE_ADDRESS);
  if (value === undefined) {
    throw new Error("The session has no provenance document");
  }
  return readBuilds(value);
}

test("a harness records what it was built from when it first opens a session", async () => {
  const rig = new Rig();

  await opened(rig, FIRST, 1_800_000_000_000);

  expect(await recorded(rig)).toEqual([
    {
      since: 1_800_000_000_000,
      imageCommit: "commit-1",
      piVersion: "1.8.0",
      skills: [
        { name: "alpha", digest: "digest-a1" },
        { name: "zeta", digest: "digest-z1" },
      ],
    },
  ]);
});

test("a harness of the build that the last record states adds no record", async () => {
  const rig = new Rig();
  await opened(rig, FIRST, 1_800_000_000_000);

  await opened(rig, FIRST, 1_800_000_600_000);

  expect(await recorded(rig)).toMatchObject([{ since: 1_800_000_000_000 }]);
});

test.each([
  ["another commit", { ...FIRST, imageCommit: "commit-2" }],
  [
    "a skill whose directory changed",
    {
      ...FIRST,
      skills: [
        { name: "zeta", description: "Last.", digest: "digest-z2" },
        { name: "alpha", description: "First.", digest: "digest-a1" },
      ],
    },
  ],
  ["another version of Pi", { ...FIRST, piVersion: "1.9.0" }],
] as const)(
  "a harness built from %s adds a record behind the last",
  async (_what, second) => {
    const rig = new Rig();
    await opened(rig, FIRST, 1_800_000_000_000);

    await opened(rig, second, 1_800_000_600_000);

    expect(await recorded(rig)).toMatchObject([
      { since: 1_800_000_000_000, imageCommit: "commit-1" },
      {
        since: 1_800_000_600_000,
        imageCommit: second.imageCommit,
        piVersion: second.piVersion,
        skills: [
          { name: "alpha", digest: "digest-a1" },
          { name: "zeta", digest: second.skills[0].digest },
        ],
      },
    ]);
  },
);
