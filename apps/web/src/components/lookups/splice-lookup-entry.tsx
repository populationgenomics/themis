import { SPLICE_LOOKUP_PATH } from "@/lib/routes";

// The landing page's entry for the splice look-up page, a tool that belongs to no Project
// (docs/design/workbench-navigation.md §"Tools that belong to no Project"). A plain anchor, so
// following it loads a new document: the look-up page is served with a content security policy of
// its own, which the landing page's document does not have.
export function SpliceLookupEntry() {
  return (
    <a
      href={SPLICE_LOOKUP_PATH}
      data-entry="splice-lookup"
      className="flex max-w-[520px] rounded-card border border-line-primary bg-white px-[18px] py-[16px] hover:border-line-input hover:shadow-[0_1px_3px_rgba(0,0,0,0.05)]"
    >
      <span className="flex flex-col gap-[4px]">
        <span className="text-[15px] font-semibold text-ink-primary">
          Splice look-up
        </span>
        <span className="text-[13px] leading-[1.5] text-ink-muted">
          Look up SpliceAI2, SpliceAI1, Pangolin and other scores for a variant.
        </span>
      </span>
    </a>
  );
}
