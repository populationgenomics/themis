import { expect, test } from "bun:test";
import { toBinary } from "@bufbuild/protobuf";
import { AnySchema, anyPack } from "@bufbuild/protobuf/wkt";
import {
  AssessmentStatus,
  Confidence,
} from "@/gen/themis/svcv4/models/svcv4_pb";
import {
  type Svcv4Classification_Code,
  Svcv4ClassificationSchema,
} from "@/models/widgets";
import { fbn1Classification } from "@/widgets/svcv4-classification-fixture";
import { drawAsset } from "../draw";
import { WIDGETS } from "../registry";

// The record's two rules across fields, on what only the agent can state about a code: why it was
// not scored, and for a scored one the rationale and the confidence. A record that leaves one out
// draws as a placeholder giving the code's place in the record and the rule.
// themis/svcv4/tests/test_widget.py holds the builder, where the agent is told, to the same four
// cases.

/** Why the FBN1 record does not draw once its third code states `stated`. */
function reason(
  stated: Pick<
    Svcv4Classification_Code,
    "status" | "statusReason" | "rationale" | "confidence"
  >,
): string {
  const payload = fbn1Classification();
  Object.assign(payload.codes[2], stated);
  const drawn = drawAsset(
    {
      bytes: toBinary(AnySchema, anyPack(Svcv4ClassificationSchema, payload)),
      mode: "100644",
    },
    WIDGETS,
  );
  if (drawn.kind !== "placeholder") throw new Error("the record drew");
  return drawn.reason;
}

test("a code not scored that gives no reason is refused", () => {
  expect(
    reason({
      status: AssessmentStatus.NO_DATA,
      statusReason: "",
      rationale: "",
      confidence: Confidence.UNSPECIFIED,
    }),
  ).toEndWith(
    "fails its rules: codes[2]: a code not scored says why, and a scored one carries no such reason [code.reason_when_not_scored]",
  );
});

test("a scored code that gives a reason for not being scored is refused", () => {
  expect(
    reason({
      status: AssessmentStatus.SCORED,
      statusReason: "no trio",
      rationale: "the phenotype is specific",
      confidence: Confidence.SETTLED,
    }),
  ).toEndWith(
    "fails its rules: codes[2]: a code not scored says why, and a scored one carries no such reason [code.reason_when_not_scored]",
  );
});

test("a scored code with no rationale is refused", () => {
  expect(
    reason({
      status: AssessmentStatus.SCORED,
      statusReason: "",
      rationale: "",
      confidence: Confidence.SETTLED,
    }),
  ).toEndWith(
    "fails its rules: codes[2]: a scored code carries its rationale and the agent's confidence in it [code.reasoned_when_scored]",
  );
});

test("a scored code with no confidence is refused", () => {
  expect(
    reason({
      status: AssessmentStatus.SCORED,
      statusReason: "",
      rationale: "the phenotype is specific",
      confidence: Confidence.UNSPECIFIED,
    }),
  ).toEndWith(
    "fails its rules: codes[2]: a scored code carries its rationale and the agent's confidence in it [code.reasoned_when_scored]",
  );
});
