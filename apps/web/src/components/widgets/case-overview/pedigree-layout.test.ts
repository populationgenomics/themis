import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { type Member, MemberSchema, Sex } from "@/models/sample-metadata";
import { layoutPedigree } from "./pedigree-layout";
import { layoutFaults } from "./pedigree-layout.test-support";

// Where the pedigree puts each member, and which families it declines to draw. The fixture
// registry's larger families are laid out in its own test.

function member(
  participantId: string,
  sex: Sex,
  parents: { father?: string; mother?: string } = {},
): Member {
  return create(MemberSchema, {
    participantId,
    sex,
    fatherParticipantId: parents.father,
    motherParticipantId: parents.mother,
  });
}

/** Where each member stands, as `[generation, x]` by participant id. */
function places(members: Member[]): Record<string, [number, number]> | null {
  const layout = layoutPedigree(members);
  if (layout === null) return null;
  return Object.fromEntries(
    layout.members.map((placed) => [
      placed.member.participantId,
      [placed.generation, placed.x],
    ]),
  );
}

describe("the pedigree of a small family", () => {
  test("puts one member alone", () => {
    expect(places([member("a", Sex.FEMALE)])).toEqual({ a: [0, 0] });
  });

  test("puts a child under the middle of their parents, the father on the left", () => {
    expect(
      places([
        member("child", Sex.MALE, { father: "father", mother: "mother" }),
        member("mother", Sex.FEMALE),
        member("father", Sex.MALE),
      ]),
    ).toEqual({ father: [0, 0], mother: [0, 1], child: [1, 0.5] });
  });

  test("puts two children side by side under their parents", () => {
    expect(
      places([
        member("first", Sex.MALE, { father: "father", mother: "mother" }),
        member("mother", Sex.FEMALE),
        member("father", Sex.MALE),
        member("second", Sex.FEMALE, { father: "father", mother: "mother" }),
      ]),
    ).toEqual({
      father: [0, 0],
      mother: [0, 1],
      first: [1, 0],
      second: [1, 1],
    });
  });

  test("puts the child of one recorded parent straight under that parent", () => {
    expect(
      places([
        member("child", Sex.FEMALE, { mother: "mother" }),
        member("mother", Sex.FEMALE),
      ]),
    ).toEqual({ mother: [0, 0], child: [1, 0] });
  });

  test("moves parents over the middle of three children", () => {
    expect(
      places([
        member("father", Sex.MALE),
        member("mother", Sex.FEMALE),
        member("a", Sex.MALE, { father: "father", mother: "mother" }),
        member("b", Sex.MALE, { father: "father", mother: "mother" }),
        member("c", Sex.MALE, { father: "father", mother: "mother" }),
      ]),
    ).toEqual({
      father: [0, 0.5],
      mother: [0, 1.5],
      a: [1, 0],
      b: [1, 1],
      c: [1, 2],
    });
  });

  test("keeps members whom the record links to nobody in the first row", () => {
    expect(places([member("a", Sex.MALE), member("b", Sex.MALE)])).toEqual({
      a: [0, 0],
      b: [0, 1],
    });
  });
});

describe("the pedigree of several generations", () => {
  const BOTH_SIDES = [
    member("child", Sex.FEMALE, { father: "father", mother: "mother" }),
    member("mother", Sex.FEMALE, { father: "mgf", mother: "mgm" }),
    member("father", Sex.MALE, { father: "pgf", mother: "pgm" }),
    member("mgm", Sex.FEMALE),
    member("pgf", Sex.MALE),
    member("mgf", Sex.MALE),
    member("pgm", Sex.FEMALE),
    member("aunt", Sex.FEMALE, { father: "mgf", mother: "mgm" }),
  ];

  test("brings the parents side by side, each at the end of their own sibship", () => {
    const row = (generation: number): string[] =>
      (layoutPedigree(BOTH_SIDES)?.members ?? [])
        .filter((placed) => placed.generation === generation)
        .sort((a, b) => a.x - b.x)
        .map((placed) => placed.member.participantId);
    expect(row(0)).toEqual(["mgf", "mgm", "pgf", "pgm"]);
    expect(row(1)).toEqual(["aunt", "mother", "father"]);
    expect(row(2)).toEqual(["child"]);
  });

  test("draws both grandparent couples without a fault", () => {
    const layout = layoutPedigree(BOTH_SIDES);
    if (layout === null) throw new Error("no layout");
    expect(layoutFaults(layout)).toEqual([]);
  });

  test("puts a partner with no parents in the family in their partner's generation", () => {
    expect(
      places([
        member("grandfather", Sex.MALE),
        member("grandmother", Sex.FEMALE),
        member("son", Sex.MALE, {
          father: "grandfather",
          mother: "grandmother",
        }),
        member("wife", Sex.FEMALE),
        member("grandchild", Sex.MALE, { father: "son", mother: "wife" }),
      ]),
    ).toEqual({
      grandfather: [0, 0],
      grandmother: [0, 1],
      son: [1, 0.5],
      wife: [1, 1.5],
      grandchild: [2, 1],
    });
  });
});

describe("a family whose sibships cannot all hang under the middle of their parents", () => {
  // The father is the one parent of one sibship and half of the couple of the other, so one wants
  // him above its own middle and the other wants the couple there.
  const HALF_SIBLINGS = [
    member("father", Sex.MALE),
    member("mother", Sex.FEMALE),
    member("both", Sex.FEMALE, { father: "father", mother: "mother" }),
    member("half", Sex.MALE, { father: "father" }),
  ];

  test("is drawn from the left edge with each row one spacing apart", () => {
    expect(places(HALF_SIBLINGS)).toEqual({
      father: [0, 0],
      mother: [0, 1],
      half: [1, 0],
      both: [1, 1],
    });
  });

  test("is drawn without a fault", () => {
    const layout = layoutPedigree(HALF_SIBLINGS);
    if (layout === null) throw new Error("no layout");
    expect(layoutFaults(layout)).toEqual([]);
  });
});

