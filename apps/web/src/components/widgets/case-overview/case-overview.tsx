"use client";

import { Check } from "lucide-react";
import { Fragment, useId, useMemo, useState } from "react";
import { RetryButton } from "@/components/families/retry-button";
import { Tooltip } from "@/components/ui/tooltip";
import type { DescribeProjectFamilyResponse } from "@/models/sample-metadata";
import { type CaseOverview, CaseOverviewSchema } from "@/models/widgets";
import { addressName, type GuardAddress } from "@/widgets/guard-operation";
import { CARD_WIDTH, PROSE, unbroken } from "../case-analysis-layout";
import { DisclosurePanel, DisclosureRow } from "../disclosure";
import { type FamilyState, memberLabel, useFamilyRead } from "../family/family";
import {
  JudgementFailure,
  JudgementMarker,
  NoteControl,
} from "../judgement-controls";
import type { WidgetProps } from "../registry";
import { type GuardState, useJudgements } from "../use-judgements";
import { FamilyRecord } from "./family-record";
import {
  affectedMembers,
  counted,
  type DataLine,
  dataLines,
  type HighlightedTerm,
  highlightedTerms,
  kindWords,
  membersWithOnset,
  recordContents,
  sequencedMembers,
  sequencingTypeLabel,
  termCounts,
} from "./model";
import { Pedigree } from "./pedigree";
import { layoutPedigree } from "./pedigree-layout";

// The Case widget, which opens the working document of a case analysis: the agent's reading of
// the family's phenotype record in one or two sentences, with the terms it found most telling,
// beside what the sample registry holds about the family, read when the widget is shown: its
// pedigree, who was sequenced, and what data there is. One band by default; the whole record one
// click down.

/** A blank that stands where something of the family will be, while the family is being read. */
const BLANK = "rounded-[6px] bg-surface-inset motion-safe:animate-pulse";

const ACCURATE: GuardAddress = { steps: [], guard: "summary_accurate" };
const NOTE: GuardAddress = { steps: [], guard: "note" };

export function CaseOverviewWidget(
  props: WidgetProps<CaseOverview>,
): React.ReactElement {
  const { payload, revision } = props;
  const title = useId();
  const guards = useJudgements(props, CaseOverviewSchema, [ACCURATE, NOTE]);
  const accurate = guards.get(addressName(ACCURATE));
  const note = guards.get(addressName(NOTE));
  if (accurate === undefined || note === undefined) {
    throw new Error("the case overview has no guards on its summary");
  }
  const { state, retry } = useFamilyRead();
  const summary = (
    <Summary
      text={payload.phenotypeSummary}
      accurate={accurate}
      note={note}
      readOnly={revision.curatorEmail === null}
    />
  );
  return (
    <section
      data-widget="case-overview"
      aria-labelledby={title}
      className={`@container my-[16px] rounded-card border border-line-primary bg-white text-ink-body ${CARD_WIDTH}`}
    >
      <Heading id={title} state={state} />
      {state.status === "ready" ? (
        <Ready
          family={state.family}
          highlighted={payload.highlightedTermIds}
          features={payload.highlightedFeatures}
          summary={summary}
        />
      ) : (
        <>
          <Band
            pedigree={
              state.status === "loading" ? (
                <div aria-hidden className={`h-[110px] w-[88px] ${BLANK}`} />
              ) : null
            }
          >
            {summary}
            <NoFamily
              state={state}
              retry={retry}
              highlighted={payload.highlightedTermIds}
              features={payload.highlightedFeatures}
            />
          </Band>
          {state.status === "loading" && (
            <div
              aria-hidden
              className="border-t border-line-soft px-[14px] py-[7px]"
            >
              <div className={`h-[16px] w-[45%] ${BLANK}`} />
            </div>
          )}
        </>
      )}
    </section>
  );
}

/** The heading line: "Case", the family's external id, and what follows from its record. */
function Heading({
  id,
  state,
}: {
  id: string;
  state: FamilyState;
}): React.ReactElement {
  const family = state.status === "ready" ? state.family : null;
  return (
    <header className="flex flex-wrap items-baseline gap-x-[14px] gap-y-[2px] px-[14px] pt-[10px] pb-[8px]">
      <h3 id={id} className="m-0 text-[15.5px] font-semibold text-ink-primary">
        Case
        {family !== null && (
          <>
            {" "}
            <span className="font-mono text-[14.5px] font-medium whitespace-nowrap">
              {family.externalId}
            </span>
          </>
        )}
      </h3>
      {family !== null && <Facts family={family} />}
    </header>
  );
}

