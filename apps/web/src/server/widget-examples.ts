import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { toBinary } from "@bufbuild/protobuf";
import { AnySchema, anyPack } from "@bufbuild/protobuf/wkt";
import { isFamilyId } from "@/lib/scenario";
import { assetPathProblem } from "@/widgets/asset";
import { payloadSchema } from "@/widgets/payloads";
import { parseTextproto, TextprotoError } from "@/widgets/textproto";
import { WORKING_DOCUMENT_PATH } from "@/workspace-copy/service";
import type { DocumentFiles } from "./ports";

// The widget browser's examples, read from `src/widgets/examples/<group>/<name>.txtpb` on every
// call, so an edited example shows the next time it is opened; a file at any other depth, or with
// another extension, is not read. Each file names its payload type in the text format's
// `# proto-message:` header, and the comment lines after the header describe it. An example that
// does not read as a payload is reported with why. One that does is packed without being checked
// against its rules, so whether it draws is decided by the embed's own path, `drawAsset`.
//
// A payload of a case analysis names no family: its widget reads the family of its Analysis from
// the sample registry. An example of one therefore says which family of the fixture registry it is
// about in a `# family: <family id>` header line, and the browser opens it in a case analysis of
// that family.

/** Where the examples are, from the web app's root, which `bun run dev` runs in. */
export const EXAMPLES_DIR = path.join("src", "widgets", "examples");

/** One example as the browser lists it. */
export interface WidgetExample {
  group: string;
  name: string;
  /** The payload type the header names; empty where it names none. */
  typeName: string;
  /** The comment lines after the header. */
  description: string;
  /** The family the `# family:` header names, by the registry's id; null where the file has no
   *  such line, and for a line that names no registry id, which is the example's error. */
  familyId: string | null;
  /** The asset an embed of it reads, the payload packed in an `Any` as `writePayload` packs it;
   *  undefined where the text could not be read as a payload. */
  asset: Uint8Array | undefined;
  /** Why the file does not read as a payload; undefined for one that does, which may still fail
   *  its rules when drawn. */
  error: string | undefined;
}

const MESSAGE_HEADER = /^# proto-message: (\S+)$/m;
const FAMILY_HEADER = /^# family:(.*)$/m;

/** Every example, by group and then name. Raises where the examples directory is missing: the
 *  browser is run from the web app's root. Never raises for one example's file: its failure is
 *  that example's error. */
export function listExamples(root: string = EXAMPLES_DIR): WidgetExample[] {
  const examples: WidgetExample[] = [];
  // `root` is a runtime value, so Turbopack would trace the whole project into the standalone
  // output; the ignore marks stop that, and next.config.ts traces the examples in explicitly.
  for (const group of readdirSync(/*turbopackIgnore: true*/ root).sort()) {
    const dir = path.join(/*turbopackIgnore: true*/ root, group);
    if (!statSync(/*turbopackIgnore: true*/ dir).isDirectory()) continue;
    for (const file of readdirSync(/*turbopackIgnore: true*/ dir).sort()) {
      if (!file.endsWith(".txtpb")) continue;
      const name = file.slice(0, -".txtpb".length);
      const filePath = path.join(/*turbopackIgnore: true*/ dir, file);
      try {
        examples.push(
          readExample(
            group,
            name,
            readFileSync(/*turbopackIgnore: true*/ filePath, "utf8"),
          ),
        );
      } catch (error) {
        // A reader's defect, or a file that cannot be opened: shown on its card, logged in full.
        console.error(`widget example ${group}/${name}:`, error);
        examples.push({
          group,
          name,
          typeName: "",
          description: "",
          familyId: null,
          asset: undefined,
          error: `the browser failed to read it: ${String(error)}`,
        });
      }
    }
  }
  return examples;
}

