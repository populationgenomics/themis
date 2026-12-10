import { describe, expect, test } from "bun:test";
import { create, fromBinary, toBinary } from "@bufbuild/protobuf";
import { BinaryWriter, WireType } from "@bufbuild/protobuf/wire";
import { AnySchema, anyPack } from "@bufbuild/protobuf/wkt";
import {
  CandidateDiagnosesSchema,
  Checklist_ItemSchema,
  ChecklistSchema,
  CandidateDiagnoses_CandidateDiagnosis_Inheritance as Inheritance,
  CandidateDiagnoses_Variant_Origin as Origin,
  Svcv4ClassificationSchema,
  CandidateDiagnoses_Verdict as Verdict,
  CandidateDiagnoses_Variant_Zygosity as Zygosity,
} from "@/models/widgets";
import { fbn1Classification } from "@/widgets/svcv4-classification-fixture";
import { writePayload } from "./asset";
import {
  addressName,
  type GuardAddress,
  judgementIn,
  judgementInAsset,
  setGuardFile,
} from "./guard-operation";

// A user's judgement applied to the bytes of a real asset: the guard its address names changes,
// nothing else does, and fields this build does not know survive the decode and the encode, at
// every level they appear. An address reaches a guard of the root, of a singular message, and of
// an element of a keyed list, and a guard holds a tick, a user's text or the member of an enum a
// user chose.

const PATH = "assets/checklist.binpb";
const TYPE_URL = "type.googleapis.com/themis.widgets.models.Checklist";
/** Field numbers no build of the schema declares, standing in for a newer agent SDK's. */
const NEWER_PAYLOAD_FIELD = 15;
const NEWER_ITEM_FIELD = 9;
const ITEMS = ChecklistSchema.field.items.number;
const ITEM = Checklist_ItemSchema.field;

/** An item as a newer schema would write it: the known fields, plus one this build does not know. */
function newerItem(id: string, label: string, checked: boolean): Uint8Array {
  const writer = new BinaryWriter();
  if (checked) writer.tag(ITEM.checked.number, WireType.Varint).bool(true);
  return writer
    .tag(ITEM.id.number, WireType.LengthDelimited)
    .string(id)
    .tag(ITEM.label.number, WireType.LengthDelimited)
    .string(label)
    .tag(NEWER_ITEM_FIELD, WireType.LengthDelimited)
    .string("kept")
    .finish();
}

function newerAsset(): Uint8Array {
  const payload = new BinaryWriter()
    .tag(ITEMS, WireType.LengthDelimited)
    .bytes(newerItem("ps3", "Functional studies reviewed", false))
    .tag(ITEMS, WireType.LengthDelimited)
    .bytes(newerItem("pm2", "Absent from controls", true))
    .tag(NEWER_PAYLOAD_FIELD, WireType.Varint)
    .int32(42)
    .finish();
  return toBinary(
    AnySchema,
    create(AnySchema, { typeUrl: TYPE_URL, value: payload }),
  );
}

function apply(
  tick: { path: string; itemId: string; checked: boolean },
  asset: Uint8Array,
  mode = "100644",
) {
  return setGuardFile(asset, mode, {
    path: tick.path,
    address: {
      steps: [{ field: "items", key: tick.itemId }],
      guard: "checked",
    },
    value: tick.checked,
  });
}

function unknownFieldNumbers(message: {
  $unknown?: { no: number }[];
}): number[] {
  return (message.$unknown ?? []).map((field) => field.no);
}

