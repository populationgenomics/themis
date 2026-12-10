import { describe, expect, test } from "bun:test";
import { loadAnthropicConfig } from "./config";

/** An environment that states every Managed Agents input, with the list of model ids as given. */
function envWith(
  modelIds: string | undefined,
): Record<string, string | undefined> {
  return {
    ANTHROPIC_FEDERATION_RULE_ID: "rule_test",
    ANTHROPIC_ORGANIZATION_ID: "org_test",
    ANTHROPIC_SERVICE_ACCOUNT_ID: "sa_test",
    ANTHROPIC_WORKSPACE_ID: "ws_test",
    THEMIS_ANTHROPIC_AGENT_ID: "agent_test",
    ANTHROPIC_ENVIRONMENT_ID: "env_test",
    THEMIS_ANTHROPIC_AGENT_MODEL_IDS: modelIds,
  };
}

// The ids here start with `zq`, which no message of the loader's own holds, so a message that
// repeats any part of an id is told apart from one that does not.
describe("the deployment's list of model ids", () => {
  test("is read in its order, the default first", () => {
    const config = loadAnthropicConfig(envWith('["zq-alpha", "zq-beta"]'));
    expect(config.modelIds).toEqual(["zq-alpha", "zq-beta"]);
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
      const load = () => loadAnthropicConfig(envWith(modelIds));
      expect(load).toThrow("THEMIS_ANTHROPIC_AGENT_MODEL_IDS");
      expect(load).not.toThrow(/zq/i);
    },
  );
});
