"use client";

import { ChevronDown, Plus, Search } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  useId,
  useMemo,
  useReducer,
  useState,
  useSyncExternalStore,
} from "react";
import { AnalysisTitleLine } from "@/components/analysis-title";
import { ReaderTime } from "@/components/reader-time";
import { Tooltip } from "@/components/ui/tooltip";
import { useCreateAnalysis } from "@/lib/queries";
import { projectScenarioPath, SCENARIO_PARAM } from "@/lib/routes";
import { errorMessage } from "@/lib/rpc";
import {
  type AnalysisTitle,
  listWords,
  SCENARIOS,
  type Scenario,
  scenarioCreateLabel,
  scenarioName,
  scenarioOfParam,
} from "@/lib/scenario";
import { cn } from "@/lib/utils";
import {
  type ListBlock,
  type ListedAnalysis,
  sameTitle,
  scenarioCounts,
  scenarioList,
} from "./analysis-list";
import { AnalysisRunSettings } from "./analysis-run-settings";
import {
  ComposerForm,
  type ComposerFormProps,
  type CreateRequest,
} from "./composer";
import { requiresFamily } from "./composer-inputs";
import { mineCookie, mineInCookies } from "./mine-preference";

// The one client island on the Project page: the scenario selector, the composer, and the list of
// the selected scenario's Analyses (docs/design/workbench-navigation.md, "Project page"). The
// created Analysis is the composer's only outcome, so nothing here renders a run in progress.

export interface ProjectViewProps {
  projectId: string;
  /** The signed-in person's email address, which "My analyses" narrows the list to. */
  userEmail: string;
  /** Every Analysis of the Project, as the server derived its entry. */
  listed: readonly ListedAnalysis[];
  /** What the server read for the request it drew the page for: the scenario its URL names, or the
   *  server's choice without one, and whether its cookie narrows the list to the signed-in
   *  person's Analyses. */
  openedOn: Scenario;
  openedOnMine: boolean;
  caseAnalysisKickoffBody: string;
  /** The ids of the models the deployment offers, the default first. */
  models: readonly string[];
}

export function ProjectView(props: ProjectViewProps) {
  // Latched rather than `isPending`: the mutation settles when the id comes back, but the navigation
  // it triggers is still in flight, and a second create would start a second Analysis.
  const [submitted, setSubmitted] = useState(false);
  const createAnalysis = useCreateAnalysis();
  const router = useRouter();

  const create = (request: CreateRequest) => {
    if (submitted) return;
    setSubmitted(true);
    createAnalysis.mutate(request, {
      onSuccess: (res) => {
        // Invalidates the client router cache, so this Project's list is re-read when the
        // curator comes back to it rather than served without the Analysis they just created.
        router.refresh();
        router.push(`/analysis/${res.id}`);
      },
      onError: () => setSubmitted(false),
    });
  };

  return (
    <ProjectViewContent
      {...props}
      creating={submitted}
      refusal={
        createAnalysis.isError ? errorMessage(createAnalysis.error) : null
      }
      onCreate={create}
      // Only a settled refusal is cleared: resetting a create in flight would drop its outcome.
      onEdit={() => {
        if (createAnalysis.isError) createAnalysis.reset();
      }}
    />
  );
}

interface ProjectViewContentProps
  extends ProjectViewProps,
    Pick<
      ComposerFormProps,
      "creating" | "refusal" | "onCreate" | "onEdit" | "reads"
    > {}

function subscribeToHistory(onChange: () => void): () => void {
  window.addEventListener("popstate", onChange);
  return () => window.removeEventListener("popstate", onChange);
}

/** Nothing but this view writes the cookie in its tab, and it re-reads after each write. */
function subscribeToNothing(): () => void {
  return () => {};
}

