import type { Citation } from "@/components/workbench/citation";
import type {
  CandidateDiagnoses_CandidateDiagnosis as CandidateDiagnosis,
  CandidateDiagnoses_Entry as Entry,
  CandidateDiagnoses_Variant as Variant,
} from "@/models/widgets";
import { addressName, type GuardAddress } from "@/widgets/guard-operation";
import type { FamilyState } from "../family/family";
import type { WidgetProps } from "../registry";
import type { GuardState } from "../use-judgements";

// What every level of the Candidates widget draws under: the family of the document's Analysis as
// the registry describes it, the guards of the payload drawn, and whether the viewer may set one.

export interface Scope {
  family: FamilyState;
  /** The payload's guards, by `addressName`. */
  guards: ReadonlyMap<string, GuardState>;
  /** Whether the revision drawn is one the viewer judges: a verdict, a note and a tick are
   *  offered. On a revision that is only read, each shows its state and no control. */
  offered: boolean;
  onCitation: (citation: Citation) => void;
  /** What this widget was drawn with beside its payload, which a widget drawn inside it is given. */
  host: Omit<WidgetProps<unknown>, "payload">;
}

/** Where an entry's verdict or note sits in the payload. */
export function entryAddress(
  entry: Entry,
  guard: "verdict" | "note",
): GuardAddress {
  return { steps: [{ field: "ranked", key: entry.id }], guard };
}

/** Where a variant's "reads checked" tick sits in the payload. */
export function readsAddress(
  entry: Entry,
  diagnosis: CandidateDiagnosis,
  variant: Variant,
): GuardAddress {
  return {
    steps: [
      { field: "ranked", key: entry.id },
      { field: "diagnoses", key: diagnosis.id },
      { field: "variants", key: variant.id },
    ],
    guard: "reads_checked",
  };
}

/** Every guard of `entries`, in the payload's order. */
export function guardAddresses(entries: readonly Entry[]): GuardAddress[] {
  return entries.flatMap((entry) => [
    entryAddress(entry, "verdict"),
    entryAddress(entry, "note"),
    ...entry.diagnoses.flatMap((diagnosis) =>
      diagnosis.variants.map((variant) =>
        readsAddress(entry, diagnosis, variant),
      ),
    ),
  ]);
}

/** The guard at `address`. Raises where the widget drew none there, which is a defect in it. */
export function guardAt(scope: Scope, address: GuardAddress): GuardState {
  const guard = scope.guards.get(addressName(address));
  if (guard === undefined) {
    throw new Error(`no guard drawn at ${addressName(address)}`);
  }
  return guard;
}
