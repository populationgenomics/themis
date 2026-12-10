"use client";

import { Fragment, type ReactNode } from "react";
import { unbroken } from "./case-analysis-layout";

/** A source's name and the versions of the datasets behind its answer, as the entries of a line:
 *  each version a box of its own with the comma that ends it, so that a line too narrow for all
 *  of them breaks after an entry before it breaks inside one. The name stands in the first
 *  version's box, so that no line holds the name alone. An entry wider than its line breaks
 *  between its words, and no line ends inside a word of one (`unbroken`). */
export function SourceEntries({
  name,
  joint,
  versions,
}: {
  /** The source's name as the line draws it. */
  name: ReactNode;
  /** What stands between the name and the first version. */
  joint: string;
  versions: readonly string[];
}): ReactNode {
  const [first, ...rest] = versions;
  return (
    <>
      <span data-source-entry className="inline-block max-w-full">
        {name}
        {first !== undefined && (
          <>
            {joint}
            {unbroken(first)}
          </>
        )}
        {rest.length > 0 && ","}
      </span>
      {rest.map((version, index) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: the versions are the line in its order
        <Fragment key={index}>
          {" "}
          <span data-source-entry className="inline-block max-w-full">
            {unbroken(version)}
            {index < rest.length - 1 && ","}
          </span>
        </Fragment>
      ))}
    </>
  );
}
