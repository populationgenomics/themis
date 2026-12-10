import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import {
  AffectedStatus,
  DescribeProjectFamilyResponseSchema,
  FileSetKind,
  Sex,
} from "@/models/sample-metadata";
import {
  failureLines,
  failureReason,
  readsTracks,
  readsUrl,
  routeError,
} from "./tracks";

// What the reads view draws for a family, and what it says of a file it could not read.

describe("a family's tracks", () => {
  test("are one per sample with aligned reads, the affected members' first", () => {
    const family = create(DescribeProjectFamilyResponseSchema, {
      familyId: "f-1",
      members: [
        {
          participantId: "p-mother",
          externalId: "TST-02",
          sex: Sex.FEMALE,
          affected: AffectedStatus.UNAFFECTED,
          samples: [{ sampleId: "s-mother", sequencingType: "genome" }],
        },
        {
          participantId: "p-child",
          externalId: "TST-01",
          sex: Sex.MALE,
          affected: AffectedStatus.AFFECTED,
          motherParticipantId: "p-mother",
          samples: [{ sampleId: "s-child", sequencingType: "genome" }],
        },
        {
          participantId: "p-aunt",
          externalId: "TST-03",
          sex: Sex.FEMALE,
          affected: AffectedStatus.UNAFFECTED,
          samples: [{ sampleId: "s-aunt", sequencingType: "genome" }],
        },
      ],
      fileSets: [
        { kind: FileSetKind.ALIGNED_READS, sampleIds: ["s-mother"] },
        { kind: FileSetKind.ALIGNED_READS, sampleIds: ["s-child"] },
        { kind: FileSetKind.GENOME_VCF, sampleIds: ["s-aunt"] },
      ],
    });

    expect(readsTracks(family)).toEqual([
      {
        sampleId: "s-child",
        label: "TST-01 (affected male)",
        shortLabel: "TST-01",
      },
      {
        sampleId: "s-mother",
        label: "TST-02 (unaffected female)",
        shortLabel: "TST-02",
      },
    ]);
  });

  test("name the sequencing type where one member has reads of several samples", () => {
    const family = create(DescribeProjectFamilyResponseSchema, {
      familyId: "f-1",
      members: [
        {
          participantId: "p-1",
          externalId: "TST-01",
          sex: Sex.FEMALE,
          affected: AffectedStatus.AFFECTED,
          samples: [
            { sampleId: "s-exome", sequencingType: "exome" },
            { sampleId: "s-genome", sequencingType: "genome" },
          ],
        },
      ],
      fileSets: [
        { kind: FileSetKind.ALIGNED_READS, sampleIds: ["s-exome"] },
        { kind: FileSetKind.ALIGNED_READS, sampleIds: ["s-genome"] },
      ],
    });

    expect(readsTracks(family)).toEqual([
      {
        sampleId: "s-exome",
        label: "TST-01 (affected female), exome",
        shortLabel: "TST-01, exome",
      },
      {
        sampleId: "s-genome",
        label: "TST-01 (affected female), genome",
        shortLabel: "TST-01, genome",
      },
    ]);
  });
});

describe("the route of a sample's reads", () => {
  test("names the Analysis and the sample, and the file by its extension", () => {
    expect(readsUrl("an_42", "S-0417-01", "reads")).toBe(
      "/api/analyses/an_42/reads/S-0417-01.cram",
    );
    expect(readsUrl("an_42", "S-0417-01", "index")).toBe(
      "/api/analyses/an_42/reads/S-0417-01.cram.crai",
    );
  });
});

