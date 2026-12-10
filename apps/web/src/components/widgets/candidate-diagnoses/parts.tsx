"use client";

import { Info } from "lucide-react";
import {
  Fragment,
  type ReactNode,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import {
  type Anchor,
  type Edges,
  type Open,
  TooltipPanel,
  useTooltip,
} from "@/components/ui/tooltip";
import {
  CandidateDiagnoses_Variant_Origin as Origin,
  CandidateDiagnoses_PredictorScore_Predictor as Predictor,
  type CandidateDiagnoses_PredictorScore as PredictorScore,
  type CandidateDiagnoses_Rating as Rating,
  type CandidateDiagnoses_Source as Source,
  CandidateDiagnoses_Strength as Strength,
  type CandidateDiagnoses_Variant as Variant,
} from "@/models/widgets";
import { isCut, PROSE, SCROLL_BOX, unbroken } from "../case-analysis-layout";
import { SourceEntries } from "../source-entries";
import {
  NAMED_TRANSCRIPT_HELP,
  ORIGIN_AXIS_HELP,
  ORIGIN_HELP,
  type RatingHelp,
  UNRATED_HELP,
} from "./help-text";
import {
  alleleText,
  type CutPart,
  cutParts,
  fullAllele,
  grouped,
  hgvsName,
  hgvsText,
  isSymbolic,
  type Support,
  scoreSupport,
  spliceaiUrl,
  structuralSpan,
} from "./model";
import {
  originWord,
  predictorWord,
  SPLICEAI,
  SPLICEAI_SCORE,
  strengthWord,
} from "./words";

// The small parts every level of the Candidates widget draws with: a label with help, a rating's
// meter, a quiet tag, the dash of a fact the record lacks, a source in small print or in the help
// on a heading, and a variant by its name or as the row of a call file.

/** A text of the widget's own where the record gives no value to draw. */
export const STATEMENT = "text-ink-muted";

/** The colour of a fact's text by how it bears on the diagnosis. */
export const SUPPORT_TONE: Record<Support, string> = {
  strong: "text-support-strong",
  moderate: "text-support-moderate",
  neutral: "text-support-neutral",
  against: "text-support-against",
};

/** What a part that takes focus draws around itself while the keyboard is on it. */
export const FOCUS =
  "rounded-[3px] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-agent-fg";

/** A sequence-like string: an HGVS expression, a coordinate, an allele, an id. */
export const SEQUENCE = "font-mono text-[14.5px]";

/** What a text with help belongs to, found from the text: the passage, the line or the row whose
 *  other parts a reader needs beside the help. */
export type HelpOf = (text: HTMLElement) => Element | null | undefined;

/** The nearest element around a text that matches `selector`, as what the text belongs to. */
export function within(selector: string): HelpOf {
  return (text) => text.closest(selector);
}

/** What a column's head of a table in a `ScrollBox` belongs to: the box, which holds the head and
 *  the rows in view, so that the help on the head opens clear of them. The table is not it: its
 *  own box reaches past the scroll box's edges by the rows that are scrolled out of view. Raises
 *  for a head in no scroll box. */
export const TABLE_IN_VIEW: HelpOf = (head) => {
  const box = head.closest(SCROLL_BOX);
  if (box === null) {
    throw new Error("a column's head with help stands in no scroll box");
  }
  return box;
};

/** The widest the text of a panel of help is drawn. */
const HELP_WIDTH = 330;

/** How far inside its widget's edges a panel of help keeps. */
const INSET = 6;

const SAME_WIDGET = (a: Anchor, b: Anchor): boolean =>
  a.left === b.left && a.right === b.right;

/** How an open panel is moved and narrowed to lie inside its widget, worked out once the panel is
 *  drawn and its width known. */
interface Fit {
  /** The opening the fit is of. */
  of: Open<Anchor>;
  /** How far the panel is moved sideways from the middle of what it opens at. */
  shift: number;
  /** The widest the panel's text may be. */
  width: number;
}

/** The panel every help of the widget is drawn in: `TooltipPanel` with the box it is to lie
 *  within required, so that a help drawn without its widget's edges does not compile. */
const WidgetHelpPanel: (
  props: Parameters<typeof TooltipPanel>[0] & { within: Edges },
) => React.ReactPortal = TooltipPanel;

/** What draws a panel of help at a text: the handlers the text takes, and the panel while open. */
interface HelpPanel {
  handlers: {
    onPointerEnter: (event: React.PointerEvent<HTMLElement>) => void;
    onPointerLeave: () => void;
    onPointerDown: () => void;
    onContextMenu: () => void;
    onFocus: (event: React.FocusEvent<HTMLElement>) => void;
    onBlur: () => void;
  };
  /** The panel holding `help` while it is open, and nothing while it is shut. */
  panel: (help: ReactNode) => ReactNode;
}

/** A panel of help that a text opens under the pointer and on keyboard focus, and shuts when
 *  either leaves. `explained` gives the box the panel opens at, the text's with all it explains,
 *  or null for a text that has no help just now. The panel opens under that box, and above it
 *  where the window has no room below or the panel would reach past the widget's bottom edge, so
 *  it lies over neither the text nor what the text explains; what it lies over beyond them shows
 *  again when it shuts. Sideways it keeps inside the widget the text is in, moved in from the
 *  middle of the box and narrowed to the widget's width where it would reach past an edge. The
 *  panel is `Tooltip`'s own, which places a panel in the window: the widget's side edges are kept
 *  by moving the box the panel is placed against, and its top and bottom edges by the box the
 *  panel is given to lie within. */
function useHelpPanel(
  explained: (text: HTMLElement) => Anchor | null,
): HelpPanel {
  const id = useId();
  const container = useRef<Element | undefined>(undefined);
  const text = useRef<HTMLSpanElement>(null);
  const { open, show, hide, hideNow, dismiss, hold, release } =
    useTooltip<Anchor>(SAME_WIDGET);
  const [fit, setFit] = useState<Fit | null>(null);
  const showAt = (at: HTMLElement) => {
    const box = explained(at);
    if (box === null) return;
    const widget = at.closest("[data-widget]");
    if (widget === null)
      throw new Error("a text with help stands in no widget");
    container.current = at.closest("dialog[open]") ?? undefined;
    const { left, right, top, bottom } = widget.getBoundingClientRect();
    show(box, { left, right, top, bottom });
  };
  useLayoutEffect(() => {
    const body = text.current;
    if (open === null || body === null) return;
    // The panel is the box that `TooltipPanel` draws around the text it is given.
    const panel = body.parentElement;
    if (panel === null) return;
    const widget = open.value;
    const room = widget.right - widget.left - 2 * INSET;
    const drawn = panel.getBoundingClientRect().width;
    // What the panel adds around its text: its padding and its border.
    const edges = drawn - body.getBoundingClientRect().width;
    const width = Math.min(drawn, room);
    const middle = (open.anchor.left + open.anchor.right) / 2 - width / 2;
    const inside = Math.max(
      widget.left + INSET,
      Math.min(middle, widget.right - INSET - width),
    );
    setFit({
      of: open,
      shift: inside - middle,
      width: Math.min(HELP_WIDTH, room - edges),
    });
  }, [open]);
  const fitted = fit !== null && fit.of === open ? fit : null;
  const shift = fitted?.shift ?? 0;
  return {
    handlers: {
      onPointerEnter: (event) => {
        if (event.pointerType !== "touch") showAt(event.currentTarget);
      },
      onPointerLeave: () => {
        release();
        hide();
      },
      onPointerDown: dismiss,
      onContextMenu: dismiss,
      onFocus: (event) => {
        if (event.currentTarget.matches(":focus-visible")) {
          showAt(event.currentTarget);
        }
      },
      onBlur: () => {
        release();
        hideNow();
      },
    },
    panel: (help) =>
      open !== null && (
        <WidgetHelpPanel
          id={id}
          anchor={{
            ...open.anchor,
            left: open.anchor.left + shift,
            right: open.anchor.right + shift,
          }}
          placement="below"
          within={{
            top: open.value.top + INSET,
            bottom: open.value.bottom - INSET,
          }}
          container={container.current}
          onPointerEnter={hold}
          onPointerLeave={hide}
        >
          <span
            ref={text}
            className="block"
            style={{ maxWidth: fitted?.width ?? HELP_WIDTH }}
          >
            {help}
          </span>
        </WidgetHelpPanel>
      ),
  };
}

/** The box of an element, as a panel is placed against one. */
function boxOf(element: Element): Anchor {
  const { left, right, top, bottom } = element.getBoundingClientRect();
  return { left, right, top, bottom };
}

/** A text with help on hover and on keyboard focus. The text is a tab stop, so that the keyboard
 *  opens the help, and is marked as holding more by a dotted line under it. The help opens at the
 *  text, clear of the whole of what the text belongs to (`useHelpPanel`). With `href` the text is
 *  also a link, to a page of another site that opens in a new tab. */
export function Help({
  help,
  children,
  className = "",
  plain = false,
  of,
  href,
}: {
  help: ReactNode;
  children: ReactNode;
  className?: string;
  /** Leave the dotted line off, for a part that already reads as one to hover: a tag. */
  plain?: boolean;
  /** What the text belongs to. Without one the help opens under the text itself. */
  of?: HelpOf;
  href?: string;
}): React.ReactElement {
  const textId = `${useId()}-text`;
  const { handlers, panel } = useHelpPanel((text) => {
    const own = boxOf(text);
    const whole = of?.(text);
    if (whole === null || whole === undefined) return own;
    const around = boxOf(whole);
    return {
      ...own,
      top: Math.min(own.top, around.top),
      bottom: Math.max(own.bottom, around.bottom),
    };
  });
  const look = `${plain ? "" : "underline decoration-line-input decoration-dotted underline-offset-[3px]"} ${FOCUS} ${className}`;
  return (
    <>
      {href === undefined ? (
        <span
          // biome-ignore lint/a11y/noNoninteractiveTabindex: the text takes focus so that the keyboard opens its help
          tabIndex={0}
          aria-describedby={textId}
          className={`cursor-help ${look}`}
          {...handlers}
        >
          {children}
        </span>
      ) : (
        <a
          href={href}
          target="_blank"
          rel="noreferrer"
          aria-describedby={textId}
          className={`cursor-pointer ${look}`}
          {...handlers}
        >
          {children}
          <span className="sr-only"> (opens in a new tab)</span>
        </a>
      )}
      {/* The help as the text's description, for a screen reader, which opens no panel. */}
      <span id={textId} hidden data-tooltip-text="">
        {help}
      </span>
      {panel(help)}
    </>
  );
}

/** A variant's origin in the word of its value, with what the value says on hover and focus. A
 *  variant that arose new stands out, and an origin that the data do not show is uncertain.
 *  Raises for a variant that states none, which the record's rules refuse on every variant but a
 *  uniparental disomy. */
export function OriginWord({
  origin,
  of,
  headed = false,
}: {
  origin: Origin;
  /** What the word belongs to, which its help opens under. */
  of?: HelpOf;
  /** The word stands beside a label that names the origin, so an unknown one reads "unknown". */
  headed?: boolean;
}): React.ReactElement {
  if (origin === Origin.UNSPECIFIED) {
    throw new Error(
      "a variant that is no uniparental disomy states its origin",
    );
  }
  return (
    <Help
      of={of}
      className={
        origin === Origin.DE_NOVO
          ? "font-medium text-ink-primary"
          : origin === Origin.UNKNOWN
            ? "text-amber-uncertainty-heading"
            : ""
      }
      help={
        <>
          <span className="mb-[4px] block text-ink-primary">
            {ORIGIN_HELP[origin]}
          </span>
          <span className="block">{ORIGIN_AXIS_HELP}</span>
        </>
      }
    >
      {headed && origin === Origin.UNKNOWN ? "unknown" : originWord(origin)}
    </Help>
  );
}

/** A quiet tag: a fact from a source, in the text face. `TAG` holds its text on one line;
 *  `TAG_BOX` alone is for a text that may have to break inside its tag. */
export const TAG_BOX =
  "inline-block rounded-tag bg-surface-inset px-[5px] text-[14px] leading-[1.5] text-ink-label";
export const TAG = `${TAG_BOX} whitespace-nowrap`;

/** The place of a fact the record lacks: a quiet dash that says what is missing and why, on hover
 *  and focus and to a screen reader. */
export function Absent({
  reason,
  href,
}: {
  reason: string;
  /** A source's page to look the value up on, which the dash links to in a new tab. */
  href?: string;
}): React.ReactElement {
  const { handlers, panel } = useHelpPanel(boxOf);
  const dash = (
    <>
      <span aria-hidden>—</span>
      <span className="sr-only">{reason}</span>
    </>
  );
  return (
    // The reason is the dash's own text for a screen reader, so the panel repeats it for none.
    <>
      {href === undefined ? (
        <span
          // biome-ignore lint/a11y/noNoninteractiveTabindex: the dash takes focus so that the keyboard opens the reason
          tabIndex={0}
          data-absent
          className={`inline-block min-w-[24px] cursor-help text-ink-ghost ${FOCUS}`}
          {...handlers}
        >
          {dash}
        </span>
      ) : (
        <a
          href={href}
          target="_blank"
          rel="noreferrer"
          data-absent
          className={`inline-block min-w-[24px] ${LINK_OUT} ${FOCUS}`}
          {...handlers}
        >
          {dash}
          <span className="sr-only"> (opens in a new tab)</span>
        </a>
      )}
      {panel(reason)}
    </>
  );
}

/** A quiet mark beside a fact that its block holds, where the record says the block lacks
 *  something: what it lacks, on hover and focus and to a screen reader. */
export function GapMark({ reason }: { reason: string }): React.ReactElement {
  const { handlers, panel } = useHelpPanel(boxOf);
  return (
    // The reason is the mark's own text for a screen reader, so the panel repeats it for none.
    <>
      <span
        // biome-ignore lint/a11y/noNoninteractiveTabindex: the mark takes focus so that the keyboard opens the reason
        tabIndex={0}
        data-gap-mark
        // The pseudo-element widens the pointer's target without moving the line.
        className={`relative ml-[4px] inline-flex size-[13px] cursor-help items-center justify-center align-[-2px] text-ink-faint after:absolute after:-inset-[6px] ${FOCUS}`}
        {...handlers}
      >
        <Info aria-hidden className="size-[12px]" strokeWidth={2} />
        <span className="sr-only">{reason}</span>
      </span>
      {panel(reason)}
    </>
  );
}

/** What a block that the record holds lacks, as a line of text under the block. */
export function GapLine({
  reason,
}: {
  reason: string | undefined;
}): React.ReactElement | null {
  if (reason === undefined) return null;
  return (
    <span className={`block text-[14px] leading-[1.5] ${STATEMENT}`}>
      {unbroken(reason)}
    </span>
  );
}

/** The place of a value its source does not state, in a table or a list of values. */
export function Unstated({
  words = "not stated",
}: {
  words?: string;
}): React.ReactElement {
  return <span className={STATEMENT}>{words}</span>;
}

/** The cell of a number that its source does not state, in a table of numbers. */
export function Blank(): React.ReactElement {
  return (
    <span className="text-ink-ghost">
      <span aria-hidden>—</span>
      <span className="sr-only">not stated</span>
    </span>
  );
}

/** A term that a source writes without a space, such as `splice_region_variant`, with a place to
 *  break the line after each `_` and `&`. The term is drawn as it is written. */
export function breakable(term: string): ReactNode {
  return term.split(/(?<=[_&])/).map((part, index) => (
    // biome-ignore lint/suspicious/noArrayIndexKey: the parts are the term in its order
    <Fragment key={index}>
      {index > 0 && <wbr />}
      {part}
    </Fragment>
  ));
}

/** A consequence term as a reader says it: without the `_variant` that ends most terms, and with a
 *  space for each underscore, so `splice_region_variant` reads `splice region` and `stop_gained`
 *  reads `stop gained`. */
function shortConsequence(term: string): string {
  return term.replace(/_variant$/, "").replaceAll("_", " ");
}

/** The consequence terms of an annotation, every one in the record's order, which is the order of
 *  the family's tables: the most severe term first. A list that showed one term would hide that the
 *  annotator states others of the same variant on the same transcript. A line breaks between two
 *  terms before it breaks inside one. `shortened` draws each term in its short form, as a variant's
 *  line and card do; the full evidence draws each as the tables write it. */
export function Consequences({
  terms,
  shortened = false,
}: {
  terms: readonly string[];
  shortened?: boolean;
}): ReactNode {
  return terms.map((term, index) => (
    // biome-ignore lint/suspicious/noArrayIndexKey: the terms are drawn in the record's order
    <Fragment key={index}>
      {index > 0 && " "}
      <span className="inline-block max-w-full">
        {shortened ? shortConsequence(term) : breakable(term)}
        {index < terms.length - 1 && ","}
      </span>
    </Fragment>
  ));
}

/** The rows of a list of named values: in two columns where the widget is wide enough. */
export const ROWS =
  "m-0 grid grid-cols-1 gap-y-[2px] text-[14.5px] leading-[1.55] @[520px]:grid-cols-[96px_minmax(0,1fr)] @[520px]:gap-x-[10px]";
export const TERM = "text-ink-label";
export const VALUE = "m-0 min-w-0";

/** A table inside an opened panel, its headings, the gap after a column and a cell of numbers. A
 *  table is as wide as its columns need, so that a row's numbers stay near what they are of, and
 *  its columns stand closer in a narrow widget, where they would otherwise not all fit. */
export const TABLE = "border-collapse text-[14.5px] leading-[1.5]";
/** The gap after a column, on a cell that is not its row's last. */
export const GAP =
  "[&:not(:last-child)]:pr-[12px] @[560px]:[&:not(:last-child)]:pr-[22px]";
export const HEAD = `border-b border-line-row py-[2px] ${GAP} text-left align-bottom text-[13.5px] font-medium text-ink-label`;
export const NUMBER = `py-[2px] ${GAP} text-right align-top tabular-nums`;

/** Where a block of facts came from, in small print: the rpc or the tables that answered, and the
 *  datasets behind the answer, each with its version or its file. */
export function SourceLine({
  source,
}: {
  source: Source | undefined;
}): React.ReactElement | null {
  if (source === undefined) return null;
  return (
    <p className="m-0 mt-[3px] text-[13.5px] leading-[1.5] text-ink-faint wrap-anywhere">
      <SourceEntries
        name={
          <>
            Source{" "}
            <span className="font-mono text-[13px]">
              {unbroken(source.name)}
            </span>
          </>
        }
        joint=": "
        versions={source.versions}
      />
    </p>
  );
}

/** A source of a block of facts as the help on the block's heading names it: the rpc or the tables
 *  that answered, and the datasets behind the answer, each with its version or its file. */
export interface NamedSource {
  name: string;
  versions: readonly string[];
}

/** The sources of a block of facts, a line each, as the help on the block's heading holds them. */
export function SourceWords({
  sources,
}: {
  sources: readonly NamedSource[];
}): React.ReactElement {
  return (
    <>
      {sources.map((source, index) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: the sources are drawn in the record's order
        <span key={index} data-source className="block wrap-anywhere">
          <SourceEntries
            name={
              <>
                Source{" "}
                <span className="font-mono text-[12px]">
                  {unbroken(source.name)}
                </span>
              </>
            }
            joint=": "
            versions={source.versions}
          />
        </span>
      ))}
    </>
  );
}

