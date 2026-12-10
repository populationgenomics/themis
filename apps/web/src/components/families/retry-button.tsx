import type { Ref } from "react";

/** Asks the sample registry again for a read that failed. `busy` is set while it is being asked:
 *  the button then stays where it is and does nothing, since a button that went would take the
 *  keyboard focus with it. */
export function RetryButton({
  onClick,
  busy = false,
  ref,
}: {
  onClick: () => void;
  busy?: boolean;
  ref?: Ref<HTMLButtonElement>;
}) {
  return (
    <button
      ref={ref}
      type="button"
      onClick={busy ? undefined : onClick}
      aria-disabled={busy}
      className="rounded-field border border-line-input bg-white px-[10px] py-[4px] text-[12.5px] text-ink-body hover:border-ink-ghost focus-visible:shadow-focus-ring aria-disabled:opacity-50"
    >
      Try again
    </button>
  );
}
