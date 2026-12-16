/**
 * The shared libraries that the harness's executable is linked against, for the root file system
 * that the build assembles around it.
 *
 * A compiled Bun executable is linked dynamically against the C library of the system that built
 * it. The harness's sandbox has a root file system of its own, so the build copies each library,
 * and the program interpreter, to the path at which the dynamic linker looks for it.
 */

import { copyFile, mkdir } from "node:fs/promises";
import { dirname, join } from "node:path";

/**
 * The absolute paths that `ldd` printed for an executable: each library it resolved, and the
 * program interpreter. Throws for a library that `ldd` did not find.
 */
export function librariesIn(lddOutput: string): string[] {
  const paths: string[] = [];
  for (const line of lddOutput.split("\n")) {
    const words = line.trim().split(/\s+/);
    if (words[1] === "=>" && words[2] === "not") {
      throw new Error(`ldd found no library for ${words[0]}`);
    }
    // `name => /path (address)`, or `/path (address)` for the program interpreter. The kernel's
    // own `linux-vdso.so.1 (address)` names no file.
    const path = words[1] === "=>" ? words[2] : words[0];
    if (path?.startsWith("/")) paths.push(path);
  }
  return paths;
}

/** Copy what `executable` is linked against into `root`, each file at its own path under it. */
export async function copyLibraries(
  executable: string,
  root: string,
): Promise<string[]> {
  const ldd = Bun.spawnSync(["ldd", executable], { stderr: "pipe" });
  if (ldd.exitCode !== 0) {
    throw new Error(
      `ldd ended with status ${ldd.exitCode}: ${ldd.stderr.toString().trim()}`,
    );
  }
  const libraries = librariesIn(ldd.stdout.toString());
  for (const library of libraries) {
    const target = join(root, library);
    await mkdir(dirname(target), { recursive: true });
    // A library's path is often a link to the versioned file. The copy holds the file's content
    // under the name that the linker asks for.
    await copyFile(library, target);
  }
  return libraries;
}
