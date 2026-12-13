import { cn } from "@/lib/utils";
import { ucscLink, variantLinks } from "./links";
import { GROUP_CELL, Hinted, HintText, LinkRow } from "./parts";
import {
  type Coordinates,
  type Position,
  positionLabel,
  variantLabel,
} from "./variant-input";

/** The first cell of a group of rows, as on the Broad Institute's page: the variant with links to
 *  other sites' pages on it in the table's first group, and nothing in the groups after it. Where
 *  a service scored the variant under another spelling than it was asked with, the cell states
 *  that spelling too, since the positions of the service's rows count from it. */
export function VariantCell({
  variant,
  scoredAs,
  rows,
  className,
}: {
  /** The variant as the page asked about it; null for a group after the first. */
  variant: Coordinates | null;
  /** The variant as the service says it scored it, where that is another spelling. */
  scoredAs: Coordinates | null;
  rows: number;
  className?: string;
}): React.ReactElement {
  return (
    <td
      rowSpan={rows}
      data-cell="variant"
      className={cn(GROUP_CELL, className)}
    >
      {variant !== null && (
        <span className="flex flex-col gap-[4px]">
          <span className="font-mono text-[12.5px] break-words text-ink-primary">
            {variantLabel(variant)}
          </span>
          {scoredAs !== null && (
            <span
              data-part="scored-as"
              className="font-mono text-[12px] break-words text-ink-muted"
            >
              <Hinted
                hint={
                  <HintText>
                    The service scored the variant as written here, and the
                    offsets in the Position column count from this position.
                  </HintText>
                }
              >
                ⇒ {variantLabel(scoredAs)}
              </Hinted>
            </span>
          )}
          <LinkRow links={variantLinks(variant)} />
        </span>
      )}
    </td>
  );
}

/** The first cell of a group of rows for a position with no alleles: the position with the one
 *  link that needs no allele, in the table's first group, and nothing in the groups after it. */
export function PositionCell({
  position,
  rows,
}: {
  /** The position as the page asked about it; null for a group after the first. */
  position: Position | null;
  rows: number;
}): React.ReactElement {
  return (
    <td rowSpan={rows} data-cell="variant" className={GROUP_CELL}>
      {position !== null && (
        <span className="flex flex-col gap-[4px]">
          <span className="font-mono text-[12.5px] break-words text-ink-primary">
            {positionLabel(position)}
          </span>
          <LinkRow links={[ucscLink(position)]} />
        </span>
      )}
    </td>
  );
}