/** A level that a rating states. */
type Level = Exclude<Strength, Strength.UNSPECIFIED>;

/** The level of a rating. Raises for a rating that states none, which the record's rules refuse. */
function levelOf(rating: Rating): Level {
  if (rating.level === Strength.UNSPECIFIED) {
    throw new Error("a rating states its level");
  }
  return rating.level;
}

const FILLED: Record<Level, number> = {
  [Strength.STRONG]: 3,
  [Strength.MODERATE]: 2,
  [Strength.WEAK]: 1,
};

// Green for strong, amber for moderate, slate for weak: the three tones of the outcome.
const FILL: Record<Level, string> = {
  [Strength.STRONG]: "bg-status-done-dot",
  [Strength.MODERATE]: "bg-amber-uncertainty-icon",
  [Strength.WEAK]: "bg-ink-faint",
};

const SEGMENTS = [0, 1, 2];

/** A rating's level as three segments. Drawn for the eye alone: the word beside it says the
 *  level. */
function Meter({ level }: { level: Level }): React.ReactElement {
  const filled = FILLED[level];
  const fill = FILL[level];
  return (
    <span aria-hidden className="mx-[7px] inline-flex gap-[2px] align-[-0.5px]">
      {SEGMENTS.map((segment) => (
        <span
          key={segment}
          className={`h-[8px] w-[9px] rounded-[2px] ${segment < filled ? fill : "bg-line-primary"}`}
        />
      ))}
    </span>
  );
}

