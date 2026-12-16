/**
 * The agent's definition as one Pi extension: the system text as prompt sections, the skills
 * section and the six tools (docs/design/agent-runtime.md §"One agent, defined in the job's
 * image"), and the cache lifetime of a sub-agent's model requests (docs/design/agent-harness.md
 * §"How long the prompt cache lives").
 */

import {
  defineExtension,
  type Extension,
  ROOT_CONVERSATION_ID,
  section,
} from "@earendil-works/pi-durable";
import { subagentCacheLifetime } from "./cache-lifetime";
import { type Skill, skillsSection } from "./skills";
import {
  DELEGATED,
  SANDBOX,
  SCENARIO_SKILLS,
  SCENARIOS,
  SERVICES,
} from "./system-text";
import { type HarnessHostClient, sandboxTools } from "./tools";

export const AGENT_EXTENSION_NAME = "themis.agent";

/**
 * The agent with `skills`, whose tools `host` runs.
 *
 * Throws when the system text routes a scenario to a skill that `skills` does not hold, or does
 * not name a scenario's skill.
 */
export function agentExtension(
  host: HarnessHostClient,
  skills: readonly Skill[],
): Extension {
  for (const routed of Object.values(SCENARIO_SKILLS)) {
    if (!SCENARIOS.includes(routed)) {
      throw new Error(
        `The system text does not route a scenario to the skill ${JSON.stringify(routed)}`,
      );
    }
    if (!skills.some((skill) => skill.name === routed)) {
      throw new Error(
        `The system text routes a scenario to the skill ${JSON.stringify(routed)}, which the image does not hold`,
      );
    }
  }
  const listed = skillsSection(skills);
  return defineExtension({
    name: AGENT_EXTENSION_NAME,
    tools: sandboxTools(host),
    sections: [
      section("scenarios", () => SCENARIOS),
      section("sandbox", () => SANDBOX),
      section("services", () => SERVICES),
      section("skills", () => listed),
      section("sub-agent", (input) =>
        input.conversationId === ROOT_CONVERSATION_ID ? undefined : DELEGATED,
      ),
    ],
    hooks: [subagentCacheLifetime],
  });
}
