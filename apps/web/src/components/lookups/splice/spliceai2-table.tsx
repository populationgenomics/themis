"use client";

import { Code, ConnectError } from "@connectrpc/connect";
import type { UseQueryResult } from "@tanstack/react-query";
import { cn } from "@/lib/utils";
import {
  SpliceAi2NotScored_Reason,
  type SpliceAi2Outcome,
  type SpliceAi2Site,
} from "@/models/splice";
import { geneLinks } from "./links";
import {
  CELL,
  GROUP_CELL,
  HEAD_CELL,
  Hinted,
  HintText,
  LAST_OF_GROUP,
  LinkRow,
  Notice,
  NUMBER,
  PlainButton,
  PredictorColumns,
  ScoreCell,
  ShadeLegend,
  SMALL,
  TABLE,
  TableFrame,
  TablePart,
} from "./parts";
import { BROAD_CUT_OFFS, SPLICEAI2_CUT_OFFS, showsAsZero } from "./shading";
import type {
  Spliceai2Cell,
  Spliceai2Strand,
  Spliceai2Table as Table,
} from "./spliceai2";
import { VariantCell } from "./variant-cell";
import type { Coordinates } from "./variant-input";

// The first table of the results: SpliceAI2's scores for the variant, as Themis's evidence service
// answers them to an agent as well (docs/design/splice-lookup.md). It has the columns and the rows
// of the Broad Institute's tables, four rows for each strand in place of four for each transcript,
// and each value in the form the answer states: a precomputed number, "below the cutoff", or a
// computed number. A row is an effect's strongest site. The effect's second and third sites stand
// under it in the same cells, in small print.

/** What the table's place says of a variant that has no score, by the reason. */
const NOT_SCORED_TITLE: Record<SpliceAi2NotScored_Reason, string> = {
  [SpliceAi2NotScored_Reason.UNSPECIFIED]:
    "SpliceAI2 did not score this variant",
  [SpliceAi2NotScored_Reason.VARIANT_INVALID]:
    "SpliceAI2 cannot score this variant as written",
  [SpliceAi2NotScored_Reason.POSITION_NOT_SERVED]:
    "SpliceAI2 scores are not available at this position",
  [SpliceAi2NotScored_Reason.POSITION_NOT_SCORABLE]:
    "SpliceAI2 cannot score this position",
};

/** What the table's place says of a call that failed. */
function failureText(error: unknown): string {
  if (error instanceof ConnectError) {
    if (error.code === Code.Unavailable) {
      return "The SpliceAI2 model is busy with other variants, or the SpliceAI2 service could not answer just now. Ask again in a moment.";
    }
    if (error.code === Code.DeadlineExceeded) {
      return "SpliceAI2 did not answer in time, which happens while the model starts up after a pause. Ask again.";
    }
  }
  return "Themis could not get SpliceAI2 scores for this variant. If asking again also fails, the operator of this deployment can find the cause in the logs.";
}

const two = (value: number): string => value.toFixed(2);

/** The sites of a row that stand under its strongest one. A precomputed row has every weaker site
 *  of the answer, each at or above the cutoff. A computed row leaves out a weaker site whose score
 *  shows as 0.00: the model lists three sites whatever their scores, and such a site is a position
 *  that the variant does not change. */
function weakerSites(
  cell: Exclude<Spliceai2Cell, { form: "belowCutoff" }>,
): SpliceAi2Site[] {
  const weaker = cell.sites.slice(1);
  return cell.form === "computed"
    ? weaker.filter((site) => !showsAsZero(site.deltaScore))
    : weaker;
}

/** The values of an effect's weaker sites in one cell of its row: one line for each site, under
 *  the strongest site's value. Each line is as tall in every cell, so a site reads across the
 *  row. */
function WeakerLines({
  values,
}: {
  values: readonly string[];
}): React.ReactElement {
  return (
    <>
      {values.map((value, index) => (
        <span
          // biome-ignore lint/suspicious/noArrayIndexKey: a line is its place under the strongest site
          key={index}
          data-line={index + 1}
          className="block text-[11.5px] font-normal leading-[18px] text-ink-muted"
        >
          {value}
        </span>
      ))}
    </>
  );
}