/** What a rating's label says on hover and focus: what the axis rates, and what each level of it
 *  says, in the words of the record's comments. */
function RatingHelpText({ help }: { help: RatingHelp }): React.ReactElement {
  return (
    <>
      <span className="block">{help.axis}</span>
      {([Strength.STRONG, Strength.MODERATE, Strength.WEAK] as const).map(
        (level) => (
          <span key={level} className="mt-[4px] block">
            <span className="font-semibold text-ink-primary">
              {strengthWord(level)}:
            </span>{" "}
            {help.levels[level]}
          </span>
        ),
      )}
    </>
  );
}

/** A rating's passage, which the help on its label opens under. */
const PASSAGE = within("[data-rating]");

/** One of the ratings, as a passage of its own: its label with help, a three-segment meter, the
 *  level's word and the reason, which runs on from the level. A rating that the record leaves out,
 *  as an entry or a diagnosis may, reads "not rated" and draws no meter. `whole` draws the reason
 *  in full; otherwise the passage is cut after its second line, and a reason that the cut hides a
 *  part of shows in full on hover and focus. */
export function RatingLine({
  label,
  help,
  rating,
  whole,
}: {
  label: string;
  help: RatingHelp;
  rating: Rating | undefined;
  whole: boolean;
}): React.ReactElement {
  const passage = useRef<HTMLParagraphElement>(null);
  return (
    <p
      ref={passage}
      data-rating={label}
      className={`m-0 min-w-0 text-[14.5px] leading-[1.55] wrap-anywhere ${PROSE} ${whole ? "" : "line-clamp-2"}`}
    >
      <Help
        help={<RatingHelpText help={help} />}
        className="font-semibold text-ink-primary"
        of={PASSAGE}
      >
        {label}
      </Help>
      {rating === undefined ? (
        <>
          {" "}
          <Help
            help={UNRATED_HELP}
            className={`ml-[4px] ${STATEMENT}`}
            of={PASSAGE}
          >
            not rated
          </Help>
        </>
      ) : (
        <>
          <Meter level={levelOf(rating)} />
          <span className="font-medium text-ink-primary">
            {strengthWord(rating.level)}
          </span>
          {rating.reason !== "" &&
            (whole ? (
              <span className="ml-[4px] text-ink-body">
                {" "}
                {unbroken(rating.reason)}
              </span>
            ) : (
              <CutReason reason={rating.reason} passage={passage} />
            ))}
        </>
      )}
    </p>
  );
}

