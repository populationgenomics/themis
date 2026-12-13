import Link from "next/link";
import type { ReactNode } from "react";
import {
  AppBarFrame,
  HOME_LINK_CLASS,
  HOME_LINK_LABEL,
  HomeMark,
} from "@/components/app-bar-frame";

// The shared chrome (design-spec §2.0): the logo + wordmark, which lead back to the Projects page,
// the verified caller, and a `left`/`right` slot each page fills with what only it carries — the
// Projects page nothing, a Project page its name, an Analysis page its identity and the
// conversation-dock control. The logo navigates inside the running app; the one page that must be
// left by a document load draws `DocumentAppBar` instead.
export function AppBar({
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
        <Link href="/" aria-label={HOME_LINK_LABEL} className={HOME_LINK_CLASS}>
          <HomeMark />
        </Link>
      }
      userEmail={userEmail}
      left={left}
      right={right}
    />
  );
}
