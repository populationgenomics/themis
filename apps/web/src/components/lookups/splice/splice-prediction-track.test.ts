import { describe, expect, test } from "bun:test";
import {
  type OwnTrackType,
  registerOwnTracks,
  type TrackBaseClass,
} from "@/components/widgets/reads/igv";
import { BAR_COLOURS, BROAD_CUT_OFFS, SPLICEAI2_CUT_OFFS } from "./shading";
import {
  barColour,
  barOf,
  drawnMarks,
  letterRotation,
  markX,
  rawGlyphsOf,
  SPLICE_PREDICTION_TRACK,
  type SpliceMark,
  type SplicePredictionConfig,
  siteShift,
} from "./splice-prediction-track";

// What the `spliceprediction` track decides to draw, worked out without a canvas: which marks,
// where, in which colour and turned which way; and what the track then writes on a canvas that
// records it.

const mark = (
  ref: number,
  alt: number,
  letter: SpliceMark["letter"] = "A",
  pos = 1000,
): SpliceMark => ({ pos, letter, ref, alt });

describe("which marks a track draws", () => {
  test.each([
    ["a change of 0.01", mark(0.5, 0.51), true],
    ["a change that rounds up to 0.01", mark(0.5, 0.505), true],
    ["a loss of 0.01", mark(0.51, 0.5), true],
    ["a change that rounds to 0.00", mark(0.5, 0.504), false],
    ["no change at a strong site", mark(0.99, 0.99), false],
  ])("a delta track draws %s: %p", (_, one, drawn) => {
    expect(drawnMarks([one], "delta")).toHaveLength(drawn ? 1 : 0);
  });

  test.each([
    ["a site scored 0.01 with the reference allele alone", mark(0.01, 0), true],
    ["a site scored 0.01 with the alternate allele alone", mark(0, 0.01), true],
    ["an unchanged strong site", mark(0.99, 0.99), true],
    ["a site scored 0.004 with both", mark(0.004, 0.004), false],
  ])("a raw track draws %s: %p", (_, one, drawn) => {
    expect(drawnMarks([one], "raw")).toHaveLength(drawn ? 1 : 0);
  });

  test.each([
    ["a site scored 0.01 with the reference sequence", mark(0.01, 0), true],
    [
      "a site scored with the alternate allele alone, which it does not read",
      mark(0, 0.9),
      false,
    ],
    ["a site scored 0.004 with the reference sequence", mark(0.004, 0), false],
  ])("a reference track draws %s: %p", (_, one, drawn) => {
    expect(drawnMarks([one], "reference")).toHaveLength(drawn ? 1 : 0);
  });
});

describe("the colour of a bar", () => {
  const [first, second, third] = BAR_COLOURS.steps;

  test.each([
    [0.19, BAR_COLOURS.below],
    [0.2, first],
    [0.196, first],
    [0.49, first],
    [0.5, second],
    [0.79, second],
    [0.8, third],
    [1, third],
    [-0.8, third],
    [-0.2, first],
  ])(
    "at the Broad Institute's cut-offs, a change of %p is %p",
    (delta, colour) => {
      expect(barColour(delta, BROAD_CUT_OFFS, BAR_COLOURS)).toBe(colour);
    },
  );

  test.each([
    [0.09, BAR_COLOURS.below],
    [0.1, first],
    [0.24, first],
    [0.25, second],
    [0.49, second],
    [0.5, third],
    [-0.25, second],
  ])("at SpliceAI2's cut-offs, a change of %p is %p", (delta, colour) => {
    expect(barColour(delta, SPLICEAI2_CUT_OFFS, BAR_COLOURS)).toBe(colour);
  });

  test("the same change takes a stronger colour on SpliceAI2's scale than on SpliceAI1's", () => {
    expect(barColour(0.3, SPLICEAI2_CUT_OFFS, BAR_COLOURS)).toBe(second);
    expect(barColour(0.3, BROAD_CUT_OFFS, BAR_COLOURS)).toBe(first);
  });
});

