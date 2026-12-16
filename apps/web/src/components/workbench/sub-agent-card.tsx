"use client";

import { ChevronDown, ChevronRight } from "lucide-react";
import { useState } from "react";
import { Tooltip } from "@/components/ui/tooltip";
import { type Citation, Markdown } from "@/components/workbench/markdown";
import { type Conversation, callState } from "@/lib/conversation";
import { useThread } from "@/lib/queries";
import { errorMessage } from "@/lib/rpc";
import { cn } from "@/lib/utils";
import {
  type SubAgent,
  type SubAgentReport,
  SubAgentStatus,
} from "@/models/workbench";
import { AttemptEndRow } from "./attempt-end-row";
import { StreamItem } from "./stream-item";
import { ToolCallRow } from "./tool-call-row";

// A sub-agent the coordinator started, as one collapsible card on the row of the tool call
// that started it (docs/design/conversation-view.md, "A sub-agent is one card"). Collapsed it
// states what the sub-agent was asked, where it stands, and its newest answer; expanded it
// reads and renders the sub-agent's own stream. The body is a separate component so it draws
// without a query client.

interface StatusStyle {
  label: string;
  pill: string;
  dot: string;
}

// Zero has no entry on purpose: the client's JSON parse decodes an unknown enum *name*
// to 0, so a stale tab across a deploy is handed zero, not the new number.
const STATUS: Readonly<Partial<Record<SubAgentStatus, StatusStyle>>> = {
  [SubAgentStatus.RUNNING]: {
    label: "running",
    pill: "border-status-running-border bg-status-running-bg text-status-running-fg",
    dot: "animate-pulse-dot bg-status-running-dot",
  },
  [SubAgentStatus.IDLE]: {
    label: "idle",
    pill: "border-status-idle-border bg-status-idle-bg text-status-idle-fg",
    dot: "bg-status-idle-dot",
  },
  [SubAgentStatus.DONE]: {
    label: "done",
    pill: "border-status-done-border bg-status-done-bg text-status-done-fg",
    dot: "bg-status-done-dot",
  },
  [SubAgentStatus.REFUSED]: {
    label: "refused",
    pill: "border-error-border bg-error-bg text-error-text",
    dot: "bg-error-text",
  },
  [SubAgentStatus.FAILED]: {
    label: "failed",
    pill: "border-error-border bg-error-bg text-error-text",
    dot: "bg-error-text",
  },
};

/** A status this build predates names no state it can draw. */
const UNKNOWN: StatusStyle = {
  label: "unknown",
  pill: "border-line-softest bg-surface-idle text-ink-faintest",
  dot: "bg-ink-ghost",
};

/** The card and the body it reveals. `report` is the sub-agent's newest report, absent until it
 *  has answered once. */
