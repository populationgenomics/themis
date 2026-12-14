/*
 * The MIT License (MIT)
 *
 * Copyright (c) 2014 Broad Institute
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in
 * all copies or substantial portions of the Software.
 *
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
 * THE SOFTWARE.
 */

// The `spliceprediction` track of the genome view: a port of
// js/feature/splicePredictionTrack.js of https://github.com/bw2/igv.js (branch
// splice_prediction_track, commit c856aee07a538de3dfb94891d9f78f14952ac396), the track that the
// Broad Institute's SpliceAI-lookup page draws its score panels with. The pinned igv.js has no such
// track, so the class is made here from igv.js's own base class and registered with it
// (components/widgets/reads/igv.ts).
//
// Changed from the original:
// - TypeScript, and a class made by a function from the base class that igv.js exports at run
//   time, where the original imports the base class from igv.js's source.
// - A track is given marks, each a position with a letter and its scores, where the original reads
//   one tool's field names (`RA`, `AA`, `SL_REF`, …) off the service's answer and branches on the
//   tool's name. Which positions of an answer become marks is decided in genome-tracks.ts.
// - The cut-offs and colours of the bars are the track's configuration, where the original fixes
//   0.2, 0.5 and 0.8, so that SpliceAI2's panel is shaded at its own cut-offs.
// - What is drawn is worked out by functions that take no canvas (`drawnMarks`, `barOf`,
//   `rawGlyphsOf`), which the tests call; `draw` only paints what they return.
// - The axis is painted here, because igv.js does not export the function the original calls for
//   it, and its words are in sentence case in the page's font.
// - A strip at the top of the track stays empty (`top`), because igv.js draws the track's name over
//   the track's top left corner, where the original lets the name cover a site.
// - A bar's length is scaled to the room that its letter and its number leave in half the track,
//   where the original takes 65% of half the track whatever the track's height, which cuts a
//   number off in a track shorter than the original's 200 pixels.
// - The distances between a bar, its letter and its number are fixed numbers of pixels
//   (`LABEL_HEIGHT`), where the original measures a line of whichever font the canvas last had.
// - Both letters of a site in a `raw` track are drawn on the site's x. The original moves the
//   reference letter 2 pixels right where the two letters lie over each other.
// - A `raw` or `reference` track has one scale for its letters, its guide lines and its axis
//   (`scoreY`): the scores from 0 to 1 over the area less half a letter at either edge. The
//   original draws the lines and the axis over the whole area and moves a letter that would leave
//   the area back into it, so every score under about 0.07 or over about 0.93 has one height.
// - The reference score's number in a `raw` track moves off the alternate letter where the
//   original writes it over that letter, and the line that joins a site's two letters is worked
//   out with them (`rawGlyphsOf`).
// - The original's pop-up code and its unused jQuery import are gone: the view keeps igv.js's
//   pop-ups off.

import type {
  OwnTrackType,
  TrackBaseClass,
} from "@/components/widgets/reads/igv";

/** The letter drawn at a site: a splice acceptor, a splice donor, or a splice site of Pangolin's,
 *  which tells the two apart no further. */
export type SiteLetter = "A" | "D" | "P";

/** One site of a track: a position, 1-based, and its scores with the reference and with the
 *  alternate allele. */
export interface SpliceMark {
  pos: number;
  letter: SiteLetter;
  ref: number;
  alt: number;
}

/** The scores from which a bar takes each of the three colours, weakest first. */
export type BarCutOffs = readonly [number, number, number];

/** The colours of a bar: below the first cut-off, and from each cut-off on. */
export interface BarColours {
  below: string;
  steps: readonly [string, string, string];
}

/** What a `spliceprediction` track is configured with, beside the name and height of any track. */
export interface SplicePredictionConfig {
  /** The track's height, which is also the height of its content. */
  height: number;
  /** The height of the strip at the track's top that stays empty for the track's name. */
  top: number;
  /** `delta` draws a bar for each site's change, upwards for a gain and downwards for a loss.
   *  `raw` draws each site's two scores, with the reference and with the alternate allele.
   *  `reference` draws each site's score with the reference sequence and reads no other. */
  mode: TrackMode;
  /** The strand of the transcript the marks are of, which decides the side of its base that a
   *  site is drawn on. */
  strand: "+" | "-";
  /** The contig the marks lie on, as the genome names it. */
  chr: string;
  marks: readonly SpliceMark[];
  cutOffs: BarCutOffs;
  colours: BarColours;
  /** The words along the axis: the model and what the panel shows of it. */
  axisLabel: string;
  /** Whether a bar's number keeps the sign of a loss, as Pangolin's does on the Broad Institute's
   *  page, or shows the size alone. */
  signedLabels: boolean;
  /** The font of the page, for the track's letters and numbers. */
  fontFamily: string;
}