/** The reason of a rating in a passage that is cut after its second line. While the cut hides a
 *  part of the passage, the reason is a tab stop and shows the whole of itself on hover and on
 *  keyboard focus, under the passage. A screen reader reads the whole reason in the passage, so
 *  the panel repeats it for none. */
function CutReason({
  reason,
  passage,
}: {
  reason: string;
  passage: React.RefObject<HTMLParagraphElement | null>;
}): React.ReactElement {
  const [cut, setCut] = useState(false);
  // The whole reason opens under the passage, and only while the passage is cut.
  const { handlers, panel } = useHelpPanel(() => {
    const element = passage.current;
    return element !== null && isCut(element) ? boxOf(element) : null;
  });
  // An effect after the commit: the passage is this text's parent, whose ref is set after the
  // layout effects of what it holds have run.
  useEffect(() => {
    const element = passage.current;
    if (element === null) return;
    const measure = () => setCut(isCut(element));
    measure();
    // The cut comes and goes with the widget's width.
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [passage]);
  return (
    <>
      <span
        {...(cut ? { tabIndex: 0 } : {})}
        data-cut-reason
        className={`ml-[4px] text-ink-muted ${FOCUS}`}
        {...handlers}
      >
        {" "}
        {unbroken(reason)}
      </span>
      {panel(unbroken(reason))}
    </>
  );
}

/** The heading of a block of facts that the record holds from a source: the block's name, which
 *  says on hover and on keyboard focus where the block came from. A block that the record states
 *  no source of has a plain heading. */
export function SourcedHeading({
  children,
  sources,
}: {
  children: ReactNode;
  /** The block's sources, in the record's order; none where the record states none. */
  sources: readonly NamedSource[];
}): React.ReactElement {
  if (sources.length === 0) return <PartHeading>{children}</PartHeading>;
  return (
    <PartHeading>
      <Help help={<SourceWords sources={sources} />}>{children}</Help>
    </PartHeading>
  );
}

/** A small heading inside an opened panel. */
export function PartHeading({
  children,
}: {
  children: ReactNode;
}): React.ReactElement {
  return (
    <h5 className="m-0 mb-[3px] text-[14px] leading-[1.5] font-semibold text-ink-label">
      {children}
    </h5>
  );
}

/** How a link to a page of another site looks: blue and underlined. */
export const LINK_OUT =
  "text-agent-fg underline underline-offset-2 hover:text-ink-primary";

/** A link to a page of another site about what the widget shows, opened in a new tab. */
export function OutLink({
  href,
  children,
}: {
  href: string;
  children: ReactNode;
}): React.ReactElement {
  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer"
      className={`whitespace-nowrap ${LINK_OUT} ${FOCUS}`}
    >
      {children}
      <span className="sr-only"> (opens in a new tab)</span>
    </a>
  );
}