function StrandRows({
  asked,
  strand,
  first,
  refAlt,
}: {
  asked: Coordinates;
  strand: Spliceai2Strand;
  /** The first strand of the table, whose rows carry the variant. */
  first: boolean;
  refAlt: boolean;
}): React.ReactElement {
  const words = strand.strand === "+" ? "Plus strand" : "Minus strand";
  return (
    <>
      {strand.rows.map((row, index) => {
        const last = index === strand.rows.length - 1;
        const edge = last ? LAST_OF_GROUP : undefined;
        const weaker =
          row.cell.form === "belowCutoff" ? [] : weakerSites(row.cell);
        return (
          <tr
            key={row.effect}
            data-effect={row.effect}
            data-form={row.cell.form}
          >
            {index === 0 && (
              <>
                <VariantCell
                  variant={first ? asked : null}
                  scoredAs={null}
                  rows={strand.rows.length}
                />
                <th
                  scope="rowgroup"
                  rowSpan={strand.rows.length}
                  className={cn(GROUP_CELL, "text-left font-normal")}
                >
                  <span className="flex flex-col gap-[4px]">
                    <span data-part="strand" className={SMALL}>
                      {words}
                    </span>
                    {strand.genes.length === 0 ? (
                      <span className="text-ink-faint">
                        No gene at this position
                      </span>
                    ) : (
                      strand.genes.map((gene) => (
                        <span
                          key={`${gene.symbol} ${gene.hgncId} ${gene.ensemblGeneId}`}
                          data-gene={gene.symbol}
                          className="flex flex-col"
                        >
                          <span className="font-semibold text-ink-primary">
                            {gene.symbol === "" ? "Unnamed gene" : gene.symbol}
                          </span>
                          <span
                            className={cn(SMALL, "font-mono text-[11.5px]")}
                          >
                            {[gene.hgncId, gene.ensemblGeneId]
                              .filter((id) => id !== "")
                              .join(" / ")}
                          </span>
                          {gene.symbol !== "" && (
                            <LinkRow links={geneLinks(gene.symbol)} />
                          )}
                        </span>
                      ))
                    )}
                  </span>
                </th>
              </>
            )}
            <td className={cn(CELL, "whitespace-nowrap", edge)}>{row.label}</td>
            {row.cell.form === "belowCutoff" ? (
              <>
                <td
                  data-shade={0}
                  className={cn(
                    CELL,
                    NUMBER,
                    "whitespace-nowrap text-ink-faint",
                    edge,
                  )}
                >
                  <Hinted
                    hint={
                      <HintText>
                        Illumina&apos;s precomputed scores include this variant,
                        and every score for this effect is below{" "}
                        {two(row.cell.cutoff)}. Themis&apos;s copy of the
                        precomputed scores does not have the exact scores or
                        their positions, so a score may be above 0.
                      </HintText>
                    }
                  >{`< ${two(row.cell.cutoff)}`}</Hinted>
                </td>
                <td className={cn(CELL, edge)} />
                {refAlt && (
                  <>
                    <td className={cn(CELL, edge)} />
                    <td className={cn(CELL, edge)} />
                  </>
                )}
              </>
            ) : (
              <>
                <ScoreCell
                  score={row.cell.sites[0].deltaScore}
                  cutOffs={SPLICEAI2_CUT_OFFS}
                  greyZero={false}
                  last={last}
                  below={
                    <WeakerLines
                      values={weaker.map((site) => two(site.deltaScore))}
                    />
                  }
                >
                  {row.cell.form === "computed" && (
                    <Hinted
                      hint={
                        <HintText>
                          Illumina&apos;s precomputed scores do not include this
                          variant, so Themis ran the SpliceAI2 model for this
                          look-up. The table shows the strongest computed score
                          for each effect, however low, and a second or third
                          position if its score is 0.01 or more. For a variant
                          with precomputed scores, the table shows only the
                          scores at or above the cut-off.
                        </HintText>
                      }
                      className="ml-[8px] font-sans text-[11.5px] font-normal text-ink-muted"
                    >
                      <span data-mark="computed">computed</span>
                    </Hinted>
                  )}
                </ScoreCell>
                <td className={cn(CELL, NUMBER, "whitespace-nowrap", edge)}>
                  {`${row.cell.sites[0].distance} bp`}
                  <WeakerLines
                    values={weaker.map((site) => `${site.distance} bp`)}
                  />
                </td>
                {refAlt && (
                  <>
                    <td className={cn(CELL, NUMBER, edge)}>
                      {two(row.cell.sites[0].referenceScore)}
                      <WeakerLines
                        values={weaker.map((site) => two(site.referenceScore))}
                      />
                    </td>
                    <td className={cn(CELL, NUMBER, edge)}>
                      {two(row.cell.sites[0].alternateScore)}
                      <WeakerLines
                        values={weaker.map((site) => two(site.alternateScore))}
                      />
                    </td>
                  </>
                )}
              </>
            )}
          </tr>
        );
      })}
    </>
  );
}

