import { expect, test } from "bun:test";
import { getOption, ScalarType } from "@bufbuild/protobuf";
import { nestedTypes } from "@bufbuild/protobuf/reflect";
import { field as fieldRules } from "@/gen/buf/validate/validate_pb";
import { isGuard } from "@/widgets/ownership";
import { PAYLOAD_FILES } from "@/widgets/payloads";
import { NOTE_MAX_LENGTH } from "./judgement-controls";

/** Every text a user writes in a payload, a guard that is a string, with the greatest length its
 *  rule admits; undefined where its rule states none. */
function userTexts(): [field: string, maxLength: number | undefined][] {
  return PAYLOAD_FILES.flatMap((file) =>
    [...nestedTypes(file)].flatMap((type) =>
      type.kind !== "message"
        ? []
        : type.fields
            .filter(
              (field) =>
                isGuard(field) &&
                field.fieldKind === "scalar" &&
                field.scalar === ScalarType.STRING,
            )
            .map((field): [string, number | undefined] => {
              const rules = getOption(field, fieldRules);
              return [
                `${type.typeName}.${field.name}`,
                rules.type.case === "string"
                  ? Number(rules.type.value.maxLen)
                  : undefined,
              ];
            }),
    ),
  );
}

test("the note editor stops at the length every payload's rule admits for a text a user writes", () => {
  const texts = userTexts();
  // The two notes of a case analysis, so that a walk that finds no field does not pass.
  expect(texts.map(([field]) => field)).toEqual(
    expect.arrayContaining([
      "themis.widgets.models.CaseOverview.note",
      "themis.widgets.models.CandidateDiagnoses.Entry.note",
    ]),
  );
  expect(
    texts.filter(([, maxLength]) => maxLength !== NOTE_MAX_LENGTH),
  ).toEqual([]);
});
