// How a score is shaded. Both sections of the look-up shade in the same three steps, each at its
// own model's cut-offs, so two scores in one shade are equally strong by Illumina's equivalence of
// its two models (docs/design/splice-lookup.md §"Two models kept apart").

/** The scores from which a model's three shades start, weakest first. */
export type CutOffs = readonly [number, number, number];

/** SpliceAI2's, which Illumina equates with SpliceAI1's 0.2, 0.5 and 0.8. */
export const SPLICEAI2_CUT_OFFS: CutOffs = [0.1, 0.25, 0.5];
/** The cut-offs of the Broad Institute's page, for SpliceAI1 and Pangolin alike. */
export const BROAD_CUT_OFFS: CutOffs = [0.2, 0.5, 0.8];

/** No shade, or the first, second or third. */
export type Shade = 0 | 1 | 2 | 3;

/** A score as a table shows it: its size to two decimals. */
export function shownScore(score: number): string {
  return Math.abs(score).toFixed(2);
}

/** The shade of `score` at `cutOffs`. The score is rounded to the two decimals it is shown with
 *  first, so a cell that reads 0.20 is shaded as 0.20. */
export function shadeOf(score: number, cutOffs: CutOffs): Shade {
  const shown = Number(shownScore(score));
  if (shown >= cutOffs[2]) return 3;
  if (shown >= cutOffs[1]) return 2;
  if (shown >= cutOffs[0]) return 1;
  return 0;
}

/** Whether a table shows `score` as 0.00. */
export function showsAsZero(score: number): boolean {
  return Number(shownScore(score)) < 0.01;
}

/** The class that gives a cell its shade (globals.css, `--color-splice-shade-*`). */
export const SHADE_CLASS: Record<Shade, string> = {
  0: "",
  1: "bg-splice-shade-1",
  2: "bg-splice-shade-2",
  3: "bg-splice-shade-3",
};

/** The same steps as strokes on the genome view's canvas, which reads no stylesheet, and the grey
 *  of a bar below the first. The first equals `status-done-dot` and the third `path-swatch` of
 *  globals.css by value. */
export const BAR_COLOURS = {
  below: "#aaa49b",
  steps: ["#4f8a5b", "#d9a21f", "#c0392b"],
} as const;