/** The most members whose ages of onset the heading lists, each with its member. A family with
 *  more has their number there. */
const ONSETS_LISTED = 3;

function Facts({
  family,
}: {
  family: DescribeProjectFamilyResponse;
}): React.ReactElement {
  const sequenced = sequencedMembers(family).length;
  const affected = affectedMembers(family).length;
  const withOnset = membersWithOnset(family);
  return (
    <dl
      data-section="facts"
      className="m-0 flex min-w-0 flex-wrap gap-x-[14px] gap-y-[1px] text-[14.5px]"
    >
      <Fact name="Sequenced">
        {sequenced} of {counted(family.members.length, "member", "members")}
      </Fact>
      <Fact name="Affected">
        {affected === 0 ? "no member" : counted(affected, "member", "members")}
      </Fact>
      {withOnset.length > 0 && (
        <Fact name="Onset">
          {withOnset.length <= ONSETS_LISTED ? (
            withOnset.map((member, index) => (
              <Fragment key={member.participantId}>
                {index > 0 && " "}
                {/* A box of its own, so that a narrow heading breaks between two members' onsets
                    before it breaks inside one. */}
                <span className="inline-block max-w-full">
                  {member.ageOfOnset} in{" "}
                  <span className="font-mono text-[13.5px] whitespace-nowrap">
                    {member.externalId}
                  </span>
                  {index < withOnset.length - 1 && ";"}
                </span>
              </Fragment>
            ))
          ) : (
            // Every one of them is in the member's clinical record, one click down.
            <>recorded for {withOnset.length} members</>
          )}
        </Fact>
      )}
    </dl>
  );
}

function Fact({
  name,
  children,
}: {
  name: string;
  children: React.ReactNode;
}): React.ReactElement {
  return (
    <div className="flex min-w-0 gap-[5px]">
      <dt className="shrink-0 text-ink-faint">{name}</dt>
      <dd className="m-0 min-w-0 text-ink-body [overflow-wrap:anywhere]">
        {children}
      </dd>
    </div>
  );
}

/** The band every state of the widget draws: the pedigree, or what stands in its place, beside
 *  the summary and what follows it. Where the pane has no room for the two side by side, with the
 *  summary at a readable measure, the pedigree sits above. */
function Band({
  pedigree,
  children,
}: {
  pedigree: React.ReactNode;
  children: React.ReactNode;
}): React.ReactElement {
  return (
    <div className="flex flex-wrap gap-x-[16px] gap-y-[10px] border-t border-line-soft px-[14px] pt-[11px] pb-[12px]">
      {pedigree !== null && (
        <div className="max-w-full min-w-0 pt-[1px]">{pedigree}</div>
      )}
      <div className="flex min-w-0 flex-[1_1_340px] flex-col gap-[8px]">
        {children}
      </div>
    </div>
  );
}

function Ready({
  family,
  highlighted,
  features,
  summary,
}: {
  family: DescribeProjectFamilyResponse;
  highlighted: readonly string[];
  features: readonly string[];
  summary: React.ReactNode;
}): React.ReactElement {
  const [open, setOpen] = useState(false);
  const panel = useId();
  const layout = useMemo(() => layoutPedigree(family.members), [family]);
  return (
    <>
      <Band
        pedigree={
          layout === null ? (
            <p
              data-section="pedigree"
              className="m-0 max-w-[230px] text-[14.5px] leading-[1.45] text-ink-muted"
            >
              No pedigree is drawn: the fathers and mothers that the registry
              records for this family&apos;s members cannot be laid out in rows
              without crossing. The member table gives each member&apos;s
              recorded father and mother.
            </p>
          ) : (
            <Pedigree family={family} layout={layout} />
          )
        }
      >
        {summary}
        <Terms family={family} highlighted={highlighted} features={features} />
        <Data family={family} />
      </Band>
      <div className="border-t border-line-soft px-[14px] py-[5px]">
        <DisclosureRow
          open={open}
          onToggle={() => setOpen(!open)}
          controls={panel}
          label="The family's record"
        >
          <span className="block text-[14.5px] text-ink-muted">
            <span className="text-ink-label">The family&apos;s record</span>
            {": "}
            {recordContents(family)}
          </span>
        </DisclosureRow>
        {open && (
          <DisclosurePanel id={panel} className="mt-[2px] mb-[6px]">
            <FamilyRecord family={family} pedigreeDrawn={layout !== null} />
          </DisclosurePanel>
        )}
      </div>
    </>
  );
}