export function SubAgentCard({
  analysisId,
  card,
  report,
  onCitation,
}: {
  analysisId: string;
  card: SubAgent;
  report: SubAgentReport | undefined;
  onCitation?: (citation: Citation) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const thread = useThread(
    analysisId,
    card.threadId,
    card.status,
    report?.answer,
    expanded,
  );
  return (
    <div className="rounded-card border border-subagent-border bg-surface-warm-panel px-[13px] py-[10px]">
      <SubAgentHeader
        card={card}
        report={report}
        expanded={expanded}
        onToggle={() => setExpanded((e) => !e)}
        onCitation={onCitation}
      />
      {expanded && (
        <div className="mt-[10px] border-t border-line-softest pt-[12px]">
          {thread.data ? (
            <SubAgentBody conversation={thread.data} onCitation={onCitation} />
          ) : (
            <p className="font-mono text-[11px] text-ink-faintest">
              {thread.error
                ? errorMessage(thread.error)
                : "reading the sub-agent's conversation…"}
            </p>
          )}
        </div>
      )}
    </div>
  );
}

/** What the card states without its body: what the sub-agent was asked, where it stands, and
 *  what it answered. The answer stays up when the card is expanded: once the sub-agent has been
 *  sent a further message, newer lines follow that answer in its stream, and the header keeps the
 *  newest one in a fixed place. Collapsed, the answer is a clamped preview. An answer that stopped
 *  at the model's output limit has a line under it that says so, outside the clamp. */
export function SubAgentHeader({
  card,
  report,
  expanded,
  onToggle,
  onCitation,
}: {
  card: SubAgent;
  report: SubAgentReport | undefined;
  expanded: boolean;
  onToggle: () => void;
  onCitation?: (citation: Citation) => void;
}) {
  const Chevron = expanded ? ChevronDown : ChevronRight;
  const style = STATUS[card.status] ?? UNKNOWN;
  const answer = report?.answer;
  return (
    <>
      {/* A div, not a button, so the prompt stays drag-selectable; a plain click
          toggles, but a click that ends a text selection does not. */}
      {/* biome-ignore lint/a11y/useSemanticElements: a button suppresses text selection */}
      <div
        role="button"
        tabIndex={0}
        aria-expanded={expanded}
        onClick={() => {
          if (window.getSelection()?.toString()) return;
          onToggle();
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onToggle();
          }
        }}
        className="flex w-full cursor-pointer select-text items-center gap-[9px] text-left"
      >
        <Chevron
          className="size-[12px] shrink-0 text-ink-faintest"
          aria-hidden
        />
        <span className="shrink-0 rounded-badge bg-subagent-bg px-[6px] py-[1.5px] font-mono text-[9.5px] font-semibold uppercase tracking-[0.06em] text-subagent-fg">
          sub-agent
        </span>
        <Prompt text={card.prompt} />
        <span
          className={cn(
            "flex shrink-0 items-center gap-[5px] rounded-badge border px-[6px] py-[1px] font-mono text-[9.5px] uppercase tracking-[0.06em]",
            style.pill,
          )}
        >
          <span
            className={cn("size-[5px] rounded-full", style.dot)}
            aria-hidden
          />
          {style.label}
        </span>
      </div>
      {answer !== undefined && answer !== "" && (
        <div className={cn("mt-[7px] pl-[21px]", !expanded && "line-clamp-3")}>
          <Markdown text={answer} onCitation={onCitation} />
        </div>
      )}
      {report?.answerCutOff === true && (
        <p
          role="note"
          className="mt-[7px] flex items-baseline gap-[7px] pl-[21px] text-[12px] text-ink-faint"
        >
          <span className="shrink-0 rounded-badge border border-line-soft px-[6px] py-[1px] font-mono text-[9.5px] font-semibold uppercase tracking-[0.06em]">
            cut off
          </span>
          The answer reached the model's output limit.
        </p>
      )}
    </>
  );
}

/** The brief, as the card's identifying line. A reply always states it, so an absent one is a
 *  card this build was handed by a build that does not. */
function Prompt({ text }: { text: string | undefined }) {
  if (text === undefined || text === "") {
    return (
      <span className="min-w-0 flex-1 truncate text-[12px] italic text-ink-faintest">
        no brief stated
      </span>
    );
  }
  return (
    <Tooltip content={text} describes={false} truncatedOnly>
      <span className="min-w-0 flex-1 truncate text-[12px] text-ink-body">
        {text}
      </span>
    </Tooltip>
  );
}

/** The sub-agent's own stream: its lines, and under them the answer it is streaming and how its
 *  newest run ended where no line says so. Its first line is the coordinator's brief, so the card
 *  draws no second copy of it. A sub-agent starts no sub-agents, so every tool call in it is a
 *  row. */
export function SubAgentBody({
  conversation,
  onCitation,
}: {
  conversation: Conversation;
  onCitation?: (citation: Citation) => void;
}) {
  const streamed = conversation.live?.streamedAnswer;
  const runEnd = conversation.live?.runEnd;
  if (
    conversation.lines.length === 0 &&
    streamed === undefined &&
    runEnd === undefined
  ) {
    return (
      <p className="text-[12.5px] italic text-ink-faintest">
        the sub-agent has not started
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-[16px]">
      {conversation.lines.map((event) => (
        <StreamItem
          key={event.id}
          event={event}
          onCitation={onCitation}
          tool={(call) => (
            <ToolCallRow
              call={call}
              state={callState(conversation, call.callId)}
            />
          )}
        />
      ))}
      {streamed !== undefined && <StreamedAnswer text={streamed} />}
      {runEnd !== undefined && <AttemptEndRow end={runEnd} />}
    </div>
  );
}

/** The answer the model is streaming, as far as the last poll read it. */
export function StreamedAnswer({ text }: { text: string }) {
  return (
    <div aria-busy="true" data-streamed>
      <Markdown text={text} />
    </div>
  );
}
