import { describe, expect, test } from "bun:test";
import { create, fromJson, type MessageInitShape } from "@bufbuild/protobuf";
import { renderToStaticMarkup } from "react-dom/server";
import {
  AttemptEnd_Reason,
  ConversationEventSchema,
  Marker_Kind,
} from "@/models/workbench";
import { StreamItem } from "./stream-item";

function line(init: MessageInitShape<typeof ConversationEventSchema>): string {
  return renderToStaticMarkup(
    <StreamItem
      event={create(ConversationEventSchema, init)}
      tool={() => null}
    />,
  );
}

const ended = (reason: AttemptEnd_Reason, detail?: string): string =>
  line({ id: "19.1", kind: { case: "attemptEnd", value: { reason, detail } } });

const marker = (kind: Marker_Kind, detail?: string): string =>
  line({ id: "20.0", kind: { case: "marker", value: { kind, detail } } });

describe("a stream line", () => {
  test("a kind this build predates draws neutrally rather than throwing", () => {
    // A tab polling on its old bundle through a deploy that added a variant: the
    // client's JSON parse drops the unknown member, leaving the kind unset.
    const event = fromJson(
      ConversationEventSchema,
      { id: "21.0", thinking: { text: "…" } },
      { ignoreUnknownFields: true },
    );
    expect(event.kind.case).toBeUndefined();
    const markup = renderToStaticMarkup(
      <StreamItem event={event} tool={() => null} />,
    );
    expect(markup).toContain("reload to see it");
  });
});

describe("a response that ended without an answer", () => {
  test.each([
    [AttemptEnd_Reason.REFUSED, "refused"],
    [AttemptEnd_Reason.FAILED, "request failed"],
    [AttemptEnd_Reason.INTERRUPTED, "interrupted"],
    [AttemptEnd_Reason.OUTPUT_LIMIT, "cut off"],
    [AttemptEnd_Reason.RESTART_LIMIT, "run ended"],
    [AttemptEnd_Reason.NO_MODEL, "no model"],
    [AttemptEnd_Reason.FAULTED, "run failed"],
    [AttemptEnd_Reason.ORPHANED, "run ended"],
    [AttemptEnd_Reason.TURN_LIMIT, "turn limit"],
    [AttemptEnd_Reason.NOTHING_TO_ANSWER, "nothing to answer"],
  ])("with reason %d is labelled in words", (reason, label) => {
    expect(ended(reason)).toContain(`>${label}<`);
  });

  test.each([
    [
      AttemptEnd_Reason.TURN_LIMIT,
      "40 turns",
      "The run reached its limit of tool rounds after 40 turns.",
    ],
    [
      AttemptEnd_Reason.ORPHANED,
      "missing_task",
      "This build of the agent could not go on with the run&#x27;s task (missing_task).",
    ],
  ])(
    "with reason %d puts the agent loop's term %s into a sentence",
    (reason, term, sentence) => {
      expect(ended(reason, term)).toContain(sentence);
    },
  );

  test("shows the stored detail as plain text, a URL in it left as written", () => {
    const markup = ended(
      AttemptEnd_Reason.REFUSED,
      "Blocked under the Usage Policy. See https://example.org/refusals for **more**.",
    );
    expect(markup).toContain("https://example.org/refusals");
    expect(markup).toContain("**more**");
    expect(markup).not.toContain("<a ");
  });

  test("says how it ended where the stored response holds no detail", () => {
    expect(ended(AttemptEnd_Reason.INTERRUPTED)).toContain(
      "cut short before it finished",
    );
  });

  test("of a reason this build predates is drawn neutrally, with its detail", () => {
    const markup = ended(
      AttemptEnd_Reason.UNSPECIFIED,
      "paused by the provider",
    );
    expect(markup).toContain(">ended<");
    expect(markup).toContain("paused by the provider");
  });
});

describe("a marker", () => {
  test("of a compaction says that the earlier conversation was summarised", () => {
    expect(marker(Marker_Kind.COMPACTION, "The summary.")).toContain(
      "earlier conversation summarised for the model",
    );
  });

  test("of a compaction keeps the summary behind its caption until it is opened", () => {
    const markup = marker(Marker_Kind.COMPACTION, "The summary.");
    expect(markup).toContain('aria-expanded="false"');
    expect(markup).not.toContain("The summary.");
  });

  test("of a reset says that the model's context starts over", () => {
    expect(marker(Marker_Kind.RESET)).toContain(
      "the model&#x27;s context starts over here",
    );
  });

  test("of an entry this build cannot draw names the entry's kind", () => {
    expect(marker(Marker_Kind.UNKNOWN_ENTRY, "themis.future")).toContain(
      "cannot show (themis.future)",
    );
  });

  test("of a kind this build predates is drawn neutrally", () => {
    expect(marker(Marker_Kind.UNSPECIFIED)).toContain(
      "a marker this version cannot show",
    );
  });
});
