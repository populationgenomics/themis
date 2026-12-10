import { expect, test } from "bun:test";
import {
  create,
  fromJson,
  type JsonValue,
  type MessageShape,
  toBinary,
  toJson,
} from "@bufbuild/protobuf";
import { AnySchema, anyPack } from "@bufbuild/protobuf/wkt";
import { createValidator } from "@bufbuild/protovalidate";
import {
  CandidateDiagnoses_Outcome,
  CandidateDiagnosesSchema,
} from "@/models/widgets";
import { AssetError, readAny, readPayload, writePayload } from "./asset";
import file from "./candidate-diagnoses-cases.test-support.json";

// The rules on the candidate diagnoses of a family's case, as protovalidate's TypeScript runtime
// reads them. The guest validates the record in Python
// (themis/widgets/tests/test_candidate_diagnoses.py), and both suites read the same cases, so the
// two runtimes are shown to accept and refuse the same records.
// themis/widgets/tests/case_files.py writes the case file.

type Payload = MessageShape<typeof CandidateDiagnosesSchema>;

const validator = createValidator();

function record(stated: unknown): Payload {
  return fromJson(CandidateDiagnosesSchema, stated as JsonValue);
}

/** `payload` as the bytes of an asset, written without its rules being checked. */
function unchecked(payload: Payload): Uint8Array {
  return toBinary(AnySchema, anyPack(CandidateDiagnosesSchema, payload));
}

/** The ids of the rules an asset refusal names, sorted: each violation ends in its rule's id. */
function refusedRules(act: () => unknown): string[] {
  try {
    act();
  } catch (error) {
    if (!(error instanceof AssetError)) throw error;
    const [, violations] = error.message.split(" payload fails its rules: ");
    if (violations === undefined) throw error;
    return violations
      .split("; ")
      .map((violation) => {
        const id = / \[([^\]\s]+)\]$/.exec(violation);
        if (id === null) throw new Error(`no rule id in ${violation}`);
        return id[1];
      })
      .sort();
  }
  return [];
}

for (const each of file.cases) {
  test(`${each.name} breaks exactly the rules its case names`, () => {
    const result = validator.validate(
      CandidateDiagnosesSchema,
      record(each.record),
    );
    if (result.kind === "error") throw result.error;
    const violated =
      result.kind === "invalid"
        ? result.violations.map((violation) => violation.ruleId).sort()
        : [];
    expect(violated).toEqual(each.rules);
  });

  test(`${each.name} is refused by the same rules on write and on read`, () => {
    const payload = record(each.record);
    expect(
      refusedRules(() => writePayload(CandidateDiagnosesSchema, payload)),
    ).toEqual(each.rules);
    expect(
      refusedRules(() =>
        readPayload(readAny(unchecked(payload)), CandidateDiagnosesSchema),
      ),
    ).toEqual(each.rules);
    if (each.rules.length === 0) {
      const written = writePayload(CandidateDiagnosesSchema, payload);
      expect(readPayload(readAny(written), CandidateDiagnosesSchema)).toEqual(
        payload,
      );
    }
  });
}

test("a record's JSON form keeps the field names and leaves unset fields out", () => {
  const stated = record(file.json_form);
  expect(
    toJson(CandidateDiagnosesSchema, stated, { useProtoFieldName: true }),
  ).toEqual(file.json_form as unknown as JsonValue);
});

test("an empty list is the asset the guest writes for one", () => {
  const empty = create(CandidateDiagnosesSchema, {
    outcome: CandidateDiagnoses_Outcome.NO_STRONG_CANDIDATE,
  });
  const written = Uint8Array.from(Buffer.from(file.empty_asset, "base64"));
  expect(writePayload(CandidateDiagnosesSchema, empty)).toEqual(written);
  expect(readPayload(readAny(written), CandidateDiagnosesSchema)).toEqual(
    empty,
  );
});

/** `count` variants on consecutive bases, each as a member carries it. */
function variants(count: number): JsonValue[] {
  return Array.from({ length: count }, (_, place) => ({
    id: `v${place}`,
    chrom: "chr7",
    pos: 2000300 + place,
    ref: "C",
    alt: "T",
    zygosity: "ZYGOSITY_HETEROZYGOUS",
    origin: "ORIGIN_MATERNAL",
  }));
}

/** A list of one entry, with a diagnosis for each of `ofDiagnoses`. */
function entryOf(...ofDiagnoses: JsonValue[][]): Payload {
  return record({
    ranked: [
      {
        id: "e1",
        diagnoses: ofDiagnoses.map((each, number) => ({
          id: `d${number}`,
          variants: each,
          phase: "PHASE_CIS",
          disease: "Example syndrome, type 1",
          inheritance: "INHERITANCE_AUTOSOMAL_DOMINANT",
        })),
      },
    ],
  });
}

// The variants of a diagnosis have no `max_items`, so the two tests below state a size in its
// place: 1,000 variants in each of an entry's three diagnoses. This validator gives a rule no
// budget, and a rule that it cannot evaluate at that size runs into the test's timeout: one that
// reads a list that `map` built from its start for every `in` takes a time that grows with the
// square of the list's length.
// themis/widgets/tests/test_candidate_diagnoses.py holds the guest's validator, which gives each
// rule a budget of steps, to the same two records.

test("an entry of three diagnoses of 1000 variants that differ in the last one alone is an asset", () => {
  const shared = variants(999);
  const last = variants(1002).slice(999);
  const payload = entryOf(
    [...shared, last[0]],
    [...shared, last[1]],
    [...shared, last[2]],
  );
  const written = writePayload(CandidateDiagnosesSchema, payload);
  expect(readPayload(readAny(written), CandidateDiagnosesSchema)).toEqual(
    payload,
  );
});

test("an entry with two diagnoses of the same 1000 variants in another order is refused by its rule", () => {
  const same = variants(1000);
  const otherLast = variants(1001)[1000];
  const payload = entryOf(
    [...same.slice(0, 999), otherLast],
    same,
    [...same].reverse(),
  );
  expect(
    refusedRules(() => writePayload(CandidateDiagnosesSchema, payload)),
  ).toEqual(["entry.diagnoses.distinct_variants"]);
});