describe("why a file could not be read", () => {
  test.each([
    [404, "no file was found (404)"],
    [403, "the read was refused (403)"],
    [401, "the sign-in has expired (401)"],
    [500, "the server failed (500)"],
    [503, "the server failed (503)"],
    [416, "the request failed (416)"],
  ])("a read that ended with %p says %p", (status, reason) => {
    expect(failureReason({ status, error: null })).toBe(reason);
  });

  test("a read the workbench gave no response to says so, and what to try", () => {
    expect(failureReason({ status: null, error: null })).toBe(
      "the workbench did not answer; check the connection, then reload the page",
    );
  });

  test("a read that storage refused the workbench says whose grant is missing", () => {
    expect(
      failureReason({
        status: 502,
        error: {
          code: "storage_refused",
          message:
            "storage refused the web service's read: its account most likely lacks the read grant on this storage",
        },
      }),
    ).toBe(
      "storage refused the workbench's read; whoever operates the deployment has to grant the workbench read access to this storage (502)",
    );
  });

  test("a storage that gave no answer is said to be worth asking again", () => {
    expect(
      failureReason({
        status: 503,
        error: {
          code: "storage_unavailable",
          message: "storage gave no usable answer",
        },
      }),
    ).toBe("storage gave no answer; try again later (503)");
  });

  test("a registry that gave no answer is said to be worth asking again", () => {
    expect(
      failureReason({
        status: 503,
        error: {
          code: "unavailable",
          message: "the sample registry gave no usable answer",
        },
      }),
    ).toBe("the sample registry gave no answer; try again later (503)");
  });

  test("a fault in the registry's record is said to be the registry's to correct", () => {
    expect(
      failureReason({
        status: 409,
        error: {
          code: "failed_precondition",
          message: "the sample registry's record is faulty",
        },
      }),
    ).toBe(
      "the sample registry's record of these reads is faulty and has to be corrected in the registry (409)",
    );
  });

  test.each([
    [409, "the request failed (409)"],
    [502, "the server failed (502)"],
    [503, "the server failed (503)"],
  ])(
    "a %p that is not the app's own account keeps the plain wording",
    (status, reason) => {
      expect(failureReason({ status, error: null })).toBe(reason);
    },
  );
});

describe("the app's account of a failure in a response body", () => {
  test("is its code and message", () => {
    expect(
      routeError({ error: { code: "unavailable", message: "no answer" } }),
    ).toEqual({ code: "unavailable", message: "no answer" });
  });

  test.each([
    ["no body", null],
    ["text", "<Error><Code>AccessDenied</Code></Error>"],
    ["an object without an error", { code: "unavailable" }],
    ["an error without a message", { error: { code: "unavailable" } }],
    ["an error whose code is no string", { error: { code: 7, message: "x" } }],
  ])("is none for %s", (_what, body) => {
    expect(routeError(body)).toBeNull();
  });
});

describe("what the view says of unread tracks", () => {
  const ended = (status: number | null) => ({ status, error: null });

  test("names each member whose reads are missing, beside members whose reads are there", () => {
    expect(
      failureLines(
        [
          {
            label: "TST-02 (unaffected female)",
            file: "reads",
            failure: ended(404),
          },
        ],
        3,
      ),
    ).toEqual([
      "The reads of TST-02 (unaffected female) could not be loaded: no file was found (404).",
    ]);
  });

  test("says that it is the index where the reads are there and their index is not", () => {
    expect(
      failureLines(
        [
          {
            label: "TST-02 (unaffected female)",
            file: "index",
            failure: ended(404),
          },
        ],
        3,
      ),
    ).toEqual([
      "The index of the reads of TST-02 (unaffected female) could not be loaded: no file was found (404).",
    ]);
  });

  test("says once why no member's reads could be read, where the reason is one", () => {
    expect(
      failureLines(
        [
          {
            label: "TST-01 (affected male)",
            file: "reads",
            failure: ended(null),
          },
          {
            label: "TST-02 (unaffected female)",
            file: "reads",
            failure: ended(null),
          },
        ],
        2,
      ),
    ).toEqual([
      "No member's reads could be loaded: the workbench did not answer; check the connection, then reload the page.",
    ]);
  });

  test("names each member where every read failed for a reason of its own", () => {
    expect(
      failureLines(
        [
          {
            label: "TST-01 (affected male)",
            file: "reads",
            failure: ended(404),
          },
          {
            label: "TST-02 (unaffected female)",
            file: "reads",
            failure: ended(500),
          },
        ],
        2,
      ),
    ).toEqual([
      "The reads of TST-01 (affected male) could not be loaded: no file was found (404).",
      "The reads of TST-02 (unaffected female) could not be loaded: the server failed (500).",
    ]);
  });

  test("names each member where one of them lacks only the index", () => {
    expect(
      failureLines(
        [
          {
            label: "TST-01 (affected male)",
            file: "reads",
            failure: ended(404),
          },
          {
            label: "TST-02 (unaffected female)",
            file: "index",
            failure: ended(404),
          },
        ],
        2,
      ),
    ).toEqual([
      "The reads of TST-01 (affected male) could not be loaded: no file was found (404).",
      "The index of the reads of TST-02 (unaffected female) could not be loaded: no file was found (404).",
    ]);
  });

  test("names the one member of a family of one", () => {
    expect(
      failureLines(
        [
          {
            label: "TST-01 (affected male)",
            file: "reads",
            failure: ended(403),
          },
        ],
        1,
      ),
    ).toEqual([
      "The reads of TST-01 (affected male) could not be loaded: the read was refused (403).",
    ]);
  });
});