/** The view apart from the call that creates. The selected scenario is the one the page's URL
 *  names, and "My analyses" is what the browser's cookie says: the view reads both and keeps no
 *  copy of either. A page that the browser restores from its history is drawn from the payload of
 *  its first visit, so `openedOn` and `openedOnMine` can predate what the person has selected
 *  since, and they stand in only while the markup is the server's. */
export function ProjectViewContent({
  projectId,
  userEmail,
  listed,
  openedOn,
  openedOnMine,
  caseAnalysisKickoffBody,
  models,
  creating,
  refusal,
  onCreate,
  onEdit,
  reads,
}: ProjectViewContentProps) {
  const [, reread] = useReducer((reads: number) => reads + 1, 0);
  const named = useSyncExternalStore(
    subscribeToHistory,
    () => new URLSearchParams(window.location.search).get(SCENARIO_PARAM),
    () => null,
  );
  const scenario = (named === null ? null : scenarioOfParam(named)) ?? openedOn;
  const mine = useSyncExternalStore(
    subscribeToNothing,
    () => mineInCookies(document.cookie),
    () => openedOnMine,
  );
  // Latched: a person who has selected a scenario whose form needs a family has given reason to
  // ask the sample registry for the Project's families, and selecting another scenario since
  // takes none of it back.
  const [familiesWanted, setFamiliesWanted] = useState(false);
  // A Project that holds no Analysis has nothing to find, so its page opens on the form.
  const [composing, setComposing] = useState(listed.length === 0);
  const [query, setQuery] = useState("");
  const counts = useMemo(
    () => scenarioCounts(listed, mine ? userEmail : null),
    [listed, mine, userEmail],
  );

  const select = (next: Scenario) => {
    if (next === scenario) return;
    onEdit();
    if (requiresFamily(next)) setFamiliesWanted(true);
    // What was typed to find a family finds no variant.
    setQuery("");
    // The URL follows the selection without a navigation: the list is already here.
    window.history.replaceState(null, "", projectScenarioPath(projectId, next));
    reread();
  };

  return (
    <>
      <div className="flex flex-wrap items-end justify-between gap-x-[24px] gap-y-[10px] border-b border-line-primary">
        {/* biome-ignore lint/a11y/useSemanticElements: a fieldset lays its legend out apart from a flex row */}
        <div
          role="group"
          aria-label="Scenario"
          className="flex flex-wrap items-end gap-x-[28px]"
        >
          {SCENARIOS.map((each) => (
            <button
              key={each}
              type="button"
              aria-pressed={scenario === each}
              onClick={() => select(each)}
              className={cn(
                // The selected entry's rule lies over the row's own.
                "-mb-px flex h-[42px] items-center border-b-2 text-[14px] outline-none focus-visible:shadow-focus-ring",
                scenario === each
                  ? "border-ink-primary font-semibold text-ink-primary"
                  : "border-transparent font-medium text-ink-faint hover:border-line-input hover:text-ink-primary",
              )}
            >
              {/* The label and its count share a baseline, and the pair is centred in the button. */}
              <span className="flex items-baseline gap-[8px]">
                {scenarioName(each)}
                <span
                  className={cn(
                    "font-mono text-[11.5px] font-normal tabular-nums",
                    scenario === each ? "text-ink-muted" : "text-ink-faintest",
                  )}
                >
                  <span className="sr-only">, analyses: </span>
                  {counts.get(each) ?? 0}
                </span>
              </span>
            </button>
          ))}
        </div>
        {/* The focus stays on this button when it opens the form, whose first field is the next
            stop. */}
        <button
          type="button"
          aria-expanded={composing}
          onClick={() => setComposing(!composing)}
          className={cn(
            "mb-[7px] flex h-[34px] items-center gap-[6px] rounded-field px-[14px] text-[13px] font-semibold outline-none focus-visible:shadow-focus-ring",
            composing
              ? "border border-line-input bg-white text-ink-body hover:border-ink-faintest"
              : "bg-primary text-primary-foreground shadow-[0_1px_2px_rgba(0,0,0,0.06)] hover:bg-primary-hover",
          )}
        >
          {composing ? (
            "Close"
          ) : (
            <>
              <Plus className="size-[15px]" strokeWidth={2.4} aria-hidden />
              {scenarioCreateLabel(scenario)}
            </>
          )}
        </button>
      </div>

      <ComposerForm
        projectId={projectId}
        scenario={scenario}
        open={composing}
        familiesWanted={familiesWanted}
        caseAnalysisKickoffBody={caseAnalysisKickoffBody}
        models={models}
        creating={creating}
        refusal={refusal}
        onCreate={onCreate}
        onEdit={onEdit}
        reads={reads}
      />

      <AnalysisList
        listed={listed}
        scenario={scenario}
        userEmail={userEmail}
        mine={mine}
        query={query}
        onQuery={setQuery}
        onMine={(next) => {
          // biome-ignore lint/suspicious/noDocumentCookie: the Cookie Store API is missing from Firefox and Safari releases still in use
          document.cookie = mineCookie(next);
          reread();
        }}
      />
    </>
  );
}

