import { describe, expect, test } from "bun:test";
import { type Anchor, place } from "./tooltip";

// Where a tooltip's panel goes: on the side it prefers where that has room, on the other side where
// only that has room, and never past the viewport's margin.

const VIEWPORT = { width: 800, height: 600 };
const SIZE = { width: 200, height: 60 };

function anchorAt(x: number, top: number, bottom = top + 20): Anchor {
  return { left: x, right: x, top, bottom };
}

describe("a tooltip's panel", () => {
  test("sits centred on the side it prefers, a gap from its anchor", () => {
    expect(place(anchorAt(400, 300), SIZE, VIEWPORT, "above")).toEqual({
      left: 300,
      top: 234,
    });
    expect(place(anchorAt(400, 300), SIZE, VIEWPORT, "below")).toEqual({
      left: 300,
      top: 326,
    });
  });

  test("takes the other side where the preferred one has no room", () => {
    expect(place(anchorAt(400, 20), SIZE, VIEWPORT, "above").top).toBe(46);
    expect(place(anchorAt(400, 560), SIZE, VIEWPORT, "below").top).toBe(494);
  });

  test("stays inside the viewport's margin where neither side has room", () => {
    const tall = { width: 200, height: 580 };
    for (const placement of ["above", "below"] as const) {
      const { top } = place(anchorAt(400, 300), tall, VIEWPORT, placement);
      expect(top).toBeGreaterThanOrEqual(8);
      expect(top + tall.height).toBeLessThanOrEqual(VIEWPORT.height - 8);
    }
  });

  test("a panel as tall as its cap allows sits at the top margin and ends at the bottom one", () => {
    // The panel's height is capped at the viewport less both margins, and scrolls within that.
    const capped = { width: 200, height: VIEWPORT.height - 16 };
    for (const placement of ["above", "below"] as const) {
      const { top } = place(anchorAt(400, 300), capped, VIEWPORT, placement);
      expect(top).toBe(8);
      expect(top + capped.height).toBe(VIEWPORT.height - 8);
    }
  });

  test("takes the other side where the preferred one would cross an edge of the box it is to lie within", () => {
    // Below, the panel would end at 386, past the box's bottom edge at 360.
    expect(
      place(anchorAt(400, 300), SIZE, VIEWPORT, "below", {
        top: 100,
        bottom: 360,
      }).top,
    ).toBe(234);
    // Above, it would start at 234, past the box's top edge at 280.
    expect(
      place(anchorAt(400, 300), SIZE, VIEWPORT, "above", {
        top: 280,
        bottom: 500,
      }).top,
    ).toBe(326);
  });

  test("keeps the preferred side where the panel would cross an edge of the box on either side", () => {
    expect(
      place(anchorAt(400, 300), SIZE, VIEWPORT, "below", {
        top: 280,
        bottom: 360,
      }).top,
    ).toBe(326);
  });

  test("leaves the box it is to lie within for the side that has room in the viewport", () => {
    // Above the anchor lies within the box and past the viewport's top; below is the reverse.
    expect(
      place(anchorAt(400, 20), SIZE, VIEWPORT, "below", {
        top: -200,
        bottom: 60,
      }).top,
    ).toBe(46);
  });

  test("moves in from a side edge rather than leaving the viewport", () => {
    expect(place(anchorAt(10, 300), SIZE, VIEWPORT, "above").left).toBe(8);
    expect(place(anchorAt(795, 300), SIZE, VIEWPORT, "above").left).toBe(592);
  });
});
