"use client";

import type {
  CandidateDiagnoses_AncestryCount as AncestryCount,
  CandidateDiagnoses_CallsetCounts as CallsetCounts,
  CandidateDiagnoses_Population as Population,
} from "@/models/widgets";
import { ScrollBox, unbroken } from "../case-analysis-layout";
import {
  ancestryGroupName,
  countOverNumber,
  frequencyText,
  grouped,
} from "./model";
import { Blank, GAP, HEAD, NUMBER, STATEMENT, TABLE } from "./parts";

// gnomAD's counts of one allele as the record holds them: the joint counts, and what each of the
// two callsets counts, one row each under the same columns, so that a count reads down its column
// from the joint line to the callsets. A callset is a row and not a table of its own: the rows
// stay one block at every width of the widget, and each row's count stands beside its own
// denominator. With `groups`, each callset's ancestry groups follow its row.

/** A number of a row, or the dash of one that its source does not state. */
function Count({ value }: { value: bigint | undefined }): React.ReactNode {
  return value === undefined ? <Blank /> : grouped(value);
}

function Frequency({ value }: { value: number | undefined }): React.ReactNode {
  return value === undefined ? <Blank /> : frequencyText(value);
}

/** The row of a line that the record does not hold: its name, and why it has no number. */
function NotHeld({
  name,
  why,
  columns,
}: {
  name: string;
  why: string;
  /** How many columns of numbers the table has. */
  columns: number;
}): React.ReactElement {
  return (
    <tr className="border-b border-line-row">
      <th scope="row" className={`py-[2px] ${GAP} text-left font-normal`}>
        {name}
      </th>
      <td colSpan={columns} className={`py-[2px] ${STATEMENT}`}>
        {why}
      </td>
    </tr>
  );
}

/** One callset's row and, with `groups`, a row for each of its ancestry groups. A callset that the
 *  record does not hold is a row that says so, and no number. */
function Callset({
  name,
  counts,
  groups,
  hemizygotes,
}: {
  name: string;
  counts: CallsetCounts | undefined;
  groups: boolean;
  /** Whether the table has a column of hemizygotes. */
  hemizygotes: boolean;
}): React.ReactElement {
  if (counts === undefined) {
    return (
      <NotHeld
        name={name}
        why="does not hold the allele"
        columns={hemizygotes ? 5 : 4}
      />
    );
  }
  return (
    <>
      <tr className="border-b border-line-row">
        <th scope="row" className={`py-[2px] ${GAP} text-left font-normal`}>
          {name}
        </th>
        <td className={NUMBER}>{grouped(counts.alleleCount)}</td>
        <td className={NUMBER}>
          <Count value={counts.alleleNumber} />
        </td>
        <td className={NUMBER}>
          <Frequency
            value={countOverNumber(counts.alleleCount, counts.alleleNumber)}
          />
        </td>
        <td className={NUMBER}>
          <Count value={counts.homozygotes} />
        </td>
        {hemizygotes && (
          <td className={NUMBER}>
            <Count value={counts.hemizygotes} />
          </td>
        )}
      </tr>
      {groups &&
        counts.byAncestry.map((group, index) => (
          <Group
            // biome-ignore lint/suspicious/noArrayIndexKey: two groups may carry one label, and are drawn as written
            key={index}
            callset={name}
            group={group}
            hemizygotes={hemizygotes}
          />
        ))}
    </>
  );
}

/** One ancestry group of a callset, under the callset's row and moved in from it: by gnomAD's name
 *  for the group and, after it, the code that the source states, which is what a reader matches
 *  against the source. A label that is no code of gnomAD's is drawn as it is stated. */
function Group({
  callset,
  group,
  hemizygotes,
}: {
  callset: string;
  group: AncestryCount;
  hemizygotes: boolean;
}): React.ReactElement {
  const name = ancestryGroupName(group.group);
  return (
    <tr data-ancestry-group className="border-b border-line-row text-ink-label">
      <th
        scope="row"
        className={`py-[2px] pl-[14px] ${GAP} text-left font-normal`}
      >
        <span className="sr-only">{callset}, </span>
        {name === undefined ? (
          unbroken(group.group)
        ) : (
          <>
            {unbroken(name)}{" "}
            <span className="font-mono text-[13.5px] text-ink-muted">
              {group.group}
            </span>
          </>
        )}
      </th>
      <td className={NUMBER}>{grouped(group.alleleCount)}</td>
      <td className={NUMBER}>
        <Count value={group.alleleNumber} />
      </td>
      <td className={NUMBER}>
        <Frequency
          value={countOverNumber(group.alleleCount, group.alleleNumber)}
        />
      </td>
      <td className={NUMBER}>
        <Count value={group.homozygotes} />
      </td>
      {/* The record holds no hemizygote count of a group. */}
      {hemizygotes && <td className={NUMBER} />}
    </tr>
  );
}

/** The counts of a population block that holds at least one of its three lines. */
export function PopulationTable({
  population,
  groups = false,
}: {
  population: Population;
  /** Draw each callset's ancestry groups under its row. */
  groups?: boolean;
}): React.ReactElement {
  const { joint, exomes, genomes } = population;
  // A column of hemizygotes stands where a callset states a count of them.
  const hemizygotes =
    exomes?.hemizygotes !== undefined || genomes?.hemizygotes !== undefined;
  const label = "Population counts in gnomAD";
  return (
    <ScrollBox label={label}>
      <table data-population className={TABLE}>
        <caption className="sr-only">{label}</caption>
        <thead>
          <tr>
            <th scope="col" className={HEAD}>
              {groups ? "Callset, ancestry group" : "Callset"}
            </th>
            <th scope="col" className={`${HEAD} text-right`}>
              Alleles
            </th>
            <th scope="col" className={`${HEAD} text-right`}>
              Allele number
            </th>
            <th scope="col" className={`${HEAD} text-right`}>
              Frequency
            </th>
            <th scope="col" className={`${HEAD} text-right`}>
              Homozygotes
            </th>
            {hemizygotes && (
              <th scope="col" className={`${HEAD} text-right`}>
                Hemizygotes
              </th>
            )}
          </tr>
        </thead>
        <tbody>
          {joint === undefined ? (
            <NotHeld
              name="Total"
              why="no total count stated"
              columns={hemizygotes ? 5 : 4}
            />
          ) : (
            <tr className="border-b border-line-row">
              <th
                scope="row"
                className={`py-[2px] ${GAP} text-left font-normal`}
              >
                Total
              </th>
              <td className={NUMBER}>{grouped(joint.alleleCount)}</td>
              {/* The source states no joint allele number. */}
              <td className={NUMBER}>
                <Blank />
              </td>
              <td className={NUMBER}>
                <Frequency value={joint.frequency} />
              </td>
              <td className={NUMBER}>
                <Count value={joint.homozygotes} />
              </td>
              {/* Nor a joint count of hemizygotes. */}
              {hemizygotes && (
                <td className={NUMBER}>
                  <Blank />
                </td>
              )}
            </tr>
          )}
          <Callset
            name="Exomes"
            counts={exomes}
            groups={groups}
            hemizygotes={hemizygotes}
          />
          <Callset
            name="Genomes"
            counts={genomes}
            groups={groups}
            hemizygotes={hemizygotes}
          />
        </tbody>
      </table>
    </ScrollBox>
  );
}
