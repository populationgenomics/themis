"use client";

import { CandidateDiagnoses_Verdict as Verdict } from "@/models/widgets";
import { JudgementMarker } from "../judgement-controls";
import type { GuardState } from "../use-judgements";
import { FOCUS, STATEMENT } from "./parts";
import { verdictWord } from "./words";

// A curator's verdict on an entry: one of three, or none. Pressing the verdict that stands takes
// it back.

const CHOICES = [
  Verdict.VIABLE,
  Verdict.FOLLOW_UP,
  Verdict.NOT_VIABLE,
] as const;

// Green for viable, amber for follow up, red for not viable. The ring in the text's colour marks
// the verdict that stands by a shape too.
const TONE: Record<Exclude<Verdict, Verdict.UNSPECIFIED>, string> = {
  [Verdict.VIABLE]:
    "bg-status-done-bg text-status-done-fg ring-1 ring-inset ring-status-done-fg/45",
  [Verdict.FOLLOW_UP]:
    "bg-amber-uncertainty-bg text-amber-uncertainty-heading ring-1 ring-inset ring-amber-uncertainty-heading/45",
  [Verdict.NOT_VIABLE]:
    "bg-svcv4-pathogenic-tint text-svcv4-pathogenic-text ring-1 ring-inset ring-svcv4-pathogenic-text/45",
};

/** The verdict a guard shows; a value that is no number is a defect in the widget asking. */
function shown(guard: GuardState): Verdict {
  const value = guard.view.value;
  if (typeof value !== "number") {
    throw new Error("a verdict's guard holds the number of a member");
  }
  return value;
}

/** The verdict on entry `rank` as three buttons, of which the one that stands is pressed. */
export function VerdictControl({
  guard,
  rank,
}: {
  guard: GuardState;
  rank: number;
}): React.ReactElement {
  const current = shown(guard);
  return (
    <fieldset className="m-0 inline-flex min-w-0 shrink-0 items-center gap-[6px] border-0 p-0">
      <legend className="sr-only">Your verdict on entry {rank}</legend>
      <div className="inline-flex rounded-button border border-line-input bg-white">
        {CHOICES.map((choice) => {
          const pressed = current === choice;
          return (
            <button
              key={choice}
              type="button"
              aria-pressed={pressed}
              disabled={!guard.editable}
              onClick={() => guard.set(pressed ? Verdict.UNSPECIFIED : choice)}
              className={`border-l border-line-input px-[8px] py-[1.5px] text-[14px] whitespace-nowrap first:rounded-l-[7px] first:border-l-0 last:rounded-r-[7px] disabled:cursor-default ${FOCUS} focus-visible:relative ${
                pressed
                  ? `font-semibold ${TONE[choice]}`
                  : "text-ink-label enabled:hover:bg-surface-inset"
              }`}
            >
              {verdictWord(choice)}
            </button>
          );
        })}
      </div>
      {guard.view.marker !== undefined && (
        <JudgementMarker state={guard.view.marker} />
      )}
    </fieldset>
  );
}

/** The verdict on an entry of a revision that is only read: its word, or that there is none. */
export function VerdictShown({
  guard,
}: {
  guard: GuardState;
}): React.ReactElement {
  const current = shown(guard);
  if (current === Verdict.UNSPECIFIED) {
    return (
      <span className={`shrink-0 text-[14px] ${STATEMENT}`}>No verdict</span>
    );
  }
  return (
    <span
      className={`inline-block shrink-0 rounded-button px-[8px] py-[1.5px] text-[14px] font-semibold ${TONE[current]}`}
    >
      <span className="sr-only">Verdict: </span>
      {verdictWord(current)}
    </span>
  );
}