function Allele({ allele }: { allele: string }): React.ReactElement {
  const text = alleleText(allele);
  return (
    <>
      {/* At most twenty letters, so it is never broken: a symbolic allele reads as one word. */}
      <span className="whitespace-nowrap">{text.shown}</span>
      {text.cut && (
        <span className="font-sans text-[14px] whitespace-nowrap text-ink-muted">
          {" "}
          ({grouped(allele.length)} bp)
        </span>
      )}
    </>
  );
}

/** A variant as the row of a call file states it: where it lies, its two alleles, and for a
 *  symbolic allele its end and its length. A long allele is cut to its two ends, with its length;
 *  `InFullFolds` holds the whole of it. A symbolic allele's reference base, which stands in its
 *  row for no base the variant changes, is drawn only with `whole`. */
export function CallFileRow({
  variant,
  whole = false,
}: {
  variant: Variant;
  whole?: boolean;
}): React.ReactElement {
  const span = structuralSpan(variant);
  return (
    // Where it lies, its alleles and its end are each a box of their own, so a line too narrow for
    // all of them breaks between them and never inside one.
    <span className={`${SEQUENCE} text-ink-primary`}>
      <span className="whitespace-nowrap">
        {variant.chrom}:{grouped(variant.pos)}
      </span>{" "}
      {(whole || !isSymbolic(variant)) && (
        <>
          <span className="inline-block">
            <Allele allele={variant.ref} /> <span aria-hidden>&gt;</span>
            <span className="sr-only">to</span>
          </span>{" "}
        </>
      )}
      <span className="inline-block">
        <Allele allele={variant.alt} />
        {span !== undefined && (
          <span className="font-sans text-[14.5px] text-ink-muted">,</span>
        )}
      </span>
      {span !== undefined && (
        <span className="font-sans text-[14.5px] text-ink-muted">
          {" "}
          <span className="inline-block whitespace-nowrap">
            end{" "}
            <span className="font-mono tabular-nums">{grouped(span.end)}</span>
            {span.length !== undefined && ` (${span.length})`}
          </span>
        </span>
      )}
    </span>
  );
}

