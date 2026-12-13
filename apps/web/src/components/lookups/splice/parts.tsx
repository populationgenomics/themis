import type { ReactNode } from "react";
import { Tooltip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import {
  type CutOffs,
  SHADE_CLASS,
  type Shade,
  shadeOf,
  shownScore,
  showsAsZero,
} from "./shading";

// The parts every table of the look-up's results is drawn with, so that the tables read alike and
// differ only in what they say of their model: one table design, one title line, one legend line.

export const TABLE = "w-full table-fixed border-collapse text-left text-[13px]";
export const HEAD_CELL =
  "border-b border-line-primary bg-surface-warm-panel px-[12px] py-[7px] text-[12px] font-semibold text-ink-label";
export const CELL = "border-b border-line-row px-[12px] py-[6px] align-top";
/** A cell that starts a group of rows: the variant, a strand's genes, a transcript. */
export const GROUP_CELL =
  "border-b border-line-primary px-[12px] py-[8px] align-top";
/** The last row of a group closes it with the stronger line. */
export const LAST_OF_GROUP = "border-line-primary";
export const NUMBER = "font-mono text-[12.5px] tabular-nums";
/** The small print of a cell: ids, a biotype, a strand, links. */
export const SMALL = "text-[12px] leading-[1.5] text-ink-muted";

/** The share of a table's width each column takes. Every predictor table takes one of the two
 *  lists, so the tables' columns stand under one another. */
const WIDTHS = {
  plain: ["22%", "36%", "14%", "16%", "12%"],
  refAlt: ["19%", "27%", "12%", "14%", "10%", "9%", "9%"],
} as const;

/** The columns of a predictor table: the variant, what was scored (a transcript, or a strand's
 *  genes), the effect, its Δ score, its position, and with `refAlt` the two raw scores. */
export function PredictorColumns({
  refAlt,
}: {
  refAlt: boolean;
}): React.ReactElement {
  return (
    <colgroup>
      {(refAlt ? WIDTHS.refAlt : WIDTHS.plain).map((width, index) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: the columns are a fixed list
        <col key={index} style={{ width }} />
      ))}
    </colgroup>
  );
}

/** The frame every table of the results stands in. */
export function TableFrame({
  children,
}: {
  children: ReactNode;
}): React.ReactElement {
  return (
    <div className="tscroll overflow-x-auto rounded-table border border-line-primary">
      {children}
    </div>
  );
}

/** One table of the results with its title: the title names what the table holds, and `source`
 *  beside it says in a few words where its numbers came from. What stands in the table's place
 *  while it loads or where it failed is drawn under the same title. */
export function TablePart({
  name,
  title,
  source,
  children,
}: {
  /** The part's name for a test and a stylesheet. */
  name: string;
  title: string;
  source?: ReactNode;
  children: ReactNode;
}): React.ReactElement {
  return (
    <section data-part={name} className="flex flex-col gap-[8px]">
      <header className="flex flex-wrap items-baseline gap-x-[10px] gap-y-[2px]">
        <h2 className="text-[15px] font-semibold text-ink-primary">{title}</h2>
        {source !== undefined && (
          <p data-part="source" className="text-[12.5px] text-ink-muted">
            {source}
          </p>
        )}
      </header>
      {children}
    </section>
  );
}

/** A text with more to say on hover and on keyboard focus, marked by a dotted line under it. */
export function Hinted({
  hint,
  children,
  className,
}: {
  hint: ReactNode;
  children: ReactNode;
  className?: string;
}): React.ReactElement {
  return (
    <Tooltip content={hint}>
      <span
        // biome-ignore lint/a11y/noNoninteractiveTabindex: the text takes focus so that the keyboard opens its hint
        tabIndex={0}
        className={cn(
          "cursor-help rounded-[3px] underline decoration-line-input decoration-dotted underline-offset-[3px] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-agent-fg",
          className,
        )}
      >
        {children}
      </span>
    </Tooltip>
  );
}

/** The text of a hint, at the width a sentence or two reads well. */
export function HintText({
  children,
}: {
  children: ReactNode;
}): React.ReactElement {
  return (
    <span className="block max-w-[340px] text-left leading-[1.45] font-normal whitespace-normal">
      {children}
    </span>
  );
}

/** A link to a page of another site, which opens in a new tab: the look-up stays where it is, and
 *  the other site is told neither the page it was opened from nor given a handle on it. */
