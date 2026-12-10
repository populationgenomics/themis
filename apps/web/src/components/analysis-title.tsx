import type { AnalysisTitle, TitleId } from "@/lib/scenario";
import { cn } from "@/lib/utils";

/** An Analysis's title on one line: what the Analysis is known by, then the id that stands beside
 *  it, where the title has one. Every surface that names an Analysis draws this, so the Project
 *  page and the app bar name one alike.
 *
 *  A name is text a person stated, and an id under its label is the key, so where the line is too
 *  short it is the name that is cut: an id is drawn whole whatever the name's length. */
export function AnalysisTitleLine({ title }: { title: AnalysisTitle }) {
  return (
    <span className="flex min-w-0 items-baseline whitespace-nowrap font-mono text-[13px] font-medium text-ink-primary">
      <Part id={title.primary} />
      {title.secondary !== null && (
        <>
          {" "}
          <Part
            id={title.secondary}
            className="ml-[11px] text-[11.5px] font-normal text-ink-muted"
          />
        </>
      )}
    </span>
  );
}

function Part({ id, className }: { id: TitleId; className?: string }) {
  if (id.label === null) {
    // `bdi`: an override or right-to-left run in a name ends with the name, so it cannot reorder
    // the id drawn after it.
    return <bdi className={cn("min-w-0 truncate", className)}>{id.text}</bdi>;
  }
  return (
    // `max-w-full`: an id wider than the whole line is cut at the line's end rather than drawn
    // past it.
    <span dir="ltr" className={cn("max-w-full shrink-0 truncate", className)}>
      <span className="font-sans text-[11.5px] font-normal text-ink-faint">
        {`${id.label} `}
      </span>
      {id.text}
    </span>
  );
}
