/**
 * How long the prompt cache keeps what a conversation's model requests mark: an hour for the root
 * conversation and five minutes for a sub-agent (docs/design/agent-harness.md §"How long the
 * prompt cache lives").
 *
 * Pi's request options hold for every conversation of a harness. They ask for the hour, and a
 * hook takes the lifetime off every marker of a sub-agent's request, which leaves Anthropic's
 * default of five minutes.
 */

import {
  type ConversationStreamOptions,
  GenerationTask,
  type HookRegistration,
  hook,
  ROOT_CONVERSATION_ID,
} from "@earendil-works/pi-durable";

/** The request options under which pi-ai gives every cache marker of a request the hour. */
export const HOUR_LONG_CACHE: ConversationStreamOptions = {
  cacheRetention: "long",
};

type Marked = {
  readonly cache_control?: { readonly type: "ephemeral"; readonly ttl?: "1h" };
};

/** The parts of a Messages API request in which pi-ai places cache markers. */
type MessagesRequest = {
  readonly tools?: readonly Marked[];
  readonly system?: readonly Marked[];
  readonly messages: readonly {
    readonly content: string | readonly Marked[];
  }[];
};

const fiveMinutes = <Block extends Marked>(block: Block): Block =>
  block.cache_control === undefined
    ? block
    : { ...block, cache_control: { type: block.cache_control.type } };

function withFiveMinuteMarkers(request: MessagesRequest): MessagesRequest {
  return {
    ...request,
    ...(request.tools && { tools: request.tools.map(fiveMinutes) }),
    ...(request.system && { system: request.system.map(fiveMinutes) }),
    messages: request.messages.map((message) =>
      typeof message.content === "string"
        ? message
        : { ...message, content: message.content.map(fiveMinutes) },
    ),
  };
}

/** Gives the markers of each model request of a sub-agent's conversation five minutes. */
export const subagentCacheLifetime: HookRegistration = hook(GenerationTask, {
  beforeProviderRequest: ({ payload }, api) =>
    api.conversationId === ROOT_CONVERSATION_ID
      ? undefined
      : { payload: withFiveMinuteMarkers(payload as MessagesRequest) },
});
