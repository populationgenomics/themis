import { cn } from "@/lib/utils";
import { type AttemptEnd, AttemptEnd_Reason } from "@/models/workbench";

// How a model response ended when it ended without an answer, drawn directly under what the
// response had produced (docs/design/conversation-view.md, "An attempt that did not finish is a
// line of its own"), and how a run ended that left no such line, drawn under the stream. The
// detail is plain text and never markdown: a refusal's explanation holds a URL that the curator
// may need to read.

interface Wording {
  /** The badge, which says how the response ended without resting on colour. */
  label: string;
  /** What the line says where the stored response holds no detail. */
  fallback: string;
  /** A refusal and a failure are drawn as errors; an interrupt and a cut-off are not faults. */
  error: boolean;
  /** What the line says with a stored detail that is a term of the agent loop and no sentence.
   *  Unset where the detail is the line as it is stored. */
  withTerm?: (term: string) => string;
}

// Zero has no entry on purpose: the client's JSON parse decodes a reason this build does not know
// to 0, and the projection sends 0 for a stored ending that its own build does not know.
const WORDING: Readonly<Partial<Record<AttemptEnd_Reason, Wording>>> = {
  [AttemptEnd_Reason.REFUSED]: {
    label: "refused",
    fallback: "The model refused this request.",
    error: true,
  },
  [AttemptEnd_Reason.FAILED]: {
    label: "request failed",
    fallback: "The model request failed.",
    error: true,
  },
  [AttemptEnd_Reason.INTERRUPTED]: {
    label: "interrupted",
    fallback: "The response was cut short before it finished.",
    error: false,
  },
  [AttemptEnd_Reason.OUTPUT_LIMIT]: {
    label: "cut off",
    fallback: "The response reached the model's output limit.",
    error: false,
  },
  [AttemptEnd_Reason.RESTART_LIMIT]: {
    label: "run ended",
    fallback:
      "The agent was restarted several times in a row at the same step, so the run was given up.",
    error: true,
  },
  [AttemptEnd_Reason.NO_MODEL]: {
    label: "no model",
    fallback: "The model of this conversation is not available.",
    error: true,
  },
  [AttemptEnd_Reason.FAULTED]: {
    label: "run failed",
    fallback: "The agent's run failed outside a model request.",
    error: true,
  },
  [AttemptEnd_Reason.ORPHANED]: {
    label: "run ended",
    fallback: "This build of the agent could not go on with the run's task.",
    error: true,
    withTerm: (why) =>
      `This build of the agent could not go on with the run's task (${why}).`,
  },
  [AttemptEnd_Reason.TURN_LIMIT]: {
    label: "turn limit",
    fallback: "The run reached its limit of tool rounds.",
    error: false,
    withTerm: (rounds) =>
      `The run reached its limit of tool rounds after ${rounds}.`,
  },
  [AttemptEnd_Reason.NOTHING_TO_ANSWER]: {
    label: "nothing to answer",
    fallback:
      "The run found nothing for the model to answer, so it sent no request.",
    error: false,
  },
};

const UNKNOWN: Wording = {
  label: "ended",
  fallback: "The response ended without an answer.",
  error: false,
};

function stated(end: AttemptEnd, wording: Wording): string {
  if (end.detail === undefined) return wording.fallback;
  return wording.withTerm?.(end.detail) ?? end.detail;
}

export function AttemptEndRow({ end }: { end: AttemptEnd }) {
  const wording = WORDING[end.reason] ?? UNKNOWN;
  return (
    <div
      role="note"
      aria-label={wording.label}
      className={cn(
        "rounded-card border px-[13px] py-[10px]",
        wording.error
          ? "border-error-border bg-error-bg"
          : "border-line-softest bg-surface-idle",
      )}
    >
      <span
        className={cn(
          "rounded-badge border px-[6px] py-[1px] font-mono text-[9.5px] font-semibold uppercase tracking-[0.06em]",
          wording.error
            ? "border-error-border text-error-text"
            : "border-line-soft text-ink-faint",
        )}
      >
        {wording.label}
      </span>
      <p className="mt-[7px] whitespace-pre-wrap break-words text-[12.5px] leading-[1.55] text-ink-body">
        {stated(end, wording)}
      </p>
    </div>
  );
}
