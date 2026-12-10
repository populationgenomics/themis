import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import type { FamilyReads } from "@/lib/queries";
import type { DescribeProjectFamilyResponse } from "@/models/sample-metadata";
import {
  type AnalysisFamily,
  AnalysisFamilyContext,
  FamilyReadsContext,
} from "./family";

// What a test of a widget that reads its Analysis's family mounts it under: the surface the
// workbench provides, over reads the test answers.

/** One answer to a read of a family's record: the record, a failure, or a promise of the record
 *  that the test settles when it chooses. */
export type FamilyAnswer =
  | DescribeProjectFamilyResponse
  | Error
  | Promise<DescribeProjectFamilyResponse>;

/** Reads that answer each read of a family's record with the next of `answers`, and raise for a
 *  read the test queued no answer for. `described` lists the family ids asked for. */
export function familyReads(
  ...answers: FamilyAnswer[]
): FamilyReads & { described: string[] } {
  const queue = [...answers];
  const described: string[] = [];
  return {
    described,
    listProjectFamilies: (() => {
      throw new Error("a widget lists no families");
    }) as FamilyReads["listProjectFamilies"],
    describeProjectFamily: (async (request: { familyId?: string }) => {
      described.push(request.familyId ?? "");
      const answer = queue.shift();
      if (answer === undefined) throw new Error("the test queued no answer");
      if (answer instanceof Error) throw answer;
      return answer;
    }) as FamilyReads["describeProjectFamily"],
  };
}

/** The surface a working document is drawn on, for the Analysis of `family`, or of none for null,
 *  with a query client of its own. */
export function FamilySurface({
  family,
  reads,
  children,
}: {
  family: AnalysisFamily | null;
  reads: FamilyReads;
  children: ReactNode;
}): React.ReactElement {
  const [queryClient] = useState(() => new QueryClient());
  return (
    <QueryClientProvider client={queryClient}>
      <FamilyReadsContext.Provider value={reads}>
        <AnalysisFamilyContext.Provider value={family}>
          {children}
        </AnalysisFamilyContext.Provider>
      </FamilyReadsContext.Provider>
    </QueryClientProvider>
  );
}
