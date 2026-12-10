import {
  AffectedStatus,
  type DescribeProjectFamilyResponse,
  type Member,
} from "@/models/sample-metadata";
import type {
  CandidateDiagnoses_MemberCall as MemberCall,
  CandidateDiagnoses_Variant as Variant,
} from "@/models/widgets";

// The calls of a variant by the family's members: what the record's calls state of a member, and
// the count of carriers among the affected members who were sequenced. Each is read off what the
// record's calls and the registry state.

/** What stands for a member whose samples' calls at a variant state different things. */
export const CALLS_DIFFER = "differ";

/** What the record's calls state of a member at a variant: the zygosity and whether the member
 *  carries the allele, as the call of the member's sample states them, or as the calls of several
 *  samples of the member all state them. `CALLS_DIFFER` where those calls state different things.
 *  Undefined where the record holds no call of a sample of the member. */
export type MemberStatement =
  | Pick<MemberCall, "zygosity" | "carries">
  | typeof CALLS_DIFFER
  | undefined;

export function memberCall(member: Member, variant: Variant): MemberStatement {
  const samples = new Set(member.samples.map((sample) => sample.sampleId));
  const [first, ...others] =
    variant.facts?.calls.filter((call) => samples.has(call.sampleId)) ?? [];
  if (first === undefined) return undefined;
  return others.every(
    (call) =>
      call.carries === first.carries && call.zygosity === first.zygosity,
  )
    ? first
    : CALLS_DIFFER;
}

/** Whether a member carries the allele, where the calls state one thing of it. */
function carries(stated: MemberStatement): boolean | undefined {
  return stated === undefined || stated === CALLS_DIFFER
    ? undefined
    : stated.carries;
}

/** The family's members whom the registry records as affected and holds a sample of. */
export function sequencedAffected(
  family: DescribeProjectFamilyResponse,
): Member[] {
  return family.members.filter(
    (member) =>
      member.affected === AffectedStatus.AFFECTED && member.samples.length > 0,
  );
}

/** The family's sequenced affected members at a variant, each with what the calls state of the
 *  member. */
interface AffectedCalls {
  members: { member: Member; call: MemberStatement }[];
  /** How many of them have calls that state whether the member carries the allele. A member
   *  whose samples' calls differ is not among them. */
  called: number;
  /** How many of those are stated to carry it. */
  carriers: number;
}

export function affectedCalls(
  family: DescribeProjectFamilyResponse,
  variant: Variant,
): AffectedCalls {
  const members = sequencedAffected(family).map((member) => ({
    member,
    call: memberCall(member, variant),
  }));
  const stated = members.map(({ call }) => carries(call));
  return {
    members,
    called: stated.filter((value) => value !== undefined).length,
    carriers: stated.filter((value) => value === true).length,
  };
}