/** An HGVS expression as a variant's line draws it: whole, or cut to its two ends with its length;
 *  `InFullFolds` holds the whole of a cut one. */
function Hgvs({ expression }: { expression: string }): React.ReactElement {
  const text = hgvsText(expression);
  return (
    <>
      {text.shown}
      {text.cut && (
        <span className="font-sans text-[14px] font-normal whitespace-nowrap text-ink-muted">
          {" "}
          ({grouped(expression.length)} characters)
        </span>
      )}
    </>
  );
}

/** A variant by the name its line gives it: its HGVS c. and p. without their accessions where its
 *  facts annotate it, and the row of the call file otherwise. */
export function VariantNameText({
  variant,
}: {
  variant: Variant;
}): React.ReactElement {
  const hgvs = hgvsName(variant);
  if (hgvs === undefined) return <CallFileRow variant={variant} />;
  return (
    // Each expression is a box of its own, so a line too narrow for both breaks between them, and
    // one too long for a line fills each line it takes.
    <span className={`${SEQUENCE} break-all`}>
      {hgvs.c !== "" && (
        <span className="inline-block max-w-full text-ink-primary">
          <Hgvs expression={hgvs.c} />
        </span>
      )}
      {hgvs.c !== "" && hgvs.p !== "" && " "}
      {hgvs.p !== "" && (
        <span
          className={`inline-block max-w-full ${hgvs.c === "" ? "text-ink-primary" : "text-ink-muted"}`}
        >
          <Hgvs expression={hgvs.p} />
        </span>
      )}
    </span>
  );
}

