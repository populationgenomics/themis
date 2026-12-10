import { expect, test } from "bun:test";
import { countedColumns, declaredOn } from "./counted-columns.test-support";
import { READS_VIEW_CSS } from "./reads-view-css";

/** Properties that leave an element's width, and whether it has a box, as igv.js made them. */
const KEEPS_THE_BOX = /^(overflow|pointer-events)$|(^|-)color$/;

// igv.js gives the tracks the width its container has left after the columns beside them, and
// takes each column's width from a number in its source, not from the page. A column that the
// stylesheet resizes or hides leaves the tracks narrower or wider than the column igv.js draws
// them in, and the centre guide, which stands in the middle of that column, beside the base at
// the middle of the tracks. A column that one of igv.js's options switches off is no exception:
// igv.js hides it or gives it no width itself, so the stylesheet has no reason to.
test("the stylesheet sets nothing that sizes or hides a column whose width igv.js counts", async () => {
  const source = await Bun.file(
    Bun.resolveSync("igv/dist/igv.esm.js", import.meta.dir),
  ).text();

  const set = countedColumns(source).flatMap((column) =>
    declaredOn(READS_VIEW_CSS, column)
      .filter((property) => !KEEPS_THE_BOX.test(property))
      .map((property) => `${column}: ${property}`),
  );

  expect(set).toEqual([]);
});
