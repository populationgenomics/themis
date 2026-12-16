/**
 * The models that the harness offers a conversation: the deployment's models from pi-ai's
 * catalogue of Anthropic models, each pointed at the model exit
 * (docs/design/agent-harness.md §"Model access").
 *
 * The model exit is a port of the harness's own loopback that the worker serves. The worker adds
 * the credential, so the harness holds a placeholder. Each model keeps its catalogue entry except
 * for three settings: the base URL, message threads, and the size of a stored image.
 */

import type { Model } from "@earendil-works/pi-ai";
import { anthropicMessagesApi } from "@earendil-works/pi-ai/api/anthropic-messages.lazy";
import {
  createModels,
  createProvider,
  type Models,
} from "@earendil-works/pi-ai/models";
import { anthropicProvider } from "@earendil-works/pi-ai/providers/anthropic";
import { MODEL_IDS_ENV } from "./environment";
import { STORED_IMAGE_BASE64_LIMIT_BYTES } from "./limits";

/** The provider id under which every conversation's model is stored. */
export const PROVIDER = "anthropic";

/**
 * What pi-ai sends as the API key. pi-ai sends no request without a key, and the model exit drops
 * whatever credential a request arrives with. The text must not contain `sk-ant-oat`, which pi-ai
 * takes for a Claude subscription login.
 */
export const PLACEHOLDER_KEY = "placeholder-for-the-model-exit";

/**
 * A model of the deployment's list that pi-ai's catalogue does not hold. The message gives the
 * entry's place in the list and not its id, because a model id is confidential. The message is
 * logged, and the worker records it as the reason of a failed start, which the workbench shows.
 */
export class UnknownModel extends Error {
  constructor(entry: number) {
    super(
      `entry ${entry} of ${MODEL_IDS_ENV} is not in the catalogue of the pinned pi-ai`,
    );
    this.name = "UnknownModel";
  }
}

/** One catalogue entry as a request through the model exit needs it. */
export function throughModelExit(
  model: Model<"anthropic-messages">,
  modelExitUrl: string,
): Model<"anthropic-messages"> {
  return {
    ...model,
    baseUrl: modelExitUrl,
    // pi-ai switches threads on by the base URL's host. A thread keeps the conversation at
    // Anthropic, so the setting is stated and does not rest on that comparison.
    compat: { ...model.compat, supportsMessageThreads: false },
    inputLimits: {
      ...model.inputLimits,
      images: {
        ...model.inputLimits?.images,
        resize: {
          ...model.inputLimits?.images?.resize,
          maxBytes: STORED_IMAGE_BASE64_LIMIT_BYTES,
        },
      },
    },
  };
}

/**
 * The deployment's models, each sent through the model exit at `modelExitUrl`.
 *
 * Throws `UnknownModel` for an id that the catalogue lacks, so that a mistake in the deployment's
 * list stops the harness at its start.
 */
export function modelExitModels(
  modelIds: readonly string[],
  modelExitUrl: string,
): Models {
  const catalogue = anthropicProvider().getModels();
  const offered = modelIds.map((id, index) => {
    const model = catalogue.find((entry) => entry.id === id);
    if (model === undefined) throw new UnknownModel(index + 1);
    return throughModelExit(model, modelExitUrl);
  });
  const models = createModels();
  models.setProvider(
    createProvider({
      id: PROVIDER,
      name: "Anthropic, through the model exit",
      baseUrl: modelExitUrl,
      auth: {
        apiKey: {
          name: "The model exit's placeholder",
          resolve: async () => ({ auth: { apiKey: PLACEHOLDER_KEY } }),
        },
      },
      models: offered,
      api: anthropicMessagesApi(),
    }),
  );
  return models;
}
