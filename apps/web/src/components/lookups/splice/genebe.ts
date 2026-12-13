import type { FetchJson } from "./broad";
import { type Consequences, readConsequences } from "./consequences";
import type { Coordinates } from "./variant-input";

// How the look-up reads a variant that is not typed as coordinates: it asks GeneBe's public
// `variant-relaxed` call, which takes an HGVS name, an rs id, SPDI or a protein change, and reads
// the coordinates out of the answer. GeneBe is the one receiver of what a curator typed as it
// stands (docs/design/splice-lookup.md §"What reaches third parties").

/** What GeneBe made of a name. */
export type Translation =
  | {
      kind: "translated";
      coordinates: Coordinates;
      /** Set where the name leaves the allele open and GeneBe chose one. */
      note: string | null;
      /** What the same answer says the variant does to each transcript; null where it says
       *  nothing the page reads. */
      consequences: Consequences | null;
    }
  /** GeneBe gave the name no variant, or gave it one with a warning; `message` says which, for a
   *  person. */
  | { kind: "untranslated"; message: string };

/** The address of GeneBe's translation of `name`. */
export function translationUrl(endpoint: string, name: string): string {
  return `${endpoint}?${new URLSearchParams({ variant: name, genome: "hg38" })}`;
}

const CHROM = /^(?:chr)?([0-9]{1,2}|X|Y|M|MT)$/i;
const BASES = /^[ACGT]+$/i;
/** A bare dbSNP id, which names a position and no allele. */
const RS_ID = /^rs\d+$/i;

/** The translation that GeneBe's answer to a request for `name` holds. An answer without one
 *  variant that has a chromosome, a position and two alleles of bases is no translation. */
export function readTranslation(
  name: string,
  status: number,
  body: unknown,
): Translation {
  const untranslated = (message: string): Translation => ({
    kind: "untranslated",
    message,
  });
  if (status < 200 || status >= 300) {
    return untranslated(
      `GeneBe could not translate "${name}" (GeneBe answered with status ${status}).`,
    );
  }
  const variants =
    typeof body === "object" && body !== null && "variants" in body
      ? body.variants
      : undefined;
  const first: unknown = Array.isArray(variants) ? variants[0] : undefined;
  if (typeof first !== "object" || first === null) {
    return untranslated(
      `GeneBe found no variant for "${name}". Check the name, or enter the variant as coordinates.`,
    );
  }
  const { chr, pos, ref, alt, warning } = first as Record<string, unknown>;
  if (typeof warning === "string" && warning !== "") {
    // GeneBe puts in the reference genome's base where the name states another, and says so here.
    return untranslated(
      `GeneBe translated "${name}" with this warning, so the page did not look up the variant: ${warning}`,
    );
  }
  const chrom = typeof chr === "string" ? CHROM.exec(chr) : null;
  const position = typeof pos === "number" ? pos : Number.NaN;
  if (
    chrom === null ||
    !Number.isSafeInteger(position) ||
    position < 1 ||
    typeof ref !== "string" ||
    typeof alt !== "string" ||
    !BASES.test(ref) ||
    !BASES.test(alt)
  ) {
    return untranslated(
      `This page could not read GeneBe's answer for "${name}". Enter the variant as coordinates.`,
    );
  }
  const coordinates = {
    chrom: chrom[1].toUpperCase(),
    pos: position,
    ref: ref.toUpperCase(),
    alt: alt.toUpperCase(),
  };
  return {
    kind: "translated",
    coordinates,
    note: RS_ID.test(name)
      ? "A dbSNP id can have more than one alternate allele, and GeneBe chose this allele. To look up a different allele, enter the variant as coordinates."
      : Array.isArray(variants) && variants.length > 1
        ? `GeneBe returned ${variants.length} variants for this name, and this is the first variant. To look up a different variant, enter it as coordinates.`
        : null,
    consequences: readConsequences(status, body),
  };
}

/** Ask GeneBe for the coordinates of `name`. A request that gets no answer at all is raised. */
export async function translate(
  endpoint: string,
  name: string,
  fetchJson: FetchJson,
  signal: AbortSignal,
): Promise<Translation> {
  const { status, body } = await fetchJson(
    translationUrl(endpoint, name),
    signal,
  );
  return readTranslation(name, status, body);
}
