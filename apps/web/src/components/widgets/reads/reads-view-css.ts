// What the reads view adds to igv.js's shadow root, after igv.js's own stylesheet: the app's type and
// line colours on the parts igv.js draws as elements. What it draws on a canvas (the ruler, the
// coverage axis, the reads) keeps igv.js's own look. The app's colour tokens are custom properties,
// which reach into a shadow root; igv.js's container resets every other inherited property, so the
// font is taken from the host again. igv.js sizes the tracks from widths fixed in its source for the
// columns beside them, so nothing here resizes or hides one of those columns: the view's options
// say which of them igv.js leaves out. The column of the tracks' menu cogs, which igv.js then gives
// no width, is clipped and takes no pointer, which with igv.ts keeps igv.js's menus off: igv.js
// still makes each cog, to hang a menu from. The strip igv.js draws over each of several loci, its
// name and a button that closes it, is not drawn: the view's header names the loci, and igv.js has
// no option for the strip and shows it by an inline style, which only an important rule overrides.
// A track's label ends before the middle of its locus, where the variant is, and takes up to the
// locus's width under the pointer, where the view draws the member's whole label as well
// (reads-view.tsx).
export const READS_VIEW_CSS = `
.igv-container {
  font-family: inherit;
  color: var(--color-ink-body);
  padding-top: 0;
  padding-bottom: 6px;
  min-height: 96px;
}
.igv-track-label {
  left: 6px;
  top: 5px;
  box-sizing: border-box;
  max-width: calc(50% - 10px);
  padding: 1px 6px;
  font-family: inherit;
  font-size: 11.5px;
  color: var(--color-ink-label);
  background-color: rgb(255 255 255 / 0.92);
  border-color: var(--color-line-input);
  border-radius: 5px;
  cursor: default;
}
.igv-track-label:hover {
  max-width: calc(100% - 12px);
}
.igv-multi-locus-ruler-label,
.igv-multi-locus-close-button {
  display: none !important;
}
.igv-column-shim {
  background-color: var(--color-line-primary);
}
.igv-gear-menu-column {
  overflow: hidden;
  pointer-events: none;
}
.igv-scrollbar-column > div > div {
  left: 4px;
  width: 4px;
  border-color: var(--color-line-input);
}
.igv-scrollbar-column > div > div:hover {
  background-color: var(--color-line-input);
}
.igv-ui-alert-dialog-container {
  font-family: inherit;
  font-size: 12px;
  color: var(--color-ink-body);
  border-color: var(--color-line-input);
  border-radius: 8px;
}
@media (prefers-reduced-motion: reduce) {
  .igv-loading-spinner-container > div {
    animation: none;
  }
}
`;
