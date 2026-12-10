"use client";

import { Tooltip } from "@/components/ui/tooltip";
import {
  AffectedStatus,
  type DescribeProjectFamilyResponse,
  type Member,
  Sex,
} from "@/models/sample-metadata";
import { ScrollBox } from "../case-analysis-layout";
import { memberDescription } from "../family/family";
import {
  barSpan,
  type PedigreeLayout,
  type PlacedMember,
  type Union,
} from "./pedigree-layout";

// The family's pedigree in the standard symbols: a square for a man, a circle for a woman, a
// diamond where the registry records no sex; filled for an affected member, a question mark where
// the status is unknown. Under each symbol stands what was sequenced of the member, or the lines a
// caller gives for it. The registry
// marks no index case, so no symbol carries an arrow. Children for whom the family's record states
// one parent hang from that parent alone, and their bar says on hover that it states no other.

/** The spacing of two symbols in a row and the size of one, in pixels. */
const UNIT = 44;
const SIZE = 18;
/** From a row's top: the middle and the bottom of its symbols. */
const SYMBOL_MIDDLE = 13;
const SYMBOL_BOTTOM = SYMBOL_MIDDLE + SIZE / 2;
/** The height of one line of the text under a symbol. */
const LABEL_LINE = 13;

/** The heights of a row whose symbols have `lines` lines of text under them: the row, where a
 *  sibship's bar hangs in it, and the last row, which has no bar beneath it and so ends under its
 *  text. */
interface Rows {
  row: number;
  bar: number;
  last: number;
}

function rowsFor(lines: number): Rows {
  return {
    row: 36 + LABEL_LINE * lines,
    bar: 27 + LABEL_LINE * lines,
    last: 24 + LABEL_LINE * lines,
  };
}

/** The rows of a pedigree that draws what was sequenced of each member, in at most two lines. */
const SEQUENCED_ROWS = rowsFor(2);

/** One line of the text under a symbol, with its own colour where it has one. */
export interface SymbolLabel {
  text: string;
  className?: string;
}

const centre = (placed: PlacedMember): number => UNIT / 2 + placed.x * UNIT;
const top = (placed: PlacedMember, rows: Rows): number =>
  placed.generation * rows.row;

/** The sequencing types of a member's samples, each once, in alphabetical order. */
function sequenced(member: Member): string[] {
  return [
    ...new Set(member.samples.map((sample) => sample.sequencingType)),
  ].sort();
}

function MemberSymbol({ member }: { member: Member }): React.ReactElement {
  const affected = member.affected === AffectedStatus.AFFECTED;
  const fill = affected ? "bg-ink-primary" : "bg-white";
  const unknown =
    member.affected === AffectedStatus.AFFECTED ||
    member.affected === AffectedStatus.UNAFFECTED ? null : (
      <span className="text-[13px] leading-none font-medium text-ink-primary">
        ?
      </span>
    );
  if (member.sex === Sex.MALE || member.sex === Sex.FEMALE) {
    return (
      <span
        className={`flex size-[18px] items-center justify-center border-[1.5px] border-ink-primary ${fill} ${
          member.sex === Sex.FEMALE ? "rounded-full" : ""
        }`}
      >
        {unknown}
      </span>
    );
  }
  return (
    <span className="relative flex size-[18px] items-center justify-center">
      <span
        className={`absolute size-[14px] rotate-45 border-[1.5px] border-ink-primary ${fill}`}
      />
      <span className="relative">{unknown}</span>
    </span>
  );
}

function PlacedSymbol({
  placed,
  rows,
  labels,
}: {
  placed: PlacedMember;
  rows: Rows;
  labels?: readonly SymbolLabel[];
}): React.ReactElement {
  const { member } = placed;
  const types = sequenced(member);
  return (
    <div
      data-member={member.participantId}
      className="absolute flex flex-col items-center"
      style={{
        left: centre(placed) - UNIT / 2,
        top: top(placed, rows),
        width: UNIT,
      }}
    >
      <Tooltip
        content={
          <span className="flex flex-col">
            <span className="font-mono text-[13.5px] whitespace-nowrap">
              {member.externalId}
            </span>
            <span>{memberDescription(member)}</span>
            <span>
              {types.length === 0
                ? "not sequenced"
                : `sequenced: ${types.join(", ")}`}
            </span>
          </span>
        }
      >
        <span className="flex h-[26px] w-[26px] items-center justify-center">
          <MemberSymbol member={member} />
        </span>
      </Tooltip>
      <span
        aria-hidden
        // A line as tall as its letters, which the cut of a long label would otherwise clip.
        className="flex w-[40px] flex-col items-center bg-white text-[10.5px] leading-[13px] text-ink-muted"
      >
        {labels !== undefined ? (
          labels.map((label, index) => (
            <span
              // biome-ignore lint/suspicious/noArrayIndexKey: a symbol's lines are drawn as given
              key={index}
              className={`max-w-full truncate ${label.className ?? ""}`}
            >
              {label.text}
            </span>
          ))
        ) : types.length === 0 ? (
          <span className="text-ink-faintest">–</span>
        ) : (
          <>
            <span className="max-w-full truncate">{types[0]}</span>
            {types.length === 2 && (
              <span className="max-w-full truncate">{types[1]}</span>
            )}
            {types.length > 2 && <span>+{types.length - 1}</span>}
          </>
        )}
      </span>
    </div>
  );
}

