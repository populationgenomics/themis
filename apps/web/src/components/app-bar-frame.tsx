import type { ReactNode } from "react";
import { Logo } from "@/components/logo";

// The shared chrome's frame (design-spec §2.0): the logo and wordmark, the verified caller, and a
// `left`/`right` slot each page fills with what only it carries. How the logo leads back to the
// Projects page is the caller's: `AppBar` navigates inside the running app, and `DocumentAppBar`
// loads a new document. This module takes neither side, so it imports no link component.

/** The look of the logo's link, whichever element draws it. */
export const HOME_LINK_CLASS =
  "flex shrink-0 items-center gap-[10px] rounded-field";
export const HOME_LINK_LABEL = "Themis — all Projects";

/** What the logo's link holds. */
export function HomeMark() {
  return (
    <>
      <Logo className="h-[30px] w-auto" />
      <span className="text-[16px] font-semibold tracking-[-0.01em] text-ink-primary">
        Themis
      </span>
    </>
  );
}

export function AppBarFrame({
  home,
  userEmail,
  left,
  right,
}: {
  /** The logo's link to the Projects page. */
  home: ReactNode;
  userEmail: string;
  left?: ReactNode;
  right?: ReactNode;
}) {
  return (
    <header className="flex h-[54px] shrink-0 items-center justify-between gap-[16px] border-b border-line-primary bg-white px-[22px]">
      <div className="flex min-w-0 items-center gap-[16px]">
        {home}
        {left !== undefined && (
          <>
            <span
              className="h-[24px] w-px shrink-0 bg-line-primary"
              aria-hidden
            />
            <div className="flex min-w-0 items-center gap-[10px]">{left}</div>
          </>
        )}
      </div>

      <div className="flex shrink-0 items-center gap-[9px] pl-[4px]">
        {right !== undefined && (
          <>
            {right}
            <span className="h-[24px] w-px bg-line-primary" aria-hidden />
          </>
        )}
        <span className="max-w-[280px] truncate font-mono text-[12px] text-ink-muted">
          {userEmail}
        </span>
      </div>
    </header>
  );
}