/** What a track draws of its marks. */
export type TrackMode = "delta" | "raw" | "reference";

/** A change smaller than this, rounded to two decimals, is not drawn. */
const DRAWN_FROM = 0.01;

/** The colours of the two alleles' scores in a `raw` track, as on the Broad Institute's page. */
export const REFERENCE_COLOUR = "#0000B4";
export const ALTERNATE_COLOUR = "#05d0d2";

const AXIS_COLOUR = "#777777";
const INK = "#1c1b1a";
/** The lowest area of a track that has an axis: the room the axis's words take. */
const AXIS_FROM = 90;

function round2(value: number): number {
  return Number(value.toFixed(2));
}

/** The marks of a track that are drawn: in a `delta` track those whose change rounds to 0.01 or
 *  more in size, in a `raw` track those with a score of 0.01 or more with either allele, in a
 *  `reference` track those with a reference score of 0.01 or more. */
export function drawnMarks(
  marks: readonly SpliceMark[],
  mode: TrackMode,
): SpliceMark[] {
  const drawn = (score: number): boolean =>
    Math.abs(round2(score)) >= DRAWN_FROM;
  return marks.filter((mark) =>
    mode === "delta"
      ? drawn(mark.alt - mark.ref)
      : mode === "raw"
        ? drawn(mark.alt) || drawn(mark.ref)
        : drawn(mark.ref),
  );
}

/** The colour of a bar for a change of `delta`: by its size, rounded to two decimals. */
export function barColour(
  delta: number,
  cutOffs: BarCutOffs,
  colours: BarColours,
): string {
  const size = Math.abs(round2(delta));
  if (size >= cutOffs[2]) return colours.steps[2];
  if (size >= cutOffs[1]) return colours.steps[1];
  if (size >= cutOffs[0]) return colours.steps[0];
  return colours.below;
}

/** How far left of a position's right edge a site is drawn, in bases: a donor on the plus strand
 *  and an acceptor on the minus strand lie at the right edge of their base, the other two at its
 *  left edge, and a site of Pangolin's at its middle. */
export function siteShift(letter: SiteLetter, strand: "+" | "-"): number {
  if (letter === "P") return 0.5;
  if (letter === "D") return strand === "-" ? 1 : 0;
  return strand === "-" ? 0 : 1;
}

/** Where a mark is drawn across a view that starts at `bpStart`, 0-based, at `bpPerPixel`. */
export function markX(
  mark: Pick<SpliceMark, "pos" | "letter">,
  strand: "+" | "-",
  bpStart: number,
  bpPerPixel: number,
): number {
  return (mark.pos - bpStart - siteShift(mark.letter, strand)) / bpPerPixel;
}

/** How a letter is turned: upright for an acceptor that gains and on its head for one that loses,
 *  and a donor on its side, one way for a gain and the other for a loss. */
export function letterRotation(letter: SiteLetter, gain: boolean): number {
  if (gain) return letter === "A" ? 0 : -Math.PI / 2;
  return letter === "A" ? Math.PI : Math.PI / 2;
}

/** How far from a bar's end the middle of its letter and of its number lie, in letter heights, as
 *  in the original. */
const LETTER_OFFSET = 1.5;
const NUMBER_OFFSET = 4;
/** The room a bar's letter and number take beyond the bar's end, in letter heights: to the
 *  number's middle, and half a line of text more. */
const LABEL_ROOM = NUMBER_OFFSET + 1;

/** The unit of the distances between a site's bar, letter and number, in pixels: half a line of
 *  9pt sans-serif, which is what the original measures off its canvas for all but a tile's first
 *  site. A fixed number, because the page's font has a taller line than its letters need, which
 *  would move a number far from its letter. */
export const LABEL_HEIGHT = 6.7;

/** The part of a track that scores are drawn in: from `top`, under the strip kept for the track's
 *  name, over `height`. `labelHeight` is the unit of the distances around a site. */
export interface ScoreArea {
  bpStart: number;
  bpPerPixel: number;
  top: number;
  height: number;
  labelHeight: number;
}

