import { describe, expect, test } from "bun:test";
import { defineDoc, ROOT_CONVERSATION_ID } from "@earendil-works/pi-durable";
import { MalformedReply } from "./errors";
import {
  type BuildRecord,
  initialProvenance,
  PROVENANCE_ADDRESS,
  PROVENANCE_DOCUMENT,
  type ProvenanceState,
  readBuilds,
} from "./provenance";
import {
  BACKGROUND_CONTEXT as context,
  FakeSessionStore,
  openScriptedHarness,
} from "./testing";
import {
  documentAddressKey,
  documentReads,
  replayTranscript,
} from "./transcript";

const FIRST_BUILD: BuildRecord = {
  since: 1_797_000_000_000,
  imageCommit: "4f2a9c1",
  piVersion: "1.8.0",
  skills: [
    { name: "evidence", digest: "sha256:aa11" },
    { name: "report", digest: "sha256:bb22" },
  ],
};

describe("the builds a document value lists", () => {
  test("are none for the value of a session that no harness has opened", () => {
    expect(readBuilds(initialProvenance())).toEqual([]);
  });

  test("are read in the order the value has them", () => {
    const second = { ...FIRST_BUILD, since: 1_797_000_600_000, skills: [] };

    expect(readBuilds({ builds: [FIRST_BUILD, second] })).toEqual([
      FIRST_BUILD,
      second,
    ]);
  });

  test.each([
    ["no list", {}],
    ["a list that is no array", { builds: { first: FIRST_BUILD } }],
    ["an entry that is no object", { builds: ["4f2a9c1"] }],
    [
      "an entry whose time is no number",
      { builds: [{ ...FIRST_BUILD, since: "2026-12-12" }] },
    ],
    [
      "an entry whose time is no whole number of milliseconds",
      { builds: [{ ...FIRST_BUILD, since: 1_797_000_000_000.5 }] },
    ],
    [
      "an entry whose image commit is no text",
      { builds: [{ ...FIRST_BUILD, imageCommit: null }] },
    ],
    [
      "an entry whose library version is no text",
      { builds: [{ ...FIRST_BUILD, piVersion: 1.8 }] },
    ],
    [
      "an entry whose skills are no list",
      { builds: [{ ...FIRST_BUILD, skills: "evidence" }] },
    ],
    [
      "a skill that is no object",
      { builds: [{ ...FIRST_BUILD, skills: ["evidence"] }] },
    ],
    [
      "a skill without a digest",
      { builds: [{ ...FIRST_BUILD, skills: [{ name: "evidence" }] }] },
    ],
  ])("are refused for a value with %s", (_what, value) => {
    expect(() => readBuilds(value)).toThrow(MalformedReply);
  });
});

test("a build that a harness records is read at the provenance address by the web tier's read", async () => {
  const Provenance = defineDoc<ProvenanceState>({
    ...PROVENANCE_DOCUMENT,
    initial: initialProvenance,
    checkpointWhen: () => false,
  });
  const store = new FakeSessionStore({ replyByteBudget: 1024 * 1024 });
  store.createSession();
  const scripted = await openScriptedHarness(store);
  await scripted.harness.commit(async (tx) => {
    (await tx.doc(Provenance)).builds.push(FIRST_BUILD);
  }, context);
  await scripted.close();

  const reply = await store.client({}).readTranscript({
    conversationId: BigInt(ROOT_CONVERSATION_ID),
    documents: documentReads([PROVENANCE_ADDRESS], new Map()),
  });
  const transcript = replayTranscript(reply, new Map());

  const value = transcript.documents.get(
    documentAddressKey(PROVENANCE_ADDRESS),
  )?.value;
  expect(readBuilds(value ?? {})).toEqual([FIRST_BUILD]);
});
