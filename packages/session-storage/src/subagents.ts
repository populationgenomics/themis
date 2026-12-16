/**
 * What the sub-agent tool writes into session storage for the web tier to read: the document that
 * records each sub-agent of a conversation, and the entry that carries a sub-agent's answer to its
 * parent (docs/design/agent-runtime.md, "A sub-agent is a persistent conversation").
 *
 * The harness writes both and the web tier reads both, so their shapes are defined once, here.
 * This module loads nothing of Pi at run time. The harness passes `SUBAGENTS_DOCUMENT` to Pi's
 * `defineDoc` with `initial: initialSubagents` and a `checkpointWhen` of its own choice, and it
 * submits a report as an input with `entry: { kind: SUBAGENT_REPORT_ENTRY_KIND, data }`.
 */

import type {
  ConversationId,
  DocumentAddress,
  EntryRecord,
  JsonObject,
} from "@earendil-works/pi-durable";
import { MalformedReply } from "./errors";

/**
 * Where the sub-agent document is stored and how Pi keeps it: one for each conversation that has
 * started a sub-agent, in the conversation's scope, without history. A fork of the conversation
 * starts without sub-agents.
 */
export const SUBAGENTS_DOCUMENT = {
  kind: "themis.subagents",
  version: 1,
  scope: "conversation",
  history: "latest",
  fork: "initial",
} as const;

/** One sub-agent of a conversation. */
export type Subagent = {
  /** The name by which the coordinator addresses the sub-agent, unique in the document. */
  readonly name: string;
  /** The id of the tool call that started the sub-agent, as the assistant entry of the parent states it. */
  readonly callId: string;
  /** The sub-agent's own conversation, which a task of the parent conversation owns. */
  readonly conversationId: ConversationId;
  /** The brief that the coordinator started the sub-agent with, in full. */
  readonly brief: string;
};

/**
 * The document's value. The tool appends a sub-agent in the commit that creates its conversation,
 * so the list is in the order of the starts, and an entry never changes afterwards. A harness may
 * keep fields of its own beside `subagents`, which a reader leaves alone.
 */
export type SubagentsState = { subagents: Subagent[] };

/** The value of a conversation that has started no sub-agent. */
export const initialSubagents = (): SubagentsState => ({ subagents: [] });

/** The address of the sub-agent document of `conversationId`. */
export function subagentsAddress(
  conversationId: ConversationId,
): DocumentAddress {
  return {
    kind: SUBAGENTS_DOCUMENT.kind,
    scope: { kind: "conversation", conversationId },
  };
}

function isRecordId(value: unknown): value is number {
  return Number.isSafeInteger(value) && (value as number) >= 1;
}

/**
 * The sub-agents that a stored document value lists. The value was written by a harness, so it is
 * checked: a value of another shape throws `MalformedReply`.
 */
export function readSubagents(value: JsonObject): readonly Subagent[] {
  const { subagents } = value;
  if (!Array.isArray(subagents)) {
    throw new MalformedReply("A sub-agent document without a `subagents` list");
  }
  return subagents.map((entry, index): Subagent => {
    if (entry === null || typeof entry !== "object" || Array.isArray(entry)) {
      throw new MalformedReply(`Sub-agent ${index} is not an object`);
    }
    const { name, callId, conversationId, brief } = entry as JsonObject;
    if (
      typeof name !== "string" ||
      typeof callId !== "string" ||
      callId === "" ||
      typeof brief !== "string" ||
      !isRecordId(conversationId)
    ) {
      throw new MalformedReply(
        `Sub-agent ${index} lacks a name, a call id, a conversation id or a brief`,
      );
    }
    return {
      name,
      callId,
      conversationId: conversationId as ConversationId,
      brief,
    };
  });
}

/**
 * The kind of the task that carries one message to a sub-agent and the sub-agent's report back to
 * the coordinating conversation. The harness defines the task under this name, and the task ends
 * in the commit that hands the report over. A report is therefore on its way while such a task is
 * stored and has not ended (`./agent-turn`).
 */
export const SUBAGENT_REPORTER_TASK_KIND = "themis.subagent-reporter";

/**
 * The kind of the entry that a sub-agent's report is placed as in its parent conversation. The
 * entry's model message is a user message, which is what the coordinator's model reads, in the
 * harness's wording. A report stored as `pi.user` could not be told from a curator's turn.
 */
export const SUBAGENT_REPORT_ENTRY_KIND = "themis.subagent-report";

/** The `data` of a report entry. */
export type SubagentReportData = {
  /** The conversation of the sub-agent that reports. */
  readonly conversationId: ConversationId;
  /**
   * The sub-agent's final answer, as its model wrote it and without the harness's wording around
   * it. Unset for a report that tells the coordinator of a run which ended without an answer.
   */
  readonly answer?: string;
  /**
   * Set when the model's reply stopped at its output limit, so `answer` ends before the reply was
   * complete. Only a report with an answer has it.
   */
  readonly answerCutOff?: true;
};

/**
 * The data of a stored report entry, checked as `readSubagents` checks a document. Throws
 * `MalformedReply` for an entry of another kind, too.
 */
export function readSubagentReport(entry: EntryRecord): SubagentReportData {
  if (entry.kind !== SUBAGENT_REPORT_ENTRY_KIND) {
    throw new MalformedReply(
      `Entry ${entry.id} is of kind ${entry.kind}, not a sub-agent's report`,
    );
  }
  const data = entry.data;
  if (data === null || typeof data !== "object" || Array.isArray(data)) {
    throw new MalformedReply(`Report entry ${entry.id} has no data object`);
  }
  const { conversationId, answer, answerCutOff } = data as JsonObject;
  if (
    !isRecordId(conversationId) ||
    (answer !== undefined && typeof answer !== "string")
  ) {
    throw new MalformedReply(
      `Report entry ${entry.id} lacks a conversation id, or its answer is not text`,
    );
  }
  if (
    answerCutOff !== undefined &&
    (answerCutOff !== true || answer === undefined)
  ) {
    throw new MalformedReply(
      `Report entry ${entry.id} has a cut-off mark that is not true, or has the mark and no answer`,
    );
  }
  return {
    conversationId: conversationId as ConversationId,
    ...(answer === undefined ? {} : { answer }),
    ...(answerCutOff === undefined ? {} : { answerCutOff }),
  };
}