function AnalysisList({
  listed,
  scenario,
  userEmail,
  mine,
  query,
  onQuery,
  onMine,
}: {
  listed: readonly ListedAnalysis[];
  scenario: Scenario;
  userEmail: string;
  /** Whether the list is narrowed to the signed-in person's Analyses. */
  mine: boolean;
  query: string;
  onQuery: (query: string) => void;
  onMine: (mine: boolean) => void;
}) {
  const searchId = useId();
  const words = listWords(scenario);
  const list = useMemo(
    () =>
      scenarioList(listed, scenario, {
        query,
        createdBy: mine ? userEmail : null,
      }),
    [listed, scenario, query, mine, userEmail],
  );
  // One layout for every row of the list: a column of prose only where some row has prose to put
  // in it, so that a list without any gives the room to the creator instead of an empty column.
  const prose = list.blocks.some((block) =>
    block.analyses.some((analysis) => analysis.detail !== ""),
  );

  return (
    <section aria-label="Analyses" className="flex flex-col">
      {/* Stays in view while the list scrolls beneath it. */}
      <div className="sticky top-0 z-10 flex flex-wrap items-center gap-x-[20px] gap-y-[8px] bg-surface-warm-panel pt-[8px] pb-[10px]">
        <label htmlFor={searchId} className="sr-only">
          {words.search}
        </label>
        <span className="relative flex items-center">
          <Search
            className="pointer-events-none absolute left-[10px] size-[14px] text-ink-faintest"
            strokeWidth={2}
            aria-hidden
          />
          <input
            id={searchId}
            type="search"
            value={query}
            onChange={(event) => onQuery(event.target.value)}
            placeholder={words.search}
            autoComplete="off"
            spellCheck={false}
            className="h-[34px] w-[300px] max-w-full rounded-field border border-line-input bg-white pr-[10px] pl-[31px] font-mono text-[12.5px] text-ink-body outline-none placeholder:font-sans placeholder:text-ink-faintest focus:shadow-focus-ring"
          />
        </span>
        <label className="flex items-center gap-[8px] text-[13px] text-ink-label">
          <input
            type="checkbox"
            checked={mine}
            onChange={(event) => onMine(event.target.checked)}
            className="size-[14px] accent-teal-fg"
          />
          My analyses
        </label>
        {/* A status, so the new count is read out when the list narrows. */}
        <p
          role="status"
          className="ml-auto font-mono text-[11.5px] tabular-nums text-ink-muted"
        >
          {countText(list.shown, list.total, words.unit)}
        </p>
      </div>

      {list.blocks.length === 0 && (
        <p className="rounded-table border border-dashed border-line-dashed bg-white px-[20px] py-[28px] text-[13px] text-ink-faint">
          {emptyText(list.total, query, mine)}
        </p>
      )}

      {(list.blocks.length > 0 || list.unrecognised.length > 0) && (
        <ul
          className={cn(
            // `clip` and not `hidden`: a box that hides its overflow is what a group's name would stick to.
            "divide-y divide-line-primary overflow-clip rounded-table border border-line-primary bg-white",
            list.blocks.length === 0 && "mt-[12px]",
          )}
        >
          {list.blocks.map((block) => (
            <li key={block.key}>
              <Block block={block} userEmail={userEmail} prose={prose} />
            </li>
          ))}
          {list.unrecognised.length > 0 && (
            <li>
              <article className={GROUP}>
                <GroupHeading count={list.unrecognised.length}>
                  <span className="text-[13px] font-medium text-ink-primary">
                    Created by a newer version of Themis
                  </span>
                </GroupHeading>
                <ul className="py-[5px]">
                  {list.unrecognised.map((analysis) => (
                    <li key={analysis.id}>
                      <Row
                        analysis={analysis}
                        own={analysis.createdBy === userEmail}
                        ownTitle={null}
                        detail=""
                        prose={prose}
                      />
                    </li>
                  ))}
                </ul>
              </article>
            </li>
          )}
        </ul>
      )}
    </section>
  );
}