/** The transcript that the run named for a variant: its accession, and a tag saying whose choice
 *  it is, so that what is read on it is never taken for the gene's MANE Select transcript. The
 *  tag's help says on which transcript a variant is read otherwise; it opens under what `of`
 *  finds. */
export function NamedTranscript({
  accession,
  of,
}: {
  accession: string;
  of?: HelpOf;
}): React.ReactElement {
  return (
    // The accession is held on one line, and the tag goes under it where a line holds only one.
    <span data-named-transcript>
      <span className={`${SEQUENCE} whitespace-nowrap text-ink-label`}>
        {accession}
      </span>{" "}
      <Help plain of={of} help={NAMED_TRANSCRIPT_HELP}>
        <span className={TAG}>run's choice</span>
      </Help>
    </span>
  );
}

/** The folds of a variant whose line cuts an HGVS expression or an allele: one for each part cut,
 *  each a button that opens a box holding the part in full. Nothing for a variant that is drawn
 *  whole. */
export function InFullFolds({
  variant,
  name,
}: {
  variant: Variant;
  /** What the variant is called, which tells one variant's folds from another's. */
  name: string;
}): React.ReactElement | null {
  const parts = cutParts(variant);
  if (parts.length === 0) return null;
  return (
    <div className="pb-[3px]">
      {parts.map((part) => (
        <InFullFold key={part.title} part={part} of={name} />
      ))}
    </div>
  );
}