describe("ticking a checklist item", () => {
  test("sets that item and keeps every field the build does not know", () => {
    const edit = apply(
      { path: PATH, itemId: "ps3", checked: true },
      newerAsset(),
    );
    if (edit === undefined) throw new Error("the tick wrote nothing");
    expect(edit.files.map((file) => file.path)).toEqual([PATH]);
    const wrapped = fromBinary(AnySchema, edit.files[0].bytes);
    expect(wrapped.typeUrl).toBe(TYPE_URL);
    const checklist = fromBinary(ChecklistSchema, wrapped.value);
    expect(checklist.items.map((item) => [item.id, item.checked])).toEqual([
      ["ps3", true],
      ["pm2", true],
    ]);
    expect(unknownFieldNumbers(checklist)).toEqual([NEWER_PAYLOAD_FIELD]);
    for (const item of checklist.items) {
      expect(unknownFieldNumbers(item)).toEqual([NEWER_ITEM_FIELD]);
    }
  });

  test("publishes nothing when the item already has the state", () => {
    expect(
      apply({ path: PATH, itemId: "pm2", checked: true }, newerAsset()),
    ).toBeUndefined();
  });

  test("fails, never guesses, when the item is not in the asset", () => {
    expect(() =>
      apply({ path: PATH, itemId: "bs1", checked: true }, newerAsset()),
    ).toThrow("has no items[bs1].checked");
  });

  test("fails, never guesses, when two items share the id", () => {
    const shared = toBinary(
      AnySchema,
      anyPack(
        ChecklistSchema,
        create(ChecklistSchema, {
          items: [
            { id: "ps3", label: "one" },
            { id: "ps3", label: "two" },
          ],
        }),
      ),
    );
    expect(() =>
      apply({ path: PATH, itemId: "ps3", checked: true }, shared),
    ).toThrow("2 elements of items share the key ps3");
  });

  test("fails when the asset is no valid checklist, or its path none an asset may be at", () => {
    const emptied = toBinary(
      AnySchema,
      anyPack(ChecklistSchema, create(ChecklistSchema, {})),
    );
    expect(() =>
      apply({ path: PATH, itemId: "ps3", checked: true }, emptied),
    ).toThrow("fails its rules");
    expect(() =>
      apply(
        { path: "../outside.binpb", itemId: "ps3", checked: true },
        newerAsset(),
      ),
    ).toThrow("segment");
  });

  test("fails on a tree entry that is not a regular file, whatever its bytes", () => {
    expect(() =>
      apply(
        { path: PATH, itemId: "ps3", checked: true },
        newerAsset(),
        "120000",
      ),
    ).toThrow("mode 120000");
  });
});