describe("where a site is drawn", () => {
  test.each<[SpliceMark["letter"], "+" | "-", number]>([
    ["D", "+", 0],
    ["D", "-", 1],
    ["A", "+", 1],
    ["A", "-", 0],
    ["P", "+", 0.5],
    ["P", "-", 0.5],
  ])(
    "a %s on the %s strand lies %p bases left of its base's right edge",
    (letter, strand, shift) => {
      expect(siteShift(letter, strand)).toBe(shift);
    },
  );

  test("across a view, by its position and the view's scale", () => {
    // Base 1000 ends at 1000 on the 0-based axis; at two bases a pixel from 900, that is x = 50.
    expect(markX({ pos: 1000, letter: "D" }, "+", 900, 2)).toBe(50);
    expect(markX({ pos: 1000, letter: "A" }, "+", 900, 2)).toBe(49.5);
  });
});

describe("how a letter is turned", () => {
  test.each<[SpliceMark["letter"], boolean, number]>([
    ["A", true, 0],
    ["A", false, Math.PI],
    ["D", true, -Math.PI / 2],
    ["D", false, Math.PI / 2],
  ])("%s for a gain of %p is turned by %p", (letter, gain, rotation) => {
    expect(letterRotation(letter, gain)).toBe(rotation);
  });
});

describe("a bar of a delta track", () => {
  const config = {
    strand: "+" as const,
    cutOffs: BROAD_CUT_OFFS,
    colours: BAR_COLOURS,
    signedLabels: false,
  };
  // An area of 200 pixels under a strip of 20: the zero line is at 120, and a change of 1 takes
  // the 100 pixels of half the area less the 50 that the letter and the number need.
  const view = {
    bpStart: 900,
    bpPerPixel: 1,
    top: 20,
    height: 200,
    labelHeight: 10,
  };

  test("rises from the middle of the area for a gain, with its letter and then its number over its end", () => {
    const bar = barOf(mark(0, 1, "D"), config, view);
    expect(bar.yBase).toBe(120);
    expect(bar.yEnd).toBe(70);
    expect(bar.yLetter).toBe(55);
    expect(bar.yLabel).toBe(30);
    expect(bar.label).toBe("1");
  });

  test("falls for a loss, with its letter and its number under its end, and shows the loss's size without its sign", () => {
    const bar = barOf(mark(0.9, 0.28, "D"), config, view);
    expect(bar.yEnd).toBeCloseTo(120 + 0.62 * 50);
    expect(bar.yLetter).toBeCloseTo(120 + 0.62 * 50 + 15);
    expect(bar.yLabel).toBeCloseTo(120 + 0.62 * 50 + 40);
    expect(bar.label).toBe("0.62");
    expect(bar.colour).toBe(BAR_COLOURS.steps[1]);
  });

  test.each([
    ["a gain of 1", 0, 1],
    ["a loss of 1", 1, 0],
  ])(
    "keeps the number of %s a line's half height inside the area, down to an area that has just the room for it",
    (_, ref, alt) => {
      for (const height of [100, 120, 200]) {
        const bar = barOf(mark(ref, alt), config, { ...view, height });
        expect(bar.yLabel - view.labelHeight).toBeGreaterThanOrEqual(view.top);
        expect(bar.yLabel + view.labelHeight).toBeLessThanOrEqual(
          view.top + height,
        );
      }
    },
  );

  test("keeps the sign of a loss in its number where the track is Pangolin's", () => {
    const bar = barOf(
      mark(0.9, 0.05, "P"),
      { ...config, signedLabels: true },
      view,
    );
    expect(bar.label).toBe("-0.85");
  });

  test("is at least half a pixel wide, and as wide as a base once a base is wider", () => {
    expect(barOf(mark(0, 1), config, { ...view, bpPerPixel: 10 }).width).toBe(
      0.5,
    );
    expect(barOf(mark(0, 1), config, { ...view, bpPerPixel: 0.25 }).width).toBe(
      4,
    );
  });
});

