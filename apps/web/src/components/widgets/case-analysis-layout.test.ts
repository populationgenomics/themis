import { describe, expect, test } from "bun:test";
import { isCut, rowsShown } from "./case-analysis-layout";

// What a box that scrolls says of its table's rows, and whether a box cuts what it holds, each
// from the sizes a page with layout measures. The edges are in the window's pixels.

describe("the rows that a box shows of its table", () => {
  test("are not counted where every row lies whole in the box", () => {
    expect(
      rowsShown({ top: 100, bottom: 200 }, { top: 100, bottom: 120 }, [
        { top: 120, bottom: 146 },
        { top: 146, bottom: 172 },
        { top: 172, bottom: 198 },
      ]),
    ).toBeNull();
  });

  test("are counted of all the rows where some lie below the box's foot", () => {
    expect(
      rowsShown({ top: 100, bottom: 172 }, { top: 100, bottom: 120 }, [
        { top: 120, bottom: 146 },
        { top: 146, bottom: 172 },
        { top: 172, bottom: 198 },
        { top: 198, bottom: 224 },
      ]),
    ).toEqual({ shown: 2, total: 4 });
  });

  test("leave out a row that the box's foot cuts", () => {
    expect(
      rowsShown({ top: 100, bottom: 185 }, { top: 100, bottom: 120 }, [
        { top: 120, bottom: 146 },
        { top: 146, bottom: 172 },
        { top: 172, bottom: 198 },
      ]),
    ).toEqual({ shown: 2, total: 3 });
  });

  test("leave out a row that has scrolled under the headings", () => {
    expect(
      rowsShown({ top: 100, bottom: 200 }, { top: 100, bottom: 120 }, [
        { top: 110, bottom: 136 },
        { top: 136, bottom: 162 },
        { top: 162, bottom: 188 },
      ]),
    ).toEqual({ shown: 2, total: 3 });
  });

  test("take in a row that ends a fraction of a pixel past the box's foot", () => {
    expect(
      rowsShown({ top: 100, bottom: 172 }, { top: 100, bottom: 120 }, [
        { top: 120, bottom: 146.2 },
        { top: 146.2, bottom: 172.4 },
      ]),
    ).toBeNull();
  });

  test("are not counted in a box that holds no table row", () => {
    expect(rowsShown({ top: 100, bottom: 200 }, null, [])).toBeNull();
  });
});

describe("a box that cuts what it holds", () => {
  test("is one that holds a line more than it shows", () => {
    expect(isCut({ scrollHeight: 58, clientHeight: 39 })).toBe(true);
  });

  test.each([
    ["shows all it holds", 39, 39],
    ["measures one pixel more by rounding", 40, 39],
  ])("is not one that %s", (_, scrollHeight, clientHeight) => {
    expect(isCut({ scrollHeight, clientHeight })).toBe(false);
  });
});
