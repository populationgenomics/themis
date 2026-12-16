import { describe, expect, test } from "bun:test";
import {
  DatasetStorageTemplate,
  loadOfferedModels,
  loadPingAccount,
  loadReadsConfig,
  loadResourcesBucket,
  loadSessionStoreConfig,
} from "./config";

/** An environment with the list of model ids as given. */
function envWith(
  modelIds: string | undefined,
): Record<string, string | undefined> {
  return { THEMIS_ANTHROPIC_AGENT_MODEL_IDS: modelIds };
}

// The ids here start with `zq`, which no message of the loader's own holds, so a message that
// repeats any part of an id is told apart from one that does not.
describe("the deployment's list of model ids", () => {
  test("is read in its order, the default first", () => {
    const modelIds = loadOfferedModels(envWith('["zq-alpha", "zq-beta"]'));
    expect(modelIds).toEqual(["zq-alpha", "zq-beta"]);
  });

  test.each<[string, string | undefined]>([
    ["a variable that is not set", undefined],
    ["an empty variable", ""],
    ["a list that is not closed", '["zq-alpha", "zq-beta"'],
    // A JSON parser's own message quotes the start of a bare word.
    ["a bare id", "zq-alpha"],
    ["a JSON string", '"zq-alpha"'],
    ["an object", '{"zq-alpha": "zq-beta"}'],
    ["an empty list", "[]"],
    ["an entry that is no string", '["zq-alpha", 7]'],
    ["a blank entry", '["zq-alpha", " \\t"]'],
    ["an id with a space before it", '[" zq-alpha", "zq-beta"]'],
    ["an id with a line break after it", '["zq-alpha", "zq-beta\\n"]'],
    ["an id listed twice", '["zq-alpha", "zq-beta", "zq-alpha"]'],
  ])(
    "%s fails the live adapter, in a message that quotes none of it",
    (_what, modelIds) => {
      const load = () => loadOfferedModels(envWith(modelIds));
      expect(load).toThrow("THEMIS_ANTHROPIC_AGENT_MODEL_IDS");
      expect(load).not.toThrow(/zq/i);
    },
  );
});

describe("the session store's address", () => {
  test("is read from its variable", () => {
    const config = loadSessionStoreConfig({
      THEMIS_SESSION_STORE_URL: "https://session-store.example",
    });
    expect(config.sessionStoreUrl).toBe("https://session-store.example");
  });

  test.each([
    ["a variable that is not set", undefined],
    ["an address that is not https", "http://session-store.example"],
  ])("%s fails the live adapter by the variable's name", (_what, url) => {
    expect(() =>
      loadSessionStoreConfig({ THEMIS_SESSION_STORE_URL: url }),
    ).toThrow("THEMIS_SESSION_STORE_URL");
  });
});

describe("the rule that names a Project's dataset storage", () => {
  test("gives the bucket of a Project, its id where the placeholder stands", () => {
    const template = DatasetStorageTemplate.parse("gs://tst-{project}-main");
    expect(template.bucketOf("ds-a")).toBe("tst-ds-a-main");
  });

  test.each([
    ["no placeholder", "gs://tst-main"],
    ["the placeholder twice", "gs://tst-{project}-{project}"],
    ["no scheme", "tst-{project}-main"],
    ["another scheme", "s3://tst-{project}-main"],
    ["a path below the bucket", "gs://tst-{project}-main/cram"],
    ["a trailing slash", "gs://tst-{project}-main/"],
    ["a character no bucket name has", "gs://Tst-{project}-main"],
  ])("a template with %s is refused", (_what, template) => {
    expect(() => DatasetStorageTemplate.parse(template)).toThrow(
      "a dataset storage template is",
    );
  });

  test.each([
    ["an upper-case letter", "DS-a"],
    ["a slash", "ds-a/other"],
    ["a dot", "ds.a"],
    ["nothing", ""],
  ])("names no bucket for a Project id with %s", (_what, projectId) => {
    const template = DatasetStorageTemplate.parse("gs://tst-{project}-main");
    expect(() => template.bucketOf(projectId)).toThrow("lowercase slug");
  });
});

describe("what the reads routes are configured with", () => {
  const ENV = {
    THEMIS_SAMPLE_METADATA_URL: "https://sample-metadata.example",
    THEMIS_DATASET_STORAGE_TEMPLATE: "gs://tst-{project}-main",
    THEMIS_RESOURCES_BUCKET: "tst-resources",
  };

  test("the reads are located through the sample metadata service and pinned by the storage template", () => {
    const config = loadReadsConfig(ENV);
    expect(config.sampleMetadataUrl).toBe("https://sample-metadata.example");
    expect(config.datasetStorage.bucketOf("ds-a")).toBe("tst-ds-a-main");
  });

  test.each([
    "THEMIS_SAMPLE_METADATA_URL",
    "THEMIS_DATASET_STORAGE_TEMPLATE",
  ] as const)("a deployment without %s serves no reads", (name) => {
    expect(() => loadReadsConfig({ ...ENV, [name]: undefined })).toThrow(name);
  });

  test("a malformed storage template fails by the variable's name", () => {
    expect(() =>
      loadReadsConfig({ ...ENV, THEMIS_DATASET_STORAGE_TEMPLATE: "gs://tst" }),
    ).toThrow("THEMIS_DATASET_STORAGE_TEMPLATE");
  });

  test("the reference genome is read from the resources bucket", () => {
    expect(loadResourcesBucket(ENV)).toBe("tst-resources");
  });

  test.each([
    ["no name", undefined],
    ["a path", "tst-resources/reference"],
    ["a URI", "gs://tst-resources"],
  ])("a resources bucket stated as %s is refused", (_what, bucket) => {
    expect(() =>
      loadResourcesBucket({ ...ENV, THEMIS_RESOURCES_BUCKET: bucket }),
    ).toThrow("THEMIS_RESOURCES_BUCKET");
  });
});

describe("the account the ping's path admits", () => {
  test("it is the address the deployment states", () => {
    expect(
      loadPingAccount({
        THEMIS_PING_ACCOUNT: "ping@tst-project.iam.gserviceaccount.com",
      }),
    ).toBe("ping@tst-project.iam.gserviceaccount.com");
  });

  test.each([
    ["no address", undefined],
    ["an address with capitals", "Ping@tst-project.iam.gserviceaccount.com"],
    ["an account id alone", "ping"],
  ])("a deployment that states %s serves no ping", (_what, account) => {
    expect(() => loadPingAccount({ THEMIS_PING_ACCOUNT: account })).toThrow(
      "THEMIS_PING_ACCOUNT",
    );
  });
});
