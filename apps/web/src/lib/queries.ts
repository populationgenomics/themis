"use client";

import {
  type QueryClient,
  type UseQueryResult,
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import {
  type Conversation,
  type PolledAnalysis,
  polled,
  threadRead,
} from "@/lib/conversation";
import { workbench } from "@/lib/rpc";
import type {
  DescribeProjectFamilyResponse,
  ListProjectFamiliesResponse,
} from "@/models/sample-metadata";
import {
  type AnalysisInputs,
  type DataScope,
  type Effort,
  SubAgentStatus,
} from "@/models/workbench";
import { workspaceCopy } from "@/workspace-copy/client";
import type { FileAtCommit, RecordedTip } from "@/workspace-copy/copy";

// TanStack Query wiring for what the browser must keep asking for: the liveness poll over the
// generated Workbench client (`@/lib/rpc`), and the working document it signals, read from the
// browser's copy of the workspace repository (`@/workspace-copy/client`). Stored state that is fixed
// for the life of a page (Projects, a Project's Analyses, an Analysis's identity) is read by that
// page's server component instead — see docs/design/workbench-navigation.md. A Project's families
// are the exception among page-lifetime reads: they come from the sample registry, which no page's
// first paint waits for, so the browser asks for them (docs/design/project-families.md).
//
// The poll drives the workbench: one ~2.5s tick carries the tab's cursor and returns the lines of
// the transcript entries after it, which are appended to what the tab holds, with what is in motion
// beside them and the workspace branch's tip (docs/design/conversation-view.md, "Poll"). The copy
// is brought up to date, and the document read again, only when that tip moves.

const POLL_INTERVAL_MS = 2500;

export function useCreateAnalysis() {
  return useMutation({
    mutationFn: (input: {
      inputs: AnalysisInputs;
      projectId: string;
      dataScope?: DataScope;
      modelId?: string;
      effort?: Effort;
    }) => workbench.createAnalysis(input),
  });
}

// A read of the sample registry is asked once and kept until its page goes: the page states its own
// lifetime by the query client it reads under. A failed read is not tried again by itself, since
// each try is a request to the registry; the page offers the retry.
const REGISTRY_READ = {
  staleTime: Number.POSITIVE_INFINITY,
  gcTime: Number.POSITIVE_INFINITY,
  retry: false,
  refetchOnWindowFocus: false,
  refetchOnReconnect: false,
} as const;

/** The two Workbench methods the family list reads through. The page's tests hand it their own. */
export type FamilyReads = Pick<
  typeof workbench,
  "listProjectFamilies" | "describeProjectFamily"
>;

/** Every family of a Project's dataset with its members: the Project's family list
 *  (docs/design/project-families.md). The registry is asked once `enabled` is true, which lets a
 *  page that may never show a family ask only when it does. */
export function useProjectFamilies(
  projectId: string,
  reads: Pick<FamilyReads, "listProjectFamilies"> = workbench,
  { enabled }: { enabled: boolean } = { enabled: true },
): UseQueryResult<ListProjectFamiliesResponse> {
  return useQuery({
    queryKey: ["project-families", projectId],
    queryFn: ({ signal }) =>
      reads.listProjectFamilies({ projectId }, { signal }),
    enabled,
    ...REGISTRY_READ,
  });
}

/** The clinical record of each family in `familyIds`, in their order: one read a family, made when
 *  the family first appears in the list and kept after it leaves, so a row opened again shows what
 *  it showed. */
export function useFamilyRecords(
  projectId: string,
  familyIds: readonly string[],
  reads: FamilyReads = workbench,
): UseQueryResult<DescribeProjectFamilyResponse>[] {
  return useQueries({
    queries: familyIds.map((familyId) => ({
      queryKey: ["family-record", projectId, familyId],
      queryFn: ({ signal }: { signal: AbortSignal }) =>
        reads.describeProjectFamily({ projectId, familyId }, { signal }),
      ...REGISTRY_READ,
    })),
  });
}

/** The liveness tick. Disabled until an analysis exists, and otherwise runs for as
 *  long as one is open: an Analysis is Project-scoped and resumable, so a finished
 *  turn is a pause another curator can steer out of, not a state to stop on. A
 *  hidden tab pauses and catches up from its cursor on focus rather than polling unseen.
 *
 *  The query's data is everything the tab holds of the conversation, and a tick reads on from the
 *  cursor in it. A reply covers one page of entries. While a reply says that entries follow, the
 *  next tick runs at once and not at the interval, so a long conversation arrives over several
 *  ticks without a wait between them. One tick of a query runs at a time, and a tick that is superseded writes nothing,
 *  so no reply is appended twice. A failed tick leaves the data and its cursor as they were. */
export function usePoll(id: string | null): UseQueryResult<PolledAnalysis> {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["poll", id],
    queryFn: async ({ queryKey }) => {
      if (id === null) {
        throw new Error("usePoll query ran with a null analysis id");
      }
      const held = queryClient.getQueryData<PolledAnalysis>(queryKey);
      const reply = await workbench.poll({
        analysisId: id,
        cursor: held?.conversation.cursor,
      });
      return polled(held, reply);
    },
    enabled: id !== null,
    refetchInterval: POLL_INTERVAL_MS,
    // The lines a tick appends to are the ones the last tick returned, by identity.
    structuralSharing: false,
  });
  // `dataUpdatedAt` changes with every tick that succeeded, so each page that says more follow
  // starts the next tick, and a tick that failed is left to the interval.
  const { refetch, dataUpdatedAt } = query;
  const moreEntries = query.data?.conversation.moreEntries === true;
  useEffect(() => {
    if (moreEntries && dataUpdatedAt > 0)
      void refetch({ cancelRefetch: false });
  }, [moreEntries, dataUpdatedAt, refetch]);
  return query;
}