function Scores({
  asked,
  table,
  refAlt,
}: {
  asked: Coordinates;
  table: Table;
  refAlt: boolean;
}): React.ReactElement {
  return (
    <>
      <TableFrame>
        <table className={TABLE} aria-label="SpliceAI2 scores">
          <PredictorColumns refAlt={refAlt} />
          <thead>
            <tr>
              <th scope="col" className={HEAD_CELL}>
                Variant
              </th>
              <th scope="col" className={HEAD_CELL}>
                Strand and genes
              </th>
              <th scope="col" className={HEAD_CELL}>
                Δ type
              </th>
              <th scope="col" className={HEAD_CELL}>
                <Hinted
                  hint={
                    <HintText>
                      For each effect on the strand, the Δ score is the
                      strongest change that SpliceAI2 predicts, from 0 to 1. The
                      smaller numbers under it are the second and third
                      strongest changes of the same effect, each with its
                      position. An effect can change more positions, and none of
                      them more strongly than the third. SpliceAI2 looks about
                      32,000 bases to each side of the variant, and max distance
                      does not apply to SpliceAI2.
                    </HintText>
                  }
                >
                  SpliceAI2 Δ score
                </Hinted>
              </th>
              <th scope="col" className={HEAD_CELL}>
                <Hinted
                  hint={
                    <HintText>
                      The offset from the variant to the affected position. A
                      negative value is to the left of the variant in genomic
                      coordinates, regardless of the strand.
                    </HintText>
                  }
                >
                  Position
                </Hinted>
              </th>
              {refAlt && (
                <>
                  <th scope="col" className={HEAD_CELL}>
                    <Hinted
                      hint={
                        <HintText>
                          SpliceAI2&apos;s score of the affected position as a
                          splice site with the reference allele.
                        </HintText>
                      }
                    >
                      REF score
                    </Hinted>
                  </th>
                  <th scope="col" className={HEAD_CELL}>
                    <Hinted
                      hint={
                        <HintText>
                          SpliceAI2&apos;s score of the affected position as a
                          splice site with the alternate allele.
                        </HintText>
                      }
                    >
                      ALT score
                    </Hinted>
                  </th>
                </>
              )}
            </tr>
          </thead>
          {table.strands.map((strand, index) => (
            <tbody key={strand.strand} data-strand={strand.strand}>
              <StrandRows
                asked={asked}
                strand={strand}
                first={index === 0}
                refAlt={refAlt}
              />
            </tbody>
          ))}
        </table>
      </TableFrame>
      <ShadeLegend cutOffs={SPLICEAI2_CUT_OFFS}>
        <span data-part="scale">
          Illumina equates these SpliceAI2 cut-offs with the SpliceAI1 cut-offs{" "}
          {BROAD_CUT_OFFS.map(two).join(", ")}.
        </span>
      </ShadeLegend>
    </>
  );
}

/** Where a table's numbers came from, in the few words of its title line. The title names the
 *  model, so the line gives the release without the model's name. The release is the one thing of
 *  an answer's sources that the page prints: where Themis's copy lies and which files the model
 *  ran from are in the answer's provenance, for its other readers. */
function sourceOf(table: Table): string {
  return table.source === "computed"
    ? `Computed by Themis for this look-up, model release ${table.release}`
    : `Illumina's precomputed scores, release ${table.release}`;
}

/** The table for one look-up. `answer` is the call for the variant on screen. */
export function Spliceai2Scores({
  asked,
  answer,
  table,
  refAlt,
}: {
  /** The variant Themis was asked about. */
  asked: Coordinates;
  answer: UseQueryResult<SpliceAi2Outcome>;
  /** The table of the answer's scores; null where the answer has none or they cannot be drawn. */
  table: Table | null;
  /** Whether the table shows the REF and ALT scores. */
  refAlt: boolean;
}): React.ReactElement {
  const outcome = answer.data?.outcome;
  const waiting = answer.isPending || answer.isFetching;
  return (
    <TablePart
      name="spliceai2"
      title="SpliceAI2 scores"
      source={
        !waiting && outcome?.case === "scores" && table !== null
          ? sourceOf(table)
          : "From Themis"
      }
    >
      {waiting ? (
        <Notice tone="wait" role="status">
          <p>
            Asking Themis for SpliceAI2 scores… If Illumina&apos;s precomputed
            scores do not include a variant, Themis computes its scores.
            Computing the scores takes seconds, and longer while the model
            starts up.
          </p>
        </Notice>
      ) : answer.isError ? (
        <Notice tone="problem" role="alert" title="No SpliceAI2 scores">
          <p>{failureText(answer.error)}</p>
          <PlainButton onClick={() => void answer.refetch()}>
            Ask again
          </PlainButton>
        </Notice>
      ) : outcome?.case === "notScored" ? (
        <Notice
          tone="caution"
          role="status"
          title={NOT_SCORED_TITLE[outcome.value.reason]}
        >
          <p data-part="detail">{outcome.value.detail}</p>
        </Notice>
      ) : table !== null ? (
        <Scores asked={asked} table={table} refAlt={refAlt} />
      ) : (
        <Notice tone="problem" role="alert" title="No SpliceAI2 scores">
          <p>
            This page could not read Themis&apos;s answer, so the page shows no
            SpliceAI2 scores.
          </p>
        </Notice>
      )}
    </TablePart>
  );
}