/** A bar of a `delta` track. */
export interface Bar {
  x: number;
  /** The zero line and the bar's end, from the top of the track. */
  yBase: number;
  yEnd: number;
  /** The middle of the letter and of the number at the bar's end, from the top of the track. */
  yLetter: number;
  yLabel: number;
  colour: string;
  width: number;
  letter: SiteLetter;
  rotation: number;
  /** The number at the bar's end. */
  label: string;
}

/** The bar of one mark in a `delta` track. The zero line is the middle of the area, and a change
 *  of 1 takes what half the area leaves beside the bar's letter and number. Both lie inside the
 *  area whatever the change, where half the area has the room for them at all. */
export function barOf(
  mark: SpliceMark,
  config: Pick<
    SplicePredictionConfig,
    "strand" | "cutOffs" | "colours" | "signedLabels"
  >,
  area: ScoreArea,
): Bar {
  const delta = round2(mark.alt - mark.ref);
  const gain = delta >= 0;
  const side = gain ? -1 : 1;
  const half = area.height / 2;
  const reach = Math.max(0, half - LABEL_ROOM * area.labelHeight);
  const yBase = area.top + half;
  const yEnd = yBase - Math.max(-1, Math.min(1, delta)) * reach;
  return {
    x: markX(mark, config.strand, area.bpStart, area.bpPerPixel),
    yBase,
    yEnd,
    yLetter: yEnd + side * LETTER_OFFSET * area.labelHeight,
    yLabel: yEnd + side * NUMBER_OFFSET * area.labelHeight,
    colour: barColour(delta, config.cutOffs, config.colours),
    width: Math.max(0.5, 1 / area.bpPerPixel),
    letter: mark.letter,
    rotation: letterRotation(mark.letter, gain),
    label: String(
      Number((config.signedLabels ? delta : Math.abs(delta)).toFixed(2)),
    ),
  };
}

/** Where a score lies down the area of a `raw` or a `reference` track, from the top of the track:
 *  a score of 1 half a letter under the area's top and a score of 0 half a letter over its bottom,
 *  so a letter at either end lies inside the area, and every score between has its own place. The
 *  track's guide lines and its axis lie by the same scale. */
function scoreY(
  score: number,
  area: Pick<ScoreArea, "top" | "height" | "labelHeight">,
): number {
  return (
    area.top +
    area.labelHeight +
    (area.height - 2 * area.labelHeight) * (1 - score)
  );
}

/** How far from the middle of a letter the middle of its number lies in a `raw` track, and how
 *  much of that each of the two takes, in letter heights. */
const RAW_NUMBER_OFFSET = 2.6;
const RAW_GLYPH_ROOM = RAW_NUMBER_OFFSET / 2;

/** The two letters of one mark in a `raw` track, the reference score's number and the line
 *  between the letters. Both letters are drawn on `x`, the reference one over the alternate
 *  one. */
export interface RawGlyphs {
  x: number;
  /** Where the letter of each allele's score is drawn, from the top of the track. */
  yRef: number;
  yAlt: number;
  /** The reference score's number and where it is drawn. */
  refLabel: string;
  yRefLabel: number;
  rotation: number;
  /** The two ends of the dashed line that joins the letters, or null where they are too close
   *  for one. */
  join: { from: number; to: number } | null;
}

/** The glyphs of one mark in a `raw` track, each letter at its score (`scoreY`). The reference
 *  score's number stands beside the reference letter on the side of the area's middle. Where it
 *  would lie on the alternate letter there, it stands on the letter's other side, or, where that
 *  is outside the area, beyond the alternate letter. */
export function rawGlyphsOf(
  mark: SpliceMark,
  strand: "+" | "-",
  area: ScoreArea,
): RawGlyphs {
  const yAlt = scoreY(mark.alt, area);
  const yRef = scoreY(mark.ref, area);
  const offset = RAW_NUMBER_OFFSET * area.labelHeight;
  const inward = mark.ref > 0.5 ? 1 : -1;
  const onAlternate = (y: number): boolean =>
    Math.abs(yAlt - y) < 2 * area.labelHeight;
  const inside = (y: number): boolean =>
    y >= scoreY(1, area) && y <= scoreY(0, area);
  let yRefLabel = yRef + inward * offset;
  if (onAlternate(yRefLabel)) {
    const outward = yRef - inward * offset;
    // A number that lies on the alternate letter has that letter on its own side of the
    // reference letter, so the place beyond the alternate letter is further the same way.
    yRefLabel = inside(outward) ? outward : yAlt + inward * offset;
  }
  // The line ends at the number where the number stands between the two letters.
  const between = (yRefLabel - yAlt) * (yRefLabel - yRef) < 0;
  const end = between ? yRefLabel : yRef;
  const room = RAW_GLYPH_ROOM * area.labelHeight;
  return {
    x: markX(mark, strand, area.bpStart, area.bpPerPixel),
    yRef,
    yAlt,
    refLabel: String(Number(Math.abs(mark.ref).toFixed(2))),
    yRefLabel,
    rotation: letterRotation(mark.letter, round2(mark.alt - mark.ref) >= 0),
    join:
      Math.abs(yAlt - end) > 2 * room
        ? { from: Math.min(yAlt, end) + room, to: Math.max(yAlt, end) - room }
        : null,
  };
}