/** How often an expanded card's stream is read again without a change of the card: on the poll's
 *  interval while the sub-agent is running, and while the held conversation says that entries
 *  follow, which is the state a failed read of the next page leaves. Otherwise never. */
export function threadReadInterval(
  status: SubAgentStatus,
  moreEntries: boolean | undefined,
): number | false {
  return status === SubAgentStatus.RUNNING || moreEntries === true
    ? POLL_INTERVAL_MS
    : false;
}

/** One sub-agent's own stream, read only while its card is expanded and appended to from its own
 *  cursor, as the poll's is. A reply covers one page of entries, and while a reply says that
 *  entries follow, the next read runs at once. It is read again on the poll's interval while the
 *  sub-agent is running, and while entries follow that a failed read did not bring. When a poll changes the card's status or its newest answer, the stream is read once
 *  more, which brings the body up to date after a run, also one that began and ended between two
 *  polls. A read that was under way when the change arrived can lack the end of the run, so it is
 *  followed by one that begins after the change
 *  (docs/design/conversation-view.md, "GetThread"). */
export function useThread(
  analysisId: string,
  threadId: string,
  status: SubAgentStatus,
  answer: string | undefined,
  expanded: boolean,
): UseQueryResult<Conversation> {
  const queryClient = useQueryClient();
  // When the newest read that succeeded began.
  const readFrom = useRef(0);
  const query = useQuery({
    queryKey: ["thread", analysisId, threadId],
    queryFn: async ({ queryKey }) => {
      const began = performance.now();
      const held = queryClient.getQueryData<Conversation>(queryKey);
      const reply = await workbench.getThread({
        analysisId,
        threadId,
        cursor: held?.cursor,
      });
      readFrom.current = began;
      return threadRead(held, reply);
    },
    enabled: expanded,
    refetchInterval: ({ state }) =>
      threadReadInterval(status, state.data?.moreEntries),
    structuralSharing: false,
  });
  const { refetch } = query;
  const last = useRef({ status, answer });
  useEffect(() => {
    if (last.current.status === status && last.current.answer === answer) {
      return;
    }
    last.current = { status, answer };
    if (!expanded) return;
    const changed = performance.now();
    // A read that is under way is joined, not restarted, while the query has no data yet.
    void refetch().then((read) => {
      if (read.isSuccess && readFrom.current <= changed) void refetch();
    });
  }, [status, answer, expanded, refetch]);
  // As in `usePoll`: each page that says more follow starts the next read, and a read that failed
  // is left to the interval.
  const { dataUpdatedAt } = query;
  const moreEntries = query.data?.moreEntries === true;
  useEffect(() => {
    if (expanded && moreEntries && dataUpdatedAt > 0)
      void refetch({ cancelRefetch: false });
  }, [expanded, moreEntries, dataUpdatedAt, refetch]);
  return query;
}

/** The curator's turn, under the request id its send is idempotent on. The RPC stores it, and the
 *  poll is what shows it, first as queued and then as a line, so a success invalidates the tick
 *  and writes nothing to the cache: the poll stays the single authority on the conversation. */
export function useSteer(analysisId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (turn: { text: string; requestId: string }) =>
      workbench.steer({ analysisId, ...turn }),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: ["poll", analysisId] }),
  });
}

/** The curator stopping what the agent is doing. A success invalidates the tick for `useSteer`'s
 *  reason: the poll shows what the stop left, once the agent loop has taken it. */
export function useInterrupt(analysisId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => workbench.interrupt({ analysisId }),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: ["poll", analysisId] }),
  });
}

/** The failures of the browser's copy that trying again can clear: a relay call that failed, a
 *  download, a hydration the document kept moving under, a worker that stopped answering and is
 *  started again, a copy another build's worker evicted. Every other — a workspace over the copy's
 *  ceiling, a damaged repository, a download the pack route denied, a document that is not UTF-8 —
 *  is definitive. */