describe("a judgement on an SVCv4 classification", () => {
  const CLASSIFICATION = "assets/svcv4.binpb";
  const drawn = writePayload(Svcv4ClassificationSchema, fbn1Classification());

  function judge(address: GuardAddress, value: boolean | string) {
    const edit = setGuardFile(drawn, "100644", {
      path: CLASSIFICATION,
      address,
      value,
    });
    if (edit === undefined) throw new Error("the judgement wrote nothing");
    return {
      message: edit.message,
      payload: fromBinary(
        Svcv4ClassificationSchema,
        fromBinary(AnySchema, edit.files[0].bytes).value,
      ),
    };
  }

  test("ticks the whole record, the routing, or one code, and nothing beside it", () => {
    const root = judge({ steps: [], guard: "reviewed" }, true);
    expect(root.payload.reviewed).toBe(true);
    expect(root.payload.routing?.reviewed).toBe(false);
    expect(root.message).toBe(`Tick reviewed in ${CLASSIFICATION}`);

    const routing = judge(
      { steps: [{ field: "routing" }], guard: "reviewed" },
      true,
    );
    expect(routing.payload.routing?.reviewed).toBe(true);
    expect(routing.payload.reviewed).toBe(false);

    const code = judge(
      { steps: [{ field: "codes", key: "CLN_DNV" }], guard: "reviewed" },
      true,
    );
    expect(
      code.payload.codes
        .filter((each) => each.reviewed)
        .map((each) => each.code),
    ).toEqual(["CLN_DNV"]);
  });

  test("writes a note, and clearing one is a change of its own", () => {
    const address: GuardAddress = {
      steps: [{ field: "codes", key: "CLN_DNV" }],
      guard: "note",
    };
    const noted = judge(address, "The clinic letter confirms parentage.");
    const code = noted.payload.codes.find((each) => each.code === "CLN_DNV");
    expect(code?.note).toBe("The clinic letter confirms parentage.");
    expect(code?.reviewed).toBe(false);
    expect(noted.message).toBe(
      `Write codes[CLN_DNV].note in ${CLASSIFICATION}`,
    );
    const again = writePayload(Svcv4ClassificationSchema, noted.payload);
    expect(
      setGuardFile(again, "100644", {
        path: CLASSIFICATION,
        address,
        value: "",
      })?.message,
    ).toBe(`Clear codes[CLN_DNV].note in ${CLASSIFICATION}`);
  });

  test("names each address as the state and the commit read it", () => {
    expect(addressName({ steps: [], guard: "note" })).toBe("note");
    expect(
      addressName({
        steps: [{ field: "codes", key: "POP_FRQ" }],
        guard: "reviewed",
      }),
    ).toBe("codes[POP_FRQ].reviewed");
  });

  test("fails, never guesses, on an address the schema has no guard at", () => {
    const refused: [GuardAddress, boolean | string, string][] = [
      [
        { steps: [], guard: "classification" },
        true,
        "no plain scalar or enum guard",
      ],
      [
        { steps: [{ field: "routing", key: "x" }], guard: "note" },
        "",
        "singular",
      ],
      [
        { steps: [{ field: "codes" }], guard: "note" },
        "",
        "names an element's key",
      ],
      [
        { steps: [{ field: "framework" }], guard: "note" },
        "",
        "no plain scalar or enum guard",
      ],
      [
        { steps: [{ field: "codes", key: "XYZ_ABC" }], guard: "note" },
        "",
        "has no codes[XYZ_ABC].note",
      ],
      [
        { steps: [], guard: "reviewed" },
        "yes",
        "holds a boolean, not a string",
      ],
      [{ steps: [], guard: "note" }, true, "holds a string, not a boolean"],
    ];
    for (const [address, value, reason] of refused) {
      expect(() =>
        setGuardFile(drawn, "100644", {
          path: CLASSIFICATION,
          address,
          value,
        }),
      ).toThrow(reason);
    }
  });
});

