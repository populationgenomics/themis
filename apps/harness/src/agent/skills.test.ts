import { expect, test } from "bun:test";
import { mkdir, mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { loadSkills, MalformedSkill, skillsSection } from "./skills";
import { SCENARIO_SKILLS } from "./system-text";

const COMMITTED = join(import.meta.dir, "../../../../agents/skills");

/** A skills directory with one file for each path of `files`. */
async function skillsDirectory(files: Record<string, string>): Promise<string> {
  const root = await mkdtemp(join(tmpdir(), "skills-"));
  for (const [path, content] of Object.entries(files)) {
    await mkdir(join(root, path, ".."), { recursive: true });
    await writeFile(join(root, path), content, "utf-8");
  }
  return root;
}

const skillFile = (name: string, description: string, body = "# Body\n") =>
  `---\nname: ${name}\ndescription: ${description}\n---\n\n${body}`;

test("a skill's name and description are read from the front matter of its SKILL.md", async () => {
  const root = await skillsDirectory({
    "reading-tables/SKILL.md": skillFile(
      "reading-tables",
      '"Two tables for SQL: what a row states."',
    ),
  });

  const skills = await loadSkills(root);

  expect(
    skills.map(({ name, description }) => ({ name, description })),
  ).toEqual([
    {
      name: "reading-tables",
      description: "Two tables for SQL: what a row states.",
    },
  ]);
});

test("the skills are listed in the order of their names", async () => {
  const root = await skillsDirectory({
    "zeta/SKILL.md": skillFile("zeta", "Last."),
    "alpha/SKILL.md": skillFile("alpha", "First."),
  });

  expect((await loadSkills(root)).map((skill) => skill.name)).toEqual([
    "alpha",
    "zeta",
  ]);
});

test.each([
  [
    "the body of SKILL.md",
    { "a/SKILL.md": skillFile("a", "A.", "# Changed\n") },
  ],
  [
    "a file beside SKILL.md",
    { "a/SKILL.md": skillFile("a", "A."), "a/reference/table.md": "changed" },
  ],
  [
    "the path of a file",
    { "a/SKILL.md": skillFile("a", "A."), "a/reference/moved.md": "one" },
  ],
])("a skill's digest changes with %s", async (_what, changed) => {
  const before = await skillsDirectory({
    "a/SKILL.md": skillFile("a", "A."),
    "a/reference/table.md": "one",
  });
  const after = await skillsDirectory(changed);

  const [first] = await loadSkills(before);
  const [second] = await loadSkills(after);

  expect(first?.digest).toMatch(/^[0-9a-f]{64}$/);
  expect(second?.digest).not.toBe(first?.digest);
});

test("two directories with the same files have the same digest", async () => {
  const files = {
    "a/SKILL.md": skillFile("a", "A."),
    "a/reference/table.md": "one",
  };

  const [first] = await loadSkills(await skillsDirectory(files));
  const [second] = await loadSkills(await skillsDirectory(files));

  expect(second?.digest).toBe(first?.digest as string);
});

test.each([
  ["has no SKILL.md", { "a/notes.md": "text" }, "has no SKILL.md"],
  ["has no front matter", { "a/SKILL.md": "# Body\n" }, "front matter"],
  [
    "has front matter that is no YAML",
    { "a/SKILL.md": "---\nname: a\ndescription: one: two\n---\n" },
    "no YAML",
  ],
  [
    "states another name than its directory's",
    { "a/SKILL.md": skillFile("b", "A.") },
    "not the directory's name",
  ],
  [
    "states no description",
    { "a/SKILL.md": "---\nname: a\n---\n" },
    "no description",
  ],
])("a directory that %s is refused", async (_what, files, problem) => {
  const root = await skillsDirectory(files);

  const failure = await loadSkills(root).catch((error: unknown) => error);

  expect(failure).toBeInstanceOf(MalformedSkill);
  expect((failure as Error).message).toContain(problem);
});

test("the committed skills load, and the scenarios' skills are among them", async () => {
  const skills = await loadSkills(COMMITTED);

  expect(skills.map((skill) => skill.name)).toEqual(
    expect.arrayContaining(Object.values(SCENARIO_SKILLS)),
  );
});

test("the skills section gives each skill's name, description and path in the sandbox, whatever the order given", () => {
  const alpha = { name: "alpha", description: "First.", digest: "d1" };
  const zeta = { name: "zeta", description: "Last.", digest: "d2" };

  const section = skillsSection([zeta, alpha]);

  expect(section).toBe(skillsSection([alpha, zeta]) as string);
  expect(section).toContain(
    "<skill>\nname: alpha\npath: /skills/alpha/SKILL.md\ndescription: First.\n</skill>\n\n<skill>\nname: zeta\npath: /skills/zeta/SKILL.md\ndescription: Last.\n</skill>",
  );
});

test("an agent without skills has no skills section", () => {
  expect(skillsSection([])).toBeUndefined();
});
