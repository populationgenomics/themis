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

  test("stand at each allele's score, kept a letter's height from the area's edges", () => {
    const glyphs = rawGlyphsOf(mark(1, 0, "A"), "+", view);
    expect(glyphs.yRef).toBe(26);
    expect(glyphs.yAlt).toBe(114);
    expect(glyphs.overlap).toBe(false);
    expect(glyphs.refLabel).toBe("1");
  });

  test("overlap where the two scores are close", () => {
    expect(rawGlyphsOf(mark(0.5, 0.52, "D"), "+", view).overlap).toBe(true);
  });

  test("put the reference score's number under a high score and over a low one", () => {
    const high = rawGlyphsOf(mark(0.9, 0.1), "+", view);
    expect(high.yRefLabel).toBeGreaterThan(high.yRef);
    const low = rawGlyphsOf(mark(0.1, 0.9), "+", view);
    expect(low.yRefLabel).toBeLessThan(low.yRef);
  });
});

/** One text a track wrote: where its middle is across the canvas, its baseline, and its colour. */
interface Written {
  text: string;
  x: number;
  baseline: number;
  colour: string;
}

/** A canvas that records each text written on it, as far as the track draws: the track moves the
 *  origin to a text's place, turns the canvas and writes at the origin. */
function recordingCanvas(): {
  context: CanvasRenderingContext2D;
  written: Written[];
} {
  const written: Written[] = [];
  let origin = { x: 0, y: 0 };
  let turned = false;
  const saved: { origin: { x: number; y: number }; turned: boolean }[] = [];
  const context = {
    fillStyle: "",
    strokeStyle: "",
    font: "",
    textAlign: "",
    textBaseline: "",
    lineWidth: 1,
    fillRect() {},
    beginPath() {},
    moveTo() {},
    lineTo() {},
    stroke() {},
    setLineDash() {},
    measureText: () => ({
      fontBoundingBoxAscent: 12,
      fontBoundingBoxDescent: 4,
    }),
    save() {
      saved.push({ origin, turned });
    },
    restore() {
      const before = saved.pop();
      if (before === undefined) throw new Error("nothing was saved");
      ({ origin, turned } = before);
    },
    translate(x: number, y: number) {
      if (turned)
        throw new Error("the origin is moved before the canvas is turned");
      origin = { x: origin.x + x, y: origin.y + y };
    },
    rotate(angle: number) {
      turned = turned || angle !== 0;
    },
    fillText(text: string, x: number, y: number) {
      // A turned letter is written at the origin, where its middle then is.
      written.push({
        text,
        x: origin.x + (turned ? 0 : x),
        baseline: origin.y + (turned ? 0 : y),
        colour: this.fillStyle,
      });
    },
  };
  return {
    context: context as unknown as CanvasRenderingContext2D,
    written,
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

/** What a track of `config` writes on a canvas 400 bases wide from base 800, one pixel a base. */
async function writtenBy(
  config: SplicePredictionConfig & { height: number },
): Promise<Written[]> {
  const TrackClass = SPLICE_PREDICTION_TRACK.classFrom(
    FakeTrackBase as unknown as TrackBaseClass,
  );
  const track = new TrackClass(config, null) as unknown as Track;
  const { context, written } = recordingCanvas();
  track.draw({
    context,
    features: await track.getFeatures(config.chr, 800, 1200),
    bpStart: 800,
    bpPerPixel: 1,
    pixelWidth: 400,
    pixelHeight: config.height,
    pixelTop: 0,
  });
  return written;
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
