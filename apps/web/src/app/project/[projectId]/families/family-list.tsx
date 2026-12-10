"use client";

import {
  QueryClient,
  QueryClientProvider,
  type UseQueryResult,
} from "@tanstack/react-query";
import {
  defaultRangeExtractor,
  type Range,
  useVirtualizer,
} from "@tanstack/react-virtual";
import { useId, useMemo, useRef, useState } from "react";
import {
  ClinicalRecord,
  FamilyRow,
  OntologyNotice,
} from "@/components/families/family-row";
import { RetryButton } from "@/components/families/retry-button";
import { familyErrorText, filterFamilies, sortFamilies } from "@/lib/families";
import {
  type FamilyReads,
  useFamilyRecords,
  useProjectFamilies,
} from "@/lib/queries";
import type {
  DescribeProjectFamilyResponse,
  ListedFamily,
} from "@/models/sample-metadata";

// The one client island of the family page (docs/design/project-families.md). It fetches one compact
// listing of every family, filters it in the browser on external ids, draws only the rows in view,
// and fetches a family's clinical record when its row is opened. What a curator types into the filter
// goes nowhere: not into a request, and not into the URL.

const count = new Intl.NumberFormat("en");

export function FamilyList({
  projectId,
  reads,
}: {
  projectId: string;
  /** What the list reads through, where it is not the browser's own Workbench client. */
  reads?: FamilyReads;
}) {
  // A client of the page's own: the listing and every opened record are held for as long as the
  // page is, and go with it.
  const [queryClient] = useState(() => new QueryClient());
  return (
    <QueryClientProvider client={queryClient}>
      <Families projectId={projectId} reads={reads} />
    </QueryClientProvider>
  );
}

function Families({
  projectId,
  reads,
}: {
  projectId: string;
  reads?: FamilyReads;
}) {
  const listing = useProjectFamilies(projectId, reads);
  const [query, setQuery] = useState("");
  const [openIds, setOpenIds] = useState<readonly string[]>([]);
  const records = useFamilyRecords(projectId, openIds, reads);
  const filterId = useId();

  const sorted = useMemo(
    () => sortFamilies(listing.data?.families ?? []),
    [listing.data],
  );
  const shown = useMemo(() => filterFamilies(sorted, query), [sorted, query]);
  const recordOf = new Map(openIds.map((id, index) => [id, records[index]]));

  const loading = listing.isPending || listing.isFetching;
  // What stands in the list's place and is no error. One region holds it and is there before its
  // text changes, which is what has a screen reader read the change out.
  const notice = loading
    ? "Loading the Project's families…"
    : listing.isError
      ? null
      : sorted.length === 0
        ? "The sample registry holds no family for this Project."
        : shown.length === 0
          ? `No family or member id contains “${query}”.`
          : null;
  const listed = !loading && listing.isSuccess && shown.length > 0;

  // The ontology is named for as long as a record that shows its terms is on the page: an open
  // row of the list as filtered, whose record has loaded.
  const releases = listed
    ? [
        ...new Set(
          shown.flatMap((family) => {
            const record = recordOf.get(family.familyId);
            return record?.isSuccess && !record.isFetching
              ? [record.data.phenotypeOntologyRelease]
              : [];
          }),
        ),
      ].sort()
    : [];

  const toggle = (familyId: string): void =>
    setOpenIds((open) =>
      open.includes(familyId)
        ? open.filter((id) => id !== familyId)
        : [...open, familyId],
    );

  return (
    <main className="flex min-h-0 flex-1 flex-col">
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-x-[20px] gap-y-[8px] border-b border-line-primary bg-white px-[22px] py-[10px]">
        <div className="flex items-center gap-[10px]">
          <label
            htmlFor={filterId}
            className="text-[12.5px] font-medium text-ink-label"
          >
            Filter by family or member id
          </label>
          <input
            id={filterId}
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            disabled={sorted.length === 0}
            autoComplete="off"
            spellCheck={false}
            className="h-[32px] w-[260px] rounded-field border border-line-input bg-white px-[10px] font-mono text-[12.5px] text-ink-body outline-none focus:shadow-focus-ring disabled:opacity-50"
          />
        </div>
        {/* A status, so the new count is read out when a filter narrows the list. */}
        <p role="status" className="font-mono text-[11.5px] text-ink-muted">
          {listing.isSuccess ? countText(shown.length, sorted.length) : ""}
        </p>
      </div>

      <p role="status" className={notice === null ? "sr-only" : NOTICE}>
        {notice}
      </p>
      {!loading && listing.isError && (
        <div role="alert" className={NOTICE}>
          <span className="text-error-text">
            {familyErrorText(listing.error, "list")}
          </span>
          <RetryButton onClick={() => void listing.refetch()} />
        </div>
      )}
      {listed && (
        <VirtualRows
          // A new filter starts a new list at its top; the rows' measured heights go with the old one.
          key={query.trim().toLowerCase()}
          families={shown}
          recordOf={(familyId) => recordOf.get(familyId)}
          onToggle={toggle}
        />
      )}

      {releases.length > 0 && (
        <footer className="shrink-0 border-t border-line-primary bg-white px-[22px] py-[8px]">
          <OntologyNotice releases={releases} />
        </footer>
      )}
    </main>
  );
}