/** A track's features as igv.js filters and hands them back: a mark with the interval igv.js keeps
 *  a feature by. */
interface MarkFeature extends SpliceMark {
  chr: string;
  start: number;
  end: number;
}

/** What igv.js hands `draw`. */
interface DrawOptions {
  context: CanvasRenderingContext2D;
  features?: MarkFeature[];
  bpStart: number;
  bpPerPixel: number;
  pixelWidth: number;
  pixelHeight: number;
  pixelTop: number;
}

function line(
  ctx: CanvasRenderingContext2D,
  x0: number,
  y0: number,
  x1: number,
  y1: number,
  width: number,
  colour: string,
  dashed: boolean,
): void {
  ctx.lineWidth = width;
  ctx.strokeStyle = colour;
  ctx.beginPath();
  ctx.moveTo(x0, y0);
  ctx.setLineDash(dashed ? [3, 4] : []);
  ctx.lineTo(x1, y1);
  ctx.stroke();
}

function text(
  ctx: CanvasRenderingContext2D,
  value: string,
  x: number,
  y: number,
  colour: string,
  font: string,
  rotation: number,
): void {
  ctx.fillStyle = colour;
  ctx.textAlign = "center";
  ctx.font = font;
  const measured = ctx.measureText(value);
  const centre =
    (measured.fontBoundingBoxAscent - measured.fontBoundingBoxDescent) / 2;
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate(rotation);
  ctx.fillText(value, 0, centre);
  ctx.restore();
}

/** The `spliceprediction` track's class, made from igv.js's base class of a track. That class's
 *  constructor calls `init`, so the fields are set there and none is declared with a value, which
 *  would be set after `init` ran. */