describe("the two letters of a raw track", () => {
  const view = {
    bpStart: 900,
    bpPerPixel: 1,
    top: 20,
    height: 100,
    labelHeight: 6,
  };

  // The area runs from 20 to 120, and a letter of 6 pixels' half height at a score of 1 or 0 lies
  // inside it: the scores from 1 to 0 run from 26 to 114, 88 pixels.
  test.each([
    [1, 26],
    [0.5, 70],
    [0.25, 92],
    [0.06, 108.72],
    [0.01, 113.12],
    [0, 114],
  ])(
    "stand at each allele's score, each score at its own height: %p at %p",
    (score, y) => {
      const glyphs = rawGlyphsOf(mark(score, score, "A"), "+", view);
      expect(glyphs.yRef).toBeCloseTo(y, 6);
      expect(glyphs.yAlt).toBeCloseTo(y, 6);
    },
  );

  test("state the reference score as their number", () => {
    expect(rawGlyphsOf(mark(0.934, 0.2), "+", view).refLabel).toBe("0.93");
  });

  test.each([
    ["under a high reference score", mark(0.9, 0.1), 50.4],
    ["over a low reference score", mark(0.4, 0.9), 63.2],
    [
      "on the reference letter's other side where it would lie on the alternate letter",
      mark(0.3, 0.5),
      103.2,
    ],
    [
      "beyond the alternate letter where the reference letter's other side is under the area",
      mark(0, 0.3),
      72,
    ],
    [
      "beyond the alternate letter where the reference letter's other side is over the area",
      mark(1, 0.7),
      68,
    ],
  ])("have the reference score's number %s", (_, one, y) => {
    expect(rawGlyphsOf(one, "+", view).yRefLabel).toBeCloseTo(y, 6);
  });

  test("keep a gained site's number off its alternate letter, a letter's height or more away", () => {
    const glyphs = rawGlyphsOf(mark(0, 0.06), "+", view);
    expect(glyphs.yRef).toBeCloseTo(114, 6);
    expect(glyphs.yAlt).toBeCloseTo(108.72, 6);
    expect(glyphs.yRefLabel).toBeCloseTo(93.12, 6);
  });

  test.each([
    [
      "from the alternate letter to the number that stands between the letters",
      mark(0.9, 0.1),
      { from: 58.2, to: 97.4 },
    ],
    [
      "from letter to letter where the number stands beyond the alternate letter",
      mark(0, 0.3),
      { from: 95.4, to: 106.2 },
    ],
  ])("are joined by a line %s", (_, one, join) => {
    const glyphs = rawGlyphsOf(one, "+", view);
    expect(glyphs.join?.from).toBeCloseTo(join.from, 6);
    expect(glyphs.join?.to).toBeCloseTo(join.to, 6);
  });

  test.each([
    ["the two scores are close", mark(0.5, 0.52, "D")],
    ["the two scores are the same", mark(0.98, 0.98, "D")],
  ])("are joined by no line where %s", (_, one) => {
    expect(rawGlyphsOf(one, "+", view).join).toBeNull();
  });
});

/** One text a track wrote: where its middle is across the canvas, its baseline, its colour, and
 *  the angle the canvas was turned by. */
interface Written {
  text: string;
  x: number;
  baseline: number;
  colour: string;
  turn: number;
}

/** One line a track drew: its two ends as [x, y], to two decimals, its colour, and whether it is
 *  dashed. */
interface Line {
  from: [number, number];
  to: [number, number];
  colour: string;
  dashed: boolean;
}

/** A canvas that records each text written on it and each line drawn on it, as far as the track
 *  draws: the track moves the origin to a text's place, turns the canvas and writes at the
 *  origin. */