function countText(shown: number, all: number): string {
  const total = `${count.format(all)} ${all === 1 ? "family" : "families"}`;
  return shown === all ? total : `${count.format(shown)} of ${total}`;
}

// A closed row's height before it is measured: its padding, and a line for each member.
const ROW_PADDING_PX = 23;
const MEMBER_LINE_PX = 22;

function VirtualRows({
  families,
  recordOf,
  onToggle,
}: {
  families: readonly ListedFamily[];
  /** The read of an open family's clinical record; undefined for a family whose row is closed. */
  recordOf: (
    familyId: string,
  ) => UseQueryResult<DescribeProjectFamilyResponse> | undefined;
  onToggle: (familyId: string) => void;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  // The row that holds the keyboard focus, which stays drawn when it scrolls out of view: a row
  // that left the page would take the focus with it, back to the top of the document.
  const [focused, setFocused] = useState<number | null>(null);
  const virtualizer = useVirtualizer({
    count: families.length,
    getScrollElement: () => scroller.current,
    estimateSize: (index) =>
      ROW_PADDING_PX +
      MEMBER_LINE_PX * Math.max(1, families[index].members.length),
    getItemKey: (index) => families[index].familyId,
    overscan: 8,
    rangeExtractor: (range) => withFocusedRow(range, focused),
  });

  return (
    <div ref={scroller} className="tscroll min-h-0 flex-1 overflow-auto">
      <ul
        // Stated, because a list without markers loses its list semantics in one browser's
        // accessibility tree, and each row's position in the set with them.
        // biome-ignore lint/a11y/noRedundantRoles: see above
        role="list"
        aria-label="Families"
        className="relative w-full bg-white"
        style={{ height: virtualizer.getTotalSize() }}
      >
        {virtualizer.getVirtualItems().map((item) => {
          const family = families[item.index];
          const record = recordOf(family.familyId);
          return (
            <li
              key={item.key}
              ref={virtualizer.measureElement}
              data-index={item.index}
              // The list holds more families than it draws, so each row says where it stands.
              aria-setsize={families.length}
              aria-posinset={item.index + 1}
              onFocus={() => setFocused(item.index)}
              onBlur={(event) => {
                if (!event.currentTarget.contains(event.relatedTarget)) {
                  setFocused(null);
                }
              }}
              className="absolute top-0 left-0 w-full"
              style={{ transform: `translateY(${item.start}px)` }}
            >
              <FamilyRow
                family={family}
                open={record !== undefined}
                onToggle={() => onToggle(family.familyId)}
              >
                {record !== undefined && <OpenRecord record={record} />}
              </FamilyRow>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** The rows to draw: those in and around the view, and the focused one wherever it is. */
export function withFocusedRow(range: Range, focused: number | null): number[] {
  const drawn = defaultRangeExtractor(range);
  if (focused === null || focused >= range.count || drawn.includes(focused)) {
    return drawn;
  }
  return [...drawn, focused].sort((a, b) => a - b);
}

/** What an open row shows beneath its members: the clinical record, or where its read stands. */
function OpenRecord({
  record,
}: {
  record: UseQueryResult<DescribeProjectFamilyResponse>;
}) {
  if (record.isSuccess && !record.isFetching) {
    return <ClinicalRecord record={record.data} />;
  }
  if (record.isError && !record.isFetching) {
    return (
      <div role="alert" className="flex flex-wrap items-center gap-[12px]">
        <span className="text-[12.5px] text-error-text">
          {familyErrorText(record.error, "record")}
        </span>
        <RetryButton onClick={() => void record.refetch()} />
      </div>
    );
  }
  return (
    <p role="status" className="text-[12.5px] text-ink-faintest">
      Loading the clinical record…
    </p>
  );
}

const NOTICE =
  "flex flex-wrap items-center gap-[12px] px-[22px] py-[28px] text-[13px] text-ink-faintest";
