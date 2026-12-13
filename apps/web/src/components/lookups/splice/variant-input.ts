// What a curator types into the look-up's box, and the look-up as the address holds it. The page
// reads a variant written as coordinates itself, and a position written with no alleles, each with
// the pattern of the Broad Institute's page, and hands anything else to GeneBe as typed. It
// rewrites no allele: the bases go to each service as they were typed, in upper case.

/** A variant on GRCh38 as the page read it from typed coordinates or as GeneBe gave it. */
export interface Coordinates {
  /** The chromosome without a `chr` prefix, in upper case: `8`, `X`, `MT`. */
  chrom: string;
  pos: number;
  ref: string;
  alt: string;
}

// The pattern of the Broad Institute's page (`VARIANT_RE` of its index.html), held to the whole of
// the text: that page reads a variant off the start of the text and drops what follows it.
const COORDINATES =
  /^\s*(?:chr)?([0-9XYMT]{1,2})[-\p{Pd}\s:]+([0-9,]+)[-\p{Pd}\s:]*([ACGT]+)[-\p{Pd}\s:>]+([ACGT]+)\s*$/iu;

/** The variant that `text` writes as coordinates, as `chr8-140300616-T-G`, `8:140300616 T>G` or
 *  `8 140300616 T G`, or null where the text is anything else. */
export function parseCoordinates(text: string): Coordinates | null {
  const match = COORDINATES.exec(text);
  if (match === null) return null;
  const pos = Number(match[2].replace(/,/g, ""));
  if (!Number.isSafeInteger(pos) || pos < 1) return null;
  return {
    chrom: match[1].toUpperCase(),
    pos,
    ref: match[3].toUpperCase(),
    alt: match[4].toUpperCase(),
  };
}

/** A position on GRCh38 with no alleles, which SpliceAI1 and Pangolin score with the reference
 *  sequence alone. */
export interface Position {
  /** The chromosome without a `chr` prefix, in upper case. */
  chrom: string;
  pos: number;
}

// The pattern of the Broad Institute's page for a position alone (`POSITION_ONLY_RE` of its
// index.html). It is held to the whole of the text there as here, so a variant with its alleles
// is never read as its position.
const POSITION = /^\s*(?:chr)?([0-9XYMT]{1,2})[-\p{Pd}\s:]+([0-9,]+)\s*$/iu;

/** The position that `text` writes with no alleles, as `chr8:140300616`, `8-140300616` or
 *  `8 140300616`, or null where the text is anything else. */
export function parsePosition(text: string): Position | null {
  const match = POSITION.exec(text);
  if (match === null) return null;
  const pos = Number(match[2].replace(/,/g, ""));
  if (!Number.isSafeInteger(pos) || pos < 1) return null;
  return { chrom: match[1].toUpperCase(), pos };
}

/** The position in words for a person: `chr8:140300616`. */
export function positionLabel({ chrom, pos }: Position): string {
  return `chr${chrom}:${pos}`;
}

/** The position as a prediction service is asked about it: `chrom-pos`. */
export function positionId({ chrom, pos }: Position): string {
  return `${chrom}-${pos}`;
}

/** The variant as every service of the look-up is asked about it: `chrom-pos-ref-alt`. */
export function variantId({ chrom, pos, ref, alt }: Coordinates): string {
  return `${chrom}-${pos}-${ref}-${alt}`;
}

/** The longest allele the page writes out whole. */
const SHOWN_ALLELE = 30;

function shownAllele(allele: string): string {
  return allele.length <= SHOWN_ALLELE
    ? allele
    : `${allele.slice(0, SHOWN_ALLELE)}… (${allele.length.toLocaleString("en")} bases)`;
}

/** The variant in words for a person: `chr8:140300616 T>G`, with a long allele cut short. */
export function variantLabel({ chrom, pos, ref, alt }: Coordinates): string {
  return `chr${chrom}:${pos} ${shownAllele(ref)}>${shownAllele(alt)}`;
}

/** The largest window that the Broad Institute's services take (`MAX_DISTANCE_LIMIT` of its page
 *  and its services). */
export const MAX_DISTANCE = 10_000;
export const DEFAULT_DISTANCE = 500;

/** One look-up, as the address holds it. */
export interface Lookup {
  /** The variant as typed. */
  variant: string;
  /** How far from the variant SpliceAI1 and Pangolin look, in bases. */
  distance: number;
  /** Whether SpliceAI1 and Pangolin mask the scores that strengthen an annotated site or weaken
   *  an unannotated one. */
  mask: boolean;
  /** Whether the tables of SpliceAI1 and Pangolin show the REF and ALT scores. */
  refAlt: boolean;
}