/** The agent's summary with a user's judgement of it: the tick that it is accurate, and a note. A
 *  revision that is only read states what the tick and the note say and offers no control. */
function Summary({
  text,
  accurate,
  note,
  readOnly,
}: {
  text: string;
  accurate: GuardState;
  note: GuardState;
  readOnly: boolean;
}): React.ReactElement {
  const ticked = accurate.view.value === true;
  const noteText = typeof note.view.value === "string" ? note.view.value : "";
  return (
    <div
      data-section="summary"
      className="flex flex-wrap items-start gap-x-[10px] gap-y-[5px]"
    >
      {/* The paragraph takes the line up to the tick, which so keeps its place at the line's end. */}
      <p className="m-0 min-w-0 flex-1 basis-[260px] text-[16px] leading-[1.5] text-ink-primary [overflow-wrap:anywhere]">
        <span className={`block ${PROSE}`}>{unbroken(text)}</span>
      </p>
      {readOnly ? (
        <>
          <span
            className={`inline-flex shrink-0 items-center gap-[4px] pt-[2px] text-[14px] ${
              ticked ? "text-status-done-fg" : "text-ink-faint"
            }`}
          >
            {ticked && <Check aria-hidden className="size-[13px]" />}
            {ticked ? "Marked accurate" : "Not marked accurate"}
          </span>
          {noteText !== "" && (
            <div
              data-section="note"
              className="order-last w-full basis-full rounded-[9px] border border-user-bubble-border bg-user-bubble-bg px-[10px] py-[7px]"
            >
              <div className="mb-[2px] text-[13.5px] text-ink-muted">
                A curator&apos;s note
              </div>
              <p className="m-0 whitespace-pre-wrap text-[15.5px] leading-[1.5] text-ink-body">
                {noteText}
              </p>
            </div>
          )}
        </>
      ) : (
        // One note control wherever it draws, so that it keeps the focus it moves: its button
        // beside the tick, and its editor and the saved note on a line of their own, for which
        // this box steps aside and leaves the two to the row.
        <div
          className={
            noteText !== "" || note.draft !== undefined
              ? "contents"
              : "flex shrink-0 items-center gap-[8px]"
          }
        >
          <label className="inline-flex shrink-0 cursor-pointer items-center gap-[5px] pt-[2px] text-[14.5px] text-ink-label has-disabled:cursor-default">
            <input
              type="checkbox"
              checked={ticked}
              disabled={!accurate.editable}
              onChange={(event) => accurate.set(event.target.checked)}
              aria-label="The summary and the highlighted terms and features are accurate"
              className="size-[14px] accent-primary"
            />
            Accurate
            {accurate.view.marker !== undefined && (
              <JudgementMarker state={accurate.view.marker} />
            )}
          </label>
          <NoteControl guard={note} label="the case summary" compact />
        </div>
      )}
      {(accurate.failure !== undefined || note.failure !== undefined) && (
        <div className="flex basis-full flex-col gap-[3px]">
          <JudgementFailure failure={accurate.failure} />
          <JudgementFailure failure={note.failure} />
        </div>
      )}
    </div>
  );
}

/** What stands under the summary while the family is not there: that it is being read, why it
 *  could not be, or that the Analysis is about none. Once the read has ended without a family, the
 *  highlighted terms are drawn by their ids, which is all the widget knows of them. The highlighted
 *  features need nothing of the family and are drawn throughout. */