export function splicePredictionTrackClass(
  TrackBase: TrackBaseClass,
): TrackBaseClass {
  return class SplicePredictionTrack extends TrackBase {
    declare type: string;
    declare height: number;
    declare splice: SplicePredictionConfig;
    declare features: MarkFeature[];
    declare dataRange: { min: number; max: number };

    init(config: object): void {
      super.init(config);
      const splice = config as SplicePredictionConfig;
      this.type = "spliceprediction";
      this.height = splice.height;
      this.splice = splice;
      this.features = drawnMarks(splice.marks, splice.mode).map((mark) => ({
        ...mark,
        chr: splice.chr,
        start: mark.pos,
        end: mark.pos,
      }));
      this.dataRange =
        splice.mode === "delta" ? { min: -1, max: 1 } : { min: 0, max: 1 };
    }

    get supportsWholeGenome(): boolean {
      return false;
    }

    async getFeatures(
      chr: string,
      start: number,
      end: number,
    ): Promise<MarkFeature[]> {
      return this.features.filter(
        (feature) =>
          feature.chr === chr && feature.start <= end && feature.end >= start,
      );
    }

    /** The height the track's content needs, which is the track's own. */
    computePixelHeight(): number {
      return this.height;
    }

    /** The axis beside the track: the range's two ends, and what the panel shows. A track too
     *  short for the words, which is one with no site to draw, has no axis. */
    paintAxis(
      ctx: CanvasRenderingContext2D,
      pixelWidth: number,
      pixelHeight: number,
    ): void {
      const { mode, axisLabel, fontFamily, top } = this.splice;
      ctx.fillStyle = "white";
      ctx.fillRect(0, 0, pixelWidth, pixelHeight);
      const height = pixelHeight - top;
      if (height < AXIS_FROM) return;
      const xAxis = pixelWidth - 6;
      const { min, max } = this.dataRange;
      const area = { top, height, labelHeight: LABEL_HEIGHT };
      const ends =
        mode === "delta"
          ? ([
              [top, max, "top"],
              [pixelHeight - 1, min, "bottom"],
            ] as const)
          : ([
              [scoreY(max, area), max, "middle"],
              [scoreY(min, area), min, "middle"],
            ] as const);
      line(ctx, xAxis, ends[0][0], xAxis, ends[1][0], 1, AXIS_COLOUR, false);
      for (const [y, value, baseline] of ends) {
        line(ctx, xAxis - 5, y, xAxis, y, 1, AXIS_COLOUR, false);
        ctx.fillStyle = INK;
        ctx.font = `10px ${fontFamily}`;
        ctx.textAlign = "right";
        ctx.textBaseline = baseline;
        ctx.fillText(String(value), xAxis - 7, y);
      }
      ctx.textBaseline = "alphabetic";
      if (mode === "delta") {
        for (const [word, share] of [
          ["gain", 0.25],
          ["loss", 0.75],
        ] as const) {
          text(
            ctx,
            word,
            pixelWidth - 26,
            top + height * share,
            INK,
            `600 11px ${fontFamily}`,
            -Math.PI / 2,
          );
        }
      }
      text(
        ctx,
        axisLabel,
        12,
        top + height / 2,
        INK,
        `12px ${fontFamily}`,
        -Math.PI / 2,
      );
    }

    draw(options: DrawOptions): void {
      const {
        context: ctx,
        pixelWidth,
        pixelHeight,
        bpStart,
        bpPerPixel,
      } = options;
      const { mode, strand, cutOffs, colours, fontFamily, top } = this.splice;
      ctx.fillStyle = "white";
      ctx.fillRect(0, options.pixelTop, pixelWidth, pixelHeight);
      const height = pixelHeight - top;
      const area: ScoreArea = {
        bpStart,
        bpPerPixel,
        top,
        height,
        labelHeight: LABEL_HEIGHT,
      };
      const across = (y: number, colour: string, dashed: boolean): void =>
        line(ctx, 0, y, pixelWidth, y, 0.5, colour, dashed);

      if (mode === "delta") {
        across(top + height / 2, AXIS_COLOUR, false);
      } else {
        across(scoreY(1, area), AXIS_COLOUR, false);
        across(scoreY(0, area), AXIS_COLOUR, false);
        cutOffs.forEach((cutOff, step) => {
          across(scoreY(cutOff, area), colours.steps[step], true);
        });
      }

      const bpEnd = bpStart + pixelWidth * bpPerPixel + 1;
      const letterFont = `10pt ${fontFamily}`;
      const numberFont = `9pt ${fontFamily}`;
      for (const mark of options.features ?? []) {
        if (mark.end < bpStart || mark.start > bpEnd) continue;
        if (mode === "delta") {
          const bar = barOf(mark, this.splice, area);
          line(
            ctx,
            bar.x,
            bar.yBase,
            bar.x,
            bar.yEnd,
            bar.width,
            bar.colour,
            false,
          );
          text(
            ctx,
            bar.letter,
            bar.x,
            bar.yLetter,
            INK,
            bar.width > 1 ? `bold ${letterFont}` : letterFont,
            bar.rotation,
          );
          text(ctx, bar.label, bar.x, bar.yLabel, INK, numberFont, 0);
          continue;
        }
        // A `reference` track draws the letter as a `raw` track draws it for a score that the
        // alternate allele leaves as it is: upright at the reference score, with its number.
        const glyphs = rawGlyphsOf(
          mode === "reference" ? { ...mark, alt: mark.ref } : mark,
          strand,
          area,
        );
        const letter = (y: number, colour: string): void =>
          text(
            ctx,
            mark.letter,
            glyphs.x,
            y,
            colour,
            `bold ${letterFont}`,
            glyphs.rotation,
          );
        if (mode === "raw") letter(glyphs.yAlt, ALTERNATE_COLOUR);
        text(
          ctx,
          glyphs.refLabel,
          glyphs.x,
          glyphs.yRefLabel,
          REFERENCE_COLOUR,
          numberFont,
          0,
        );
        if (mode === "raw" && glyphs.join !== null) {
          line(
            ctx,
            glyphs.x,
            glyphs.join.from,
            glyphs.x,
            glyphs.join.to,
            1,
            REFERENCE_COLOUR,
            true,
          );
        }
        letter(glyphs.yRef, REFERENCE_COLOUR);
      }
    }

    /** No feature answers a click: the view keeps igv.js's pop-ups off. */
    popupData(): never[] {
      return [];
    }
  };
}

/** The track type as the view adds it to igv.js. */
export const SPLICE_PREDICTION_TRACK: OwnTrackType = {
  type: "spliceprediction",
  classFrom: splicePredictionTrackClass,
};
