import { type Member, Sex } from "@/models/sample-metadata";

// Where each member of a family stands in a drawn pedigree, as a pure function of the registry's
// record: a row for each generation, partners side by side, a sibship under its parents. The
// layout handles what it can draw without one line or symbol lying over another, and answers null
// for a family it cannot, which the widget then describes in its member table alone.

/** A member's place: the row of their generation, counted from the oldest, and how far along it
 *  they stand, in symbol spacings from the left edge. */
export interface PlacedMember {
  member: Member;
  generation: number;
  x: number;
}

/** The recorded parents of a sibship, one or two of them, and their children. */
export interface Union {
  parents: PlacedMember[];
  children: PlacedMember[];
}

export interface PedigreeLayout {
  members: PlacedMember[];
  unions: Union[];
  generations: number;
  /** The width of the widest row, in symbol spacings: the largest `x`. */
  width: number;
}

interface Sibship {
  key: string;
  parents: string[];
  children: string[];
}

// The centring has settled when a sweep moves nothing by more than this, and is given up after
// this many sweeps.
const SETTLED = 0.01;
const SWEEPS = 60;

/** The family's pedigree, or null where it cannot be drawn in rows without a crossing: a member
 *  recorded as their own ancestor, a member with children by more than two partners, partners
 *  whose places no ordering of the rows brings side by side, or sibships whose lines would lie
 *  over each other. A layout starts at 0 and is narrower than the family has members. */
export function layoutPedigree(
  members: readonly Member[],
): PedigreeLayout | null {
  if (members.length === 0) return null;
  const byId = new Map(members.map((member) => [member.participantId, member]));
  const parentsOf = (member: Member): string[] =>
    [member.fatherParticipantId, member.motherParticipantId].filter(
      (id): id is string => id !== undefined && byId.has(id),
    );

  const sibships = new Map<string, Sibship>();
  for (const member of members) {
    const parents = parentsOf(member);
    if (parents.length === 0) continue;
    const key = parents.join("|");
    const sibship = sibships.get(key) ?? { key, parents, children: [] };
    sibship.children.push(member.participantId);
    sibships.set(key, sibship);
  }
  const sibshipOf = new Map<string, Sibship>();
  const partners = new Map<string, string[]>();
  for (const sibship of sibships.values()) {
    for (const child of sibship.children) sibshipOf.set(child, sibship);
    if (sibship.parents.length !== 2) continue;
    const [a, b] = sibship.parents;
    partners.set(a, [...(partners.get(a) ?? []), b]);
    partners.set(b, [...(partners.get(b) ?? []), a]);
  }
  for (const held of partners.values()) if (held.length > 2) return null;

  const generation = generations(members, parentsOf, sibships);
  if (generation === null) return null;

  const rows = orderRows(members, generation, sibshipOf, partners, byId);

  /** The layout that stands each member at `x`, moved so that the leftmost stands at 0. */
  const layoutAt = (x: ReadonlyMap<string, number>): PedigreeLayout => {
    const least = Math.min(...x.values());
    const placed = new Map<string, PlacedMember>(
      members.map((member) => [
        member.participantId,
        {
          member,
          generation: generation.get(member.participantId) ?? 0,
          x: (x.get(member.participantId) ?? 0) - least,
        },
      ]),
    );
    const at = (id: string): PlacedMember => {
      const found = placed.get(id);
      if (found === undefined) throw new Error(`no place for member ${id}`);
      return found;
    };
    return {
      members: [...placed.values()],
      unions: [...sibships.values()].map((sibship) => ({
        parents: sibship.parents.map(at).sort((a, b) => a.x - b.x),
        children: sibship.children.map(at).sort((a, b) => a.x - b.x),
      })),
      generations: rows.length,
      width: Math.max(...[...placed.values()].map((member) => member.x)),
    };
  };

  // The centred placement where it settles, and otherwise each row packed from the left, which
  // centres nothing and always stands. Either is drawn only if no line of it lies over another.
  for (const x of [centred(rows, sibships, sibshipOf), packed(rows)]) {
    if (x === null) continue;
    const layout = layoutAt(x);
    if (layout.width < members.length && drawable(layout)) return layout;
  }
  return null;
}

/** Each row's members one spacing apart, from the left edge. */
function packed(rows: readonly string[][]): Map<string, number> {
  const x = new Map<string, number>();
  for (const row of rows) {
    row.forEach((id, at) => {
      x.set(id, at);
    });
  }
  return x;
}

