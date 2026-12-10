// Where the reads view looks for a variant. A derived value, computed where it is shown and never
// stored (docs/design/document-widgets.md, "Widgets over live data carry references, not bytes").

/** A stretch of a chromosome, 1-based, both ends included. */
export interface Locus {
  chrom: string;
  start: number;
  end: number;
}

/** What the reads view needs of a variant to place itself. */
export interface LocatedVariant {
  chrom: string;
  pos: number;
  ref: string;
  alt: string;
  /** The last base a symbolic allele covers; 0 where `alt` is no symbolic allele. A structural
   *  variant covers the bases after `pos` up to `end`: the row of a call file has at `pos` the
   *  base before the variant. */
  end: number;
}

/** The uniparental disomy allele: a statement about a whole stretch's origin, which no read shows. */
const UPD = "<UPD>";

/** How many bases the view shows on each side of what it is centred on. */
const FLANK = 50;

/** A structural variant that covers no more bases than this is shown whole, in one view. */
const WHOLE_VIEW_SPAN = 300;

/** Whether the variant's alternate allele is a symbolic one: a structural variant or a disomy. */
export function isSymbolic(variant: LocatedVariant): boolean {
  return variant.alt.startsWith("<");
}

function around(chrom: string, first: number, last: number): Locus {
  return {
    chrom,
    start: Math.max(1, first - FLANK),
    end: last + FLANK,
  };
}

/** The stretches the reads view shows for `variant`. None for a uniparental disomy. One for a
 *  sequence variant: the bases its reference allele covers, from `pos` on, with `FLANK` bases on
 *  each side, so a single base gets 101 and a longer allele more. The stretch is that of the
 *  variant as the record states it and is not moved onto the bases an insertion or a deletion
 *  changes: whoever writes the record spells the variant, and the view does not spell it again.
 *  Two for a structural variant that covers more than `WHOLE_VIEW_SPAN` bases: the base at `pos`,
 *  after which its first base lies, and its last base at `end`, each with the same flanks; a
 *  shorter one is shown in one, from `pos` to `end`. */
export function readsLoci(variant: LocatedVariant): Locus[] {
  const { chrom, pos, ref, alt, end } = variant;
  if (alt === UPD) return [];
  if (!isSymbolic(variant)) {
    return [around(chrom, pos, pos + ref.length - 1)];
  }
  if (end - pos <= WHOLE_VIEW_SPAN) return [around(chrom, pos, end)];
  return [around(chrom, pos, pos), around(chrom, end, end)];
}

const grouped = new Intl.NumberFormat("en-US");

/** A locus as a person reads it: `chr5:49,999,950-50,000,050`. */
export function locusText(locus: Locus): string {
  return `${locus.chrom}:${grouped.format(locus.start)}-${grouped.format(locus.end)}`;
}

/** A locus as igv.js takes it: no separators in the numbers. */
export function locusQuery(locus: Locus): string {
  return `${locus.chrom}:${locus.start}-${locus.end}`;
}