function InFullFold({
  part,
  of,
}: {
  part: CutPart;
  of: string;
}): React.ReactElement {
  const id = useId();
  const buttonId = `${id}-button`;
  const boxId = `${id}-box`;
  const [open, setOpen] = useState(false);
  return (
    <div>
      <button
        type="button"
        id={buttonId}
        aria-label={`${part.title} in full, ${of}`}
        aria-expanded={open}
        aria-controls={open ? boxId : undefined}
        onClick={() => setOpen((shown) => !shown)}
        className={`flex items-baseline gap-[6px] text-left text-[14.5px] text-ink-muted hover:text-ink-body ${FOCUS}`}
      >
        <span
          aria-hidden
          className={`w-[10px] shrink-0 text-[12px] transition-transform motion-reduce:transition-none ${open ? "rotate-90" : ""}`}
        >
          ▸
        </span>
        {part.title} in full
      </button>
      {open && <InFull id={boxId} labelledBy={buttonId} part={part} />}
    </div>
  );
}

/** The box an open fold shows: the part in full, scrolled with the keyboard as with the pointer. */
function InFull({
  id,
  labelledBy,
  part,
}: {
  id: string;
  labelledBy: string;
  part: CutPart;
}): React.ReactElement {
  const { head, omitted, tail } = fullAllele(part.whole);
  return (
    // biome-ignore lint/a11y/useSemanticElements: a fieldset is a form's group; this one holds text to read
    <div
      id={id}
      role="group"
      aria-labelledby={labelledBy}
      // biome-ignore lint/a11y/noNoninteractiveTabindex: a box that scrolls takes focus, so that the keyboard scrolls it
      tabIndex={0}
      className="tscroll mt-[3px] mb-[3px] max-h-[148px] select-text overflow-auto break-all rounded-button border border-line-softest bg-surface-inset px-[11px] py-[7px] font-mono text-[13.5px] leading-[1.5] text-ink-label focus-visible:outline-2 focus-visible:outline-agent-fg"
    >
      {head}
      {omitted > 0 && (
        <span className="block py-[4px] font-sans text-ink-muted">
          … {grouped(omitted)} {part.unit} not drawn …
        </span>
      )}
      {tail}
    </div>
  );
}

/** A predictor's name as the widget writes it. SpliceAI's name is a link to the Broad Institute's
 *  SpliceAI lookup for the variant, opened in a new tab, and which of its scores it is follows the
 *  link as plain text. */
export function PredictorName({
  score,
  variant,
}: {
  score: PredictorScore;
  variant: Variant;
}): React.ReactElement {
  const url =
    score.predictor === Predictor.SPLICEAI_MAX
      ? spliceaiUrl(variant)
      : undefined;
  if (url === undefined) return <>{predictorWord(score.predictor)}</>;
  return (
    <>
      <a
        href={url}
        target="_blank"
        rel="noreferrer"
        className={`${LINK_OUT} ${FOCUS}`}
      >
        {SPLICEAI}
        <span className="sr-only"> (opens in a new tab)</span>
      </a>{" "}
      {SPLICEAI_SCORE}
    </>
  );
}

/** The colour of a score: by how it bears on the diagnosis (`scoreSupport`), where it does; the plain
 *  text colour otherwise. */
export function scoreTone(score: PredictorScore): string {
  const support = scoreSupport(score);
  return support === undefined
    ? "text-ink-primary"
    : `font-medium ${SUPPORT_TONE[support]}`;
}
