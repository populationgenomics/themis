"use client";

import { ChevronRight } from "lucide-react";
import type { ReactNode } from "react";

// The one expand motif every level of a widget uses. A chevron in a fixed left gutter sits before
// the thing it opens; the row it heads is the pointer's target, with a faint tint on hover; what
// opens hangs from the chevron on a thin rule. The chevron is the row's one control for the
// keyboard and a screen reader: a button that says what it opens and whether that is open.

/** Width of the gutter the chevron sits in; a panel's rule aligns to its centre. */
export const GUTTER = "w-[18px]";

const CONTROL_TAGS = new Set([
  "BUTTON",
  "A",
  "INPUT",
  "LABEL",
  "TEXTAREA",
  "SELECT",
  "SUMMARY",
]);
const CONTROL_ROLES = new Set(["button", "link", "checkbox", "radio"]);

function isControl(node: Node): boolean {
  if (node.nodeType !== 1) return false;
  const element = node as Element;
  return (
    CONTROL_TAGS.has(element.tagName) ||
    CONTROL_ROLES.has(element.getAttribute("role") ?? "")
  );
}

/** Whether `node` is `row` or lies inside it, and on the way up to it passes `through`. */
function insideRow(
  row: Node,
  node: Node | null,
  through: (at: Node) => boolean = () => false,
): { inside: boolean; passed: boolean } {
  let passed = false;
  for (let at = node; at !== null; at = at.parentNode) {
    if (at === row) return { inside: true, passed };
    if (through(at)) passed = true;
  }
  return { inside: false, passed };
}

/** Whether a click on `target` inside `row` is one the row answers by toggling: one that landed on
 *  no control inside the row, and that did not end a selection of the row's text. */
function togglesRow(row: Node, target: EventTarget | null): boolean {
  if (insideRow(row, target as Node | null, isControl).passed) return false;
  const selection = window.getSelection();
  return (
    selection === null ||
    selection.isCollapsed ||
    !insideRow(row, selection.anchorNode).inside
  );
}

/** The chevron: closed ▸, open ▾. `label` names what it opens, such as "TST32 evidence", and is
 *  the button's accessible name. */
export function DisclosureChevron({
  open,
  onToggle,
  label,
  controls,
}: {
  open: boolean;
  onToggle: () => void;
  label: string;
  /** The id of the panel it opens, which is in the page only while it is open. */
  controls: string;
}): React.ReactElement {
  return (
    <button
      type="button"
      aria-expanded={open}
      aria-controls={open ? controls : undefined}
      aria-label={label}
      data-disclosure={label}
      onClick={onToggle}
      className={`inline-flex size-[18px] shrink-0 items-center justify-center rounded-full transition-colors group-hover/disclosure:text-primary hover:bg-surface-inset focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-agent-fg motion-reduce:transition-none ${
        open ? "text-primary" : "bg-surface-inset text-ink-label"
      }`}
    >
      <ChevronRight
        aria-hidden
        className={`size-[14px] transition-transform duration-150 motion-reduce:transition-none ${open ? "rotate-90" : ""}`}
        strokeWidth={2.4}
      />
    </button>
  );
}

/** A row that opens something: the chevron in the gutter, the row's own content beside it. A click
 *  anywhere on the row toggles it, except on a control inside it, which keeps its own meaning. */
export function DisclosureRow({
  open,
  onToggle,
  label,
  controls,
  children,
  className = "",
  align = "baseline",
}: {
  open: boolean;
  onToggle: () => void;
  label: string;
  /** The id of the panel the row opens, which the panel is given as its `id`. */
  controls: string;
  children: ReactNode;
  className?: string;
  align?: "baseline" | "start" | "center";
}): React.ReactElement {
  return (
    // biome-ignore lint/a11y/noStaticElementInteractions: the chevron is the keyboard and screen-reader control; the row is a larger pointer target for it
    // biome-ignore lint/a11y/useKeyWithClickEvents: as above
    <div
      data-disclosure-row={controls}
      onClick={(event) => {
        if (togglesRow(event.currentTarget, event.target)) onToggle();
      }}
      className={`group/disclosure -mx-[4px] flex cursor-pointer gap-[4px] rounded-[6px] px-[4px] hover:bg-surface-cream has-[[data-disclosure]:focus-visible]:bg-surface-cream ${
        align === "baseline"
          ? "items-baseline"
          : align === "start"
            ? "items-start"
            : "items-center"
      } ${className}`}
    >
      <span className={`${GUTTER} shrink-0 self-start pt-[1px]`}>
        <DisclosureChevron
          open={open}
          onToggle={onToggle}
          label={label}
          controls={controls}
        />
      </span>
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  );
}

/** What a row opens: indented under the row's content, hung from the chevron on a thin rule. */
export function DisclosurePanel({
  id,
  children,
  className = "",
}: {
  /** The id its row's `controls` names. */
  id: string;
  children: ReactNode;
  className?: string;
}): React.ReactElement {
  return (
    <div
      id={id}
      className={`ml-[8px] border-l-[1.5px] border-line-soft pl-[14px] ${className}`}
    >
      {children}
    </div>
  );
}