describe("a verdict on an entry of a list of candidate diagnoses", () => {
  const CANDIDATES = "assets/candidates.binpb";
  const VERDICT: GuardAddress = {
    steps: [{ field: "ranked", key: "e2" }],
    guard: "verdict",
  };

  /** A list of two entries with the ids `ids`, the second with the verdict `second`. */
  function drawn(
    second = Verdict.UNSPECIFIED,
    ids: [string, string] = ["e1", "e2"],
  ): Uint8Array {
    const entry = (id: string, pos: number, verdict: Verdict) => ({
      id,
      verdict,
      diagnoses: [
        {
          id: "d1",
          disease: "Example syndrome",
          inheritance: Inheritance.AUTOSOMAL_DOMINANT,
          variants: [
            {
              id: "v1",
              chrom: "chr11",
              pos,
              ref: "C",
              alt: "T",
              zygosity: Zygosity.HETEROZYGOUS,
              origin: Origin.DE_NOVO,
            },
          ],
        },
      ],
    });
    return writePayload(
      CandidateDiagnosesSchema,
      create(CandidateDiagnosesSchema, {
        ranked: [
          entry(ids[0], 3_000_400, Verdict.UNSPECIFIED),
          entry(ids[1], 3_000_900, second),
        ],
      }),
    );
  }

  function verdicts(bytes: Uint8Array): Verdict[] {
    return fromBinary(
      CandidateDiagnosesSchema,
      fromBinary(AnySchema, bytes).value,
    ).ranked.map((entry) => entry.verdict);
  }

  test("sets the member chosen on that entry alone, and names it in the commit", () => {
    const edit = setGuardFile(drawn(), "100644", {
      path: CANDIDATES,
      address: VERDICT,
      value: Verdict.FOLLOW_UP,
    });
    if (edit === undefined) throw new Error("the verdict wrote nothing");
    expect(verdicts(edit.files[0].bytes)).toEqual([
      Verdict.UNSPECIFIED,
      Verdict.FOLLOW_UP,
    ]);
    expect(edit.message).toBe(
      `Set ranked[e2].verdict to VERDICT_FOLLOW_UP in ${CANDIDATES}`,
    );
  });

  test("is cleared by the member for no choice, as a change of its own", () => {
    const edit = setGuardFile(drawn(Verdict.NOT_VIABLE), "100644", {
      path: CANDIDATES,
      address: VERDICT,
      value: Verdict.UNSPECIFIED,
    });
    if (edit === undefined) throw new Error("the clearing wrote nothing");
    expect(verdicts(edit.files[0].bytes)).toEqual([
      Verdict.UNSPECIFIED,
      Verdict.UNSPECIFIED,
    ]);
    expect(edit.message).toBe(`Clear ranked[e2].verdict in ${CANDIDATES}`);
  });

  test("publishes nothing when the entry already has it", () => {
    expect(
      setGuardFile(drawn(Verdict.VIABLE), "100644", {
        path: CANDIDATES,
        address: VERDICT,
        value: Verdict.VIABLE,
      }),
    ).toBeUndefined();
  });

  test("fails, never guesses, on an entry whose id another entry has too", () => {
    expect(() =>
      setGuardFile(drawn(Verdict.UNSPECIFIED, ["e2", "e2"]), "100644", {
        path: CANDIDATES,
        address: VERDICT,
        value: Verdict.VIABLE,
      }),
    ).toThrow("ranked[e2].verdict: 2 elements of ranked share the key e2");
  });

  test("is read from the asset as the number of the member it holds", () => {
    expect(judgementInAsset(drawn(Verdict.VIABLE), VERDICT)?.value).toBe(
      Verdict.VIABLE,
    );
  });

  test.each([
    [7, "has none numbered 7"],
    [true, "holds a number, not a boolean"],
    ["viable", "holds a number, not a string"],
  ])(
    "fails for the value %p, which names no member of its enum",
    (value, reason) => {
      expect(() =>
        setGuardFile(drawn(), "100644", {
          path: CANDIDATES,
          address: VERDICT,
          value,
        }),
      ).toThrow(reason);
    },
  );

  test("fails for a number on a guard that is a tick", () => {
    expect(() =>
      setGuardFile(drawn(), "100644", {
        path: CANDIDATES,
        address: {
          steps: [
            { field: "ranked", key: "e2" },
            { field: "diagnoses", key: "d1" },
            { field: "variants", key: "v1" },
          ],
          guard: "reads_checked",
        },
        value: 1,
      }),
    ).toThrow("holds a boolean, not a number");
  });
});

describe("a judgement on an absent element or invalid asset", () => {
  test("judgementIn finds no guard in an unset singular message", () => {
    const payload = fbn1Classification();
    payload.routing = undefined;
    expect(
      judgementIn(Svcv4ClassificationSchema, payload, {
        steps: [{ field: "routing" }],
        guard: "note",
      }),
    ).toBeUndefined();
  });

  test("judgementInAsset finds no guard when a keyed element is absent from a valid asset", () => {
    const bytes = writePayload(Svcv4ClassificationSchema, fbn1Classification());
    expect(
      judgementInAsset(bytes, {
        steps: [{ field: "codes", key: "XYZ_ABC" }],
        guard: "note",
      }),
    ).toBeUndefined();
  });

  test("judgementInAsset returns undefined when asset bytes fail payload validation", () => {
    const payload = fbn1Classification();
    payload.routing = undefined;
    const invalidBytes = toBinary(
      AnySchema,
      anyPack(Svcv4ClassificationSchema, payload),
    );
    expect(
      judgementInAsset(invalidBytes, { steps: [], guard: "reviewed" }),
    ).toBeUndefined();
  });
});