function recordingCanvas(): {
  context: CanvasRenderingContext2D;
  written: Written[];
  lines: Line[];
} {
  const written: Written[] = [];
  const lines: Line[] = [];
  const two = (value: number): number => Number(value.toFixed(2));
  let from: [number, number] = [0, 0];
  let dashed = false;
  let origin = { x: 0, y: 0 };
  let turn = 0;
  const saved: { origin: { x: number; y: number }; turn: number }[] = [];
  const context = {
    fillStyle: "",
    strokeStyle: "",
    font: "",
    textAlign: "",
    textBaseline: "",
    lineWidth: 1,
    fillRect() {},
    beginPath() {},
    moveTo(x: number, y: number) {
      from = [two(x), two(y)];
    },
    lineTo(x: number, y: number) {
      lines.push({
        from,
        to: [two(x), two(y)],
        colour: this.strokeStyle,
        dashed,
      });
    },
    stroke() {},
    setLineDash(pattern: number[]) {
      dashed = pattern.length > 0;
    },
    measureText: () => ({
      fontBoundingBoxAscent: 12,
      fontBoundingBoxDescent: 4,
    }),
    save() {
      saved.push({ origin, turn });
    },
    restore() {
      const before = saved.pop();
      if (before === undefined) throw new Error("nothing was saved");
      ({ origin, turn } = before);
    },
    translate(x: number, y: number) {
      if (turn !== 0)
        throw new Error("the origin is moved before the canvas is turned");
      origin = { x: origin.x + x, y: origin.y + y };
    },
    rotate(angle: number) {
      turn += angle;
    },
    fillText(text: string, x: number, y: number) {
      // A turned letter is written at the origin, where its middle then is.
      written.push({
        text,
        x: origin.x + (turn !== 0 ? 0 : x),
        baseline: origin.y + (turn !== 0 ? 0 : y),
        colour: this.fillStyle,
        turn,
      });
    },
  };
  return {
    context: context as unknown as CanvasRenderingContext2D,
    written,
    lines,
  };
}

/** A base class that does what igv.js's does with a config: its constructor calls `init`. */
class FakeTrackBase {
  config: object | undefined;
  constructor(config: object) {
    this.init(config);
  }
  init(config: object): void {
    this.config = config;
  }
}

const CONFIG: SplicePredictionConfig & { height: number } = {
  top: 24,
  mode: "delta",
  strand: "-",
  chr: "chr8",
  marks: [
    mark(0.9, 0.3, "D", 500),
    mark(0.5, 0.5, "A", 600),
    mark(0, 0.4, "A", 700),
  ],
  cutOffs: BROAD_CUT_OFFS,
  colours: BAR_COLOURS,
  axisLabel: "SpliceAI1 Δ",
  signedLabels: false,
  fontFamily: "sans-serif",
  height: 180,
};

interface Track {
  type: string;
  height: number;
  getFeatures(chr: string, start: number, end: number): Promise<SpliceMark[]>;
  computePixelHeight(): number;
  paintAxis(
    context: CanvasRenderingContext2D,
    pixelWidth: number,
    pixelHeight: number,
  ): void;
  draw(options: {
    context: CanvasRenderingContext2D;
    features: SpliceMark[];
    bpStart: number;
    bpPerPixel: number;
    pixelWidth: number;
    pixelHeight: number;
    pixelTop: number;
  }): void;
}

function trackOf(config: SplicePredictionConfig & { height: number }): Track {
  const TrackClass = SPLICE_PREDICTION_TRACK.classFrom(
    FakeTrackBase as unknown as TrackBaseClass,
  );
  return new TrackClass(config, null) as unknown as Track;
}

/** What a track of `config` draws on a canvas 400 bases wide from base 800, one pixel a base. */
async function drawnBy(
  config: SplicePredictionConfig & { height: number },
): Promise<{ written: Written[]; lines: Line[] }> {
  const track = trackOf(config);
  const { context, written, lines } = recordingCanvas();
  track.draw({
    context,
    features: await track.getFeatures(config.chr, 800, 1200),
    bpStart: 800,
    bpPerPixel: 1,
    pixelWidth: 400,
    pixelHeight: config.height,
    pixelTop: 0,
  });
  return { written, lines };
}

