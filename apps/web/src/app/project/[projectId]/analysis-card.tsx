import { timestampDate } from "@bufbuild/protobuf/wkt";
import Link from "next/link";
import { AnalysisTitleLine } from "@/components/analysis-title";
import { ReaderTime } from "@/components/reader-time";
import { timeAgo } from "@/lib/format";
import { cardContent, requireInputs, scenarioLabel } from "@/lib/scenario";
import type { Analysis } from "@/models/workbench";

/** One Analysis on its Project's page, as its scenario presents it: the identifier it is known by
 *  and its prose, where the scenario has either, then the scenario's label and when the Analysis
 *  was created (docs/design/analysis-scenarios.md, "Identity is derived"). */
export function AnalysisCard({ analysis }: { analysis: Analysis }) {
  // A row without a created_at is malformed, not a card to render blank: the list is ordered by it.
  if (!analysis.createdAt) {
    throw new Error(`analysis has no created_at: ${analysis.id}`);
  }
  const iso = timestampDate(analysis.createdAt).toISOString();
  const inputs = requireInputs(analysis);
  const { identifier, body } = cardContent(inputs);
  return (
    <Link
      href={`/analysis/${analysis.id}`}
      className="flex h-full flex-col gap-[10px] rounded-card border border-line-primary bg-white px-[18px] py-[16px] hover:border-line-input hover:shadow-[0_1px_3px_rgba(0,0,0,0.05)]"
    >
      {identifier !== null && <AnalysisTitleLine title={identifier} />}
      {body !== null && (
        <p
          className={
            identifier === null
              ? "line-clamp-4 text-[13px] leading-[1.55] text-ink-body"
              : "line-clamp-3 text-[12.5px] leading-[1.55] text-ink-muted"
          }
        >
          {body}
        </p>
      )}
      <span className="mt-auto flex items-center gap-[7px] pt-[2px] text-[10.5px] text-ink-faintest">
        <span>{scenarioLabel(inputs)}</span>
        <span
          className="size-[3px] rounded-full bg-separator-dot"
          aria-hidden
        />
        <ReaderTime
          className="font-mono"
          iso={iso}
          pinnedLabel={timeAgo(iso)}
        />
      </span>
    </Link>
  );
}