/** Each member's generation: one below their parents', partners in the same one. Null where the
 *  record makes a member their own ancestor. */
function generations(
  members: readonly Member[],
  parentsOf: (member: Member) => string[],
  sibships: ReadonlyMap<string, Sibship>,
): Map<string, number> | null {
  const generation = new Map(members.map((m) => [m.participantId, 0]));
  const of = (id: string): number => generation.get(id) ?? 0;
  for (let round = 0; round <= members.length + 1; round++) {
    let changed = false;
    const raise = (id: string, to: number): void => {
      if (to > of(id)) {
        generation.set(id, to);
        changed = true;
      }
    };
    for (const member of members) {
      const parents = parentsOf(member);
      if (parents.length > 0) {
        raise(member.participantId, Math.max(...parents.map(of)) + 1);
      }
    }
    for (const { parents } of sibships.values()) {
      const lowest = Math.max(...parents.map(of));
      for (const parent of parents) raise(parent, lowest);
    }
    if (!changed) return generation;
  }
  return null;
}

/** The members of each generation in the order they stand in, left to right: a sibship under its
 *  parents, a child whose partner belongs to a sibship further along at that end of their own, and
 *  a partner who has no parents in the family beside the one they joined. */
function orderRows(
  members: readonly Member[],
  generation: ReadonlyMap<string, number>,
  sibshipOf: ReadonlyMap<string, Sibship>,
  partners: ReadonlyMap<string, string[]>,
  byId: ReadonlyMap<string, Member>,
): string[][] {
  const depth = Math.max(...generation.values()) + 1;
  const rows: string[][] = Array.from({ length: depth }, () => []);
  const index = new Map<string, number>();
  const partnersOf = (id: string): string[] => partners.get(id) ?? [];
  const maleFirst = (ids: string[]): string[] =>
    [...ids].sort(
      (a, b) =>
        Number(byId.get(b)?.sex === Sex.MALE) -
        Number(byId.get(a)?.sex === Sex.MALE),
    );

  for (let g = 0; g < depth; g++) {
    const inRow = members
      .map((member) => member.participantId)
      .filter((id) => generation.get(id) === g);
    // Where a member's sibship hangs from: the middle of its parents in the row above.
    const hangsAt = (id: string): number | null => {
      const sibship = sibshipOf.get(id);
      if (sibship === undefined) return null;
      const at = sibship.parents.map((parent) => index.get(parent) ?? 0);
      return at.reduce((sum, value) => sum + value, 0) / at.length;
    };
    const row: string[] = [];
    const emitted = new Set<string>();
    const emit = (id: string): void => {
      if (emitted.has(id)) return;
      emitted.add(id);
      row.push(id);
    };
    /** A member with their partners who have no sibship in the family: one on each side, and a
     *  single one on the side away from `pull`, where the member's other partner stands. */
    const emitWithJoined = (id: string, pull: number): void => {
      const joined = partnersOf(id).filter(
        (partner) => !sibshipOf.has(partner) && !emitted.has(partner),
      );
      const before =
        joined.length === 2 || (joined.length === 1 && pull > 0)
          ? joined.slice(0, 1)
          : [];
      for (const partner of before) emit(partner);
      emit(id);
      for (const partner of joined) emit(partner);
    };

    const descendants = inRow.filter((id) => sibshipOf.has(id));
    const sibshipKeys = [
      ...new Set(descendants.map((id) => sibshipOf.get(id)?.key ?? "")),
    ].sort((a, b) => {
      const first = (key: string): string =>
        descendants.find((id) => sibshipOf.get(id)?.key === key) ?? "";
      return (hangsAt(first(a)) ?? 0) - (hangsAt(first(b)) ?? 0);
    });
    for (const key of sibshipKeys) {
      const children = descendants.filter(
        (id) => sibshipOf.get(id)?.key === key,
      );
      const own = hangsAt(children[0]) ?? 0;
      // -1 for a child whose partner's sibship hangs to the left, 1 to the right, 0 otherwise.
      const pull = (id: string): number => {
        const sides = partnersOf(id)
          .map(hangsAt)
          .filter((at): at is number => at !== null && at !== own)
          .map((at) => Math.sign(at - own));
        return sides[0] ?? 0;
      };
      for (const child of [...children].sort((a, b) => pull(a) - pull(b))) {
        emitWithJoined(child, pull(child));
      }
    }
    // Members with no parents in the family whom no partner brought into the row: the founders,
    // each couple side by side with the man on the left, a founder with two partners between
    // them, and anyone the record links to nobody.
    for (const id of inRow) {
      if (emitted.has(id)) continue;
      const held = partnersOf(id);
      const group =
        held.length === 2 ? [held[0], id, held[1]] : maleFirst([id, ...held]);
      for (const each of group) emit(each);
    }
    row.forEach((id, at) => {
      index.set(id, at);
    });
    rows[g] = row;
  }
  return rows;
}