function NoFamily({
  state,
  retry,
  highlighted,
  features,
}: {
  state: Exclude<FamilyState, { status: "ready" }>;
  retry: () => void;
  highlighted: readonly string[];
  features: readonly string[];
}): React.ReactElement {
  const ids = (highlighted.length > 0 || features.length > 0) && (
    <div data-section="terms" className="flex flex-wrap gap-[5px]">
      {highlighted.length > 0 && (
        <ul
          aria-label="Highlighted terms"
          className="m-0 contents list-none p-0"
        >
          {highlighted.map((id) => (
            <li
              key={id}
              className="rounded-chip border border-line-soft bg-surface-cream px-[7px] py-[1px] font-mono text-[13.5px] leading-[20px] text-ink-body"
            >
              {id}
            </li>
          ))}
        </ul>
      )}
      <Features features={features} />
    </div>
  );
  if (state.status === "loading") {
    return (
      <div className="flex flex-col gap-[8px]" data-section="family-loading">
        <span role="status" className="sr-only">
          Reading the family from the sample registry…
        </span>
        {/* A blank for each highlighted term and for the data line, so that the band is about as
            tall as it will be with the family in it. */}
        <div className="flex flex-wrap gap-x-[5px] gap-y-[4px]">
          {(highlighted.length + features.length === 0
            ? [""]
            : highlighted
          ).map((id) => (
            <div
              aria-hidden
              key={id}
              className={`h-[22px] w-[150px] ${BLANK}`}
            />
          ))}
          <Features features={features} />
        </div>
        <div aria-hidden className={`h-[20px] w-[55%] ${BLANK}`} />
      </div>
    );
  }
  if (state.status === "error") {
    return (
      <>
        {ids}
        <div
          data-section="family-error"
          className="flex flex-wrap items-center gap-x-[10px] gap-y-[5px] rounded-[7px] border border-amber-uncertainty-border bg-amber-uncertainty-bg px-[10px] py-[7px] text-[14.5px] text-amber-uncertainty-body"
        >
          <p role="alert" className="m-0 min-w-0 flex-1 basis-[220px]">
            The family&apos;s members, terms and data are not shown.{" "}
            {state.message}
          </p>
          <RetryButton onClick={retry} />
        </div>
      </>
    );
  }
  return (
    <>
      {ids}
      <p
        data-section="family-none"
        className="m-0 text-[14.5px] text-ink-muted"
      >
        This Analysis is not a case analysis of a family, so there is no family
        record to show beside the summary.
      </p>
    </>
  );
}

/** The terms the agent highlighted, each a chip that says for how many members the registry
 *  records it as present and as absent, then the features it highlighted, and after them how many
 *  further terms the registry records either way. */
function Terms({
  family,
  highlighted,
  features,
}: {
  family: DescribeProjectFamilyResponse;
  highlighted: readonly string[];
  features: readonly string[];
}): React.ReactElement {
  const terms = highlightedTerms(family, highlighted);
  const all = termCounts(family);
  const more = termCounts(family, highlighted);
  return (
    <div
      data-section="terms"
      className="flex flex-wrap items-center gap-x-[5px] gap-y-[4px]"
    >
      {terms.length > 0 && (
        <ul
          aria-label="Highlighted terms"
          className="m-0 contents list-none p-0"
        >
          {terms.map((term) => (
            <li key={term.id} className="contents">
              <TermChip term={term} />
            </li>
          ))}
        </ul>
      )}
      <Features features={features} />
      <span className="pl-[3px] text-[14px] text-ink-muted">
        {all.present === 0 && all.absent === 0
          ? "The registry records no phenotype term for this family."
          : terms.length === 0
            ? [
                counted(more.present, "term present", "terms present"),
                more.absent > 0 ? `${more.absent} absent` : null,
              ]
                .filter((part) => part !== null)
                .join(", ")
            : [
                more.present > 0 ? `${more.present} more present` : null,
                more.absent > 0 ? `${more.absent} more absent` : null,
              ]
                .filter((part) => part !== null)
                .join(", ")}
      </span>
    </div>
  );
}

const CHIP =
  "inline-flex max-w-full items-baseline gap-[5px] rounded-chip border px-[7px] py-[1px] text-[14px] leading-[20px]";

/** The features the agent highlighted, each a chip of the record's words; nothing where it
 *  highlighted none. The list lays its chips out among its parent's. */
function Features({
  features,
}: {
  features: readonly string[];
}): React.ReactElement | null {
  if (features.length === 0) return null;
  return (
    <ul
      aria-label="Highlighted features"
      className="m-0 contents list-none p-0"
    >
      {features.map((feature) => (
        <li key={feature} className="contents">
          <Tooltip content="Stated by the analysis from the free text of the family's record.">
            <span
              data-feature={feature}
              className={`${CHIP} border-line-soft bg-white text-ink-body`}
            >
              <span className="min-w-0 [overflow-wrap:anywhere]">
                {unbroken(feature)}
              </span>
            </span>
          </Tooltip>
        </li>
      ))}
    </ul>
  );
}

/** In how many members the registry records a term as present and as absent, in the words of its
 *  chip: "present in 2", "absent in 1", "present in 1, absent in 1". The registry marks no index
 *  case, so the words count members and say nothing of a patient. Undefined for a term that it
 *  records for nobody. */