/** A stream of integers below `bound`, the same for the same `seed`. */
function numbers(seed: number): (bound: number) => number {
  let state = seed >>> 0;
  return (bound) => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return (state >>> 8) % bound;
  };
}

/** A family of three generations made from `seed`: one to three founding couples, whose children
 *  are recorded with both parents or with one, some of whom have a partner from outside the family
 *  or from another couple's children, and children of their own. */
function generatedFamily(seed: number): Member[] {
  const next = numbers(seed);
  const members: Member[] = [];
  const add = (
    sex: Sex,
    parents: { father?: string; mother?: string } = {},
  ): string => {
    const id = `m${members.length}`;
    members.push(member(id, sex, parents));
    return id;
  };
  /** The parents a child of the couple is recorded with: both, or one of them. */
  const recorded = (couple: { father: string; mother: string }) =>
    [
      couple,
      couple,
      couple,
      { father: couple.father },
      { mother: couple.mother },
    ][next(5)];
  const sexOf = (): Sex => [Sex.MALE, Sex.FEMALE, Sex.UNKNOWN][next(3)];
  const founders = Array.from({ length: 1 + next(3) }, () => ({
    father: add(Sex.MALE),
    mother: add(Sex.FEMALE),
  }));
  const second = founders.flatMap((couple) =>
    Array.from({ length: next(4) }, () => {
      const sex = sexOf();
      return { id: add(sex, recorded(couple)), sex };
    }),
  );
  const single = second.filter(({ sex }) => sex !== Sex.UNKNOWN);
  const couples: { father: string; mother: string }[] = [];
  const taken = new Set<string>();
  for (const { id, sex } of single) {
    if (taken.has(id) || next(2) === 0) continue;
    // A partner from the family's own second generation, where one of the other sex is free, or
    // one from outside it.
    const other = single.find(
      (candidate) =>
        candidate.sex !== sex && !taken.has(candidate.id) && next(3) === 0,
    );
    const partner = other?.id ?? add(sex === Sex.MALE ? Sex.FEMALE : Sex.MALE);
    taken.add(id);
    taken.add(partner);
    couples.push(
      sex === Sex.MALE
        ? { father: id, mother: partner }
        : { father: partner, mother: id },
    );
  }
  for (const couple of couples) {
    for (let k = next(4); k > 0; k--) add(sexOf(), recorded(couple));
  }
  return members;
}

describe("the pedigree of any family", () => {
  const SEEDS = Array.from({ length: 400 }, (_, seed) => seed + 1);

  test("is either not drawn, or starts at the left edge, is narrower than the family has members, and has no line or symbol over another", () => {
    const faulty = SEEDS.flatMap((seed) => {
      const layout = layoutPedigree(generatedFamily(seed));
      const faults = layout === null ? [] : layoutFaults(layout);
      return faults.length === 0 ? [] : [{ seed, faults }];
    });
    expect(faulty).toEqual([]);
  });

  test("is drawn for most families of three generations", () => {
    const drawn = SEEDS.filter(
      (seed) => layoutPedigree(generatedFamily(seed)) !== null,
    );
    expect(drawn.length).toBeGreaterThan(SEEDS.length / 2);
  });
});

describe("a family the pedigree does not draw", () => {
  test("is one with no member", () => {
    expect(layoutPedigree([])).toBeNull();
  });

  test("is one whose record makes a member their own ancestor", () => {
    expect(
      layoutPedigree([
        member("a", Sex.MALE, { father: "b" }),
        member("b", Sex.MALE, { father: "a" }),
      ]),
    ).toBeNull();
  });

  test("is one with a member who has children by three partners", () => {
    expect(
      layoutPedigree([
        member("father", Sex.MALE),
        member("m1", Sex.FEMALE),
        member("m2", Sex.FEMALE),
        member("m3", Sex.FEMALE),
        member("c1", Sex.MALE, { father: "father", mother: "m1" }),
        member("c2", Sex.MALE, { father: "father", mother: "m2" }),
        member("c3", Sex.MALE, { father: "father", mother: "m3" }),
      ]),
    ).toBeNull();
  });

  test("is one whose partners no ordering of the rows brings side by side", () => {
    // The middle couple's two children marry into the couples on either side of it, which stand
    // in the first row in the record's order: the middle couple first.
    expect(
      layoutPedigree([
        member("b-father", Sex.MALE),
        member("b-mother", Sex.FEMALE),
        member("a-father", Sex.MALE),
        member("a-mother", Sex.FEMALE),
        member("c-father", Sex.MALE),
        member("c-mother", Sex.FEMALE),
        member("b1", Sex.MALE, { father: "b-father", mother: "b-mother" }),
        member("b2", Sex.MALE, { father: "b-father", mother: "b-mother" }),
        member("a1", Sex.FEMALE, { father: "a-father", mother: "a-mother" }),
        member("c1", Sex.FEMALE, { father: "c-father", mother: "c-mother" }),
        member("x", Sex.MALE, { father: "b1", mother: "a1" }),
        member("y", Sex.MALE, { father: "b2", mother: "c1" }),
      ]),
    ).toBeNull();
  });
});
