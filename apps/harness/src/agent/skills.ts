/**
 * The agent's skills: what the build reads from `agents/skills/`, and the prompt section that
 * lists them (docs/design/agent-runtime.md §"One agent, defined in the job's image").
 *
 * A skill is a directory with a `SKILL.md`, whose front matter gives the skill's name and a
 * description of when it applies. The prompt carries no skill's body. It lists each skill's name,
 * description and path, and the agent reads a body from the sandbox, where the directories are at
 * `SKILLS_ROOT`. The harness's own sandbox has no skills directory, so the build reads the
 * directories once (`loadSkills`) and the harness carries the result.
 */

import { createHash } from "node:crypto";
import { readdir, readFile } from "node:fs/promises";
import { join } from "node:path";
import { YAML } from "bun";

/** Where the skills' directories are in the agent's sandbox. */
export const SKILLS_ROOT = "/skills";

const SKILL_FILE = "SKILL.md";
const FRONT_MATTER = /^---\r?\n([\s\S]*?)\r?\n---(\r?\n|$)/;

export type Skill = {
  /** The skill's name, which is also the name of its directory. */
  readonly name: string;
  readonly description: string;
  /** The SHA-256 of the directory's files, in hexadecimal (`digestOf`). */
  readonly digest: string;
};

/** A skill directory that the harness cannot list: the message says which rule it breaks. */
export class MalformedSkill extends Error {
  constructor(directory: string, problem: string) {
    super(`The skill directory ${JSON.stringify(directory)} ${problem}`);
    this.name = "MalformedSkill";
  }
}

/** The path of a skill's `SKILL.md` in the agent's sandbox. */
export function skillPath(skill: Pick<Skill, "name">): string {
  return `${SKILLS_ROOT}/${skill.name}/${SKILL_FILE}`;
}

async function filesUnder(directory: string, prefix = ""): Promise<string[]> {
  const files: string[] = [];
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    const path = prefix === "" ? entry.name : `${prefix}/${entry.name}`;
    if (entry.isDirectory()) {
      files.push(...(await filesUnder(join(directory, entry.name), path)));
    } else {
      files.push(path);
    }
  }
  return files;
}

/**
 * The digest of a skill's directory: SHA-256 over each file in the order of its path, as the
 * path, a NUL, the content's length in bytes, a NUL, and the content. It changes when a file's
 * content or path changes, and with nothing else.
 */
async function digestOf(directory: string): Promise<string> {
  const hash = createHash("sha256");
  const paths = (await filesUnder(directory)).sort((a, b) =>
    a < b ? -1 : a > b ? 1 : 0,
  );
  for (const path of paths) {
    const content = await readFile(join(directory, path));
    hash.update(`${path}\0${content.byteLength}\0`);
    hash.update(content);
  }
  return hash.digest("hex");
}

function frontMatter(directory: string, text: string): Record<string, unknown> {
  const matched = FRONT_MATTER.exec(text);
  if (matched?.[1] === undefined) {
    throw new MalformedSkill(
      directory,
      `has a ${SKILL_FILE} that does not open with front matter between two lines of "---"`,
    );
  }
  let parsed: unknown;
  try {
    parsed = YAML.parse(matched[1]);
  } catch (error) {
    throw new MalformedSkill(
      directory,
      `has front matter that is no YAML: ${error instanceof Error ? error.message : String(error)}`,
    );
  }
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new MalformedSkill(directory, "has front matter that is no mapping");
  }
  return parsed as Record<string, unknown>;
}

/**
 * The skills under `skillsDirectory`, one for each of its directories, in the order of their names.
 *
 * Throws `MalformedSkill` for a directory without a `SKILL.md`, and for front matter that lacks a
 * name or a description or whose name is not the directory's.
 */
export async function loadSkills(skillsDirectory: string): Promise<Skill[]> {
  const entries = await readdir(skillsDirectory, { withFileTypes: true });
  const names = entries
    .filter((entry) => entry.isDirectory())
    .map((entry) => entry.name)
    .sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
  const skills: Skill[] = [];
  for (const directory of names) {
    const path = join(skillsDirectory, directory);
    const text = await readFile(join(path, SKILL_FILE), "utf-8").catch(
      (error: NodeJS.ErrnoException) => {
        if (error.code !== "ENOENT") throw error;
        throw new MalformedSkill(directory, `has no ${SKILL_FILE}`);
      },
    );
    const { name, description } = frontMatter(directory, text);
    if (name !== directory) {
      throw new MalformedSkill(
        directory,
        `states the name ${JSON.stringify(name)} in its front matter, which is not the directory's name`,
      );
    }
    if (typeof description !== "string" || description.trim() === "") {
      throw new MalformedSkill(directory, "states no description");
    }
    skills.push({
      name: directory,
      description: description.trim(),
      digest: await digestOf(path),
    });
  }
  return skills;
}

/** The text of the prompt's skills section, or nothing where the agent has no skill. */
export function skillsSection(skills: readonly Skill[]): string | undefined {
  if (skills.length === 0) return undefined;
  const listed = [...skills]
    .sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0))
    .map(
      (skill) =>
        `<skill>\nname: ${skill.name}\npath: ${skillPath(skill)}\ndescription: ${skill.description}\n</skill>`,
    );
  return [
    `A skill is a directory under ${SKILLS_ROOT}, read-only, in the sandbox of every tool call. Its ${SKILL_FILE} holds the skill's text. Each entry gives a skill's name, the path of its ${SKILL_FILE}, and a description of what it covers.`,
    ...listed,
  ].join("\n\n");
}