export function Outside({
  href,
  children,
  className,
}: {
  href: string;
  children: ReactNode;
  className?: string;
}): React.ReactElement {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className={cn(
        "text-agent-fg underline decoration-agent-border underline-offset-[3px] hover:decoration-agent-fg",
        className,
      )}
    >
      {children}
      <span className="sr-only"> (opens in a new tab)</span>
    </a>
  );
}

/** Links in a row, with commas between them as on the Broad Institute's page. */
export function LinkRow({
  links,
}: {
  links: readonly { label: string; href: string }[];
}): React.ReactElement {
  return (
    <span data-part="links" className={cn(SMALL, "block")}>
      {links.map(({ label, href }, index) => (
        <span key={label}>
          {index > 0 && ", "}
          <Outside href={href}>{label}</Outside>
        </span>
      ))}
    </span>
  );
}

/** A score as a cell of a table: its size to two decimals, shaded at its model's cut-offs. A score
 *  that shows as 0.00 is grey where `greyZero` says so, as on the Broad Institute's page. */
export function ScoreCell({
  score,
  cutOffs,
  greyZero,
  last,
  children,
  below,
}: {
  score: number;
  cutOffs: CutOffs;
  greyZero: boolean;
  last: boolean;
  /** What stands after the number, as the mark of a computed score. */
  children?: ReactNode;
  /** What stands under the number in the same cell, as the scores of an effect's weaker sites. */
  below?: ReactNode;
}): React.ReactElement {
  const shade: Shade = shadeOf(score, cutOffs);
  return (
    <td
      data-shade={shade}
      className={cn(
        CELL,
        NUMBER,
        "whitespace-nowrap",
        last && LAST_OF_GROUP,
        SHADE_CLASS[shade],
        shade > 0 && "font-medium text-ink-primary",
        greyZero && showsAsZero(score) && "text-ink-ghost",
      )}
    >
      {shownScore(score)}
      {children}
      {below}
    </td>
  );
}

const two = (value: number): string => value.toFixed(2);

/** The one line under a predictor table: the scores its three shades start from, and after them
 *  whatever a reader of this table has to know about its scale. */
export function ShadeLegend({
  cutOffs,
  children,
}: {
  cutOffs: CutOffs;
  children?: ReactNode;
}): React.ReactElement {
  return (
    <p
      data-part="legend"
      className="flex flex-wrap items-center gap-x-[12px] gap-y-[3px] text-[12.5px] leading-[1.5] text-ink-muted"
    >
      <span>Shaded from</span>
      {([1, 2, 3] as const).map((shade) => (
        <span key={shade} className="inline-flex items-center gap-[6px]">
          <span
            aria-hidden
            className={cn(
              "inline-block size-[12px] rounded-[3px] border border-line-input",
              SHADE_CLASS[shade],
            )}
          />
          <span className={NUMBER}>{two(cutOffs[shade - 1])}</span>
        </span>
      ))}
      {children}
    </p>
  );
}

/** A notice that stands in a table's place: what happened, and what to do. */
export function Notice({
  tone,
  role,
  title,
  children,
}: {
  tone: "wait" | "problem" | "caution";
  role: "status" | "alert";
  title?: string;
  children: ReactNode;
}): React.ReactElement {
  return (
    <div
      role={role}
      data-notice={tone}
      className={cn(
        "flex flex-col gap-[6px] rounded-field border px-[14px] py-[11px] text-[13px] leading-[1.5]",
        tone === "wait" &&
          "border-line-soft bg-surface-warm-panel text-ink-muted",
        tone === "problem" && "border-error-border bg-error-bg text-ink-body",
        tone === "caution" &&
          "border-amber-uncertainty-border bg-amber-uncertainty-bg text-amber-uncertainty-body",
      )}
    >
      {title !== undefined && (
        <p
          className={cn(
            "font-semibold",
            tone === "problem" && "text-error-text",
            tone === "caution" && "text-amber-uncertainty-heading",
          )}
        >
          {title}
        </p>
      )}
      {children}
    </div>
  );
}

/** A plain button of the page: one that asks again or shows the view. */
export function PlainButton({
  onClick,
  disabled = false,
  children,
}: {
  onClick: () => void;
  disabled?: boolean;
  children: ReactNode;
}): React.ReactElement {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className="h-[30px] self-start rounded-field border border-line-input bg-white px-[12px] text-[12.5px] font-medium text-ink-body hover:border-ink-ghost focus-visible:shadow-focus-ring disabled:opacity-50"
    >
      {children}
    </button>
  );
}
