import type { Metadata } from "next";
import { headers } from "next/headers";
import { DocumentAppBar } from "@/components/document-app-bar";
import { SpliceLookup } from "@/components/lookups/splice/splice-lookup";
import { ViewportFrame } from "@/components/viewport-frame";
import { selectedBackend } from "@/server/backend";
import { userContext } from "@/server/context";
import {
  spliceLookupEndpoints,
  spliceLookupExamples,
} from "@/server/splice-lookup";

// The splice look-up page (docs/design/splice-lookup.md): SpliceAI2 beside the predictors of the
// Broad Institute's SpliceAI-lookup page, for a variant a curator types. It belongs to no Project,
// so admission to the deployment is the whole check. The server draws the page's frame and hands
// the browser the addresses of its outside requests, which are the ones the proxy built this
// document's content security policy from; the browser fetches every number.
//
// This document alone carries that policy, so the page is entered and left by document loads: its
// bar's logo is a plain anchor, and nothing it draws navigates through the app's router
// (src/lookups-navigation.test.ts).

export const dynamic = "force-dynamic";

export const metadata: Metadata = { title: "Themis: splice look-up" };

export default async function SpliceLookupPage() {
  const { userEmail } = await userContext(await headers());
  const backend = selectedBackend();
  return (
    <ViewportFrame className="bg-surface-warm-panel">
      <DocumentAppBar
        userEmail={userEmail}
        left={
          <h1 className="truncate text-[13px] font-semibold text-ink-primary">
            Splice look-up
          </h1>
        }
      />
      <SpliceLookup
        endpoints={spliceLookupEndpoints(backend)}
        examples={spliceLookupExamples(backend)}
      />
    </ViewportFrame>
  );
}
