import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

// The frame of a page that is exactly as tall as the window: the document never scrolls, and what
// is longer than the window scrolls in an area inside the frame. Every such page takes its frame
// from here (viewport-frame.test.tsx). A page's classes come first, so they replace none of the
// frame's own.

/** The frame: as tall as the window, a column of what the page puts in it. */
export function ViewportFrame({
  className,
  children,
}: {
  className?: string;
  children: ReactNode;
}) {
  return (
    // `relative`: an absolutely positioned element that no box inside holds (an `sr-only` text) is
    // laid out in the frame and not in the document, which it would make taller than the window.
    // `overflow-clip`: cuts it off without a scroll range, which `overflow-hidden` would leave to
    // `scrollIntoView`.
    <div
      className={cn(className, "relative flex h-svh flex-col overflow-clip")}
    >
      {children}
    </div>
  );
}

/** The frame's scroll area, for a page whose whole content under its app bar scrolls as one. */
export function FrameScrollArea({
  className,
  children,
}: {
  className?: string;
  children: ReactNode;
}) {
  return (
    // `relative`: what is absolutely positioned in the content scrolls with it.
    <main className={cn(className, "tscroll relative flex-1 overflow-auto")}>
      {children}
    </main>
  );
}