/** How far along its row each member stands, with a sibship centred under its parents and parents
 *  centred over their children: at least one spacing from the member before. Each sweep moves
 *  members to the right only. Null where the sweeps do not settle, which is a family whose
 *  centrings cannot all hold, such as a parent of two sibships that each want that parent above
 *  their own middle. */
function centred(
  rows: readonly string[][],
  sibships: ReadonlyMap<string, Sibship>,
  sibshipOf: ReadonlyMap<string, Sibship>,
): Map<string, number> | null {
  const x = packed(rows);
  const of = (id: string): number => x.get(id) ?? 0;
  const middle = (ids: readonly string[]): number =>
    (Math.min(...ids.map(of)) + Math.max(...ids.map(of))) / 2;
  const space = (row: readonly string[], from: number): boolean => {
    let moved = false;
    for (let at = Math.max(from, 1); at < row.length; at++) {
      const least = of(row[at - 1]) + 1;
      if (of(row[at]) < least) {
        x.set(row[at], least);
        moved = true;
      }
    }
    return moved;
  };

  for (let sweep = 0; sweep < SWEEPS; sweep++) {
    let moved = false;
    // Down: a sibship left of its parents moves right, as one block.
    for (const row of rows.slice(1)) {
      for (let at = 0; at < row.length; at++) {
        const sibship = sibshipOf.get(row[at]);
        if (sibship === undefined) continue;
        const last = Math.max(
          ...sibship.children.map((child) => row.indexOf(child)),
        );
        const shift = middle(sibship.parents) - middle(sibship.children);
        if (shift > SETTLED) {
          for (let k = at; k <= last; k++) x.set(row[k], of(row[k]) + shift);
          moved = true;
        }
        at = Math.max(at, last);
      }
      if (space(row, 1)) moved = true;
    }
    // Up: parents left of their children move right.
    for (const row of [...rows].reverse().slice(1)) {
      for (let at = 0; at < row.length; at++) {
        for (const sibship of sibships.values()) {
          const leftmost = [...sibship.parents].sort(
            (a, b) => of(a) - of(b),
          )[0];
          if (leftmost !== row[at]) continue;
          const shift = middle(sibship.children) - middle(sibship.parents);
          if (shift > SETTLED) {
            x.set(row[at], of(row[at]) + shift);
            space(row, at + 1);
            moved = true;
          }
        }
      }
    }
    if (!moved) return x;
  }
  return null;
}

/** The span of a sibship's bar: from its parents' middle to its outermost children. */
export function barSpan(union: Union): { from: number; to: number } {
  const middle =
    union.parents.reduce((sum, parent) => sum + parent.x, 0) /
    union.parents.length;
  const xs = [middle, ...union.children.map((child) => child.x)];
  return { from: Math.min(...xs), to: Math.max(...xs) };
}

/** Whether every line of the layout can be drawn without lying over a symbol or another line. */
function drawable(layout: PedigreeLayout): boolean {
  for (const union of layout.unions) {
    const [first, second] = union.parents;
    const row = first.generation;
    if (union.children.some((child) => child.generation !== row + 1)) {
      return false;
    }
    if (second === undefined) continue;
    if (second.generation !== row) return false;
    const between = layout.members.some(
      (other) =>
        other.generation === row && other.x > first.x && other.x < second.x,
    );
    if (between) return false;
  }
  // Two bars hung from one row may not share any stretch, or their sibships could not be told
  // apart.
  for (const [at, union] of layout.unions.entries()) {
    const span = barSpan(union);
    for (const other of layout.unions.slice(at + 1)) {
      if (other.parents[0].generation !== union.parents[0].generation) continue;
      const otherSpan = barSpan(other);
      if (span.from < otherSpan.to + 0.5 && otherSpan.from < span.to + 0.5) {
        return false;
      }
    }
  }
  return true;
}
