import { expect, test } from "bun:test";
import {
  fromJson,
  type JsonValue,
  type MessageShape,
  toBinary,
  toJson,
} from "@bufbuild/protobuf";
import { AnySchema, anyPack } from "@bufbuild/protobuf/wkt";
import { createValidator } from "@bufbuild/protovalidate";
import { CaseOverviewSchema } from "@/models/widgets";
import { AssetError, readAny, readPayload, writePayload } from "./asset";
import file from "./case-overview-cases.test-support.json";

// The rules on a case overview, as protovalidate's TypeScript runtime reads them. The guest
// validates the record in Python (themis/widgets/tests/test_case_overview.py), and both suites read
// the same cases, so the two runtimes are shown to accept and refuse the same records.
// themis/widgets/tests/case_files.py writes the case file.

type Payload = MessageShape<typeof CaseOverviewSchema>;

const validator = createValidator();

function record(stated: unknown): Payload {
  return fromJson(CaseOverviewSchema, stated as JsonValue);
}

/** `payload` as the bytes of an asset, written without its rules being checked. */
function unchecked(payload: Payload): Uint8Array {
  return toBinary(AnySchema, anyPack(CaseOverviewSchema, payload));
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
    const result = validator.validate(CaseOverviewSchema, record(each.record));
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
      refusedRules(() => writePayload(CaseOverviewSchema, payload)),
    ).toEqual(each.rules);
    expect(
      refusedRules(() =>
        readPayload(readAny(unchecked(payload)), CaseOverviewSchema),
      ),
    ).toEqual(each.rules);
    if (each.rules.length === 0) {
      const written = writePayload(CaseOverviewSchema, payload);
      expect(readPayload(readAny(written), CaseOverviewSchema)).toEqual(
        payload,
      );
    }
  });
}

test("a record's JSON form keeps the field names and leaves unset fields out", () => {
  const stated = record(file.json_form);
  expect(
    toJson(CaseOverviewSchema, stated, { useProtoFieldName: true }),
  ).toEqual(file.json_form as unknown as JsonValue);
});
