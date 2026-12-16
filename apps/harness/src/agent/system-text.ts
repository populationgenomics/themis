/**
 * The agent's system text: what every conversation is told whatever its scenario
 * (docs/design/agent-runtime.md §"One agent, defined in the job's image").
 *
 * The text is the markdown files under `agents/system/`, one for each section of the prompt. It
 * states facts about the sandbox that an agent cannot find out, and which skill covers which
 * scenario. How a scenario's work is done is a skill's to say, and each tool's contract is in the
 * tool's own declaration, so neither is repeated there.
 */

import sandbox from "../../../../agents/system/sandbox.md" with {
  type: "text",
};
import scenarios from "../../../../agents/system/scenarios.md" with {
  type: "text",
};
import services from "../../../../agents/system/services.md" with {
  type: "text",
};
import subAgent from "../../../../agents/system/sub-agent.md" with {
  type: "text",
};

/** The skill that the scenarios' text routes each scenario to. The agent's definition refuses a name that is no skill. */
export const SCENARIO_SKILLS = {
  variantClassification: "classifying-sequence-variants",
  familyCase: "diagnosing-family-cases",
} as const;

export const SCENARIOS = scenarios.trim();
export const SANDBOX = sandbox.trim();
export const SERVICES = services.trim();
/** What a sub-agent's conversation is told about itself. */
export const DELEGATED = subAgent.trim();
