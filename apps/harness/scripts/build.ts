/**
 * Build the harness for the job's image: one executable, and the manifest that the worker reads.
 *
 *   bun run build --commit <the image's commit> [--skills <dir>] [--out <dir>] [--target <bun target>]
 *
 * The executable carries everything of the agent's definition, because the harness's sandbox holds
 * nothing else: the system text and the tool declarations as code, the name, description and
 * digest of each skill as the build read them from `--skills`, and the image's commit. It is
 * written to `<out>/root/usr/local/bin/themis-harness`. `<out>/root` becomes the harness's root
 * file system: on Linux the build copies the shared libraries that the executable is linked
 * against into it, so that it holds everything the executable loads. The manifest is written to
 * `<out>/manifest.json` (`themis/services/sandbox_worker/harness_manifest.py` states its format).
 */

import { mkdir, rm } from "node:fs/promises";
import { join, resolve } from "node:path";
import { parseArgs } from "node:util";
import { PI_DURABLE_VERSION, STORAGE_FORMAT } from "@themis/session-storage";
import { loadSkills } from "../src/agent/skills";
import type { Build } from "../src/provenance";
import { copyLibraries } from "./root-libraries";

/** The harness's command line inside its sandbox, where postern binds the root's `/usr`. */
const COMMAND = "/usr/local/bin/themis-harness";

const APP = resolve(import.meta.dir, "..");

const { values } = parseArgs({
  options: {
    commit: { type: "string" },
    skills: { type: "string", default: join(APP, "../../agents/skills") },
    out: { type: "string", default: join(APP, "dist") },
    target: { type: "string" },
  },
});
if (values.commit === undefined || values.commit === "") {
  throw new Error(
    "--commit is required: the commit that the image is built from",
  );
}

const build: Build = {
  imageCommit: values.commit,
  piVersion: PI_DURABLE_VERSION,
  skills: await loadSkills(values.skills),
};
const out = resolve(values.out);
await rm(out, { recursive: true, force: true });
await mkdir(out, { recursive: true });

// The entry holds the build's inputs as a literal, so the executable needs no file beside itself.
const entry = join(out, "entry.ts");
await Bun.write(
  entry,
  `import { main } from ${JSON.stringify(join(APP, "src/main.ts"))};

process.exit(
  await main(${JSON.stringify(build)}, process.env, process.argv.slice(2), (line) =>
    console.error(line),
  ),
);
`,
);

const executable = join(out, "root", COMMAND);
const compiled = Bun.spawnSync(
  [
    process.execPath,
    "build",
    "--compile",
    // The executable reads no `.env` and no `bunfig.toml` from the directory it is started in.
    "--no-compile-autoload-dotenv",
    "--no-compile-autoload-bunfig",
    ...(values.target === undefined ? [] : [`--target=${values.target}`]),
    entry,
    "--outfile",
    executable,
  ],
  { cwd: APP, stdout: "inherit", stderr: "inherit" },
);
if (compiled.exitCode !== 0) {
  throw new Error(`bun build --compile ended with status ${compiled.exitCode}`);
}

// The executable's shared libraries make the directory a root file system for the platform that
// built it. Another platform's has to be assembled there.
const root = join(out, "root");
if (process.platform === "linux" && values.target === undefined) {
  const libraries = await copyLibraries(executable, root);
  console.log(`copied ${libraries.length} shared libraries into ${root}`);
} else {
  console.log(
    `${root} holds the executable alone: its shared libraries are copied by a build on Linux for Linux`,
  );
}

await Bun.write(
  join(out, "manifest.json"),
  `${JSON.stringify(
    {
      storage_format: STORAGE_FORMAT,
      command: [COMMAND],
      pi_version: PI_DURABLE_VERSION,
    },
    null,
    2,
  )}\n`,
);
console.log(`built ${executable} and ${join(out, "manifest.json")}`);