/** The example in `text`, filed as `group`/`name`. */
export function readExample(
  group: string,
  name: string,
  text: string,
): WidgetExample {
  const typeName = MESSAGE_HEADER.exec(text)?.[1] ?? "";
  const family = FAMILY_HEADER.exec(header(text).join("\n"))?.[1].trim();
  // The id a case analysis's inputs may hold, since that is what the example's Analysis is given.
  const named = family !== undefined && isFamilyId(family);
  const described = {
    group,
    name,
    typeName,
    description: description(text),
    familyId: named ? family : null,
  };
  const pathProblem = assetPathProblem(examplePath(group, name));
  if (pathProblem !== null) {
    return {
      ...described,
      asset: undefined,
      error: `its file name makes no asset path: ${pathProblem}`,
    };
  }
  if (family !== undefined && !named) {
    return {
      ...described,
      asset: undefined,
      error: `its "# family:" line names no family id of the registry: ${JSON.stringify(family)}`,
    };
  }
  if (typeName === "") {
    return {
      ...described,
      asset: undefined,
      error: 'the file names no "# proto-message:" type',
    };
  }
  const schema = payloadSchema(typeName);
  if (schema === undefined) {
    return {
      ...described,
      asset: undefined,
      error: `${typeName} is not a widget payload type this build knows`,
    };
  }
  let payload: ReturnType<typeof parseTextproto>;
  try {
    payload = parseTextproto(schema, text);
  } catch (error) {
    if (!(error instanceof TextprotoError)) throw error;
    return { ...described, asset: undefined, error: `line ${error.message}` };
  }
  return {
    ...described,
    asset: toBinary(AnySchema, anyPack(schema, payload)),
    error: undefined,
  };
}

/** The file's leading comment lines, up to the first line that is not a comment. */
function header(text: string): string[] {
  const lines: string[] = [];
  for (const line of text.split("\n")) {
    if (!line.startsWith("#")) break;
    lines.push(line);
  }
  return lines;
}

/** The leading comment lines other than the `# proto-file:`, `# proto-message:` and `# family:`
 *  header, joined into one paragraph per blank comment line. */
function description(text: string): string {
  return header(text)
    .map((line) => line.replace(/^#\s?/, ""))
    .filter((body) => !/^(proto-(file|message)|family):/.test(body))
    .join("\n")
    .trim()
    .split(/\n\s*\n/)
    .map((paragraph) => paragraph.replace(/\s*\n\s*/g, " "))
    .join("\n\n");
}

/** Where the example filed as `group`/`name` sits in the seeded repository, and what its embed
 *  names. */
export function examplePath(group: string, name: string): string {
  return `assets/examples/${group}/${name}.binpb`;
}

/** The one family `examples` are about, or null where none names one. An Analysis is about at most
 *  one family, so examples of two families, or of a family and of none, do not open together:
 *  raises for those. */
export function familyOfExamples(
  examples: readonly WidgetExample[],
): string | null {
  const families = [...new Set(examples.map((example) => example.familyId))];
  if (families.length > 1) {
    throw new Error(
      `examples of several families do not open in one Analysis: ${families
        .map((family) => family ?? "none")
        .join(", ")}`,
    );
  }
  return families[0] ?? null;
}

/** The sets `examples` open in together: one for each family they are about, and one for those
 *  about none, each with how many examples it holds, in the order the families first appear. */
export function familySets(
  examples: readonly WidgetExample[],
): { familyId: string | null; count: number }[] {
  const counts = new Map<string | null, number>();
  for (const example of examples) {
    counts.set(example.familyId, (counts.get(example.familyId) ?? 0) + 1);
  }
  return [...counts].map(([familyId, count]) => ({ familyId, count }));
}

/** The repository a set of examples opens in: a working document with a section per example,
 *  each embedding its asset, or saying why it could not. */
export function exampleDocument(
  title: string,
  examples: readonly WidgetExample[],
): DocumentFiles {
  const familyId = familyOfExamples(examples);
  const files: Record<string, string | Uint8Array> = {};
  const sections = examples.map((example) => {
    const heading = `## ${example.group}/${example.name}`;
    const about = example.description === "" ? [] : [example.description];
    if (example.asset === undefined) {
      return [
        heading,
        ...about,
        `> This example does not read as a payload: ${example.error}`,
      ].join("\n\n");
    }
    const at = examplePath(example.group, example.name);
    files[at] = example.asset;
    return [heading, ...about, `::embed[${at}]`].join("\n\n");
  });
  files[WORKING_DOCUMENT_PATH] = [
    `# ${title}`,
    "Opened from `apps/web/src/widgets/examples`. Ticks and notes made here are kept in this local server's memory and go when it stops; open the examples again from the widget browser for a fresh copy.",
    ...(familyId === null
      ? []
      : [
          `This Analysis is a case analysis of the fixture registry's family \`${familyId}\`, which its widgets read from the registry.`,
        ]),
    ...sections,
    "",
  ].join("\n\n");
  return files;
}
