import type { ReactNode } from "react";
import {
  AppBarFrame,
  HOME_LINK_CLASS,
  HOME_LINK_LABEL,
  HomeMark,
} from "@/components/app-bar-frame";

// The shared chrome for a page that is left by a document load: its logo is a plain anchor, which
// the browser follows by loading the Projects page anew. The splice look-up page draws it, because
// that page is served with a content security policy of its own and a navigation inside the
// running app would carry the policy to the next page (docs/design/splice-lookup.md §"One document
// carries the wider policy").
export function DocumentAppBar({
  userEmail,
  left,
  right,
}: {
  userEmail: string;
  left?: ReactNode;
  right?: ReactNode;
}) {
  return (
    <AppBarFrame
      home={
        <a href="/" aria-label={HOME_LINK_LABEL} className={HOME_LINK_CLASS}>
          <HomeMark />
        </a>
      }
      userEmail={userEmail}
      left={left}
      right={right}
    />
  );
}
