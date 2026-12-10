import { barSpan, type PedigreeLayout } from "./pedigree-layout";

/** What is wrong with a layout as a drawing, in words; empty for one that draws cleanly. A layout
 *  that does not start at the left edge, or is as wide as the family has members or wider, leaves
 *  its box empty or mostly so. Two symbols of a row less than one spacing apart overlap, partners
 *  with a member between them have a line through that member, a child anywhere but one row below
 *  their parents has a line through a row, and two bars under one row that share a stretch cannot
 *  be told apart. */
export function layoutFaults(layout: PedigreeLayout): string[] {
  const found: string[] = [];
  const xs = layout.members.map((placed) => placed.x);
  if (Math.min(...xs) !== 0) found.push(`starts at ${Math.min(...xs)}`);
  if (layout.width !== Math.max(...xs)) {
    found.push(`states a width of ${layout.width} for ${Math.max(...xs)}`);
  }
  if (layout.width >= layout.members.length) {
    found.push(`is ${layout.width} wide for ${layout.members.length} members`);
  }
  for (const [at, a] of layout.members.entries()) {
    for (const b of layout.members.slice(at + 1)) {
      if (a.generation === b.generation && Math.abs(a.x - b.x) < 1) {
        found.push(
          `${a.member.participantId} and ${b.member.participantId} overlap`,
        );
      }
    }
  }
  for (const union of layout.unions) {
    const [first, second] = union.parents;
    for (const child of union.children) {
      if (child.generation !== first.generation + 1) {
        found.push(`${child.member.participantId} is not one row below`);
      }
    }
    if (second === undefined) continue;
    const between = layout.members.filter(
      (other) =>
        other.generation === first.generation &&
        other.x > first.x &&
        other.x < second.x,
    );
    if (second.generation !== first.generation || between.length > 0) {
      found.push(
        `${first.member.participantId} and ${second.member.participantId} are apart`,
      );
    }
  }
  for (const [at, union] of layout.unions.entries()) {
    for (const other of layout.unions.slice(at + 1)) {
      if (other.parents[0].generation !== union.parents[0].generation) continue;
      const a = barSpan(union);
      const b = barSpan(other);
      if (a.from <= b.to && b.from <= a.to) found.push("two bars overlap");
    }
  }
  return found;
}
