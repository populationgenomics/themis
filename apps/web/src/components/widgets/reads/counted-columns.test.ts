import { describe, expect, test } from "bun:test";
import { countedColumns, declaredOn } from "./counted-columns.test-support";

// The two readers on short texts written here. The test of the view's stylesheet runs them on
// the installed igv.js and on the stylesheet (reads-view-css.test.ts).

/** A source with igv.js's function for the width of the tracks, whose statements are `lines`. */
const sizing = (...lines: string[]): string =>
  [
    "class Browser {",
    "",
    "    calculateViewportWidth(columnCount) {",
    ...lines.map((line) => `        ${line}`),
    "    }",
    "",
    "}",
    "",
  ].join("\n");

describe("the columns a source counts", () => {
  test("are those of every width it subtracts: always, unless an option is false, and for each further locus", () => {
    const source = sizing(
      "let {width} = this.columnContainer.getBoundingClientRect();",
      "width -=",
      "    (this.config.showAxis === false ? 0 : igv_axis_column_width) +",
      "    igv_scrollbar_outer_width;",
      "width -= column_multi_locus_shim_width * (columnCount - 1);",
      "return Math.floor(width / columnCount)",
    );

    expect(countedColumns(source)).toEqual([
      "igv-axis-column",
      "igv-scrollbar-column",
      "igv-column-shim",
    ]);
  });

  test("a width that is not in the table is refused", () => {
    const source = sizing(
      "let {width} = this.columnContainer.getBoundingClientRect();",
      "width -= igv_scrollbar_outer_width + igv_ruler_column_width;",
      "return Math.floor(width / columnCount)",
    );

    expect(() => countedColumns(source)).toThrow("igv_ruler_column_width");
  });

  test("a term of another form is refused", () => {
    const source = sizing(
      "let {width} = this.columnContainer.getBoundingClientRect();",
      "width -= this.config.wide ? igv_scrollbar_outer_width : 0;",
      "return Math.floor(width / columnCount)",
    );

    expect(() => countedColumns(source)).toThrow(
      "this.config.wide ? igv_scrollbar_outer_width : 0",
    );
  });

  test("a width that changes other than by a subtraction is refused", () => {
    const source = sizing(
      "let {width} = this.columnContainer.getBoundingClientRect();",
      "width -= igv_scrollbar_outer_width;",
      "width = width * 0.9;",
      "return Math.floor(width / columnCount)",
    );

    expect(() => countedColumns(source)).toThrow("other than by subtractions");
  });

  test("a source without the function is refused", () => {
    expect(() => countedColumns("class Browser {\n}\n")).toThrow(
      "no calculateViewportWidth",
    );
  });
});

describe("what a stylesheet sets on a class", () => {
  test("is every property of the rules whose selector ends in the class, in a list of selectors and inside an at-rule too", () => {
    const css = `
.igv-column-shim {
  background-color: red;
}
.igv-track-label,
.igv-column-shim:hover {
  cursor: default;
}
@media (prefers-reduced-motion: reduce) {
  .igv-container .igv-column-shim {
    width: 3px;
    margin-left: 0;
  }
}
`;

    expect(declaredOn(css, "igv-column-shim")).toEqual([
      "background-color",
      "cursor",
      "width",
      "margin-left",
    ]);
  });

  test("leaves out a rule for what is inside an element of the class", () => {
    const css = `
.igv-scrollbar-column > div {
  width: 10px;
}
.igv-scrollbar-column div:hover {
  left: 4px;
}
`;

    expect(declaredOn(css, "igv-scrollbar-column")).toEqual([]);
  });

  test("leaves out a rule for a class whose name only starts with the name", () => {
    const css = `
.igv-column-shim {
  width: 1px;
}
`;

    expect(declaredOn(css, "igv-column")).toEqual([]);
  });
});