function countText(
  shown: number,
  total: number,
  [singular, plural]: readonly [string, string],
): string {
  const unit = total === 1 ? singular : plural;
  return shown === total ? `${total} ${unit}` : `${shown} of ${total} ${unit}`;
}

/** Why the list is empty: nothing matches the search, or the scenario holds nothing to search. */
function emptyText(total: number, query: string, mine: boolean): string {
  if (total > 0) return `Nothing here matches “${query.trim()}”.`;
  return mine
    ? "You have created no analysis of this scenario in this Project."
    : "No analysis of this scenario has been created in this Project yet.";
}

/** How many of a long group's Analyses show until a person asks for all of them. */
const NEWEST = 5;

/** A group across the list: what its Analyses share down the left edge, as the family list shows
 *  a family, and one row per Analysis beside it. */
const GROUP = "grid md:grid-cols-[minmax(0,280px)_minmax(0,1fr)]";

function Block({
  block,
  userEmail,
  prose,
}: {
  block: ListBlock;
  userEmail: string;
  prose: boolean;
}) {
  const { heading } = block;
  const [whole, setWhole] = useState(false);
  // A group is cut to its newest Analyses only where that hides more than one of them.
  const long = heading !== null && block.analyses.length > NEWEST + 1;
  const shown =
    long && !whole ? block.analyses.slice(0, NEWEST) : block.analyses;
  const ownHidden = block.analyses
    .slice(shown.length)
    .filter((analysis) => analysis.createdBy === userEmail).length;
  const rows = shown.map((analysis) => (
    <li key={analysis.id}>
      <Row
        analysis={analysis}
        own={analysis.createdBy === userEmail}
        // A name the heading does not show is the one the Analysis's own page shows.
        ownTitle={
          heading !== null && !sameTitle(analysis.title, heading)
            ? analysis.title
            : null
        }
        detail={analysis.detail}
        prose={prose}
      />
    </li>
  ));
  if (heading === null) {
    return (
      <article>
        <ul className="divide-y divide-line-row">{rows}</ul>
      </article>
    );
  }
  return (
    <article className={GROUP}>
      <GroupHeading count={block.analyses.length}>
        <AnalysisTitleLine title={heading} />
      </GroupHeading>
      <div className="py-[5px]">
        <ul>{rows}</ul>
        {long && (
          <button
            type="button"
            aria-expanded={whole}
            onClick={() => setWhole(!whole)}
            className="flex w-full items-center gap-[6px] px-[18px] py-[7px] text-left text-[12px] font-medium text-ink-muted outline-none hover:bg-surface-idle hover:text-ink-primary focus-visible:bg-surface-idle"
          >
            <ChevronDown
              className={cn("size-[13px]", whole && "rotate-180")}
              strokeWidth={2}
              aria-hidden
            />
            {whole
              ? `Show the newest ${NEWEST}`
              : `Show all ${block.analyses.length} analyses${
                  ownHidden > 0 ? `, including ${ownHidden} more of yours` : ""
                }`}
          </button>
        )}
      </div>
    </article>
  );
}