const RETRYABLE_COPY_FAILURES = new Set([
  "ConnectError",
  "DownloadError",
  "HydrationError",
  "CopyWorkerLostError",
  "CommitNotInCopyError",
]);

/** Whether a read of the copy that failed `failureCount` times with `error` is tried again. */
function retryCopy(failureCount: number, error: Error): boolean {
  return RETRYABLE_COPY_FAILURES.has(error.name) && failureCount < 3;
}

/** Drop every read of `analysisId`'s copy this window holds, so each shown one reads the copy
 *  again: after the copy was cleared, which hydrates it from nothing on that read. */
export function resetWorkspaceReads(
  queryClient: QueryClient,
  analysisId: string,
): Promise<void> {
  return Promise.all([
    queryClient.resetQueries({ queryKey: ["workspace-document", analysisId] }),
    queryClient.resetQueries({ queryKey: ["workspace-history", analysisId] }),
    queryClient.resetQueries({ queryKey: ["workspace-file", analysisId] }),
  ]).then(() => undefined);
}

/** What was read at a commit, beside the commit: a query keeps the previous commit's read on screen
 *  while the next loads, and what is drawn from it has to name the commit it came from. */
export interface ReadAt<T> {
  commit: string;
  value: T;
}

/** A working document read at a commit, and whether it was read as the commit the working-doc tab
 *  pins: a body kept on screen while the next loads says what it was read as. */
export interface DocumentRead extends ReadAt<string | null> {
  pinned: boolean;
}

/** The working document at `commit`, read from the browser's copy of the Analysis's workspace
 *  repository once the copy holds `tip`: the Poll's tip when following the branch, an earlier
 *  commit when the working-doc tab pins one. A null value is a commit with no working document. */
export function useWorkspaceDocument(
  key: {
    analysisId: string;
    tip: string;
    commit: string;
    pinned: boolean;
  } | null,
): UseQueryResult<DocumentRead> {
  return useQuery({
    queryKey: ["workspace-document", key?.analysisId, key?.commit, key?.pinned],
    queryFn: async () => {
      if (key === null) {
        throw new Error(
          "useWorkspaceDocument query ran with no commit to read",
        );
      }
      await workspaceCopy.sync(key.analysisId, key.tip);
      return {
        commit: key.commit,
        value: await workspaceCopy.readDocument(key.analysisId, key.commit),
        pinned: key.pinned,
      };
    },
    enabled: key !== null,
    // A commit never changes, so a document read at one never goes stale.
    staleTime: Number.POSITIVE_INFINITY,
    retry: retryCopy,
    // Keep the previous version's body on screen across a same-analysis version switch; never
    // carry a body across an analysis switch.
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey[1] === key?.analysisId ? previous : undefined,
  });
}

/** Each tip the reflog recorded for the collaborative branch, newest first, once the copy holds
 *  `tip`: what the version picker lists. */
export function useWorkspaceHistory(
  key: { analysisId: string; tip: string } | null,
): UseQueryResult<RecordedTip[]> {
  return useQuery({
    queryKey: ["workspace-history", key?.analysisId, key?.tip],
    queryFn: async () => {
      if (key === null) {
        throw new Error("useWorkspaceHistory query ran with no tip");
      }
      await workspaceCopy.sync(key.analysisId, key.tip);
      return workspaceCopy.history(key.analysisId, key.tip);
    },
    enabled: key !== null,
    // The history at a tip is fixed: the reflog only grows, and a new tip re-keys the query.
    staleTime: Number.POSITIVE_INFINITY,
    retry: retryCopy,
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey[1] === key?.analysisId ? previous : undefined,
  });
}

/** The file at `path` in `commit`, its bytes and tree mode, read from the browser's copy once it holds
 *  `tip`: an asset a working-document widget draws. A null value is a commit with no such file. */
export function useWorkspaceFile(
  key: { analysisId: string; tip: string; commit: string; path: string } | null,
): UseQueryResult<ReadAt<FileAtCommit | null>> {
  return useQuery({
    queryKey: ["workspace-file", key?.analysisId, key?.commit, key?.path],
    queryFn: async () => {
      if (key === null) {
        throw new Error("useWorkspaceFile query ran with no file to read");
      }
      await workspaceCopy.sync(key.analysisId, key.tip);
      return {
        commit: key.commit,
        value: await workspaceCopy.readFile(
          key.analysisId,
          key.commit,
          key.path,
        ),
      };
    },
    enabled: key !== null,
    // A commit never changes, so a file read at one never goes stale.
    staleTime: Number.POSITIVE_INFINITY,
    retry: retryCopy,
    // Keep the previous commit's asset drawn while the next commit's loads, never another file's.
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey[1] === key?.analysisId &&
      previousQuery?.queryKey[3] === key?.path
        ? previous
        : undefined,
  });
}
