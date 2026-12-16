"use client";

import { TriangleAlert } from "lucide-react";
import { useEffect, useRef } from "react";
import type { Citation } from "@/components/workbench/markdown";
import { callState, type PolledAnalysis } from "@/lib/conversation";
import {
  type ConversationEvent,
  type QueuedTurn,
  type SubAgent,
  type UndeliveredTurn,
  type WorkerNotice,
  WorkerNotice_Kind,
} from "@/models/workbench";
import { AttemptEndRow } from "./attempt-end-row";
import { StreamItem, UserBubble } from "./stream-item";
import { StreamedAnswer, SubAgentCard } from "./sub-agent-card";
import { ToolCallRow } from "./tool-call-row";

// The conversation region's interior (docs/design/conversation-view.md): the transcript's
// lines in the order of their entries, then what the last poll found beside them (the answer
// being streamed, how the newest run ended where no line says so, the turns that were not
// delivered and the turns that wait), then what the session store reports about the
// Analysis's worker, and the composer. Every part is what the
// last poll carried: the browser draws no turn of its own.
export function ConversationPane({
  analysisId,
  polled,
  stale,
  onCitation,
  composer,
}: {
  analysisId: string;
  polled: PolledAnalysis;
  /** The stream shown is the last one read; a re-read has failed and is being retried. */
  stale: boolean;
  onCitation: (citation: Citation) => void;
  composer: React.ReactNode;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const shown = useRef(0);
  const { conversation, queuedTurns } = polled;

  // Follows the curator's own turn only: a bubble appended below the fold is
  // indistinguishable from a turn that was not taken.
  useEffect(() => {
    if (queuedTurns.length > shown.current) {
      const el = scroller.current;
      if (el) el.scrollTop = el.scrollHeight;
    }
    shown.current = queuedTurns.length;
  }, [queuedTurns.length]);

  const cards = new Map(polled.subAgents.map((card) => [card.callId, card]));
  const item = (event: ConversationEvent) => (
    <StreamItem
      key={event.id}
      event={event}
      onCitation={onCitation}
      tool={(call) => {
        const card = cards.get(call.callId);
        return card === undefined ? (
          <ToolCallRow
            call={call}
            state={callState(conversation, call.callId)}
          />
        ) : (
          <SubAgentCard
            analysisId={analysisId}
            card={card}
            report={polled.answers.get(card.threadId)}
            onCitation={onCitation}
          />
        );
      }}
    />
  );
  const streamed = conversation.live?.streamedAnswer;
  const runEnd = conversation.live?.runEnd;

  return (
    <div className="flex h-full min-w-0 flex-col">
      {stale && <StaleNotice />}
      <div
        ref={scroller}
        className="tscroll flex min-h-0 flex-1 flex-col gap-[22px] overflow-auto px-[26px] pt-[22px] pb-[26px]"
      >
        {fanOuts(conversation.lines, cards).map((run) =>
          // Siblings of one fan-out sit tighter (docs/design/conversation-view.md).
          run.length > 1 ? (
            <div
              key={run[0].id}
              data-fanout
              className="flex flex-col gap-[9px]"
            >
              {run.map(item)}
            </div>
          ) : (
            run.map(item)
          ),
        )}
        {streamed !== undefined && <StreamedAnswer text={streamed} />}
        {runEnd !== undefined && <AttemptEndRow end={runEnd} />}
        {polled.undeliveredTurns.map((turn) => (
          <UndeliveredBubble key={turn.id} turn={turn} />
        ))}
        {queuedTurns.map((turn) => (
          <QueuedBubble
            key={turn.id}
            turn={turn}
            agentTurnGoing={polled.agentTurnGoing}
          />
        ))}
        {polled.moreQueuedTurns && <MoreQueued />}
        {polled.agentTurnGoing && <WorkingIndicator />}
      </div>
      {polled.workerNotice !== undefined && (
        <WorkerNoticeLine notice={polled.workerNotice} />
      )}
      {composer}
    </div>
  );
}

// Sits above the scroller so it does not move with the stream; the stream itself stays
// rendered, since the client still holds the last transcript it read.
function StaleNotice(): React.ReactElement {
  return (
    <output className="flex shrink-0 items-start gap-[8px] border-b border-amber-quote-border bg-amber-quote-bg px-[20px] py-[9px] text-[12.5px] text-amber-quote-text">
      <TriangleAlert className="mt-[1px] size-[14px] shrink-0" aria-hidden />
      <span>
        This run&rsquo;s conversation could not be re-read, so it may be behind.
        The workbench keeps retrying.
      </span>
    </output>
  );
}

/** The stream cut into runs of adjacent sub-agent cards; every other line is a run of
 *  its own. */
function fanOuts(
  lines: readonly ConversationEvent[],
  cards: ReadonlyMap<string, SubAgent>,
): ConversationEvent[][] {
  const isCard = (event: ConversationEvent) =>
    event.kind.case === "tool" && cards.has(event.kind.value.callId);
  const runs: ConversationEvent[][] = [];
  for (const event of lines) {
    const last = runs[runs.length - 1];
    if (isCard(event) && last !== undefined && isCard(last[0])) {
      last.push(event);
    } else {
      runs.push([event]);
    }
  }
  return runs;
}

/** A turn that is stored and that no run has taken yet. While the agent's turn is going, a run
 *  takes it up without a new message. Where the turn has ended, as after an interrupt that left
 *  the turn held, it waits for the run that the next message starts. */
function QueuedBubble({
  turn,
  agentTurnGoing,
}: {
  turn: QueuedTurn;
  agentTurnGoing: boolean;
}) {
  return (
    <div className="flex flex-col items-end gap-[4px]" aria-busy="true">
      <UserBubble text={turn.text} queued />
      <span className="text-[11px] text-ink-faintest">
        {agentTurnGoing ? "Waiting for the run" : "Waiting for the next run"}
      </span>
    </div>
  );
}

/** Stands for the stored messages that the poll did not list: the session store lists the oldest
 *  unread ones up to a bound, without their number. Drawn as a queued turn is, so the list above
 *  it does not read as the whole queue. */
function MoreQueued() {
  return (
    <div className="flex justify-end" aria-busy="true" data-more-queued>
      <p className="max-w-[80%] rounded-[14px_14px_4px_14px] border border-dashed border-user-bubble-border px-[15px] py-[9px] text-[12.5px] text-ink-faint">
        More messages are waiting. They appear here once the agent has taken the
        ones above.
      </p>
    </div>
  );
}

/** A turn that the agent could not take, with the reason stored for it. The mark is written
 *  out, so it does not rest on colour. */
function UndeliveredBubble({ turn }: { turn: UndeliveredTurn }) {
  return (
    <div className="flex justify-end" data-undelivered>
      <UserBubble text={turn.text}>
        <p className="mt-[9px] whitespace-pre-wrap break-words border-t border-user-bubble-border pt-[8px] text-[12.5px] leading-[1.55] text-error-text">
          Not delivered: {turn.reason}
        </p>
      </UserBubble>
    </div>
  );
}

function WorkingIndicator() {
  return (
    <output className="flex items-center gap-[8px] text-[12px] text-ink-faint">
      <span
        className="size-[6px] animate-pulse-dot rounded-full bg-status-running-dot"
        aria-hidden
      />
      The agent is working
    </output>
  );
}

// Zero has no entry on purpose: the client's JSON parse decodes a kind this build does not know
// to 0, and such a notice shows the reason alone.
const NOTICE: Readonly<Partial<Record<WorkerNotice_Kind, string>>> = {
  [WorkerNotice_Kind.START_FAILED]:
    "The worker for this Analysis could not start. Another start is being tried.",
  [WorkerNotice_Kind.START_GIVEN_UP]:
    "No worker could be started for this Analysis, and no further start is being tried. A new message tries again, and takes up the turns that wait.",
  [WorkerNotice_Kind.WORKSPACE_NOT_SAVED]:
    "The last run could not save its workspace when it ended. Commits the agent had not pushed by then are lost, and the working document is as it was last pushed.",
};

/** What the session store reports about the Analysis's worker, as plain text above the
 *  composer. */
function WorkerNoticeLine({ notice }: { notice: WorkerNotice }) {
  const text =
    NOTICE[notice.kind] ??
    (notice.detail === undefined
      ? "Something happened to this Analysis's worker that this version of the workbench cannot describe."
      : undefined);
  return (
    <output className="flex shrink-0 items-start gap-[8px] border-t border-amber-quote-border bg-amber-quote-bg px-[26px] py-[9px] text-[12.5px] text-amber-quote-text">
      <TriangleAlert className="mt-[1px] size-[14px] shrink-0" aria-hidden />
      <span className="min-w-0 whitespace-pre-wrap break-words">
        {text}
        {notice.detail !== undefined &&
          `${text === undefined ? "" : " "}Reason: ${notice.detail}`}
      </span>
    </output>
  );
}