function recordedIn(term: HighlightedTerm): string | undefined {
  const said = [
    term.presentIn.length > 0 ? `present in ${term.presentIn.length}` : null,
    term.absentIn.length > 0 ? `absent in ${term.absentIn.length}` : null,
  ].filter((part) => part !== null);
  return said.length === 0 ? undefined : said.join(", ");
}

function TermChip({ term }: { term: HighlightedTerm }): React.ReactElement {
  const named = (members: HighlightedTerm["presentIn"]): string =>
    members.map(memberLabel).join(", ");
  const present = term.presentIn.length > 0;
  const absent = term.absentIn.length > 0;
  const recorded = recordedIn(term);
  const name =
    term.label === "" ? (
      <span className="font-mono text-[13.5px]">{term.id}</span>
    ) : (
      <span className="min-w-0 [overflow-wrap:anywhere]">
        {unbroken(term.label)}
      </span>
    );
  return (
    <Tooltip
      content={
        <span className="flex flex-col">
          <span className="font-mono text-[13.5px]">{term.id}</span>
          {term.label === "" && recorded !== undefined && (
            <span>The ontology release has no label for this id.</span>
          )}
          {term.obsolete && <span>Obsolete in the ontology release.</span>}
          {present && <span>Present in {named(term.presentIn)}</span>}
          {absent && <span>Absent in {named(term.absentIn)}</span>}
          {recorded === undefined && (
            <span>
              The registry records this term for no member of the family.
            </span>
          )}
        </span>
      }
    >
      <span
        data-term={term.id}
        // The chip's words say in whom the term is present and absent. Its look follows them and
        // adds nothing: filled where a member has the term, a broken edge where a member was
        // found not to have it, and both for a term of both.
        className={`${CHIP} ${
          present ? "bg-surface-cream text-ink-body" : "bg-white text-ink-muted"
        } ${absent || !present ? "border-dashed border-line-input" : "border-line-soft"}`}
      >
        {name}
        {term.obsolete && (
          <span className="text-[13px] text-amber-uncertainty-heading">
            obsolete
          </span>
        )}
        <span
          className={`text-[13px] whitespace-nowrap ${present ? "text-ink-muted" : "text-ink-faint"}`}
        >
          {recorded ?? "not in the record"}
        </span>
      </span>
    </Tooltip>
  );
}

function Data({
  family,
}: {
  family: DescribeProjectFamilyResponse;
}): React.ReactElement {
  const lines = dataLines(family);
  if (lines.length === 0) {
    return (
      <p data-section="data" className="m-0 text-[14.5px] text-ink-muted">
        No member of this family was sequenced.
      </p>
    );
  }
  return (
    <dl data-section="data" className="m-0 flex flex-col gap-[4px]">
      {lines.map((line) => (
        <DataRow key={line.sequencingType} line={line} />
      ))}
    </dl>
  );
}

function DataRow({ line }: { line: DataLine }): React.ReactElement {
  const type = sequencingTypeLabel(line.sequencingType);
  return (
    <div className="flex flex-wrap items-baseline gap-x-[6px] gap-y-[3px] text-[14.5px]">
      <dt className="flex min-w-[124px] items-baseline gap-[5px]">
        <span className="font-medium text-ink-label [overflow-wrap:anywhere]">
          {type}
        </span>
        <span className="whitespace-nowrap text-ink-muted">
          {counted(line.members, "member", "members")}
        </span>
      </dt>
      <dd className="m-0 flex flex-wrap items-baseline gap-[4px]">
        {line.kinds.length === 0 && (
          <span className="text-ink-muted">no file set registered</span>
        )}
        {line.kinds.map(({ kind, members }) => {
          const words = kindWords(kind);
          return (
            <Tooltip
              key={kind}
              content={
                members < line.members
                  ? `${words.full}, for ${members} of the ${line.members} members with a ${line.sequencingType}`
                  : words.full
              }
            >
              <span
                data-kind={kind}
                className="rounded-tag bg-surface-inset px-[6px] py-[0.5px] text-[13.5px] whitespace-nowrap text-ink-body"
              >
                {words.short}
                {members < line.members && (
                  <span className="text-ink-muted">
                    {" "}
                    {members} of {line.members}
                  </span>
                )}
              </span>
            </Tooltip>
          );
        })}
      </dd>
    </div>
  );
}
