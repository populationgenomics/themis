import type {
  EntryRecord,
  LiveState,
} from "@themis/session-storage/transcript";

export type RunFailure = NonNullable<LiveState["runFailure"]>;

/**
 * Whether one of `entries` is a model response that a run after the failed one stored.
 *
 * The agent loop removes `runFailure` from the live state when a later commit starts a run. Where
 * the failed run's own commit started the next run from the inputs queued behind it, the failure
 * stays in the live state, also after that run has answered. The live state alone then reads the
 * same as after a failed run that nothing followed. The entries tell the two apart:
 * `runFailure.taskId` is the task that ended the failed run, the tasks that write a later run's
 * responses have higher ids, and a response that a run's task stored records that task.
 */
export function respondedAfter(
  failure: RunFailure,
  entries: readonly EntryRecord[],
): boolean {
  return entries.some(
    (entry) =>
      entry.kind === "pi.assistant" &&
      typeof entry.byTaskId === "number" &&
      entry.byTaskId > failure.taskId,
  );
}
