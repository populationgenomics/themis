import { describe, expect, test } from "bun:test";
import { loadEvidenceConfig } from "./config";

// What `LiveLiterature.readContent` answers is tested through the paper routes
// (src/server/paper-routes.test.ts).

// Config fails closed on a missing service URL / bucket rather than building a transport with no
// target.
describe("loadEvidenceConfig", () => {
  test("reads the evidence service URL and the corpus bucket", () => {
    expect(
      loadEvidenceConfig({
        THEMIS_EVIDENCE_URL: "https://evidence.example",
        THEMIS_FULLTEXT_BUCKET: "example-corpus",
      }),
    ).toEqual({
      evidenceUrl: "https://evidence.example",
      corpusBucket: "example-corpus",
    });
  });

  test("fails loud when the URL is unset", () => {
    expect(() => loadEvidenceConfig({ THEMIS_FULLTEXT_BUCKET: "b" })).toThrow(
      "THEMIS_EVIDENCE_URL",
    );
  });

  test("fails loud when the corpus bucket is unset", () => {
    expect(() =>
      loadEvidenceConfig({ THEMIS_EVIDENCE_URL: "https://evidence.example" }),
    ).toThrow("THEMIS_FULLTEXT_BUCKET");
  });
});
