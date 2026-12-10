// Two readers for the test that binds the reads view's stylesheet to igv.js's arithmetic: which
// columns igv.js's source counts when it sizes its tracks, and what a stylesheet sets on the
// elements of a class.

/** The class of the column that each width igv.js subtracts stands for. */
const COLUMN_OF_WIDTH: Record<string, string> = {
  igv_axis_column_width: "igv-axis-column",
  sampleInfoViewportWidth: "igv-sample-info-column",
  sampleNameViewportWidth: "igv-sample-name-column",
  igv_scrollbar_outer_width: "igv-scrollbar-column",
  igv_track_manipulation_handle_width: "igv-track-drag-column",
  igv_track_gear_menu_column_width: "igv-gear-menu-column",
  column_multi_locus_shim_width: "igv-column-shim",
};

const REREAD = "igv.js sizes its tracks in another way, so read its source";

/** The width in one term of a subtraction: counted always, counted unless an option is false,
 *  or counted once for each locus after the first. */
function widthOf(term: string): string | undefined {
  const switched = /^\(this\.config\.\w+ === false \? 0 : (\w+)\)$/.exec(term);
  const always = /^(\w+)(?: \* \(columnCount - 1\))?$/.exec(term);
  return switched?.[1] ?? always?.[1];
}

/** The classes of the columns whose widths `source`, igv.js's, takes off its container's width to
 *  get the width of the tracks, in the order it subtracts them.
 *
 *  Throws where the source has no such arithmetic, changes the width other than by subtracting,
 *  or subtracts a width that is not in this module's table. */
export function countedColumns(source: string): string[] {
  const found =
    /\n {4}calculateViewportWidth\(columnCount\) \{\n([\s\S]*?)\n {4}\}\n/.exec(
      source,
    );
  if (found === null) throw new Error(`no calculateViewportWidth: ${REREAD}`);
  const body = found[1];
  const subtractions = [...body.matchAll(/\bwidth -=([^;]*);/g)];
  if (
    subtractions.length === 0 ||
    body.match(/\bwidth\s*[-+*/]?=(?!=)/g)?.length !== subtractions.length
  ) {
    throw new Error(`the width changes other than by subtractions: ${REREAD}`);
  }
  return subtractions
    .flatMap(([, sum]) => sum.split("+"))
    .map((written) => {
      const term = written.trim();
      const width = widthOf(term);
      const column = width === undefined ? undefined : COLUMN_OF_WIDTH[width];
      if (column === undefined) {
        throw new Error(
          `a width this reader does not know, ${term}: ${REREAD}`,
        );
      }
      return column;
    });
}

/** The properties `css` sets on the elements of class `className` themselves: those of every
 *  rule one of whose selectors ends in the class, inside an at-rule or not. A rule for what is
 *  inside such an element is left out. */
export function declaredOn(css: string, className: string): string[] {
  const named = new RegExp(`\\.${className}(?![\\w-])`);
  return [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(([, selectors]) =>
      selectors.split(",").some((selector) =>
        named.test(
          selector
            .trim()
            .split(/[\s>+~]+/)
            .at(-1) ?? "",
        ),
      ),
    )
    .flatMap(([, , declarations]) =>
      declarations
        .split(";")
        .map((declaration) => declaration.split(":")[0].trim())
        .filter((property) => property !== ""),
    );
}