/** The lines of a layout: one between partners, a drop from them, or from a lone parent, to the
 *  bar their children hang from, and a riser to each child. */
function Lines({
  layout,
  rows,
}: {
  layout: PedigreeLayout;
  rows: Rows;
}): React.ReactElement {
  const lines: [number, number, number, number][] = [];
  for (const union of layout.unions) {
    const [first, second] = union.parents;
    const rowTop = top(first, rows);
    const middle =
      second === undefined
        ? centre(first)
        : (centre(first) + centre(second)) / 2;
    if (second !== undefined) {
      lines.push([
        centre(first) + SIZE / 2,
        rowTop + SYMBOL_MIDDLE,
        centre(second) - SIZE / 2,
        rowTop + SYMBOL_MIDDLE,
      ]);
    }
    lines.push([
      middle,
      rowTop + (second === undefined ? SYMBOL_BOTTOM : SYMBOL_MIDDLE),
      middle,
      rowTop + rows.bar,
    ]);
    const span = barSpan(union);
    lines.push([
      UNIT / 2 + span.from * UNIT,
      rowTop + rows.bar,
      UNIT / 2 + span.to * UNIT,
      rowTop + rows.bar,
    ]);
    for (const child of union.children) {
      lines.push([
        centre(child),
        rowTop + rows.bar,
        centre(child),
        top(child, rows) + SYMBOL_MIDDLE - SIZE / 2,
      ]);
    }
  }
  return (
    <svg
      aria-hidden
      className="absolute inset-0 size-full"
      stroke="var(--color-ink-primary)"
      strokeWidth={1.2}
      strokeLinecap="square"
    >
      {lines.map(([x1, y1, x2, y2]) => (
        <line key={`${x1} ${y1} ${x2} ${y2}`} x1={x1} y1={y1} x2={x2} y2={y2} />
      ))}
    </svg>
  );
}

/** The height of the box around a bar that the pointer finds the bar by, and how far under the bar
 *  it reaches: short of the symbols of the row below, which have hover text of their own. */
const BAR_TARGET = 24;
const BELOW_BAR = 8;

/** What the bar of a sibship with one stated parent says on hover. The registry leaves a
 *  member's father or mother unset for a parent it does not record and for one who is no member
 *  of the family, so the words say both, and children hung from one parent are not shown to share
 *  the other. */
function oneParentWords(union: Union): string {
  const [parent] = union.parents;
  const children = union.children.map((child) => child.member.externalId);
  const named =
    children.length === 1
      ? children[0]
      : `${children.slice(0, -1).join(", ")} and ${children.at(-1)}`;
  const stated = `The family's record states ${parent.member.externalId} alone as a parent of ${named}: the registry records no other parent, or one who is no member of this family.`;
  return children.length === 1
    ? stated
    : `${stated} It does not show whether they have the same other parent.`;
}

/** Over the bar of each sibship that hangs from one stated parent, what that bar does not show,
 *  on hover: one bar under one parent would otherwise read as a full sibship. */
function OneParentBars({
  layout,
  rows,
}: {
  layout: PedigreeLayout;
  rows: Rows;
}): React.ReactNode {
  return layout.unions
    .filter((union) => union.parents.length === 1)
    .map((union) => {
      const [parent] = union.parents;
      const span = barSpan(union);
      return (
        <Tooltip
          key={parent.member.participantId}
          content={oneParentWords(union)}
        >
          <span
            data-one-parent={parent.member.participantId}
            className="absolute cursor-help"
            style={{
              left: UNIT / 2 + span.from * UNIT - BAR_TARGET / 2,
              top: top(parent, rows) + rows.bar - BAR_TARGET + BELOW_BAR,
              width: (span.to - span.from) * UNIT + BAR_TARGET,
              height: BAR_TARGET,
            }}
          />
        </Tooltip>
      );
    });
}

/** The pedigree of the family as `layout` places it. A pedigree wider than its box scrolls inside
 *  the box. Under each symbol stands what was sequenced of the member, or, where `labels` is
 *  given, the lines it gives for the member, of which no member has more than `labelLines`. */
export function Pedigree({
  family,
  layout,
  labels,
  labelLines = 2,
}: {
  family: DescribeProjectFamilyResponse;
  layout: PedigreeLayout;
  labels?: (member: Member) => readonly SymbolLabel[];
  labelLines?: number;
}): React.ReactElement {
  const rows = labels === undefined ? SEQUENCED_ROWS : rowsFor(labelLines);
  return (
    <ScrollBox
      label={`Pedigree of ${family.externalId}`}
      className="max-w-full"
    >
      {/* biome-ignore lint/a11y/useSemanticElements: a pedigree is one figure made of symbols, each of which says who it is; no native element groups them */}
      <div
        role="group"
        aria-label={`Pedigree of ${family.externalId}`}
        data-section="pedigree"
        className="relative mb-[4px] shrink-0"
        style={{
          width: (layout.width + 1) * UNIT,
          height: (layout.generations - 1) * rows.row + rows.last,
        }}
      >
        <Lines layout={layout} rows={rows} />
        {layout.members.map((placed) => (
          <PlacedSymbol
            key={placed.member.participantId}
            placed={placed}
            rows={rows}
            labels={labels?.(placed.member)}
          />
        ))}
        <OneParentBars layout={layout} rows={rows} />
      </div>
    </ScrollBox>
  );
}
