"use client";

import type { ReactNode } from "react";
import { AttemptEndRow } from "@/components/workbench/attempt-end-row";
import type { Citation } from "@/components/workbench/markdown";
import { Markdown } from "@/components/workbench/markdown";
import { MarkerRow } from "@/components/workbench/marker-row";
import type { ConversationEvent, ToolCall } from "@/models/workbench";

// One line of a projected stream — the coordinator's, or a sub-agent's own
// (docs/design/conversation-view.md). The event is a proto oneof, so `kind.case` selects
// the variant and `kind.value` is narrowed to it.

export function StreamItem({
  event,
  onCitation,
  tool,
}: {
  event: ConversationEvent;
  onCitation?: (citation: Citation) => void;
  /** How to draw a tool call. The stream that holds the line knows the call's result, its running
   *  output and whether it started a sub-agent. */
  tool: (call: ToolCall) => ReactNode;
}) {
  switch (event.kind.case) {
    case "user":
      return (
        <div className="flex justify-end">
          <UserBubble text={event.kind.value.text} />
        </div>
      );
    case "tool":
      return tool(event.kind.value);
    case "assistant":
      return <Markdown text={event.kind.value.text} onCitation={onCitation} />;
    case "attemptEnd":
      return <AttemptEndRow end={event.kind.value} />;
    case "marker":
      return <MarkerRow marker={event.kind.value} />;
    case undefined:
      // The projection always sets a kind, so an unset one is a variant this build
      // predates: the JSON parse drops the unknown member rather than failing.
      return (
        <p className="font-mono text-[11px] italic text-ink-faintest">
          a line this version of the workbench cannot show — reload to see it
        </p>
      );
    default:
      // `noImplicitReturns` is off, so a variant added to the oneof and left out of the
      // switch above draws nothing at all; the assignment makes that a type error too.
      event.kind satisfies never;
      throw new Error(`conversation event ${event.id} has an unhandled kind`);
  }
}

/** A curator's turn: right-aligned markdown; the newlines they typed survive as breaks. A turn
 *  that waits for the run to take it is drawn dashed and muted. */
export function UserBubble({
  text,
  queued,
  children,
}: {
  text: string;
  queued?: boolean;
  /** What stands under the turn inside its bubble. */
  children?: ReactNode;
}) {
  return (
    <div
      className={`max-w-[80%] rounded-[14px_14px_4px_14px] border border-user-bubble-border bg-user-bubble-bg px-[15px] py-[11px]${
        queued ? " border-dashed opacity-60" : ""
      }`}
    >
      <Markdown text={text} breaks />
      {children}
    </div>
  );
}