function GroupHeading({
  count,
  children,
}: {
  count: number;
  children: React.ReactNode;
}) {
  return (
    // Stays under the search bar while a long group's rows scroll past, so the rows keep their name.
    <header className="flex min-w-0 flex-col gap-[3px] px-[18px] pt-[12px] pb-[4px] md:sticky md:top-[52px] md:self-start md:pb-[12px]">
      <h3 className="flex min-w-0">{children}</h3>
      {/* One Analysis is its one row; a count says something from two on. */}
      {count > 1 && (
        <p className="text-[11.5px] text-ink-faint">{count} analyses</p>
      )}
    </header>
  );
}

/** One Analysis: when it was created, who created it, what its group's heading does not say, which
 *  is the Analysis's own name where the heading shows another and the prose of its inputs, and the
 *  model and effort it ran on where it records them. `own` marks an Analysis of the signed-in
 *  person. `prose` says whether the list has a column of prose: with one, the prose takes the
 *  room and the model stands at the row's end; without, the creator's address is shown whole and
 *  the model follows it. */
function Row({
  analysis,
  own,
  ownTitle,
  detail,
  prose,
}: {
  analysis: ListedAnalysis;
  own: boolean;
  ownTitle: AnalysisTitle | null;
  detail: string;
  prose: boolean;
}) {
  return (
    <Link
      href={`/analysis/${analysis.id}`}
      className={cn(
        "grid grid-cols-[88px_minmax(0,1fr)] items-baseline gap-x-[16px] px-[18px] py-[7px] text-[12.5px] outline-none hover:bg-surface-idle focus-visible:bg-surface-idle",
        prose
          ? "md:grid-cols-[88px_minmax(0,270px)_minmax(0,1fr)_auto]"
          : "md:grid-cols-[88px_minmax(0,370px)_auto_minmax(0,1fr)]",
      )}
    >
      <ReaderTime
        className="font-mono text-[11.5px] text-ink-muted"
        iso={analysis.created.iso}
        pinnedLabel={analysis.created.pinnedLabel}
      />
      <Tooltip content={analysis.createdBy} describes={false} truncatedOnly>
        <span className="block truncate">
          {/* Every row keeps the mark's room, so the names stand in one column. */}
          <span
            className={cn(
              "mr-[8px] inline-block size-[6px] rounded-[1.5px] align-middle",
              own && "bg-teal-project-dot",
            )}
            aria-hidden
          />
          <Creator email={analysis.createdBy} own={own} />
        </span>
      </Tooltip>
      <span
        className={cn(
          "hidden min-w-0 items-baseline gap-[14px] md:flex",
          // Without a column of prose the model follows the creator, and a row's own name comes last.
          !prose && "md:order-last",
        )}
      >
        {ownTitle !== null && <AnalysisTitleLine title={ownTitle} />}
        {detail !== "" && (
          <Tooltip content={detail} describes={false} truncatedOnly>
            <span className="block truncate text-ink-muted">{detail}</span>
          </Tooltip>
        )}
      </span>
      <span className="hidden whitespace-nowrap text-[11px] text-ink-faintest md:block">
        <AnalysisRunSettings analysis={analysis} />
      </span>
    </Link>
  );
}

/** An email address with the name a reader looks for ahead of the domain most rows share. */
function Creator({ email, own }: { email: string; own: boolean }) {
  const at = email.lastIndexOf("@");
  const name = at > 0 ? email.slice(0, at) : email;
  return (
    <>
      <span className={own ? "font-medium text-ink-primary" : "text-ink-label"}>
        {name}
      </span>
      <span className="text-ink-faintest">{email.slice(name.length)}</span>
    </>
  );
}