async function writtenBy(
  config: SplicePredictionConfig & { height: number },
): Promise<Written[]> {
  return (await drawnBy(config)).written;
}

describe("what a track writes on its canvas", () => {
  test.each([
    ["with scores far apart", 0.9, 0.1],
    ["with scores so close that the letters lie over each other", 0.5, 0.52],
    ["with the same score for both alleles", 0.98, 0.98],
  ])(
    "a REF/ALT track writes the two letters of a site %s at the same place across the canvas",
    async (_, ref, alt) => {
      const written = await writtenBy({
        ...CONFIG,
        mode: "raw",
        height: 124,
        strand: "+",
        marks: [mark(ref, alt, "D", 1000)],
      });
      const letters = written.filter((one) => one.text === "D");
      expect(letters.map((letter) => letter.colour)).toEqual([
        "#05d0d2",
        "#0000B4",
      ]);
      expect(letters.map((letter) => letter.x)).toEqual([200, 200]);
    },
  );

  test("a REF/ALT track writes the sites of a deletion's answer each at its own base, both letters of a site at one place", async () => {
    // As the service answers for a deletion: a donor before the deleted bases whose score falls,
    // and one after them whose score rises.
    const written = await writtenBy({
      ...CONFIG,
      mode: "raw",
      height: 124,
      strand: "-",
      marks: [mark(0.98, 0.39, "D", 950), mark(0.01, 0.4, "D", 953)],
    });
    expect(
      written.filter((one) => one.text === "D").map((letter) => letter.x),
    ).toEqual([149, 149, 152, 152]);
  });

  // A track of 124 pixels under a strip of 24 has an area from 24 to 124. Half a letter is 6.7
  // pixels, so the scores from 1 to 0 run from 30.7 to 117.3, 86.6 pixels.
  test.each<[string, "raw" | "reference"]>([
    ["A REF/ALT", "raw"],
    ["A REF", "reference"],
  ])(
    "%s track rules the lines of 1 and 0 and a guide line at each cut-off, each at the height of a letter of that score",
    async (_, mode) => {
      const { written, lines } = await drawnBy({
        ...CONFIG,
        mode,
        height: 124,
        cutOffs: SPLICEAI2_CUT_OFFS,
        marks: [mark(0.25, 0.25, "D", 1000)],
      });
      expect(lines).toEqual([
        { from: [0, 30.7], to: [400, 30.7], colour: "#777777", dashed: false },
        {
          from: [0, 117.3],
          to: [400, 117.3],
          colour: "#777777",
          dashed: false,
        },
        {
          from: [0, 108.64],
          to: [400, 108.64],
          colour: "#4f8a5b",
          dashed: true,
        },
        { from: [0, 95.65], to: [400, 95.65], colour: "#d9a21f", dashed: true },
        { from: [0, 74], to: [400, 74], colour: "#c0392b", dashed: true },
      ]);
      // A letter on its side is written with its middle at its place.
      const [letter] = written.filter((one) => one.text === "D");
      expect(letter.baseline).toBeCloseTo(95.65, 6);
    },
  );

  test("a REF/ALT track writes the letters of the scores 0 and 0.06 at two heights", async () => {
    const written = await writtenBy({
      ...CONFIG,
      mode: "raw",
      height: 124,
      marks: [mark(0, 0.06, "D", 1000)],
    });
    const letters = written.filter((one) => one.text === "D");
    expect(letters.map((letter) => letter.colour)).toEqual([
      "#05d0d2",
      "#0000B4",
    ]);
    expect(letters[0].baseline).toBeCloseTo(112.104, 6);
    expect(letters[1].baseline).toBeCloseTo(117.3, 6);
  });

  // A donor whose score falls from 0.9 to 0.1: the reference letter at 39.36, the alternate letter
  // at 108.64, and the number 17.42 pixels under the reference letter, at 56.78.
  test("a REF/ALT track writes the reference score's number at the number's own place, beside the reference letter", async () => {
    const written = await writtenBy({
      ...CONFIG,
      mode: "raw",
      height: 124,
      strand: "+",
      marks: [mark(0.9, 0.1, "D", 1000)],
    });
    const [number] = written.filter((one) => one.text === "0.9");
    expect(number.colour).toBe("#0000B4");
    expect(number.x).toBe(200);
    // An upright text of the recording canvas has its baseline 4 pixels under its middle.
    expect(number.baseline).toBeCloseTo(60.78, 6);
  });

  test("a REF/ALT track joins the two letters of a site by a dashed line from the number to the alternate letter, clear of both", async () => {
    const { lines } = await drawnBy({
      ...CONFIG,
      mode: "raw",
      height: 124,
      strand: "+",
      marks: [mark(0.9, 0.1, "D", 1000)],
    });
    expect(lines.filter((line) => line.from[0] === line.to[0])).toEqual([
      { from: [200, 65.49], to: [200, 99.93], colour: "#0000B4", dashed: true },
    ]);
  });

  test("a REF track draws a site by its reference score alone: one upright letter with its number and no line, whatever the mark's other score", async () => {
    const { written, lines } = await drawnBy({
      ...CONFIG,
      mode: "reference",
      height: 124,
      strand: "+",
      marks: [mark(0.9, 0.1, "A", 1000)],
    });
    expect(written.map((one) => [one.text, one.colour, one.turn])).toEqual([
      ["0.9", "#0000B4", 0],
      ["A", "#0000B4", 0],
    ]);
    expect(lines.filter((line) => line.from[0] === line.to[0])).toEqual([]);
  });

  test("the axis of a REF/ALT track runs from the height of a letter of 1 to that of a letter of 0, with a tick and the number at each end", () => {
    const track = trackOf({ ...CONFIG, mode: "raw", height: 124 });
    const { context, written, lines } = recordingCanvas();
    track.paintAxis(context, 50, 124);
    expect(lines).toEqual([
      { from: [44, 30.7], to: [44, 117.3], colour: "#777777", dashed: false },
      { from: [39, 30.7], to: [44, 30.7], colour: "#777777", dashed: false },
      { from: [39, 117.3], to: [44, 117.3], colour: "#777777", dashed: false },
    ]);
    expect(
      written
        .filter((one) => one.text === "1" || one.text === "0")
        .map((one) => [one.text, one.baseline]),
    ).toEqual([
      ["1", 30.7],
      ["0", 117.3],
    ]);
  });

  test("the axis of a Δ track runs over the whole area, with a tick and the number at its top and at its bottom", () => {
    const track = trackOf({ ...CONFIG, mode: "delta", height: 200 });
    const { context, written, lines } = recordingCanvas();
    track.paintAxis(context, 50, 200);
    expect(lines).toEqual([
      { from: [44, 24], to: [44, 199], colour: "#777777", dashed: false },
      { from: [39, 24], to: [44, 24], colour: "#777777", dashed: false },
      { from: [39, 199], to: [44, 199], colour: "#777777", dashed: false },
    ]);
    expect(
      written
        .filter((one) => one.text === "1" || one.text === "-1")
        .map((one) => [one.text, one.baseline]),
    ).toEqual([
      ["1", 24],
      ["-1", 199],
    ]);
  });

  // An area of 176 pixels under a strip of 24: its middle is at 112, and a gain of 1 takes the 88
  // pixels of half the area less the 33.5 that the letter and the number need.
  test("a Δ track rules its zero line through the middle of its area, and a bar starts on that line", async () => {
    const { lines } = await drawnBy({
      ...CONFIG,
      mode: "delta",
      height: 200,
      marks: [mark(0, 1, "A", 1000)],
    });
    expect(lines).toEqual([
      { from: [0, 112], to: [400, 112], colour: "#777777", dashed: false },
      { from: [200, 112], to: [200, 57.5], colour: "#c0392b", dashed: false },
    ]);
  });

  test.each([
    ["a gain of 1", 0, 1, "1"],
    ["a loss of 1", 1, 0, "1"],
  ])(
    "a Δ track of the view's height writes the number of %s with its baseline inside the track, under the strip kept for the track's name",
    async (_, ref, alt, number) => {
      const written = await writtenBy({
        ...CONFIG,
        mode: "delta",
        height: 200,
        marks: [mark(ref, alt, "A", 1000)],
      });
      const [label] = written.filter((one) => one.text === number);
      // A number stands on its baseline and is 9 pixels tall.
      expect(label.baseline - 9).toBeGreaterThanOrEqual(CONFIG.top);
      expect(label.baseline).toBeLessThanOrEqual(200);
    },
  );
});