/** The look-up's form as a curator fills it in, and as a link fills it in for them. */
export interface FormFields {
  variant: string;
  /** The max distance as typed. */
  distance: string;
  mask: boolean;
  refAlt: boolean;
}

/** What a fragment asks for that this page does not offer. */
export type Unoffered = "genome" | "geneSet";

/** A fragment as the page reads it: the form it fills in, if it holds a variant, and what it asks
 *  for beyond what the page offers. */
export interface ReadFragment {
  fields: FormFields | null;
  unoffered: Unoffered[];
}

/** The max distance that `text` writes, or null where it is no whole number from 1 to
 *  `MAX_DISTANCE`. */
export function parseDistance(text: string): number | null {
  if (!/^\s*[0-9]{1,5}\s*$/.test(text)) return null;
  const distance = Number(text);
  return distance >= 1 && distance <= MAX_DISTANCE ? distance : null;
}

/** The longest text that is not coordinates and still goes to GeneBe: an HGVS name with its gene
 *  and protein change is well under it, and a paragraph pasted by mistake is over it. */
export const MAX_NAME_LENGTH = 200;

/** The look-up that a filled-in form asks for, or what is wrong with the form, in words for the
 *  person who filled it in. Nothing is sent anywhere for a form with a problem. */
export function lookupOf(
  fields: FormFields,
): { lookup: Lookup } | { problem: string } {
  const variant = fields.variant.trim();
  if (variant === "") return { problem: "Enter a variant." };
  const coordinates = parseCoordinates(variant);
  if (coordinates !== null && coordinates.ref === coordinates.alt) {
    return {
      problem:
        "REF and ALT are the same, so this is not a variant. The page did not look it up.",
    };
  }
  if (
    coordinates === null &&
    parsePosition(variant) === null &&
    (variant.length > MAX_NAME_LENGTH || /[\r\n]/.test(variant))
  ) {
    return {
      problem: `This text is not coordinates, and it is too long to be the name of a variant (over ${MAX_NAME_LENGTH} characters, or more than one line). The page did not send it to GeneBe.`,
    };
  }
  const distance = parseDistance(fields.distance);
  if (distance === null) {
    return {
      problem: `Max distance has to be a whole number from 1 to ${MAX_DISTANCE.toLocaleString("en")}.`,
    };
  }
  return {
    lookup: { variant, distance, mask: fields.mask, refAlt: fields.refAlt },
  };
}

/**
 * The fragment of the address for a look-up, with its `#`. It has the form of the Broad Institute's
 * page (`#variant=…&hg=38&bc=basic&distance=500&mask=0&ra=0`), so a link to one page can be
 * rewritten into a link to the other. A fragment is part of no request, so the variant reaches no
 * request log.
 */
export function fragmentOf(lookup: Lookup): string {
  const fields: [string, string][] = [
    ["variant", lookup.variant],
    ["hg", "38"],
    ["bc", "basic"],
    ["distance", String(lookup.distance)],
    ["mask", lookup.mask ? "1" : "0"],
    ["ra", lookup.refAlt ? "1" : "0"],
  ];
  return `#${fields.map(([name, value]) => `${name}=${encodeURIComponent(value)}`).join("&")}`;
}

/** The form that a fragment fills in. A fragment with no variant fills in none. A fragment without
 *  a distance gets the default, as on the Broad Institute's page; one with a distance carries it as
 *  written, for `lookupOf` to judge. */
export function readFragment(fragment: string): ReadFragment {
  // A plus is a plus here, as in an HGVS offset (c.672+1G>A), and never an encoded space.
  const fields = new URLSearchParams(
    fragment.replace(/^[#?]+/, "").replace(/\+/g, "%2B"),
  );
  const variant = (fields.get("variant") ?? "").trim();
  if (variant === "") return { fields: null, unoffered: [] };
  const unoffered: Unoffered[] = [];
  const genome = fields.get("hg");
  if (genome !== null && genome !== "38") unoffered.push("genome");
  if (fields.get("bc") === "comprehensive") unoffered.push("geneSet");
  return {
    fields: {
      variant,
      distance: fields.get("distance") ?? String(DEFAULT_DISTANCE),
      mask: fields.get("mask") === "1",
      refAlt: fields.get("ra") === "1",
    },
    unoffered,
  };
}
