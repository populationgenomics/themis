"use client";

import { type ReactNode, useLayoutEffect, useRef, useState } from "react";

// What the Case and the Candidates widget share in their layout, so that the two read as one
// first view of a case analysis at every width of the document pane.

/** A widget's greatest width. The document pane sets none, and a widget that followed a wide pane
 *  would part what is read across a line: a variant's name from its columns, a summary from its
 *  tick. */
export const CARD_WIDTH = "max-w-[960px]";

/** A passage of prose: lines up to a readable measure, broken so that no word ends up alone on
 *  the last one. */
export const PROSE = "max-w-[92ch] text-pretty";

/** The longest word that is held on one line. A longer one is an expression or an id, which
 *  breaks where its line ends. The number is a judgement from captures of the examples: no width
 *  of a widget gives it. */
const HELD_WORD = 28;

/** A word that a line can end inside: one with a character that is no letter, digit or apostrophe
 *  between its first character and its last. */
const BREAKABLE = /^.+[^\p{L}\p{N}'’].+$/u;

/** A passage's text with each word held on one line, a word being what stands between two spaces:
 *  no line ends inside "X-linked", "p.(Arg338Trp)", "chr7:1,000,000-1,400,000" or "2026-10-02".
 *  The text is drawn as it is written, and a word of letters and digits alone, which no line ends
 *  inside, stays plain text. */
export function unbroken(text: string): ReactNode {
  const parts: ReactNode[] = [];
  let plain = "";
  // The pattern's one group puts each word at an odd index of the split, between the spaces.
  text.split(/(\S+)/).forEach((part, index) => {
    if (index % 2 === 0 || part.length > HELD_WORD || !BREAKABLE.test(part)) {
      plain += part;
      return;
    }
    if (plain !== "") parts.push(plain);
    plain = "";
    parts.push(
      // biome-ignore lint/suspicious/noArrayIndexKey: the parts are the text in its order
      <span key={index} className="whitespace-nowrap">
        {part}
      </span>,
    );
  });
  if (plain !== "") parts.push(plain);
  return parts;
}

/** The sides of a box that scrolls on which more of its content lies out of view. */
interface Beyond {
  left: boolean;
  right: boolean;
  bottom: boolean;
}

const NOTHING_BEYOND: Beyond = { left: false, right: false, bottom: false };

function beyondOf(box: HTMLElement): Beyond {
  return {
    left: box.scrollLeft > 1,
    right: box.scrollLeft + box.clientWidth < box.scrollWidth - 1,
    bottom: box.scrollTop + box.clientHeight < box.scrollHeight - 1,
  };
}

/** The two heights a box measures of itself: of all it holds, and of the part of that it shows. */
interface Heights {
  scrollHeight: number;
  clientHeight: number;
}

/** Whether a box holds more than it shows of its height. Each height is rounded to a whole pixel,
 *  so a single pixel between the two is no cut. */
export function isCut({ scrollHeight, clientHeight }: Heights): boolean {
  return scrollHeight > clientHeight + 1;
}

/** The top and the bottom edge of a box in the window, as `getBoundingClientRect` gives them. */
interface Edges {
  top: number;
  bottom: number;
}

/** How many of a table's rows a box shows whole, of how many the table has. */
interface Rows {
  shown: number;
  total: number;
}

/** What a box says of the rows of the table it holds: how many it shows whole, where it hides or
 *  cuts any; null where it shows every row, as it does for no rows at all. A row is shown whole
 *  where it lies between the foot of the table's headings, which stay at the box's top while the
 *  rows scroll under them, and the foot of the box. `headings` is null where there are none, and
 *  the rows then show from the box's top. */
export function rowsShown(
  box: Edges,
  headings: Edges | null,
  rows: readonly Edges[],
): Rows | null {
  const top = headings === null ? box.top : headings.bottom;
  // An edge falls on a fraction of a pixel, so a row may reach that far past the box's.
  const shown = rows.filter(
    (row) => row.top >= top - 1 && row.bottom <= box.bottom + 1,
  ).length;
  return shown < rows.length ? { shown, total: rows.length } : null;
}

/** `rowsShown` of the table in a box, as the page has laid the two out. */
function rowsOf(box: HTMLElement): Rows | null {
  if (!isCut(box)) return null;
  return rowsShown(
    box.getBoundingClientRect(),
    box.querySelector("thead th")?.getBoundingClientRect() ?? null,
    [...box.querySelectorAll("tbody > tr")].map((row) =>
      row.getBoundingClientRect(),
    ),
  );
}

const FADE = "pointer-events-none absolute from-white to-transparent";

/** What matches the element that a `ScrollBox` scrolls its content in, whose box is the part of
 *  the content that is in view. */
export const SCROLL_BOX = "[data-scroll-box]";

/** A box that scrolls what is wider or taller than it, a table mostly. Each side on which more
 *  lies out of view fades out, so that a box that ends on the edge of a column or a row still
 *  shows that it goes on, and a box shorter than its table says under itself how many of the
 *  table's rows it shows. While it has anything out of view the box is a tab stop named `label`,
 *  so that the keyboard scrolls it. No fade is drawn at the top, where a table keeps its
 *  headings. */
export function ScrollBox({
  label,
  className = "",
  children,
}: {
  /** What the box holds, as a screen reader names the group that scrolls. */
  label: string;
  /** The box's own bounds: a greatest height, a margin. */
  className?: string;
  children: ReactNode;
}): React.ReactElement {
  const box = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const [beyond, setBeyond] = useState(NOTHING_BEYOND);
  const [rows, setRows] = useState<Rows | null>(null);
  useLayoutEffect(() => {
    const element = box.current;
    const inner = content.current;
    if (element === null || inner === null) return;
    const measure = () => {
      const next = beyondOf(element);
      setBeyond((held) =>
        held.left === next.left &&
        held.right === next.right &&
        held.bottom === next.bottom
          ? held
          : next,
      );
      const counted = rowsOf(element);
      setRows((held) =>
        held?.shown === counted?.shown && held?.total === counted?.total
          ? held
          : counted,
      );
    };
    measure();
    // The box changes with the widget's width, and what it holds with the text drawn in it.
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    observer.observe(inner);
    element.addEventListener("scroll", measure, { passive: true });
    return () => {
      observer.disconnect();
      element.removeEventListener("scroll", measure);
    };
  }, []);
  const scrolls = beyond.left || beyond.right || beyond.bottom;
  return (
    <>
      <div className={`relative min-w-0 ${className}`}>
        <div
          ref={box}
          data-scroll-box=""
          // A group with a name and a tab stop only while it scrolls: a box that shows all it holds
          // is no stop for the keyboard and no group to a screen reader.
          {...(scrolls
            ? { role: "group", "aria-label": `${label}, scrolls`, tabIndex: 0 }
            : {})}
          // Positioned, so that text kept for a screen reader alone, which is taken out of the
          // flow, scrolls with the box and widens nothing outside it.
          className="tscroll relative max-h-[inherit] overflow-auto rounded-[3px] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-agent-fg"
        >
          {/* As wide and as tall as what it holds, which is what the box scrolls. */}
          <div ref={content} className="inline-block min-w-full align-top">
            {children}
          </div>
        </div>
        {beyond.left && (
          <span
            aria-hidden
            className={`${FADE} inset-y-0 left-0 w-[28px] bg-linear-to-r`}
          />
        )}
        {beyond.right && (
          <span
            aria-hidden
            className={`${FADE} inset-y-0 right-0 w-[28px] bg-linear-to-l`}
          />
        )}
        {beyond.bottom && (
          <span
            aria-hidden
            className={`${FADE} inset-x-0 bottom-0 h-[26px] bg-linear-to-t`}
          />
        )}
      </div>
      {rows !== null && (
        // For the eye: a screen reader reads the table, which holds every row.
        <p
          aria-hidden
          data-rows-shown
          className="m-0 mt-[2px] text-[12px] leading-[1.5] text-ink-muted"
        >
          {rows.shown} of {rows.total} rows shown
        </p>
      )}
    </>
  );
}