describe("the track class made from igv.js's base class", () => {
  const TrackClass = SPLICE_PREDICTION_TRACK.classFrom(
    FakeTrackBase as unknown as TrackBaseClass,
  );
  const track = new TrackClass(CONFIG, null) as unknown as Track;

  test("holds what `init` set once the base class's constructor has run", () => {
    expect(track.type).toBe("spliceprediction");
    expect(track.height).toBe(180);
    expect(track.computePixelHeight()).toBe(180);
  });

  test("hands igv.js the marks it draws that lie in the stretch asked for", async () => {
    const all = await track.getFeatures("chr8", 0, 10_000);
    expect(all.map((feature) => feature.pos)).toEqual([500, 700]);
    expect(
      (await track.getFeatures("chr8", 650, 800)).map((feature) => feature.pos),
    ).toEqual([700]);
    expect(await track.getFeatures("chr9", 0, 10_000)).toEqual([]);
  });
});

describe("adding a track type to igv.js", () => {
  const added: [string, unknown][] = [];
  const igv = {
    TrackBase: FakeTrackBase as unknown as TrackBaseClass,
    registerTrackClass: (type: string, trackClass: unknown) => {
      added.push([type, trackClass]);
    },
    createBrowser: async () => {
      throw new Error("not created here");
    },
    removeBrowser: () => {},
  };

  test("registers the class under the type's name, in the lower case igv.js looks it up by", () => {
    registerOwnTracks(igv, [SPLICE_PREDICTION_TRACK]);
    expect(added.map(([type]) => type)).toEqual(["spliceprediction"]);
    expect(typeof added[0][1]).toBe("function");
  });

  test("refuses a type igv.js would never find", () => {
    const mixed: OwnTrackType = {
      ...SPLICE_PREDICTION_TRACK,
      type: "SplicePrediction",
    };
    expect(() => registerOwnTracks(igv, [mixed])).toThrow("never find");
  });

  test("fails where igv.js no longer exports what a track type is added with", () => {
    const { registerTrackClass: _, ...without } = igv;
    expect(() =>
      registerOwnTracks(without as unknown as typeof igv, [
        SPLICE_PREDICTION_TRACK,
      ]),
    ).toThrow("exports no base class");
  });
});

describe("the installed igv.js", () => {
  test("exports its base class of a track and the call that adds a track type", async () => {
    // Its declarations leave both out, so a version that drops either fails here and not in a
    // curator's page.
    const source = await Bun.file(
      Bun.resolveSync("igv/dist/igv.esm.js", import.meta.dir),
    ).text();
    const exported = /\nvar index = \{([^}]*)\}/.exec(source)?.[1] ?? "";
    expect(exported).toMatch(/\bTrackBase,/);
    expect(exported).toMatch(/\bregisterTrackClass,/);
    expect(source).toContain(
      "trackFunctions.set(type, (config, browser) => new trackClass(config, browser))",
    );
  });

  test("calls a track's `init` from its base class's constructor, which the track class sets its fields in", async () => {
    const source = await Bun.file(
      Bun.resolveSync("igv/dist/igv.esm.js", import.meta.dir),
    ).text();
    expect(source).toMatch(
      /\nclass TrackBase \{[\s\S]{0,800}?constructor\(config, browser\) \{\s*this\.browser = browser;\s*this\.init\(config\);\s*\}/,
    );
  });
});
