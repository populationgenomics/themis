/** The registry of the agent's extensions, in the order in which a conversation selects them. */

import { createRegistry, type Registry } from "@earendil-works/pi-durable";
import { createFitImagesExtension } from "@earendil-works/pi-durable/images/fit";
import type { ImageProcessor } from "@earendil-works/pi-durable/tools";
import declarations from "../../../../themis/services/sandbox_worker/tool_declarations.json";
import { SUBAGENT_TOOL_NAME, Subagents } from "../subagents";
import { agentExtension } from "./extension";
import type { Skill } from "./skills";
import type { HarnessHostClient } from "./tools";

/**
 * The agent's definition with `skills`, the sub-agent tool, and the step that fits every image of
 * a tool's result with `images` before the result is stored.
 */
export function agentRegistry(
  host: HarnessHostClient,
  skills: readonly Skill[],
  images: ImageProcessor,
): Registry {
  const registry = createRegistry();
  registry.install(agentExtension(host, skills));
  registry.install(Subagents);
  registry.install(createFitImagesExtension(images));
  return registry;
}

/** The names of every tool that a conversation of the agent can have. */
export const AGENT_TOOL_NAMES: ReadonlySet<string> = new Set([
  ...declarations.map((declaration) => declaration.name),
  SUBAGENT_TOOL_NAME,
]);
